# Test Case Document — Online Code Judge Platform (PBL)

**Course:** AI-Driven Software Development (CS3883)  
**Team:** Hanzla Ahmad (SAP ID: `61002`, `@hanzlaahmadcheema`) & Bilawal Hussain (SAP ID: `61568`, `@bilawal-11`)

## 1. Automated Test Suites (`web/tests/`)

| Suite File | Scope | Key Assertions |
| :--- | :--- | :--- |
| `test_unit_judge.py` | Core judging, scoring, AI Judge (mock + Groq), Email service | Output trimming/exact match; verdict priority aggregation; partial & all-or-nothing weights; Groq JSON response, 429 fallback, malformed JSON retry, prompt-injection resistance; fake SMTP transport & failure logging |
| `test_integration_rbac_and_leak.py` | API/RBAC, hidden test isolation, E2E student flow | Student blocked (403) from `/admin`, `/teacher`, and other students' submissions; hidden test `input_data`/`expected_output` never present in student HTML/API responses |
| `test_sandbox_and_seed.py` | Seeding idempotency, Docker sandbox verdicts, malicious code | Idempotent `seed_essentials` + `seed_demo` (10+ problems, 100+ test cases); Python & C++ `OK`, `Compilation Error`, `Runtime Error`, `Time Limit Exceeded`, `Memory Limit Exceeded`, `Output Limit Exceeded`; fork bomb, network call, `/etc/shadow` read all contained |
| `test_pbl_features.py` | Admin CSV bulk import, Teacher CSV export, AI Test Case Assistant, user lifecycle | Student blocked (403) from CSV import/export; duplicate emails skipped on CSV import; Runner Health badge rendered; CSV export headers & content verified; AI edge-case proposals verified |

## 2. Virtual-User Load & Correctness Simulation (`scripts/load_sim.py`)
- Simulates concurrent students logging in, joining `CS3883-MID`, submitting `Accepted` and `Wrong Answer` Python solutions, and polling `/api/student/submissions/{id}`.
- Verifies: zero lost/duplicate submissions, 100% verdict accuracy, zero hidden test leaks, AI Judge result stored, median verdict latency `< 10.0s` (under 50 virtual users), and Mailpit reachability.

## 3. Fairness & Security Verification (`scripts/fairness_eval.py`, `scripts/zap_scan.sh`)
- `fairness_eval.py` evaluates equivalent correct solutions across Python (concise vs. verbose/commented), C++, C, and Java to measure score spread and agreement with execution verdicts.
- `zap_scan.sh` runs OWASP ZAP baseline scan (`ghcr.io/zaproxy/zaproxy:stable`) against `http://localhost:8000`.
