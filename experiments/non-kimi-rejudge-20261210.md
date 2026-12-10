# Non-Kimi re-judging on core held-out cells (I6c / #13) — 2026-12-10

## Purpose

Per Section 9.2 of `experiments/i5a-calibration-20260726/PREREG_I5c_kappa_criteria.md`
and issue `#13`, re-judge the two core held-out `@2,048` cells (`facts@2,048` and
`ctx-full-stack@2,048`) with a judge model from an independent model family
(neither the Kimi K2.6 fact extractor nor the DeepSeek V4 Flash answer generator).
Stored answers, retrieved payloads, citations, and prompts are completely unchanged.

## Pre-declared configuration

- **Database:** frozen `sqldump-20260819` (`20260819-1620_isc_rag_full.dump`,
  SHA-256 `8efe7f1d0a4693571593a48f35e01d1cce616e822a7119951506fc216cbff04b`),
  verified counts (`facts = 85,195`, `embeddings = 99,873`, `answers = 28,968`).
- **Cells (n = 499 each, 998 total answers):**
  - `facts@2,048`: run `2f9634c4-726e-45e2-8e90-a59cea90dd3d`
  - `ctx-full-stack@2,048`: run `bfebee8c-6fa7-4cf2-8557-9995a9c7cc51`
- **Non-Kimi judge model:** `accounts/fireworks/models/qwen4-max` (Qwen family;
  `temperature = 0`, `response_format = json_object`, `reasoning_effort = "none"`,
  `max_tokens = 180`).
- **Harnesses:** unmodified `cmd/answer-judge` (correctness, key
  `judge_qwen4max_heldout500_v1`) and `cmd/answer-support-judge` (source support,
  key `source_support_qwen4max_heldout500_v1`).
- **Execution:** 10-item smoke test passed (`10/10`, 0 failures) followed by full
  pass (`988/988`, 0 failures); `998/998` complete on both keys. No human
  calibration labels were exposed to any prompt.
- **Metered judge token usage:**
  - Correctness (`998` calls): `177,718` prompt + `31,210` completion = `208,928` tokens
  - Source support (`998` calls): `610,086` prompt + `44,571` completion = `654,657` tokens
  - Total: `863,585` tokens.

## Results (n = 499 per cell)

| Cell | Kimi K2.6 correct [95% Wilson CI] | Qwen4-Max correct [95% Wilson CI] | Qwen4-Max supported | Qwen4-Max corr+supp |
|---|---:|---:|---:|---:|
| `facts@2,048` | 425/499 (85.2%) [0.818, 0.880] | **425/499 (85.2%)** [0.818, 0.880] | 424/499 (85.0%) | 418/499 (83.8%) |
| `ctx-full-stack@2,048` | 439/499 (88.0%) [0.848, 0.905] | **441/499 (88.4%)** [0.853, 0.909] | 439/499 (88.0%) | 436/499 (87.4%) |

### Paired McNemar tests (`facts@2,048` vs `ctx-full-stack@2,048`)

| Metric | Facts | Ctx full stack | Risk diff | Discordant (facts-only / ctx-only) | Exact two-sided p |
|---|---:|---:|---:|---:|---:|
| Kimi K2.6 correctness (original) | 425/499 | 439/499 | -0.0281 | 45 / 59 | 0.2022 |
| Qwen4-Max correctness | 425/499 | 441/499 | -0.0321 | 43 / 59 | 0.1371 |
| Qwen4-Max correct + supported | 418/499 | 436/499 | -0.0361 | 48 / 66 | 0.1109 |

### Inter-judge agreement (Kimi K2.6 vs Qwen4-Max)

| Scope | n | Raw agreement | Cohen's kappa | Both Yes | Kimi-only Yes | Qwen-only Yes | Both No |
|---|---:|---:|---:|---:|---:|---:|---:|
| `facts@2,048` correctness | 499 | 99.20% (495/499) | **0.9683** | 423 | 2 | 2 | 72 |
| `ctx-full-stack@2,048` correctness | 499 | 99.60% (497/499) | **0.9808** | 439 | 0 | 2 | 58 |
| **Pooled correctness** | **998** | **99.40% (992/998)** | **0.9740** | **862** | **2** | **4** | **130** |
| `facts@2,048` source support | 499 | 93.99% (469/499) | **0.7769** | 404 | 10 | 20 | 65 |
| `ctx-full-stack@2,048` source support | 499 | 96.19% (480/499) | **0.8263** | 427 | 7 | 12 | 53 |
| **Pooled source support** | **998** | **95.09% (949/998)** | **0.7995** | **831** | **17** | **32** | **118** |

## Findings

1. **No extractor-judge bias detected.** Kimi K2.6 and Qwen4-Max agree on **99.40%**
   of correctness verdicts (`κ = 0.9740`, n = 998). On `facts@2,048`, Kimi and
   Qwen4-Max produce the exact same accuracy (`425/499`, 85.17%) with symmetric
   disagreements (2 Kimi-only, 2 Qwen-only).
2. **Statistical tie holds under the independent judge.** Under Qwen4-Max,
   `facts@2,048` vs `ctx-full-stack@2,048` remains statistically indistinguishable
   on correctness (`425` vs `441`, exact McNemar `p = 0.137`) and on
   correct-and-supported (`418` vs `436`, `p = 0.111`).
3. **Source support agrees substantially** (`95.09%` raw agreement, `κ = 0.7995`),
   with Qwen4-Max slightly more lenient than Kimi on both cells (especially on
   `facts@2,048`: `424` vs `414` supported).

## Reproducibility

```sh
go run ./cmd/answer-judge \
  --runs 2f9634c4-726e-45e2-8e90-a59cea90dd3d,bfebee8c-6fa7-4cf2-8557-9995a9c7cc51 \
  --model accounts/fireworks/models/qwen4-max \
  --key judge_qwen4max_heldout500_v1 \
  --workers 12

go run ./cmd/answer-support-judge \
  --runs 2f9634c4-726e-45e2-8e90-a59cea90dd3d,bfebee8c-6fa7-4cf2-8557-9995a9c7cc51 \
  --model accounts/fireworks/models/qwen4-max \
  --key source_support_qwen4max_heldout500_v1 \
  --workers 12
```
