"""The holdings-rules check (ledger/rules.py): the cash, the weights, the orders, the signals and the settings."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rules  # noqa: E402


def trade(date, side, sym, shares, price, fees=0.0, ccy="USD"):
    return {"date": date, "side": side, "symbol": sym, "shares": shares, "price": price, "fees": fees, "currency": ccy, "createdAt": date + "T01:00:00Z"}


POL = rules.validate({"cash_reserve": 0.1, "min_trade_usd": 10})


class Rules(unittest.TestCase):
    def test_demand_deposit_counts_the_trades_recorded_after_the_balance_was_typed(self):
        trades = [trade("2026-11-10", "buy", "AAA", 1, 100), trade("2026-11-21", "buy", "BBB", 2, 50, 1), trade("2026-11-22", "sell", "AAA", 1, 120, 0.01),
                  trade("2026-11-23", "buy", "0700", 100, 400, 0, "HKD")]
        cash = [{"name": "汇丰 One", "balances": {"USD": 1000.0}, "date": "2026-11-20", "asOf": "2026-11-20T06:00:00.000Z"}]
        self.assertEqual(rules.demand_usd(cash, trades), 1018.99)
        self.assertEqual(rules.demand_usd([], trades), 0.0)

    def test_weights_are_shares_of_stocks_plus_cash_and_sgov_is_cash(self):
        pos = rules.positions([trade("2026-09-01", "buy", "AAA", 10, 100), trade("2026-09-01", "buy", "SGOV", 5, 100)])
        v = rules.valuation(pos, {"AAA": 100.0, "SGOV": 100.0}, 500.0)
        self.assertEqual((v["stocks"], v["cash"], v["investable"]), (1000.0, 1000.0, 2000.0))
        self.assertAlmostEqual(v["cash_weight"], 0.5)
        self.assertAlmostEqual(next(p for p in v["positions"] if p["symbol"] == "AAA")["weight"], 0.5)

    def test_a_stock_over_the_cap_gets_a_sell_and_a_broad_etf_does_not(self):
        pos = rules.positions([trade("2026-09-01", "buy", "AAA", 30, 100), trade("2026-09-01", "buy", "VOO", 30, 100)])
        v = rules.valuation(pos, {"AAA": 100.0, "VOO": 100.0}, 4000.0)       # investable 10000: AAA is 30%
        orders, _ = rules.proposals(v, POL, {"AAA": 100.0, "VOO": 100.0})
        self.assertEqual([(o["symbol"], o["side"], o["shares"]) for o in orders], [("AAA", "sell", 5.0)])
        self.assertEqual(rules.proposals(v, POL, {"AAA": 100.0, "VOO": 100.0}, funds={"AAA"})[0], [])   # ETFs: never an order

    def test_signals_from_the_closes(self):
        closes = [50.0 + i for i in range(150)] + [200.0 - i * 1.5 for i in range(150)]   # up, then down
        dates = ["d%03d" % i for i in range(300)]
        t = rules.technical(closes, dates)
        self.assertAlmostEqual(t["from_high"], closes[-1] / max(closes) - 1)
        self.assertFalse(t["uptrend"])
        self.assertTrue(t["last_cross"])
        self.assertEqual(rules.technical([1.0] * 10, ["d"] * 10), {})

    def test_settings_are_checked(self):
        self.assertEqual(rules.validate({"targets": {"aaa": 0.2}})["targets"], {"AAA": 0.2})
        with self.assertRaises(ValueError):
            rules.validate({"targets": {"AAA": 0.4}})            # over the 25% cap
        with self.assertRaises(ValueError):
            rules.validate({"tp_gain_1": 0.6, "tp_gain_2": 0.5})
        self.assertIn("SGOV", rules.policy_of({"uncapped": ["VOO"]})["uncapped"])
        self.assertEqual(rules.policy_of({"max_position": 0.9})["max_position"], rules.MAX_POSITION)


if __name__ == "__main__":
    unittest.main()
