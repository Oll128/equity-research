"""Transcript fetch (licensed API → inbox text), EDGAR release lookup and the next-earnings label.
All network calls go through fakes; the numbers are invented."""
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _earnings as er  # noqa: E402
import _edgar  # noqa: E402
import fetch_ai_capital_data as ingest  # noqa: E402
import fetch_earnings_transcripts as fet  # noqa: E402

AV_TURNS = [
    {"speaker": "Lynne Maxeiner", "title": "Vice President, Investor Relations", "content": "Good morning. With me are Gio and Craig."},
    {"speaker": "Giordano (Gio) Albertazzi", "title": "CEO", "content": "Organic orders grew 20%.\nBacklog reached $9.5 billion."},
    {"speaker": "Craig Chamberlin", "title": "CFO", "content": "Net sales were $2,640 million."},
    {"speaker": "Operator", "title": "Operator", "content": "Our first question comes from Amit Daryanani with Evercore."},
    {"speaker": "Amit Daryanani", "title": "Analyst", "content": "Can you talk about liquid cooling capacity?"},
    {"speaker": "Giordano (Gio) Albertazzi", "title": "CEO", "content": "Capacity is ramping. We think tariffs are manageable."},
    {"speaker": "Operator", "title": "Operator", "content": "Next question comes from Andrew Obin with Bank of America."},
    {"speaker": "Andrew Obin", "title": "Analyst", "content": "What about EMEA?"},
    {"speaker": "Craig Chamberlin", "title": "CFO", "content": "EMEA is stabilising."},
]


class Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload, text

    def json(self):
        return self._payload


def av_get(payload, status=200):
    def get(url, params=None, headers=None, timeout=None):
        assert params["function"] == "EARNINGS_CALL_TRANSCRIPT"
        return Resp(status, payload)
    return get


# ---------- rendering → the existing parser ----------

def test_rendered_transcript_segments_into_roles_and_qa():
    text = fet.render_transcript("VRT", "2026Q1", AV_TURNS, "Vertiv Holdings Co")
    seg = er.segment_transcript(text)
    roles = {s["speaker"]: s["role"] for s in seg["segments"]}
    assert roles["Giordano Albertazzi"] == "management" and roles["Craig Chamberlin"] == "management"
    assert roles["Lynne Maxeiner"] == "management"
    assert roles["Amit Daryanani"] == "analyst" and roles["Operator"] == "operator"
    assert seg["qa_detected"] is True
    assert [s["section"] for s in seg["segments"]][:3] == ["prepared"] * 3
    assert all(s["section"] == "qa" for s in seg["segments"][3:])
    assert len(seg["qa_pairs"]) == 2
    assert "Backlog reached $9.5 billion." in seg["segments"][1]["text"]
    assert len(seg["segments"]) == len(AV_TURNS)


def test_clean_name_drops_nicknames_and_fixes_case():
    assert fet.clean_name("Giordano (Gio) Albertazzi") == "Giordano Albertazzi"
    assert fet.clean_name("john de souza") == "John De Souza"


# ---------- fetch ----------

def test_fetch_writes_inbox_file_and_sidecar(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "k")
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path,
                               get=av_get({"symbol": "VRT", "quarter": "2026Q1", "transcript": AV_TURNS}))
    assert res["fetch_success"] is True and res["turns"] == len(AV_TURNS)
    path = er.inbox_dir("VRT", tmp_path) / "VRT_2026Q1.md"
    assert path.exists() and er.parse_filename(path.name) == ("VRT", "2026Q1", ".md")
    side = json.loads((fet.sources_dir("VRT", tmp_path) / "VRT_2026Q1.transcript.json").read_text())
    assert side["provider"] == "alphavantage" and len(side["sha256"]) == 64
    assert er.scan_inbox("VRT", tmp_path)[1] == []  # sidecar does not pollute the inbox


def test_missing_key_degrades(tmp_path, monkeypatch):
    monkeypatch.delenv("ALPHAVANTAGE_API_KEY", raising=False)
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=av_get({}))
    assert res["fetch_success"] is False and "ALPHAVANTAGE_API_KEY" in res["error"]
    assert not er.inbox_dir("VRT", tmp_path).exists() or not any(er.inbox_dir("VRT", tmp_path).iterdir())


def test_rate_limit_and_empty_transcript_degrade(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "k")
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=av_get({"Information": "25 requests per day"}))
    assert res["fetch_success"] is False and "25 requests" in res["error"]
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=av_get({"symbol": "VRT", "transcript": []}))
    assert res["fetch_success"] is False and "empty" in res["error"]
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=av_get({}, status=500))
    assert res["fetch_success"] is False


def test_existing_file_skipped_without_force(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "k")
    inbox = er.inbox_dir("VRT", tmp_path)
    inbox.mkdir(parents=True)
    (inbox / "VRT_2026Q1.pdf").write_text("user supplied")

    def explode(*a, **k):
        raise AssertionError("should not call the API")
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=explode)
    assert res["fetch_success"] is True and res["skipped"] is True
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, force=True,
                               get=av_get({"symbol": "VRT", "transcript": AV_TURNS}))
    assert res["fetch_success"] is True and not res.get("skipped")


def test_fmp_inline_transcript_parses(tmp_path, monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "k")
    content = ("Operator: Welcome to the call.\nLynne Maxeiner: Thank you.\nGiordano Albertazzi: Orders grew 20%.\n"
               "Operator: Our first question comes from Amit Daryanani.\nAmit Daryanani: Capacity?\n"
               "Giordano Albertazzi: Ramping.")

    def get(url, params=None, headers=None, timeout=None):
        return Resp(200, [{"symbol": "VRT", "period": "Q1", "year": 2026, "content": content}])
    res = fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, provider="fmp", get=get)
    assert res["fetch_success"] is True
    seg = er.segment_transcript((er.inbox_dir("VRT", tmp_path) / "VRT_2026Q1.md").read_text())
    assert seg["qa_detected"] and {s["role"] for s in seg["segments"]} == {"operator", "management", "analyst"}


# ---------- EDGAR ----------

def filing(acc, filed, items):
    return {"accession": acc, "filed": date.fromisoformat(filed), "items": items, "primary_document": "x.htm"}


FILINGS = [  # newest first, like EDGAR
    filing("A-5", "2026-10-28", "2.02,7.01,9.01"),
    filing("A-4", "2026-10-26", "7.01,9.01"),
    filing("A-3", "2026-07-29", "2.02,7.01,9.01"),
    filing("A-2", "2026-04-27", "7.01,9.01"),
    filing("A-1", "2026-04-22", "2.02,7.01,9.01"),
]


def test_quarter_end_and_results_filing():
    assert _edgar.quarter_end("2026Q1") == date(2026, 3, 31)
    assert _edgar.quarter_end("2026Q4") == date(2026, 12, 31)
    assert _edgar.quarter_end("2026Q1", fiscal_year_end_month=6) == date(2025, 9, 30)
    assert _edgar.results_filing(FILINGS, "2026Q1")["accession"] == "A-1"
    assert _edgar.results_filing(FILINGS, "2026Q3")["accession"] == "A-5"
    assert _edgar.results_filing(FILINGS, "2026Q4") is None


def edgar_get(pages):
    def get(url, headers=None, timeout=None):
        for key, val in pages.items():
            if url.endswith(key):
                return Resp(200, val, val if isinstance(val, str) else "")
        return Resp(404)
    return get


def test_announced_date_found_only_after_latest_results():
    pages = {"/A6/index.json": {"directory": {"item": [{"name": "exhibit991vrt.htm"}]}},
             "/A6/exhibit991vrt.htm": "<p>Vertiv Announces Date of Fourth Quarter and Full Year 2026 Earnings</p>"
                                       "<p>results on Wednesday, February 10, 2027 before the market opens</p>"}
    filings = [filing("A-6", "2027-01-20", "7.01,9.01")] + FILINGS
    got = _edgar.announced_earnings_date(1, get=edgar_get(pages), filings=filings)
    assert got["date"] == "2027-02-10" and got["url"].endswith("exhibit991vrt.htm")
    # nothing filed since the Q3 release mentions a date
    pages_none = {"/A4/index.json": {"directory": {"item": [{"name": "ex99-1.htm"}]}},
                  "/A4/ex99-1.htm": "<p>Vertiv to present at a conference</p>"}
    assert _edgar.announced_earnings_date(1, get=edgar_get(pages_none), filings=FILINGS) is None


# ---------- next earnings ----------

def test_next_earnings_estimated_confirmed_and_failure():
    dates = [date(2026, 10, 28), date(2027, 2, 10)]
    est = ingest.next_earnings("VRT", today=date(2026, 10, 29), dates=lambda s: dates, announced=lambda s: None)
    assert est == {"date": "2027-02-10", "status": "estimated", "source": "Yahoo Finance", "url": None}
    conf = ingest.next_earnings("VRT", today=date(2026, 10, 29), dates=lambda s: dates,
                                announced=lambda s: {"date": "2027-02-11", "url": "https://sec.gov/x", "filed": "2027-01-20"})
    assert conf["date"] == "2027-02-11" and conf["status"] == "confirmed" and conf["url"] == "https://sec.gov/x"

    def boom(s):
        raise RuntimeError("yahoo down")
    assert ingest.next_earnings("VRT", today=date(2026, 10, 29), dates=boom, announced=lambda s: None) is None
    assert ingest.next_earnings("VRT", today=date(2027, 3, 1), dates=lambda s: dates, announced=lambda s: None) is None


# ---------- dashboard label + sources ----------

def test_next_call_label_states():
    import generate_ai_capital_dashboard as gen
    assert gen.build_next_call({"fetch_success": True}) == ""  # older data file: no line at all
    assert "date unavailable" in gen.build_next_call({"next_earnings": None})
    est = gen.build_next_call({"next_earnings": {"date": "2027-02-10", "status": "estimated",
                                                 "source": "Yahoo Finance", "url": None}})
    assert "Wed 10 Feb 2027" in est and "estimated" in est and "unconfirmed" in est
    conf = gen.build_next_call({"next_earnings": {"date": "2027-02-10", "status": "confirmed",
                                                  "source": "company 8-K (SEC EDGAR)", "url": "https://sec.gov/x"}})
    assert 'class="badge confirmed"' in conf and 'href="https://sec.gov/x"' in conf


def test_earnings_sources_table_lists_quarters(tmp_path, monkeypatch):
    import generate_ai_capital_dashboard as gen
    monkeypatch.setenv("ALPHAVANTAGE_API_KEY", "k")
    fet.fetch_transcript("VRT", "2026Q1", root=tmp_path, get=av_get({"symbol": "VRT", "transcript": AV_TURNS}))
    html = gen._earn_sources({"sources": fet.load_sources("VRT", tmp_path)})
    assert "2026Q1" in html and "alphavantage API" in html and "not fetched" in html
    assert gen._earn_sources({"sources": {}}) == ""
