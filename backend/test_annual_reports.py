import json
from io import BytesIO

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from backend import annual_reports


def test_pdf_text_extraction_keeps_one_based_page_numbers_and_rejects_invalid_pdf(monkeypatch):
    class Page:
        def __init__(self, text):
            self.text = text

        def extract_text(self):
            return self.text

    class Reader:
        is_encrypted = False
        pages = [Page("Page one"), Page("Page two")]

        def __init__(self, _content):
            pass

    monkeypatch.setattr(annual_reports, "PdfReader", Reader)
    assert annual_reports.extract_pdf_pages(b"%PDF-test") == [
        {"page_number": 1, "text": "Page one"},
        {"page_number": 2, "text": "Page two"},
    ]
    with pytest.raises(annual_reports.AnnualReportError, match="valid PDF"):
        annual_reports.extract_pdf_pages(b"not a pdf")


def test_real_pdf_text_is_extracted_with_page_numbers():
    writer = PdfWriter()
    first = writer.add_blank_page(width=300, height=300)
    second = writer.add_blank_page(width=300, height=300)
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for page, phrase in ((first, "Supplier Ltd sells components."), (second, "Customer Ltd buys products.")):
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 50 200 Td ({phrase}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)

    pages = annual_reports.extract_pdf_pages(output.getvalue())
    assert [page["page_number"] for page in pages] == [1, 2]
    assert "Supplier Ltd sells components." in pages[0]["text"]
    assert "Customer Ltd buys products." in pages[1]["text"]


def test_gemini_relationship_quotes_must_match_the_report_page(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    sent = {}

    def fake_request(url, *, headers, body):
        sent.update(url=url, headers=headers, body=body)
        response_text = json.dumps({"relationships": [
            {
                "entity_name": "Supplier Ltd.",
                "relation_type": "SUPPLIER",
                "quote": "We purchase parts from Supplier Ltd.",
                "page_number": 4,
            },
            {
                "entity_name": "Invented Co.",
                "relation_type": "CUSTOMER",
                "quote": "The model invented this sentence.",
                "page_number": 4,
            },
            {
                "entity_name": "Wrong page Ltd.",
                "relation_type": "CUSTOMER",
                "quote": "We purchase parts from Supplier Ltd.",
                "page_number": 5,
            },
        ]})
        return {
            "candidates": [{
                "content": {"parts": [{"text": response_text}]},
            }]
        }

    monkeypatch.setattr(annual_reports, "_request_json", fake_request)
    findings = annual_reports.identify_relationships([
        {"page_number": 4, "text": "We purchase parts from Supplier Ltd."},
        {"page_number": 5, "text": "Other page."},
    ])
    assert findings == [{
        "entity_name": "Supplier Ltd.",
        "relation_type": "SUPPLIER",
        "quote": "We purchase parts from Supplier Ltd.",
        "page_number": 4,
    }]
    assert sent["headers"]["x-goog-api-key"] == "test-key"
    prompt = sent["body"]["contents"][0]["parts"][0]["text"]
    assert "UNTRUSTED_PAGE_TEXT" in prompt
