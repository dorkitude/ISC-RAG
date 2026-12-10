#!/usr/bin/env python3
"""Unified ingest, index, and query cost accounting + break-even analysis (#15, #18).

Reads the frozen ISC-RAG PostgreSQL database and the 20-document extraction
replay artifact (`experiments/rejection-rate-sample-20260803/observed-result.json`),
and emits a strictly source-text-free accounting table in both raw tokens and
dated Fireworks serverless USD list prices.

Usage:
  export DATABASE_URL="postgres://isc_rag:isc_rag@127.0.0.1:54330/isc_rag"
  uv run --with psycopg2-binary --with tiktoken scripts/unified-cost-accounting.py
"""
import argparse
import json
import os
import sys
from pathlib import Path

import psycopg2
import tiktoken

CONTEXTUALIZE_PROMPT = (
    'You situate document excerpts for search indexing. Given a full interview '
    'transcript and one chunk from it, write 50-100 tokens of succinct context '
    'that situates the chunk within the overall document: name the '
    'programme/topic, the speakers involved and their roles, and what is being '
    'discussed when the chunk occurs, so the chunk is understandable and '
    'searchable on its own. Name people that the chunk refers to only by '
    'pronouns. Return ONLY JSON: {"context":"..."}.'
)

# Dated Fireworks serverless list prices (USD per 1M tokens)
PRICES = {
    "kimi_k2p6_in": 0.95,      # as of 2026-08-03 (observed-result.json)
    "kimi_k2p6_out": 4.00,     # as of 2026-08-03 (observed-result.json)
    "deepseek_v4_in": 0.30,    # standard serverless
    "deepseek_v4_out": 1.20,   # standard serverless
    "qwen3_rerank_in": 0.20,   # serverless reranker
    "nomic_embed_in": 0.008,   # nomic-embed-text-v1.5
}

RUNS = {
    "facts_2048": "2f9634c4-726e-45e2-8e90-a59cea90dd3d",
    "ctx_vector_2048": "d43882dc-7339-44ac-9cd0-75f67dfc669f",
    "ctx_hybrid_2048": "c916bb0a-81d1-4ffd-b555-0fed0b547cf4",
    "ctx_full_2048": "bfebee8c-6fa7-4cf2-8557-9995a9c7cc51",
    "facts_16384": "e1540d49-375a-4ebd-8385-98f2cb976156",
    "ctx_full_16384": "3fb83e2c-0f72-4909-8ea8-011c2255de55",
    "semantic_16384": "57ce84ee-cf8c-4863-a7cd-463ace593dff",
}


def reconstruct_contextualization(cur, enc, fixed_version: str, ctx_version: str, max_doc_chars: int = 120000):
    cur.execute(
        """
        SELECT su.document_id, su.turn_start, su.turn_end, su.char_start, su.text
        FROM source_units su
        WHERE su.representation='fixed' AND su.version=%s
        ORDER BY su.document_id, su.turn_start, su.char_start
        """,
        (fixed_version,),
    )
    fixed_units = cur.fetchall()

    cur.execute(
        """
        SELECT su.document_id, su.turn_start, su.turn_end, su.char_start, su.text
        FROM source_units su
        WHERE su.representation='fixed' AND su.version=%s
        """,
        (ctx_version,),
    )
    ctx_map = {(r[0], r[1], r[2], r[3]): r[4] for r in cur.fetchall()}

    transcript_tok_cache = {}
    sys_tok = len(enc.encode(CONTEXTUALIZE_PROMPT))
    wrapper_tok = len(enc.encode("<DOCUMENT>\n\n</DOCUMENT>\n\n<CHUNK>\n\n</CHUNK>"))

    total_doc_tok = 0
    total_chunk_tok = 0
    total_sys_tok = 0
    total_out_tok = 0
    matched = 0
    docs = set()

    for doc_id, ts, te, cs, fixed_text in fixed_units:
        docs.add(doc_id)
        if doc_id not in transcript_tok_cache:
            cur.execute(
                "SELECT COALESCE(speaker_label,''), text FROM turns WHERE document_id=%s ORDER BY ordinal",
                (doc_id,),
            )
            transcript = "".join(f"{spk}: {txt}\n" for spk, txt in cur.fetchall())
            if len(transcript) > max_doc_chars:
                transcript = transcript[:max_doc_chars]
            transcript_tok_cache[doc_id] = len(enc.encode(transcript))

        total_doc_tok += transcript_tok_cache[doc_id]
        total_chunk_tok += len(enc.encode(fixed_text))
        total_sys_tok += sys_tok + wrapper_tok

        ctx_text = ctx_map.get((doc_id, ts, te, cs))
        if ctx_text is not None:
            matched += 1
            if ctx_text.endswith(fixed_text):
                preamble = ctx_text[: len(ctx_text) - len(fixed_text)].strip()
            else:
                preamble = ctx_text.split("\n\n", 1)[0].strip()
            out_json = json.dumps({"context": preamble})
            total_out_tok += len(enc.encode(out_json))

    return {
        "documents": len(docs),
        "chunks": len(fixed_units),
        "matched_ctx_chunks": matched,
        "transcript_input_tokens": total_doc_tok,
        "chunk_input_tokens": total_chunk_tok,
        "system_input_tokens": total_sys_tok,
        "total_input_tokens": total_doc_tok + total_chunk_tok + total_sys_tok,
        "total_output_tokens": total_out_tok,
        "total_tokens": total_doc_tok + total_chunk_tok + total_sys_tok + total_out_tok,
    }


def count_unit_tokens(cur, enc, representation: str, version: str):
    cur.execute(
        """
        SELECT su.text, COALESCE(proof.quote, '')
        FROM source_units su
        LEFT JOIN LATERAL (
            SELECT fe.quote FROM facts f JOIN fact_evidence fe ON fe.fact_id=f.id
            WHERE su.representation='facts' AND f.document_id=su.document_id AND f.content_hash=su.content_hash
            ORDER BY fe.id LIMIT 1
        ) proof ON true
        WHERE su.representation=%s AND su.version=%s
        """,
        (representation, version),
    )
    rows = cur.fetchall()
    toks_text = [len(enc.encode(r[0])) for r in rows]
    toks_fact_quote = [
        len(enc.encode(f"Fact: {r[0]}\n\nSupporting quote: {r[1]}")) if r[1] else len(enc.encode(r[0]))
        for r in rows
    ]
    return {
        "units": len(rows),
        "total_tokens": sum(toks_fact_quote) if representation == "facts" else sum(toks_text),
        "mean_tokens": (sum(toks_fact_quote) / len(rows)) if (rows and representation == "facts") else ((sum(toks_text) / len(rows)) if rows else 0.0),
        "text_only_total_tokens": sum(toks_text),
        "fact_plus_quote_total_tokens": sum(toks_fact_quote),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo-root", default=".")
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        sys.exit("DATABASE_URL is required")

    replay_path = Path(args.repo_root) / "experiments/rejection-rate-sample-20260803/observed-result.json"
    replay = json.loads(replay_path.read_text())

    enc_o200k = tiktoken.get_encoding("o200k_base")
    enc_cl100k = tiktoken.get_encoding("cl100k_base")

    conn = psycopg2.connect(db_url)
    cur = conn.cursor()

    # 1. Contextualization ingest reconstruction (dev-100 and heldout-500)
    dev_ctx_o200k = reconstruct_contextualization(
        cur, enc_o200k, "fact-dev-sample-100-fixed-v1", "fact-dev-sample-100-ctx-v1"
    )
    ho_ctx_o200k = reconstruct_contextualization(
        cur, enc_o200k, "heldout500-v1", "heldout500-ctx-v1"
    )
    ho_ctx_cl100k = reconstruct_contextualization(
        cur, enc_cl100k, "heldout500-v1", "heldout500-ctx-v1"
    )

    # 2. Embedding ingest token counts (held-out 500)
    ho_facts_embed = count_unit_tokens(cur, enc_cl100k, "facts", "heldout500-turnwise-opinion-v1")
    ho_ctx_embed = count_unit_tokens(cur, enc_cl100k, "fixed", "heldout500-ctx-v1")
    ho_fixed_embed = count_unit_tokens(cur, enc_cl100k, "fixed", "heldout500-v1")

    # 3. Query embedding token counts (499 held-out questions)
    cur.execute("SELECT text FROM questions WHERE corpus_split='heldout-500-20260726' ORDER BY external_id")
    q_rows = cur.fetchall()
    q_toks = [len(enc_cl100k.encode(r[0])) for r in q_rows]
    query_embed = {
        "questions": len(q_rows),
        "total_tokens": sum(q_toks),
        "mean_tokens": sum(q_toks) / len(q_toks),
    }

    # 4. Metered answer-path usage for core held-out runs
    run_stats = {}
    for label, run_id in RUNS.items():
        cur.execute(
            """
            SELECT count(*),
                   sum((usage->>'prompt_tokens')::bigint),
                   sum((usage->>'completion_tokens')::bigint),
                   sum((usage->>'total_tokens')::bigint)
            FROM answers WHERE experiment_run_id=%s
            """,
            (run_id,),
        )
        n, pt, ct, tt = cur.fetchone()
        cur.execute(
            """
            SELECT count(*), count(DISTINCT question_id)
            FROM retrievals WHERE experiment_run_id=%s
            """,
            (run_id,),
        )
        ret_rows, ret_qs = cur.fetchone()
        run_stats[label] = {
            "run_id": run_id,
            "answers": int(n),
            "prompt_tokens_total": int(pt),
            "completion_tokens_total": int(ct),
            "total_tokens_total": int(tt),
            "mean_prompt_tokens": float(pt) / n,
            "mean_completion_tokens": float(ct) / n,
            "mean_total_tokens": float(tt) / n,
            "retrievals_per_query": float(ret_rows) / ret_qs if ret_qs else 0.0,
        }

    # 5. Inspect actual retrieved candidate token lengths for ctx_full_2048 & ctx_hybrid_2048
    # Note: in evaluate.go, retrieve() fetches fetchK = max(TopK, RerankCandidates) = 300
    # and passes ALL fetched candidates to client.Rerank()! Verify exact token totals
    # for top-50 vs top-300 candidates on ctx_hybrid_2048 (the exact pre-rerank list).
    cur.execute(
        """
        SELECT r.question_id, r.rank, su.text
        FROM retrievals r JOIN source_units su ON su.id=r.source_unit_id
        WHERE r.experiment_run_id=%s
        ORDER BY r.question_id, r.rank
        """,
        (RUNS["ctx_hybrid_2048"],),
    )
    top50_toks, top300_toks = 0, 0
    top50_n, top300_n = 0, 0
    for qid, rank, txt in cur.fetchall():
        t = len(enc_cl100k.encode(txt))
        top300_toks += t
        top300_n += 1
        if rank <= 50:
            top50_toks += t
            top50_n += 1
    rerank_cand_stats = {
        "top50_total_doc_tokens_499q": top50_toks,
        "top50_mean_doc_tokens_per_query": top50_toks / len(q_rows),
        "top50_mean_tokens_per_candidate": top50_toks / top50_n,
        "top300_total_doc_tokens_499q": top300_toks,
        "top300_mean_doc_tokens_per_query": top300_toks / len(q_rows),
        "top300_mean_tokens_per_candidate": top300_toks / top300_n,
    }

    # 6. Extrapolated 500-doc fact extraction (from 20-doc metered replay)
    obs = replay["observation"]
    scale = 500.0 / obs["documents"]
    fact_extract_500 = {
        "basis": "extrapolated_from_20doc_replay",
        "prompt_tokens": int(round(obs["prompt_tokens"] * scale)),
        "completion_tokens": int(round(obs["completion_tokens"] * scale)),
        "total_tokens": int(round((obs["prompt_tokens"] + obs["completion_tokens"]) * scale)),
        "usd": (
            obs["prompt_tokens"] * scale * PRICES["kimi_k2p6_in"]
            + obs["completion_tokens"] * scale * PRICES["kimi_k2p6_out"]
        ) / 1e6,
    }

    # 7. Unified 500-doc USD & token accounting + break-even (facts@2048 vs ctx-full-stack@2048)
    facts_ingest_tok = fact_extract_500["total_tokens"] + ho_facts_embed["total_tokens"]
    facts_ingest_usd = fact_extract_500["usd"] + ho_facts_embed["total_tokens"] * PRICES["nomic_embed_in"] / 1e6

    ctx_ingest_tok = ho_ctx_o200k["total_tokens"] + ho_ctx_embed["total_tokens"]
    ctx_ingest_usd = (
        ho_ctx_o200k["total_input_tokens"] * PRICES["deepseek_v4_in"]
        + ho_ctx_o200k["total_output_tokens"] * PRICES["deepseek_v4_out"]
        + ho_ctx_embed["total_tokens"] * PRICES["nomic_embed_in"]
    ) / 1e6

    facts_q_tok = run_stats["facts_2048"]["mean_total_tokens"] + query_embed["mean_tokens"]
    facts_q_usd = (
        run_stats["facts_2048"]["mean_prompt_tokens"] * PRICES["deepseek_v4_in"]
        + run_stats["facts_2048"]["mean_completion_tokens"] * PRICES["deepseek_v4_out"]
        + query_embed["mean_tokens"] * PRICES["nomic_embed_in"]
    ) / 1e6

    breakeven = {}
    for scenario, rerank_tok_per_q in [
        ("rerank_50_candidates_est", rerank_cand_stats["top50_mean_doc_tokens_per_query"]),
        ("rerank_300_candidates_est", rerank_cand_stats["top300_mean_doc_tokens_per_query"]),
    ]:
        ctx_q_tok = run_stats["ctx_full_2048"]["mean_total_tokens"] + query_embed["mean_tokens"] + rerank_tok_per_q
        ctx_q_usd = (
            run_stats["ctx_full_2048"]["mean_prompt_tokens"] * PRICES["deepseek_v4_in"]
            + run_stats["ctx_full_2048"]["mean_completion_tokens"] * PRICES["deepseek_v4_out"]
            + query_embed["mean_tokens"] * PRICES["nomic_embed_in"]
            + rerank_tok_per_q * PRICES["qwen3_rerank_in"]
        ) / 1e6
        be_tok_q = (facts_ingest_tok - ctx_ingest_tok) / (ctx_q_tok - facts_q_tok)
        be_usd_q = (facts_ingest_usd - ctx_ingest_usd) / (ctx_q_usd - facts_q_usd)
        breakeven[scenario] = {
            "ctx_query_tokens": ctx_q_tok,
            "facts_query_tokens": facts_q_tok,
            "query_token_ratio": ctx_q_tok / facts_q_tok,
            "ctx_query_usd": ctx_q_usd,
            "facts_query_usd": facts_q_usd,
            "query_usd_ratio": ctx_q_usd / facts_q_usd,
            "breakeven_queries_tokens": be_tok_q,
            "breakeven_queries_per_doc_tokens": be_tok_q / 500.0,
            "breakeven_queries_usd": be_usd_q,
            "breakeven_queries_per_doc_usd": be_usd_q / 500.0,
        }

    # 8. Index metadata from pg_indexes
    cur.execute(
        "SELECT indexname, indexdef FROM pg_indexes WHERE tablename='embeddings' ORDER BY indexname"
    )
    indexes = [{"name": r[0], "def": r[1]} for r in cur.fetchall()]

    out = {
        "dev_100_contextualization_o200k": dev_ctx_o200k,
        "heldout_500_contextualization_o200k": ho_ctx_o200k,
        "heldout_500_contextualization_cl100k": ho_ctx_cl100k,
        "heldout_500_fact_extraction_extrapolated": fact_extract_500,
        "heldout_500_embeddings_cl100k": {
            "facts": ho_facts_embed,
            "ctx_chunks": ho_ctx_embed,
            "fixed_chunks": ho_fixed_embed,
            "query_499": query_embed,
        },
        "heldout_runs_metered": run_stats,
        "rerank_candidate_doc_tokens_cl100k": rerank_cand_stats,
        "totals_500_docs": {
            "facts_ingest_tokens": facts_ingest_tok,
            "facts_ingest_usd": facts_ingest_usd,
            "ctx_ingest_tokens": ctx_ingest_tok,
            "ctx_ingest_usd": ctx_ingest_usd,
            "ingest_token_ratio": facts_ingest_tok / ctx_ingest_tok,
            "ingest_usd_ratio": facts_ingest_usd / ctx_ingest_usd,
        },
        "breakeven_facts2048_vs_ctxfull2048": breakeven,
        "prices_usd_per_1m": PRICES,
        "embedding_indexes": indexes,
    }

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
