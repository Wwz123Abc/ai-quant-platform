// Bookkeeping rules (static/calc.js). Run: node --test ledger/tests/calc.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const ctx = {};
vm.runInNewContext(readFileSync(new URL("../static/calc.js", import.meta.url), "utf8"), ctx);
const C = ctx.LedgerCalc;
const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-9, `${a} != ${b}`);

const buy = (date, shares, price, fees = 0) => ({ date, side: "buy", symbol: "X", shares, price, fees });
const sell = (date, shares, price, fees = 0) => ({ date, side: "sell", symbol: "X", shares, price, fees });

test("moving average cost and realized gain", () => {
  const h = C.holdings([buy("2026-01-02", 10, 100, 1), buy("2026-02-02", 10, 120, 1), sell("2026-03-02", 5, 130, 1)]).X;
  // average cost (1001 + 1201) / 20 = 110.1; selling 5 realizes 5 * 130 - 1 - 5 * 110.1
  near(h.realized, 5 * 130 - 1 - 5 * 110.1);
  near(h.shares, 15);
  near(h.cost, 2202 - 5 * 110.1);
  near(h.fees, 3);
});

test("selling more than held is flagged and capped", () => {
  const h = C.holdings([buy("2026-01-02", 2, 10), sell("2026-01-03", 3, 12)]).X;
  assert.equal(h.oversold.length, 1);
  near(h.shares, 0);
  near(h.realized, 2 * 12 - 2 * 10);
});

test("a dividend is income net of tax and leaves shares and cost alone", () => {
  const h = C.holdings([buy("2026-01-02", 10, 100), { date: "2026-03-31", side: "dividend", symbol: "X", amount: 8, tax: 0.8 }]).X;
  near(h.dividends, 7.2);
  near(h.tax, 0.8);
  near(h.shares, 10);
  near(h.cost, 1000);
});

test("a split changes the share count and the average cost, not the total cost", () => {
  const recs = [buy("2026-01-02", 10, 300), { date: "2026-06-10", side: "split", symbol: "X", from: 1, to: 3 }];
  const h = C.holdings(recs).X;
  near(h.shares, 30);
  near(h.cost, 3000);
  near(h.cost / h.shares, 100);
  // a later sale at the post-split price realizes against the post-split average cost
  const after = C.holdings([...recs, sell("2026-07-01", 30, 110)]).X;
  near(after.realized, 30 * 110 - 3000);
  near(after.shares, 0);
});

test("a reverse split", () => {
  const h = C.holdings([buy("2026-01-02", 100, 2), { date: "2026-05-01", side: "split", symbol: "X", from: 10, to: 1 }]).X;
  near(h.shares, 10);
  near(h.cost / h.shares, 20);
});

test("a split comes before the trades of its own day", () => {
  // bought 10 before the split, 5 more on the split day at the new price: 10 * 2 + 5 = 25 shares
  const h = C.holdings([
    buy("2026-06-10", 5, 50),
    { date: "2026-06-10", side: "split", symbol: "X", from: 1, to: 2 },
    buy("2026-06-01", 10, 100),
  ]).X;
  near(h.shares, 25);
  near(h.cost, 1000 + 250);
});

test("a split with a missing or zero ratio changes nothing", () => {
  const h = C.holdings([buy("2026-01-02", 10, 100), { date: "2026-06-10", side: "split", symbol: "X", from: 0, to: 2 }]).X;
  near(h.shares, 10);
});

test("cash flows: buys out, sales and net dividends in, splits none", () => {
  near(C.cashFlow(buy("d", 10, 100, 1)), -1001);
  near(C.cashFlow(sell("d", 10, 100, 1)), 999);
  near(C.cashFlow({ side: "dividend", amount: 8, tax: 0.8 }), 7.2);
  near(C.cashFlow({ side: "split", from: 1, to: 2 }), 0);
});

test("record kinds", () => {
  assert.ok(C.isTrade({ side: "buy" }) && C.isTrade({ side: "sell" }));
  assert.ok(!C.isTrade({ side: "dividend" }) && !C.isTrade({ side: "split" }));
  near(C.ratio({ from: 1, to: 4 }), 4);
  near(C.ratio({ from: 10, to: 1 }), 0.1);
});

const TODAY = "2026-10-21";
const voo = (extra = []) => [{ date: "2025-10-01", side: "buy", symbol: "VOO", shares: 2, price: 600 }, ...extra];
const VOO_ACTIONS = { VOO: { dividends: [["2025-09-29", "2025-10-01", 1.74], ["2025-12-22", "2025-12-24", 1.771], ["2026-03-27", "2026-03-31", 1.8724]], splits: [] } };

test("missing dividends: only while held, estimated from the shares held before the ex-date", () => {
  const m = C.missingActions(voo(), VOO_ACTIONS, TODAY);
  // 2025-09-29 was before the first buy; the other two are missing, newest first
  assert.equal(m.map((x) => x.date).join(), "2026-03-27,2025-12-22");
  near(m[0].gross, 1.8724 * 2);
  assert.equal(m[0].pay, "2026-03-31");
});

test("a dividend record near the pay date ticks one dividend off, and only one", () => {
  const m = C.missingActions(voo([{ date: "2025-12-24", side: "dividend", symbol: "VOO", amount: 3.54, tax: 0.35 }]), VOO_ACTIONS, TODAY);
  assert.equal(m.map((x) => x.date).join(), "2026-03-27");
  // monthly payer: one record must not answer for two dividends a month apart
  const monthly = { SGOV: { dividends: [["2026-08-01", "2026-08-05", 0.4], ["2026-09-01", "2026-09-05", 0.4]], splits: [] } };
  const recs = [{ date: "2026-07-01", side: "buy", symbol: "SGOV", shares: 10, price: 100 },
    { date: "2026-08-20", side: "dividend", symbol: "SGOV", amount: 4, tax: 0 }];
  assert.equal(C.missingActions(recs, monthly, TODAY).length, 1);
});

test("future dividends and stocks never bought are not suggested", () => {
  const a = { VOO: { dividends: [["2026-12-20", "2026-12-24", 1.9]], splits: [] }, KO: { dividends: [["2026-09-15", "2026-10-01", 0.53]], splits: [] } };
  assert.equal(C.missingActions(voo(), a, TODAY).length, 0);
});

test("missing splits, and a recorded one within five days counts", () => {
  const a = { NFLX: { dividends: [], splits: [["2015-07-15", 1, 7], ["2025-11-17", 1, 10]] } };
  const buy = { date: "2025-10-01", side: "buy", symbol: "NFLX", shares: 1, price: 1170.9 };
  const m = C.missingActions([buy], a, TODAY);
  assert.equal(m.length, 1);
  assert.equal(m[0].kind, "split");
  assert.equal(m[0].to, 10);
  assert.equal(C.missingActions([buy, { date: "2025-11-18", side: "split", symbol: "NFLX", from: 1, to: 10 }], a, TODAY).length, 0);
});

test("after a recorded split, a later dividend is estimated on the split share count", () => {
  const a = { NFLX: { dividends: [["2026-01-10", "2026-01-20", 0.1]], splits: [["2025-11-17", 1, 10]] } };
  const recs = [{ date: "2025-10-01", side: "buy", symbol: "NFLX", shares: 1, price: 1170.9 }, { date: "2025-11-17", side: "split", symbol: "NFLX", from: 1, to: 10 }];
  const m = C.missingActions(recs, a, TODAY);
  assert.equal(m.length, 1);
  near(m[0].shares, 10);
  near(m[0].gross, 1);
});

test("split list: market data and records merged, a record near a market split is the same split", () => {
  const actions = { NFLX: { dividends: [], splits: [["2015-07-15", 1, 7], ["2025-11-17", 1, 10]] } };
  const records = [{ date: "2025-11-18", side: "split", symbol: "NFLX", from: 1, to: 10 }, { date: "2026-05-01", side: "split", symbol: "NFLX", from: 2, to: 1 }];
  const s = C.splitList("NFLX", actions, records);
  assert.equal(s.map(([d, k]) => d + ":" + k).join(), "2015-07-15:7,2025-11-17:10,2026-05-01:0.5");
  assert.equal(C.splitList("VOO", actions, records).length, 0);
});

test("factor after a date and split-adjusted bars", () => {
  const splits = [["2015-07-15", 7], ["2025-11-17", 10]];
  near(C.factorAfter("2015-07-14", splits), 70);
  near(C.factorAfter("2015-07-15", splits), 10); // the split day is already split
  near(C.factorAfter("2025-11-17", splits), 1);
  const bars = [{ date: "2025-11-14", open: 1110, high: 1120, low: 1100, close: 1112, volume: 3e6 },
    { date: "2025-11-17", open: 111, high: 112, low: 109, close: 110.29, volume: 4e7 }];
  const adj = C.splitAdjust(bars, [["2025-11-17", 10]]);
  near(adj[0].close, 111.2);
  near(adj[0].volume, 3e7);
  assert.equal(adj[1], bars[1]); // after the split: untouched
  assert.equal(C.splitAdjust(bars, []), bars);
});

test("month arithmetic keeps month ends, as Treasury coupon dates do", () => {
  assert.equal(C.addMonths("2029-06-30", -6), "2028-12-31");
  assert.equal(C.addMonths("2028-02-29", -6), "2027-08-31");
  assert.equal(C.addMonths("2026-05-15", 6), "2026-11-15");
  assert.equal(C.dayDiff("2026-06-30", "2026-12-31"), 184);
});

test("Treasury carried at cost until maturity: a coupon counts the day it is paid, the face value comes back at maturity", () => {
  const b = { kind: "bond", face: 1000, price: 98, coupon: 4, freq: 2, settle: "2026-01-01", maturity: "2027-01-01", accruedPaid: 5 };
  assert.equal(C.fixedOn(b, "2025-12-31"), null);
  const before = C.fixedOn(b, "2026-06-30"); // the day before the first coupon: nothing counted, carried at cost
  near(before.value, 985);
  near(before.income, 0);
  const paid = C.fixedOn(b, "2026-07-01"); // the coupon date: 20 is income, the value does not move
  near(paid.value, 985);
  near(paid.income, 20);
  const end = C.fixedOn(b, "2027-01-01"); // maturity: the last coupon, and face minus cost
  assert.equal(end.matured, true);
  near(end.value, 0);
  near(end.income, 40 + 1000 - 985);
  near(C.fixedOn({ ...b, markPrice: 99, markDate: "2026-07-01" }, "2026-07-01").value, 990); // the reference price replaces the cost
});

test("time deposit carried at the principal; the interest counts on the maturity date", () => {
  const t = { kind: "deposit", principal: 5000, interest: 100, start: "2026-06-01", maturity: "2026-12-01" };
  near(C.fixedOn(t, "2026-09-01").value, 5000);
  near(C.fixedOn(t, "2026-09-01").income, 0);
  const end = C.fixedOn(t, "2026-12-01");
  near(end.value, 0);
  near(end.income, 100);
});

// The rules the quant platform must apply alike (quantlab/tests/test_contract.py reads the same file).
const contract = JSON.parse(readFileSync(new URL("./fixtures/contract.json", import.meta.url), "utf8"));

test("contract: holdings", () => {
  for (const c of contract.holdings) {
    const h = C.holdings(c.records);
    for (const [sym, want] of Object.entries(c.holdings)) {
      near(h[sym].shares, want.shares);
      near(h[sym].cost, want.cost);
    }
  }
});

test("contract: Treasuries and deposits", () => {
  for (const c of contract.fixed) {
    c.dates.forEach((d, i) => {
      const got = C.fixedOn(c.item, d), want = c.expected[i];
      if (want === null) return assert.equal(got, null, c.name + " " + d);
      near(got.value, want.value);
      assert.equal(got.matured, want.matured, c.name + " " + d);
    });
  }
});

test("all held stocks as one: value, change against the previous closes, and what it leaves out", () => {
  const toUSD = (n, ccy) => (ccy === "HKD" ? n / 8 : n);
  const q = C.portfolioQuote([
    { shares: 2, ccy: "USD", price: 110, prev: 100 },        // +20 on 200
    { shares: 10, ccy: "USD", price: 50, prev: 52 },         // -20 on 520
    { shares: 100, ccy: "HKD", price: 80, prev: 80 },        // 1000 USD, flat
    { shares: 5, ccy: "USD", price: 30, prev: 0 },           // no previous close: in the value, not in the change
    { shares: 3, ccy: "USD", price: 0, prev: 10 },           // no price: left out
    { shares: 0, ccy: "USD", price: 99, prev: 98 },          // sold out: ignored
  ], toUSD);
  near(q.value, 220 + 500 + 1000 + 150);
  near(q.change, 0);
  near(q.pct, 0);
  assert.deepEqual([q.count, q.missing, q.withPrev], [4, 1, 3]);
  const up = C.portfolioQuote([{ shares: 10, ccy: "USD", price: 102, prev: 100 }], toUSD);
  near(up.change, 20);
  near(up.pct, 2);
  assert.equal(C.portfolioQuote([], toUSD).pct, null);
  assert.equal(C.portfolioQuote([{ shares: 1, ccy: "USD", price: 10, prev: 0 }], toUSD).pct, null);
});

test("the day's change counts what was bought or sold since the previous close", () => {
  const buy = (date, shares, price, fees = 0, symbol = "X") => ({ date, side: "buy", symbol, shares, price, fees });
  const sell = (date, shares, price, fees = 0, symbol = "X") => ({ date, side: "sell", symbol, shares, price, fees });
  // all bought today (the NVDA case): measured from the buy prices, so it equals the floating result, not 5 x (price - prev)
  const nv = C.dayChange([buy("2026-11-10", 1, 169.99, 0, "NVDA"), buy("2026-11-10", 1, 173, 0, "NVDA"), buy("2026-11-10", 3, 169.99, 0, "NVDA")], "NVDA", "2026-11-09", 168.89, 178.66);
  near(nv.amount, 5 * 168.89 - (169.99 + 173 + 3 * 169.99));
  near(nv.amount, -8.51);
  near(nv.base, 852.96);
  assert.deepEqual([nv.held, nv.now, nv.traded], [0, 5, true]);
  near(nv.basis, 852.96);                       // the line breaks even at what the shares cost: now x price - basis = amount
  near(5 * 168.89 - nv.basis, nv.amount);
  // held from before and untouched: price change on the shares
  const still = C.dayChange([buy("2026-10-01", 3, 90)], "X", "2026-11-09", 110, 100);
  near(still.amount, 30);
  near(still.base, 300);
  assert.equal(still.traded, false);
  // held 2, bought 2 more today with a fee: old shares from the close, new shares from the buy price
  const more = C.dayChange([buy("2026-10-01", 2, 90), buy("2026-11-10", 2, 105, 0.01)], "X", "2026-11-09", 110, 100);
  near(more.amount, 2 * 10 + 2 * (110 - 105) - 0.01);
  near(more.base, 200 + 210);
  // held 5, sold 2 today: the sold shares count at their sale price
  const less = C.dayChange([buy("2026-10-01", 5, 90), sell("2026-11-10", 2, 108, 0.01)], "X", "2026-11-09", 110, 100);
  near(less.amount, 3 * 10 + 2 * (108 - 100) - 0.01);
  // other stocks are ignored; a split or a missing price leaves it undecided
  near(C.dayChange([buy("2026-11-10", 9, 1, 0, "Y"), buy("2026-10-01", 1, 90)], "X", "2026-11-09", 110, 100).amount, 10);
  assert.equal(C.dayChange([{ date: "2026-10-05", side: "split", symbol: "X", from: 1, to: 2 }], "X", "2026-11-09", 110, 100), null);
  assert.equal(C.dayChange([], "X", "2026-11-09", 110, 0), null);
  assert.equal(C.dayChange([], "X", "", 110, 100), null);
  // the portfolio card sums these instead of shares x (price - prev)
  const toUSD = (n) => n;
  const q = C.portfolioQuote([{ shares: 5, ccy: "USD", price: 168.89, prev: 178.66, day: nv }, { shares: 3, ccy: "USD", price: 110, prev: 100, day: still }], toUSD);
  near(q.change, -8.51 + 30);
  near(q.pct, ((-8.51 + 30) / (852.96 + 300)) * 100);
});

test("the held stocks as one intraday line: forward-filled per minute, the previous close before a stock's first minute", () => {
  const toUSD = (n, ccy) => (ccy === "HKD" ? n / 8 : n);
  const r = C.intradayPortfolio([
    { shares: 2, ccy: "USD", prev: 100, points: [[60, 101], [120, 103]] },
    { shares: 1, ccy: "USD", prev: 50, points: [[120, 49], [180, 52]] },
    { shares: 5, ccy: "USD", prev: 0, points: [[60, 9]] },                 // no previous close: skipped
    { shares: 1, ccy: "USD", prev: 10, points: [] },                       // no minutes: skipped
  ], toUSD);
  assert.deepEqual([...r.t], [60, 120, 180]);
  near(r.base, 250);
  near(r.v[0], 2 * 101 + 50);        // the second stock has not traded yet: it counts at its previous close
  near(r.v[1], 2 * 103 + 49);
  near(r.v[2], 2 * 103 + 52);        // the first stock keeps its last price
  assert.deepEqual([r.used, r.skipped], [2, 2]);
  const hk = C.intradayPortfolio([{ shares: 80, ccy: "HKD", prev: 10, points: [[60, 12]] }], toUSD);
  near(hk.base, 100);
  near(hk.v[0], 120);
  assert.equal(C.intradayPortfolio([], toUSD).t.length, 0);
  // a stock bought today carries its basis (what it cost) and pbase from dayChange: the line is measured from there
  const nv = C.dayChange([{ date: "2026-11-10", side: "buy", symbol: "N", shares: 5, price: 170, fees: 0 }], "N", "2026-11-09", 168, 178);
  const today = C.intradayPortfolio([{ shares: 5, ccy: "USD", prev: 178, basis: nv.basis, pbase: nv.base, points: [[60, 168]] }], toUSD);
  near(today.base, 850);
  near(today.pbase, 850);
  near(today.v[0] - today.base, nv.amount);      // the chart's change is the card's change: -10, not 5 x (168 - 178) = -50
  near(C.intradayPortfolio([{ shares: 2, ccy: "USD", prev: 100, points: [[60, 101]] }], toUSD).pbase, 200);
  // shares bought mid-session count from the minute they were recorded: before it the line only moves with the old shares
  const recs2 = [{ date: "2026-11-10", side: "buy", symbol: "N", shares: 10, price: 100, fees: 0 }, { date: "2026-11-17", side: "buy", symbol: "N", shares: 7, price: 114, fees: 0, createdAt: "1970-01-01T00:02:30Z" }];
  const dc2 = C.dayChange(recs2, "N", "2026-11-16", 115, 119);
  const pts2 = [[60, 120], [120, 118], [180, 114], [240, 115]];
  const mid = C.intradayPortfolio([{ shares: 17, ccy: "USD", prev: 119, basis: dc2.basis, pbase: dc2.base, lots: dc2.lots, points: pts2 }], toUSD);
  near(mid.v[0] - mid.base, 10 * (120 - 119));            // before the buy: only the 10 old shares, not 7 x (120 - 114)
  near(mid.v[1] - mid.base, 10 * (118 - 119));
  near(mid.v[2] - mid.base, 10 * (114 - 119) + 7 * (114 - 114));   // at the buy the new shares start from their buy price
  near(mid.v[3] - mid.base, dc2.amount);                  // and the last minute is still the card's change
  const unknown = C.intradayPortfolio([{ shares: 17, ccy: "USD", prev: 119, basis: dc2.basis, pbase: dc2.base, lots: [{ ts: 0, shares: 7, amount: 798 }], points: pts2 }], toUSD);
  near(unknown.v[0] - unknown.base, 10 * 1 + 7 * (120 - 114));   // no usable time: counted from the first minute, as before
  // a stock that is new today (nothing held at the previous close) is flat until it is bought, whatever it did before
  const nw = [{ date: "2026-11-17", side: "buy", symbol: "W", shares: 4, price: 50, fees: 0, createdAt: "1970-01-01T00:02:30Z" }];
  const dcw = C.dayChange(nw, "W", "2026-11-16", 52, 49);
  const cw = C.intradayPortfolio([{ shares: 4, ccy: "USD", prev: 49, basis: dcw.basis, pbase: dcw.base, lots: dcw.lots, points: [[60, 47], [120, 55], [180, 50], [240, 52]] }], toUSD);
  near(cw.v[0] - cw.base, 0);                              // before the buy: nothing held, nothing gained
  near(cw.v[1] - cw.base, 0);
  near(cw.v[2] - cw.base, 0);                              // at the buy: from the buy price
  near(cw.v[3] - cw.base, dcw.amount);                     // 4 x (52 - 50) = 8, the card's change
  // recorded after the session ended: no usable minute, counted from the first minute (the old behaviour), and the end still agrees
  const late = C.intradayPortfolio([{ shares: 4, ccy: "USD", prev: 49, basis: dcw.basis, pbase: dcw.base, lots: [{ ts: 9999, shares: 4, amount: 200 }], points: [[60, 47], [240, 52]] }], toUSD);
  near(late.v[1] - late.base, dcw.amount);
});

test("SGOV's monthly interest is credited from market data, net of nothing, and never twice", () => {
  const recs = [{ date: "2026-09-10", side: "buy", symbol: "SGOV", shares: 20, price: 100.5, fees: 0 }, { date: "2026-10-20", side: "buy", symbol: "SGOV", shares: 10, price: 100.6, fees: 0 }];
  const actions = { SGOV: { dividends: [["2026-09-01", "", 0.3], ["2026-10-01", "", 0.3005], ["2026-11-02", "", 0.3286], ["2026-12-01", "", 0.3]], splits: [] } };
  const got = C.autoDividends(recs, actions, ["SGOV"], "2026-11-09");
  assert.equal(JSON.stringify(got.map((d) => [d.date, d.amount])), JSON.stringify([["2026-11-02", 9.86], ["2026-10-01", 6.01]]));   // before the first buy: none; after today: none
  assert.ok(got.every((d) => d.auto && d.side === "dividend" && d.tax === 0));
  const byHand = recs.concat([{ date: "2026-10-02", side: "dividend", symbol: "SGOV", amount: 6.01, tax: 0 }]);
  assert.equal(C.autoDividends(byHand, actions, ["SGOV"], "2026-11-09").map((d) => d.date).join(), "2026-11-02");   // October was recorded by hand
  assert.equal(C.autoDividends(recs, actions, ["VOO"], "2026-11-09").length, 0);                                     // only the symbols asked for
  near(C.holdings(recs.concat(got)).SGOV.dividends, 9.86 + 6.01);                                                  // and they count as income
});
