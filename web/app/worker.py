from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import threading
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai_judge import (
    PROMPT_VERSION_JUDGE,
    build_ai_judge_payload,
    evaluate_with_ai,
)
from app.config import settings
from app.db import SessionLocal
from app.judge_core import (
    aggregate_verdict,
    combine_scores,
    compute_test_score,
    outputs_match,
    should_flag_disagreement,
)
from app.models import ExamTest, Problem, Submission, SubmissionCaseResult, TestCase
from app.queue import dequeue_submission

logging.basicConfig(level=logging.INFO, format="%(asctime)s [worker] %(levelname)s %(message)s")
logger = logging.getLogger("worker")


def run_against_runner(
    language: str,
    source_code: str,
    stdin_data: str,
    time_limit_ms: int,
    memory_limit_mb: int,
) -> dict:
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            f"{settings.RUNNER_URL}/run",
            json={
                "language": language,
                "source_code": source_code,
                "stdin_data": stdin_data,
                "time_limit_ms": time_limit_ms,
                "memory_limit_mb": memory_limit_mb,
                "max_output_bytes": settings.MAX_OUTPUT_BYTES,
            },
        )
        resp.raise_for_status()
        return resp.json()


def judge_submission(db: Session, submission_id: int) -> Submission | None:
    sub = db.get(Submission, submission_id)
    if not sub:
        return None

    problem = db.get(Problem, sub.problem_id)
    if not problem:
        sub.status = "failed"
        sub.verdict = "Internal Error"
        db.commit()
        return sub

    sub.status = "running"
    db.commit()

    # Clear any prior case results on rejudge
    for old in list(sub.case_results):
        db.delete(old)
    db.commit()

    cases = db.scalars(
        select(TestCase).where(TestCase.problem_id == problem.id).order_by(TestCase.id)
    ).all()

    case_verdicts: list[str] = []
    case_passed: list[bool] = []
    case_weights: list[float] = []
    public_lines: list[str] = []

    if not problem.stop_on_first_failure and len(cases) > 1:
        def _exec_case(tc):
            try:
                return tc, run_against_runner(
                    language=sub.language,
                    source_code=sub.source_code,
                    stdin_data=tc.input_data,
                    time_limit_ms=problem.time_limit_ms,
                    memory_limit_mb=problem.memory_limit_mb,
                )
            except Exception as exc:
                logger.error("Runner error on submission %s tc %s: %s", sub.id, tc.id, exc)
                return tc, {"verdict": "Internal Error", "stdout": "", "stderr": str(exc), "duration_ms": 0}

        with ThreadPoolExecutor(max_workers=min(2, len(cases))) as tc_pool:
            raw_results = list(tc_pool.map(_exec_case, cases))
    else:
        raw_results = []
        for tc in cases:
            try:
                res = run_against_runner(
                    language=sub.language,
                    source_code=sub.source_code,
                    stdin_data=tc.input_data,
                    time_limit_ms=problem.time_limit_ms,
                    memory_limit_mb=problem.memory_limit_mb,
                )
            except Exception as exc:
                logger.error("Runner error on submission %s tc %s: %s", sub.id, tc.id, exc)
                res = {"verdict": "Internal Error", "stdout": "", "stderr": str(exc), "duration_ms": 0}
            raw_results.append((tc, res))
            if problem.stop_on_first_failure and res["verdict"] != "OK":
                break
            if res["verdict"] == "Compilation Error":
                break

    for tc, res in raw_results:
        if res["verdict"] == "OK":
            matched = outputs_match(res["stdout"], tc.expected_output)
            tc_verdict = "Accepted" if matched else "Wrong Answer"
        else:
            tc_verdict = res["verdict"]

        passed = tc_verdict == "Accepted"
        case_verdicts.append(tc_verdict)
        case_passed.append(passed)
        case_weights.append(tc.weight)

        if tc.is_public:
            public_lines.append(f"Public case #{tc.id}: {tc_verdict}")

        # Never leak hidden expected output in stored actual_output/stderr; actual_output is only shown to staff or on public cases
        db.add(
            SubmissionCaseResult(
                submission_id=sub.id,
                test_case_id=tc.id,
                is_public=tc.is_public,
                verdict=tc_verdict,
                duration_ms=int(res.get("duration_ms", 0)),
                actual_output=(res.get("stdout", "")[:2000] if tc.is_public else ""),
                stderr=(res.get("stderr", "")[:1000] if tc.is_public or tc_verdict == "Compilation Error" else ""),
            )
        )

    overall_verdict = aggregate_verdict(case_verdicts)
    scoring_mode = "partial"
    if sub.test_id:
        et = db.get(ExamTest, sub.test_id)
        if et:
            scoring_mode = et.scoring_mode

    test_score = compute_test_score(case_passed, case_weights, problem.marks, scoring_mode=scoring_mode)

    sub.verdict = overall_verdict
    sub.passed_count = sum(1 for p in case_passed if p)
    sub.total_count = len(cases)
    sub.test_score = test_score

    # Stage 2: AI Judge (never receives hidden test cases or student PII)
    ai_payload = build_ai_judge_payload(
        problem_title=problem.title,
        problem_statement=problem.statement,
        constraints=problem.constraints,
        marking_notes=problem.marking_notes,
        language=sub.language,
        student_code=sub.source_code,
        verdict=overall_verdict,
        passed_count=sub.passed_count,
        total_count=sub.total_count,
        public_summary="; ".join(public_lines) or "No public cases",
    )
    ai_status, ai_parsed, ai_model = evaluate_with_ai(ai_payload)
    sub.ai_status = ai_status
    sub.ai_model = ai_model
    sub.ai_prompt_version = PROMPT_VERSION_JUDGE

    if ai_parsed is not None:
        sub.ai_score = ai_parsed.score
        sub.ai_assessment = ai_parsed.model_dump()
        sub.flagged_for_review = should_flag_disagreement(overall_verdict, ai_parsed)
        sub.final_score = combine_scores(
            test_score, ai_parsed.score, problem.marks, problem.test_weight, problem.ai_weight
        )
    else:
        sub.ai_score = None
        sub.ai_assessment = None
        sub.flagged_for_review = ai_status == "unavailable"
        sub.final_score = test_score

    sub.status = "done"
    sub.judged_at = datetime.now(timezone.utc)
    db.commit()
    logger.info("Judged submission %s -> %s (%s/%s)", sub.id, sub.verdict, sub.passed_count, sub.total_count)
    return sub


def recover_pending_jobs(db: Session) -> None:
    pending = db.scalars(
        select(Submission.id).where(Submission.status == "queued").order_by(Submission.id).limit(10)
    ).all()
    for sid in pending:
        judge_submission(db, sid)


def _worker_loop(worker_idx: int) -> None:
    logger.info("Worker thread %s started; polling queue...", worker_idx)
    while True:
        try:
            sid = dequeue_submission(timeout=2)
            with SessionLocal() as db:
                if sid is not None:
                    judge_submission(db, sid)
                elif worker_idx == 0:
                    recover_pending_jobs(db)
        except Exception as exc:
            logger.exception("Worker thread %s error: %s", worker_idx, exc)
            time.sleep(2)


def main() -> None:
    concurrency = max(1, settings.WORKER_CONCURRENCY)
    logger.info("Starting %s worker thread(s)...", concurrency)
    threads = [threading.Thread(target=_worker_loop, args=(i,), daemon=True) for i in range(concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
