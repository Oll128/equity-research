"""
Build the "AI Cooling Chain — Current & Future Outlook" analysis.

1. Runs the retrieval plan (workflows/ai-physical-capital/outlook_queries.json)
   through hybrid search over papers, pasted docs and ticker news — free, local.
2. Dedupes the hits into an evidence pack with stable refs
   (P1:c12 = paper 1 chunk 12, D2:c0 = pasted doc 2, N3 = news headline 3).
3. ONE paid Claude call writes the outlook against outlook_prompt.md +
   outlook_schema.json (pluggable, like the synthesis template).
4. Citation guard: refs the model returns that are not in the pack are
   dropped and listed under `warnings`.

Output: data/ai_capital/outlook/<timestamp>.json, and latest.json when ok.

Usage:
    python tools/build_cooling_outlook.py --dry-run   # evidence pack + size, no Claude call
    python tools/build_cooling_outlook.py             # paid: one Claude call
"""

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_retrieval as retrieval  # noqa: E402
import _ai_capital_store as store  # noqa: E402
import ingest_paper as ingest  # noqa: E402
import synthesize_document as synth  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PROJECT_ROOT / "workflows" / "ai-physical-capital"
PROMPT_PATH = TEMPLATE_DIR / "outlook_prompt.md"
SCHEMA_PATH = TEMPLATE_DIR / "outlook_schema.json"
QUERIES_PATH = TEMPLATE_DIR / "outlook_queries.json"
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"
PREFIX = {"paper": "P", "doc": "D", "news": "N"}


def outlook_dir(root=store.DATA_ROOT):
    return Path(root) / "outlook"


def load_template():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    version = hashlib.sha256(f"{prompt}\n{schema_text}".encode("utf-8")).hexdigest()[:12]
    return prompt, json.loads(schema_text), version


def _universe():
    return json.loads(UNIVERSE_PATH.read_text(encoding="utf-8"))


def expand_queries(plan, universe):
    queries = []
    for layer in universe["layers"]:
        for aspect in plan["layer_aspects"]:
            queries.append(aspect.replace("{layer}", f"{layer['name']} ({layer['description']})"))
    return queries + list(plan["cross_cutting"])


# ---------- evidence pack ----------

def gather_evidence(index, plan, universe):
    """Run every query; return (evidence list in pack order, sources list).

    Every news chunk is included (headlines are short and the news check needs
    them all); papers and docs come from retrieval, best fused rank first,
    within the plan's chunk and character budgets.
    """
    best = {}
    for q in expand_queries(plan, universe):
        for rank, hit in enumerate(index.search(q, k=plan["per_query_k"], kinds=("paper", "doc"),
                                                max_per_source=plan["max_per_source"])):
            cid = hit["chunk_id"]
            if cid not in best or rank < best[cid][0]:
                best[cid] = (rank, hit)
    picked, chars = [], 0
    for _rank, hit in sorted(best.values(), key=lambda rh: (rh[0], -rh[1]["score"], rh[1]["chunk_id"])):
        if len(picked) >= plan["max_evidence_chunks"]:
            break
        if chars + len(hit["text"]) > plan["max_evidence_chars"]:
            continue
        picked.append(hit)
        chars += len(hit["text"])
    # The outlook is about the cooling chain: supply-chain tickers' headlines would only dilute the news check.
    cooling = {t["ticker"] for t in universe.get("tickers", [])}
    news = [c for c in index.chunks if c["source_kind"] == "news"
            and (not cooling or c.get("source_id", "").removeprefix("news:") in cooling)]
    return assign_refs(picked + news)


def assign_refs(chunks):
    """Stable, short refs. Papers/docs numbered by first appearance; chunks keep their index."""
    source_num, sources, evidence = {}, [], []
    news_n = 0
    for c in chunks:
        kind = c["source_kind"]
        if kind == "news":
            news_n += 1
            ref = f"N{news_n}"
        else:
            key = c["source_id"]
            if key not in source_num:
                source_num[key] = sum(1 for s in sources if s["kind"] == kind) + 1
                sources.append({"prefix": f"{PREFIX[kind]}{source_num[key]}", "kind": kind,
                                "source_id": key, "title": c["title"], "url": c.get("url")})
            local = c["chunk_id"].rsplit(":c", 1)[-1]
            ref = f"{PREFIX[kind]}{source_num[key]}:c{local}"
        evidence.append(dict(c, ref=ref))
    return evidence, sources


def _location(c):
    bits = []
    if c["source_kind"] != "news" and c.get("heading_path"):
        bits.append("§ " + " › ".join(c["heading_path"]))
    if c.get("pages"):
        p = c["pages"]
        bits.append(f"p.{p[0]}" if len(p) == 1 else f"pp.{p[0]}–{p[-1]}")
    return ", ".join(bits)


def format_evidence(evidence):
    blocks = []
    for c in evidence:
        loc = _location(c)
        head = f"[{c['ref']}] {c['title']}" + (f" — {loc}" if loc else "")
        if c["source_kind"] == "news" and c.get("publisher_tier"):
            head += f" (publisher tier {c['publisher_tier']})"
        blocks.append(f"{head}\n{c['text'].strip()}")
    return "\n\n".join(blocks)


def format_sources(sources, evidence):
    lines = [f"- {s['prefix']}: {s['title']}" + (" (pasted note/article)" if s["kind"] == "doc" else "")
             for s in sources]
    n_news = sum(1 for c in evidence if c["source_kind"] == "news")
    if n_news:
        lines.append(f"- N1–N{n_news}: ticker news headlines")
    return "\n".join(lines) or "- (none)"


def build_prompt(template, schema, evidence, sources, universe, as_of):
    layers = "\n".join(f"{l['number']}. {l['name']} — {l['description']}" for l in universe["layers"])
    tickers = "\n".join(f"- {t['ticker']} ({t['name']}) — layer {t['layer']}: {t['descriptor']}"
                        for t in universe["tickers"])
    # {{EVIDENCE}} last so placeholder-like text inside papers is never expanded.
    return (template
            .replace("{{AS_OF}}", as_of)
            .replace("{{LAYERS}}", layers)
            .replace("{{TICKERS}}", tickers)
            .replace("{{SOURCES}}", format_sources(sources, evidence))
            .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
            .replace("{{EVIDENCE}}", format_evidence(evidence)))


# ---------- citation guard ----------

def guard_citations(outlook, valid_refs):
    """Drop unknown refs in place. Returns a list of warning strings."""
    warnings = []

    def clean_list(refs, where):
        kept = [r for r in refs if r in valid_refs]
        for r in refs:
            if r not in valid_refs:
                warnings.append(f"Dropped unknown ref {r!r} in {where}.")
        return kept

    def walk(node, where):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("refs", "claim_refs") and isinstance(v, list):
                    node[k] = clean_list(v, where)
                else:
                    walk(v, f"{where}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{where}[{i}]")

    for d in outlook.get("cross_paper", {}).get("disagreements", []):
        kept = [p for p in d.get("positions", []) if p.get("ref") in valid_refs]
        for p in d.get("positions", []):
            if p.get("ref") not in valid_refs:
                warnings.append(f"Dropped disagreement position with unknown ref {p.get('ref')!r} "
                                f"({d.get('topic')!r}).")
        d["positions"] = kept
    news = []
    for item in outlook.get("news_check", []):
        if item.get("news_ref") in valid_refs and item["news_ref"].startswith("N"):
            news.append(item)
        else:
            warnings.append(f"Dropped news check with unknown news ref {item.get('news_ref')!r}.")
    if "news_check" in outlook:
        outlook["news_check"] = news
    walk(outlook, "outlook")
    # A chart number with no surviving source is not shown at all.
    if "market_figures" in outlook:
        figures = []
        for f in outlook["market_figures"]:
            if f.get("refs"):
                figures.append(f)
            else:
                warnings.append(f"Dropped market figure with no valid ref: {f.get('label')!r}.")
        outlook["market_figures"] = figures

    # Claims left with no supporting ref break the "every claim is cited" rule — flag, keep visible.
    def flag_uncited(node, where):
        if isinstance(node, dict):
            if "text" in node and node.get("refs") == []:
                warnings.append(f"Uncited claim at {where}: {node['text'][:80]!r}")
            for k, v in node.items():
                flag_uncited(v, f"{where}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                flag_uncited(v, f"{where}[{i}]")
    flag_uncited(outlook, "outlook")
    return warnings


def evidence_catalogue(evidence):
    """What the dashboard needs to render a ref chip — never the chunk text."""
    return {c["ref"]: {"kind": c["source_kind"], "source_id": c["source_id"], "title": c["title"],
                       "location": _location(c), "url": c.get("url")} for c in evidence}


# ---------- build ----------

def _save(envelope, root, make_latest):
    d = outlook_dir(root)
    stamp = envelope["built_at"].replace(":", "").replace("-", "")
    store._write_json(d / f"{stamp}.json", envelope)
    if make_latest:
        store._write_json(d / "latest.json", envelope)


def load_latest(root=store.DATA_ROOT):
    path = outlook_dir(root) / "latest.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def refresh_sources(root=store.DATA_ROOT, embedder=None, tmp_dir=None):
    """Re-index pasted Library docs and the newest ticker headlines (local, free)."""
    tmp_dir = tmp_dir or ingest.TMP_DIR
    ingest.index_library_docs(root, embedder=embedder)
    ingest.index_news(ingest.latest_stock_date(tmp_dir), root, tmp_dir=tmp_dir, embedder=embedder)


def prepare(root=store.DATA_ROOT, embedder=None, index=None, refresh=True, tmp_dir=None):
    """Free part: refresh doc/news indexes, retrieve, build the prompt.
    Returns a dict for build() or --dry-run."""
    if refresh and index is None:
        refresh_sources(root, embedder, tmp_dir)
    universe = _universe()
    plan = json.loads(QUERIES_PATH.read_text(encoding="utf-8"))
    index = index or retrieval.Index.load(root, embedder)
    evidence, sources = gather_evidence(index, plan, universe)
    template, schema, version = load_template()
    as_of = date.today().isoformat()
    prompt = build_prompt(template, schema, evidence, sources, universe, as_of)
    return {"evidence": evidence, "sources": sources, "schema": schema, "template_version": version,
            "prompt": prompt, "as_of": as_of}


def build(root=store.DATA_ROOT, client=None, embedder=None, index=None, refresh=True, tmp_dir=None):
    """Paid: one Claude call (plus at most one repair turn). Returns the envelope."""
    import anthropic
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    envelope = {"status": "pending", "error": None, "model": None, "template_version": None,
                "built_at": now, "as_of": None, "evidence_count": 0, "papers_used": [],
                "evidence": {}, "warnings": [], "outlook": None}
    try:
        prep = prepare(root, embedder=embedder, index=index, refresh=refresh, tmp_dir=tmp_dir)
        ev = prep["evidence"]
        envelope.update(template_version=prep["template_version"], as_of=prep["as_of"],
                        evidence_count=len(ev), evidence=evidence_catalogue(ev),
                        papers_used=[{"prefix": s["prefix"], "title": s["title"], "source_id": s["source_id"]}
                                     for s in prep["sources"]])
        if not any(c["source_kind"] in ("paper", "doc") for c in ev):
            raise ValueError("No research papers or documents are indexed yet — upload a paper first.")
        client = client or synth._make_client()
        model, body = synth._call_with_retry(client, prep["prompt"], prep["schema"])
        envelope["warnings"] = guard_citations(body, set(envelope["evidence"]))
        envelope.update(status="ok", model=model, outlook=body)
    except (synth.MissingAPIKey, anthropic.AuthenticationError) as exc:
        envelope.update(status="pending", error=str(exc))
    except (synth.SynthesisInvalid, synth.SynthesisTruncated) as exc:
        envelope.update(status="failed", error=str(exc), raw_output=exc.raw_output)
    except Exception as exc:  # retrieval/model-load errors, API errors, broken template
        envelope.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    _save(envelope, root, make_latest=envelope["status"] == "ok")
    return envelope


def main(argv=None):
    p = argparse.ArgumentParser(description="Build the AI cooling chain outlook (one paid Claude call).")
    p.add_argument("--dry-run", action="store_true", help="Show the evidence pack and size; no Claude call")
    args = p.parse_args(argv)
    root = store.DATA_ROOT
    if args.dry_run:
        prep = prepare(root)
        kinds = {}
        for c in prep["evidence"]:
            kinds[c["source_kind"]] = kinds.get(c["source_kind"], 0) + 1
        print("Sources:")
        print(format_sources(prep["sources"], prep["evidence"]))
        print(f"\nEvidence chunks: {len(prep['evidence'])} {kinds}")
        for c in prep["evidence"]:
            print(f"  [{c['ref']}] {c['title'][:60]} — {_location(c)}")
        print(f"\nPrompt: {len(prep['prompt']):,} chars ≈ {len(prep['prompt']) // 4:,} input tokens. "
              "No Claude call made.")
        return 0
    env = build(root)
    print(f"{env['status']}  model={env['model']}  evidence={env['evidence_count']}  "
          f"warnings={len(env['warnings'])}" + (f"  — {env['error']}" if env.get("error") else ""))
    for w in env["warnings"]:
        print(f"  ! {w}")
    return 0 if env["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
