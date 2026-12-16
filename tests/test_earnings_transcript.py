import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _earnings as er
from _earnings_fixtures import MF_STYLE, SA_STYLE


def test_config_has_vrt_and_thresholds():
    cfg = er.load_config()
    assert "VRT" in cfg["tickers"] and cfg["thresholds"]["match_auto_merge"] == 0.8
    assert er.tickers()[0] == "VRT"


@pytest.mark.parametrize("name,expected", [
    ("VRT_2026Q2.pdf", ("VRT", "2026Q2", ".pdf")),
    ("vrt_2025Q4.TXT", None),            # extension must be lower case
    ("VRT_2025Q4.txt", ("VRT", "2025Q4", ".txt")),
    ("VRT_2025-Q4.pdf", None),
    ("VRT_2025Q5.pdf", None),
    ("notes.pdf", None),
])
def test_parse_filename(name, expected):
    assert er.parse_filename(name) == expected


def test_quarter_order_and_arithmetic():
    assert er.quarter_key("2025Q4") < er.quarter_key("2026Q1")
    assert er.prev_quarter("2026Q1") == "2025Q4" and er.year_ago("2026Q2") == "2025Q2"
    assert er.sort_quarters(["2026Q1", "2025Q3", "2025Q4"]) == ["2025Q3", "2025Q4", "2026Q1"]


def test_inbox_scan_reports_unrecognised_and_wrong_ticker(tmp_path):
    inbox = er.inbox_dir("VRT", tmp_path)
    inbox.mkdir(parents=True)
    for n in ("VRT_2026Q1.txt", "VRT_2025Q4.pdf", "random.pdf", "ETN_2026Q1.pdf"):
        (inbox / n).write_text("x")
    found, problems = er.scan_inbox("VRT", tmp_path)
    assert [f["quarter"] for f in found] == ["2025Q4", "2026Q1"]
    assert any("random.pdf" in p for p in problems) and any("ETN_2026Q1.pdf" in p for p in problems)


def test_segment_seeking_alpha_style():
    t = er.segment_transcript(SA_STYLE)
    segs = t["segments"]
    assert [s["id"] for s in segs][:4] == ["S1", "S2", "S3", "S4"]
    assert segs[0]["speaker"] == "Operator" and segs[0]["role"] == "operator"
    assert segs[2]["speaker"] == "Giordano Albertazzi" and segs[2]["role"] == "management"
    assert segs[2]["section"] == "prepared" and "backlog reached $8.0 billion" in segs[2]["text"]
    by_id = {s["id"]: s for s in segs}
    assert by_id["S6"]["speaker"] == "Amit Daryanani" and by_id["S6"]["role"] == "analyst"
    assert by_id["S6"]["section"] == "qa" and by_id["S10"]["text"] == "We don't break that out."
    assert t["participants"]["Andrew Obin"] == "analyst" and t["qa_detected"]


def test_qa_pairs_group_answers_under_each_question():
    t = er.segment_transcript(SA_STYLE)
    qa = t["qa_pairs"]
    assert [q["id"] for q in qa] == ["Q1", "Q2"]
    assert qa[0]["analyst"] == "Amit Daryanani" and qa[0]["question_seg"] == "S6" and qa[0]["answer_segs"] == ["S7"]
    assert qa[1]["answer_segs"] == ["S10"]


def test_segment_motley_fool_style_titles_and_roles():
    t = er.segment_transcript(MF_STYLE)
    segs = t["segments"]
    speakers = [(s["speaker"], s["role"], s["section"]) for s in segs]
    assert ("Giordano Albertazzi", "management", "prepared") in speakers
    assert ("Amit Daryanani", "analyst", "qa") in speakers
    assert segs[-1]["speaker"] == "Giordano Albertazzi" and segs[-1]["section"] == "qa"
    assert segs[1]["title"] == "Chief Executive Officer"


def test_no_speakers_degrades_to_one_unknown_segment():
    t = er.segment_transcript("Just a block of text with no speakers at all.\n\nAnother paragraph.")
    assert len(t["segments"]) == 1 and t["segments"][0]["role"] == "unknown"
    assert t["qa_pairs"] == [] and not t["qa_detected"] and t["warnings"]


def test_management_override_from_config():
    t = er.segment_transcript(MF_STYLE.replace("Amit Daryanani -- Evercore ISI -- Analyst", "Amit Daryanani"),
                              management=["Giordano Albertazzi", "David Fallon"])
    roles = {s["speaker"]: s["role"] for s in t["segments"]}
    assert roles["Amit Daryanani"] == "analyst" and roles["David Fallon"] == "management"


def test_read_transcript_text_and_docling(tmp_path):
    p = tmp_path / "VRT_2026Q1.txt"
    p.write_text(SA_STYLE)
    assert er.read_transcript_text(p).startswith("Vertiv Holdings")
    pdf = tmp_path / "VRT_2026Q1.pdf"
    pdf.write_bytes(b"%PDF fake")
    seen = []

    def parser(path, ocr=False):
        seen.append(path)
        return {"markdown": "## Operator\n\nHello **there**.\n\n## Giordano Albertazzi\n\nOrders grew.", "chunks": []}
    text = er.read_transcript_text(pdf, parser=parser)
    assert seen and "Operator" in text and "##" not in text and "**" not in text


def test_ingest_writes_transcript_json(tmp_path):
    inbox = er.inbox_dir("VRT", tmp_path)
    inbox.mkdir(parents=True)
    (inbox / "VRT_2026Q1.txt").write_text(SA_STYLE)
    out = er.ingest_quarter("VRT", "2026Q1", tmp_path)
    assert out["status"] == "ok" and out["quarter"] == "2026Q1" and len(out["segments"]) == 11
    assert er.load_transcript("VRT", "2026Q1", tmp_path)["source_sha256"] == out["source_sha256"]
    # unchanged file → reused, not re-parsed
    again = er.ingest_quarter("VRT", "2026Q1", tmp_path)
    assert again["ingested_at"] == out["ingested_at"]


def test_ingest_failure_is_recorded_not_raised(tmp_path):
    inbox = er.inbox_dir("VRT", tmp_path)
    inbox.mkdir(parents=True)
    (inbox / "VRT_2026Q1.pdf").write_bytes(b"%PDF")

    def broken(path, ocr=False):
        raise ValueError("encrypted")
    out = er.ingest_quarter("VRT", "2026Q1", tmp_path, parser=broken)
    assert out["status"] == "failed" and "encrypted" in out["error"]
