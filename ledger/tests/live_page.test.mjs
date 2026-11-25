// The page has two scripts with separate scopes: the first only carries data to the second, which owns the prices.
// Live trades were once applied in the first one, where every update threw and nothing on screen moved.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const html = readFileSync(new URL("../static/index.html", import.meta.url), "utf8");
const [shim, page] = [...html.matchAll(/<script>\r?\n([\s\S]*?)<\/script>/g)].map((m) => m[1]);

test("the first script leaves the page's own data alone", () => {
  assert.doesNotMatch(shim, /\b(state\.|todayUS\(|render\(|liveOver)/);
  assert.match(shim, /window\.ledgerLive\(/);
});

test("the page tells market data from own records the way the server does", () => {
  const py = readFileSync(new URL("../app.py", import.meta.url), "utf8");
  const server = [...py.match(/^SHARED_COLLS = \{([^}]*)\}/m)[1].matchAll(/"(\w+)"/g)].map((m) => m[1]).sort();
  assert.deepEqual(shim.match(/const SHARED = .*\((history[|\w]*)\)/)[1].split("|").sort(), server);
});

test("live trades are applied where the prices live", () => {
  assert.match(page, /const state = /);
  assert.match(page, /liveOver = \{\}/);
  assert.match(page, /window\.ledgerLive = /);
});
