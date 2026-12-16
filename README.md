# Equity Research — AI Data-Centre Cooling

[![tests](https://github.com/Oll128/equity-research/actions/workflows/tests.yml/badge.svg)](https://github.com/Oll128/equity-research/actions/workflows/tests.yml)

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
  tracked quarter on quarter for Vertiv and AAON. Delivery is assessed against prior statements
  (see below).
- **Sector outlook.** A sourced synthesis of third-party industry research: market size, growth
  forecasts, and where the research agrees and disagrees. Findings are cross-checked against current
  news flow.

All figures are referenced to their primary source.

---

## Earnings call tracker

### Purpose

Conventional transcript tools summarise a single call in isolation. This tracker is designed for
**longitudinal comparison**. It records what management reports, guides to and commits to on each
call. Each later quarter is then tested against those statements, so revisions, slippage and
omissions are surfaced systematically rather than left to recall.

### Coverage

Trackers are currently maintained for **Vertiv (VRT)** and **AAON (AAON)**:
- Vertiv, the largest listed specialist in data-centre power and thermal infrastructure;
- AAON, a US HVAC manufacturer with a fast-growing data-centre cooling business.

Together they pair a large-cap specialist with a smaller industrial whose growth increasingly depends
on data-centre demand.

The pipeline is ticker-agnostic and can be extended to any company in the universe. Adding a name
requires no code changes, only:

- a configuration entry: company name, fiscal year-end month, management names and company-specific
  KPI hints;
- the call transcripts.

Each additional company-quarter incurs one model extraction call, which is cost-estimated before it
runs.

### Process

```
transcript ──► segmentation into numbered speaker turns (2026Q3:S14) and analyst questions
          ──► LLM extraction into a strict JSON schema       ← sole model-dependent step per quarter
          ──► quote verification: every quote must appear in the turn it cites,
              and every figure must appear in its quote
          ──► cross-quarter analysis in deterministic Python
```

### Signals monitored (`tools/_earnings_analysis.py`)

| Signal | Methodology |
|---|---|
| **Reported results** | QoQ and YoY change for every metric and company-specific KPI. Ratios and margins are compared in percentage points, absolute values in per cent. Units are normalised before comparison ($2.3bn vs $2,300m), and any figure that cannot be compared is flagged with the reason. |
| **Disclosure gaps** | KPIs reported on the prior call and omitted from the current one. |
| **Guidance revisions** | Matched on metric and period against the most recent call that guided the same item. A move in the midpoint of more than ±0.5% is classified *raised* or *cut*; a smaller move is *maintained*, with *narrowed* or *widened* noted if the range changed. Also *initiated*, and *not repeated*, meaning guidance withdrawn without comment before its period ended. |
| **Management commitments** | Each project-level commitment is recorded and tracked to resolution. Later references are linked to it by an embedding search and then a model judgement. Links at confidence ≥0.8 are applied automatically; links between 0.5 and 0.8 go to analyst review. Status: *reiterated*, *delayed* (including an unannounced slip in the target date), *delivered*, *went silent* or *overdue*. |
| **Tone and candour** | Hedging and cautionary language per 1,000 words of management speech, measured separately for prepared remarks and Q&A. Deflected and partially answered analyst questions are counted and cited. |
| **Topic attrition** | A theme discussed on at least two of the previous three calls and absent from the latest one. |

All thresholds, topic definitions and lexicons are set in configuration
(`workflows/ai-physical-capital/earnings_tracker.json`), not in code.

![Vertiv earnings tracker: Q3 2026 results against Q2, and guidance revisions](examples/earnings-tracker/VRT/tracker.png)

### Worked example: Vertiv (VRT), Q1–Q3 2026

[`examples/earnings-tracker/VRT/`](examples/earnings-tracker/VRT/) contains:

- the structured extraction for each quarter;
- commitment linkages, and the analyst decisions on uncertain links;
- the full cross-quarter report (`report.json`).

Transcripts are licensed and are not reproduced; only short cited excerpts appear.

### Specification

- [`earnings_extract_prompt.md`](workflows/ai-physical-capital/earnings_extract_prompt.md) and
  [`earnings_extract_schema.json`](workflows/ai-physical-capital/earnings_extract_schema.json):
  the extraction specification.
- [`earnings_call_tracker.md`](workflows/ai-physical-capital/earnings_call_tracker.md): the
  operating procedure.
- `tests/test_earnings_*.py`: the test coverage.

---

## Methodology and controls

The research process is governed by written operating procedures (`workflows/`) and executed by
deterministic Python (`tools/`).

- **Use of language models.** A model is used only for reading: extracting from transcripts,
  linking commitments across quarters, and synthesising third-party research. It does not
  calculate. Every figure it returns is checked against the source text, and all arithmetic,
  comparison and scoring is done in code.
- **Fixed rules.** The one-line assessments on each page come from fixed thresholds (for example, a
  10% ROIC hurdle and a 9% discount rate in the reverse DCF), not discretionary judgement.
- **Traceability.** Every figure on the report links back to its source document.
- **Graceful failure.** When an input is unavailable, the report says so rather than estimating.

### Data sources

| Data | Source |
|---|---|
| US financial statements and debt maturities | SEC EDGAR (10-K and 10-Q, XBRL) |
| Non-US financial statements, prices, consensus estimates | Yahoo Finance |
| Management commentary | Earnings call transcripts (licensed) |
| Market size and growth | Third-party industry and broker research, cited individually |
| News cross-check | NewsAPI |

### Repository structure

```
docs/index.html        published research report (regenerated daily)
tools/                 data acquisition, earnings tracker, analytics, report generator
workflows/             operating procedures, model prompts and JSON schemas
examples/              worked earnings-tracker output (VRT)
tests/                 pytest suite (runs offline)
```

### Principal entry points

- `tools/generate_ai_capital_dashboard.py --public` renders the report.
- `tools/earnings_tracker.py {status,ingest,extract,match,review,report} --ticker VRT` runs the
  earnings tracker. The model-dependent steps (`extract`, `match`) print a cost estimate with
  `--dry-run` and will only run with explicit confirmation (`--yes`).
- `tools/refresh_cooling_prices.py` runs the daily market-data refresh and publishes the report.
- `tools/run_cooling_weekly.py` runs the weekly refresh of fundamentals and outlook.

### Reproduction (Python 3.11)

```bash
pip install -r requirements.txt          # core: tracker, report, tests
pip install -r requirements-rag.txt      # optional: document ingestion and local embeddings
cp .env.example .env                     # supply your own API keys
python -m pytest tests -q
```

The full pipeline also uses local source data (`data/ai_capital/`): transcripts, research papers
and price snapshots. This data is licensed and is not distributed. The test suite runs without it.

---

Developed with [Claude Code](https://claude.com/claude-code) as a coding assistant. The research
design, the analytical framework and the review of all outputs are the author's own.

*For research and discussion purposes only. Not investment advice.*
