"""Deeper Yahoo fundamentals for the per-stock analysis blocks (free; no API key).

Fetches, per ticker:
  * annual statement lines (up to ~5 fiscal years), the latest trailing-twelve-month (TTM) value, and the
    last ~5 quarters of revenue / gross profit / operating income (margin trend)
    from Yahoo's fundamentals-timeseries endpoint;
  * a snapshot from quoteSummary (financialData + defaultKeyStatistics: cash, debt, EBITDA, EV, targets);
  * consensus EPS trend and revision counts (earningsTrend);
  * recent analyst rating / price-target changes (upgradeDowngradeHistory).

Degrades, never raises: a failure returns {"fetch_success": False, "error": "..."}.
Computation lives in _stock_analysis.py; this module only fetches and reshapes.
"""
import time
from datetime import datetime, timezone

import fetch_stock_data

ANNUAL_TYPES = (
    "TotalRevenue", "GrossProfit", "OperatingIncome", "EBIT", "EBITDA", "NetIncome", "TaxRateForCalcs", "InterestExpense",
    "OperatingCashFlow", "CapitalExpenditure", "FreeCashFlow", "StockBasedCompensation",
    "PurchaseOfBusiness", "IssuanceOfDebt", "RepaymentOfDebt", "RepurchaseOfCapitalStock",
    "IssuanceOfCapitalStock", "InvestedCapital", "TotalDebt", "CurrentDebt", "CashAndCashEquivalents",
    "OrdinarySharesNumber", "DilutedAverageShares",
)
TTM_TYPES = ("TotalRevenue", "GrossProfit", "OperatingIncome", "EBIT", "EBITDA", "NetIncome", "OperatingCashFlow", "FreeCashFlow")
QUARTERLY_TYPES = ("TotalRevenue", "GrossProfit", "OperatingIncome")  # margin trend; Yahoo serves ~5 quarters
# Since about 2026-12-09 Yahoo returns TotalRevenue and EBITDA empty, with the same figures under these names.
# They are requested too, and used only where the primary line is empty.
FALLBACKS = {"TotalRevenue": "OperatingRevenue", "EBITDA": "NormalizedEBITDA"}
SNAPSHOT_KEYS = (
    "totalCash", "totalDebt", "ebitda", "freeCashflow", "operatingCashflow", "currentRatio", "quickRatio",
    "grossMargins", "operatingMargins", "returnOnEquity", "targetMeanPrice", "targetLowPrice",
    "targetHighPrice", "numberOfAnalystOpinions", "recommendationKey", "revenueGrowth", "earningsGrowth",
)
KEYSTAT_KEYS = ("enterpriseValue", "sharesOutstanding", "enterpriseToEbitda")
RATING_LOOKBACK_DAYS = 120
# Quote currencies Yahoo gives in minor units (pence, cents): {code: (major code, divisor)}.
MINOR_UNITS = {"GBp": ("GBP", 100), "GBX": ("GBP", 100), "ZAc": ("ZAR", 100), "ILA": ("ILS", 100)}
MAX_RATING_CHANGES = 25


def _series(item, kind):
    """[[asOfDate, value], ...] sorted by date, skipping Yahoo's null placeholders."""
    t = item["meta"]["type"][0]
    pts = [(x["asOfDate"], (x.get("reportedValue") or {}).get("raw")) for x in (item.get(t) or []) if x]
    return sorted([[d, v] for d, v in pts if v is not None])


def parse_timeseries(payload):
    """(annual, ttm, quarterly). annual/quarterly: {Key: [[date, v], ...]}; ttm: {Key: [date, v]} (latest window)."""
    annual, ttm, quarterly = {}, {}, {}
    for item in (payload.get("timeseries") or {}).get("result") or []:
        t = (item.get("meta") or {}).get("type", [""])[0]
        if t.startswith("annual"):
            annual[t[len("annual"):]] = _series(item, "annual")
        elif t.startswith("quarterly"):
            quarterly[t[len("quarterly"):]] = _series(item, "quarterly")
        elif t.startswith("trailing"):
            s = _series(item, "trailing")
            if s:
                ttm[t[len("trailing"):]] = s[-1]  # latest TTM window only
    return annual, ttm, quarterly


def apply_fallbacks(annual, ttm, quarterly):
    """Fill an empty primary line from its renamed twin (FALLBACKS); the twins themselves are dropped."""
    for part in (annual, ttm, quarterly):
        for primary, twin in FALLBACKS.items():
            if not part.get(primary) and part.get(twin):
                part[primary] = part[twin]
            part.pop(twin, None)
    return annual, ttm, quarterly


def parse_summary(res, now=None):
    raw = fetch_stock_data._raw
    fd = res.get("financialData") or {}
    ks = res.get("defaultKeyStatistics") or {}
    snapshot = {k: raw(fd.get(k)) for k in SNAPSHOT_KEYS}
    snapshot.update({k: raw(ks.get(k)) for k in KEYSTAT_KEYS})

    estimates = []
    for t in (res.get("earningsTrend") or {}).get("trend") or []:
        if t.get("period") not in ("0q", "+1q", "0y", "+1y"):
            continue
        tr, rv = t.get("epsTrend") or {}, t.get("epsRevisions") or {}
        estimates.append({
            "period": t["period"], "end_date": raw(t.get("endDate")), "growth": raw(t.get("growth")),
            "current": raw(tr.get("current")), "d7": raw(tr.get("7daysAgo")), "d30": raw(tr.get("30daysAgo")),
            "d90": raw(tr.get("90daysAgo")),
            "up_7d": raw(rv.get("upLast7days")), "down_7d": raw(rv.get("downLast7Days")),
            "up_30d": raw(rv.get("upLast30days")), "down_30d": raw(rv.get("downLast30days")),
        })

    now = now or time.time()
    changes = []
    for h in (res.get("upgradeDowngradeHistory") or {}).get("history") or []:
        ts = h.get("epochGradeDate")
        if not ts or now - ts > RATING_LOOKBACK_DAYS * 86400:
            continue
        changes.append({
            "date": datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat(),
            "firm": h.get("firm"), "action": h.get("action"),
            "from_grade": h.get("fromGrade") or None, "to_grade": h.get("toGrade") or None,
            "target": h.get("currentPriceTarget"), "prior_target": h.get("priorPriceTarget"),
        })
    changes.sort(key=lambda c: c["date"], reverse=True)
    return snapshot, estimates, changes[:MAX_RATING_CHANGES]


def major_currency(code):
    return MINOR_UNITS.get(code, (code, 1))[0] if code else None


def fx_rate(session, base, quote):
    """Units of `quote` per 1 `base` from Yahoo's FX chart (e.g. CHF→USD), or None."""
    if not base or not quote or base == quote:
        return 1.0 if base and base == quote else None
    r = session.get(f"{fetch_stock_data._YAHOO_QUERY}/v8/finance/chart/{base}{quote}=X",
                    params={"range": "5d", "interval": "1d"}, timeout=30).json()
    meta = (((r.get("chart") or {}).get("result") or [{}])[0] or {}).get("meta") or {}
    return meta.get("regularMarketPrice")


def fetch_fundamentals(symbol, session_factory=None, now=None):
    try:
        session, crumb = (session_factory or fetch_stock_data._get_yahoo_session)()
        q = fetch_stock_data._YAHOO_QUERY
        now = now or time.time()
        alt = tuple(FALLBACKS.values())
        types = ",".join([f"annual{t}" for t in ANNUAL_TYPES + alt] + [f"trailing{t}" for t in TTM_TYPES + alt]
                         + [f"quarterly{t}" for t in QUARTERLY_TYPES + ("OperatingRevenue",)])
        ts = session.get(f"{q}/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}",
                         params={"symbol": symbol, "type": types, "period1": int(now) - 6 * 365 * 86400,
                                 "period2": int(now), "crumb": crumb}, timeout=30).json()
        annual, ttm, quarterly = apply_fallbacks(*parse_timeseries(ts))
        qs = session.get(f"{q}/v10/finance/quoteSummary/{symbol}",
                         params={"modules": "price,financialData,defaultKeyStatistics,earningsTrend,upgradeDowngradeHistory",
                                 "crumb": crumb}, timeout=30).json()
        res = ((qs.get("quoteSummary") or {}).get("result") or [{}])[0] or {}
        snapshot, estimates, changes = parse_summary(res, now)
        # Price and accounts can be in different currencies (TSM: USD ADR vs TWD accounts; ABB: CHF vs USD).
        # Market cap is in the quote's major unit (GBp prices still give a GBP market cap).
        pc = major_currency((res.get("price") or {}).get("currency"))
        fc = (res.get("financialData") or {}).get("financialCurrency")
        snapshot.update({"price_currency": pc, "financial_currency": fc})
        try:
            snapshot["fx_to_financial"] = fx_rate(session, pc, fc)
        except Exception:  # no rate → valuation drops the cross-currency ratios rather than show wrong ones
            snapshot["fx_to_financial"] = None
    except Exception as exc:  # degrade: the stock page says "unavailable" rather than the run aborting
        return {"fetch_success": False, "error": f"{type(exc).__name__}: {exc}"}
    if not annual and not any(v is not None for v in snapshot.values()):
        return {"fetch_success": False, "error": "Yahoo returned no fundamentals"}
    return {"fetch_success": True, "error": None, "annual": annual, "ttm": ttm, "quarterly": quarterly, "snapshot": snapshot,
            "estimates": estimates, "rating_changes": changes}
