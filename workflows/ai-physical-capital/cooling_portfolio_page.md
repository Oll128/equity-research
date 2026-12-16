# AI Data-Centre Cooling Dashboard — "Bottom-up Equity Research"

## Objective
Maintain the AI Data-Centre Cooling dashboard: a standalone, read-only piece of bottom-up equity
research on the listed companies that move heat out of AI data centres, from the cold plate on the
chip to the chillers on the roof. It maps the industry structure layer by layer, the competitive
dynamics between named rivals, and each company's unit economics. It was built as a tool to aid
equity research, so it must read as institutional-grade research: no operator notes, no
unfinished-looking sections.

**Build note:** it is rendered by `tools/generate_ai_capital_dashboard.py --public` and shares its
data pipeline (stock data, rivals, earnings trackers, Cooling Outlook) with the AI Physical Capital
dashboard (`workflows/ai-physical-capital/ai_physical_capital_dashboard.md`). Shared code means an
improvement to the cooling layers, stock pages, earnings trackers or outlook appears on both.

## What the page contains
Kept (`PUBLIC_SECTIONS` in `tools/generate_ai_capital_dashboard.py`):
- **About this research** (`build_about_panel`) — opening panel: the industry-structure framing,
  the four layers with name counts, and the six-pillar method with the live thresholds from
  `_stock_analysis.ASSUMPTIONS`. Optional author line via `--byline`.
- **Cooling layers 1–4** and every cooling stock page (six pillars, margins block 1b, rivals,
  debt ladder for SEC filers).
- **Earnings call trackers** for cooling names that have one (currently VRT, AAON).
- **Cooling Outlook** as its own sidebar tab — only if the latest outlook build has
  `status == "ok"`; otherwise the tab is left out rather than shown empty. Static snapshot, no
  Rebuild button.
  - Under the title, a **theme introduction and heat-path map** (`build_theme_map`):
    - one paragraph on why AI racks need liquid cooling, with the rack-density figure cited;
    - layers 1 → 2 → 3 in the order heat travels, with immersion (L4) shown as a bypass. Each layer
      card shows where it sits, what it does, how its listed names compete, ticker chips, live
      medians (revenue CAGR, margin, ROIC) and the evidence-confidence badge;
    - a band of four forces acting across the chain (rack density, thermal spend growth, the build
      pipeline, consolidation), each with a headline figure from `market_figures` and dots marking
      the layers it hits.
    The "how they compete" text is hand-written narrative in `TM_LAYERS` / `TM_THEMES`. Revisit it
    when the universe or the evidence changes materially.
  - Then eight numbered blocks, laid out like the earnings page, each opening with
  a one-line read computed by fixed rules:
  1. **The view in brief**: headline-figure tiles plus the executive summary.
  2. **What changed** (see "Weekly refresh" below):
     - the latest reported quarter against the previous one, for every company (revenue QoQ/YoY,
       operating and gross margin change, two charts) and for any industry figure the research gives
       for two consecutive quarters;
     - the rolling quarter: today against the weekly snapshot from about 13 weeks ago (figures,
       confidence ratings, ROIC, margin, forward P/E), plus a 3-month share-price chart taken from
       each stock's price history.
  3. **Market size & growth**: growth-rate and market-size bar charts (actual vs forecast) and
     pipeline tiles, all from `market_figures`. Every figure's source is in a collapsed table.
  4. **Layer by layer**: a scorecard of medians per layer (revenue CAGR, operating margin, ROIC,
     equal-weight 6M move); a guide to what "evidence confidence" means, which matches the rubric
     in `outlook_prompt.md`; and a now / next / drivers / risks card per layer showing how many
     research sources, headlines and citations sit behind its rating.
  5. **The listed names**: four charts from stock data (growth vs margin scatter, ROIC vs hurdle,
     implied vs delivered growth, 6M move), plus a table of what the research implies for each name.
  6. **Where sources agree and disagree.**
  7. **Checked against the news**: verdict count tiles plus a table.
  8. **Evidence gaps & sources.**

  The market charts need an outlook built with the `market_figures` template (from 2026-12-09
  onward). An older build shows a "no figures extracted yet" note in block 3.

Dropped:
- AI Supply Chain layers and tickers.
- X Analysts Views, Bank Research, Investment Process (third-party text / not public).
- Synthesising Data (feed, Research Assistant, Library).
- All server JS and the local access token — the page makes no calls to `127.0.0.1`.
- Operator review notes (`<p class="unavailable review-note">`) are stripped.
- Empty layers read "Mapped at industry level" instead of "No picks yet" (`PUBLIC_EMPTY_LAYER`).

## Inputs
Same as the private dashboard, for the same date:
- `.tmp/ai_capital_stock_data_<DATE>.json` (from `fetch_ai_capital_data.py`).
- `data/ai_capital/` — outlook builds and earnings tracker data (local, gitignored).
- `tools/ai_capital_universe.json` — cooling layers, tickers, rivals.

## Steps
`PY=/opt/anaconda3/envs/ai-capital/bin/python`, run from the repo root.

1. Refresh data (free): `$PY tools/fetch_ai_capital_data.py`
   - Optional, free: `$PY tools/fetch_cooling_news.py` for cooling headlines (NewsAPI).
2. Optional, **paid — quote cost and confirm with the user first**: rebuild the Cooling Outlook
   (`$PY tools/build_cooling_outlook.py`; check evidence with `--dry-run` first). See the main SOP.
3. Render: `$PY tools/generate_ai_capital_dashboard.py --public [--date YYYY-MM-DD] [--byline "Name"]`
   → `.tmp/cooling_portfolio_<DATE>.html`
4. Open it: `open -a "Google Chrome" .tmp/cooling_portfolio_<DATE>.html`

## Weekly refresh (automated, from 2026-12-09)
The user's choice: free data weekly, the paid Outlook rebuild monthly, with comparisons to the
previous quarter.

- **Runner:** `$PY tools/run_cooling_weekly.py`. Steps:
  1. fetch stock data;
  2. fetch cooling news;
  3. **paid** Outlook rebuild, only if the last successful build is 28 or more days old (about
     $0.30–0.50 a time);
  4. write the snapshot `data/ai_capital/snapshots/cooling_<DATE>.json`;
  5. render both dashboards.
  A failed stock fetch stops the run, so last week's pages stay up. A failed news fetch or rebuild
  is logged and the run carries on, and the last good outlook stays live.
- **Options:** `--rebuild always|never` overrides the monthly rule; `--dry-run` reports what would
  run (including whether it would pay) and runs nothing.
- **Schedule:** `~/Library/LaunchAgents/com.stockanalysis.cooling-weekly.plist` runs it Mondays at
  07:00 in this worktree.
  - If the Mac was asleep, launchd runs the missed slot on wake. If it was switched off, the slot
    is skipped.
  - Log: `.tmp/cooling_weekly.log`.
  - Pause: `launchctl bootout gui/$(id -u)/com.stockanalysis.cooling-weekly`
  - Resume: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.stockanalysis.cooling-weekly.plist`
  - Run now: `launchctl kickstart gui/$(id -u)/com.stockanalysis.cooling-weekly`
- **Snapshots:** each holds per-company price, metrics and last five quarters; per-layer confidence
  and source counts; and the outlook's market figures.
  - The comparison point is the newest snapshot at least 91 days old that covers at least half of
    today's names. Until one exists, it is the oldest snapshot that does, labelled "less than a
    quarter of history so far".
  - `--backfill` (free, one-off) built snapshots from the older `.tmp/ai_capital_stock_data_*`
    files: prices and metrics only, with no outlook. Those from before 2026-12-02 cover only VRT and
    AAON, so they are skipped as comparison points.
- **Industry figures** roll forward at each monthly rebuild. The "What changed" table marks each
  as new, updated (value or period changed) or dropped, against the comparison snapshot.

## Daily price refresh (automated, from 2026-12-16)
- **Runner:** `$PY tools/refresh_cooling_prices.py [--date YYYY-MM-DD] [--no-render]`. Free: it calls
  Yahoo only, about 15 seconds for the 12 cooling names.
  - It builds on the newest full stock file, re-fetches quote and price history for the cooling
    names only, and carries over everything slower-moving: fundamentals, SEC overlay, debt ladder,
    next earnings and rivals.
  - It writes `.tmp/ai_capital_stock_data_<TODAY>.json`, renders
    `.tmp/cooling_portfolio_<TODAY>.html` and copies it to **`.tmp/cooling_portfolio_latest.html`**.
    The latest file is the fixed link to bookmark.
  - **What updates:** last price, 1D, 1M (21 sessions), 3M (63 sessions), 6M (126 sessions), vs
    200-day average, and the Outlook's price-based charts. Moves are measured from the last price
    against the close that many sessions back.
  - **Failures:** a name whose fetch fails keeps its previous prices (`prices_stale` in the JSON). If
    every fetch fails, nothing is written and it exits 1.
  - **Pruning:** daily files (`price_refresh: true`) older than 14 days are deleted. Weekly full
    files are never pruned, including on Mondays, when the 09:00 refresh rewrites that day's 07:00
    file.
- **Schedule:** `~/Library/LaunchAgents/com.stockanalysis.cooling-prices.plist` runs every day at
  09:00.
  - At 09:00 UK time, Taiwan and Japan have closed for the day and the US figure is the previous
    night's close. **Europe (SU.PA) is intraday**, about an hour after the open.
  - Log: `.tmp/cooling_prices.log`.
  - Pause: `launchctl bootout gui/$(id -u)/com.stockanalysis.cooling-prices`
  - Resume: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.stockanalysis.cooling-prices.plist`
  - Run now: `launchctl kickstart gui/$(id -u)/com.stockanalysis.cooling-prices`

## Publishing
- Repo: `Oll128/equity-research`, holding the page (`docs/index.html`, served by GitHub Pages),
  the code, this SOP, the earnings tracker SOP and extraction prompt, and a worked VRT example.
  Licensed data (transcripts, research papers) and `.env` are never published.
- **Do not push to the repo without the user's go-ahead.**
- **Daily publish (approved 2026-12-16):** after the 09:00 price refresh, `refresh_cooling_prices.py` copies
  the page to `~/equity-research/docs/index.html`, commits "Daily price refresh <DATE>" and pushes
  (`publish()`; repo path overridable with env `COOLING_PUBLISH_REPO`; `--no-publish` to skip). Unchanged
  page → no commit. A failed push is logged in the job's log and retried by the next run; it never stops
  the local refresh. Commits use the GitHub noreply address set in that repo's local git config.
- **Live link:** GitHub Pages needs the repo public (free plan):
  `gh repo edit Oll128/equity-research --visibility public --accept-visibility-change-consequences`, then
  enable Pages from `main` / `docs`. The page is then at https://oll128.github.io/equity-research/.

## Edge cases
- No successful outlook build → no Outlook tab (expected; not an error).
- A stock with no price/fundamentals file → that page shows "data unavailable", as on the private
  dashboard. Check this before publishing; a portfolio page should have none.
- Anything added to the private dashboard that is operator-only must be excluded here: either
  keep it out of `PUBLIC_SECTIONS`, gate it on `public`, or mark it `review-note` so it is stripped.

## Verification
- `$PY -m pytest tests/test_cooling_snapshots.py -v`: quarter pairs, choice of comparison point,
  snapshot diff and the monthly rebuild rule.
- `$PY -m pytest tests/test_ai_capital_dashboard.py -k public -v` — no server token or local calls,
  supply chain and third-party sections dropped, cooling coverage kept, opens on About.
- Manual check of the rendered file:
  - `grep -c '127.0.0.1\|__TOKEN__' .tmp/cooling_portfolio_<DATE>.html` → 0
  - `grep -c 'review-note' .tmp/cooling_portfolio_<DATE>.html` → 0
  - `grep -o '<title>[^<]*' .tmp/cooling_portfolio_<DATE>.html` → "AI Data-Centre Cooling — Bottom-up Equity Research"
  - In Chrome: sidebar shows About, cooling layers 1–4 and Outlook only; no "—"-filled stock blocks.
