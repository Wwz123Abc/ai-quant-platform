"""The platform's own figures that are handed to the AI agents."""
import numpy as np
import pandas as pd

from quantlab.ai import verified
from quantlab.holdings import signals


def bars(level, n=320, seed=0, end="2026-11-13"):
    rng = np.random.default_rng(seed)
    c = level * np.exp(np.cumsum(rng.normal(0.0004, 0.01, n)))
    idx = pd.bdate_range(end=end, periods=n)
    return pd.DataFrame({"open": c, "high": c * 1.005, "low": c * 0.995, "close": c, "volume": 1.0}, index=idx)


MARKET = {"AAA": bars(100, seed=1), "QQQ": bars(400, seed=2)}
load = lambda s, refresh=False: MARKET[s]


def test_the_block_has_trend_levels_averages_and_fundamentals(monkeypatch):
    monkeypatch.setattr(signals, "fundamentals", lambda sym, close=None: {
        "revenue_ttm": 5e9, "net_income_ttm": 1e9, "op_margin": 0.3, "rev_growth": 0.12, "roa": 0.1, "pe": 25.0, "pb": 4.0,
        "market_cap": 2.5e10, "sue": 1.5, "cfo_to_ni": 1.1})
    text = verified.build("AAA", "2026-11-13", load)
    close = float(MARKET["AAA"]["close"].iloc[-1])
    assert text.startswith("Verified data computed by the owner's own platform")
    assert "close 2026-11-13, $%s" % format(close, ",.2f") in text         # the exact close
    for part in ("Trend and risk", "Annualised volatility", "Moving averages: MA50", "Key price levels", "Fundamentals (SEC filings",
                 "revenue $5.00B", "P/E 25", "Moving-average rules", "none beat buy-and-hold"):
        assert part in text, part


def test_figures_stop_at_the_analysed_close(monkeypatch):
    monkeypatch.setattr(signals, "fundamentals", lambda sym, close=None: None)
    monkeypatch.setattr(signals, "fundamentals_note", lambda sym: "ETF 没有公司财报")
    later = bars(100, seed=1, end="2026-11-20")                              # bars that run past the analysed day
    text = verified.build("AAA", "2026-11-13", lambda s, refresh=False: later if s == "AAA" else MARKET["QQQ"])
    close_13 = float(later.loc["2026-11-13", "close"])
    assert "close 2026-11-13, $%s" % format(close_13, ",.2f") in text and "2026-11-20" not in text
    assert "Fundamentals: not available. ETF 没有公司财报" in text


def test_a_failing_part_is_left_out_and_nothing_at_all_gives_empty_text(monkeypatch):
    monkeypatch.setattr(signals, "fundamentals", lambda sym, close=None: 1 / 0)
    text = verified.build("AAA", "2026-11-13", load)
    assert "Trend and risk" in text and "Fundamentals" not in text         # one broken part does not stop the others

    def no_data(sym, refresh=False):
        raise RuntimeError("no bars")
    assert verified.build("AAA", "2026-11-13", no_data) == ""
