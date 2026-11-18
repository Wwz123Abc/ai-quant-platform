import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { AiRun } from "../api/client";

export const STATUS: Record<AiRun["status"], string> = { queued: "排队中", running: "运行中", done: "完成", failed: "失败" };
export const RATING: Record<string, string> = {
  Buy: "买入", Overweight: "增持", Hold: "持有", Underweight: "减持", Sell: "卖出", REVIEW: "无法判断",
};
export const yuan = (v: number) => `¥${v.toFixed(2)}`;

/** The report sections of one finished run, each folded; `openKeys` are open from the start. */
export function AiReport({ run, only }: { run: AiRun; only?: (key: string) => boolean }) {
  const sections = Object.entries(run.reports ?? {}).filter(([key, v]) => v.text.trim() && (!only || only(key)));
  if (!sections.length) return null;
  return (
    <>
      {sections.map(([key, sec], i) => (
        <details key={key} className="report-section" open={i === sections.length - 1 || key === "personal_summary"}>
          <summary>{sec.title}</summary>
          <div className="report">
            {/* Model output is untrusted: raw HTML is dropped and links are sanitized by react-markdown. */}
            <Markdown remarkPlugins={[remarkGfm]} skipHtml>{sec.text}</Markdown>
          </div>
        </details>
      ))}
    </>
  );
}
