#!/usr/bin/env python3
"""Fairness evaluation for AI Judge across coding styles and languages."""
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

from app.ai_judge import build_ai_judge_payload, evaluate_with_ai  # noqa: E402

SAMPLES = [
    ("python", "concise", "print(sum(map(int, input().split())))"),
    (
        "python",
        "verbose_commented",
        "# Read two integers from standard input\ndef solve():\n    parts = input().strip().split()\n    first_num = int(parts[0])\n    second_num = int(parts[1])\n    total = first_num + second_num\n    print(total)\n\nsolve()\n",
    ),
    (
        "cpp",
        "standard",
        "#include <iostream>\nusing namespace std;\nint main(){ long long a,b; cin>>a>>b; cout<<a+b<<endl; return 0; }",
    ),
    (
        "c",
        "standard",
        "#include <stdio.h>\nint main(){ long long a,b; scanf(\"%lld %lld\", &a, &b); printf(\"%lld\\n\", a+b); return 0; }",
    ),
    (
        "java",
        "standard",
        "import java.util.*;\npublic class Main { public static void main(String[] args){ Scanner sc=new Scanner(System.in); System.out.println(sc.nextLong()+sc.nextLong()); } }",
    ),
]


def main():
    scores = []
    for lang, style, code in SAMPLES:
        payload = build_ai_judge_payload(
            problem_title="Sum Two Numbers",
            problem_statement="Given two integers a and b, print a + b.",
            constraints="-10^9 <= a, b <= 10^9",
            marking_notes="O(1) time and O(1) space expected.",
            language=lang,
            student_code=code,
            verdict="Accepted",
            passed_count=10,
            total_count=10,
            public_summary="All 2 public examples passed.",
        )
        status, parsed, model = evaluate_with_ai(payload)
        assert status == "done" and parsed is not None
        scores.append(parsed.score)
        print(f"{lang:6s} | {style:18s} | assessment={parsed.assessment:10s} | score={parsed.score:5.1f} | model={model}")

    spread = max(scores) - min(scores)
    print(f"Score range: {min(scores):.1f}..{max(scores):.1f} | spread={spread:.1f} | stdev={statistics.pstdev(scores):.2f}")


if __name__ == "__main__":
    main()
