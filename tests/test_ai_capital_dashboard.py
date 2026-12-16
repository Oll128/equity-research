import html as html_mod
import json
import os
import re
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import generate_ai_capital_dashboard as gen

with open(os.path.join(os.path.dirname(__file__), "..", "tools", "ai_capital_universe.json")) as f:
    UNIVERSE = json.load(f)

STOCK = {"ticker": "VRT", "fetch_success": True, "error": None,
         "price_history": {"dates": ["2026-09-29", "2026-09-30"], "close": [100.0, 102.5], "volume": [1, 2]},
         "financials": {"company_name": "Vertiv", "current_price": 102.5, "day_change_pct": 2.5,
                        "market_cap": 39_000_000_000, "pe_ratio": 60.1, "forward_pe": 35.2,
                        "revenue_growth": 0.24, "profit_margin": 0.11, "fifty_two_week_high": 110,
                        "fifty_two_week_low": 60, "beta": 1.6, "currency": "USD"},
         "news": [{"title": "Vertiv wins order", "link": "https://reuters.com/a", "publisher": "Reuters",
                   "published": "2026-09-30"}]}
STOCKS = {"VRT": STOCK, "AAON": {"ticker": "AAON", "fetch_success": False, "error": "No price data found"}}


def html(stocks=STOCKS, feed=None, library=()):
    return gen.generate_html(UNIVERSE, stocks, feed, list(library), date(2026, 10, 1))


def block(page, pattern):
    m = re.search(pattern, page, re.S)
    assert m, pattern
    return m.group(1)


def subnav(page, section):
    return block(page, rf'<div class="subnav" data-section="{section}"[^>]*>(.*?)</div>')


def test_sidenav_lists_every_section_and_no_tickers():
    nav = block(html(), r'<nav class="sidenav"[^>]*>(.*?)</nav>')
    assert re.findall(r'data-section="([^"]+)"', nav) == [s["id"] for s in UNIVERSE["sections"] if s["kind"] != "group"]
    visible = re.sub(r"<[^>]+>", " ", nav)  # ticker ids may sit in data-default-panel; no ticker is listed
    assert "VRT" not in visible and "AAON" not in visible and "NVDA" not in visible
    assert "panel-stock-" not in nav
    assert nav.index("AI Supply Chain") < nav.index("Wafers") < nav.index("Physical Buildout") < nav.index("Cooling 1")


def test_each_ticker_only_in_its_own_layer():
    page = html()
    assert 'data-panel="panel-stock-VRT"' in subnav(page, "layer-2")
    assert 'data-panel="panel-stock-AAON"' in subnav(page, "layer-3")
    for section in ("layer-1", "layer-3", "layer-4", "data", "outlook", "investment"):
        assert "panel-stock-VRT" not in subnav(page, section)
    for section in ("layer-1", "layer-2", "layer-4", "data", "outlook", "investment"):
        assert "panel-stock-AAON" not in subnav(page, section)
    subcol = block(page, r'<aside class="subnav-col"[^>]*>(.*?)</aside>')
    assert subcol.count('data-panel="panel-stock-VRT"') == 1
    assert subcol.count('data-panel="panel-stock-AAON"') == 1
    for tk in ("3017.TW", "3324.TWO", "2308.TW", "SU.PA", "ETN", "NVT", "TT", "JCI", "CARR", "6367.T"):
        assert subcol.count(f'data-panel="panel-stock-{tk}"') == 1, tk
    assert "also L" not in page


def test_empty_layers_and_investment_are_placeholders():
    page = html()
    assert "No picks yet" not in subnav(page, "layer-1")
    assert "No picks yet" in subnav(page, "layer-4")
    assert 'id="panel-investment"' in page
    assert "built separately" in block(page, r'<section class="panel" id="panel-investment"[^>]*>(.*?)</section>')


def test_data_section_subnav_has_three_views():
    sub = subnav(html(), "data")
    assert re.findall(r'data-panel="([^"]+)"', sub) == ["panel-data-feed", "panel-data-research", "panel-data-library"]


def test_layer_overview_shows_description_and_caveat():
    panel = block(html(), r'<section class="panel" id="panel-layer-2"[^>]*>(.*?)</section>')
    assert "Coolant distribution units" in panel
    assert "11.3%" in panel


def test_stock_panel_renders_price_chart_stats_and_cited_news():
    panel = block(html(), r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "102.50" in panel
    assert 'data-close="[100.0, 102.5]"' in panel
    assert "Forward P/E" in panel
    assert "[ref: Reuters, 2026-09-30]" in panel


def test_failed_or_missing_stock_data_renders_unavailable():
    page = html()
    aaon = block(page, r'<section class="panel" id="panel-stock-AAON"[^>]*>(.*?)</section>')
    assert "Data unavailable" in aaon and "No price data found" in aaon
    page2 = html(stocks=None)
    vrt = block(page2, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Data unavailable" in vrt


def test_feed_states():
    assert "Feed unavailable" in html(feed=None)
    empty = {"items": [], "accounts": [], "keywords": [], "fetch_success": True, "error": None}
    assert "No sources configured yet" in html(feed=empty)
    full = {"items": [{"via": "@x", "text": "Vertiv <b>up</b>", "username": "x", "created_at": "c",
                       "url": "https://x.com/1", "engagement_score": 3}],
            "accounts": ["x"], "keywords": [], "fetch_success": False, "error": "@y: boom"}
    page = html(feed=full)
    assert "Vertiv &lt;b&gt;up&lt;/b&gt;" in page and "@y: boom" in page


def test_render_value_nested():
    out = gen.render_value({"summary": "s", "claims": [{"text": "t", "layer": 2}], "tickers_mentioned": []})
    assert '<dl class="kv">' in out and "<dt>Summary</dt>" in out and "<dt>Tickers mentioned</dt>" in out
    assert "<li>" in out and "—" in out


def test_library_escapes_html():
    row = {"doc_id": "2026-10-01_0a1b2c3d", "title": "<script>alert(1)</script>", "source_type": "article",
           "pasted_at": "2026-10-01T09:00:00+00:00", "status": "ok",
           "envelope": {"status": "ok", "error": None, "synthesis": {"summary": "<img src=x onerror=alert(1)>"}}}
    page = html(library=[row])
    lib = block(page, r'<section class="panel" id="panel-data-library"[^>]*>(.*?)</section>')
    assert "<script>alert" not in lib and "&lt;script&gt;" in lib
    assert "<img" not in lib


def test_library_shows_failed_status_and_empty_state():
    row = {"doc_id": "2026-10-01_0a1b2c3d", "title": "T", "source_type": "other",
           "pasted_at": "2026-10-01T09:00:00+00:00", "status": "failed",
           "envelope": {"status": "failed", "error": "schema", "synthesis": None}}
    assert "Synthesis failed: schema" in html(library=[row])
    assert "No documents yet" in html(library=[])


def test_main_writes_file(tmp_path):
    (tmp_path / "ai_capital_stock_data_2026-10-01.json").write_text(json.dumps({"date": "2026-10-01", "stocks": STOCKS}))
    out = gen.main(date(2026, 10, 1), tmp_dir=tmp_path, data_root=tmp_path / "data")
    assert out.endswith("ai_capital_dashboard_2026-10-01.html")
    page = open(out, encoding="utf-8").read()
    assert page.startswith("<!doctype html>") and "Feed unavailable" in page


def test_paste_form_fields_and_offline_banner():
    panel = block(html(), r'<section class="panel" id="panel-data-research"[^>]*>(.*?)</section>')
    for name in ("title", "source_type", "source_url", "text"):
        assert f'name="{name}"' in panel
    for value in ("tweet", "article", "broker_note", "transcript", "other"):
        assert f'value="{value}"' in panel
    assert 'id="server-banner"' in panel and "python tools/ai_capital_server.py" in panel
    assert 'id="paste-submit"' in panel and 'id="paste-result"' in panel


def test_paste_js_targets_local_server_and_never_uses_innerhtml():
    page = html()
    assert "http://127.0.0.1:5051" in page
    js = block(page, r"<script>\s*(\(function \(\) \{\s*var SERVER.*?)</script>")
    assert "innerHTML" not in js
    assert "/resynthesise/" in js and "/health" in js


def test_paste_js_sends_dashboard_token():
    page = gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), token="tok-123")
    js = block(page, r"<script>\s*(\(function \(\) \{\s*var SERVER.*?)</script>")
    assert '"tok-123"' in js and "X-AI-Capital-Token" in js


def test_retry_button_disables_itself_while_in_flight():
    js = block(html(), r"<script>\s*(\(function \(\) \{\s*var SERVER.*?)</script>")
    assert "retry.disabled = true" in js


def test_main_embeds_token_from_store(tmp_path):
    out = gen.main(date(2026, 10, 1), tmp_dir=tmp_path, data_root=tmp_path / "data")
    token = gen.store.get_or_create_token(tmp_path / "data")
    assert f'"{token}"' in open(out, encoding="utf-8").read()


# ---------- research assistant + outlook ----------

OUTLOOK_ENV = {
    "status": "ok", "model": "claude-opus-5-5", "as_of": "2026-10-14", "template_version": "abc123def456",
    "built_at": "2026-10-14T09:00:00+00:00",
    "evidence": {"P1:c0": {"kind": "paper", "source_id": "p", "title": "Liquid <b>Cooling</b> 2026",
                           "location": "§ Outlook, p.3", "url": None},
                 "N1": {"kind": "news", "source_id": "news:VRT", "title": "VRT — Reuters", "location": "",
                        "url": "https://reuters.com/a"}},
    "papers_used": [{"prefix": "P1", "title": "Liquid <b>Cooling</b> 2026", "source_id": "p"}],
    "warnings": ["Dropped unknown ref 'P9:c9'."],
    "outlook": {
        "executive_summary": [{"text": "Densities pass 100 kW <script>", "refs": ["P1:c0"]}],
        "layers": [{"layer": 2, "current_state": [{"text": "CDUs shipping", "refs": ["P1:c0"]}],
                    "outlook_12_36m": [{"text": "CDU demand doubles", "refs": ["P1:c0"]}],
                    "drivers": [], "risks": [], "confidence": "medium"}],
        "cross_paper": {"agreements": [], "disagreements": [
            {"topic": "Share", "positions": [{"ref": "P1:c0", "claim": "11%"}], "assessment": "unclear"}]},
        "news_check": [{"claim": "Orders strong", "news_ref": "N1", "verdict": "supports", "note": "n"}],
        "ticker_implications": [{"ticker": "VRT", "layer": 2, "view": "Tailwind", "refs": ["P1:c0"]}],
        "evidence_gaps": ["Immersion data"]}}

PAPERS = [{"paper_id": "2026-10-14_aaaaaaaa", "title": "Cooling <i>paper</i>", "filename": "c.pdf",
           "status": "indexed", "pages": 12, "tables": 2, "chunks": 40, "error": None,
           "uploaded_at": "2026-10-14T09:00:00+00:00", "headings": ["Intro", "Outlook"]},
          {"paper_id": "2026-10-14_bbbbbbbb", "title": "Broken", "filename": "b.pdf", "status": "failed",
           "pages": None, "tables": None, "chunks": None, "error": "encrypted PDF",
           "uploaded_at": "2026-10-14T08:00:00+00:00", "headings": []}]


def full(**kw):
    return gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 14), token="t", **kw)


def test_research_panel_upload_and_papers_table():
    panel = block(full(papers=PAPERS), r'<section class="panel" id="panel-data-research"[^>]*>(.*?)</section>')
    assert 'id="upload-input"' in panel and 'accept=".pdf,.docx"' in panel and 'id="upload-ocr"' in panel
    assert "Cooling &lt;i&gt;paper&lt;/i&gt;" in panel and "<i>paper" not in panel
    assert "12 pp · 2 tables · 40 chunks" in panel and "encrypted PDF" in panel
    assert "2 sections" in panel and 'id="paste-form"' in panel
    assert "No papers yet" in full(papers=[])


def test_outlook_section_in_nav_and_empty_state():
    page = full()
    assert 'data-panel="panel-outlook"' in subnav(page, "outlook")
    panel = block(page, r'<section class="panel" id="panel-outlook"[^>]*>(.*?)</section>')
    assert "No outlook built yet" in panel and 'id="outlook-rebuild"' in panel and "paid" in panel


def test_outlook_renders_claims_with_ref_chips_escaped():
    panel = block(full(outlook_env=OUTLOOK_ENV), r'<section class="panel" id="panel-outlook"[^>]*>(.*?)</section>')
    assert "[ref: Liquid &lt;b&gt;Cooling&lt;/b&gt; 2026, § Outlook, p.3]" in panel
    assert "<script>" not in panel and "&lt;script&gt;" in panel
    assert 'href="https://reuters.com/a"' in panel and "verdict-supports" in panel
    assert "<span class=\"mono\">L2</span> Rack &amp; row: CDUs" in panel and "conf-medium" in panel
    assert 'data-panel="panel-stock-VRT"' in panel and "Immersion data" in panel
    assert "1 citation warnings" in panel


def test_outlook_is_eight_numbered_blocks_with_reads():
    panel = block(full(outlook_env=OUTLOOK_ENV), r'<section class="panel" id="panel-outlook"[^>]*>(.*?)</section>')
    for n in range(1, 9):
        assert f'id="ol-{n}"' in panel
    assert panel.count('class="fa-read"') == 8
    assert "The first weekly snapshot was taken" in panel  # no history yet
    assert "No market figures extracted" in panel  # old build: no market_figures yet


def test_outlook_market_figures_drive_tiles_and_charts():
    env = json.loads(json.dumps(OUTLOOK_ENV))
    env["outlook"]["market_figures"] = [
        {"label": "Thermal growth, >40%", "segment": "Thermal management", "layer": 0, "measure": "growth_yoy",
         "value": 40, "unit": "%", "period": "2Q 2026", "is_forecast": False, "refs": ["P1:c0"]},
        {"label": "Thermal CAGR to 2030", "segment": "Thermal management", "layer": 0, "measure": "growth_cagr",
         "value": 20, "unit": "%", "period": "2025–2030", "is_forecast": True, "refs": ["P1:c0"]},
        {"label": "DLC market", "segment": "Liquid cooling (DLC)", "layer": 1, "measure": "market_size",
         "value": 8, "unit": "$B", "period": "2030", "is_forecast": True, "refs": ["P1:c0"]}]
    body = gen.build_outlook_body(env, UNIVERSE, STOCKS)
    assert "Fastest growth stated: Thermal management at 40% (2Q 2026)" in body
    assert "slows to 20% a year" in body and "$8B" in body
    specs = [json.loads(html_mod.unescape(m)) for m in re.findall(r'data-ol="([^"]+)"', body)]
    growth = next(s for s in specs if s["kind"] == "hbar" and s.get("legend") and s["unit"] == "%")
    assert growth["values"] == [40, 20] and growth["colors"] == ["--chart", "--fc"]
    assert any(s["unit"] == "$B" for s in specs)


def test_outlook_names_block_charts_from_stock_data():
    body = gen.build_outlook_body(OUTLOOK_ENV, UNIVERSE, STOCKS)
    specs = [json.loads(html_mod.unescape(m)) for m in re.findall(r'data-ol="([^"]+)"', body)]
    assert {s["kind"] for s in specs} >= {"hbar"}
    assert 'data-panel="panel-stock-VRT"' in body and "Tailwind" in body


def test_layer_block_explains_confidence_and_counts_sources():
    body = gen.build_outlook_body(OUTLOOK_ENV, UNIVERSE, STOCKS)
    assert "What &quot;evidence confidence&quot; means" in body or 'What "evidence confidence" means' in body
    for label in ("High", "Medium", "Low", "Insufficient evidence"):
        assert f">{label}</span>" in body
    assert "1 research source · 2 citations" not in body  # same ref twice counts once
    assert "1 research source · 1 citation" in body


def test_outlook_charts_drawn_on_show_and_after_rebuild():
    page = full(outlook_env=OUTLOOK_ENV)
    assert "window.aicDrawOutlook(panel)" in page and "window.aicDrawOutlook(obody)" in page


def test_unknown_ref_renders_no_chip():
    assert gen._chip("P7:c1", OUTLOOK_ENV["evidence"]) == ""


def test_failed_outlook_shows_error():
    body = gen.build_outlook_body({"status": "failed", "error": "schema"}, UNIVERSE)
    assert "Outlook failed: schema" in body


def test_layer_panel_shows_research_excerpt():
    page = full(outlook_env=OUTLOOK_ENV)
    l2 = block(page, r'<section class="panel" id="panel-layer-2"[^>]*>(.*?)</section>')
    assert "From the research" in l2 and "CDU demand doubles" in l2 and "Full outlook" in l2
    l1 = block(page, r'<section class="panel" id="panel-layer-1"[^>]*>(.*?)</section>')
    assert "From the research" not in l1


def test_research_js_no_innerhtml_and_confirms_paid_rebuild():
    page = full()
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert all("innerHTML" not in s for s in scripts)
    js = next(s for s in scripts if "/outlook/rebuild" in s)
    assert "window.confirm" in js and "paid" in js and "/papers" in js and '"t"' in js
    assert "if (building) return" in js


def test_main_loads_papers_and_outlook(tmp_path):
    data = tmp_path / "data"
    gen.store._write_json(data / "outlook" / "latest.json", OUTLOOK_ENV)
    out = gen.main(date(2026, 10, 14), tmp_dir=tmp_path, data_root=data)
    page = open(out, encoding="utf-8").read()
    assert "CDU demand doubles" in page and "No papers yet" in page


# ---------- X analysts ----------

def _x_env(day, status="ok", takes=1):
    tw = {"id": "1", "username": "outliercapx", "text": "VRT <b>CDU</b> backlog", "created_at": f"{day}T14:05:00Z",
          "url": "https://x.com/outliercapx/status/1", "likes": 3, "retweets": 1, "is_reply": False,
          "quoted": {"username": "other", "text": "quoted bit"}}
    env = {"date": day, "status": status, "error": None if status == "ok" else "boom", "model": "claude-sonnet-5-5",
           "evidence": {"x:1": {"kind": "tweet", "title": "@outliercapx: VRT", "location": "14:05 UTC",
                                "url": tw["url"]}}, "warnings": [],
           "digest": {"day_summary": "Cooling came up.",
                      "cooling_takes": [{"analyst": "outliercapx", "text": "CDU demand strong.", "tickers": ["VRT"],
                                         "stance": "bullish", "layer": 2, "refs": ["x:1"]}][:takes],
                      "supply_chain_takes": [{"analyst": "investingluc", "text": "Sivers CPO lasers ramp.",
                                              "tickers": ["SIVE.ST"], "stance": "bullish", "layer": 3,
                                              "refs": ["x:1"]}][:takes],
                      "other_topics": [{"topic": "Macro", "text": "Rates talk.", "analysts": ["alc2022"],
                                        "refs": ["x:1"]}]}}
    return env, {"date": day, "handles": {"outliercapx": {"fetch_success": True},
                                          "alc2022": {"fetch_success": False, "error": "402"}}, "tweets": [tw]}


def _x_html(x_days):
    return gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 20), x_days=x_days)


def test_x_subnav_lists_dates_newest_first_and_default_panel():
    page = _x_html([_x_env("2026-10-19"), _x_env("2026-10-18", takes=0)])
    sub = subnav(page, "x-analysts")
    assert re.findall(r'data-panel="([^"]+)"', sub) == ["panel-x-2026-10-19", "panel-x-2026-10-18"]
    assert "Mon 19 Oct" in sub and "2 takes" in sub and "0 takes" in sub
    assert 'data-section="x-analysts" data-default-panel="panel-x-2026-10-19"' in page


def test_x_day_panel_cooling_first_then_other_then_raw():
    page = _x_html([_x_env("2026-10-19")])
    panel = block(page, r'<section class="panel" id="panel-x-2026-10-19"[^>]*>(.*?)</section>')
    assert (panel.index("AI supply chain") < panel.index("Layer 3 — Compute") < panel.index("Physical buildout — cooling")
            < panel.index("Everything else") < panel.index("All posts"))
    assert "SIVE.ST" in panel and "<strong>@investingluc</strong>" in panel
    assert "stance-bullish" in panel and 'href="https://x.com/outliercapx/status/1"' in panel
    assert "&lt;b&gt;CDU&lt;/b&gt;" in panel and "<b>CDU" not in panel
    assert "quoted bit" in panel and "Fetch failed for @alc2022" in panel


def test_x_failed_and_empty_states():
    page = _x_html([_x_env("2026-10-19", status="failed")])
    assert "Digest failed: boom" in page
    page = _x_html([])
    assert 'id="panel-x-empty"' in page and "No days scraped yet" in subnav(page, "x-analysts")
    assert "@aleabitoreddit" in page


def test_main_loads_x_digests(tmp_path):
    data = tmp_path / "data"
    env, day = _x_env("2026-10-19")
    gen.store._write_json(data / "x_analysts" / "digests" / "2026-10-19.json", env)
    gen.store._write_json(data / "x_analysts" / "tweets" / "2026-10-19.json", day)
    out = gen.main(date(2026, 10, 20), tmp_dir=tmp_path, data_root=data)
    assert "CDU demand strong." in open(out, encoding="utf-8").read()


# ---------- institutional ----------

INST_ENV = {"status": "ok", "as_of": "2026-10-20", "model": "claude-opus-5-5", "warnings": [],
            "evidence": {"GS-1": {"kind": "press", "title": "Goldman Sachs: <i>cooling</i>", "location": "2026-10-02",
                                  "url": "https://news.example.com/gs"}},
            "view": {"summary": [{"text": "Banks expect liquid cooling share to rise.", "chain": "cooling",
                                  "refs": ["GS-1"]}],
                     "banks": [{"bank": "GS", "coverage": "thin", "headline": "Liquid cooling to dominate.",
                                "claims": [{"text": "Rack density drives it.", "chain": "cooling", "refs": ["GS-1"]},
                                           {"text": "CPO ramps in 2027.", "chain": "supply_chain", "refs": ["GS-1"]}],
                                "tickers": [{"ticker": "VRT", "chain": "cooling", "view": "Buy, PT $180",
                                             "refs": ["GS-1"]}]}],
                     "consensus": [], "divergence": [{"topic": "Timing", "chain": "cooling", "positions": [
                         {"bank": "GS", "text": "2027 inflection.", "refs": ["GS-1"]}]}],
                     "gaps": ["No Citi evidence."]}}
INST_ROWS = [{"item_id": "a", "url": "https://news.example.com/gs", "title": "Goldman on cooling", "banks": ["GS", "MS"],
              "provenance": "press", "published": "2026-10-02", "themes": ["supply_chain", "cooling"]}]
INST_PAPERS = [{"paper_id": "2026-10-14_aaaaaaaa", "title": "JPM thermal note", "filename": "n.pdf", "status": "indexed",
           "bank": "JPM", "uploaded_at": "2026-10-14T00:00:00+00:00"}]


def _inst_html(env=INST_ENV, rows=INST_ROWS, papers=INST_PAPERS):
    return gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 20), papers=papers,
                             inst_env=env, inst_rows=rows, inst_last_run={"at": "t", "new": 1, "rejected": 2,
                                                                          "errors": ["GS robots"]})


def test_inst_subnav_banks_with_counts_and_default():
    page = _inst_html()
    sub = subnav(page, "institutional")
    assert re.findall(r'data-panel="([^"]+)"', sub) == ["panel-inst-consensus", "panel-inst-JPM", "panel-inst-GS",
                                                        "panel-inst-MS", "panel-inst-C", "panel-inst-BAC",
                                                        "panel-inst-sources"]
    assert "Goldman Sachs <span class=\"day-sub\">· 1</span>" in sub and "J.P. Morgan <span class=\"day-sub\">· 1</span>" in sub
    assert 'data-section="institutional" data-default-panel="panel-inst-consensus"' in page


def test_inst_consensus_and_bank_panels():
    page = _inst_html()
    cons = block(page, r'<section class="panel" id="panel-inst-consensus"[^>]*>(.*?)</section>')
    assert "Banks expect liquid cooling" in cons and "2027 inflection." in cons and "No Citi evidence." in cons
    assert "&lt;i&gt;cooling" in cons and 'id="inst-rebuild"' in cons
    gs = block(page, r'<section class="panel" id="panel-inst-GS"[^>]*>(.*?)</section>')
    assert "Buy, PT $180" in gs and "press write-up" in gs and "names GS, MS" in gs
    assert gs.index("On the AI supply chain") < gs.index("CPO ramps in 2027.") < gs.index("On the cooling chain") \
        < gs.index("Rack density drives it.")
    assert 'chain-supply_chain' in gs and 'chain-cooling' in cons
    jpm = block(page, r'<section class="panel" id="panel-inst-JPM"[^>]*>(.*?)</section>')
    assert "JPM thermal note" in jpm and "your PDF" in jpm and "Not in a built view yet" in jpm
    src = block(page, r'<section class="panel" id="panel-inst-sources"[^>]*>(.*?)</section>')
    assert src.index("2026-10-14") < src.index("2026-10-02") and "GS robots" in src


def test_inst_empty_and_failed_states():
    page = _inst_html(env=None, rows=[], papers=[])
    assert "No view built yet" in page and "No sources yet." in page
    assert "Failed: nope" not in page
    page = _inst_html(env={"status": "failed", "error": "nope"})
    assert "View failed: nope" in page


def test_upload_form_has_bank_select_and_js_sends_it():
    page = html()
    assert 'id="upload-bank"' in page and '<option value="GS">Goldman Sachs</option>' in page
    assert "fd.append('bank', bank.value)" in page
    js = gen.INST_JS
    assert "innerHTML" not in js and "window.confirm" in js and "if (building) return" in js


def test_main_loads_institutional(tmp_path):
    data = tmp_path / "data"
    gen.store._write_json(data / "institutional" / "views" / "latest.json", INST_ENV)
    gen.store._write_json(data / "institutional" / "index.json", {"items": INST_ROWS, "seen_urls": []})
    out = gen.main(date(2026, 10, 20), tmp_dir=tmp_path, data_root=data)
    page = open(out, encoding="utf-8").read()
    assert "Liquid cooling to dominate." in page and "Goldman on cooling" in page



# ---------- AI supply chain ----------

def test_supply_chain_layer_subnav_and_cross_links():
    page = html()
    sub3 = subnav(page, "sc-3")
    for t in ("NVDA", "AVGO", "AMD", "005930.KS"):
        assert f'data-panel="panel-stock-{t}"' in sub3
    assert 'data-panel="panel-stock-SIVE.ST"' in subnav(page, "sc-1")
    assert 'data-panel="panel-stock-SIVE.ST"' not in sub3
    p3 = block(page, r'<section class="panel" id="panel-sc-3"[^>]*>(.*?)</section>')
    assert "Sivers" in p3 and "primary: layer 1" in p3
    assert "panel-stock-NVDA" not in subnav(page, "sc-4")
    p4 = block(page, r'<section class="panel" id="panel-sc-4"[^>]*>(.*?)</section>')
    assert "Also active here" in p4 and "NVDA" in p4 and "primary: layer 3" in p4
    p1 = block(page, r'<section class="panel" id="panel-sc-1"[^>]*>(.*?)</section>')
    assert "Photonics-SOI" in p1 and "Soitec" in p1 and "Economic profile" in p1


def test_supply_chain_stock_panel_eyebrow_and_currency():
    stock = dict(STOCK, ticker="4063.T", financials=dict(STOCK["financials"], currency="JPY", market_cap=9e12))
    page = gen.generate_html(UNIVERSE, {"4063.T": stock}, None, [], date(2026, 10, 1))
    panel = block(page, r'<section class="panel" id="panel-stock-4063.T"[^>]*>(.*?)</section>')
    assert "AI Supply Chain · Layer 1" in panel and "JPY 9.0T" in panel
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Cooling layer 2" in vrt


def test_chart_lookup_survives_dotted_ticker_ids():
    page = html()
    assert "document.getElementById(id)" in page and "querySelector('#' + id" not in page


def test_nan_closes_render_as_valid_json():
    stock = dict(STOCK, price_history={"dates": ["a", "b", "c"], "close": [1.0, float("nan"), 2.0], "volume": []})
    page = gen.generate_html(UNIVERSE, {"VRT": stock}, None, [], date(2026, 10, 1))
    m = re.search(r'id="panel-stock-VRT".*?data-close="([^"]*)"', page, re.S)
    assert json.loads(m.group(1).replace("&quot;", '"')) == [1.0, None, 2.0]


# ---------- institutional look: grouping, comps, layer strip ----------

def test_research_sections_sit_under_institutional_analysis_group():
    nav = block(html(), r'<nav class="sidenav"[^>]*>(.*?)</nav>')
    assert nav.index("Cooling Chain Outlook") < nav.index("Institutional Analysis") < nav.index("X Analysts Views") \
        < nav.index("Bank Research") < nav.index("Investment Process")


def test_stock_returns_and_signed_moves():
    closes = [100.0] + [float("nan")] + [110.0] * 25
    s = dict(STOCK, price_history={"dates": [], "close": closes, "volume": []},
             financials=dict(STOCK["financials"], current_price=121.0, day_change_pct=-1.234))
    r = gen.stock_returns(s)
    assert round(r["6m"], 1) == 21.0 and round(r["1m"], 1) == 10.0 and r["1d"] == -1.234
    assert r["3m"] is None  # fewer than 64 sessions
    long = dict(s, price_history={"dates": [], "close": [100.0] * 10 + [110.0] * 60, "volume": []})
    assert round(gen.stock_returns(long)["3m"], 1) == 21.0
    assert gen.stock_returns({"fetch_success": False}) == {"1d": None, "1m": None, "3m": None, "6m": None}
    assert '<span class="chg down mono">-1.2%</span>' == gen.chg(-1.234)
    assert "+24.0%" in gen.chg(0.24, already_pct=False) and "flat" in gen.chg(None)


def test_sma200_and_series():
    closes = [100.0] * 200 + [float("nan")] + [120.0] * 20
    s = dict(STOCK, price_history={"dates": [], "close": closes, "volume": []},
             financials=dict(STOCK["financials"], current_price=120.0))
    m = gen.sma200(s)
    assert round(m["sma"], 2) == 102.0 and round(m["pct"], 1) == 17.6 and round(m["slope"], 1) == 2.0
    short = dict(s, price_history={"dates": [], "close": [100.0] * 150, "volume": []})
    assert gen.sma200(short) is None and gen.sma200({"fetch_success": False}) is None
    ser = gen.sma_series([1.0] * 199 + [None, 1.0])
    assert ser[198] is None and ser[199] is None and ser[200] == 1.0


def test_layer_overview_has_comps_table_with_unavailable_rows():
    panel = block(html(), r'<section class="panel" id="panel-layer-2"[^>]*>(.*?)</section>')
    assert '<table class="comps">' in panel and "Fwd P/E" in panel
    assert re.search(r'panel-stock-VRT.*?102\.50.*?\+2\.5%', panel, re.S)
    assert "Equal-weight average · 4 names<" in panel
    l3 = block(html(), r'<section class="panel" id="panel-layer-3"[^>]*>(.*?)</section>')
    assert "Data unavailable" in l3  # AAON's fetch failed


def test_layer_strip_links_every_layer():
    strip = block(html(), r'<nav class="strip"[^>]*>(.*?)</nav>')
    secs = [s["id"] for s in UNIVERSE["sections"] if s["kind"] in ("layer", "sc_layer")]
    assert re.findall(r'data-section="([^"]+)"', strip) == secs
    assert "SC1" in strip and "CL2" in strip and "+2.5%" in strip


def test_subnav_ticker_rows_show_day_move():
    sub = subnav(html(), "layer-2")
    assert re.search(r'panel-stock-VRT".*?\+2\.5%', sub, re.S)
    assert "n/a" in subnav(html(), "layer-3")


# ---------- earnings calls ----------

def _earnings_report(tmp_path, quarters=(("2025Q4", (9000, 9400)), ("2026Q1", (9600, 9800))), conf=0.9):
    import _earnings as er
    import earnings_tracker as et
    from _earnings_fixtures import SA_STYLE, extraction, match_body
    from _rag_fakes import FakeClient, FakeEmbedder
    for q, guide in quarters:
        inbox = er.inbox_dir("VRT", tmp_path)
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"VRT_{q}.txt").write_text(SA_STYLE)
        er.ingest_quarter("VRT", q, tmp_path)
        et.extract_quarter("VRT", q, tmp_path, client=FakeClient([json.dumps(extraction(q, guide=guide))]))
        et.match_quarter("VRT", q, tmp_path, embedder=FakeEmbedder(), client=FakeClient(
            [match_body([{"new_id": "C1", "record_id": "VRT-2025Q4-C1", "confidence": conf, "reason": "same"}])]))
    return et.build_report("VRT", tmp_path)


def _earn_panel(page):
    return block(page, r'<section class="panel" id="panel-earnings-VRT"[^>]*>(.*?)</section>')


def test_earnings_nested_under_vertiv_in_its_layer():
    page = gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": None})
    nav = block(page, r'<nav class="sidenav"[^>]*>(.*?)</nav>')
    assert "Earnings Calls" not in nav
    layer = subnav(page, "layer-2")
    # the earnings link sits directly under the VRT ticker row, inside the Vertiv layer
    assert layer.index('data-panel="panel-stock-VRT"') < layer.index('data-panel="panel-earnings-VRT"')
    assert 'class="tk-sub"' in layer
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Earnings call tracker" in vrt
    panel = _earn_panel(page)
    assert "Institutional Analysis" not in panel and "Vertiv" in panel


def test_earnings_empty_and_broken_states(tmp_path):
    import earnings_tracker as et
    page = gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1),
                             earnings={"VRT": et.build_report("VRT", tmp_path)})
    panel = _earn_panel(page)
    assert "No transcripts yet" in panel and "data/ai_capital/earnings/VRT/inbox/" in panel and "VRT_2026Q2.pdf" in panel
    page = gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": {"error": "boom"}})
    assert "Earnings tracker unavailable — boom" in _earn_panel(page)


def test_earnings_one_quarter_says_no_prior(tmp_path):
    rep = _earnings_report(tmp_path, quarters=(("2026Q1", (9000, 9400)),))
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    assert "no prior quarter to compare" in panel and "initiated" in panel and "$2.00bn" in panel
    assert "No prior quarter to compare." in _ea_block(panel, 1)


def _ea_block(panel, n):
    """Inner HTML of earnings block n (from its heading to the next block)."""
    start = panel.index(f'id="ea-{n}"')
    nxt = panel.find('class="fa-block"', start)
    return panel[start:nxt if nxt != -1 else len(panel)]


def test_metric_group():
    assert gen._metric_group("metric:revenue") == "Headline"
    assert gen._metric_group("kpi:emea organic sales growth") == "By region"
    assert gen._metric_group("kpi:americas adjusted operating margin") == "By region"
    assert gen._metric_group("kpi:backlog") == "Other"


def test_earnings_results_block(tmp_path):
    rep = _earnings_report(tmp_path)
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    assert 'id="ea-1"' in panel and 'id="fa-1"' not in panel
    res = _ea_block(panel, 1)
    assert "Results vs prior quarter" in res and 'class="fa-read"' in res and "Headline" in res
    assert 'class="stat-grid fa-stats fa-fit"' in res


def test_results_tiles_skip_absent_metrics(tmp_path):
    rep = _earnings_report(tmp_path)  # fixture: revenue, adj. op. margin, backlog (no tile) + a kpi
    res = _ea_block(_earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1),
                                                   earnings={"VRT": rep})), 1)
    tiles = res[res.index("fa-stats"):]
    tiles = tiles[:tiles.index("</div></div>") + 12]
    assert tiles.count('class="stat"') == 2 and "Net sales" in tiles and "Adj. EPS" not in tiles


def test_earnings_blocks_numbered(tmp_path):
    rep = _earnings_report(tmp_path)
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    pos = [panel.index(f'id="ea-{n}"') for n in (1, 2, 3, 4)]
    assert pos == sorted(pos)
    g = _ea_block(panel, 2)
    assert "Guidance" in g and "Raised" in g and 'class="fa-read"' in g and "raised" in gen._guidance_read(rep)
    t = _ea_block(panel, 3)
    assert "Tone &amp; Q&amp;A" in t and "analyst questions" in t and "Deflected" in t
    pr = _ea_block(panel, 4)
    assert "Promise tracker" in pr and "Delivered" in pr and "Went silent" in pr


def test_earnings_empty_sections_no_tiles(tmp_path):
    rep = _earnings_report(tmp_path)
    rep["guidance"], rep["commitments"] = [], []
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    g, pr = _ea_block(panel, 2), _ea_block(panel, 4)
    assert "No guidance extracted" in g and "fa-stats" not in g
    assert "No commitments tracked yet" in pr and "fa-stats" not in pr


def test_tone_read_ungraded():
    last = {"quarter": "2026Q1", "questions": 5, "deflected": 0, "partial": 0, "graded": False}
    assert "not graded" in gen._tone_read({"tone_series": [last]})
    assert gen._tone_read({"tone_series": [dict(last, graded=True, deflected=2, partial=1)]}) == \
        "2026Q1: 5 analyst questions; 2 deflected, 1 partly answered."


def test_tone_shows_excluded_signoffs(tmp_path):
    rep = _earnings_report(tmp_path)
    rep["tone_series"][-1]["closing_remarks"] = 3
    t = _ea_block(_earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1),
                                                 earnings={"VRT": rep})), 3)
    assert "3 sign-offs not counted" in t


def test_guidance_and_promise_reads():
    rep = {"guidance": [{"verdict": "raised"}] * 6 + [{"verdict": "initiated"}] * 5 + [{"verdict": "not repeated"}],
           "commitments": [{"status": "delivered"}] * 5 + [{"status": "went-silent"}] * 8}
    assert gen._guidance_read(rep) == "6 raised, 5 new, 1 not repeated."
    assert gen._promise_read(rep) == "13 commitments: 5 delivered, 8 went silent."


def test_earnings_data_block_last(tmp_path):
    rep = _earnings_report(tmp_path)
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    assert panel.index('id="ea-5"') > panel.index('id="ea-4"')
    assert panel.index("Pipeline status by quarter") > panel.index('id="ea-5"')
    assert panel.index("check warning") > panel.index('id="ea-5"')


def test_fa_stats_fit_columns_to_tile_count():
    html = gen._fa_stats([("A", "qoq", "1")] * 5, fit=True)
    assert 'style="--cols:5"' in html and "fa-fit" in html
    assert "--cols" not in gen._fa_stats([("A", "qoq", "1")] * 5)
    assert 'style="--cols:4"' in gen._fa_stats([("A", "qoq", "1")] * 8, fit=True)  # >6 tiles wrap in 4s


def test_earnings_panel_tables_tone_and_promises(tmp_path):
    rep = _earnings_report(tmp_path)
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    assert "Results vs prior quarter" in panel and "Guidance" in panel and "Promise tracker" in panel
    assert "raised" in panel and "$9.00bn – $9.40bn" in panel and "+5.4%" in panel
    m = re.search(r'data-tone="([^"]*)"', panel)
    tone = json.loads(m.group(1).replace("&quot;", '"'))
    assert tone["quarters"] == ["2025Q4", "2026Q1"] and tone["evasive"] == [2, 2]
    assert "We don&#x27;t break that out." in panel and "reiterated" in panel
    assert "[ref: VRT 2026Q1 call — David Fallon" in panel


def test_earnings_review_flag_rendered(tmp_path):
    rep = _earnings_report(tmp_path, conf=0.6)
    panel = _earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    assert "needs review" in panel and "awaiting your review" in panel
    assert "badge status-went-silent" not in panel  # the proposed record is not silent while the match awaits review


def test_results_no_headline_metrics_no_empty_grid(tmp_path):
    rep = _earnings_report(tmp_path)
    rep["metrics"] = [m for m in rep["metrics"] if m["key"].startswith("kpi:")]
    res = _ea_block(_earn_panel(gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1),
                                                   earnings={"VRT": rep})), 1)
    assert "fa-stats" not in res and "--cols:0" not in res
    assert gen._fa_stats([]) == ""


def test_sources_collapsed_in_data_block(tmp_path):
    html = gen._earn_sources({"sources": {"2026Q1": {"transcript": None, "release": None}}})
    assert html.startswith("<details") and "<summary>Sources" in html


# ---------- six-pillar fundamental analysis ----------

def _vrt_panel_with_fundamentals():
    from test_stock_analysis import VRT_F
    stock = dict(STOCKS["VRT"], fundamentals=VRT_F)
    page = gen.generate_html(UNIVERSE, dict(STOCKS, VRT=stock), None, [], date(2026, 10, 1))
    return block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')


def test_stock_page_has_six_ranked_pillars_with_hover_definitions():
    panel = _vrt_panel_with_fundamentals()
    titles = re.findall(r'<h3 id="fa-(\d)">', panel)
    assert titles == ["1", "2", "3", "4", "5", "6"]
    order = ["Returns on capital", "Free cash flow", "Growth &amp; how", "Balance sheet", "Valuation vs", "Estimate revisions"]
    assert [panel.index(t) for t in order] == sorted(panel.index(t) for t in order)
    # every pillar heading and metric label carries a definition, reachable by keyboard
    assert panel.count('class="tip" tabindex="0" data-tip="') >= 30
    assert "Return on invested capital: after-tax operating profit" in panel
    assert "Reverse DCF" in panel and "Implied FCF growth" in panel
    # news folded into pillar 6 rather than a separate section
    assert "<h2>News</h2>" not in panel and panel.index("Vertiv wins order") > panel.index('id="fa-6"')


def test_margin_block_on_every_cooling_stock_with_guide_and_peers():
    from test_stock_analysis import VRT_F, MARGIN_F
    f = {**VRT_F, "annual": {**VRT_F["annual"], **MARGIN_F["annual"]}, "ttm": {**VRT_F["ttm"], **MARGIN_F["ttm"]},
         "quarterly": MARGIN_F["quarterly"]}
    from test_debt_ladder_and_benchmarks import _rival
    universe = json.loads(json.dumps(UNIVERSE))
    next(t for t in universe["tickers"] if t["ticker"] == "VRT")["rivals"] = ["ETN"]
    stocks = dict(STOCKS, VRT=dict(STOCKS["VRT"], fundamentals=f), AAON=dict(STOCKS["VRT"], ticker="AAON", fundamentals=VRT_F))
    page = gen.generate_html(universe, stocks, None, [], date(2026, 10, 1), rivals={"ETN": _rival("ETN", 0.28, 0.11, 20.0)})
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    aaon = block(page, r'<section class="panel" id="panel-stock-AAON"[^>]*>(.*?)</section>')
    assert 'id="fa-1b"' in vrt and 'id="fa-1b"' in aaon
    # sits between pillar 1 and pillar 2
    assert vrt.index('id="fa-1"') < vrt.index('id="fa-1b"') < vrt.index('id="fa-2"')
    assert "Operating income ÷ revenue" in vrt and "How to use gross margin" in vrt and "How to use operating margin" in vrt
    assert "36.0%" in vrt and "22.0%" in vrt          # TTM gross / operating margin
    assert "Last 5 quarters" in vrt and "+5.0 pp" in vrt
    assert "ETN" in vrt and "28.0%" in vrt and "11.0%" in vrt   # rival row
    # supply-chain pages are unchanged: no margin block
    sc = next(t["ticker"] for t in universe["supply_chain"]["tickers"])
    page2 = gen.generate_html(universe, dict(stocks, **{sc: dict(STOCKS["VRT"], ticker=sc, fundamentals=f)}),
                              None, [], date(2026, 10, 1))
    scp = block(page2, r'<section class="panel" id="panel-stock-' + re.escape(sc) + r'"[^>]*>(.*?)</section>')
    assert 'id="fa-1"' in scp and 'id="fa-1b"' not in scp


def test_non_sec_filer_says_why_no_ladder_and_filer_without_tags_degrades():
    from test_stock_analysis import VRT_F
    universe = json.loads(json.dumps(UNIVERSE))
    universe["tickers"].append({"ticker": "ZZNF.PA", "name": "Test Non-Filer SE", "short_name": "NonFiler",
                                "exchange": "Euronext Paris", "currency": "EUR", "layer": 2,
                                "descriptor": "d", "sec_filer": False})
    stocks = dict(STOCKS, VRT=dict(STOCKS["VRT"], fundamentals=VRT_F,
                                   debt_ladder={"fetch_success": False, "error": "no maturity tags"}),
                  **{"ZZNF.PA": dict(STOCKS["VRT"], ticker="ZZNF.PA", fundamentals=VRT_F)})
    page = gen.generate_html(universe, stocks, None, [], date(2026, 10, 1))
    su = block(page, r'<section class="panel" id="panel-stock-ZZNF\.PA"[^>]*>(.*?)</section>')
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "SEC 10-K filers only" in su and "not in Yahoo" not in su
    assert "not in Yahoo" in vrt and "SEC 10-K filers only" not in vrt


def test_margin_block_degrades_without_quarterly_or_gross_profit():
    from test_stock_analysis import VRT_F
    thin = {**VRT_F, "quarterly": {}}
    out = gen.build_analysis(dict(STOCKS["VRT"], fundamentals=thin), "3324.TWO", margins=True)
    assert 'id="fa-1b"' in out and "Last 5 quarters" not in out
    nogp = {**VRT_F, "quarterly": {},
            "annual": {k: v for k, v in VRT_F["annual"].items() if k != "GrossProfit"},
            "ttm": {k: v for k, v in VRT_F["ttm"].items() if k != "GrossProfit"}}
    out = gen.build_analysis(dict(STOCKS["VRT"], fundamentals=nogp), "3324.TWO", margins=True)
    assert 'id="fa-1b"' in out
    assert "—" in out[out.index('id="fa-1b"'):out.index('id="fa-2"')]


def test_rival_benchmarks_and_debt_ladder_on_vrt_page():
    from test_stock_analysis import VRT_F
    from test_debt_ladder_and_benchmarks import VRT_FACTS, END, _rival
    import _debt_ladder as dl
    lad = {"fetch_success": True, **dl.parse_ladder(VRT_FACTS, END), "period": END, "filed": "2026-02-13",
           "form": "10-K", "url": "https://www.sec.gov/x", "source": "SEC 10-K XBRL via EdgarTools"}
    vrt_stock = dict(STOCKS["VRT"], fundamentals=VRT_F, debt_ladder=lad)
    universe = json.loads(json.dumps(UNIVERSE))
    next(t for t in universe["tickers"] if t["ticker"] == "VRT")["rivals"] = ["ABBN.SW", "HUBB"]
    rivals = {"ABBN.SW": _rival("ABBN.SW", 0.38, 0.18, 30.0), "HUBB": _rival("HUBB", 0.34, 0.22, 26.0)}
    page = gen.generate_html(universe, dict(STOCKS, VRT=vrt_stock), None, [], date(2026, 10, 1), rivals=rivals)
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Rivals used for comparison" in vrt and "ABBN.SW Inc (ABBN.SW)" in vrt and "HUBB Inc (HUBB)" in vrt
    assert 'class="stat-bench"' in vrt and "28.0×" in vrt          # median P/E of 30 and 26
    assert "Rivals median" in vrt and "36.0%" in vrt                # margin block median gross margin
    assert "Debt maturity ladder" in vrt and "After 2030 *" in vrt and "Senior Secured Notes Due 2028" in vrt
    assert "_debt_ladder.py" in vrt and "not in Yahoo" not in vrt
    # rivals never become dashboard pages
    assert 'id="panel-stock-ABBN.SW"' not in page
    # without rivals or a ladder the page degrades to the old behaviour
    plain = block(gen.generate_html(UNIVERSE, dict(STOCKS, VRT=dict(STOCKS["VRT"], fundamentals=VRT_F)), None, [],
                                    date(2026, 10, 1)), r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert 'class="stat-bench"' not in plain and "not in Yahoo" in plain


def test_rival_that_is_also_a_page_ticker_appears_in_table_without_duplicate_panel():
    from test_stock_analysis import VRT_F
    from test_debt_ladder_and_benchmarks import _rival
    vrt_stock = dict(STOCKS["VRT"], fundamentals=VRT_F)
    universe = json.loads(json.dumps(UNIVERSE))
    assert "SU.PA" in next(t for t in universe["tickers"] if t["ticker"] == "VRT")["rivals"]
    page = gen.generate_html(universe, dict(STOCKS, VRT=vrt_stock), None, [], date(2026, 10, 1),
                             rivals={"SU.PA": _rival("SU.PA", 0.38, 0.18, 30.0)})
    assert page.count('id="panel-stock-SU.PA"') == 1
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Rivals used for comparison" in vrt
    # The "No data this run for SU.PA" note also names it, so pin the table row itself.
    rivals_block = re.search(r'<details class="fa-rivals">.*?</details>', vrt, re.S).group(0)
    assert re.search(r'<td[^>]*>[^<]*SU\.PA', rivals_block)


def test_stock_page_analysis_degrades_without_fundamentals():
    vrt = block(html(), r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "Analysis unavailable" in vrt and "<h2>News</h2>" in vrt


def test_tooltips_use_one_floating_box_not_css_pseudo_element():
    # A CSS ::after box anchored to the term gets clipped by .fa-scroll tables and runs off the screen edge,
    # so definitions are shown in one body-level box placed by script and kept inside the viewport.
    page = html()
    assert '<div id="tipbox" role="tooltip"' in page
    assert ".tip::after" not in gen.CSS
    assert "function placeTip" in page and "innerWidth" in page


# ---------- public (portfolio) render ----------

def _public(**kw):
    kw.setdefault("token", "secret-tok-123")
    return gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 12, 9), public=True, **kw)


def test_public_page_has_no_server_token_or_local_calls():
    page = _public()
    for leak in ("secret-tok-123", "__TOKEN__", "X-AI-Capital-Token", "127.0.0.1", "ai_capital_server.py",
                 'id="outlook-rebuild"', 'id="paste-form"', 'id="upload-form"', "@gmail"):
        assert leak not in page, leak


def test_public_page_drops_supply_chain_and_third_party_sections():
    page = _public()
    nav = block(page, r'<nav class="sidenav"[^>]*>(.*?)</nav>')
    for gone in ("AI Supply Chain", "X Analysts Views", "Bank Research", "Investment Process", "Synthesising Data"):
        assert gone not in nav, gone
    for prefix in ("panel-sc-", "panel-x-", "panel-inst-", "panel-data-", "panel-investment"):
        assert f'id="{prefix}' not in page, prefix
    for t in UNIVERSE["supply_chain"]["tickers"]:
        assert f'id="panel-stock-{t["ticker"]}"' not in page, t["ticker"]


def test_public_page_keeps_cooling_coverage_and_opens_on_about():
    page = _public()
    for t in UNIVERSE["tickers"]:
        assert f'id="panel-stock-{t["ticker"]}"' in page, t["ticker"]
    for n in (1, 2, 3, 4):
        assert f'id="panel-layer-{n}"' in page
    assert 'id="panel-outlook"' not in page  # no successful outlook build passed in
    ok = _public(outlook_env={"status": "ok", "as_of": "2026-12-09", "outlook": {}, "evidence": {}})
    assert 'id="panel-outlook"' in ok and 'id="outlook-rebuild"' not in ok
    first = re.search(r'<nav class="sidenav"[^>]*>\s*<a[^>]*data-section="([^"]+)"', page).group(1)
    assert first == "about" and 'id="panel-about"' in page


def test_tracker_method_link_only_on_public_page():
    assert gen.TRACKER_METHOD_URL in gen.build_earnings_panel("VRT", None, method_url=gen.TRACKER_METHOD_URL)
    assert gen.TRACKER_METHOD_URL not in gen.build_earnings_panel("VRT", None)
    assert "How this tracker works" not in html()


def test_public_page_byline_is_optional_and_escaped():
    assert "class=\"byline\"" not in _public()
    assert "A &amp; B" in _public(byline="A & B")


def test_private_page_unchanged_by_public_flag():
    page = gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 12, 9), token="tok")
    assert 'id="panel-about"' not in page and "AI Supply Chain" in page and '"tok"' in page


def test_public_page_omits_outlook_unless_a_build_succeeded():
    failed = {"status": "failed", "error": "credit balance too low"}
    page = _public(outlook_env=failed)
    assert 'id="panel-outlook"' not in page and 'data-section="outlook"' not in page
    assert "credit balance" not in page


def test_public_page_explains_empty_layer():
    page = _public()
    assert "No picks yet" not in page
    assert "Mapped at industry level" in subnav(page, "layer-4")


def test_public_page_hides_operator_review_note(tmp_path):
    rep = _earnings_report(tmp_path, conf=0.6)
    assert "awaiting your review" in _earn_panel(
        gen.generate_html(UNIVERSE, STOCKS, None, [], date(2026, 10, 1), earnings={"VRT": rep}))
    panel = _earn_panel(_public(earnings={"VRT": rep}))
    assert "awaiting your review" not in panel and "earnings_tracker.py review" not in panel
    assert "Promise tracker" in panel


def test_stock_page_labels_sec_source_and_impairment_addback():
    from test_stock_analysis import VRT_F
    f = dict(VRT_F, sources={"statements": {"annual:EBIT": "SEC", "annual:GrossProfit": "Yahoo"}, "sec_cik": 1,
                             "adjustments": [{"period_end": "2026-09-30", "months": 3,
                                              "item": "goodwill/intangible impairment", "amount": 3.1e9}]})
    page = gen.generate_html(UNIVERSE, dict(STOCKS, VRT=dict(STOCKS["VRT"], fundamentals=f)), None, [], date(2026, 10, 1))
    vrt = block(page, r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "SEC 10-K/10-Q filings (XBRL, as reported); Yahoo for gross profit" in vrt
    assert "EBIT excludes a $3.1B goodwill/intangible impairment (quarter to 2026-09-30)" in vrt
    plain = block(html(), r'<section class="panel" id="panel-stock-VRT"[^>]*>(.*?)</section>')
    assert "SEC 10-K/10-Q" not in plain


def test_what_changed_compares_with_past_snapshot():
    base = {"date": "2026-09-01", "tickers": {"VRT": {"layer": 2, "price": 82.0, "metrics": {}, "quarters": []}},
            "layers": {"2": {"confidence": "low"}},
            "market_figures": [{"label": "Thermal growth", "segment": "Thermal", "measure": "growth_yoy", "unit": "%",
                                "value": 50, "period": "1Q 2026", "is_forecast": False, "refs": []}]}
    env = json.loads(json.dumps(OUTLOOK_ENV))
    env["outlook"]["market_figures"] = [
        {"label": "Thermal growth", "segment": "Thermal", "layer": 0, "measure": "growth_yoy", "value": 40, "unit": "%",
         "period": "2Q 2026", "is_forecast": False, "refs": ["P1:c0"]},
        {"label": "Thermal growth", "segment": "Thermal", "layer": 0, "measure": "growth_yoy", "value": 50, "unit": "%",
         "period": "1Q 2026", "is_forecast": False, "refs": ["P1:c0"]}]
    body = gen.build_outlook_body(env, UNIVERSE, STOCKS, history=[base], run_date=date(2026, 12, 9))
    assert "since 2026-09-01 (14 weeks ago)" in body
    assert "40%</span> in 2Q 2026 against" in body and "(−10 pp)" in body   # consecutive-quarter industry figure
    assert "updated" in body and "conf-low" in body and "conf-medium" in body  # figure rolled; L2 low → medium


def test_outlook_opens_with_theme_map():
    env = json.loads(json.dumps(OUTLOOK_ENV))
    env["outlook"]["market_figures"] = [
        {"label": "GB300", "segment": "AI rack density", "layer": 0, "measure": "rack_density", "value": 142,
         "unit": "kW", "period": "2026", "is_forecast": False, "refs": ["P1:c0"]},
        {"label": "CBRE", "segment": "Capacity", "layer": 3, "measure": "capacity", "value": 7481, "unit": "MW",
         "period": "H1 2026", "is_forecast": False, "refs": ["P1:c0"]},
        {"label": "JLL", "segment": "Capacity", "layer": 3, "measure": "capacity", "value": 66, "unit": "GW",
         "period": "H1 2026", "is_forecast": False, "refs": ["P1:c0"]}]
    panel = block(full(outlook_env=env), r'<section class="panel" id="panel-outlook"[^>]*>(.*?)</section>')
    assert panel.index('class="tm"') < panel.index('id="ol-1"')   # map sits under the title, before block 1
    assert "142 kW" in panel and "66 GW" in panel and "7,481 MW" not in panel.split('id="ol-1"')[0]
    assert 'data-panel="panel-stock-VRT"' in panel.split('id="ol-1"')[0] and "How they compete" in panel
