# Online Code Judge Platform

**Group Members:**
- **Hanzla Ahmad** — SAP ID: `61002` (GitHub: `@hanzlaahmadcheema`)
- **Bilawal Hussain** — SAP ID: `61568` (GitHub: `@bilawal-11`)

Containerized Online Code Judge Platform built for **AI-Driven Software Development (CS3883)** at Riphah International University. Teachers publish coding problems with public and hidden test cases, students solve and submit code in a split-pane browser IDE, an isolated Docker sandbox runner executes untrusted code safely, and a second-stage AI Judge evaluates code quality, complexity, and potential hard-coding.

## Supported Languages
- **Python 3.12** (`python`)
- **C** (`gcc -O2`)
- **C++17** (`g++ -O2 -std=c++17`)
- **Java 21** (`javac` / `java`)

## Quick Start (Fresh Clone)

1. **Copy environment configuration:**
   ```bash
   cp .env.example .env
   ```

2. **Build and start the entire stack:**
   ```bash
   docker compose up --build -d
   ```
   This starts:
   - `web` (`http://localhost:8000`) — FastAPI web application & REST API (`/health`)
   - `worker` — Redis-backed judging worker + AI Judge
   - `runner` — Dedicated minimal Docker sandbox execution service
   - `sandbox-base` — Prebuilt multi-language sandbox image (`codejudge-sandbox:latest`)
   - `db` — PostgreSQL 16 (`pgdata` named volume)
   - `redis` — Redis 7 submission queue
   - `mailpit` (`http://localhost:8025`) — Local SMTP mail catcher

3. **Run database migrations & seed demo data:**
   ```bash
   docker compose exec web alembic upgrade head
   docker compose exec web python -m app.seed --demo
   ```
   *(Running `python -m app.seed --demo` twice is idempotent and creates no duplicates. For essentials-only without demo data, omit `--demo`.)*

4. **Run the full automated test suite inside the container:**
   ```bash
   docker compose exec web pytest --cov=app --cov-report=term-missing
   ```

## Seeded Demo Accounts (from `.env.example`)
- **Admin** (`/admin/login`): `admin@codejudge.local` / value of `ADMIN_PASSWORD` (`ChangeMeAdmin123!` in `.env.example`)
- **Judges / Teachers** (`/login`): `judge1@codejudge.local`, `judge2@codejudge.local` / value of `DEMO_USER_PASSWORD` (`DemoPass123!`)
- **Students** (`/login`): `student1@codejudge.local` .. `student10@codejudge.local` / value of `DEMO_USER_PASSWORD` (`DemoPass123!`)
- **Ready-to-use Test Access Code:** `CS3883-MID`

## Security & Sandbox Architecture
- Every student run executes in a fresh disposable container (`--network=none`, `--read-only`, `--tmpfs /sandbox:rw,exec,nosuid,size=64m`, `--user 65534:65534`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit=32`, `--memory`, `--cpus=1.0`).
- `web` and `worker` have **zero** access to `/var/run/docker.sock`; only the isolated `runner` service controls sandbox containers.
- Hidden test inputs and expected outputs never enter the sandbox or any student API response.

## AI Provider (Groq API / Mock / Gemini)
- Configure `AI_PROVIDER=groq` and `GROQ_API_KEY=<your_key>` in `.env` (with `AI_MODEL=llama-3.3-70b-versatile`) to enable live Groq AI Judge and Test Case Assistant calls.
- Leave `AI_PROVIDER=mock` for offline deterministic evaluation and CI tests.

## PBL Reports & Verification Scripts
- [Responsible AI & Security Report](docs/RESPONSIBLE_AI_AND_SECURITY_REPORT.md)
- [AI Usage Log](docs/AI_USAGE_LOG.md)
- [Test Case Document](docs/TEST_CASE_DOCUMENT.md)
- `scripts/load_sim.py` (virtual-user concurrency & Mailpit verification)
- `scripts/fairness_eval.py` (AI Judge fairness check across languages & styles)
- `scripts/zap_scan.sh` (OWASP ZAP baseline scan)
