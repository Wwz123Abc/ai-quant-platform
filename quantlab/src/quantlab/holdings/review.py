"""The daily review of your real holdings: value them, apply your rules, propose orders, and list reminders.

Proposed orders come only from the rules in policy.py (targets with a rebalancing band, a cap per stock, and a
cash reserve). Trend, fundamentals and AI ratings never create orders; they appear as reminders. You approve or
reject each proposal; you place approved ones at your broker and record them in the ledger yourself."""
import contextlib
import datetime as dt
import json
import math
import re

from .. import storage
from ..config import get_settings
from ..core import cn_data, data, price_check
from ..errors import NotFound, QuantLabError
from . import ledger, policy, signals

MIGRATIONS = [
    """CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, synced TEXT, data TEXT NOT NULL);
       CREATE TABLE proposals (id INTEGER PRIMARY KEY AUTOINCREMENT, review_id INTEGER NOT NULL, symbol TEXT NOT NULL,
                               side TEXT NOT NULL, shares REAL NOT NULL, price REAL NOT NULL, value REAL NOT NULL,
                               reason TEXT NOT NULL, status TEXT NOT NULL, decided_at TEXT, note TEXT);
       CREATE INDEX proposals_status ON proposals (status)""",
    "ALTER TABLE proposals ADD COLUMN basis TEXT NOT NULL DEFAULT ''",
]
CASH_LEVEL = {"Sell": "warn", "Underweight": "warn", "Buy": "info", "Overweight": "info", "Hold": "info"}


def connect():
    return storage.connect(get_settings().data_dir / "holdings" / "holdings.db", MIGRATIONS)


def now_iso():
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def valuation(snapshot, prices):
    """Positions at the latest prices, with weights of the investable money (every stock, SGOV included, plus the cash). "cash" is the
    SGOV position plus the ledger's demand deposit, the same money the ledger page counts as cash; "demand" and "sgov" are its two parts."""
    pos = ledger.positions(snapshot)
    for p in pos:
        px = prices.get(p["symbol"])
        p["price"] = px
        p["value"] = ledger.usd(p["shares"] * px, p["currency"]) if px else None
        p["gain"] = (px / p["avg_cost"] - 1) if px and p["avg_cost"] else None
    sgov = sum(p["value"] or 0 for p in pos if p["symbol"] == policy.RESERVE)
    demand = ledger.demand_usd(snapshot)
    cash = sgov + demand
    stocks = sum(p["value"] or 0 for p in pos if p["symbol"] != policy.RESERVE)
    investable = stocks + cash
    for p in pos:
        p["weight"] = (p["value"] / investable) if p["value"] and investable > 0 else None
    return {"positions": pos, "cash": cash, "demand": demand, "sgov": sgov, "stocks": stocks, "investable": investable,
            "total": investable, "cash_weight": cash / investable if investable > 0 else None}


def price_basis(sym, px, info):
    """'SYM 2026-11-03 收盘价 $693.54（腾讯日线，已和第二来源核对一致）': the price and where it came from."""
    info = info or {}
    date = (info.get("dates") or {}).get(sym)
    src = info.get("source") or "行情数据"
    check = (info.get("checked") or {}).get(sym)
    return "%s %s收盘价 $%.2f（%s%s）" % (sym, "%s " % date if date else "", px, src, "，%s" % check if check else "")


def fund_symbols(syms, pol):
    """The ETFs among syms: Tencent's quote says so; when it cannot be read, a symbol the rules leave uncapped (the broad ETFs and SGOV)
    counts as one. ETFs do not take part in proposed orders (the owner's rule, 2026-11-20)."""
    out = set()
    for s in syms:
        try:
            etf = cn_data.is_etf(s)
        except QuantLabError:
            etf = s in pol["uncapped"]
        if etf:
            out.add(s)
    return out


def proposals(val, pol, prices, info=None, funds=()):
    """Orders that bring the holdings within your rules: a stock above the single-stock cap is trimmed back to it. Each order carries its
    basis: the rule, the figures it used, the data date and source. info (optional) names the price dates, the source, the sync time. funds are the
    ETFs and SGOV: no cap applies to them, so they never get an order."""
    inv = val["investable"]
    if inv <= 0:
        return [], []
    notes, out = [], []
    for p in sorted(val["positions"], key=lambda x: x["symbol"]):
        sym = p["symbol"]
        if sym in funds:
            continue
        if p["value"] is None:
            notes.append("%s 没有最新价格，不做调整" % sym)
            continue
        cap = policy.cap_for(pol, sym) * inv
        if p["value"] <= cap + 1e-6:
            continue
        px = prices.get(sym)
        if not px:
            notes.append("%s 没有价格，无法计算股数" % sym)
            continue
        over = p["value"] - cap
        shares = over / px
        if pol["whole_shares"]:
            shares = math.floor(shares + 0.5)   # the whole number of shares that lands nearest the cap
        shares = min(shares, p["shares"])
        if shares <= 0:
            if over >= 1:
                notes.append("%s 需要卖出约 $%.0f，不到半股（每股约 $%.0f），按整股暂不建议" % (sym, over, px)
                             if pol["whole_shares"] and over < px else "%s 需要调整约 $%.0f，暂不建议" % (sym, over))
            continue
        if shares * px < pol["min_trade_usd"]:
            notes.append("%s 需要调整约 $%.0f，不到最小下单金额 $%.0f，暂不建议" % (sym, shares * px, pol["min_trade_usd"]))
            continue
        synced = "（%s 同步）" % info["synced"] if info and info.get("synced") else ""
        basis = ("规则：单只上限（任何一只个股不超过可投资资金的 %.0f%%）。数据：%s；持仓来自账本%s；"
                 "可投资资金 $%.2f（股票 $%.2f + 现金 $%.2f），%s 现值 $%.2f，上限 $%.2f，超出 $%.2f，按 $%.2f 折合 %s 股%s。"
                 % (pol["max_position"] * 100, price_basis(sym, px, info), synced, inv, val["stocks"], val["cash"], sym, p["value"], cap, over, px,
                    "%.4g" % shares, "（整股）" if pol["whole_shares"] else ""))
        out.append({"symbol": sym, "side": "sell", "shares": round(shares, 6), "price": px, "value": round(shares * px, 2),
                    "reason": "超过单只上限 %.0f%%（当前 %.1f%%）" % (pol["max_position"] * 100, p["value"] / inv * 100), "basis": basis})
    return out, notes


def reminders(val, pol, load=None, with_fundamentals=True, info=None):
    """Signals about each holding. Reminders only: none of these creates an order. Each says what it rests on."""
    out = []
    src = (info or {}).get("source") or "行情数据"
    synced = "，%s 同步" % info["synced"] if info and info.get("synced") else ""
    add = lambda sym, level, kind, text, basis="": out.append(
        {"symbol": sym, "level": level, "kind": kind, "text": text, "basis": basis})
    if val["cash_weight"] is not None and val["cash_weight"] < pol["cash_reserve"] - 1e-9:
        add(policy.RESERVE, "warn", "规则", "现金只占 %.1f%%，低于储备 %.0f%%" % (val["cash_weight"] * 100, pol["cash_reserve"] * 100),
            "规则：现金（账本的活期美元加 SGOV）占可投资资金不低于 %.0f%%。数据：活期 $%.2f + SGOV $%.2f ÷ 可投资资金 $%.2f（账本%s）。"
            % (pol["cash_reserve"] * 100, val.get("demand", 0), val.get("sgov", val["cash"]), val["investable"], synced))
    for p in val["positions"]:
        sym = p["symbol"]
        if sym == policy.RESERVE:  # SGOV is the cash: no trend, rating or loss reminders for it
            continue
        if p["gain"] is not None and p["gain"] <= -pol["alert_drawdown_from_cost"]:
            add(sym, "warn", "亏损", "比平均成本 %.2f 低 %.0f%%" % (p["avg_cost"], -p["gain"] * 100),
                "规则：比平均成本低 %.0f%% 提醒。数据：平均成本 $%.2f（账本移动平均法），%s。"
                % (pol["alert_drawdown_from_cost"] * 100, p["avg_cost"], price_basis(sym, p["price"], info)))
        try:
            t = signals.technical(sym, load)
        except QuantLabError as e:
            add(sym, "warn", "数据", "取不到行情：%s" % e)
            continue
        if t.get("uptrend") is False:
            add(sym, "info", "趋势", "50 日线在 200 日线下方%s" % ("（%s 死叉）" % t["last_cross"] if t.get("last_cross") else ""),
                "数据：%s 的 50 日线 $%.2f、200 日线 $%.2f（收盘价的简单移动平均，%s）。只是提醒，不生成订单。"
                % (t["date"], t["ma50"], t["ma200"], src))
        ai = signals.ai_rating(sym)
        if ai:
            add(sym, CASH_LEVEL.get(ai["rating"], "info"), "AI", "最近一次 AI 评级 %s（%s 收盘后，分析 #%d）" % (ai["rating"], ai["trade_date"], ai["id"]),
                "数据：AI 研报 #%d（%s 收盘后的分析，完整报告在“AI 研报”页）。AI 评级只是提醒，不生成订单。" % (ai["id"], ai["trade_date"]))
        if with_fundamentals:
            f = signals.fundamentals(sym, t.get("close"))
            if f:
                if f["net_income_ttm"] is not None and f["net_income_ttm"] < 0:
                    add(sym, "warn", "基本面", "最近 12 个月净利润为负",
                        "数据：SEC EDGAR 财报，最近 12 个月净利润 $%.0f（按披露日期取数，不用未来数据）。" % f["net_income_ttm"])
                if f["sue"] is not None and f["sue"] < -2:
                    add(sym, "warn", "基本面", "最近一季盈利明显低于去年同期（SUE %.1f）" % f["sue"],
                        "数据：SEC EDGAR 财报；SUE 是本季盈利相对去年同期的意外程度，低于 -2 提醒（当前 %.1f）。" % f["sue"])
                if f["rev_growth"] is not None and f["rev_growth"] < 0:
                    add(sym, "info", "基本面", "收入同比下降 %.0f%%" % (-f["rev_growth"] * 100),
                        "数据：SEC EDGAR 财报，最近 12 个月收入相对前一年 %.1f%%。" % (f["rev_growth"] * 100))
    return out


def check_prices(symbols):
    """Each US stock's recent closes checked against a second source by the ledger's rule (core/price_check.py).
    Only with the mainland price source, whose closes are Tencent's: Yahoo's are not what the check looks at."""
    if get_settings().price_source != "cn":
        return []
    return [price_check.check(s) for s in sorted(symbols) if re.fullmatch(r"[A-Z][A-Z.\-]*", s)]


def prices_for(symbols, load=None):
    load = load or data.load
    out = {}
    for s in symbols:
        with contextlib.suppress(QuantLabError):  # a symbol without data simply has no price
            out[s] = float(load(s)["close"].iloc[-1])
    return out


def _price_dates(symbols, load):
    out = {}
    for s in symbols:
        with contextlib.suppress(QuantLabError):
            out[s] = load(s).index[-1].date().isoformat()
    return out


def run(refresh=True, load=None, with_fundamentals=True, check=True):
    """Syncs (when a key is configured), reviews, and records the review and its proposals. check cross-checks the
    held stocks' recent closes with a second source.

    Pending proposals from earlier reviews are superseded: each review stands on the latest holdings."""
    load = load or data.load
    snap = ledger.load(refresh=refresh and ledger.configured())
    pol = policy.load()
    syms = {p["symbol"] for p in ledger.positions(snap)}
    pol = policy.with_funds(pol, syms)   # the ETFs among them are uncapped
    prices = prices_for(syms, load)
    dates = []
    for s in syms:
        with contextlib.suppress(QuantLabError):
            dates.append(load(s).index[-1].date().isoformat())
    val = valuation(snap, prices)
    checks = check_prices({p["symbol"] for p in val["positions"]}) if check else []
    info = {"dates": _price_dates(syms, load), "synced": snap.get("synced"),
            "source": "腾讯日线" if get_settings().price_source == "cn" else "Yahoo 日线",
            "checked": {c["symbol"]: "已和第二来源核对一致" for c in checks if c["ok"]}}
    props, notes = proposals(val, pol, prices, info, fund_symbols(syms, pol))
    rem = reminders(val, pol, load, with_fundamentals, info)
    rem += [{"symbol": c["symbol"], "level": "info" if c["ok"] is None else "warn", "kind": "核对", "text": c["text"]} for c in checks if not c["ok"]]
    review = {"at": now_iso(), "synced": snap.get("synced"), "account": snap.get("account"), "policy": pol,
              "funds": sorted(fund_symbols({p["symbol"] for p in val["positions"]}, pol)),
              "price_date": min(dates) if dates else None,  # the oldest close the review used
              "valuation": val, "notes": notes, "reminders": rem, "price_check": checks}
    con = connect()
    try:
        with con:
            con.execute("UPDATE proposals SET status = 'superseded', decided_at = ? WHERE status = 'pending'", (now_iso(),))
            rid = con.execute("INSERT INTO reviews (at, synced, data) VALUES (?, ?, ?)",
                              (review["at"], review["synced"], json.dumps(review, ensure_ascii=False, default=str))).lastrowid
            for o in props:
                con.execute("INSERT INTO proposals (review_id, symbol, side, shares, price, value, reason, basis, status) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                            (rid, o["symbol"], o["side"], o["shares"], o["price"], o["value"], o["reason"], o["basis"]))
        return latest(con)
    finally:
        con.close()


_funds_memo = {}


def _funds_of(review):
    """The ETFs among an older review's positions (asked of Tencent once per set of symbols, then remembered)."""
    syms = tuple(sorted(p["symbol"] for p in review["valuation"]["positions"]))
    if syms not in _funds_memo:
        _funds_memo[syms] = sorted(fund_symbols(syms, review["policy"]))
    return _funds_memo[syms]


PCOLS = ["id", "review_id", "symbol", "side", "shares", "price", "value", "reason", "basis", "status", "decided_at", "note"]


def latest(con=None):
    own = con is None
    con = con or connect()
    try:
        r = con.execute("SELECT id, data FROM reviews ORDER BY id DESC LIMIT 1").fetchone()
        if not r:
            return None
        review = json.loads(r[1])
        review["id"] = r[0]
        if "funds" not in review:   # a review made before the list existed
            review["funds"] = _funds_of(review)
        review["proposals"] = [dict(zip(PCOLS, x, strict=True)) for x in con.execute(
            "SELECT %s FROM proposals WHERE review_id = ? ORDER BY side DESC, symbol" % ", ".join(PCOLS), (r[0],))]
        return review
    finally:
        if own:
            con.close()


def decide(proposal_id, approve, note=""):
    """Approve (you will place it at your broker) or reject a pending proposal."""
    con = connect()
    try:
        r = con.execute("SELECT status FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
        if not r:
            raise NotFound("没有编号为 %s 的建议订单" % proposal_id)
        if r[0] != "pending":
            raise NotFound("这条建议已经处理过（%s）" % r[0])
        with con:
            con.execute("UPDATE proposals SET status = ?, decided_at = ?, note = ? WHERE id = ?",
                        ("approved" if approve else "rejected", now_iso(), note[:200], proposal_id))
        return dict(zip(PCOLS, con.execute("SELECT %s FROM proposals WHERE id = ?" % ", ".join(PCOLS), (proposal_id,)).fetchone(), strict=True))
    finally:
        con.close()
