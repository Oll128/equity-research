"""
Build the daily "X Analysts Views" digest: one paid Claude call per UTC day.

Reads data/ai_capital/x_analysts/tweets/<date>.json (from scrape_x_analysts.py)
and writes data/ai_capital/x_analysts/digests/<date>.json — cooling-chain takes
first, then other topics, every item citing tweets as x:<id>.

Cost controls:
  - days with no tweets are written as status "empty" with no Claude call
  - a day whose saved digest is ok and whose tweet set is unchanged is skipped
    (pass --force to rebuild)
  - building more than 3 days needs --yes
  - --dry-run prints sizes per day and makes no call

Usage:
    python tools/build_x_analyst_digest.py --dry-run                 # yesterday
    python tools/build_x_analyst_digest.py --date 2026-10-19
    python tools/build_x_analyst_digest.py --since 2026-09-20 --until 2026-10-19 --yes
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402
import build_cooling_outlook as outlook  # noqa: E402
import scrape_x_analysts as sx  # noqa: E402
import synthesize_document as synth  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PROJECT_ROOT / "workflows" / "ai-physical-capital"
PROMPT_PATH = TEMPLATE_DIR / "x_analyst_prompt.md"
SCHEMA_PATH = TEMPLATE_DIR / "x_analyst_schema.json"
DEFAULT_MODEL = "claude-sonnet-5-5"
CONFIRM_ABOVE = 3


def digests_dir(root=store.DATA_ROOT):
    return Path(root) / "x_analysts" / "digests"


def load_template():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    version = hashlib.sha256(f"{prompt}\n{schema_text}".encode("utf-8")).hexdigest()[:12]
    return prompt, json.loads(schema_text), version


def fingerprint(tweets):
    return hashlib.sha256(",".join(sorted(t["id"] for t in tweets)).encode()).hexdigest()[:16]


def _time(t):
    ts = sx._parse_tweet_time(t.get("created_at", ""))
    return ts.astimezone(timezone.utc).strftime("%H:%M") if ts else ""


def format_posts(tweets):
    blocks = []
    for t in sorted(tweets, key=lambda t: (t["username"].lower(), t.get("created_at", ""))):
        flags = []
        if t.get("is_reply"):
            flags.append(f"reply to @{t.get('in_reply_to_screen_name') or '?'}")
        if t.get("quoted"):
            flags.append("quote")
        head = f"[x:{t['id']}] @{t['username']} {_time(t)} UTC" + (f" ({', '.join(flags)})" if flags else "")
        body = t["text"].strip()
        if t.get("quoted"):
            q = t["quoted"]
            body += "\n    > @" + q.get("username", "") + ": " + q.get("text", "").strip().replace("\n", "\n    > ")
        blocks.append(f"{head}\n{body}")
    return "\n\n".join(blocks)


def build_prompt(template, schema, day, tweets, universe):
    layers = "\n".join(f"{l['number']}. {l['name']} — {l['description']}" for l in universe["layers"])
    tickers = "\n".join(f"- {t['ticker']} ({t['name']}) — layer {t['layer']}" for t in universe["tickers"])
    analysts = ", ".join(sorted({t["username"] for t in tweets}, key=str.lower))
    sc = universe.get("supply_chain") or {"layers": [], "tickers": []}
    sc_layers = "\n".join(f"{l['number']}. {l['name']} — {l.get('economic_profile', '')}; photonics: "
                          f"{l.get('role_of_photonics', '')}" for l in sc["layers"])
    sc_tickers = "\n".join(f"- {t['ticker']} ({t['short_name']}) — layer {t['layer']}" for t in sc["tickers"])
    # {{POSTS}} last so placeholder-like text inside tweets is never expanded.
    return (template
            .replace("{{DATE}}", day.isoformat())
            .replace("{{SC_LAYERS}}", sc_layers)
            .replace("{{SC_TICKERS}}", sc_tickers)
            .replace("{{LAYERS}}", layers)
            .replace("{{TICKERS}}", tickers)
            .replace("{{ANALYSTS}}", analysts)
            .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
            .replace("{{POSTS}}", format_posts(tweets)))


def evidence_catalogue(tweets):
    """Ref -> chip metadata (the shape _chip in the dashboard expects)."""
    return {f"x:{t['id']}": {"kind": "tweet", "source_id": t["id"],
                             "title": f"@{t['username']}: {t['text'][:60]}",
                             "location": f"{_time(t)} UTC", "url": t["url"]} for t in tweets}


def _path(day, root):
    return digests_dir(root) / f"{day.isoformat()}.json"


def load_digest(day, root=store.DATA_ROOT):
    p = _path(day, root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def needs_build(day, root=store.DATA_ROOT, force=False):
    """(needs_call, tweets, reason)."""
    tweets = sx.load_day(day, root)["tweets"]
    if not tweets:
        return False, tweets, "no tweets"
    prev = load_digest(day, root)
    if not force and prev and prev.get("status") == "ok" and prev.get("tweets_fingerprint") == fingerprint(tweets):
        return False, tweets, "unchanged"
    return True, tweets, "build"


def build_day(day, root=store.DATA_ROOT, client=None, model=DEFAULT_MODEL, force=False):
    """Returns the envelope, or the existing one when skipped as unchanged."""
    import anthropic
    call, tweets, reason = needs_build(day, root, force)
    if reason == "unchanged":
        return load_digest(day, root)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    envelope = {"status": "pending", "error": None, "model": None, "template_version": None,
                "built_at": now, "date": day.isoformat(), "tweet_count": len(tweets),
                "tweets_fingerprint": fingerprint(tweets) if tweets else None,
                "evidence": evidence_catalogue(tweets), "warnings": [], "digest": None}
    if not call:
        envelope["status"] = "empty"
        store._write_json(_path(day, root), envelope)
        return envelope
    try:
        template, schema, version = load_template()
        envelope["template_version"] = version
        prompt = build_prompt(template, schema, day, tweets, outlook._universe())
        client = client or synth._make_client()
        used, body = synth._call_with_retry(client, prompt, schema, models=[model] + synth.PREFERRED_MODELS)
        envelope["warnings"] = outlook.guard_citations(body, set(envelope["evidence"]))
        envelope.update(status="ok", model=used, digest=body)
    except (synth.MissingAPIKey, anthropic.AuthenticationError) as exc:
        envelope.update(status="pending", error=str(exc))
    except (synth.SynthesisInvalid, synth.SynthesisTruncated) as exc:
        envelope.update(status="failed", error=str(exc), raw_output=exc.raw_output)
    except Exception as exc:  # API errors, unavailable models, broken template
        envelope.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    store._write_json(_path(day, root), envelope)
    return envelope


def list_digests(root=store.DATA_ROOT, limit=60):
    """Newest first: [(envelope, tweets_day)] for the dashboard — every day that has been
    scraped or digested; a scraped day with no digest yet gets a placeholder `pending` envelope."""
    dates = {p.stem for d in (digests_dir(root), sx.tweets_dir(root)) if d.exists() for p in d.glob("*.json")}
    out = []
    for ds in sorted(dates, reverse=True)[:limit]:
        day = datetime.strptime(ds, "%Y-%m-%d").date()
        env = load_digest(day, root) or {
            "date": ds, "status": "pending", "evidence": {}, "warnings": [], "digest": None,
            "error": "not digested yet — run tools/build_x_analyst_digest.py"}
        out.append((env, sx.load_day(day, root)))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description="Build daily X analyst digests (one paid Claude call per day).")
    p.add_argument("--date")
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--dry-run", action="store_true", help="Show per-day sizes; no Claude call")
    p.add_argument("--force", action="store_true", help="Rebuild days whose tweets are unchanged")
    p.add_argument("--yes", action="store_true", help=f"Confirm building more than {CONFIRM_ABOVE} days")
    p.add_argument("--model", default=DEFAULT_MODEL)
    args = p.parse_args(argv)
    since, until = sx.resolve_range(args)
    days = [since + timedelta(days=i) for i in range((until - since).days + 1)]
    plan = [(d,) + needs_build(d, force=args.force) for d in days]
    to_build = [row for row in plan if row[1]]
    if args.dry_run:
        template, schema, _ = load_template()
        universe = outlook._universe()
        total = 0
        for d, call, tweets, reason in plan:
            size = len(build_prompt(template, schema, d, tweets, universe)) // 4 if call else 0
            total += size
            per = {}
            for t in tweets:
                per[t["username"]] = per.get(t["username"], 0) + 1
            print(f"{d}: {len(tweets):3d} tweets {per}  → {reason}" + (f" (~{size:,} input tokens)" if call else ""))
        print(f"\n{len(to_build)} Claude call(s), ~{total:,} input tokens total. No Claude call made.")
        return 0
    if len(to_build) > CONFIRM_ABOVE and not args.yes:
        print(f"{len(to_build)} days need a paid Claude call. Re-run with --yes to confirm (or --dry-run first).")
        return 2
    ok = True
    for d in days:
        env = build_day(d, model=args.model, force=args.force)
        ok &= env["status"] in ("ok", "empty")
        print(f"{d}: {env['status']}  model={env.get('model')}  tweets={env.get('tweet_count')}  "
              f"warnings={len(env.get('warnings', []))}" + (f"  — {env['error']}" if env.get("error") else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
