from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend import auth
from backend.database import Base, get_db
from backend.main import app


client = TestClient(app)


def register(email: str) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "Correct horse battery 42"},
    )
    assert response.status_code == 201


def test_discovery_evidence_is_persisted_private_and_temporally_auditable():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)

    def override_get_db():
        with Session(engine) as database:
            yield database

    app.dependency_overrides[get_db] = override_get_db
    auth.attempts.clear()
    try:
        unauthenticated = client.get("/api/v1/discovery/investigations")
        assert unauthenticated.status_code == 401
        unauthenticated_create = client.post(
            "/api/v1/discovery/investigations",
            json={"name": "Private investigation"},
        )
        assert unauthenticated_create.status_code == 401

        register("analyst@example.com")
        investigation_response = client.post(
            "/api/v1/discovery/investigations",
            json={"name": "Supplier exposure"},
        )
        assert investigation_response.status_code == 201
        investigation_id = investigation_response.json()["id"]

        relationship_url = (
            f"/api/v1/discovery/investigations/{investigation_id}/relationships"
        )
        relationship = {
            "source": {"symbol": "AAA", "exchange": "NSE", "name": "Company A"},
            "target": {"symbol": "BBB", "exchange": "NSE", "name": "Company B"},
            "relation_type": "supplier",
            "polarity": "SUPPORTS",
            "source_ref": "https://example.test/filing",
            "source_published_at": "2026-01-02",
            "effective_from": "2026-01-01",
            "effective_to": None,
            "analyst_strength": 0.8,
        }
        added = client.post(relationship_url, json=relationship)
        assert added.status_code == 201
        assert added.json()["source"]["symbol"] == "AAA"

        invalid_symbol = client.post(
            relationship_url,
            json={
                **relationship,
                "source": {
                    "symbol": "BAD/INPUT",
                    "exchange": "NSE",
                    "name": "Invalid company",
                },
            },
        )
        assert invalid_symbol.status_code == 422

        contradiction = {
            **relationship,
            "polarity": "CONTRADICTS",
            "source_ref": "https://example.test/correction",
        }
        contradicted = client.post(relationship_url, json=contradiction)
        assert contradicted.status_code == 201

        analysis = client.post(
            f"/api/v1/discovery/investigations/{investigation_id}/analyze",
            json={
                "source": {"symbol": "AAA", "exchange": "NSE", "name": "Company A"},
                "as_of": "2026-03-01",
            },
        )
        assert analysis.status_code == 200
        analysis_data = analysis.json()
        assert analysis_data["paths"] == []
        assert len(analysis_data["conflicts"]) == 1
        assert analysis_data["score_description"].startswith(
            "Product of analyst-entered strengths"
        )

        invalid_dates = client.post(
            relationship_url,
            json={
                **relationship,
                "polarity": "SUPPORTS",
                "source_ref": "filing",
                "effective_from": "2026-03-01",
                "effective_to": "2026-02-01",
            },
        )
        assert invalid_dates.status_code == 422

        investigation_list = client.get("/api/v1/discovery/investigations")
        assert investigation_list.status_code == 200
        assert investigation_list.json()[0]["relationship_count"] == 2

        register("other-analyst@example.com")
        hidden = client.get(
            f"/api/v1/discovery/investigations/{investigation_id}"
        )
        assert hidden.status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
