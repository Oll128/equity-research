"""
Earnings Call Tracker — compare each new earnings call with the ones before it.

Pilot ticker: VRT. Tickers, lexicons, topics and thresholds live in
workflows/ai-physical-capital/earnings_tracker.json; adding a ticker is a config entry.

Steps (per ticker, oldest quarter first):
  ingest   free   inbox/<TICKER>_<YYYY>Q<N>.<pdf|docx|txt|md> → quarters/<Q>/transcript.json
  extract  PAID   one Claude call per transcript → quarters/<Q>/extraction.json (quotes verified in Python)
  match    PAID   one Claude call per quarter that has new commitments AND earlier open records
                  → quarters/<Q>/matches.json (same-project judgments over hybrid-retrieval candidates)
  review   free   accept/reject low-confidence matches → reviews.json
  report   free   diffs, guidance verdicts, tone series, promise tracker (also used by the dashboard)

Paid steps need --yes; --dry-run prints the calls and a cost estimate and makes none.

Usage:
    python tools/earnings_tracker.py status  --ticker VRT
    python tools/earnings_tracker.py ingest  --ticker VRT
    python tools/earnings_tracker.py extract --ticker VRT --dry-run
    python tools/earnings_tracker.py extract --ticker VRT --yes [--quarter 2026Q2] [--force] [--model M]
    python tools/earnings_tracker.py match   --ticker VRT --yes
    python tools/earnings_tracker.py run     --ticker VRT --yes        # ingest + extract + match
    python tools/earnings_tracker.py review  --ticker VRT [--merge 2026Q2:C3[=RECORD_ID] | --separate 2026Q2:C3 | --clear KEY]
    python tools/earnings_tracker.py report  --ticker VRT
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_rag as rag  # noqa: E402
import _ai_capital_store as store  # noqa: E402
import _earnings as er  # noqa: E402
import _earnings_analysis as ea  # noqa: E402
import synthesize_document as synth  # noqa: E402

TEMPLATE_DIR = er.PROJECT_ROOT / "workflows" / "ai-physical-capital"
SECTION_LABEL = {"prepared": "prepared remarks", "qa": "Q&A", "unknown": "transcript"}


def load_template(kind):
    prompt = (TEMPLATE_DIR / f"earnings_{kind}_prompt.md").read_text(encoding="utf-8")
    schema_text = (TEMPLATE_DIR / f"earnings_{kind}_schema.json").read_text(encoding="utf-8")
    version = hashlib.sha256(f"{prompt}\n{schema_text}".encode("utf-8")).hexdigest()[:12]
    return prompt, json.loads(schema_text), version


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _q_path(ticker, quarter, name, root):
    return er.quarter_dir(ticker, quarter, root) / name


def load_extraction(ticker, quarter, root=store.DATA_ROOT):
    return er._read_json(_q_path(ticker, quarter, "extraction.json", root))


def load_matches(ticker, quarter, root=store.DATA_ROOT):
    return er._read_json(_q_path(ticker, quarter, "matches.json", root))


def reviews_path(ticker, root=store.DATA_ROOT):
    return er.earnings_dir(root) / ticker / "reviews.json"


def load_reviews(ticker, root=store.DATA_ROOT):
    return er._read_json(reviews_path(ticker, root)) or {}


def known_quarters(ticker, root=store.DATA_ROOT):
    d = er.earnings_dir(root) / ticker / "quarters"
    return er.sort_quarters([p.name for p in d.iterdir() if p.is_dir()]) if d.exists() else []


# ---------- extract ----------

def format_transcript(transcript, quarter):
    return "\n\n".join(f"[{quarter}:{s['id']}] ({SECTION_LABEL[s['section']]}) {s['speaker'] or 'Unknown speaker'}"
                       f" — {s['role']}\n{s['text']}" for s in transcript["segments"])


def format_qa_pairs(transcript, quarter):
    if not transcript.get("qa_pairs"):
        return "(No analyst questions were detected — return an empty `qa` array.)"
    return "\n".join(f"{p['id']} — {p['analyst']}, question {quarter}:{p['question_seg']}, answered in "
                     + (", ".join(f"{quarter}:{a}" for a in p["answer_segs"]) or "(no management answer)")
                     for p in transcript["qa_pairs"])


def build_extract_prompt(template, schema, ticker, quarter, transcript, cfg):
    tcfg = cfg["tickers"][ticker]
    # {{TRANSCRIPT}} last so placeholder-like text in the transcript is never expanded.
    return (template
            .replace("{{TICKER}}", ticker)
            .replace("{{COMPANY}}", tcfg.get("name", ticker))
            .replace("{{QUARTER}}", quarter)
            .replace("{{KPI_HINTS}}", "; ".join(tcfg.get("kpi_hints", [])) or "(none listed)")
            .replace("{{CURRENCY}}", tcfg.get("reporting_currency", "USD"))
            .replace("{{QA_PAIRS}}", format_qa_pairs(transcript, quarter))
            .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
            .replace("{{TRANSCRIPT}}", format_transcript(transcript, quarter)))


def _paid_call(client, prompt, schema, model, envelope):
    """Run one Claude call into `envelope`; returns the parsed body or None (status set either way)."""
    import anthropic
    try:
        client = client or synth._make_client()
        used, body = synth._call_with_retry(client, prompt, schema, models=[model] + synth.PREFERRED_MODELS)
        envelope.update(status="ok", model=used)
        return body
    except (synth.MissingAPIKey, anthropic.AuthenticationError) as exc:
        envelope.update(status="pending", error=str(exc))
    except (synth.SynthesisInvalid, synth.SynthesisTruncated) as exc:
        envelope.update(status="failed", error=str(exc), raw_output=exc.raw_output)
    except Exception as exc:  # API errors, unavailable models
        envelope.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    return None


def needs_extract(ticker, quarter, root=store.DATA_ROOT, force=False):
    t = er.load_transcript(ticker, quarter, root)
    if not t or t.get("status") != "ok":
        return False, "transcript not ingested — run `earnings_tracker.py ingest`"
    prev = load_extraction(ticker, quarter, root)
    if not force and prev and prev.get("status") == "ok" and prev.get("transcript_sha256") == t["source_sha256"]:
        return False, "unchanged"
    return True, "build"


def extract_quarter(ticker, quarter, root=store.DATA_ROOT, client=None, model=None, force=False, cfg=None):
    cfg = cfg or er.load_config()
    model = model or cfg["models"]["extract"]
    call, reason = needs_extract(ticker, quarter, root, force)
    if reason == "unchanged":
        return load_extraction(ticker, quarter, root)
    t = er.load_transcript(ticker, quarter, root)
    env = {"status": "pending", "error": None, "model": None, "template_version": None, "built_at": _now(),
           "ticker": ticker, "quarter": quarter, "transcript_sha256": (t or {}).get("source_sha256"),
           "warnings": [], "extraction": None}
    if not call:
        env["error"] = reason
        return env  # nothing to save: no transcript yet
    template, schema, version = load_template("extract")
    env["template_version"] = version
    body = _paid_call(client, build_extract_prompt(template, schema, ticker, quarter, t, cfg), schema, model, env)
    if body is not None:
        if body.get("quarter") != quarter:
            env["warnings"].append(f"Model labelled the quarter {body.get('quarter')!r}; corrected to {quarter}.")
            body["quarter"] = quarter
        env["warnings"] += ea.verify_quotes(body, t, quarter)
        env["extraction"] = body
    store._write_json(_q_path(ticker, quarter, "extraction.json", root), env)
    return env


# ---------- match ----------

def ok_quarters(ticker, root=store.DATA_ROOT, until=None):
    """[(quarter, extraction body)] for quarters with an ok extraction, oldest first."""
    out = []
    for q in known_quarters(ticker, root):
        if until and er.quarter_key(q) > er.quarter_key(until):
            break
        env = load_extraction(ticker, q, root)
        if env and env.get("status") == "ok":
            out.append((q, env["extraction"]))
    return out


def _decisions(ticker, root, quarters):
    out = {}
    for q, _ in quarters:
        m = load_matches(ticker, q, root)
        if m and m.get("status") == "ok":
            out[q] = m.get("decisions", {})
    return out


def records_before(ticker, quarter, root=store.DATA_ROOT, cfg=None):
    cfg = cfg or er.load_config()
    prior = [(q, ex) for q, ex in ok_quarters(ticker, root) if er.quarter_key(q) < er.quarter_key(quarter)]
    return ea.replay_commitments(ticker, prior, _decisions(ticker, root, prior), load_reviews(ticker, root), cfg)


def _match_fingerprint(extraction, records):
    payload = json.dumps([[c["id"], c["project"], c["statement"]] for c in extraction.get("commitments", [])]
                         + sorted(r["record_id"] for r in records))
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def format_pairs(commitments, candidates):
    blocks = []
    for c in commitments:
        lines = [f"NEW {c['id']}: {c['project']} — {c['statement']} (target: {c.get('target_period') or c.get('target_quarter') or 'none given'})"]
        for cand in candidates.get(c["id"], []):
            lines.append(f"  candidate {cand['record_id']}: {cand['project']} — {cand['statement']} "
                         f"(target {cand['target_quarter'] or 'none'}; status {cand['status']})")
        if len(lines) == 1:
            lines.append("  (no candidates)")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def plan_match(ticker, quarter, root=store.DATA_ROOT, embedder=None, cfg=None, force=False):
    """(needs_call, envelope-so-far). Free: retrieval runs on local embeddings."""
    cfg = cfg or er.load_config()
    ex_env = load_extraction(ticker, quarter, root)
    env = {"status": "pending", "error": None, "model": None, "built_at": _now(), "ticker": ticker,
           "quarter": quarter, "fingerprint": None, "candidates": {}, "decisions": {}, "warnings": []}
    if not ex_env or ex_env.get("status") != "ok":
        env["error"] = "extract this quarter first"
        return False, env
    commitments = ex_env["extraction"].get("commitments", [])
    records = records_before(ticker, quarter, root, cfg)
    env["fingerprint"] = _match_fingerprint(ex_env["extraction"], records)
    prev = load_matches(ticker, quarter, root)
    if not force and prev and prev.get("status") in ("ok", "no_candidates") and prev.get("fingerprint") == env["fingerprint"]:
        return False, prev
    cands = ea.commitment_candidates(commitments, records, embedder or rag.default_embedder(),
                                     k=cfg["thresholds"]["match_candidates"]) if commitments else {}
    env["candidates"] = cands
    if not any(cands.values()):
        env["status"] = "no_candidates"
        return False, env
    return True, env


def match_quarter(ticker, quarter, root=store.DATA_ROOT, client=None, embedder=None, model=None, force=False,
                  cfg=None):
    cfg = cfg or er.load_config()
    call, env = plan_match(ticker, quarter, root, embedder, cfg, force)
    if not call:
        if env["status"] == "no_candidates":
            store._write_json(_q_path(ticker, quarter, "matches.json", root), env)
        return env
    template, schema, version = load_template("match")
    commitments = load_extraction(ticker, quarter, root)["extraction"]["commitments"]
    prompt = (template.replace("{{TICKER}}", ticker).replace("{{QUARTER}}", quarter)
              .replace("{{K}}", str(cfg["thresholds"]["match_candidates"]))
              .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
              .replace("{{PAIRS}}", format_pairs(commitments, env["candidates"])))
    env["template_version"] = version
    body = _paid_call(client, prompt, schema, model or cfg["models"]["match"], env)
    if body is not None:
        for m in body["matches"]:
            allowed = {c["record_id"] for c in env["candidates"].get(m["new_id"], [])}
            rid = m["record_id"]
            if rid is not None and rid not in allowed:
                env["warnings"].append(f"{m['new_id']}: model chose {rid!r}, which was not a candidate — ignored.")
                rid = None
            env["decisions"][m["new_id"]] = {"record_id": rid, "confidence": m["confidence"], "reason": m["reason"]}
    store._write_json(_q_path(ticker, quarter, "matches.json", root), env)
    return env


# ---------- report (free; also feeds the dashboard) ----------

def evidence_catalogue(ticker, transcripts):
    out = {}
    for q, t in transcripts.items():
        for s in t.get("segments", []):
            who = s["speaker"] or "transcript"
            out[f"{q}:{s['id']}"] = {"kind": "transcript", "source_id": f"{ticker}-{q}",
                                     "title": f"{ticker} {q} call — {who}",
                                     "location": f"{SECTION_LABEL[s['section']]} · {s['id']}", "url": None}
    return out


def build_report(ticker, root=store.DATA_ROOT, cfg=None):
    cfg = cfg or er.load_config()
    quarters = known_quarters(ticker, root)
    transcripts = {q: er.load_transcript(ticker, q, root) for q in quarters}
    transcripts = {q: t for q, t in transcripts.items() if t and t.get("status") == "ok"}
    status = []
    for q in quarters:
        t, ex, m = er.load_transcript(ticker, q, root), load_extraction(ticker, q, root), load_matches(ticker, q, root)
        status.append({"quarter": q, "transcript": (t or {}).get("status"), "extraction": (ex or {}).get("status"),
                       "matches": (m or {}).get("status"), "warnings": len((ex or {}).get("warnings") or []),
                       "error": (ex or {}).get("error") or (t or {}).get("error")})
    done = ok_quarters(ticker, root)
    tone_rows = []
    for q in quarters:
        if q not in transcripts:
            continue
        ex = dict(load_extraction(ticker, q, root) or {}).get("extraction") or {"quarter": q, "qa": []}
        tn = ea.tone(dict(transcripts[q], quarter=q), ex, cfg)
        tone_rows.append(dict(tn, quarter=q, graded=bool(ex.get("qa"))))
    records = ea.replay_commitments(ticker, done, _decisions(ticker, root, done), load_reviews(ticker, root), cfg)
    warnings = []
    for q in quarters:
        ex = load_extraction(ticker, q, root) or {}
        warnings += [f"{q}: {w}" for w in ex.get("warnings") or []]
        m = load_matches(ticker, q, root) or {}
        warnings += [f"{q} matching: {w}" for w in m.get("warnings") or []]
    return {
        "ticker": ticker, "name": cfg["tickers"].get(ticker, {}).get("name", ticker),
        "quarters": quarters, "extracted": [q for q, _ in done], "latest": done[-1][0] if done else None,
        "status": status,
        "metrics": ea.metric_changes(done), "missing": ea.missing_kpis(done),
        "guidance": ea.guidance_changes(done, cfg),
        "tone_series": tone_rows,
        "dropped_topics": ea.dropped_topics([(r["quarter"], r["topics"]) for r in tone_rows], cfg),
        "commitments": records, "pending_reviews": sum(1 for r in records if r.get("review")),
        "evidence": evidence_catalogue(ticker, transcripts), "warnings": warnings,
    }


# ---------- cost ----------

def _cost(cfg, model, in_tokens, kind):
    price = cfg["cost_assumptions_usd_per_mtok"].get(model)
    out_tokens = cfg["expected_output_tokens"][kind]
    if not price:
        return None, out_tokens
    return (in_tokens * price["input"] + out_tokens * price["output"]) / 1e6, out_tokens


# ---------- CLI ----------

def _quarters_for(args, ticker, root):
    if args.quarter:
        return [args.quarter]
    return known_quarters(ticker, root)


def main(argv=None, root=store.DATA_ROOT):
    p = argparse.ArgumentParser(description="Earnings Call Tracker (extract/match are paid Claude calls).")
    p.add_argument("command", choices=["status", "ingest", "extract", "match", "run", "review", "report"])
    p.add_argument("--ticker", default="VRT")
    p.add_argument("--quarter")
    p.add_argument("--dry-run", action="store_true", help="Show planned calls + cost estimate; no Claude call")
    p.add_argument("--yes", action="store_true", help="Confirm paid Claude calls")
    p.add_argument("--force", action="store_true")
    p.add_argument("--model")
    p.add_argument("--merge")
    p.add_argument("--separate")
    p.add_argument("--clear")
    p.add_argument("--config", help="tracker config JSON (default: workflows/ai-physical-capital/earnings_tracker.json); "
                                    "e.g. workflows/laser-chips/earnings_tracker.json")
    args = p.parse_args(argv)
    if args.config:
        os.environ[er.CONFIG_ENV] = str(Path(args.config).resolve())
    cfg = er.load_config()
    ticker = args.ticker
    if ticker not in cfg["tickers"]:
        print(f"{ticker} is not configured in {er.config_path().name} (configured: {', '.join(cfg['tickers'])}).")
        return 2

    if args.command in ("ingest", "run"):
        files, problems = er.scan_inbox(ticker, root, cfg)
        for f in files:
            t = er.ingest_quarter(ticker, f["quarter"], root, cfg=cfg, force=args.force)
            print(f"{f['quarter']}: {t['status']}" + (f" — {len(t['segments'])} turns, {len(t['qa_pairs'])} questions"
                                                      if t["status"] == "ok" else f" — {t['error']}"))
            for w in t.get("warnings") or []:
                print(f"   ! {w}")
        for pr in problems:
            print(f"! {pr}")
        if not files:
            print(f"No transcripts in {er.inbox_dir(ticker, root)} — name them {ticker}_<YYYY>Q<N>.<pdf|docx|txt|md>.")
        if args.command == "ingest":
            return 0

    if args.command == "status":
        files, problems = er.scan_inbox(ticker, root, cfg)
        print(f"Inbox: {er.inbox_dir(ticker, root)}")
        for pr in problems:
            print(f"! {pr}")
        qs = er.sort_quarters(set(known_quarters(ticker, root)) | {f["quarter"] for f in files})
        if not qs:
            print("Nothing yet.")
        for q in qs:
            t = er.load_transcript(ticker, q, root)
            ex, m = load_extraction(ticker, q, root), load_matches(ticker, q, root)
            tdesc = (f"{t['status']}, {len(t['segments'])} turns, {len(t['qa_pairs'])} questions" if t and t["status"] == "ok"
                     else (t or {}).get("status", "not ingested"))
            print(f"{q}: transcript {tdesc} · extraction {(ex or {}).get('status', '—')}"
                  + (f" ({len(ex.get('warnings') or [])} warnings)" if ex else "")
                  + f" · matching {(m or {}).get('status', '—')}")
        return 0

    if args.command == "review":
        reviews = load_reviews(ticker, root)
        for flag, value in (("merge", args.merge), ("separate", args.separate)):
            if value and flag == "merge" and "=" in value:  # 2026Q2:C5=VRT-2026Q1-C2 links to a named record
                key, rid = value.split("=", 1)
                reviews[key] = f"merge:{rid}"
            elif value:
                reviews[value] = flag
        if args.clear:
            reviews.pop(args.clear, None)
        if args.merge or args.separate or args.clear:
            store._write_json(reviews_path(ticker, root), reviews)
        rep = build_report(ticker, root, cfg)
        pending = [r for r in rep["commitments"] if r.get("review")]
        print(f"{len(pending)} match(es) awaiting review; {len(reviews)} decision(s) saved.")
        for r in pending:
            rv = r["review"]
            print(f"  {rv['key']}: '{r['project']}' ↔ {rv['proposed_record']} '{rv['proposed_project']}' "
                  f"(confidence {rv['confidence']:.2f}: {rv['reason']})")
        return 0

    if args.command == "report":
        rep = build_report(ticker, root, cfg)
        print(json.dumps({k: rep[k] for k in ("ticker", "quarters", "extracted", "latest", "status", "pending_reviews")},
                         indent=2))
        for r in rep["commitments"]:
            print(f"  [{r['status']}{' · overdue' if r['overdue'] else ''}] {r['project']} — first {r['first_quarter']}, "
                  f"last {r['last_mentioned']}")
        return 0

    # paid: extract (+ match)
    quarters = _quarters_for(args, ticker, root)
    model_x = args.model or cfg["models"]["extract"]
    todo = [q for q in quarters if needs_extract(ticker, q, root, args.force)[0]] if args.command in ("extract", "run") else []
    if args.dry_run:
        template, schema, _ = load_template("extract")
        total = 0.0
        for q in quarters:
            call, reason = needs_extract(ticker, q, root, args.force)
            if not call:
                print(f"{q}: extract — {reason}")
                continue
            tokens = len(build_extract_prompt(template, schema, ticker, q, er.load_transcript(ticker, q, root), cfg)) // 4
            usd, out_t = _cost(cfg, model_x, tokens, "extract")
            total += usd or 0
            print(f"{q}: extract with {model_x} — ~{tokens:,} input + ~{out_t:,} output tokens ≈ "
                  + (f"${usd:.2f}" if usd is not None else "price unknown"))
        if args.command in ("match", "run"):
            usd, _ = _cost(cfg, args.model or cfg["models"]["match"], 3000, "match")
            print(f"match: up to one call per quarter with new commitments and earlier records, ≈ ${usd:.2f} each "
                  "(exact count known only after extraction)")
        print(f"\nExtraction total ≈ ${total:.2f} ({len(todo)} call(s); prices are planning figures from "
              "earnings_tracker.json). No Claude call made.")
        return 0
    if not args.yes:
        print(f"{len(todo)} extraction call(s) planned{' plus matching calls' if args.command != 'extract' else ''}. "
              "These are paid Claude calls — run with --dry-run for a cost estimate, then add --yes.")
        return 2
    if args.command in ("extract", "run"):
        for q in todo:
            env = extract_quarter(ticker, q, root, model=model_x, force=args.force, cfg=cfg)
            print(f"{q}: extraction {env['status']}" + (f" — {env['error']}" if env.get("error") else "")
                  + f" ({len(env.get('warnings') or [])} warnings)")
    if args.command in ("match", "run"):
        for q in [q for q, _ in ok_quarters(ticker, root)]:
            env = match_quarter(ticker, q, root, model=args.model, force=args.force, cfg=cfg)
            print(f"{q}: matching {env['status']}" + (f" — {env['error']}" if env.get("error") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
