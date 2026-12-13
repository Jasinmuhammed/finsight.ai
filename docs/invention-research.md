# Invention research: preliminary prior-art map

Updated: 2026-12-12

> This is an engineering research note, not a patentability opinion, freedom-to-operate analysis, or exhaustive prior-art search. Search the full claims and prosecution histories in Indian, WIPO, US, and European databases with qualified counsel before relying on novelty or filing conclusions. Keep enabling details confidential until that review.

## Technical problem

Financial news and documents describe events; corporate relationships and exposure change over time; market response is noisy and confounded. A research system should show why an entity was considered exposed, what evidence supports each relationship, how old that evidence is, and whether an estimated response survives a meaningful baseline.

## Candidate mechanisms

### 1. Uncertainty-aware temporal exposure tracing

Represent events and entity relationships with source provenance, publication and effective times, direction, validity interval, and confidence. Propagate an event across dated paths while widening uncertainty and reducing influence when evidence is stale, weak, or contradictory. Evaluate whether calibration and false-positive exposure rates improve over static graph propagation.

### 2. Graph-conditioned event impact attribution

Use evidence-backed relationship paths to form candidate exposed entities, then estimate event-window response with market/sector controls, matched comparison entities, placebo windows, and out-of-sample splits. Report association and estimated effect separately. Measure ranking quality, calibration, and robustness against price-only and sector-only baselines.

### 3. Contradiction-aware relationship revision

Extract relationship claims from filings and announcements with source spans and dates. Resolve entities, retain conflicting claims, update valid intervals, and recompute affected downstream event analyses when relationships change. Measure resolution accuracy and the effect of revisions on exposure conclusions.

## Prior art reviewed

The following public records were inspected at the abstract/description level. This is a relevance screen, not claim construction or a family/prosecution search.

| Source | Relevant disclosure | Impact on candidates |
|---|---|---|
| US20190266528A1, “System for Discovering Hidden Correlation Relationships for Risk Analysis Using Graph-Based Machine Learning” | Uses graph data and ML to infer hidden relationships among companies/individuals for risk analysis. | Direct overlap with hidden-relationship detection (candidate 3) and graph-based exposure inference. |
| US20230135659A1, “Neural networks trained using event occurrences” | Describes time-based financial training, event extraction, and a time-sensitive financial knowledge graph. | Direct overlap with financial event extraction and time-aware relationship records (candidates 1 and 3). |
| US20250168075A1 / US12598110B2, “Relational network inferencing using random traversal paths of a graph representation” | Traverses weighted graph paths to infer an entity's impact from an event at another entity. | Close overlap with graph-conditioned impact propagation (candidate 2); graph traversal alone is not a defensible novelty claim. |
| Cheng et al., “Knowledge Graph-based Event Embedding Framework for Financial Quantitative Investments,” SIGIR 2020 | Builds a financial event/entity graph and uses graph information in quantitative-investment event embeddings. | Existing academic work combines financial events, entity relations, and investment signals. <https://doi.org/10.1145/3397271.3401427> |
| Li et al., “FinKario: Event-Enhanced Automated Construction of Financial Knowledge Graph,” arXiv:2508.00961 (2025) | Describes a financial KG dataset, event-enhanced graph construction, and graph-based retrieval over evolving information. | Strong direct overlap with automated financial KG construction and event-enhanced retrieval. <https://arxiv.org/abs/2508.00961> |
| “Risk identification and management through knowledge Association: A financial event evolution knowledge graph approach,” Expert Systems with Applications (2024) | Describes event/evolution knowledge graphs for financial risk identification and paths. | Overlaps with event-risk graph and relationship evolution concepts. <https://doi.org/10.1016/j.eswa.2024.123999> |
| Bloomberg AI product materials | Publicly describes cited answers grounded in its financial content and integrated research workflows. | Source-grounded AI synthesis is established product functionality, not a standalone distinction. <https://professional.bloomberg.com/products/bloomberg-terminal/ai/> |

The source record pages for the three patent publications are [US20190266528A1](https://patents.google.com/patent/US20190266528A1/en), [US20230135659A1](https://patents.google.com/patent/US20230135659A1/en), and [US20250168075A1](https://patents.google.com/patent/US20250168075A1/en). The family member US12598110B2 is shown on the same record.

### India-specific limits

The accessible India-specific statutory source confirms that Section 3(k) excludes mathematical or business methods, computer programs *per se*, and algorithms: <https://ipindia.gov.in/acts/patent-act-1970/section-3>. IP India's 2025 CRI guidance is listed at <https://ipindia.gov.in/frontend/pdf/patents/guidelines/GUIDELINES%20FOR%20EXAMINATION%20OF%20COMPUTER%20RELATED%20INVENTIONS%20%28CRIs%29%20-%202025.pdf>. A static-page search of Google Patents with an India filter and a PATENTSCOPE search page did not expose result records in this research run; therefore, no conclusion is made that Indian publications do not exist. A targeted search of Indian publication numbers, PCT families, claims, and prosecution files remains outstanding.

This scan shows substantial overlap around financial event extraction, temporal graphs, relationship discovery, risk propagation, and cited synthesis. It does not identify a clear novelty claim. The statute and CRI guidance are flags for counsel, not a legal opinion on eligibility.

## Prototype selected after prior-art screen

Do not claim that a financial relationship graph, event propagation, or AI citations are new. Implement an auditable **temporal evidence trace** as a bounded research workflow:

1. Store each user-entered directional relationship as a separate evidence record with polarity, source reference, source publication date, effective interval, and analyst-entered strength.
2. At an `as_of` date, exclude claims with missing dates, claims not yet published/effective, and claims outside their effective interval.
3. If active records of opposite polarity describe the same directed relation, surface the conflict and abstain from traversing that relation.
4. Enumerate simple supporting paths up to three edges and return the dated source record for every step. The product of analyst-entered strengths is a ranking heuristic only—not a probability, verified exposure, or causal estimate.

This mechanism is chosen for reviewability and a testable temporal-safety property, not because novelty has been established. The current prototype uses user-supplied evidence and does not ingest filings/news or independently verify URLs, dates, company relationships, or analyst strengths. No real-world accuracy or investment performance claim is supported yet.

### Evaluation needed before any novelty/performance claim

- Compare against an undated static-graph baseline on a date-stamped, analyst-reviewed evidence set.
- Measure false-current claims, temporal leakage, conflict recall, citation completeness, analyst correction rate, path coverage, and recomputation cost.
- Run source-level/claim-level searches in Indian Patent Office, WIPO PATENTSCOPE, USPTO, EPO/Espacenet, and non-patent literature. Review claim scope, family, priority, prosecution history, and legal status with counsel before disclosing or filing.
- Any economic or investment utility evaluation must be out-of-sample, use point-in-time sources, compare sector/price baselines, and separate association from causation.

The Indian Patents Act Section 3(k) excludes mathematical or business methods, computer programs per se, and algorithms. IP India's 2025 CRI guidance is relevant to computer-implemented claims. Any potential claim would need a specific technical contribution and legal assessment; a financial research method or AI label alone is not enough to assume eligibility.

- Statute: <https://ipindia.gov.in/acts/patent-act-1970/section-3>
- IP India 2025 CRI guidelines: <https://ipindia.gov.in/frontend/pdf/patents/guidelines/GUIDELINES%20FOR%20EXAMINATION%20OF%20COMPUTER%20RELATED%20INVENTIONS%20%28CRIs%29%20-%202025.pdf>
- IP India patent basics: <https://ipindia.gov.in/basics-of-patents>
