"""P.58.A — bracket side-enforcement + price-aware rounding.

Pins the fix for the ~50 Alpaca rejects/day (error 42210000): wrong-side
stops on ≥$1 names + 2-dp rounding crossing the $0.01 margin on sub-$1
names. Every output must satisfy Alpaca's rule: BUY → stop ≤ entry-0.01
AND target ≥ entry+0.01; SELL → stop ≥ entry+0.01 AND target ≤ entry-0.01.
"""
from __future__ import annotations


from app.modules.risk.bracket_guard import enforce_bracket_sides, round_price

MARGIN = 0.01


def _valid_buy(e, lv):
    assert lv.stop <= e - MARGIN, (lv.stop, e)
    assert lv.target >= e + MARGIN, (lv.target, e)


def _valid_sell(e, lv):
    assert lv.stop >= e + MARGIN, (lv.stop, e)
    assert lv.target <= e - MARGIN, (lv.target, e)


def test_round_price_sub_dollar_uses_4dp():
    # The PRPL bug: a valid stop of 0.4192 must NOT round up to 0.42
    # (which is > base-0.01 = 0.4199 → Alpaca reject).
    assert round_price(0.4192) == 0.4192
    assert round_price(582.537) == 582.54  # ≥$1 keeps 2 dp


def test_buy_wrong_side_stop_is_repaired_below_entry():
    # META-style: a BUY whose stop sits AT/ABOVE entry → repaired below.
    lv = enforce_bracket_sides("BUY", 582.54, stop=585.0, target=600.0)
    assert "stop" in lv.repaired
    _valid_buy(582.54, lv)


def test_buy_good_levels_pass_through_unrepaired():
    lv = enforce_bracket_sides("BUY", 100.0, stop=98.0, target=104.0)
    assert lv.repaired == []
    assert lv.stop == 98.0 and lv.target == 104.0
    _valid_buy(100.0, lv)


def test_sub_dollar_stop_stays_valid_after_rounding():
    # PRPL @ 0.4299 with a tier-guardrail stop ~2.5% below → must end up
    # ≤ 0.4199, not rounded up to 0.42.
    lv = enforce_bracket_sides("BUY", 0.4299, stop=0.4192, target=0.45)
    _valid_buy(0.4299, lv)
    assert lv.stop <= 0.4199


def test_sell_short_levels_enforced_above_below():
    lv = enforce_bracket_sides("SELL", 50.0, stop=48.0, target=52.0)
    # 48 is below entry (wrong for a short stop) → repaired above; 52 is
    # above entry (wrong for a short target) → repaired below.
    assert "stop" in lv.repaired and "target" in lv.repaired
    _valid_sell(50.0, lv)


def test_sell_correct_levels_pass_through():
    lv = enforce_bracket_sides("SELL", 50.0, stop=52.0, target=48.0)
    assert lv.repaired == []
    _valid_sell(50.0, lv)


def test_missing_levels_are_filled():
    lv = enforce_bracket_sides("BUY", 100.0, stop=None, target=None)
    assert "stop" in lv.repaired and "target" in lv.repaired
    _valid_buy(100.0, lv)


def test_stop_limit_matches_repaired_stop_side():
    lv = enforce_bracket_sides("BUY", 100.0, stop=101.0, target=104.0)
    # repaired stop is below entry; the stop-limit sits just below the stop.
    assert lv.stop_limit < lv.stop
    lv2 = enforce_bracket_sides("SELL", 100.0, stop=99.0, target=96.0)
    assert lv2.stop_limit > lv2.stop


def test_caller_stop_limit_honored_when_stop_not_repaired():
    lv = enforce_bracket_sides(
        "BUY", 100.0, stop=98.0, target=104.0, stop_limit=97.5
    )
    assert lv.repaired == []
    assert lv.stop_limit == 97.5
