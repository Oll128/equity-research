# Equity Research — AI Data-Centre Cooling

Bottom-up equity research on the listed thermal-management supply chain serving AI data centres:
direct-to-chip cold plates, coolant distribution units (CDUs), facility-level heat rejection and
immersion cooling.

**[Research report →](https://oll128.github.io/equity-research/)** (`docs/index.html`; prices
refreshed daily, fundamentals weekly)

## Scope and coverage

- **Industry structure.** The value chain is segmented into four layers along the heat path:
  1. chip-level cold plates and manifolds;
  2. rack- and row-level CDUs;
  3. facility heat rejection;
  4. immersion.

  Competitive positioning is assessed for the listed participants in each layer.
- **Coverage universe.** Twelve companies:
  - **US:** Vertiv (VRT), AAON (AAON), Trane Technologies (TT), Carrier Global (CARR), Johnson
    Controls (JCI), Eaton (ETN), nVent Electric (NVT).
  - **Europe:** Schneider Electric (SU.PA).
  - **Japan:** Daikin Industries (6367.T).
  - **Taiwan:** Delta Electronics (2308.TW), Asia Vital Components (3017.TW), Auras Technology
    (3324.TWO).
- **Analytical framework.** Each company is assessed on six pillars, in order of weight:
  1. return on invested capital and its durability;
  2. free-cash-flow conversion;
  3. revenue growth and how it is funded;
  4. balance-sheet strength and refinancing risk;
  5. valuation relative to market-implied expectations (reverse DCF);
  6. earnings-estimate revisions.

  Each company page also includes:
  - margin analysis;
  - benchmarking against named listed competitors;
  - for SEC registrants, the debt-maturity profile from 10-K XBRL data.
- **Earnings call monitoring.** Reported results, guidance revisions and management commitments,
  tracked quarter on quarter. Delivery is assessed against prior statements (see below).
- **Sector outlook.** A sourced synthesis of third-party industry research: market size, growth
  forecasts, and where the research agrees and disagrees. Findings are cross-checked against current
  news flow.

All figures are referenced to their primary source.

---

## Earnings call tracker

Most transcript tools pull numbers out of a single call. This one is built to **compare calls**:
it tracks what management said they would do, and checks each later quarter to see whether they did it.

```
transcript ──► numbered speaker turns (2026Q3:S14) and numbered analyst questions
          ──► LLM extraction into a strict JSON schema   ← the only paid step per quarter
          ──► quote verification: each quote must appear in the turn it cites,
              and each number must appear in its quote
          ──► quarter-on-quarter comparison in plain Python (free, deterministic)
```

**What it compares across quarters** (`tools/_earnings_analysis.py`):

| | |
|---|---|
| **Reported numbers** | QoQ and YoY for every metric and KPI. Margins and other percentages move in percentage points, amounts in %. Units are normalised before comparing ($2.3bn vs $2,300m), and anything that can't be compared says why. |
| **Missing KPIs** | Numbers management reported last call but left out this time. |
| **Guidance** | Matched on metric + period against the last call that guided the same thing. Marked *raised* or *cut* if the midpoint moves by more than ±0.5%, otherwise *maintained* (*narrowed* or *widened* if the range changed). Also *initiated*, and *not repeated*: quietly dropped before its period ended. |
| **Promises** | Each project-level commitment becomes a record. Later mentions are linked to it by an embedding search followed by an LLM judgement. Matches at 0.8 confidence or above link automatically, and those between 0.5 and 0.8 go to a human review queue. Status: *reiterated*, *delayed* (including when the target date quietly slips), *delivered*, *went silent*, *overdue*. |
| **Tone** | Hedging and caution words per 1,000 management words, split between prepared remarks and Q&A. Counts deflected and partial answers, each with the quote. |
| **Dropped topics** | A theme discussed on at least 2 of the previous 3 calls that gets no mention on the latest call. |

Thresholds, topic lists and word lists live in config
(`workflows/ai-physical-capital/earnings_tracker.json`), not in code.

![Vertiv earnings tracker: Q3 2026 results against Q2, and guidance verdicts](examples/earnings-tracker/VRT/tracker.png)

**Worked example:** [`examples/earnings-tracker/VRT/`](examples/earnings-tracker/VRT/) holds Vertiv
Q1–Q3 2026:

- the structured extraction for each quarter;
- the commitment matches and the human review decisions;
- the full comparison report (`report.json`).

Full transcripts are licensed and are not included. Only short cited quotes appear.

**Design files:**

- [`earnings_extract_prompt.md`](workflows/ai-physical-capital/earnings_extract_prompt.md) and
  [`earnings_extract_schema.json`](workflows/ai-physical-capital/earnings_extract_schema.json):
  extraction.
- [`earnings_call_tracker.md`](workflows/ai-physical-capital/earnings_call_tracker.md): the
  operating procedure.
- `tests/test_earnings_*.py`: the tests.

---

## How it's built

The project separates **workflows** (plain-language operating procedures in `workflows/`) from
**tools** (deterministic Python in `tools/`). A language model is used only for the reading steps:
extracting from transcripts, matching commitments, and synthesising research. Every number
it returns is checked by code, and all arithmetic and comparison is done in Python.

```
docs/index.html        the published page (generated, then copied here)
tools/                 Python: data fetchers, earnings tracker, analysis, page generator
workflows/             operating procedures, LLM prompts and JSON schemas
examples/              worked earnings-tracker output (VRT)
tests/                 pytest suite (runs offline)
```

**Key entry points:**

- `tools/generate_ai_capital_dashboard.py --public` renders the page.
- `tools/earnings_tracker.py {status,ingest,extract,match,review,report} --ticker VRT` runs the
  tracker. `extract` and `match` are paid calls: `--dry-run` prints the cost estimate, and `--yes`
  is required to run them.
- `tools/refresh_cooling_prices.py` refreshes the daily prices.
- `tools/run_cooling_weekly.py` runs the weekly refresh.

**Setup** (Python 3.11):

```bash
pip install -r requirements.txt          # core: tracker, page, tests
pip install -r requirements-rag.txt      # optional: PDF ingestion + local embeddings
cp .env.example .env                     # add your own keys
python -m pytest tests -q
```

The full pipeline also reads local data in `data/ai_capital/`: transcripts, research papers and
price snapshots. That data isn't published because most of it is licensed. The tests run without it.

Built with [Claude Code](https://claude.com/claude-code) as a coding assistant. The research
design, the choice of what to measure and the review of every output are my own.
