You maintain a "promise tracker" for {{TICKER}}. On its {{QUARTER}} earnings
call management made the commitments listed below. For each one, the tracker
retrieved up to {{K}} existing commitment records from earlier calls that might
be the same thing (names drift between calls: "the Pelzer plant", "our new
South Carolina facility" and "incremental liquid-cooling capacity in the US"
can all be one project).

Decide, for each new commitment, whether it refers to the SAME underlying
project/promise as one of its candidates.

Return ONLY a JSON object (no prose, no code fences) that validates against
this JSON schema:

{{SCHEMA}}

Rules:
- One entry per new commitment, `new_id` as given.
- `record_id` is the matching candidate's id, copied exactly, or null if none
  of its candidates is the same project. Never use an id that is not listed
  under that commitment.
- `confidence` (0–1) that it is the same project: ≥ 0.8 only when the
  location/product/deal is clearly the same; 0.5–0.8 when plausible but the
  wording is too vague to be sure; < 0.5 when it is probably different. A
  similar category alone (both "capacity") is not a match.
- A later or earlier date does NOT make it a different project — a slipped
  timeline is exactly what the tracker must catch.
- `reason`: one short sentence.

New commitments and their candidates:
<<<
{{PAIRS}}
>>>
