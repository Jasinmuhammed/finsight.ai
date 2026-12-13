from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend import auth
from backend.database import Base, get_db
from backend.main import app
import backend.main as main_module


client = TestClient(app)


def test_annual_report_candidates_are_reviewed_before_entering_discovery(monkeypatch):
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
    monkeypatch.setattr(
        main_module,
        "extract_pdf_pages",
        lambda _content: [
            {"page_number": 7, "text": "Issuer purchases components from Supplier Ltd."},
            {"page_number": 19, "text": "Issuer supplies goods to Retail Customer Ltd."},
        ],
    )
    monkeypatch.setattr(
        main_module,
        "identify_relationships",
        lambda _pages: [
            {
                "entity_name": "Supplier Ltd.",
                "relation_type": "SUPPLIER",
                "quote": "Issuer purchases components from Supplier Ltd.",
                "page_number": 7,
            },
            {
                "entity_name": "Retail Customer Ltd.",
                "relation_type": "CUSTOMER",
                "quote": "Issuer supplies goods to Retail Customer Ltd.",
                "page_number": 19,
            },
        ],
    )
    try:
        assert client.post(
            "/api/v1/auth/register",
            json={"email": "report-review@example.com", "password": "Correct horse battery 42"},
        ).status_code == 201
        investigation = client.post(
            "/api/v1/discovery/investigations", json={"name": "Report review"}
        ).json()
        path = f"/api/v1/discovery/investigations/{investigation['id']}/annual-reports"
        files = {"file": ("annual.pdf", b"%PDF-test", "application/pdf")}
        data = {
            "issuer_symbol": "ISSUER",
            "issuer_exchange": "NSE",
            "issuer_name": "Issuer Limited",
            "fiscal_year": "2025-26",
        }
        uploaded = client.post(path, data=data, files=files)
        assert uploaded.status_code == 201, uploaded.text
        report = uploaded.json()
        assert report["candidates"][0]["status"] == "UNVERIFIED"
        assert report["candidates"][0]["quote"] == "Issuer purchases components from Supplier Ltd."
        assert report["candidates"][0]["page_number"] == 7
        listed_reports = client.get(path)
        assert listed_reports.status_code == 200
        assert listed_reports.json()[0]["id"] == report["id"]

        approved = client.post(
            f"/api/v1/discovery/annual-reports/candidates/{report['candidates'][0]['id']}/review",
            json={
                "action": "APPROVE",
                "target": {"symbol": "SUP", "exchange": "NSE", "name": "Supplier Ltd."},
                "source_published_at": "2026-07-01",
                "effective_from": "2025-04-01",
            },
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "APPROVED"
        rejected = client.post(
            f"/api/v1/discovery/annual-reports/candidates/{report['candidates'][1]['id']}/review",
            json={"action": "REJECT"},
        )
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "REJECTED"

        detail = client.get(f"/api/v1/discovery/investigations/{investigation['id']}")
        graph_relationship = detail.json()["relationships"][0]
        assert graph_relationship["relation_type"] == "supplier"
        assert graph_relationship["evidence_quote"] == report["candidates"][0]["quote"]
        assert graph_relationship["evidence_page"] == 7
        assert graph_relationship["source_ref"].endswith("#page=7")
        trace = client.post(
            f"/api/v1/discovery/investigations/{investigation['id']}/analyze",
            json={
                "source": {"symbol": "ISSUER", "exchange": "NSE", "name": "Issuer Limited"},
                "as_of": "2026-08-01",
            },
        )
        assert trace.status_code == 200
        assert trace.json()["paths"][0]["steps"][0]["evidence_quote"] == report["candidates"][0]["quote"]
        assert trace.json()["paths"][0]["steps"][0]["evidence_page"] == 7
        duplicate = client.post(
            path,
            data=data,
            files={"file": ("annual.pdf", b"%PDF-test", "application/pdf")},
        )
        assert duplicate.status_code == 409
        assert client.post(
            "/api/v1/auth/register",
            json={"email": "other-report-review@example.com", "password": "Correct horse battery 42"},
        ).status_code == 201
        assert client.get(f"/api/v1/discovery/annual-reports/{report['id']}").status_code == 404
        assert client.post(
            f"/api/v1/discovery/annual-reports/candidates/{report['candidates'][0]['id']}/review",
            json={"action": "REJECT"},
        ).status_code == 404
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
