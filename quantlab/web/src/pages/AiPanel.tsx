import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { type AiRun, type AiStatus, api, post } from "../api/client";
import { AiReport, RATING, STATUS, yuan } from "../components/AiReport";
import { ErrorBox, Stat } from "../components/ui";

/** The AI report of one stock inside the stock analysis: the newest finished report with its summary, a button to make a new one
 *  (at most one per stock per close, and only when you press it), and what an unfinished run is doing. `closeDate` is the date of
 *  the latest close the analysis above was computed on. */
export default function AiPanel({ symbol, closeDate, onLabel }: { symbol: string; closeDate: string | null; onLabel?: (s: string) => void }) {
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["ai-status"], queryFn: () => api<AiStatus>("/api/ai/status") });
  const runs = useQuery({
    queryKey: ["ai-runs", symbol],
    queryFn: () => api<AiRun[]>(`/api/ai/runs?symbol=${encodeURIComponent(symbol)}&limit=20`),
    refetchInterval: (q) => (q.state.data?.some((r) => r.status === "queued" || r.status === "running") ? 5_000 : false),
  });
  const create = useMutation({
    mutationFn: () => post<AiRun>("/api/ai/runs", { symbol }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ai-runs", symbol] });
      qc.invalidateQueries({ queryKey: ["ai-status"] });
    },
  });
  const sorted = [...(runs.data ?? [])].sort((a, b) => b.id - a.id);
  const pending = sorted.find((r) => r.status === "queued" || r.status === "running");
  const failed = !pending && sorted[0]?.status === "failed" ? sorted[0] : undefined;
  const done = sorted.find((r) => r.status === "done");
  // the report itself (its sections) is only in the single-run endpoint
  const detail = useQuery({
    queryKey: ["ai-run", done?.id],
    queryFn: () => api<AiRun>(`/api/ai/runs/${done?.id}`),
    enabled: done != null,
  });
  const st = status.data;
  const ready = !!st?.available && !!st.configured;
  const upToDate = done != null && closeDate != null && done.trade_date >= closeDate;
  const blocked = !ready || create.isPending || !!pending || upToDate;
  const run = detail.data;
  // pressing 分析 starts the AI report too: once per analysis, and only when there is nothing running and no report for this close yet
  // the tab title says where the report stands: running, or the rating of the newest one
  const label = pending ? "生成中" : create.isPending ? "提交中" : done?.rating ? RATING[done.rating] ?? done.rating : "";
  useEffect(() => { onLabel?.(label); }, [label]); // eslint-disable-line react-hooks/exhaustive-deps
  const autoStarted = useRef(false);
  useEffect(() => {
    if (autoStarted.current || !runs.isSuccess || !st) return;
    autoStarted.current = true;
    if (ready && !pending && !upToDate) create.mutate();
  }, [runs.isSuccess, st]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="card">
      <h2>AI 研报</h2>
      <p className="hint">多个 AI 角色读完这页的数据后写的分析和评级，点“分析”时同时生成，同一收盘日只生成一次。评级只作参考，不改变按你的规则得出的结论。</p>
      {st && !st.available ? <div className="notice">没有安装 AI 组件。</div> : null}
      {st && st.available && !st.configured ? <div className="notice">还没有配置大模型密钥（DEEPSEEK_API_KEY）。</div> : null}
      {done ? (
        <div className="stats">
          <Stat k={pending ? "上一份的评级（旧）" : "最近一次评级"} v={done.rating ? RATING[done.rating] ?? done.rating : "—"} s={`${done.trade_date} 收盘后 · ${yuan(done.cost_cny)}`} />
          <Stat k="来源" v={{ manual: "手动", schedule: "每周任务", cli: "命令行" }[done.source] ?? done.source}
            s={<Link to={`/ai/runs/${done.id}`}>打开完整报告 #{done.id}</Link>} />
        </div>
      ) : runs.isSuccess && !pending ? <p className="empty">这只股票还没有 AI 研报。</p> : null}
      {pending ? (
        <div className="notice" role="status">
          新的一份 #{pending.id} {STATUS[pending.status]}，通常几分钟，完成后这里自动换成新的。
          {done ? `下面折叠着的是上一份（${done.trade_date} 收盘后，#${done.id}），已经过时，只在新的出来之前留作参考。` : ""}
        </div>
      ) : null}
      {failed ? <div className="error">上一次分析失败：{failed.error ?? "没有说明原因"}（失败的不收费）</div> : null}
      <div style={{ margin: "10px 0" }}>
        <button onClick={() => create.mutate()} disabled={blocked}>
          {pending ? "分析中…" : upToDate ? `已是最新（${done?.trade_date} 收盘，同一天只分析一次）` : done ? "按最新收盘更新 AI 研报（约 ¥0.9，几分钟）" : "生成 AI 研报（约 ¥0.9，几分钟）"}
        </button>
        <ErrorBox error={create.error ?? runs.error ?? detail.error} />
      </div>
      {run && pending ? (
        <details className="report-section">
          <summary>上一份报告（{run.trade_date} 收盘后，已过时）</summary>
          <AiReport run={run} />
        </details>
      ) : run ? <AiReport run={run} /> : null}
      {sorted.length > 1 || (sorted.length === 1 && pending) ? (
        <details className="report-section">
          <summary>这只股票的历史报告（{sorted.length} 份）</summary>
          <div className="table-wrap">
            <table>
              <thead><tr><th>编号</th><th>收盘日</th><th>评级</th><th>来源</th><th>状态</th><th className="num">费用</th></tr></thead>
              <tbody>
                {sorted.map((r) => (
                  <tr key={r.id}>
                    <td><Link to={`/ai/runs/${r.id}`}>#{r.id}</Link></td>
                    <td>{r.trade_date}</td>
                    <td>{r.rating ? RATING[r.rating] ?? r.rating : "—"}</td>
                    <td>{{ manual: "手动", schedule: "每周二任务", cli: "命令行" }[r.source] ?? r.source}</td>
                    <td className={r.status === "failed" ? "down" : undefined} title={r.error ?? undefined}>{STATUS[r.status]}</td>
                    <td className="num">{yuan(r.cost_cny)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
      <p className="hint">报告由 AI 生成，可能有事实错误，只作研究参考，不构成投资建议。每月 ¥100 预算的上限照旧。</p>
    </div>
  );
}
