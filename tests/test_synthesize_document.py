import json
import os
import sys
from types import SimpleNamespace

import anthropic
import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _ai_capital_store as store
import synthesize_document as synth

GOOD = json.dumps({"summary": "s", "tickers_mentioned": ["VRT"], "claims": [{"text": "c", "layer": 2}]})


class FakeMessages:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outputs.pop(0)  # IndexError = an unexpected extra call
        if isinstance(out, Exception):
            raise out
        text, stop = out if isinstance(out, tuple) else (out, "end_turn")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop)


class FakeClient:
    def __init__(self, outputs):
        self.messages = FakeMessages(outputs)


def _api_error(cls, status):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("err", response=httpx.Response(status, request=req), body=None)


def test_template_files_load_and_have_placeholders():
    prompt, schema, version = synth.load_template()
    for ph in ("{{LAYERS}}", "{{SCHEMA}}", "{{SOURCE_META}}", "{{DOCUMENT}}"):
        assert ph in prompt
    assert schema["required"] == ["summary", "tickers_mentioned", "claims"]
    assert len(version) == 12


def test_build_prompt_fills_layers_and_does_not_expand_placeholders_in_document():
    prompt, schema, _ = synth.load_template()
    out = synth.build_prompt(prompt, schema, "doc says {{SCHEMA}}", {"title": "t"})
    assert "Rack & row: CDUs" in out
    assert "doc says {{SCHEMA}}" in out
    assert "{{LAYERS}}" not in out


def test_ok_path_writes_envelope_and_index(tmp_path):
    client = FakeClient([GOOD])
    env = synth.synthesize("Vertiv note", {"title": "T", "source_type": "article"}, root=tmp_path, client=client)
    assert env["status"] == "ok" and env["error"] is None
    assert env["model"] == synth.PREFERRED_MODELS[0]
    assert env["synthesis"]["tickers_mentioned"] == ["VRT"]
    assert env["template_version"] == synth.load_template()[2]
    assert env["synthesised_at"]
    assert store.read_envelope(env["doc_id"], tmp_path) == env
    assert store.load_index(tmp_path)["documents"][0]["status"] == "ok"
    assert "Vertiv note" in client.messages.calls[0]["messages"][0]["content"]


def test_fenced_json_accepted(tmp_path):
    env = synth.synthesize("doc", root=tmp_path, client=FakeClient([f"```json\n{GOOD}\n```"]))
    assert env["status"] == "ok"


def test_invalid_then_valid_retries_once_on_same_model(tmp_path):
    client = FakeClient([_api_error(anthropic.NotFoundError, 404), "Sure! Here is the JSON:", GOOD])
    env = synth.synthesize("doc", root=tmp_path, client=client)
    assert env["status"] == "ok"
    calls = client.messages.calls
    assert len(calls) == 3
    assert calls[1]["model"] == calls[2]["model"] == synth.PREFERRED_MODELS[1]
    retry_msgs = calls[2]["messages"]
    assert [m["role"] for m in retry_msgs] == ["user", "assistant", "user"]
    assert "not valid JSON" in retry_msgs[2]["content"]


def test_invalid_twice_marks_failed_and_keeps_raw(tmp_path):
    bad = json.dumps({"summary": "s"})
    env = synth.synthesize("doc", root=tmp_path, client=FakeClient(["nope", bad]))
    assert env["status"] == "failed"
    assert "schema" in env["error"]
    assert env["raw_output"] == bad
    assert store.read_document(env["doc_id"], tmp_path) == "doc"


def test_model_fallthrough_on_not_found(tmp_path):
    client = FakeClient([_api_error(anthropic.NotFoundError, 404), GOOD])
    env = synth.synthesize("doc", root=tmp_path, client=client)
    assert env["model"] == synth.PREFERRED_MODELS[1]


def test_all_models_missing_marks_failed(tmp_path):
    client = FakeClient([_api_error(anthropic.NotFoundError, 404) for _ in synth.PREFERRED_MODELS])
    env = synth.synthesize("doc", root=tmp_path, client=client)
    assert env["status"] == "failed" and "preferred models" in env["error"]


def test_missing_api_key_stores_as_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(synth, "_load_env", lambda: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = synth.synthesize("doc", root=tmp_path, client=None)
    assert env["status"] == "pending" and "ANTHROPIC_API_KEY" in env["error"]
    assert store.read_document(env["doc_id"], tmp_path) == "doc"


def test_invalid_api_key_stores_as_pending(tmp_path):
    client = FakeClient([_api_error(anthropic.AuthenticationError, 401)])
    env = synth.synthesize("doc", root=tmp_path, client=client)
    assert env["status"] == "pending"


def test_repeat_paste_makes_no_claude_call(tmp_path):
    first = synth.synthesize("doc", root=tmp_path, client=FakeClient([GOOD]))
    again = synth.synthesize(" doc \n", root=tmp_path, client=FakeClient([]))
    assert again == first


def test_resynthesise_turns_pending_into_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(synth, "_load_env", lambda: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = synth.synthesize("doc", root=tmp_path)
    again = synth.resynthesise(env["doc_id"], root=tmp_path, client=FakeClient([GOOD]))
    assert again["status"] == "ok"
    assert store.load_index(tmp_path)["documents"][0]["status"] == "ok"


@pytest.mark.parametrize("doc_id", ["2026-01-01_00000000", "../../etc/passwd"])
def test_resynthesise_unknown_raises_keyerror(tmp_path, doc_id):
    with pytest.raises(KeyError):
        synth.resynthesise(doc_id, root=tmp_path, client=FakeClient([]))


def test_resynthesise_all_runs_every_doc(tmp_path):
    synth.synthesize("a", root=tmp_path, client=FakeClient([GOOD]))
    synth.synthesize("b", root=tmp_path, client=FakeClient([GOOD]))
    envs = synth.resynthesise_all(root=tmp_path, client=FakeClient([GOOD, GOOD]))
    assert [e["status"] for e in envs] == ["ok", "ok"]


def test_empty_text_raises_valueerror(tmp_path):
    with pytest.raises(ValueError):
        synth.synthesize("   ", root=tmp_path, client=FakeClient([]))


def test_cli_file_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(synth.store, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(synth, "_load_env", lambda: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    f = tmp_path / "sample.txt"
    f.write_text("Vertiv sample")
    code = synth.main(["--file", str(f), "--title", "Sample"])
    assert code == 1  # pending, not ok
    assert "pending" in capsys.readouterr().out
    assert len(store.load_index(tmp_path)["documents"]) == 1


def test_truncated_output_fails_without_paid_retry(tmp_path):
    client = FakeClient([('{"summary": "cut off', "max_tokens")])
    env = synth.synthesize("long transcript", root=tmp_path, client=client)
    assert env["status"] == "failed"
    assert "truncated" in env["error"]
    assert len(client.messages.calls) == 1
    assert env["raw_output"] == '{"summary": "cut off'


def test_output_budget_fits_long_documents():
    assert synth.MAX_TOKENS >= 16000


def test_call_with_retry_honours_models_override():
    client = FakeClient([GOOD])
    _, schema, _ = synth.load_template()
    model, body = synth._call_with_retry(client, "p", schema, models=["claude-sonnet-5-5"])
    assert model == "claude-sonnet-5-5"
    assert client.messages.calls[0]["model"] == "claude-sonnet-5-5"
