"""As-reported statement lines from SEC EDGAR XBRL "companyfacts" (free, official, no key).

Replaces Yahoo's re-keyed statement lines for US filers in the per-stock analysis. The output uses the
same shape as _fundamentals.fetch_fundamentals ("annual", "ttm", "quarterly", keyed by Yahoo's line names),
so _stock_analysis.py runs unchanged. Lines a company does not tag in standard us-gaap (e.g. Carrier
tags its cost of sales with a custom tag, so gross profit cannot be derived) are simply absent here and
stay on Yahoo; `sources` records which lines came from where.

Definitions (deliberate, and the reason the swap matters):
  * OperatingIncome = as reported (GAAP), used for margins.
  * EBIT = reported operating income + goodwill/intangible impairments added back. Impairments are
    non-cash write-downs of past acquisitions, not the return on today's capital; Carrier's $3.1bn
    Q3 2026 goodwill impairment otherwise turns its ROIC negative. Each add-back is listed in
    `adjustments` so the page can say what was excluded. Yahoo's EBIT (pre-tax income + interest) also
    pulls in non-operating items, which is why it disagrees.
  * EBITDA = EBIT + depreciation & amortisation.
  * FreeCashFlow = operating cash flow − capex.
  * TotalDebt = long-term debt incl. current portion + short-term borrowings/commercial paper (no leases).
  * InvestedCapital = TotalDebt + shareholders' equity.
  * TTM = last fiscal year + current year-to-date − prior year's same year-to-date (the standard way;
    10-Q cash flows are reported year-to-date, not by quarter).
  * Restatements: where a period was reported more than once, the latest filing wins.

Degrades, never raises: failures return {"fetch_success": False, "error": ...}.
"""
from datetime import date

import _edgar

FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
YEARS = 5
QUARTERS = 5

# Base series: line → us-gaap concepts tried in order, per period (companies switch tags over the years).
FLOW = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax"],
    "cost": ["CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"],
    "gross": ["GrossProfit"],
    "op_income": ["OperatingIncomeLoss"],
    "impairment": ["GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss"],
    "net_income": ["NetIncomeLoss"],
    "pretax": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
               "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"],
    "tax": ["IncomeTaxExpenseBenefit"],
    "interest": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense"],
    "dna": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet", "DepreciationAndAmortization"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "sbc": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "acquisitions": ["PaymentsToAcquireBusinessesNetOfCashAcquired"],
    "debt_issued": ["ProceedsFromIssuanceOfLongTermDebt", "ProceedsFromIssuanceOfDebt"],
    "debt_repaid": ["RepaymentsOfLongTermDebt", "RepaymentsOfDebt"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "stock_issued": ["ProceedsFromIssuanceOfCommonStock"],
    "diluted_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}
INSTANT = {
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "ltd_total": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligations", "DebtAndCapitalLeaseObligations"],
    "ltd_noncurrent": ["LongTermDebtNoncurrent"],
    "ltd_current": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "short_borrowings": ["ShortTermBorrowings", "CommercialPaper"],
    "shares_out": ["CommonStockSharesOutstanding"],
}
TTM_LINES = ("TotalRevenue", "GrossProfit", "OperatingIncome", "EBIT", "EBITDA", "NetIncome",
             "OperatingCashFlow", "FreeCashFlow")
QUARTERLY_LINES = ("TotalRevenue", "GrossProfit", "OperatingIncome")


def _days(f):
    return (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days


def _facts(gaap, concepts, unit):
    """{(start|None, end): value} merged across concepts (first concept wins per period; latest filing wins)."""
    out = {}
    for c in concepts:
        best = {}
        for f in ((gaap.get(c) or {}).get("units") or {}).get(unit, []):
            if f.get("form") not in ("10-K", "10-Q", "10-K/A", "10-Q/A"):
                continue
            key = (f.get("start"), f["end"])
            if key not in best or f.get("filed", "") > best[key][0]:
                best[key] = (f.get("filed", ""), f["val"])
        for key, (_filed, val) in best.items():
            out.setdefault(key, val)
    return out


def _annual(series):
    return {e: v for (s, e), v in series.items() if s and 340 <= _days({"start": s, "end": e}) <= 380}


def _near(a, b, tol=10):
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days) <= tol


def _ttm(series):
    """(end, value) for the trailing twelve months ending at the latest reported period, or None."""
    durs = [(s, e, v) for (s, e), v in series.items() if s]
    if not durs:
        return None
    latest = max(e for _s, e, _v in durs)
    at = [(s, e, v) for s, e, v in durs if e == latest]
    full = [v for s, e, v in at if 340 <= _days({"start": s, "end": e}) <= 380]
    if full:
        return latest, full[0]
    ytd_s, _e, ytd = max(at, key=lambda x: _days({"start": x[0], "end": x[1]}))  # longest = year-to-date
    n = _days({"start": ytd_s, "end": latest})
    fy = [(e, v) for e, v in _annual(series).items() if _near(e, ytd_s, 10)]  # year ending as the YTD starts
    prior = [v for s, e, v in durs if _near(e, f"{int(latest[:4]) - 1}{latest[4:]}", 10)
             and abs(_days({"start": s, "end": e}) - n) <= 10]
    if not fy or not prior:
        return None
    return latest, fy[0][1] + ytd - prior[0]


def _quarterly(series):
    """{end: 3-month value}: reported quarters plus Q4 derived as full year − nine months."""
    q = {e: v for (s, e), v in series.items() if s and 80 <= _days({"start": s, "end": e}) <= 100}
    for (s, e), v in series.items():
        if not s or not 340 <= _days({"start": s, "end": e}) <= 380 or e in q:
            continue
        nine = [v9 for (s9, e9), v9 in series.items() if s9 and _near(s9, s, 5)
                and 260 <= _days({"start": s9, "end": e9}) <= 285]
        if nine:
            q[e] = v - nine[0]
    return q


def _instant(series):
    return {e: v for (s, e), v in series.items() if s is None}


def _combine(fn, *dicts):
    """Per-date fn over aligned dicts; a date missing from any input is skipped."""
    keys = set(dicts[0]).intersection(*dicts[1:]) if dicts else set()
    return {k: fn(*(d[k] for d in dicts)) for k in keys}


def _pick(*dicts):
    """Per-date first non-missing value across dicts."""
    out = {}
    for d in dicts:
        for k, v in d.items():
            out.setdefault(k, v)
    return out


def build(companyfacts):
    """(annual, ttm, quarterly, adjustments) in _fundamentals' shape from a companyfacts payload."""
    gaap = (companyfacts.get("facts") or {}).get("us-gaap") or {}
    flow = {k: _facts(gaap, c, "shares" if k == "diluted_shares" else "USD") for k, c in FLOW.items()}
    inst = {k: _instant(_facts(gaap, c, "shares" if k == "shares_out" else "USD")) for k, c in INSTANT.items()}

    # Gross profit: tagged, else revenue − cost of sales. Derived per period across every duration.
    flow["gross"] = _pick(flow["gross"], _combine(lambda r, c: r - c, flow["revenue"], flow["cost"]))
    flow["ebit"] = {k: v + flow["impairment"].get(k, 0) for k, v in flow["op_income"].items()}
    flow["ebitda"] = _combine(lambda o, d: o + d, flow["ebit"], flow["dna"])
    flow["fcf"] = _combine(lambda o, c: o - c, flow["ocf"], flow["capex"])
    debt_lt = _pick(inst["ltd_total"], _combine(lambda n, c: n + c, inst["ltd_noncurrent"], inst["ltd_current"]),
                    inst["ltd_noncurrent"])
    total_debt = {e: v + inst["short_borrowings"].get(e, 0) for e, v in debt_lt.items()}
    current_debt = {e: inst["ltd_current"].get(e, 0) + inst["short_borrowings"].get(e, 0)
                    for e in set(inst["ltd_current"]) | set(inst["short_borrowings"])}

    neg = lambda d: {k: -v for k, v in d.items()}  # Yahoo stores cash outflows as negatives
    annual_flow = {
        "TotalRevenue": flow["revenue"], "GrossProfit": flow["gross"], "OperatingIncome": flow["op_income"],
        "EBIT": flow["ebit"], "EBITDA": flow["ebitda"], "NetIncome": flow["net_income"],
        "InterestExpense": flow["interest"], "OperatingCashFlow": flow["ocf"], "CapitalExpenditure": neg(flow["capex"]),
        "FreeCashFlow": flow["fcf"], "StockBasedCompensation": flow["sbc"], "PurchaseOfBusiness": neg(flow["acquisitions"]),
        "IssuanceOfDebt": flow["debt_issued"], "RepaymentOfDebt": neg(flow["debt_repaid"]),
        "RepurchaseOfCapitalStock": neg(flow["buybacks"]), "IssuanceOfCapitalStock": flow["stock_issued"],
        "DilutedAverageShares": flow["diluted_shares"],
        "TaxRateForCalcs": _combine(lambda t, p: min(max(t / p, 0.0), 0.5) if p > 0 else None, flow["tax"], flow["pretax"]),
    }
    annual = {k: _annual(v) for k, v in annual_flow.items()}
    fy_ends = sorted(set().union(*(a.keys() for a in annual.values())))[-YEARS:]
    year_end = lambda d: {e: v for e, v in d.items() if e in fy_ends}
    annual.update({
        "CashAndCashEquivalents": year_end(inst["cash"]), "TotalDebt": year_end(total_debt),
        "CurrentDebt": year_end(current_debt), "OrdinarySharesNumber": year_end(inst["shares_out"]),
        "InvestedCapital": year_end(_combine(lambda d, q: d + q, total_debt, inst["equity"])),
    })
    annual = {k: [[e, v] for e, v in sorted(d.items()) if e in fy_ends and v is not None]
              for k, d in annual.items()}
    annual = {k: v for k, v in annual.items() if v}

    # TTM only where it ends at the company's latest reported period; a line whose tag lapsed (Carrier's
    # gross profit stops in 2024) must not pass off an old year as trailing twelve months.
    latest = max((e for (_s, e) in flow["revenue"]), default=None)
    ttm = {}
    for k in TTM_LINES:
        t = _ttm(annual_flow[k])
        if t is not None and t[0] == latest:
            ttm[k] = [t[0], t[1]]
    quarterly = {}
    for k in QUARTERLY_LINES:
        q = sorted(_quarterly(annual_flow[k]).items())[-QUARTERS:]
        if q:
            quarterly[k] = [[e, v] for e, v in q]
    # Impairments added back within the TTM window and the annual years shown, for the page note.
    adjustments = [{"period_end": e, "months": 3, "item": "goodwill/intangible impairment", "amount": v}
                   for e, v in sorted(_quarterly(flow["impairment"]).items()) if latest and v and e > _minus_year(latest)]
    adjustments += [{"period_end": e, "months": 12, "item": "goodwill/intangible impairment", "amount": v}
                    for e, v in sorted(_annual(flow["impairment"]).items()) if v and e in fy_ends]
    return annual, ttm, quarterly, adjustments


def _minus_year(d):
    return f"{int(d[:4]) - 1}{d[4:]}"


_CIKS = {}


def _cik(symbol, get=None):
    """Ticker → CIK from SEC's ticker file, downloaded once per run (one fetch covers ~40 tickers)."""
    if get is not None:
        return _edgar.cik_for(symbol, get)
    if not _CIKS:
        for row in _edgar._get(_edgar.TICKERS_URL).json().values():
            _CIKS[row["ticker"].upper()] = int(row["cik_str"])
    if symbol.upper() not in _CIKS:
        raise LookupError(f"{symbol} is not an EDGAR filer")
    return _CIKS[symbol.upper()]


def fetch(symbol, get=None):
    """{"fetch_success", "error", "cik", "annual", "ttm", "quarterly", "adjustments"} from SEC companyfacts."""
    try:
        cik = _cik(symbol, get)
        payload = _edgar._get(FACTS_URL.format(cik=cik), get).json()
        annual, ttm, quarterly, adjustments = build(payload)
    except Exception as exc:  # not a filer, network, odd payload → caller keeps Yahoo
        return {"fetch_success": False, "error": f"{type(exc).__name__}: {exc}"}
    if not annual:
        return {"fetch_success": False, "error": "no us-gaap statement facts (foreign filer?)"}
    return {"fetch_success": True, "error": None, "cik": cik, "annual": annual, "ttm": ttm, "quarterly": quarterly,
            "adjustments": adjustments}


SAME_PERIOD_DAYS = 14  # 52/53-week years: SEC says 2026-06-27 where Yahoo labels the same period 2026-06-30


def _older(sec_end, yahoo_end):
    """True when SEC's latest period is genuinely earlier than Yahoo's, not just the same period dated differently."""
    if not sec_end or not yahoo_end:
        return not sec_end and bool(yahoo_end)
    try:
        from datetime import date
        gap = (date.fromisoformat(yahoo_end[:10]) - date.fromisoformat(sec_end[:10])).days
    except ValueError:
        return sec_end < yahoo_end
    return gap > SAME_PERIOD_DAYS


def overlay(yahoo, sec):
    """Yahoo fundamentals with every line SEC provides replaced by the as-reported value.

    Adds `sources`: {"statements": {line: "SEC" | "Yahoo"}, "sec_cik": ..}. Yahoo-only parts (snapshot,
    estimates, rating changes) are untouched. If Yahoo failed but SEC worked, the statements still come through.
    """
    if not (sec or {}).get("fetch_success"):
        return yahoo
    base = dict(yahoo) if (yahoo or {}).get("fetch_success") else {
        "fetch_success": True, "error": None, "snapshot": {}, "estimates": [], "rating_changes": [],
        "yahoo_error": (yahoo or {}).get("error")}
    src = {}
    latest = lambda v: (v[0] if v and isinstance(v[0], str) else (v[-1][0] if v else ""))  # ttm [d, x] | [[d, x], ..]
    for part in ("annual", "ttm", "quarterly"):
        merged = dict(base.get(part) or {})
        for line, val in sec[part].items():
            if _older(latest(val), latest(merged.get(line))):  # SEC tag lapsed; Yahoo has a later period
                continue
            merged[line] = val
            src[f"{part}:{line}"] = "SEC"
        for line in merged:
            src.setdefault(f"{part}:{line}", "Yahoo")
        base[part] = merged
    base["sources"] = {"statements": src, "sec_cik": sec.get("cik"), "adjustments": sec.get("adjustments") or []}
    return base
