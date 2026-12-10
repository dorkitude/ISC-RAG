# Unified ingest, index, and query cost accounting + break-even analysis (#15, #18) — 2026-12-10

Source-text-free accounting over the **matched 500-document held-out corpus**
(`examples/heldout-500-20260726.txt`, 499 questions, 69,746 compiled facts,
1,485 fixed/contextualized chunks), combining:

1. Direct database reconstruction (`scripts/unified-cost-accounting.py`) from
   frozen `sqldump-20260819`.
2. Direct provider-metered reranking on all 499 held-out queries
   (`scripts/meter-heldout-reranker.py`, ledger committed at
   `experiments/heldout-reranker-metering-20261210.jsonl`).
3. Direct 20-document fact-extraction replay (`experiments/rejection-rate-sample-20260803/observed-result.json`),
   explicitly labelled as an extrapolation to 500 documents.

## 1. Read-path & index specification (#15)

Verified directly against `internal/retrieval/retrieve.go` and `pg_indexes` on `sqldump-20260819`:

- **Embedding model:** `nomic-ai/nomic-embed-text-v1.5`, **768 dimensions**, cosine distance (`<=>`).
- **Vector index:** PostgreSQL `pgvector` HNSW partial index per embedding model:
  `CREATE INDEX embeddings_hnsw_24993ba4f3b7 ON public.embeddings USING hnsw (((vector)::vector(768)) vector_cosine_ops) WHERE (model = 'nomic-ai/nomic-embed-text-v1.5')`.
- **Search depth control:** `SET LOCAL hnsw.ef_search = clamp(topK, 40, 1000)` per query transaction (300 for Frontier-XL runs).
- **Hybrid baseline (`ctx-hybrid` / `ctx-full-stack`):** Same 768d HNSW dense leg fused with PostgreSQL full-text search (`ts_rank_cd(to_tsvector('english', text), websearch_to_tsquery('english', query))`) via **Reciprocal Rank Fusion (RRF) at `k = 60`**.
- **Embedded text:** Facts embed `'Fact: ' || fact_text || '\n\nSupporting quote: ' || quote` (mean `32.85` `cl100k_base` tokens across 69,746 units = `2,291,051` tokens; fact text alone is `1,049,884` tokens). Contextualized chunks embed `preamble + "\n\n" + chunk` (mean `789.55` tokens across 1,485 units = `1,172,480` tokens). Held-out queries average `33.38` tokens (`16,657` tokens across 499 queries).

## 2. Two accounting corrections resolved

1. **Matched 500-document contextualization ingest cost (replaces 1.2M dev-100 figure):**
   Prior drafts compared 500-document held-out fact extraction (`26.33M` tokens)
   against the **100-document development** contextualization bill (`1.10M` under
   `o200k_base` / `~1.2M` DeepSeek tokens for 283 chunks). Reconstructing the
   **500-document held-out** contextualization pass (`1,485` `heldout500-v1`
   chunks using the frozen prompt in `internal/cli/contextualize.go`) yields:
   - **`7,224,346` tokens** under `o200k_base` (`5,908,041` transcript + `1,019,856` chunk + `158,895` system/wrapper input + `137,554` output) — or `7,374,829` under `cl100k_base`.
   - Including embeddings (`1,172,480` tokens), matched 500-doc contextualization ingest is **`8.40M` tokens** (`$2.30`), making the ingest token ratio **`3.41×`** (`28.62M` vs `8.40M`), not `~22×`.
2. **Direct provider-metered held-out reranking (`#18`, replacing dev-set 916/candidate estimate) & `evaluate.go` candidate-count disclosure:**
   - Executing Fireworks `/rerank` (`accounts/fireworks/models/qwen3-reranker-8b`) on all 499 held-out queries over the exact top-50 pre-rerank hybrid candidates (`c916bb0a`) measures:
     - **Total provider-metered prompt tokens:** **`22,018,668`** (`44,125.6` tokens/query; `882.5` tokens/candidate; `4,656.7` mean cached tokens/query).
     - **Latency:** median **`4,418 ms`**, mean **`5,084 ms`** per query.
     - **Gold coverage after top-50 rerank:** `486/499` (`97.4%`) packed at `@2,048` (`477/499` = `95.6%` top-1 gold hit), matching facts (`487/499`, `97.6%`).
   - *Harness disclosure:* In the frozen July `ctx-full-stack` runs (`bfebee8c`, `3fb83e2c`), `internal/evaluation/evaluate.go` computed `fetchK = max(TopK, RerankCandidates) = max(300, 50) = 300` and passed all `300` fetched hybrid candidates to `client.Rerank` (confirmed by `retrievals_per_query = 300.0`). Below we report the **conservative, protocol-intended 50-candidate metered cost** as our primary number (which is *more favorable* to the contextual baseline), and report the as-run 300-candidate bound separately.

## 3. Pricing basis (dated Fireworks serverless list prices, USD per 1M tokens)

| Model | Role | Input USD / 1M | Output USD / 1M | Source |
|---|---|---:|---:|---|
| `kimi-k2p6` | Fact extraction | `$0.95` | `$4.00` | Frozen `observed-result.json` (2026-08-03) |
| `deepseek-v4-flash` / `v4p1-flash` | Contextualization & answering | `$0.30` | `$1.20` | Fireworks standard serverless |
| `qwen3-reranker-8b` | Query-time reranking | `$0.20` | — | Fireworks serverless reranker |
| `nomic-embed-text-v1.5` | Corpus & query embedding | `$0.008` | — | Fireworks serverless embedding |

*Cross-model caveat:* Raw token totals combine tokens billed across different
models (`kimi-k2p6`, `deepseek-v4-flash`, `qwen3-reranker-8b`, and `nomic-embed-text-v1.5`).
Every total and break-even point is therefore reported in **both raw tokens and USD**.

## 4. Unified 500-document ingest, index, and query cost table

### One-time ingest + index cost (500 held-out documents)

| Stage | ISC-RAG Facts (`heldout500-turnwise-opinion-v1`) | Contextual Retrieval (`heldout500-ctx-v1`) | Basis |
|---|---:|---:|---|
| Semantic compilation / contextualization (input) | `24,076,200` tok (`$22.872`) | `7,086,792` tok (`$2.126`) | Facts: 20-doc metered replay × 25 (extrapolated); Ctx: `o200k_base` reconstruction over 1,485 chunks |
| Semantic compilation / contextualization (output) | `2,254,675` tok (`$9.019`) | `137,554` tok (`$0.165`) | Same |
| Corpus embedding (`nomic-embed-text-v1.5`) | `2,291,051` tok (`$0.018`) | `1,172,480` tok (`$0.009`) | Exact `cl100k_base` over 69,746 facts+quotes vs 1,485 ctx chunks |
| **Total one-time ingest + index** | **`28,621,926` tok (`$31.909`)** | **`8,396,826` tok (`$2.300`)** | **Ratio: `3.41×` tokens / `13.87×` USD** |

### Recurring per-query cost (`@2,048` budget, 499 held-out queries)

| Stage | `facts@2,048` (`2f9634c4`) | `ctx-full-stack@2,048` (50-cand metered) | Basis |
|---|---:|---:|---|
| Query embedding (`nomic-embed-text-v1.5`) | `33.4` tok (`$0.00000027`) | `33.4` tok (`$0.00000027`) | Exact `cl100k_base` mean over 499 questions |
| Reranking (`qwen3-reranker-8b`, top-50) | `0` tok (`$0.000000`) | `44,125.6` tok (`$0.008825`) | Direct Fireworks `/rerank` metering over all 499 queries |
| Answer generation prompt (`deepseek-v4-flash`) | `2,210.9` tok (`$0.000663`) | `1,823.6` tok (`$0.000547`) | Metered `answers.usage.prompt_tokens` |
| Answer generation completion (`deepseek-v4-flash`) | `22.0` tok (`$0.000026`) | `24.0` tok (`$0.000029`) | Metered `answers.usage.completion_tokens` |
| **Total recurring cost per query** | **`2,266.3` tok (`$0.000690`)** | **`46,006.6` tok (`$0.009401`)** | **Multiple: `20.30×` tokens / `13.63×` USD** |

*(Comparing prompt tokens only: `45,949.2` vs `2,210.9` = **`20.78×`**; median rerank latency adds **`4.42 s/query`** to `ctx-full-stack` vs `0 ms` for `facts`.)*

## 5. Break-even analysis across query volumes (500-document corpus)

Let $N$ be total queries served against the 500-document corpus ($q = N / 500$ queries per document).

| Reranking regime | Per-query savings (Ctx − Facts) | Break-even $N$ (500-doc corpus) | Break-even $q$ (queries / doc) |
|---|---:|---:|---:|
| **50 candidates (provider-metered, primary) — Tokens** | `43,740.3` tok/query | **`462` queries** | **`0.92` queries/doc** |
| **50 candidates (provider-metered, primary) — USD (uncached)** | `$0.008711` / query | **`3,399` queries** | **`6.80` queries/doc** |
| 50 candidates — USD if 10.6% observed rerank prefix cache billed at 0% | `$0.007780` / query | `3,806` queries | `7.61` queries/doc |
| 300 candidates (as-run `bfebee8c` upper bound) — Tokens | `~262,500` tok/query | `~77` queries | `~0.15` queries/doc |
| 300 candidates (as-run `bfebee8c` upper bound) — USD | `~$0.0525` / query | `~564` queries | `~1.13` queries/doc |

**Takeaway:** Under the conservative 50-candidate metered protocol and dated
list prices (fully accounting for `qwen3-reranker-8b` being cheaper per token
than `kimi-k2p6` and `deepseek-v4-flash`), ingest-time semantic compilation
reaches **token break-even at `<1` query per document (`0.92`)** and **dollar
break-even at `6.8` queries per document (`3,399` queries across the 500-doc
corpus)**—after which every query costs **`13.6×` less in USD (`20.3×` fewer
tokens)** with zero reranker latency and verified verbatim provenance.

## Reproducibility

```sh
export DATABASE_URL="postgres://isc_rag:isc_rag@127.0.0.1:54330/isc_rag"
uv run --with psycopg2-binary --with tiktoken scripts/unified-cost-accounting.py --repo-root .
uv run --with psycopg2-binary --with tiktoken --with requests \
  scripts/meter-heldout-reranker.py --candidates 50 --workers 10 \
  --out experiments/heldout-reranker-metering-20261210.jsonl
```
