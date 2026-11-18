import { Navigate } from "react-router-dom";
import type { AiRun } from "../api/client";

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
