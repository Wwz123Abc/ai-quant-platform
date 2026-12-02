import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { type Analysis, api } from "../api/client";
import { ErrorBox, Field, PageHead, Signed, Stat } from "../components/ui";
import { big, money, num, pct, pctPlain } from "../lib/format";
import AiPanel from "./AiPanel";
import AnalyzeHome, { loadRecent, rememberRecent } from "./AnalyzeHome";

type Fit = NonNullable<Analysis["portfolio"]>;
type Tab = "overview" | "ai" | "levels" | "ma";

/** "约 6 股（按收盘价 296.96）", whole shares when your rules trade whole shares. */
function lots(p: Fit, n: number | null): string {
  if (n == null || p.price == null) return "没有收盘价，算不出股数";
  if (p.whole_shares && n < 1) return `按收盘价 ${p.price.toFixed(2)} 不到 1 股`;
  return `约 ${p.whole_shares ? n.toFixed(0) : n.toFixed(2)} 股（按收盘价 ${p.price.toFixed(2)}）`;
}

/** The weight after buying the most the rules allow, or now when nothing can be bought. */
function AfterBuy({ p }: { p: Fit }) {
  if ((p.shares ?? 0) > 0) return <Stat k="买到上限后占比" v={pctPlain(p.weight_after)} s={`${lots(p, p.shares)}，约 ${money(p.amount)}`} />;
  return <Stat k="现在占比" v={pctPlain(p.current_weight)} s="按你的规则现在不能再买" />;
}

const NEAREST = 5; // key levels shown on each side of the close until "show all"

function Levels({ lv }: { lv: NonNullable<Analysis["levels"]> }) {
  const [all, setAll] = useState(false);
  const above = lv.levels.filter((l) => l.distance >= 0).sort((a, b) => a.distance - b.distance);
  const below = lv.levels.filter((l) => l.distance < 0).sort((a, b) => b.distance - a.distance);
  const shown = all ? [...above, ...below] : [...above.slice(0, NEAREST), ...below.slice(0, NEAREST)];
  const rows = shown.sort((a, b) => b.price - a.price);
  const hidden = lv.levels.length - rows.length;
  return (
    <div className="card">
      <h2>关键价位<small className="hint">{lv.date} 收盘 {num(lv.close)}</small></h2>
      <ul className="levels">
        {rows.map((l, i) => (
          <li key={i} title={l.basis}>
            <div className="top">
              <span className="name"><small>{l.group}</small>{l.name}</span>
              <span className="val">{num(l.price)} <Signed v={l.distance} digits={1} /></span>
            </div>
          </li>
        ))}
      </ul>
      {hidden > 0 || all ? (
        <p className="hint"><button type="button" className="linklike" onClick={() => setAll(!all)}>{all ? "只看最近的" : `显示其余 ${hidden} 个`}</button></p>
      ) : null}
      <p className="hint">只是参考，不生成订单。鼠标停在某一行上能看到它的算法。</p>
    </div>
  );
}

function MaRules({ ma }: { ma: NonNullable<Analysis["ma_rules"]> }) {
  return (
    <div className="card">
      <h2>均线规则<small className="hint">{ma.date} 收盘 · {ma.on_count} / {ma.ready_count} 条满足</small></h2>
      <p className="hint">只描述走势，不是买卖建议：12 只美股、2008 年以来的检验里，没有一条在风险调整后胜过买入持有。</p>
      <ul className="levels">
        {ma.rules.map((m) => (
          <li key={m.id} title={`规则：${m.says}。最大回撤 ${(m.evidence.mdd * 100).toFixed(0)}%（买入持有 ${(m.evidence.bh_mdd * 100).toFixed(0)}%），夏普 ${m.evidence.sharpe.toFixed(2)}`}>
            <div className="top">
              <span className="name">{m.name}</span>
              <span className="val">
                {m.on == null ? "历史不够" : m.on ? "满足" : "不满足"}
                {m.since ? <small className="hint">自 {m.since}</small> : null}
              </span>
            </div>
            <div className="hint">
              历史检验 {m.evidence.verdict}：年化 {(m.evidence.cagr * 100).toFixed(0)}%，买入持有 {(m.evidence.bh_cagr * 100).toFixed(0)}%
            </div>
          </li>
        ))}
      </ul>
      <p className="hint">按汇丰 Trade25 收费、收盘出信号次日开盘成交，12 只股票的中位数；过去的表现不代表以后。</p>
    </div>
  );
}

export default function Analyze() {
  const embed = document.documentElement.dataset.embed === "1";   // shown in the ledger home page, which has the code box beside its refresh button
  const [params, setParams] = useSearchParams();
  const fromLink = (params.get("symbol") ?? "").trim().toUpperCase();
  const [symbol, setSymbol] = useState(fromLink);
  const [tab, setTab] = useState<Tab>("overview");
  const [aiLabel, setAiLabel] = useState("");
  const [recent, setRecent] = useState<string[]>(loadRecent);
  const run = useMutation({
    mutationFn: (sym: string) => api<Analysis>(`/api/analyze/${encodeURIComponent(sym)}`),
  });
  // a link such as ?symbol=NVDA (from a report page) runs the analysis straight away
  const started = useRef("");
  useEffect(() => {
    if (fromLink && started.current !== fromLink) {
      started.current = fromLink;
      setSymbol(fromLink);
      setRecent(rememberRecent(fromLink));
      run.mutate(fromLink);
    }
  }, [fromLink]); // eslint-disable-line react-hooks/exhaustive-deps
  function go(raw: string) {
    const sym = raw.trim().toUpperCase();
    if (!sym) return;
    started.current = sym;
    setSymbol(sym);
    setParams({ symbol: sym }, { replace: true });
    setRecent(rememberRecent(sym));
    setTab("overview");
    run.mutate(sym);
  }
  function submit(e: FormEvent) {
    e.preventDefault();
    go(symbol);
  }
  function home() {
    started.current = "";
    run.reset();
    setSymbol("");
    setParams({}, { replace: true });
  }
  const r = run.data;
  const tabs: [Tab, string][] = [["overview", "概览"], ["ai", "AI 研报" + (aiLabel ? `（${aiLabel}）` : "")], ["levels", "关键价位"], ["ma", "均线规则"]];
  return (
    <>
      <PageHead title="个股分析">按你的规则判断能不能买、最多买多少；其余信息（含 AI 评级）只供参考，不是买卖建议。</PageHead>
      {embed && !run.error && !r ? null : (
        <div className="card">
          {embed ? (r ? <button type="button" onClick={home}>回到持仓一览</button> : null) : (
            <form className="params" onSubmit={submit}>
              <Field label="代码"><input value={symbol} onChange={(e) => setSymbol(e.target.value)} required maxLength={10} placeholder="例如 NVDA" /></Field>
              <button className="primary" type="submit" disabled={run.isPending}>{run.isPending ? "分析中…" : "分析"}</button>
              {r ? <button type="button" onClick={home}>回到持仓一览</button> : null}
            </form>
          )}
          <ErrorBox error={run.error} />
        </div>
      )}
      {!r && !run.isPending ? <AnalyzeHome recent={recent} onPick={go} /> : null}
      {r ? (
        <>
          <div className={"verdict " + (r.allowed ? "notice" : r.portfolio ? "error" : "notice")} role="status">
            <b>{r.symbol}：{r.verdict}</b>
            <ul>
              {r.checks.map((c) => <li key={c.rule}>{c.ok ? "✓" : "✗"} {c.rule}：{c.text}</li>)}
              {!r.portfolio ? <li>到“<Link to="/rules">持仓规则</Link>”同步账本后，这里会按你的规则判断。</li> : null}
            </ul>
          </div>
          <div className="tabs" role="tablist">
            {tabs.map(([id, label]) => (
              <button key={id} type="button" role="tab" aria-selected={tab === id} className={tab === id ? "on" : ""} onClick={() => setTab(id)}>{label}</button>
            ))}
          </div>
          {tab === "overview" ? (
            <>
              <div className="grid-2">
                <div className="card">
                  <h2>趋势和风险<small className="hint">{r.technical.date} 收盘 {num(r.technical.close)}</small></h2>
                  <div className="stats">
                    <Stat k="近 1 个月" v={<Signed v={r.technical.r1m} />} />
                    <Stat k="近 1 年" v={<Signed v={r.technical.r1y} />} s={`12-1 月动量 ${pct(r.technical.mom_12_1)}`} />
                    <Stat k="年化波动率" v={pctPlain(r.technical.vol, 0)} s={`相对 QQQ 的 β ${num(r.technical.beta)}`} />
                    <Stat k="距 52 周高点" v={<Signed v={r.technical.from_high} digits={0} />} s={`一年最大回撤 ${pct(r.technical.max_dd_1y, 0)}`} />
                  </div>
                  <p className="hint">
                    {r.technical.uptrend == null ? "均线数据不足" : r.technical.uptrend ? "50 日线在 200 日线上方：中期趋势向上" : "50 日线在 200 日线下方：中期趋势向下"}
                    {r.technical.last_cross ? `（最近一次交叉在 ${r.technical.last_cross}）` : ""}
                  </p>
                </div>
                <div className="card">
                  <h2>基本面<small className="hint">SEC 财报，按公告日</small></h2>
                  {r.fundamentals ? (
                    <div className="stats">
                      <Stat k="12 个月收入" v={big(r.fundamentals.revenue_ttm)} s={`同比 ${pct(r.fundamentals.rev_growth, 0)}`} />
                      <Stat k="净利润" v={big(r.fundamentals.net_income_ttm)} s={`营业利润率 ${pctPlain(r.fundamentals.op_margin, 0)}`} />
                      <Stat k="市盈率" v={r.fundamentals.pe ? r.fundamentals.pe.toFixed(0) : "—"} s={`市净率 ${r.fundamentals.pb ? r.fundamentals.pb.toFixed(1) : "—"}`} />
                      <Stat k="盈利意外 SUE" v={num(r.fundamentals.sue, 1)} s="正数：比去年同季赚得多" />
                    </div>
                  ) : <p className="empty">{r.fundamentals_note ?? "没有基本面数据。"}</p>}
                </div>
              </div>
              <div className="grid-2">
                <div className="card">
                  <h2>和你现有持仓的关系</h2>
                  {r.portfolio ? (
                    <>
                      <div className="stats">
                        <Stat k="规则允许最多买" v={money(r.portfolio.max_buy)}
                          s={r.portfolio.max_buy > 0 ? lots(r.portfolio, r.portfolio.max_shares) : `可投资资金 ${money(r.portfolio.investable)}`} />
                        <AfterBuy p={r.portfolio} />
                        <Stat k="和持仓的相似度" v={num(r.portfolio.avg_correlation)} s="平均相关系数，越接近 1 越不分散" />
                      </div>
                      <p className="hint">
                        {Object.entries(r.portfolio.correlations).sort((a, b) => b[1] - a[1]).map(([s, c]) => `${s} ${c.toFixed(2)}`).join(" · ")}
                      </p>
                    </>
                  ) : <p className="empty">还没有同步持仓。</p>}
                </div>
                <div className="card">
                  <h2>参考信号<small className="hint">不构成建议</small></h2>
                  {r.notes.length ? <ul style={{ margin: 0, paddingLeft: 18 }}>{r.notes.map((n, i) => <li key={i}>[{n.kind}] {n.text}</li>)}</ul> : <p className="empty">没有特别的信号。</p>}
                  {r.model ? <p className="hint">机器学习排名：第 {r.model.rank} / {r.model.of}（{r.model.signal_date}），该模型未通过考试期检验。</p> : null}
                </div>
              </div>
            </>
          ) : null}
          {/* always mounted, so the tab label shows the report's state even while another tab is showing; it never starts a run by itself */}
          <div hidden={tab !== "ai"}>
            <AiPanel key={`${r.symbol}-${run.submittedAt}`} symbol={r.symbol} closeDate={r.technical.date ?? null} onLabel={setAiLabel} />
          </div>
          {tab === "levels" ? (r.levels ? <Levels lv={r.levels} /> : <p className="empty">没有关键价位数据。</p>) : null}
          {tab === "ma" ? (r.ma_rules ? <MaRules ma={r.ma_rules} /> : <p className="empty">没有均线数据。</p>) : null}
          <p className="hint">{r.disclaimer}</p>
        </>
      ) : null}
    </>
  );
}
