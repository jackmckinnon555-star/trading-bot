"""P.91 — the live-trading quiz questions (gate 4 of the LiveTradingLock).

Single source of truth for BOTH the in-app quiz (`/api/live-readiness/quiz`)
and the CLI (`scripts/live_trading_quiz.py`). Five questions; the operator
must TYPE every answer exactly (case-/space-insensitive). Passing writes the
quiz flag under `paths.user_data_dir()`, valid for 30 days.

The `answer` fields are NOT sent with the questions — the API returns
only `id`/`q`, and grading happens server-side (a wrong answer's
explanation may restate the correct value, as the CLI always did).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class QuizQuestion:
    id: str
    q: str
    answer: str
    explain: str
    # P.107 — the SHAPE of the answer, never the answer. `normalize`
    # only lowercases and strips spaces, so the grader is an exact
    # match: "1" fails for "1%", "3:55pm" fails for "15:55", "5%"
    # fails for "-5%". An operator who knows the material could fail
    # repeatedly on formatting alone, on a gate that blocks real
    # money, with no feedback at all. Safe to send: it describes the
    # format, not the value.
    hint: str = ""


QUESTIONS: tuple[QuizQuestion, ...] = (
    QuizQuestion(
        id="risk_per_trade",
        q="What % of equity does the bot risk per trade by default?",
        answer="1%",
        explain="The fixed-fractional cap is 1.0% per trade (live launch ramps from 0.25%).",
        hint="a percentage with the % sign, e.g. 2%",
    ),
    QuizQuestion(
        id="eod_flatten",
        q="At what local time is the EOD force-close cron scheduled (ET, HH:MM)?",
        answer="15:55",
        explain="Force close at 15:55 ET to flush positions before the closing auction.",
        hint="24-hour HH:MM, e.g. 09:30",
    ),
    QuizQuestion(
        id="optimizer_freeze",
        q="After how many consecutive optimizer rejections does the 10-rejection guardrail freeze the optimizer?",
        answer="10",
        explain="The 10-rejection counter halts the sweep + holds the current ATR config in place.",
        hint="a whole number, e.g. 7",
    ),
    QuizQuestion(
        id="past_performance",
        q="Past performance is _____ indicative of future results.",
        answer="not",
        explain="Standard SEC-compliant disclaimer language.",
        hint="a single word",
    ),
    QuizQuestion(
        id="flatten_tier",
        q="At what daily-loss percent does the breaker FLATTEN ALL positions and cancel all orders?",
        answer="-5%",
        explain="5-tier shutdown: -2% warn, -3% pause, -5% flatten + cancel, -7% kill 24h, -10% kill 7d.",
        hint="a signed percentage with the % sign, e.g. -3%",
    ),
)


def normalize(s: str) -> str:
    return (s or "").strip().lower().replace(" ", "")


def public_questions() -> list[dict[str, str]]:
    """Questions WITHOUT answers (safe to send to the browser)."""
    return [{"id": q.id, "q": q.q, "hint": q.hint} for q in QUESTIONS]


def grade(answers: dict[str, str]) -> tuple[bool, list[dict[str, object]]]:
    """Grade a `{question_id: typed_answer}` map.

    Returns `(passed, per_question)` where per_question carries
    `{id, correct}` for every question and — ONLY for wrong answers — the
    `explain` text. The explanation is the LEARNING material (it may
    restate the correct value, exactly like the CLI quiz always did): the
    gate is a comprehension check that the operator has read the safety
    numbers, not a secret to be guarded — the flag still requires ALL
    five typed correctly in ONE submission."""
    out: list[dict[str, object]] = []
    all_ok = True
    for q in QUESTIONS:
        typed = str(answers.get(q.id, "") or "")
        ok = normalize(typed) == normalize(q.answer)
        row: dict[str, object] = {"id": q.id, "correct": ok}
        if not ok:
            all_ok = False
            row["explain"] = q.explain
        out.append(row)
    return all_ok, out
