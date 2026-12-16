"""Shared fakes for the AI Physical Capital RAG tests — no torch, no docling, no network."""
import hashlib
import json
from types import SimpleNamespace

import numpy as np

DIM = 64


class FakeEmbedder:
    """Deterministic hashed bag-of-words: texts sharing words get similar vectors."""
    model_name = "fake-bow"

    def __init__(self):
        self.calls = []

    def __call__(self, texts, is_query=False):
        self.calls.append((list(texts), is_query))
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in t.lower().split():
                out[i, int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
        return out


def fake_parser(chunks_text, title="Liquid Cooling Outlook 2026", pages=12):
    """Build a parse_with_docling stand-in returning the given chunk texts."""
    calls = []

    def parse(path, ocr=False):
        calls.append((str(path), ocr))
        return {
            "markdown": "# " + title + "\n\n" + "\n\n".join(chunks_text),
            "document": {"name": title},
            "title": title,
            "pages": pages,
            "tables": 2,
            "headings": ["Introduction", "Market outlook"],
            "chunks": [{"text": t, "embed_text": f"Market outlook\n{t}",
                        "heading_path": ["Market outlook"], "pages": [i + 1]}
                       for i, t in enumerate(chunks_text)],
        }
    parse.calls = calls
    return parse


class FakeClient:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        out = self.outputs.pop(0)
        text, stop = out if isinstance(out, tuple) else (out, "end_turn")
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop)


def outlook_json(refs=("P1:c0",), news_ref="N1", extra_ref=None):
    claim = {"text": "Rack densities are rising past 100 kW.", "refs": list(refs) + ([extra_ref] if extra_ref else [])}
    return json.dumps({
        "executive_summary": [claim],
        "market_figures": [{"label": "Thermal growth", "segment": "Thermal", "layer": 0, "measure": "growth_yoy",
                            "value": 40, "unit": "%", "period": "2Q 2026", "is_forecast": False, "refs": list(refs)}],
        "layers": [{"layer": n, "current_state": [claim], "outlook_12_36m": [claim], "drivers": [],
                    "risks": [], "confidence": "medium"} for n in (1, 2, 3, 4)],
        "cross_paper": {"agreements": [claim], "disagreements": [
            {"topic": "CDU share", "positions": [{"ref": refs[0], "claim": "a"}, {"ref": "P9:c9", "claim": "b"}],
             "assessment": "first is newer"}]},
        "news_check": [{"claim": "Vertiv demand strong", "news_ref": news_ref, "verdict": "supports", "note": "n"}],
        "ticker_implications": [{"ticker": "VRT", "layer": 2, "view": "CDU demand tailwind", "refs": list(refs)}],
        "evidence_gaps": ["Immersion adoption data"],
    })
