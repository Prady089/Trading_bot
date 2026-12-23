"""Option pricing, expiries, spread payoffs and margin."""
import math
from datetime import date, datetime, timedelta

import pytest

from app.config import IST, UNDERLYINGS
from app.derivatives import pricing
from app.derivatives.pricing import next_expiry, option_price, years_to
from app.data.option_chain import OptionChainFeed, parse_chain
from app.derivatives.structures import SPECS, Leg, apply_chain, describe, make_quote, payoff_profile, priced_by

NOW = datetime(2026, 1, 5, 11, 0, tzinfo=IST)   # Monday


def test_black_scholes_reference_values_and_parity():
    # Textbook case with r=0: S=K=100, 1 year, 20% vol -> 7.9656
    assert option_price("CE", 100, 100, 1, 0.2) == pytest.approx(7.9656, abs=1e-3)
    c, p = (option_price(k, 25_000, 25_200, 0.02, 0.13) for k in ("CE", "PE"))
    assert c - p == pytest.approx(25_000 - 25_200)
    assert option_price("PE", 90, 100, 0, 0.2) == 10 and option_price("CE", 90, 100, 0, 0.2) == 0


NSE_TABLE = """📊 Option Chain: NIFTY | Spot: ₹25,526.00
📅 Expiry: 2026-12-29
⏰ Last Updated: 23-Dec-2026 15:45:00

OI        Chg OI    Volume   IV%     LTP  |          |  LTP     IV%    Volume   Chg OI      OI
---------------------------------------------------------------------------------------------------------
  40.5 K  +21.3 K  24.58 L   10.1   166.00 |   25450 | 101.80   10.1   23.01 L  +30.8 K  50.1 K
  35.7 K     -361  11.90 L    9.8    71.25 |→  25650 | 206.50   9.8    0        +2.0 K   7.5 K
  1.18 L  +10.5 K  14.93 L    9.7 1,032.25 |   25800 | 317.95   -      81.9 K   -4.5 K   53.9 K
"""


def test_nse_chain_is_parsed_and_untraded_strikes_skipped():
    c = parse_chain(NSE_TABLE, "NIFTY")
    assert (c.spot, c.expiry, c.ts) == (25_526.0, date(2026, 12, 29), datetime(2026, 12, 23, 15, 45, tzinfo=IST))
    assert c.prices == {("CE", 25_450): 166.0, ("PE", 25_450): 101.8, ("CE", 25_650): 71.25,   # 25650 PE: volume 0
                        ("CE", 25_800): 1032.25, ("PE", 25_800): 317.95}
    for bad in ("", "No strikes found", NSE_TABLE.replace("Last Updated", "x"), NSE_TABLE.split("OI   ")[0]):
        with pytest.raises(ValueError):
            parse_chain(bad, "NIFTY")


def test_real_prices_are_matched_exactly_and_never_mixed():
    c = parse_chain(NSE_TABLE, "NIFTY")
    leg = lambda kind, strike, side=1, exp="2026-12-29": Leg(kind, side, strike, exp)
    legs = [leg("PE", 25_450.0, -1), leg("CE", 25_450.0)]
    assert apply_chain(legs, c) and priced_by(legs) == "nse"
    assert [round(l.price("NIFTY", c.spot, 13, c.ts), 2) for l in legs] == [101.8, 166.0]   # VIX no longer matters
    assert legs[1].price("NIFTY", c.spot + 50, 13, c.ts) > 166                               # still follows the index
    for other in (leg("CE", 25_000.0), leg("PE", 25_650.0), leg("CE", 25_450.0, 1, "2027-01-05")):
        mixed = [leg("CE", 25_450.0), other]
        assert not apply_chain(mixed, c) and priced_by(mixed) == "estimate"
    assert not apply_chain([Leg("FUT", 1)], c) and priced_by([Leg("FUT", 1)]) == "index"


def test_chain_feed_keeps_last_good_copy_and_rejects_wrong_expiry():
    class Client:
        text = NSE_TABLE

        def call(self, tool, args, timeout):
            if args["symbol"] == "BANKNIFTY":
                raise TimeoutError("slow")
            assert args["expiry"] == "2026-12-29"
            return self.text

        def close(self):
            pass
    f = OptionChainFeed(client=Client())
    f.clock = lambda: datetime(2026, 12, 23, 16, tzinfo=IST)
    assert not f.refresh() and "BANKNIFTY" in f.error
    good = f.get("NIFTY")
    f.client.text = NSE_TABLE.replace("Expiry: 2026-12-29", "Expiry: 2027-01-05")
    f.refresh()
    assert f.get("NIFTY") is good and f.get("BANKNIFTY") is None


def test_expiry_calendar(monkeypatch):
    assert next_expiry("NIFTY", NOW) == date(2026, 1, 6)                        # weekly Tuesday
    assert next_expiry("NIFTY", NOW + timedelta(days=1)) == date(2026, 1, 13)   # skips expiry day itself
    assert next_expiry("BANKNIFTY", NOW) == date(2026, 1, 27)                   # last Tuesday of the month
    monkeypatch.setattr(pricing, "NSE_HOLIDAYS", {date(2026, 1, 13)})
    assert next_expiry("NIFTY", NOW + timedelta(days=2)) == date(2026, 1, 12)   # holiday: one day earlier
    assert next_expiry("NIFTY", datetime(2026, 1, 12, 11, tzinfo=IST)) == date(2026, 1, 20)
    assert years_to(date(2026, 1, 5), NOW) == pytest.approx(4.5 / 24 / 365)


@pytest.mark.parametrize("name", list(SPECS))
@pytest.mark.parametrize("u", list(UNDERLYINGS))
def test_every_structure_is_consistent(name, u):
    spot = {"NIFTY": 25_010.0, "BANKNIFTY": 56_040.0}[u]
    q = make_quote(name, u, 1, spot, 13.0, NOW)
    spec, prof, d = SPECS[name], payoff_profile(q.legs), describe(q, NOW, 0.1)
    assert d["round_trip_cost"] > 0 and d["margin"] > 0
    # the declared view is real: compare a 1% move either way
    up, down = (q.expected_net(m, NOW, 60) for m in (1, -1))
    assert (up > down) if spec.view > 0 else (up < down) if spec.view < 0 else max(up, down) < q.expected_net(0, NOW, 60)
    width = UNDERLYINGS[u]["spread_width"]
    if spec.group == "spreads":       # defined risk: best + worst case add up to the spread width
        assert prof["max_profit"] + prof["max_loss"] == pytest.approx(width) and prof["max_loss"] > 0
        assert len(prof["breakevens"]) == (2 if name == "iron_condor" else 1)
        assert q.margin > prof["max_loss"] * q.qty
    elif spec.group == "options_buy":
        assert prof["max_loss"] == pytest.approx(q.legs[0].entry_price)
        assert q.margin == pytest.approx(q.legs[0].entry_price * q.qty)
    else:
        assert prof["max_loss"] is None                                          # futures and naked shorts
        assert q.margin == pytest.approx(spot * q.qty * 0.12)
    assert (prof["max_profit"] is None) == (spec.group in ("futures", "options_buy"))
