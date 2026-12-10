#!/usr/bin/env python3
"""Controlled payload & verbosity ablations on the 499 held-out questions (#11, #22).

Reuses the EXACT frozen retrieved fact ranking from `facts@2,048`
(`2f9634c4-726e-45e2-8e90-a59cea90dd3d`) so retrieval is held 100% constant
while isolating the answer-generation payload and prompt:

  facts_only               : compiled fact + verified quote (matched control)
  fact_key_parent_turns    : facts as index keys ONLY -> deduplicated parent turns
  facts_plus_parent_turns  : compiled fact + quote + deduplicated parent turn text (#11 4th arm)
  facts_complete_prompt    : same facts_only payload, 1-2 sentence complete-answer prompt (#22)

Supports blind judging with an independent model (default `qwen4-max`) and
judge-free SQuAD v1.1 token Precision/Recall/F1 scoring.

NOTE: Raw per-question JSONL files contain generated answers and must stay
outside public git (research-use only; archive to private R2). Use `--summarize`
to emit strictly source-text-free aggregate metrics and paired tests.

Usage:
  export DATABASE_URL="postgres://isc_rag:isc_rag@127.0.0.1:54330/isc_rag"
  uv run --with psycopg2-binary --with tiktoken --with requests --with scipy \
      scripts/run-payload-ablations.py --arm facts_only --workers 10 --out runs/facts_only.jsonl
"""
import argparse
import concurrent.futures
import json
import os
import re
import string
import sys
import time
from collections import Counter
from pathlib import Path

import psycopg2
import requests
import tiktoken
from scipy.stats import binomtest, wilcoxon

FACTS_RUN_ID = "2f9634c4-726e-45e2-8e90-a59cea90dd3d"
CTX_FULL_RUN_ID = "bfebee8c-6fa7-4cf2-8557-9995a9c7cc51"
DEFAULT_BASE = "https://fireworks.int.exe.xyz/inference/v1"
DEFAULT_GEN_MODEL = "accounts/fireworks/models/deepseek-v4p1-flash"
DEFAULT_JUDGE_MODEL = "accounts/fireworks/models/qwen4-max"

BASE_ANSWER_SYSTEM = (
    'Answer only from the supplied transcript sources. Return ONLY JSON with '
    'this exact schema: {"answer":"...","cited_source_ids":[1,2]}. '
    'cited_source_ids must contain only source IDs that directly support the '
    'answer; use [] when the sources do not establish an answer. When the '
    'sources do not establish an answer, set answer exactly to "Insufficient '
    'source evidence." Do not mention source IDs in answer.'
)

COMPLETE_ANSWER_SYSTEM = (
    BASE_ANSWER_SYSTEM
    + " Write a complete 1-2 sentence answer that includes the key supporting "
    "details, names, and qualifiers from the sources rather than a terse fragment."
)

JUDGE_SYSTEM = (
    'Judge semantic answer correctness. Return ONLY JSON: '
    '{"verdict":"correct"|"incorrect","reason":"brief"}. Mark correct when '
    'the generated answer directly answers the question consistently with the '
    'reference answer, even if it is shorter or differently worded. Mark '
    'incorrect if it changes the entity, number, attribution, polarity, or '
    'lacks an answer. Do not reward unsupported extra claims.'
)

_PUNCT = str.maketrans("", "", string.punctuation)
_ARTICLES = re.compile(r"\b(a|an|the)\b")


def normalise(s: str) -> str:
    if s is None:
        return ""
    s = s.lower().translate(_PUNCT)
    s = _ARTICLES.sub(" ", s)
    return " ".join(s.split())


def token_prf(pred: str, gold: str):
    p, g = normalise(pred).split(), normalise(gold).split()
    if not p or not g:
        v = float(p == g)
        return (v, v, v)
    common = Counter(p) & Counter(g)
    ov = sum(common.values())
    if ov == 0:
        return (0.0, 0.0, 0.0)
    pr = ov / len(p)
    rc = ov / len(g)
    return (pr, rc, 2 * pr * rc / (pr + rc))


def overlaps(a_s, a_e, b_s, b_e):
    return a_s <= b_e and a_e >= b_s


def build_context(arm, retrieved_facts, turns_cache, enc, budget=2048):
    parts = []
    packed = []
    used = 0
    seen_turns = set()
    sid = 0

    for f in retrieved_facts:
        doc_id = f["doc_id"]
        doc_ext = f["doc_ext"]
        ts, te = f["ts"], f["te"]

        if arm in ("facts_only", "facts_complete_prompt", "ctx_full_stack"):
            sid += 1
            block = f"[S{sid} document={doc_ext} turns={ts}-{te}]\nSOURCE TEXT: {f['text']}\n"
            if f["quote"]:
                spk = f" (speaker: {f['speaker']})" if f["speaker"] else ""
                block += f"VERIFIED QUOTE{spk}: {f['quote']}\n"
            block += "\n"
            meta = {"id": sid, "doc_id": doc_id, "ts": ts, "te": te}

        elif arm == "fact_key_parent_turns":
            # Expand fact to its parent turn(s), deduplicating already-packed turns
            new_ords = [o for o in range(ts, te + 1) if (doc_id, o) not in seen_turns]
            if not new_ords:
                continue
            turn_lines = []
            for o in new_ords:
                spk, ttxt = turns_cache.get((doc_id, o), ("", ""))
                turn_lines.append(f"{spk}: {ttxt}" if spk else ttxt)
            sid += 1
            block = (
                f"[S{sid} document={doc_ext} turns={min(new_ords)}-{max(new_ords)}]\n"
                f"SOURCE TEXT: {' '.join(turn_lines)}\n\n"
            )
            meta = {"id": sid, "doc_id": doc_id, "ts": min(new_ords), "te": max(new_ords), "ords": new_ords}

        elif arm == "facts_plus_parent_turns":
            # Include compiled fact + quote AND attach parent turn(s) if not already attached
            sid += 1
            block = f"[S{sid} document={doc_ext} turns={ts}-{te}]\nSOURCE TEXT: {f['text']}\n"
            if f["quote"]:
                spk = f" (speaker: {f['speaker']})" if f["speaker"] else ""
                block += f"VERIFIED QUOTE{spk}: {f['quote']}\n"
            new_ords = [o for o in range(ts, te + 1) if (doc_id, o) not in seen_turns]
            if new_ords:
                turn_lines = []
                for o in new_ords:
                    spk, ttxt = turns_cache.get((doc_id, o), ("", ""))
                    turn_lines.append(f"{spk}: {ttxt}" if spk else ttxt)
                block += f"PARENT TURN(S): {' '.join(turn_lines)}\n"
            block += "\n"
            meta = {"id": sid, "doc_id": doc_id, "ts": ts, "te": te, "ords": new_ords}
        else:
            raise ValueError(f"unknown arm {arm}")

        toks = enc.encode(block)
        if used + len(toks) > budget:
            if used == 0:
                rem = min(len(toks), budget)
                parts.append(enc.decode(toks[:rem]))
                used = rem
                packed.append(meta)
                for o in meta.get("ords", []):
                    seen_turns.add((doc_id, o))
            break
        used += len(toks)
        parts.append(block)
        packed.append(meta)
        for o in meta.get("ords", []):
            seen_turns.add((doc_id, o))

    return "".join(parts), packed, used


def chat_json(base, headers, model, system, user, max_tokens=600):
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        "reasoning_effort": "none",
    }
    last_err = None
    for attempt in range(4):
        try:
            r = requests.post(f"{base}/chat/completions", headers=headers, json=payload, timeout=120)
            if r.status_code == 200:
                d = r.json()
                txt = d["choices"][0]["message"]["content"]
                return txt, d.get("usage") or {}
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as e:
            last_err = str(e)
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(last_err)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=["facts_only", "fact_key_parent_turns", "facts_plus_parent_turns", "facts_complete_prompt", "ctx_full_stack"])
    ap.add_argument("--gen-model", default=DEFAULT_GEN_MODEL)
    ap.add_argument("--judge-model", default=DEFAULT_JUDGE_MODEL)
    ap.add_argument("--budget", type=int, default=2048)
    ap.add_argument("--workers", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--skip-judge", action="store_true")
    ap.add_argument("--compare", default="", help="Path to baseline arm JSONL for paired stats")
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
        "SELECT id, external_id, text, COALESCE(reference_answer,'') FROM questions WHERE corpus_split='heldout-500-20260726' ORDER BY external_id"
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

    # Load frozen retrieved units for FACTS_RUN_ID (or CTX_FULL_RUN_ID for ctx_full_stack)
    src_run_id = CTX_FULL_RUN_ID if args.arm == "ctx_full_stack" else FACTS_RUN_ID
    cur.execute(
        """
        SELECT r.question_id, r.rank, su.document_id, d.external_id, su.turn_start, su.turn_end, su.text,
               COALESCE(proof.quote,''), COALESCE(proof.speaker_label,'')
        FROM retrievals r
        JOIN source_units su ON su.id=r.source_unit_id
        JOIN documents d ON d.id=su.document_id
        LEFT JOIN LATERAL (
            SELECT fe.quote, fe.speaker_label
            FROM facts f JOIN fact_evidence fe ON fe.fact_id=f.id
            WHERE su.representation='facts' AND f.document_id=su.document_id AND f.content_hash=su.content_hash
            ORDER BY fe.id LIMIT 1
        ) proof ON true
        WHERE r.experiment_run_id=%s
        ORDER BY r.question_id, r.rank
        """,
        (src_run_id,),
    )
    ret_map = {}
    needed_docs = set()
    for qid, rank, doc_id, doc_ext, ts, te, text, quote, speaker in cur.fetchall():
        ret_map.setdefault(qid, []).append(
            {"rank": rank, "doc_id": doc_id, "doc_ext": doc_ext, "ts": ts, "te": te, "text": text, "quote": quote, "speaker": speaker}
        )
        needed_docs.add(doc_id)

    turns_cache = {}
    if args.arm in ("fact_key_parent_turns", "facts_plus_parent_turns"):
        cur.execute(
            "SELECT document_id, ordinal, COALESCE(speaker_label,''), text FROM turns WHERE document_id = ANY(%s::uuid[])",
            (list(needed_docs),),
        )
        for doc_id, ordinal, spk, txt in cur.fetchall():
            turns_cache[(doc_id, ordinal)] = (spk, txt)
    conn.close()

    enc = tiktoken.get_encoding("cl100k_base")
    sys_prompt = COMPLETE_ANSWER_SYSTEM if args.arm == "facts_complete_prompt" else BASE_ANSWER_SYSTEM

    todo = [q for q in questions if q[1] not in done]
    if args.limit > 0:
        todo = todo[: args.limit]

    def run_one(qrow):
        qid, ext_id, qtext, ref = qrow
        ctx, packed, est_toks = build_context(args.arm, ret_map[qid], turns_cache, enc, args.budget)
        gold_spans = gold_map.get(qid, [])
        gold_packed = any(
            any(p["doc_id"] == gd and overlaps(p["ts"], p["te"], gts, gte) for gd, gts, gte in gold_spans)
            for p in packed
        )
        raw, usage = chat_json(base, headers, args.gen_model, sys_prompt, f"Question: {qtext}\n\nSources:\n{ctx}", 600)
        try:
            parsed = json.loads(raw)
            ans = (parsed.get("answer") or "").strip() or "Insufficient source evidence."
            cited = parsed.get("cited_source_ids") or []
        except Exception:
            ans = raw.strip() or "Insufficient source evidence."
            cited = []

        prec, rec, f1 = token_prf(ans, ref)
        verdict = None
        j_usage = {}
        if not args.skip_judge:
            j_user = json.dumps({"question": qtext, "reference_answer": ref, "generated_answer": ans})
            j_raw, j_usage = chat_json(base, headers, args.judge_model, JUDGE_SYSTEM, j_user, 180)
            try:
                jp = json.loads(j_raw)
                verdict = str(jp.get("verdict", "")).strip().lower()
            except Exception:
                verdict = "parse_error"

        return {
            "external_id": ext_id,
            "arm": args.arm,
            "gen_model": args.gen_model,
            "judge_model": args.judge_model if not args.skip_judge else None,
            "packed_sources": len(packed),
            "context_estimated_tokens": est_toks,
            "gold_packed": gold_packed,
            "prompt_tokens": int(usage.get("prompt_tokens", 0)),
            "completion_tokens": int(usage.get("completion_tokens", 0)),
            "total_tokens": int(usage.get("total_tokens", 0)),
            "answer_words": len(normalise(ans).split()),
            "abstained": ans == "Insufficient source evidence.",
            "cited_count": len(cited),
            "precision": prec,
            "recall": rec,
            "f1": f1,
            "judge_verdict": verdict,
            "judge_total_tokens": int(j_usage.get("total_tokens", 0)),
            "answer": ans,
        }

    if todo:
        with out_path.open("a") as f:
            with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
                for i, rec in enumerate(ex.map(run_one, todo), start=1):
                    f.write(json.dumps(rec) + "\n")
                    f.flush()
                    done[rec["external_id"]] = rec
                    if i % 50 == 0 or i == len(todo):
                        print(f"[{args.arm}] {i}/{len(todo)} (total {len(done)}/{len(questions)})", file=sys.stderr, flush=True)

    recs = list(done.values())
    n = len(recs)
    cor = sum(1 for r in recs if r["judge_verdict"] == "correct")
    summary = {
        "arm": args.arm,
        "gen_model": args.gen_model,
        "judge_model": args.judge_model if not args.skip_judge else None,
        "n": n,
        "gold_packed": sum(1 for r in recs if r["gold_packed"]),
        "gold_packed_rate": sum(1 for r in recs if r["gold_packed"]) / n if n else 0,
        "mean_packed_sources": sum(r["packed_sources"] for r in recs) / n if n else 0,
        "mean_prompt_tokens": sum(r["prompt_tokens"] for r in recs) / n if n else 0,
        "mean_completion_tokens": sum(r["completion_tokens"] for r in recs) / n if n else 0,
        "mean_answer_words": sum(r["answer_words"] for r in recs) / n if n else 0,
        "abstained": sum(1 for r in recs if r["abstained"]),
        "precision": sum(r["precision"] for r in recs) / n if n else 0,
        "recall": sum(r["recall"] for r in recs) / n if n else 0,
        "f1": sum(r["f1"] for r in recs) / n if n else 0,
        "judge_correct": cor,
        "judge_acc": cor / n if n else 0,
        "judge_errors": sum(1 for r in recs if r["judge_verdict"] not in ("correct", "incorrect") and not args.skip_judge),
    }

    if args.compare and Path(args.compare).exists():
        base_map = {}
        for line in Path(args.compare).read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                base_map[r["external_id"]] = r
        shared = sorted(set(done.keys()) & set(base_map.keys()))
        if shared:
            b10 = sum(1 for k in shared if done[k]["judge_verdict"] == "correct" and base_map[k]["judge_verdict"] != "correct")
            b01 = sum(1 for k in shared if done[k]["judge_verdict"] != "correct" and base_map[k]["judge_verdict"] == "correct")
            mcn_p = float(binomtest(min(b10, b01), b10 + b01, 0.5).pvalue) if (b10 + b01) > 0 else 1.0
            f1_diffs = [done[k]["f1"] - base_map[k]["f1"] for k in shared]
            w_p = float(wilcoxon(f1_diffs).pvalue) if any(d != 0 for d in f1_diffs) else 1.0
            summary["vs_baseline"] = {
                "shared_n": len(shared),
                "arm_only_correct": b10,
                "base_only_correct": b01,
                "acc_diff": (sum(1 for k in shared if done[k]["judge_verdict"] == "correct") - sum(1 for k in shared if base_map[k]["judge_verdict"] == "correct")) / len(shared),
                "mcnemar_exact_p": mcn_p,
                "f1_diff": sum(f1_diffs) / len(shared),
                "f1_wilcoxon_p": w_p,
            }

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
