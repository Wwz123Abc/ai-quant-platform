import { useQuery } from "@tanstack/react-query";
import { type AiRun, api, type HoldingsReview } from "../api/client";
import { RATING, STATUS } from "../components/AiReport";
import { Signed } from "../components/ui";
import { pctPlain } from "../lib/format";

const RECENT_KEY = "quantlab.recent-analyses";
const RECENT_MAX = 6;

/** The symbols analysed lately, newest first (kept in this browser only). */
export function loadRecent(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(RECENT_KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((x) => typeof x === "string").slice(0, RECENT_MAX) : [];
  } catch {
    return [];
  }
}

export function rememberRecent(symbol: string): string[] {
  const next = [symbol, ...loadRecent().filter((s) => s !== symbol)].slice(0, RECENT_MAX);
  try {
    localStorage.setItem(RECENT_KEY, JSON.stringify(next));
  } catch {
    /* private mode or full storage: the list just is not kept */
  }
  return next;
}

const SOURCE: Record<string, string> = { manual: "手动", schedule: "每周二任务", cli: "命令行" };

/** What the stock-analysis page shows before anything is analysed: the recent symbols, and one line per holding with its
 *  weight and the newest AI rating, so the Tuesday reports can be read at a glance. A row starts the analysis of that stock. */
export default function AnalyzeHome({ recent, onPick }: { recent: string[]; onPick: (symbol: string) => void }) {
  const review = useQuery({ queryKey: ["hreview"], queryFn: () => api<HoldingsReview>("/api/holdings/review"), retry: false });
  const runs = useQuery({ queryKey: ["ai-runs", "all"], queryFn: () => api<AiRun[]>("/api/ai/runs?limit=300") });
  const funds = new Set(review.data?.funds ?? []); // ETFs have no company report to rate: they are not listed here
  const positions = [...(review.data?.valuation.positions ?? [])].filter((p) => p.shares > 0 && !funds.has(p.symbol)).sort((a, b) => (b.value ?? 0) - (a.value ?? 0));
  const latest = new Map<string, AiRun>(); // newest finished report per stock
  const running = new Set<string>();
  for (const r of [...(runs.data ?? [])].sort((a, b) => b.id - a.id)) {
    if (r.status === "done" && !latest.has(r.symbol)) latest.set(r.symbol, r);
    if (r.status === "queued" || r.status === "running") running.add(r.symbol);
  }
  return (
    <>
      {recent.length ? (
        <div className="chips" aria-label="最近分析过的">
          <span className="hint">最近看过</span>
          {recent.map((s) => <button key={s} type="button" className="chip" onClick={() => onPick(s)}>{s}</button>)}
        </div>
      ) : null}
      <div className="card">
        <h2>我的持仓<small className="hint">点一行分析这只股票，AI 研报同时开始生成（已是最新收盘的不重复收费）</small></h2>
        {positions.length ? (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>代码</th><th className="num">占比</th><th className="num">浮动盈亏</th><th>最近 AI 评级</th><th className="hide-sm">收盘日</th><th className="hide-sm">来源</th></tr>
              </thead>
              <tbody>
                {positions.map((p) => {
                  const ai = latest.get(p.symbol);
                  return (
                    <tr key={p.symbol} className="pick" tabIndex={0} onClick={() => onPick(p.symbol)}
                      onKeyDown={(e) => { if (e.key === "Enter") onPick(p.symbol); }}>
                      <td><b>{p.symbol}</b></td>
                      <td className="num">{pctPlain(p.weight, 1)}</td>
                      <td className="num"><Signed v={p.gain} digits={1} /></td>
                      <td>
                        {running.has(p.symbol) ? STATUS.running : ai?.rating ? RATING[ai.rating] ?? ai.rating : <span className="hint">—</span>}
                      </td>
                      <td className="hide-sm">{ai?.trade_date ?? ""}</td>
                      <td className="hide-sm">{ai ? SOURCE[ai.source] ?? ai.source : ""}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="empty">{review.isPending ? "正在读取持仓…" : "还没有同步持仓。到“持仓规则”页点“同步账本并检查”后，这里会列出你的持仓。"}</p>
        )}
        <p className="hint">评级是 AI 的参考意见，不改变按你的规则得出的结论。ETF（如 VOO、QQQM）不在这里列出：它们没有公司财报，也不参与买卖建议。</p>
      </div>
    </>
  );
}
