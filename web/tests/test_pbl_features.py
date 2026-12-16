import io

from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models import ExamTest, Problem, Submission, TestCase, User
from app.seed import seed_demo, seed_essentials


def _make_client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def _login(client, email: str, password: str, path: str = "/login"):
    resp = client.post(path, data={"email": email, "password": password}, follow_redirects=False)
    assert resp.status_code in (302, 303)
    return resp


def test_admin_csv_bulk_import_and_rbac(db_session):
    client = _make_client(db_session)
    admin = seed_essentials(db_session)
    seed_demo(db_session, admin)

    # Student cannot import CSV
    _login(client, "student1@codejudge.local", "DemoPass123!")
    r_forbidden = client.post(
        "/admin/users/import-csv",
        files={"csv_file": ("users.csv", io.BytesIO(b"full_name,email,role\nX,x@test.local,student\n"), "text/csv")},
    )
    assert r_forbidden.status_code == 403

    # Admin imports CSV with 2 new users + 1 duplicate
    _login(client, admin.email, "ChangeMeAdmin123!", path="/admin/login")
    csv_payload = (
        "full_name,email,role,roll_number,password\n"
        "Bulk Student One,bulk1@codejudge.local,student,61991,Pass1234!\n"
        "Bulk Teacher One,bulkteach@codejudge.local,teacher,FAC-99,Pass1234!\n"
        "Duplicate Student,student1@codejudge.local,student,61001,Pass1234!\n"
    ).encode("utf-8")

    r_ok = client.post(
        "/admin/users/import-csv",
        files={"csv_file": ("users.csv", io.BytesIO(csv_payload), "text/csv")},
        follow_redirects=False,
    )
    assert r_ok.status_code in (302, 303)

    assert db_session.query(User).filter(User.email == "bulk1@codejudge.local").count() == 1
    assert db_session.query(User).filter(User.email == "bulkteach@codejudge.local").count() == 1
    assert db_session.query(User).filter(User.email == "student1@codejudge.local").count() == 1

    # Admin dashboard renders Runner Health badge
    dash = client.get("/admin")
    assert dash.status_code == 200
    assert "Runner Health" in dash.text


def test_teacher_csv_export_and_ai_suggest_cases(db_session):
    client = _make_client(db_session)
    admin = seed_essentials(db_session)
    seed_demo(db_session, admin)

    exam = db_session.query(ExamTest).first()
    problem = db_session.query(Problem).first()
    assert exam is not None and problem is not None

    # Student cannot export CSV
    _login(client, "student1@codejudge.local", "DemoPass123!")
    assert client.get(f"/teacher/tests/{exam.id}/export-csv").status_code == 403

    # Teacher can export CSV
    _login(client, "judge1@codejudge.local", "DemoPass123!")
    csv_resp = client.get(f"/teacher/tests/{exam.id}/export-csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    assert "submission_id,student_id,student_name" in csv_resp.text

    # Teacher can invoke AI Test Case Assistant on a problem
    ai_resp = client.post(f"/teacher/problems/{problem.id}/ai-suggest-cases")
    assert ai_resp.status_code == 200
    assert "AI Proposed Edge-Case Inputs" in ai_resp.text or problem.title in ai_resp.text


def test_admin_settings_and_user_lifecycle(db_session):
    client = _make_client(db_session)
    admin = seed_essentials(db_session)
    _login(client, admin.email, "ChangeMeAdmin123!", path="/admin/login")

    r_set = client.post(
        "/admin/settings",
        data={"max_time_limit_ms": "4000", "max_memory_limit_mb": "256", "ai_enabled": "on"},
        follow_redirects=False,
    )
    assert r_set.status_code in (302, 303)

    # Create, toggle, delete a user
    r_create = client.post(
        "/admin/users",
        data={
            "full_name": "Temp User",
            "email": "tempuser@codejudge.local",
            "roll_number": "99999",
            "role": "student",
            "password": "TempPass123!",
        },
        follow_redirects=False,
    )
    assert r_create.status_code in (302, 303)
    temp_u = db_session.query(User).filter(User.email == "tempuser@codejudge.local").first()
    assert temp_u is not None

    client.post(f"/admin/users/{temp_u.id}/toggle", follow_redirects=False)
    db_session.refresh(temp_u)
    assert temp_u.is_active is False

    client.post(f"/admin/users/{temp_u.id}/delete", follow_redirects=False)
    assert db_session.query(User).filter(User.email == "tempuser@codejudge.local").first() is None
