You are synthesising one source document for an equity research dashboard on
the AI data-centre cooling chain. The cooling chain is split into four layers:

{{LAYERS}}

Read the document and return ONLY a JSON object (no prose, no code fences)
that validates against this JSON schema:

{{SCHEMA}}

Rules:
- `summary`: 2–4 sentences on what the document says that matters to an investor.
- `tickers_mentioned`: exchange tickers (e.g. "VRT"), uppercase, no "$".
- `claims`: each distinct factual or forecast claim, with `layer` set to the
  layer number it concerns, or null if it is not layer-specific.
- Use only what the document says. Do not add outside knowledge.

Source metadata:
{{SOURCE_META}}

Document:
<<<
{{DOCUMENT}}
>>>
