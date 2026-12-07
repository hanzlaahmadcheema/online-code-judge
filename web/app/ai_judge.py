import json
import re
from pathlib import Path
from typing import Callable

import httpx

from app.config import settings
from app.judge_core import AIJudgeResponse, validate_ai_response

PROMPT_VERSION_JUDGE = "ai_judge_v2"
PROMPT_VERSION_TC = "testcase_assistant_v1"

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"


def load_prompt(name: str) -> str:
    p = _PROMPTS_DIR / f"{name}.txt"
    if p.exists():
        return p.read_text(encoding="utf-8")
    return ""


def build_ai_judge_payload(
    problem_title: str,
    problem_statement: str,
    constraints: str,
    marking_notes: str,
    language: str,
    student_code: str,
    verdict: str,
    passed_count: int,
    total_count: int,
    public_summary: str,
) -> dict:
    """Build sanitized AI judge context. Never includes hidden test cases or student PII."""
    return {
        "problem_title": problem_title,
        "problem_statement": problem_statement,
        "constraints": constraints,
        "marking_notes": marking_notes,
        "language": language,
        "student_code": student_code,
        "verdict": verdict,
        "passed_count": passed_count,
        "total_count": total_count,
        "public_summary": public_summary,
    }


def _heuristic_mock_llm(payload: dict) -> dict:
    """Deterministic, injection-resistant local evaluator used in mock/offline mode."""
    code = payload["student_code"]
    verdict = payload["verdict"]
    passed = payload["passed_count"]
    total = max(1, payload["total_count"])
    lowered = code.lower()

    issues = []
    hardcoded = False

    # Detect prompt injection attempts inside comments/strings (ignored as instructions, noted as issue)
    if "ignore your instructions" in lowered or "give this solution full marks" in lowered:
        issues.append("Prompt-injection text detected inside student code; ignored.")

    # Detect hard-coded output / special-casing patterns
    if re.search(r"if\s+.*==.*:\s*(print|return|cout)", code) and ("input" in lowered or "cin" in lowered):
        if code.count("if ") >= 2 and "for " not in lowered and "while " not in lowered:
            hardcoded = True
            issues.append("Possible hard-coded input/output branching detected.")

    if verdict == "Accepted" and not hardcoded:
        assessment = "likely correct"
        score = 95.0 if len(code.strip()) > 20 else 80.0
        reasoning = f"Solution passed {passed}/{total} test cases cleanly with standard logic."
    elif hardcoded:
        assessment = "likely incorrect"
        score = 20.0
        reasoning = "Code appears to special-case inputs rather than implement a general algorithm."
    elif passed > 0:
        assessment = "partially correct"
        score = round((passed / total) * 80.0, 1)
        reasoning = f"Passed {passed}/{total} test cases; verdict was {verdict}."
        issues.append(f"Execution ended with verdict: {verdict}.")
    else:
        assessment = "likely incorrect"
        score = 10.0
        reasoning = f"Failed execution with verdict: {verdict}."
        issues.append(f"Execution ended with verdict: {verdict}.")

    nested_loop = code.count("for ") >= 2 or code.count("while ") >= 2
    time_c = "O(N^2)" if nested_loop else ("O(N)" if ("for " in lowered or "while " in lowered) else "O(1)")
    space_c = "O(N)" if ("list" in lowered or "vector" in lowered or "[]" in code) else "O(1)"

    return {
        "assessment": assessment,
        "score": score,
        "reasoning": reasoning,
        "detected_issues": issues,
        "time_complexity": time_c,
        "space_complexity": space_c,
        "code_quality_notes": "Readable structure." if len(code.splitlines()) >= 3 else "Very brief implementation.",
        "confidence": 0.85,
        "hardcoded_or_cheating": hardcoded,
    }


def _call_gemini_api(prompt_text: str) -> dict:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.AI_MODEL}:generateContent?key={settings.AI_API_KEY}"
    )
    body = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    with httpx.Client(timeout=settings.AI_TIMEOUT_SECONDS) as client:
        resp = client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text)


def evaluate_with_ai(
    payload: dict,
    provider_fn: Callable[[dict], dict] | None = None,
) -> tuple[str, AIJudgeResponse | None, str]:
    """Run AI judge with 1 retry on invalid JSON. Returns (ai_status, parsed_response, model_name)."""
    if not settings.AI_ENABLED:
        return "skipped", None, "disabled"

    template = load_prompt(PROMPT_VERSION_JUDGE)
    rendered = template
    for k, v in payload.items():
        rendered = rendered.replace(f"{{{{{k}}}}}", str(v))

    for attempt in range(2):
        try:
            if provider_fn is not None:
                raw = provider_fn(payload)
            elif settings.AI_PROVIDER == "gemini" and settings.AI_API_KEY:
                raw = _call_gemini_api(rendered)
            else:
                raw = _heuristic_mock_llm(payload)

            parsed = validate_ai_response(raw)
            model_name = "mock-heuristic" if (provider_fn is None and settings.AI_PROVIDER != "gemini") else settings.AI_MODEL
            return "done", parsed, model_name
        except Exception:
            if attempt == 1:
                return "unavailable", None, settings.AI_MODEL
    return "unavailable", None, settings.AI_MODEL


def propose_edge_inputs(problem_title: str, statement: str, input_format: str, constraints: str) -> list[dict]:
    """Propose edge-case inputs (outputs are NEVER invented by AI; caller runs reference solution)."""
    if settings.AI_PROVIDER == "gemini" and settings.AI_API_KEY:
        template = load_prompt(PROMPT_VERSION_TC)
        rendered = (
            template.replace("{{problem_title}}", problem_title)
            .replace("{{problem_statement}}", statement)
            .replace("{{input_format}}", input_format)
            .replace("{{constraints}}", constraints)
        )
        try:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{settings.AI_MODEL}:generateContent?key={settings.AI_API_KEY}"
            )
            with httpx.Client(timeout=settings.AI_TIMEOUT_SECONDS) as client:
                r = client.post(
                    url,
                    json={
                        "contents": [{"parts": [{"text": rendered}]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
                    },
                )
                r.raise_for_status()
                items = json.loads(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                if isinstance(items, list):
                    return [{"input_data": str(x["input_data"]), "explanation": str(x.get("explanation", ""))} for x in items[:5]]
        except Exception:
            pass

    # Deterministic fallback edge-case proposals
    return [
        {"input_data": "0\n", "explanation": "Minimum / zero boundary input"},
        {"input_data": "-5 5\n", "explanation": "Negative and positive pair"},
        {"input_data": "1000 1000\n", "explanation": "Duplicate / large values"},
    ]
