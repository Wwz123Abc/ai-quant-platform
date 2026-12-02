"""Your portfolio rules, checked against the ledger's own records (no sync, no second program).

Only these rules propose orders; trend and the reminder lines only remind. Weights are shares of the investable money: every stock held
(SGOV included) plus the cash. Cash is the demand deposit as the ledger page shows it plus the SGOV position. Everything here is a pure
function of the data it is given, so it can be tested without the server."""
import math

RESERVE = "SGOV"
MAX_POSITION = 0.25   # fixed by the owner (2026-11-09): no single stock above a quarter of the investable money; not a setting

DEFAULT = {
    "targets": {}, "band": 0.05, "max_position": MAX_POSITION,
    "uncapped": ["DIA", "IVV", "ITOT", "QQQ", "QQQM", "SPLG", "SPY", "VOO", "VT", "VTI"],   # broad index ETFs: no cap, no trimming for profit
    "cash_reserve": 0.10, "min_trade_usd": 50.0, "whole_shares": True,
    "alert_drawdown_from_cost": 0.20, "alert_drawdown_from_high": 0.25,
    "take_profit": True, "tp_gain_1": 0.50, "tp_sell_1": 0.33, "tp_gain_2": 1.00, "tp_sell_2": 0.33,
}


def cap_for(policy, sym):
    """The largest share one holding may take: the single-stock cap, or none for an uncapped (broad ETF) symbol."""
    return 1.0 if sym in policy["uncapped"] else policy["max_position"]


def policy_of(stored):
    """The stored policy (or nothing) with the defaults filled in and the fixed cap and the cash symbol forced."""
    stored = stored or {}
    return {**DEFAULT, **stored, "max_position": MAX_POSITION, "uncapped": sorted({*(stored.get("uncapped") or DEFAULT["uncapped"]), RESERVE})}


def validate(policy):
    """A checked copy of a policy, or ValueError explaining the first problem."""
    p = {**DEFAULT, **(policy or {})}
    p["max_position"] = MAX_POSITION
    for k in ("band", "cash_reserve", "alert_drawdown_from_cost", "alert_drawdown_from_high"):
        v = float(p[k])
        if not (math.isfinite(v) and 0 <= v <= 1):
            raise ValueError("%s 要在 0 到 1 之间" % k)
        p[k] = v
    if not 0.01 <= p["band"] <= 0.5:
        raise ValueError("再平衡区间要在 1% 到 50% 之间")
    p["take_profit"] = bool(p["take_profit"])
    for k, lo, hi, what in (("tp_gain_1", 0.05, 10, "第一档止盈的涨幅"), ("tp_gain_2", 0.05, 10, "第二档止盈的涨幅"),
                            ("tp_sell_1", 0.05, 1, "第一档卖出的比例"), ("tp_sell_2", 0.05, 1, "第二档卖出的比例")):
        v = float(p[k])
        if not (math.isfinite(v) and lo <= v <= hi):
            raise ValueError("%s要在 %.0f%% 到 %.0f%% 之间" % (what, lo * 100, hi * 100))
        p[k] = v
    if p["tp_gain_2"] <= p["tp_gain_1"]:
        raise ValueError("第二档止盈的涨幅要比第一档高")
    p["min_trade_usd"] = max(0.0, float(p["min_trade_usd"]))
    p["whole_shares"] = bool(p["whole_shares"])
    p["uncapped"] = sorted({str(s).strip().upper() for s in (p.get("uncapped") or []) if str(s).strip()} | {RESERVE})
    targets = {}
    for sym, w in (p.get("targets") or {}).items():
        w, sym = float(w), str(sym).strip().upper()
        top = cap_for(p, sym)
        if not 0 <= w <= top + 1e-9:
            raise ValueError("%s 的目标仓位要在 0 到 %.0f%% 之间" % (sym, top * 100))
        if w > 0:
            targets[sym] = w
    if sum(targets.values()) > 1 - p["cash_reserve"] + 1e-9:
        raise ValueError("目标仓位合计 %.0f%% 超过了 1 减去现金储备（%.0f%%）" % (sum(targets.values()) * 100, (1 - p["cash_reserve"]) * 100))
    p["targets"] = targets
    return {k: p[k] for k in DEFAULT}


def positions(trades):
    """Shares and average cost per stock from the records (buys and sells, split-adjusted), oldest first; a sale reduces shares at the average cost."""
    pos = {}
    for t in sorted(trades, key=lambda t: (t.get("date", ""), t.get("createdAt", ""))):
        sym = str(t.get("symbol", "")).upper()
        shares, price, fees = float(t.get("shares") or 0), float(t.get("price") or 0), float(t.get("fees") or 0)
        p = pos.setdefault(sym, {"symbol": sym, "currency": t.get("currency") or "USD", "shares": 0.0, "cost": 0.0})
        if t.get("side") == "buy":
            p["shares"] += shares
            p["cost"] += shares * price + fees
        elif t.get("side") == "sell" and p["shares"] > 0:
            p["cost"] *= max(0.0, 1 - shares / p["shares"])
            p["shares"] = max(0.0, p["shares"] - shares)
    out = []
    for p in pos.values():
        if p["shares"] > 1e-9:
            p["avg_cost"] = p["cost"] / p["shares"]
            out.append(p)
    return sorted(out, key=lambda p: p["symbol"])


def demand_usd(cash_docs, trades):
    """The demand deposit in USD as the ledger page shows it: the balances typed in, plus the US buys and sells recorded after the HSBC
    balance was typed (a buy takes its cost and fees out, a sale puts its proceeds in). trades are the raw records (with createdAt)."""
    total = sum(float((d.get("balances") or {}).get("USD") or 0) for d in cash_docs)
    bank = next((d for d in cash_docs if "汇丰" in str(d.get("name", ""))), None)
    if bank and (bank.get("asOf") or bank.get("date")):
        since = str(bank.get("asOf") or str(bank["date"]) + "T23:59:59.999Z")
        for t in trades:
            if (t.get("currency") or "USD") != "USD" or not (str(t.get("createdAt") or "") > since and str(t.get("date") or "") >= since[:10]):
                continue
            gross, fee = float(t.get("shares") or 0) * float(t.get("price") or 0), float(t.get("fees") or 0)
            total += gross - fee if t.get("side") == "sell" else -(gross + fee) if t.get("side") == "buy" else 0
    return round(max(total, 0.0), 2)


def valuation(pos, prices, demand, hkd_per_usd=7.8):
    """Positions at the latest prices with weights of the investable money (stocks, SGOV and the demand deposit)."""
    usd = lambda amount, ccy: amount if ccy == "USD" else amount / hkd_per_usd
    pos = [dict(p) for p in pos]
    for p in pos:
        px = prices.get(p["symbol"])
        p["price"] = px
        p["value"] = usd(p["shares"] * px, p["currency"]) if px else None
        p["gain"] = (px / p["avg_cost"] - 1) if px and p["avg_cost"] else None
    sgov = sum(p["value"] or 0 for p in pos if p["symbol"] == RESERVE)
    stocks = sum(p["value"] or 0 for p in pos if p["symbol"] != RESERVE)
    cash = sgov + demand
    investable = stocks + cash
    for p in pos:
        p["weight"] = (p["value"] / investable) if p["value"] and investable > 0 else None
    return {"positions": pos, "cash": cash, "demand": demand, "sgov": sgov, "stocks": stocks, "investable": investable, "total": investable,
            "cash_weight": cash / investable if investable > 0 else None}


def take_profit_step(pol, gain):
    """The take-profit step a holding with this gain is at, as (index, threshold, share to sell), or None."""
    if not pol.get("take_profit") or gain is None:
        return None
    for i in (2, 1):
        if gain >= pol["tp_gain_%d" % i] - 1e-9:
            return i, pol["tp_gain_%d" % i], pol["tp_sell_%d" % i]
    return None


def proposals(val, pol, prices, funds=()):
    """Orders that bring the holdings within the rules, as (orders, notes). Sells first; buys never take cash below the reserve. funds (the
    ETFs) never get an order. Nothing is stored: the list is as fresh as the records."""
    inv = val["investable"]
    if inv <= 0:
        return [], []
    held = {p["symbol"]: p for p in val["positions"]}
    targets, notes, want = pol["targets"], [], {}
    for sym in set(held) | set(targets):
        if sym in funds:
            continue
        value = held[sym]["value"] if sym in held and held[sym]["value"] is not None else 0.0
        if sym in held and held[sym]["value"] is None:
            notes.append("%s 没有最新价格，不做调整" % sym)
            continue
        desired, why = value, None
        if sym in targets:
            t = targets[sym]
            w = value / inv
            if sym not in held or abs(w - t) > pol["band"]:
                desired, why = t * inv, "目标 %.0f%%，当前 %.1f%%（偏离超过 %.0f 个百分点）" % (t * 100, w * 100, pol["band"] * 100)
        cap = cap_for(pol, sym) * inv
        if desired > cap + 1e-6:
            desired, why = cap, "超过单只上限 %.0f%%（当前 %.1f%%）" % (pol["max_position"] * 100, value / inv * 100)
        if not why and sym in held and sym not in pol["uncapped"]:
            step = take_profit_step(pol, held[sym]["gain"])
            if step:
                i, _, sell = step
                desired = value * (1 - sell)
                why = "止盈第 %d 档（+%.0f%%）：现价比平均成本高 %.0f%%，卖出约 %.0f%% 的股数锁定一部分利润" % (i, pol["tp_gain_%d" % i] * 100, held[sym]["gain"] * 100, sell * 100)
        if why:
            want[sym] = (desired - value, why, value, desired)
    sells = {s: d for s, d in want.items() if d[0] < 0}
    buys = {s: d for s, d in want.items() if d[0] > 0}
    available = val["cash"] + sum(-d[0] for d in sells.values()) - pol["cash_reserve"] * inv
    need = sum(d[0] for d in buys.values())
    scale = 1.0
    if need > 0 and available < need:
        scale = max(0.0, available / need)
        notes.append("现金（扣除 %.0f%% 储备后）不够，买入按 %.0f%% 比例缩减" % (pol["cash_reserve"] * 100, scale * 100))
    out = []
    for sym, (delta, why, cur, desired) in sorted(sells.items()) + sorted(buys.items()):
        px = prices.get(sym)
        if not px:
            notes.append("%s 没有价格，无法计算股数" % sym)
            continue
        value = abs(delta) * (scale if delta > 0 else 1.0)
        shares = value / px
        if pol["whole_shares"]:
            shares = math.floor(shares) if delta > 0 else min(math.floor(shares + 0.5), held[sym]["shares"] if sym in held else 0)
        shares = min(shares, held[sym]["shares"]) if delta < 0 and sym in held else shares
        if shares <= 0:
            if value >= 1:
                notes.append("%s 需要%s约 $%.0f，不到半股（每股约 $%.0f），按整股暂不建议" % (sym, "卖出" if delta < 0 else "买入", value, px)
                             if pol["whole_shares"] and value < px else "%s 需要调整约 $%.0f，暂不建议" % (sym, value))
            continue
        if shares * px < pol["min_trade_usd"]:
            notes.append("%s 需要调整约 $%.0f，不到最小下单金额 $%.0f，暂不建议" % (sym, shares * px, pol["min_trade_usd"]))
            continue
        out.append({"symbol": sym, "side": "sell" if delta < 0 else "buy", "shares": round(shares, 6), "price": px, "value": round(shares * px, 2), "reason": why,
                    "basis": "规则：你设定的持仓规则；可投资资金 $%.2f（股票 $%.2f + 现金 $%.2f），%s 现值 $%.2f，应持有 $%.2f，差 $%.2f，按 $%.2f 折合 %.4g 股。"
                    % (inv, val["stocks"], val["cash"], sym, cur, desired, abs(delta), px, shares)})
    return out, notes


def technical(closes, dates):
    """The signals from a stock's daily closes (oldest first): the drop from the one-year high (252 sessions), the 50 and 200 day averages
    and the date the 50 over 200 state last flipped. Fewer than 30 closes: nothing."""
    n = len(closes)
    if n < 30:
        return {}
    sma = lambda k, end: sum(closes[end - k:end]) / k
    out = {"date": dates[-1], "close": closes[-1], "from_high": closes[-1] / max(closes[-252:]) - 1}
    out["ma50"] = sma(50, n) if n >= 50 else None
    out["ma200"] = sma(200, n) if n >= 200 else None
    if out["ma50"] is not None and out["ma200"] is not None:
        out["uptrend"] = out["ma50"] > out["ma200"]
        cross, prev = None, None
        for end in range(200, n + 1):
            state = sma(50, end) > sma(200, end)
            if prev is not None and state != prev:
                cross = dates[end - 1]
            prev = state
        out["last_cross"] = cross
    return out


def reminders(val, pol, tech, source="腾讯日线"):
    """Reminder lines about each holding (they never create an order). tech maps a symbol to technical() of its closes."""
    out = []
    add = lambda sym, level, kind, text, basis="": out.append({"symbol": sym, "level": level, "kind": kind, "text": text, "basis": basis})
    for p in val["positions"]:
        sym = p["symbol"]
        if sym == RESERVE:
            continue
        if p["gain"] is not None and p["gain"] <= -pol["alert_drawdown_from_cost"]:
            add(sym, "warn", "亏损", "比平均成本 %.2f 低 %.0f%%" % (p["avg_cost"], -p["gain"] * 100),
                "规则：比平均成本低 %.0f%% 提醒。数据：平均成本 $%.2f（账本移动平均法），现价 $%.2f。" % (pol["alert_drawdown_from_cost"] * 100, p["avg_cost"], p["price"]))
        t = tech.get(sym) or {}
        if not t:
            add(sym, "warn", "数据", "取不到足够的日线数据")
            continue
        if t.get("from_high") is not None and t["from_high"] <= -pol["alert_drawdown_from_high"]:
            add(sym, "warn", "回撤", "比一年内最高点低 %.0f%%" % (-t["from_high"] * 100),
                "规则：比一年内最高点低 %.0f%% 提醒。数据：%s 收盘 $%.2f，近一年最高 $%.2f（%s，近 252 个交易日）。"
                % (pol["alert_drawdown_from_high"] * 100, t["date"], t["close"], t["close"] / (1 + t["from_high"]), source))
        if t.get("uptrend") is False:
            add(sym, "info", "趋势", "50 日线在 200 日线下方%s" % ("（%s 死叉）" % t["last_cross"] if t.get("last_cross") else ""),
                "数据：%s 的 50 日线 $%.2f、200 日线 $%.2f（收盘价的简单移动平均，%s）。只是提醒，不生成订单。" % (t["date"], t["ma50"], t["ma200"], source))
    return out


def price_checks(checks, symbols):
    """One entry per held US stock from the ledger's own cross-check of the closes: ok (True/False), or None when it could not be checked."""
    out = []
    for s in sorted(symbols):
        c = checks.get(s)
        if not c:
            continue
        if c.get("unchecked"):
            out.append({"symbol": s, "against": "", "ok": None, "text": "没能核对：%s" % (c.get("detail") or "只有一个行情来源")})
        elif c.get("mismatches") or c.get("missing"):
            bad = (c.get("mismatches") or [[]])[0]
            out.append({"symbol": s, "against": c.get("against", ""), "ok": False,
                        "text": "%s %s 的收盘价对不上：%s" % (s, bad[0] if bad else "", "；".join("%s 用 %s、%s %s" % (m[0], m[1], c.get("against", ""), m[2]) for m in (c.get("mismatches") or [])[:3]) or "有缺失的日期")})
        else:
            out.append({"symbol": s, "against": c.get("against", ""), "ok": True, "text": ""})
    return out


def review(pos, prices, demand, pol, funds, bars, checks, hkd_per_usd=7.8):
    """The whole check: valuation, orders, reminders and price checks. bars maps a symbol to [[date, open, high, low, close, volume], ...]."""
    val = valuation(pos, prices, demand, hkd_per_usd)
    orders, notes = proposals(val, pol, prices, funds)
    tech = {p["symbol"]: technical([b[4] for b in bars.get(p["symbol"], [])], [b[0] for b in bars.get(p["symbol"], [])]) for p in val["positions"]}
    dates = [t["date"] for t in tech.values() if t]
    return {"price_date": min(dates) if dates else None, "valuation": val, "proposals": orders, "notes": notes,
            "reminders": reminders(val, pol, tech), "price_check": price_checks(checks, {p["symbol"] for p in val["positions"]}), "policy": pol,
            "funds": sorted(funds)}
