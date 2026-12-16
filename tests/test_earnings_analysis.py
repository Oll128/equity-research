import copy
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _earnings as er
import _earnings_analysis as ea
from _earnings_fixtures import SA_STYLE, extraction
from _rag_fakes import FakeEmbedder

CFG = er.load_config()
T1 = er.segment_transcript(SA_STYLE)


def _tr(quarter):
    """The same transcript, cited under another quarter's ids."""
    return dict(copy.deepcopy(T1), quarter=quarter)


# ---------- quote verification ----------

def test_verify_quotes_marks_items_and_warns():
    ex = extraction("2026Q1", bad_quote=True)
    warnings = ea.verify_quotes(ex, T1, "2026Q1")
    rev = next(m for m in ex["metrics"] if m["metric"] == "revenue")
    margin = next(m for m in ex["metrics"] if m["metric"] == "adj_operating_margin")
    assert rev["verified"] is False and margin["verified"] is True
    assert ex["guidance"][0]["verified"] and ex["commitments"][0]["verified"] and ex["qa"][1]["verified"]
    assert any("Net sales" in w and "not found" in w for w in warnings)


def test_verify_quotes_flags_number_missing_from_quote_and_bad_ref():
    ex = extraction("2026Q1")
    ex["metrics"][1]["value"] = 21.5                 # quote says 20.0%
    ex["kpis"][0]["ref"] = "2026Q1:S99"
    warnings = ea.verify_quotes(ex, T1, "2026Q1")
    assert ex["metrics"][1]["verified"] is False and ex["kpis"][0]["verified"] is False
    assert any("21.5" in w for w in warnings) and any("S99" in w for w in warnings)


def test_number_matching_tolerates_formatting():
    assert ea.number_in_text(2000, "Net sales were $2,000 million")
    assert ea.number_in_text(8.0, "backlog reached $8.0 billion") and ea.number_in_text(8, "$8.0 billion")
    assert ea.number_in_text(2.3, "sales of $2.3 billion") and not ea.number_in_text(2.4, "$2.3 billion")


# ---------- units + diff ----------

def test_to_base_units():
    assert ea.to_base(8.0, "USD_bn") == (8000.0, "USD_m") and ea.to_base(20.0, "pct") == (20.0, "pct")


def test_metric_changes_qoq_and_yoy_in_python():
    quarters = [("2025Q1", extraction("2025Q1", rev=1600, margin=17.0, backlog_bn=6.0)),
                ("2025Q4", extraction("2025Q4", rev=1900, margin=19.5, backlog_bn=7.5)),
                ("2026Q1", extraction("2026Q1", rev=2000, margin=20.0, backlog_bn=8.0))]
    rows = {r["key"]: r for r in ea.metric_changes(quarters)}
    rev = rows["metric:revenue"]
    assert rev["latest"] == 2000 and rev["prior"] == 1900 and rev["prior_quarter"] == "2025Q4"
    assert round(rev["qoq_pct"], 2) == 5.26 and round(rev["yoy_pct"], 1) == 25.0
    m = rows["metric:adj_operating_margin"]
    assert m["qoq_pp"] == 0.5 and m["qoq_pct"] is None and m["yoy_pp"] == 3.0
    assert rows["metric:backlog"]["latest"] == 8000.0 and rows["metric:backlog"]["unit"] == "USD_m"
    assert rows["kpi:organic orders growth"]["prior"] == 20.0


def test_metric_changes_without_prior_quarter():
    rows = ea.metric_changes([("2026Q1", extraction("2026Q1"))])
    assert all(r["prior"] is None and r["qoq_pct"] is None for r in rows)
    # prior quarter missing from the loaded set (2025Q4 absent) → not compared against 2025Q3
    rows = ea.metric_changes([("2025Q3", extraction("2025Q3")), ("2026Q1", extraction("2026Q1"))])
    assert all(r["prior"] is None for r in rows) and rows[0]["note"] == "2025Q4 not loaded"


def test_missing_kpis():
    prior = extraction("2025Q4", kpis=(("organic orders growth", 18.0, "pct"), ("book-to-bill", 1.4, "ratio")))
    latest = extraction("2026Q1")
    latest["metrics"] = [m for m in latest["metrics"] if m["metric"] != "backlog"]
    missing = ea.missing_kpis([("2025Q4", prior), ("2026Q1", latest)])
    assert {m["label"] for m in missing} == {"Backlog", "book-to-bill"}
    assert missing[0]["last_quarter"] == "2025Q4"


# ---------- guidance ----------

def test_guidance_verdicts():
    q = [("2025Q4", extraction("2025Q4", guide=(9000, 9400))),
         ("2026Q1", extraction("2026Q1", guide=(9600, 9800)))]
    g = ea.guidance_changes(q, CFG)
    assert g[0]["verdict"] == "raised" and g[0]["prior_mid"] == 9200 and g[0]["mid"] == 9700
    assert round(g[0]["mid_change_pct"], 2) == 5.43
    q[1] = ("2026Q1", extraction("2026Q1", guide=(9100, 9300)))
    g = ea.guidance_changes(q, CFG)
    assert g[0]["verdict"] == "maintained" and g[0]["note"] == "narrowed"
    q[1] = ("2026Q1", extraction("2026Q1", guide=(8500, 8800)))
    assert ea.guidance_changes(q, CFG)[0]["verdict"] == "cut"


def test_guidance_initiated_and_not_repeated():
    g = ea.guidance_changes([("2026Q1", extraction("2026Q1"))], CFG)
    assert g[0]["verdict"] == "initiated"
    g = ea.guidance_changes([("2025Q4", extraction("2025Q4")), ("2026Q1", extraction("2026Q1", guide=None))], CFG)
    assert g[0]["verdict"] == "not repeated" and g[0]["period"] == "FY2026"
    # period already over → not flagged
    old = extraction("2025Q3")
    old["guidance"][0]["period"] = "FY2025"
    g = ea.guidance_changes([("2025Q3", old), ("2026Q1", extraction("2026Q1", guide=None))], CFG)
    assert g == []


def test_period_end():
    assert ea.period_end("FY2026") == "2026Q4" and ea.period_end("2026Q3") == "2026Q3"


# ---------- tone ----------

def test_tone_counts_split_by_section():
    tone = ea.tone(T1, extraction("2026Q1"), CFG)
    assert tone["prepared"]["hedge"] >= 1 and tone["qa"]["hedge"] >= 2      # "may"; "think", "too early"
    assert tone["prepared"]["caution"] >= 1                                   # "volatility"
    assert tone["questions"] == 2 and tone["deflected"] == 1 and tone["partial"] == 1
    assert tone["deflections"][0]["quote"] == "We don't break that out." and tone["deflections"][0]["analyst"] == "Andrew Obin"
    assert tone["topics"]["Liquid cooling"] >= 2 and tone["topics"]["Tariffs & trade"] >= 1
    assert round(tone["qa"]["hedge_per_k"], 1) == round(1000 * tone["qa"]["hedge"] / tone["qa"]["words"], 1)
    assert tone["hedge_quotes"] and tone["hedge_quotes"][0]["ref"].startswith("2026Q1:S")


def test_closing_remarks_not_counted_as_questions():
    """An analyst's sign-off ("Got it. Thank you.") is not a question and must not count as a dodged answer."""
    tr = copy.deepcopy(T1)
    sid = "S999"
    tr["segments"].append({"id": sid, "speaker": "Andrew Obin", "title": "", "role": "analyst", "section": "qa",
                           "text": "Got it. Thank you.", "words": 4})
    tr["qa_pairs"].append({"id": "Q3", "analyst": "Andrew Obin", "question_seg": sid, "answer_segs": []})
    ex = extraction("2026Q1")
    ex["qa"].append({"question_id": "Q3", "answer_quality": "deflected", "topic": "Follow-up acknowledgement",
                     "quote": "Got it. Thank you.", "ref": sid})
    tone = ea.tone(tr, ex, CFG)
    assert tone["questions"] == 2 and tone["deflected"] == 1 and tone["partial"] == 1 and tone["closing_remarks"] == 1
    assert all(d["question_id"] != "Q3" for d in tone["deflections"])


def test_is_closing_remark():
    assert ea.is_closing_remark("Understood. Thank you, Giordano.")
    assert ea.is_closing_remark("Great. Thank you for those kind words. I appreciate all the support from the team.")
    assert not ea.is_closing_remark("Talking about orders, what's in the backlog right now, the growth?")
    assert not ea.is_closing_remark(" ".join(["word"] * 26))  # long turn with no "?" is still a question


def test_lexicon_is_word_bounded():
    assert ea.count_terms("Mayday may maybe MAY", ["may"]) == 2
    assert ea.count_terms("we think so; I think", ["we think", "i think"]) == 2


def test_dropped_topics():
    series = [("2025Q2", {"M&A": 3, "Pricing": 2}), ("2025Q3", {"M&A": 2, "Pricing": 0}),
              ("2025Q4", {"M&A": 4, "Pricing": 3}), ("2026Q1", {"M&A": 0, "Pricing": 1})]
    dropped = ea.dropped_topics(series, CFG)
    assert [d["topic"] for d in dropped] == ["M&A"] and dropped[0]["prior_counts"] == [3, 2, 4]


# ---------- commitments ----------

def _c(cid, project, statement, progress="new", target="2026Q4", ref="S3"):
    return {"id": cid, "project": project, "category": "capacity", "statement": statement,
            "target_period": None, "target_quarter": target, "progress": progress,
            "quote": statement, "ref": ref}


def test_replay_statuses_new_reiterated_delayed_delivered_silent():
    q1 = extraction("2025Q4", commitments=[_c("C1", "Pelzer plant", "Pelzer plant online 2H26"),
                                           _c("C2", "Thermal acquisition", "Close the acquisition by Q2", target="2026Q2")])
    q2 = extraction("2026Q1", commitments=[_c("C1", "Pelzer facility", "Pelzer now 1H27", progress="on_track",
                                              target="2027Q2")])
    q3 = extraction("2026Q2", commitments=[_c("C1", "Pelzer", "Pelzer shipping", progress="delivered", target="2027Q2")])
    matches = {"2026Q1": {"C1": {"record_id": "VRT-2025Q4-C1", "confidence": 0.92, "reason": "same plant"}},
               "2026Q2": {"C1": {"record_id": "VRT-2025Q4-C1", "confidence": 0.95, "reason": "same"}}}
    recs = {r["record_id"]: r for r in ea.replay_commitments("VRT", [("2025Q4", q1), ("2026Q1", q2), ("2026Q2", q3)],
                                                               matches, {}, CFG)}
    pelzer, deal = recs["VRT-2025Q4-C1"], recs["VRT-2025Q4-C2"]
    assert [h["status"] for h in pelzer["history"]] == ["new", "delayed", "delivered"]
    assert pelzer["status"] == "delivered" and pelzer["target_quarter"] == "2027Q2"
    assert deal["status"] == "went-silent" and deal["silent_since"] == "2026Q1" and deal["overdue"]
    assert deal["last_mentioned"] == "2025Q4"


def test_replay_review_band_and_user_decisions():
    q1 = extraction("2025Q4", commitments=[_c("C1", "Pelzer plant", "Pelzer plant online 2H26")])
    q2 = extraction("2026Q1", commitments=[_c("C1", "South Carolina site", "SC site ramping", progress="on_track")])
    matches = {"2026Q1": {"C1": {"record_id": "VRT-2025Q4-C1", "confidence": 0.65, "reason": "maybe same site"}}}
    quarters = [("2025Q4", q1), ("2026Q1", q2)]
    recs = {r["record_id"]: r for r in ea.replay_commitments("VRT", quarters, matches, {}, CFG)}
    assert set(recs) == {"VRT-2025Q4-C1", "VRT-2026Q1-C1"}
    review = recs["VRT-2026Q1-C1"]["review"]
    assert review["proposed_record"] == "VRT-2025Q4-C1" and review["key"] == "2026Q1:C1"
    assert recs["VRT-2025Q4-C1"]["status"] == "new"  # not "went-silent" while the match awaits review
    # user merges it
    recs = {r["record_id"]: r for r in ea.replay_commitments("VRT", quarters, matches, {"2026Q1:C1": "merge"}, CFG)}
    assert set(recs) == {"VRT-2025Q4-C1"} and recs["VRT-2025Q4-C1"]["status"] == "reiterated"
    # user keeps them separate → no review flag, original goes silent
    recs = {r["record_id"]: r for r in ea.replay_commitments("VRT", quarters, matches, {"2026Q1:C1": "separate"}, CFG)}
    assert recs["VRT-2026Q1-C1"]["review"] is None and recs["VRT-2025Q4-C1"]["status"] == "went-silent"


def test_user_links_commitment_to_a_named_record():
    """The model said 'different' (e.g. a transcript misspelled the deal name); the user links it explicitly."""
    q1 = extraction("2026Q1", commitments=[_c("C2", "Thermal Key acquisition", "close in a few months", target="2026Q3")])
    q2 = extraction("2026Q2", commitments=[_c("C5", "Thermo King acquisition", "closed", progress="delivered", target=None)])
    matches = {"2026Q2": {"C5": {"record_id": None, "confidence": 0.1, "reason": "different deal"}}}
    quarters = [("2026Q1", q1), ("2026Q2", q2)]
    recs = {r["record_id"]: r for r in ea.replay_commitments("VRT", quarters, matches, {}, CFG)}
    assert recs["VRT-2026Q1-C2"]["status"] == "went-silent"
    recs = {r["record_id"]: r for r in ea.replay_commitments(
        "VRT", quarters, matches, {"2026Q2:C5": "merge:VRT-2026Q1-C2"}, CFG)}
    assert set(recs) == {"VRT-2026Q1-C2"} and recs["VRT-2026Q1-C2"]["status"] == "delivered"
    assert recs["VRT-2026Q1-C2"]["history"][-1]["match_confidence"] is None  # user's call, not the model's
    # a link to a record that doesn't exist is ignored
    recs = ea.replay_commitments("VRT", quarters, matches, {"2026Q2:C5": "merge:VRT-9999Q1-C9"}, CFG)
    assert len(recs) == 2


def test_low_confidence_or_unknown_record_is_new():
    q1 = extraction("2025Q4", commitments=[_c("C1", "Pelzer plant", "x")])
    q2 = extraction("2026Q1", commitments=[_c("C1", "Other", "y"), _c("C2", "Ghost", "z")])
    matches = {"2026Q1": {"C1": {"record_id": "VRT-2025Q4-C1", "confidence": 0.3, "reason": ""},
                          "C2": {"record_id": "VRT-9999Q1-C9", "confidence": 0.99, "reason": "invented"}}}
    recs = ea.replay_commitments("VRT", [("2025Q4", q1), ("2026Q1", q2)], matches, {}, CFG)
    assert len(recs) == 3 and all(r["review"] is None for r in recs)


def test_commitment_candidates_use_hybrid_retrieval():
    q1 = extraction("2025Q4", commitments=[_c("C1", "Pelzer liquid cooling plant", "Pelzer liquid cooling plant online"),
                                           _c("C2", "Thermal acquisition", "close thermal acquisition"),
                                           _c("C3", "Buyback", "repurchase shares")])
    records = ea.replay_commitments("VRT", [("2025Q4", q1)], {}, {}, CFG)
    new = [_c("N1", "Pelzer facility", "liquid cooling plant at Pelzer ramping")]
    cands = ea.commitment_candidates(new, records, FakeEmbedder(), k=2)
    assert cands["N1"][0]["record_id"] == "VRT-2025Q4-C1" and len(cands["N1"]) == 2
    assert ea.commitment_candidates(new, [], FakeEmbedder(), k=2) == {"N1": []}
