# FinSight AI product blueprint

Updated: 2026-12-12

## Product direction

FinSight AI is an India-first financial research workspace. Its core workflow turns a question about a company, market event, or portfolio into a reviewable analysis with dated source evidence, deterministic calculations, known gaps, and uncertainty. It is not a live trading terminal and must not present unsupported data as available.

## Initial users

- Retail investors researching NSE and BSE companies and their own portfolios.
- Independent equity researchers and finance students who need reproducible, source-linked analysis.
- Analysts who need a repeatable process for reviewing company events and historical data.

## MVP workflow

1. Search only the instruments returned by the configured provider.
2. Open the instrument's research workspace.
3. Review daily historical observations, indicators, patterns, and descriptive performance calculations.
4. Request a sourced research explanation when the user has an authenticated session and the required providers are available.
5. Inspect the provider, timestamp, article links, limitations, and missing data before saving or sharing conclusions.

The current `/companies` route is the first entry point for this workflow. It lists provider-backed search results and makes unsupported fundamentals, filings, and ownership data visible as unavailable. It does not synthesize company data that the provider did not return.

## Product modules and readiness

| Module | Current state | Next capability |
|---|---|---|
| Overview | Implemented dashboard | Configurable, source-aware widgets |
| Markets | Unavailable | Licensed market-wide prices, indices, breadth, sectors, and calendar |
| Companies | Provider-backed instrument search and historical research | Sourced statements, filings, ownership, peers, and event history |
| Research | Authenticated single-instrument request with optional AI explanation | Durable research plans, saved reports, evidence ledger, and claim checks |
| Discovery | Persistent, private evidence-led relationship investigations; date-aware directional paths and contradiction reporting | Licensed source ingestion, automated entity resolution, reviewed labels, and out-of-sample event-impact evaluation |
| Risk and portfolio | Transactions, historical valuations, basic risk measures | Benchmark, sector exposure, scenarios, VaR/CVaR with documented assumptions |
| Decision lab | Two historical strategy templates | Comparison, regime analysis, and out-of-sample evaluation |
| News | Optional provider articles and summaries | Cross-source event classification and contradiction review |
| Watchlists | Private lists and historical alerts | Research-linked, source-aware monitoring |

## System boundaries

- The Next.js App Router frontend owns workspaces and interaction state.
- FastAPI owns authentication, authorization, API contracts, and orchestration.
- Provider adapters own external API and file format translation; validation attaches provenance and freshness.
- Deterministic analytics own numeric calculations and return assumptions with results.
- Research orchestration selects bounded tools, retrieves evidence, and stores the source references used for each claim.
- PostgreSQL is the intended shared production database. SQLite remains the local default. A durable job queue is deferred until ingestion or research needs retries and multi-process execution.
- A relationship service starts with temporal relationship records in relational storage. Graph infrastructure is added only if measurement shows a need.
- Discovery relationships are analyst-entered evidence claims, not verified company facts. Each record keeps its source reference, publication date, effective interval, polarity, and subjective analyst strength. Analysis excludes undated, future, expired, and actively contradicted relationships; its path score is a ranking heuristic, not a probability or causal effect.
- Discovery data is private to the authenticated user. Provider-backed instrument search does not independently verify user-submitted source references or relationship dates.

Every external fact should carry source identity, retrieval time, applicable/effective time where known, and quality status. Market history must distinguish historical, delayed, live, simulated, unavailable, and stale states. LLM output may summarize evidence but cannot calculate financial metrics or turn correlation into causation.

## Delivery stages

1. Confirm licensed Indian-market data and document sources; formalize the normalized provider/evidence contracts.
2. Complete the company-research vertical slice: search, source coverage, historical context, and sourced company documents.
3. Persist research tasks and evidence, then evaluate claim support and numeric consistency.
4. Evaluate temporal evidence traces against a labeled point-in-time evidence set; only then consider event-impact attribution with price-only and sector-only baselines.
5. Expand risk and portfolio workflows after source coverage and data quality are measured.
6. Verify PostgreSQL, durable background work, security, observability, backup/restore, and deployment before production claims.

## Acceptance criteria

- No provider outage silently becomes sample or simulated financial data.
- A user can trace a material research claim to a source passage or deterministic calculation.
- Stale, missing, conflicting, or unsupported inputs are visible in the result.
- Financial calculations have reference cases, boundary tests, and look-ahead checks.
- Research is evaluated on citation support, numeric agreement, and analyst-reviewed usefulness.
- Discovery performance is compared out of sample with appropriate baselines; historical results are not presented as proof of future performance.
- Discovery paths retain traceable source records, exclude unsupported time intervals, and visibly abstain on direct contradictory evidence.
