# Earnings Call Tracker (AI Physical Capital dashboard)

## Objective
For each covered company, compare every new earnings call with the calls before it and show, on the
dashboard (under the company in its layer, e.g. Cooling 2 → VRT → **Earnings calls**):
1. **Results & guidance** — what changed quarter on quarter and year on year; guidance raised /
   maintained / cut / initiated / not repeated; KPIs reported last call but missing now.
2. **Tone** — countable signals over time: hedge and caution words per 1,000 words of management speech
   (prepared remarks vs Q&A), deflected / partly answered analyst questions (quoted), topics that dropped out.
3. **Promise tracker** — every forward-looking commitment with a status: new → reiterated → delayed →
   delivered → **went silent**. A commitment that vanishes without being delivered is the key output.

Pilot ticker: **VRT**. Adding a ticker = one entry under `tickers` in `earnings_tracker.json`.

## Rules that keep it honest
- **Transcripts come from a licensed transcript API, or from you.** `fetch_earnings_transcripts.py` pulls them
  from Alpha Vantage (default) or FMP into the inbox; you can still hand-drop a PDF/DOCX/text file, which the
  fetcher never overwrites without `--force`. Never scrape transcript sites (Seeking Alpha, Motley Fool, Quartr…).
- **The model never does arithmetic.** It copies numbers and units with a verbatim quote and a turn ref
  (`2026Q2:S14`). Python converts units and computes every change, midpoint and verdict.
- **Every quote is checked**: it must appear in the cited turn, and the number must appear in the quote.
  Failures stay visible with an "unverified" badge and in the panel's warnings.
- **Matching is two-stage**: hybrid retrieval (BM25 + local embeddings, RRF — `_ai_capital_retrieval.Index`)
  picks up to 3 candidate records; one Claude call per quarter judges "same project?" with a confidence.
  ≥ 0.80 merges; 0.50–0.80 is **flagged for your review** (not merged); < 0.50 is a new record.

## Inputs
- Transcripts: `data/ai_capital/earnings/<TICKER>/inbox/<TICKER>_<YYYY>Q<N>.<pdf|docx|txt|md>`
  e.g. `VRT_2026Q2.pdf`. Quarter = the company's fiscal quarter being reported (Vertiv's = calendar).
- `workflows/ai-physical-capital/earnings_tracker.json` — tickers (+ optional `management` names if speaker
  roles come out wrong, `kpi_hints`), hedge/caution lexicons, topic keyword lists, thresholds, models,
  planning prices for cost estimates.
- `earnings_extract_prompt.md` / `earnings_extract_schema.json` — the per-transcript extraction.
- `earnings_match_prompt.md` / `earnings_match_schema.json` — the same-project judgment.
- `.env` → `ANTHROPIC_API_KEY`; `ALPHAVANTAGE_API_KEY` (free tier ≈ 25 requests/day — one per quarter) or
  `FMP_API_KEY` for the transcript fetch. `PY=/opt/anaconda3/envs/ai-capital/bin/python`, run from the repo root.

## Steps (each new quarter, or the backfill)
1. `$PY tools/fetch_earnings_transcripts.py --ticker VRT --quarters 2026Q1,2026Q2,2026Q3` — **free** (API quota only).
   Writes `inbox/VRT_<Q>.md` per quarter, plus into `sources/` a provenance sidecar and the company's own earnings
   release (8-K Item 2.02 Ex-99.1, from SEC EDGAR — no key). Releases are linked on the panel as primary sources;
   they are not sent to the model. Alternative: save the transcript into the inbox yourself with the right name.
2. `$PY tools/earnings_tracker.py ingest --ticker VRT` — **free**. Parses (Docling for PDF/DOCX), splits into
   speaker turns S1..Sn, prepared remarks vs Q&A, analyst questions Q1..Qn. Check the turn/question counts
   it prints; `status` shows them again.
3. `$PY tools/earnings_tracker.py run --ticker VRT --dry-run` — **free**. Calls planned + cost estimate.
4. **Confirm with the user**, then `$PY tools/earnings_tracker.py run --ticker VRT --yes` — **paid**:
   one extraction call per new transcript, then one matching call per quarter that has new commitments and
   earlier open records. Quarters are processed oldest first (matching depends on earlier quarters).
5. `$PY tools/earnings_tracker.py review --ticker VRT` — free. Lists low-confidence matches; decide each with
   `--merge 2026Q2:C3` (same project) or `--separate 2026Q2:C3`; `--clear KEY` undoes.
   To link a commitment the model did *not* propose (it scored "different"), name the record:
   `--merge 2026Q2:C5=VRT-2026Q1-C2`. Shown as your link, not a model confidence.
6. `$PY tools/generate_ai_capital_dashboard.py` → Cooling 2 → VRT → Earnings calls (indented under the VRT row).

Cost (planning figures, Sonnet 5.5 at $3/$15 per M tokens): a ~10k-word transcript is ~16k input +
~6k output tokens ≈ **$0.14** per extraction; a matching call ≈ **$0.03**. A 6-quarter backfill ≈ **$1**.
Check current pricing; `--dry-run` uses the figures in `earnings_tracker.json`.

## Storage (`data/ai_capital/earnings/<TICKER>/`, gitignored)
| File | What |
|---|---|
| `inbox/` | your transcripts |
| `quarters/<Q>/transcript.json` | turns, roles, sections, Q&A pairs, source file sha256 |
| `quarters/<Q>/extraction.json` | envelope (status, model, template_version, warnings) + metrics, KPIs, guidance, commitments, Q&A grades |
| `quarters/<Q>/matches.json` | candidates shown to the model + its decisions (fingerprinted; redone only when inputs change) |
| `reviews.json` | your merge/separate decisions |

Commitment records, diffs and tone are **recomputed** from these files on every run and dashboard build,
so nothing derived goes stale. Re-running `extract` on an unchanged transcript costs nothing (skipped);
`--force` rebuilds (paid) — e.g. after editing the prompt.

## Page layout

The earnings page mirrors the stock page's fundamental-analysis blocks (2026-11-27): numbered blocks
1 Results vs prior quarter (table grouped Headline · By region · Other) · 2 Guidance · 3 Tone & Q&A ·
4 Promise tracker · 5 Data & sources (pipeline status, sources, warnings). Each block has a one-line read computed
by fixed rules (`_results_read`, `_guidance_read`, `_tone_read`, `_promise_read` in the generator), tiles sized to
their count (`_fa_stats(..., fit=True)`), and hover definitions (`FA_TIPS` keys `e_*`). Heading ids are `ea-N`.

## Next earnings call
`fetch_ai_capital_data.py` stores `next_earnings` per ticker in `.tmp/ai_capital_stock_data_<DATE>.json`; the
stock page and the Earnings calls panel show it. Yahoo's next date is labelled **estimated**. For tracker tickers it
becomes **confirmed** (linked) once the company files an 8-K after its latest results whose Ex-99.1 "Announces Date
of … Quarter" results — Vertiv usually does this in late January for its February call. A failed lookup shows
"date unavailable".

## Status rules
| Status | When |
|---|---|
| new | first mention |
| reiterated | matched again, same or earlier target |
| delayed | matched with a later target quarter, or management says it slipped |
| delivered | management says it is done / launched / closed |
| went silent | not mentioned on the latest call and not delivered ("overdue" if its target quarter has passed) |
A record proposed as the match for a commitment awaiting review is not marked silent until you decide.

Guidance: same metric + period vs the most recent earlier call that guided it. Midpoint change > +0.5% raised,
< −0.5% cut, else maintained (noting narrowed/widened). Guided last call, absent now, period not over → not repeated.
Topics: dropped = ≥2 mentions in ≥2 of the prior 3 calls and 0 now (keywords in the config).

## Edge cases

- **Analyst sign-offs are not questions.** The segmenter makes every analyst turn a Q&A pair, so closing lines like
  "Got it. Thank you." were graded as *deflected* (VRT 2026Q3 showed 6 false deflections). `_earnings_analysis.tone`
  now drops any analyst turn with no "?" and ≤ 25 words (`is_closing_remark`) from the question count and the
  deflected / partial tallies; the page notes "N sign-offs not counted". Stored extractions are untouched — no re-run.
| Situation | Behaviour |
|---|---|
| File not named `<TICKER>_<YYYY>Q<N>.<ext>` | Skipped; `status`/`ingest` print why |
| Transcript API key missing | That quarter prints `FAILED — <KEY> not set`; releases still fetched; nothing written to the inbox |
| Alpha Vantage "spreading out your free API requests (1 request per second)" | Burst limit, not the daily quota. The fetcher now pauses 2s between quarters (`AV_PAUSE_S`); re-run the failed quarters |
| Second dashboard (e.g. laser chips) | `--config workflows/laser-chips/earnings_tracker.json` on `fetch_earnings_transcripts.py` and `earnings_tracker.py`; `--symbol` fetches under a different provider symbol |
| Non-USD reporter | Set `reporting_currency` on the ticker; the model uses `LCY_*` units, Python normalises to `LCY_m` |
| API rate limit / premium-only reply | Alpha Vantage answers HTTP 200 with an `Information`/`Note` body — reported as the error; retry tomorrow or use `--provider fmp` |
| Call not yet covered by the provider | `empty transcript` — providers lag the call by hours to a day; re-run later |
| No Item 2.02 8-K after the quarter end | Release `unavailable`; the transcript is unaffected |
| API transcript misspells a name (speech-to-text) | e.g. VRT's ThermoKey came through as "Thermal Key" (Q1) and "Thermo King" (Q2), so matching scored them different and Q1 went silent. Check the company's release in `sources/`, then link with `review --merge <Q>:<C>=<RECORD_ID>` (free) |
| "went silent" on something that happened | The tracker only knows what was said on calls — e.g. VRT's May 2026 investor conference took place but wasn't mentioned on the Q2 call. Read silent records as "not restated", then check |
| Scanned PDF / no text | Transcript `failed` with the reason; convert to text and re-drop |
| No speaker names detected | One "unknown" turn; tone on the whole text; Q&A not separated (warning) |
| Analyst/management mislabelled | Add the executives to `tickers.<T>.management` and re-run `ingest --force` (free) |
| Only one quarter loaded | Panel shows the extraction with "no prior quarter to compare" |
| Prior quarter missing (gap) | QoQ shows "<quarter> not loaded" instead of comparing to an older call |
| `ANTHROPIC_API_KEY` missing | Extraction saved as `pending`; nothing else breaks |
| Output not matching schema | One repair turn, then `failed` with raw output kept |
| Model picks a record that wasn't a candidate | Ignored (treated as no match) with a warning |

## Verification
- `$PY -m pytest tests/test_earnings_transcript.py tests/test_earnings_analysis.py tests/test_earnings_tracker.py -q`
- `$PY tools/earnings_tracker.py status --ticker VRT` — every quarter: transcript ok, N turns, M questions.
- `jq '.segments | group_by(.role) | map({role: .[0].role, n: length})' data/ai_capital/earnings/VRT/quarters/<Q>/transcript.json`
  — operator/management/analyst all present; `jq '.qa_pairs | length'` ≈ number of analysts called.
- `jq '.status, (.warnings | length), [.extraction.metrics[] | select(.verified == false) | .label]' data/ai_capital/earnings/VRT/quarters/<Q>/extraction.json`
  — ok, few warnings, and spot-check any unverified label against the transcript.
- `$PY tools/earnings_tracker.py review --ticker VRT` — no unexpected pending matches.
- Browser: Cooling 2 → VRT → Earnings calls — results table shows the prior quarter, guidance verdicts match what you heard,
  tone chart has one point per call, went-silent commitments listed first, every chip names the speaker and turn.
