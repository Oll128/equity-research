"""
Render the AI Physical Capital Stock Picks dashboard as one self-contained HTML file.

Inputs (all optional except the universe — missing ones render as "unavailable"):
    tools/ai_capital_universe.json
    .tmp/ai_capital_stock_data_<DATE>.json
    .tmp/ai_capital_feed_<DATE>.json
    data/ai_capital/  (Library of pasted documents + syntheses, research papers,
                       outlook/latest.json from build_cooling_outlook.py,
                       x_analysts/ from scrape_x_analysts.py + build_x_analyst_digest.py,
                       institutional/ from discover_bank_research.py + build_institutional_view.py)

Output:
    .tmp/ai_capital_dashboard_<DATE>.html

Usage:
    python tools/generate_ai_capital_dashboard.py [--date YYYY-MM-DD]

Look follows .impeccable.md; structure follows the tweet-tracker dashboard
(generate_dashboard.py): left sidebar of sections → sub-sidebar → panel.
"""

import argparse
import html as html_mod
import json
import math
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402
import _earnings as er  # noqa: E402
import _institutional as inst  # noqa: E402
import _stock_analysis as sa
import _cooling_snapshots as snap  # noqa: E402
import build_cooling_outlook as outlook  # noqa: E402
import build_institutional_view as inst_view  # noqa: E402
import build_x_analyst_digest as xdigest  # noqa: E402
import earnings_tracker as etrack  # noqa: E402
import fetch_earnings_transcripts as fet  # noqa: E402
import ingest_paper as ingest  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"
TMP_DIR = PROJECT_ROOT / ".tmp"
DATA_ROOT = store.DATA_ROOT

DATA_VIEWS = [
    ("panel-data-feed", "Feed"),
    ("panel-data-research", "Research Assistant"),
    ("panel-data-library", "Library"),
]


def esc(value):
    return "" if value is None else html_mod.escape(str(value), quote=True)


def load_universe(path=UNIVERSE_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------- formatting ----------

def _sym(currency, symbol=True):
    if not symbol:
        return ""
    return "$" if currency in (None, "USD") else f"{currency} "


def fmt_money(n, currency="USD", symbol=True):
    if n is None:
        return "—"
    sym = _sym(currency, symbol)
    return f"{sym}{n:,.0f}" if abs(n) >= 10000 else f"{sym}{n:,.2f}"


def fmt_big(n, currency="USD", symbol=True):
    if n is None:
        return "—"
    sym = _sym(currency, symbol)
    for div, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(n) >= div:
            return f"{sym}{n / div:,.1f}{suffix}"
    return f"{sym}{n:,.0f}"


def fmt_ratio(n):
    return "—" if n is None else f"{n:.1f}"


def fmt_pct(n, already_pct=False):
    if n is None:
        return "—"
    v = n if already_pct else n * 100
    return f"{v:+.1f}%"


def _ok(stock):
    return bool(stock and stock.get("fetch_success"))


def _closes(stock):
    return [c for c in _finite((stock.get("price_history") or {}).get("close")) if c is not None]


SIX_MONTHS = 126  # trading sessions shown on the price chart and used for the 6M move
QUARTER_SESSIONS = 63  # ~13 weeks: the Outlook's rolling-quarter price move
SMA_WINDOW = 200


def sma200(stock, window=SMA_WINDOW, slope_lag=20):
    """200-day simple moving average of daily closes: {sma, pct (last vs SMA, %), slope (SMA change over
    `slope_lag` sessions, %)}, or None when the history is shorter than the window."""
    if not _ok(stock):
        return None
    closes = _closes(stock)
    if len(closes) < window:
        return None
    avg = sum(closes[-window:]) / window
    last = (stock.get("financials") or {}).get("current_price") or closes[-1]
    prior = (sum(closes[-window - slope_lag:-slope_lag]) / window) if len(closes) >= window + slope_lag else None
    return {"sma": avg, "pct": (last / avg - 1) * 100 if avg else None,
            "slope": (avg / prior - 1) * 100 if prior else None}


def sma_series(closes, window=SMA_WINDOW):
    """Rolling SMA aligned to `closes` (None until the window fills); NaN/None closes are skipped."""
    out, buf = [], []
    for c in closes:
        if c is not None:
            buf.append(c)
        out.append(round(sum(buf[-window:]) / window, 2) if len(buf) >= window and c is not None else None)
    return out


def stock_returns(stock):
    """% moves from the price history: 1D (Yahoo's day change), 1M (~21 sessions back), 3M (~63 back), 6M (~126 back)."""
    if not _ok(stock):
        return {"1d": None, "1m": None, "3m": None, "6m": None}
    closes = _closes(stock)
    last = (stock.get("financials") or {}).get("current_price") or (closes[-1] if closes else None)

    def move(base):
        return (last / base - 1) * 100 if last and base else None
    return {"1d": (stock.get("financials") or {}).get("day_change_pct"),
            "1m": move(closes[-22]) if len(closes) >= 22 else None,
            "3m": move(closes[-QUARTER_SESSIONS - 1]) if len(closes) > QUARTER_SESSIONS else None,
            "6m": move(closes[-SIX_MONTHS - 1] if len(closes) > SIX_MONTHS else closes[0]) if closes else None}


def chg(v, already_pct=True):
    """A signed % move, coloured by direction; the sign carries the meaning without colour."""
    if v is None:
        return '<span class="chg flat mono">—</span>'
    pct = v if already_pct else v * 100
    cls = "up" if pct > 0.05 else "down" if pct < -0.05 else "flat"
    return f'<span class="chg {cls} mono">{pct:+.1f}%</span>'


def _avg(values):
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


# ---------- generic synthesis view ----------

def _humanise(key):
    s = str(key).replace("_", " ")
    return s[:1].upper() + s[1:]


def render_value(value):
    if isinstance(value, dict):
        rows = "".join(f"<dt>{esc(_humanise(k))}</dt><dd>{render_value(v)}</dd>" for k, v in value.items())
        return f'<dl class="kv">{rows}</dl>'
    if isinstance(value, list):
        if not value:
            return '<span class="dim">—</span>'
        return "<ul>" + "".join(f"<li>{render_value(v)}</li>" for v in value) + "</ul>"
    if value is None:
        return '<span class="dim">—</span>'
    return esc(value)


# ---------- navigation ----------

def _tickers_in_layer(universe, number):
    return [t for t in universe["tickers"] if t["layer"] == number]


def _sc(universe):
    return universe.get("supply_chain") or {"layers": [], "tickers": []}


def _sc_tickers_in_layer(universe, number):
    return [t for t in _sc(universe)["tickers"] if t["layer"] == number]


def _sc_cross_links(universe, number):
    """Supply-chain tickers owned by another layer that also list this one."""
    return [t for t in _sc(universe)["tickers"] if number in t.get("also_layers", [])]


def all_tickers(universe):
    """(chain, ticker cfg) for every tracked stock: cooling first, then the supply chain."""
    return [("cooling", t) for t in universe["tickers"]] + [("supply_chain", t) for t in _sc(universe)["tickers"]]


def _x_panel_id(env):
    return f"panel-x-{env['date']}"


def _default_panel(section, x_days=()):
    if section["kind"] == "data":
        return DATA_VIEWS[0][0]
    if section["kind"] == "layer":
        return f"panel-layer-{section['layer']}"
    if section["kind"] == "sc_layer":
        return f"panel-sc-{section['layer']}"
    if section["kind"] == "x_analysts":
        return _x_panel_id(x_days[0][0]) if x_days else "panel-x-empty"
    if section["kind"] == "institutional":
        return "panel-inst-consensus"
    return f"panel-{section['id']}"


def _plural(n, word, plural=None):
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _x_day_label(env):
    d = datetime.strptime(env["date"], "%Y-%m-%d")
    label = f'{d.strftime("%a")} {d.day} {d.strftime("%b")}'
    if env.get("status") == "ok":
        dg = env.get("digest") or {}
        n = len(dg.get("supply_chain_takes") or []) + len(dg.get("cooling_takes") or [])
        return label, f"{n} take{'s' if n != 1 else ''}", n == 0
    return label, str(env.get("status")), True


def build_sidenav(universe, x_days=()):
    links = "".join(
        f'<p class="nav-group">{esc(s["label"])}</p>' if s["kind"] == "group" else
        f'<a href="#" data-section="{esc(s["id"])}" data-default-panel="{esc(_default_panel(s, x_days))}">'
        f'{esc(s["label"])}</a>'
        for s in universe["sections"]
    )
    return f'<nav class="sidenav" aria-label="Sections">{links}</nav>'


def _ticker_link(t, stocks, earnings=None):
    s = (stocks or {}).get(t["ticker"])
    move = chg(stock_returns(s)["1d"]) if _ok(s) else '<span class="chg flat mono">n/a</span>'
    row = (f'<a href="#" data-panel="panel-stock-{esc(t["ticker"])}" class="tk-row">'
           f'<span class="mono tk">{esc(t["ticker"])}</span><span class="nm">{esc(t["short_name"])}</span>{move}</a>')
    if t["ticker"] not in (earnings or {}):
        return row
    # Earnings tracker lives with the company it covers: an indented link directly under its ticker row.
    rep = earnings[t["ticker"]] or {}
    return row + (f'<a href="#" data-panel="panel-earnings-{esc(t["ticker"])}" class="tk-sub">Earnings calls '
                  f'<span class="day-sub mono">· {_plural(len(rep.get("extracted", [])), "call")}</span></a>')


def build_subnavs(universe, x_days=(), inst_counts=None, stocks=None, earnings=None):
    out = []
    for s in universe["sections"]:
        if s["kind"] == "group":
            continue
        if s["kind"] == "data":
            inner = "".join(f'<a href="#" data-panel="{pid}">{esc(label)}</a>' for pid, label in DATA_VIEWS)
        elif s["kind"] == "layer":
            inner = f'<a href="#" data-panel="panel-layer-{s["layer"]}">Overview</a>'
            tickers = _tickers_in_layer(universe, s["layer"])
            if tickers:
                inner += '<p class="subnav-label sub">Names · 1D</p>' + "".join(_ticker_link(t, stocks, earnings) for t in tickers)
            else:
                inner += '<p class="subnav-empty">No picks yet</p>'
        elif s["kind"] == "sc_layer":
            inner = (f'<a href="#" data-panel="panel-sc-{s["layer"]}">Overview</a>'
                     '<p class="subnav-label sub">Names · 1D</p>'
                     + "".join(_ticker_link(t, stocks, earnings) for t in _sc_tickers_in_layer(universe, s["layer"])))
        elif s["kind"] == "outlook":
            inner = '<a href="#" data-panel="panel-outlook">Current &amp; future outlook</a>'
        elif s["kind"] == "about":
            inner = '<a href="#" data-panel="panel-about">Scope &amp; method</a>'
        elif s["kind"] == "x_analysts":
            inner = ""
            for env, _day in x_days:
                label, sub, dim = _x_day_label(env)
                cls = ' class="dim-day"' if dim else ""
                inner += (f'<a href="#" data-panel="{esc(_x_panel_id(env))}"{cls}>'
                          f'{esc(label)} <span class="day-sub">· {esc(sub)}</span></a>')
            inner = inner or '<p class="subnav-empty">No days scraped yet</p>'
        elif s["kind"] == "institutional":
            counts = inst_counts or {}
            inner = '<a href="#" data-panel="panel-inst-consensus">Cross-bank view</a>' + "".join(
                f'<a href="#" data-panel="panel-inst-{esc(bid)}">{esc(name)} '
                f'<span class="day-sub">· {counts.get(bid, 0)}</span></a>'
                for bid, name in inst.bank_names().items())
            inner += '<a href="#" data-panel="panel-inst-sources">Sources</a>'
        else:
            inner = '<p class="subnav-empty">Built separately</p>'
        out.append(f'<div class="subnav" data-section="{esc(s["id"])}" hidden>'
                   f'<p class="subnav-label">{esc(s["label"])}</p>{inner}</div>')
    return '<aside class="subnav-col" aria-label="Section contents">' + "".join(out) + "</aside>"


# ---------- panels ----------

def _panel(pid, body):
    return f'<section class="panel" id="{pid}" hidden>{body}</section>'


COMPS_COLS = ("Ticker", "Company", "Ccy", "Last", "1D", "1M", "3M", "6M", "vs 200D", "Mkt cap", "P/E", "Fwd P/E", "Rev growth", "Margin")


def _comps_row(t, stock, note=""):
    target = f'href="#" data-panel="panel-stock-{esc(t["ticker"])}"'
    head = (f'<td class="tk"><a {target}><span class="mono">{esc(t["ticker"])}</span></a></td>'
            f'<td class="co"><a {target} class="co-name" title="{esc(t["name"])}">{esc(t.get("short_name") or t["name"])}</a>{note}</td>')
    if not _ok(stock):
        return f'<tr>{head}<td colspan="{len(COMPS_COLS) - 2}" class="na">Data unavailable</td></tr>'
    f, r = stock.get("financials") or {}, stock_returns(stock)
    cur = f.get("currency")
    cells = [esc(cur or "—"), esc(fmt_money(f.get("current_price"), symbol=False)),
             chg(r["1d"]), chg(r["1m"]), chg(r["3m"]), chg(r["6m"]), chg((sma200(stock) or {}).get("pct")),
             esc(fmt_big(f.get("market_cap"), symbol=False)), esc(fmt_ratio(f.get("pe_ratio"))),
             esc(fmt_ratio(f.get("forward_pe"))), chg(f.get("revenue_growth"), already_pct=False),
             esc(fmt_pct(f.get("profit_margin")))]
    return f'<tr>{head}' + "".join(f'<td class="num mono">{c}</td>' for c in cells) + "</tr>"


def build_comps_table(tickers, stocks, cross=()):
    """Trading comps for a layer: one row per name, cross-listed names under their own sub-header."""
    if not tickers and not cross:
        return '<p class="dim">No picks yet in this layer.</p>'
    stocks = stocks or {}
    th = "".join(f'<th{" class=num" if i > 2 else ""}>{c}</th>' for i, c in enumerate(COMPS_COLS))
    rows = "".join(_comps_row(t, stocks.get(t["ticker"])) for t in tickers)
    if cross:
        rows += f'<tr class="sub-head"><th colspan="{len(COMPS_COLS)}">Also active here</th></tr>' + "".join(
            _comps_row(t, stocks.get(t["ticker"]), f' <span class="badge">primary: layer {t["layer"]}</span>')
            for t in cross)
    moves = [stock_returns(stocks.get(t["ticker"]))["1d"] for t in tickers]
    foot = (f'<tfoot><tr><td colspan="3">Equal-weight average · {_plural(len(tickers), "name")}</td>'
            f'<td></td><td class="num mono">{chg(_avg(moves))}</td><td colspan="{len(COMPS_COLS) - 5}"></td></tr></tfoot>'
            if tickers else "")
    return (f'<div class="table-scroll"><table class="comps"><thead><tr>{th}</tr></thead>'
            f'<tbody>{rows}</tbody>{foot}</table></div>'
            '<p class="ref">Prices in local currency, last close · 1M/3M/6M from the daily price history · '
            'vs 200D = last price against its 200-day simple moving average · '
            '[ref: Yahoo Finance]</p>')


def _roles(tickers, key="descriptor"):
    if not tickers:
        return ""
    return ('<h2>What each company does here</h2><dl class="roles">' + "".join(
        f'<dt><a href="#" data-panel="panel-stock-{esc(t["ticker"])}" class="mono">{esc(t["ticker"])}</a></dt>'
        f'<dd>{esc(t.get(key) or t["descriptor"])}</dd>' for t in tickers) + "</dl>")


def build_layer_panel(universe, layer, outlook_env=None, stocks=None):
    tickers = _tickers_in_layer(universe, layer["number"])
    body = (f'<p class="eyebrow">Physical Buildout · Cooling layer {layer["number"]}</p>'
            f'<h1>{esc(layer["name"])}</h1>'
            f'<p class="lede">{esc(layer["description"])}</p>'
            f'<h2>Trading comps</h2>{build_comps_table(tickers, stocks)}'
            + _roles(tickers)
            + build_layer_research(outlook_env, layer["number"])
            + f'<p class="caveat">{esc(universe["market_share_caveat"])}</p>')
    return _panel(f"panel-layer-{layer['number']}", body)


def build_sc_layer_panel(universe, layer, stocks=None):
    tickers = _sc_tickers_in_layer(universe, layer["number"])
    cross = _sc_cross_links(universe, layer["number"])
    facts = [("Economic profile", layer.get("economic_profile")), ("Role of photonics", layer.get("role_of_photonics")),
             ("Share of AI capex", layer.get("capex_share"))]
    body = (f'<p class="eyebrow">AI Supply Chain · Layer {layer["number"]}</p>'
            f'<h1>{esc(layer["name"])}</h1>'
            '<dl class="facts">' + "".join(f"<div><dt>{esc(k)}</dt><dd>{esc(v)}</dd></div>" for k, v in facts if v)
            + "</dl>"
            f'<h2>Trading comps</h2>{build_comps_table(tickers, stocks, cross)}'
            + _roles(tickers, "role")
            + f'<p class="caveat">{esc(_sc(universe).get("source", ""))}</p>')
    return _panel(f"panel-sc-{layer['number']}", body)


def build_layer_research(outlook_env, number):
    """'From the research' excerpt: this layer's slice of the latest outlook."""
    out = (outlook_env or {}).get("outlook") or {}
    entry = next((l for l in out.get("layers", []) if l.get("layer") == number), None)
    if not entry:
        return ""
    ev = outlook_env.get("evidence", {})
    return (f'<h2>From the research <span class="badge conf-{esc(_slug(entry.get("confidence")))}">'
            f'{esc(entry.get("confidence"))}</span></h2>'
            f'<h3>Now</h3>{_claims(entry.get("current_state"), ev)}'
            f'<h3>Next 12–36 months</h3>{_claims(entry.get("outlook_12_36m"), ev)}'
            f'<p class="ref"><a href="#" data-panel="panel-outlook">Full outlook →</a> · '
            f'as of {esc(outlook_env.get("as_of"))}</p>')


def _finite(values):
    """NaN/inf → None: json.dumps would emit bare NaN, which JSON.parse rejects (non-US listings
    carry NaN closes on local holidays). Chart.js draws None as a gap."""
    return [v if isinstance(v, (int, float)) and math.isfinite(v) else None for v in values or []]


def build_next_call(stock):
    """'Next earnings call' line. Absent key (older data file) → nothing; None → 'date unavailable'."""
    if not stock or "next_earnings" not in stock:
        return ""
    ne = stock["next_earnings"]
    label = '<span class="stat-label">Next earnings call</span> '
    if not ne:
        return f'<p class="next-call">{label}<span class="dim">date unavailable</span></p>'
    when = datetime.strptime(ne["date"], "%Y-%m-%d").strftime("%a %-d %b %Y")
    if ne["status"] == "confirmed":
        badge = '<span class="badge confirmed">confirmed</span>'
        src = (f'<a href="{esc(ne["url"])}" target="_blank" rel="noopener">{esc(ne["source"])}</a>'
               if ne.get("url") else esc(ne["source"]))
    else:
        badge = '<span class="badge estimated">estimated</span>'
        src = f'{esc(ne["source"])} · unconfirmed until the company announces it'
    return f'<p class="next-call">{label}<span class="mono when">{esc(when)}</span> {badge} <span class="ref">[ref: {src}]</span></p>'


def build_stock_panel(universe, ticker_cfg, stock, chain="cooling", has_earnings=False, rivals=None):
    layers = _sc(universe)["layers"] if chain == "supply_chain" else universe["layers"]
    layer = next(l for l in layers if l["number"] == ticker_cfg["layer"])
    prefix = "AI Supply Chain · Layer" if chain == "supply_chain" else "Cooling layer"
    f = (stock or {}).get("financials") or {}
    meta = " · ".join(esc(x) for x in (ticker_cfg.get("exchange"), f.get("currency") or ticker_cfg.get("currency"),
                                         f.get("industry")) if x)
    head = (f'<p class="eyebrow">{prefix} {layer["number"]} · {esc(layer["name"])}</p>'
            f'<h1>{esc(ticker_cfg["name"])} <span class="mono ticker">{esc(ticker_cfg["ticker"])}</span></h1>'
            + (f'<p class="ref">{meta}</p>' if meta else "")
            + f'<p class="lede">{esc(ticker_cfg["descriptor"])}</p>'
            + build_next_call(stock)
            + (f'<p class="ref"><a href="#" data-panel="panel-earnings-{esc(ticker_cfg["ticker"])}">'
               'Earnings call tracker →</a></p>' if has_earnings else ""))
    pid = f"panel-stock-{esc(ticker_cfg['ticker'])}"
    if not _ok(stock):
        reason = (stock or {}).get("error") or "no stock data file for this date"
        return _panel(pid, head + f'<p class="unavailable">Data unavailable — {esc(reason)}</p>')

    cur = f.get("currency")
    r = stock_returns(stock)
    sma = sma200(stock)
    hist = stock.get("price_history", {})
    all_close = _finite(hist.get("close", []))
    chart_dates, chart_close = hist.get("dates", [])[-SIX_MONTHS:], all_close[-SIX_MONTHS:]
    chart_sma = sma_series(all_close)[-SIX_MONTHS:]
    price, prev = f.get("current_price"), f.get("previous_close")
    abs_move = f" {price - prev:+,.2f}" if price is not None and prev else ""
    quote = (f'<div class="quote"><div class="last"><span class="price mono">{esc(fmt_money(price, cur))}</span>'
             f'<span class="mono abs">{esc(abs_move)}</span> {chg(r["1d"])}</div>'
             '<dl class="moves">' + "".join(f"<div><dt>{k}</dt><dd>{chg(r[key])}</dd></div>"
                                          for k, key in (("1D", "1d"), ("1M", "1m"), ("3M", "3m"), ("6M", "6m")))
             + f"<div><dt>vs 200D</dt><dd>{chg((sma or {}).get('pct'))}</dd></div></dl>"
             + _range_bar(price, f.get("fifty_two_week_low"), f.get("fifty_two_week_high"), cur) + "</div>")
    stats = [
        ("Market cap", fmt_big(f.get("market_cap"), cur)),
        ("Revenue (TTM)", fmt_big(f.get("revenue"), f.get("financial_currency") or cur)),
        ("Revenue growth", fmt_pct(f.get("revenue_growth"))),
        ("Profit margin", fmt_pct(f.get("profit_margin"))),
        ("P/E", fmt_ratio(f.get("pe_ratio"))),
        ("Forward P/E", fmt_ratio(f.get("forward_pe"))),
        ("EPS (TTM)", "—" if f.get("eps") is None else f"{f['eps']:,.2f}"),
        ("Beta", fmt_ratio(f.get("beta"))),
        ("200-day SMA", "—" if not sma else fmt_money(sma["sma"], cur)),
        ("200D SMA trend (20d)", "—" if not sma or sma["slope"] is None
         else f'{sma["slope"]:+.1f}% · ' + ("rising" if sma["slope"] > 0.5 else "falling" if sma["slope"] < -0.5
                                            else "flat")),
    ]
    grid = "".join(f'<div class="stat"><span class="stat-label">{esc(k)}</span>'
                   f'<span class="stat-value mono">{esc(v)}</span></div>' for k, v in stats)
    news = stock.get("news") or []
    news_html = ("".join(
        f'<li><a href="{esc(n.get("link"))}" target="_blank" rel="noopener">{esc(n.get("title"))}</a> '
        f'<span class="ref">[ref: {esc(n.get("publisher"))}, {esc(n.get("published"))}]</span></li>'
        for n in news) if news else '<li class="dim">No tier-1 news in the last fetch.</li>')
    body = (head + quote
            + '<div class="chart-head"><h2>Price, 6 months</h2>'
              f'<span class="ref">Daily close{" · dashed: 200-day SMA" if sma else ""} · {esc(cur or "")}</span></div>'
            + f'<div class="chart-wrap"><canvas data-dates="{esc(json.dumps(chart_dates))}" '
              f'data-close="{esc(json.dumps(chart_close))}" data-sma="{esc(json.dumps(chart_sma))}" '
              'aria-label="6-month price with 200-day SMA"></canvas></div>'
            + f'<h2>Key data</h2><div class="stat-grid">{grid}</div>'
            + ('' if sa.analyse(stock) else f'<h2>News</h2><ul class="news">{news_html}</ul>')
            + '<p class="ref">[ref: Yahoo Finance]</p>'
            + build_analysis(stock, ticker_cfg["ticker"], has_earnings,
                             rivals=(sa.rival_benchmarks(rivals, ticker_cfg["rivals"]) if ticker_cfg.get("rivals")
                                     else None),
                             margins=(chain == "cooling"),
                             # supply-chain pages pass True so their old ladder fallback text is unchanged
                             sec_filer=(ticker_cfg.get("sec_filer", False) if chain == "cooling" else True)))
    return _panel(pid, body)


# ---------- fundamental analysis (six pillars, per stock) ----------

# Hover definitions. Keep each to what the term is + how to read it; no advice.
FA_TIPS = {
    # pillar headings: why each one matters (the user's ranking)
    "p_roic": "Strongest sign of business quality. A company that earns well above its cost of capital, year after "
              "year, usually has something competitors can't copy — the moat question lives here.",
    "p_fcf": "Tests whether reported profits are real. Accounting earnings can be flattered; cash in the bank "
             "after reinvestment is much harder to fake.",
    "p_growth": "Growth only creates value if it is paid for sensibly. Organic growth funded from internal cash "
                "is the highest quality; growth bought with debt or new shares is weaker.",
    "p_balance": "A great business with the wrong capital structure can still wipe out the equity. Leverage and "
                 "refinancing needs decide whether a bad year is survivable.",
    "p_valuation": "What you pay matters. Multiples show the price; the reverse DCF asks the better question — what "
                   "growth is the market already assuming?",
    "p_revisions": "Shapes the timing. Shares tend to follow the direction of earnings estimates, and news flow "
                   "is what moves those estimates.",
    # 1. ROIC
    "roic": "Return on invested capital: after-tax operating profit (NOPAT) ÷ the capital tied up in the business "
            "(debt + equity, net of excess cash). Here: EBIT × (1 − tax rate) ÷ average invested capital.",
    "nopat": "Net operating profit after tax: EBIT × (1 − tax rate). The profit the business makes before "
             "financing choices, so it is comparable across capital structures.",
    "invested_capital": "Total capital funding the operations — shareholders' equity plus borrowings, as reported "
                        "at the fiscal year end (SEC 10-K for US filers, Yahoo otherwise; lease liabilities excluded "
                        "for SEC filers).",
    "hurdle": "Years where ROIC beat a 10% hurdle — a rough stand-in for the cost of capital. Consistently above "
              "it means the company is creating value, not just growing.",
    "incremental_roic": "Extra NOPAT earned per extra dollar of capital invested over the period. Shows whether new "
                        "projects earn as much as the old ones — the best test of whether high returns can last.",
    "gross_margin": "Gross profit ÷ revenue, where gross profit is revenue minus the direct cost of making what was "
                    "sold (materials, factory labour, freight). It measures pricing power: how much customers pay "
                    "above what the product costs to build. Stable or rising gross margins suggest a moat.",
    # 1b. margins
    "p_margins": "How much of each dollar of sales the company keeps, at two levels. Gross margin is set by pricing "
                 "and production cost; operating margin also takes off overheads (sales, admin, R&D). Together "
                 "they show where profit is made or lost.",
    "operating_margin": "Operating income ÷ revenue. What is left after direct costs and all running overheads "
                        "(selling, general & admin, R&D), before interest and tax. It shows how efficiently the "
                        "whole business is run, not just the product.",
    "opex_ratio": "Gross margin minus operating margin: overheads as a share of revenue. If this falls while sales "
                  "grow, the company has operating leverage — costs are fixed-ish and each new sale is more profitable.",
    "margin_change": "Change in the margin from the first to the last fiscal year shown, in percentage points (pp). "
                     "Under 1 pp either way is treated as stable.",
    "incremental_margin": "Extra operating profit ÷ extra revenue between the first and last fiscal year. If it is "
                          "above the operating margin, growth is making the business more profitable, not less.",
    "margin_yoy": "Change against the same quarter a year earlier, in percentage points. Comparing like quarters "
                  "removes seasonal swings.",
    "margin_peers": "The same two margins for each named rival, computed from the same sources exactly as for this "
                    "stock (trailing twelve months). Margins are best judged against companies selling similar things.",
    "gm_range": "Gap between the highest and lowest annual gross margin in the period. A narrow range means "
                "steady pricing power.",
    # industry benchmarks + debt ladder
    "rivals": "Median of the named rivals listed under 'Rivals used for comparison', each computed from the same sources "
              "with exactly the same formula as this stock's figure, so the comparison is like for like. A median "
              "ignores one outlier rival; rivals with no value (or a negative multiple) are left out.",
    "ladder": "Principal due in each of the next five fiscal years, from the debt note of the latest 10-K (SEC "
              "XBRL, read with EdgarTools). A single large year is a 'maturity wall': it must be repaid or "
              "refinanced, so check that cash and cash flow could cover it if credit markets were shut.",
    "instruments": "The individual loans and bonds behind the schedule, as tagged in the 10-K, at carrying amount "
                   "(face amount where no carrying amount is tagged). The year in the name is the final maturity.",
    # 2. FCF
    "fcf": "Free cash flow: operating cash flow minus capital expenditure. The cash left for owners after the "
           "business has paid to sustain and grow itself.",
    "conversion": "FCF ÷ net income. Around 100% or more means accounting profit is turning into cash; well "
                  "below means profit is tied up in working capital, capex or accruals.",
    "cum_conversion": "Total FCF ÷ total net income across all years shown. Smooths out one-off swings in a single year.",
    "net_income": "Profit after all costs, interest and tax, as reported.",
    "fcf_margin": "FCF ÷ revenue. How many cents of free cash each dollar of sales produces.",
    "capex_intensity": "Capital expenditure ÷ revenue. Higher means the business needs more reinvestment to grow.",
    "sbc_share": "Stock-based compensation ÷ FCF. SBC is a real cost paid in shares rather than cash, so it "
                 "flatters FCF; above ~10% is worth noting.",
    # 3. Growth
    "rev_cagr": "Compound annual growth rate of revenue between the first and last fiscal year shown.",
    "latest_growth": "Revenue growth in the most recent quarter versus the same quarter a year earlier (Yahoo).",
    "mix": "Acquisition spend as a share of the period's FCF: under 25% → mostly organic; 25–75% → organic plus "
           "meaningful M&A; over 75% → acquisition-led. A proxy — the company's own 'organic growth' figure is "
           "the precise measure.",
    "funded_by": "Where the money for growth came from: internal cash (FCF covered acquisitions and buybacks), new "
                 "debt (net borrowing rose) or share issuance (share count up more than 2%).",
    "acquisitions": "Cash spent buying businesses over the period (cash-flow statement).",
    "buybacks": "Cash spent repurchasing the company's own shares over the period.",
    "cum_fcf": "Total free cash flow generated over the same years.",
    "net_debt_raised": "Debt issued minus debt repaid over the period. Positive means borrowing funded part of the spend.",
    "equity_raised": "Cash raised by issuing new shares over the period.",
    "share_change": "Change in shares outstanding from the first to the last year. Rising = dilution; falling = buybacks.",
    # 4. Balance sheet
    "net_debt": "Total debt minus cash. Negative = net cash: the company could repay all its debt today.",
    "nd_ebitda": "Net debt ÷ trailing EBITDA — years of operating cash profit needed to repay debt. Under 1× low, "
                 "1–2.5× moderate, 2.5–4× elevated, over 4× high.",
    "ebitda": "Earnings before interest, tax, depreciation and amortisation — a rough proxy for operating cash profit.",
    "interest_cover": "Trailing EBIT ÷ last fiscal year's interest expense. How many times operating profit covers "
                      "the interest bill; under 3× is thin.",
    "due_12m": "Debt that falls due within 12 months, as a share of total debt. A large share means near-term "
               "refinancing risk if credit markets tighten.",
    "current_ratio": "Current assets ÷ current liabilities. Above 1 means short-term assets cover short-term bills.",
    # 5. Valuation
    "pe": "Price ÷ trailing 12-month earnings per share. What you pay for each dollar of past profit.",
    "fwd_pe": "Price ÷ consensus earnings per share for the next 12 months.",
    "fcf_yield": "Trailing FCF ÷ market cap. The cash return the business generates on today's price; compare "
                 "with bond yields.",
    "ev_ebit": "Enterprise value ÷ trailing EBIT. Like P/E but includes debt and cash, so it compares companies "
               "with different balance sheets fairly.",
    "ev_ebitda": "Enterprise value ÷ trailing EBITDA.",
    "market_cap": "Share price × shares outstanding: the market value of the equity.",
    "ev": "Enterprise value: market cap + debt − cash. The price of the whole business, not just the equity.",
    "reverse_dcf": "Runs a discounted-cash-flow model backwards: instead of guessing growth to get a value, it "
                   "finds the FCF growth rate (for 10 years, then 3% forever) that makes the model equal today's "
                   "enterprise value. That is the growth the price already assumes.",
    "discount_rate": "The annual return an investor demands — used to discount future cash to today. Higher rate "
                     "→ the price needs more growth to justify it.",
    # 6. Revisions
    "eps_trend": "Consensus EPS estimate for the period now versus 30 and 90 days ago. Rising estimates usually "
                 "pull the share price with them.",
    "revisions": "Number of analysts who raised vs cut their EPS estimate for this and next fiscal year in the last 30 days.",
    "target": "Average analyst 12-month price target and the gap to today's price.",
    "rating_changes": "Recent broker rating and price-target changes (Yahoo, last 120 days). Direction of travel "
                      "matters more than any single call.",
    "news_flow": "Upcoming catalysts and tier-1 headlines that can move estimates.",
    # earnings-call page
    "e_results": "What the company reported on the latest call, against the quarter before and the same quarter "
                 "a year earlier. Numbers are read from the transcript; every change is computed here.",
    "qoq": "Quarter on quarter: change against the immediately preceding quarter. Percentages change in % terms; "
           "margins and growth rates change in percentage points (pp).",
    "e_sources": "Where every number on this page comes from, and the state of the processing behind it.",
    "e_guidance": "What management expects for coming periods, compared with what it said on the previous call. "
                  "Raising guidance is the clearest signal of confidence a company can give.",
    "verdict": "Computed here from the guidance midpoints: within ±0.5% of the prior midpoint = maintained; above = "
               "raised; below = cut; new = first time guided; not repeated = guided last call but dropped this call.",
    "e_tone": "How management talks, not just what it says. Rising hedging or more dodged analyst questions often "
              "comes before bad news; the trend across calls matters more than one call.",
    "deflected": "Analyst questions judged not answered (deflected) or only partly answered. Graded from the "
                 "transcript; the quotes below show each one. Analyst sign-offs that ask nothing (no question mark, "
                 "25 words or fewer — e.g. “Got it. Thank you.”) are not counted as questions.",
    "hedge_rate": "Hedge words (may, could, uncertain …) per 1,000 words of management speech. Compare prepared "
                  "remarks with Q&A: a big gap means management is less sure when questioned.",
    "e_promises": "Specific commitments management made on a call — projects, targets, deals — followed across later "
                  "calls to see which were delivered and which quietly disappeared.",
    "went_silent": "Not mentioned on the latest call and not marked delivered. Not necessarily bad — some simply "
                   "happened without being called out — but worth checking.",
    "yoy": "Year on year: change against the same quarter last year — strips out seasonality.",
    "ol_brief": "The headline conclusions of the research, with the market figures that carry them. Each point cites "
                "the excerpt it came from.",
    "ol_changes": "Two comparisons. First, each company's latest reported quarter against the quarter before, and any "
                  "industry figure the research gives for two consecutive quarters. Second, the whole dashboard against "
                  "the weekly snapshot from about a quarter (13 weeks) ago: figures, confidence ratings and prices.",
    "ol_market": "Growth rates, forecasts and market sizes exactly as each source states them — not recomputed. "
                 "Forecasts are shaded differently from reported actuals.",
    "ol_layers": "Each cooling layer: what is true now, what the sources expect over 12–36 months, what drives it and "
                 "what could go wrong. Confidence reflects how much evidence the layer has, not how good it looks.",
    "ol_names": "How the listed companies compare on growth, profitability, returns and what their price already "
                "assumes, next to what the research implies for each. Analytical, not a recommendation.",
    "ol_agree": "Where two or more sources say the same thing, and where they give different numbers, timelines or "
                "conclusions — with a view on which is better supported (recency, method, sample).",
    "ol_news": "The most important research claims tested against recent company and industry headlines. "
               "\"No match\" means no headline speaks to the claim — not that it is wrong.",
    "ol_verdict": "Supported: a headline backs the claim. Contradicted: a headline cuts against it. No match: no "
                  "recent headline speaks to it either way.",
    "ol_gaps": "What the evidence does not yet cover, to source before the next rebuild, plus the sources used.",
}


def tip(label, key):
    """A term with a hover / focus definition. Visible label plus a screen-reader copy of the definition."""
    text = FA_TIPS[key]
    return (f'<span class="tip" tabindex="0" data-tip="{esc(text)}">{esc(label)}'
            f'<span class="sr-only">: {esc(text)}</span></span>')


def _p(v, signed=False):
    if v is None:
        return "—"
    return f"{v * 100:+.1f}%" if signed else f"{v * 100:.1f}%"


def _x(v):
    return "—" if v is None else f"{v:.1f}×"


def _fa_stats(items, fit=False):
    """items: (label, tip key, value) or (label, tip key, value, industry figure or None).

    fit=True sizes the grid to the tile count (up to 6 per row, else rows of 4) so no empty cells show."""
    def cell(label, key, value, bench=None):
        ind = (f'<span class="stat-bench">{tip("Rivals", "rivals")} <span class="mono">{esc(bench)}</span></span>'
               if bench else "")
        return (f'<div class="stat"><span class="stat-label">{tip(label, key)}</span>'
                f'<span class="stat-value mono">{esc(value)}</span>{ind}</div>')
    if not items:
        return ""
    n = len(items) if len(items) <= 6 else 4
    attrs = f' fa-fit" style="--cols:{n}' if fit else ""
    return f'<div class="stat-grid fa-stats{attrs}">' + "".join(cell(*it) for it in items) + "</div>"


def _fa_table(cols, rows):
    """cols: [(label, tip_key or None)]; rows: [[cell, ...]] (cells already formatted strings)."""
    head = "".join(f'<th class="{"num" if i else ""}">{tip(l, k) if k else esc(l)}</th>' for i, (l, k) in enumerate(cols))
    body = "".join("<tr>" + "".join(f'<td class="{"num mono" if i else "mono"}">{esc(c)}</td>'
                                    for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<div class="fa-scroll"><table class="comps fa-table"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _fa_block(n, title, key, read, inner, ref, prefix="fa"):
    return (f'<div class="fa-block" role="group" aria-labelledby="{prefix}-{n}"><header class="fa-head">'
            f'<span class="fa-n mono">{n}</span><h3 id="{prefix}-{n}">{tip(title, key)}</h3></header><p class="fa-read">{esc(read)}</p>{inner}'
            f'<p class="ref">[ref: {esc(ref)}]</p></div>')


def _fy(rows):
    return f'FY{rows[0]["year"]}–FY{rows[-1]["year"]}' if rows else "no annual history"


MARGIN_GUIDE = (
    ("Gross margin", (
        "Read it as pricing power. A high or rising gross margin means customers pay well above build cost — "
        "the product is hard to substitute.",
        "Watch the direction more than the level. A falling gross margin while sales grow usually means price "
        "competition or input costs the company cannot pass on.",
        "Only compare like with like: an equipment maker and a software firm have very different normal levels, "
        "so judge it against direct peers and the company's own history.",
    )),
    ("Operating margin", (
        "Read it as how well the whole business is run. It is the share of sales left after paying for the "
        "product and every overhead.",
        "Compare it with gross margin. If operating margin rises faster, overheads are growing more slowly "
        "than sales — operating leverage, which is how growth turns into outsized profit growth.",
        "If gross margin holds but operating margin falls, the problem is costs below the gross line "
        "(hiring, marketing, R&D), which management can usually fix faster than pricing.",
    )),
)


def _margin_block(m, big, ticker, bf=lambda *a: None, src="Yahoo Finance income statement"):
    guide = "".join(f'<div><h4 class="fa-sub">How to use {esc(name.lower())}</h4><ul class="fa-guide-list">'
                    + "".join(f"<li>{esc(x)}</li>" for x in tips) + "</ul></div>" for name, tips in MARGIN_GUIDE)
    pp = lambda d: "—" if d is None else f"{d * 100:+.1f} pp"
    lq = m["quarters"][-1] if m["quarters"] else None
    stats = _fa_stats([("Gross margin (TTM)", "gross_margin", _p(m["ttm_gross_margin"]), bf("gross_margin")),
                       ("Operating margin (TTM)", "operating_margin", _p(m["ttm_operating_margin"]),
                        bf("operating_margin")),
                       ("Overheads / revenue (TTM)", "opex_ratio", _p(m["ttm_opex_ratio"])),
                       ("Incremental op. margin", "incremental_margin", _p(m["incremental_operating_margin"])),
                       ("Gross margin change", "margin_change", pp(m["gross_margin_change"])),
                       ("Operating margin change", "margin_change", pp(m["operating_margin_change"])),
                       (f'Gross margin, Q to {lq["date"][:7]}' if lq else "Gross margin, latest Q", "margin_yoy",
                        "—" if not lq else f'{_p(lq["gross_margin"])} ({pp(lq["gm_yoy"])} YoY)'),
                       (f'Op. margin, Q to {lq["date"][:7]}' if lq else "Op. margin, latest Q", "margin_yoy",
                        "—" if not lq else f'{_p(lq["operating_margin"])} ({pp(lq["om_yoy"])} YoY)')])
    annual = _fa_table([("Fiscal year", None), ("Revenue", None), ("Gross margin", "gross_margin"),
                        ("Operating margin", "operating_margin"), ("Overheads / revenue", "opex_ratio")],
                       [[r["year"], big(r["revenue"]), _p(r["gross_margin"]), _p(r["operating_margin"]),
                         _p(r["opex_ratio"])] for r in m["rows"]])
    quarters = ("" if not m["quarters"] else
                f'<h4 class="fa-sub">Last {len(m["quarters"])} quarters</h4>'
                + _fa_table([("Quarter end", None), ("Revenue", None), ("Gross margin", "gross_margin"),
                             ("YoY", "margin_yoy"), ("Operating margin", "operating_margin"), ("YoY", "margin_yoy")],
                            [[q["date"], big(q["revenue"]), _p(q["gross_margin"]), pp(q["gm_yoy"]),
                              _p(q["operating_margin"]), pp(q["om_yoy"])] for q in m["quarters"]]))
    peers = ("" if not m["peers"] else
             f'<h4 class="fa-sub">{tip("Against peers (TTM)", "margin_peers")}</h4>'
             + _fa_table([("Company", None), ("Gross margin", "gross_margin"), ("Operating margin", "operating_margin")],
                         [[ticker, _p(m["ttm_gross_margin"]), _p(m["ttm_operating_margin"])]]
                         + [[p["ticker"], _p(p["gross_margin"]), _p(p["operating_margin"])] for p in m["peers"]]
                         + ([["Rivals median", bf("gross_margin") or "—", bf("operating_margin") or "—"]]
                            if m["peers"] else [])))
    return _fa_block("1b", "Margins: gross & operating", "p_margins", m["read"],
                     stats + annual + quarters + peers + f'<div class="fa-guide">{guide}</div>',
                     f'{src}, {_fy(m["rows"])}; quarterly to '
                     f'{m["quarters"][-1]["date"] if m["quarters"] else "n/a"}; rivals: TTM, same sources and formulas')


def _bench_fmt(rb):
    """bf(key) → the rivals' median for an sa.RIVAL_METRICS key, formatted, or None (no rivals / no value)."""
    kinds = {k: kind for k, _, kind in sa.RIVAL_METRICS}
    def bf(key):
        v = ((rb or {}).get("medians") or {}).get(key)
        if v is None:
            return None
        if key == "net_debt_ebitda" and v < 0:
            return "net cash"
        return _p(v) if kinds.get(key) == "p" else _x(v)
    return bf


def _rivals_html(rb, ticker, own):
    """Note + comps table of the named rivals (each metric computed as for the stock), with the median row."""
    if not rb:
        return ""
    cols = sa.RIVAL_METRICS
    def fmt(key, kind, v):
        if v is None:
            return "—"
        if key == "net_debt_ebitda" and v < 0:
            return "net cash"
        return _p(v) if kind == "p" else _x(v)
    rows = [[ticker + " (this stock)"] + [fmt(k, kind, (own or {}).get(k)) for k, _, kind in cols]]
    rows += [[r["ticker"]] + [fmt(k, kind, r["metrics"].get(k)) for k, _, kind in cols] for r in rb["rows"]]
    rows += [["Median"] + [fmt(k, kind, rb["medians"].get(k)) for k, _, kind in cols]]
    names = ", ".join(f'{r["name"]} ({r["ticker"]})' for r in rb["rows"])
    missing = (f' No data this run for {esc(", ".join(rb["missing"]))}.' if rb["missing"] else "")
    return (f'<p class="ref fa-bench-note">{tip("Rivals", "rivals")} figure under each tile = median of '
            f'{len(rb["rows"])} named rivals: {esc(names)}. Every number is computed from the same sources (SEC filings for US filers, Yahoo otherwise) with the same '
            f'formulas as this stock; ratios are currency-neutral (prices converted to each company\'s reporting '
            f'currency first). Rival list: <code>rivals</code> in <code>tools/ai_capital_universe.json</code>.'
            f'{missing}</p>'
            '<details class="fa-rivals"><summary>Rivals used for comparison</summary>'
            + _fa_table([("Company", None)] + [(lbl, None) for _, lbl, _ in cols], rows) + '</details>')


def _ladder_html(lad, big, sec_filer=True):
    if not lad and not sec_filer:
        return ('<p class="ref">No debt-maturity ladder: it comes from SEC 10-K filings (SEC 10-K filers only), '
                'and this company reports outside the SEC. See the debt note in its annual report.</p>')
    if not lad:
        return ('<p class="ref">The full debt-maturity ladder is not in Yahoo\'s data — see the debt note '
                'in the latest 10-K / annual report.</p>')
    top = max((r["amount"] for r in lad["rows"]), default=0) or 1
    rows = "".join(
        f'<tr><td class="mono">{esc(r["year"])}{" *" if r.get("derived") else ""}</td>'
        f'<td class="num mono">{esc(big(r["amount"]))}</td><td class="num mono">{esc(_p(r["share"]))}</td>'
        f'<td class="lad-bar-cell"><span class="lad-bar{" wall" if r is lad["wall"] else ""}" '
        f'style="width:{max(1.5, r["amount"] / top * 100):.1f}%"></span></td></tr>' for r in lad["rows"])
    table = ('<div class="fa-scroll"><table class="comps fa-table lad-table"><thead><tr><th>Year due</th>'
             '<th class="num">Principal</th><th class="num">Share</th><th aria-hidden="true"></th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>')
    inst = ("" if not lad["instruments"] else
            f'<h4 class="fa-sub">{tip("What the debt is", "instruments")}</h4>'
            + _fa_table([("Instrument", None), ("Amount", None)],
                        [[i["name"], big(i["amount"]) if i["amount"] else "undrawn"] for i in lad["instruments"]]))
    derived = any(r.get("derived") for r in lad["rows"])
    link = (f' <a href="{esc(lad["url"])}" target="_blank" rel="noopener">filing</a>' if lad.get("url") else "")
    return (f'<h4 class="fa-sub">{tip("Debt maturity ladder", "ladder")}</h4>' + table + inst
            + f'<p class="ref">[ref: {esc(lad["form"] or "10-K")} for FY ending {esc(lad["period"])}, filed '
              f'{esc(lad["filed"])}; {esc(lad["source"])} — produced by <code>tools/_debt_ladder.py</code>]{link}'
            + (' · * derived: total principal minus years 1–5 (not tagged separately).' if derived else "")
            + ' Updates once a year, with each 10-K.</p>')


def build_analysis(stock, ticker, has_earnings=False, rivals=None, margins=False, sec_filer=True):
    """The six-pillar 'Fundamental analysis' block for one stock page, or a degrade note.

    With `margins` (every cooling stock) the page also gets a gross/operating margin block (1b) after
    pillar 1. `sec_filer=False` swaps the missing-ladder note for one saying the ladder is SEC-only.
    `rivals` is sa.rival_benchmarks(...) for tickers with a "rivals" list: medians go under each tile,
    plus a comps table.
    """
    peers = [{"ticker": r["ticker"], "gross_margin": r["metrics"]["gross_margin"],
              "operating_margin": r["metrics"]["operating_margin"]} for r in (rivals or {}).get("rows", [])]
    a = sa.analyse(stock, margins=margins, peers=peers)
    bf = _bench_fmt(rivals)
    intro = '<h2>Fundamental analysis</h2>'
    if a is None:
        reason = ((stock or {}).get("fundamentals") or {}).get("error") or "not fetched for this date"
        return (intro + f'<p class="unavailable">Analysis unavailable — {esc(reason)}. Run '
                '<code>python tools/fetch_ai_capital_data.py</code> to fetch fundamentals.</p>')
    cur = a["currency"]
    def big(v):  # sign before the currency symbol: −$263.8M, not $-263.8M
        return fmt_big(v, cur) if v is None or v >= 0 else "−" + fmt_big(-v, cur)
    stmts, adjustments = _statement_sources(stock)

    r = a["roic"]
    adj_note = "".join(
        f'<p class="ref">EBIT excludes a {esc(big(x["amount"]))} {esc(x["item"])} '
        f'({"quarter" if x["months"] == 3 else "fiscal year"} to {esc(x["period_end"])}): a non-cash write-down of '
        'past acquisitions, not a return on today\'s capital. Operating margin is shown as reported.</p>'
        for x in adjustments)
    roic = _fa_block(1, "Returns on capital & durability", "p_roic", r["read"],
                     _fa_stats([("ROIC (TTM)", "roic", _p(r["ttm_roic"]), bf("roic")),
                                ("Years above 10%", "hurdle", f'{r["years_above"]} of {r["years"]}'),
                                ("Incremental ROIC", "incremental_roic", _p(r["incremental_roic"])),
                                ("Gross margin range", "gm_range",
                                 "—" if r["gross_margin_range"] is None else f'{r["gross_margin_range"] * 100:.1f} pp')])
                     + _fa_table([("Fiscal year", None), ("NOPAT", "nopat"), ("Invested capital", "invested_capital"),
                                  ("ROIC", "roic"), ("Gross margin", "gross_margin")],
                                 [[row["year"], big(row["nopat"]), big(row["invested_capital"]), _p(row["roic"]),
                                   _p(row["gross_margin"])] for row in r["rows"]]) + adj_note,
                     f'{stmts}, {_fy(r["rows"])}; TTM to {r["ttm_date"] or "n/a"}')

    margins = _margin_block(a["margins"], big, ticker, bf, stmts) if a.get("margins") else ""

    c = a["fcf"]
    fcf = _fa_block(2, "Free cash flow & conversion", "p_fcf", c["read"],
                    _fa_stats([("FCF (TTM)", "fcf", big(c["ttm_fcf"])),
                               ("Conversion (TTM)", "conversion", _p(c["ttm_conversion"]), bf("fcf_conversion")),
                               ("Conversion, all years", "cum_conversion", _p(c["cumulative_conversion"])),
                               ("Net income (TTM)", "net_income", big(c["ttm_net_income"]))])
                    + _fa_table([("Fiscal year", None), ("FCF", "fcf"), ("Net income", "net_income"),
                                 ("Conversion", "conversion"), ("FCF margin", "fcf_margin"),
                                 ("Capex / revenue", "capex_intensity"), ("SBC / FCF", "sbc_share")],
                                [[row["year"], big(row["fcf"]), big(row["net_income"]), _p(row["conversion"]),
                                  _p(row["fcf_margin"]), _p(row["capex_intensity"]), _p(row["sbc_share"])]
                                 for row in c["rows"]]),
                    f'{stmts}, {_fy(c["rows"])}; TTM to {c["ttm_date"] or "n/a"}')

    g = a["growth"]
    span = f'FY{int(g["first_year"]) + 1}–FY{g["last_year"]}' if g["first_year"] and g["last_year"] else "period"
    growth = _fa_block(3, "Growth & how it's funded", "p_growth", g["read"],
                       _fa_stats([("Revenue CAGR", "rev_cagr", _p(g["revenue_cagr"]), bf("revenue_cagr")),
                                  ("Latest quarter YoY", "latest_growth", _p(g["latest_growth"], signed=True)),
                                  ("Growth mix", "mix", g["mix"]), ("Funded by", "funded_by", g["funded_by"])])
                       + f'<h4 class="fa-sub">Uses and sources of cash, {esc(span)}</h4>'
                       + _fa_table([("Item", None), ("Amount", None)],
                                   [[lbl, val] for lbl, val in (
                                       ("Free cash flow generated", big(g["cumulative_fcf"])),
                                       ("Spent on acquisitions", big(g["acquisitions"])),
                                       ("Spent on buybacks", big(g["buybacks"])),
                                       ("Net debt raised", big(g["net_debt_raised"])),
                                       ("Equity raised", big(g["equity_raised"])),
                                       ("Share count change", _p(g["share_change"], signed=True)))]),
                       f'{stmts} cash-flow statement, {span}')

    b = a["balance"]
    nd_label = "Net cash" if (b["net_debt"] or 0) < 0 else "Net debt"
    balance = _fa_block(4, "Balance sheet & refinancing risk", "p_balance", b["read"],
                        _fa_stats([(nd_label, "net_debt", big(None if b["net_debt"] is None else abs(b["net_debt"]))),
                                   ("Net debt / EBITDA", "nd_ebitda",
                                    "net cash" if (b["net_debt"] or 0) < 0 else _x(b["net_debt_ebitda"]),
                                    bf("net_debt_ebitda")),
                                   ("Interest cover", "interest_cover", _x(b["interest_cover"]), bf("interest_cover")),
                                   ("Debt due < 12m", "due_12m", _p(b["due_12m_share"])),
                                   ("Total debt", "net_debt", big(b["total_debt"])),
                                   ("Cash", "net_debt", big(b["cash"])),
                                   ("EBITDA (TTM)", "ebitda", big(b["ebitda"])),
                                   ("Current ratio", "current_ratio", fmt_ratio(b["current_ratio"]))])
                        + _ladder_html(b.get("ladder"), big, sec_filer),
                        f'{stmts} (latest balance sheet; TTM EBITDA and EBIT)')

    v = a["valuation"]
    rates = v["implied_growth"]
    dcf = ('<h4 class="fa-sub">' + tip("Reverse DCF — growth the price assumes", "reverse_dcf") + '</h4>'
           + _fa_table([("Discount rate", "discount_rate"), ("Implied FCF growth, 10 yrs", None)],
                       [[f'{rate:.0%}' + (" (base)" if rate == v["assumptions"]["discount_rate"] else ""), _p(rates[rate])]
                        for rate in sorted(rates)])
           + f'<p class="ref">Base: TTM FCF {esc(big(v["fcf_base"]))} · EV {esc(big(v["ev"]))} · '
             f'{v["assumptions"]["terminal_growth"]:.0%} terminal growth. Benchmarks: revenue CAGR '
             f'{esc(_p(v["revenue_cagr"]))} · consensus next-year EPS growth {esc(_p(v["consensus_eps_growth_next_year"]))}.</p>')
    valuation = _fa_block(5, "Valuation vs expectations", "p_valuation", v["read"],
                          _fa_stats([("P/E (TTM)", "pe", _x(v["pe"]), bf("pe")),
                                     ("Forward P/E", "fwd_pe", _x(v["forward_pe"]), bf("forward_pe")),
                                     ("FCF yield", "fcf_yield", _p(v["fcf_yield"]), bf("fcf_yield")),
                                     ("EV / EBIT", "ev_ebit", _x(v["ev_ebit"]), bf("ev_ebit")),
                                     ("EV / EBITDA", "ev_ebitda", _x(v["ev_ebitda"]), bf("ev_ebitda")),
                                     ("Enterprise value", "ev", big(v["ev"])),
                                     ("Market cap", "market_cap", big(v["market_cap_reporting"])),
                                     ("Implied FCF growth", "reverse_dcf",
                                      _p(rates.get(v["assumptions"]["discount_rate"])),
                                      bf("implied_growth"))]) + dcf,
                          f'{stmts}; prices and market cap Yahoo; reverse DCF computed here')

    e = a["revisions"]
    period_names = {"0q": "This quarter", "+1q": "Next quarter", "0y": "This fiscal year", "+1y": "Next fiscal year"}
    est_rows = [[period_names.get(x["period"], x["period"]) + (f' ({x["end_date"][:7]})' if x.get("end_date") else ""),
                 fmt_money(x.get("current"), cur), fmt_money(x.get("d30"), cur), fmt_money(x.get("d90"), cur),
                 _p(x.get("chg_90d"), signed=True), f'{x.get("up_30d") or 0} / {x.get("down_30d") or 0}']
                for x in e["estimates"]]
    changes = "".join(
        f'<li><span class="mono">{esc(ch["date"])}</span> {esc(ch["firm"])} — {esc(ch.get("to_grade") or "")}'
        + (f' · target <span class="mono">{esc(fmt_money(ch.get("prior_target"), cur))} → '
           f'{esc(fmt_money(ch["target"], cur))}</span>' if ch.get("target") else "")
        + (' <span class="badge">upgrade</span>' if ch.get("action") == "up" else
           ' <span class="badge down">downgrade</span>' if ch.get("action") == "down" else "") + "</li>"
        for ch in e["rating_changes"]) or '<li class="dim">No rating changes in the last 120 days.</li>'
    news = e["news"]
    news_html = ("".join(
        f'<li><a href="{esc(n.get("link"))}" target="_blank" rel="noopener">{esc(n.get("title"))}</a> '
        f'<span class="ref">[ref: {esc(n.get("publisher"))}, {esc(n.get("published"))}]</span></li>'
        for n in news) if news else '<li class="dim">No tier-1 news in the last fetch.</li>')
    tracker = (f'<p class="ref"><a href="#" data-panel="panel-earnings-{esc(ticker)}">Latest earnings call — '
               'guidance, tone and promise tracker →</a></p>' if has_earnings else "")
    revisions = _fa_block(6, "Estimate revisions & news flow", "p_revisions", e["read"],
                          _fa_stats([("Mean target", "target", fmt_money(e["target_mean"], cur)),
                                     ("Upside to target", "target", _p(e["target_upside"], signed=True)),
                                     ("Revisions up / down, 30d", "revisions", f'{e["up_30d"]} / {e["down_30d"]}'),
                                     ("Analysts · consensus", "target",
                                      f'{e["analysts"] or "—"} · {(e["recommendation"] or "—").replace("_", " ")}')])
                          + f'<h4 class="fa-sub">{tip("Consensus EPS trend", "eps_trend")}</h4>'
                          + (_fa_table([("Period", None), ("EPS now", None), ("30 days ago", None), ("90 days ago", None),
                                        ("Change, 90d", None), ("Up / down, 30d", "revisions")], est_rows)
                             if est_rows else '<p class="dim">No consensus estimates.</p>')
                          + f'<h4 class="fa-sub">{tip("Rating & target changes", "rating_changes")}</h4>'
                          + f'<ul class="fa-list">{changes}</ul>'
                          + f'<h4 class="fa-sub">{tip("News flow", "news_flow")}</h4>'
                          + build_next_call(stock) + tracker + f'<ul class="news">{news_html}</ul>',
                          'Yahoo Finance earningsTrend + upgradeDowngradeHistory; tier-1 news')

    return (intro + '<p class="lede fa-intro">Six checks, ranked by what matters most for a single stock. '
            'Hover or tab to any underlined term for a definition. Company figures are computed here from '
            f'{esc(stmts)}, with prices and consensus from Yahoo Finance; the one-line reads use fixed thresholds, '
            'not judgement.</p>'
            + _rivals_html(rivals, ticker, sa.stock_metrics(stock) if rivals else None)
            + roic + margins + fcf + growth + balance + valuation + revisions)


LINE_NAMES = {"GrossProfit": "gross profit", "IssuanceOfDebt": "debt issued", "RepaymentOfDebt": "debt repaid",
              "IssuanceOfCapitalStock": "shares issued", "EBITDA": "EBITDA", "TotalRevenue": "revenue"}


def _statement_sources(stock):
    """(label for the statement source, impairment add-backs) from the fundamentals' `sources` record."""
    srcs = ((stock or {}).get("fundamentals") or {}).get("sources") or {}
    lines = srcs.get("statements") or {}
    if not any(v == "SEC" for v in lines.values()):
        return "Yahoo Finance fundamentals", []
    kept = sorted({k.split(":", 1)[1] for k, v in lines.items() if v == "Yahoo"})
    label = "SEC 10-K/10-Q filings (XBRL, as reported)"
    if kept:
        label += "; Yahoo for " + ", ".join(LINE_NAMES.get(k, k) for k in kept)
    return label, srcs.get("adjustments") or []


def _range_bar(price, low, high, cur):
    """Where the last price sits in its 52-week range."""
    if price is None or low is None or high is None or high <= low:
        return ""
    pos = max(0.0, min(1.0, (price - low) / (high - low))) * 100
    return (f'<div class="range" aria-label="52-week range: {pos:.0f}% of the way from low to high">'
            f'<span class="range-label">52w range</span>'
            f'<span class="mono">{low:,.2f}</span>'
            f'<span class="range-track"><span class="range-dot" style="left:{pos:.1f}%"></span></span>'
            f'<span class="mono">{high:,.2f}</span></div>')


def build_feed_panel(feed):
    head = '<p class="eyebrow">Synthesising Data</p><h1>Feed</h1>'
    if feed is None:
        return _panel("panel-data-feed", head + '<p class="unavailable">Feed unavailable — run '
                      '<code>python tools/fetch_ai_capital_data.py</code>.</p>')
    if not feed.get("accounts") and not feed.get("keywords"):
        return _panel("panel-data-feed", head + '<p class="dim">No sources configured yet. Accounts and keywords '
                      'are added to <code>ingest</code> in <code>tools/ai_capital_universe.json</code> '
                      'at the RAG step.</p>')
    note = f'<p class="unavailable">Some sources failed: {esc(feed["error"])}</p>' if feed.get("error") else ""
    items = "".join(
        f'<li class="feed-item"><p>{esc(i["text"])}</p>'
        f'<p class="ref"><a href="{esc(i["url"])}" target="_blank" rel="noopener">[ref: @{esc(i["username"])}, '
        f'{esc(i["created_at"])}]</a> · via {esc(i["via"])} · '
        f'<span class="mono">{esc(i["engagement_score"])}</span></p></li>'
        for i in feed.get("items", []))
    return _panel("panel-data-feed", head + note + (f'<ul class="feed">{items}</ul>' if items
                                                     else '<p class="dim">No items in this window.</p>'))


SOURCE_TYPE_LABELS = {"tweet": "Tweet", "article": "Article", "broker_note": "Broker note",
                      "transcript": "Transcript", "other": "Other"}


def _paste_form():
    options = "".join(f'<option value="{v}">{SOURCE_TYPE_LABELS[v]}</option>' for v in store.SOURCE_TYPES)
    return f"""<form id="paste-form" class="paste-form">
  <label>Title <input name="title" type="text" autocomplete="off"></label>
  <label>Source type <select name="source_type">{options}</select></label>
  <label>URL (optional) <input name="source_url" type="url" autocomplete="off"></label>
  <label>Text <textarea name="text" rows="10" required></textarea></label>
  <button id="paste-submit" type="submit" disabled>Synthesise</button>
</form>
<div id="paste-result" class="paste-result" aria-live="polite"></div>"""


def _papers_table(papers):
    if not papers:
        return '<p class="dim" id="papers-empty">No papers yet. Upload a PDF or DOCX above.</p>'
    rows = []
    for p in papers:
        status = p.get("status") or "queued"
        detail = (f'{esc(p.get("pages"))} pp · {esc(p.get("tables"))} tables · {esc(p.get("chunks"))} chunks'
                  if status == "indexed" else esc(p.get("error") or ""))
        heads = p.get("headings") or []
        sections = (f'<details><summary>{len(heads)} sections</summary><ol>'
                    + "".join(f"<li>{esc(h)}</li>" for h in heads) + "</ol></details>") if heads else ""
        bank = f' · <span class="badge prov-user-pdf">{esc(p["bank"])}</span>' if p.get("bank") else ""
        rows.append(f'<tr><td>{esc(p.get("title"))}<p class="ref">{esc(p.get("filename"))}{bank} · '
                    f'<span class="mono">{esc(p.get("paper_id"))}</span></p>{sections}</td>'
                    f'<td><span class="status status-{esc(status)}">{esc(status)}</span></td>'
                    f'<td class="ref">{detail}</td></tr>')
    return ('<table class="papers"><thead><tr><th>Paper</th><th>Status</th><th>Parsed</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def build_research_panel(papers=()):
    bank_options = "".join(f'<option value="{esc(b)}">{esc(n)}</option>' for b, n in inst.bank_names().items())
    body = f"""<p class="eyebrow">Synthesising Data</p><h1>Research Assistant</h1>
<p class="lede">Upload research papers. Each is parsed locally with docling (sections, tables, pages),
split into chunks and indexed for hybrid search — free, no Claude call. The
<a href="#" data-panel="panel-outlook">Cooling Chain Outlook</a> retrieves from every paper, your pasted
notes and the latest ticker news, and compares them.</p>
<p id="server-banner" class="unavailable" hidden>Research server offline — run
<code>python tools/ai_capital_server.py</code>, then reload.</p>
<h2>Upload papers</h2>
<form id="upload-form" class="upload-zone">
  <label for="upload-input">Drop PDF / DOCX files here, or choose files</label>
  <input id="upload-input" name="file" type="file" accept=".pdf,.docx" multiple disabled>
  <label class="check"><input id="upload-ocr" type="checkbox"> Scanned PDF (OCR — slower)</label>
  <label class="check">Bank research? <select id="upload-bank"><option value="">Not a bank note</option>{bank_options}</select>
    <span class="dim">tags it for Bank Research</span></label>
</form>
<ul id="upload-status" class="upload-status" aria-live="polite"></ul>
<h2>Papers</h2>
{_papers_table(papers)}
<h2>Paste text</h2>
<p class="dim">For articles, threads and notes. Stored first, then summarised (one paid Claude call);
indexed for the outlook on the next rebuild.</p>
{_paste_form()}"""
    return _panel("panel-data-research", body)


def build_library_panel(library):
    head = '<p class="eyebrow">Synthesising Data</p><h1>Library</h1>'
    if not library:
        return _panel("panel-data-library", head + '<p class="dim">No documents yet. Paste one in '
                      'the Research Assistant.</p>')
    cards = []
    for row in library:
        env = row.get("envelope") or {}
        status = env.get("status") or row.get("status") or "pending"
        if status == "ok":
            body = render_value(env.get("synthesis"))
        else:
            reason = env.get("error") or "not synthesised yet"
            label = "Synthesis failed" if status == "failed" else "Synthesis pending"
            body = f'<p class="unavailable">{label}: {esc(reason)}</p>'
        cards.append(
            f'<article class="doc"><header><h2>{esc(row["title"])}</h2>'
            f'<p class="ref">{esc(row["source_type"])} · <span class="mono">{esc(row["pasted_at"][:10])}</span> · '
            f'<span class="status status-{esc(status)}">{esc(status)}</span> · '
            f'<span class="mono">{esc(row["doc_id"])}</span></p></header>{body}</article>')
    return _panel("panel-data-library", head + "".join(cards))


# ---------- outlook ----------

def _slug(v):
    return str(v or "").lower().replace(" ", "-")


def _chip(ref, evidence):
    e = evidence.get(ref)
    if not e:
        return ""
    title = e.get("title") or ref
    short = title if len(title) <= 36 else title[:35] + "…"
    where = e.get("location") or ""
    where = where if len(where) <= 24 else where[:23] + "…"
    label = f"[ref: {short}" + (f", {where}" if where else "") + "]"
    loc = f", {e['location']}" if e.get("location") else ""
    attrs = f'class="ref chip" title="{esc(ref)} — {esc(title)}{esc(loc)}"'
    if e.get("url"):
        return f'<a {attrs} href="{esc(e["url"])}" target="_blank" rel="noopener">{esc(label)}</a>'
    return f'<span {attrs}>{esc(label)}</span>'


def _chips(refs, evidence):
    return " ".join(c for c in (_chip(r, evidence) for r in (refs or [])) if c)


def _claims(items, evidence):
    if not items:
        return '<p class="dim">Nothing in the evidence.</p>'
    return '<ul class="claims">' + "".join(
        f'<li>{esc(c.get("text"))} {_chips(c.get("refs"), evidence)}</li>' for c in items) + "</ul>"


OL_LAYER_VARS = {1: "--l1", 2: "--l2", 3: "--l3", 4: "--l4"}
OL_GROWTH = ("growth_yoy", "growth_cagr")
OL_TILE_ORDER = ("growth_yoy", "growth_cagr", "market_size", "capacity", "rack_density")


def latest_stocks(tmp_dir=TMP_DIR):
    """Stocks from the newest .tmp/ai_capital_stock_data_*.json (the server renders the outlook without a run date)."""
    files = sorted(Path(tmp_dir).glob("ai_capital_stock_data_*.json"))
    data = _load_json(str(files[-1])) if files else None
    return (data or {}).get("stocks") or {}


def _short(text, n=30):
    text = str(text or "")
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def _fig_label(f, key="segment"):
    return f'{f.get(key)} · {f.get("period")}'


def _fig_value(f):
    v, u = f.get("value"), f.get("unit")
    if not isinstance(v, (int, float)):
        return "—"
    num = f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.1f}".rstrip("0").rstrip(".")
    return {"%": f"{num}%", "$B": f"${num}B"}.get(u, f"{num} {u}" if u and u != "other" else num)


def _ol_chart(spec, label, height=None):
    """A canvas the page JS draws on first view. `label` is the accessible name; a table view sits nearby."""
    style = f' style="height:{height}px"' if height else ""
    return (f'<div class="chart-wrap ol-chart"{style}><canvas role="img" aria-label="{esc(label)}" '
            f'data-ol="{esc(json.dumps(spec))}"></canvas></div>')


def _ol_fig(title, note, chart):
    return f'<figure class="ol-fig"><figcaption><strong>{esc(title)}</strong><span class="dim">{esc(note)}</span></figcaption>{chart}</figure>'


def _ol_legend(universe, layers):
    names = {l["number"]: l["name"] for l in universe["layers"]}
    return '<p class="ol-legend">' + "".join(
        f'<span><i style="background:var({OL_LAYER_VARS[n]})"></i>Layer {n} — {esc(names.get(n, ""))}</span>'
        for n in layers) + "</p>"


OL_CONF_GUIDE = (
    ("High", "conf-high", "Three or more independent sources agree, including recent market data with figures for this "
                          "layer specifically."),
    ("Medium", "conf-medium", "Two or more sources, or one strong recent source with layer-specific figures; some "
                              "questions still open."),
    ("Low", "conf-low", "One source only, or the view rests on proxy data from a neighbouring segment (for example, "
                        "total liquid-cooling growth standing in for CDUs)."),
    ("Insufficient evidence", "conf-insufficient-evidence", "Nothing in the evidence speaks to this layer directly."),
)


def _layer_sources(entry):
    return snap.layer_sources(entry)


def _src_note(entry):
    research, news, cites = _layer_sources(entry)
    bits = [_plural(research, "research source")] + ([_plural(news, "headline")] if news else [])
    return f'{" + ".join(bits)} · {_plural(cites, "citation")}'


def _conf_guide():
    rows = "".join(f'<li><span class="badge {cls}">{esc(label)}</span> {esc(text)}</li>'
                   for label, cls, text in OL_CONF_GUIDE)
    return ('<div class="fa-guide ol-conf-guide"><div><p class="fa-sub">What "evidence confidence" means</p>'
            '<p class="ol-conf-lede">How well the research in the evidence pack backs each layer\'s view. It rates the '
            '<em>evidence</em>, not the outlook: a layer can look strong and still rate low if only one source covers '
            'it. Each layer shows the sources behind its rating.</p></div>'
            f'<ul class="fa-list ol-conf-list">{rows}</ul></div>')


def _conf_read(layers, names):
    by = {}
    for l in layers:
        by.setdefault(l.get("confidence") or "unrated", []).append(l.get("layer"))
    order = ("high", "medium", "low", "insufficient evidence", "unrated")
    bits = [f'{"layer" if len(by[c]) == 1 else "layers"} {" and ".join(str(n) for n in sorted(by[c]))} {c}'
            for c in order if c in by]
    return "Evidence confidence: " + "; ".join(bits) + "." if bits else "No layers assessed."


def _layer_rows(universe, stocks):
    """Per cooling stock: layer, metrics and 6M move, for the charts and the scorecard."""
    rows = []
    for layer in universe["layers"]:
        for t in _tickers_in_layer(universe, layer["number"]):
            s = (stocks or {}).get(t["ticker"])
            met = sa.stock_metrics(s) if _ok(s) else None
            rows.append({"ticker": t["ticker"], "name": t.get("short_name") or t["name"], "layer": layer["number"],
                         "m": met or {}, "six": stock_returns(s)["6m"] if s else None})
    return rows


def _med(vals):
    vals = [v for v in vals if v is not None]
    return sa._median(vals) if vals else None


def _ol_block1(o, ev, figs):
    tiles, used = [], set()
    for measure in OL_TILE_ORDER:
        f = next((f for f in figs if f.get("measure") == measure and id(f) not in used), None)
        if f:
            used.add(id(f))
            tiles.append(f'<div class="stat"><span class="stat-label">{esc(f.get("segment"))}</span>'
                         f'<span class="stat-value mono">{esc(_fig_value(f))}</span>'
                         f'<span class="stat-bench">{esc(f.get("label"))} · {esc(f.get("period"))}'
                         f'{" · forecast" if f.get("is_forecast") else ""}</span></div>')
    grid = (f'<div class="stat-grid fa-stats fa-fit ol-tiles" style="--cols:{len(tiles)}">'
            + "".join(tiles) + "</div>") if tiles else ""
    summ = o.get("executive_summary") or []
    srcs = {r.split(":")[0] for c in summ for r in c.get("refs") or []}
    read = (f'{_plural(len(summ), "conclusion")} drawn from {_plural(len(srcs), "source")}'
            + (f', with {_plural(len(tiles), "headline figure")} below.' if tiles else '.')) if summ else "No summary in this build."
    return _fa_block(1, "The view in brief", "ol_brief", read, grid + _claims(summ, ev),
                     "executive summary of the evidence pack; headline figures as stated by each source", prefix="ol")


def _ol_block2(figs, ev):
    if not figs:
        return _fa_block(3, "Market size & growth", "ol_market",
                         "No market figures extracted from this build yet. The next Outlook rebuild pulls every "
                         "stated growth rate, forecast and market size out of the evidence into this block.",
                         "", "outlook_schema.json market_figures", prefix="ol")
    growth = sorted([f for f in figs if f.get("measure") in OL_GROWTH and f.get("unit") == "%"],
                    key=lambda f: -f["value"])
    size = sorted([f for f in figs if f.get("measure") == "market_size" and f.get("unit") == "$B"],
                  key=lambda f: -f["value"])
    charts = []
    if growth:
        charts.append(_ol_fig("Growth rates stated in the research", "% · actual vs forecast", _ol_chart(
            {"kind": "hbar", "unit": "%", "labels": [_short(_fig_label(f)) for f in growth], "full": [_fig_label(f) for f in growth],
             "values": [f["value"] for f in growth],
             "colors": ["--fc" if f.get("is_forecast") else "--chart" for f in growth],
             "legend": [["Actual", "--chart"], ["Forecast", "--fc"]]},
            "Bar chart of growth rates by segment and period", 90 + 36 * len(growth))))
    if size:
        charts.append(_ol_fig("Market size", "$ billions, as stated", _ol_chart(
            {"kind": "hbar", "unit": "$B", "labels": [_short(_fig_label(f)) for f in size], "full": [_fig_label(f) for f in size],
             "values": [f["value"] for f in size],
             "colors": ["--fc" if f.get("is_forecast") else "--chart" for f in size],
             "legend": [["Actual", "--chart"], ["Forecast", "--fc"]]},
            "Bar chart of market sizes by segment and period", 90 + 36 * len(size))))
    signals = [f for f in figs if f.get("measure") in ("capacity", "other") and f.get("unit") != "other"]
    sig_tiles = ""
    if signals:
        sig_tiles = ('<p class="fa-sub">Demand signals in the build pipeline</p><div class="stat-grid fa-stats ol-signals">'
                     + "".join(f'<div class="stat"><span class="stat-value mono">{esc(_fig_value(f))}</span>'
                               f'<span class="stat-bench">{esc(f.get("label"))} · {esc(f.get("period"))}</span></div>'
                               for f in signals) + "</div>")
    top = growth[0] if growth else None
    fc = next((f for f in growth if f.get("measure") == "growth_cagr" and f.get("is_forecast")), None)
    read = (f'Fastest growth stated: {top["segment"]} at {_fig_value(top)} ({top["period"]}).' if top
            else f"{_plural(len(figs), 'figure')} extracted.")
    if fc:
        read += f' The forecast slows to {_fig_value(fc)} a year for {fc["segment"]}: {fc["period"]}.'
    rows = "".join(
        f'<tr><td>{esc(f.get("label"))}</td><td>{esc(f.get("segment"))}</td><td class="mono">'
        f'{"Industry" if not f.get("layer") else "L" + str(f["layer"])}</td><td class="num mono">{esc(_fig_value(f))}</td>'
        f'<td class="mono">{esc(f.get("period"))}{" · fcst" if f.get("is_forecast") else ""}</td>'
        f'<td>{_chips(f.get("refs"), ev)}</td></tr>' for f in figs)
    table = ('<details class="fa-rivals"><summary>All ' + _plural(len(figs), "figure") + ' with sources</summary>'
             '<div class="fa-scroll"><table class="papers"><thead><tr><th>Figure</th><th>Segment</th><th>Layer</th>'
             f'<th class="num">Value</th><th>Period</th><th>Source</th></tr></thead><tbody>{rows}</tbody></table></div></details>')
    return _fa_block(3, "Market size & growth", "ol_market", read,
                     f'<div class="ol-charts">{"".join(charts)}</div>' + sig_tiles + table,
                     "figures as stated by each source (see table); not recomputed", prefix="ol")


def _ol_block3(o, ev, universe, rows):
    names = {l["number"]: l["name"] for l in universe["layers"]}
    layers = sorted(o.get("layers", []), key=lambda x: x.get("layer", 0))
    conf = {l.get("layer"): l.get("confidence") for l in layers}
    by_layer = {l.get("layer"): l for l in layers}
    score = []
    for l in universe["layers"]:
        n = l["number"]
        rs = [r for r in rows if r["layer"] == n]
        six = [r["six"] for r in rs if r["six"] is not None]
        score.append([
            f'<span class="mono">L{n}</span> {esc(l["name"])}',
            f'<span class="badge conf-{esc(_slug(conf.get(n)))}">{esc(conf.get(n) or "—")}</span>'
            + (f'<span class="dim ol-src ol-src-row">{esc(_src_note(by_layer[n]))}</span>' if n in by_layer else ""),
            f'<span class="mono">{len(rs)}</span>',
            f'<span class="mono">{_p(_med([r["m"].get("revenue_cagr") for r in rs]))}</span>',
            f'<span class="mono">{_p(_med([r["m"].get("operating_margin") for r in rs]))}</span>',
            f'<span class="mono">{_p(_med([r["m"].get("roic") for r in rs]))}</span>',
            chg(_avg(six)) if six else '<span class="mono dim">—</span>'])
    head = "".join(f'<th class="{"num" if i > 1 else ""}">{h}</th>' for i, h in enumerate(
        ["Layer", "Evidence", "Names", tip("Rev. CAGR", "rev_cagr"), tip("Op. margin", "operating_margin"),
         tip("ROIC", "roic"), "6M move (EW)"]))
    body = "".join("<tr>" + "".join(f'<td class="{"num" if i > 1 else ""}">{c}</td>' for i, c in enumerate(r))
                   + "</tr>" for r in score)
    table = (f'<p class="fa-sub">Scorecard · medians of the listed names</p><div class="fa-scroll"><table class="comps fa-table">'
             f'<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')
    cards = []
    for l in layers:
        n = l.get("layer")
        cards.append(
            f'<article class="ol-layer" style="--lc:var({OL_LAYER_VARS.get(n, "--ink-dim")})"><header><h4>'
            f'<span class="mono">L{esc(n)}</span> {esc(names.get(n, ""))}</h4>'
            f'<span class="ol-conf"><span class="dim ol-src">{esc(_src_note(l))}</span> '
            f'<span class="badge conf-{esc(_slug(l.get("confidence")))}">{esc(l.get("confidence"))}</span></span></header>'
            f'<div class="ol-grid"><div><p class="fa-sub">Now</p>{_claims(l.get("current_state"), ev)}</div>'
            f'<div><p class="fa-sub">Next 12–36 months</p>{_claims(l.get("outlook_12_36m"), ev)}</div>'
            f'<div><p class="fa-sub">Drivers</p>{_claims(l.get("drivers"), ev)}</div>'
            f'<div><p class="fa-sub">Risks</p>{_claims(l.get("risks"), ev)}</div></div></article>')
    return _fa_block(4, "Layer by layer", "ol_layers", _conf_read(layers, names), table + _conf_guide() + "".join(cards),
                     "research claims from the evidence pack; scorecard from stock data (SEC as-reported for US filers, else Yahoo)",
                     prefix="ol")


def _ol_block4(o, ev, universe, rows):
    have = [r for r in rows if r["m"]]
    ti = {t.get("ticker"): t for t in o.get("ticker_implications") or []}
    hurdle = sa.ASSUMPTIONS["roic_hurdle"]
    if have:
        best_m = max((r for r in have if r["m"].get("operating_margin") is not None),
                     key=lambda r: r["m"]["operating_margin"], default=None)
        best_g = max((r for r in have if r["m"].get("revenue_cagr") is not None),
                     key=lambda r: r["m"]["revenue_cagr"], default=None)
        above = sum(1 for r in have if (r["m"].get("roic") or 0) > hurdle)
        read = (f'{above} of {len(have)} names earn above the {hurdle:.0%} ROIC hurdle.'
                + (f' Highest operating margin: {best_m["name"]} ({_p(best_m["m"]["operating_margin"])}).' if best_m else "")
                + (f' Fastest revenue growth: {best_g["name"]} ({_p(best_g["m"]["revenue_cagr"])} a year).' if best_g else ""))
    else:
        read = "No stock data for the cooling names in this build."
    layers_present = sorted({r["layer"] for r in have})
    charts = []

    def pct(v):
        return None if v is None else round(v * 100, 1)
    pts = [r for r in have if r["m"].get("revenue_cagr") is not None and r["m"].get("operating_margin") is not None]
    if pts:
        charts.append(_ol_fig("Growth against profitability", "revenue CAGR (x) vs operating margin (y), TTM", _ol_chart(
            {"kind": "scatter", "x": "Revenue CAGR, %", "y": "Operating margin, %",
             "series": [{"label": f"Layer {n}", "color": OL_LAYER_VARS[n],
                         "points": [{"x": pct(r["m"]["revenue_cagr"]), "y": pct(r["m"]["operating_margin"]),
                                     "t": r["ticker"]} for r in pts if r["layer"] == n]} for n in layers_present]},
            "Scatter of revenue growth against operating margin by company", 320)))
    roic = sorted([r for r in have if r["m"].get("roic") is not None], key=lambda r: (r["layer"], -r["m"]["roic"]))
    if roic:
        charts.append(_ol_fig("Return on invested capital", f"TTM · dashed line = {hurdle:.0%} hurdle", _ol_chart(
            {"kind": "hbar", "unit": "%", "labels": [r["ticker"] for r in roic],
             "values": [pct(r["m"]["roic"]) for r in roic], "colors": [OL_LAYER_VARS[r["layer"]] for r in roic],
             "ref": hurdle * 100}, "Bar chart of ROIC by company", 46 + 24 * len(roic))))
    imp = [r for r in have if r["m"].get("implied_growth") is not None and r["m"].get("revenue_cagr") is not None]
    if imp:
        charts.append(_ol_fig("What the price implies vs what was delivered",
                              f"FCF growth implied by price at {sa.ASSUMPTIONS['discount_rate']:.0%} vs revenue CAGR, %",
                              _ol_chart({"kind": "pair", "unit": "%", "labels": [r["ticker"] for r in imp],
                                         "a": {"label": "Implied FCF growth", "color": "--chart",
                                               "values": [pct(r["m"]["implied_growth"]) for r in imp]},
                                         "b": {"label": "Revenue CAGR delivered", "color": "--fc",
                                               "values": [pct(r["m"]["revenue_cagr"]) for r in imp]}},
                                        "Paired bars of implied growth against delivered growth by company",
                                        60 + 34 * len(imp))))
    six = sorted([r for r in rows if r["six"] is not None], key=lambda r: -r["six"])
    if six:
        charts.append(_ol_fig("Share-price move, 6 months", "% · local currency", _ol_chart(
            {"kind": "hbar", "unit": "%", "labels": [r["ticker"] for r in six],
             "values": [round(r["six"], 1) for r in six],
             "colors": ["--up" if r["six"] >= 0 else "--down" for r in six]},
            "Bar chart of six-month share-price moves by company", 46 + 24 * len(six))))
    trs = "".join(
        f'<tr><td><a href="#" data-panel="panel-stock-{esc(r["ticker"])}" class="mono">{esc(r["ticker"])}</a> '
        f'<span class="dim">{esc(r["name"])}</span></td><td class="mono">L{r["layer"]}</td>'
        f'<td class="num mono">{_p(r["m"].get("revenue_cagr"))}</td><td class="num mono">{_p(r["m"].get("operating_margin"))}</td>'
        f'<td class="num mono">{_p(r["m"].get("roic"))}</td><td class="num mono">{_x(r["m"].get("forward_pe"))}</td>'
        f'<td class="ol-view">{esc((ti.get(r["ticker"]) or {}).get("view") or "—")} '
        f'{_chips((ti.get(r["ticker"]) or {}).get("refs"), ev)}</td></tr>' for r in rows)
    table = ('<p class="fa-sub">What the research implies for each name</p><div class="fa-scroll"><table class="comps fa-table ol-names">'
             f'<thead><tr><th>Company</th><th>Layer</th><th class="num">{tip("Rev. CAGR", "rev_cagr")}</th>'
             f'<th class="num">{tip("Op. margin", "operating_margin")}</th><th class="num">{tip("ROIC", "roic")}</th>'
             f'<th class="num">{tip("Fwd P/E", "fwd_pe")}</th><th>Read from the evidence</th></tr></thead>'
             f'<tbody>{trs}</tbody></table></div>')
    legend = _ol_legend(universe, layers_present) if layers_present else ""
    return _fa_block(5, "The listed names", "ol_names", read,
                     legend + f'<div class="ol-charts">{"".join(charts)}</div>' + table,
                     "stock data (SEC as-reported for US filers, else Yahoo); reads from the evidence pack", prefix="ol")


def _ol_block5(o, ev):
    cp = o.get("cross_paper") or {}
    agree, dis = cp.get("agreements") or [], cp.get("disagreements") or []
    read = f'{_plural(len(agree), "point")} of agreement and {_plural(len(dis), "disagreement")} between sources.'
    cards = "".join(
        f'<div class="disagreement"><p class="fa-sub">{esc(d.get("topic"))}</p><ul class="claims">'
        + "".join(f'<li>{esc(p.get("claim"))} {_chip(p.get("ref"), ev)}</li>' for p in d.get("positions", []))
        + f'</ul><p class="assessment"><strong>Better supported:</strong> {esc(d.get("assessment"))}</p></div>'
        for d in dis) or '<p class="dim">No disagreements found in the evidence.</p>'
    return _fa_block(6, "Where the sources agree and disagree", "ol_agree", read,
                     f'<div class="ol-grid ol-grid-2"><div><p class="fa-sub">Agree</p>{_claims(agree, ev)}</div>'
                     f'<div><p class="fa-sub">Disagree</p>{cards}</div></div>',
                     "cross-source comparison of the evidence pack", prefix="ol")


def _ol_block6(o, ev):
    news = o.get("news_check") or []
    if not news:
        return _fa_block(7, "Checked against the news", "ol_news", "No headlines to check against in this build.",
                         "", "ticker and cooling headlines", prefix="ol")
    count = {v: sum(1 for c in news if c.get("verdict") == v) for v in ("supports", "contradicts", "unrelated")}
    read = (f'{count["supports"]} of {len(news)} research claims are backed by recent headlines, '
            f'{count["contradicts"]} contradicted, {count["unrelated"]} with no matching headline.')
    tiles = _fa_stats([("Supported", "ol_verdict", str(count["supports"])),
                       ("Contradicted", "ol_verdict", str(count["contradicts"])),
                       ("No match", "ol_verdict", str(count["unrelated"]))], fit=True)
    rows = "".join(
        f'<tr><td>{esc(c.get("claim"))} {_chips(c.get("claim_refs"), ev)}</td>'
        f'<td><span class="verdict verdict-{esc(_slug(c.get("verdict")))}">{esc(c.get("verdict"))}</span></td>'
        f'<td>{_chip(c.get("news_ref"), ev)}<p class="dim">{esc(c.get("note"))}</p></td></tr>'
        for c in sorted(news, key=lambda c: ("supports", "contradicts", "unrelated").index(c.get("verdict"))
                        if c.get("verdict") in ("supports", "contradicts", "unrelated") else 3))
    return _fa_block(7, "Checked against the news", "ol_news", read, tiles +
                     '<div class="fa-scroll"><table class="papers"><thead><tr><th>Claim</th><th>Verdict</th><th>Headline</th>'
                     f"</tr></thead><tbody>{rows}</tbody></table></div>",
                     "tier-ranked ticker and cooling headlines", prefix="ol")


def _ol_block7(env, o, kinds):
    gaps = o.get("evidence_gaps") or []
    read = (f'{_plural(len(gaps), "gap")} to fill next. Built from {kinds.get("paper", 0)} paper excerpts, '
            f'{kinds.get("doc", 0)} note excerpts and {kinds.get("news", 0)} headlines.')
    inner = ('<ul class="claims">' + "".join(f"<li>{esc(g)}</li>" for g in gaps) + "</ul>") if gaps else ""
    sources = env.get("papers_used") or []
    if sources:
        inner += ('<details class="fa-rivals"><summary>' + _plural(len(sources), "source") + '</summary><ul class="claims">'
                  + "".join(f'<li><span class="mono">{esc(s.get("prefix"))}</span> {esc(s.get("title"))}</li>'
                            for s in sources) + "</ul></details>")
    warnings = env.get("warnings") or []
    if warnings:
        inner += (f'<details class="warnings"><summary>{len(warnings)} citation warnings</summary><ul>'
                  + "".join(f"<li>{esc(w)}</li>" for w in warnings) + "</ul></details>")
    return _fa_block(8, "Evidence gaps & sources", "ol_gaps", read, inner,
                     f'evidence pack · {env.get("model")} · template {env.get("template_version")}', prefix="ol")


def _pp(v):
    return "—" if v is None else f"{v * 100:+.1f} pp"


def _ol_changes(o, ev, universe, stocks, env, history, run_date):
    """Block 2: latest reported quarter vs the one before, then the rolling-quarter change since a past snapshot."""
    names = {t["ticker"]: t.get("short_name") or t["name"] for t in universe["tickers"]}
    layer_of = {t["ticker"]: t.get("layer") for t in universe["tickers"]}
    rows = []
    for layer in universe["layers"]:
        for t in _tickers_in_layer(universe, layer["number"]):
            qc = snap.quarter_compare((stocks or {}).get(t["ticker"]))
            if qc:
                rows.append((t["ticker"], qc))
    pairs = snap.figure_quarter_pairs(o.get("market_figures"))

    # --- part A: reported quarter vs previous
    grew = sum(1 for _, q in rows if (q["revenue_qoq"] or 0) > 0)
    om = [q["operating_margin_change"] for _, q in rows if q["operating_margin_change"] is not None]
    read = (f'Latest reported quarter: {grew} of {len(rows)} names grew revenue on the previous quarter; the median '
            f'operating margin moved {_pp(sa._median(om)) if om else "—"}.' if rows else
            "No quarterly results in the stock data yet.")
    inner = '<p class="fa-sub">Latest reported quarter vs the quarter before</p>'
    if pairs:
        inner += '<ul class="claims ol-qpairs">' + "".join(
            f'<li><strong>{esc(p["latest"]["segment"])}</strong> — {esc(p["latest"]["label"])}: '
            f'<span class="mono">{esc(_fig_value(p["latest"]))}</span> in {esc(p["latest"]["period"])} against '
            f'<span class="mono">{esc(_fig_value(p["prior"]))}</span> in {esc(p["prior"]["period"])} '
            f'({"+" if p["change"] >= 0 else "−"}{abs(p["change"]):g}{" pp" if p["latest"].get("unit") == "%" else ""}) '
            f'{_chips(p["latest"].get("refs"), ev)} {_chips(p["prior"].get("refs"), ev)}</li>' for p in pairs) + "</ul>"
    if rows:
        def pct(v):
            return None if v is None else round(v * 100, 1)
        with_om = [(t, q) for t, q in rows if q["operating_margin"] is not None and q["prior_operating_margin"] is not None]
        charts = []
        if with_om:
            charts.append(_ol_fig("Operating margin, latest quarter vs previous", "% · each company's own quarters",
                                  _ol_chart({"kind": "pair", "unit": "%", "labels": [t for t, _ in with_om],
                                             "a": {"label": "Previous quarter", "color": "--fc",
                                                   "values": [pct(q["prior_operating_margin"]) for _, q in with_om]},
                                             "b": {"label": "Latest quarter", "color": "--chart",
                                                   "values": [pct(q["operating_margin"]) for _, q in with_om]}},
                                            "Paired bars of operating margin, previous vs latest quarter",
                                            60 + 34 * len(with_om))))
        rev = sorted([(t, q) for t, q in rows if q["revenue_qoq"] is not None], key=lambda r: -r[1]["revenue_qoq"])
        if rev:
            charts.append(_ol_fig("Revenue growth on the previous quarter", "% · local currency", _ol_chart(
                {"kind": "hbar", "unit": "%", "labels": [t for t, _ in rev],
                 "values": [pct(q["revenue_qoq"]) for _, q in rev],
                 "colors": ["--up" if q["revenue_qoq"] >= 0 else "--down" for _, q in rev]},
                "Bar chart of quarter-on-quarter revenue growth by company", 46 + 24 * len(rev))))
        trs = "".join(
            f'<tr><td><a href="#" data-panel="panel-stock-{esc(t)}" class="mono">{esc(t)}</a> '
            f'<span class="dim">{esc(names.get(t, ""))}</span></td><td class="mono">L{layer_of.get(t)}</td>'
            f'<td class="mono">{esc(snap.quarter_label(q["latest"]))}</td>'
            f'<td class="num">{chg(q["revenue_qoq"] * 100) if q["revenue_qoq"] is not None else "—"}</td>'
            f'<td class="num">{chg(q["revenue_yoy"] * 100) if q["revenue_yoy"] is not None else "—"}</td>'
            f'<td class="num mono">{_p(q["operating_margin"])}</td>'
            f'<td class="num mono">{_pp(q["operating_margin_change"])}</td>'
            f'<td class="num mono">{_pp(q["gross_margin_change"])}</td></tr>' for t, q in rows)
        inner += (f'<div class="ol-charts">{"".join(charts)}</div>'
                  '<div class="fa-scroll"><table class="comps fa-table"><thead><tr><th>Company</th><th>Layer</th>'
                  f'<th>Latest quarter</th><th class="num">Revenue vs prev. qtr</th><th class="num">{tip("Revenue YoY", "yoy")}</th>'
                  f'<th class="num">{tip("Op. margin", "operating_margin")}</th><th class="num">Op. margin Δ</th>'
                  f'<th class="num">{tip("Gross margin", "gross_margin")} Δ</th></tr></thead><tbody>{trs}</tbody></table></div>')

    # --- part B: rolling quarter since a past snapshot
    run_date = run_date or date.today()
    current = snap.build_snapshot(universe, stocks, env, run_date)
    base, full = snap.baseline(history or [], run_date, tickers=list(current["tickers"]))
    if base is None:
        inner += ('<p class="fa-sub">Rolling quarter: what moved since the last snapshot</p>'
                  f'<p class="dim">The first weekly snapshot was taken on {esc(run_date.isoformat())}. From next '
                  'Monday this section compares every figure with the earlier snapshot. Once 13 weeks of history '
                  'exist, it holds a full one-quarter window.</p>')
    else:
        weeks = (run_date - date.fromisoformat(base["date"])).days // 7
        d = snap.diff_snapshots(current, base)
        label = (f'since {base["date"]} ({_plural(weeks, "week")} ago)' + ("" if full else
                 " · less than a quarter of history so far"))
        bits = [f'{_plural(len([f for f in d["figures"] if f["status"] != "dropped"]), "industry figure")} new or updated'
                if base.get("market_figures") else None,
                f'{_plural(len(d["layers"]), "confidence change")}' if base.get("layers") else None]
        moved = [x["price_change"] for x in d["tickers"] if x["price_change"] is not None]
        bits = [f'{sum(1 for v in moved if v > 0)} of {len(moved)} share prices up'] + [b for b in bits if b]
        read += f' Since the {base["date"]} snapshot: ' + ", ".join(bits) + "."
        inner += f'<p class="fa-sub">Rolling quarter: what moved {esc(label)}</p>'
        if not base.get("market_figures"):
            inner += (f'<p class="dim">The {esc(base["date"])} snapshot predates the industry-figure table, so figures '
                      'are compared from the next monthly rebuild onward.</p>')
        elif d["figures"]:
            def fig_cell(f):
                return "—" if not f else f'<span class="mono">{esc(_fig_value(f))}</span> <span class="dim">{esc(f.get("period"))}</span>'
            inner += ('<div class="fa-scroll"><table class="papers"><thead><tr><th>Figure</th><th>Then</th><th>Now</th>'
                      '<th>Status</th></tr></thead><tbody>' + "".join(
                          f'<tr><td>{esc((x["now"] or x["then"]).get("segment"))} · '
                          f'{esc((x["now"] or x["then"]).get("label"))}</td><td>{fig_cell(x["then"])}</td>'
                          f'<td>{fig_cell(x["now"])}</td><td class="mono">{esc(x["status"])}</td></tr>'
                          for x in d["figures"]) + "</tbody></table></div>")
        if d["layers"]:
            lnames = {l["number"]: l["name"] for l in universe["layers"]}
            inner += '<ul class="claims">' + "".join(
                f'<li>L{x["layer"]} {esc(lnames.get(x["layer"], ""))}: evidence confidence '
                f'<span class="badge conf-{esc(_slug(x["then"]))}">{esc(x["then"])}</span> → '
                f'<span class="badge conf-{esc(_slug(x["now"]))}">{esc(x["now"])}</span></li>' for x in d["layers"]) + "</ul>"
        movers = [x for x in d["tickers"] if any(x[k] is not None for k in ("roic_change", "operating_margin_change"))
                  or x["forward_pe_then"] is not None]
        if movers:
            def fpe(x):
                return (f'{_x(x["forward_pe_then"])} → {_x(x["forward_pe_now"])}'
                        if x["forward_pe_then"] is not None or x["forward_pe_now"] is not None else "—")
            inner += ('<div class="fa-scroll"><table class="comps fa-table"><thead><tr><th>Company</th><th>Layer</th>'
                      f'<th class="num">Price</th><th class="num">{tip("ROIC", "roic")} Δ</th>'
                      f'<th class="num">{tip("Op. margin", "operating_margin")} Δ (TTM)</th>'
                      f'<th class="num">{tip("Fwd P/E", "fwd_pe")} then → now</th><th>New results</th></tr></thead><tbody>'
                      + "".join(
                          f'<tr><td><a href="#" data-panel="panel-stock-{esc(x["ticker"])}" class="mono">{esc(x["ticker"])}</a></td>'
                          f'<td class="mono">L{x["layer"]}</td>'
                          f'<td class="num">{chg(x["price_change"] * 100) if x["price_change"] is not None else "—"}</td>'
                          f'<td class="num mono">{_pp(x["roic_change"])}</td>'
                          f'<td class="num mono">{_pp(x["operating_margin_change"])}</td>'
                          f'<td class="num mono">{esc(fpe(x))}</td><td class="mono">{"yes" if x["new_quarter"] else "—"}</td></tr>'
                          for x in movers) + "</tbody></table></div>")
    three = []
    for t in universe["tickers"]:
        st = (stocks or {}).get(t["ticker"])
        closes = _closes(st) if _ok(st) else []
        if len(closes) > QUARTER_SESSIONS and closes[-QUARTER_SESSIONS - 1]:
            three.append((t["ticker"], (closes[-1] / closes[-QUARTER_SESSIONS - 1] - 1) * 100))
    if three:
        three.sort(key=lambda r: -r[1])
        up3 = sum(1 for _, v in three if v > 0)
        read += f' Over the last 3 months {up3} of {len(three)} share prices rose.'
        inner += '<div class="ol-charts">' + _ol_fig("Share-price move, last 3 months", "% · local currency · ~63 sessions", _ol_chart(
            {"kind": "hbar", "unit": "%", "labels": [t for t, _ in three], "values": [round(v, 1) for _, v in three],
             "colors": ["--up" if v >= 0 else "--down" for _, v in three]},
            "Bar chart of three-month share-price moves by company", 46 + 24 * len(three))) + "</div>"
    return _fa_block(2, "What changed", "ol_changes", read, inner,
                     "company quarters from stock data (SEC as-reported for US filers, else Yahoo); industry figures as "
                     "stated by each source; weekly snapshots in data/ai_capital/snapshots", prefix="ol")


def build_outlook_body(env, universe, stocks=None, history=None, run_date=None):
    """Inner HTML of the outlook panel. Also served by the server after a rebuild."""
    if not env:
        return ('<p class="dim">No outlook built yet. Upload papers in the Research Assistant, then '
                'click <em>Rebuild outlook</em> (or run <code>python tools/build_cooling_outlook.py</code>).</p>')
    if env.get("status") != "ok":
        return f'<p class="unavailable">Outlook {esc(env.get("status"))}: {esc(env.get("error"))}</p>'
    o, ev = env.get("outlook") or {}, env.get("evidence") or {}
    kinds = {}
    for e in ev.values():
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    figs = [f for f in o.get("market_figures") or [] if isinstance(f.get("value"), (int, float))]
    rows = _layer_rows(universe, stocks)
    meta = (f'<p class="ref">As of <span class="mono">{esc(env.get("as_of"))}</span> · {esc(env.get("model"))} · '
            f'{kinds.get("paper", 0)} paper excerpts, {kinds.get("doc", 0)} note excerpts, '
            f'{kinds.get("news", 0)} headlines · template <span class="mono">{esc(env.get("template_version"))}</span></p>')
    intro = ('<p class="lede fa-intro">Eight blocks: the view, what changed, the market in numbers, each layer, the listed names, '
             'how the sources compare, a check against the news, and what is still missing. Each opens with a '
             'one-line read; hover or tab to an underlined term for a definition.</p>')
    return "".join([meta, intro, _ol_block1(o, ev, figs), _ol_changes(o, ev, universe, stocks, env, history, run_date),
                    _ol_block2(figs, ev), _ol_block3(o, ev, universe, rows),
                    _ol_block4(o, ev, universe, rows), _ol_block5(o, ev), _ol_block6(o, ev), _ol_block7(env, o, kinds)])


# ---------- outlook: theme introduction + heat-path map ----------

TM_LAYERS = {  # where each layer sits in the heat path, and how its listed names compete (synthesised narrative)
    1: ("On the chip", "Cold plates and manifolds pull heat straight off the GPU into a liquid loop.",
        "Taiwan thermal-module specialists. Volumes follow Nvidia platform ramps, so customer concentration is "
        "the main competitive risk."),
    2: ("At the rack and row", "Coolant distribution units (CDUs) hand that heat from the rack loop to the "
        "facility water loop.",
        "Power-equipment groups buying their way in (Schneider–Motivair, Eaton–Boyd, Vertiv bolt-ons) to sell "
        "CDUs alongside the power train."),
    3: ("At the facility", "Chillers, dry coolers and towers reject the heat to the outside air.",
        "Diversified HVAC majors. Data centres are a fast-growing slice of businesses whose other end markets "
        "are soft."),
    4: ("Alternative path", "Immersion sinks the whole server in dielectric fluid, replacing cold plates.",
        "No listed pure play is covered; the evidence pack has no immersion data yet."),
}

TM_THEMES = (  # (title, preferred figure (measure, segment substring), fallback text, layers hit, explanation)
    ("Rack density forces liquid", ("rack_density", ""), "100+ kW",
     (1, 2, 4), "Air cannot carry the heat of a 100 kW-plus AI rack, so liquid moves from option to default."),
    ("Thermal spend is outgrowing the rest", ("growth_yoy", "thermal"), "fastest-growing",
     (1, 2, 3), "Thermal management is the fastest-growing part of data-centre physical infrastructure."),
    ("A long but constrained build pipeline", ("capacity", ""), "record",
     (3,), "Record capacity under construction, mostly pre-committed; power and permitting set the pace."),
    ("Consolidation into liquid cooling", None, "M&A",
     (1, 2, 3), "Electrical and industrial groups are buying liquid-cooling specialists to own the full thermal chain."),
)


def _tm_figure(figs, pref):
    if not pref:
        return None
    measure, seg = pref
    cands = [f for f in figs if f.get("measure") == measure and seg in str(f.get("segment", "")).lower()
             and not f.get("is_forecast")]
    unit_rank = {"GW": 2, "MW": 1}  # 66 GW beats 7,481 MW: compare like units first
    return max(cands, key=lambda f: (unit_rank.get(f.get("unit"), 0), f["value"])) if cands else None


def build_theme_map(universe, env, stocks):
    """Intro to the theme plus a heat-path map: layers in heat-flow order, who competes how, live medians,
    evidence confidence, and the cross-cutting forces with the layers each one hits."""
    o = ((env or {}).get("outlook") or {}) if (env or {}).get("status") == "ok" else {}
    ev = (env or {}).get("evidence") or {}
    figs = [f for f in o.get("market_figures") or [] if isinstance(f.get("value"), (int, float))]
    conf = {l.get("layer"): l.get("confidence") for l in o.get("layers") or []}
    rows = _layer_rows(universe, stocks)
    density = _tm_figure(figs, ("rack_density", ""))
    intro = ('<p class="tm-intro">AI servers now run hot enough that air alone cannot cool them: '
             + (f'a single AI rack draws about <span class="mono">{esc(_fig_value(density))}</span> '
                f'{_chips(density.get("refs"), ev)}, '
                if density else 'a single rack draws well over 100 kW, ')
             + 'against 5–10 kW for a traditional CPU rack. That heat is now moved by liquid along a chain, '
               'from a cold plate on the chip, through a coolant distribution unit at the rack, to chillers that '
               'reject it outside. Each step has its own suppliers, economics and competitive dynamics. The map '
               'below shows who sits where, how they compete and which forces act on each step; the blocks after '
               'it set out the evidence.</p>')

    def card(n, alt=False):
        layer = next(l for l in universe["layers"] if l["number"] == n)
        where, what, dyn = TM_LAYERS[n]
        rs = [r for r in rows if r["layer"] == n]
        chips = "".join(f'<a href="#" data-panel="panel-stock-{esc(r["ticker"])}" class="tm-tk mono">'
                        f'{esc(r["ticker"])}</a>' for r in rs) or '<span class="dim">No listed names covered</span>'
        stats = "".join(f'<div><dt>{lab}</dt><dd class="mono">{val}</dd></div>' for lab, val in (
            ("Names", str(len(rs))),
            ("Rev. CAGR", _p(_med([r["m"].get("revenue_cagr") for r in rs]))),
            ("Margin", _p(_med([r["m"].get("operating_margin") for r in rs]))),
            ("ROIC", _p(_med([r["m"].get("roic") for r in rs]))))) if rs else ""
        badge = (f'<span class="badge conf-{esc(_slug(conf.get(n)))}">{esc(conf.get(n))}</span>' if conf.get(n) else "")
        return (f'<article class="tm-card{" tm-alt" if alt else ""}" style="--lc:var({OL_LAYER_VARS[n]})">'
                f'<header><span class="tm-where">L{n} · {esc(where)}</span>{badge}</header>'
                f'<h4><a href="#" data-section="layer-{n}">{esc(layer["name"])}</a></h4>'
                f'<p class="tm-what">{esc(what)}</p>'
                f'<p class="tm-dyn"><span class="fa-sub">How they compete</span>{esc(dyn)}</p>'
                f'<div class="tm-tks">{chips}</div>'
                + (f'<dl class="tm-stats">{stats}</dl>' if stats else "") + "</article>")

    flow = ('<div class="tm-flow" role="list" aria-label="Heat path from chip to outside air">'
            + card(1) + '<span class="tm-arrow" aria-hidden="true">→</span>'
            + card(2) + '<span class="tm-arrow" aria-hidden="true">→</span>'
            + card(3) + "</div>"
            + '<div class="tm-alt-row"><span class="tm-alt-label">Bypasses layers 1–2 →</span>' + card(4, alt=True) + "</div>")

    themes = []
    for title, pref, fallback, hits, text in TM_THEMES:
        f = _tm_figure(figs, pref)
        val = _fig_value(f) if f else fallback
        sub = (f'{esc(f.get("label"))} · {esc(f.get("period"))} {_chips(f.get("refs"), ev)}' if f else "")
        dots = "".join(f'<span class="tm-dot{" on" if n in hits else ""}" style="--lc:var({OL_LAYER_VARS[n]})" '
                       f'title="Layer {n}{" — affected" if n in hits else ""}">L{n}</span>' for n in (1, 2, 3, 4))
        themes.append(f'<div class="tm-theme"><p class="tm-theme-t">{esc(title)}</p>'
                      f'<p class="tm-theme-v mono">{esc(val)}</p><p class="tm-theme-x">{esc(text)}</p>'
                      + (f'<p class="tm-theme-src">{sub}</p>' if sub else "")
                      + f'<div class="tm-dots" aria-label="Layers affected">{dots}</div></div>')
    band = ('<p class="fa-sub tm-band-h">Forces acting across the chain · dots show the layers each one hits</p>'
            f'<div class="tm-themes">{"".join(themes)}</div>')
    return (f'<div class="tm" role="region" aria-label="The theme and how the chain competes">{intro}{flow}{band}'
            '<p class="ref">[ref: layer roles and competitive notes from company descriptors '
            '(ai_capital_universe.json) and the outlook evidence; medians from stock data; figures as stated by '
            'each source]</p></div>')


def build_outlook_panel(env, universe, public=False, stocks=None, history=None, run_date=None):
    if public:
        body = ('<p class="eyebrow">Analysis</p><h1>AI Cooling Chain — Current &amp; Future Outlook</h1>'
                + build_theme_map(universe, env, stocks) +
                '<p class="lede">A synthesis of industry research papers and company headlines, layer by layer. '
                'Drafted with an AI model under a fixed template; every claim cites the source it came from. '
                'Static snapshot.</p>'
                f'<div id="outlook-body">{build_outlook_body(env, universe, stocks, history, run_date)}</div>')
        return _panel("panel-outlook", body)
    body = (f'<p class="eyebrow">Analysis</p><h1>AI Cooling Chain — Current &amp; Future Outlook</h1>'
            + build_theme_map(universe, env, stocks) +
            '<p class="lede">Built from the indexed papers, pasted notes and ticker headlines. Every claim '
            'carries the excerpt it came from.</p>'
            '<div class="rebuild"><button id="outlook-rebuild" type="button" disabled>Rebuild outlook</button>'
            '<span class="dim">One paid Claude call per rebuild. Needs '
            '<code>python tools/ai_capital_server.py</code> running.</span></div>'
            '<p id="outlook-status" class="paste-status" aria-live="polite"></p>'
            f'<div id="outlook-body">{build_outlook_body(env, universe, stocks, history, run_date)}</div>')
    return _panel("panel-outlook", body)


# ---------- X analysts ----------

X_INTRO = ('<p class="eyebrow">Institutional Analysis · X Analysts Views</p>')


def _x_handles(universe):
    return universe.get("ingest", {}).get("x_analysts", [])


def build_x_empty_panel(universe):
    handles = ", ".join(f"@{h}" for h in _x_handles(universe)) or "none configured"
    return _panel("panel-x-empty", X_INTRO + '<h1>No days yet</h1>'
                  f'<p class="lede">Tracking {esc(handles)}.</p>'
                  '<p class="dim">Run <code>python tools/scrape_x_analysts.py</code> then '
                  '<code>python tools/build_x_analyst_digest.py</code>.</p>')


def _tweet_card(t):
    meta = (f'<span class="mono">{esc(xdigest._time(t))} UTC</span> · {esc(t.get("likes", 0))} likes · '
            f'{esc(t.get("retweets", 0))} reposts'
            + (f' · reply to @{esc(t.get("in_reply_to_screen_name"))}' if t.get("is_reply") else ""))
    quoted = ""
    if t.get("quoted"):
        q = t["quoted"]
        quoted = (f'<blockquote class="quoted"><span class="dim">@{esc(q.get("username"))}</span> '
                  f'{esc(q.get("text"))}</blockquote>')
    return (f'<li class="tweet"><p>{esc(t.get("text"))}</p>{quoted}'
            f'<p class="ref">{meta} · <a href="{esc(t.get("url"))}" target="_blank" rel="noopener">open on X</a></p></li>')


def _take_li(tk, ev, show_analyst=False):
    return (f'<li><span class="badge stance-{esc(_slug(tk.get("stance")))}">{esc(tk.get("stance"))}</span> '
            + (f'<strong>@{esc(tk.get("analyst"))}</strong> ' if show_analyst else "")
            + "".join(f'<span class="mono">{esc(x)}</span> ' for x in tk.get("tickers") or [])
            + (f'<span class="dim">L{esc(tk.get("layer"))}</span> ' if tk.get("layer") and not show_analyst else "")
            + f'{esc(tk.get("text"))} {_chips(tk.get("refs"), ev)}</li>')


def build_x_day_panel(env, tweets_day, universe=None):
    label, _sub, _dim = _x_day_label(env)
    tweets = (tweets_day or {}).get("tweets") or []
    by_user = {}
    for t in sorted(tweets, key=lambda t: t.get("created_at", "")):
        by_user.setdefault(t["username"], []).append(t)
    parts = [X_INTRO, f'<h1>{esc(label)} <span class="mono dim">{esc(env["date"])}</span></h1>',
             f'<p class="ref">{_plural(len(tweets), "post")} from {_plural(len(by_user), "analyst")}'
             + (f' · {esc(env.get("model"))}' if env.get("model") else "") + "</p>"]
    failed = [h for h, st in ((tweets_day or {}).get("handles") or {}).items() if not st.get("fetch_success")]
    if failed:
        parts.append(f'<p class="unavailable">Fetch failed for {esc(", ".join("@" + h for h in failed))}.</p>')
    status = env.get("status")
    if status == "empty":
        parts.append('<p class="dim">No posts from the tracked analysts on this day.</p>')
    elif status != "ok":
        parts.append(f'<p class="unavailable">Digest {esc(status)}: {esc(env.get("error"))}</p>')
    else:
        dg, ev = env.get("digest") or {}, env.get("evidence") or {}
        parts.append(f'<p class="lede">{esc(dg.get("day_summary"))}</p>')
        parts.append("<h2>AI supply chain</h2>")
        sc_takes = dg.get("supply_chain_takes") or []
        if not sc_takes:
            parts.append('<p class="dim">No supply-chain posts on this day.</p>')
        sc_names = {l["number"]: l["name"] for l in _sc(universe or {})["layers"]}
        for n in sorted({tk.get("layer") for tk in sc_takes}, key=lambda x: x or 0):
            lis = "".join(_take_li(tk, ev, show_analyst=True) for tk in sc_takes if tk.get("layer") == n)
            title = f"Layer {n} — {sc_names.get(n, '')}" if n else "Unassigned"
            parts.append(f'<article class="doc"><h3>{esc(title)}</h3><ul class="claims">{lis}</ul></article>')
        parts.append("<h2>Physical buildout — cooling</h2>")
        takes = dg.get("cooling_takes") or []
        if not takes:
            parts.append('<p class="dim">No cooling-chain posts on this day.</p>')
        groups = {}
        for tk in takes:
            groups.setdefault(tk.get("analyst", "?"), []).append(tk)
        for analyst, items in groups.items():
            lis = "".join(_take_li(tk, ev) for tk in items)
            parts.append(f'<article class="doc"><h3>@{esc(analyst)}</h3><ul class="claims">{lis}</ul></article>')
        others = dg.get("other_topics") or []
        if others:
            parts.append("<h2>Everything else</h2><ul class=\"claims\">" + "".join(
                f'<li><strong>{esc(o.get("topic"))}</strong> '
                f'<span class="dim">{esc(", ".join("@" + a for a in o.get("analysts") or []))}</span> — '
                f'{esc(o.get("text"))} {_chips(o.get("refs"), ev)}</li>' for o in others) + "</ul>")
        warnings = env.get("warnings") or []
        if warnings:
            parts.append(f'<details class="warnings"><summary>{len(warnings)} citation warnings</summary><ul>'
                         + "".join(f"<li>{esc(w)}</li>" for w in warnings) + "</ul></details>")
    if by_user:
        parts.append("<h2>All posts</h2>")
        for user, ts in by_user.items():
            parts.append(f'<details class="raw-tweets"><summary>@{esc(user)} · {_plural(len(ts), "post")}</summary>'
                         f'<ul class="feed">{"".join(_tweet_card(t) for t in ts)}</ul></details>')
    return _panel(_x_panel_id(env), "".join(parts))


# ---------- institutional ----------

INST_INTRO = '<p class="eyebrow">Institutional Analysis · Bank Research</p>'
PROVENANCE_LABELS = {"bank-published": "bank site", "press": "press write-up", "user-pdf": "your PDF"}


CHAIN_LABELS = {"supply_chain": "supply chain", "cooling": "cooling"}


def _chain(c):
    return f'<span class="badge chain-{esc(c)}">{esc(CHAIN_LABELS.get(c, c))}</span>' if c else ""


def _chain_claims(items, evidence):
    if not items:
        return '<p class="dim">Nothing in the evidence.</p>'
    return '<ul class="claims">' + "".join(
        f'<li>{_chain(c.get("chain"))} {esc(c.get("text"))} {_chips(c.get("refs"), evidence)}</li>'
        for c in items) + "</ul>"


def _prov(p):
    return f'<span class="badge prov-{esc(p)}">{esc(PROVENANCE_LABELS.get(p, p))}</span>'


def _inst_sources(inst_rows, papers):
    """Rows for the sources table: discovered items + bank-tagged papers, newest first."""
    rows = [dict(r, kind="item") for r in inst_rows]
    rows += [{"banks": [p["bank"]], "provenance": "user-pdf", "title": p.get("title"), "url": None,
              "published": (p.get("uploaded_at") or "")[:10], "status": p.get("status"), "kind": "pdf"}
             for p in papers if p.get("bank")]
    return sorted(rows, key=lambda r: r.get("published") or "", reverse=True)


def _inst_counts(inst_rows, papers):
    counts = {}
    for r in _inst_sources(inst_rows, papers):
        for b in r["banks"]:
            counts[b] = counts.get(b, 0) + 1
    return counts


def build_inst_body(env):
    """Inner HTML of the cross-bank panel. Also served by the server after a rebuild."""
    if not env:
        return ('<p class="dim">No view built yet. Find research with '
                '<code>python tools/discover_bank_research.py</code> and/or upload PDFs with a bank tag in the '
                '<a href="#" data-panel="panel-data-research">Research Assistant</a>, then click '
                '<em>Rebuild view</em>.</p>')
    if env.get("status") != "ok":
        return f'<p class="unavailable">View {esc(env.get("status"))}: {esc(env.get("error"))}</p>'
    v, ev = env.get("view") or {}, env.get("evidence") or {}
    kinds = {}
    for e in ev.values():
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    names = inst.bank_names()
    parts = [f'<p class="ref">As of <span class="mono">{esc(env.get("as_of"))}</span> · {esc(env.get("model"))} · '
             + " · ".join(f"{n} {esc(PROVENANCE_LABELS.get(k, k))} excerpts" for k, n in sorted(kinds.items()))
             + "</p>",
             "<h2>Summary</h2>", _chain_claims(v.get("summary"), ev)]
    banks = {b.get("bank"): b for b in v.get("banks") or []}
    rows = "".join(
        f'<tr><td><a href="#" data-panel="panel-inst-{esc(bid)}">{esc(name)}</a></td>'
        f'<td><span class="badge cov-{esc((banks.get(bid) or {}).get("coverage", "none"))}">'
        f'{esc((banks.get(bid) or {}).get("coverage", "none"))}</span></td>'
        f'<td>{esc((banks.get(bid) or {}).get("headline", "—"))}</td></tr>' for bid, name in names.items())
    parts.append('<h2>By bank</h2><table class="papers"><thead><tr><th>Bank</th><th>Coverage</th>'
                 f'<th>Headline</th></tr></thead><tbody>{rows}</tbody></table>')
    parts.append("<h2>Where the banks agree</h2>" + _chain_claims(v.get("consensus"), ev))
    parts.append("<h2>Where they differ</h2>")
    div = v.get("divergence") or []
    if div:
        for d in div:
            pos = "".join(f'<li><strong>{esc(names.get(p.get("bank"), p.get("bank")))}</strong> — '
                          f'{esc(p.get("text"))} {_chips(p.get("refs"), ev)}</li>' for p in d.get("positions", []))
            parts.append(f'<div class="disagreement"><h3>{esc(d.get("topic"))} {_chain(d.get("chain"))}</h3>'
                         f'<ul class="claims">{pos}</ul></div>')
    else:
        parts.append('<p class="dim">No differences found in the evidence.</p>')
    gaps = v.get("gaps") or []
    if gaps:
        parts.append("<h2>Gaps</h2><ul class=\"claims\">" + "".join(f"<li>{esc(g)}</li>" for g in gaps) + "</ul>")
    warnings = env.get("warnings") or []
    if warnings:
        parts.append(f'<details class="warnings"><summary>{len(warnings)} citation warnings</summary><ul>'
                     + "".join(f"<li>{esc(w)}</li>" for w in warnings) + "</ul></details>")
    return "".join(parts)


def build_inst_consensus_panel(env):
    body = (INST_INTRO + '<h1>Bank research on the AI buildout</h1>'
            '<p class="lede">What J.P. Morgan, Goldman Sachs, Morgan Stanley, Citi and Bank of America have said '
            'about the AI supply chain and the cooling chain, from their public sites, press write-ups of their notes, and research '
            'PDFs you upload. Client notes are paywalled, so coverage depends on what you upload.</p>'
            '<div class="rebuild"><button id="inst-rebuild" type="button" disabled>Rebuild view</button>'
            '<span class="dim">One paid Claude call per rebuild. Needs '
            '<code>python tools/ai_capital_server.py</code> running.</span></div>'
            '<p id="inst-status" class="paste-status" aria-live="polite"></p>'
            f'<div id="inst-body">{build_inst_body(env)}</div>')
    return _panel("panel-inst-consensus", body)


def _source_list(rows):
    if not rows:
        return '<p class="dim">No sources yet.</p>'
    lis = []
    for r in rows:
        title = (f'<a href="{esc(r["url"])}" target="_blank" rel="noopener">{esc(r.get("title"))}</a>'
                 if r.get("url") else esc(r.get("title")))
        lis.append(f'<li>{_prov(r["provenance"])} {"".join(_chain(t) for t in r.get("themes") or [])} {title} '
                   f'<span class="ref">{esc(r.get("published") or "—")}'
                   + (f' · names {esc(", ".join(r["banks"]))}' if len(r["banks"]) > 1 else "")
                   + (f' · {esc(r["status"])}' if r.get("kind") == "pdf" and r.get("status") != "indexed" else "")
                   + "</span></li>")
    return '<ul class="feed">' + "".join(lis) + "</ul>"


def build_inst_bank_panel(bid, name, env, sources):
    parts = [INST_INTRO, f"<h1>{esc(name)}</h1>"]
    b = next((x for x in ((env or {}).get("view") or {}).get("banks") or [] if x.get("bank") == bid), None)
    ev = (env or {}).get("evidence") or {}
    if b and (env or {}).get("status") == "ok":
        parts.append(f'<p class="lede">{esc(b.get("headline"))} '
                     f'<span class="badge cov-{esc(b.get("coverage"))}">{esc(b.get("coverage"))}</span></p>')
        claims = b.get("claims") or []
        for chain, title in (("supply_chain", "On the AI supply chain"), ("cooling", "On the cooling chain")):
            parts.append(f"<h2>{title}</h2>" + _claims([c for c in claims if c.get("chain") == chain], ev))
        tk = b.get("tickers") or []
        if tk:
            parts.append('<h2>Stock views</h2><ul class="claims">' + "".join(
                f'<li>{_chain(t.get("chain"))} <span class="mono">{esc(t.get("ticker"))}</span> — {esc(t.get("view"))} '
                f'{_chips(t.get("refs"), ev)}</li>' for t in tk) + "</ul>")
    else:
        parts.append('<p class="dim">Not in a built view yet — rebuild the cross-bank view.</p>')
    parts.append("<h2>Sources</h2>" + _source_list([r for r in sources if bid in r["banks"]]))
    return _panel(f"panel-inst-{bid}", "".join(parts))


def build_inst_sources_panel(sources, last_run=None):
    note = ""
    if last_run:
        note = (f'<p class="ref">Last discovery {esc(last_run.get("at"))} · {esc(last_run.get("new"))} new · '
                f'{esc(last_run.get("rejected"))} rejected by the relevance gate</p>')
        if last_run.get("errors"):
            note += ('<details class="warnings"><summary>Discovery warnings</summary><ul>'
                     + "".join(f"<li>{esc(e)}</li>" for e in last_run["errors"]) + "</ul></details>")
    rows = "".join(
        f'<tr><td>{esc(", ".join(r["banks"]))}</td><td class="mono">{esc(r.get("published") or "—")}</td>'
        f'<td>{_prov(r["provenance"])} {"".join(_chain(t) for t in r.get("themes") or [])}</td><td>'
        + (f'<a href="{esc(r["url"])}" target="_blank" rel="noopener">{esc(r.get("title"))}</a>' if r.get("url")
           else esc(r.get("title"))) + "</td></tr>" for r in sources)
    table = ('<table class="papers"><thead><tr><th>Bank</th><th>Date</th><th>Source</th><th>Title</th></tr></thead>'
             f'<tbody>{rows}</tbody></table>') if sources else '<p class="dim">No sources yet.</p>'
    return _panel("panel-inst-sources", INST_INTRO + "<h1>Sources</h1>"
                  '<p class="lede">Every item the view can draw on. Bank site = the bank\'s own public page; '
                  'press write-up = second-hand report of a note; your PDF = a note you uploaded with a bank tag.</p>'
                  + note + table)


# ---------- earnings calls ----------

VERDICT_CLASS = {"raised": "up", "cut": "down", "not repeated": "down", "maintained": "flat", "initiated": "flat"}
STATUS_LABEL = {"went-silent": "went silent", "delayed": "delayed", "new": "new", "reiterated": "reiterated",
                "delivered": "delivered"}


def load_earnings(data_root=DATA_ROOT):
    """{ticker: report or None} for every configured ticker. A broken store renders as unavailable."""
    out = {}
    for t in er.tickers():
        try:
            out[t] = etrack.build_report(t, data_root)
            out[t]["sources"] = fet.load_sources(t, data_root)
        except Exception as exc:  # corrupt JSON, schema drift — the panel says so instead of crashing
            out[t] = {"ticker": t, "error": f"{type(exc).__name__}: {exc}"}
    return out


def fmt_value(v, unit):
    if v is None:
        return "—"
    if unit == "USD_m":
        return f"${v / 1000:,.2f}bn" if abs(v) >= 1000 else f"${v:,.0f}m"
    if unit == "pct":
        return f"{v:,.1f}%"
    if unit in ("ratio", "x"):
        return f"{v:,.2f}x"
    if unit == "USD_per_share":
        return f"${v:,.2f}"
    return f"{v:,.4g}"


def _range(low, high, mid, unit):
    if low is not None and high is not None:
        return f"{fmt_value(low, unit)} – {fmt_value(high, unit)}"
    return fmt_value(mid, unit)


def _unverified(item):
    return ' <span class="badge unverified" title="Quote or number not found in the cited turn">unverified</span>' \
        if item.get("verified") is False else ""


def _delta(row, kind):
    pct, pp = row.get(f"{kind}_pct"), row.get(f"{kind}_pp")
    if pp is not None:
        cls = "up" if pp > 0.005 else "down" if pp < -0.005 else "flat"
        return f'<span class="chg {cls} mono">{pp:+.1f}pp</span>'
    return chg(pct)


def _earn_status_table(rep):
    rows = "".join(
        f'<tr><td class="mono">{esc(s["quarter"])}</td><td>{esc(s["transcript"] or "—")}</td>'
        f'<td>{esc(s["extraction"] or "—")}</td><td>{esc(s["matches"] or "—")}</td>'
        f'<td class="num mono">{s["warnings"]}</td><td class="dim">{esc(s["error"] or "")}</td></tr>'
        for s in rep["status"])
    return ('<details class="warnings"><summary>Pipeline status by quarter</summary>'
            '<table class="papers"><thead><tr><th>Quarter</th><th>Transcript</th><th>Extraction</th><th>Matching</th>'
            f'<th>Warnings</th><th></th></tr></thead><tbody>{rows}</tbody></table></details>')


REGION_WORDS = ("americas", "north america", "apac", "asia", "china", "emea", "europe", "latin")
RESULT_TILES = (("metric:revenue", "Net sales"), ("metric:organic_revenue_growth", "Organic growth"),
                ("metric:adj_operating_margin", "Adj. operating margin"), ("metric:adj_eps", "Adj. EPS"),
                ("metric:adj_free_cash_flow", "Adj. free cash flow"), ("metric:net_leverage", "Net leverage"))


def _metric_group(key):
    if key.startswith("metric:"):
        return "Headline"
    return "By region" if any(w in key for w in REGION_WORDS) else "Other"


def _results_read(rep):
    by = {r["key"]: r for r in rep["metrics"]}
    bits = []
    if "metric:revenue" in by:
        r = by["metric:revenue"]
        bits.append(f'net sales {fmt_value(r["latest"], r["unit"])}'
                    + (f' ({r["yoy_pct"]:+.1f}% YoY)' if r.get("yoy_pct") is not None else ""))
    for k, name in (("metric:organic_revenue_growth", "organic growth"),
                    ("metric:adj_operating_margin", "adj. operating margin")):
        if k in by:
            bits.append(f'{name} {fmt_value(by[k]["latest"], by[k]["unit"])}')
    read = f'{rep["latest"]}: ' + ("; ".join(bits) if bits else f'{_plural(len(rep["metrics"]), "metric")} reported') + "."
    if all(r.get("prior") is None for r in rep["metrics"]):
        read += " No prior quarter to compare."
    return read


def _earn_metrics(rep, ev):
    rows = rep["metrics"]
    latest = rep["latest"]
    ref = f'{rep["ticker"]} {latest} call transcript; QoQ/YoY computed here' if latest else "earnings tracker"
    if not rows:
        return _fa_block(1, "Results vs prior quarter", "e_results", "No extracted results yet.", "", ref, prefix="ea")
    prior_q = er.prev_quarter(latest)
    note = rows[0].get("note") if all(r.get("prior") is None for r in rows) else None
    by = {r["key"]: r for r in rows}
    tiles = _fa_stats([(label, "e_results", fmt_value(by[k]["latest"], by[k]["unit"]))
                       for k, label in RESULT_TILES if k in by], fit=True)
    def row(r):
        return (f'<tr><td>{esc(r["label"])}{_unverified(r)}</td>'
                f'<td class="num mono">{esc(fmt_value(r["latest"], r["unit"]))}</td>'
                f'<td class="num mono">{esc(fmt_value(r["prior"], r["unit"]))}</td>'
                f'<td class="num">{_delta(r, "qoq")}</td><td class="num">{_delta(r, "yoy")}</td>'
                f'<td class="src">{_chip(r.get("ref"), ev)}</td></tr>')
    body = ""
    for grp in ("Headline", "By region", "Other"):
        members = [r for r in rows if _metric_group(r["key"]) == grp]
        if members:
            body += f'<tr class="grp"><th colspan="6">{grp}</th></tr>' + "".join(row(r) for r in members)
    table = ('<div class="fa-scroll"><table class="comps fa-table"><thead><tr><th>Metric</th>'
             f'<th class="num">{esc(latest)}</th><th class="num">{esc(prior_q)}</th><th class="num">{tip("QoQ", "qoq")}</th>'
             f'<th class="num">{tip("YoY", "yoy")}</th><th>Source</th></tr></thead><tbody>{body}</tbody></table></div>')
    inner = tiles + (f'<p class="dim">{esc(note)}.</p>' if note else "") + table
    if rep["missing"]:
        inner += ('<h4 class="fa-sub">Reported last call, missing this call</h4><ul class="claims">' + "".join(
            f'<li>{esc(m["label"])} <span class="dim">— {esc(fmt_value(m["last_value"], m["unit"]))} in '
            f'{esc(m["last_quarter"])}</span> {_chip(m.get("ref"), ev)}</li>' for m in rep["missing"]) + "</ul>")
    return _fa_block(1, "Results vs prior quarter", "e_results", _results_read(rep), inner, ref, prefix="ea")


GUIDANCE_TILES = (("raised", "Raised"), ("cut", "Cut"), ("maintained", "Maintained"), ("initiated", "New"),
                  ("not repeated", "Not repeated"))
PROMISE_TILES = (("delivered", "Delivered"), ("reiterated", "Reiterated"), ("new", "New"), ("delayed", "Delayed"),
                 ("went-silent", "Went silent"))


def _counts(rows, field):
    out = {}
    for r in rows:
        out[r.get(field)] = out.get(r.get(field), 0) + 1
    return out


def _count_phrase(counts, order):
    return ", ".join(f"{counts[v]} {lbl.lower()}" for v, lbl in order if counts.get(v))


def _guidance_read(rep):
    rows = rep["guidance"]
    return (_count_phrase(_counts(rows, "verdict"), GUIDANCE_TILES) + ".") if rows else "No guidance extracted."


def _promise_read(rep):
    recs = rep["commitments"]
    if not recs:
        return "No commitments tracked yet."
    return f'{_plural(len(recs), "commitment")}: {_count_phrase(_counts(recs, "status"), PROMISE_TILES)}.'


def _tone_read(rep):
    series = rep["tone_series"]
    if not series:
        return "No transcripts ingested yet."
    last = series[-1]
    head = f'{last["quarter"]}: {_plural(last["questions"], "analyst question")}'
    if not last["graded"]:
        return head + "; answers not graded yet."
    return f'{head}; {last["deflected"]} deflected, {last["partial"]} partly answered.'


def _earn_guidance(rep, ev):
    rows = rep["guidance"]
    ref = "guidance from the call transcripts; midpoints and verdicts computed here"
    if not rows:
        return _fa_block(2, "Guidance", "e_guidance", "No guidance extracted.", "", ref, prefix="ea")
    body = "".join(
        f'<tr><td>{esc(g["label"])}{_unverified(g)}</td><td class="mono">{esc(g["period"])}</td>'
        f'<td class="num mono">{esc(_range(g["prior_low"], g["prior_high"], g["prior_mid"], g["unit"]))}'
        + (f' <span class="dim">({esc(g["prior_quarter"])})</span>' if g["prior_quarter"] else "") + "</td>"
        f'<td class="num mono">{esc(_range(g["low"], g["high"], g["mid"], g["unit"]))}</td>'
        f'<td class="num">{chg(g["mid_change_pct"])}</td>'
        f'<td><span class="badge verdict-{VERDICT_CLASS.get(g["verdict"], "flat")}">{esc(g["verdict"])}</span>'
        + (f' <span class="dim">{esc(g["note"])}</span>' if g.get("note") else "") + "</td>"
        f'<td class="src">{_chip(g.get("ref") or g.get("prior_ref"), ev)}</td></tr>' for g in rows)
    counts = _counts(rows, "verdict")
    tiles = _fa_stats([(lbl, "verdict", str(counts.get(v, 0))) for v, lbl in GUIDANCE_TILES], fit=True)
    table = ('<div class="fa-scroll"><table class="comps fa-table"><thead><tr><th>Guidance</th><th>Period</th>'
             '<th class="num">Prior</th><th class="num">Now</th><th class="num">Midpoint</th>'
             f'<th>{tip("Verdict", "verdict")}</th><th>Source</th></tr></thead><tbody>{body}</tbody></table></div>')
    return _fa_block(2, "Guidance", "e_guidance", _guidance_read(rep), tiles + table, ref, prefix="ea")


def _rate(v):
    """Hedges per 1k words; None when a section is absent (e.g. a results report with no Q&A)."""
    return "—" if v is None else f"{v:.1f}"


def _earn_tone(rep, ev):
    series = rep["tone_series"]
    ref = "call transcripts; word counts and grades computed here"
    if not series:
        return _fa_block(3, "Tone & Q&A", "e_tone", "No transcripts ingested yet.", "", ref, prefix="ea")
    data = {"quarters": [r["quarter"] for r in series],
            "hedge_prepared": [r["prepared"]["hedge_per_k"] for r in series],
            "hedge_qa": [r["qa"]["hedge_per_k"] for r in series],
            "caution": [r["prepared"]["caution_per_k"] for r in series],
            "evasive": [(r["deflected"] + r["partial"]) if r["graded"] else None for r in series]}
    last = series[-1]
    g = last["graded"]
    out = _fa_stats([("Analyst questions", "deflected", str(last["questions"])),
                     ("Deflected", "deflected", str(last["deflected"]) if g else "—"),
                     ("Partly answered", "deflected", str(last["partial"]) if g else "—"),
                     ("Hedges /1k, prepared", "hedge_rate", _rate(last["prepared"]["hedge_per_k"])),
                     ("Hedges /1k, Q&A", "hedge_rate", _rate(last["qa"]["hedge_per_k"]))], fit=True)
    out += (f'<div class="chart-wrap"><canvas data-tone="{esc(json.dumps(data))}" '
           'aria-label="Tone by quarter: hedges per 1,000 words and evasive answers"></canvas></div>'
           '<p class="ref">Hedge and caution words per 1,000 words of management speech (lexicons in '
           'earnings_tracker.json) · evasive = analyst questions judged deflected or partly answered.</p>')
    qa_line = (f'{last["questions"]} analyst questions · {last["deflected"]} deflected · {last["partial"]} partly answered'
               if last["graded"] else f'{last["questions"]} analyst questions · answers not graded yet (extract this call)')
    if last.get("closing_remarks"):
        qa_line += f' · {_plural(last["closing_remarks"], "sign-off")} not counted'
    out += f'<h4 class="fa-sub">{esc(last["quarter"])}: {esc(qa_line)}</h4>'
    if last["deflections"]:
        out += '<ul class="claims">' + "".join(
            f'<li><span class="badge stance-{"bearish" if d["quality"] == "deflected" else "mixed"}">{esc(d["quality"])}</span> '
            f'<strong>{esc(d["analyst"] or "Analyst")}</strong> on {esc(d["topic"])} — “{esc(d["quote"])}”{_unverified(d)} '
            f'{_chip(d.get("ref"), ev)}</li>' for d in last["deflections"]) + "</ul>"
    if last["hedge_quotes"]:
        out += '<h4 class="fa-sub">Most hedged sentences</h4><ul class="claims">' + "".join(
            f'<li>“{esc(h["text"])}” <span class="dim">{_plural(h["hedges"], "hedge")}</span> {_chip(h["ref"], ev)}</li>'
            for h in last["hedge_quotes"]) + "</ul>"
    if rep["dropped_topics"]:
        out += '<h4 class="fa-sub">Topics that dropped out</h4><ul class="claims">' + "".join(
            f'<li><strong>{esc(d["topic"])}</strong> — mentioned '
            + ", ".join(f'{n}× in {esc(q)}' for q, n in zip(d["prior_quarters"], d["prior_counts"]))
            + f', not at all in {esc(last["quarter"])}</li>' for d in rep["dropped_topics"]) + "</ul>"
    topics = list(series[0]["topics"])
    head = "".join(f'<th class="num mono">{esc(r["quarter"])}</th>' for r in series)
    body = "".join(f'<tr><td>{esc(t)}</td>' + "".join(
        f'<td class="num mono{" zero" if not r["topics"].get(t) else ""}">{r["topics"].get(t, 0)}</td>' for r in series)
        + "</tr>" for t in topics)
    out += ('<details class="topic-matrix"><summary>Topic mentions by quarter</summary><div class="table-scroll">'
            f'<table class="comps"><thead><tr><th>Topic</th>{head}</tr></thead><tbody>{body}</tbody></table></div></details>')
    return _fa_block(3, "Tone & Q&A", "e_tone", _tone_read(rep), out, ref, prefix="ea")


def _earn_promises(rep, ev):
    recs = rep["commitments"]
    ref = "commitments extracted from each call; matched across calls, status computed here"
    if not recs:
        return _fa_block(4, "Promise tracker", "e_promises", "No commitments tracked yet.", "", ref, prefix="ea")
    rows = []
    for r in recs:
        flags = ""
        if r.get("overdue"):
            flags += ' <span class="badge verdict-down">overdue</span>'
        if r.get("review"):
            rv = r["review"]
            flags += (f' <span class="badge review" title="{esc(rv["reason"])}">needs review: same as '
                      f'“{esc(rv["proposed_project"])}”? {rv["confidence"]:.2f}</span>')
        hist = "".join(f'<li><span class="mono">{esc(h["quarter"])}</span> {esc(STATUS_LABEL.get(h["status"], h["status"]))}'
                       f' — {esc(h["statement"])}{_unverified(h)} {_chip(h.get("ref"), ev)}</li>' for h in r["history"])
        silent = (f'<br><span class="dim">silent for {_plural(r["silent_calls"], "call")}</span>'
                  if r["status"] == "went-silent" else "")
        rows.append(
            f'<tr class="promise-{esc(r["status"])}"><td><span class="badge status-{esc(r["status"])}">'
            f'{esc(STATUS_LABEL.get(r["status"], r["status"]))}</span>{silent}</td>'
            f'<td><strong>{esc(r["project"])}</strong>{flags}<br>{esc(r["statement"])}'
            f'<details><summary>{_plural(len(r["history"]), "mention")}</summary><ul class="claims">{hist}</ul></details></td>'
            f'<td class="mono">{esc(r["first_quarter"])}</td><td class="mono">{esc(r["last_mentioned"])}</td>'
            f'<td class="mono">{esc(r.get("target_period") or r.get("target_quarter") or "—")}</td></tr>')
    n_pending = rep["pending_reviews"]
    note = (f'<p class="unavailable review-note">{n_pending} low-confidence match{"" if n_pending == 1 else "es"} '
            'awaiting your review — '
            f'run <code>python tools/earnings_tracker.py review --ticker {esc(rep["ticker"])}</code>.</p>'
            if rep["pending_reviews"] else "")
    counts = _counts(recs, "status")
    tiles = _fa_stats([(lbl, "went_silent" if v == "went-silent" else "e_promises", str(counts.get(v, 0)))
                       for v, lbl in PROMISE_TILES if v != "delayed" or counts.get(v)], fit=True)
    return _fa_block(4, "Promise tracker", "e_promises", _promise_read(rep), tiles + note
                     + '<div class="table-scroll"><table class="papers promises"><thead><tr><th>Status</th><th>Commitment</th>'
            f'<th>First said</th><th>Last mentioned</th><th>Target</th></tr></thead><tbody>{"".join(rows)}</tbody>'
            '</table></div><p class="ref">Went silent = not mentioned on the latest call and not delivered. '
            'Matches ≥ 0.80 confidence merge automatically; 0.50–0.80 wait for your review.</p>', ref, prefix="ea")


def _earn_sources(rep):
    """Per quarter: where the transcript came from and the company's own release on EDGAR."""
    src = rep.get("sources") or {}
    if not src:
        return ""
    rows = []
    for q in er.sort_quarters(src):
        t, r = src[q].get("transcript"), src[q].get("release")
        tcell = (f'{esc(t["provider"])} API · {t["turns"]} turns · fetched {esc(t["fetched_at"][:10])}' if t
                 else '<span class="dim">supplied by hand</span>')
        rcell = (f'<a href="{esc(r["url"])}" target="_blank" rel="noopener">8-K {esc(r["accession"])}</a> · filed {esc(r["filed"])}'
                 if r else '<span class="dim">not fetched</span>')
        rows.append(f'<tr><td class="mono">{esc(q)}</td><td>{tcell}</td><td>{rcell}</td></tr>')
    return ('<details class="warnings"><summary>Sources by quarter</summary><table class="comps"><thead><tr><th>Quarter</th><th>Transcript</th>'
            '<th>Earnings release (SEC EDGAR)</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table>'
            '<p class="ref">Transcripts come from a licensed transcript API, never scraped. Releases are the company\'s '
            'own 8-K Ex-99.1, kept as primary sources; the analysis above reads the transcripts.</p></details>')


# Public page only: the tracker's method write-up (README section of the equity-research repo).
TRACKER_METHOD_URL = "https://github.com/Oll128/equity-research#earnings-call-tracker"


def build_earnings_panel(ticker, rep, stock=None, name=None, method_url=None):
    pid = f"panel-earnings-{esc(ticker)}"
    name = (rep or {}).get("name") or name or ticker
    method = (f' · <a href="{esc(method_url)}" target="_blank" rel="noopener">How this tracker works ↗</a>'
              if method_url else "")
    head = (f'<p class="eyebrow">{esc(name)} · Earnings calls</p><h1>{esc(name)} <span class="mono ticker">{esc(ticker)}</span></h1>'
            + build_next_call(stock)
            + f'<p class="ref"><a href="#" data-panel="panel-stock-{esc(ticker)}">Stock page →</a>{method}</p>')
    if rep is None or rep.get("error"):
        reason = (rep or {}).get("error") or "earnings data not loaded"
        return _panel(pid, head + f'<p class="unavailable">Earnings tracker unavailable — {esc(reason)}</p>')
    inbox = f"data/ai_capital/earnings/{ticker}/inbox/"
    if not rep["quarters"]:
        return _panel(pid, head + '<p class="lede">No transcripts yet. Save each call\'s transcript (PDF, DOCX or '
                      f'text) into <code>{esc(inbox)}</code> named <code>{esc(ticker)}_2026Q2.pdf</code> '
                      f'(<code>{esc(ticker)}_&lt;YYYY&gt;Q&lt;N&gt;</code>), then run '
                      f'<code>python tools/earnings_tracker.py ingest --ticker {esc(ticker)}</code> (free) and '
                      f'<code>extract --dry-run</code> for the cost of the paid step.</p>')
    ev = rep["evidence"]
    loaded = (f'{_plural(len(rep["quarters"]), "call")} loaded ({esc(rep["quarters"][0])}–{esc(rep["quarters"][-1])})'
              f' · {len(rep["extracted"])} extracted' + (f' · latest {esc(rep["latest"])}' if rep["latest"] else ""))
    warn = (f'<details class="warnings"><summary>{_plural(len(rep["warnings"]), "check warning")}</summary><ul>'
            + "".join(f"<li>{esc(w)}</li>" for w in rep["warnings"]) + "</ul></details>") if rep["warnings"] else ""
    data = _fa_block(5, "Data & sources", "e_sources",
                     f'{_plural(len(rep["quarters"]), "call")} loaded, {len(rep["extracted"])} extracted'
                     + (f', {_plural(len(rep["warnings"]), "check warning")}' if rep["warnings"] else "") + ".",
                     _earn_status_table(rep) + _earn_sources(rep) + warn,
                     "transcript API, SEC EDGAR, earnings_tracker.py", prefix="ea")
    parts = [head, f'<p class="lede">{loaded}. Numbers and quotes come from the transcripts; every change, '
                   'midpoint and count is computed in Python.</p>',
             '<h2>Latest call</h2><p class="lede fa-intro">Four checks on what management said, then where it came '
             'from. Hover or tab to any underlined term for a definition; the one-line reads use fixed rules, not '
             'judgement.</p>',
             _earn_metrics(rep, ev), _earn_guidance(rep, ev), _earn_tone(rep, ev), _earn_promises(rep, ev), data]
    return _panel(pid, "".join(parts))


def build_market_strip(universe, stocks):
    """One cell per layer of both chains: equal-weight 1D move of the names in it. Click → that layer."""
    stocks = stocks or {}
    cells = []
    for s in universe["sections"]:
        if s["kind"] == "sc_layer":
            ts, code = _sc_tickers_in_layer(universe, s["layer"]), f'SC{s["layer"]}'
            name = next(l["short"] if l.get("short") else l["name"] for l in _sc(universe)["layers"]
                        if l["number"] == s["layer"])
        elif s["kind"] == "layer":
            ts, code = _tickers_in_layer(universe, s["layer"]), f'CL{s["layer"]}'
            name = next(l["name"] for l in universe["layers"] if l["number"] == s["layer"])
        else:
            continue
        val = (chg(_avg([stock_returns(stocks.get(t["ticker"]))["1d"] for t in ts])) if ts
               else '<span class="chg flat mono">—</span>')
        cells.append(f'<a href="#" data-section="{esc(s["id"])}" class="cell">'
                     f'<span class="code mono">{code}</span><span class="cell-name">{esc(name)}</span>'
                     f'<span class="cell-val">{val}<span class="n mono">{_plural(len(ts), "name")}</span></span></a>')
    return (f'<nav class="strip" aria-label="Layer moves, equal-weight 1D">'
            f'<span class="strip-label">Layers · EW 1D</span>{"".join(cells)}</nav>')


def build_investment_panel():
    return _panel("panel-investment", '<p class="eyebrow">Investment Process</p><h1>Model portfolios</h1>'
                  '<p class="dim">This section is built separately.</p>')


# ---------- public (portfolio) page ----------

PUBLIC_TITLE = "AI Data-Centre Cooling — Bottom-up Equity Research"
PUBLIC_THEME = "Industry structure, competitive dynamics and unit economics of the cooling chain"
PUBLIC_SECTIONS = ("about", "outlook", "grp-physical", "layer-1", "layer-2", "layer-3", "layer-4")


PUBLIC_EMPTY_LAYER = {  # an empty layer reads as unfinished work on a portfolio page; say why it is empty
    '<p class="subnav-empty">No picks yet</p>': '<p class="subnav-empty">Mapped at industry level</p>',
    '<p class="dim">No picks yet in this layer.</p>':
        '<p class="dim">No listed company in this layer is covered yet; it is mapped at industry level.</p>',
}


def public_universe(universe, with_outlook=True):
    """The cooling chain only: no supply-chain layers or tickers, no third-party or server-backed sections.
    The outlook is left out when no successful build exists, rather than shown as an empty page."""
    by_id = {s["id"]: s for s in universe["sections"]}
    by_id["about"] = {"id": "about", "label": "About this research", "kind": "about"}
    keep = [i for i in PUBLIC_SECTIONS if with_outlook or i != "outlook"]
    return dict(universe, title=PUBLIC_TITLE, theme=PUBLIC_THEME,
                sections=[by_id[i] for i in keep if i in by_id],
                supply_chain={"layers": [], "tickers": []})


def build_about_panel(universe, run_date, byline=None):
    a = sa.ASSUMPTIONS
    names = universe["tickers"]
    layers = "".join(
        f'<li><a href="#" data-section="layer-{l["number"]}">Layer {l["number"]} — {esc(l["name"])}</a>: '
        f'{esc(l["description"])} <span class="dim">({_plural(len(_tickers_in_layer(universe, l["number"])), "name")})'
        f'</span></li>' for l in universe["layers"])
    with_calls = sorted(t for t in er.tickers() if any(n["ticker"] == t for n in names))
    pillars = [
        ("1 · ROIC &amp; durability", f'Return on invested capital against a {a["roic_hurdle"]:.0%} hurdle, its trend, '
         'and incremental ROIC on the capital added.'),
        ("1b · Margins (unit economics)", 'Gross and operating margin, overheads ÷ revenue and incremental operating '
         'margin, annual and last five quarters, set against rivals.'),
        ("2 · FCF &amp; conversion", f'Free cash flow ÷ net income (≥{a["fcf_conversion_good"]:.0%} good, '
         f'&lt;{a["fcf_conversion_weak"]:.0%} weak), with stock-based pay and dilution flagged.'),
        ("3 · Growth &amp; funding", 'Revenue growth and whether it was funded internally; acquisition spend ÷ FCF '
         'separates bought growth from organic.'),
        ("4 · Balance sheet &amp; refinancing", 'Net debt ÷ EBITDA, interest cover and, for SEC filers, the debt-maturity '
         'ladder from 10-K XBRL.'),
        ("5 · Valuation vs expectations", f'Multiples against named rivals, plus a reverse DCF: the free-cash-flow growth '
         f'the price implies at a {a["discount_rate"]:.0%} discount rate ({a["discount_sensitivity"][0]:.0%}–'
         f'{a["discount_sensitivity"][1]:.0%} sensitivity), {a["dcf_years"]} years, {a["terminal_growth"]:.0%} terminal.'),
        ("6 · Estimate revisions &amp; news", 'Direction of EPS revisions and price-target changes, and what moved them.'),
    ]
    by = f'<p class="byline">{esc(byline)}</p>' if byline else ""
    body = (
        '<p class="eyebrow">About this research</p>'
        f'<h1>{esc(PUBLIC_TITLE)}</h1>{by}'
        '<p class="lede">AI servers run hot enough that air alone no longer cools them. This research maps the listed '
        'companies that move that heat out of the data centre, from the cold plate on the chip to the chillers on the '
        f'roof, and works through each one from the bottom up. {_plural(len(names), "company", "companies")} across '
        f'{len(universe["layers"])} layers, as of {run_date.strftime("%d %b %Y")}.</p>'
        '<h2>Industry structure</h2>'
        '<p>The chain is split by where each product sits in the heat path. Each layer page sets out what the layer '
        'does, who supplies it and how the names trade against each other.</p>'
        f'<ul class="claims">{layers}</ul>'
        '<h2>Company deep dives</h2>'
        '<p>Every company page runs the same framework, in this order of importance:</p>'
        '<dl class="facts">' + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in pillars) + '</dl>'
        + (f'<p>{", ".join(esc(t) for t in with_calls)} also have an earnings-call tracker. It covers results against '
           'guidance, management promises followed quarter to quarter (kept, repeated, gone quiet), and the tone of '
           'the Q&amp;A.</p>' if with_calls else "")
        + '<h2>Competitive dynamics</h2>'
        '<p>Each company is benchmarked against seven or eight named listed rivals that compete with it product for '
        'product. The rival median sits under every metric, and the full comparison table is at the foot of each page.</p>'
        '<h2>Sources and tools</h2>'
        '<p>Financial statements for US-listed companies come as reported from their SEC 10-K and 10-Q filings '
        '(EDGAR XBRL), including debt maturities. Non-US statements, prices and consensus estimates come from '
        'Yahoo Finance, and '
        'management commentary from earnings-call transcripts. The pipeline is written in Python. An AI model '
        '(Claude) was used for two steps: extracting guidance and promises from transcripts, and drafting the '
        'outlook. Both cite their sources. The framework, the order of the pillars, the thresholds and the choice of '
        'companies are the author\'s own.</p>'
        f'<p class="caveat">Static snapshot dated {run_date.isoformat()}. Research for discussion, not investment '
        'advice.</p>')
    return _panel("panel-about", body)


# ---------- page ----------

CSS = """
:root {
  /* Institutional research palette: cool paper, navy ink, finance green/red. See .impeccable.md. */
  --surface: oklch(97.6% 0.004 255); --surface-elev: oklch(99.3% 0.002 255); --surface-sunk: oklch(95.3% 0.006 255);
  --navy: oklch(24.5% 0.055 258); --navy-2: oklch(31% 0.06 258); --on-navy: oklch(95% 0.012 258); --on-navy-dim: oklch(74% 0.03 258);
  --ink: oklch(21% 0.025 258); --ink-muted: oklch(43% 0.02 258); --ink-dim: oklch(57% 0.015 258);
  --accent: oklch(41% 0.115 258); --accent-wash: oklch(93.5% 0.024 258);
  --up: oklch(46% 0.12 152); --down: oklch(50% 0.17 27); --down-wash: oklch(50% 0.17 27 / 0.14); --warn: oklch(52% 0.11 65);
  --teal: oklch(46% 0.075 195); --teal-wash: oklch(94% 0.02 195);
  --border: oklch(90.5% 0.006 258); --border-strong: oklch(81% 0.012 258);
  --chart: oklch(41% 0.115 258); --chart-fill: oklch(41% 0.115 258 / 0.07);
  --display: 'Sentient', Georgia, serif; --body: 'Switzer', system-ui, sans-serif;
  --mono: 'JetBrains Mono', ui-monospace, monospace;
  --space-xs: 4px; --space-sm: 8px; --space-md: 12px; --space-lg: 16px; --space-xl: 24px; --space-2xl: 32px; --space-3xl: 48px;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--surface); color: var(--ink); font: 14.5px/1.55 var(--body); }
a { color: var(--accent); text-underline-offset: 2px; }
.mono { font-family: var(--mono); font-variant-numeric: tabular-nums; font-size: .92em; }
.dim { color: var(--ink-dim); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

/* masthead */
.topbar { background: var(--navy); color: var(--on-navy); padding: var(--space-md) var(--space-xl); display: flex; justify-content: space-between; align-items: center; gap: var(--space-xl); flex-wrap: wrap; }
.topbar .brand { display: flex; align-items: baseline; gap: var(--space-md); flex-wrap: wrap; }
.topbar h1 { font: 500 20px/1.2 var(--display); margin: 0; letter-spacing: .005em; }
.topbar .theme { color: var(--on-navy-dim); font-size: 13px; }
.asof { display: flex; gap: var(--space-xl); margin: 0; }
.asof div { display: grid; gap: 1px; }
.asof dt { font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; color: var(--on-navy-dim); }
.asof dd { margin: 0; font-size: 12.5px; color: var(--on-navy); }

/* layer strip */
.strip { display: grid; grid-template-columns: auto repeat(8, minmax(0, 1fr)); background: var(--surface-elev); border-bottom: 1px solid var(--border-strong); }
.strip-label { align-self: center; padding: 0 var(--space-lg) 0 var(--space-xl); font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); white-space: nowrap; }
.strip .cell { display: grid; gap: 1px; padding: var(--space-sm) var(--space-md); border-left: 1px solid var(--border); text-decoration: none; color: var(--ink); min-width: 0; }
.strip .cell:hover { background: var(--accent-wash); }
.strip .cell:nth-of-type(5) { border-left-color: var(--border-strong); }
.strip .code { font-size: 10.5px; color: var(--ink-dim); }
.strip .cell-name { font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.strip .cell-val { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-sm); font-size: 13px; }
.strip .n { font-size: 10.5px; color: var(--ink-dim); }

/* moves */
.chg { font-weight: 500; white-space: nowrap; }
.chg.up { color: var(--up); } .chg.down { color: var(--down); } .chg.flat { color: var(--ink-dim); }

/* three-column shell */
.layout { display: grid; grid-template-columns: 216px 236px minmax(0, 1fr); min-height: calc(100vh - 110px); }
.sidenav { background: var(--surface-sunk); border-right: 1px solid var(--border-strong); padding: var(--space-lg) var(--space-sm); }
.subnav-col { border-right: 1px solid var(--border); padding: var(--space-lg) var(--space-sm); background: var(--surface-elev); }
.sidenav a, .subnav a { display: block; padding: 5px 10px; border-radius: 3px; color: var(--ink-muted); text-decoration: none; font-size: 13.5px; line-height: 1.4; }
.sidenav a:hover, .subnav a:hover { background: var(--accent-wash); color: var(--ink); }
.sidenav a.active, .subnav a.active { background: var(--navy); color: var(--on-navy); }
.sidenav a.active .chg, .subnav a.active .chg, .subnav a.active .day-sub, .subnav a.active .tk { color: var(--on-navy); }
.nav-group { font-size: 10.5px; font-weight: 600; letter-spacing: .09em; text-transform: uppercase; color: var(--ink-dim); margin: var(--space-xl) 10px var(--space-xs); padding-top: var(--space-md); border-top: 1px solid var(--border-strong); }
.nav-group:first-child { margin-top: 0; padding-top: 0; border-top: 0; }
.subnav-label { font-size: 10.5px; font-weight: 600; letter-spacing: .09em; text-transform: uppercase; color: var(--ink-dim); margin: 0 10px var(--space-sm); }
.subnav-label.sub { margin: var(--space-lg) 10px var(--space-xs); font-weight: 500; }
.subnav-empty { color: var(--ink-dim); font-size: 13px; margin: var(--space-sm) 10px; }
.subnav a.tk-row { display: grid; grid-template-columns: 74px minmax(0, 1fr) auto; gap: var(--space-sm); align-items: baseline; }
.tk-row .tk { color: var(--ink); font-size: 12px; overflow: hidden; text-overflow: ellipsis; }
.tk-row .nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tk-row .chg { font-size: 11.5px; }

/* panels */
main { padding: var(--space-xl) var(--space-2xl) var(--space-3xl); max-width: 1180px; }
.eyebrow { margin: 0; color: var(--accent); font-size: 11px; font-weight: 600; letter-spacing: .08em; text-transform: uppercase; }
.panel h1 { font: 500 28px/1.2 var(--display); margin: var(--space-xs) 0 var(--space-sm); letter-spacing: -.005em; }
.panel h2 { font: 600 11.5px/1.3 var(--body); letter-spacing: .09em; text-transform: uppercase; color: var(--ink-muted); margin: var(--space-2xl) 0 var(--space-md); padding-top: var(--space-sm); border-top: 1px solid var(--ink); }
.panel h3 { font: 600 13px/1.4 var(--body); color: var(--ink); margin: var(--space-lg) 0 var(--space-xs); }
.lede { color: var(--ink-muted); max-width: 72ch; margin: var(--space-sm) 0; }
.ticker { font-size: 17px; color: var(--ink-dim); font-family: var(--mono); }
.ref { color: var(--ink-dim); font-size: 11px; font-family: var(--mono); }
.ref a { color: inherit; }
.unavailable { color: var(--down); }
.caveat { margin-top: var(--space-2xl); padding: var(--space-md) var(--space-lg); background: var(--surface-sunk); border: 1px solid var(--border); border-radius: 3px; color: var(--ink-muted); font-size: 12.5px; max-width: 90ch; }
code { font-family: var(--mono); font-size: 12px; background: var(--surface-sunk); padding: 1px 4px; border-radius: 2px; }

/* layer facts */
dl.facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 1px; margin: var(--space-lg) 0 0; background: var(--border); border: 1px solid var(--border); }
dl.facts div { background: var(--surface-elev); padding: var(--space-md) var(--space-lg); }
dl.facts dt { font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); margin-bottom: var(--space-xs); }
dl.facts dd { margin: 0; font-size: 13.5px; }

/* comps */
.table-scroll { overflow-x: auto; border: 1px solid var(--border-strong); background: var(--surface-elev); }
table.comps { width: 100%; border-collapse: collapse; font-size: 13px; }
table.comps th { text-align: left; font-weight: 600; font-size: 10.5px; letter-spacing: .07em; text-transform: uppercase; color: var(--ink-dim); padding: var(--space-sm) 8px; border-bottom: 1px solid var(--border-strong); background: var(--surface-sunk); white-space: nowrap; }
table.comps td { padding: 7px 8px; border-bottom: 1px solid var(--border); white-space: nowrap; }
table.comps tbody tr:hover td { background: var(--accent-wash); }
table.comps .num { text-align: right; }
table.comps td.tk a { color: var(--ink); text-decoration: none; font-weight: 500; }
table.comps td.co a { color: var(--ink); text-decoration: none; }
table.comps a.co-name { display: inline-block; max-width: 160px; overflow: hidden; text-overflow: ellipsis; vertical-align: bottom; }
table.comps td.co .badge { margin-left: var(--space-xs); }
table.comps td.co a:hover, table.comps td.tk a:hover { color: var(--accent); text-decoration: underline; }
table.comps td.na { color: var(--ink-dim); font-style: italic; }
table.comps tr.sub-head th { background: var(--surface-elev); color: var(--ink-muted); border-top: 1px solid var(--border-strong); padding-top: var(--space-md); }
table.comps tfoot td { font-size: 12px; color: var(--ink-muted); background: var(--surface-sunk); border-bottom: 0; border-top: 1px solid var(--border-strong); }
dl.roles { display: grid; grid-template-columns: 90px minmax(0, 1fr); gap: var(--space-sm) var(--space-lg); margin: 0; max-width: 100ch; }
dl.roles dt a { color: var(--ink); text-decoration: none; font-weight: 500; font-size: 12.5px; }
dl.roles dd { margin: 0; color: var(--ink-muted); font-size: 13.5px; padding-bottom: var(--space-sm); border-bottom: 1px solid var(--border); }

/* single stock */
.quote { display: grid; grid-template-columns: auto auto minmax(260px, 1fr); gap: var(--space-xl) var(--space-2xl); align-items: center; margin: var(--space-xl) 0 0; padding: var(--space-lg) var(--space-xl); background: var(--surface-elev); border: 1px solid var(--border-strong); }
.quote .last { display: flex; align-items: baseline; gap: var(--space-sm); }
.price { font-size: 30px; font-weight: 500; letter-spacing: -.01em; }
.quote .abs { color: var(--ink-muted); font-size: 14px; }
.quote .last .chg { font-size: 15px; }
dl.moves { display: flex; gap: var(--space-xl); margin: 0; }
dl.moves dt { font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); }
dl.moves dd { margin: 0; font-size: 14px; }
.range { display: grid; grid-template-columns: auto auto minmax(80px, 1fr) auto; gap: var(--space-sm); align-items: center; font-size: 12px; color: var(--ink-muted); }
.range-label { white-space: nowrap; font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); }
.range-track { position: relative; height: 4px; background: var(--border-strong); border-radius: 2px; }
.range-dot { position: absolute; top: 50%; width: 10px; height: 10px; margin: -5px 0 0 -5px; border-radius: 50%; background: var(--navy); border: 2px solid var(--surface-elev); }
.chart-head { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-md); margin: var(--space-2xl) 0 var(--space-md); padding-top: var(--space-sm); border-top: 1px solid var(--ink); }
.panel .chart-head h2 { margin: 0; padding: 0; border: 0; }
.chart-wrap { height: 260px; background: var(--surface-elev); border: 1px solid var(--border); padding: var(--space-md); }
.stat-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 1px; background: var(--border); border: 1px solid var(--border-strong); }
.stat { background: var(--surface-elev); padding: var(--space-md) var(--space-lg); display: flex; flex-direction: column; gap: 2px; }
.stat-label { color: var(--ink-dim); font-size: 10.5px; letter-spacing: .08em; text-transform: uppercase; }
.stat-value { font-size: 15px; }

/* lists, documents, tables */
.picks, .news, .feed { list-style: none; padding: 0; margin: 0; }
.picks li, .news li, .feed li { padding: var(--space-sm) 0; border-bottom: 1px solid var(--border); }
.doc { background: var(--surface-elev); border: 1px solid var(--border); border-radius: 3px; padding: var(--space-md) var(--space-lg); margin: var(--space-md) 0; }
.doc h2 { margin: 0 0 var(--space-xs); border-top: 0; padding-top: 0; }
.doc h3:first-child { margin-top: 0; }
.status-ok { color: var(--up); } .status-failed { color: var(--down); } .status-pending { color: var(--ink-muted); }
dl.kv { display: grid; grid-template-columns: minmax(120px, max-content) 1fr; gap: 6px 16px; margin: 10px 0 0; }
dl.kv dt { color: var(--ink-dim); font-size: 12.5px; }
dl.kv dd { margin: 0; }
dl.kv ul { margin: 0; padding-left: 18px; }
table.papers { width: 100%; border-collapse: collapse; font-size: 13.5px; background: var(--surface-elev); border: 1px solid var(--border-strong); }
table.papers th { text-align: left; font-weight: 600; color: var(--ink-dim); font-size: 10.5px; letter-spacing: .07em; text-transform: uppercase; padding: var(--space-sm) var(--space-md); border-bottom: 1px solid var(--border-strong); background: var(--surface-sunk); }
table.papers td { padding: var(--space-sm) var(--space-md); border-bottom: 1px solid var(--border); vertical-align: top; }
table.papers details { font-size: 12.5px; color: var(--ink-muted); margin-top: 4px; }
.status-indexed { color: var(--up); } .status-queued, .status-parsing { color: var(--ink-muted); }
.claims { margin: 0; padding-left: 18px; max-width: 100ch; } .claims li { margin: 6px 0; }
.chip { white-space: nowrap; text-decoration: none; font-size: 10.5px; line-height: 1.35; letter-spacing: -0.01em; opacity: .85; }
.chip:hover { opacity: 1; }
a.chip:hover { text-decoration: underline; }
.badge { font: 500 10.5px/1.5 var(--mono); padding: 1px 6px; border-radius: 2px; border: 1px solid var(--border-strong); color: var(--ink-muted); vertical-align: middle; text-transform: uppercase; letter-spacing: .03em; white-space: nowrap; }
.conf-high { color: var(--up); border-color: currentColor; }
.conf-low, .conf-insufficient-evidence { color: var(--down); border-color: currentColor; }
.verdict { font: 500 12px var(--mono); }
.verdict-supports { color: var(--up); } .verdict-contradicts { color: var(--down); } .verdict-unrelated { color: var(--ink-dim); }
.two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.disagreement { background: var(--surface-elev); border: 1px solid var(--border-strong); padding: var(--space-md) var(--space-lg); margin: var(--space-md) 0; }
.disagreement h3 { margin-top: 0; }
.assessment { color: var(--ink-muted); font-size: 13.5px; }
.warnings { margin-top: 24px; font-size: 12.5px; color: var(--ink-muted); }
.day-sub { font-size: 11.5px; color: var(--ink-dim); }
.subnav a.dim-day { color: var(--ink-dim); }
.subnav a.tk-sub { padding-left: 26px; font-size: 12.5px; position: relative; }
.subnav a.tk-sub::before { content: ""; position: absolute; left: 14px; top: 4px; bottom: 50%; width: 7px; border-left: 1px solid var(--border-strong, var(--border)); border-bottom: 1px solid var(--border-strong, var(--border)); }
.subnav a.active.tk-sub .day-sub { color: var(--on-navy); }
.chain-supply_chain { color: var(--accent); border-color: currentColor; background: var(--accent-wash); }
.chain-cooling { color: var(--teal); border-color: currentColor; background: var(--teal-wash); }
.prov-bank-published { color: var(--accent); border-color: currentColor; }
.prov-user-pdf { color: var(--ink); border-color: var(--ink-muted); }
.cov-substantive { color: var(--up); border-color: currentColor; } .cov-thin { color: var(--warn); border-color: currentColor; } .cov-none { color: var(--ink-dim); }
.stance-bullish { color: var(--up); border-color: currentColor; }
.stance-bearish { color: var(--down); border-color: currentColor; }
.stance-mixed { color: var(--warn); border-color: currentColor; }
.raw-tweets { margin: var(--space-sm) 0; border-bottom: 1px solid var(--border); padding-bottom: var(--space-sm); } .raw-tweets summary { cursor: pointer; color: var(--ink-muted); }
.tweet p { margin: 0 0 4px; white-space: pre-wrap; }
.badge.unverified { color: var(--warn); border-color: currentColor; }
.badge.confirmed { color: var(--up); border-color: currentColor; }
.badge.estimated { color: var(--warn); border-color: currentColor; }
/* fundamental analysis: six numbered pillars with hover definitions */
.fa-intro { margin-bottom: var(--space-lg); }
.fa-block { margin: var(--space-xl) 0 0; padding-top: var(--space-lg); border-top: 1px solid var(--border-strong); }
.fa-head { display: flex; align-items: baseline; gap: var(--space-md); }
.fa-head h3 { margin: 0; font: 500 17px/1.3 var(--display); }
/* outlook: layer hues (validated categorical slots 1-3, see .impeccable.md); forecast = muted navy */
:root { --l1: #257de0; --l2: #f47230; --l3: #00b894; --l4: #6a4ce2; --fc: oklch(72% 0.06 258); }
.ol-charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: var(--space-lg); margin: var(--space-md) 0; }
.ol-fig { margin: 0; }
.ol-fig figcaption { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-md); font-size: 13px; margin-bottom: var(--space-xs); }
.ol-fig figcaption strong { font-weight: 600; }
.ol-fig figcaption .dim { font-size: 11.5px; text-align: right; }
.ol-chart { height: 280px; }
.ol-legend { display: flex; flex-wrap: wrap; gap: var(--space-lg); margin: var(--space-sm) 0; font-size: 12.5px; color: var(--ink-muted); }
.ol-legend i { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; vertical-align: -1px; }
.ol-layer { margin: var(--space-lg) 0 0; padding: var(--space-md) var(--space-lg); background: var(--surface-elev); border: 1px solid var(--border); border-left: 3px solid var(--lc); }
.ol-layer header { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-md); }
.ol-layer h4 { margin: 0; font: 500 15.5px/1.3 var(--display); }
.ol-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 var(--space-xl); }
.ol-grid .claims { font-size: 13.5px; }
.ol-conf-guide { margin-top: var(--space-lg); }
.ol-conf-lede { margin: 0; font-size: 13px; max-width: 52ch; }
.ol-src-row { display: block; margin-top: 2px; }
.ol-conf-list li { display: grid; grid-template-columns: 190px 1fr; gap: var(--space-sm); align-items: baseline; }
.ol-conf-list .badge { justify-self: start; }
.ol-src { font-size: 10.5px; }
.ol-conf { display: flex; gap: var(--space-sm); align-items: baseline; }
.ol-names td.ol-view { min-width: 360px; font-size: 13px; white-space: normal; }
.ol-layer .chip, .ol-names .chip, .ol-fig + .chip { white-space: normal; overflow-wrap: anywhere; }
@media (max-width: 860px) { .ol-grid, .ol-charts { grid-template-columns: 1fr; } }
/* outlook: theme intro + heat-path map */
.tm { margin: var(--space-md) 0 var(--space-xl); }
.tm-intro { max-width: 80ch; font-size: 15px; margin: 0 0 var(--space-lg); }
.tm-flow { display: grid; grid-template-columns: minmax(0, 1fr) 28px minmax(0, 1fr) 28px minmax(0, 1fr); align-items: stretch; }
.tm-arrow { align-self: center; justify-self: center; font: 500 20px var(--mono); color: var(--ink-dim); }
.tm-card { background: var(--surface-elev); border: 1px solid var(--border); border-top: 3px solid var(--lc); padding: var(--space-md) var(--space-lg); display: flex; flex-direction: column; gap: var(--space-sm); }
.tm-card header { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-sm); }
.tm-where { font: 600 10.5px/1.3 var(--body); letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); }
.tm-card h4 { margin: 0; font: 500 16px/1.3 var(--display); }
.tm-card h4 a { color: var(--ink); text-decoration: none; }
.tm-card h4 a:hover { text-decoration: underline; }
.tm-what, .tm-dyn { margin: 0; font-size: 13px; }
.tm-dyn .fa-sub { display: block; margin: 0 0 2px; }
.tm-tks { display: flex; flex-wrap: wrap; gap: 4px; margin-top: auto; }
.tm-tk { font-size: 11.5px; padding: 1px 6px; border-radius: 3px; border: 1px solid var(--lc); color: var(--ink); text-decoration: none; background: var(--surface); }
.tm-tk:hover { background: var(--accent-wash); }
.tm-stats { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 2px; margin: 0; padding-top: var(--space-sm); border-top: 1px solid var(--border); }
.tm-stats dt { font-size: 9.5px; letter-spacing: .06em; text-transform: uppercase; color: var(--ink-dim); }
.tm-stats dd { margin: 0; font-size: 12.5px; }
.tm-alt-row { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: var(--space-md); align-items: center; margin-top: var(--space-md); }
.tm-alt-label { font: 500 12px var(--mono); color: var(--ink-dim); }
.tm-alt { border-top-style: dashed; flex-direction: row; flex-wrap: wrap; align-items: baseline; column-gap: var(--space-lg); }
.tm-alt header, .tm-alt h4 { flex: none; }
.tm-alt .tm-what, .tm-alt .tm-dyn { flex: 1 1 260px; }
.tm-alt .tm-dyn .fa-sub { display: inline; margin-right: 6px; }
.tm-band-h { margin-top: var(--space-xl); }
.tm-themes { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 1px; background: var(--border); border: 1px solid var(--border-strong); }
.tm-theme { background: var(--surface-elev); padding: var(--space-md) var(--space-lg); display: flex; flex-direction: column; gap: 4px; }
.tm-theme-t { margin: 0; font-weight: 600; font-size: 13px; }
.tm-theme-v { margin: 0; font-size: 18px; color: var(--navy); }
.tm-theme-x { margin: 0; font-size: 12.5px; color: var(--ink-muted); }
.tm-theme-src { margin: 0; font-size: 11px; color: var(--ink-dim); }
.tm .chip { white-space: normal; overflow-wrap: anywhere; }
.tm-dots { display: flex; gap: 4px; margin-top: auto; padding-top: var(--space-sm); }
.tm-dot { font: 500 10px var(--mono); padding: 1px 5px; border-radius: 3px; border: 1px dashed var(--border-strong); color: var(--ink-dim); }
.tm-dot.on { border: 1px solid var(--lc); background: var(--lc); color: #fff; }
@media (max-width: 1000px) { .tm-flow { grid-template-columns: 1fr; } .tm-arrow { transform: rotate(90deg); } .tm-themes { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.fa-n { display: inline-grid; place-items: center; width: 22px; height: 22px; border-radius: 3px; background: var(--navy); color: var(--on-navy); font-size: 12px; flex: none; }
.fa-table tr.grp th { text-align: left; font: 600 11px/1.4 var(--body); letter-spacing: .06em; text-transform: uppercase; color: var(--ink-muted); background: var(--surface-sunk); padding-top: var(--space-sm); }
.fa-read { margin: var(--space-sm) 0 var(--space-md); max-width: 78ch; color: var(--ink); }
.fa-stats { margin-bottom: var(--space-md); }
.fa-stats.fa-fit { grid-template-columns: repeat(var(--cols), minmax(0, 1fr)); }
.fa-sub { font: 600 10.5px/1.3 var(--body); letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); margin: var(--space-lg) 0 var(--space-sm); }
.fa-scroll { overflow-x: auto; }
table.fa-table { width: auto; min-width: 60%; }
table.fa-table th.num { text-align: right; }
.fa-rivals { margin: 0 0 var(--space-md); }
.fa-rivals summary { cursor: pointer; font: 600 10.5px/1.3 var(--body); letter-spacing: .08em; text-transform: uppercase; color: var(--ink-dim); }
.fa-rivals table.fa-table { font-size: 12.5px; }
.stat-bench { display: block; margin-top: 2px; font-size: 11.5px; color: var(--ink-dim); }
.stat-bench .mono { color: var(--ink-muted); }
table.lad-table td.lad-bar-cell { width: 220px; min-width: 120px; }
.lad-bar { display: block; height: 10px; background: var(--border-strong); border-radius: 1px; }
.lad-bar.wall { background: var(--navy); }
.fa-guide { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: var(--space-lg); margin-top: var(--space-md); padding: var(--space-md) var(--space-lg); background: var(--surface-sunk); border-left: 3px solid var(--navy); }
.fa-guide .fa-sub { margin-top: 0; }
.fa-guide-list { margin: 0; padding-left: 1.1em; font-size: 13px; display: grid; gap: 6px; max-width: 60ch; }
.fa-list { list-style: none; padding: 0; margin: 0; font-size: 13px; display: grid; gap: 4px; }
.badge.down { color: var(--down); }
.tip { cursor: help; text-decoration: underline dotted var(--ink-dim); text-underline-offset: 3px; }
/* One body-level box for every definition, placed by TIP_JS: a box anchored inside a term gets clipped by
   scrolling tables (.fa-scroll) and runs off the screen edge, so it lives outside them and is kept on screen. */
#tipbox { position: fixed; left: 0; top: 0; z-index: 1000; max-width: 320px;
  padding: 8px 10px; background: var(--navy); color: var(--on-navy); font: 400 12.5px/1.45 var(--body); letter-spacing: 0; text-transform: none;
  border-radius: 3px; box-shadow: 0 4px 14px oklch(20% 0.04 258 / 0.18); white-space: normal; text-align: left;
  opacity: 0; visibility: hidden; pointer-events: none; transition: opacity .12s ease-out; }
#tipbox.show { opacity: 1; visibility: visible; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
@media (prefers-reduced-motion: reduce) { #tipbox { transition: none; } }
.next-call { margin: var(--space-sm) 0 0; display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-xs) var(--space-sm); }
.next-call .when { font-size: 14px; color: var(--ink); }
.badge.review { color: var(--warn); border-color: currentColor; background: oklch(96% 0.03 75); text-transform: none; }
.badge.verdict-up { color: var(--up); border-color: currentColor; }
.badge.verdict-down { color: var(--down); border-color: currentColor; }
.badge.verdict-flat { color: var(--ink-muted); }
.badge.status-went-silent { color: var(--surface-elev); background: var(--down); border-color: var(--down); }
.badge.status-delayed { color: var(--warn); border-color: currentColor; }
.badge.status-delivered { color: var(--up); border-color: currentColor; }
.badge.status-reiterated { color: var(--accent); border-color: currentColor; }
table.promises td { font-size: 13.5px; }
table.comps td.src, table.comps td.src .chip { white-space: normal; min-width: 150px; font-size: 10.5px; }
table.promises tr.promise-went-silent td { background: oklch(97% 0.015 27); }
table.promises details { margin-top: 4px; }
.topic-matrix td.zero { color: var(--ink-dim); }
.topic-matrix { margin-top: var(--space-lg); }
.quoted { margin: 4px 0 6px; padding: 6px 10px; background: var(--surface-sunk); border: 1px solid var(--border); color: var(--ink-muted); font-size: 13.5px; white-space: pre-wrap; }

/* forms + buttons */
.paste-form { display: grid; gap: 12px; max-width: 680px; margin-top: 16px; }
.paste-form label { display: grid; gap: 4px; color: var(--ink-muted); font-size: 12.5px; }
.paste-form input, .paste-form select, .paste-form textarea { font: 14px/1.5 var(--body); color: var(--ink); background: var(--surface-elev); border: 1px solid var(--border-strong); border-radius: 3px; padding: 7px 10px; }
.paste-form textarea { resize: vertical; }
.paste-form button, .paste-status button, .rebuild button { justify-self: start; font: 600 13px var(--body); background: var(--navy); color: var(--on-navy); border: 0; border-radius: 3px; padding: 8px 16px; cursor: pointer; }
.paste-form button:hover, .rebuild button:hover { background: var(--navy-2); }
.paste-form button:disabled, .rebuild button:disabled { background: var(--border-strong); color: var(--ink-dim); cursor: not-allowed; }
.paste-status button { margin-left: 8px; padding: 4px 10px; }
.paste-result { margin-top: 18px; max-width: 680px; }
.rebuild { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin: 16px 0 4px; font-size: 13px; }
.upload-zone { display: grid; gap: 10px; max-width: 680px; padding: 22px; border: 1px dashed var(--border-strong); border-radius: 3px; background: var(--surface-elev); color: var(--ink-muted); }
.upload-zone.dragover { border-color: var(--accent); background: var(--accent-wash); }
.upload-zone .check { display: flex; gap: 8px; align-items: center; font-size: 13px; }
.upload-status { list-style: none; padding: 0; margin: 10px 0 0; max-width: 680px; }
.upload-status li { padding: 6px 0; border-bottom: 1px solid var(--border); font-size: 13.5px; }

@media (prefers-reduced-motion: no-preference) {
  .panel:not([hidden]) { animation: rise .28s cubic-bezier(.22, 1, .36, 1); }
  @keyframes rise { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; transform: none; } }
}
@media (max-width: 1100px) {
  .strip { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .strip-label { display: none; }
  .quote { grid-template-columns: 1fr; gap: var(--space-md); }
}
@media (max-width: 860px) {
  .layout { grid-template-columns: minmax(0, 1fr); }
  .asof { flex-wrap: wrap; }
  .panel h1 { font-size: 24px; }
  .strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .sidenav, .subnav-col { border-right: 0; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 4px; padding: 10px 16px; }
  .nav-group { width: 100%; margin: var(--space-sm) 0 0; }
  .subnav:not([hidden]) { display: flex; flex-wrap: wrap; gap: 4px; }
  .subnav a.tk-row { display: flex; }
  main { padding: 20px 16px; }
  .asof { gap: var(--space-lg); }
  .stat-grid, .fa-stats.fa-fit { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .two-col { grid-template-columns: 1fr; }
}
"""

TIP_JS = """
(function () {
  // Hover / keyboard-focus definitions for .tip terms, shown in #tipbox. Screen readers use the .sr-only copy.
  var box = document.getElementById('tipbox');
  if (!box) return;
  var current = null, M = 8;
  function placeTip(el) {
    box.textContent = el.getAttribute('data-tip');
    var vw = document.documentElement.clientWidth || window.innerWidth, vh = window.innerHeight;
    box.style.maxWidth = Math.min(320, vw - 2 * M) + 'px';
    box.classList.add('show');
    var r = el.getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight;
    // Right-aligned number columns line the box up with the term's right edge; then keep it on screen.
    var left = el.closest('th.num') ? r.right - w : r.left;
    left = Math.max(M, Math.min(left, vw - w - M));
    var top = r.bottom + 6;
    if (top + h > vh - M && r.top - 6 - h >= M) top = r.top - 6 - h;  // no room below: show above
    box.style.left = left + 'px';
    box.style.top = top + 'px';
    current = el;
  }
  function hide() { box.classList.remove('show'); current = null; }
  function tipOf(e) { return e.target && e.target.closest ? e.target.closest('.tip') : null; }
  document.addEventListener('mouseover', function (e) { var t = tipOf(e); if (t) { if (t !== current) placeTip(t); } else if (current) hide(); });
  document.addEventListener('focusin', function (e) { var t = tipOf(e); if (t) placeTip(t); });
  document.addEventListener('focusout', hide);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hide(); });
  window.addEventListener('scroll', hide, true);
  window.addEventListener('resize', hide);
})();
"""

NAV_JS = """
(function () {
  var panels = document.querySelectorAll('.panel');
  function drawChart(canvas) {
    canvas.dataset.drawn = '1';
    if (typeof Chart === 'undefined') {
      canvas.parentNode.textContent = 'Chart unavailable (Chart.js did not load).';
      return;
    }
    var css = getComputedStyle(document.documentElement);
    function v(name) { return css.getPropertyValue(name).trim(); }
    var mono = "'JetBrains Mono', ui-monospace, Menlo, monospace";
    var tick = { color: v('--ink-dim'), font: { family: mono, size: 11 } };
    new Chart(canvas, {
      type: 'line',
      data: { labels: JSON.parse(canvas.dataset.dates),
              datasets: [{ label: 'Close', data: JSON.parse(canvas.dataset.close), borderColor: v('--chart'), borderWidth: 1.5,
                           backgroundColor: v('--chart-fill'), pointRadius: 0, tension: 0, fill: 'start',
                           spanGaps: true }].concat(canvas.dataset.sma ? [{ label: '200D SMA',
                           data: JSON.parse(canvas.dataset.sma), borderColor: v('--ink-muted'), borderWidth: 1.25,
                           borderDash: [5, 4], pointRadius: 0, tension: 0, fill: false, spanGaps: false }] : []) },
      options: { animation: false, maintainAspectRatio: false,
                 interaction: { mode: 'index', intersect: false },
                 plugins: { legend: { display: false },
                            tooltip: { displayColors: false, bodyFont: { family: mono }, titleFont: { family: mono } } },
                 scales: { x: { ticks: Object.assign({ maxTicksLimit: 7 }, tick), grid: { display: false } },
                           y: { position: 'right', ticks: tick, grid: { color: v('--border') } } } }
    });
  }
  function drawTone(canvas) {
    canvas.dataset.drawn = '1';
    if (typeof Chart === 'undefined') {
      canvas.parentNode.textContent = 'Chart unavailable (Chart.js did not load).';
      return;
    }
    var css = getComputedStyle(document.documentElement);
    function v(name) { return css.getPropertyValue(name).trim(); }
    var mono = "'JetBrains Mono', ui-monospace, Menlo, monospace";
    var tick = { color: v('--ink-dim'), font: { family: mono, size: 11 } };
    var d = JSON.parse(canvas.dataset.tone);
    function line(label, data, color, dash) {
      return { type: 'line', label: label, data: data, borderColor: color, backgroundColor: color, borderWidth: 1.5,
               borderDash: dash || [], pointRadius: 3, tension: 0, yAxisID: 'y', spanGaps: true };
    }
    new Chart(canvas, {
      data: { labels: d.quarters, datasets: [
        line('Hedges / 1k words — prepared', d.hedge_prepared, v('--chart')),
        line('Hedges / 1k words — Q&A', d.hedge_qa, v('--teal'), [5, 3]),
        line('Caution words / 1k — prepared', d.caution, v('--warn'), [2, 3]),
        { type: 'bar', label: 'Evasive answers (count)', data: d.evasive, backgroundColor: v('--down-wash'),
          borderColor: v('--down'), borderWidth: 1, yAxisID: 'y2', barPercentage: 0.25, order: 10 } ] },
      options: { animation: false, maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
                 plugins: { legend: { position: 'bottom', labels: { boxWidth: 12, color: v('--ink-muted'),
                                                                    font: { size: 11 } } } },
                 scales: { x: { ticks: tick, grid: { display: false } },
                           y: { position: 'left', beginAtZero: true, ticks: tick, grid: { color: v('--border') },
                                title: { display: true, text: 'per 1,000 words', color: v('--ink-dim') } },
                           y2: { position: 'right', beginAtZero: true, ticks: Object.assign({ precision: 0 }, tick),
                                 grid: { display: false },
                                 title: { display: true, text: 'questions', color: v('--ink-dim') } } } }
    });
  }
  function drawOl(canvas) {
    canvas.dataset.drawn = '1';
    if (typeof Chart === 'undefined') {
      canvas.parentNode.textContent = 'Chart unavailable (Chart.js did not load).';
      return;
    }
    var css = getComputedStyle(document.documentElement);
    function v(name) { return css.getPropertyValue(name).trim(); }
    var mono = "'JetBrains Mono', ui-monospace, Menlo, monospace";
    var tick = { color: v('--ink-dim'), font: { family: mono, size: 11 } };
    var grid = { color: v('--border') };
    var d = JSON.parse(canvas.dataset.ol);
    function fmt(x) {
      if (x === null || x === undefined) return '—';
      return d.unit === '$B' ? '$' + x + 'B' : (d.unit === '%' ? x + '%' : String(x));
    }
    var tooltip = { displayColors: false, bodyFont: { family: mono }, titleFont: { family: mono } };
    var refLine = { id: 'olRef', afterDatasetsDraw: function (c) {
      if (d.ref === undefined) return;
      var x = c.scales.x.getPixelForValue(d.ref), a = c.chartArea, ctx = c.ctx;
      ctx.save(); ctx.strokeStyle = v('--ink-muted'); ctx.setLineDash([4, 4]); ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, a.top); ctx.lineTo(x, a.bottom); ctx.stroke(); ctx.restore();
    } };
    var pointLabels = { id: 'olLabels', afterDatasetsDraw: function (c) {
      var ctx = c.ctx; ctx.save(); ctx.font = '10.5px ' + mono; ctx.fillStyle = v('--ink-muted');
      c.data.datasets.forEach(function (ds, i) {
        if (!c.isDatasetVisible(i)) return;
        c.getDatasetMeta(i).data.forEach(function (pt, j) { ctx.fillText(ds.data[j].t, pt.x + 7, pt.y + 3.5); });
      });
      ctx.restore();
    } };
    var bar = { borderRadius: 4, borderSkipped: 'start', maxBarThickness: 16, borderWidth: 0 };
    var cfg;
    if (d.kind === 'scatter') {
      cfg = { type: 'scatter',
        data: { datasets: d.series.map(function (s) {
          return { label: s.label, data: s.points, backgroundColor: v(s.color), borderColor: v('--surface-elev'),
                   borderWidth: 2, pointRadius: 5.5, pointHoverRadius: 7 }; }) },
        options: { animation: false, maintainAspectRatio: false, layout: { padding: { right: 36 } },
          plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, color: v('--ink-muted'), font: { size: 11 } } },
                     tooltip: Object.assign({ callbacks: { label: function (c) {
                       return c.raw.t + ': growth ' + c.raw.x + '%, margin ' + c.raw.y + '%'; } } }, tooltip) },
          scales: { x: { ticks: tick, grid: grid, title: { display: true, text: d.x, color: v('--ink-dim') } },
                    y: { ticks: tick, grid: grid, title: { display: true, text: d.y, color: v('--ink-dim') } } } },
        plugins: [pointLabels] };
    } else if (d.kind === 'pair') {
      cfg = { type: 'bar',
        data: { labels: d.labels, datasets: [d.a, d.b].map(function (s) {
          return Object.assign({ label: s.label, data: s.values, backgroundColor: v(s.color) }, bar); }) },
        options: { indexAxis: 'y', animation: false, maintainAspectRatio: false,
          plugins: { legend: { position: 'bottom', labels: { boxWidth: 10, color: v('--ink-muted'), font: { size: 11 } } },
                     tooltip: Object.assign({ callbacks: { label: function (c) { return c.dataset.label + ': ' + fmt(c.raw); } } }, tooltip) },
          scales: { x: { ticks: tick, grid: grid }, y: { ticks: Object.assign({ autoSkip: false }, tick), grid: { display: false } } } } };
    } else {
      cfg = { type: 'bar',
        data: { labels: d.labels, datasets: [Object.assign({ data: d.values,
          backgroundColor: d.colors.map(function (c) { return v(c); }) }, bar)] },
        options: { indexAxis: 'y', animation: false, maintainAspectRatio: false,
          plugins: { legend: d.legend ? { display: true, position: 'bottom', labels: { boxWidth: 10,
                       color: v('--ink-muted'), font: { size: 11 }, generateLabels: function () {
                         return d.legend.map(function (l) { return { text: l[0], fillStyle: v(l[1]), strokeStyle: v(l[1]),
                                                                       fontColor: v('--ink-muted'), lineWidth: 0 }; }); } } }
                           : { display: false },
                     tooltip: Object.assign({ callbacks: { label: function (c) { return fmt(c.raw); },
                       title: function (items) { return d.full ? d.full[items[0].dataIndex] : items[0].label; } } }, tooltip) },
          scales: { x: { ticks: tick, grid: grid }, y: { ticks: Object.assign({ autoSkip: false }, tick), grid: { display: false } } } },
        plugins: [refLine] };
    }
    new Chart(canvas, cfg);
  }
  window.aicDrawOutlook = function (root) {
    (root || document).querySelectorAll('canvas[data-ol]').forEach(function (c) { if (!c.dataset.drawn) drawOl(c); });
  };
  function showPanel(id) {
    panels.forEach(function (p) { p.hidden = p.id !== id; });
    document.querySelectorAll('.subnav a[data-panel]').forEach(function (a) {
      a.classList.toggle('active', a.dataset.panel === id);
    });
    // getElementById, not '#' + id: ids like panel-stock-4063.T contain a dot (a CSS class selector).
    var panel = document.getElementById(id);
    var canvas = panel && panel.querySelector('canvas[data-close]');
    if (canvas && !canvas.dataset.drawn) drawChart(canvas);
    var tone = panel && panel.querySelector('canvas[data-tone]');
    if (tone && !tone.dataset.drawn) drawTone(tone);
    if (panel && panel.id === 'panel-outlook') window.aicDrawOutlook(panel);
  }
  function sectionOfPanel(id) {
    var link = document.querySelector('.subnav a[data-panel="' + id + '"]');
    return link ? link.closest('.subnav').dataset.section : null;
  }
  function showSection(id, panelId) {
    document.querySelectorAll('.sidenav a[data-section]').forEach(function (a) {
      a.classList.toggle('active', a.dataset.section === id);
    });
    document.querySelectorAll('.subnav').forEach(function (s) { s.hidden = s.dataset.section !== id; });
    var link = document.querySelector('.sidenav a[data-section="' + id + '"]');
    showPanel(panelId || link.dataset.defaultPanel);
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest('a[data-section], a[data-panel]');
    if (!a) return;
    e.preventDefault();
    if (a.dataset.section) { showSection(a.dataset.section); return; }
    var section = sectionOfPanel(a.dataset.panel);
    if (section) showSection(section, a.dataset.panel); else showPanel(a.dataset.panel);
  });
  showSection(document.querySelector('.sidenav a[data-section]').dataset.section);
})();
"""


PASTE_JS = """
(function () {
  var SERVER = 'http://127.0.0.1:5051';
  var TOKEN = __TOKEN__;
  var form = document.getElementById('paste-form');
  var banner = document.getElementById('server-banner');
  var button = document.getElementById('paste-submit');
  var result = document.getElementById('paste-result');
  var online = false;

  function setOnline(on) { online = on; banner.hidden = on; button.disabled = !on; }

  function humanise(k) { var s = String(k).replace(/_/g, ' '); return s.charAt(0).toUpperCase() + s.slice(1); }

  function renderValue(v) {
    if (v === null || v === undefined || (Array.isArray(v) && v.length === 0)) {
      var dash = document.createElement('span'); dash.className = 'dim'; dash.textContent = '—'; return dash;
    }
    if (Array.isArray(v)) {
      var ul = document.createElement('ul');
      v.forEach(function (item) { var li = document.createElement('li'); li.append(renderValue(item)); ul.append(li); });
      return ul;
    }
    if (typeof v === 'object') {
      var dl = document.createElement('dl'); dl.className = 'kv';
      Object.keys(v).forEach(function (k) {
        var dt = document.createElement('dt'); dt.textContent = humanise(k);
        var dd = document.createElement('dd'); dd.append(renderValue(v[k]));
        dl.append(dt, dd);
      });
      return dl;
    }
    return document.createTextNode(String(v));
  }

  function showEnvelope(env) {
    result.replaceChildren();
    var status = document.createElement('p'); status.className = 'paste-status';
    if (env.status === 'ok') {
      status.textContent = 'Stored ✓';
      result.append(status, renderValue(env.synthesis));
      return;
    }
    status.textContent = 'Stored ✓ — synthesis failed: ' + (env.error || env.status) + ' ';
    var retry = document.createElement('button');
    retry.type = 'button'; retry.textContent = 'Retry';
    retry.addEventListener('click', function () {
      retry.disabled = true;
      post('/resynthesise/' + encodeURIComponent(env.doc_id), {});
    });
    status.append(retry);
    result.append(status);
  }

  function post(path, body) {
    button.disabled = true;
    result.textContent = 'Synthesising…';
    return fetch(SERVER + path, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-AI-Capital-Token': TOKEN },
                                  body: JSON.stringify(body) })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok) { result.textContent = res.body.error || 'Request failed.'; return; }
        showEnvelope(res.body);
      })
      .catch(function () { setOnline(false); result.textContent = ''; })
      .finally(function () { button.disabled = !online; });
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var f = form.elements;
    post('/synthesise', {
      text: f.namedItem('text').value,
      title: f.namedItem('title').value,
      source_type: f.namedItem('source_type').value,
      source_url: f.namedItem('source_url').value
    });
  });

  fetch(SERVER + '/health').then(function (r) { setOnline(r.ok); }).catch(function () { setOnline(false); });
})();
"""


RESEARCH_JS = """
(function () {
  var SERVER = 'http://127.0.0.1:5051';
  var TOKEN = __TOKEN__;
  var HEADERS = { 'X-AI-Capital-Token': TOKEN };
  var zone = document.getElementById('upload-form');
  var input = document.getElementById('upload-input');
  var ocr = document.getElementById('upload-ocr');
  var bank = document.getElementById('upload-bank');
  var list = document.getElementById('upload-status');
  var rebuild = document.getElementById('outlook-rebuild');
  var ostatus = document.getElementById('outlook-status');
  var obody = document.getElementById('outlook-body');
  var online = false, building = false;

  function setOnline(on) { online = on; input.disabled = !on; rebuild.disabled = !on || building; }

  function describe(meta) {
    if (meta.status === 'indexed') return 'indexed — ' + meta.pages + ' pages, ' + meta.tables + ' tables, ' + meta.chunks + ' chunks';
    if (meta.status === 'failed') return 'failed — ' + (meta.error || 'unknown error');
    return meta.status + '…';
  }

  function poll(id, li, title) {
    fetch(SERVER + '/papers/' + encodeURIComponent(id), { headers: HEADERS })
      .then(function (r) { return r.json(); })
      .then(function (meta) {
        li.textContent = (meta.title || title) + ' — ' + describe(meta);
        if (meta.status === 'queued' || meta.status === 'parsing') setTimeout(function () { poll(id, li, title); }, 3000);
        else if (meta.status === 'indexed') li.textContent += ' (regenerate the dashboard to update the table)';
      })
      .catch(function () { li.textContent = title + ' — lost contact with the server.'; });
  }

  function upload(file) {
    var li = document.createElement('li');
    li.textContent = file.name + ' — uploading…';
    list.append(li);
    var fd = new FormData();
    fd.append('file', file);
    if (ocr.checked) fd.append('ocr', '1');
    if (bank.value) fd.append('bank', bank.value);
    fetch(SERVER + '/papers', { method: 'POST', headers: HEADERS, body: fd })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok) { li.textContent = file.name + ' — ' + (res.body.error || 'upload failed'); return; }
        if (res.body.duplicate && res.body.status === 'indexed') { li.textContent = file.name + ' — already indexed.'; return; }
        poll(res.body.paper_id, li, file.name);
      })
      .catch(function () { setOnline(false); li.textContent = file.name + ' — server offline.'; });
  }

  input.addEventListener('change', function () {
    Array.prototype.forEach.call(input.files, upload);
    input.value = '';
  });
  ['dragenter', 'dragover'].forEach(function (t) {
    zone.addEventListener(t, function (e) { e.preventDefault(); if (online) zone.classList.add('dragover'); });
  });
  ['dragleave', 'drop'].forEach(function (t) {
    zone.addEventListener(t, function (e) { e.preventDefault(); zone.classList.remove('dragover'); });
  });
  zone.addEventListener('drop', function (e) {
    if (!online) return;
    Array.prototype.forEach.call(e.dataTransfer.files, upload);
  });

  rebuild.addEventListener('click', function () {
    if (building) return;
    if (!window.confirm('Rebuilding the outlook makes one paid Claude call. Continue?')) return;
    building = true; rebuild.disabled = true;
    ostatus.textContent = 'Retrieving evidence and writing the outlook — this can take a couple of minutes…';
    fetch(SERVER + '/outlook/rebuild', { method: 'POST', headers: HEADERS })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok) { ostatus.textContent = res.body.error || 'Rebuild failed.'; return; }
        ostatus.textContent = res.body.status === 'ok'
          ? 'Rebuilt ✓ (' + res.body.evidence_count + ' excerpts' + (res.body.warnings.length ? ', ' + res.body.warnings.length + ' citation warnings' : '') + ')'
          : 'Rebuild ' + res.body.status + ': ' + (res.body.error || '');
        if (res.body.status === 'ok' && res.body.html) {
          // Server-rendered by the same Python renderer (all values escaped); parsed, never assigned as markup.
          var doc = new DOMParser().parseFromString('<div>' + res.body.html + '</div>', 'text/html');
          obody.replaceChildren.apply(obody, Array.prototype.slice.call(doc.body.firstChild.childNodes)); if (window.aicDrawOutlook) window.aicDrawOutlook(obody);
        }
      })
      .catch(function () { setOnline(false); ostatus.textContent = 'Server offline.'; })
      .finally(function () { building = false; rebuild.disabled = !online; });
  });

  fetch(SERVER + '/health').then(function (r) { setOnline(r.ok); }).catch(function () { setOnline(false); });
})();
"""


INST_JS = """
(function () {
  var SERVER = 'http://127.0.0.1:5051';
  var HEADERS = { 'X-AI-Capital-Token': __TOKEN__ };
  var button = document.getElementById('inst-rebuild');
  var status = document.getElementById('inst-status');
  var body = document.getElementById('inst-body');
  var online = false, building = false;
  function setOnline(on) { online = on; button.disabled = !on || building; }
  button.addEventListener('click', function () {
    if (building) return;
    if (!window.confirm('Rebuilding the institutional view makes one paid Claude call. Continue?')) return;
    building = true; button.disabled = true;
    status.textContent = 'Reading the bank research and writing the view — this can take a couple of minutes…';
    fetch(SERVER + '/institutional/rebuild', { method: 'POST', headers: HEADERS })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok) { status.textContent = res.body.error || 'Rebuild failed.'; return; }
        status.textContent = res.body.status === 'ok'
          ? 'Rebuilt ✓ (' + res.body.evidence_count + ' excerpts) — regenerate the dashboard to refresh the per-bank pages.'
          : 'Rebuild ' + res.body.status + ': ' + (res.body.error || '');
        if (res.body.status === 'ok' && res.body.html) {
          // Server-rendered by the same Python renderer (all values escaped); parsed, never assigned as markup.
          var doc = new DOMParser().parseFromString('<div>' + res.body.html + '</div>', 'text/html');
          body.replaceChildren.apply(body, Array.prototype.slice.call(doc.body.firstChild.childNodes));
        }
      })
      .catch(function () { setOnline(false); status.textContent = 'Server offline.'; })
      .finally(function () { building = false; button.disabled = !online; });
  });
  fetch(SERVER + '/health').then(function (r) { setOnline(r.ok); }).catch(function () { setOnline(false); });
})();
"""


def generate_html(universe, stocks, feed, library, run_date, token="", papers=(), outlook_env=None, x_days=(),
                  inst_env=None, inst_rows=(), inst_last_run=None, earnings=None, rivals=None,
                  public=False, byline=None, history=None):
    stocks = stocks or {}
    earnings = earnings if earnings is not None else {t: None for t in er.tickers()}
    if public:
        # Portfolio page: cooling chain only. Nothing that talks to the local server (it would carry the token)
        # and no third-party text (X posts, bank notes, paper library).
        has_outlook = (outlook_env or {}).get("status") == "ok"
        outlook_env = outlook_env if has_outlook else None
        universe = public_universe(universe, has_outlook)
        cooling = {t["ticker"] for t in universe["tickers"]}
        earnings = {t: rep for t, rep in earnings.items() if t in cooling}
        x_days, inst_rows = (), ()
        panels = [build_about_panel(universe, run_date, byline)]
    else:
        panels = [build_feed_panel(feed), build_research_panel(papers), build_library_panel(library)]
    for layer in universe["layers"]:
        panels.append(build_layer_panel(universe, layer, outlook_env, stocks))
    for layer in _sc(universe)["layers"]:
        panels.append(build_sc_layer_panel(universe, layer, stocks))
    for chain, t in all_tickers(universe):
        panels.append(build_stock_panel(universe, t, stocks.get(t["ticker"]), chain,
                                        has_earnings=t["ticker"] in earnings, rivals=rivals))
    if not public or outlook_env:
        panels.append(build_outlook_panel(outlook_env, universe, public, stocks, history, run_date))
    if not public:
        panels.extend(build_x_day_panel(env, day, universe) for env, day in x_days)
        if not x_days:
            panels.append(build_x_empty_panel(universe))
        inst_sources = _inst_sources(inst_rows, papers)
        panels.append(build_inst_consensus_panel(inst_env))
        panels.extend(build_inst_bank_panel(bid, name, inst_env, inst_sources)
                      for bid, name in inst.bank_names().items())
        panels.append(build_inst_sources_panel(inst_sources, inst_last_run))
    names = {t["ticker"]: t["name"] for t in universe["tickers"] + _sc(universe).get("tickers", [])}
    panels.extend(build_earnings_panel(t, rep, stocks.get(t), names.get(t),
                                       method_url=TRACKER_METHOD_URL if public else None)
                  for t, rep in earnings.items())
    if not public:
        panels.append(build_investment_panel())
    server_js = "" if public else (
        f'<script>{PASTE_JS.replace("__TOKEN__", json.dumps(token))}</script>\n'
        f'<script>{RESEARCH_JS.replace("__TOKEN__", json.dumps(token))}</script>\n'
        f'<script>{INST_JS.replace("__TOKEN__", json.dumps(token))}</script>')
    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(universe["title"])}</title>
<link rel="stylesheet" href="https://api.fontshare.com/v2/css?f[]=sentient@400,500&f[]=switzer@400,500,600&f[]=jetbrains-mono@400,500&display=swap">
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.js"></script>
<style>{CSS}</style>
</head>
<body>
<header class="topbar">
  <div class="brand"><h1>{esc(universe["title"])}</h1><span class="theme">{esc(universe["theme"])}</span></div>
  <dl class="asof">
    <div><dt>As of</dt><dd class="mono">{run_date.strftime("%a %d %b %Y")}</dd></div>
    <div><dt>Coverage</dt><dd class="mono">{len(all_tickers(universe))} names · {len(universe["layers"]) + len(_sc(universe)["layers"])} layers</dd></div>
    <div><dt>Prices</dt><dd class="mono">{"Last close · Yahoo" if stocks else "No price file"}</dd></div>
  </dl>
</header>
{build_market_strip(universe, stocks)}
<div class="layout">
{build_sidenav(universe, x_days)}
{build_subnavs(universe, x_days, None if public else _inst_counts(inst_rows, papers), stocks, earnings)}
<main>{"".join(panels)}</main>
</div>
<div id="tipbox" role="tooltip" aria-hidden="true"></div>
<script>{TIP_JS}</script>
<script>{NAV_JS}</script>
{server_js}
</body>
</html>
"""
    if public:
        for old, new in PUBLIC_EMPTY_LAYER.items():
            page = page.replace(old, new)
        page = re.sub(r'<p class="unavailable review-note">.*?</p>', "", page)  # an operator to-do, not research
    return page


def _load_json(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(run_date=None, tmp_dir=TMP_DIR, data_root=DATA_ROOT, universe_path=UNIVERSE_PATH, public=False, byline=None):
    run_date = run_date or date.today()
    universe = load_universe(universe_path)
    stock_file = _load_json(os.path.join(tmp_dir, f"ai_capital_stock_data_{run_date.isoformat()}.json"))
    feed = _load_json(os.path.join(tmp_dir, f"ai_capital_feed_{run_date.isoformat()}.json"))
    library = store.list_library(data_root)
    inst_index = inst.load_index(data_root)
    page = generate_html(universe, (stock_file or {}).get("stocks"), feed, library, run_date,
                         token=store.get_or_create_token(data_root),
                         papers=ingest.list_papers(data_root), outlook_env=outlook.load_latest(data_root),
                         x_days=xdigest.list_digests(data_root), inst_env=inst_view.load_latest(data_root),
                         inst_rows=inst_index["items"], inst_last_run=inst_index.get("last_run"),
                         earnings=load_earnings(data_root), rivals=(stock_file or {}).get("rivals"),
                         public=public, byline=byline, history=snap.load_snapshots(data_root))
    os.makedirs(tmp_dir, exist_ok=True)
    prefix = "cooling_portfolio" if public else "ai_capital_dashboard"
    out = os.path.join(tmp_dir, f"{prefix}_{run_date.isoformat()}.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"Saved to {out}")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Render the AI Physical Capital dashboard.")
    parser.add_argument("--date", help="Date YYYY-MM-DD of the .tmp inputs (default: today)")
    parser.add_argument("--public", action="store_true",
                        help="Render the public cooling-chain portfolio page (.tmp/cooling_portfolio_<DATE>.html)")
    parser.add_argument("--byline", help="Author line for the public page's About panel")
    args = parser.parse_args()
    main(datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else None, public=args.public, byline=args.byline)
