"""Automatic live prices (app.refresh_quotes). Run: python -m unittest discover -s ledger/tests"""
import importlib.util
import json
import os
import tempfile
import urllib.error
import threading
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("ledger_app", Path(__file__).resolve().parent.parent / "app.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

REAL_SINA_QUOTES = app.sina_quotes   # the setUps below replace it with a stub
LIVE = {"price": 701.25, "date": "2026-11-04", "currency": "USD", "name": "VOO", "code": "VOO.AM", "kind": "live"}


class RefreshQuotes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patches = [mock.patch.object(app, "DATA", self.dir.name),
                        mock.patch.object(app, "DB_PATH", os.path.join(self.dir.name, "ledger.db")),
                        mock.patch.object(app, "sina_quotes", lambda syms: {})]   # no network; Sina is tried first, so these tests see Tencent
        for p in self.patches:
            p.start()
        app.init_db()
        self.uid = app.create_user("tester", "x")
        app.put_doc(self.uid, "trades", "t1", {"symbol": "VOO", "side": "buy", "shares": 1, "price": 690, "date": "2026-10-13"})
        app.put_doc(self.uid, "config", "main", {"prices": {"VOO": 693.54}, "quotes": {"VOO": {"date": "2026-11-03", "kind": "close", "source": "腾讯财经"}}})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_sina_answers_first_and_tencent_is_only_asked_for_what_it_left(self):
        asked = []
        sina = lambda syms: {s: {**LIVE, "price": 705.0, "source": "新浪财经"} for s in syms if s == "VOO"}
        with mock.patch.object(app, "sina_quotes", sina), mock.patch.object(app, "in_session", lambda sym, now=None: True), \
                mock.patch.object(app, "quotes", lambda syms: (asked.append(list(syms)) or {}, {})):
            self.assertEqual(app.refresh_quotes(self.uid), {"VOO": 705.0})
        self.assertEqual(self.price()[1]["source"], "新浪财经")
        self.assertEqual(asked, [[]])                                         # Tencent had nothing left to answer

    def test_when_sina_is_down_tencent_takes_over(self):
        self.assertEqual(self.refresh(LIVE), {"VOO": 701.25})                 # sina_quotes is stubbed to {} here
        self.assertEqual(self.price()[1]["source"], "腾讯财经")

    def test_sina_batch_parses_prices_and_skips_junk(self):
        text = 'var hq_str_gb_voo="VOO,701.25,0.1,2026-11-24 22:31:05,0";\nvar hq_str_gb_xx="";\n'
        with mock.patch.object(app, "fetch", lambda url, **kw: text):
            out = REAL_SINA_QUOTES(["VOO", "XX"])
        self.assertEqual(list(out), ["VOO"])
        self.assertEqual((out["VOO"]["price"], out["VOO"]["date"], out["VOO"]["kind"]), (701.25, "2026-11-24", "live"))
        with mock.patch.object(app, "fetch", lambda url, **kw: (_ for _ in ()).throw(OSError("down"))):
            self.assertEqual(REAL_SINA_QUOTES(["VOO"]), {})

    def price(self):
        cfg = app.get_doc(self.uid, "config", "main")
        return cfg["prices"]["VOO"], cfg["quotes"]["VOO"]

    def refresh(self, quote, session=True):
        with mock.patch.object(app, "quotes", lambda syms: ({"VOO": quote} if quote else {}, {})), \
                mock.patch.object(app, "in_session", lambda sym, now=None: session):
            return app.refresh_quotes(self.uid)

    def test_a_live_price_replaces_the_close_and_is_marked_live(self):
        self.assertEqual(self.refresh(LIVE), {"VOO": 701.25})
        px, meta = self.price()
        self.assertEqual((px, meta["kind"], meta["date"], meta["source"]), (701.25, "live", "2026-11-04", "腾讯财经"))

    def test_nothing_happens_outside_the_session(self):
        before = app.get_meta("version:%d" % self.uid)
        self.assertEqual(self.refresh(LIVE, session=False), {})
        self.assertEqual(self.price()[0], 693.54)
        self.assertEqual(app.get_meta("version:%d" % self.uid), before)

    def test_an_unchanged_price_writes_nothing_so_the_page_version_stays(self):
        self.refresh(LIVE)
        version = app.get_meta("version:%d" % self.uid)
        self.assertEqual(self.refresh(LIVE), {})
        self.assertEqual(app.get_meta("version:%d" % self.uid), version)
        self.assertEqual(self.refresh({**LIVE, "price": 701.5}), {"VOO": 701.5})

    def test_a_close_from_the_quote_changes_nothing_while_the_stored_price_is_a_close(self):
        self.assertEqual(self.refresh({**LIVE, "kind": "close"}), {})
        self.assertEqual(self.price()[1]["kind"], "close")

    def test_when_the_session_ends_the_last_live_price_becomes_the_close_once(self):
        self.refresh(LIVE)                                                    # during the session
        closing = {**LIVE, "price": 702.0, "kind": "close"}
        self.assertEqual(self.refresh(closing, session=False), {"VOO": 702.0})  # just after the bell
        px, meta = self.price()
        self.assertEqual((px, meta["kind"]), (702.0, "close"))
        self.assertEqual(self.refresh(closing, session=False), {})            # and then it is left alone

    def test_the_daily_bar_is_fetched_again_after_the_session_ends_until_it_equals_the_close(self):
        app._close_due.clear()
        app._close_tries.clear()
        self.refresh(LIVE)
        self.assertNotIn(self.uid, app._close_due)                            # nothing while the session runs
        app.put_doc(0, "history", "VOO", {"closes": {"2026-11-04": 700.0}})   # the bar was fetched mid-session
        self.refresh({**LIVE, "price": 702.0, "kind": "close"}, session=False)
        due = app._close_due[self.uid]
        calls = []
        with mock.patch.object(app, "refresh_market", lambda uid: calls.append(uid)):
            self.assertFalse(app.refresh_after_close(self.uid, now=due - 1))  # too early: the bar may not be final yet
            self.assertTrue(app.refresh_after_close(self.uid, now=due))
            self.assertEqual(self.uid in app._close_due, True)                # still 700 against 702: try again later
            app.put_doc(0, "history", "VOO", {"closes": {"2026-11-04": 702.0}})
            self.assertTrue(app.refresh_after_close(self.uid, now=due + app.CLOSE_WAIT))
        self.assertEqual(calls, [self.uid, self.uid])
        self.assertNotIn(self.uid, app._close_due)                            # equal now: done

    def test_it_gives_up_after_a_few_tries(self):
        app._close_due.clear()
        app._close_tries.clear()
        app.put_doc(0, "history", "VOO", {"closes": {"2026-11-04": 700.0}})
        self.refresh(LIVE)
        self.refresh({**LIVE, "price": 702.0, "kind": "close"}, session=False)
        now = app._close_due[self.uid]
        with mock.patch.object(app, "refresh_market", lambda uid: None):
            for i in range(app.CLOSE_TRIES):
                app.refresh_after_close(self.uid, now=now + i * app.CLOSE_WAIT)
        self.assertNotIn(self.uid, app._close_due)

    def test_a_manual_price_from_a_later_day_is_kept(self):
        app.put_doc(self.uid, "config", "main", {"quotes": {"VOO": {"date": "2026-11-05", "kind": "close", "source": "手动"}}}, merge=True)
        self.assertEqual(self.refresh(LIVE), {})
        self.assertEqual(self.price()[0], 693.54)

    def test_a_missing_quote_leaves_the_old_price(self):
        self.assertEqual(self.refresh(None), {})
        self.assertEqual(self.price()[0], 693.54)

    def test_only_stocks_in_session_are_asked_for(self):
        asked = []
        with mock.patch.object(app, "quotes", lambda syms: (asked.append(list(syms)) or {}, {})), \
                mock.patch.object(app, "in_session", lambda sym, now=None: sym == "VOO"):
            app.put_doc(self.uid, "trades", "t2", {"symbol": "0700", "side": "buy", "shares": 100, "price": 400, "date": "2026-10-13"})
            app.refresh_quotes(self.uid)
        self.assertEqual(asked, [["VOO"]])


if __name__ == "__main__":
    unittest.main()


class MinuteSeries(unittest.TestCase):
    US = '{"code":0,"data":{"usVOO.AM":{"data":{"data":["0930 692.10 1189108","0931 692.39 1440682","0932 bad","0933 0 5","1559 693.50 9"],"date":"20261103"}}}}'

    def setUp(self):
        app._minutes.clear()

    def test_minutes_become_epoch_seconds_in_the_market_timezone(self):
        with mock.patch.object(app, "fetch", lambda url, **kw: self.US):
            s = app.minute_series("VOO")
        self.assertEqual(s["date"], "2026-11-03")
        # 09:30 in New York on 2026-11-03 is EST (UTC-5): 14:30 UTC
        self.assertEqual(s["open"], 1793716200)
        self.assertEqual(s["close"] - s["open"], 6.5 * 3600)
        self.assertEqual(s["points"], [[1793716200, 692.1], [1793716260, 692.39], [1793716200 + 389 * 60, 693.5]])  # junk rows are skipped

    def test_hong_kong_uses_its_own_clock(self):
        hk = '{"code":0,"data":{"hk00700":{"data":{"data":["0930 397.800 6 7"],"date":"20261104"}}}}'
        with mock.patch.object(app, "fetch", lambda url, **kw: hk) as f:
            s = app.minute_series("0700")
        self.assertEqual(s["open"], 1793755800)  # 09:30 HKT = 01:30 UTC

    def test_the_same_request_within_the_ttl_is_served_from_memory(self):
        calls = []
        def fake(url, **kw):
            calls.append(url)
            return self.US
        with mock.patch.object(app, "fetch", fake):
            app.minute_series("VOO")
            app.minute_series("VOO")
        self.assertEqual(len(calls), 1)
        self.assertIn("UsMinute", calls[0])

    def test_no_data_is_an_error_not_an_empty_chart(self):
        with mock.patch.object(app, "fetch", lambda url, **kw: '{"code":0,"data":{"usVOO":{"data":{"data":[],"date":"20261103"}}}}'):
            with self.assertRaises(ValueError):
                app.minute_series("VOO")


class NewStock(unittest.TestCase):
    """A stock bought for the first time gets its price and history by itself (app.fill_missing)."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patches = [mock.patch.object(app, "DATA", self.dir.name), mock.patch.object(app, "DB_PATH", os.path.join(self.dir.name, "ledger.db"))]
        for p in self.patches:
            p.start()
        app.init_db()
        app._missing_tries.clear()
        self.uid = app.create_user("tester", "x")
        app.put_doc(self.uid, "trades", "t1", {"symbol": "VOO", "side": "buy", "shares": 3, "price": 690, "date": "2026-10-13"})
        app.put_doc(self.uid, "trades", "t2", {"symbol": "PEP", "side": "buy", "shares": 2, "price": 131, "date": "2026-10-15"})
        app.put_doc(self.uid, "trades", "t3", {"symbol": "PEP", "side": "sell", "shares": 2, "price": 137, "date": "2026-10-22"})   # sold out
        app.put_doc(self.uid, "config", "main", {"prices": {"VOO": 693.54}})
        app.put_doc(0, "history", "VOO", {"symbol": "VOO", "closes": {"2026-11-03": 693.54}})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_only_stocks_held_now_are_wanted(self):
        self.assertEqual(app.held_symbols(self.uid), ["VOO"])           # PEP was bought and sold: not held
        self.assertEqual(app.missing_market_data(self.uid), [])

    def test_a_new_buy_without_a_price_is_fetched_once_and_not_hammered(self):
        app.put_doc(self.uid, "trades", "t4", {"symbol": "BAC", "side": "buy", "shares": 1, "price": 50, "date": "2026-11-06"})
        self.assertEqual(app.missing_market_data(self.uid), ["BAC"])
        calls = []
        with mock.patch.object(app, "refresh_market", lambda uid: calls.append(uid)):
            self.assertEqual(app.fill_missing(self.uid, now=1000.0), ["BAC"])
            self.assertEqual(app.fill_missing(self.uid, now=1010.0), [])            # too soon to try again
            self.assertEqual(app.fill_missing(self.uid, now=1000.0 + app.MISSING_RETRY + 1), ["BAC"])
            self.assertEqual(app.fill_missing(self.uid, now=2000.0 + 2 * app.MISSING_RETRY), ["BAC"])
            self.assertEqual(app.fill_missing(self.uid, now=9e6), [])               # three tries and it still has no data: stop
        self.assertEqual(len(calls), 3)

    def test_nothing_is_fetched_when_every_held_stock_has_data(self):
        with mock.patch.object(app, "refresh_market", lambda uid: self.fail("should not run")):
            self.assertEqual(app.fill_missing(self.uid), [])

    def test_a_stock_with_a_price_but_no_history_still_counts_as_missing(self):
        app.put_doc(self.uid, "trades", "t5", {"symbol": "KO", "side": "buy", "shares": 1, "price": 60, "date": "2026-11-06"})
        app.put_doc(self.uid, "config", "main", {"prices": {"VOO": 693.54, "KO": 61.0}}, merge=True)
        self.assertEqual(app.missing_market_data(self.uid), ["KO"])


class Dividends(unittest.TestCase):
    """Cash dividends from Sina's adjustment rows (app.us_dividends): the interest SGOV pays each month."""

    @staticmethod
    def sina(rows):
        return "var X_qfq= " + json.dumps({"total": len(rows), "data": [{"d": d, "f": str(f), "c": str(c)} for d, f, c in rows]})

    def dividends(self, rows):
        with mock.patch.object(app, "fetch", lambda url, **kw: self.sina(rows)):
            return app.us_dividends("SGOV")

    def test_each_step_between_rows_is_the_dividend_that_went_ex_on_the_newer_date(self):
        got = self.dividends([("2026-11-02", 1, 0), ("2026-10-01", 1, -0.328581), ("2026-09-01", 1, -0.629128)])
        self.assertEqual(got, [["2026-10-01", "", 0.300547], ["2026-11-02", "", 0.328581]])   # the oldest row has nothing older to step from

    def test_a_split_between_rows_and_a_row_that_steps_the_wrong_way_are_skipped_not_guessed(self):
        got = self.dividends([("2026-06-01", 2, -1.0), ("2026-03-01", 2, -2.0), ("2025-12-01", 1, -3.0), ("2025-09-01", 1, -1.0)])
        self.assertEqual(got, [["2026-06-01", "", 0.5]])       # (-1 - -2) / factor 2; 03-01 vs 12-01 crosses a split; 12-01 steps the wrong way

    def test_no_adjustment_file_means_no_dividends(self):
        def gone(url, **kw):
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)
        with mock.patch.object(app, "fetch", gone):
            self.assertEqual(app.us_dividends("NEWCO"), [])


class EventStream(unittest.TestCase):
    """The push stream (Handler.stream_events): a line when the version moves, comments when idle, a slot limit."""

    class Fake:
        def __init__(self):
            self.out, self.codes, self.close_connection = b"", [], False
            self.wfile = self

        def send_response(self, code): self.codes.append(code)
        def send_header(self, k, v): pass
        def end_headers(self): pass
        def write(self, b): self.out += b
        def flush(self): pass
        def send_json(self, code, obj): self.codes.append(code)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patches = [mock.patch.object(app, "DATA", self.dir.name), mock.patch.object(app, "DB_PATH", os.path.join(self.dir.name, "ledger.db"))]
        for p in self.patches:
            p.start()
        app.init_db()
        self.uid = app.create_user("tester", "x")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_it_sends_the_version_and_then_each_change(self):
        import threading, time
        f = self.Fake()
        with mock.patch.object(app, "EVENTS_MAX", 1.2), mock.patch.object(app, "EVENTS_POLL", 0.05), mock.patch.object(app, "EVENTS_BEAT", 0.3):
            t = threading.Thread(target=app.Handler.stream_events, args=(f, self.uid))
            t.start()
            time.sleep(0.3)
            app.put_doc(self.uid, "config", "main", {"prices": {"VOO": 700}}, merge=True)
            t.join(5)
        lines = [x for x in f.out.decode().split("\n\n") if x.startswith("data:")]
        self.assertGreaterEqual(len(lines), 2)                 # the first version, then the change
        self.assertNotEqual(lines[0], lines[-1])
        self.assertIn(": ", f.out.decode())                    # idle comments in between
        self.assertEqual(f.codes, [200])

    def test_a_full_house_is_turned_away(self):
        f = self.Fake()
        full = threading.BoundedSemaphore(1)
        full.acquire()
        with mock.patch.object(app, "_event_slots", full):
            app.Handler.stream_events(f, self.uid)
        self.assertEqual(f.codes, [503])


class FakeAlpaca:
    """A tiny WebSocket server on localhost speaking the part of Alpaca's protocol the client uses."""

    def __init__(self, auth_ok=True):
        import socket
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.got, self.auth_ok = [], auth_ok
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def frame(self, text, op=1):
        import struct
        b = text.encode()
        head = bytes([0x80 | op, len(b)]) if len(b) < 126 else bytes([0x80 | op, 126]) + struct.pack(">H", len(b))
        return head + b

    def read_frame(self, c):
        import struct
        def need(n):
            out = b""
            while len(out) < n:
                chunk = c.recv(n - len(out))
                if not chunk:
                    raise EOFError
                out += chunk
            return out
        b0, b1 = need(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", need(2))[0]
        mask = need(4)
        data = bytes(x ^ mask[i % 4] for i, x in enumerate(need(n)))
        return b0 & 0x0F, data.decode()

    def run(self):
        import base64
        import hashlib
        c, _ = self.srv.accept()
        req = b""
        while b"\r\n\r\n" not in req:
            req += c.recv(4096)
        key = [l.split(b": ")[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0].decode()
        acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        c.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
        c.sendall(self.frame('[{"T":"success","msg":"connected"}]'))
        try:
            while True:
                op, text = self.read_frame(c)
                if op == 9:
                    continue
                self.got.append(json.loads(text))
                if self.got[-1].get("action") == "auth":
                    c.sendall(self.frame('[{"T":"success","msg":"authenticated"}]' if self.auth_ok else '[{"T":"error","code":402,"msg":"auth failed"}]'))
                if self.got[-1].get("action") == "subscribe":
                    now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
                    c.sendall(self.frame(json.dumps([{"T": "t", "S": "VOO", "p": 702.5, "s": 10, "c": ["@"], "t": now},
                                                     {"T": "t", "S": "VOO", "p": 1.0, "s": 1, "c": ["I"], "t": now}])))   # the odd lot must be ignored
        except (EOFError, OSError):
            pass


class LiveTrades(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.patches = [mock.patch.object(app, "DATA", self.dir.name), mock.patch.object(app, "DB_PATH", os.path.join(self.dir.name, "ledger.db")),
                        mock.patch.object(app, "in_session", lambda sym, now=None: True),
                        mock.patch.object(app, "sina_quotes", lambda syms: {})]
        for p in self.patches:
            p.start()
        app.init_db()
        app._live.clear()
        self.uid = app.create_user("tester", "x")
        app.put_doc(self.uid, "trades", "t1", {"symbol": "VOO", "side": "buy", "shares": 1, "price": 690, "date": "2026-10-13"})
        app.put_doc(self.uid, "config", "main", {"prices": {"VOO": 693.54}, "quotes": {"VOO": {"date": "2026-11-03", "kind": "close", "source": "腾讯财经"}}})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        app._live.clear()
        self.dir.cleanup()

    def test_trades_become_live_prices_and_odd_lots_are_ignored(self):
        import time
        now = time.time()
        iso = lambda t: __import__("datetime").datetime.fromtimestamp(t, __import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        errs = app.handle_alpaca([{"T": "t", "S": "VOO", "p": 700.0, "c": ["@"], "t": iso(now - 1)}, {"T": "t", "S": "VOO", "p": 5.0, "c": ["I"], "t": iso(now)},
                                  {"T": "error", "code": 406, "msg": "connection limit"}], now)
        self.assertEqual(errs, ["406 connection limit"])
        self.assertEqual(app.live_price("VOO", now)[0], 700.0)
        self.assertIsNone(app.live_price("VOO", now + app.LIVE_FRESH + 5))        # too old: the poll takes over again
        app.handle_alpaca([{"T": "t", "S": "VOO", "p": 699.0, "c": ["@"], "t": iso(now - 5)}], now)   # older than the one held
        self.assertEqual(app.live_price("VOO", now)[0], 700.0)

    def test_a_clearly_newer_polled_price_replaces_a_quiet_trade_and_reaches_open_pages(self):
        import time
        now = time.time()
        sina = lambda price, ts: {"price": price, "date": "2026-11-04", "currency": "USD", "name": "", "code": "VOO", "kind": "live", "source": "新浪财经", "ts": ts}
        app.note_trade("VOO", 701.0, now - 12, now)
        for ts, price, kept in ((now - 10, 650.0, 701.0), (now - 4, 702.0, 702.0)):   # within the margin, then clearly newer
            with mock.patch.object(app, "sina_quotes", lambda syms: {"VOO": sina(price, ts)}), mock.patch.object(app, "quotes", lambda syms: ({}, {})):
                app.refresh_quotes(self.uid)
            self.assertEqual(app.live_snapshot()["VOO"][0], kept)
        cfg = app.get_doc(self.uid, "config", "main")
        self.assertEqual((cfg["prices"]["VOO"], cfg["quotes"]["VOO"]["source"]), (702.0, "新浪财经"))
        self.assertFalse(app.note_trade("VOO", 699.0, now - 6, now))                  # an older trade arriving late changes nothing
        self.assertTrue(app.note_trade("VOO", 703.0, now - 1, now))                   # a newer one takes over again
        self.assertFalse(app.note_poll("VOO", sina(704.0, now + 60), now))            # a time from the future is not believed
        self.assertFalse(app.note_poll("VOO", {"price": 704.0, "source": "腾讯财经"}, now))   # nor a quote without a trade time

    def test_the_delay_report_covers_the_trades_since_the_last_one(self):
        import time
        now = time.time()
        app._lags.clear()
        for i, lag in enumerate((0.1, 0.2, 3.0)):
            app.note_trade("VOO", 700.0 + i, now - lag + i * 10, now + i * 10)
        line = app.lag_report(0.05)
        self.assertIn("3 trades, trade-to-server delay median 0.20 s, 90% 3.00 s, 1 over 2 s, longest own pause 0.05 s", line)
        self.assertIsNone(app.lag_report(0.0))                                        # nothing new: no line

    def test_a_fresh_live_trade_beats_the_poll_and_is_saved_as_live(self):
        import time
        app.put_doc(self.uid, "config", "main", {"quotes": {"VOO": {"date": "2026-11-04", "kind": "live", "source": "腾讯财经"}}}, merge=True)
        app.note_trade("VOO", 701.0, time.time())
        poll = {"price": 650.0, "date": "2026-11-04", "currency": "USD", "name": "VOO", "code": "VOO", "kind": "live"}
        with mock.patch.object(app, "quotes", lambda syms: ({"VOO": poll}, {})), mock.patch.object(app, "in_session", lambda sym, now=None: True):
            self.assertEqual(app.refresh_quotes(self.uid), {})                    # the poll's 650 is not written over the live 701
        app.save_live()
        cfg = app.get_doc(self.uid, "config", "main")
        self.assertEqual((cfg["prices"]["VOO"], cfg["quotes"]["VOO"]["kind"], cfg["quotes"]["VOO"]["source"]), (701.0, "live", "Alpaca IEX"))

    def test_the_client_logs_in_subscribes_and_applies_trades(self):
        import time
        srv = FakeAlpaca()
        app.set_meta("alpaca_key", "K")
        app.set_meta("alpaca_secret", "S")
        t = threading.Thread(target=app.alpaca_loop, kwargs={"host": "127.0.0.1", "path": "/", "port": srv.port, "tls": False, "retry": 1}, daemon=True)
        with mock.patch.object(app, "LIVE_SAVE", 0.2):
            t.start()
            for _ in range(60):
                if app.live_price("VOO"):
                    break
                time.sleep(0.1)
            self.assertIsNotNone(app.live_price("VOO"))
            self.assertEqual(app.live_price("VOO")[0], 702.5)                     # the odd lot at 1.0 did not replace it
            time.sleep(0.5)
        self.assertEqual(srv.got[0], {"action": "auth", "key": "K", "secret": "S"})
        self.assertEqual(srv.got[1], {"action": "subscribe", "trades": ["VOO"]})
        self.assertEqual(app.get_doc(self.uid, "config", "main")["prices"]["VOO"], 702.5)

    def test_an_idle_line_after_a_pong_is_not_an_error(self):
        import socket
        ws = app.WebSocket.__new__(app.WebSocket)
        ws.buf, ws.timeout = b"", socket.timeout
        pong = bytes([0x8A, 0])
        chunks = [pong]

        class Line:
            def recv(self, n):
                if chunks:
                    return chunks.pop()
                raise socket.timeout("idle")
        ws.s = Line()
        self.assertIsNone(ws.recv())                                          # the pong, then silence: nothing arrived, no exception

    def test_a_refused_login_is_an_error_not_a_hang(self):
        srv = FakeAlpaca(auth_ok=False)
        ws = app.WebSocket("127.0.0.1", "/", srv.port, False)
        with self.assertRaises(PermissionError):
            app.alpaca_session(ws, "K", "bad")

    def test_the_push_stream_carries_live_quotes(self):
        import time
        app.note_trade("VOO", 703.0, time.time())
        f = EventStream.Fake()
        with mock.patch.object(app, "EVENTS_MAX", 0.6), mock.patch.object(app, "EVENTS_POLL", 0.05):
            app.Handler.stream_events(f, self.uid)
        out = f.out.decode()
        self.assertIn("event: quote", out)
        self.assertIn('"VOO": [703.0', out)
