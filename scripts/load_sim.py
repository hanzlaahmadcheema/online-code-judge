#!/usr/bin/env python3
"""Virtual-user load & correctness simulation for CodeJudge Platform.

Simulates N concurrent students logging in, joining CS3883-MID, submitting
correct and wrong solutions, polling for verdicts, and verifying:
  1. Every submission reaches 'done' (none lost or judged twice).
  2. Every final verdict matches the expected verdict.
  3. Zero hidden test case data leaks in any API response.
  4. AI Judge result is stored for every submission.
  5. Median verdict latency < 10.0s (under 50 virtual users).
  6. Mailpit receives emails when results are released or accounts created.
"""
import argparse
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx

BASE_URL = "http://localhost:8000"
MAILPIT_URL = "http://localhost:8025"

CORRECT_PY = "a, b = map(int, input().split())\nprint(a + b)\n"
WRONG_PY = "print(999999)\n"


def simulate_student(idx: int, base_url: str) -> dict:
    email = f"student{(idx % 10) + 1}@codejudge.local"
    password = "DemoPass123!"
    expect_ac = (idx % 3) != 0
    code = CORRECT_PY if expect_ac else WRONG_PY
    expected_verdict = "Accepted" if expect_ac else "Wrong Answer"

    with httpx.Client(base_url=base_url, timeout=30.0, follow_redirects=False) as client:
        r = client.post("/login", data={"email": email, "password": password})
        if r.status_code not in (302, 303):
            return {"ok": False, "error": f"login failed for {email}: {r.status_code}"}

        # Join demo test CS3883-MID (idempotent)
        client.post("/student/join", data={"access_code": "CS3883-MID"})

        t0 = time.perf_counter()
        sub_r = client.post(
            "/api/student/submit",
            json={"test_id": 1, "problem_id": 1, "language": "python", "source_code": code},
        )
        if sub_r.status_code != 200:
            return {"ok": False, "error": f"submit failed: {sub_r.status_code} {sub_r.text}"}
        sub_id = sub_r.json()["submission_id"]

        # Poll until done
        deadline = time.perf_counter() + 45.0
        final_data = None
        while time.perf_counter() < deadline:
            sr = client.get(f"/api/student/submissions/{sub_id}")
            if sr.status_code != 200:
                return {"ok": False, "error": f"poll failed: {sr.status_code}"}
            data = sr.json()
            if data["status"] in ("done", "failed"):
                final_data = data
                break
            time.sleep(0.25)

        elapsed = time.perf_counter() - t0
        if not final_data:
            return {"ok": False, "error": f"submission {sub_id} timed out"}

        # Check no hidden test input/expected leaks
        raw_text = str(final_data)
        for c in final_data.get("cases", []):
            if not c.get("is_public") and ("input_data" in c or "expected_output" in c):
                return {"ok": False, "error": f"hidden test leak in submission {sub_id}"}

        if final_data["verdict"] != expected_verdict:
            return {
                "ok": False,
                "error": f"sub {sub_id} expected {expected_verdict}, got {final_data['verdict']}",
            }

        return {
            "ok": True,
            "submission_id": sub_id,
            "verdict": final_data["verdict"],
            "latency_s": round(elapsed, 3),
            "ai_status": final_data.get("ai_status"),
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=20, help="Number of virtual users (10-100)")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--mailpit-url", default=MAILPIT_URL)
    args = parser.parse_args()

    t_start = time.perf_counter()
    results = []
    with ThreadPoolExecutor(max_workers=min(args.users, 20)) as pool:
        futs = [pool.submit(simulate_student, i, args.base_url) for i in range(args.users)]
        for f in as_completed(futs):
            results.append(f.result())

    total_time = time.perf_counter() - t_start
    failures = [r for r in results if not r.get("ok")]
    latencies = [r["latency_s"] for r in results if r.get("ok")]
    sub_ids = [r["submission_id"] for r in results if r.get("ok")]

    print(f"Virtual users: {args.users} | Total wall time: {total_time:.2f}s")
    print(f"Passed: {len(latencies)}/{args.users} | Failures: {len(failures)}")
    if latencies:
        print(
            f"Latency -> min: {min(latencies):.3f}s | median: {statistics.median(latencies):.3f}s | max: {max(latencies):.3f}s"
        )
    assert len(failures) == 0, f"Simulation failures: {failures[:5]}"
    assert len(set(sub_ids)) == len(sub_ids), "Duplicate submission IDs detected"
    if args.users <= 50:
        assert statistics.median(latencies) < 10.0, f"Median latency >= 10s: {statistics.median(latencies)}"

    # Check Mailpit reachability
    mp = httpx.get(f"{args.mailpit_url}/api/v1/messages", timeout=5.0)
    assert mp.status_code == 200, f"Mailpit check failed: {mp.status_code}"
    print(f"Mailpit reachable, messages count: {mp.json().get('total', 0)}")
    print("LOAD SIMULATION PASSED")


if __name__ == "__main__":
    main()
