"""Six-pillar stock analysis: fetch parsing (fakes, no network) and the pure computations."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import _fundamentals as fund  # noqa: E402
import _stock_analysis as sa  # noqa: E402

YEARS = ("2022-12-31", "2023-12-31", "2024-12-31", "2025-12-31")


def _a(*vals):
    return [[d, v] for d, v in zip(YEARS, vals)]


# Real VRT figures (Yahoo, Nov 2026) so expected values can be checked by hand.
VRT_F = {
    "fetch_success": True, "error": None,
    "annual": {
        "TotalRevenue": _a(5691.5, 6863.2, 8011.8, 10229.9),
        "EBIT": _a(314.3, 713.8, 915.8, 1828.0),
        "TaxRateForCalcs": _a(0.2581, 0.138, 0.352, 0.235),
        "InvestedCapital": _a(4632.8, 4955.8, 5362.5, 6854.3),
        "NetIncome": _a(76.6, 460.2, 495.8, 1332.8),
        "FreeCashFlow": _a(-263.8, 765.9, 1135.2, 1887.4),
        "CapitalExpenditure": _a(-111.0, -134.6, -184.1, -226.4),
        "StockBasedCompensation": _a(24.7, 25.0, 34.6, 45.9),
        "PurchaseOfBusiness": _a(-5.0, -28.8, -17.6, -1184.8),
        "IssuanceOfDebt": _a(790.8, 224.9, 270.0, 0.0),
        "RepaymentOfDebt": _a(-572.2, -487.0, -291.1, -20.9),
        "RepurchaseOfCapitalStock": _a(0.0, 0.0, -599.9, 0.0),
        "OrdinarySharesNumber": _a(377.37, 381.79, 380.70, 382.55),
        "InterestExpense": _a(147.3, 180.1, 150.4, 86.1),
        "CurrentDebt": _a(21.8, 21.8, 21.0, 20.9),
    },
    "ttm": {"EBIT": ["2026-09-30", 2652.4], "EBITDA": ["2026-09-30", 3072.1],
            "FreeCashFlow": ["2026-09-30", 3140.2], "NetIncome": ["2026-09-30", 2098.0]},
    "snapshot": {"totalDebt": 3356.9, "totalCash": 3711.7, "ebitda": 3188.2, "enterpriseValue": 79164.0,
                 "currentRatio": 1.39, "targetMeanPrice": 334.29, "numberOfAnalystOpinions": 30,
                 "recommendationKey": "strong_buy", "revenueGrowth": 0.612},
    "estimates": [
        {"period": "0y", "growth": 0.71, "current": 7.19, "d7": 7.19, "d30": 6.74, "d90": 6.70,
         "up_30d": 22, "down_30d": 0},
        {"period": "+1y", "growth": 0.38, "current": 9.93, "d7": 9.84, "d30": 9.20, "d90": 9.10,
         "up_30d": 27, "down_30d": 0},
    ],
    "rating_changes": [
        {"date": "2026-11-03", "firm": "GLJ Research", "action": "main", "to_grade": "Sell",
         "target": 187.0, "prior_target": 188.0},
        {"date": "2026-10-30", "firm": "RBC Capital", "action": "main", "to_grade": "Outperform",
         "target": 351.0, "prior_target": 323.0},
        {"date": "2026-10-29", "firm": "Citigroup", "action": "up", "to_grade": "Buy",
         "target": 362.0, "prior_target": 358.0},
    ],
}
VRT_STOCK = {"fetch_success": True, "fundamentals": VRT_F, "news": [],
             "financials": {"current_price": 209.64, "market_cap": 80724.0, "pe_ratio": 39.2, "forward_pe": 21.3,
                            "currency": "USD"}}


# Margin fixture: round numbers so every expected value can be checked by hand.
MARGIN_F = {
    "annual": {"TotalRevenue": _a(100.0, 120.0, 150.0, 200.0), "GrossProfit": _a(30.0, 37.2, 49.5, 70.0),
               "OperatingIncome": _a(10.0, 14.4, 22.5, 40.0)},
    "ttm": {"TotalRevenue": ["2026-09-30", 250.0], "GrossProfit": ["2026-09-30", 90.0],
            "OperatingIncome": ["2026-09-30", 55.0]},
    "quarterly": {
        "TotalRevenue": [["2025-09-30", 50.0], ["2025-12-31", 55.0], ["2026-03-31", 52.0], ["2026-06-30", 60.0],
                         ["2026-09-30", 80.0]],
        "GrossProfit": [["2025-09-30", 17.5], ["2025-12-31", 19.8], ["2026-03-31", 18.2], ["2026-06-30", 21.6],
                        ["2026-09-30", 30.4]],
        "OperatingIncome": [["2025-09-30", 10.0], ["2025-12-31", 11.0], ["2026-03-31", 9.1], ["2026-06-30", 12.6],
                            ["2026-09-30", 20.0]]},
}


def test_margins_levels_trend_and_operating_leverage():
    m = sa.analyse_margins(MARGIN_F, peers=[{"ticker": "AAON", "gross_margin": 0.3, "operating_margin": 0.12}])
    assert [r["gross_margin"] for r in m["rows"]] == pytest.approx([0.30, 0.31, 0.33, 0.35])
    assert [r["operating_margin"] for r in m["rows"]] == pytest.approx([0.10, 0.12, 0.15, 0.20])
    assert m["rows"][-1]["opex_ratio"] == pytest.approx(0.15)
    assert m["ttm_gross_margin"] == pytest.approx(0.36) and m["ttm_operating_margin"] == pytest.approx(0.22)
    assert m["gross_margin_change"] == pytest.approx(0.05) and m["operating_margin_change"] == pytest.approx(0.10)
    assert m["incremental_operating_margin"] == pytest.approx(30.0 / 100.0)
    q = m["quarters"][-1]
    assert q["operating_margin"] == pytest.approx(0.25) and q["om_yoy"] == pytest.approx(0.05)
    assert q["gm_yoy"] == pytest.approx(0.38 - 0.35)
    assert m["quarters"][0]["om_yoy"] is None  # no year-earlier quarter in the window
    assert m["peers"][0]["ticker"] == "AAON"
    assert "Gross margin 36.0% TTM (expanding, +5.0 pp FY2022–FY2025)" in m["read"]
    assert "operating leverage" in m["read"] and "+5.0 pp year on year" in m["read"]


def test_margins_contracting_and_unavailable():
    f = {"annual": {"TotalRevenue": _a(100.0, 100.0), "GrossProfit": _a(40.0, 40.0),
                    "OperatingIncome": _a(20.0, 15.0)}}
    m = sa.analyse_margins(f)
    assert "(stable, +0.0 pp FY2022–FY2023)" in m["read"] and "operating margin 15.0% (contracting, -5.0 pp)" in m["read"]
    assert "Overheads are growing faster than sales" in m["read"] and m["incremental_operating_margin"] is None
    assert "unavailable" in sa.analyse_margins({"annual": {}})["read"]


def test_analyse_adds_margins_only_when_asked():
    stock = {"fundamentals": dict(MARGIN_F, fetch_success=True)}
    assert sa.analyse(stock)["margins"] is None
    assert sa.analyse(stock, margins=True)["margins"]["ttm_gross_margin"] == pytest.approx(0.36)


# ---------- fetch parsing ----------

def test_parse_timeseries_splits_annual_and_latest_ttm():
    payload = {"timeseries": {"result": [
        {"meta": {"type": ["annualEBIT"]}, "annualEBIT": [
            {"asOfDate": "2024-12-31", "reportedValue": {"raw": 2.0}}, None,
            {"asOfDate": "2023-12-31", "reportedValue": {"raw": 1.0}}]},
        {"meta": {"type": ["trailingEBIT"]}, "trailingEBIT": [
            {"asOfDate": "2025-06-30", "reportedValue": {"raw": 5.0}},
            {"asOfDate": "2026-09-30", "reportedValue": {"raw": 9.0}}]},
        {"meta": {"type": ["annualTotalDebt"]}},
        {"meta": {"type": ["quarterlyGrossProfit"]}, "quarterlyGrossProfit": [
            {"asOfDate": "2026-09-30", "reportedValue": {"raw": 4.0}},
            {"asOfDate": "2026-06-30", "reportedValue": {"raw": 3.0}}]},
    ]}}
    annual, ttm, quarterly = fund.parse_timeseries(payload)
    assert annual["EBIT"] == [["2023-12-31", 1.0], ["2024-12-31", 2.0]]
    assert ttm["EBIT"] == ["2026-09-30", 9.0]
    assert annual["TotalDebt"] == []
    assert quarterly["GrossProfit"] == [["2026-06-30", 3.0], ["2026-09-30", 4.0]]


def test_parse_summary_keeps_recent_rating_changes_only():
    now = 1_800_000_000
    res = {"financialData": {"totalCash": {"raw": 5}, "targetMeanPrice": {"raw": 10}},
           "earningsTrend": {"trend": [{"period": "+1y", "growth": {"raw": 0.2},
                                        "epsTrend": {"current": {"raw": 2}, "30daysAgo": {"raw": 1.8}},
                                        "epsRevisions": {"upLast30days": {"raw": 3}}},
                                       {"period": "+5y"}]},
           "upgradeDowngradeHistory": {"history": [
               {"epochGradeDate": now - 86400, "firm": "A", "action": "up", "currentPriceTarget": 12},
               {"epochGradeDate": now - 400 * 86400, "firm": "Old", "action": "down"}]}}
    snap, est, changes = fund.parse_summary(res, now)
    assert snap["totalCash"] == 5 and snap["targetMeanPrice"] == 10
    assert [e["period"] for e in est] == ["+1y"] and est[0]["d30"] == 1.8 and est[0]["up_30d"] == 3
    assert [c["firm"] for c in changes] == ["A"]


def test_fetch_fundamentals_degrades_on_error():
    def boom():
        raise RuntimeError("no network")
    out = fund.fetch_fundamentals("VRT", session_factory=boom)
    assert out == {"fetch_success": False, "error": "RuntimeError: no network"}


# ---------- 1. ROIC ----------

def test_roic_uses_nopat_over_average_invested_capital():
    r = sa.analyse_roic(VRT_F)
    y25 = r["rows"][-1]
    assert y25["roic"] == pytest.approx(1828.0 * (1 - 0.235) / ((6854.3 + 5362.5) / 2))
    assert r["rows"][0]["roic"] == pytest.approx(314.3 * (1 - 0.2581) / 4632.8)  # first year: no prior IC
    assert r["ttm_roic"] == pytest.approx(2652.4 * (1 - 0.235) / 6854.3)
    assert r["years_above"] == 3 and r["years"] == 4
    assert "above the 10% hurdle" in r["read"] and "rising" in r["read"]


def test_roic_incremental_and_missing_tax_default():
    f = {"annual": {"EBIT": _a(100.0, 200.0), "InvestedCapital": _a(1000.0, 1500.0)}}
    r = sa.analyse_roic(f)
    assert r["rows"][0]["roic"] == pytest.approx(100 * 0.79 / 1000)
    assert r["incremental_roic"] == pytest.approx((200 - 100) * 0.79 / 500)


def test_roic_unavailable():
    assert "unavailable" in sa.analyse_roic({"annual": {}})["read"]


# ---------- 2. FCF ----------

def test_fcf_conversion_ttm_and_cumulative():
    r = sa.analyse_fcf(VRT_F)
    assert r["ttm_conversion"] == pytest.approx(3140.2 / 2098.0)
    assert r["cumulative_conversion"] == pytest.approx((-263.8 + 765.9 + 1135.2 + 1887.4) / (76.6 + 460.2 + 495.8 + 1332.8))
    y25 = r["rows"][-1]
    assert y25["capex_intensity"] == pytest.approx(226.4 / 10229.9)
    assert y25["sbc_share"] == pytest.approx(45.9 / 1887.4)
    assert "profits are turning into cash" in r["read"]


def test_fcf_weak_conversion_and_sbc_flag():
    f = {"annual": {"FreeCashFlow": _a(50.0), "NetIncome": _a(100.0), "StockBasedCompensation": _a(20.0)}}
    r = sa.analyse_fcf(f)
    assert "running ahead of cash" in r["read"] and "Stock-based pay equals 40%" in r["read"]


# ---------- 3. Growth ----------

def test_growth_cagr_mix_and_funding():
    g = sa.analyse_growth(VRT_F)
    assert g["revenue_cagr"] == pytest.approx((10229.9 / 5691.5) ** (1 / 3) - 1)
    assert g["acquisitions"] == pytest.approx(28.8 + 17.6 + 1184.8)  # window = years after the first
    assert g["acquisition_share_of_fcf"] == pytest.approx((28.8 + 17.6 + 1184.8) / (765.9 + 1135.2 + 1887.4))
    assert g["mix"] == "organic plus meaningful M&A"
    assert g["net_debt_raised"] == pytest.approx(224.9 + 270.0 - 487.0 - 291.1 - 20.9)
    assert g["funded_by"] == "internal cash"
    assert g["share_change"] == pytest.approx(382.55 / 377.37 - 1)


def test_growth_flags_debt_and_dilution():
    f = {"annual": {"TotalRevenue": _a(100.0, 120.0), "FreeCashFlow": _a(10.0, 10.0),
                    "PurchaseOfBusiness": _a(0.0, -50.0), "IssuanceOfDebt": _a(0.0, 60.0),
                    "OrdinarySharesNumber": _a(100.0, 110.0)}}
    g = sa.analyse_growth(f)
    assert g["mix"] == "acquisition-led" and g["funded_by"] == "new debt + share issuance"


# ---------- 4. Balance sheet ----------

def test_balance_sheet_net_cash_vrt():
    b = sa.analyse_balance_sheet(VRT_F)
    assert b["net_debt"] == pytest.approx(3356.9 - 3711.7)
    assert b["interest_cover"] == pytest.approx(2652.4 / 86.1)
    assert b["due_12m_share"] == pytest.approx(20.9 / 3356.9)
    assert b["read"].startswith("Net cash") and "comfortable" in b["read"]


def test_balance_sheet_leverage_bands():
    f = {"snapshot": {"totalDebt": 500.0, "totalCash": 100.0}, "ttm": {"EBITDA": ["2026", 100.0], "EBIT": ["2026", 20.0]},
         "annual": {"InterestExpense": _a(10.0), "CurrentDebt": _a(200.0)}}
    b = sa.analyse_balance_sheet(f)
    assert b["net_debt_ebitda"] == pytest.approx(4.0)
    assert "high leverage" in b["read"] and "thin" in b["read"] and "watch refinancing" in b["read"]


# ---------- 5. Valuation ----------

def test_implied_growth_round_trips_through_dcf():
    ev = sa.dcf_value(100.0, 0.12, 0.09)
    assert sa.implied_growth(ev, 100.0, 0.09) == pytest.approx(0.12, abs=1e-6)
    assert sa.implied_growth(ev, -5.0, 0.09) is None
    assert sa.implied_growth(1000.0, 100.0, 0.02) is None  # discount rate below terminal growth


def test_valuation_multiples_and_read():
    v = sa.analyse_valuation(VRT_F, VRT_STOCK["financials"])
    assert v["fcf_yield"] == pytest.approx(3140.2 / 80724.0)
    assert v["ev_ebit"] == pytest.approx(79164.0 / 2652.4)
    assert set(v["implied_growth"]) == {0.08, 0.09, 0.10}
    assert v["implied_growth"][0.08] < v["implied_growth"][0.09] < v["implied_growth"][0.10]
    assert "The price implies FCF growth of about" in v["read"] and "consensus" in v["read"]


def test_valuation_without_fcf():
    f = {"snapshot": {"enterpriseValue": 100.0}, "ttm": {"FreeCashFlow": ["2026", -5.0]}}
    assert "Reverse DCF not possible" in sa.analyse_valuation(f, {"market_cap": 90.0})["read"]


# ---------- 6. Revisions ----------

def test_revisions_breadth_and_targets():
    r = sa.analyse_revisions(VRT_F, VRT_STOCK["financials"])
    fy1 = next(e for e in r["estimates"] if e["period"] == "+1y")
    assert fy1["chg_90d"] == pytest.approx(9.93 / 9.10 - 1)
    assert (r["up_30d"], r["down_30d"]) == (49, 0)
    assert (r["target_raises"], r["target_cuts"], r["upgrades"]) == (2, 1, 1)
    assert r["target_upside"] == pytest.approx(334.29 / 209.64 - 1)
    assert "rising" in r["read"] and "Momentum supports" in r["read"]


def test_revisions_flags_estimates_and_targets_disagreeing():
    f = dict(VRT_F, rating_changes=[{"date": "2026-11-12", "firm": f"B{i}", "action": "main",
                                     "target": 200.0, "prior_target": 300.0} for i in range(5)])
    assert "moving the other way" in sa.analyse_revisions(f, VRT_STOCK["financials"])["read"]


def test_negative_growth_and_operating_loss_wording():
    f = {"annual": {"TotalRevenue": _a(100.0, 80.0), "InterestExpense": _a(5.0)},
         "snapshot": {"totalDebt": 50.0, "totalCash": 10.0}, "ttm": {"EBIT": ["2026", -15.0]}}
    assert "Revenue shrank 20% a year over 1 year (" in sa.analyse_growth(f)["read"]
    assert "does not cover interest" in sa.analyse_balance_sheet(f)["read"]


def test_revisions_empty():
    assert "No consensus estimate data" in sa.analyse_revisions({}, {})["read"]


def test_analyse_none_without_fundamentals():
    assert sa.analyse({"fetch_success": True, "financials": {}}) is None
    assert sa.analyse({"fundamentals": {"fetch_success": False}}) is None
    out = sa.analyse(VRT_STOCK)
    assert set(out) == {"margins", "roic", "fcf", "growth", "balance", "valuation", "revisions", "currency"}
    assert out["margins"] is None  # margin block is opt-in (the renderer opts cooling stocks in)


def test_yahoo_renamed_revenue_and_ebitda_fall_back():
    import _fundamentals
    a, t, q = _fundamentals.apply_fallbacks(
        {"TotalRevenue": [], "OperatingRevenue": [["2025-12-31", 10]], "EBITDA": [["2025-12-31", 3]],
         "NormalizedEBITDA": [["2025-12-31", 4]]},
        {"OperatingRevenue": ["2026-09-30", 12]}, {"TotalRevenue": [], "OperatingRevenue": [["2026-09-30", 3]]})
    assert a == {"TotalRevenue": [["2025-12-31", 10]], "EBITDA": [["2025-12-31", 3]]}  # primary kept when present
    assert t == {"TotalRevenue": ["2026-09-30", 12]} and q == {"TotalRevenue": [["2026-09-30", 3]]}
