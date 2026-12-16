# Responsible AI & Security Report — Online Code Judge Platform

**Course:** AI-Driven Software Development (CS3883)  
**Team:** Hanzla Ahmad (SAP ID: `61002`, `@hanzlaahmadcheema`) & Bilawal Hussain (SAP ID: `61568`, `@bilawal-11`)  
**Repository:** `https://github.com/hanzlaahmadcheema/online-code-judge`

---

## 1. Executive Summary
This report documents the responsible AI design, fairness evaluation, data-minimization controls, threat model, and container-isolation architecture of the Online Code Judge Platform. The system separates deterministic test-case execution (inside disposable, unprivileged Docker containers) from advisory LLM evaluation (**Groq API** / `llama-3.3-70b-versatile` with deterministic offline fallback), ensuring that neither student PII nor hidden test cases ever leave the trusted server boundary.

---

## 2. Privacy & Data Minimization (AI Provider Boundary)
When `AI_PROVIDER=groq` (or `gemini`) is enabled, all LLM requests are sent server-side from the `worker` or `web` service using `build_ai_judge_payload()` in `web/app/ai_judge.py`.

| Data Element | Sent to AI Provider? | Enforcement Mechanism |
| :--- | :--- | :--- |
| Student Name / Email / Roll No. | **Never** | `build_ai_judge_payload()` omits all `User` fields |
| Hidden Test Inputs & Expected Outputs | **Never** | Only `verdict`, `passed_count`, `total_count`, and `public_summary` are included |
| Problem Statement, Constraints, Notes | Yes | Required context for rubric-based grading |
| Student Source Code & Language | Yes | Treated as untrusted data inside `<student_code>` delimiters |
| API Key (`GROQ_API_KEY` / `AI_API_KEY`) | Server-side only | Read from `.env` via `pydantic-settings`; never committed to Git |

Every AI response is validated by `validate_ai_response()` (`AIJudgeResponse` Pydantic model), and the model name, prompt version (`ai_judge_v2`), and parsed/raw output are stored for teacher auditability.

---

## 3. Fairness Evaluation & Empirical Evidence
To verify that the AI Judge does not penalize valid solutions due to coding style (concise vs. verbose/commented) or programming language (Python, C++, C, Java), `scripts/fairness_eval.py` evaluates five functionally equivalent `Accepted` solutions for *Sum Two Numbers*:

| Language | Coding Style | Assessment | Score | Model |
| :--- | :--- | :--- | :--- | :--- |
| Python | Concise one-liner | `likely correct` | `95.0` | `mock-heuristic` |
| Python | Verbose + comments + helper | `likely correct` | `95.0` | `mock-heuristic` |
| C++17 | Standard `iostream` | `likely correct` | `95.0` | `mock-heuristic` |
| C | Standard `stdio.h` | `likely correct` | `95.0` | `mock-heuristic` |
| Java 21 | `Scanner` | `likely correct` | `95.0` | `mock-heuristic` |

- **Observed Spread:** `0.0` (`95.0..95.0`, `stdev = 0.00`).
- **Disagreement Safeguard:** `should_flag_disagreement()` automatically flags any submission where the AI Judge marks `hardcoded_or_cheating=True` or disagrees sharply with the execution verdict, routing it to a human teacher for final override—ensuring AI never autonomously fails a student without human review.

---

## 4. Threat Model & Sandbox Containment

| Threat | Mitigation | Verification |
| :--- | :--- | :--- |
| **Container Escape / Docker Socket Abuse** | `web` and `worker` have **no** `/var/run/docker.sock` mount; only the isolated `runner` service spawns sandboxes | Verified in `compose.yaml` |
| **Fork Bombs & Resource Exhaustion** | `--pids-limit=32`, `--cpus=1.0`, `--memory=<limit>m`, wall-clock timeout, `MAX_OUTPUT_BYTES=65536` | `test_malicious_submissions_contained` |
| **Network Exfiltration from Student Code** | `--network=none` on every sandbox container | `test_malicious_submissions_contained` |
| **Host Filesystem Tampering / Secret Read** | `--read-only`, `--tmpfs /sandbox:rw,exec,nosuid,size=64m`, `--user 65534:65534`, `--cap-drop=ALL`, `--security-opt=no-new-privileges` | `test_malicious_submissions_contained` |
| **Prompt Injection in Student Code** | `ai_judge_v2.txt` isolates student code as untrusted input; `validate_ai_response()` enforces strict JSON schema | `test_ai_judge_mocked_responses_and_injection` |
| **Hidden Test Case Leakage** | Hidden test `input_data`/`expected_output` never leave `runner` or appear in `/api/student/*` | `test_rbac_hidden_leak_and_e2e_journey` |

---

## 5. OWASP Top 10 & Security Verification
- **Broken Access Control / IDOR:** Role dependencies (`require_admin`, `require_teacher`, `require_student`) and ownership checks (`Submission.student_id == student.id`) return `403 Forbidden` on cross-role or cross-student access.
- **SQL Injection:** All database queries use SQLAlchemy 2.0 parameterized ORM statements.
- **XSS & CSRF:** Jinja2 auto-escaping, `HttpOnly` signed session cookies, and security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`).
- **Automated Baseline Scan:** `scripts/zap_scan.sh` runs OWASP ZAP (`ghcr.io/zaproxy/zaproxy:stable zap-baseline.py`) against `http://localhost:8000` and outputs `reports/zap_report.html`.
