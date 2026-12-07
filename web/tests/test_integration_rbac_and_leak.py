from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app
from app.models import ExamTest, PlatformSettings, Problem, Submission, TestCase, User
from app.security import hash_password
from app.worker import judge_submission


def _make_client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def test_rbac_hidden_leak_and_e2e_journey(db_session):
    # Setup platform settings + initial admin
    db_session.add(PlatformSettings(id=1, enabled_languages=["python", "cpp"], max_time_limit_ms=5000, max_memory_limit_mb=256, ai_enabled=True))
    admin = User(email="admin@t.local", full_name="Admin", role="admin", password_hash=hash_password("AdminPass123!"), is_active=True, is_verified=True)
    db_session.add(admin)
    db_session.commit()

    client = _make_client(db_session)

    # 1. Admin logs in via separate /admin/login
    r = client.post("/admin/login", data={"email": "admin@t.local", "password": "AdminPass123!"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"

    # Admin creates a teacher and two students
    with patch("app.main.send_invitation_email", return_value=True):
        client.post("/admin/users", data={"full_name": "Judge One", "email": "judge@t.local", "roll_number": "F1", "role": "teacher", "password": "Pass123!"}, follow_redirects=False)
        client.post("/admin/users", data={"full_name": "Student One", "email": "s1@t.local", "roll_number": "61002", "role": "student", "password": "Pass123!"}, follow_redirects=False)
        client.post("/admin/users", data={"full_name": "Student Two", "email": "s2@t.local", "roll_number": "61568", "role": "student", "password": "Pass123!"}, follow_redirects=False)

    # 2. Teacher logs in, creates a problem with a secret hidden test case, and creates a test
    client.post("/login", data={"email": "judge@t.local", "password": "Pass123!"}, follow_redirects=False)
    # Student-role check: teacher cannot access /student? (teacher is allowed on /teacher, blocked from /admin)
    assert client.get("/admin", follow_redirects=False).status_code == 403

    HIDDEN_SECRET_IN = "SECRET_HIDDEN_INPUT_98765"
    HIDDEN_SECRET_OUT = "SECRET_HIDDEN_EXPECTED_54321"
    with patch("app.main.run_against_runner", return_value={"verdict": "OK", "stdout": "5\n", "stderr": "", "duration_ms": 10}):
        r_prob = client.post(
            "/teacher/problems",
            data={
                "title": "Echo Sum",
                "slug": "echo-sum",
                "statement": "Sum two ints",
                "difficulty": "Easy",
                "marks": "100",
                "time_limit_ms": "2000",
                "memory_limit_mb": "128",
                "reference_language": "python",
                "reference_solution": "print(5)",
                "public_input": "2 3\n",
                "public_expected": "5",
                "hidden_input": HIDDEN_SECRET_IN,
                "hidden_expected": HIDDEN_SECRET_OUT,
            },
            follow_redirects=False,
        )
    assert r_prob.status_code == 303
    prob = db_session.query(Problem).filter_by(slug="echo-sum").first()
    assert prob is not None

    client.post(
        "/teacher/tests",
        data={"title": "E2E Quiz", "access_code": "E2E-1", "duration_minutes": "60", "scoring_mode": "partial", "problem_ids": [str(prob.id)]},
        follow_redirects=False,
    )
    et = db_session.query(ExamTest).filter_by(access_code="E2E-1").first()

    # 3. Student 1 logs in, joins test, and submits wrong code
    client.post("/login", data={"email": "s1@t.local", "password": "Pass123!"}, follow_redirects=False)
    assert client.get("/admin", follow_redirects=False).status_code == 403
    assert client.get("/teacher", follow_redirects=False).status_code == 403

    r_join = client.post("/student/join", data={"access_code": "E2E-1"}, follow_redirects=False)
    assert r_join.status_code == 303

    with patch("app.main.enqueue_submission"):
        r_sub = client.post(
            "/api/student/submit",
            json={"test_id": et.id, "problem_id": prob.id, "language": "python", "source_code": "print('wrong')"},
        )
    assert r_sub.status_code == 200
    sub_id = r_sub.json()["submission_id"]

    # Judge submission with mocked runner
    with patch("app.worker.run_against_runner", return_value={"verdict": "OK", "stdout": "wrong\n", "stderr": "", "duration_ms": 12}):
        judge_submission(db_session, sub_id)

    # 4. HIDDEN TEST CASE LEAK TEST: student endpoints must NEVER expose HIDDEN_SECRET_IN or HIDDEN_SECRET_OUT
    r_api_sub = client.get(f"/api/student/submissions/{sub_id}")
    assert r_api_sub.status_code == 200
    assert HIDDEN_SECRET_IN not in r_api_sub.text
    assert HIDDEN_SECRET_OUT not in r_api_sub.text

    r_solve_page = client.get(f"/student/tests/{et.id}/solve/{prob.id}")
    assert r_solve_page.status_code == 200
    assert HIDDEN_SECRET_IN not in r_solve_page.text
    assert HIDDEN_SECRET_OUT not in r_solve_page.text

    # 5. Student 2 cannot read Student 1's submission
    client.post("/login", data={"email": "s2@t.local", "password": "Pass123!"}, follow_redirects=False)
    assert client.get(f"/api/student/submissions/{sub_id}").status_code == 403

    # 6. Teacher releases results -> student sees final score
    client.post("/login", data={"email": "judge@t.local", "password": "Pass123!"}, follow_redirects=False)
    with patch("app.main.send_results_released_email", return_value=True):
        client.post(f"/teacher/tests/{et.id}/release", follow_redirects=False)

    client.post("/login", data={"email": "s1@t.local", "password": "Pass123!"}, follow_redirects=False)
    r_released = client.get(f"/api/student/submissions/{sub_id}")
    assert r_released.json()["final_score"] is not None
    app.dependency_overrides.clear()
