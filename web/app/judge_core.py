from typing import Literal
from pydantic import BaseModel, Field, ValidationError


def normalize_output(text: str) -> str:
    """Normalize trailing spaces per line and trailing blank lines for fair output comparison."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def outputs_match(actual: str, expected: str, mode: str = "trimmed") -> bool:
    if mode == "exact":
        return actual == expected
    return normalize_output(actual) == normalize_output(expected)


def aggregate_verdict(case_verdicts: list[str]) -> str:
    if not case_verdicts:
        return "Internal Error"
    priority = [
        "Internal Error",
        "Compilation Error",
        "Memory Limit Exceeded",
        "Time Limit Exceeded",
        "Output Limit Exceeded",
        "Runtime Error",
        "Wrong Answer",
    ]
    for p in priority:
        if p in case_verdicts:
            return p
    if all(v == "Accepted" for v in case_verdicts):
        return "Accepted"
    return "Wrong Answer"


def compute_test_score(
    case_passed: list[bool],
    case_weights: list[float],
    max_marks: int,
    scoring_mode: str = "partial",
) -> float:
    if not case_passed:
        return 0.0
    if scoring_mode == "all_or_nothing":
        return float(max_marks) if all(case_passed) else 0.0
    total_w = sum(case_weights) if case_weights else float(len(case_passed))
    if total_w <= 0:
        return 0.0
    earned_w = sum(w for ok, w in zip(case_passed, case_weights) if ok)
    return round((earned_w / total_w) * max_marks, 2)


def combine_scores(
    test_score: float,
    ai_score: float | None,
    max_marks: int,
    test_weight: float,
    ai_weight: float,
) -> float:
    if ai_score is None or ai_weight <= 0:
        return round(test_score, 2)
    norm_ai = (ai_score / 100.0) * max_marks
    total_w = test_weight + ai_weight
    if total_w <= 0:
        return round(test_score, 2)
    combined = ((test_score * test_weight) + (norm_ai * ai_weight)) / total_w
    return round(combined, 2)


class AIJudgeResponse(BaseModel):
    assessment: Literal["likely correct", "partially correct", "likely incorrect"]
    score: float = Field(ge=0, le=100)
    reasoning: str = Field(min_length=1, max_length=1500)
    detected_issues: list[str] = Field(default_factory=list)
    time_complexity: str = Field(min_length=1, max_length=120)
    space_complexity: str = Field(min_length=1, max_length=120)
    code_quality_notes: str = Field(min_length=1, max_length=1000)
    confidence: float = Field(ge=0.0, le=1.0)
    hardcoded_or_cheating: bool = False


def validate_ai_response(raw_dict: dict) -> AIJudgeResponse:
    try:
        return AIJudgeResponse.model_validate(raw_dict)
    except ValidationError as exc:
        raise ValueError(f"Invalid AI judge JSON: {exc}") from exc


def should_flag_disagreement(verdict: str, ai: AIJudgeResponse) -> bool:
    if ai.hardcoded_or_cheating:
        return True
    if verdict == "Accepted" and (ai.assessment == "likely incorrect" or ai.score < 50):
        return True
    if verdict != "Accepted" and ai.assessment == "likely correct" and ai.score >= 85:
        return True
    return False
