from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DiscoveryInstrumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=1, max_length=32)
    exchange: Literal["NSE", "BSE"]
    name: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def normalize_instrument(self) -> "DiscoveryInstrumentInput":
        symbol = self.symbol.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,31}", symbol):
            raise ValueError("symbol contains unsupported characters")
        self.symbol = symbol
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name cannot be empty")
        return self


class CreateDiscoveryInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)

    @model_validator(mode="after")
    def normalize_name(self) -> "CreateDiscoveryInvestigationRequest":
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("name cannot be empty")
        return self


class CreateDiscoveryRelationshipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: DiscoveryInstrumentInput
    target: DiscoveryInstrumentInput
    relation_type: str = Field(min_length=1, max_length=80)
    polarity: Literal["SUPPORTS", "CONTRADICTS"]
    source_ref: str = Field(min_length=1, max_length=2048)
    source_published_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    analyst_strength: float = Field(ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_relationship(self) -> "CreateDiscoveryRelationshipRequest":
        self.relation_type = self.relation_type.strip()
        self.source_ref = self.source_ref.strip()
        if not self.relation_type:
            raise ValueError("relation_type cannot be empty")
        if not self.source_ref:
            raise ValueError("source_ref cannot be empty")
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_to < self.effective_from
        ):
            raise ValueError("effective_to cannot be before effective_from")
        return self


class DiscoveryInstrumentResponse(BaseModel):
    id: str
    symbol: str
    exchange: str
    name: str


class DiscoveryInvestigationSummary(BaseModel):
    id: str
    name: str
    created_at: datetime
    relationship_count: int


class DiscoveryRelationshipResponse(BaseModel):
    id: str
    source: DiscoveryInstrumentResponse
    target: DiscoveryInstrumentResponse
    relation_type: str
    polarity: Literal["SUPPORTS", "CONTRADICTS"]
    source_ref: str
    source_published_at: date | None
    effective_from: date | None
    effective_to: date | None
    analyst_strength: float
    evidence_quote: str | None = None
    evidence_page: int | None = None
    created_at: datetime


class DiscoveryInvestigationResponse(DiscoveryInvestigationSummary):
    relationships: list[DiscoveryRelationshipResponse]


class AnnualReportCandidateResponse(BaseModel):
    id: str
    entity_name: str
    relation_type: Literal["SUPPLIER", "CUSTOMER"]
    quote: str
    page_number: int
    status: Literal["UNVERIFIED", "APPROVED", "REJECTED"]
    created_at: datetime
    reviewed_at: datetime | None
    graph_relationship_id: str | None


class AnnualReportResponse(BaseModel):
    id: str
    filename: str
    fiscal_year: str
    issuer: DiscoveryInstrumentResponse
    created_at: datetime
    candidates: list[AnnualReportCandidateResponse]


class ReviewAnnualReportCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["APPROVE", "REJECT"]
    target: DiscoveryInstrumentInput | None = None
    source_published_at: date | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    analyst_strength: float = Field(default=0.5, ge=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_review(self) -> "ReviewAnnualReportCandidateRequest":
        if self.action == "APPROVE" and self.target is None:
            raise ValueError("target is required to approve a relationship")
        if self.action == "REJECT" and self.target is not None:
            raise ValueError("target is not accepted when rejecting a relationship")
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to cannot be before effective_from")
        return self


class AnalyzeDiscoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: DiscoveryInstrumentInput
    as_of: date | None = None


class DiscoveryPathStep(BaseModel):
    relationship_id: str
    source: DiscoveryInstrumentResponse
    target: DiscoveryInstrumentResponse
    relation_type: str
    source_ref: str
    source_published_at: date
    effective_from: date
    effective_to: date | None
    analyst_strength: float
    evidence_quote: str | None = None
    evidence_page: int | None = None


class DiscoveryPathResponse(BaseModel):
    target: DiscoveryInstrumentResponse
    heuristic_score: float
    steps: list[DiscoveryPathStep]


class DiscoveryConflictResponse(BaseModel):
    source: DiscoveryInstrumentResponse
    target: DiscoveryInstrumentResponse
    relation_type: str
    supporting_sources: list[str]
    contradicting_sources: list[str]


class DiscoveryExcludedEvidenceResponse(BaseModel):
    relationship_id: str
    reason: Literal[
        "missing_source_date",
        "missing_effective_start",
        "not_yet_known_or_effective",
        "expired_at_as_of",
        "conflicting_evidence",
    ]


class DiscoveryAnalysisResponse(BaseModel):
    as_of: date
    score_description: str
    paths: list[DiscoveryPathResponse]
    conflicts: list[DiscoveryConflictResponse]
    excluded_evidence: list[DiscoveryExcludedEvidenceResponse]


@dataclass(frozen=True)
class EvidenceEdge:
    id: str
    source_id: str
    source: DiscoveryInstrumentResponse
    target_id: str
    target: DiscoveryInstrumentResponse
    relation_type: str
    polarity: Literal["SUPPORTS", "CONTRADICTS"]
    source_ref: str
    source_published_at: date | None
    effective_from: date | None
    effective_to: date | None
    analyst_strength: float
    evidence_quote: str | None = None
    evidence_page: int | None = None


@dataclass(frozen=True)
class _ActiveEdge:
    edge: EvidenceEdge
    source_published_at: date
    effective_from: date


def analyze_discovery_paths(
    edges: list[EvidenceEdge],
    source_id: str,
    as_of: date,
) -> DiscoveryAnalysisResponse:
    eligible: list[_ActiveEdge] = []
    excluded: list[DiscoveryExcludedEvidenceResponse] = []
    for edge in edges:
        if edge.source_published_at is None:
            excluded.append(
                DiscoveryExcludedEvidenceResponse(
                    relationship_id=edge.id, reason="missing_source_date"
                )
            )
        elif edge.effective_from is None:
            excluded.append(
                DiscoveryExcludedEvidenceResponse(
                    relationship_id=edge.id, reason="missing_effective_start"
                )
            )
        elif edge.source_published_at > as_of or edge.effective_from > as_of:
            excluded.append(
                DiscoveryExcludedEvidenceResponse(
                    relationship_id=edge.id,
                    reason="not_yet_known_or_effective",
                )
            )
        elif edge.effective_to is not None and edge.effective_to < as_of:
            excluded.append(
                DiscoveryExcludedEvidenceResponse(
                    relationship_id=edge.id, reason="expired_at_as_of"
                )
            )
        else:
            eligible.append(
                _ActiveEdge(
                    edge=edge,
                    source_published_at=edge.source_published_at,
                    effective_from=edge.effective_from,
                )
            )

    grouped: dict[tuple[str, str, str], list[_ActiveEdge]] = {}
    for edge in eligible:
        key = (
            edge.edge.source_id,
            edge.edge.target_id,
            edge.edge.relation_type.casefold(),
        )
        grouped.setdefault(key, []).append(edge)

    conflicted_keys = {
        key
        for key, group in grouped.items()
        if {item.edge.polarity for item in group}
        == {"SUPPORTS", "CONTRADICTS"}
    }
    conflicts = [
        DiscoveryConflictResponse(
            source=group[0].edge.source,
            target=group[0].edge.target,
            relation_type=group[0].edge.relation_type,
            supporting_sources=sorted(
                item.edge.source_ref
                for item in group
                if item.edge.polarity == "SUPPORTS"
            ),
            contradicting_sources=sorted(
                item.edge.source_ref
                for item in group
                if item.edge.polarity == "CONTRADICTS"
            ),
        )
        for key, group in grouped.items()
        if key in conflicted_keys
    ]

    adjacency: dict[str, list[_ActiveEdge]] = {}
    for key, group in grouped.items():
        if key in conflicted_keys:
            excluded.extend(
                DiscoveryExcludedEvidenceResponse(
                    relationship_id=item.edge.id, reason="conflicting_evidence"
                )
                for item in group
            )
            continue
        for item in group:
            if item.edge.polarity == "SUPPORTS":
                adjacency.setdefault(item.edge.source_id, []).append(item)

    best_paths: dict[str, tuple[float, list[_ActiveEdge]]] = {}

    def visit(
        current_id: str,
        visited: frozenset[str],
        path: list[_ActiveEdge],
        score: float,
    ) -> None:
        if len(path) >= 3:
            return
        for active_edge in sorted(
            adjacency.get(current_id, []), key=lambda item: item.edge.id
        ):
            edge = active_edge.edge
            if edge.target_id in visited:
                continue
            candidate_path = [*path, active_edge]
            candidate_score = score * edge.analyst_strength
            existing = best_paths.get(edge.target_id)
            if (
                existing is None
                or candidate_score > existing[0]
                or (
                    candidate_score == existing[0]
                    and len(candidate_path) < len(existing[1])
                )
            ):
                best_paths[edge.target_id] = (candidate_score, candidate_path)
            visit(
                edge.target_id,
                visited | {edge.target_id},
                candidate_path,
                candidate_score,
            )

    visit(source_id, frozenset({source_id}), [], 1.0)
    paths = [
        DiscoveryPathResponse(
            target=path[-1].edge.target,
            heuristic_score=score,
            steps=[
                DiscoveryPathStep(
                    relationship_id=item.edge.id,
                    source=item.edge.source,
                    target=item.edge.target,
                    relation_type=item.edge.relation_type,
                    source_ref=item.edge.source_ref,
                    evidence_quote=item.edge.evidence_quote,
                    evidence_page=item.edge.evidence_page,
                    source_published_at=item.source_published_at,
                    effective_from=item.effective_from,
                    effective_to=item.edge.effective_to,
                    analyst_strength=item.edge.analyst_strength,
                )
                for item in path
            ],
        )
        for score, path in best_paths.values()
    ]
    paths.sort(key=lambda item: (-item.heuristic_score, item.target.exchange, item.target.symbol))

    return DiscoveryAnalysisResponse(
        as_of=as_of,
        score_description=(
            "Product of analyst-entered strengths for the selected evidence path; "
            "a ranking heuristic, not a probability or verified financial exposure."
        ),
        paths=paths,
        conflicts=conflicts,
        excluded_evidence=excluded,
    )
