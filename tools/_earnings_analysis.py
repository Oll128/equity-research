"""
Earnings Call Tracker — the deterministic half (free). The model extracts; Python checks and computes.

  verify_quotes        every extracted quote must sit in its cited segment, and the extracted number in the quote
  metric_changes       QoQ / YoY per metric and KPI (units normalised here, never by the model)
  missing_kpis         reported last call, absent this call
  guidance_changes     raised / maintained / cut / initiated / not repeated, from range midpoints
  tone, dropped_topics countable tone signals (hedges, caution words, deflections, topic mentions)
  replay_commitments   promise-tracker records rebuilt from every quarter's extraction + match decisions
  commitment_candidates hybrid retrieval (BM25 + dense, RRF) over open records for the matching step
"""

import re

import _ai_capital_rag as rag
import _ai_capital_retrieval as retrieval
import _earnings as er

MONEY_UNITS = {"USD_m": 1.0, "USD_bn": 1000.0, "USD_k": 0.001}
# Local reporting currency (JPY, CNY, SEK, TWD …) for non-USD reporters; the ticker's config names the currency.
# LCY_100m is the Japanese/Chinese "oku" (億, 100 million) unit, copied as stated rather than converted by the model.
LCY_UNITS = {"LCY_m": 1.0, "LCY_bn": 1000.0, "LCY_k": 0.001, "LCY_100m": 100.0}


def _money_base(unit):
    """(factor, base unit) for a money unit, else (None, unit)."""
    if unit in MONEY_UNITS:
        return MONEY_UNITS[unit], "USD_m"
    if unit in LCY_UNITS:
        return LCY_UNITS[unit], "LCY_m"
    return None, unit
PCT_UNITS = ("pct",)
OPEN_STATUSES = ("new", "reiterated", "delayed", "went-silent")
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?|\.\d+")
_SENT_RE = re.compile(r"(?<=[.!?])\s+")


def _norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[’‘]", "'", re.sub(r"[“”]", '"', str(s or "")))).strip().lower()


def _seg_quarter(ref):
    """'2026Q1:S4' → ('2026Q1', 'S4')."""
    q, _, sid = str(ref or "").partition(":")
    return q, sid


# ---------- quote verification ----------

def number_in_text(value, text):
    if value is None:
        return True
    for tok in _NUM_RE.findall(text or ""):
        try:
            n = float(tok.replace(",", ""))
        except ValueError:
            continue
        if abs(n - float(value)) <= 1e-9 + 1e-6 * abs(float(value)):
            return True
    return False


def verify_quotes(extraction, transcript, quarter):
    """Mark each item verified True/False in place. Returns warning strings."""
    segs = {s["id"]: s["text"] for s in transcript.get("segments", [])}
    warnings = []

    def check(item, where, numbers=()):
        q, sid = _seg_quarter(item.get("ref"))
        label = item.get("label") or item.get("project") or item.get("question_id") or where
        if q != quarter or sid not in segs:
            item["verified"] = False
            warnings.append(f"{where} {label!r}: ref {item.get('ref')!r} is not a segment of {quarter}.")
            return
        if _norm(item.get("quote")) not in _norm(segs[sid]):
            item["verified"] = False
            warnings.append(f"{where} {label!r}: quote not found in {item['ref']}.")
            return
        bad = [n for n in numbers if not number_in_text(n, item.get("quote"))]
        if bad:
            item["verified"] = False
            warnings.append(f"{where} {label!r}: value {', '.join(map(str, bad))} is not in its quote.")
            return
        item["verified"] = True

    for m in extraction.get("metrics", []):
        check(m, "metric", [m.get("value")])
    for k in extraction.get("kpis", []):
        check(k, "KPI", [k.get("value")])
    for g in extraction.get("guidance", []):
        check(g, "guidance", [v for v in (g.get("low"), g.get("high"), g.get("point")) if v is not None])
    for c in extraction.get("commitments", []):
        check(c, "commitment")
    for a in extraction.get("qa", []):
        check(a, "Q&A")
    return warnings


# ---------- units + metric diff ----------

def to_base(value, unit):
    if value is None:
        return None, unit
    factor, base = _money_base(unit)
    return float(value) * (factor or 1.0), base


def _items(extraction):
    """Every reported number as {key, label, value(base), unit, ref, verified}."""
    out = {}
    for m in extraction.get("metrics", []):
        if m.get("scope", "quarter") not in ("quarter", "point_in_time"):
            continue
        v, u = to_base(m.get("value"), m.get("unit"))
        out[f"metric:{m['metric']}"] = {"label": m.get("label") or m["metric"], "value": v, "unit": u,
                                        "ref": m.get("ref"), "verified": m.get("verified")}
    for k in extraction.get("kpis", []):
        v, u = to_base(k.get("value"), k.get("unit"))
        out[f"kpi:{_norm(k['label'])}"] = {"label": k["label"], "value": v, "unit": u,
                                           "ref": k.get("ref"), "verified": k.get("verified")}
    return out


def _change(new, old, unit):
    """(pct change, percentage-point change) — pp for % metrics, pct for everything else."""
    if new is None or old is None:
        return None, None
    if unit in PCT_UNITS:
        return None, round(new - old, 4)
    return ((new / old - 1) * 100 if old else None), None


def metric_changes(quarters):
    """quarters: [(quarter, extraction)] oldest first. Rows for the latest quarter's numbers."""
    if not quarters:
        return []
    by_q = {q: _items(ex) for q, ex in quarters}
    latest = quarters[-1][0]
    prior_q, ya_q = er.prev_quarter(latest), er.year_ago(latest)
    prior, ya = by_q.get(prior_q, {}), by_q.get(ya_q, {})
    rows = []
    for key, it in by_q[latest].items():
        p = prior.get(key) if prior.get(key, {}).get("unit") == it["unit"] else None
        y = ya.get(key) if ya.get(key, {}).get("unit") == it["unit"] else None
        qoq_pct, qoq_pp = _change(it["value"], p and p["value"], it["unit"])
        yoy_pct, yoy_pp = _change(it["value"], y and y["value"], it["unit"])
        note = None
        if prior_q not in by_q:
            note = f"{prior_q} not loaded" if len(quarters) > 1 else "no prior quarter to compare"
        elif p is None:
            note = f"not reported in {prior_q}" if key not in prior else "units differ — not compared"
        rows.append(dict(it, key=key, quarter=latest, latest=it["value"], prior=p and p["value"],
                         prior_quarter=prior_q if p else None, year_ago=y and y["value"],
                         qoq_pct=qoq_pct, qoq_pp=qoq_pp, yoy_pct=yoy_pct, yoy_pp=yoy_pp, note=note,
                         history={q: by_q[q][key]["value"] for q, _ in quarters if key in by_q[q]}))
    return rows


def missing_kpis(quarters):
    """Numbers reported on the previous loaded call but not on the latest one."""
    if len(quarters) < 2:
        return []
    (pq, pex), (lq, lex) = quarters[-2], quarters[-1]
    now = _items(lex)
    return [{"key": k, "label": it["label"], "last_quarter": pq, "last_value": it["value"], "unit": it["unit"],
             "ref": it["ref"]} for k, it in _items(pex).items() if k not in now]


# ---------- guidance ----------

def period_end(period):
    """'FY2026' → '2026Q4' (calendar fiscal year), '2026Q3' → '2026Q3'."""
    if period.startswith("FY"):
        return f"{period[2:]}Q4"
    return period


def _mid(g):
    if g.get("point") is not None:
        return float(g["point"])
    if g.get("low") is not None and g.get("high") is not None:
        return (float(g["low"]) + float(g["high"])) / 2
    return float(g.get("low") if g.get("low") is not None else g.get("high"))


def _width(g):
    return (float(g["high"]) - float(g["low"])) if g.get("low") is not None and g.get("high") is not None else None


def _g_base(g):
    factor = _money_base(g.get("unit"))[0] or 1.0
    return {k: (None if g.get(k) is None else float(g[k]) * factor) for k in ("low", "high", "point")}


def guidance_changes(quarters, cfg):
    """Verdicts for the latest call's guidance vs the most recent earlier call that guided the same thing."""
    if not quarters:
        return []
    tol = cfg["thresholds"]["guidance_maintained_pct"]
    latest_q, latest = quarters[-1]
    history = {}
    for q, ex in quarters[:-1]:
        for g in ex.get("guidance", []):
            history[(g["metric"], g["period"])] = (q, g)
    rows = []
    for g in latest.get("guidance", []):
        key = (g["metric"], g["period"])
        cur = _g_base(g)
        row = {"metric": g["metric"], "label": g.get("label") or g["metric"], "period": g["period"],
               "unit": _money_base(g.get("unit"))[1], **cur, "mid": _mid(cur),
               "ref": g.get("ref"), "verified": g.get("verified"), "prior_quarter": None, "prior_low": None,
               "prior_high": None, "prior_mid": None, "prior_ref": None, "mid_change_pct": None, "note": None}
        if key not in history:
            row["verdict"] = "initiated"
        else:
            pq, pg = history[key]
            prev = _g_base(pg)
            row.update(prior_quarter=pq, prior_low=prev["low"], prior_high=prev["high"], prior_mid=_mid(prev),
                       prior_ref=pg.get("ref"))
            change = (row["mid"] / row["prior_mid"] - 1) * 100 if row["prior_mid"] else 0.0
            row["mid_change_pct"] = change
            row["verdict"] = "raised" if change > tol else "cut" if change < -tol else "maintained"
            w0, w1 = _width(prev), _width(cur)
            if row["verdict"] == "maintained" and w0 is not None and w1 is not None and w1 != w0:
                row["note"] = "narrowed" if w1 < w0 else "widened"
        rows.append(row)
    if len(quarters) > 1:
        pq, pex = quarters[-2]
        given_now = {(g["metric"], g["period"]) for g in latest.get("guidance", [])}
        for g in pex.get("guidance", []):
            key = (g["metric"], g["period"])
            if key in given_now or er.quarter_key(period_end(g["period"])) <= er.quarter_key(latest_q):
                continue
            prev = _g_base(g)
            rows.append({"metric": g["metric"], "label": g.get("label") or g["metric"], "period": g["period"],
                         "unit": _money_base(g.get("unit"))[1],
                         "low": None, "high": None, "point": None, "mid": None, "ref": None, "verified": None,
                         "prior_quarter": pq, "prior_low": prev["low"], "prior_high": prev["high"],
                         "prior_mid": _mid(prev), "prior_ref": g.get("ref"), "mid_change_pct": None,
                         "verdict": "not repeated", "note": None})
    return rows


# ---------- tone ----------

def count_terms(text, terms):
    t = _norm(text)
    return sum(len(re.findall(r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])", t)) for term in terms)


CLOSING_MAX_WORDS = 25


def is_closing_remark(text):
    """An analyst turn that asks nothing: no question mark and at most 25 words ("Got it. Thank you.").

    Such turns are sign-offs, not questions, so they are left out of the question count and of the
    deflected / partly answered tallies — management has nothing to answer."""
    return "?" not in text and len(text.split()) <= CLOSING_MAX_WORDS


def tone(transcript, extraction, cfg):
    """Countable tone signals for one call. Hedge/caution counts use management speech only."""
    quarter = extraction.get("quarter") or transcript.get("quarter")
    lex = cfg["lexicons"]
    out = {}
    for section in ("prepared", "qa"):
        segs = [s for s in transcript.get("segments", [])
                if s["role"] in ("management", "unknown") and (s["section"] == section or
                                                               (section == "prepared" and s["section"] == "unknown"))]
        words = sum(s["words"] for s in segs)
        hedge = sum(count_terms(s["text"], lex["hedge"]) for s in segs)
        caution = sum(count_terms(s["text"], lex["caution"]) for s in segs)
        out[section] = {"words": words, "hedge": hedge, "caution": caution,
                        "hedge_per_k": 1000 * hedge / words if words else None,
                        "caution_per_k": 1000 * caution / words if words else None}

    segs_by_id = {s["id"]: s for s in transcript.get("segments", [])}
    all_pairs = transcript.get("qa_pairs", [])
    closing = {p["id"] for p in all_pairs
               if is_closing_remark(segs_by_id.get(p["question_seg"], {}).get("text", "?"))}
    pairs = {p["id"]: p for p in all_pairs if p["id"] not in closing}
    graded = [a for a in extraction.get("qa", []) if a.get("question_id") not in closing]
    flagged = sorted((a for a in graded if a.get("answer_quality") in ("deflected", "partial")),
                     key=lambda a: (a["answer_quality"] != "deflected", a.get("question_id", "")))
    out.update(questions=len(pairs) or len(graded), closing_remarks=len(closing),
               deflected=sum(a.get("answer_quality") == "deflected" for a in graded),
               partial=sum(a.get("answer_quality") == "partial" for a in graded),
               deflections=[{"question_id": a.get("question_id"), "quality": a["answer_quality"],
                             "analyst": pairs.get(a.get("question_id"), {}).get("analyst"), "topic": a.get("topic"),
                             "quote": a.get("quote"), "ref": a.get("ref"), "verified": a.get("verified")}
                            for a in flagged])

    spoken = [s for s in transcript.get("segments", []) if s["role"] != "operator"]
    out["topics"] = {topic: sum(count_terms(s["text"], terms) for s in spoken)
                     for topic, terms in cfg["topics"].items()}

    sentences = []
    for s in transcript.get("segments", []):
        if s["role"] not in ("management", "unknown"):
            continue
        for sent in _SENT_RE.split(s["text"]):
            n = count_terms(sent, lex["hedge"])
            if n:
                sentences.append({"text": sent.strip(), "hedges": n, "ref": f"{quarter}:{s['id']}",
                                  "section": s["section"]})
    out["hedge_quotes"] = sorted(sentences, key=lambda x: -x["hedges"])[:3]
    return out


def dropped_topics(series, cfg):
    """series: [(quarter, {topic: count})] oldest first. A topic present (≥ min mentions) in ≥ N of the
    prior `lookback` calls but not mentioned at all on the latest call."""
    th = cfg["thresholds"]
    if len(series) < 2:
        return []
    (_lq, latest), prior = series[-1], series[:-1][-th["topic_lookback"]:]
    out = []
    for topic in latest:
        counts = [c.get(topic, 0) for _q, c in prior]
        if latest[topic] == 0 and sum(n >= th["topic_present_min"] for n in counts) >= th["topic_present_in"]:
            out.append({"topic": topic, "prior_counts": counts, "prior_quarters": [q for q, _ in prior]})
    return out


# ---------- commitments ----------

def _record_text(r):
    return f"{r['project']}. {r['statement']}"


def commitment_candidates(new_commitments, records, embedder, k=3):
    """{new id: [candidate records, best first]} from hybrid retrieval over not-yet-delivered records."""
    pool = [r for r in records if r["status"] in OPEN_STATUSES]
    if not pool:
        return {c["id"]: [] for c in new_commitments}
    chunks = [{"chunk_id": r["record_id"], "source_kind": "doc", "source_id": r["record_id"], "title": r["project"],
               "text": _record_text(r), "embed_text": _record_text(r)} for r in pool]
    index = retrieval.Index(chunks, rag._normalise(embedder([c["embed_text"] for c in chunks])), embedder)
    by_id = {r["record_id"]: r for r in pool}
    out = {}
    for c in new_commitments:
        hits = index.search(f"{c['project']}. {c['statement']}", k=k, max_per_source=1)
        out[c["id"]] = [{"record_id": h["source_id"], "project": by_id[h["source_id"]]["project"],
                         "statement": by_id[h["source_id"]]["statement"],
                         "target_quarter": by_id[h["source_id"]]["target_quarter"],
                         "status": by_id[h["source_id"]]["status"], "score": h["score"]} for h in hits]
    return out


def _later(a, b):
    return bool(a and b and er.quarter_key(a) > er.quarter_key(b))


def replay_commitments(ticker, quarters, matches, reviews, cfg):
    """Rebuild promise-tracker records from scratch, oldest quarter first.

    matches: {quarter: {commitment id: {record_id, confidence, reason}}} (from the matching calls)
    reviews: {"<quarter>:<commitment id>": "merge" | "separate" | "merge:<record id>"} (the user's decisions;
             "merge:<record id>" links to a record the model did not propose, e.g. a misspelled deal name)
    """
    th = cfg["thresholds"]
    records = {}
    for q, ex in quarters:
        decisions = matches.get(q) or {}
        mentioned = set()  # records mentioned on this call, or proposed as a match awaiting the user's review
        open_before = {rid for rid, r in records.items()}
        for c in ex.get("commitments", []):
            d = decisions.get(c["id"]) or {}
            key = f"{q}:{c['id']}"
            target = records.get(d.get("record_id")) if d.get("record_id") in open_before else None
            conf = float(d.get("confidence") or 0)
            choice = reviews.get(key)
            user_link = bool(choice and choice.startswith("merge:"))
            if user_link:
                linked = choice.split(":", 1)[1]
                target, choice = (records[linked] if linked in open_before else None), "merge"
            merge = target is not None and (choice == "merge" or (choice is None and conf >= th["match_auto_merge"]))
            entry = {"quarter": q, "commitment_id": c["id"], "progress": c.get("progress"),
                     "statement": c.get("statement"), "quote": c.get("quote"), "ref": c.get("ref"),
                     "target_quarter": c.get("target_quarter"), "target_period": c.get("target_period"),
                     "verified": c.get("verified"),
                     "match_confidence": conf if target is not None and not user_link else None, "user_link": user_link}
            if merge:
                r = target
                if c.get("progress") == "delivered":
                    status = "delivered"
                elif c.get("progress") == "delayed" or _later(c.get("target_quarter"), r["target_quarter"]):
                    status = "delayed"
                else:
                    status = "reiterated"
                r.update(status=status, statement=c.get("statement") or r["statement"], last_mentioned=q,
                         silent_since=None, target_quarter=c.get("target_quarter") or r["target_quarter"],
                         target_period=c.get("target_period") or r["target_period"])
                r["history"].append(dict(entry, status=status))
                mentioned.add(r["record_id"])
                continue
            rid = f"{ticker}-{q}-{c['id']}"
            review = None
            if target is not None and choice is None and conf >= th["match_review"]:
                review = {"key": key, "proposed_record": target["record_id"], "proposed_project": target["project"],
                          "confidence": conf, "reason": d.get("reason")}
                mentioned.add(target["record_id"])  # may have been mentioned under a new name — don't call it silent
            status = "delivered" if c.get("progress") == "delivered" else "new"
            records[rid] = {"record_id": rid, "project": c.get("project"), "category": c.get("category"),
                            "statement": c.get("statement"), "first_quarter": q, "last_mentioned": q,
                            "status": status, "target_quarter": c.get("target_quarter"),
                            "target_period": c.get("target_period"), "silent_since": None, "overdue": False,
                            "review": review, "history": [dict(entry, status=status)]}
            mentioned.add(rid)
        for rid in open_before - mentioned:
            r = records[rid]
            if r["status"] != "delivered" and r["status"] != "went-silent":
                r.update(status="went-silent", silent_since=q)
    if quarters:
        latest = quarters[-1][0]
        for r in records.values():
            r["overdue"] = (r["status"] != "delivered" and bool(r["target_quarter"])
                            and er.quarter_key(r["target_quarter"]) <= er.quarter_key(latest))
            r["silent_calls"] = (sum(1 for q, _ in quarters if er.quarter_key(q) >= er.quarter_key(r["silent_since"]))
                                 if r["silent_since"] else 0)
    order = {"went-silent": 0, "delayed": 1, "new": 2, "reiterated": 3, "delivered": 4}
    return sorted(records.values(), key=lambda r: (order[r["status"]], r["first_quarter"], r["record_id"]))
