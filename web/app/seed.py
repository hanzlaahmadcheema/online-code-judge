import argparse
from datetime import datetime, timedelta, timezone
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal
from app.models import (
    ExamTest,
    PlatformSettings,
    Problem,
    Submission,
    SubmissionCaseResult,
    TestCase,
    TestEnrollment,
    TestProblem,
    User,
)
from app.security import hash_password


def _starter_templates(prompt_hint: str) -> dict:
    return {
        "python": f"# {prompt_hint}\nimport sys\n\ndef solve():\n    data = sys.stdin.read().strip().split()\n    # Write your solution\n    pass\n\nif __name__ == '__main__':\n    solve()\n",
        "c": f"// {prompt_hint}\n#include <stdio.h>\n\nint main(void) {{\n    return 0;\n}}\n",
        "cpp": f"// {prompt_hint}\n#include <iostream>\nusing namespace std;\n\nint main() {{\n    ios::sync_with_stdio(false);\n    cin.tie(nullptr);\n    return 0;\n}}\n",
        "java": f"// {prompt_hint}\nimport java.util.*;\n\npublic class Main {{\n    public static void main(String[] args) {{\n        Scanner sc = new Scanner(System.in);\n    }}\n}}\n",
    }


PROBLEMS_DATA = [
    {
        "slug": "sum-of-two-numbers",
        "title": "Sum of Two Numbers",
        "difficulty": "Easy",
        "tags": ["math", "basics"],
        "statement": "Given two integers `a` and `b`, print their sum `a + b`.",
        "input_format": "A single line containing two space-separated integers `a` and `b`.",
        "output_format": "Print a single integer: `a + b`.",
        "constraints": "-10^9 <= a, b <= 10^9",
        "reference_solution": "a, b = map(int, input().split())\nprint(a + b)\n",
        "cases": [
            ("2 3\n", "5", True),
            ("-4 10\n", "6", True),
            ("0 0\n", "0", False),
            ("-10 -20\n", "-30", False),
            ("1000000 2000000\n", "3000000", False),
            ("999 -999\n", "0", False),
            ("42 58\n", "100", False),
            ("-1000000000 1000000000\n", "0", False),
            ("12345 67890\n", "80235", False),
            ("7 -3\n", "4", False),
        ],
    },
    {
        "slug": "even-or-odd",
        "title": "Even or Odd",
        "difficulty": "Easy",
        "tags": ["conditionals", "basics"],
        "statement": "Given an integer `n`, print `EVEN` if it is even, otherwise print `ODD`.",
        "input_format": "A single integer `n`.",
        "output_format": "`EVEN` or `ODD`.",
        "constraints": "-10^9 <= n <= 10^9",
        "reference_solution": "n = int(input().strip())\nprint('EVEN' if n % 2 == 0 else 'ODD')\n",
        "cases": [
            ("4\n", "EVEN", True),
            ("7\n", "ODD", True),
            ("0\n", "EVEN", False),
            ("-2\n", "EVEN", False),
            ("-3\n", "ODD", False),
            ("1\n", "ODD", False),
            ("1000000000\n", "EVEN", False),
            ("999999999\n", "ODD", False),
            ("42\n", "EVEN", False),
            ("13\n", "ODD", False),
        ],
    },
    {
        "slug": "factorial-n",
        "title": "Factorial of N",
        "difficulty": "Easy",
        "tags": ["loops", "math"],
        "statement": "Given a non-negative integer `n`, compute `n!` (factorial of `n`).",
        "input_format": "A single integer `n`.",
        "output_format": "A single integer representing `n!`.",
        "constraints": "0 <= n <= 15",
        "reference_solution": "import math\nn = int(input().strip())\nprint(math.factorial(n))\n",
        "cases": [
            ("5\n", "120", True),
            ("0\n", "1", True),
            ("1\n", "1", False),
            ("2\n", "2", False),
            ("3\n", "6", False),
            ("4\n", "24", False),
            ("6\n", "720", False),
            ("7\n", "5040", False),
            ("10\n", "3628800", False),
            ("12\n", "479001600", False),
        ],
    },
    {
        "slug": "palindrome-string",
        "title": "Palindrome Check",
        "difficulty": "Easy",
        "tags": ["strings"],
        "statement": "Given a lowercase string `s`, print `YES` if it reads the same forwards and backwards, else `NO`.",
        "input_format": "A single string `s` without spaces.",
        "output_format": "`YES` or `NO`.",
        "constraints": "1 <= |s| <= 1000",
        "reference_solution": "s = input().strip()\nprint('YES' if s == s[::-1] else 'NO')\n",
        "cases": [
            ("racecar\n", "YES", True),
            ("hello\n", "NO", True),
            ("a\n", "YES", False),
            ("ab\n", "NO", False),
            ("abba\n", "YES", False),
            ("madam\n", "YES", False),
            ("python\n", "NO", False),
            ("level\n", "YES", False),
            ("noon\n", "YES", False),
            ("abcba\n", "YES", False),
        ],
    },
    {
        "slug": "array-maximum",
        "title": "Maximum in Array",
        "difficulty": "Easy",
        "tags": ["arrays"],
        "statement": "Given `n` integers, find and print the maximum value.",
        "input_format": "First line: integer `n`. Second line: `n` space-separated integers.",
        "output_format": "A single integer: the maximum element.",
        "constraints": "1 <= n <= 10^5",
        "reference_solution": "n = int(input())\narr = list(map(int, input().split()))\nprint(max(arr))\n",
        "cases": [
            ("5\n1 9 3 7 2\n", "9", True),
            ("3\n-5 -2 -10\n", "-2", True),
            ("1\n42\n", "42", False),
            ("4\n0 0 0 0\n", "0", False),
            ("6\n10 20 30 40 50 60\n", "60", False),
            ("6\n60 50 40 30 20 10\n", "60", False),
            ("5\n-100 0 100 -50 50\n", "100", False),
            ("2\n-1 -2\n", "-1", False),
            ("4\n7 7 7 8\n", "8", False),
            ("3\n999999 1000000 999998\n", "1000000", False),
        ],
    },
    {
        "slug": "fibonacci-number",
        "title": "Nth Fibonacci Number",
        "difficulty": "Medium",
        "tags": ["dp", "math"],
        "statement": "Given `n`, print the `n`-th Fibonacci number where `F(0)=0`, `F(1)=1`, `F(n)=F(n-1)+F(n-2)`.",
        "input_format": "A single integer `n`.",
        "output_format": "A single integer `F(n)`.",
        "constraints": "0 <= n <= 40",
        "reference_solution": "n = int(input())\na, b = 0, 1\nfor _ in range(n):\n    a, b = b, a + b\nprint(a)\n",
        "cases": [
            ("5\n", "5", True),
            ("0\n", "0", True),
            ("1\n", "1", False),
            ("2\n", "1", False),
            ("3\n", "2", False),
            ("6\n", "8", False),
            ("10\n", "55", False),
            ("15\n", "610", False),
            ("20\n", "6765", False),
            ("30\n", "832040", False),
        ],
    },
    {
        "slug": "prime-check",
        "title": "Prime Number Check",
        "difficulty": "Medium",
        "tags": ["number-theory"],
        "statement": "Given an integer `n`, print `PRIME` if `n` is prime, otherwise print `NOT PRIME`.",
        "input_format": "A single integer `n`.",
        "output_format": "`PRIME` or `NOT PRIME`.",
        "constraints": "1 <= n <= 10^9",
        "reference_solution": "n = int(input())\nif n < 2:\n    print('NOT PRIME')\nelse:\n    i = 2\n    ok = True\n    while i * i <= n:\n        if n % i == 0:\n            ok = False\n            break\n        i += 1\n    print('PRIME' if ok else 'NOT PRIME')\n",
        "cases": [
            ("7\n", "PRIME", True),
            ("12\n", "NOT PRIME", True),
            ("1\n", "NOT PRIME", False),
            ("2\n", "PRIME", False),
            ("3\n", "PRIME", False),
            ("4\n", "NOT PRIME", False),
            ("9\n", "NOT PRIME", False),
            ("97\n", "PRIME", False),
            ("100\n", "NOT PRIME", False),
            ("999983\n", "PRIME", False),
        ],
    },
    {
        "slug": "binary-search-index",
        "title": "Binary Search Index",
        "difficulty": "Medium",
        "tags": ["binary-search", "arrays"],
        "statement": "Given a sorted array of `n` distinct integers and a target `x`, print the 0-based index of `x`, or `-1` if not found.",
        "input_format": "Line 1: `n` and `x`. Line 2: `n` sorted integers.",
        "output_format": "0-based index or `-1`.",
        "constraints": "1 <= n <= 10^5",
        "reference_solution": "import bisect\nn, x = map(int, input().split())\narr = list(map(int, input().split()))\ni = bisect.bisect_left(arr, x)\nprint(i if i < n and arr[i] == x else -1)\n",
        "cases": [
            ("5 7\n1 3 5 7 9\n", "3", True),
            ("4 6\n1 3 5 7\n", "-1", True),
            ("1 10\n10\n", "0", False),
            ("1 5\n10\n", "-1", False),
            ("5 1\n1 2 3 4 5\n", "0", False),
            ("5 5\n1 2 3 4 5\n", "4", False),
            ("6 4\n1 2 4 8 16 32\n", "2", False),
            ("4 0\n-5 -2 0 3\n", "2", False),
            ("3 100\n10 20 30\n", "-1", False),
            ("4 -10\n-10 -5 0 5\n", "0", False),
        ],
    },
    {
        "slug": "count-vowels",
        "title": "Count Vowels",
        "difficulty": "Easy",
        "tags": ["strings"],
        "statement": "Given a line of text, count how many vowels (`a, e, i, o, u`, case-insensitive) appear in it.",
        "input_format": "A single line string `s`.",
        "output_format": "An integer count of vowels.",
        "constraints": "1 <= |s| <= 1000",
        "reference_solution": "s = input()\nprint(sum(1 for c in s.lower() if c in 'aeiou'))\n",
        "cases": [
            ("Hello World\n", "3", True),
            ("AEIOU\n", "5", True),
            ("bcdfg\n", "0", False),
            ("a\n", "1", False),
            ("Python Programming\n", "4", False),
            ("CodeJudge\n", "4", False),
            ("rhythm\n", "0", False),
            ("AaEeIiOoUu\n", "10", False),
            ("12345\n", "0", False),
            ("University\n", "4", False),
        ],
    },
    {
        "slug": "valid-parentheses",
        "title": "Valid Parentheses",
        "difficulty": "Medium",
        "tags": ["stack", "strings"],
        "statement": "Given a string containing `()[]{}`, determine if the brackets are balanced (`VALID` or `INVALID`).",
        "input_format": "A single string `s`.",
        "output_format": "`VALID` or `INVALID`.",
        "constraints": "1 <= |s| <= 10^4",
        "reference_solution": "s = input().strip()\npairs = {')':'(', ']':'[', '}':'{'}\nst = []\nok = True\nfor ch in s:\n    if ch in '([{':\n        st.append(ch)\n    elif ch in pairs:\n        if not st or st.pop() != pairs[ch]:\n            ok = False\n            break\nprint('VALID' if ok and not st else 'INVALID')\n",
        "cases": [
            ("()[]{}\n", "VALID", True),
            ("([)]\n", "INVALID", True),
            ("()\n", "VALID", False),
            ("(\n", "INVALID", False),
            (")\n", "INVALID", False),
            ("{[()]}\n", "VALID", False),
            ("((()))\n", "VALID", False),
            ("((()\n", "INVALID", False),
            ("[{}]()\n", "VALID", False),
            ("}{()\n", "INVALID", False),
        ],
    },
]


def seed_essentials(db: Session) -> User:
    if settings.APP_ENV == "production" and not settings.ADMIN_PASSWORD:
        raise RuntimeError("ADMIN_PASSWORD must be set in production mode.")
    admin_pw = settings.ADMIN_PASSWORD or "AdminDev!2026"

    ps = db.get(PlatformSettings, 1)
    if not ps:
        db.add(
            PlatformSettings(
                id=1,
                enabled_languages=["python", "c", "cpp", "java"],
                max_time_limit_ms=settings.MAX_TIME_LIMIT_MS,
                max_memory_limit_mb=settings.MAX_MEMORY_LIMIT_MB,
                ai_enabled=settings.AI_ENABLED,
            )
        )

    admin = db.scalar(select(User).where(User.email == settings.ADMIN_EMAIL))
    if not admin:
        admin = User(
            email=settings.ADMIN_EMAIL,
            full_name="Platform Admin",
            roll_number="ADMIN-01",
            role="admin",
            password_hash=hash_password(admin_pw),
            is_active=True,
            is_verified=True,
        )
        db.add(admin)
    db.commit()
    db.refresh(admin)
    return admin


def seed_demo(db: Session, admin: User) -> None:
    demo_pw = settings.DEMO_USER_PASSWORD or "DemoPass123!"
    demo_hash = hash_password(demo_pw)

    judges = []
    for idx in range(1, 3):
        email = f"judge{idx}@codejudge.local"
        u = db.scalar(select(User).where(User.email == email))
        if not u:
            u = User(
                email=email,
                full_name=f"Judge Instructor {idx}",
                roll_number=f"FAC-{idx:02d}",
                role="teacher",
                password_hash=demo_hash,
                is_active=True,
                is_verified=True,
            )
            db.add(u)
            db.flush()
        judges.append(u)

    students = []
    for idx in range(1, 11):
        email = f"student{idx}@codejudge.local"
        u = db.scalar(select(User).where(User.email == email))
        if not u:
            u = User(
                email=email,
                full_name=f"Demo Student {idx}",
                roll_number=f"61{idx:03d}",
                role="student",
                password_hash=demo_hash,
                is_active=True,
                is_verified=True,
            )
            db.add(u)
            db.flush()
        students.append(u)

    problems = []
    for pdata in PROBLEMS_DATA:
        prob = db.scalar(select(Problem).where(Problem.slug == pdata["slug"]))
        if not prob:
            prob = Problem(
                slug=pdata["slug"],
                title=pdata["title"],
                statement=pdata["statement"],
                input_format=pdata["input_format"],
                output_format=pdata["output_format"],
                constraints=pdata["constraints"],
                difficulty=pdata["difficulty"],
                tags=pdata["tags"],
                time_limit_ms=2000,
                memory_limit_mb=128,
                marks=100,
                starter_code=_starter_templates(pdata["title"]),
                reference_language="python",
                reference_solution=pdata["reference_solution"],
                reference_verified=True,
                marking_notes="Prefer O(N) or optimal standard library solution.",
                status="published",
                created_by_id=judges[0].id,
            )
            db.add(prob)
            db.flush()
            for inp, exp, is_pub in pdata["cases"]:
                db.add(
                    TestCase(
                        problem_id=prob.id,
                        input_data=inp,
                        expected_output=exp,
                        is_public=is_pub,
                        weight=1.0,
                        explanation="Public example" if is_pub else "",
                    )
                )
        problems.append(prob)

    now = datetime.now(timezone.utc)
    exam = db.scalar(select(ExamTest).where(ExamTest.access_code == "CS3883-MID"))
    if not exam:
        exam = ExamTest(
            title="CS3883 Mid-Term Coding Assessment",
            description="Ready-to-use seeded test with 5 algorithmic problems.",
            access_code="CS3883-MID",
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(hours=24),
            duration_minutes=90,
            allowed_languages=["python", "c", "cpp", "java"],
            scoring_mode="partial",
            best_or_last="best",
            max_submissions_per_problem=20,
            results_released=False,
            created_by_id=judges[0].id,
        )
        db.add(exam)
        db.flush()
        for i, prob in enumerate(problems[:5]):
            db.add(TestProblem(test_id=exam.id, problem_id=prob.id, order_index=i))
        for st in students[:5]:
            db.add(TestEnrollment(test_id=exam.id, student_id=st.id))

    db.commit()

    # Sample submissions (only if none exist yet)
    existing_sub = db.scalar(select(Submission.id).limit(1))
    if not existing_sub:
        samples = [
            (students[0], problems[0], "python", problems[0].reference_solution, "Accepted", 10, 10, 100.0, 95.0, 99.0, False),
            (students[1], problems[0], "python", "print(0)\n", "Wrong Answer", 1, 10, 10.0, 15.0, 11.0, False),
            (students[2], problems[1], "python", "while True:\n    pass\n", "Time Limit Exceeded", 0, 10, 0.0, 10.0, 2.0, False),
            (students[3], problems[0], "cpp", "int main() { broken_syntax }", "Compilation Error", 0, 10, 0.0, 5.0, 1.0, False),
        ]
        for st, prob, lang, code, verd, passed, tot, ts, ais, fs, flag in samples:
            sub = Submission(
                student_id=st.id,
                test_id=exam.id,
                problem_id=prob.id,
                language=lang,
                source_code=code,
                status="done",
                verdict=verd,
                passed_count=passed,
                total_count=tot,
                test_score=ts,
                ai_score=ais,
                final_score=fs,
                ai_status="done",
                ai_model="mock-heuristic",
                ai_prompt_version="ai_judge_v2",
                ai_assessment={
                    "assessment": "likely correct" if verd == "Accepted" else "likely incorrect",
                    "score": ais,
                    "reasoning": f"Seeded sample verdict: {verd}.",
                    "detected_issues": [] if verd == "Accepted" else [f"Execution verdict: {verd}"],
                    "time_complexity": "O(1)",
                    "space_complexity": "O(1)",
                    "code_quality_notes": "Seeded sample evaluation.",
                    "confidence": 0.9,
                    "hardcoded_or_cheating": False,
                },
                flagged_for_review=flag,
                judged_at=now,
            )
            db.add(sub)
        db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed CodeJudge database")
    parser.add_argument("--demo", action="store_true", help="Also seed demo judges, students, problems, test, and submissions")
    args = parser.parse_args()

    with SessionLocal() as db:
        admin = seed_essentials(db)
        if args.demo:
            seed_demo(db, admin)
        print("Seed completed successfully." + (" (with demo data)" if args.demo else " (essentials only)"))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Seed failed: {exc}", file=sys.stderr)
        sys.exit(1)
