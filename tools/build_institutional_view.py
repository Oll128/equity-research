"""
Build the "Institutional Analysis" view: what JPM, GS, MS, Citi and BofA have
said about the AI supply chain (layers 1-4) and the AI cooling chain — one paid
Claude call.

Evidence (all local, free to assemble):
  - items found by discover_bank_research.py (bank-published pages, press
    write-ups), refs like GS-2
  - research PDFs uploaded with a bank tag (ingest_paper.py --bank / the
    dashboard's upload form), refs like GS-PDF1:c14 from their RAG chunks

Output: data/ai_capital/institutional/views/<timestamp>.json, and latest.json when ok.

Usage:
    python tools/build_institutional_view.py --dry-run     # evidence pack + size, no Claude call
    python tools/build_institutional_view.py               # paid: one Claude call
"""

import argparse
import hashlib
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_rag as rag  # noqa: E402
import _ai_capital_store as store  # noqa: E402
import _institutional as inst  # noqa: E402
import build_cooling_outlook as outlook  # noqa: E402
import ingest_paper as ingest  # noqa: E402
import synthesize_document as synth  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PROJECT_ROOT / "workflows" / "ai-physical-capital"
PROMPT_PATH = TEMPLATE_DIR / "institutional_prompt.md"
SCHEMA_PATH = TEMPLATE_DIR / "institutional_schema.json"
MAX_ITEMS_PER_BANK = 8
ITEM_CHARS = 2500
PDF_CHARS = 12000
TOTAL_CHARS = 150_000


def views_dir(root=store.DATA_ROOT):
    return inst.inst_dir(root) / "views"


def load_template():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    version = hashlib.sha256(f"{prompt}\n{schema_text}".encode("utf-8")).hexdigest()[:12]
    return prompt, json.loads(schema_text), version


def _relevant_excerpt(text, sources, aliases, limit=ITEM_CHARS):
    """Paragraphs that mention a cooling term or the bank, in order, within `limit` chars."""
    paras = ingest.split_paragraphs(text or "", max_chars=1200)
    terms = sources["cooling_terms"] + sources.get("supply_chain_terms", [])
    keep = [p for p in paras if inst.mentions(p, terms) or inst.mentions(p, aliases)]
    out, n = [], 0
    for p in keep or paras[:2]:
        if n + len(p) > limit:
            break
        out.append(p)
        n += len(p)
    return "\n\n".join(out) or (text or "")[:limit]


def gather_evidence(root=store.DATA_ROOT, sources=None, chunks=None):
    """Return (evidence blocks in pack order, source rows). Each block: ref, bank, provenance, title, text, url."""
    sources = sources or inst.load_sources()
    aliases = {b["id"]: b["aliases"] for b in sources["banks"]}
    rows = inst.load_index(root)["items"]
    papers = [p for p in ingest.list_papers(root) if p.get("bank") and p.get("status") == "indexed"]
    if chunks is None:
        chunks = rag.load(root)[0] if papers else []
    evidence, used, total = [], [], 0
    for b in sources["banks"]:
        bid = b["id"]
        # Uploaded PDFs first: the most direct source.
        for n, p in enumerate([p for p in papers if p["bank"] == bid], 1):
            prefix = f"{bid}-PDF{n}"
            pcs = [c for c in chunks if c.get("source_id") == p["paper_id"]]
            terms = sources["cooling_terms"] + sources.get("supply_chain_terms", [])
            hits = {c["chunk_id"]: len(inst.mentions(c["text"], terms)) for c in pcs}
            relevant = [c for c in pcs if hits[c["chunk_id"]]] or pcs[:3]
            ranked = sorted(relevant, key=lambda c: -hits[c["chunk_id"]])
            picked, chars = [], 0
            for c in ranked:
                if chars + len(c["text"]) > PDF_CHARS:
                    continue
                picked.append(c)
                chars += len(c["text"])
            picked.sort(key=lambda c: int(c["chunk_id"].rsplit(":c", 1)[-1]))
            used.append({"prefix": prefix, "bank": bid, "provenance": "user-pdf", "title": p["title"],
                         "url": None, "published": (p.get("uploaded_at") or "")[:10], "source_id": p["paper_id"]})
            for c in picked:
                local = c["chunk_id"].rsplit(":c", 1)[-1]
                evidence.append({"ref": f"{prefix}:c{local}", "bank": bid, "provenance": "user-pdf",
                                 "title": p["title"], "text": c["text"], "url": None,
                                 "location": outlook._location(dict(c, source_kind="paper")),
                                 "source_id": p["paper_id"]})
                total += len(c["text"])
        mine = [r for r in rows if r["banks"] and r["banks"][0] == bid]
        mine.sort(key=lambda r: r.get("published") or "", reverse=True)
        for n, r in enumerate(mine[:MAX_ITEMS_PER_BANK], 1):
            item = inst.read_item(r["item_id"], root) or {}
            text = _relevant_excerpt(item.get("text"), sources, aliases[bid])
            if total + len(text) > TOTAL_CHARS:
                break
            ref = f"{bid}-{n}"
            used.append({"prefix": ref, "bank": bid, "provenance": r["provenance"], "title": r["title"],
                         "url": r["url"], "published": r.get("published"), "source_id": r["item_id"],
                         "banks": r["banks"]})
            evidence.append({"ref": ref, "bank": bid, "provenance": r["provenance"], "title": r["title"],
                             "text": text, "url": r["url"], "location": r.get("published") or "",
                             "source_id": r["item_id"], "banks": r["banks"], "themes": r.get("themes")})
            total += len(text)
    return evidence, used


def format_evidence(evidence, names):
    blocks, current = [], None
    for e in evidence:
        if e["bank"] != current:
            current = e["bank"]
            blocks.append(f"=== {names[current]} ({current}) ===")
        also = [b for b in e.get("banks", []) if b != e["bank"]]
        th = e.get("themes")
        head = (f"[{e['ref']}] {e['title']} — {e['provenance']}"
                + (f" [{'/'.join(th)}]" if th else "")
                + (f", {e['location']}" if e.get("location") else "")
                + (f" (also names {', '.join(also)})" if also else ""))
        blocks.append(f"{head}\n{e['text'].strip()}")
    return "\n\n".join(blocks)


def format_sources(used, names):
    lines = [f"- {u['prefix']}: {names[u['bank']]} — {u['provenance']} — {u['title']}"
             + (f" ({u['published']})" if u.get("published") else "") for u in used]
    return "\n".join(lines) or "- (none)"


def build_prompt(template, schema, evidence, used, universe, names, as_of):
    layers = "\n".join(f"{l['number']}. {l['name']} — {l['description']}" for l in universe["layers"])
    tickers = "\n".join(f"- {t['ticker']} ({t['name']}) — layer {t['layer']}" for t in universe["tickers"])
    sc = universe.get("supply_chain") or {"layers": [], "tickers": []}
    sc_layers = "\n".join(f"{l['number']}. {l['name']} — photonics: {l.get('role_of_photonics', '')}"
                          for l in sc["layers"])
    sc_tickers = "\n".join(f"- {t['ticker']} ({t['short_name']}) — layer {t['layer']}" for t in sc["tickers"])
    return (template
            .replace("{{SC_LAYERS}}", sc_layers)
            .replace("{{SC_TICKERS}}", sc_tickers)
            .replace("{{AS_OF}}", as_of)
            .replace("{{LAYERS}}", layers)
            .replace("{{TICKERS}}", tickers)
            .replace("{{SOURCES}}", format_sources(used, names))
            .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
            .replace("{{EVIDENCE}}", format_evidence(evidence, names)))


def evidence_catalogue(evidence, names):
    return {e["ref"]: {"kind": e["provenance"], "source_id": e["source_id"],
                       "title": f"{names[e['bank']]}: {e['title']}", "location": e.get("location") or "",
                       "url": e.get("url")} for e in evidence}


def prepare(root=store.DATA_ROOT, chunks=None):
    sources = inst.load_sources()
    names = inst.bank_names(sources)
    evidence, used = gather_evidence(root, sources, chunks)
    template, schema, version = load_template()
    as_of = date.today().isoformat()
    prompt = build_prompt(template, schema, evidence, used, outlook._universe(), names, as_of)
    return {"evidence": evidence, "used": used, "schema": schema, "template_version": version,
            "prompt": prompt, "as_of": as_of, "names": names}


def _save(envelope, root, make_latest):
    d = views_dir(root)
    stamp = envelope["built_at"].replace(":", "").replace("-", "")
    store._write_json(d / f"{stamp}.json", envelope)
    if make_latest:
        store._write_json(d / "latest.json", envelope)


def load_latest(root=store.DATA_ROOT):
    p = views_dir(root) / "latest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def build(root=store.DATA_ROOT, client=None, chunks=None, models=None):
    """Paid: one Claude call (plus at most one repair turn). Returns the envelope."""
    import anthropic
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    envelope = {"status": "pending", "error": None, "model": None, "template_version": None,
                "built_at": now, "as_of": None, "evidence_count": 0, "sources_used": [],
                "evidence": {}, "warnings": [], "view": None}
    try:
        prep = prepare(root, chunks)
        envelope.update(template_version=prep["template_version"], as_of=prep["as_of"],
                        evidence_count=len(prep["evidence"]), sources_used=prep["used"],
                        evidence=evidence_catalogue(prep["evidence"], prep["names"]))
        if not prep["evidence"]:
            raise ValueError("No bank research yet — run discover_bank_research.py or upload a PDF with a bank tag.")
        client = client or synth._make_client()
        model, body = synth._call_with_retry(client, prep["prompt"], prep["schema"], models=models)
        envelope["warnings"] = outlook.guard_citations(body, set(envelope["evidence"]))
        envelope.update(status="ok", model=model, view=body)
    except (synth.MissingAPIKey, anthropic.AuthenticationError) as exc:
        envelope.update(status="pending", error=str(exc))
    except (synth.SynthesisInvalid, synth.SynthesisTruncated) as exc:
        envelope.update(status="failed", error=str(exc), raw_output=exc.raw_output)
    except ValueError as exc:
        envelope.update(status="pending", error=str(exc))
    except Exception as exc:  # API errors, unavailable models, broken template
        envelope.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    _save(envelope, root, make_latest=envelope["status"] == "ok")
    return envelope


def main(argv=None):
    p = argparse.ArgumentParser(description="Build the institutional (bank research) view — one paid Claude call.")
    p.add_argument("--dry-run", action="store_true", help="Show the evidence pack and size; no Claude call")
    p.add_argument("--model", help="Preferred model (default: Opus, falling back)")
    args = p.parse_args(argv)
    if args.dry_run:
        prep = prepare()
        print(format_sources(prep["used"], prep["names"]))
        per = {}
        for e in prep["evidence"]:
            per.setdefault(e["bank"], {}).setdefault(e["provenance"], 0)
            per[e["bank"]][e["provenance"]] += 1
        print(f"\nExcerpts per bank: {per}")
        print(f"Prompt: {len(prep['prompt']):,} chars ≈ {len(prep['prompt']) // 4:,} input tokens. No Claude call made.")
        return 0
    env = build(models=[args.model] + synth.PREFERRED_MODELS if args.model else None)
    print(f"{env['status']}  model={env['model']}  evidence={env['evidence_count']}  "
          f"warnings={len(env['warnings'])}" + (f"  — {env['error']}" if env.get("error") else ""))
    for w in env["warnings"]:
        print(f"  ! {w}")
    return 0 if env["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
