"use client";

import Link from "next/link";
import {
  FormEvent,
  KeyboardEvent,
  useCallback,
  useEffect,
  useState,
} from "react";

type Instrument = {
  symbol: string;
  exchange: "NSE" | "BSE";
  name: string;
};

type GraphNode = Instrument & {
  id: string;
  x: number;
  y: number;
};

type Relationship = {
  id: string;
  source: Instrument;
  target: Instrument;
  relation_type: string;
  polarity: "SUPPORTS" | "CONTRADICTS";
  source_ref: string;
  evidence_quote: string | null;
  evidence_page: number | null;
  source_published_at: string | null;
  effective_from: string | null;
  effective_to: string | null;
  analyst_strength: number;
};

type ReportCandidate = {
  id: string;
  entity_name: string;
  relation_type: "SUPPLIER" | "CUSTOMER";
  quote: string;
  page_number: number;
  status: "UNVERIFIED" | "APPROVED" | "REJECTED";
};

type AnnualReport = {
  id: string;
  filename: string;
  fiscal_year: string;
  issuer: Instrument;
  candidates: ReportCandidate[];
};

type Investigation = {
  id: string;
  name: string;
  relationship_count: number;
};

type InvestigationDetail = Investigation & {
  relationships: Relationship[];
};

type AnalysisPath = {
  target: Instrument;
  heuristic_score: number;
  steps: Array<{
    relationship_id: string;
    source: Instrument;
    target: Instrument;
    relation_type: string;
    source_ref: string;
    evidence_quote: string | null;
    evidence_page: number | null;
    source_published_at: string;
    effective_from: string;
    effective_to: string | null;
    analyst_strength: number;
  }>;
};

type Analysis = {
  as_of: string;
  score_description: string;
  paths: AnalysisPath[];
  conflicts: Array<{
    source: Instrument;
    target: Instrument;
    relation_type: string;
    supporting_sources: string[];
    contradicting_sources: string[];
  }>;
  excluded_evidence: Array<{
    relationship_id: string;
    reason: string;
  }>;
};

type ApiFailure = {
  detail?: string | Array<{ msg?: string }>;
};

class RequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

const apiBase =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";
const positions = [
  { x: 180, y: 120 },
  { x: 420, y: 80 },
  { x: 660, y: 120 },
  { x: 300, y: 270 },
  { x: 540, y: 270 },
  { x: 180, y: 410 },
  { x: 420, y: 440 },
  { x: 660, y: 410 },
];

function instrumentId(instrument: Instrument) {
  return `${instrument.exchange}:${instrument.symbol}`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const isFormData = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const response = await fetch(`${apiBase}${path}`, {
    credentials: "include",
    ...init,
    headers: {
      ...(init?.body && !isFormData ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const body = (await response.json()) as ApiFailure;
      if (Array.isArray(body.detail)) {
        message = body.detail.map((item) => item.msg).filter(Boolean).join(" ");
      } else {
        message = body.detail ?? message;
      }
    } catch {
      message = `Request failed (${response.status}).`;
    }
    throw new RequestError(message, response.status);
  }
  return (await response.json()) as T;
}

function nodesFromRelationships(
  relationships: Relationship[],
  existing: GraphNode[] = [],
): GraphNode[] {
  const instruments = new Map<string, Instrument>();
  for (const node of existing) instruments.set(instrumentId(node), node);
  for (const relationship of relationships) {
    instruments.set(instrumentId(relationship.source), relationship.source);
    instruments.set(instrumentId(relationship.target), relationship.target);
  }
  return [...instruments.values()].slice(0, positions.length).map((instrument, index) => ({
    ...instrument,
    id: instrumentId(instrument),
    ...positions[index],
  }));
}

export function DiscoveryWorkspace() {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<Instrument[]>([]);
  const [nodes, setNodes] = useState<GraphNode[]>([]);
  const [relationships, setRelationships] = useState<Relationship[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [investigations, setInvestigations] = useState<Investigation[]>([]);
  const [selectedInvestigationId, setSelectedInvestigationId] = useState("");
  const [investigationName, setInvestigationName] = useState("");
  const [relationType, setRelationType] = useState("");
  const [polarity, setPolarity] = useState<"SUPPORTS" | "CONTRADICTS">("SUPPORTS");
  const [sourceRef, setSourceRef] = useState("");
  const [sourcePublishedAt, setSourcePublishedAt] = useState("");
  const [effectiveFrom, setEffectiveFrom] = useState("");
  const [effectiveTo, setEffectiveTo] = useState("");
  const [analystStrength, setAnalystStrength] = useState("0.5");
  const [analysisSourceId, setAnalysisSourceId] = useState("");
  const [analysisDate, setAnalysisDate] = useState(() =>
    new Date().toISOString().slice(0, 10),
  );
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadingInvestigations, setLoadingInvestigations] = useState(true);
  const [authRequired, setAuthRequired] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reportFile, setReportFile] = useState<File | null>(null);
  const [reportFiscalYear, setReportFiscalYear] = useState("");
  const [reportIssuerId, setReportIssuerId] = useState("");
  const [reportTargetId, setReportTargetId] = useState("");
  const [annualReport, setAnnualReport] = useState<AnnualReport | null>(null);
  const [annualReports, setAnnualReports] = useState<AnnualReport[]>([]);

  const reportFailure = useCallback((cause: unknown, fallback: string) => {
    if (cause instanceof RequestError && cause.status === 401) {
      setAuthRequired(true);
    }
    setError(cause instanceof Error ? cause.message : fallback);
  }, []);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoadingInvestigations(true);
      try {
        const items = await request<Investigation[]>("/discovery/investigations");
        if (!active) return;
        setInvestigations(items);
        setSelectedInvestigationId(items[0]?.id ?? "");
        setAuthRequired(false);
      } catch (cause) {
        if (!active) return;
        reportFailure(cause, "Unable to load saved investigations.");
      } finally {
        if (active) setLoadingInvestigations(false);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [reportFailure]);

  useEffect(() => {
    if (!selectedInvestigationId) {
      setRelationships([]);
      setNodes([]);
      setSelectedIds([]);
      setAnalysis(null);
      setAnalysisSourceId("");
      return;
    }
    setRelationships([]);
    setNodes([]);
    setSelectedIds([]);
    setAnalysis(null);
    setAnnualReport(null);
    let active = true;
    request<InvestigationDetail>(
      `/discovery/investigations/${selectedInvestigationId}`,
    )
      .then((detail) => {
        if (!active) return;
        setRelationships(detail.relationships);
        setNodes(nodesFromRelationships(detail.relationships));
        setSelectedIds([]);
        setAnalysis(null);
        setAnalysisSourceId(
          detail.relationships[0]
            ? instrumentId(detail.relationships[0].source)
            : "",
        );
      })
      .catch((cause: unknown) => {
        if (active) reportFailure(cause, "Unable to load this investigation.");
      });
    return () => {
      active = false;
    };
  }, [reportFailure, selectedInvestigationId]);

  useEffect(() => {
    setAnnualReport(null);
    setAnnualReports([]);
    if (!selectedInvestigationId) return;
    let active = true;
    request<AnnualReport[]>(`/discovery/investigations/${selectedInvestigationId}/annual-reports`)
      .then((reports) => {
        if (!active) return;
        setAnnualReports(reports);
        setAnnualReport(reports[0] ?? null);
        if (reports[0]) setReportIssuerId(instrumentId(reports[0].issuer));
      })
      .catch((cause: unknown) => {
        if (active) reportFailure(cause, "Unable to load annual reports.");
      });
    return () => {
      active = false;
    };
  }, [reportFailure, selectedInvestigationId]);

  useEffect(() => {
    if (!annualReports.length) return;
    setNodes((current) => {
      let next = current;
      for (const report of annualReports) {
        const issuer = report.issuer;
        const id = instrumentId(issuer);
        if (next.some((node) => node.id === id) || next.length >= positions.length) continue;
        next = nodesFromRelationships([], [...next, { ...issuer, id, ...positions[next.length] }]);
      }
      return next;
    });
  }, [annualReports, nodes.length]);

  async function searchCompanies(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setResults([]);
    if (query.trim().length < 2) {
      setError("Enter at least two characters to search supported instruments.");
      return;
    }

    setLoading(true);
    try {
      const params = new URLSearchParams({ query: query.trim(), limit: "8" });
      const payload = await request<Instrument[]>(
        `/market-data/instruments/search?${params}`,
      );
      setResults(payload);
      if (!payload.length) {
        setNotice("No matching instruments were returned by the configured provider.");
      }
    } catch (cause) {
      reportFailure(cause, "Instrument search is unavailable.");
    } finally {
      setLoading(false);
    }
  }

  function addNode(instrument: Instrument) {
    if (!selectedInvestigationId) {
      setNotice("Create or select an investigation before adding map instruments.");
      return;
    }
    if (nodes.some((node) => node.id === instrumentId(instrument))) {
      setNotice(`${instrument.symbol} is already on this map.`);
      return;
    }
    if (nodes.length >= positions.length) {
      setNotice("This map supports up to eight instruments.");
      return;
    }
    const next = nodesFromRelationships([], [...nodes, {
      ...instrument,
      id: instrumentId(instrument),
      ...positions[nodes.length],
    }]);
    setNodes(next);
    setReportIssuerId((current) => current || instrumentId(instrument));
    setReportTargetId((current) => current || instrumentId(instrument));
    setAnalysisSourceId((current) => current || instrumentId(instrument));
    setNotice(`${instrument.symbol} added. Select two entities to record evidence.`);
  }

  function toggleNode(id: string) {
    setSelectedIds((current) => {
      if (current.includes(id)) return current.filter((value) => value !== id);
      return current.length === 2 ? [current[1], id] : [...current, id];
    });
  }

  function handleNodeKeyDown(event: KeyboardEvent<SVGGElement>, id: string) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      toggleNode(id);
    }
  }

  async function createInvestigation(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setSaving(true);
    try {
      const created = await request<Investigation>("/discovery/investigations", {
        method: "POST",
        body: JSON.stringify({ name: investigationName }),
      });
      setInvestigations((current) => [...current, created]);
      setSelectedInvestigationId(created.id);
      setInvestigationName("");
      setAuthRequired(false);
      setNotice(`Investigation “${created.name}” created.`);
    } catch (cause) {
      reportFailure(cause, "Unable to create the investigation.");
    } finally {
      setSaving(false);
    }
  }

  async function connectEntities(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    if (!selectedInvestigationId) {
      setError("Create or select an investigation before recording evidence.");
      return;
    }
    if (selectedIds.length !== 2) {
      setError("Select exactly two entities on the map.");
      return;
    }
    if (!relationType.trim() || !sourceRef.trim()) {
      setError("Add a relationship type and its source reference.");
      return;
    }
    const source = nodes.find((node) => node.id === selectedIds[0]);
    const target = nodes.find((node) => node.id === selectedIds[1]);
    if (!source || !target) {
      setError("The selected instruments are no longer available on this map.");
      return;
    }

    setSaving(true);
    try {
      const relationship = await request<Relationship>(
        `/discovery/investigations/${selectedInvestigationId}/relationships`,
        {
          method: "POST",
          body: JSON.stringify({
            source: { symbol: source.symbol, exchange: source.exchange, name: source.name },
            target: { symbol: target.symbol, exchange: target.exchange, name: target.name },
            relation_type: relationType,
            polarity,
            source_ref: sourceRef,
            source_published_at: sourcePublishedAt || null,
            effective_from: effectiveFrom || null,
            effective_to: effectiveTo || null,
            analyst_strength: Number(analystStrength),
          }),
        },
      );
      setRelationships((current) => [...current, relationship]);
      setNodes((current) => nodesFromRelationships([relationship], current));
      setInvestigations((current) =>
        current.map((item) =>
          item.id === selectedInvestigationId
            ? { ...item, relationship_count: item.relationship_count + 1 }
            : item,
        ),
      );
      setAnalysis(null);
      setRelationType("");
      setSourceRef("");
      setSourcePublishedAt("");
      setEffectiveFrom("");
      setEffectiveTo("");
      setSelectedIds([]);
      setNotice("Evidence saved. Dates and source references have not been independently verified.");
    } catch (cause) {
      reportFailure(cause, "Unable to save this evidence.");
    } finally {
      setSaving(false);
    }
  }

  async function runAnalysis(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    const source = nodes.find((node) => node.id === analysisSourceId);
    if (!selectedInvestigationId || !source) {
      setError("Select an investigation and a source entity to trace.");
      return;
    }
    setSaving(true);
    try {
      const result = await request<Analysis>(
        `/discovery/investigations/${selectedInvestigationId}/analyze`,
        {
          method: "POST",
          body: JSON.stringify({
            source: {
              symbol: source.symbol,
              exchange: source.exchange,
              name: source.name,
            },
            as_of: analysisDate || null,
          }),
        },
      );
      setAnalysis(result);
      setNotice(`Evidence trace calculated as of ${result.as_of}.`);
    } catch (cause) {
      reportFailure(cause, "Unable to analyze this investigation.");
    } finally {
      setSaving(false);
    }
  }

  async function uploadAnnualReport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    const issuer = nodes.find((node) => node.id === reportIssuerId);
    if (!selectedInvestigationId || !issuer || !reportFile || !reportFiscalYear.trim()) {
      setError("Select an investigation and issuer, choose a PDF, and enter its fiscal year.");
      return;
    }
    const form = new FormData();
    form.set("file", reportFile);
    form.set("issuer_symbol", issuer.symbol);
    form.set("issuer_exchange", issuer.exchange);
    form.set("issuer_name", issuer.name);
    form.set("fiscal_year", reportFiscalYear.trim());
    setSaving(true);
    try {
      const report = await request<AnnualReport>(
        `/discovery/investigations/${selectedInvestigationId}/annual-reports`,
        { method: "POST", body: form },
      );
      setAnnualReport(report);
      setAnnualReports((current) => [report, ...current.filter((item) => item.id !== report.id)]);
      setNotice(`Processed ${report.filename}. Review each unverified relationship before it enters the graph.`);
    } catch (cause) {
      reportFailure(cause, "Unable to process this annual report.");
    } finally {
      setSaving(false);
    }
  }

  async function reviewAnnualReportCandidate(candidate: ReportCandidate, action: "APPROVE" | "REJECT") {
    if (!annualReport) return;
    const target = nodes.find((node) => node.id === reportTargetId);
    if (action === "APPROVE" && (!target || target.id === reportIssuerId)) {
      setError("Select the matching listed company as the relationship target.");
      return;
    }
    setError("");
    setSaving(true);
    try {
      await request(`/discovery/annual-reports/candidates/${candidate.id}/review`, {
        method: "POST",
        body: JSON.stringify({
          action,
          target: action === "APPROVE" && target
            ? { symbol: target.symbol, exchange: target.exchange, name: target.name }
            : undefined,
          analyst_strength: Number(analystStrength),
          source_published_at: sourcePublishedAt || null,
          effective_from: effectiveFrom || null,
          effective_to: effectiveTo || null,
        }),
      });
      const updated = await request<AnnualReport>(`/discovery/annual-reports/${annualReport.id}`);
      setAnnualReport(updated);
      setAnnualReports((current) => current.map((item) => item.id === updated.id ? updated : item));
      if (action === "APPROVE") {
        const detail = await request<InvestigationDetail>(`/discovery/investigations/${selectedInvestigationId}`);
        setRelationships(detail.relationships);
        setNodes(nodesFromRelationships(detail.relationships, nodes));
        setInvestigations((current) => current.map((item) =>
          item.id === selectedInvestigationId
            ? { ...item, relationship_count: detail.relationship_count }
            : item,
        ));
        setNotice("Approved relationship added to the Discovery graph with its source quote and page.");
      } else {
        setNotice("Candidate rejected; it was not added to the Discovery graph.");
      }
    } catch (cause) {
      reportFailure(cause, "Unable to review this candidate.");
    } finally {
      setSaving(false);
    }
  }

  const nodeById = new Map(nodes.map((node) => [node.id, node]));

  return (
    <div className="discovery-workspace">
      <section className="discovery-canvas-card section-card">
        <div className="section-heading">
          <div>
            <p className="eyebrow">RELATIONSHIP INVESTIGATION</p>
            <h2>Evidence-linked entity map</h2>
            <p className="muted">
              Trace analyst-entered claims by source date and effective period. The map does not verify claims or discover relationships automatically.
            </p>
          </div>
          <span className="demo-tag">EVIDENCE WORKSPACE</span>
        </div>
        <div className="discovery-legend">
          <span><i className="graph-entity-dot" />Instrument</span>
          <span><i className="graph-hypothesis-line" />Supports</span>
          <span><i className="graph-contradiction-line" />Contradicts</span>
        </div>
        <div className="relationship-graph-scroll">
          <svg
            aria-label="Interactive company relationship map"
            className="relationship-graph"
            role="group"
            viewBox="0 0 840 520"
          >
            <defs>
              <pattern height="28" id="graph-grid" patternUnits="userSpaceOnUse" width="28">
                <circle cx="1" cy="1" fill="currentColor" r="1" />
              </pattern>
              <marker
                id="graph-arrow"
                markerHeight="7"
                markerWidth="7"
                orient="auto"
                refX="6"
                refY="3.5"
              >
                <path className="graph-arrow-positive" d="M0,0 L7,3.5 L0,7 z" />
              </marker>
              <marker
                id="graph-arrow-contradiction"
                markerHeight="7"
                markerWidth="7"
                orient="auto"
                refX="6"
                refY="3.5"
              >
                <path className="graph-arrow-contradiction" d="M0,0 L7,3.5 L0,7 z" />
              </marker>
            </defs>
            <rect className="graph-grid-bg" height="520" width="840" />
            {relationships.map((relationship) => {
              const from = nodeById.get(instrumentId(relationship.source));
              const to = nodeById.get(instrumentId(relationship.target));
              if (!from || !to) return null;
              return (
                <g key={relationship.id}>
                  <line
                    className={`graph-link${relationship.polarity === "CONTRADICTS" ? " contradiction" : ""}`}
                    markerEnd={
                      relationship.polarity === "CONTRADICTS"
                        ? "url(#graph-arrow-contradiction)"
                        : "url(#graph-arrow)"
                    }
                    x1={from.x}
                    x2={to.x}
                    y1={from.y}
                    y2={to.y}
                  />
                  <text
                    className="graph-link-label"
                    textAnchor="middle"
                    x={(from.x + to.x) / 2}
                    y={(from.y + to.y) / 2 - 9}
                  >
                    {relationship.relation_type}
                  </text>
                </g>
              );
            })}
            {nodes.map((node) => (
              <g
                aria-label={`${node.name || node.symbol}, ${node.exchange}. ${selectedIds.includes(node.id) ? "Selected" : "Select entity"}`}
                className={`graph-node${selectedIds.includes(node.id) ? " selected" : ""}`}
                key={node.id}
                onClick={() => toggleNode(node.id)}
                onKeyDown={(event) => handleNodeKeyDown(event, node.id)}
                role="button"
                tabIndex={0}
                transform={`translate(${node.x}, ${node.y})`}
              >
                <rect height="58" rx="5" width="164" x="-82" y="-29" />
                <text className="graph-node-symbol" textAnchor="middle" y="-3">
                  {node.exchange}:{node.symbol}
                </text>
                <text className="graph-node-name" textAnchor="middle" y="15">
                  {(node.name || node.symbol).slice(0, 23)}
                </text>
              </g>
            ))}
            {!nodes.length && (
              <g className="graph-empty-label">
                <text textAnchor="middle" x="420" y="244">Search provider instruments to start a map</text>
                <text textAnchor="middle" x="420" y="269">Claims must be sourced and remain analyst-authored</text>
              </g>
            )}
          </svg>
        </div>
        <div aria-live="polite" className="discovery-feedback">
          {error && <span className="discovery-error" role="alert">{error}</span>}
          {!error && notice && <span role="status">{notice}</span>}
          <span>{nodes.length} instruments · {relationships.length} evidence records</span>
        </div>
        {authRequired && (
          <p className="discovery-note">
            Sign in to create and save private investigations. <Link href="/login">Sign in</Link>
          </p>
        )}
      </section>

      <aside className="discovery-side">
        <section className="section-card discovery-search-card">
          <div className="section-heading compact">
            <div>
              <p className="eyebrow">SAVED WORKSPACE</p>
              <h2>Investigations</h2>
            </div>
          </div>
          <label className="field">
            Select investigation
            <select
              disabled={!investigations.length || loadingInvestigations}
              onChange={(event) => setSelectedInvestigationId(event.target.value)}
              value={selectedInvestigationId}
            >
              <option value="">No investigation selected</option>
              {investigations.map((item) => (
                <option key={item.id} value={item.id}>{item.name} ({item.relationship_count})</option>
              ))}
            </select>
          </label>
          <form className="discovery-search-form" onSubmit={(event) => void createInvestigation(event)}>
            <label className="field">
              New investigation
              <input
                maxLength={120}
                onChange={(event) => setInvestigationName(event.target.value)}
                placeholder="e.g. Semiconductor supply chain"
                value={investigationName}
              />
            </label>
            <button className="primary-button" disabled={saving || !investigationName.trim()} type="submit">
              Create investigation
            </button>
          </form>
        </section>

        <section className="section-card discovery-search-card">
          <div className="section-heading compact">
            <div>
              <p className="eyebrow">ENTITY LOOKUP</p>
              <h2>Find an instrument</h2>
            </div>
          </div>
          <form className="discovery-search-form" onSubmit={(event) => void searchCompanies(event)}>
            <label className="field">
              Company name or symbol
              <input
                autoComplete="off"
                maxLength={80}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search configured provider"
                value={query}
              />
            </label>
            <button className="primary-button" disabled={loading} type="submit">
              {loading ? "Searching…" : "Search"}
            </button>
          </form>
          {results.length > 0 && (
            <ul className="discovery-results">
              {results.map((instrument) => (
                <li key={instrumentId(instrument)}>
                  <button
                    className="discovery-result"
                    onClick={() => addNode(instrument)}
                    type="button"
                  >
                    <span><strong>{instrument.symbol}</strong><small>{instrument.name} · {instrument.exchange}</small></span>
                    <span aria-hidden="true">+</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {notice && !results.length && <p className="discovery-note" role="status">{notice}</p>}
        </section>

        <section className="section-card discovery-evidence-card">
          <div className="section-heading compact">
            <div>
              <p className="eyebrow">ANNUAL REPORT INGESTION</p>
              <h2>Find relationship evidence</h2>
            </div>
          </div>
          <p className="muted">PDF text is analyzed with Gemini. Every suggestion stays unverified until you review it.</p>
          <form className="discovery-claim-form" onSubmit={(event) => void uploadAnnualReport(event)}>
            <label className="field">
              Reporting company
              <select disabled={!nodes.length} onChange={(event) => setReportIssuerId(event.target.value)} value={reportIssuerId}>
                <option value="">Select issuer</option>
                {nodes.map((node) => <option key={node.id} value={node.id}>{node.exchange}:{node.symbol} · {node.name}</option>)}
              </select>
            </label>
            <label className="field">
              Fiscal year
              <input maxLength={16} onChange={(event) => setReportFiscalYear(event.target.value)} placeholder="2025-26" value={reportFiscalYear} />
            </label>
            <label className="field">
              Annual report PDF
              <input accept="application/pdf,.pdf" onChange={(event) => setReportFile(event.target.files?.[0] ?? null)} type="file" />
            </label>
            <button className="secondary-button" disabled={saving || !nodes.length || !reportFile || !reportFiscalYear.trim()} type="submit">
              {saving ? "Processing…" : "Upload and extract"}
            </button>
          </form>
          {annualReports.length > 0 && (
            <label className="field">
              Previously uploaded reports
              <select
                onChange={(event) => {
                  const selected = annualReports.find((item) => item.id === event.target.value) ?? null;
                  setAnnualReport(selected);
                  if (selected) setReportIssuerId(instrumentId(selected.issuer));
                }}
                value={annualReport?.id ?? ""}
              >
                {annualReports.map((report) => <option key={report.id} value={report.id}>{report.issuer.symbol} · {report.fiscal_year} · {report.filename}</option>)}
              </select>
            </label>
          )}
          {annualReport && (
            <div className="discovery-analysis">
              <strong>{annualReport.issuer.symbol} · {annualReport.fiscal_year} · {annualReport.filename}</strong>
              <label className="field">
                Match counterpart to a listed company
                <select onChange={(event) => setReportTargetId(event.target.value)} value={reportTargetId}>
                  <option value="">Select matching instrument</option>
                  {nodes.filter((node) => node.id !== reportIssuerId).map((node) => (
                    <option key={node.id} value={node.id}>{node.exchange}:{node.symbol} · {node.name}</option>
                  ))}
                </select>
              </label>
              {annualReport.candidates.length === 0 && <p className="discovery-note">No explicit supplier or customer relationships were extracted.</p>}
              <ol className="discovery-evidence-list">
                {annualReport.candidates.map((candidate) => (
                  <li key={candidate.id}>
                    <strong>{candidate.relation_type.toLowerCase()} · {candidate.entity_name} · page {candidate.page_number}</strong>
                    <span>UNVERIFIED · confirm that this name matches the selected company before approval.</span>
                    <small>“{candidate.quote}”</small>
                    {candidate.status === "UNVERIFIED" ? (
                      <div className="discovery-review-actions">
                        <button className="secondary-button" disabled={saving} onClick={() => void reviewAnnualReportCandidate(candidate, "APPROVE")} type="button">Approve</button>
                        <button className="secondary-button" disabled={saving} onClick={() => void reviewAnnualReportCandidate(candidate, "REJECT")} type="button">Reject</button>
                      </div>
                    ) : <span>Reviewed: {candidate.status.toLowerCase()}</span>}
                  </li>
                ))}
              </ol>
            </div>
          )}
          <p className="discovery-note">Text PDFs only; scanned image PDFs are not OCR processed. Upload limit: 20 MB and 500 pages. Set server-side GEMINI_API_KEY.</p>
        </section>

        <section className="section-card discovery-evidence-card">
          <div className="section-heading compact">
            <div>
              <p className="eyebrow">SOURCE RECORD</p>
              <h2>Record relationship evidence</h2>
            </div>
          </div>
          <p className="muted">Select two map entities; the arrow points from the first to the second.</p>
          <form className="discovery-claim-form" onSubmit={(event) => void connectEntities(event)}>
            <label className="field">
              Relationship type
              <input
                maxLength={80}
                onChange={(event) => setRelationType(event.target.value)}
                placeholder="e.g. supplier exposure"
                value={relationType}
              />
            </label>
            <label className="field">
              Evidence polarity
              <select onChange={(event) => setPolarity(event.target.value as "SUPPORTS" | "CONTRADICTS")} value={polarity}>
                <option value="SUPPORTS">Supports this relationship</option>
                <option value="CONTRADICTS">Contradicts this relationship</option>
              </select>
            </label>
              <label className="field">
                Report publication date (optional)
                <input onChange={(event) => setSourcePublishedAt(event.target.value)} type="date" value={sourcePublishedAt} />
              </label>
              <label className="field">
                Relationship effective from (optional)
                <input onChange={(event) => setEffectiveFrom(event.target.value)} type="date" value={effectiveFrom} />
              </label>
              <label className="field">
                Effective through (optional)
                <input onChange={(event) => setEffectiveTo(event.target.value)} type="date" value={effectiveTo} />
              </label>
            <label className="field">
              Source URL or document reference
              <input
                maxLength={2048}
                onChange={(event) => setSourceRef(event.target.value)}
                placeholder="Filing URL, report title, or document ID"
                value={sourceRef}
              />
            </label>
            <label className="field">
              Source publication date
              <input onChange={(event) => setSourcePublishedAt(event.target.value)} type="date" value={sourcePublishedAt} />
            </label>
            <label className="field">
              Relationship effective from
              <input onChange={(event) => setEffectiveFrom(event.target.value)} type="date" value={effectiveFrom} />
            </label>
            <label className="field">
              Effective through (optional)
              <input onChange={(event) => setEffectiveTo(event.target.value)} type="date" value={effectiveTo} />
            </label>
            <label className="field">
              Analyst-entered strength (0–1)
              <input
                max="1"
                min="0"
                onChange={(event) => setAnalystStrength(event.target.value)}
                step="0.05"
                type="number"
                value={analystStrength}
              />
            </label>
            <button className="secondary-button" disabled={saving} type="submit">
              Save evidence {selectedIds.length ? `(${selectedIds.length}/2 selected)` : ""}
            </button>
          </form>
          {relationships.length > 0 && (
            <ol className="discovery-evidence-list">
              {relationships.map((relationship) => (
                <li key={relationship.id} className={relationship.polarity === "CONTRADICTS" ? "contradiction" : ""}>
                  <strong>
                    {relationship.source.symbol} → {relationship.target.symbol} · {relationship.polarity}
                  </strong>
                  <span>{relationship.relation_type} · strength {relationship.analyst_strength.toFixed(2)}</span>
                  <small>
                    {relationship.source_ref}
                    {relationship.evidence_page ? ` · page ${relationship.evidence_page}` : ""}
                    {" · published "}
                    {relationship.source_published_at ?? "date unknown"}
                    {" · effective "}
                    {relationship.effective_from ?? "date unknown"}
                    {relationship.effective_to ? ` to ${relationship.effective_to}` : ""}
                  </small>
                  {relationship.evidence_quote && <small>“{relationship.evidence_quote}”</small>}
                </li>
              ))}
            </ol>
          )}
        </section>

        <section className="section-card discovery-evidence-card">
          <div className="section-heading compact">
            <div>
              <p className="eyebrow">TEMPORAL EVIDENCE TRACE</p>
              <h2>Trace supported paths</h2>
            </div>
          </div>
          <form className="discovery-claim-form" onSubmit={(event) => void runAnalysis(event)}>
            <label className="field">
              Starting instrument
              <select
                disabled={!nodes.length}
                onChange={(event) => setAnalysisSourceId(event.target.value)}
                value={analysisSourceId}
              >
                <option value="">Select an instrument</option>
                {nodes.map((node) => (
                  <option key={node.id} value={node.id}>{node.exchange}:{node.symbol}</option>
                ))}
              </select>
            </label>
            <label className="field">
              Analyze as of
              <input onChange={(event) => setAnalysisDate(event.target.value)} type="date" value={analysisDate} />
            </label>
            <button className="secondary-button" disabled={saving || !nodes.length} type="submit">
              Trace dated evidence
            </button>
          </form>
          {analysis && (
            <div className="discovery-analysis">
              <p className="muted">{analysis.score_description}</p>
              {analysis.paths.map((path) => (
                <article className="discovery-path" key={path.target.exchange + path.target.symbol}>
                  <strong>{path.target.exchange}:{path.target.symbol} · heuristic {path.heuristic_score.toFixed(3)}</strong>
                  <ol>
                    {path.steps.map((step) => (
                      <li key={step.relationship_id}>
                        {step.source.symbol} → {step.target.symbol}: {step.relation_type}
                        <small>{step.source_ref} · published {step.source_published_at} · active from {step.effective_from}</small>
                        {step.evidence_quote && <small>Page {step.evidence_page}: “{step.evidence_quote}”</small>}
                      </li>
                    ))}
                  </ol>
                </article>
              ))}
              {!analysis.paths.length && <p className="discovery-note">No unconflicted, dated support path is active from this instrument.</p>}
              {analysis.conflicts.map((conflict, index) => (
                <p className="discovery-conflict" key={`${conflict.source.symbol}-${index}`}>
                  Conflicting evidence: {conflict.source.symbol} → {conflict.target.symbol} · {conflict.relation_type}
                </p>
              ))}
              {!!analysis.excluded_evidence.length && (
                <p className="discovery-note">
                  {analysis.excluded_evidence.length} evidence record(s) were excluded for missing dates, future timing, expiry, or conflict.
                </p>
              )}
            </div>
          )}
        </section>
        <p className="data-provenance">
          Source references, dates, and strengths are user-entered and not independently verified. Undated, not-yet-active, expired, and conflicting evidence is excluded from path scores. Scores are ranking heuristics, not probabilities or evidence of causation.
        </p>
      </aside>
    </div>
  );
}
