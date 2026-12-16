# Vertiv (VRT): earnings tracker, Q1–Q3 2026

| File | What it is |
|---|---|
| `2026Qn/extraction.json` | The structured read of each call: metrics, KPIs, guidance, commitments (C1…) and a verdict on every analyst question. Each item has a verbatim quote and a speaker-turn reference (`2026Q3:S14`), and `verified` records whether the quote check passed. |
| `2026Qn/matches.json` | For each new commitment: the earlier promises found by embedding search, and the model's judgement on whether it is the same project, with a confidence score. |
| `reviews.json` | Human decisions on the uncertain matches (0.5–0.8 confidence). These are reapplied on every rebuild. |
| `report.json` | The cross-quarter comparison: QoQ and YoY changes, guidance verdicts, the promise ledger, tone by quarter, dropped topics. Rebuilt for free from the files above. |

The full transcripts are licensed and not included. The `evidence` catalogue in `report.json`
names each speaker turn, but the text of the call stays private.
