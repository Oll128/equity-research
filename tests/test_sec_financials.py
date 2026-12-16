import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _sec_financials as sf


def F(start, end, val, form="10-Q", filed="2026-11-01"):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed}


def I(end, val, form="10-Q", filed="2026-11-01"):
    return {"end": end, "val": val, "form": form, "filed": filed}


def payload(**concepts):
    gaap = {}
    for c, facts in concepts.items():
        unit = "shares" if "Shares" in c else "USD"
        gaap[c] = {"units": {unit: facts}}
    return {"facts": {"us-gaap": gaap}}


# FY2025 = 1000; 9M 2025 = 700; 9M 2026 = 900 → TTM to 2026-09-30 = 1000 + 900 − 700 = 1200
REV = [F("2025-01-01", "2025-12-31", 1000, "10-K", "2026-02-10"), F("2024-01-01", "2024-12-31", 800, "10-K", "2025-02-10"),
       F("2025-01-01", "2025-09-30", 700), F("2026-01-01", "2026-09-30", 900),
       F("2025-07-01", "2025-09-30", 260), F("2026-07-01", "2026-09-30", 330)]
OPI = [F("2025-01-01", "2025-12-31", 200, "10-K"), F("2025-01-01", "2025-09-30", 150), F("2026-01-01", "2026-09-30", -50),
       F("2026-07-01", "2026-09-30", -120)]
IMP = [F("2026-01-01", "2026-09-30", 300), F("2026-07-01", "2026-09-30", 300)]


def test_ttm_is_last_year_plus_ytd_minus_prior_ytd_and_q4_is_derived():
    a, ttm, q, _ = sf.build(payload(RevenueFromContractWithCustomerExcludingAssessedTax=REV))
    assert a["TotalRevenue"] == [["2024-12-31", 800], ["2025-12-31", 1000]]
    assert ttm["TotalRevenue"] == ["2026-09-30", 1200]
    assert dict(q["TotalRevenue"])["2025-12-31"] == 300  # FY 1000 − 9M 700


def test_restated_value_from_latest_filing_wins():
    rev = REV + [F("2025-01-01", "2025-12-31", 990, "10-K", "2027-02-10")]
    a, *_ = sf.build(payload(RevenueFromContractWithCustomerExcludingAssessedTax=rev))
    assert dict(a["TotalRevenue"])["2025-12-31"] == 990


def test_ebit_adds_back_impairment_but_operating_income_stays_reported():
    a, ttm, _, adj = sf.build(payload(RevenueFromContractWithCustomerExcludingAssessedTax=REV, OperatingIncomeLoss=OPI,
                                      GoodwillAndIntangibleAssetImpairment=IMP))
    assert ttm["OperatingIncome"] == ["2026-09-30", 0]      # 200 − 50 − 150
    assert ttm["EBIT"] == ["2026-09-30", 300]               # 200 + (−50 + 300) − 150
    assert adj == [{"period_end": "2026-09-30", "months": 3, "item": "goodwill/intangible impairment", "amount": 300}]


def test_gross_profit_derived_and_stale_ttm_dropped():
    cost = [F("2024-01-01", "2024-12-31", 500, "10-K")]  # tag lapses after 2024
    a, ttm, _, _ = sf.build(payload(RevenueFromContractWithCustomerExcludingAssessedTax=REV, CostOfGoodsAndServicesSold=cost))
    assert a["GrossProfit"] == [["2024-12-31", 300]]
    assert "GrossProfit" not in ttm  # a 2024 figure must not pose as TTM to 2026-09-30


def test_balance_sheet_debt_and_invested_capital_signs():
    p = payload(RevenueFromContractWithCustomerExcludingAssessedTax=REV,
                PaymentsToAcquirePropertyPlantAndEquipment=[F("2025-01-01", "2025-12-31", 40, "10-K")],
                LongTermDebtNoncurrent=[I("2025-12-31", 900, "10-K")], LongTermDebtCurrent=[I("2025-12-31", 100, "10-K")],
                StockholdersEquity=[I("2025-12-31", 2000, "10-K")])
    a, *_ = sf.build(p)
    assert a["CapitalExpenditure"] == [["2025-12-31", -40]]
    assert a["TotalDebt"] == [["2025-12-31", 1000]] and a["CurrentDebt"] == [["2025-12-31", 100]]
    assert a["InvestedCapital"] == [["2025-12-31", 3000]]


def test_overlay_prefers_sec_but_keeps_fresher_yahoo_and_records_sources():
    yahoo = {"fetch_success": True, "annual": {"GrossProfit": [["2025-12-31", 5]], "TotalDebt": [["2025-12-31", 9]]},
             "ttm": {}, "quarterly": {}, "snapshot": {"totalCash": 1}}
    sec = {"fetch_success": True, "cik": 7, "annual": {"GrossProfit": [["2024-12-31", 4]], "TotalDebt": [["2025-12-31", 8]]},
           "ttm": {"EBIT": ["2026-09-30", 3]}, "quarterly": {}, "adjustments": []}
    out = sf.overlay(yahoo, sec)
    assert out["annual"]["GrossProfit"] == [["2025-12-31", 5]] and out["annual"]["TotalDebt"] == [["2025-12-31", 8]]
    assert out["sources"]["statements"]["annual:GrossProfit"] == "Yahoo"
    assert out["sources"]["statements"]["annual:TotalDebt"] == "SEC" and out["snapshot"] == {"totalCash": 1}
    assert sf.overlay(yahoo, {"fetch_success": False}) is yahoo


def test_overlay_rescues_failed_yahoo():
    sec = {"fetch_success": True, "cik": 7, "annual": {"NetIncome": [["2025-12-31", 1]]}, "ttm": {}, "quarterly": {}}
    out = sf.overlay({"fetch_success": False, "error": "Yahoo down"}, sec)
    assert out["fetch_success"] and out["annual"]["NetIncome"] and out["yahoo_error"] == "Yahoo down"


def test_fetch_degrades_for_non_filer():
    class R:
        status_code = 200
        def json(self):
            return {"0": {"ticker": "AAPL", "cik_str": 320193}}
    out = sf.fetch("ZZZZ", get=lambda *a, **k: R())
    assert out["fetch_success"] is False and "not an EDGAR filer" in out["error"]


def test_overlay_treats_52_53_week_year_end_as_the_same_period():
    # Lumentum FY2026 ends 2026-06-27 in its 10-K; Yahoo labels it 2026-06-30. Same year → SEC wins.
    yahoo = {"fetch_success": True, "annual": {"EBIT": [["2026-06-30", -7151]]},
             "ttm": {"EBIT": ["2026-09-30", -6789]}, "quarterly": {}}
    sec = {"fetch_success": True, "cik": 1, "annual": {"EBIT": [["2026-06-27", 536]]},
           "ttm": {"EBIT": ["2026-06-27", 536]}, "quarterly": {}, "adjustments": []}
    out = sf.overlay(yahoo, sec)
    assert out["annual"]["EBIT"] == [["2026-06-27", 536]]
    assert out["sources"]["statements"]["annual:EBIT"] == "SEC"
    assert out["ttm"]["EBIT"] == ["2026-09-30", -6789]  # a full quarter later on Yahoo: still Yahoo's
