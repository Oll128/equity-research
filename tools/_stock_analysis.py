"""Six-pillar single-stock analysis, computed from _fundamentals.py output (pure Python, free, no I/O).

Pillars, in the user's rank order:
  1. returns on capital (ROIC) and their durability    4. balance sheet
  2. free cash flow (FCF) and FCF conversion            5. valuation vs expectations (incl. reverse DCF)
  3. growth and how it is funded                         6. estimate revisions and news flow

Each analyse_* returns plain numbers plus a one-line `read` built from fixed thresholds (ASSUMPTIONS),
so the page never states anything the numbers don't show. Missing inputs → None, never an exception.
"""
import math

ASSUMPTIONS = {
    "roic_hurdle": 0.10,          # rough cost-of-capital stand-in for "is ROIC good"
    "default_tax": 0.21,          # used when Yahoo has no tax rate for a year
    "discount_rate": 0.09,        # reverse DCF base case
    "discount_sensitivity": (0.08, 0.10),
    "terminal_growth": 0.03,
    "dcf_years": 10,
    "fcf_conversion_good": 0.90,
    "fcf_conversion_weak": 0.70,
    "sbc_heavy": 0.10,            # SBC above 10% of FCF flags that FCF flatters owners
    "dilution_flag": 0.02,        # share count up >2% over the window
    "margin_move": 0.01,          # a margin change under 1 pp counts as "stable"
}


# ---------- helpers ----------

def _year(d):
    return d[:4] if d else None


def _annual(f, key):
    """{year: value} for one statement line."""
    return {_year(d): v for d, v in ((f or {}).get("annual") or {}).get(key) or [] if v is not None}


def _ttm(f, key):
    pt = ((f or {}).get("ttm") or {}).get(key)
    return pt[1] if pt else None


def _ttm_date(f):
    dates = [v[0] for v in ((f or {}).get("ttm") or {}).values() if v]
    return max(dates) if dates else None


def _div(a, b):
    if a is None or b is None or b == 0:
        return None
    return a / b


def _years(f, *keys):
    ys = set()
    for k in keys:
        ys |= set(_annual(f, k))
    return sorted(ys)


def _cagr(first, last, years):
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return (last / first) ** (1 / years) - 1


def _snap(f, key):
    return ((f or {}).get("snapshot") or {}).get(key)


def available(f):
    return bool(f and f.get("fetch_success"))


# ---------- 1. ROIC ----------

def _tax(rate):
    if rate is None or not (0 <= rate <= 0.5):
        return ASSUMPTIONS["default_tax"]
    return rate


def analyse_roic(f):
    ebit, tax, ic, gp, rev = (_annual(f, k) for k in ("EBIT", "TaxRateForCalcs", "InvestedCapital",
                                                      "GrossProfit", "TotalRevenue"))
    rows, prev_ic = [], None
    for y in _years(f, "EBIT", "InvestedCapital"):
        nopat = None if ebit.get(y) is None else ebit[y] * (1 - _tax(tax.get(y)))
        base = ic.get(y) if prev_ic is None or ic.get(y) is None else (ic[y] + prev_ic) / 2
        rows.append({"year": y, "nopat": nopat, "invested_capital": ic.get(y), "roic": _div(nopat, base),
                     "gross_margin": _div(gp.get(y), rev.get(y))})
        prev_ic = ic.get(y, prev_ic)
    latest_ic = next((r["invested_capital"] for r in reversed(rows) if r["invested_capital"]), None)
    latest_tax = tax[max(tax)] if tax else None
    ttm_ebit = _ttm(f, "EBIT")
    ttm_roic = _div(None if ttm_ebit is None else ttm_ebit * (1 - _tax(latest_tax)), latest_ic)

    with_roic = [r for r in rows if r["roic"] is not None]
    hurdle = ASSUMPTIONS["roic_hurdle"]
    above = sum(1 for r in with_roic if r["roic"] > hurdle)
    # Incremental ROIC: extra NOPAT earned per extra dollar invested over the window — are new projects as good?
    span = [r for r in rows if r["nopat"] is not None and r["invested_capital"]]
    incr = (_div(span[-1]["nopat"] - span[0]["nopat"], span[-1]["invested_capital"] - span[0]["invested_capital"])
            if len(span) >= 2 and span[-1]["invested_capital"] > span[0]["invested_capital"] else None)
    gms = [r["gross_margin"] for r in rows if r["gross_margin"] is not None]
    gm_range = (max(gms) - min(gms)) if len(gms) >= 2 else None

    headline = ttm_roic if ttm_roic is not None else (with_roic[-1]["roic"] if with_roic else None)
    if headline is None:
        read = "ROIC unavailable — Yahoo has no EBIT or invested-capital history for this name."
    else:
        trend = ""
        if len(with_roic) >= 2:
            d = with_roic[-1]["roic"] - with_roic[0]["roic"]
            trend = (" and rising" if d > 0.02 else " and falling" if d < -0.02 else " and steady")
        level = "well above" if headline > 2 * hurdle else "above" if headline > hurdle else "below"
        read = (f"ROIC {headline:.0%}, {level} the {hurdle:.0%} hurdle{trend}; above it in "
                f"{above} of {len(with_roic)} years.")
        if incr is not None:
            read += f" Each new dollar invested earned {incr:.0%}" + (
                " — returns are holding up as the business grows." if incr >= hurdle else
                " — new capital is earning less than the hurdle.")
    return {"rows": rows, "ttm_roic": ttm_roic, "ttm_date": _ttm_date(f), "years_above": above,
            "years": len(with_roic), "incremental_roic": incr, "gross_margin_range": gm_range,
            "hurdle": hurdle, "read": read}


# ---------- 1b. margins (gross + operating) ----------

def _quarterly(f, key):
    return {d: v for d, v in ((f or {}).get("quarterly") or {}).get(key) or [] if v is not None}


def _move(d):
    if d is None:
        return None
    m = ASSUMPTIONS["margin_move"]
    return "expanding" if d > m else "contracting" if d < -m else "stable"


def _pp(d):
    return f"{d * 100:+.1f} pp"


def analyse_margins(f, peers=()):
    """Gross and operating margin: level, trend (annual + last ~5 quarters), the gap between them, and peers.

    peers: [{"ticker", "gross_margin", "operating_margin"}] (Yahoo TTM snapshot) for side-by-side context.
    """
    rev, gp, op = (_annual(f, k) for k in ("TotalRevenue", "GrossProfit", "OperatingIncome"))
    rows = []
    for y in _years(f, "GrossProfit", "OperatingIncome"):
        gm, om = _div(gp.get(y), rev.get(y)), _div(op.get(y), rev.get(y))
        rows.append({"year": y, "revenue": rev.get(y), "gross_margin": gm, "operating_margin": om,
                     "opex_ratio": None if gm is None or om is None else gm - om})

    qr, qg, qo = (_quarterly(f, k) for k in ("TotalRevenue", "GrossProfit", "OperatingIncome"))
    qdates = sorted(set(qg) | set(qo))
    quarters = []
    for i, d in enumerate(qdates):
        gm, om = _div(qg.get(d), qr.get(d)), _div(qo.get(d), qr.get(d))
        prior = quarters[i - 4] if i >= 4 else None  # same quarter a year earlier
        quarters.append({"date": d, "revenue": qr.get(d), "gross_margin": gm, "operating_margin": om,
                         "gm_yoy": None if prior is None or gm is None or prior["gross_margin"] is None
                         else gm - prior["gross_margin"],
                         "om_yoy": None if prior is None or om is None or prior["operating_margin"] is None
                         else om - prior["operating_margin"]})

    ttm_rev = _ttm(f, "TotalRevenue")
    ttm_gm = _div(_ttm(f, "GrossProfit"), ttm_rev)
    ttm_om = _div(_ttm(f, "OperatingIncome"), ttm_rev)

    def change(key):
        pts = [r[key] for r in rows if r[key] is not None]
        return pts[-1] - pts[0] if len(pts) >= 2 else None
    gm_change, om_change = change("gross_margin"), change("operating_margin")
    span = [r for r in rows if r["revenue"] and op.get(r["year"]) is not None]
    incr = (_div(op[span[-1]["year"]] - op[span[0]["year"]], span[-1]["revenue"] - span[0]["revenue"])
            if len(span) >= 2 and span[-1]["revenue"] > span[0]["revenue"] else None)

    gm_now = ttm_gm if ttm_gm is not None else next((r["gross_margin"] for r in reversed(rows)
                                                      if r["gross_margin"] is not None), None)
    om_now = ttm_om if ttm_om is not None else next((r["operating_margin"] for r in reversed(rows)
                                                      if r["operating_margin"] is not None), None)
    first = next((r["year"] for r in rows if r["gross_margin"] is not None), None)
    last_y = next((r["year"] for r in reversed(rows) if r["gross_margin"] is not None), None)
    ttm_tag = " TTM" if ttm_gm is not None else ""
    if gm_now is None and om_now is None:
        read = "Margins unavailable — Yahoo has no gross-profit or operating-income history for this name."
    else:
        parts = []
        if gm_now is not None:
            parts.append(f"Gross margin {gm_now:.1%}{ttm_tag}" + (f" ({_move(gm_change)}, {_pp(gm_change)} FY{first}–FY{last_y})"
                                                         if gm_change is not None else ""))
        if om_now is not None:
            parts.append(f"operating margin {om_now:.1%}" + (f" ({_move(om_change)}, {_pp(om_change)})"
                                                             if om_change is not None else ""))
        read = "; ".join(parts) + "."
        if gm_change is not None and om_change is not None:
            if om_change - gm_change > ASSUMPTIONS["margin_move"]:
                read += (" Operating margin is rising faster than gross margin, so overheads are growing more "
                         "slowly than sales (operating leverage).")
            elif gm_change - om_change > ASSUMPTIONS["margin_move"]:
                read += (" Overheads are growing faster than sales, so operating margin is lagging the "
                         "gross-margin trend.")
        if incr is not None:
            read += f" Each extra dollar of revenue added {incr:.0%} in operating profit."
        last = quarters[-1] if quarters else None
        if last and last["om_yoy"] is not None:
            read += (f" Latest quarter ({last['date'][:7]}): operating margin {last['operating_margin']:.1%}, "
                     f"{_pp(last['om_yoy'])} year on year.")
    return {"rows": rows, "quarters": quarters, "ttm_gross_margin": ttm_gm, "ttm_operating_margin": ttm_om,
            "ttm_opex_ratio": None if ttm_gm is None or ttm_om is None else ttm_gm - ttm_om,
            "ttm_date": _ttm_date(f), "gross_margin_change": gm_change, "operating_margin_change": om_change,
            "incremental_operating_margin": incr, "first_year": first, "peers": list(peers or []), "read": read}


# ---------- 2. FCF ----------

def analyse_fcf(f):
    fcf, ni, rev, capex, sbc = (_annual(f, k) for k in ("FreeCashFlow", "NetIncome", "TotalRevenue",
                                                        "CapitalExpenditure", "StockBasedCompensation"))
    rows = [{"year": y, "fcf": fcf.get(y), "net_income": ni.get(y),
             "conversion": _div(fcf.get(y), ni.get(y)) if (ni.get(y) or 0) > 0 else None,
             "fcf_margin": _div(fcf.get(y), rev.get(y)),
             "capex_intensity": _div(None if capex.get(y) is None else -capex[y], rev.get(y)),
             "sbc_share": _div(sbc.get(y), fcf.get(y)) if (fcf.get(y) or 0) > 0 else None}
            for y in _years(f, "FreeCashFlow", "NetIncome")]
    ttm_fcf, ttm_ni = _ttm(f, "FreeCashFlow"), _ttm(f, "NetIncome")
    ttm_conv = _div(ttm_fcf, ttm_ni) if (ttm_ni or 0) > 0 else None
    # Cumulative conversion over the window is steadier than averaging noisy single years.
    pos = [r for r in rows if r["fcf"] is not None and r["net_income"] is not None]
    cum_ni = sum(r["net_income"] for r in pos)
    cum_conv = _div(sum(r["fcf"] for r in pos), cum_ni) if cum_ni > 0 else None
    latest_sbc = next((r["sbc_share"] for r in reversed(rows) if r["sbc_share"] is not None), None)

    conv = ttm_conv if ttm_conv is not None else cum_conv
    if conv is None:
        read = "FCF conversion unavailable — no positive net income or FCF history to compare."
    else:
        good, weak = ASSUMPTIONS["fcf_conversion_good"], ASSUMPTIONS["fcf_conversion_weak"]
        verdict = ("profits are turning into cash" if conv >= good else
                   "most profit converts, with some leakage" if conv >= weak else
                   "profits are running ahead of cash — check working capital and capex")
        read = f"FCF is {conv:.0%} of net income (TTM): {verdict}."
        if cum_conv is not None and len(pos) >= 2:
            read += f" Across {len(pos)} years it is {cum_conv:.0%}."
        if latest_sbc is not None and latest_sbc > ASSUMPTIONS["sbc_heavy"]:
            read += f" Stock-based pay equals {latest_sbc:.0%} of FCF, which flatters the cash figure."
    return {"rows": rows, "ttm_fcf": ttm_fcf, "ttm_net_income": ttm_ni, "ttm_conversion": ttm_conv,
            "cumulative_conversion": cum_conv, "ttm_date": _ttm_date(f), "read": read}


# ---------- 3. Growth & funding ----------

def analyse_growth(f):
    rev = _annual(f, "TotalRevenue")
    ys = sorted(rev)
    cagr = _cagr(rev[ys[0]], rev[ys[-1]], len(ys) - 1) if len(ys) >= 2 else None
    window = ys[1:] if len(ys) >= 2 else ys  # flows over the years that produced the CAGR

    def total(key, sign=1):
        vals = _annual(f, key)
        got = [vals[y] for y in window if y in vals]
        return sign * sum(got) + 0.0 if got else None  # + 0.0 turns -0.0 into 0.0

    acquisitions = total("PurchaseOfBusiness", -1)
    cum_fcf = total("FreeCashFlow")
    debt_in, debt_out = total("IssuanceOfDebt"), total("RepaymentOfDebt")
    net_debt_raised = None if debt_in is None and debt_out is None else (debt_in or 0) + (debt_out or 0)
    buybacks = total("RepurchaseOfCapitalStock", -1)
    equity_raised = total("IssuanceOfCapitalStock")
    shares = _annual(f, "OrdinarySharesNumber") or _annual(f, "DilutedAverageShares")
    sy = sorted(shares)
    share_change = _div(shares[sy[-1]] - shares[sy[0]], shares[sy[0]]) if len(sy) >= 2 else None
    acq_share = _div(acquisitions, cum_fcf) if acquisitions is not None and (cum_fcf or 0) > 0 else None

    if acq_share is None:
        mix = "unclear"
    elif acq_share < 0.25:
        mix = "mostly organic"
    elif acq_share < 0.75:
        mix = "organic plus meaningful M&A"
    else:
        mix = "acquisition-led"
    sources = []
    if cum_fcf is not None and cum_fcf > 0 and cum_fcf >= (acquisitions or 0) + (buybacks or 0):
        sources.append("internal cash")
    if (net_debt_raised or 0) > 0:
        sources.append("new debt")
    if (share_change or 0) > ASSUMPTIONS["dilution_flag"] or (equity_raised or 0) > 0:
        sources.append("share issuance")
    funded = " + ".join(sources) or "unclear"

    if cagr is None:
        read = "Growth history unavailable."
    else:
        verb = f"grew {cagr:.0%}" if cagr >= 0 else f"shrank {-cagr:.0%}"
        n = len(ys) - 1
        read = f"Revenue {verb} a year over {n} year{'s' if n != 1 else ''} ({ys[0]}–{ys[-1]})"
        read += (f"; growth looks {mix}, funded by {funded}." if cagr > 0 else
                 f"; spending was funded by {funded}." if funded != "unclear" else ".")
        if acq_share is not None and acquisitions:
            read += f" Acquisitions used {acq_share:.0%} of the period's FCF."
        if share_change is not None:
            read += f" Share count {share_change:+.1%}."
    return {"revenue_cagr": cagr, "first_year": ys[0] if ys else None, "last_year": ys[-1] if ys else None,
            "latest_growth": _snap(f, "revenueGrowth"), "acquisitions": acquisitions, "cumulative_fcf": cum_fcf,
            "acquisition_share_of_fcf": acq_share, "net_debt_raised": net_debt_raised, "buybacks": buybacks,
            "equity_raised": equity_raised, "share_change": share_change, "mix": mix, "funded_by": funded,
            "read": read}


# ---------- 4. Balance sheet ----------

def _ladder(lad, cash):
    """Maturity schedule from _debt_ladder.py output: rows with share of principal, and the biggest wall."""
    if not (lad or {}).get("fetch_success"):
        return None
    rows = [{"year": str(r["year"]), "amount": r["amount"]} for r in lad["ladder"]]
    if lad.get("thereafter"):
        rows.append({"year": f'After {lad["ladder"][-1]["year"]}', "amount": lad["thereafter"]["amount"],
                     "derived": lad["thereafter"]["derived"]})
    principal = lad.get("total_principal") or sum(r["amount"] for r in rows)
    for r in rows:
        r["share"] = _div(r["amount"], principal)
    five = [r for r in rows if not r["year"].startswith("After")]
    wall = max(five, key=lambda r: r["amount"]) if five else None
    return {"rows": rows, "principal": principal, "wall": wall, "wall_cash_cover": _div(cash, wall and wall["amount"]),
            "instruments": lad.get("instruments") or [], "period": lad.get("period"), "filed": lad.get("filed"),
            "form": lad.get("form"), "url": lad.get("url"), "source": lad.get("source")}


def analyse_balance_sheet(f, ladder=None):
    debt = _snap(f, "totalDebt")
    cash = _snap(f, "totalCash")
    net_debt = None if debt is None or cash is None else debt - cash
    ebitda = _ttm(f, "EBITDA") or _snap(f, "ebitda")
    nd_ebitda = _div(net_debt, ebitda) if (ebitda or 0) > 0 else None
    interest = _annual(f, "InterestExpense")
    last_interest = interest[max(interest)] if interest else None
    ebit = _ttm(f, "EBIT")
    cover = _div(ebit, last_interest) if (last_interest or 0) > 0 else None
    cur_debt = _annual(f, "CurrentDebt")
    due_12m = cur_debt[max(cur_debt)] if cur_debt else None
    due_share = _div(due_12m, debt) if debt else None

    if net_debt is None:
        read = "Balance sheet unavailable."
    else:
        if net_debt <= 0:
            lev = "net cash — no leverage risk to the equity"
        elif nd_ebitda is None:
            lev = "net debt with no positive EBITDA to service it"
        else:
            lev = ("low leverage" if nd_ebitda < 1 else "moderate leverage" if nd_ebitda < 2.5 else
                   "elevated leverage" if nd_ebitda < 4 else "high leverage")
            lev = f"net debt {nd_ebitda:.1f}× EBITDA, {lev}"
        read = lev[0].upper() + lev[1:] + "."
        if cover is not None and cover <= 0:
            read += " Operating profit is negative, so EBIT does not cover interest."
        elif cover is not None:
            read += (f" EBIT covers interest {cover:.0f}×" +
                     (" — comfortable." if cover >= 8 else " — adequate." if cover >= 3 else " — thin."))
        if due_share is not None:
            read += (f" {due_share:.0%} of debt is due within 12 months" +
                     (", so near-term refinancing risk is low." if due_share < 0.15 else ", so watch refinancing."))
    lad = _ladder(ladder, cash)
    if lad and lad["wall"] and net_debt is not None:
        w = lad["wall"]
        read += (f" The biggest maturity in the next five years is {w['year']} ({w['share']:.0%} of debt)"
                 + (f"; today's cash covers it {lad['wall_cash_cover']:.1f}×." if lad["wall_cash_cover"] else "."))
    return {"ladder": lad, "total_debt": debt, "cash": cash, "net_debt": net_debt, "ebitda": ebitda, "net_debt_ebitda": nd_ebitda,
            "interest_expense": last_interest, "interest_cover": cover, "due_12m": due_12m,
            "due_12m_share": due_share, "current_ratio": _snap(f, "currentRatio"), "read": read}


# ---------- 5. Valuation vs expectations ----------

def dcf_value(fcf0, g, r, tg=None, years=None):
    tg = ASSUMPTIONS["terminal_growth"] if tg is None else tg
    years = years or ASSUMPTIONS["dcf_years"]
    pv, cf = 0.0, fcf0
    for t in range(1, years + 1):
        cf *= 1 + g
        pv += cf / (1 + r) ** t
    return pv + cf * (1 + tg) / (r - tg) / (1 + r) ** years


def implied_growth(ev, fcf0, r, tg=None, years=None):
    """Annual FCF growth over `years` that makes the DCF equal today's EV (bisection). None if unsolvable."""
    tg = ASSUMPTIONS["terminal_growth"] if tg is None else tg
    if not ev or not fcf0 or ev <= 0 or fcf0 <= 0 or r <= tg:
        return None
    lo, hi = -0.5, 1.5
    if not dcf_value(fcf0, lo, r, tg, years) <= ev <= dcf_value(fcf0, hi, r, tg, years):
        return None
    for _ in range(100):
        mid = (lo + hi) / 2
        if dcf_value(fcf0, mid, r, tg, years) < ev:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def analyse_valuation(f, financials):
    fin = financials or {}
    bs = analyse_balance_sheet(f)
    pc, fc = _snap(f, "price_currency"), _snap(f, "financial_currency")
    mcap = fin.get("market_cap")
    if pc and fc and pc != fc:
        # Market cap is in the quote currency, cash flows in the reporting currency: convert, and rebuild EV
        # (Yahoo's own EV mixes the two). No FX rate → leave the cross-currency ratios blank, never wrong.
        fx = _snap(f, "fx_to_financial")
        mcap = mcap * fx if mcap is not None and fx else None
        ev = mcap + bs["net_debt"] if mcap is not None and bs["net_debt"] is not None else None
    else:
        ev = _snap(f, "enterpriseValue")
        if ev is None and mcap is not None and bs["net_debt"] is not None:
            ev = mcap + bs["net_debt"]
    fcf = _ttm(f, "FreeCashFlow") or _snap(f, "freeCashflow")
    ebit, ebitda = _ttm(f, "EBIT"), bs["ebitda"]
    r = ASSUMPTIONS["discount_rate"]
    implied = {rate: implied_growth(ev, fcf, rate) for rate in sorted({r, *ASSUMPTIONS["discount_sensitivity"]})}
    base = implied[r]
    eps_next = next((e.get("growth") for e in (f or {}).get("estimates") or [] if e.get("period") == "+1y"), None)
    rev_cagr = analyse_growth(f)["revenue_cagr"]

    out = {"pe": fin.get("pe_ratio"), "forward_pe": fin.get("forward_pe"),
           "fcf_yield": _div(fcf, mcap) if (fcf or 0) > 0 else None,
           "ev": ev, "ev_ebit": _div(ev, ebit) if (ebit or 0) > 0 else None,
           "ev_ebitda": _div(ev, ebitda) if (ebitda or 0) > 0 else None,
           "fcf_base": fcf, "market_cap_reporting": mcap, "implied_growth": implied, "consensus_eps_growth_next_year": eps_next,
           "revenue_cagr": rev_cagr, "assumptions": {k: ASSUMPTIONS[k] for k in
                                                     ("discount_rate", "terminal_growth", "dcf_years")}}
    if base is None:
        out["read"] = ("Reverse DCF not possible — needs positive trailing FCF and an enterprise value."
                       + (f" FCF yield {out['fcf_yield']:.1%}." if out["fcf_yield"] else ""))
        return out
    yrs = ASSUMPTIONS["dcf_years"]
    read = (f"The price implies FCF growth of about {base:.0%} a year for {yrs} years "
            f"(at a {r:.0%} discount rate, {ASSUMPTIONS['terminal_growth']:.0%} after).")
    bench = [(v, lbl) for v, lbl in ((rev_cagr, "revenue has grown"), (eps_next, "consensus sees next-year EPS growth of"))
             if v is not None]
    if bench:
        read += " For context, " + "; ".join(f"{lbl} {v:.0%}" + (" a year" if "grown" in lbl else "")
                                            for v, lbl in bench) + "."
        ref = rev_cagr if rev_cagr is not None else eps_next
        read += (" The bar looks low relative to history." if base < ref * 0.6 else
                 " The bar is roughly in line with history." if base <= ref * 1.1 else
                 " The bar is above what the business has delivered.")
    out["read"] = read
    return out


# ---------- 6. Estimate revisions & news flow ----------

def _pct(cur, old):
    return _div(cur - old, abs(old)) if cur is not None and old not in (None, 0) else None


def _breadth(pos, neg):
    return (pos - neg) / (pos + neg) if pos + neg else None


def _momentum(up, down, raised, cut):
    """Combine EPS-revision breadth with price-target breadth; say so when they disagree."""
    eps, tgt = _breadth(up, down), _breadth(raised, cut)
    signals = [b for b in (eps, tgt) if b is not None]
    if not signals:
        return ""
    if eps is not None and tgt is not None and eps * tgt < 0 and min(abs(eps), abs(tgt)) > 0.2:
        lead = "rising" if eps > 0 else "falling"
        return (f" Estimates are {lead} but price targets are moving the other way, so the timing signal "
                "is mixed — often a sign the multiple, not the earnings, is being re-rated.")
    avg = sum(signals) / len(signals)
    return (" Momentum supports the timing." if avg > 0.4 else
            " Momentum is against it." if avg < -0.4 else " Momentum is mixed.")


def analyse_revisions(f, financials, news=(), next_earnings=None):
    est = []
    for e in (f or {}).get("estimates") or []:
        est.append(dict(e, chg_30d=_pct(e.get("current"), e.get("d30")), chg_90d=_pct(e.get("current"), e.get("d90"))))
    up = sum(e.get("up_30d") or 0 for e in est if e["period"] in ("0y", "+1y"))
    down = sum(e.get("down_30d") or 0 for e in est if e["period"] in ("0y", "+1y"))
    changes = (f or {}).get("rating_changes") or []
    raised = sum(1 for c in changes if c.get("target") and c.get("prior_target") and c["target"] > c["prior_target"])
    cut = sum(1 for c in changes if c.get("target") and c.get("prior_target") and c["target"] < c["prior_target"])
    upgrades = sum(1 for c in changes if c.get("action") == "up")
    downgrades = sum(1 for c in changes if c.get("action") == "down")
    price = (financials or {}).get("current_price")
    target = _snap(f, "targetMeanPrice")
    upside = _pct(target, price)

    fy1 = next((e for e in est if e["period"] == "+1y"), None)
    if not est and not changes:
        read = "No consensus estimate data from Yahoo for this name."
    else:
        parts = []
        if fy1 and fy1["chg_90d"] is not None:
            direction = "rising" if fy1["chg_90d"] > 0.01 else "falling" if fy1["chg_90d"] < -0.01 else "flat"
            parts.append(f"Next-year EPS estimates are {direction} ({fy1['chg_90d']:+.1%} over 90 days)")
        if up or down:
            parts.append(f"{up} up vs {down} down revisions in 30 days")
        if raised or cut:
            parts.append(f"{raised} price-target raises vs {cut} cuts since {changes[-1]['date']}")
        read = "; ".join(parts) + "." if parts else "Estimate data is thin for this name."
        read += _momentum(up, down, raised, cut)
    return {"estimates": est, "up_30d": up, "down_30d": down, "target_raises": raised, "target_cuts": cut,
            "upgrades": upgrades, "downgrades": downgrades, "rating_changes": changes[:8],
            "target_mean": target, "target_upside": upside, "analysts": _snap(f, "numberOfAnalystOpinions"),
            "recommendation": _snap(f, "recommendationKey"), "news": list(news or []),
            "next_earnings": next_earnings, "read": read}


# Rival benchmark: each metric is computed for every rival exactly as for the stock itself, then the median taken.
# (key, label, kind) — kind: "p" percent, "x" multiple. Order = rival comps table columns.
RIVAL_METRICS = (
    ("roic", "ROIC", "p"), ("gross_margin", "Gross margin", "p"), ("operating_margin", "Op. margin", "p"),
    ("fcf_conversion", "FCF / NI", "p"), ("revenue_cagr", "Rev. CAGR", "p"),
    ("net_debt_ebitda", "ND / EBITDA", "x"), ("interest_cover", "Int. cover", "x"),
    ("pe", "P/E", "x"), ("forward_pe", "Fwd P/E", "x"), ("fcf_yield", "FCF yield", "p"),
    ("ev_ebit", "EV / EBIT", "x"), ("ev_ebitda", "EV / EBITDA", "x"), ("implied_growth", "Implied g", "p"),
)
POSITIVE_ONLY = {"pe", "forward_pe", "ev_ebit", "ev_ebitda", "interest_cover"}  # negatives aren't meaningful


def stock_metrics(stock):
    """The RIVAL_METRICS values for one stock dict (a rival or a tracked stock), or None if no fundamentals."""
    a = analyse(stock, margins=True)
    if a is None:
        return None
    m, v, b = a["margins"], a["valuation"], a["balance"]
    out = {"roic": a["roic"]["ttm_roic"], "gross_margin": m["ttm_gross_margin"],
           "operating_margin": m["ttm_operating_margin"], "fcf_conversion": a["fcf"]["ttm_conversion"],
           "revenue_cagr": a["growth"]["revenue_cagr"], "net_debt_ebitda": b["net_debt_ebitda"],
           "interest_cover": b["interest_cover"], "pe": v["pe"], "forward_pe": v["forward_pe"],
           "fcf_yield": v["fcf_yield"], "ev_ebit": v["ev_ebit"], "ev_ebitda": v["ev_ebitda"],
           "implied_growth": v["implied_growth"].get(ASSUMPTIONS["discount_rate"])}
    if b["net_debt"] is not None and b["net_debt"] < 0 and (b["ebitda"] or 0) > 0:
        out["net_debt_ebitda"] = b["net_debt"] / b["ebitda"]  # net cash → negative multiple, comparable
    return out


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def rival_benchmarks(rival_stocks, symbols):
    """{"rows": [{ticker, name, metrics}], "medians": {key: value}, "counts": {key: n}} for the named rivals."""
    rows = []
    for sym in symbols:
        s = (rival_stocks or {}).get(sym) or {}
        met = stock_metrics(s) if s.get("fetch_success") else None
        if met:
            name = (s.get("financials") or {}).get("company_name") or s.get("company_name") or sym
            rows.append({"ticker": sym, "name": name, "metrics": met})
    medians, counts = {}, {}
    for key, _, _ in RIVAL_METRICS:
        vals = [r["metrics"][key] for r in rows if r["metrics"].get(key) is not None
                and (key not in POSITIVE_ONLY or r["metrics"][key] > 0)]
        medians[key], counts[key] = _median(vals), len(vals)
    return {"rows": rows, "medians": medians, "counts": counts, "missing": [s for s in symbols
                                                                         if s not in {r["ticker"] for r in rows}]}


def analyse(stock, margins=False, peers=()):
    """All six pillars for one stock dict from ai_capital_stock_data_<DATE>.json, or None if not fetched.

    margins=True adds the gross/operating margin block (the renderer turns it on for every cooling-chain stock).
    """
    f = (stock or {}).get("fundamentals")
    if not available(f):
        return None
    fin = stock.get("financials") or {}
    return {"margins": analyse_margins(f, peers) if margins else None, "roic": analyse_roic(f), "fcf": analyse_fcf(f), "growth": analyse_growth(f),
            "balance": analyse_balance_sheet(f, stock.get("debt_ladder")), "valuation": analyse_valuation(f, fin),
            "revisions": analyse_revisions(f, fin, stock.get("news"), stock.get("next_earnings")),
            "currency": fin.get("financial_currency") or fin.get("currency")}
