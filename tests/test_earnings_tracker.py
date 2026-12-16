import json
import os
import sys

import jsonschema
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _earnings as er
import earnings_tracker as et
from _earnings_fixtures import SA_STYLE, extraction, match_body
from _rag_fakes import FakeClient, FakeEmbedder


def _drop(root, quarter, text=SA_STYLE):
    inbox = er.inbox_dir("VRT", root)
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"VRT_{quarter}.txt").write_text(text.replace("first quarter 2026", f"quarter {quarter}"))
    return er.ingest_quarter("VRT", quarter, root)


def _extracted(root, quarter, **kw):
    _drop(root, quarter)
    return et.extract_quarter("VRT", quarter, root, client=FakeClient([json.dumps(extraction(quarter, **kw))]))


def test_fixture_extraction_matches_schema():
    _, schema, _ = et.load_template("extract")
    jsonschema.validate(extraction("2026Q1"), schema)


def test_templates_have_placeholders_with_untrusted_text_last():
    p, _, v = et.load_template("extract")
    for ph in ("{{TICKER}}", "{{COMPANY}}", "{{QUARTER}}", "{{QA_PAIRS}}", "{{KPI_HINTS}}", "{{SCHEMA}}", "{{TRANSCRIPT}}"):
        assert ph in p
    assert p.index("{{TRANSCRIPT}}") > p.index("{{SCHEMA}}") and len(v) == 12
    m, _, _ = et.load_template("match")
    assert m.index("{{PAIRS}}") > m.index("{{SCHEMA}}")


def test_extract_prompt_lists_segments_and_questions(tmp_path):
    t = _drop(tmp_path, "2026Q1", SA_STYLE.replace("We don't break that out.", "We don't break out {{SCHEMA}}."))
    prompt, schema, _ = et.load_template("extract")
    out = et.build_extract_prompt(prompt, schema, "VRT", "2026Q1", t, er.load_config())
    assert "[2026Q1:S3] (prepared remarks) Giordano Albertazzi — management" in out
    assert "Q2 — Andrew Obin, question 2026Q1:S9, answered in 2026Q1:S10" in out
    assert "We don't break out {{SCHEMA}}." in out and "{{TRANSCRIPT}}" not in out and "Vertiv Holdings Co" in out


def test_extract_ok_verifies_quotes(tmp_path):
    _drop(tmp_path, "2026Q1")
    client = FakeClient([json.dumps(extraction("2026Q1", bad_quote=True))])
    env = et.extract_quarter("VRT", "2026Q1", tmp_path, client=client, model="claude-sonnet-5-5")
    assert env["status"] == "ok" and env["model"] == "claude-sonnet-5-5" and client.calls[0]["model"] == "claude-sonnet-5-5"
    assert env["extraction"]["metrics"][0]["verified"] is False and any("not found" in w for w in env["warnings"])
    assert et.load_extraction("VRT", "2026Q1", tmp_path)["status"] == "ok"


def test_extract_skips_unchanged_and_force_rebuilds(tmp_path):
    _extracted(tmp_path, "2026Q1")
    client = FakeClient([])
    assert et.extract_quarter("VRT", "2026Q1", tmp_path, client=client)["status"] == "ok" and client.calls == []
    client = FakeClient([json.dumps(extraction("2026Q1"))])
    et.extract_quarter("VRT", "2026Q1", tmp_path, client=client, force=True)
    assert len(client.calls) == 1


def test_extract_needs_ingested_transcript(tmp_path):
    env = et.extract_quarter("VRT", "2026Q1", tmp_path, client=FakeClient([]))
    assert env["status"] == "pending" and "ingest" in env["error"]


def test_extract_missing_key_pending_and_bad_output_failed(tmp_path, monkeypatch):
    _drop(tmp_path, "2026Q1")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(et.synth, "_load_env", lambda: None)
    assert et.extract_quarter("VRT", "2026Q1", tmp_path)["status"] == "pending"
    env = et.extract_quarter("VRT", "2026Q1", tmp_path, client=FakeClient(["nope", "still nope"]))
    assert env["status"] == "failed" and env["raw_output"] == "still nope"


def test_wrong_quarter_in_output_is_corrected_with_warning(tmp_path):
    _drop(tmp_path, "2026Q1")
    body = extraction("2026Q1")
    body["quarter"] = "2025Q4"
    env = et.extract_quarter("VRT", "2026Q1", tmp_path, client=FakeClient([json.dumps(body)]))
    assert env["extraction"]["quarter"] == "2026Q1" and any("quarter" in w for w in env["warnings"])


def test_match_first_quarter_needs_no_call(tmp_path):
    _extracted(tmp_path, "2025Q4")
    client = FakeClient([])
    env = et.match_quarter("VRT", "2025Q4", tmp_path, client=client, embedder=FakeEmbedder())
    assert env["status"] == "no_candidates" and client.calls == []


def test_match_calls_with_candidates_and_drops_unlisted_ids(tmp_path):
    _extracted(tmp_path, "2025Q4")
    et.match_quarter("VRT", "2025Q4", tmp_path, client=FakeClient([]), embedder=FakeEmbedder())
    _extracted(tmp_path, "2026Q1")
    client = FakeClient([match_body([{"new_id": "C1", "record_id": "VRT-2025Q4-C1", "confidence": 0.9,
                                      "reason": "same plant"}])])
    env = et.match_quarter("VRT", "2026Q1", tmp_path, client=client, embedder=FakeEmbedder())
    assert env["status"] == "ok" and env["decisions"]["C1"]["record_id"] == "VRT-2025Q4-C1"
    assert "VRT-2025Q4-C1" in client.calls[0]["messages"][0]["content"]
    bad = FakeClient([match_body([{"new_id": "C1", "record_id": "VRT-1999Q1-C9", "confidence": 0.9, "reason": "x"}])])
    env = et.match_quarter("VRT", "2026Q1", tmp_path, client=bad, embedder=FakeEmbedder(), force=True)
    assert env["decisions"]["C1"]["record_id"] is None and env["warnings"]


def test_report_with_one_quarter_degrades(tmp_path):
    _extracted(tmp_path, "2026Q1")
    rep = et.build_report("VRT", tmp_path)
    assert rep["latest"] == "2026Q1" and rep["metrics"][0]["note"] == "no prior quarter to compare"
    assert rep["guidance"][0]["verdict"] == "initiated" and rep["commitments"][0]["status"] == "new"
    assert rep["tone_series"][0]["quarter"] == "2026Q1" and rep["evidence"]["2026Q1:S4"]["title"].startswith("VRT 2026Q1")


def test_report_two_quarters_and_review_flow(tmp_path):
    _extracted(tmp_path, "2025Q4", guide=(9000, 9400))
    et.match_quarter("VRT", "2025Q4", tmp_path, client=FakeClient([]), embedder=FakeEmbedder())
    _extracted(tmp_path, "2026Q1", guide=(9600, 9800))
    et.match_quarter("VRT", "2026Q1", tmp_path, embedder=FakeEmbedder(), client=FakeClient(
        [match_body([{"new_id": "C1", "record_id": "VRT-2025Q4-C1", "confidence": 0.6, "reason": "maybe"}])]))
    rep = et.build_report("VRT", tmp_path)
    assert rep["guidance"][0]["verdict"] == "raised" and rep["pending_reviews"] == 1
    assert et.main(["review", "--ticker", "VRT", "--merge", "2026Q1:C1"], root=tmp_path) == 0
    rep = et.build_report("VRT", tmp_path)
    assert rep["pending_reviews"] == 0 and len(rep["commitments"]) == 1
    assert rep["commitments"][0]["status"] == "reiterated"


def test_report_empty_ticker(tmp_path):
    rep = et.build_report("VRT", tmp_path)
    assert rep["quarters"] == [] and rep["latest"] is None and rep["commitments"] == []


def test_cli_paid_steps_need_yes_and_dry_run_estimates(tmp_path, capsys, monkeypatch):
    _drop(tmp_path, "2026Q1")
    monkeypatch.setattr(et, "extract_quarter", lambda *a, **k: pytest.fail("must not call"))
    assert et.main(["extract", "--ticker", "VRT"], root=tmp_path) == 2
    assert "--yes" in capsys.readouterr().out
    assert et.main(["extract", "--ticker", "VRT", "--dry-run"], root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "2026Q1" in out and "$" in out and "No Claude call made" in out


def test_cli_status_and_ingest_are_free(tmp_path, capsys):
    inbox = er.inbox_dir("VRT", tmp_path)
    inbox.mkdir(parents=True)
    (inbox / "VRT_2026Q1.txt").write_text(SA_STYLE)
    (inbox / "bad name.pdf").write_text("x")
    assert et.main(["ingest", "--ticker", "VRT"], root=tmp_path) == 0
    assert et.main(["status", "--ticker", "VRT"], root=tmp_path) == 0
    out = capsys.readouterr().out
    assert "2026Q1" in out and "bad name.pdf" in out and "11 turns" in out
