#!/usr/bin/env python3
"""持仓账本（AI量化交易分析平台）— self-hosted server.

Standard library only (Python 3.10+). Serves the ledger pages to registered accounts, keeps each account's
records in SQLite as small JSON documents grouped in collections, and refreshes prices, daily closes and
exchange rates from Tencent Finance (quotes, daily bars) and Sina Finance (FX, gold). Market data (closes,
daily bars, gold, USD/CNY) is shared by everyone; trades, settings and reading
notes belong to one account and only it can read them.

  python3 app.py serve [--host 127.0.0.1] [--port 5090]
  python3 app.py users                       # list the accounts
  python3 app.py reset-password NAME         # forgotten password: a one-time reset code, valid 24 hours
  python3 app.py delete-user NAME            # delete an account and all of its records
  python3 app.py registration on|off         # allow or stop new sign-ups
  python3 app.py import NAME seed.json       # load {collection: {doc_id: data}} into an account
  python3 app.py refresh NAME                # fetch market data for one account's holdings
  python3 app.py backup                      # copy the database to data/backups/, keep 30
  python3 app.py vision-key                  # turn on screenshot import: asks for a DeepSeek or DashScope API key
  python3 app.py vision-key off              # turn it off and forget the key
  python3 app.py alpaca-key [off]            # live US trades over WebSocket (Alpaca IEX): asks for the key ID and secret
"""
import concurrent.futures
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rules  # the holdings-rules check, in the file next to this one

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "ledger.db")
STATIC = os.path.join(ROOT, "static")
USER_COLLS = {"trades", "cash", "config", "reading", "plan"}
SHARED_COLLS = {"history", "candles", "watch", "actions", "checks"}  # market data: written only by the server, uid 0
PAGES = {"/": "index.html", "/index.html": "index.html", "/reading": "reading.html", "/account": "account.html", "/rules": "rules.html"}
PUBLIC_PAGES = {"/privacy": "privacy.html"}
ASSETS = {"calc.js": "text/javascript; charset=utf-8", "sitenav.js": "text/javascript; charset=utf-8",
          "font-sans700-1.woff2": "font/woff2"}  # Noto Sans SC Bold (SIL OFL), cut to the characters the site uses; the -1 is its version
ASSET_LINK_RE = re.compile(rb"/assets/([A-Za-z0-9_.-]+\.js)(?:\?v=[A-Za-z0-9]*)?")
_asset_versions = {}


def asset_version(name):
    """A fingerprint of an asset's content, so a page asks for a new URL whenever the file changes: assets are
    cached for a year, and a fixed URL would keep serving the old copy."""
    path = os.path.join(STATIC, name)
    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        return "0"
    if _asset_versions.get(name, (None,))[0] != stamp:
        with open(path, "rb") as f:
            _asset_versions[name] = (stamp, hashlib.sha256(f.read()).hexdigest()[:10])
    return _asset_versions[name][1]
NAME_RE = re.compile(r"^[A-Za-z0-9_一-鿿]{2,20}$")
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
SESSION_DAYS = 30
MAX_BODY = 256 * 1024
MAX_IMAGE_BODY = 6 * 1024 * 1024
MAX_IMPORT = 1000        # records in one import
MAX_USERS = 2000
MAX_DOCS = 5000          # records per account
REFRESH_GAP = 30         # seconds between two refreshes of one account
QUOTE_EVERY = 5          # seconds between automatic price updates while a market is open
EVENTS_MAX, EVENTS_BEAT, EVENTS_POLL, EVENTS_SLOTS = 600, 15, 0.25, 20   # push stream: lifetime, idle comment, version check, parallel streams
EVENTS_LIVE = 0.05       # live trades are in memory, so the stream looks for them far more often than it reads the version
_event_slots = threading.BoundedSemaphore(EVENTS_SLOTS)
RESET_HOURS = 24
HK, NY = ZoneInfo("Asia/Hong_Kong"), ZoneInfo("America/New_York")
write_lock = threading.Lock()
refresh_lock = threading.Lock()
fails = {}         # ip -> [count, first_time]: wrong passwords and reset codes
signups = {}       # ip -> [count, first_time]
last_refresh = {}  # uid -> time
holdings_calls = {}  # uid -> [count, first_time]: reads with a read-only key
key_fails = {}       # ip -> [count, first_time]: wrong read-only keys, kept apart so they never block a sign-in
VISION = {  # screenshot readers with an OpenAI-compatible API: name -> (base URL, model, name shown to users)
    "deepseek": ("https://api.deepseek.com", "deepseek-flash", "DeepSeek"),
    "dashscope": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-vl-max", "阿里云百炼（通义千问）"),
}
VISION_PER_DAY = 20      # screenshots per account per day
VISION_SITE_DAY = 300    # screenshots for the whole site per day
vision_used = {}         # (date, uid) -> count; (date, 0) is the whole site
VISION_PROMPT = (
    "你是交易记录提取器。从券商或银行 App 的成交截图中提取股票成交记录，只输出一个 JSON 数组，不要任何解释或 Markdown。"
    "每条记录的格式：{\"date\": \"成交日期 YYYY-MM-DD\", \"side\": \"buy 或 sell\", "
    "\"symbol\": \"股票代码，美股如 AAPL、BRK.B，港股用 4 位数字如 0700；看不到代码就填股票名称\", "
    "\"shares\": 成交数量, \"price\": 成交单价, \"fees\": 佣金、平台费、印花税等费用合计（看不到就填 null）, "
    "\"currency\": \"USD 或 HKD\", \"note\": \"成交单编号或指示编号，没有就填空字符串\"}。"
    "规则：只提取已经成交的记录，忽略未成交、已撤销的委托；不要输出账户号码、证券账号、银行卡号、姓名等个人信息；"
    "数字不要带千分位和货币符号；截图里没有成交记录就输出 []。"
)


# ---------------------------------------------------------------- storage
def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def columns(con, table):
    return [r[1] for r in con.execute("PRAGMA table_info(%s)" % table)]


def init_db():
    os.makedirs(DATA, exist_ok=True)
    with write_lock, db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, "
                    "pw TEXT NOT NULL DEFAULT '', created TEXT NOT NULL, reset_hash TEXT, reset_expires REAL)")
        old = columns(con, "docs")
        if old and "uid" not in old:
            migrate_single_user(con)
        con.execute("CREATE TABLE IF NOT EXISTS docs (uid INTEGER NOT NULL, coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, "
                    "updated TEXT NOT NULL, PRIMARY KEY (uid, coll, id))")
        old = columns(con, "sessions")
        if old and "uid" not in old:
            con.execute("DROP TABLE sessions")
        con.execute("CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, uid INTEGER NOT NULL, expires REAL NOT NULL)")
        con.execute("CREATE TABLE IF NOT EXISTS read_tokens (uid INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, created TEXT NOT NULL, "
                    "last_used REAL)")


def migrate_single_user(con):
    """Version 1 kept one ledger behind one password; its records become the account "admin"."""
    r = con.execute("SELECT v FROM meta WHERE k='password'").fetchone()
    con.execute("INSERT INTO users(name, pw, created) VALUES('admin', ?, ?)", (r["v"] if r else "", now_iso()))
    uid = con.execute("SELECT id FROM users WHERE name='admin'").fetchone()["id"]
    con.execute("CREATE TABLE docs_v2 (uid INTEGER NOT NULL, coll TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, "
                "updated TEXT NOT NULL, PRIMARY KEY (uid, coll, id))")
    con.execute("INSERT INTO docs_v2 SELECT CASE WHEN coll IN ('history', 'candles', 'watch') THEN 0 ELSE ? END, coll, id, data, updated "
                "FROM docs", (uid,))
    con.execute("DROP TABLE docs")
    con.execute("ALTER TABLE docs_v2 RENAME TO docs")
    con.execute("DELETE FROM meta WHERE k IN ('password', 'version')")
    code = os.path.join(DATA, "setup-code.txt")
    if os.path.exists(code):
        os.remove(code)
    print('moved the single-user ledger into the account "admin"' + ("" if r else "; it has no password yet: run reset-password admin"), flush=True)


def get_meta(k):
    with db() as con:
        r = con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else None


def set_meta(k, v):
    with write_lock, db() as con:
        con.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def bump(uid):
    k = "version:%d" % uid
    set_meta(k, str(int(get_meta(k) or 0) + 1))


def now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def list_docs(uid, coll):
    with db() as con:
        rows = con.execute("SELECT id, data FROM docs WHERE uid=? AND coll=? ORDER BY id", (uid, coll)).fetchall()
    return [{"id": r["id"], "data": json.loads(r["data"])} for r in rows]


def get_doc(uid, coll, id_):
    with db() as con:
        r = con.execute("SELECT data FROM docs WHERE uid=? AND coll=? AND id=?", (uid, coll, id_)).fetchone()
    return json.loads(r["data"]) if r else None


def put_doc(uid, coll, id_, data, merge=False):
    with write_lock, db() as con:
        if merge:
            r = con.execute("SELECT data FROM docs WHERE uid=? AND coll=? AND id=?", (uid, coll, id_)).fetchone()
            data = {**(json.loads(r["data"]) if r else {}), **data}
        con.execute("INSERT INTO docs(uid,coll,id,data,updated) VALUES(?,?,?,?,?) ON CONFLICT(uid,coll,id) DO UPDATE "
                    "SET data=excluded.data, updated=excluded.updated", (uid, coll, id_, json.dumps(data, ensure_ascii=False), now_iso()))
    bump(uid)
    return data


def del_doc(uid, coll, id_):
    with write_lock, db() as con:
        con.execute("DELETE FROM docs WHERE uid=? AND coll=? AND id=?", (uid, coll, id_))
    bump(uid)


def count_docs(uid):
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM docs WHERE uid=?", (uid,)).fetchone()[0]


def user_symbols(uid):
    """Symbols this account has traded: the only closes and daily bars it may read."""
    return {str(d["data"].get("symbol", "")).upper() for d in list_docs(uid, "trades")}


# ---------------------------------------------------------------- accounts
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 240000).hex()


def check_hash(secret, stored):
    if not stored:
        hash_pw(secret)  # same work as a real check, so a missing account does not answer faster
        return False
    return hmac.compare_digest(hash_pw(secret, stored.split("$", 1)[0]), stored)


def get_user(name):
    with db() as con:
        return con.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()


def get_user_by_id(uid):
    with db() as con:
        return con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()


def user_count():
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def registration_open():
    return get_meta("registration") != "off"


def create_user(name, pw_hash):
    try:
        with write_lock, db() as con:
            return con.execute("INSERT INTO users(name, pw, created) VALUES(?,?,?)", (name, pw_hash, now_iso())).lastrowid
    except sqlite3.IntegrityError:
        return None


def set_password(uid, pw_hash):
    """New password; every device signed in to this account is signed out."""
    with write_lock, db() as con:
        con.execute("UPDATE users SET pw=?, reset_hash=NULL, reset_expires=NULL WHERE id=?", (pw_hash, uid))
        con.execute("DELETE FROM sessions WHERE uid=?", (uid,))


def set_reset_code(uid):
    code = secrets.token_hex(4)
    with write_lock, db() as con:
        con.execute("UPDATE users SET reset_hash=?, reset_expires=? WHERE id=?", (hash_pw(code), time.time() + RESET_HOURS * 3600, uid))
        con.execute("DELETE FROM sessions WHERE uid=?", (uid,))
    return code


def delete_user(uid):
    with write_lock, db() as con:
        con.execute("DELETE FROM docs WHERE uid=?", (uid,))
        con.execute("DELETE FROM sessions WHERE uid=?", (uid,))
        con.execute("DELETE FROM read_tokens WHERE uid=?", (uid,))
        con.execute("DELETE FROM users WHERE id=?", (uid,))
        con.execute("DELETE FROM meta WHERE k=?", ("version:%d" % uid,))
        con.execute("DELETE FROM meta WHERE k='platform_owner' AND v=?", (str(uid),))


STARTED = time.time()


def system_status():
    """What the owner's status panel shows: the newest local backup, the off-site copy and the last restore drill
    (as the backup scripts recorded them), the deployed commit and when the service started."""
    def stamp(t):
        return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="seconds")

    def read_json(name):
        try:
            with open(os.path.join(DATA, name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None
    d = os.path.join(DATA, "backups")
    files = sorted(f for f in os.listdir(d) if f.startswith("ledger-") and f.endswith(".db")) if os.path.isdir(d) else []
    try:
        with open(os.path.join(ROOT, ".deployed"), encoding="utf-8") as f:
            deployed = f.read().strip()[:7]
    except OSError:
        deployed = ""
    return {
        "backup": {"file": files[-1], "time": stamp(os.path.getmtime(os.path.join(d, files[-1]))), "count": len(files)} if files else None,
        "offsite": read_json("offsite.json"), "drill": read_json("drill.json"), "sources": read_json("sources.json"),
        "deployed": deployed, "started": stamp(STARTED), "now": stamp(time.time()),
    }


def platform_owner(uid):
    """The one account that may open the quant platform at /lab/ (set with `app.py platform-owner NAME`)."""
    return bool(uid) and get_meta("platform_owner") == str(uid)


def rules_policy(uid):
    return rules.policy_of(json.loads(get_meta("rules_policy:%d" % uid) or "null"))


def rules_review(uid):
    """The holdings checked against this account's rules, from its own records (no stored copy: it is as fresh as they are)."""
    docs = list_docs(uid, "trades")
    cfg = get_doc(uid, "config", "main") or {}
    pol = rules_policy(uid)
    pos = rules.positions(trades_for_programs(docs))
    prices = {s: float(v) for s, v in (cfg.get("prices") or {}).items() if v}
    names = {s: str((m or {}).get("name", "")).upper() for s, m in (cfg.get("quotes") or {}).items()}
    held = [p["symbol"] for p in pos]
    funds = {s for s in held if s in pol["uncapped"] or "ETF" in names.get(s, "")}   # ETFs never get an order
    bars = {s: ((get_doc(0, "candles", s) or {}).get("bars") or []) for s in held}
    checks = {s: (get_doc(0, "checks", s) or {}) for s in held}
    demand = rules.demand_usd([d["data"] for d in list_docs(uid, "cash")], [d["data"] for d in docs])
    out = rules.review(pos, prices, demand, pol, funds, bars, checks, float(cfg.get("fx") or 7.8))
    out["at"] = now_iso()
    return out


def trades_for_programs(docs):
    """Buys and sells as a program that knows only those should read them: dividends and splits left out, and every
    split after a trade already applied to it (shares times the ratio, price divided by it), so positions and average
    costs come out as they are today. A split takes effect on its date, so trades on that date are already split."""
    splits = []
    for d in docs:
        x = d["data"]
        try:
            k = float(x.get("to")) / float(x.get("from"))
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if x.get("side") == "split" and k > 0:
            splits.append((x.get("symbol"), str(x.get("date", "")), k))
    out = []
    for d in docs:
        t = {"id": d["id"], **d["data"]}
        if t.get("side") not in ("buy", "sell"):
            continue
        k = 1.0
        for sym, day, r in splits:
            if sym == t.get("symbol") and str(t.get("date", "")) < day:
                k *= r
        if k != 1.0:
            t["shares"], t["price"], t["split_factor"] = float(t["shares"]) * k, float(t["price"]) / k, k
        out.append(t)
    return out


# ---------------------------------------------------------------- read-only keys
# One per account, for the owner's own programs: it reads trades and cash through
# GET /api/holdings and nothing else. Only its SHA-256 is stored; the key itself is shown once, when created.

def read_token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def create_read_token(uid):
    token = "lrt_" + secrets.token_urlsafe(32)
    with write_lock, db() as con:
        con.execute("INSERT OR REPLACE INTO read_tokens(uid, hash, created, last_used) VALUES(?,?,?,NULL)",
                    (uid, read_token_hash(token), now_iso()))
    return token


def read_token_info(uid):
    with db() as con:
        r = con.execute("SELECT created, last_used FROM read_tokens WHERE uid=?", (uid,)).fetchone()
    return {"exists": bool(r), "created": r[0] if r else None, "last_used": r[1] if r else None}


def revoke_read_token(uid):
    with write_lock, db() as con:
        con.execute("DELETE FROM read_tokens WHERE uid=?", (uid,))


def read_token_uid(token):
    if not token.startswith("lrt_") or len(token) > 100:
        return None
    with write_lock, db() as con:
        r = con.execute("SELECT uid FROM read_tokens WHERE hash=?", (read_token_hash(token),)).fetchone()
        if r:
            con.execute("UPDATE read_tokens SET last_used=? WHERE uid=?", (time.time(), r[0]))
    return r[0] if r else None


def new_session(uid):
    token = secrets.token_urlsafe(32)
    with write_lock, db() as con:
        con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
        con.execute("INSERT INTO sessions(token, uid, expires) VALUES(?,?,?)", (token, uid, time.time() + SESSION_DAYS * 86400))
    return token


def session_uid(token):
    if not token:
        return None
    with db() as con:
        r = con.execute("SELECT uid, expires FROM sessions WHERE token=?", (token,)).fetchone()
    return r["uid"] if r and r["expires"] > time.time() else None


def drop_session(token):
    with write_lock, db() as con:
        con.execute("DELETE FROM sessions WHERE token=?", (token,))


def too_many(book, ip, limit, window):
    c = book.get(ip)
    if c and time.time() - c[1] > window:
        book.pop(ip, None)
        return False
    return bool(c and c[0] >= limit)


def note(book, ip):
    c = book.setdefault(ip, [0, time.time()])
    c[0] += 1


def locked_out(ip):
    return too_many(fails, ip, 5, 900)


# ---------------------------------------------------------------- market data
def fetch(url, referer="https://gu.qq.com/", encoding="gbk"):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode(encoding, errors="replace")


def is_hk(sym):
    return sym.isdigit()


def tq_code(sym):
    return "hk" + sym.zfill(5) if is_hk(sym) else "us" + sym


INTRADAY_TTL = 5         # seconds a stock's minute prices are reused between requests
_minutes = {}            # sym -> (fetched at, series)
_minutes_lock = threading.Lock()


def minute_series(sym):
    """The minute-by-minute prices of the latest session of one stock, from Tencent:
    {"date", "open", "close", "points": [[epoch seconds, price], ...]}. open and close are the session's regular hours
    (09:30-16:00 in New York or Hong Kong) so a chart can leave room for the minutes still to come."""
    now = time.time()
    with _minutes_lock:
        hit = _minutes.get(sym)
        if hit and now - hit[0] < INTRADAY_TTL:
            return hit[1]
    hk, code = is_hk(sym), tq_code(sym)
    j = json.loads(fetch("https://web.ifzq.gtimg.cn/appstock/app/%s/query?code=%s" % ("hkMinute" if hk else "UsMinute", code)))
    inner = ((list((j.get("data") or {}).values()) or [{}])[0] or {}).get("data") or {}
    rows, stamp = inner.get("data") or [], str(inner.get("date") or "")
    if not rows or not re.fullmatch(r"\d{8}", stamp):
        raise ValueError("腾讯财经没有返回分时数据")
    tz = HK if hk else NY
    y, m, d = int(stamp[:4]), int(stamp[4:6]), int(stamp[6:])
    at = lambda hh, mm: int(dt.datetime(y, m, d, hh, mm, tzinfo=tz).timestamp())
    points = []
    for line in rows:
        f = line.split()
        try:
            price = float(f[1])
            ts = at(int(f[0][:2]), int(f[0][2:4]))
        except (IndexError, ValueError):
            continue
        if price > 0:
            points.append([ts, price])
    out = {"date": "%04d-%02d-%02d" % (y, m, d), "open": at(9, 30), "close": at(16, 0), "points": points}
    with _minutes_lock:
        _minutes[sym] = (now, out)
    return out


def in_session(sym, now=None):
    """Whether the stock's regular session is under way right now."""
    if is_hk(sym):
        t = (now or dt.datetime.now(HK)).astimezone(HK)
        m = t.hour * 60 + t.minute
        return t.weekday() < 5 and (570 <= m < 720 or 780 <= m < 960)
    t = (now or dt.datetime.now(NY)).astimezone(NY)
    m = t.hour * 60 + t.minute
    return t.weekday() < 5 and 570 <= m < 960


def quotes(symbols):
    """Latest price per symbol from Tencent: {sym: {price, date, kind, currency, name, code}}."""
    out, errors = {}, {}
    if not symbols:
        return out, errors
    text = fetch("https://qt.gtimg.cn/q=" + ",".join(tq_code(s) for s in symbols))
    by_code = {}
    for line in text.split(";"):
        if '="' not in line:
            continue
        key, val = line.strip().split('="', 1)
        by_code[key.replace("v_", "", 1)] = val.rstrip('"').split("~")
    for s in symbols:
        f = by_code.get(tq_code(s))
        try:
            price = float(f[3])
            if not price > 0:
                raise ValueError("no price")
            stamp = f[30].replace("/", "-")[:10]
            hk = is_hk(s)
            out[s] = {"price": price, "date": stamp, "currency": "HKD" if hk else (f[35] or "USD"), "name": f[1],
                      "code": f[2], "kind": "live" if in_session(s) else "close"}
        except Exception:
            errors[s] = "腾讯财经没有返回这只股票的价格"
    return out, errors


def daily_bars(sym, code, days=320):
    """Unadjusted daily bars from Tencent as [date, open, high, low, close, volume]."""
    param = ("hk" + sym.zfill(5)) if is_hk(sym) else ("us" + code)
    j = json.loads(fetch("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d," % (param, days)))
    rows = next(iter(j["data"].values())).get("day") or []
    out = []
    for r in rows:
        o, c, hi, lo, v = (float(x) for x in r[1:6])  # Tencent order: date, open, close, high, low, volume
        if min(o, c, hi, lo) > 0:
            out.append([r[0], round(o, 4), round(hi, 4), round(lo, 4), round(c, 4), int(v)])
    return out


def us_splits(sym):
    """Share splits and reverse splits from Sina's adjustment factors, as [date, from, to] oldest first: the split
    factor steps by the split ratio on the date it takes effect."""
    try:
        text = fetch("https://finance.sina.com.cn/us_stock/company/reinstatement/%s_qfq.js" % sym.replace(".", "_"),
                     referer="https://finance.sina.com.cn/")
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no factors: never split or paid
            return []
        raise
    m = re.search(r"=\s*(\{.*\})", text, re.S)
    rows = sorted((d["d"], float(d["f"])) for d in (json.loads(m.group(1)).get("data") or [])) if m else []
    out = []
    for (_, f0), (day, f1) in zip(rows, rows[1:]):
        if f0 > 0 and f1 > 0 and abs(f1 / f0 - 1) > 0.01:
            k = f1 / f0
            out.append([day, 1, round(k, 4)] if k > 1 else [day, round(1 / k, 4), 1])
    return out


def us_dividends(sym):
    """Cash dividends per share from the same Sina adjustment rows, as [exDate, "", perShare] oldest first. Each row holds the
    running total of the dividends paid from its date on (c, zero or negative, with the split factor f); the step between a
    row and the next older one is the dividend that went ex on the newer row's date. A step across a split is skipped (its
    units differ), and so is a row that does not step the right way (a stale file): a missing dividend is better than a wrong one."""
    try:
        text = fetch("https://finance.sina.com.cn/us_stock/company/reinstatement/%s_qfq.js" % sym.replace(".", "_"),
                     referer="https://finance.sina.com.cn/")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    m = re.search(r"=\s*(\{.*\})", text, re.S)
    rows = sorted(((d["d"], float(d["f"]), float(d.get("c") or 0)) for d in (json.loads(m.group(1)).get("data") or [])), reverse=True) if m else []
    out = []
    for (day, f1, c1), (_, f0, c0) in zip(rows, rows[1:]):
        per = (c1 - c0) / f1 if f1 > 0 else 0
        if abs(f1 - f0) < 1e-9 and per > 1e-6:
            out.append([day, "", round(per, 6)])
    return sorted(out)


CHECK_DAYS, CHECK_TOLERANCE, STALE_DAYS = 5, 0.002, 6
LAG_DAYS = 4  # how far the second source may trail on its newest days (a long weekend) before they count as missing


def sina_quote(sym):
    """Latest US price from Sina's real-time quote as {price, date}: the day is the New York day of the quote's time."""
    text = fetch("https://hq.sinajs.cn/list=gb_" + sym.lower().replace(".", "$"), referer="https://finance.sina.com.cn/")
    f = text.split('="', 1)[1].rsplit('"', 1)[0].split(",")
    price = float(f[1])
    if not price > 0:
        raise ValueError("no price")
    at = dt.datetime.strptime(f[3], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(ZoneInfo("America/New_York"))
    return {"price": price, "date": at.date().isoformat()}


def sina_quotes(symbols):
    """Latest US prices for several stocks in one Sina request, as {sym: {price, date, currency, name, code, kind: "live"}}.
    Sina is the fastest free source (about 4 s behind the trade, Tencent about 10 s). A stock Sina does not answer is left out,
    and any failure gives {}: the caller then asks Tencent."""
    out = {}
    if not symbols:
        return out
    try:
        text = fetch("https://hq.sinajs.cn/list=" + ",".join("gb_" + s.lower().replace(".", "$") for s in symbols), referer="https://finance.sina.com.cn/")
        by_code = {}
        for line in text.split(";"):
            if '="' in line:
                key, val = line.strip().split('="', 1)
                by_code[key.rsplit("gb_", 1)[-1]] = val.rstrip('"').split(",")
        for s in symbols:
            f = by_code.get(s.lower().replace(".", "$"))
            try:
                price = float(f[1])
                at = dt.datetime.strptime(f[3], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Shanghai")).astimezone(ZoneInfo("America/New_York"))
            except Exception:
                continue
            if price > 0:
                out[s] = {"price": price, "date": at.date().isoformat(), "currency": "USD", "name": "", "code": s, "kind": "live", "source": "新浪财经", "ts": at.timestamp()}
    except Exception:
        return {}
    return out


def nasdaq_quote(sym):
    """Last sale from Nasdaq's quote service as {price, date}, or None when it does not know the symbol."""
    for kind in ("stocks", "etf"):
        j = json.loads(fetch("https://api.nasdaq.com/api/quote/%s/info?assetclass=%s" % (urllib.parse.quote(sym), kind),
                             referer="https://www.nasdaq.com/", encoding="utf-8"))
        p = ((j.get("data") or {}).get("primaryData")) or {}
        m = re.search(r"([A-Za-z]{3}) (\d{1,2}), (\d{4})", str(p.get("lastTradeTimestamp") or ""))
        try:
            price = float(str(p.get("lastSalePrice") or "").replace("$", "").replace(",", ""))
        except ValueError:
            continue
        if price > 0 and m:
            return {"price": price, "date": dt.datetime.strptime(" ".join(m.groups()), "%b %d %Y").date().isoformat()}
    return None


# The sources tried in turn for a US price Tencent did not give: Sina, then Nasdaq.
BACKUP_QUOTES = (("新浪财经", sina_quote), ("纳斯达克", nasdaq_quote))


def backup_quote(sym):
    """A price for one US stock from the first backup source that has it, as quotes() gives it plus "source"; None if none does."""
    for name, get in BACKUP_QUOTES:
        try:
            x = get(sym)
        except Exception:
            x = None
        if x and x.get("price", 0) > 0:
            return {"price": x["price"], "date": x["date"], "currency": "USD", "name": "", "code": sym,
                    "kind": "live" if in_session(sym) else "close", "source": name}
    return None


def safe_quotes(symbols):
    """quotes(), but a Tencent outage gives every symbol an error instead of raising, so the backups can take over."""
    try:
        return quotes(symbols)
    except Exception as e:
        return {}, {s: "腾讯财经取不到：%s" % str(e)[:80] for s in symbols}


def parse_sina_daily(text):
    """Sina's US daily K-line JSONP (var _X=([{"d":..,"o":..,"h":..,"l":..,"c":..,"v":..}, ...]);) as daily_bars rows."""
    start, end = text.find("("), text.rfind(")")
    rows = json.loads(text[start + 1:end]) if 0 <= start < end else []
    out = []
    for r in rows or []:
        try:
            o, hi, lo, c, v = (float(r[k]) for k in ("o", "h", "l", "c", "v"))
        except (KeyError, TypeError, ValueError):
            continue
        if DATE_RE.match(str(r.get("d", ""))) and min(o, hi, lo, c) > 0:
            out.append([r["d"], round(o, 4), round(hi, 4), round(lo, 4), round(c, 4), int(v)])
    return out


def nasdaq_bars(sym, days=320):
    """Unadjusted daily bars of a US stock from Nasdaq, in the same form as daily_bars (oldest first); [] when it has none."""
    end = dt.datetime.now(NY).date()
    start = end - dt.timedelta(days=int(days * 1.5) + 10)
    for kind in ("stocks", "etf"):
        j = json.loads(fetch("https://api.nasdaq.com/api/quote/%s/historical?assetclass=%s&fromdate=%s&limit=%d&todate=%s"
                             % (urllib.parse.quote(sym), kind, start, days + 10, end), referer="https://www.nasdaq.com/", encoding="utf-8"))
        out = []
        for r in (((j.get("data") or {}).get("tradesTable") or {}).get("rows")) or []:
            try:
                m, d, y = r["date"].split("/")
                o, c, hi, lo = (float(str(r[k]).replace("$", "").replace(",", "")) for k in ("open", "close", "high", "low"))
                v = int(str(r.get("volume") or "0").replace(",", "") or 0)
            except (KeyError, ValueError):
                continue
            if min(o, c, hi, lo) > 0:
                out.append(["%s-%s-%s" % (y, m, d), round(o, 4), round(hi, 4), round(lo, 4), round(c, 4), v])
        if out:
            return sorted(out)[-days:]
    return []


def sina_bars(sym, days=320):
    """Unadjusted daily bars of a US stock from Sina, in the same form as daily_bars."""
    name = re.sub(r"[^A-Za-z0-9]", "_", sym)
    url = "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/var%%20_%s=/US_MinKService.getDailyK?symbol=%s&type=daily" % (
        name, urllib.parse.quote(sym))
    return parse_sina_daily(fetch(url, referer="https://finance.sina.com.cn/", encoding="utf-8"))[-days:]


def retrying(get, tries=3, wait=2):
    """get() with a few more tries after a short wait: a burst of failures from one source is usually over in seconds."""
    for i in range(tries):
        try:
            return get()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(wait * (i + 1))


def pick_bars(sym, code):
    """Daily bars of a US stock from the first two sources that answer, in the order Tencent, Sina, Nasdaq:
    ([(name, short name, bars), ...], problems). The first is the one used; the second is only there to check it, so
    when Tencent is down the other two still check each other and nothing is left unchecked."""
    problems, got = [], []
    sources = (("腾讯财经", "腾讯", lambda n: daily_bars(sym, code, n)), ("新浪财经", "新浪", lambda n: sina_bars(sym, n)),
               ("纳斯达克", "纳斯达克", lambda n: nasdaq_bars(sym, n)))
    for name, short, get in sources:
        if len(got) == 2:
            break
        n = 320 if not got else CHECK_DAYS + 5
        try:
            bars = retrying(lambda: get(n), tries=3 if name == "腾讯财经" else 2)
        except Exception as e:
            problems.append("%s：%s" % (name, str(e)[:80]))
            continue
        if bars:
            got.append((name, short, bars))
        else:
            problems.append("%s：没有数据" % name)
    return got, problems


def second_source(sym, code, days):
    """Daily bars from a source other than Tencent: Sina, else Nasdaq. Returns (name, bars, problems), where
    problems says what failed on the way; bars is [] when neither answered."""
    problems = []
    for name, get in (("新浪财经", lambda: sina_bars(sym, days)), ("纳斯达克", lambda: nasdaq_bars(sym, days))):
        try:
            bars = get()
        except Exception as e:
            problems.append("%s：%s" % (name, e))
            continue
        if bars:
            return name, bars, problems
        problems.append("%s：没有数据" % name)
    return "", [], problems


def cross_check(bars, other, today, other_name="第二来源", primary="腾讯"):
    """The used source's last CHECK_DAYS closes (Tencent's unless it was down) against a second source's: {days,
    mismatches: [[date, used, other]], missing: [[date, primary or other_name]], latest, stale}. A close differing by more than CHECK_TOLERANCE is a
    mismatch; a date one source has and the other lacks is missing, except the newest days the second source has
    not published yet (it can lag Tencent by hours) while it is at most LAG_DAYS behind: those wait for the next
    refresh. The latest close older than STALE_DAYS calendar days is stale."""
    a = {b[0]: b[4] for b in bars[-CHECK_DAYS:]}
    b = {r[0]: r[4] for r in other[-CHECK_DAYS:]}
    lo = max(min(a) if a else "", min(b) if b else "")
    behind = bool(a and b) and (dt.date.fromisoformat(max(a)) - dt.date.fromisoformat(max(b))).days <= LAG_DAYS
    days, mismatches, missing = [], [], []
    for d in sorted(d for d in set(a) | set(b) if d >= lo):
        if d not in a:
            missing.append([d, primary])
        elif d not in b:
            if behind and d > max(b):
                continue
            missing.append([d, other_name])
        elif abs(a[d] / b[d] - 1) > CHECK_TOLERANCE:
            mismatches.append([d, a[d], b[d]])
        days.append(d)
    latest = max(a) if a else ""
    stale = not latest or (dt.date.fromisoformat(today) - dt.date.fromisoformat(latest)).days > STALE_DAYS
    return {"days": days, "mismatches": mismatches, "missing": missing, "latest": latest, "stale": stale}


def gold_bars():
    """COMEX gold futures (front month) daily bars from Sina since 2016, as [date, open, high, low, close]."""
    text = fetch("https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_GC=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=GC",
                 referer="https://finance.sina.com.cn/")
    rows = json.loads(text[text.index("(") + 1:text.rindex(")")])
    out = []
    for r in rows:
        o, hi, lo, c = (float(r[k]) for k in ("open", "high", "low", "close"))
        if min(o, hi, lo, c) > 0:
            out.append([r["date"], o, hi, lo, c])
    return out


def usdcny_bars(since="2005-07-21"):
    """Onshore USD/CNY daily bars from Sina since the 2005 exchange-rate reform, as [date, open, high, low, close]."""
    text = fetch("https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/var%20_fx=/NewForexService.getDayKLine?symbol=fx_susdcny",
                 referer="https://finance.sina.com.cn/")
    body = text[text.index('("') + 2:text.rindex('")')]
    out = []
    for row in body.split("|"):
        f = row.split(",")
        if len(f) < 5 or f[0] < since:
            continue
        o, lo, hi, c = (float(x) for x in f[1:5])  # Sina order: date, open, low, high, close
        if min(o, lo, hi, c) > 0:
            out.append([f[0], o, hi, lo, c])
    return out


def _tencent_fx(pair):
    f = fetch("https://qt.gtimg.cn/q=wh" + pair).split('="', 1)[1].split("~")
    return float(f[3])


def _open_fx(code):
    return float(json.loads(fetch("https://open.er-api.com/v6/latest/USD", encoding="utf-8"))["rates"][code])


# Where each rate is taken from when the first source fails (Sina is the first for USD/HKD, Sina's bars for USD/CNY).
FX_BACKUPS = {"USDHKD": (("腾讯财经", lambda: _tencent_fx("USDHKD")), ("open.er-api", lambda: _open_fx("HKD"))),
              "USDCNY": (("腾讯财经", lambda: _tencent_fx("USDCNY")), ("open.er-api", lambda: _open_fx("CNY")))}


def fx_backup(pair, lo, hi):
    """The rate of pair from the first backup source that answers with a plausible number, or None."""
    for _, get in FX_BACKUPS[pair]:
        try:
            r = get()
        except Exception:
            continue
        if lo <= r <= hi:
            return r
    return None


def fx_rates():
    try:
        text = fetch("https://hq.sinajs.cn/list=fx_susdhkd", referer="https://finance.sina.com.cn/")
        rates = {}
        for line in text.split(";"):
            if "hq_str_fx_s" in line and '="' in line:
                name = line.split("hq_str_fx_s", 1)[1].split("=", 1)[0]
                f = line.split('="', 1)[1].rstrip('"').split(",")
                rates[name.upper()] = float(f[1])
        if 7.7 <= rates.get("USDHKD", 0) <= 7.9:
            return rates
    except Exception:
        pass
    r = fx_backup("USDHKD", 7.7, 7.9)
    if r is None:
        raise ValueError("新浪、腾讯、open.er-api 都取不到港元汇率")
    return {"USDHKD": r}


def check_sources(today=None):
    """Calls every outside data source once with a known stock and checks the answer is there, well formed and
    fresh (a close no older than STALE_DAYS). Main and cross-check sources must work; a stand-in that fails is
    noted but is not a problem while the main ones work. Returns [{name, role, ok, detail, ms}]."""
    today = today or dt.datetime.now(NY).date().isoformat()

    def fresh(day):
        return bool(day) and (dt.date.fromisoformat(today) - dt.date.fromisoformat(day[:10])).days <= STALE_DAYS

    def tencent_quote():
        q, errs = quotes(["QQQM", "0700"])
        bad = [s for s in ("QQQM", "0700") if s not in q or not fresh(q[s]["date"])]
        assert not bad, "没有拿到或不是最新：%s %s" % (bad, errs)
        return "QQQM %.2f（%s），腾讯控股 %.2f 港元" % (q["QQQM"]["price"], q["QQQM"]["date"], q["0700"]["price"])

    def bars_check(get, label):
        b = get()
        assert b and fresh(b[-1][0]), "最新一根是 %s" % (b[-1][0] if b else "没有数据")
        return "%s 收盘 %.2f（%s）" % (label, b[-1][4], b[-1][0])

    def splits():
        got = us_splits("NFLX")
        assert ["2025-11-17", 1, 10.0] in got, "NFLX 2025-11-17 一拆十不在结果里：%s" % got[-3:]
        return "NFLX 共 %d 次拆股，含 2025-11-17 一拆十" % len(got)

    def hkd():
        r = fx_rates().get("USDHKD", 0)
        assert 7.7 <= r <= 7.9, "美元兑港元 %s 不在 7.7～7.9" % r
        return "美元兑港元 %.4f" % r

    checks = [
        ("腾讯实时报价", "主", tencent_quote),
        ("腾讯日 K 线", "主", lambda: bars_check(lambda: daily_bars("QQQM", "QQQM.OQ", 10), "QQQM")),
        ("新浪日 K 线", "核对", lambda: bars_check(lambda: sina_bars("QQQM", 10), "QQQM")),
        ("新浪拆股记录", "主", splits),
        ("新浪美元兑港元", "主", hkd),
        ("新浪美元兑人民币", "主", lambda: bars_check(lambda: [[b[0], 0, 0, 0, b[4]] for b in usdcny_bars("2026-01-01")], "美元兑人民币")),
        ("新浪黄金期货", "主", lambda: bars_check(lambda: [[b[0], 0, 0, 0, b[4]] for b in gold_bars()], "黄金")),
        ("纳斯达克日 K 线", "备用", lambda: bars_check(lambda: nasdaq_bars("QQQM", 10), "QQQM")),
        ("纳斯达克报价", "备用", lambda: "QQQM %.2f" % (nasdaq_quote("QQQM") or {})["price"]),
    ]
    out = []
    for name, role, run in checks:
        t0 = time.time()
        try:
            detail, ok = run(), True
        except Exception as e:
            detail, ok = str(e) or e.__class__.__name__, False
        out.append({"name": name, "role": role, "ok": ok, "detail": str(detail)[:160], "ms": int((time.time() - t0) * 1000)})
    return out


def record_sources():
    results = check_sources()
    path = os.path.join(DATA, "sources.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"time": now_iso(), "results": results}, f, ensure_ascii=False)
    os.replace(path + ".tmp", path)
    return results


def refresh_market(uid):
    """Update one account's prices, quotes and rates, and the shared closes, daily bars, gold and USD/CNY."""
    trades = [d["data"] for d in list_docs(uid, "trades")]
    cfg = get_doc(uid, "config", "main") or {}
    traded = sorted({s for s in (str(t.get("symbol", "")).upper() for t in trades) if SYMBOL_RE.match(s)})
    symbols = sorted(set(traded) | {s for s in (cfg.get("prices") or {}) if SYMBOL_RE.match(s)})
    report = {"updated": {}, "kept_manual": [], "errors": {}, "history": {}}
    q, errs = safe_quotes(symbols)
    for s in [s for s in errs if not is_hk(s)]:
        x = backup_quote(s)
        if x:
            q[s] = x
            del errs[s]
            continue
        name, bars, _ = second_source(s, s, 3)
        if bars:
            q[s] = {"price": bars[-1][4], "date": bars[-1][0], "currency": "USD", "name": "", "code": s, "kind": "close", "source": name}
            del errs[s]
    report["errors"].update(errs)
    prices, quotes_meta = dict(cfg.get("prices") or {}), dict(cfg.get("quotes") or {})
    for s, x in q.items():
        old = quotes_meta.get(s) or {}
        if old.get("source") == "手动" and str(old.get("date", "")) > x["date"]:
            report["kept_manual"].append(s)
            continue
        prices[s] = x["price"]
        quotes_meta[s] = {"date": x["date"], "kind": x["kind"], "source": x.get("source", "腾讯财经"), "currency": x["currency"],
                          "name": x["name"] or (quotes_meta.get(s) or {}).get("name", "")}
        report["updated"][s] = {"price": x["price"], "date": x["date"], "kind": x["kind"]}
    patch = {"prices": prices, "quotes": quotes_meta, "updatedAt": now_iso(), "source": "腾讯财经、新浪财经"}
    try:
        r = fx_rates()
        if 7.7 <= r.get("USDHKD", 0) <= 7.9:
            patch["fx"] = round(r["USDHKD"], 4)
        report["fx"] = {"USDHKD": patch.get("fx")}
    except Exception as e:
        report["errors"]["fx"] = "汇率取不到：%s" % e
    put_doc(uid, "config", "main", patch, merge=True)
    try:
        g = gold_bars()
        if g:
            put_doc(0, "watch", "GC", {"name": "纽约黄金期货（COMEX 近月）", "unit": "美元/盎司", "bars": g, "updatedAt": now_iso()})
            report["gold"] = {"price": g[-1][4], "date": g[-1][0]}
    except Exception as e:
        report["errors"]["金价"] = str(e)
    try:
        fxb = usdcny_bars()
        if fxb:
            put_doc(0, "watch", "USDCNY", {"name": "美元兑人民币（在岸）", "unit": "人民币/美元", "bars": fxb, "updatedAt": now_iso()})
            report["usdcny"] = {"rate": fxb[-1][4], "date": fxb[-1][0]}
            if 5 <= fxb[-1][4] <= 9:  # the page turns RMB balances and transfers into USD with this
                put_doc(uid, "config", "main", {"cny": round(fxb[-1][4], 4)}, merge=True)
    except Exception as e:
        r = fx_backup("USDCNY", 5, 9)
        if r is not None:   # the bars failed: the live rate from a backup still keeps the page's RMB conversion current
            put_doc(uid, "config", "main", {"cny": round(r, 4)}, merge=True)
            report["usdcny"] = {"rate": r, "date": "", "source": "备用"}
        else:
            report["errors"]["人民币汇率"] = str(e)
    def one(s):  # one stock's history, check, splits and dividends; the stocks are fetched a few at a time, each call is a round trip
        try:
            code = (q.get(s) or {}).get("code") or s
            if is_hk(s):
                bars, bar_source = retrying(lambda: daily_bars(s, code)), "腾讯财经"
            else:
                # the first two sources that answer (Tencent, Sina, Nasdaq): one is used, the other checks it
                got, problems = pick_bars(s, code)
                bars, bar_source = (got[0][2], got[0][0]) if got else ([], "腾讯财经")
                other_name, other = (got[1][0], got[1][2]) if len(got) > 1 else ("", [])
                today = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
                base = {"symbol": s, "source": bar_source, "checkedAt": now_iso()}
                if bars and other:
                    put_doc(0, "checks", s, {**base, "against": other_name, **cross_check(bars, other, today, other_name, got[0][1])})
                elif bars:  # say why there was no check, never "consistent"
                    put_doc(0, "checks", s, {**base, "against": "", "unchecked": True, "reason": "fallback" if bar_source != "腾讯财经" else "no_second",
                                             "detail": "；".join(problems)[:200], **cross_check(bars, bars, today)})
                if problems and not other:
                    report["errors"][s + " 核对"] = "；".join(problems)[:200]
            if bars:
                ccy = "HKD" if is_hk(s) else "USD"
                put_doc(0, "history", s, {"symbol": s, "currency": ccy, "closes": {b[0]: b[4] for b in bars}, "updatedAt": now_iso()})
                put_doc(0, "candles", s, {"symbol": s, "currency": ccy, "name": (q.get(s) or {}).get("name") or quotes_meta.get(s, {}).get("name", ""),
                                          "bars": bars, "updatedAt": now_iso()})
                report["history"][s] = len(bars)
        except Exception as e:
            report["errors"][s + " 历史"] = str(e)
        if is_hk(s):
            return
        try:  # splits the records may be missing, and the cash dividends (SGOV's interest is credited from these); the page compares
            try:
                divs = us_dividends(s)
            except Exception as e:  # dividends are a bonus: the splits are still stored
                divs = []
                report["errors"][s + " 分红"] = str(e)
            put_doc(0, "actions", s, {"symbol": s, "splits": us_splits(s), "dividends": divs, "source": "新浪财经（拆股、合股、分红）", "updatedAt": now_iso()})
        except Exception as e:
            report["errors"][s + " 分红拆股"] = str(e)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, traded))
    return report


def refresh_quotes(uid, now=None):
    """Live prices only: updates the prices of this account's stocks whose regular session is under way (and, once, those
    whose session just ended, so "盘中" turns into "收盘"), from Tencent's quote. Nothing else is touched (no closes, bars, rates or checks: the refresh button does those) and nothing is
    written when no price changed, so the page's version only moves when there is something new. Returns what changed."""
    trades = [d["data"] for d in list_docs(uid, "trades")]
    cfg = get_doc(uid, "config", "main") or {}
    symbols = sorted({s for s in (str(t.get("symbol", "")).upper() for t in trades) if SYMBOL_RE.match(s)}
                     | {s for s in (cfg.get("prices") or {}) if SYMBOL_RE.match(s)})
    was_live = {s for s, m in (cfg.get("quotes") or {}).items() if (m or {}).get("kind") == "live"}
    live = [s for s in symbols if in_session(s, now) or s in was_live]  # a stock whose session just ended gets its close once
    if not live:
        return {}
    fast = sina_quotes([s for s in live if not is_hk(s) and in_session(s, now)])   # US stocks in session: Sina first
    for s, x in fast.items():
        note_poll(s, x)                                          # newer than the last live trade: to open pages at once
    q, errs = safe_quotes([s for s in live if s not in fast])    # the rest, and what Sina did not answer: Tencent
    q.update(fast)
    for s in [s for s in q if (t := live_price(s)) and t[:2] != (q[s]["price"], q[s].get("ts"))]:
        del q[s]                                                 # the live price held is another, newer one
    for s in [s for s in errs if not is_hk(s)]:   # Tencent did not give it: the backups
        x = backup_quote(s)
        if x:
            q[s] = x
    prices, meta, changed = dict(cfg.get("prices") or {}), dict(cfg.get("quotes") or {}), {}
    for s, x in q.items():
        old = meta.get(s) or {}
        if (x["kind"] != "live" and old.get("kind") != "live") or (old.get("source") == "手动" and str(old.get("date", "")) > x["date"]):
            continue
        if old.get("kind") == "live" and x["kind"] != "live":   # the session just ended: its daily bar was fetched mid-session
            _close_due[uid] = (now or time.time()) + CLOSE_WAIT
        if prices.get(s) == x["price"] and old.get("kind") == x["kind"] and old.get("date") == x["date"]:
            continue
        prices[s] = x["price"]
        meta[s] = {"date": x["date"], "kind": x["kind"], "source": x.get("source", "腾讯财经"), "currency": x["currency"], "name": x["name"] or old.get("name", "")}
        changed[s] = x["price"]
    if changed:
        put_doc(uid, "config", "main", {"prices": prices, "quotes": meta, "updatedAt": now_iso()}, merge=True)
    return changed


MISSING_TRIES, MISSING_RETRY = 3, 300   # a stock without data is fetched for at most 3 times, 5 minutes apart
CLOSE_WAIT, CLOSE_TRIES = 600, 3        # after a session ends the daily bars are fetched again, 10 minutes later, up to 3 times
_close_due = {}                         # uid -> when to fetch them
_close_tries = {}                       # uid -> attempts so far


def stale_closes(uid):
    """Stocks whose quote is a close but whose newest daily bar is not that close (the bar was fetched during the session)."""
    quotes = (get_doc(uid, "config", "main") or {}).get("quotes") or {}
    prices = (get_doc(uid, "config", "main") or {}).get("prices") or {}
    out = []
    for s, m in quotes.items():
        h = (get_doc(0, "history", s) or {}).get("closes") or {}
        if (m or {}).get("kind") == "close" and m.get("date") in h and abs(float(h[m["date"]]) - float(prices.get(s) or 0)) > 0.011:
            out.append(s)
    return out


def refresh_after_close(uid, now=None):
    """Once a session has ended and CLOSE_WAIT has passed, fetches the daily bars again so the day's close replaces the
    mid-session value. Tries again while a bar still differs from its close, at most CLOSE_TRIES times."""
    now = now or time.time()
    if uid not in _close_due or now < _close_due[uid]:
        return False
    refresh_market(uid)
    _close_tries[uid] = _close_tries.get(uid, 0) + 1
    if stale_closes(uid) and _close_tries[uid] < CLOSE_TRIES:
        _close_due[uid] = now + CLOSE_WAIT
    else:
        del _close_due[uid]
        _close_tries.pop(uid, None)
    return True


def held_symbols(uid):
    """Stocks the account holds now (bought and not all sold), by the trade records."""
    net = {}
    for d in list_docs(uid, "trades"):
        t = d["data"]
        s, n = str(t.get("symbol", "")).upper(), float(t.get("shares") or 0)
        if SYMBOL_RE.match(s):
            net[s] = net.get(s, 0.0) + (n if t.get("side") == "buy" else -n if t.get("side") == "sell" else 0.0)
    return sorted(s for s, n in net.items() if n > 1e-9)


def missing_market_data(uid):
    """Held stocks that have no price yet or no daily history: a stock bought for the first time is one until it is fetched."""
    cfg = get_doc(uid, "config", "main") or {}
    prices = cfg.get("prices") or {}
    return [s for s in held_symbols(uid) if not (float(prices.get(s) or 0) > 0) or not get_doc(0, "history", s)]


_missing_tries = {}   # (uid, symbols) -> [attempts, last attempt]


def fill_missing(uid, now=None):
    """Fetches prices, history and the checks for a newly bought stock without waiting for the refresh button. Does the full
    refresh once, at most MISSING_TRIES times for the same stocks, MISSING_RETRY seconds apart, so a symbol that cannot be
    fetched does not keep the server busy. Returns the symbols it fetched for, or []."""
    now = now or time.time()
    missing = missing_market_data(uid)
    if not missing:
        return []
    key = (uid, tuple(missing))
    tries = _missing_tries.setdefault(key, [0, 0.0])
    if tries[0] >= MISSING_TRIES or now - tries[1] < MISSING_RETRY:
        return []
    tries[0] += 1
    tries[1] = now
    last_refresh[uid] = now
    refresh_market(uid)
    return missing


# ---------------------------------------------------------------- live trades from Alpaca (IEX feed, WebSocket)
# Sina and Tencent are polled every few seconds; Alpaca pushes each trade of one exchange (IEX) as it happens. Whichever price has the
# newer trade time is the live one: it is pushed to open pages at once (server-sent event "quote") and kept in the account's prices
# (Alpaca's every LIVE_SAVE seconds). A stock that seldom trades on IEX is so carried by the poll. Without a key
# (python3 app.py alpaca-key) only the polls feed it.
LIVE_FRESH, LIVE_SAVE, LIVE_MAX = 20, 10, 30   # a trade this recent (s) beats the poll; save every; the free plan allows 30 symbols
LIVE_SKIP = {"I", "T", "U", "Z"}               # odd lots, extended hours, out of sequence: they do not move the last price
POLL_MARGIN, SLOW = 3, 2.0   # s a polled price must be newer than an Alpaca trade to replace it; the log counts delays above SLOW
STREAM = "Alpaca IEX"
_live, _live_lock, _lags = {}, threading.Lock(), []   # sym -> (price, trade epoch seconds, source); trade-to-server delays not yet logged


def live_price(sym, now=None):
    """(price, trade time, source) of a live price not older than LIVE_FRESH seconds, else None."""
    with _live_lock:
        x = _live.get(sym)
    return x if x and (now or time.time()) - x[1] <= LIVE_FRESH else None


def live_snapshot(now=None):
    return {s: x for s in list(_live) if (x := live_price(s, now))}


def note_trade(sym, price, ts, now=None):
    """Keeps a trade as the symbol's live price: only in the regular session, only newer than the one held."""
    now = now or time.time()
    if not (price > 0) or SYMBOL_RE.match(sym) is None or not in_session(sym, dt.datetime.fromtimestamp(now, NY)):
        return False
    with _live_lock:
        if sym in _live and ts < _live[sym][1]:
            return False
        _live[sym] = (price, ts, STREAM)
        _lags.append(now - ts)
        del _lags[:-20000]
    return True


def note_poll(sym, quote, now=None):
    """Takes a polled quote as the symbol's live price when it carries a trade time clearly newer than the one held."""
    ts = quote.get("ts")
    if not ts or ts > (now or time.time()) + 2:   # no trade time, or one from a clock ahead of ours
        return False
    with _live_lock:
        held = _live.get(sym)
        if held and ts <= held[1] + (POLL_MARGIN if held[2] == STREAM else 0):
            return False
        _live[sym] = (quote["price"], ts, quote["source"])
    return True


def lag_report(pause):
    """The log line for the Alpaca trades since the last one (None when there were none). pause is the longest time the loop
    spent on its own work instead of reading, which tells a slow server from a slow feed."""
    with _live_lock:
        lag = sorted(_lags)
        _lags.clear()
    if not lag:
        return None
    return ("alpaca: %d trades, trade-to-server delay median %.2f s, 90%% %.2f s, %d over %g s, longest own pause %.2f s"
            % (len(lag), lag[len(lag) // 2], lag[int(len(lag) * 0.9)], sum(x > SLOW for x in lag), SLOW, pause))


def handle_alpaca(msgs, now=None):
    """Applies the messages of one Alpaca frame (a JSON list): trades become live prices; returns the error messages."""
    errors = []
    for m in msgs if isinstance(msgs, list) else []:
        if m.get("T") == "t" and not LIVE_SKIP & set(m.get("c") or []):
            try:
                ts = dt.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", m["t"])).timestamp()
                note_trade(str(m["S"]), float(m["p"]), ts, now)
            except (KeyError, ValueError, TypeError):
                pass
        elif m.get("T") == "error":
            errors.append("%s %s" % (m.get("code"), m.get("msg")))
    return errors


def live_symbols():
    """The US stocks any account holds, for the live subscription."""
    with db() as con:
        uids = [r["id"] for r in con.execute("SELECT id FROM users")]
    return sorted({s for u in uids for s in held_symbols(u) if not is_hk(s)})[:LIVE_MAX]


def save_live(now=None):
    """Writes the fresh live prices into each account's prices (what the page and the intraday curve read)."""
    snap = live_snapshot(now)
    if not snap:
        return
    with db() as con:
        uids = [r["id"] for r in con.execute("SELECT id FROM users")]
    for uid in uids:
        cfg = get_doc(uid, "config", "main") or {}
        prices, meta, changed = dict(cfg.get("prices") or {}), dict(cfg.get("quotes") or {}), False
        for s, (p, ts, source) in snap.items():
            if s in prices and prices[s] != p:
                old = meta.get(s) or {}
                prices[s] = p
                meta[s] = {**old, "date": dt.datetime.fromtimestamp(ts, NY).date().isoformat(), "kind": "live", "source": source, "currency": "USD"}
                changed = True
        if changed:
            put_doc(uid, "config", "main", {"prices": prices, "quotes": meta, "updatedAt": now_iso()}, merge=True)


class WebSocket:
    """A small WebSocket client (RFC 6455: text frames, ping/pong, close), so the server needs nothing beyond the standard library."""
    GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, host, path, port=443, tls=True, timeout=15):
        import base64
        import socket
        import ssl
        raw = socket.create_connection((host, port), timeout=timeout)
        self.s = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if tls else raw
        self.s.settimeout(timeout)
        self.buf, self.timeout = b"", socket.timeout
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(("GET %s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, key)).encode())
        while b"\r\n\r\n" not in self.buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise OSError("websocket: closed during the handshake")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        want = base64.b64encode(hashlib.sha1((key + self.GUID).encode()).digest()).decode()
        if not head.startswith(b"HTTP/1.1 101") or want.lower() not in head.decode("latin1").lower():
            raise OSError("websocket: handshake refused (%s)" % head[:40].decode("latin1"))

    def _need(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise EOFError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, op, payload=b""):
        import struct
        n, mask = len(payload), os.urandom(4)
        if n < 126:
            head = bytes([0x80 | op, 0x80 | n])
        elif n < 65536:
            head = bytes([0x80 | op, 0x80 | 126]) + struct.pack(">H", n)
        else:
            head = bytes([0x80 | op, 0x80 | 127]) + struct.pack(">Q", n)
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, text):
        self._send(0x1, text.encode())

    def ping(self):
        self._send(0x9)

    def recv(self):
        """The next text message, or None when nothing arrived within the timeout."""
        import struct
        text, started = b"", False
        while True:
            try:
                b0, b1 = self._need(2)
            except self.timeout:
                if started:
                    raise
                return None
            started = True
            op, n = b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._need(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._need(8))[0]
            payload = self._need(n)
            if op == 0x8:
                raise EOFError("websocket closed by the server")
            if op == 0x9:
                self._send(0xA, payload)
            if op not in (0x0, 0x1):
                started = False   # a ping or pong is not part of a text message: silence after it is only an idle line
            else:
                text += payload
                if b0 & 0x80:
                    return text.decode("utf-8", "replace")

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def alpaca_session(ws, key, secret):
    """One connection: log in, keep the subscription equal to the held stocks, apply trades, save prices. Returns on any failure."""
    def read():
        m = ws.recv()
        return json.loads(m) if m else []
    read()   # the greeting
    ws.send(json.dumps({"action": "auth", "key": key, "secret": secret}))
    answer = []
    for _ in range(4):   # the answer comes right away; do not wait for ever on a silent server
        answer = read()
        if answer:
            break
    if not any(m.get("msg") == "authenticated" for m in answer):
        raise PermissionError("alpaca refused the login: %s" % json.dumps(answer, ensure_ascii=False)[:150])
    print("alpaca: logged in", flush=True)
    have, last_sync, last_save, last_log, last_ping = set(), 0.0, 0.0, time.time(), time.time()
    read_at, pause = None, 0.0
    while True:
        now = time.time()
        if now - last_sync >= 30:
            want = set(live_symbols())
            if want - have:
                ws.send(json.dumps({"action": "subscribe", "trades": sorted(want - have)}))
            if have - want:
                ws.send(json.dumps({"action": "unsubscribe", "trades": sorted(have - want)}))
            have, last_sync = want, now
        if read_at:
            pause = max(pause, time.time() - read_at)
        msgs = read()
        read_at = time.time()           # when the frame arrived: the delay of its trades is measured to here
        for err in handle_alpaca(msgs, read_at):
            raise RuntimeError("alpaca: " + err)
        if time.time() - last_save >= LIVE_SAVE:
            last_save = time.time()
            save_live()
        if time.time() - last_ping >= 20:
            last_ping = time.time()
            ws.ping()
        if time.time() - last_log >= 300:
            line, last_log, pause = lag_report(pause), time.time(), 0.0
            if line:
                print(line, flush=True)


def alpaca_loop(host="stream.data.alpaca.markets", path="/v2/iex", port=443, tls=True, retry=5):
    """Keeps one Alpaca connection up while a key is stored; waits and retries after any failure (the free plan allows one connection)."""
    wait = retry
    while True:
        key, secret = get_meta("alpaca_key"), get_meta("alpaca_secret")
        if not key or not secret:
            time.sleep(30)
            continue
        ws = None
        try:
            ws = WebSocket(host, path, port, tls)
            wait = retry
            alpaca_session(ws, key, secret)
        except Exception as e:
            print("alpaca: %s: %s; trying again in %d s" % (type(e).__name__, str(e)[:120], wait), flush=True)
        finally:
            if ws:
                ws.close()
        time.sleep(wait)
        wait = min(wait * 2, 120)


def quote_loop():
    """Every QUOTE_EVERY seconds, refresh the live prices of every account. Skips a round while a refresh is running."""
    last_error = None
    while True:
        time.sleep(QUOTE_EVERY)
        try:
            if not refresh_lock.acquire(blocking=False):
                continue
            try:
                with db() as con:
                    uids = [r["id"] for r in con.execute("SELECT id FROM users")]
                for uid in uids:
                    fill_missing(uid)       # a stock just bought for the first time: its price and history, right away
                    refresh_quotes(uid)
                    refresh_after_close(uid)
            finally:
                refresh_lock.release()
            last_error = None
        except Exception as e:  # keep going; say so once per kind of failure, not every minute
            if str(e) != last_error:
                print("automatic price update failed: %s" % e, flush=True)
                last_error = str(e)


# ---------------------------------------------------------------- import and screenshot recognition
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def clean_trade(t):
    """A trade from an import, checked and reduced to the fields the ledger uses; None when it is not usable."""
    if not isinstance(t, dict):
        return None
    sym = str(t.get("symbol", "")).strip().upper()
    try:
        shares, price, fees = float(t.get("shares")), float(t.get("price")), float(t.get("fees") or 0)
    except (TypeError, ValueError):
        return None
    if not (SYMBOL_RE.match(sym) and DATE_RE.match(str(t.get("date", ""))) and t.get("side") in ("buy", "sell")
            and shares > 0 and price > 0 and fees >= 0):
        return None
    hk = sym.isdigit()
    return {"date": t["date"], "side": t["side"], "symbol": sym, "market": "HK" if hk else "US", "currency": "HKD" if hk else "USD",
            "shares": shares, "price": price, "fees": fees, "note": str(t.get("note") or "")[:120], "createdAt": now_iso()}


def import_records(uid, trades):
    rows = [("trades", t) for t in trades]
    with write_lock, db() as con:
        for coll, data in rows:
            id_ = "i" + dt.datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(4)
            con.execute("INSERT INTO docs(uid,coll,id,data,updated) VALUES(?,?,?,?,?)", (uid, coll, id_, json.dumps(data, ensure_ascii=False), now_iso()))
    bump(uid)


def vision_key():
    return get_meta("vision_key") or os.environ.get("DASHSCOPE_API_KEY", "")


def vision_service():
    """(base URL, model, display name) of the configured screenshot reader."""
    return VISION.get(get_meta("vision_provider") or "dashscope", VISION["dashscope"])


def recognize(image_url):
    """Trades read from one screenshot by the vision model, as a list of dicts (not yet checked)."""
    base, model, _ = vision_service()
    body = {"model": get_meta("vision_model") or model, "temperature": 0, "messages": [
        {"role": "system", "content": VISION_PROMPT},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": image_url}}, {"type": "text", "text": "提取这张截图里的成交记录。"}]},
    ]}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + vision_key()})
    with urllib.request.urlopen(req, timeout=90) as r:
        text = json.loads(r.read().decode("utf-8"))["choices"][0]["message"]["content"]
    if isinstance(text, list):
        text = "".join(str(x.get("text", "")) for x in text if isinstance(x, dict))
    a, b = text.find("["), text.rfind("]")
    rows = json.loads(text[a:b + 1]) if a >= 0 and b > a else []
    return [r for r in rows if isinstance(r, dict)][:200]


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "ledger"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.client_ip(), fmt % args))

    def client_ip(self):
        # X-Real-IP is set by the reverse proxy; trust it only from a local or private peer, so a client that
        # reaches the server directly cannot dodge the login lockout by sending its own header.
        peer = self.client_address[0]
        try:
            proxied = ipaddress.ip_address(peer).is_private
        except ValueError:
            proxied = False
        return (self.headers.get("X-Real-IP") or peer) if proxied else peer

    def token(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie") or "")
        return c["sid"].value if "sid" in c else None

    def send_json(self, code, obj, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream_events(self, uid):
        """Server-sent events: a line each time the data version moves (a new price, a record), so an open page reloads at once instead of
        waiting for its next poll. It ends after EVENTS_MAX seconds (the browser reconnects by itself), and at most EVENTS_SLOTS
        streams run at a time (a page that cannot get one just keeps polling)."""
        if not _event_slots.acquire(blocking=False):
            return self.send_json(503, {"error": "推送连接已满，页面会改用定时读取。"})
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("X-Accel-Buffering", "no")):
                self.send_header(k, v)
            self.end_headers()
            version = lambda: "%s-%s" % (get_meta("version:0") or "0", get_meta("version:%d" % uid) or "0")
            last, now, sent = None, time.time(), {}
            end, beat, check = now + EVENTS_MAX, now, now
            while time.time() < end:
                fresh = {s: x for s, x in live_snapshot().items() if sent.get(s) != x}
                if fresh:   # live trades, pushed as they come: the page updates the prices without reloading anything
                    sent.update(fresh)
                    beat = time.time()
                    self.wfile.write(("event: quote\ndata: %s\n\n" % json.dumps({s: list(x) for s, x in fresh.items()})).encode())
                    self.wfile.flush()
                v = last
                if time.time() >= check:
                    check, v = time.time() + EVENTS_POLL, version()
                if v != last:
                    last, beat = v, time.time()
                    self.wfile.write(("data: %s\n\n" % v).encode())
                    self.wfile.flush()
                elif time.time() - beat >= EVENTS_BEAT:   # a comment line keeps the proxy from closing an idle stream
                    beat = time.time()
                    self.wfile.write(b": \n\n")
                    self.wfile.flush()
                time.sleep(EVENTS_LIVE)
        except OSError:   # the page went away
            pass
        finally:
            _event_slots.release()
        self.close_connection = True

    def send_file(self, name, ctype="text/html; charset=utf-8", cache="no-cache"):
        path = os.path.join(STATIC, name)
        with open(path, "rb") as f:
            body = f.read()
        if ctype.startswith("text/html"):  # point pages at the current version of each long-cached asset
            body = ASSET_LINK_RE.sub(lambda m: b"/assets/" + m.group(1) + b"?v=" + asset_version(m.group(1).decode()).encode(), body)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self, limit=MAX_BODY):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        raw = self.rfile.read(n) if n else b"{}"
        obj = json.loads(raw or b"{}")
        if not isinstance(obj, dict):
            raise ValueError("expected an object")
        return obj

    def signed_in(self, uid):
        return self.send_json(200, {"ok": True}, {"Set-Cookie": self.cookie(new_session(uid))})

    def route(self, method):
        path = self.path.split("?", 1)[0]
        uid = session_uid(self.token())
        if method == "GET" and path in PAGES:
            return self.send_file(PAGES[path] if uid else "login.html")
        if method == "GET" and path in PUBLIC_PAGES:
            return self.send_file(PUBLIC_PAGES[path])
        if method == "GET" and path.startswith("/assets/") and path[8:] in ASSETS:
            # sitenav.js is also loaded by the holdings pages, which cannot ask for a fingerprinted URL: always revalidate it
            return self.send_file(path[8:], ASSETS[path[8:]], "no-cache" if path[8:] == "sitenav.js" else "public, max-age=31536000, immutable")
        if not path.startswith("/api/"):
            return self.send_json(404, {"error": "not found"})
        if method != "GET" and self.headers.get("X-Requested-With") != "ledger":
            return self.send_json(403, {"error": "forbidden"})
        parts = path[5:].strip("/").split("/")
        ip = self.client_ip()

        # ---- signed out: sign in, sign up, reset a forgotten password
        if parts == ["auth"] and method == "GET":
            u = get_user_by_id(uid) if uid else None
            return self.send_json(200, {"authed": bool(u), "name": u["name"] if u else None, "registration": registration_open(),
                                        "platform": platform_owner(uid)})
        if parts == ["login"] and method == "POST":
            if locked_out(ip):
                return self.send_json(429, {"error": "错误次数太多，15 分钟后再试。"})
            b = self.body()
            u = get_user(str(b.get("name", "")).strip())
            if check_hash(str(b.get("password", "")), u["pw"] if u else "") and u:
                fails.pop(ip, None)
                return self.signed_in(u["id"])
            note(fails, ip)
            return self.send_json(401, {"error": "用户名或密码不对。"})
        if parts == ["register"] and method == "POST":
            if not registration_open():
                return self.send_json(403, {"error": "现在不开放注册。"})
            if too_many(signups, ip, 3, 3600):
                return self.send_json(429, {"error": "注册太频繁，一小时后再试。"})
            b = self.body()
            name, pw = str(b.get("name", "")).strip(), str(b.get("password", ""))
            if b.get("agree") is not True:
                return self.send_json(400, {"error": "请先阅读并同意隐私说明。"})
            if not NAME_RE.match(name):
                return self.send_json(400, {"error": "用户名要 2–20 个字，只能用字母、数字、下划线或汉字。"})
            if not 8 <= len(pw) <= 128:
                return self.send_json(400, {"error": "密码要 8–128 位。"})
            if user_count() >= MAX_USERS:
                return self.send_json(403, {"error": "注册人数已满。"})
            new = create_user(name, hash_pw(pw))
            if not new:
                return self.send_json(409, {"error": "这个用户名已经有人用了，换一个吧。"})
            note(signups, ip)
            return self.signed_in(new)
        if parts == ["reset"] and method == "POST":
            if locked_out(ip):
                return self.send_json(429, {"error": "错误次数太多，15 分钟后再试。"})
            b = self.body()
            u, pw = get_user(str(b.get("name", "")).strip()), str(b.get("password", ""))
            if not 8 <= len(pw) <= 128:
                return self.send_json(400, {"error": "新密码要 8–128 位。"})
            live = bool(u and u["reset_hash"] and (u["reset_expires"] or 0) > time.time())
            if not (check_hash(str(b.get("code", "")).strip(), u["reset_hash"] if live else "") and live):
                note(fails, ip)
                return self.send_json(401, {"error": "用户名或重置码不对，或者重置码已过期。"})
            fails.pop(ip, None)
            set_password(u["id"], hash_pw(pw))
            return self.signed_in(u["id"])

        # ---- read-only key: the holdings of one account, for its owner's programs
        if parts == ["holdings"] and method == "GET":
            if too_many(key_fails, ip, 5, 900):
                return self.send_json(429, {"error": "错误次数太多，15 分钟后再试。"})
            auth = self.headers.get("Authorization", "")
            ruid = read_token_uid(auth[7:].strip()) if auth[:7].lower() == "bearer " else None
            if not ruid:
                note(key_fails, ip)
                return self.send_json(401, {"error": "只读访问密钥无效或已停用。"})
            if too_many(holdings_calls, ruid, 120, 3600):
                return self.send_json(429, {"error": "读取太频繁，一小时最多 120 次。"})
            note(holdings_calls, ruid)
            body = {c: [{"id": d["id"], **d["data"]} for d in list_docs(ruid, c)] for c in ("cash",)}
            body["trades"] = trades_for_programs(list_docs(ruid, "trades"))
            return self.send_json(200, {"account": get_user_by_id(ruid)["name"], "generated": now_iso(), **body})

        if not uid:
            return self.send_json(401, {"error": "请先登录。"})

        # ---- nginx's check before every request to the quant platform (auth_request): 200 for its owner only
        if parts == ["status"] and method == "GET":
            if not platform_owner(uid):
                return self.send_json(403, {"error": "只有平台所有者能看系统状态。"})
            return self.send_json(200, system_status())
        if parts == ["sso"] and method == "GET":
            if not platform_owner(uid):
                return self.send_json(403, {"error": "这个账号不能使用持仓分析这部分功能。"})
            return self.send_json(200, {"ok": True}, {"X-Ledger-User": urllib.parse.quote(get_user_by_id(uid)["name"])})

        # ---- the holdings rules (the platform owner's account only)
        if parts == ["rules", "review"] and method == "GET":
            if not platform_owner(uid):
                return self.send_json(403, {"error": "这个账号不能使用持仓规则。"})
            return self.send_json(200, rules_review(uid))
        if parts == ["rules", "policy"] and method in ("GET", "PUT"):
            if not platform_owner(uid):
                return self.send_json(403, {"error": "这个账号不能使用持仓规则。"})
            if method == "PUT":
                try:
                    pol = rules.validate(self.body())
                except (TypeError, ValueError, AttributeError) as e:
                    return self.send_json(400, {"detail": str(e)})
                set_meta("rules_policy:%d" % uid, json.dumps(pol, ensure_ascii=False))
            return self.send_json(200, rules_policy(uid))

        # ---- signed in: the account itself
        if parts == ["logout"] and method == "POST":
            drop_session(self.token())
            return self.send_json(200, {"ok": True}, {"Set-Cookie": "sid=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"})
        if parts == ["password"] and method == "POST":
            if locked_out(ip):
                return self.send_json(429, {"error": "错误次数太多，15 分钟后再试。"})
            b = self.body()
            pw = str(b.get("password", ""))
            if not check_hash(str(b.get("old", "")), get_user_by_id(uid)["pw"]):
                note(fails, ip)
                return self.send_json(401, {"error": "原密码不对。"})
            if not 8 <= len(pw) <= 128:
                return self.send_json(400, {"error": "新密码要 8–128 位。"})
            set_password(uid, hash_pw(pw))
            return self.signed_in(uid)
        if parts == ["readtoken"]:
            if method == "GET":
                return self.send_json(200, read_token_info(uid))
            if method == "POST":
                return self.send_json(200, {"token": create_read_token(uid), **read_token_info(uid)})
            if method == "DELETE":
                revoke_read_token(uid)
                return self.send_json(200, read_token_info(uid))
        if parts == ["export"] and method == "GET":
            return self.send_json(200, {c: {d["id"]: d["data"] for d in list_docs(uid, c)} for c in sorted(USER_COLLS)})
        if parts == ["account", "delete"] and method == "POST":
            if locked_out(ip):
                return self.send_json(429, {"error": "错误次数太多，15 分钟后再试。"})
            if not check_hash(str(self.body().get("password", "")), get_user_by_id(uid)["pw"]):
                note(fails, ip)
                return self.send_json(401, {"error": "密码不对。"})
            delete_user(uid)
            return self.send_json(200, {"ok": True}, {"Set-Cookie": "sid=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"})
        if parts == ["intraday"] and method == "GET":
            qs = urllib.parse.parse_qs(self.path.split("?", 1)[1]) if "?" in self.path else {}
            asked = [x.strip().upper() for x in ",".join(qs.get("symbols", [])).split(",") if x.strip()]
            cfg = get_doc(uid, "config", "main") or {}
            mine = {str(t["data"].get("symbol", "")).upper() for t in list_docs(uid, "trades")} | set(cfg.get("prices") or {})
            series, errors = {}, {}
            for s in asked[:20]:
                if not SYMBOL_RE.match(s) or s not in mine:  # only your own stocks: this is not a general quote proxy
                    errors[s] = "不是你持有的股票"
                    continue
                try:
                    series[s] = minute_series(s)
                except Exception as e:
                    errors[s] = str(e)[:120]
            return self.send_json(200, {"series": series, "errors": errors})
        if parts == ["events"] and method == "GET":
            return self.stream_events(uid)
        if parts == ["version"] and method == "GET":
            return self.send_json(200, {"version": "%s-%s" % (get_meta("version:0") or "0", get_meta("version:%d" % uid) or "0")})
        if parts == ["refresh"] and method == "POST":
            wait = REFRESH_GAP - (time.time() - last_refresh.get(uid, 0))
            if wait > 0:
                return self.send_json(429, {"error": "刚刷新过，%d 秒后再试。" % math.ceil(wait)})
            if not refresh_lock.acquire(timeout=60):
                return self.send_json(503, {"error": "服务器正忙，稍后再试。"})
            try:
                last_refresh[uid] = time.time()
                return self.send_json(200, refresh_market(uid))
            except Exception as e:
                return self.send_json(502, {"error": "取行情失败：%s" % e})
            finally:
                refresh_lock.release()

        if parts == ["import"] and method == "POST":
            b = self.body()
            trades = b.get("trades") or []
            if not isinstance(trades, list) or len(trades) > MAX_IMPORT:
                return self.send_json(400, {"error": "一次最多导入 %d 条。" % MAX_IMPORT})
            good = [clean_trade(t) for t in trades]
            if None in good:
                return self.send_json(400, {"error": "第 %d 笔交易的内容不完整或格式不对。" % (good.index(None) + 1)})
            if count_docs(uid) + len(good) > MAX_DOCS:
                return self.send_json(507, {"error": "记录太多了，每个账号最多 %d 条。" % MAX_DOCS})
            import_records(uid, good)
            return self.send_json(200, {"trades": len(good)})
        if parts == ["recognize"] and method == "GET":
            today = dt.date.today().isoformat()
            return self.send_json(200, {"enabled": bool(vision_key()), "service": vision_service()[2], "left": max(0, VISION_PER_DAY - vision_used.get((today, uid), 0))})
        if parts == ["recognize"] and method == "POST":
            if not vision_key():
                return self.send_json(503, {"error": "管理员还没有开通截图识别，可以先用粘贴表格导入。"})
            today = dt.date.today().isoformat()
            if vision_used.get((today, uid), 0) >= VISION_PER_DAY:
                return self.send_json(429, {"error": "今天的截图识别次数（%d 张）已用完，明天再来。" % VISION_PER_DAY})
            if vision_used.get((today, 0), 0) >= VISION_SITE_DAY:
                return self.send_json(429, {"error": "今天全站的截图识别次数已用完，明天再来。"})
            image = str(self.body(MAX_IMAGE_BODY).get("image", ""))
            if not re.match(r"^data:image/(jpeg|png|webp);base64,[A-Za-z0-9+/=]+$", image):
                return self.send_json(400, {"error": "图片格式不对，请用 JPG 或 PNG 截图。"})
            used = ((today, uid), (today, 0))
            for k in used:
                vision_used[k] = vision_used.get(k, 0) + 1
            try:
                rows = recognize(image)
            except Exception as e:
                for k in used:  # a failed read does not count against the daily allowance
                    vision_used[k] -= 1
                if isinstance(e, urllib.error.HTTPError):
                    sys.stderr.write("vision: HTTP %s %s\n" % (e.code, e.read()[:300]))
                    return self.send_json(502, {"error": "识别服务出错（%s），稍后再试。" % e.code})
                sys.stderr.write("vision: %r\n" % e)
                return self.send_json(502, {"error": "识别没成功，换一张清楚点的截图再试。"})
            return self.send_json(200, {"trades": rows, "left": max(0, VISION_PER_DAY - vision_used[(today, uid)])})

        # ---- records
        if len(parts) >= 2 and parts[0] in ("c", "d") and parts[1] in SHARED_COLLS:
            coll = parts[1]
            if method != "GET":
                return self.send_json(403, {"error": "行情数据只能由服务器更新。"})
            mine = None if coll == "watch" else user_symbols(uid)  # other accounts' holdings stay private
            if parts[0] == "c" and len(parts) == 2:
                return self.send_json(200, {"docs": [d for d in list_docs(0, coll) if mine is None or d["id"] in mine]})
            if parts[0] == "d" and len(parts) == 3 and parts[2]:
                d = get_doc(0, coll, parts[2]) if mine is None or parts[2] in mine else None
                return self.send_json(200, {"exists": d is not None, "data": d})
        if len(parts) >= 2 and parts[0] in ("c", "d") and parts[1] in USER_COLLS:
            coll = parts[1]
            full = {"error": "记录太多了，每个账号最多 %d 条。" % MAX_DOCS}
            if parts[0] == "c" and len(parts) == 2:
                if method == "GET":
                    return self.send_json(200, {"docs": list_docs(uid, coll)})
                if method == "POST":
                    if count_docs(uid) >= MAX_DOCS:
                        return self.send_json(507, full)
                    id_ = "n" + dt.datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(3)
                    put_doc(uid, coll, id_, self.body())
                    return self.send_json(200, {"id": id_})
            if parts[0] == "d" and len(parts) == 3 and parts[2] and len(parts[2]) <= 120:
                id_ = parts[2]
                if method == "GET":
                    d = get_doc(uid, coll, id_)
                    return self.send_json(200, {"exists": d is not None, "data": d})
                if method in ("PUT", "PATCH"):
                    if get_doc(uid, coll, id_) is None and count_docs(uid) >= MAX_DOCS:
                        return self.send_json(507, full)
                    return self.send_json(200, {"data": put_doc(uid, coll, id_, self.body(), merge=method == "PATCH")})
                if method == "DELETE":
                    del_doc(uid, coll, id_)
                    return self.send_json(200, {"ok": True})
        return self.send_json(404, {"error": "not found"})

    def cookie(self, token):
        return "sid=%s; Path=/; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (token, SESSION_DAYS * 86400)

    def handle_method(self, method):
        try:
            self.route(method)
        except (ValueError, json.JSONDecodeError) as e:
            self.send_json(400, {"error": "请求格式不对：%s" % e})
        except Exception as e:
            sys.stderr.write("error: %r\n" % e)
            self.send_json(500, {"error": "服务器出错了。"})

    def do_GET(self):
        self.handle_method("GET")

    def do_POST(self):
        self.handle_method("POST")

    def do_PUT(self):
        self.handle_method("PUT")

    def do_PATCH(self):
        self.handle_method("PATCH")

    def do_DELETE(self):
        self.handle_method("DELETE")


# ---------------------------------------------------------------- cli
def backup():
    d = os.path.join(DATA, "backups")
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, "ledger-%s.db" % dt.datetime.now(HK).strftime("%Y%m%d-%H%M"))
    src, out = sqlite3.connect(DB_PATH), sqlite3.connect(dst)
    with out:
        src.backup(out)
    src.close()
    out.close()
    for old in sorted(f for f in os.listdir(d) if f.startswith("ledger-") and f.endswith(".db"))[:-30]:
        os.remove(os.path.join(d, old))
    print(dst)


def arg(i, usage):
    if len(sys.argv) <= i:
        raise SystemExit("usage: python3 app.py " + usage)
    return sys.argv[i]


def account(name):
    u = get_user(name)
    if not u:
        raise SystemExit("no such account: " + name)
    return u


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    init_db()
    if cmd == "serve":
        host = sys.argv[sys.argv.index("--host") + 1] if "--host" in sys.argv else "127.0.0.1"
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 5090
        print("%d accounts, registration %s; listening on %s:%d" % (user_count(), "open" if registration_open() else "closed", host, port), flush=True)
        if os.environ.get("LEDGER_AUTO_QUOTES", "1") != "0":
            threading.Thread(target=quote_loop, name="quote-loop", daemon=True).start()
            threading.Thread(target=alpaca_loop, name="alpaca-loop", daemon=True).start()
        ThreadingHTTPServer((host, port), Handler).serve_forever()
    elif cmd == "users":
        with db() as con:
            rows = con.execute("SELECT u.name, u.created, COUNT(d.id) AS n FROM users u LEFT JOIN docs d ON d.uid = u.id "
                               "GROUP BY u.id ORDER BY u.id").fetchall()
        for r in rows:
            print("%-20s created %s  %d records" % (r["name"], r["created"], r["n"]))
        print("%d accounts, registration %s" % (len(rows), "open" if registration_open() else "closed"))
    elif cmd == "reset-password":
        u = account(arg(2, "reset-password NAME"))
        code = set_reset_code(u["id"])
        print("reset code for %s: %s  (valid %d hours; on the sign-in page choose 忘记密码 and enter it with a new password)"
              % (u["name"], code, RESET_HOURS))
    elif cmd == "delete-user":
        u = account(arg(2, "delete-user NAME"))
        delete_user(u["id"])
        print("deleted " + u["name"])
    elif cmd == "read-key":
        # a new read-only key written straight into a program's .env, never shown; replaces the account's old key
        u, path = account(arg(2, "read-key NAME ENV_FILE")), arg(3, "read-key NAME ENV_FILE")
        lines = []
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if not ln.startswith("LEDGER_TOKEN=")]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines + ["LEDGER_TOKEN=" + create_read_token(u["id"])]) + "\n")
        print("wrote a new read-only key for %s into %s (any earlier key of this account no longer works)" % (u["name"], path))
    elif cmd == "check-sources":  # every outside data source, once; the result also goes to data/sources.json
        results = record_sources()
        for r in results:
            print("%s %-14s %-4s %5dms  %s" % ("ok  " if r["ok"] else "FAIL", r["name"], r["role"], r["ms"], r["detail"]))
        if not all(r["ok"] for r in results if r["role"] != "备用"):
            sys.exit(1)
    elif cmd == "platform-owner":
        v = arg(2, "platform-owner NAME|off")
        if v == "off":
            with write_lock, db() as con:
                con.execute("DELETE FROM meta WHERE k='platform_owner'")
            print("quant platform: no owner, /lab/ closed")
        else:
            set_meta("platform_owner", str(account(v)["id"]))
            print("quant platform owner: " + v)
    elif cmd == "registration":
        v = arg(2, "registration on|off")
        if v not in ("on", "off"):
            raise SystemExit("usage: python3 app.py registration on|off")
        set_meta("registration", v)
        print("registration " + ("open" if v == "on" else "closed"))
    elif cmd == "import":
        u = account(arg(2, "import NAME seed.json"))
        with open(arg(3, "import NAME seed.json"), encoding="utf-8") as f:
            seed = json.load(f)
        for coll, docs in seed.items():
            if coll not in USER_COLLS:
                raise SystemExit("unknown collection: " + coll)
            for id_, data in docs.items():
                put_doc(u["id"], coll, id_, data)
            print(coll, len(docs))
    elif cmd == "backup":
        backup()
    elif cmd == "alpaca-key":
        if sys.argv[2:3] == ["off"]:
            with write_lock, db() as con:
                con.execute("DELETE FROM meta WHERE k IN ('alpaca_key', 'alpaca_secret')")
            print("live trades off (the server goes back to polling)")
        else:
            import getpass
            key = getpass.getpass("Alpaca API key ID (input hidden): ").strip()
            secret = getpass.getpass("Alpaca API secret (input hidden): ").strip()
            req = urllib.request.Request("https://data.alpaca.markets/v2/stocks/QQQM/trades/latest?feed=iex",
                                         headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
            try:
                urllib.request.urlopen(req, timeout=20).close()
            except urllib.error.HTTPError as e:
                raise SystemExit("Alpaca refused these keys (HTTP %d); nothing was saved" % e.code)
            with write_lock, db() as con:
                con.execute("INSERT INTO meta(k, v) VALUES('alpaca_key', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (key,))
                con.execute("INSERT INTO meta(k, v) VALUES('alpaca_secret', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v", (secret,))
            print("saved; restart the service (sudo systemctl restart stock-ledger) and live trades start")
    elif cmd == "vision-key":
        if sys.argv[2:3] == ["off"]:
            with write_lock, db() as con:
                con.execute("DELETE FROM meta WHERE k IN ('vision_key', 'vision_provider')")
            print("screenshot import off")
        else:
            import getpass
            asked = sys.argv[2] if len(sys.argv) > 2 else None
            if asked and asked not in VISION:
                raise SystemExit("usage: python3 app.py vision-key [%s|off]" % "|".join(VISION))
            key = getpass.getpass("DeepSeek or DashScope API key (input hidden, paste once): ").strip()
            if not key.startswith("sk-"):
                raise SystemExit("that does not look like an API key (it starts with sk-)")
            if key.count("sk-") > 1:
                raise SystemExit("the key looks pasted more than once; run the command again and paste it a single time")
            # Both services use sk- keys of the same shape: ask each one (a free model listing) which accepts it, so a
            # wrong key is caught now rather than on the first screenshot.
            found, notes = None, []
            for name in ([asked] if asked else list(VISION)):
                req = urllib.request.Request(VISION[name][0] + "/models", headers={"Authorization": "Bearer " + key})
                try:
                    urllib.request.urlopen(req, timeout=20).close()
                    found = name
                    break
                except urllib.error.HTTPError as e:
                    notes.append("%s HTTP %d" % (name, e.code))
                except Exception as e:
                    notes.append("%s unreachable (%s)" % (name, e))
            if not found:
                raise SystemExit("no service accepted this key (%s); check that it was copied in full. Nothing was saved." % "; ".join(notes))
            set_meta("vision_key", key)
            set_meta("vision_provider", found)
            print("screenshot import on: %s, model %s; restart not needed" % (found, get_meta("vision_model") or VISION[found][1]))
    elif cmd == "refresh":
        print(json.dumps(refresh_market(account(arg(2, "refresh NAME"))["id"]), ensure_ascii=False, indent=1))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
