import csv
import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.ai_judge import propose_edge_inputs
from app.config import settings
from app.db import get_db
from app.email_service import (
    send_invitation_email,
    send_password_reset_email,
    send_results_released_email,
    send_verification_email,
)
from app.judge_core import outputs_match
from app.models import (
    AuditLog,
    CodeDraft,
    EmailLog,
    EmailToken,
    ExamTest,
    PlatformSettings,
    Problem,
    Submission,
    TestCase,
    TestEnrollment,
    TestProblem,
    User,
)
from app.queue import enqueue_submission, queue_depth
from app.security import (
    SESSION_COOKIE,
    create_session_token,
    generate_email_token,
    get_current_user,
    get_current_user_optional,
    hash_password,
    is_locked,
    record_failed_login,
    require_admin,
    require_student,
    require_teacher,
    reset_failed_logins,
    verify_password,
)
from app.worker import run_against_runner

app = FastAPI(title=settings.APP_NAME)
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=status.HTTP_303_SEE_OTHER)


def _audit(db: Session, actor_id: int | None, action: str, target: str = "", details: dict | None = None) -> None:
    db.add(AuditLog(actor_id=actor_id, action=action, target=target, details=details or {}))
    db.commit()


# ================= HEALTH =================
@app.get("/health")
def health(db: Session = Depends(get_db)):
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    q_len = queue_depth()
    redis_ok = q_len >= 0

    runner_ok = False
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(f"{settings.RUNNER_URL}/health")
            runner_ok = r.status_code == 200 and r.json().get("status") == "ok"
    except Exception:
        runner_ok = False

    overall = "ok" if (db_ok and redis_ok and runner_ok) else "degraded"
    return {
        "status": overall,
        "database": "ok" if db_ok else "error",
        "queue": {"status": "ok" if redis_ok else "error", "depth": max(0, q_len)},
        "runner": "ok" if runner_ok else "degraded",
    }


# ================= AUTH & PUBLIC =================
@app.get("/", response_class=HTMLResponse)
def home(request: Request, user: User | None = Depends(get_current_user_optional)):
    if user:
        if user.role == "admin":
            return _redirect("/admin")
        if user.role == "teacher":
            return _redirect("/teacher")
        return _redirect("/student")
    return templates.TemplateResponse(request, "login.html", {"is_admin": False, "error": None, "msg": None})


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, msg: str | None = None):
    return templates.TemplateResponse(request, "login.html", {"is_admin": False, "error": None, "msg": msg})


@app.post("/login")
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not user.is_active:
        return templates.TemplateResponse(
            request, "login.html", {"is_admin": False, "error": "Invalid credentials.", "msg": None}, status_code=401
        )
    if is_locked(user):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"is_admin": False, "error": "Account temporarily locked due to repeated failed logins.", "msg": None},
            status_code=429,
        )
    if not verify_password(password, user.password_hash):
        record_failed_login(db, user)
        return templates.TemplateResponse(
            request, "login.html", {"is_admin": False, "error": "Invalid credentials.", "msg": None}, status_code=401
        )

    reset_failed_logins(db, user)
    _audit(db, user.id, "login", f"user:{user.id}")
    dest = "/admin" if user.role == "admin" else ("/teacher" if user.role == "teacher" else "/student")
    resp = _redirect(dest)
    resp.set_cookie(SESSION_COOKIE, create_session_token(user.id, user.role), httponly=True, samesite="lax")
    return resp


@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"is_admin": True, "error": None, "msg": None})


@app.post("/admin/login")
def admin_login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.email == email.strip().lower(), User.role == "admin"))
    if not user or not user.is_active or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            request, "login.html", {"is_admin": True, "error": "Invalid admin credentials.", "msg": None}, status_code=401
        )
    _audit(db, user.id, "admin_login", f"user:{user.id}")
    resp = _redirect("/admin")
    resp.set_cookie(SESSION_COOKIE, create_session_token(user.id, user.role), httponly=True, samesite="lax")
    return resp


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return templates.TemplateResponse(request, "register.html", {"error": None})


@app.post("/register")
def register_submit(
    request: Request,
    full_name: str = Form(...),
    roll_number: str = Form(""),
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    clean_email = email.strip().lower()
    if db.scalar(select(User).where(User.email == clean_email)):
        return templates.TemplateResponse(
            request, "register.html", {"error": "An account with that email already exists."}, status_code=400
        )
    user = User(
        email=clean_email,
        full_name=full_name.strip(),
        roll_number=roll_number.strip() or None,
        role="student",
        password_hash=hash_password(password),
        is_active=True,
        is_verified=False,
    )
    db.add(user)
    db.flush()
    tok = generate_email_token()
    db.add(
        EmailToken(
            user_id=user.id,
            token=tok,
            purpose="verify_email",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    )
    db.commit()
    send_verification_email(db, user.email, user.full_name, tok)
    return _redirect("/login?msg=Account+created.+Check+Mailpit+to+verify+your+email.")


@app.get("/verify-email")
def verify_email(token: str, db: Session = Depends(get_db)):
    rec = db.scalar(select(EmailToken).where(EmailToken.token == token, EmailToken.purpose == "verify_email"))
    now = datetime.now(timezone.utc)
    if not rec or rec.used_at is not None:
        raise HTTPException(status_code=400, detail="Invalid or already used verification token.")
    exp = rec.expires_at if rec.expires_at.tzinfo else rec.expires_at.replace(tzinfo=timezone.utc)
    if exp < now:
        raise HTTPException(status_code=400, detail="Verification token expired.")
    user = db.get(User, rec.user_id)
    if user:
        user.is_verified = True
    rec.used_at = now
    db.commit()
    return _redirect("/login?msg=Email+verified.+You+may+now+log+in.")


@app.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse(request, "forgot_password.html", {"msg": None})


@app.post("/forgot-password", response_class=HTMLResponse)
def forgot_password_submit(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user:
        tok = generate_email_token()
        db.add(
            EmailToken(
                user_id=user.id,
                token=tok,
                purpose="reset_password",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )
        db.commit()
        send_password_reset_email(db, user.email, user.full_name, tok)
    return templates.TemplateResponse(
        request, "forgot_password.html", {"msg": "If that email exists, a reset link has been sent (check Mailpit)."}
    )


@app.get("/reset-password", response_class=HTMLResponse)
def reset_password_page(request: Request, token: str):
    return templates.TemplateResponse(request, "reset_password.html", {"token": token, "error": None})


@app.post("/reset-password")
def reset_password_submit(
    request: Request,
    token: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    rec = db.scalar(select(EmailToken).where(EmailToken.token == token, EmailToken.purpose == "reset_password"))
    now = datetime.now(timezone.utc)
    if not rec or rec.used_at is not None:
        return templates.TemplateResponse(request, "reset_password.html", {"token": token, "error": "Invalid token."})
    exp = rec.expires_at if rec.expires_at.tzinfo else rec.expires_at.replace(tzinfo=timezone.utc)
    if exp < now:
        return templates.TemplateResponse(request, "reset_password.html", {"token": token, "error": "Token expired."})
    user = db.get(User, rec.user_id)
    if user:
        user.password_hash = hash_password(password)
        reset_failed_logins(db, user)
    rec.used_at = now
    db.commit()
    return _redirect("/login?msg=Password+updated.+Please+log+in.")


@app.post("/logout")
def logout():
    resp = _redirect("/login")
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ================= ADMIN =================
@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.id)).all()
    counts = dict(db.execute(select(Submission.status, func.count(Submission.id)).group_by(Submission.status)).all())
    ps = db.get(PlatformSettings, 1)
    audits = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(25)).all()
    emails = db.scalars(select(EmailLog).order_by(EmailLog.id.desc()).limit(15)).all()
    runner_healthy = False
    try:
        r = httpx.get(f"{settings.RUNNER_URL}/health", timeout=2)
        runner_healthy = r.status_code == 200
    except Exception:
        runner_healthy = False
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "user": admin,
            "users": users,
            "queue_counts": counts,
            "redis_depth": max(0, queue_depth()),
            "runner_healthy": runner_healthy,
            "settings": ps,
            "audits": audits,
            "emails": emails,
        },
    )


@app.post("/admin/users")
def admin_create_user(
    email: str = Form(...),
    full_name: str = Form(...),
    roll_number: str = Form(""),
    role: str = Form(...),
    password: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if role not in ("teacher", "student", "admin"):
        raise HTTPException(status_code=400, detail="Invalid role")
    clean_email = email.strip().lower()
    if db.scalar(select(User).where(User.email == clean_email)):
        raise HTTPException(status_code=400, detail="Email already exists")
    u = User(
        email=clean_email,
        full_name=full_name.strip(),
        roll_number=roll_number.strip() or None,
        role=role,
        password_hash=hash_password(password),
        is_active=True,
        is_verified=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    _audit(db, admin.id, "create_user", f"user:{u.id}", {"role": role, "email": clean_email})
    send_invitation_email(db, u.email, u.full_name, u.role)
    return _redirect("/admin")


@app.post("/admin/users/import-csv")
async def admin_import_users_csv(
    csv_file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    raw_bytes = await csv_file.read()
    text_data = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text_data))
    created_count = 0
    for row in reader:
        clean_email = (row.get("email") or "").strip().lower()
        full_name = (row.get("full_name") or "").strip()
        role = (row.get("role") or "student").strip().lower()
        roll_number = (row.get("roll_number") or "").strip() or None
        password = (row.get("password") or "DemoPass123!").strip()
        if not clean_email or not full_name or role not in ("student", "teacher", "admin"):
            continue
        if db.scalar(select(User).where(User.email == clean_email)):
            continue
        u = User(
            email=clean_email,
            full_name=full_name,
            roll_number=roll_number,
            role=role,
            password_hash=hash_password(password),
            is_active=True,
            is_verified=True,
        )
        db.add(u)
        created_count += 1
    db.commit()
    _audit(db, admin.id, "import_users_csv", "users", {"created_count": created_count})
    return _redirect("/admin")


@app.post("/admin/users/{user_id}/toggle")
def admin_toggle_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u or u.id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot toggle this user")
    u.is_active = not u.is_active
    db.commit()
    _audit(db, admin.id, "toggle_user", f"user:{u.id}", {"is_active": u.is_active})
    return _redirect("/admin")


@app.post("/admin/users/{user_id}/delete")
def admin_delete_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if not u or u.id == admin.id:
        raise HTTPException(status_code=400, detail="Cannot delete this user")
    db.delete(u)
    db.commit()
    _audit(db, admin.id, "delete_user", f"user:{user_id}")
    return _redirect("/admin")


@app.post("/admin/settings")
def admin_update_settings(
    max_time_limit_ms: int = Form(...),
    max_memory_limit_mb: int = Form(...),
    ai_enabled: Optional[str] = Form(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    ps = db.get(PlatformSettings, 1)
    if ps:
        ps.max_time_limit_ms = max_time_limit_ms
        ps.max_memory_limit_mb = max_memory_limit_mb
        ps.ai_enabled = ai_enabled == "on"
        db.commit()
        _audit(db, admin.id, "update_settings", "platform_settings")
    return _redirect("/admin")


# ================= TEACHER / JUDGE =================
@app.get("/teacher", response_class=HTMLResponse)
def teacher_dashboard(request: Request, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)):
    problems = db.scalars(select(Problem).order_by(Problem.id.desc())).all()
    tests = db.scalars(select(ExamTest).order_by(ExamTest.id.desc())).all()
    submissions = db.scalars(select(Submission).order_by(Submission.id.desc()).limit(30)).all()
    return templates.TemplateResponse(
        request,
        "teacher.html",
        {"user": teacher, "problems": problems, "tests": tests, "submissions": submissions},
    )


@app.post("/teacher/problems")
def teacher_create_problem(
    title: str = Form(...),
    slug: str = Form(...),
    statement: str = Form(...),
    input_format: str = Form(""),
    output_format: str = Form(""),
    constraints: str = Form(""),
    difficulty: str = Form("Easy"),
    marks: int = Form(100),
    time_limit_ms: int = Form(2000),
    memory_limit_mb: int = Form(128),
    reference_language: str = Form("python"),
    reference_solution: str = Form(...),
    public_input: str = Form(...),
    public_expected: str = Form(...),
    hidden_input: str = Form(...),
    hidden_expected: str = Form(...),
    teacher: User = Depends(require_teacher),
    db: Session = Depends(get_db),
):
    prob = Problem(
        slug=slug.strip().lower(),
        title=title.strip(),
        statement=statement,
        input_format=input_format,
        output_format=output_format,
        constraints=constraints,
        difficulty=difficulty,
        marks=marks,
        time_limit_ms=time_limit_ms,
        memory_limit_mb=memory_limit_mb,
        starter_code={"python": "# Write your solution\n", "c": "#include <stdio.h>\nint main(){return 0;}\n", "cpp": "#include <iostream>\nint main(){return 0;}\n", "java": "public class Main{public static void main(String[] a){}}\n"},
        reference_language=reference_language,
        reference_solution=reference_solution,
        status="draft",
        created_by_id=teacher.id,
    )
    db.add(prob)
    db.flush()
    db.add(TestCase(problem_id=prob.id, input_data=public_input, expected_output=public_expected, is_public=True, weight=1.0))
    db.add(TestCase(problem_id=prob.id, input_data=hidden_input, expected_output=hidden_expected, is_public=False, weight=1.0))
    db.commit()
    return _redirect(f"/teacher/problems/{prob.id}")


@app.get("/teacher/problems/{problem_id}", response_class=HTMLResponse)
def teacher_problem_detail(
    request: Request, problem_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)
):
    prob = db.get(Problem, problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    return templates.TemplateResponse(request, "teacher_problem.html", {"user": teacher, "problem": prob, "suggestions": None, "ref_msg": None})


@app.post("/teacher/problems/{problem_id}/verify-reference", response_class=HTMLResponse)
def teacher_verify_reference(
    request: Request, problem_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)
):
    prob = db.get(Problem, problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    all_passed = True
    for tc in prob.test_cases:
        res = run_against_runner(
            prob.reference_language, prob.reference_solution, tc.input_data, prob.time_limit_ms, prob.memory_limit_mb
        )
        if res["verdict"] != "OK" or not outputs_match(res["stdout"], tc.expected_output):
            all_passed = False
            break
    prob.reference_verified = all_passed
    if all_passed:
        prob.status = "published"
    db.commit()
    msg = "Reference solution passed all test cases; problem published!" if all_passed else "Reference solution failed on one or more test cases."
    return templates.TemplateResponse(request, "teacher_problem.html", {"user": teacher, "problem": prob, "suggestions": None, "ref_msg": msg})


@app.post("/teacher/problems/{problem_id}/ai-suggest-cases", response_class=HTMLResponse)
def teacher_ai_suggest_cases(
    request: Request, problem_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)
):
    prob = db.get(Problem, problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    proposed = propose_edge_inputs(prob.title, prob.statement, prob.input_format, prob.constraints)
    enriched = []
    for item in proposed:
        res = run_against_runner(
            prob.reference_language, prob.reference_solution, item["input_data"], prob.time_limit_ms, prob.memory_limit_mb
        )
        if res["verdict"] == "OK":
            enriched.append(
                {
                    "input_data": item["input_data"],
                    "expected_output": res["stdout"].strip(),
                    "explanation": item["explanation"],
                }
            )
    return templates.TemplateResponse(
        request, "teacher_problem.html", {"user": teacher, "problem": prob, "suggestions": enriched, "ref_msg": None}
    )


@app.post("/teacher/problems/{problem_id}/approve-case")
def teacher_approve_case(
    problem_id: int,
    input_data: str = Form(...),
    expected_output: str = Form(...),
    is_public: Optional[str] = Form(None),
    explanation: str = Form(""),
    teacher: User = Depends(require_teacher),
    db: Session = Depends(get_db),
):
    prob = db.get(Problem, problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    db.add(
        TestCase(
            problem_id=prob.id,
            input_data=input_data,
            expected_output=expected_output,
            is_public=(is_public == "on"),
            explanation=explanation,
        )
    )
    db.commit()
    return _redirect(f"/teacher/problems/{prob.id}")


@app.post("/teacher/tests")
def teacher_create_test(
    title: str = Form(...),
    access_code: str = Form(...),
    duration_minutes: int = Form(60),
    scoring_mode: str = Form("partial"),
    problem_ids: list[int] = Form(...),
    teacher: User = Depends(require_teacher),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    et = ExamTest(
        title=title.strip(),
        access_code=access_code.strip().upper(),
        starts_at=now - timedelta(minutes=5),
        ends_at=now + timedelta(days=7),
        duration_minutes=duration_minutes,
        scoring_mode=scoring_mode,
        created_by_id=teacher.id,
    )
    db.add(et)
    db.flush()
    for idx, pid in enumerate(problem_ids):
        db.add(TestProblem(test_id=et.id, problem_id=pid, order_index=idx))
    db.commit()
    return _redirect("/teacher")


@app.post("/teacher/tests/{test_id}/release")
def teacher_release_results(test_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)):
    et = db.get(ExamTest, test_id)
    if not et:
        raise HTTPException(status_code=404, detail="Test not found")
    et.results_released = True
    db.commit()
    _audit(db, teacher.id, "release_results", f"test:{et.id}")
    enrolled = db.scalars(
        select(User).join(TestEnrollment, TestEnrollment.student_id == User.id).where(TestEnrollment.test_id == et.id)
    ).all()
    for st in enrolled:
        send_results_released_email(db, st.email, st.full_name, et.title)
    return _redirect("/teacher")


@app.get("/teacher/tests/{test_id}/export-csv")
def teacher_export_test_csv(test_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)):
    et = db.get(ExamTest, test_id)
    if not et:
        raise HTTPException(status_code=404, detail="Test not found")
    subs = db.scalars(
        select(Submission).where(Submission.test_id == test_id).order_by(Submission.student_id, Submission.id.desc())
    ).all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["submission_id", "student_id", "student_name", "student_email", "problem_id", "language", "verdict", "passed", "total", "final_score", "ai_score", "flagged"])
    for s in subs:
        writer.writerow([
            s.id,
            s.student_id,
            s.student.full_name if s.student else "",
            s.student.email if s.student else "",
            s.problem_id,
            s.language,
            s.verdict,
            s.passed_count,
            s.total_count,
            s.final_score,
            s.ai_score if s.ai_score is not None else "",
            s.flagged_for_review,
        ])
    _audit(db, teacher.id, "export_test_csv", f"test:{et.id}")
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="test_{test_id}_results.csv"'},
    )


@app.post("/teacher/submissions/{submission_id}/rejudge")
def teacher_rejudge(submission_id: int, teacher: User = Depends(require_teacher), db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found")
    sub.status = "queued"
    sub.verdict = "Queued"
    db.commit()
    enqueue_submission(sub.id)
    _audit(db, teacher.id, "rejudge", f"submission:{sub.id}")
    return _redirect("/teacher")


@app.post("/teacher/submissions/{submission_id}/override")
def teacher_override(
    submission_id: int,
    override_score: float = Form(...),
    teacher_feedback: str = Form(""),
    teacher: User = Depends(require_teacher),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found")
    sub.override_score = override_score
    sub.final_score = override_score
    sub.teacher_feedback = teacher_feedback
    sub.flagged_for_review = False
    db.commit()
    _audit(db, teacher.id, "override_score", f"submission:{sub.id}", {"override_score": override_score})
    return _redirect("/teacher")


# ================= STUDENT =================
@app.get("/student", response_class=HTMLResponse)
def student_dashboard(request: Request, student: User = Depends(require_student), db: Session = Depends(get_db)):
    enrollments = db.scalars(
        select(ExamTest)
        .join(TestEnrollment, TestEnrollment.test_id == ExamTest.id)
        .where(TestEnrollment.student_id == student.id)
    ).all()
    my_subs = db.scalars(
        select(Submission).where(Submission.student_id == student.id).order_by(Submission.id.desc()).limit(25)
    ).all()
    return templates.TemplateResponse(
        request, "student.html", {"user": student, "tests": enrollments, "submissions": my_subs, "error": None}
    )


@app.post("/student/join")
def student_join_test(
    request: Request, access_code: str = Form(...), student: User = Depends(require_student), db: Session = Depends(get_db)
):
    et = db.scalar(select(ExamTest).where(ExamTest.access_code == access_code.strip().upper()))
    if not et:
        enrollments = db.scalars(
            select(ExamTest)
            .join(TestEnrollment, TestEnrollment.test_id == ExamTest.id)
            .where(TestEnrollment.student_id == student.id)
        ).all()
        my_subs = db.scalars(select(Submission).where(Submission.student_id == student.id).order_by(Submission.id.desc())).all()
        return templates.TemplateResponse(
            request, "student.html", {"user": student, "tests": enrollments, "submissions": my_subs, "error": "Invalid access code."}, status_code=404
        )
    existing = db.scalar(
        select(TestEnrollment).where(TestEnrollment.test_id == et.id, TestEnrollment.student_id == student.id)
    )
    if not existing:
        db.add(TestEnrollment(test_id=et.id, student_id=student.id))
        db.commit()
    first_tp = db.scalar(select(TestProblem).where(TestProblem.test_id == et.id).order_by(TestProblem.order_index))
    if first_tp:
        return _redirect(f"/student/tests/{et.id}/solve/{first_tp.problem_id}")
    return _redirect("/student")


@app.get("/student/tests/{test_id}/solve/{problem_id}", response_class=HTMLResponse)
def student_solve_view(
    request: Request,
    test_id: int,
    problem_id: int,
    student: User = Depends(require_student),
    db: Session = Depends(get_db),
):
    enrollment = db.scalar(
        select(TestEnrollment).where(TestEnrollment.test_id == test_id, TestEnrollment.student_id == student.id)
    )
    if not enrollment:
        raise HTTPException(status_code=403, detail="Not enrolled in this test")
    et = db.get(ExamTest, test_id)
    prob = db.get(Problem, problem_id)
    if not et or not prob:
        raise HTTPException(status_code=404, detail="Problem or test not found")

    test_probs = db.scalars(
        select(Problem)
        .join(TestProblem, TestProblem.problem_id == Problem.id)
        .where(TestProblem.test_id == test_id)
        .order_by(TestProblem.order_index)
    ).all()
    public_cases = db.scalars(
        select(TestCase).where(TestCase.problem_id == problem_id, TestCase.is_public == True).order_by(TestCase.id)  # noqa: E712
    ).all()
    drafts = {
        d.language: d.source_code
        for d in db.scalars(
            select(CodeDraft).where(
                CodeDraft.student_id == student.id, CodeDraft.test_id == test_id, CodeDraft.problem_id == problem_id
            )
        ).all()
    }
    history = db.scalars(
        select(Submission)
        .where(Submission.student_id == student.id, Submission.problem_id == problem_id)
        .order_by(Submission.id.desc())
        .limit(10)
    ).all()
    started = enrollment.started_at if enrollment.started_at.tzinfo else enrollment.started_at.replace(tzinfo=timezone.utc)
    remaining_sec = max(0, int((started + timedelta(minutes=et.duration_minutes) - datetime.now(timezone.utc)).total_seconds()))

    return templates.TemplateResponse(
        request,
        "solve.html",
        {
            "user": student,
            "exam": et,
            "problem": prob,
            "test_problems": test_probs,
            "public_cases": public_cases,
            "drafts": drafts,
            "history": history,
            "remaining_sec": remaining_sec,
        },
    )


class CodeActionIn(BaseModel):
    test_id: int
    problem_id: int
    language: str
    source_code: str


@app.post("/api/student/draft")
def api_save_draft(payload: CodeActionIn, student: User = Depends(require_student), db: Session = Depends(get_db)):
    draft = db.scalar(
        select(CodeDraft).where(
            CodeDraft.student_id == student.id,
            CodeDraft.test_id == payload.test_id,
            CodeDraft.problem_id == payload.problem_id,
            CodeDraft.language == payload.language,
        )
    )
    if draft:
        draft.source_code = payload.source_code
    else:
        db.add(
            CodeDraft(
                student_id=student.id,
                test_id=payload.test_id,
                problem_id=payload.problem_id,
                language=payload.language,
                source_code=payload.source_code,
            )
        )
    db.commit()
    return {"saved": True}


@app.post("/api/student/run")
def api_run_public(payload: CodeActionIn, student: User = Depends(require_student), db: Session = Depends(get_db)):
    prob = db.get(Problem, payload.problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")
    public_cases = db.scalars(
        select(TestCase).where(TestCase.problem_id == prob.id, TestCase.is_public == True).order_by(TestCase.id)  # noqa: E712
    ).all()
    results = []
    for idx, tc in enumerate(public_cases, start=1):
        res = run_against_runner(
            payload.language, payload.source_code, tc.input_data, prob.time_limit_ms, prob.memory_limit_mb
        )
        if res["verdict"] == "OK":
            ok = outputs_match(res["stdout"], tc.expected_output)
            verdict = "Accepted" if ok else "Wrong Answer"
        else:
            verdict = res["verdict"]
        results.append(
            {
                "case_number": idx,
                "input": tc.input_data,
                "expected_output": tc.expected_output,
                "actual_output": res.get("stdout", ""),
                "stderr": res.get("stderr", ""),
                "verdict": verdict,
                "duration_ms": res.get("duration_ms", 0),
            }
        )
    return {"results": results}


@app.post("/api/student/submit")
def api_submit_code(payload: CodeActionIn, student: User = Depends(require_student), db: Session = Depends(get_db)):
    enrollment = db.scalar(
        select(TestEnrollment).where(TestEnrollment.test_id == payload.test_id, TestEnrollment.student_id == student.id)
    )
    if not enrollment:
        raise HTTPException(status_code=403, detail="Not enrolled in this test")
    prob = db.get(Problem, payload.problem_id)
    if not prob:
        raise HTTPException(status_code=404, detail="Problem not found")

    sub = Submission(
        student_id=student.id,
        test_id=payload.test_id,
        problem_id=prob.id,
        language=payload.language,
        source_code=payload.source_code,
        status="queued",
        verdict="Queued",
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    enqueue_submission(sub.id)
    return {"submission_id": sub.id, "status": sub.status}


@app.get("/api/student/submissions/{submission_id}")
def api_get_submission(submission_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub = db.get(Submission, submission_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Submission not found")
    if user.role == "student" and sub.student_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied")

    et = db.get(ExamTest, sub.test_id) if sub.test_id else None
    results_visible = True if user.role in ("teacher", "admin") else (et.results_released if et else True)

    # CRITICAL SECURITY BOUNDARY: Never include hidden input/expected_output/actual_output/stderr for students!
    cases_out = []
    for cr in sub.case_results:
        item = {
            "id": cr.id,
            "is_public": cr.is_public,
            "verdict": cr.verdict,
            "duration_ms": cr.duration_ms,
        }
        if cr.is_public or user.role in ("teacher", "admin"):
            item["actual_output"] = cr.actual_output
            item["stderr"] = cr.stderr
        cases_out.append(item)

    return {
        "id": sub.id,
        "status": sub.status,
        "verdict": sub.verdict,
        "passed_count": sub.passed_count,
        "total_count": sub.total_count,
        "final_score": sub.final_score if results_visible else None,
        "teacher_feedback": sub.teacher_feedback if results_visible else "",
        "ai_status": sub.ai_status,
        "ai_assessment": sub.ai_assessment if (results_visible and (user.role != "student" or (et and et.show_ai_feedback))) else None,
        "cases": cases_out,
    }
