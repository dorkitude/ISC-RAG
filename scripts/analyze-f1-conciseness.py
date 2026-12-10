#!/usr/bin/env python3
"""Decompose the token-F1 deficit (conciseness vs. missing info), failure taxonomy,
and question-type / phrasing-bias audit on the 499 held-out MediaSum questions.

Addresses #22 (I10) and #23 (I11 Part 1). Outputs strictly source-text-free
aggregate statistics and question IDs only.

Usage:
  export DATABASE_URL="postgres://isc_rag:isc_rag@127.0.0.1:54330/isc_rag"
  uv run --with psycopg2-binary scripts/analyze-f1-conciseness.py
"""
import argparse
import json
import os
import re
import string
import sys
from collections import Counter, defaultdict
from pathlib import Path

import psycopg2

_PUNCT = str.maketrans("", "", string.punctuation)
_ARTICLES = re.compile(r"\b(a|an|the)\b")
_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "for", "with", "at", "by", "from", "as",
    "that", "this", "it", "he", "she", "they", "we", "you", "i",
    "and", "or", "but", "if", "so", "did", "do", "does", "what", "who",
    "when", "where", "why", "how", "which", "about", "into", "had", "has", "have",
}

RUNS = {
    "facts_2048": "2f9634c4-726e-45e2-8e90-a59cea90dd3d",
    "ctx_full_2048": "bfebee8c-6fa7-4cf2-8557-9995a9c7cc51",
    "semantic_2048": "c6b10ae2-e9b7-4ecc-ab49-d76eb92834a0",
    "facts_16384": "e1540d49-375a-4ebd-8385-98f2cb976156",
    "ctx_full_16384": "3fb83e2c-0f72-4909-8ea8-011c2255de55",
}

NEG_RE = re.compile(r"\b(not|never|no|none|neither|without|refuse\w*|den(y|ied|ies)|fail\w*|lack\w*|cannot|can't|won't|didn't|doesn't|isn't|aren't|wasn't|weren't)\b", re.I)
TEMP_RE = re.compile(r"\b(when|year|date|month|day|before|after|during|until|since|how long|decade|century|age|old|timeline|first time|last time)\b", re.I)
OPIN_RE = re.compile(r"\b(think\w*|believ\w*|opinion\w*|argu\w*|claim\w*|criticiz\w*|feel\w*|view\w*|according to|say about|said about|describ\w*|characteriz\w*|predict\w*|expect\w*|suggest\w*|recommend\w*|advocat\w*|concern\w*|worr\w*|hope\w*)\b", re.I)
CAUSAL_RE = re.compile(r"^\s*(why|how)\b", re.I)


def normalise(s: str) -> str:
    if s is None:
        return ""
    s = s.lower().translate(_PUNCT)
    s = _ARTICLES.sub(" ", s)
    return " ".join(s.split())


def token_prf(pred: str, gold: str) -> tuple[float, float, float]:
    p, g = normalise(pred).split(), normalise(gold).split()
    if not p or not g:
        v = float(p == g)
        return (v, v, v)
    common = Counter(p) & Counter(g)
    overlap = sum(common.values())
    if overlap == 0:
        return (0.0, 0.0, 0.0)
    prec = overlap / len(p)
    rec = overlap / len(g)
    return (prec, rec, 2 * prec * rec / (prec + rec))


def content_tokens(s: str) -> list[str]:
    return [t for t in normalise(s).split() if t not in _STOPWORDS and len(t) > 1]


def overlap_recall(query_toks: list[str], target_toks: list[str]) -> float:
    if not query_toks:
        return 0.0
    tset = set(target_toks)
    return sum(1 for t in set(query_toks) if t in tset) / len(set(query_toks))


def bigram_overlap(query_toks: list[str], target_toks: list[str]) -> float:
    qbg = set(zip(query_toks, query_toks[1:]))
    if not qbg:
        return 0.0
    tbg = set(zip(target_toks, target_toks[1:]))
    return len(qbg & tbg) / len(qbg)


def overlaps(a_start, a_end, b_start, b_end) -> bool:
    return a_start <= b_end and a_end >= b_start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        sys.exit("DATABASE_URL is required")

    conn = psycopg2.connect(db_url)
    cur = conn.cursor()

    # Load 499 held-out questions & gold evidence
    cur.execute(
        """
        SELECT q.id, q.external_id, q.question_type, q.text, COALESCE(q.reference_answer,'')
        FROM questions q
        WHERE q.corpus_split='heldout-500-20260726'
        ORDER BY q.external_id
        """
    )
    questions = {}
    for qid, ext_id, qtype, text, ref in cur.fetchall():
        questions[qid] = {
            "id": qid,
            "external_id": ext_id,
            "question_type": qtype,
            "text": text,
            "ref": ref,
            "gold": [],
        }

    cur.execute(
        """
        SELECT ge.question_id, ge.document_id, d.external_id, ge.turn_start, ge.turn_end
        FROM gold_evidence ge
        JOIN questions q ON q.id=ge.question_id
        JOIN documents d ON d.id=ge.document_id
        WHERE q.corpus_split='heldout-500-20260726'
        ORDER BY ge.question_id, ge.turn_start
        """
    )
    for qid, doc_id, doc_ext, ts, te in cur.fetchall():
        if qid in questions:
            questions[qid]["gold"].append((doc_id, doc_ext, ts, te))

    # Load answers & citations for target runs
    answers = defaultdict(dict)
    for label, run_id in RUNS.items():
        cur.execute(
            """
            SELECT a.question_id, a.text, a.citations, a.usage
            FROM answers a
            WHERE a.experiment_run_id=%s
            """,
            (run_id,),
        )
        for qid, text, citations, usage in cur.fetchall():
            if isinstance(citations, str):
                citations = json.loads(citations)
            if isinstance(usage, str):
                usage = json.loads(usage)
            kimi = (usage.get("judge_kimi_heldout500_v1") or {}).get("verdict")
            supp = (usage.get("source_support_kimi_heldout500_v1") or {}).get("verdict")
            answers[label][qid] = {
                "text": text,
                "citations": citations,
                "kimi": kimi,
                "supp": supp,
                "words": len(normalise(text).split()),
                "abstained": text.strip() == "Insufficient source evidence.",
            }

    # Preload top-300 retrieved gold hits for facts_2048 and ctx_full_2048
    retrieved_gold = {}
    for label in ("facts_2048", "ctx_full_2048"):
        cur.execute(
            """
            SELECT DISTINCT ge.question_id
            FROM gold_evidence ge
            JOIN retrievals r ON r.question_id=ge.question_id AND r.experiment_run_id=%s
            JOIN source_units su ON su.id=r.source_unit_id
            WHERE su.document_id=ge.document_id
              AND su.turn_start<=ge.turn_end AND su.turn_end>=ge.turn_start
            """,
            (RUNS[label],),
        )
        retrieved_gold[label] = {r[0] for r in cur.fetchall()}

    # Check whether ANY compiled fact exists in heldout500-turnwise-opinion-v1 overlapping gold_evidence
    cur.execute(
        """
        SELECT DISTINCT ge.question_id
        FROM gold_evidence ge
        JOIN questions q ON q.id=ge.question_id
        JOIN source_units su ON su.document_id=ge.document_id
        WHERE q.corpus_split='heldout-500-20260726'
          AND su.representation='facts' AND su.version='heldout500-turnwise-opinion-v1'
          AND su.turn_start<=ge.turn_end AND su.turn_end>=ge.turn_start
        """
    )
    has_gold_fact = {r[0] for r in cur.fetchall()}

    # Helper: did packed sources overlap gold?
    def packed_has_gold(qid, label):
        gold = questions[qid]["gold"]
        cits = answers[label][qid]["citations"] or {}
        for src in cits.get("retrieved") or []:
            doc_ext = src.get("document_id")
            ts, te = src.get("turn_start", -1), src.get("turn_end", -1)
            for _, g_ext, g_ts, g_te in gold:
                if doc_ext == g_ext and overlaps(ts, te, g_ts, g_te):
                    return True
        return False

    # 1. Quadrant decomposition of facts_2048 vs ctx_full_2048
    quads = defaultdict(list)
    for qid, q in questions.items():
        fa = answers["facts_2048"][qid]
        ca = answers["ctx_full_2048"][qid]
        fp, fr, ff = token_prf(fa["text"], q["ref"])
        cp, cr, cf = token_prf(ca["text"], q["ref"])
        key = f"facts_{fa['kimi']}__ctx_{ca['kimi']}"
        quads[key].append(
            {
                "qid": qid,
                "ext_id": q["external_id"],
                "fp": fp, "fr": fr, "ff": ff, "fw": fa["words"], "f_abstain": fa["abstained"],
                "cp": cp, "cr": cr, "cf": cf, "cw": ca["words"], "c_abstain": ca["abstained"],
                "f_has_gold_fact": qid in has_gold_fact,
                "f_ret_gold": qid in retrieved_gold["facts_2048"],
                "f_packed_gold": packed_has_gold(qid, "facts_2048"),
                "c_ret_gold": qid in retrieved_gold["ctx_full_2048"],
                "c_packed_gold": packed_has_gold(qid, "ctx_full_2048"),
                "ref_words": len(normalise(q["ref"]).split()),
            }
        )

    quad_summary = {}
    total_n = len(questions)
    for k, items in sorted(quads.items()):
        n = len(items)
        mean_ff = sum(x["ff"] for x in items) / n
        mean_cf = sum(x["cf"] for x in items) / n
        f1_contrib = sum(x["ff"] - x["cf"] for x in items) / total_n
        rec_contrib = sum(x["fr"] - x["cr"] for x in items) / total_n
        quad_summary[k] = {
            "n": n,
            "share": n / total_n,
            "facts_prec": sum(x["fp"] for x in items) / n,
            "facts_rec": sum(x["fr"] for x in items) / n,
            "facts_f1": mean_ff,
            "facts_words": sum(x["fw"] for x in items) / n,
            "facts_abstained": sum(1 for x in items if x["f_abstain"]),
            "ctx_prec": sum(x["cp"] for x in items) / n,
            "ctx_rec": sum(x["cr"] for x in items) / n,
            "ctx_f1": mean_cf,
            "ctx_words": sum(x["cw"] for x in items) / n,
            "ctx_abstained": sum(1 for x in items if x["c_abstain"]),
            "mean_f1_diff_within_quad": mean_ff - mean_cf,
            "contribution_to_overall_f1_diff": f1_contrib,
            "contribution_to_overall_rec_diff": rec_contrib,
            "facts_gold_fact_exists": sum(1 for x in items if x["f_has_gold_fact"]),
            "facts_gold_retrieved_top300": sum(1 for x in items if x["f_ret_gold"]),
            "facts_gold_packed_2048": sum(1 for x in items if x["f_packed_gold"]),
            "ctx_gold_retrieved_top300": sum(1 for x in items if x["c_ret_gold"]),
            "ctx_gold_packed_2048": sum(1 for x in items if x["c_packed_gold"]),
        }

    # Detailed mechanical funnel on the 59 facts_incorrect__ctx_correct items
    ctx_wins = quads["facts_incorrect__ctx_correct"]
    facts_loss_funnel = {
        "total": len(ctx_wins),
        "no_fact_extracted_on_gold_turn": sum(1 for x in ctx_wins if not x["f_has_gold_fact"]),
        "fact_exists_but_missed_top300": sum(1 for x in ctx_wins if x["f_has_gold_fact"] and not x["f_ret_gold"]),
        "fact_retrieved_but_not_packed_2048": sum(1 for x in ctx_wins if x["f_ret_gold"] and not x["f_packed_gold"]),
        "gold_fact_packed_2048_but_wrong_or_abstained": sum(1 for x in ctx_wins if x["f_packed_gold"]),
        "of_which_abstained_when_gold_packed": sum(1 for x in ctx_wins if x["f_packed_gold"] and x["f_abstain"]),
        "of_which_answered_wrong_when_gold_packed": sum(1 for x in ctx_wins if x["f_packed_gold"] and not x["f_abstain"]),
    }

    facts_wins = quads["facts_correct__ctx_incorrect"]
    ctx_loss_funnel = {
        "total": len(facts_wins),
        "ctx_missed_top300": sum(1 for x in facts_wins if not x["c_ret_gold"]),
        "ctx_retrieved_but_not_packed_2048": sum(1 for x in facts_wins if x["c_ret_gold"] and not x["c_packed_gold"]),
        "ctx_packed_2048_but_wrong_or_abstained": sum(1 for x in facts_wins if x["c_packed_gold"]),
        "of_which_abstained_when_gold_packed": sum(1 for x in facts_wins if x["c_packed_gold"] and x["c_abstain"]),
        "of_which_answered_wrong_when_gold_packed": sum(1 for x in facts_wins if x["c_packed_gold"] and not x["c_abstain"]),
    }

    # 2. Question-type stratification (multi-turn, negation, temporal, opinion, causal)
    strata = defaultdict(list)
    for qid, q in questions.items():
        gold = q["gold"]
        total_turns = sum(te - ts + 1 for _, _, ts, te in gold)
        n_spans = len(gold)
        strata["all"].append(qid)
        if total_turns == 1 and n_spans == 1:
            strata["single_turn_gold"].append(qid)
        else:
            strata["multi_turn_gold"].append(qid)
        if total_turns >= 3 or n_spans >= 2:
            strata["multi_turn_3plus_or_multispans"].append(qid)
        txt = q["text"]
        if NEG_RE.search(txt):
            strata["negation_marker"].append(qid)
        if TEMP_RE.search(txt):
            strata["temporal_marker"].append(qid)
        if OPIN_RE.search(txt):
            strata["opinion_attribution_marker"].append(qid)
        if CAUSAL_RE.search(txt):
            strata["causal_why_how"].append(qid)
        strata[f"db_qtype:{q['question_type']}"].append(qid)

    strata_summary = {}
    for sname, qids in sorted(strata.items()):
        n = len(qids)
        entry = {"n": n}
        for label in ("facts_2048", "ctx_full_2048", "semantic_2048"):
            cor = sum(1 for qid in qids if answers[label][qid]["kimi"] == "correct")
            prfs = [token_prf(answers[label][qid]["text"], questions[qid]["ref"]) for qid in qids]
            words = sum(answers[label][qid]["words"] for qid in qids) / n
            entry[label] = {
                "kimi_acc": cor / n,
                "kimi_correct": cor,
                "prec": sum(x[0] for x in prfs) / n,
                "rec": sum(x[1] for x in prfs) / n,
                "f1": sum(x[2] for x in prfs) / n,
                "words": words,
            }
        strata_summary[sname] = entry

    # 3. Lexical / phrasing overlap bias check (#23 / I11 Part 1):
    # Compare question content-token overlap with gold raw transcript turn(s) vs. gold compiled fact(s)
    turn_uni, fact_uni = [], []
    turn_bi, fact_bi = [], []
    for qid, q in questions.items():
        q_toks = content_tokens(q["text"])
        gold_turn_texts = []
        gold_fact_texts = []
        for doc_id, _, ts, te in q["gold"]:
            cur.execute(
                "SELECT text FROM turns WHERE document_id=%s AND ordinal BETWEEN %s AND %s ORDER BY ordinal",
                (doc_id, ts, te),
            )
            gold_turn_texts.extend(r[0] for r in cur.fetchall())
            cur.execute(
                """
                SELECT su.text FROM source_units su
                WHERE su.document_id=%s AND su.representation='facts'
                  AND su.version='heldout500-turnwise-opinion-v1'
                  AND su.turn_start<=%s AND su.turn_end>=%s
                """,
                (doc_id, te, ts),
            )
            gold_fact_texts.extend(r[0] for r in cur.fetchall())
        t_toks = content_tokens(" ".join(gold_turn_texts))
        f_toks = content_tokens(" ".join(gold_fact_texts))
        turn_uni.append(overlap_recall(q_toks, t_toks))
        fact_uni.append(overlap_recall(q_toks, f_toks))
        turn_bi.append(bigram_overlap(q_toks, t_toks))
        fact_bi.append(bigram_overlap(q_toks, f_toks))

    phrasing_bias = {
        "n": len(questions),
        "question_unigram_overlap_with_gold_turns": sum(turn_uni) / len(turn_uni),
        "question_unigram_overlap_with_gold_facts": sum(fact_uni) / len(fact_uni),
        "unigram_diff_facts_minus_turns": (sum(fact_uni) - sum(turn_uni)) / len(turn_uni),
        "question_bigram_overlap_with_gold_turns": sum(turn_bi) / len(turn_bi),
        "question_bigram_overlap_with_gold_facts": sum(fact_bi) / len(fact_bi),
        "bigram_diff_facts_minus_turns": (sum(fact_bi) - sum(turn_bi)) / len(turn_bi),
        "pct_questions_higher_unigram_overlap_with_facts": sum(1 for f, t in zip(fact_uni, turn_uni) if f > t) / len(turn_uni),
        "pct_questions_higher_unigram_overlap_with_turns": sum(1 for f, t in zip(fact_uni, turn_uni) if t > f) / len(turn_uni),
        "pct_questions_tied_unigram_overlap": sum(1 for f, t in zip(fact_uni, turn_uni) if f == t) / len(turn_uni),
    }

    out = {
        "quadrant_decomposition_2048": quad_summary,
        "facts_loss_funnel_59_ctx_only_correct": facts_loss_funnel,
        "ctx_loss_funnel_45_facts_only_correct": ctx_loss_funnel,
        "question_type_stratification": strata_summary,
        "question_phrasing_overlap_audit": phrasing_bias,
    }
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
