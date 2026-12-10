# I9 — Pre-registered protocol for human semantic faithfulness audit of accepted compiled facts (#21)

*Pre-registered 2026-12-10 before any human label is collected.*

## 1. Purpose

Exact quotation matching verifies that a compiled fact's cited `quote` appears
verbatim in its target transcript turn, but does not verify semantic entailment.
External review specifically highlighted three risk categories among *accepted*
facts: **negation**, **temporal bounds**, and **speaker opinion attribution**.

## 2. Sampling frame and stratification (n = 150 accepted facts)

- **Population:** All `69,746` validated facts in `heldout500-turnwise-opinion-v1`
  across the 500 held-out MediaSum transcripts (`examples/heldout-500-20260726.txt`).
- **Deterministic seed:** `md5('i9-faithfulness-20261210:' || fact_id::text)`.
- **Stratified allocation (150 items total, at most 1 fact per document per stratum):**
  1. `negation` (**30 items**): fact or quote matches negation cues (`not`, `never`, `no`, `deny`, `refuse`, `without`, `fail`, `cannot`, contractions).
  2. `temporal` (**30 items**): fact or quote matches temporal cues (dates, years, `before`, `after`, `during`, `until`, `since`, durations).
  3. `opinion_attribution` (**30 items**): fact or quote matches opinion/stance/attribution cues (`believe`, `think`, `argue`, `claim`, `opinion`, `criticize`, `according to`, `feel`, `predict`).
  4. `general_random` (**60 items**): uniform random draw from remaining accepted facts (enables unbiased corpus-wide faithfulness estimation alongside oversampled risk strata).
- **Corpus-wide estimator:** Report both (a) raw faithfulness per stratum and
  (b) Horvitz–Thompson / post-stratified corpus-wide faithfulness with 95% Wilson
  and bootstrap confidence intervals.

## 3. Annotation rubric (two independent raters + adjudication)

For each item, raters see: (i) the compiled fact text, (ii) the cited verbatim
quote + speaker label, and (iii) the parent transcript turn (plus ±1 adjacent
turn for coreference context). Raters record:

1. **`quote_entails_fact`** (`Yes` / `No` / `Partial`): Does the cited quote (with
   turn speaker context) semantically entail the compiled fact without adding
   unsupported claims?
2. **`turn_faithful`** (`Yes` / `No` / `Partial`): Is the compiled fact factually
   accurate given the full parent turn and ±1 adjacent turns (including resolved
   pronouns and speaker attribution)?
3. **`error_category`** (if not `Yes`/`Yes`): `none`, `negation_flip`,
   `temporal_error`, `speaker_or_opinion_misattribution`, `coreference_error`,
   `overgeneralization_or_hallucination`, `other`.

## 4. Reporting & data governance

- Compute pre-adjudication inter-rater Cohen's κ and raw agreement across both
  dimensions, then adjudicate disagreements.
- **Data governance:** Because worksheet rows contain verbatim MediaSum turns
  and quotes, worksheets and completed CSVs stay in private storage
  (`s3://aix-endgame-research/isc-rag/i9-faithfulness/`). Only aggregate tables,
  error-category counts, and scripts are committed to public git.
