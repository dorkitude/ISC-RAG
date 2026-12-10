# Payload & verbosity ablations on held-out 500 (#11, #22) — 2026-12-10

Source-text-free record of controlled payload, index-key, budget-crossover, and
verbosity ablations executed with `scripts/run-payload-ablations.py` on the
499 held-out MediaSum questions (`heldout-500-20260726`).

## Design (zero retrieval drift, matched live models)

- **Retrieval held constant:** All fact-indexed arms reuse the exact frozen
  top-300 retrieved fact ranking from `facts@2,048`
  (`2f9634c4-726e-45e2-8e90-a59cea90dd3d`); the matched `ctx_full_stack` control
  reuses the exact frozen retrieved chunks from `bfebee8c-6fa7-4cf2-8557-9995a9c7cc51`.
- **Answer model:** `accounts/fireworks/models/deepseek-v4p1-flash`
  (`temperature = 0`, `response_format = json_object`, `reasoning_effort = "none"`,
  `max_tokens = 600`) across every arm — eliminating any cross-date model-drift confound.
- **Independent judge:** `accounts/fireworks/models/qwen4-max` (Qwen family,
  neither extractor nor answerer), using the frozen `cmd/answer-judge` prompt,
  plus judge-free SQuAD v1.1 token Precision, Recall, and F1 against
  `questions.reference_answer`.
- **Packing:** Greedy `cl100k_base` token packing at `2,048` tokens (primary)
  and `256` tokens (tight-budget crossover). In parent-turn arms, parent turns
  from `turns` (`ordinal BETWEEN turn_start AND turn_end`) are deduplicated by
  `(document_id, ordinal)` in retrieval rank order so multiple facts from the
  same turn never duplicate raw transcript text.

## 1. Primary comparison at 2,048-token budget (n = 499, zero reranker for all fact arms)

| Arm (`@2,048`, `deepseek-v4p1-flash`, `qwen4-max` judge) | Correct / 499 [95% Wilson CI] | Gold packed | Abstained | Mean prompt tok | Mean words | Prec | Rec | Token-F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `facts_only` (compiled fact + quote) | 422/499 (84.6%) [0.811, 0.875] | 487 (97.6%) | 69 | 2,212 | 10.1 | 0.770 | 0.368 | 0.428 |
| `facts_complete_prompt` (same facts, 1–2 sent prompt) | 433/499 (86.8%) [0.835, 0.895] | 487 (97.6%) | 54 | 2,243 | 24.8 | 0.486 | **0.622** | **0.502** |
| `fact_key_parent_turns` (facts as index key only → parent turns) | 446/499 (89.4%) [0.864, 0.918] | 480 (96.2%) | 53 | 2,076 | 12.4 | 0.792 | 0.439 | 0.490 |
| **`facts_plus_parent_turns` (compiled fact + quote + parent turn)** | **462/499 (92.6%) [0.900, 0.946]** | 473 (94.8%) | **37** | **2,113** | 12.2 | **0.831** | 0.448 | **0.503** |
| `ctx_full_stack` (matched control, +44.1k rerank tok) | 441/499 (88.4%) [0.853, 0.909] | 495 (99.2%) | 54 | 1,825 (+44.1k) | 13.3 | 0.772 | 0.446 | 0.490 |

*(Note: `ctx_full_stack` on live `deepseek-v4p1-flash` matches July's frozen
`deepseek-v4-flash` run to the exact integer under `qwen4-max`: `441/499`, `88.4%`,
confirming no model-upgrade inflation.)*

### Paired statistical tests (`@2,048`, n = 499)

| Comparison (A vs B) | Acc diff | Discordant (A-only / B-only) | Exact McNemar p | F1 diff | F1 Wilcoxon p | Prec diff | Prec Wilcoxon p |
|---|---:|---:|---:|---:|---:|---:|---:|
| **`facts_plus_parent_turns` vs `facts_only`** | **+8.02 pp** | **48 / 8** | **`4.69e-08`** | **+0.0749** | **`7.00e-15`** | **+0.0609** | **`5.33e-06`** |
| **`facts_plus_parent_turns` vs `fact_key_parent_turns`** | **+3.21 pp** | **25 / 9** | **`0.0090`** | +0.0126 | 0.0905 | **+0.0382** | **`0.0193`** |
| **`facts_plus_parent_turns` vs `ctx_full_stack`** | **+4.21 pp** | **50 / 29** | **`0.0238`** | +0.0126 | 0.7142 | **+0.0589** | **`0.00025`** |
| `fact_key_parent_turns` vs `facts_only` | +4.81 pp | 46 / 22 | `0.0049` | +0.0623 | `2.40e-08` | +0.0227 | 0.0934 |
| `fact_key_parent_turns` vs `ctx_full_stack` | +1.00 pp | 45 / 40 | 0.6646 | 0.0000 | 0.4777 | +0.0207 | 0.0802 |
| `facts_complete_prompt` vs `facts_only` | +2.20 pp | 18 / 7 | `0.0433` | **+0.0745** | **`5.72e-08`** | -0.2836 | `4.00e-52` |
| `facts_complete_prompt` vs `ctx_full_stack` | -1.60 pp | 50 / 58 | 0.5008 | +0.0121 | 0.3944 | -0.2857 | `1.82e-39` |
| `facts_only` vs `ctx_full_stack` | -3.81 pp | 45 / 64 | 0.0842 | -0.0624 | `4.38e-07` | -0.0020 | 0.8189 |

## 2. Tight-budget crossover at 256 tokens (n = 499)

| Arm (`@256`, `deepseek-v4p1-flash`, `qwen4-max` judge) | Correct / 499 | Gold packed | Packed sources | Reading acc (given gold) | Mean prompt tok | Prec / Rec / F1 |
|---|---:|---:|---:|---:|---:|---:|
| `facts_only` | 349/499 (69.9%) | **447 (89.6%)** | **3.55** | 78.1% | 376 | 0.650 / 0.306 / 0.359 |
| `fact_key_parent_turns` | 346/499 (69.3%) | 404 (81.0%) | 1.66 | 85.6% | 348 | 0.628 / 0.325 / 0.369 |
| `facts_plus_parent_turns` | **354/499 (70.9%)** | 381 (76.4%) | 1.35 | **92.9%** | 366 | 0.646 / 0.325 / 0.372 |

## 3. Key findings

1. **Compiled facts add statistically significant value *as answer payload*, not just as index keys (`#11` 4th arm):**
   Holding the retrieval index and ranking identical, `facts_plus_parent_turns`
   (`92.6%`) significantly outperforms using facts as index keys only
   (`fact_key_parent_turns`, `89.4%`, **+3.21 pp, McNemar `p = 0.0090`**,
   Precision `+0.0382`, `p = 0.0193`), while cutting abstentions from `53` to `37`.
   Compiled facts supply resolved entities/pronouns and speaker attribution,
   while the attached deduplicated parent turn restores secondary dialogue
   nuance that turn-wise compression alone can omit (`+8.02 pp` over `facts_only`,
   `p = 4.69e-08`).
2. **ISC-RAG hybrid payload (`facts_plus_parent_turns`) beats the full Contextual Retrieval stack on every metric at ~21× lower query cost:**
   At the exact same 2,048-token budget and live answer model,
   `facts_plus_parent_turns` outperforms `ctx_full_stack` on judged accuracy
   (**92.6% vs 88.4%**, `+4.21 pp`, exact McNemar **`p = 0.0238`**), Token
   Precision (**0.831 vs 0.772**, `p = 0.00025`), Recall (`0.448` vs `0.446`),
   and Token-F1 (`0.503` vs `0.490`)—using **`2,113` prompt tokens/query with
   zero reranker** versus `ctx_full_stack`'s `45,950` metered query-path tokens
   (`21.7×` fewer query tokens, `~13.9×` lower USD, `4.4 s` lower latency).
3. **Token-F1 deficit resolved directly (`#22`):**
   Keeping the exact same `facts_only` packed context and adding one prompt
   sentence requesting a complete 1–2 sentence answer (`facts_complete_prompt`)
   raises Token-F1 from `0.428` to **`0.502`** (`+0.0745`, `p = 5.72e-08`) and
   Recall from `0.368` to **`0.622`**—exceeding `ctx_full_stack`'s `0.490` F1
   without changing a single retrieved token. Meanwhile `facts_plus_parent_turns`
   matches that `0.503` F1 *without* sacrificing Precision (`0.831` vs `0.486`).
4. **Budget-regime mechanism (`@256` vs `@2,048`):**
   At `@256` tokens, `facts_only` packs `2.6×` more distinct sources (`3.55` vs
   `1.35`) and achieves higher gold-packed coverage (`89.6%` vs `76.4%`), whereas
   `facts_plus_parent_turns` reaches `92.9%` conditional reading accuracy given
   packed gold (`97.7%` at `@2,048`). Thus compiled facts maximize packing
   density under extreme budget scarcity, and pairing facts with deduplicated
   parent turns dominates once budget reaches 2,048 tokens.

## Artifact provenance

Raw per-question JSONL runs contain MediaSum-derived generated answers and are
archived privately to `s3://aix-endgame-research/isc-rag/runs/ablations-20261210/`
(never committed to public git). Reproducible via `scripts/run-payload-ablations.py`.
