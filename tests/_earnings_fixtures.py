"""Synthetic earnings-call transcripts and fake model outputs for the Earnings Call Tracker tests.
The numbers are invented — they only exercise the parsing and diff logic."""
import json

# Seeking-Alpha style: participant lists, speaker on its own line.
SA_STYLE = """Vertiv Holdings Co (VRT) Q1 2026 Earnings Call Transcript

Company Participants
Lynne Maxeiner - Vice President, Investor Relations
Giordano Albertazzi - Chief Executive Officer
David Fallon - Chief Financial Officer

Conference Call Participants
Amit Daryanani - Evercore ISI
Andrew Obin - Bank of America

Operator
Good morning and welcome to the Vertiv first quarter 2026 earnings call.

Lynne Maxeiner
Thank you. With me today are Gio and David.

Giordano Albertazzi
Organic orders grew 20% and backlog reached $8.0 billion. We may see some volatility in pricing. We expect the new Pelzer liquid cooling plant to start production in the second half of 2026.

David Fallon
Net sales were $2,000 million, up 25%. Adjusted operating margin was 20.0%. For the full year 2026 we expect net sales of $9,000 million to $9,400 million.

Question-and-Answer Session

Operator
Our first question comes from Amit Daryanani with Evercore ISI.

Amit Daryanani
Can you talk about liquid cooling capacity and the tariff impact?

Giordano Albertazzi
Liquid cooling capacity is ramping. We think tariffs are manageable, but it is too early to say.

Operator
Next question from Andrew Obin with Bank of America.

Andrew Obin
What is the margin on the new CDU line?

David Fallon
We don't break that out.

Operator
This concludes today's call.
"""

# Motley-Fool style: "Name -- Title" speaker lines, no participant list, explicit Q&A marker.
MF_STYLE = """Prepared Remarks:

Operator

Welcome to the call.

Giordano Albertazzi -- Chief Executive Officer

Orders were strong. Backlog is $9.5 billion.

David Fallon -- Chief Financial Officer

Net sales were $2.3 billion. We now expect full year net sales of $9.6 billion to $9.8 billion.

Questions & Answers:

Operator

The first question is from Amit Daryanani with Evercore.

Amit Daryanani -- Evercore ISI -- Analyst

How is pricing?

Giordano Albertazzi -- Chief Executive Officer

Pricing remains positive.
"""


def extraction(quarter="2026Q1", rev=2000, margin=20.0, guide=(9000, 9400), backlog_bn=8.0,
               kpis=(("organic orders growth", 20.0, "pct"),), commitments=None, qa=None,
               bad_quote=False):
    """A schema-valid extraction body (what the model returns)."""
    metrics = [
        {"metric": "revenue", "label": "Net sales", "value": rev, "unit": "USD_m", "basis": "reported",
         "scope": "quarter", "quote": "Net sales were $2,000 million" if not bad_quote else "Net sales were $9 trillion",
         "ref": f"{quarter}:S4"},
        {"metric": "adj_operating_margin", "label": "Adjusted operating margin", "value": margin, "unit": "pct",
         "basis": "adjusted", "scope": "quarter", "quote": "Adjusted operating margin was 20.0%", "ref": f"{quarter}:S4"},
        {"metric": "backlog", "label": "Backlog", "value": backlog_bn, "unit": "USD_bn", "basis": "reported",
         "scope": "point_in_time", "quote": "backlog reached $8.0 billion", "ref": f"{quarter}:S3"},
    ]
    return {
        "quarter": quarter,
        "metrics": metrics,
        "kpis": [{"label": l, "value": v, "unit": u, "quote": "Organic orders grew 20%", "ref": f"{quarter}:S3"}
                 for l, v, u in kpis],
        "guidance": [{"metric": "revenue", "label": "Net sales", "period": "FY2026", "low": guide[0],
                      "high": guide[1], "point": None, "unit": "USD_m",
                      "quote": "For the full year 2026 we expect net sales of $9,000 million to $9,400 million",
                      "ref": f"{quarter}:S4"}] if guide else [],
        "commitments": commitments if commitments is not None else [
            {"id": "C1", "project": "Pelzer liquid cooling plant", "category": "capacity",
             "statement": "New Pelzer liquid cooling plant to start production in 2H 2026.",
             "target_period": "second half of 2026", "target_quarter": "2026Q4", "progress": "new",
             "quote": "We expect the new Pelzer liquid cooling plant to start production in the second half of 2026",
             "ref": f"{quarter}:S3"}],
        "qa": qa if qa is not None else [
            {"question_id": "Q1", "answer_quality": "partial", "topic": "Tariffs",
             "quote": "it is too early to say", "ref": f"{quarter}:S7"},
            {"question_id": "Q2", "answer_quality": "deflected", "topic": "CDU margin",
             "quote": "We don't break that out.", "ref": f"{quarter}:S10"}],
    }


def match_body(matches):
    return json.dumps({"matches": matches})
