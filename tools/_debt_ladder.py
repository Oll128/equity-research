"""Debt-maturity ladder from the latest 10-K's XBRL, via EdgarTools (free, no key; SEC filers only).

Yahoo has no maturity schedule, so pillar 4 used to show only "debt due within 12 months". The 10-K's debt
note tags principal due in each of the next five years (us-gaap:LongTermDebtMaturitiesRepaymentsOfPrincipal*),
and dimensioned facts name each instrument (DebtInstrumentAxis) with its carrying / face amount. SEC's
companyfacts API drops dimensioned facts, which is why this uses EdgarTools on the full filing instead.

"After year five" is often untagged: it is then derived as total principal (LongTermDebt + unamortised issuance
costs) minus years 1–5, and flagged derived=True so the page can say so.

SEC asks automated clients to identify themselves: set SEC_IDENTITY ("Name email") in .env; otherwise a
generic client name is sent. Degrades, never raises: failure → {"fetch_success": False, "error": ...}.
"""
import os
import re

GENERIC_IDENTITY = "ai-capital-dashboard research-script@example.org"
MATURITY_TAGS = (  # (offset from fiscal year end, concept)
    (1, "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths"),
    (2, "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo"),
    (3, "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree"),
    (4, "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour"),
    (5, "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive"),
)
AFTER_FIVE = "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive"
INSTRUMENT_AXIS = "dim_us-gaap_DebtInstrumentAxis"


def _name(concept):
    return (concept or "").split(":")[-1]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _instrument_label(member):
    """'vrt:SeniorSecuredNotesDue2028Member' → 'Senior Secured Notes Due 2028'."""
    s = re.sub(r"Member$", "", _name(member))
    s = re.sub(r"(?<=[a-z])(?=[A-Z0-9])|(?<=[0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return s.strip()


def _instrument_year(label):
    m = re.search(r"(?:Due|due)\s*(\d{4})", label)
    return int(m.group(1)) if m else None


def parse_ladder(facts, period_end):
    """facts: iterable of dicts with concept, numeric_value/value, period_instant, and INSTRUMENT_AXIS (or None).

    Returns {ladder, thereafter, total_principal, instruments} for the balance sheet at period_end (YYYY-MM-DD).
    """
    plain, instruments = {}, {}
    for f in facts:
        if f.get("period_instant") != period_end:
            continue
        concept, val = _name(f.get("concept")), _num(f.get("numeric_value", f.get("value")))
        if val is None:
            continue
        member = f.get(INSTRUMENT_AXIS)
        if isinstance(member, str) and member:
            if concept in ("DebtInstrumentCarryingAmount", "DebtInstrumentFaceAmount"):
                slot = instruments.setdefault(member, {})
                slot[concept] = max(val, slot.get(concept, val))
        elif not f.get("is_dimensioned"):
            plain.setdefault(concept, val)

    fy = int(period_end[:4])
    ladder = [{"year": fy + off, "amount": plain[tag]} for off, tag in MATURITY_TAGS if tag in plain]
    unamortised = (plain.get("DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet")
                   or plain.get("DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCosts") or 0.0)
    total = plain.get("LongTermDebt")
    total_principal = None if total is None else total + unamortised
    if AFTER_FIVE in plain:
        thereafter = {"amount": plain[AFTER_FIVE], "derived": False}
    elif total_principal is not None and ladder:
        rest = total_principal - sum(r["amount"] for r in ladder)
        # ignore rounding residue: under 0.5% of principal is not a real "after year five" bucket
        thereafter = {"amount": rest, "derived": True} if rest > 0.005 * total_principal else None
    else:
        thereafter = None

    inst = []
    for member, v in instruments.items():
        amount = v.get("DebtInstrumentCarryingAmount", v.get("DebtInstrumentFaceAmount"))
        label = _instrument_label(member)
        inst.append({"name": label, "amount": amount, "due": _instrument_year(label)})
    inst.sort(key=lambda i: (i["due"] or 9999, i["name"]))
    return {"ladder": ladder, "thereafter": thereafter, "total_principal": total_principal, "instruments": inst}


def _latest_10k(ticker):
    from edgar import Company, set_identity  # imported lazily: heavy, and only needed for SEC filers
    set_identity(os.environ.get("SEC_IDENTITY") or GENERIC_IDENTITY)
    return Company(ticker).get_filings(form="10-K").latest()


def fetch_debt_ladder(ticker, filing_factory=None):
    try:
        filing = (filing_factory or _latest_10k)(ticker)
        if filing is None:
            return {"fetch_success": False, "error": "no 10-K on EDGAR (non-US filer?)"}
        period = str(filing.period_of_report)
        df = filing.xbrl().facts.to_dataframe()
        cols = [c for c in ("concept", "numeric_value", "value", "period_instant", "is_dimensioned", INSTRUMENT_AXIS)
                if c in df.columns]
        out = parse_ladder(df[cols].to_dict("records"), period)
    except Exception as exc:  # degrade: pillar 4 falls back to Yahoo's "due within 12 months"
        return {"fetch_success": False, "error": f"{type(exc).__name__}: {exc}"}
    if not out["ladder"]:
        return {"fetch_success": False, "error": f"no maturity schedule tagged in the {period} 10-K"}
    return {"fetch_success": True, "error": None, "source": "SEC 10-K XBRL via EdgarTools", "form": filing.form,
            "filed": str(filing.filing_date), "accession": filing.accession_no, "period": period,
            "url": getattr(filing, "homepage_url", None) or getattr(filing, "url", None), **out}
