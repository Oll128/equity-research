"""
Synthesise a pasted document for the AI Physical Capital dashboard.

The output format is pluggable: the prompt and JSON schema live in
workflows/ai-physical-capital/ and are loaded on every call, so redesigning
the "investment picture" means editing those two files, then running
--resynthesise-all.

Usage:
    python tools/synthesize_document.py --file note.txt --title "..." --source-type broker_note
    python tools/synthesize_document.py --resynthesise <doc_id>
    python tools/synthesize_document.py --resynthesise-all

Exit code 0 only if every document ends with status "ok".
"""

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ai_capital_store as store  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = PROJECT_ROOT / "workflows" / "ai-physical-capital"
PROMPT_PATH = TEMPLATE_DIR / "synthesis_prompt.md"
SCHEMA_PATH = TEMPLATE_DIR / "synthesis_schema.json"
UNIVERSE_PATH = PROJECT_ROOT / "tools" / "ai_capital_universe.json"

PREFERRED_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-4-5"]
# Long transcripts produce many claims; 16k stays under the SDK's non-streaming guard.
MAX_TOKENS = 16000
META_FIELDS = ("title", "source_type", "source_url")


class MissingAPIKey(RuntimeError):
    pass


class SynthesisTruncated(RuntimeError):
    def __init__(self, raw_output):
        super().__init__(
            f"Output truncated at {MAX_TOKENS} tokens — the document is too long for the "
            "current template. Not retried (a retry would hit the same limit)."
        )
        self.raw_output = raw_output


class SynthesisInvalid(RuntimeError):
    def __init__(self, message, raw_output):
        super().__init__(message)
        self.raw_output = raw_output


def _load_env():
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)


def load_template():
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    schema_text = SCHEMA_PATH.read_text(encoding="utf-8")
    schema = json.loads(schema_text)
    version = hashlib.sha256(f"{prompt}\n{schema_text}".encode("utf-8")).hexdigest()[:12]
    return prompt, schema, version


def _layers_text():
    universe = json.loads(UNIVERSE_PATH.read_text(encoding="utf-8"))
    return "\n".join(f"{l['number']}. {l['name']} — {l['description']}" for l in universe["layers"])


def build_prompt(template, schema, text, source_meta):
    # {{DOCUMENT}} is substituted last so placeholder-like text inside the
    # pasted document is never expanded.
    return (template
            .replace("{{LAYERS}}", _layers_text())
            .replace("{{SCHEMA}}", json.dumps(schema, indent=2))
            .replace("{{SOURCE_META}}", json.dumps(source_meta, indent=2, ensure_ascii=False))
            .replace("{{DOCUMENT}}", text))


def parse_output(raw, schema):
    """Return the validated synthesis dict, or raise SynthesisInvalid."""
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SynthesisInvalid(f"Output was not valid JSON ({exc}).", raw) from exc
    try:
        jsonschema.validate(obj, schema)
    except jsonschema.ValidationError as exc:
        raise SynthesisInvalid(f"Output did not match the schema: {exc.message}.", raw) from exc
    return obj


def _make_client():
    _load_env()
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        raise MissingAPIKey("ANTHROPIC_API_KEY is not set. Add it to .env at the project root.")
    import anthropic
    return anthropic.Anthropic(api_key=key)


def _create(client, messages, models):
    """One Claude call, falling through `models` on NotFoundError. Returns (model, text).

    Raises SynthesisTruncated when the reply hit MAX_TOKENS.
    """
    import anthropic
    last = None
    for model in models:
        try:
            resp = client.messages.create(model=model, max_tokens=MAX_TOKENS, messages=messages)
        except anthropic.NotFoundError as exc:
            last = exc
            continue
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise SynthesisTruncated(text)
        return model, text
    raise RuntimeError(f"None of the preferred models were available: {models}. Last error: {last}")


def _call_with_retry(client, prompt, schema, models=None):
    messages = [{"role": "user", "content": prompt}]
    model, raw = _create(client, messages, models or PREFERRED_MODELS)
    try:
        return model, parse_output(raw, schema)
    except SynthesisInvalid as first:
        messages = messages + [
            {"role": "assistant", "content": raw or "(empty)"},
            {"role": "user", "content": f"{first} Return only a JSON object that matches the schema — no prose, no code fences."},
        ]
        model, raw = _create(client, messages, [model])
        return model, parse_output(raw, schema)


def _run(doc_id, root, client):
    import anthropic
    envelope = {"doc_id": doc_id, "status": "pending", "error": None, "model": None,
                "template_version": None, "synthesised_at": None, "synthesis": None}
    try:
        prompt_t, schema, version = load_template()
        envelope["template_version"] = version
        meta = store.read_meta(doc_id, root)
        source_meta = {k: meta.get(k) for k in ("title", "source_type", "source_url", "pasted_at")}
        prompt = build_prompt(prompt_t, schema, store.read_document(doc_id, root), source_meta)
        client = client or _make_client()
        model, body = _call_with_retry(client, prompt, schema)
        envelope.update(status="ok", model=model, synthesis=body,
                        synthesised_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except (MissingAPIKey, anthropic.AuthenticationError) as exc:
        envelope.update(status="pending", error=str(exc))
    except (SynthesisInvalid, SynthesisTruncated) as exc:
        envelope.update(status="failed", error=str(exc), raw_output=exc.raw_output)
    except Exception as exc:  # API errors, unavailable models, network, broken template
        envelope.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    store.write_envelope(envelope, root)
    return envelope


def synthesize(text, source_meta=None, root=store.DATA_ROOT, client=None):
    """Persist the raw text, then synthesise it. Returns the envelope.

    A repeat of already-stored text returns the existing envelope without
    calling Claude. Raises ValueError for empty / oversized text.
    """
    meta_kwargs = {k: v for k, v in (source_meta or {}).items() if k in META_FIELDS}
    meta, created = store.store_document(text, root=root, **meta_kwargs)
    if not created:
        existing = store.read_envelope(meta["doc_id"], root)
        if existing is not None:
            return existing
    return _run(meta["doc_id"], root, client)


def resynthesise(doc_id, root=store.DATA_ROOT, client=None):
    if not store.document_exists(doc_id, root):
        raise KeyError(doc_id)
    return _run(doc_id, root, client)


def resynthesise_all(root=store.DATA_ROOT, client=None):
    return [_run(row["doc_id"], root, client) for row in store.load_index(root)["documents"]]


def main(argv=None):
    p = argparse.ArgumentParser(description="Synthesise a document for the AI Physical Capital dashboard.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--file", help="Path to a text file to store and synthesise")
    g.add_argument("--resynthesise", metavar="DOC_ID", help="Re-run one stored document")
    g.add_argument("--resynthesise-all", action="store_true", help="Re-run every stored document")
    p.add_argument("--title")
    p.add_argument("--source-type", default="other", choices=store.SOURCE_TYPES)
    p.add_argument("--source-url")
    args = p.parse_args(argv)

    root = store.DATA_ROOT
    try:
        if args.file:
            text = Path(args.file).read_text(encoding="utf-8")
            envs = [synthesize(text, {"title": args.title, "source_type": args.source_type,
                                      "source_url": args.source_url}, root=root)]
        elif args.resynthesise:
            envs = [resynthesise(args.resynthesise, root=root)]
        else:
            envs = resynthesise_all(root=root)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    except KeyError as exc:
        print(f"Error: unknown document {exc}")
        return 2

    for e in envs:
        line = f"{e['doc_id']}  {e['status']}"
        if e.get("error"):
            line += f"  — {e['error']}"
        print(line)
    return 0 if all(e["status"] == "ok" for e in envs) else 1


if __name__ == "__main__":
    sys.exit(main())
