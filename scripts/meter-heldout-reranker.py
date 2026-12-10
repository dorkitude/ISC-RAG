#!/usr/bin/env python3
"""Direct provider-metered reranking run on the 499 held-out queries (#18).

Reads the frozen pre-rerank hybrid candidates from `ctx-hybrid@2,048`
(`c916bb0a-81d1-4ffd-b555-0fed0b547cf4`), calls the Fireworks `/rerank` endpoint
with `accounts/fireworks/models/qwen3-reranker-8b` over the top-K candidates
(default 50), and logs exact provider-reported prompt/cached/total tokens,
latency, and post-rerank gold coverage at 2,048 and 16,384 token budgets.

All output rows are strictly source-text-free (IDs, counts, tokens, scores only).

Usage:
  export DATABASE_URL="postgres://isc_rag:isc_rag@127.0.0.1:54330/isc_rag"
  uv run --with psycopg2-binary --with tiktoken --with requests \
      scripts/meter-heldout-reranker.py --candidates 50 --workers 8 \
      --out experiments/heldout-reranker-metering-20261210.jsonl
"""
import argparse
import concurrent.futures
import json
import os
import sys
import time
from pathlib import Path

import psycopg2
import requests
import tiktoken

HYBRID_RUN_ID = "c916bb0a-81d1-4ffd-b555-0fed0b547cf4"
DEFAULT_BASE = "https://fireworks.int.exe.xyz/inference/v1"
DEFAULT_MODEL = "accounts/fireworks/models/qwen3-reranker-8b"


def overlaps(a_s, a_e, b_s, b_e):
    return a_s <= b_e and a_e >= b_s


def render_source(idx, doc_ext, ts, te, text):
    return f"[S{idx} document={doc_ext} turns={ts}-{te}]\nSOURCE TEXT: {text}\n\n"


def check_gold_packed(ranked_cands, gold_spans, enc, budget):
    used = 0
    for i, c in enumerate(ranked_cands):
        txt = render_source(i + 1, c["doc_ext"], c["ts"], c["te"], c["text"])
        toks = enc.encode(txt)
        if used + len(toks) > budget:
            if used == 0:
                used = min(len(toks), budget)
                for g_doc, g_ts, g_te in gold_spans:
                    if c["doc_id"] == g_doc and overlaps(c["ts"], c["te"], g_ts, g_te):
                        return True
            break
        used += len(toks)
        for g_doc, g_ts, g_te in gold_spans:
            if c["doc_id"] == g_doc and overlaps(c["ts"], c["te"], g_ts, g_te):
                return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidates", type=int, default=50)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        sys.exit("DATABASE_URL is required")
    base = os.environ.get("FIREWORKS_API_BASE", DEFAULT_BASE).rstrip("/")
    api_key = os.environ.get("FIREWORKS_API_KEY", "").strip()
    headers = {"Content-Type": "application/json"}
    if api_key and not base.endswith(".int.exe.xyz/inference/v1"):
        headers["Authorization"] = f"Bearer {api_key}"

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = {}
    if out_path.exists():
        for line in out_path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                done[rec["external_id"]] = rec

    conn = psycopg2.connect(db_url)
    cur = conn.cursor()

    cur.execute(
        "SELECT id, external_id, text FROM questions WHERE corpus_split='heldout-500-20260726' ORDER BY external_id"
    )
    questions = cur.fetchall()

    cur.execute(
        """
        SELECT ge.question_id, ge.document_id, ge.turn_start, ge.turn_end
        FROM gold_evidence ge JOIN questions q ON q.id=ge.question_id
        WHERE q.corpus_split='heldout-500-20260726'
        """
    )
    gold_map = {}
    for qid, doc_id, ts, te in cur.fetchall():
        gold_map.setdefault(qid, []).append((doc_id, ts, te))

    cur.execute(
        """
        SELECT r.question_id, r.rank, su.id, su.document_id, d.external_id, su.turn_start, su.turn_end, su.text
        FROM retrievals r
        JOIN source_units su ON su.id=r.source_unit_id
        JOIN documents d ON d.id=su.document_id
        WHERE r.experiment_run_id=%s AND r.rank <= %s
        ORDER BY r.question_id, r.rank
        """,
        (HYBRID_RUN_ID, args.candidates),
    )
    cand_map = {}
    for qid, rank, su_id, doc_id, doc_ext, ts, te, text in cur.fetchall():
        cand_map.setdefault(qid, []).append(
            {"rank": rank, "su_id": su_id, "doc_id": doc_id, "doc_ext": doc_ext, "ts": ts, "te": te, "text": text}
        )
    conn.close()

    todo = [q for q in questions if q[1] not in done]
    if args.limit > 0:
        todo = todo[: args.limit]

    enc = tiktoken.get_encoding("cl100k_base")

    def run_one(qrow):
        qid, ext_id, qtext = qrow
        cands = cand_map[qid]
        docs = [c["text"] for c in cands]
        payload = {"model": args.model, "query": qtext, "documents": docs}
        t0 = time.monotonic()
        last_err = None
        for attempt in range(4):
            try:
                r = requests.post(f"{base}/rerank", headers=headers, json=payload, timeout=120)
                if r.status_code == 200:
                    data = r.json()
                    break
                last_err = f"HTTP {r.status_code}: {r.text[:200]}"
            except Exception as e:
                last_err = str(e)
            time.sleep(1.5 * (attempt + 1))
        else:
            raise RuntimeError(f"{ext_id}: {last_err}")
        dt_ms = (time.monotonic() - t0) * 1000.0
        usage = data.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
        ranked = [cands[item["index"]] for item in data["data"]]
        gold_spans = gold_map.get(qid, [])
        first_gold_rank = None
        for idx, c in enumerate(ranked, start=1):
            if any(c["doc_id"] == gd and overlaps(c["ts"], c["te"], gts, gte) for gd, gts, gte in gold_spans):
                first_gold_rank = idx
                break
        pre_gold_rank = None
        for idx, c in enumerate(cands, start=1):
            if any(c["doc_id"] == gd and overlaps(c["ts"], c["te"], gts, gte) for gd, gts, gte in gold_spans):
                pre_gold_rank = idx
                break
        return {
            "external_id": ext_id,
            "candidates": len(cands),
            "prompt_tokens": int(usage.get("prompt_tokens", 0)),
            "cached_tokens": int(cached),
            "total_tokens": int(usage.get("total_tokens", 0)),
            "cl100k_doc_tokens": sum(len(enc.encode(d)) for d in docs),
            "cl100k_query_tokens": len(enc.encode(qtext)),
            "latency_ms": round(dt_ms, 1),
            "pre_rerank_gold_rank": pre_gold_rank,
            "post_rerank_gold_rank": first_gold_rank,
            "gold_packed_2048": check_gold_packed(ranked, gold_spans, enc, 2048),
            "gold_packed_16384": check_gold_packed(ranked, gold_spans, enc, 16384),
        }

    if todo:
        with out_path.open("a") as f:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
                for i, rec in enumerate(ex.map(run_one, todo), start=1):
                    f.write(json.dumps(rec) + "\n")
                    f.flush()
                    done[rec["external_id"]] = rec
                    if i % 50 == 0 or i == len(todo):
                        print(f"metered {i}/{len(todo)} (total {len(done)}/{len(questions)})", file=sys.stderr, flush=True)

    recs = list(done.values())
    n = len(recs)
    pt = sum(r["prompt_tokens"] for r in recs)
    ct = sum(r["cached_tokens"] for r in recs)
    cl_doc = sum(r["cl100k_doc_tokens"] for r in recs)
    lat = sorted(r["latency_ms"] for r in recs)
    summary = {
        "model": args.model,
        "candidates_per_query": args.candidates,
        "queries_metered": n,
        "total_prompt_tokens": pt,
        "mean_prompt_tokens_per_query": pt / n if n else 0,
        "mean_prompt_tokens_per_candidate": pt / sum(r["candidates"] for r in recs) if n else 0,
        "total_cached_tokens": ct,
        "mean_cached_tokens_per_query": ct / n if n else 0,
        "cl100k_mean_doc_tokens_per_query": cl_doc / n if n else 0,
        "median_latency_ms": lat[n // 2] if n else 0,
        "mean_latency_ms": sum(lat) / n if n else 0,
        "pre_rerank_gold_in_top_k": sum(1 for r in recs if r["pre_rerank_gold_rank"] is not None),
        "gold_packed_2048": sum(1 for r in recs if r["gold_packed_2048"]),
        "gold_packed_16384": sum(1 for r in recs if r["gold_packed_16384"]),
        "top1_gold_hits": sum(1 for r in recs if r["post_rerank_gold_rank"] == 1),
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
