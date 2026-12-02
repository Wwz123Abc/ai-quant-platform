"""Your portfolio rules: the single-stock cap and the cash reserve. Only the cap proposes orders (a trim); signals only remind.

Weights are shares of the investable money: every stock held, SGOV included. The ledger keeps no cash (2026-11-10): the owner
holds SGOV, a short-term Treasury ETF, as the cash reserve, so "cash" in these rules is the value of the SGOV position, which is
never capped and never trimmed for profit."""
import json
import math

from ..config import get_settings
from ..core.data import normalize
from ..errors import InvalidInput

RESERVE = "SGOV"  # the holding that plays cash
MAX_POSITION = 0.25  # fixed by the owner (2026-11-09): no single stock above a quarter of the investable money; not a setting

DEFAULT = {
    "max_position": MAX_POSITION,     # no stock above this share (fixed: load and validate always set it)
    # broad index ETFs already spread over hundreds of companies: no cap for these (the owner's choice, 2026-10-23)
    "uncapped": ["DIA", "IVV", "ITOT", "QQQ", "QQQM", "SPLG", "SPY", "VOO", "VT", "VTI"],
    "cash_reserve": 0.10,             # buys never take the SGOV position below this share
    "min_trade_usd": 50.0,            # smaller orders are not proposed
    "whole_shares": True,             # round orders to whole shares (most brokers without fractional trading)
    "alert_drawdown_from_cost": 0.20,  # remind when a holding is this far below its average cost
    "alert_drawdown_from_high": 0.25,  # remind when a holding is this far below its one-year high
}


def path():
    return get_settings().data_dir / "holdings" / "policy.json"


def load():
    p = path()
    stored = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    stored = {k: v for k, v in stored.items() if k in DEFAULT}   # rules that were removed may still sit in an old file
    return {**DEFAULT, **stored, "max_position": MAX_POSITION, "uncapped": sorted({*(stored.get("uncapped") or DEFAULT["uncapped"]), RESERVE})}


def validate(policy):
    """A checked copy, or InvalidInput explaining the first problem."""
    p = {**DEFAULT, **policy}
    p["max_position"] = MAX_POSITION
    for k in ("cash_reserve", "alert_drawdown_from_cost", "alert_drawdown_from_high"):
        v = float(p[k])
        if not (math.isfinite(v) and 0 <= v <= 1):
            raise InvalidInput("%s 要在 0 到 1 之间" % k)
        p[k] = v
    p["min_trade_usd"] = max(0.0, float(p["min_trade_usd"]))
    p["whole_shares"] = bool(p["whole_shares"])
    # the list is only a fallback: ETFs are recognised by themselves (with_funds)
    p["uncapped"] = sorted({normalize(s) for s in (p.get("uncapped") or DEFAULT["uncapped"]) if str(s).strip()} | {RESERVE})
    return {k: p[k] for k in DEFAULT}


def with_funds(policy, syms):
    """The rules with every ETF among syms treated as uncapped (and never trimmed for profit): Tencent's quote says what is a fund, so
    nobody has to list them. A symbol whose quote cannot be read keeps what the stored list says."""
    from ..core import cn_data
    from ..errors import QuantLabError
    out = set(policy["uncapped"])
    for s in syms:
        try:
            if cn_data.is_etf(s):
                out.add(s)
        except QuantLabError:
            pass
    return {**policy, "uncapped": sorted(out)}


def cap_for(policy, sym):
    """The largest share one holding may take: the single-stock cap, or none for an uncapped (broad ETF) symbol."""
    return 1.0 if normalize(sym) in policy["uncapped"] else policy["max_position"]


def save(policy):
    p = validate(policy)
    path().parent.mkdir(parents=True, exist_ok=True)
    path().write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    return p
