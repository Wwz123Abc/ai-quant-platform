"""Your real holdings, read from the stock ledger (wwz.hk.cn) with its read-only key.

The key (LEDGER_TOKEN) is read from the environment or .env, like the other provider keys; it can only read
trades and cash (the ledger keeps no Treasuries or deposits any more). Each sync is saved, so analysis also works when the ledger cannot
be reached."""
import datetime as dt
import hashlib
import json
import os
import urllib.error
import urllib.request

from ..config import get_settings
from ..errors import DataSourceError, Unavailable


def _token():
    try:
        from dotenv import load_dotenv
        load_dotenv(".env", override=False)
    except ImportError:
        pass
    return os.environ.get("LEDGER_TOKEN", "").strip()


def configured():
    return bool(_token())


def snapshot_path():
    return get_settings().data_dir / "holdings" / "snapshot.json"


def fetch():
    token = _token()
    if not token:
        raise Unavailable("没有配置账本的只读访问密钥：在账本的“账号”页面创建，然后在 .env 里加一行 LEDGER_TOKEN=密钥")
    url = get_settings().ledger_url.rstrip("/") + "/api/holdings"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "User-Agent": "quantlab"})
    try:
        with urllib.request.urlopen(req, timeout=get_settings().http_timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise Unavailable("账本拒绝了只读访问密钥：可能已停用或被重新创建，请在账本里重新创建并更新 .env") from e
        raise DataSourceError("账本返回错误 %d" % e.code) from e
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise DataSourceError("连不上账本：%s" % getattr(e, "reason", e)) from e


def sync():
    """Fetches the holdings and saves them with the time they were read."""
    data = fetch()
    data["synced"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    p = snapshot_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def fingerprint(snapshot):
    """A digest of what the holdings are made of (the trades), not of when they were read."""
    body = {k: snapshot.get(k, []) for k in ("trades", "cash")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


def changed():
    """Reads the ledger and, when its trades differ from the saved copy (or there is none),
    saves the new copy as a sync. Returns whether it did."""
    data = fetch()
    p = snapshot_path()
    if p.exists():
        try:
            if fingerprint(json.loads(p.read_text(encoding="utf-8"))) == fingerprint(data):
                return False
        except ValueError:  # an unreadable copy is replaced
            pass
    data["synced"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def load(refresh=False):
    """The last saved holdings, synced first if there are none or refresh is set (and a key is configured)."""
    p = snapshot_path()
    if refresh or not p.exists():
        return sync()
    return json.loads(p.read_text(encoding="utf-8"))


def positions(snapshot):
    """Shares and average cost per stock from the trades, oldest first. A sale reduces shares at the average cost."""
    pos = {}
    for t in sorted(snapshot.get("trades", []), key=lambda t: (t.get("date", ""), t.get("createdAt", ""))):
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


def demand_usd(snapshot):
    """The ledger's demand deposit in USD, as its page shows it: the balances typed in, plus the US buys and sells recorded after
    the HSBC balance was typed (a buy takes its cost and fees out, a sale puts its proceeds in). Dividends are not in this feed."""
    docs = snapshot.get("cash") or []
    total = sum(float((d.get("balances") or {}).get("USD") or 0) for d in docs)
    bank = next((d for d in docs if "汇丰" in str(d.get("name", ""))), None)
    if bank and (bank.get("asOf") or bank.get("date")):
        since = str(bank.get("asOf") or str(bank["date"]) + "T23:59:59.999Z")
        for t in snapshot.get("trades", []):
            if (t.get("currency") or "USD") != "USD" or not (str(t.get("createdAt") or "") > since and str(t.get("date") or "") >= since[:10]):
                continue
            gross, fee = float(t.get("shares") or 0) * float(t.get("price") or 0), float(t.get("fees") or 0)
            total += gross - fee if t.get("side") == "sell" else -(gross + fee) if t.get("side") == "buy" else 0
    return round(max(total, 0.0), 2)


def usd(amount, currency):
    return amount if currency == "USD" else amount / get_settings().hkd_per_usd
