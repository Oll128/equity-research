"""
Weekly snapshots of the cooling dashboard, and the comparisons the Cooling Outlook prints.

Two comparisons (user's choice, 2026-12-09):
1. Reported quarter vs the one before: each company's latest quarter against its previous quarter
   (from the stock data's quarterly series), and industry figures that the research states for two
   consecutive quarters (e.g. Dell'Oro thermal growth 2Q 2026 vs 1Q 2026). Works from day one.
2. Rolling quarter: this week's dashboard against the snapshot taken ~13 weeks earlier. Until 13 weeks of
   snapshots exist it compares against the oldest one and says so.

A snapshot is a small JSON file, data/ai_capital/snapshots/cooling_<DATE>.json (gitignored, like the rest of
data/ai_capital). tools/run_cooling_weekly.py writes one every Monday. Pure functions apart from save/load.
"""

import json
import re
from datetime import date, timedelta
from pathlib import Path

import _stock_analysis as sa

QUARTER_DAYS = 91
KEEP_METRICS = ("roic", "operating_margin", "gross_margin", "revenue_cagr", "forward_pe", "ev_ebit", "fcf_yield",
                "implied_growth")
_QTR = re.compile(r"\b([1-4])Q\s*(\d{4})\b|\bQ([1-4])\s*(\d{4})\b")


def snapshot_dir(root):
    return Path(root) / "snapshots"


def _ok(stock):
    return bool(stock) and stock.get("fetch_success")


def layer_sources(entry):
    """(research sources, headlines, citations) cited anywhere in one outlook layer's claims."""
    refs = {r for key in ("current_state", "outlook_12_36m", "drivers", "risks")
            for c in entry.get(key) or [] for r in c.get("refs") or []}
    prefixes = {r.split(":")[0] for r in refs}
    return (len({p for p in prefixes if not p.startswith("N")}), len({p for p in prefixes if p.startswith("N")}),
            len(refs))


def quarters(stock):
    """The stock's last five reported quarters [{date, revenue, gross_margin, operating_margin}], oldest first."""
    f = (stock or {}).get("fundamentals")
    if not _ok(stock) or not sa.available(f):
        return []
    return (sa.analyse_margins(f) or {}).get("quarters") or []


def _chg(new, old):
    return None if new is None or old in (None, 0) else new / old - 1


def _diff(new, old):
    return None if new is None or old is None else new - old


def quarter_compare(stock):
    """Latest reported quarter vs the previous one (and vs a year earlier when five quarters exist)."""
    qs = [q for q in quarters(stock) if q.get("revenue")]
    if len(qs) < 2:
        return None
    cur, prev = qs[-1], qs[-2]
    year_ago = qs[-5] if len(qs) >= 5 else None
    return {"latest": cur["date"], "prior": prev["date"],
            "revenue_qoq": _chg(cur["revenue"], prev["revenue"]),
            "revenue_yoy": _chg(cur["revenue"], year_ago["revenue"]) if year_ago else None,
            "operating_margin": cur.get("operating_margin"), "prior_operating_margin": prev.get("operating_margin"),
            "operating_margin_change": _diff(cur.get("operating_margin"), prev.get("operating_margin")),
            "gross_margin_change": _diff(cur.get("gross_margin"), prev.get("gross_margin"))}


def quarter_label(iso):
    """'2026-09-30' → 'Sep 2026 qtr' (period-end month; fiscal quarters differ by company)."""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)
    return d.strftime("%b %Y") + " qtr"


def _period_key(period):
    m = _QTR.search(str(period or ""))
    if not m:
        return None
    q, y = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return int(y) * 4 + int(q) - 1


def figure_quarter_pairs(figures):
    """Industry figures stated for two consecutive quarters: [{"latest": fig, "prior": fig, "change": x}]."""
    groups = {}
    for f in figures or []:
        k = _period_key(f.get("period"))
        if k is None or f.get("is_forecast") or not isinstance(f.get("value"), (int, float)):
            continue
        groups.setdefault((f.get("segment"), f.get("measure"), f.get("unit")), {})[k] = f
    pairs = []
    for by_q in groups.values():
        ks = sorted(by_q)
        if len(ks) >= 2 and ks[-1] - ks[-2] == 1:
            cur, prev = by_q[ks[-1]], by_q[ks[-2]]
            pairs.append({"latest": cur, "prior": prev, "change": cur["value"] - prev["value"]})
    return pairs


def build_snapshot(universe, stocks, outlook_env, run_date):
    stocks = stocks or {}
    tickers = {}
    for layer in universe["layers"]:
        for t in (x for x in universe["tickers"] if x.get("layer") == layer["number"]):
            s = stocks.get(t["ticker"])
            if not _ok(s):
                continue
            met = sa.stock_metrics(s) or {}
            fin = s.get("financials") or {}
            tickers[t["ticker"]] = {"layer": layer["number"], "price": fin.get("current_price"),
                                    "currency": fin.get("currency"),
                                    "metrics": {k: met.get(k) for k in KEEP_METRICS},
                                    "quarters": quarters(s)}
    env = outlook_env if (outlook_env or {}).get("status") == "ok" else {}
    out = env.get("outlook") or {}
    layers = {}
    for l in out.get("layers") or []:
        research, news, cites = layer_sources(l)
        layers[str(l.get("layer"))] = {"confidence": l.get("confidence"), "research_sources": research,
                                       "headlines": news, "citations": cites}
    return {"date": run_date.isoformat(), "outlook_built_at": env.get("built_at"), "outlook_as_of": env.get("as_of"),
            "tickers": tickers, "layers": layers, "market_figures": out.get("market_figures") or []}


def save_snapshot(snap, root):
    d = snapshot_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"cooling_{snap['date']}.json"
    path.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_snapshots(root):
    d = snapshot_dir(root)
    out = []
    for p in sorted(d.glob("cooling_*.json")) if d.exists() else []:
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue  # a corrupt snapshot is skipped, not fatal
    return sorted(out, key=lambda s: s.get("date", ""))


def baseline(snapshots, run_date, days=QUARTER_DAYS, tickers=None, min_cover=0.5):
    """The snapshot to compare against: the newest one at least `days` old, else the oldest one before run_date.
    With `tickers`, only snapshots covering at least `min_cover` of them count (early snapshots predate most of
    the cooling names). Returns (snapshot, full_quarter) or (None, False)."""
    earlier = [s for s in snapshots if s.get("date", "") < run_date.isoformat()]
    if tickers:
        need = min_cover * len(tickers)
        earlier = [s for s in earlier if len(set(s.get("tickers") or {}) & set(tickers)) >= need]
    if not earlier:
        return None, False
    cutoff = (run_date - timedelta(days=days)).isoformat()
    full = [s for s in earlier if s["date"] <= cutoff]
    return (full[-1], True) if full else (earlier[0], False)


def _fig_key(f):
    return (f.get("segment"), f.get("measure"), f.get("unit"), bool(f.get("is_forecast")))


def diff_snapshots(cur, base):
    """What moved between two snapshots: figures, layer confidence, and per-company price and metrics."""
    def latest_by_key(figs):
        out = {}
        for f in figs or []:
            k = _fig_key(f)
            if k not in out or (_period_key(f.get("period")) or -1) > (_period_key(out[k].get("period")) or -1):
                out[k] = f
        return out
    now, then = latest_by_key(cur.get("market_figures")), latest_by_key(base.get("market_figures"))
    figures = []
    for k, f in now.items():
        old = then.get(k)
        if old is None:
            figures.append({"status": "new", "now": f, "then": None})
        elif old.get("value") != f.get("value") or old.get("period") != f.get("period"):
            figures.append({"status": "updated", "now": f, "then": old})
    figures += [{"status": "dropped", "now": None, "then": f} for k, f in then.items() if k not in now]
    layers = []
    for n, l in sorted(cur.get("layers", {}).items()):
        old = base.get("layers", {}).get(n)
        if old and old.get("confidence") != l.get("confidence"):
            layers.append({"layer": int(n), "then": old.get("confidence"), "now": l.get("confidence")})
    tickers = []
    for t, row in cur.get("tickers", {}).items():
        old = base.get("tickers", {}).get(t)
        if not old:
            continue
        m, om = row.get("metrics") or {}, old.get("metrics") or {}
        tickers.append({"ticker": t, "layer": row.get("layer"),
                        "price_change": _chg(row.get("price"), old.get("price")),
                        "roic_change": _diff(m.get("roic"), om.get("roic")),
                        "operating_margin_change": _diff(m.get("operating_margin"), om.get("operating_margin")),
                        "forward_pe_then": om.get("forward_pe"), "forward_pe_now": m.get("forward_pe"),
                        "new_quarter": bool(row.get("quarters")) and bool(old.get("quarters"))
                        and row["quarters"][-1]["date"] != old["quarters"][-1]["date"]})
    return {"figures": figures, "layers": layers, "tickers": tickers}
