import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _cooling_snapshots as snap  # noqa: E402
import run_cooling_weekly as weekly  # noqa: E402


def fig(value, period, forecast=False, segment="Thermal"):
    return {"label": "g", "segment": segment, "measure": "growth_yoy", "unit": "%", "value": value,
            "period": period, "is_forecast": forecast, "refs": ["D1:c1"]}


def test_quarter_pairs_need_consecutive_actual_quarters():
    pairs = snap.figure_quarter_pairs([fig(50, "1Q 2026"), fig(40, "2Q 2026"), fig(20, "2Q 2027", True),
                                       fig(9, "4Q 2025", segment="DLC"), fig(7, "2Q 2026", segment="DLC")])
    assert len(pairs) == 1 and pairs[0]["change"] == -10 and pairs[0]["prior"]["period"] == "1Q 2026"


def test_baseline_prefers_a_full_quarter_else_oldest():
    snaps = [{"date": "2026-08-31"}, {"date": "2026-09-14"}, {"date": "2026-12-01"}]
    assert snap.baseline(snaps, date(2026, 12, 9)) == (snaps[0], True)  # cutoff is 2026-09-09
    assert snap.baseline(snaps[1:], date(2026, 12, 9)) == (snaps[1], False)
    assert snap.baseline(snaps[2:], date(2026, 12, 9)) == (snaps[2], False)
    assert snap.baseline([], date(2026, 12, 9)) == (None, False)
    assert snap.baseline([{"date": "2026-12-09"}], date(2026, 12, 9)) == (None, False)  # today's own snapshot


def test_diff_flags_updated_new_dropped_and_confidence():
    base = {"market_figures": [fig(50, "1Q 2026"), fig(8, "2030", True, "DLC")], "layers": {"2": {"confidence": "low"}},
            "tickers": {"VRT": {"price": 100, "metrics": {"roic": 0.2}, "quarters": [{"date": "2026-06-30"}]}}}
    cur = {"market_figures": [fig(40, "2Q 2026"), fig(3, "2026", segment="Immersion")],
           "layers": {"2": {"confidence": "medium"}},
           "tickers": {"VRT": {"price": 110, "metrics": {"roic": 0.25}, "quarters": [{"date": "2026-09-30"}]}}}
    d = snap.diff_snapshots(cur, base)
    assert sorted(x["status"] for x in d["figures"]) == ["dropped", "new", "updated"]
    assert d["layers"] == [{"layer": 2, "then": "low", "now": "medium"}]
    t = d["tickers"][0]
    assert round(t["price_change"], 4) == 0.1 and round(t["roic_change"], 4) == 0.05 and t["new_quarter"]


def test_quarter_compare(monkeypatch):
    qs = [{"date": f"2025-{m}", "revenue": r, "gross_margin": 0.3, "operating_margin": om}
          for m, r, om in (("09-30", 100, .10), ("12-31", 110, .11), ("03-31", 105, .10), ("06-30", 120, .12))]
    qs.append({"date": "2026-09-30", "revenue": 150, "gross_margin": 0.32, "operating_margin": .15})
    monkeypatch.setattr(snap, "quarters", lambda s: qs)
    q = snap.quarter_compare({})
    assert round(q["revenue_qoq"], 4) == 0.25 and round(q["revenue_yoy"], 4) == 0.5
    assert round(q["operating_margin_change"], 4) == 0.03 and snap.quarter_label(q["latest"]) == "Sep 2026 qtr"


def test_snapshot_round_trip(tmp_path):
    s = {"date": "2026-12-09", "tickers": {}, "layers": {}, "market_figures": []}
    snap.save_snapshot(s, tmp_path)
    (tmp_path / "snapshots" / "cooling_2026-12-01.json").write_text("{broken")
    assert snap.load_snapshots(tmp_path) == [s]


def test_monthly_rebuild_rule():
    today = date(2026, 12, 9)
    ok = lambda built: {"status": "ok", "built_at": built}
    assert not weekly.should_rebuild("auto", ok("2026-12-09T11:08:10+00:00"), today)
    assert weekly.should_rebuild("auto", ok("2026-11-11T07:00:00+00:00"), today)   # 28 days
    assert weekly.should_rebuild("auto", None, today)
    assert weekly.should_rebuild("auto", {"status": "failed"}, today)
    assert not weekly.should_rebuild("never", None, today) and weekly.should_rebuild("always", ok("2026-12-09T00:00:00+00:00"), today)


def test_baseline_skips_snapshots_covering_too_few_names():
    early = {"date": "2026-08-01", "tickers": {"VRT": {}}}
    later = {"date": "2026-12-02", "tickers": {t: {} for t in ("VRT", "AAON", "TT", "JCI")}}
    got = snap.baseline([early, later], date(2026, 12, 9), tickers=["VRT", "AAON", "TT", "JCI"])
    assert got == (later, False)
