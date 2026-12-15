"""5-question CLI quiz — required every 30 days before live trading.

P.91 — the questions live in `app.modules.executor.live_quiz` (shared with
the in-app quiz at `POST /api/live-readiness/quiz`); this script is the
terminal front-end for the same gate. Each question requires the operator to
TYPE the exact answer. A miss aborts the run with a non-zero exit and an
explanation. Five correct answers writes the quiz flag under the app's user
data dir (`paths.quiz_completed_path()`) with a UTC timestamp.

Usage:
    cd backend && ./.venv/Scripts/python.exe scripts/live_trading_quiz.py
"""
from __future__ import annotations

import sys
from datetime import UTC, datetime

from app.modules.executor.live_quiz import QUESTIONS, normalize
from app.modules.executor.live_trading_lock import LiveTradingLock, quiz_flag_file


def main() -> int:
    print("=" * 72)
    print(" LIVE TRADING QUIZ — REQUIRED EVERY 30 DAYS")
    print("=" * 72)
    print(
        "Type the exact answer (case-insensitive). All 5 must be correct.\n"
    )
    correct = 0
    for i, q in enumerate(QUESTIONS, 1):
        print(f"Q{i}. {q.q}")
        try:
            ans = input("> ")
        except KeyboardInterrupt:
            print("\n[ABORTED]")
            return 1
        if normalize(ans) != normalize(q.answer):
            print(f"[FAIL] Expected: {q.answer}")
            print(f"       Why: {q.explain}\n")
            return 1
        correct += 1
        print("[OK]\n")

    if correct == len(QUESTIONS):
        LiveTradingLock.write_quiz_completed()
        print("=" * 72)
        print(f" PASSED  ({correct}/{len(QUESTIONS)})")
        print(f" written to {quiz_flag_file()} at "
              f"{datetime.now(UTC).isoformat()}")
        print(" Quiz valid for 30 days.")
        print("=" * 72)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
