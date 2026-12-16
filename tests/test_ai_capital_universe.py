import json
import os

UNIVERSE = os.path.join(os.path.dirname(__file__), "..", "tools", "ai_capital_universe.json")


def load():
    with open(UNIVERSE, encoding="utf-8") as f:
        return json.load(f)


def test_sections_in_order():
    ids = [s["id"] for s in load()["sections"]]
    assert ids == ["data", "grp-supply", "sc-1", "sc-2", "sc-3", "sc-4", "grp-physical",
                   "layer-1", "layer-2", "layer-3", "layer-4", "outlook",
                   "grp-research", "x-analysts", "institutional", "investment"]


def test_research_sections_grouped_under_institutional_analysis():
    secs = load()["sections"]
    labels = {s["id"]: s["label"] for s in secs}
    assert labels["grp-research"] == "Institutional Analysis"
    # the bank section is renamed so it does not repeat its group's heading
    assert labels["institutional"] == "Bank Research"


def test_supply_chain_snapshot_one_layer_each_and_unique():
    sc = load()["supply_chain"]
    assert [l["number"] for l in sc["layers"]] == [1, 2, 3, 4]
    syms = [t["ticker"] for t in sc["tickers"]]
    assert len(syms) == 25 and len(set(syms)) == 25
    assert not set(syms) & {t["ticker"] for t in load()["tickers"]}
    for t in sc["tickers"]:
        assert t["layer"] in (1, 2, 3, 4) and t["layer"] not in t["also_layers"]


def test_layer_sections_point_at_real_layers():
    u = load()
    numbers = {l["number"] for l in u["layers"]}
    assert numbers == {1, 2, 3, 4}
    for s in u["sections"]:
        if s["kind"] == "layer":
            assert s["layer"] in numbers


def test_every_ticker_has_exactly_one_layer():
    for t in load()["tickers"]:
        assert "layers" not in t
        assert isinstance(t["layer"], int) and 1 <= t["layer"] <= 4


def test_cooling_lineup_by_layer():
    by = {}
    for t in load()["tickers"]:
        by.setdefault(t["layer"], set()).add(t["ticker"])
    assert by[1] == {"3017.TW", "3324.TWO", "2308.TW"} and by[2] == {"VRT", "SU.PA", "ETN", "NVT"}
    assert by[3] == {"AAON", "TT", "JCI", "CARR", "6367.T"} and 4 not in by


def test_every_cooling_stock_has_valid_rivals_and_filer_flag():
    u = load()
    for t in u["tickers"]:
        r = t.get("rivals", [])
        assert 5 <= len(r) <= 8, t["ticker"]
        assert t["ticker"] not in r and len(set(r)) == len(r), t["ticker"]
        assert isinstance(t.get("sec_filer"), bool), t["ticker"]
        assert "also_layers" not in t


def test_feed_ingest_lists_empty_and_x_analysts_separate():
    ingest = load()["ingest"]
    # x_analysts is kept out of `accounts` so fetch_ai_capital_data's feed does not re-scrape them.
    assert ingest["accounts"] == [] and ingest["keywords"] == []
    assert ingest["x_analysts"] == ["outliercapx", "aleabitoreddit", "investingluc", "alc2022",
                                    "CKCapitalxx"]
