"use client";

import { ChangeEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

const API = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api/v1";
const TOOL_LABELS: Record<string, string> = {
  cohort_overview: "Eligible cohort and data quality",
  late_review_comparison: "Late vs on-time review comparison",
  delay_bands: "Delay bands (descriptive)",
  delay_review_association: "Delay and review score association",
  segment_comparison: "Compare selected segments",
};
const MAP_FIELDS = [
  ["order_id", "Order ID", true], ["actual_delivery", "Actual delivery date", true],
  ["estimated_delivery", "Estimated delivery date", true], ["review_score", "Review score (1–5)", true],
  ["purchase_timestamp", "Purchase timestamp (optional; repeat-customer handling)", false],
  ["customer_id", "Customer ID (optional; improves inference)", false],
  ["review_answered_at", "Review answer timestamp (optional)", false],
  ["review_created_at", "Review created timestamp (optional)", false],
  ["review_id", "Review ID (optional tie-breaker)", false],
] as const;
type Column = { id: string; name: string };
type Dataset = { id: string; version: number; name: string; columns: Column[]; mappings?: Record<string, string> };
type Plan = { question: string; mappings: Record<string, string>; low_review_threshold: number; enabled_tools: string[]; segments: string[]; provider: string; limitations: string[] };
type Report = Record<string, any>;
type HistoryItem = { investigation_id: string; dataset_id: string; dataset_version: number; investigation_status: string; question: string; created_at: string; run_id: string | null; run_status: string | null };

async function request(path: string, init?: RequestInit) {
  const response = await fetch(`${API}${path}`, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

export default function InvestigatePage() {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [question, setQuestion] = useState("Does late delivery associate with low customer review scores?");
  const [threshold, setThreshold] = useState(2);
  const [provider, setProvider] = useState("llamacpp");
  const [segments, setSegments] = useState<string[]>([]);
  const [profile, setProfile] = useState<Report | null>(null);
  const [edaColumns, setEdaColumns] = useState<string[]>([]);
  const [edaResult, setEdaResult] = useState<Report | null>(null);
  const [planId, setPlanId] = useState<string | null>(null);
  const [revision, setRevision] = useState(1);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<HistoryItem[]>([]);

  const refreshDatasets = useCallback(async () => {
    const rows = await request("/datasets");
    setDatasets(rows);
    if (!dataset && rows.length) setDataset(rows[0]);
  }, [dataset]);

  useEffect(() => { refreshDatasets().catch((e) => setError(e.message)); }, [refreshDatasets]);
  useEffect(() => { request("/investigations").then(setHistory).catch((e) => setError(e.message)); }, []);
  useEffect(() => {
    if (!runId || !["queued", "running"].includes(runStatus)) return;
    const poll = async () => {
      try {
        const current = await request(`/investigations/runs/${runId}`);
        setRunStatus(current.status);
        if (current.result) setReport(current.result);
        if (current.error) setError(current.error);
      } catch (e) { setError((e as Error).message); }
    };
    const timer = window.setInterval(poll, 1200);
    poll();
    return () => window.clearInterval(timer);
  }, [runId, runStatus]);

  const upload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setBusy(true); setError("");
    try {
      const form = new FormData(); form.append("file", file);
      const created = await request("/datasets/upload", { method: "POST", body: form });
      const next = { ...created, columns: created.columns } as Dataset;
      setDataset(next); setMapping({}); setProfile(null); setPlan(null); setReport(null); setPlanId(null);
      await refreshDatasets();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); event.target.value = ""; }
  };

  const refreshOlist = async () => {
    setBusy(true); setError("");
    try {
      const created = await request("/datasets/olist/refresh", { method: "POST" });
      setDataset(created); setMapping(created.mappings || {}); setProfile(null); setPlan(null); setPlanId(null); setReport(null);
      await refreshDatasets();
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const selectDataset = async (datasetId: string) => {
    const selected = datasets.find((d) => d.id === datasetId) || null;
    setDataset(selected); setProfile(null); setPlan(null); setPlanId(null); setReport(null);
    if (!selected) { setMapping({}); return; }
    try {
      const detail = await request(`/datasets/${selected.id}`);
      setDataset({ ...selected, ...detail }); setMapping(detail.mappings || {});
    } catch (e) { setError((e as Error).message); }
  };

  const runProfile = async () => {
    if (!dataset) return;
    setBusy(true); setError("");
    try { setProfile(await request(`/datasets/${dataset.id}/profile`, { method: "POST" })); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const runEda = async () => {
    if (!dataset || !edaColumns.length) return;
    setBusy(true); setError("");
    try {
      setEdaResult(await request(`/datasets/${dataset.id}/eda`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ columns: edaColumns }) }));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const createPlan = async () => {
    if (!dataset) return;
    setBusy(true); setError("");
    try {
      const created = await request("/investigations/plans", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dataset_id: dataset.id, question, mappings: mapping, low_review_threshold: threshold, segments, provider }) });
      setPlanId(created.id); setRevision(created.revision); setPlan(created.plan); setThreshold(created.plan.low_review_threshold); setReport(null); setRunId(null); setRunStatus("");
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const updatePlan = (fn: (current: Plan) => Plan) => setPlan((current) => current ? fn(current) : current);
  const saveAndRun = async () => {
    if (!planId || !plan) return;
    setBusy(true); setError("");
    try {
      const updated = await request(`/investigations/plans/${planId}`, { method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision, low_review_threshold: plan.low_review_threshold, enabled_tools: plan.enabled_tools, segments: plan.segments }) });
      setPlan(updated.plan); setRevision(updated.revision);
      const started = await request(`/investigations/plans/${planId}/runs`, { method: "POST" });
      setRunId(started.run_id); setRunStatus(started.status);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const openHistory = async (item: HistoryItem) => {
    if (!item.run_id) return;
    try {
      const current = await request(`/investigations/runs/${item.run_id}`);
      setReport(current.result); setRunId(item.run_id); setRunStatus(current.status);
      setPlanId(item.investigation_id);
      if (current.error) setError(current.error);
    } catch (e) { setError((e as Error).message); }
  };

  const reportLines = useMemo(() => {
    if (!report?.comparison) return [];
    const c = report.comparison;
    const late = report.groups?.find((g: any) => g.group === "late") || c.descriptive_groups?.late;
    const ontime = report.groups?.find((g: any) => g.group === "on_time_or_early") || c.descriptive_groups?.on_time_or_early;
    if (!late || !ontime) return ["The data did not contain both late and on-time/early orders, so a rate comparison could not be made."];
    const inferentialDiff = c.inferential_risk_difference_percentage_points;
    const direction = c.risk_difference_percentage_points > 0 ? "higher" : c.risk_difference_percentage_points < 0 ? "lower" : "the same";
    const lines = [`Low reviews (score ≤ ${report.low_review_threshold}) occurred in ${(late.low_review_rate * 100).toFixed(1)}% of late orders (${late.low_reviews}/${late.n}) and ${(ontime.low_review_rate * 100).toFixed(1)}% of on-time/early orders (${ontime.low_reviews}/${ontime.n}).`,
      `The observed difference was ${Math.abs(c.risk_difference_percentage_points).toFixed(1)} percentage points ${direction} for late orders.`];
    if (c.status === "ok") {
      const ci = c.confidence_interval_95.map((v: number) => (v * 100).toFixed(1)).join(" to ");
      lines.push(`Using one earliest order per customer, the observed difference was ${Number(inferentialDiff).toFixed(1)} percentage points. Its 95% Newcombe confidence interval is ${ci}; Fisher's exact two-sided p-value: ${Number(c.p_value).toPrecision(3)}.`);
    } else lines.push("The inferential comparison is withheld because at least one comparison group has fewer than 30 independent observations.");
    lines.push(c.independence_note, "This is an observational association; delivery delay alone does not establish the cause of a review score.");
    return lines;
  }, [report]);

  const selectedDataset = dataset ?? datasets[0] ?? null;
  const inputClass = "w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none focus:border-blue-500";
  const panelClass = "rounded-xl border border-slate-800 bg-slate-900/60 p-5";

  return <main className="min-h-screen bg-[#070b14] px-4 py-8 text-slate-100 sm:px-8">
    <div className="mx-auto max-w-6xl">
      <header className="mb-8 flex flex-wrap items-center justify-between gap-4">
        <div><p className="text-xs font-semibold uppercase tracking-[.2em] text-blue-400">AI Analytics Investigator</p><h1 className="mt-2 text-3xl font-bold">Explore a dataset with a reviewable analysis</h1><p className="mt-2 max-w-3xl text-sm text-slate-400">Profile data, map business concepts, inspect the analysis plan, then run deterministic statistical tools.</p></div>
        <Link href="/" className="rounded-lg border border-slate-700 px-4 py-2 text-sm text-slate-300 hover:bg-slate-800">Back to chat</Link>
      </header>
      {error && <div role="alert" className="mb-5 rounded-lg border border-rose-700/60 bg-rose-950/40 px-4 py-3 text-sm text-rose-200">{error}<button onClick={() => setError("")} className="ml-3 underline">Dismiss</button></div>}

      <section className={`${panelClass} mb-5`}>
        <h2 className="text-lg font-semibold">1. Choose or upload data</h2>
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <label className="text-sm text-slate-300">Existing local dataset<select className={`${inputClass} mt-2`} value={selectedDataset?.id || ""} onChange={(e) => { void selectDataset(e.target.value); }}><option value="">Select a dataset</option>{datasets.map((d) => <option key={d.id} value={d.id}>{d.name} · v{d.version}</option>)}</select></label>
          <label className="text-sm text-slate-300">Upload CSV (UTF-8, up to 100 MiB)<input className={`${inputClass} mt-2 file:mr-3 file:rounded-md file:border-0 file:bg-blue-600 file:px-3 file:py-1 file:text-white`} type="file" accept=".csv,text/csv" onChange={upload} disabled={busy} /></label>
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3"><button onClick={refreshOlist} disabled={busy} className="rounded-lg border border-emerald-700/60 bg-emerald-950/30 px-3 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-900/40 disabled:opacity-50">Refresh Olist from local database</button><span className="text-xs text-slate-500">Creates an immutable order-level snapshot; review and item tables are aggregated before joining.</span></div>
        {selectedDataset && <p className="mt-3 text-xs text-slate-500">Selected: {selectedDataset.name} · version {selectedDataset.version} · {selectedDataset.columns.length} columns</p>}
      </section>

      {selectedDataset && <>
        <section className={`${panelClass} mb-5`}>
          <div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="text-lg font-semibold">2. Profile and map fields</h2><p className="mt-1 text-sm text-slate-400">Required mappings define one order, its delivery dates, and its review score. Optional customer and review fields improve statistical handling.</p></div><button onClick={runProfile} disabled={busy} className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold hover:bg-blue-500 disabled:opacity-50">{busy ? "Working…" : "Run profile"}</button></div>
          <div className="mt-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">{MAP_FIELDS.map(([key, label, required]) => <label key={key} className="text-xs text-slate-400">{label}{required && <span className="text-rose-400"> *</span>}<select className={`${inputClass} mt-1`} value={mapping[key] || ""} onChange={(e) => setMapping((current) => ({ ...current, [key]: e.target.value }))}><option value="">{required ? "Choose a column" : "Not mapped"}</option>{selectedDataset.columns.map((column) => <option key={column.id} value={column.id}>{column.name}</option>)}</select></label>)}</div>
          {profile && <div className="mt-5 overflow-x-auto"><p className="mb-2 text-sm font-semibold">Column profile · {profile.rows.toLocaleString()} rows</p><table className="w-full min-w-[700px] text-left text-xs"><thead className="text-slate-400"><tr><th className="py-2">Column</th><th>Missing</th><th>Approx. distinct</th><th>Numeric values</th><th>Numeric range · median</th><th>Date coverage</th></tr></thead><tbody>{profile.columns.map((column: any) => <tr className="border-t border-slate-800" key={column.column_id}><td className="py-2 text-slate-200">{column.name}</td><td>{column.missing_count} ({column.missing_percent}%)</td><td>{column.approx_distinct.toLocaleString()}</td><td>{column.numeric_parse_count.toLocaleString()}</td><td>{column.numeric_min == null ? "—" : `${column.numeric_min} / ${column.numeric_median} / ${column.numeric_max}`}</td><td>{column.date_min == null ? "—" : `${String(column.date_min)} – ${String(column.date_max)}`}</td></tr>)}</tbody></table></div>}
          <div className="mt-5 rounded-lg border border-slate-800 p-4"><h3 className="font-semibold">Generic exploratory analysis</h3><p className="mt-1 text-xs text-slate-500">Choose up to eight columns for value frequencies, numeric summaries, and numeric correlations. Identifier columns are excluded from correlations.</p><div className="mt-3 flex flex-wrap gap-3"><select multiple className={`${inputClass} min-h-28 flex-1`} value={edaColumns} onChange={(e) => setEdaColumns(Array.from(e.target.selectedOptions, (option) => option.value).slice(0, 8))}>{selectedDataset.columns.map((column) => <option key={column.id} value={column.id}>{column.name}</option>)}</select><button onClick={runEda} disabled={busy || !edaColumns.length} className="self-start rounded-lg border border-slate-700 px-4 py-2 text-sm hover:bg-slate-800 disabled:opacity-50">Run EDA</button></div>{edaResult && <pre className="mt-3 max-h-80 overflow-auto rounded-lg bg-slate-950 p-3 text-xs text-slate-300">{JSON.stringify(edaResult, null, 2)}</pre>}</div>
        </section>

        <section className={`${panelClass} mb-5`}>
          <h2 className="text-lg font-semibold">3. Draft the investigation</h2>
          <div className="mt-4 grid gap-4 md:grid-cols-[1fr_220px_220px]"><label className="text-sm text-slate-300">Question<textarea className={`${inputClass} mt-2 min-h-20`} value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={800} /></label><label className="text-sm text-slate-300">Default low-review threshold<select className={`${inputClass} mt-2`} value={threshold} onChange={(e) => setThreshold(Number(e.target.value))}>{[1,2,3,4].map((n) => <option value={n} key={n}>Score ≤ {n}</option>)}</select><span className="mt-1 block text-xs text-slate-500">The planner may recommend another threshold; you can edit it in the draft.</span></label><label className="text-sm text-slate-300">Planner provider<select className={`${inputClass} mt-2`} value={provider} onChange={(e) => setProvider(e.target.value)}><option value="llamacpp">Local llama.cpp</option><option value="gemini">Gemini (explicit)</option></select><span className="mt-1 block text-xs text-slate-500">The model proposes tools; the result narrative is generated from validated statistics.</span></label></div>
          <label className="mt-4 block text-sm text-slate-300">Segment dimensions (up to 2)<select multiple className={`${inputClass} mt-2 h-28`} value={segments} onChange={(e) => setSegments(Array.from(e.target.selectedOptions, (option) => option.value).slice(0, 2))}>{selectedDataset.columns.map((column) => <option value={column.id} key={column.id}>{column.name}</option>)}</select><span className="mt-1 block text-xs text-slate-500">Hold Ctrl or Command to select multiple. Groups are chosen by size before outcomes are compared.</span></label>
          <button onClick={createPlan} disabled={busy || !question.trim()} className="mt-4 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold hover:bg-blue-500 disabled:opacity-50">Create reviewable plan</button>
        </section>
      </>}

      {plan && planId && <section className={`${panelClass} mb-5`}>
        <h2 className="text-lg font-semibold">4. Review the plan before running</h2><p className="mt-1 text-sm text-slate-400">No analysis runs until you press Run investigation below. Choose the tools that should execute.</p>
        <label className="mt-4 block max-w-xs text-sm text-slate-300">Low-review definition (score ≤ {plan.low_review_threshold})<select className={`${inputClass} mt-2`} value={plan.low_review_threshold} onChange={(e) => updatePlan((current) => ({ ...current, low_review_threshold: Number(e.target.value) }))}>{[1,2,3,4].map((n) => <option value={n} key={n}>Score ≤ {n}</option>)}</select></label>
        <div className="mt-4 grid gap-2 sm:grid-cols-2">{Object.entries(TOOL_LABELS).map(([key, label]) => <label key={key} className="flex items-center gap-3 rounded-lg border border-slate-800 p-3 text-sm"><input type="checkbox" checked={plan.enabled_tools.includes(key)} disabled={key === "segment_comparison" && !plan.segments.length} onChange={(e) => updatePlan((current) => ({ ...current, enabled_tools: e.target.checked ? [...current.enabled_tools, key] : current.enabled_tools.filter((tool) => tool !== key) }))} />{label}</label>)}</div>
        <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-slate-400">{plan.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
        <button onClick={saveAndRun} disabled={busy || !plan.enabled_tools.length || !!runId} className="mt-5 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold hover:bg-emerald-500 disabled:opacity-50">{runStatus ? `Run status: ${runStatus}` : "Run investigation"}</button>
      </section>}

      {report && <section className={`${panelClass} mb-8`}>
        <h2 className="text-xl font-semibold">Investigation report</h2>
        <div className="mt-4 rounded-lg border border-blue-900/60 bg-blue-950/20 p-4"><h3 className="font-semibold text-blue-100">Analytical answer</h3>{report.report_markdown ? <div className="mt-3 space-y-3 text-sm leading-6 text-slate-200"><ReactMarkdown remarkPlugins={[remarkGfm]} components={{ h1: ({ children }) => <h2 className="text-lg font-semibold text-white">{children}</h2>, h2: ({ children }) => <h3 className="text-base font-semibold text-white">{children}</h3>, h3: ({ children }) => <h4 className="font-semibold text-white">{children}</h4>, p: ({ children }) => <p>{children}</p>, ul: ({ children }) => <ul className="list-disc space-y-1 pl-5">{children}</ul>, ol: ({ children }) => <ol className="list-decimal space-y-1 pl-5">{children}</ol>, li: ({ children }) => <li>{children}</li>, strong: ({ children }) => <strong className="font-semibold text-white">{children}</strong>, blockquote: ({ children }) => <blockquote className="border-l-2 border-blue-500 pl-3 text-slate-300">{children}</blockquote> }}>{report.report_markdown}</ReactMarkdown></div> : <ul className="mt-3 list-disc space-y-2 pl-5 text-sm leading-6 text-slate-200">{(reportLines.length ? reportLines : ["Selected deterministic analyses completed. Review the evidence and calculation details below; this plan did not include a rate comparison with both delivery groups."]).map((line, i) => <li key={i}>{line}</li>)}</ul>}</div>
        {report.groups && <div className="mt-4 overflow-x-auto"><h3 className="mb-2 font-semibold">Eligible order cohort</h3><table className="w-full text-left text-sm"><thead className="text-slate-400"><tr><th className="py-2">Delivery group</th><th>Orders</th><th>Low reviews</th><th>Rate</th></tr></thead><tbody>{report.groups.map((g: any) => <tr key={g.group} className="border-t border-slate-800"><td className="py-2">{g.group.replaceAll("_", " ")}</td><td>{g.n.toLocaleString()}</td><td>{g.low_reviews.toLocaleString()}</td><td>{(g.low_review_rate * 100).toFixed(1)}%</td></tr>)}</tbody></table><p className="mt-2 text-xs text-slate-500">Eligibility excludes missing order ID, invalid delivery dates, and review scores outside 1–5. Delay is calendar days: actual minus estimated.</p></div>}
        {report.delay_bands && <div className="mt-5"><h3 className="font-semibold">Review rate by delay band</h3><div className="mt-2 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">{report.delay_bands.map((band: any) => <div className="rounded-lg border border-slate-800 p-3" key={band.band}><p className="text-xs text-slate-400">{band.band.replaceAll("_", " ")}</p><p className="mt-1 text-xl font-semibold">{(band.low_review_rate * 100).toFixed(1)}%</p><p className="text-xs text-slate-500">{band.low_reviews}/{band.n} orders</p></div>)}</div></div>}
        {report.delay_review_association && <p className="mt-4 text-sm">Spearman delay/review association: {report.delay_review_association.status === "exploratory" ? `ρ = ${report.delay_review_association.coefficient.toFixed(3)}, p = ${Number(report.delay_review_association.p_value).toPrecision(3)} (n=${report.delay_review_association.n})` : `Not estimated (${report.delay_review_association.status}, n=${report.delay_review_association.n}).`}</p>}
        {report.segment_comparison?.dimensions?.map((dimension: any) => <div key={dimension.column_id} className="mt-5"><h3 className="font-semibold">Segment breakdown · {selectedDataset?.columns.find((c) => c.id === dimension.column_id)?.name}</h3><p className="mt-1 text-xs text-slate-500">{dimension.inferential_independence}; tests compare each selected group with the remaining population and apply Benjamini–Hochberg correction within this dimension.</p><div className="mt-2 flex flex-wrap gap-2">{dimension.values.map((v: any) => <div key={v.value} className="rounded-lg border border-slate-800 px-3 py-2 text-sm">{v.value}: {(v.low_review_rate * 100).toFixed(1)}% <span className="text-slate-500">({v.n})</span>{v.q_value_bh != null && <span className="block text-xs text-slate-500">FDR q={Number(v.q_value_bh).toPrecision(3)}</span>}</div>)}</div></div>)}
        {report.warning && <p className="mt-4 rounded-lg bg-amber-950/30 p-3 text-sm text-amber-200">{report.warning}</p>}
        <details className="mt-5"><summary className="cursor-pointer text-sm text-slate-400">Evidence and calculation details</summary>{report.evidence?.length > 0 && <div className="mt-3 space-y-2">{report.evidence.map((entry: any) => <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs" key={entry.id}><span className="mr-2 font-bold text-blue-300">[{entry.id}]</span><span className="font-semibold">{entry.measure.replaceAll("_", " ")}</span><pre className="mt-2 whitespace-pre-wrap text-slate-400">{JSON.stringify(entry.result, null, 2)}</pre></div>)}</div>}<pre className="mt-3 max-h-96 overflow-auto rounded-lg bg-slate-950 p-4 text-xs text-slate-300">{JSON.stringify(report, null, 2)}</pre></details>
      </section>}

      <section className={`${panelClass} mb-8`}>
        <div className="flex items-center justify-between"><h2 className="text-lg font-semibold">Investigation history</h2><button onClick={() => request("/investigations").then(setHistory).catch((e) => setError(e.message))} className="text-xs text-blue-300 hover:underline">Refresh</button></div>
        {history.length ? <div className="mt-3 divide-y divide-slate-800">{history.map((item) => <div key={item.investigation_id} className="flex flex-wrap items-center justify-between gap-3 py-3"><div><p className="text-sm text-slate-200">{item.question}</p><p className="mt-1 text-xs text-slate-500">{new Date(item.created_at).toLocaleString()} · {item.run_status || item.investigation_status}</p></div>{item.run_id && <button onClick={() => openHistory(item)} className="rounded-md border border-slate-700 px-3 py-1.5 text-xs hover:bg-slate-800">Open report</button>}</div>)}</div> : <p className="mt-3 text-sm text-slate-500">No saved investigations yet.</p>}
      </section>
    </div>
  </main>;
}
