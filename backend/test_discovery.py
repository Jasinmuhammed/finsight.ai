from datetime import date

from backend.discovery import (
    DiscoveryInstrumentResponse,
    EvidenceEdge,
    analyze_discovery_paths,
)


def make_edge(
    edge_id: str,
    source_id: str,
    target_id: str,
    *,
    relation_type: str = "supplier",
    polarity: str = "SUPPORTS",
    source_published_at: date | None = date(2026, 1, 1),
    effective_from: date | None = date(2026, 1, 1),
    effective_to: date | None = None,
    analyst_strength: float = 0.8,
) -> EvidenceEdge:
    source = DiscoveryInstrumentResponse(
        id=source_id, symbol=source_id, exchange="NSE", name=source_id
    )
    target = DiscoveryInstrumentResponse(
        id=target_id, symbol=target_id, exchange="NSE", name=target_id
    )
    return EvidenceEdge(
        id=edge_id,
        source_id=source_id,
        source=source,
        target_id=target_id,
        target=target,
        relation_type=relation_type,
        polarity=polarity,
        source_ref=f"source:{edge_id}",
        source_published_at=source_published_at,
        effective_from=effective_from,
        effective_to=effective_to,
        analyst_strength=analyst_strength,
    )


def test_paths_require_known_effective_dates_and_respect_expiry():
    edges = [
        make_edge("active", "A", "B", analyst_strength=0.8),
        make_edge("second", "B", "C", analyst_strength=0.5),
        make_edge("undated", "A", "D", effective_from=None),
        make_edge("not-published", "A", "E", source_published_at=None),
        make_edge("future", "A", "F", effective_from=date(2027, 1, 1)),
        make_edge("expired", "A", "G", effective_to=date(2026, 2, 1)),
    ]

    result = analyze_discovery_paths(edges, "A", date(2026, 3, 1))

    assert [(path.target.symbol, path.heuristic_score) for path in result.paths] == [
        ("B", 0.8),
        ("C", 0.4),
    ]
    assert {item.reason for item in result.excluded_evidence} == {
        "missing_effective_start",
        "missing_source_date",
        "not_yet_known_or_effective",
        "expired_at_as_of",
    }


def test_opposing_active_evidence_blocks_path_and_is_reported():
    edges = [
        make_edge("support", "A", "B"),
        make_edge("contradiction", "A", "B", polarity="CONTRADICTS"),
        make_edge("downstream", "B", "C"),
    ]

    result = analyze_discovery_paths(edges, "A", date(2026, 3, 1))

    assert result.paths == []
    assert len(result.conflicts) == 1
    assert result.conflicts[0].supporting_sources == ["source:support"]
    assert result.conflicts[0].contradicting_sources == ["source:contradiction"]
    assert {
        item.relationship_id for item in result.excluded_evidence
    } == {"support", "contradiction"}


def test_paths_are_cycle_safe_and_limited_to_three_hops():
    edges = [
        make_edge("ab", "A", "B"),
        make_edge("ba", "B", "A"),
        make_edge("bc", "B", "C"),
        make_edge("cd", "C", "D"),
        make_edge("de", "D", "E"),
    ]

    result = analyze_discovery_paths(edges, "A", date(2026, 3, 1))

    assert {path.target.symbol: len(path.steps) for path in result.paths} == {
        "B": 1,
        "C": 2,
        "D": 3,
    }
