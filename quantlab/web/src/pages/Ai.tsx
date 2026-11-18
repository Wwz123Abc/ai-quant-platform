import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, Navigate } from "react-router-dom";
import { type AiRun, type AiStatus, api, post } from "../api/client";
import { RATING, STATUS, yuan } from "../components/AiReport";
import { ErrorBox } from "../components/ui";

export { RATING, STATUS, yuan } from "../components/AiReport";

/** Each stock's newest report replaces its older ones: keeps a run when it is the newest of its stock, or the newest finished
 *  one while a newer run is still going or failed. Older runs stay on record (their cost counts toward the month's budget). */
export function latestPerSymbol(runs: AiRun[]): AiRun[] {
  const seen = new Set<string>();
  const doneSeen = new Set<string>();
  const keep = new Set<number>();
  for (const r of [...runs].sort((a, b) => b.id - a.id)) {
    if (!seen.has(r.symbol)) { seen.add(r.symbol); keep.add(r.id); }
    if (r.status === "done" && !doneSeen.has(r.symbol)) { doneSeen.add(r.symbol); keep.add(r.id); }
  }
  return runs.filter((r) => keep.has(r.id));
}

/** The old AI-report page now lives inside the stock analysis (the two were merged); its address leads there. */
export default function Ai() {
  return <Navigate to="/analyze" replace />;
}

/** The AI side of the stock analysis page that is not about one stock: the weekly task and every report on record. */
export function AiOverview() {
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["ai-status"], queryFn: () => api<AiStatus>("/api/ai/status"), refetchInterval: 15_000 });
  const [history, setHistory] = useState(false);
  const busy = (status.data?.budget.queued ?? 0) + (status.data?.budget.running ?? 0) > 0;
  const runs = useQuery({
    queryKey: ["ai-runs"],
    queryFn: () => api<AiRun[]>("/api/ai/runs?limit=100"),
    refetchInterval: busy ? 5_000 : false, // poll only while something is queued or running
  });
  const daily = useMutation({
    mutationFn: () => post<{ status: string }>("/api/schedule/run", {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["ai-status"] }),
  });

  const st = status.data;

  return (
    <>
      <ErrorBox error={status.error} />
        <div className="card">
          <h2>每周任务</h2>
          {st ? (
            <p>
              {st.schedule.enabled ? `每周二北京时间 ${st.schedule.time} 后自动运行一次` : "自动运行已关闭"}
              {st.schedule.last_run ? `，上次 ${st.schedule.last_run}` : "，还没有运行过"}。
              先给你持仓里的每只个股（不含 ETF）重新出一份 AI 研报（新的替换旧的，旧的在“显示历史”里），再给模拟账户记录决定，最后检查你的持仓。
            </p>
          ) : null}
          <button onClick={() => daily.mutate()} disabled={daily.isPending || st?.schedule.running}>
            {st?.schedule.running ? "运行中…" : "立即运行一次"}
          </button>
          <ErrorBox error={daily.error} />
      </div>

      <div className="card">
        <h2>分析记录</h2>
        <ErrorBox error={runs.error} />
        {runs.data?.length === 0 ? <p className="empty">还没有分析记录。</p> : null}
        {runs.data?.length ? (
          <>
          <label className="hint"><input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} /> 显示历史（每只股票默认只显示最新一份，新的替换旧的）</label>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>编号</th><th>代码</th><th>收盘日</th><th className="hide-sm">来源</th><th>状态</th><th>评级</th><th className="num hide-sm">模型调用</th><th className="num hide-sm">token（输入/输出）</th><th className="num">费用</th></tr>
              </thead>
              <tbody>
                {(history ? runs.data : latestPerSymbol(runs.data)).map((r) => (
                  <tr key={r.id}>
                    <td><Link to={`/ai/runs/${r.id}`}>#{r.id}</Link></td>
                    <td><Link to={`/analyze?symbol=${encodeURIComponent(r.symbol)}`}>{r.symbol}</Link></td>
                    <td>{r.trade_date}</td>
                    <td className="hint hide-sm">{{ manual: "手动", schedule: "每周任务", cli: "命令行" }[r.source] ?? r.source}</td>
                    <td className={r.status === "failed" ? "down" : undefined} title={r.error ?? undefined}>{STATUS[r.status]}</td>
                    <td>{r.rating ? RATING[r.rating] ?? r.rating : "—"}</td>
                    <td className="num hide-sm">{r.llm_calls}</td>
                    <td className="num hide-sm">{r.tokens_in.toLocaleString()} / {r.tokens_out.toLocaleString()}</td>
                    <td className="num">{yuan(r.cost_cny)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          </>
        ) : null}
        <p className="hint">报告由 AI 生成，可能有事实错误，只作研究参考，不构成投资建议。</p>
      </div>
    </>
  );
}
