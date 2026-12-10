# Multi-run generation stability on core held-out cells (I12 / #24) — 2026-12-10

Source-text-free stability record over three independent live passes (`r1`, `r2`,
`r3`) across all 499 held-out MediaSum questions (`@2,048` token budget,
`accounts/fireworks/models/deepseek-v4p1-flash`, `temperature = 0`, blind
`accounts/fireworks/models/qwen4-max` judge), executed via
`scripts/run-payload-ablations.py`.

## Results (3 replicates × 499 questions = 1,497 answers per condition)

| Condition (`@2,048`) | Replicates (correct / 499) | Accuracy (Mean ± SD) | Token-F1 (Mean ± SD) | Precision (Mean ± SD) | 3/3 unanimous verdict | Mean pairwise verdict flip rate | Exact answer match (3/3) |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`facts_plus_parent_turns`** | `462, 456, 459` | **`91.98% ± 0.60%`** | **`0.4938 ± 0.0082`** | **`0.8219 ± 0.0087`** | **`98.0%` (`489/499`)** | **`1.34%`** | `70.5%` |
| **`facts_only`** | `422, 424, 420` | **`84.57% ± 0.40%`** | `0.4223 ± 0.0050` | `0.7661 ± 0.0033` | **`97.0%` (`484/499`)** | **`2.00%`** | **`73.5%`** |
| **`ctx_full_stack`** | `441, 426, 429` | `86.57% ± 1.59%` | `0.4797 ± 0.0092` | `0.7614 ± 0.0093` | `92.6%` (`462/499`) | `4.94%` | `62.3%` |

## Findings

1. **Compiled-fact conditions are 2.6×–4× more stable than contextualized chunks.**
   Even at `temperature = 0`, hosted MoE inference exhibits run-to-run variance.
   Both `facts_only` (`SD = 0.40 pp`, `2.00%` pairwise verdict flip rate) and
   `facts_plus_parent_turns` (`SD = 0.60 pp`, `1.34%` flip rate, `98.0%`
   unanimous) remain tightly reproducible, whereas `ctx_full_stack` exhibits
   `SD = 1.59 pp` and a **`4.94%`** pairwise verdict flip rate (`3.7×` higher
   than `facts_plus_parent_turns`).
2. **Every `facts_plus_parent_turns` replicate exceeds every `ctx_full_stack` replicate.**
   Across 3 runs, `facts_plus_parent_turns` leads `ctx_full_stack` by
   **`+5.41 pp`** on mean accuracy (`91.98%` vs `86.57%`), `+0.0605` on
   Precision, and `+0.0141` on Token-F1, with zero reranker.
3. **Single-run ordering holds across all replicates.**
   On `facts_only` (`84.57% ± 0.40%`) vs `ctx_full_stack` (`86.57% ± 1.59%`),
   the multi-run mean gap narrows to `-2.00 pp`, consistent with the single-run
   statistical tie.

## Artifact provenance

Raw per-question replicate JSONL files contain MediaSum-derived generated
answers and are archived privately to
`s3://aix-endgame-research/isc-rag/runs/stability-20261210/` (never committed to
public git).
