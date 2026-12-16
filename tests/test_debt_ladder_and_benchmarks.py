"""Debt-maturity ladder (EdgarTools/XBRL parsing), rival benchmarks and currency handling — offline fakes only."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _debt_ladder as dl  # noqa: E402
import _stock_analysis as sa  # noqa: E402

AX = dl.INSTRUMENT_AXIS
END = "2025-12-31"


def _fact(concept, v, member=None, when=END):
    return {"concept": f"us-gaap:{concept}", "numeric_value": v, "period_instant": when,
            "is_dimensioned": member is not None, AX: member}


# Real VRT FY2025 10-K values ($M) so the derived figure can be checked by hand.
VRT_FACTS = [
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", 20.9),
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo", 20.9),
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree", 870.9),
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFour", 20.9),
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive", 20.9),
    _fact("LongTermDebt", 2913.0),
    _fact("LongTermDebt", 2928.2, when="2024-12-31"),  # prior year: ignored
    _fact("DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet", 13.1),
    _fact("DebtInstrumentCarryingAmount", 2076.1, "vrt:TermLoanDue2032Member"),
    _fact("DebtInstrumentFaceAmount", 850.0, "vrt:SeniorSecuredNotesDue2028Member"),
    _fact("DebtInstrumentCarryingAmount", 0.0, "vrt:ABLRevolvingCreditFacilityMember"),
    _fact("LongTermDebtMaturitiesRepaymentsOfPrincipalInYearThree", 999.0, "vrt:SomethingMember"),  # dimensioned
]


def test_ladder_years_derived_thereafter_and_instruments():
    out = dl.parse_ladder(VRT_FACTS, END)
    assert [(r["year"], r["amount"]) for r in out["ladder"]] == [
        (2026, 20.9), (2027, 20.9), (2028, 870.9), (2029, 20.9), (2030, 20.9)]
    assert out["total_principal"] == pytest.approx(2926.1)
    # thereafter = principal − years 1–5 = term-loan balance left in 2032
    assert out["thereafter"]["amount"] == pytest.approx(1971.6) and out["thereafter"]["derived"] is True
    names = [(i["name"], i["due"], i["amount"]) for i in out["instruments"]]
    assert names == [("Senior Secured Notes Due 2028", 2028, 850.0), ("Term Loan Due 2032", 2032, 2076.1),
                     ("ABL Revolving Credit Facility", None, 0.0)]


def test_ladder_uses_tagged_after_year_five_when_present():
    facts = VRT_FACTS + [_fact("LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive", 1900.0)]
    assert dl.parse_ladder(facts, END)["thereafter"] == {"amount": 1900.0, "derived": False}


def test_fetch_degrades():
    def boom(_):
        raise RuntimeError("SEC down")
    assert dl.fetch_debt_ladder("VRT", filing_factory=boom) == {"fetch_success": False, "error": "RuntimeError: SEC down"}
    assert dl.fetch_debt_ladder("IQE.L", filing_factory=lambda _: None)["fetch_success"] is False


def test_balance_sheet_reads_the_maturity_wall():
    f = {"snapshot": {"totalDebt": 3356.9, "totalCash": 3711.7}, "ttm": {"EBITDA": ["2026", 3072.1], "EBIT": ["2026", 2652.4]},
         "annual": {"InterestExpense": [["2025-12-31", 86.1]], "CurrentDebt": [["2025-12-31", 20.9]]}}
    lad = {"fetch_success": True, **dl.parse_ladder(VRT_FACTS, END), "period": END, "filed": "2026-02-13",
           "form": "10-K", "url": None, "source": "SEC 10-K XBRL via EdgarTools"}
    b = sa.analyse_balance_sheet(f, lad)
    assert b["ladder"]["wall"]["year"] == "2028"
    assert b["ladder"]["rows"][-1]["year"] == "After 2030"
    assert b["ladder"]["wall_cash_cover"] == pytest.approx(3711.7 / 870.9)
    assert "biggest maturity in the next five years is 2028 (30% of debt)" in b["read"]
    assert "covers it 4.3×" in b["read"]
    assert sa.analyse_balance_sheet(f, {"fetch_success": False})["ladder"] is None


# ---------- rivals ----------

def _rival(sym, gm, om, pe, ev=1000.0, debt=100.0, cash=300.0):
    f = {"fetch_success": True,
         "annual": {"TotalRevenue": [["2024-12-31", 100.0], ["2025-12-31", 120.0]]},
         "ttm": {"TotalRevenue": ["2026-09-30", 100.0], "GrossProfit": ["2026-09-30", gm * 100],
                 "OperatingIncome": ["2026-09-30", om * 100], "EBIT": ["2026-09-30", om * 100],
                 "EBITDA": ["2026-09-30", om * 120]},
         "snapshot": {"enterpriseValue": ev, "totalDebt": debt, "totalCash": cash}}
    return {"fetch_success": True, "fundamentals": f,
            "financials": {"company_name": sym + " Inc", "pe_ratio": pe, "market_cap": ev - debt + cash}}


def test_rival_medians_use_same_formulas_and_skip_bad_values():
    rivals = {"A": _rival("A", 0.30, 0.10, 20.0), "B": _rival("B", 0.40, 0.20, -5.0),
              "C": _rival("C", 0.50, 0.30, 30.0), "D": {"fetch_success": False}}
    rb = sa.rival_benchmarks(rivals, ["A", "B", "C", "D"])
    assert [r["ticker"] for r in rb["rows"]] == ["A", "B", "C"] and rb["missing"] == ["D"]
    assert rb["rows"][0]["name"] == "A Inc"
    assert rb["medians"]["gross_margin"] == pytest.approx(0.40)
    assert rb["medians"]["operating_margin"] == pytest.approx(0.20)
    assert rb["medians"]["pe"] == pytest.approx(25.0) and rb["counts"]["pe"] == 2  # negative P/E dropped
    # net cash (debt 100 < cash 300) → negative ND/EBITDA, still in the median
    assert rb["medians"]["net_debt_ebitda"] == pytest.approx(-200.0 / 24.0)
    assert rb["medians"]["ev_ebit"] == pytest.approx(1000.0 / 20.0)


def test_valuation_converts_cross_currency_market_cap():
    """ABB-style: price in CHF, accounts in USD. EV must be rebuilt in USD, not taken from Yahoo."""
    f = {"ttm": {"EBIT": ["2026", 100.0], "EBITDA": ["2026", 120.0], "FreeCashFlow": ["2026", 50.0]},
         "snapshot": {"enterpriseValue": 999.0, "totalDebt": 200.0, "totalCash": 100.0,
                      "price_currency": "CHF", "financial_currency": "USD", "fx_to_financial": 1.25}}
    v = sa.analyse_valuation(f, {"market_cap": 1000.0})
    assert v["market_cap_reporting"] == pytest.approx(1250.0)
    assert v["ev"] == pytest.approx(1350.0) and v["ev_ebit"] == pytest.approx(13.5)
    assert v["fcf_yield"] == pytest.approx(50.0 / 1250.0)
    f["snapshot"]["fx_to_financial"] = None  # no rate → blank, never wrong
    v = sa.analyse_valuation(f, {"market_cap": 1000.0})
    assert v["ev"] is None and v["ev_ebit"] is None and v["fcf_yield"] is None


def test_same_currency_keeps_yahoo_enterprise_value():
    f = {"ttm": {"EBIT": ["2026", 100.0]}, "snapshot": {"enterpriseValue": 999.0, "totalDebt": 1.0, "totalCash": 1.0,
                                                       "price_currency": "USD", "financial_currency": "USD"}}
    assert sa.analyse_valuation(f, {"market_cap": 900.0})["ev"] == 999.0


def test_minor_unit_quotes_map_to_major_currency():
    import _fundamentals as F
    assert F.major_currency("GBp") == "GBP" and F.major_currency("USD") == "USD" and F.major_currency(None) is None
