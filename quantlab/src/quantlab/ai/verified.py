"""The figures the platform has computed itself, handed to the AI agents as facts.

The stock-analysis page and the AI research run used to be two separate things: the page computed trend, key levels and
fundamentals from the bars and SEC filings, while the agents fetched and recomputed their own figures (and sometimes made
them up). This block puts the platform's own numbers into what the agents are told, so the report can quote them instead of
guessing. Every figure is a pure function of the daily bars up to the analysed close, or of the SEC filings; a part that cannot
be computed says so and is left out. Nothing here is advice."""
import logging

from ..core import data
from ..holdings import levels, ma_rules, signals

log = logging.getLogger(__name__)
NEAREST = 5  # key levels listed on each side of the close

HEADER = ("Verified data computed by the owner's own platform from daily bars up to the close of %s (Tencent) and from SEC filings. "
          "These figures are exact. Quote them as given; do not recompute, round differently or contradict them, and say plainly "
          "when your own view differs. Anything NOT listed here is not verified: label it as an estimate.")


def _pct(v, digits=1):
    return "n/a" if v is None else "%+.*f%%" % (digits, v * 100)


def _num(v, digits=2):
    return "n/a" if v is None else format(v, ",.%df" % digits)


def _big(v):
    if v is None:
        return "n/a"
    for limit, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(v) >= limit:
            return "$%.2f%s" % (v / limit, unit)
    return "$%s" % format(v, ",.0f")


def _trend(tech):
    if tech.get("short_history"):
        return ["Trend and risk: the price history is shorter than 30 trading days, so no trend figures are given."]
    ma = "uptrend (MA50 above MA200)" if tech.get("uptrend") else "downtrend (MA50 below MA200)" if tech.get("uptrend") is False else "n/a"
    cross = "; the two averages last crossed on %s" % tech["last_cross"] if tech.get("last_cross") else ""
    return [
        "Trend and risk (close %s, $%s): return 1 month %s, 3 months %s, 6 months %s, 1 year %s; 12-1 month momentum %s." % (
            tech["date"], _num(tech["close"]), _pct(tech["r1m"]), _pct(tech["r3m"]), _pct(tech["r6m"]), _pct(tech["r1y"]),
            _pct(tech["mom_12_1"])),
        "Annualised volatility (last 63 days) %s; beta against QQQ %s; distance of the close from the 52-week high %s; "
        "deepest 1-year drawdown %s." % (_pct(tech["vol"], 0).lstrip("+"), _num(tech["beta"]), _pct(tech["from_high"]),
                                         _pct(tech["max_dd_1y"], 0)),
        "Moving averages: MA50 $%s, MA200 $%s: %s%s." % (_num(tech["ma50"]), _num(tech["ma200"]), ma, cross),
    ]


def _levels(lv):
    out = ["Key price levels (information only, each is a pure function of the bars; the %d nearest above and below the close "
           "%s $%s):" % (NEAREST, lv["date"], _num(lv["close"]))]
    above = sorted((x for x in lv["levels"] if x["distance"] >= 0), key=lambda x: x["distance"])[:NEAREST]
    below = sorted((x for x in lv["levels"] if x["distance"] < 0), key=lambda x: -x["distance"])[:NEAREST]
    for x in sorted(above + below, key=lambda x: -x["price"]):
        out.append("- %s: $%s (%s from the close)" % (x["name"], _num(x["price"]), _pct(x["distance"])))
    return out


def _fundamentals(f, note):
    if not f:
        return ["Fundamentals: not available. %s" % (note or "")]
    return ["Fundamentals (SEC filings, trailing twelve months, by filing date): revenue %s, year-on-year growth %s; net income %s; "
            "operating margin %s; return on assets %s; P/E %s; P/B %s; market cap %s; standardised earnings surprise %s; "
            "operating cash flow / net income %s." % (
                _big(f["revenue_ttm"]), _pct(f["rev_growth"], 0), _big(f["net_income_ttm"]), _pct(f["op_margin"], 0).lstrip("+"),
                _pct(f["roa"], 1).lstrip("+"), _num(f["pe"], 0), _num(f["pb"], 1), _big(f["market_cap"]), _num(f["sue"], 1),
                _num(f["cfo_to_ni"], 2))]


def _levels_for(bars):
    lv = levels.compute(bars)
    return _levels(lv) if lv else []


def _fundamentals_for(symbol, close):
    fund = signals.fundamentals(symbol, close)
    return _fundamentals(fund, None if fund else signals.fundamentals_note(symbol))


def _ma_rules(close):
    states = ma_rules.state_now(close)
    on = [x for x in states if x["on"]]
    out = ["Moving-average rules (describes the trend, not a signal): %d of %d judgeable rules are currently satisfied." % (
        len(on), sum(1 for x in states if x["on"] is not None))]
    for x in states:
        state = "history too short" if x["on"] is None else "satisfied" if x["on"] else "not satisfied"
        out.append("- %s: %s%s" % (x["name"], state, " (since %s)" % x["since"] if x["since"] else ""))
    out.append("Backtest of these nine rules over 12 US stocks since 2008 with the owner's broker costs: none beat buy-and-hold on a "
               "risk-adjusted basis, short-period ones were clearly worse. Do not present any of them as a buy or sell signal.")
    return out


def build(symbol, trade_date, load=None):
    """The block as text, or "" when nothing at all could be computed."""
    load = load or data.load

    def clipped(sym, refresh=False):
        bars = load(sym)
        return bars[bars.index <= str(trade_date)]

    parts = []

    def part(fn, *args):
        try:
            parts.extend(fn(*args))
        except Exception as e:  # one failing part must not stop the others, or the analysis
            log.warning("verified data for %s: %s failed: %s", symbol, fn.__name__, e)

    bars = None
    try:
        bars = clipped(symbol)
        tech = signals.technical(symbol, clipped)
        part(_trend, tech)
    except Exception as e:
        log.warning("verified data for %s: no bars: %s", symbol, e)
    if bars is not None and len(bars):
        part(_levels_for, bars)
        part(_ma_rules, bars["close"])
        part(_fundamentals_for, symbol, float(bars["close"].iloc[-1]))
    if not parts:
        return ""
    return "\n".join([HEADER % str(trade_date)[:10]] + parts)
