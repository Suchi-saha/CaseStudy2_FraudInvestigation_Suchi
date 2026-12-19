"""Compare retrieval methods: BM25 (production) vs local dense embedding models.

Query sets: the two held-out sets (evidence) and the old golden set (contaminated, reference only).
Precedent labels come from the template each note was drawn from (same rule as run_eval.py).
Models run locally from the Hugging Face cache (no API calls). Writes reports/embedding_eval.json.

  python scripts/embedding_eval.py
"""
from __future__ import annotations

import json
import pathlib
import sqlite3
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "synthetic_data"))


from fraud_copilot.config import load_config, resolve  # noqa: E402
from generate_data import PRECEDENT_TEMPLATES  # noqa: E402

MODELS = {
    "all-MiniLM-L6-v2": "sentence-transformers/all-MiniLM-L6-v2",
    "bge-small-en-v1.5": "BAAI/bge-small-en-v1.5",
    "bge-base-en-v1.5": "BAAI/bge-base-en-v1.5",
}
BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
FAMILY_OF = {t: fam for fam, ts in PRECEDENT_TEMPLATES.items() for t in ts}
SETS = {
    "heldout_1": ROOT / "synthetic_data" / "heldout_retrieval.json",
    "heldout_2": ROOT / "synthetic_data" / "heldout_retrieval_2.json",
    "heldout_3": ROOT / "synthetic_data" / "heldout_retrieval_3.json",
    "heldout_4": ROOT / "synthetic_data" / "heldout_retrieval_4.json",
    "heldout_5": ROOT / "synthetic_data" / "heldout_retrieval_5.json",
    "golden_contaminated": ROOT / "synthetic_data" / "golden_retrieval.json",
}


def _fam_text(text: str, fam: str) -> bool:
    return FAMILY_OF.get(text) == fam


def main():
    from sentence_transformers import SentenceTransformer

    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    con = sqlite3.connect(db)
    clauses = con.execute("SELECT clause_id, section, rule_text, applies_to FROM policy_clauses").fetchall()
    notes = con.execute("SELECT note_id, customer_id, note_text FROM case_notes WHERE note_id LIKE 'NOTE-P%'").fetchall()
    con.close()
    note_docs = [n[2] for n in notes]
    clause_docs = [f"{c[1]} {c[2]}" for c in clauses]

    # BM25 (production): same indexes, channel filter and score cut-off as run_eval.retrieval_eval
    from fraud_copilot.agent import _load_indexes
    pidx, cidx = _load_indexes(db)
    ms = cfg["agent"]["retrieval_min_score"]
    loaded = {name: json.loads(path.read_text()) for name, path in SETS.items()}
    text_of = {n[0]: n[2] for n in notes}

    results = {"BM25 (production)": {}}
    for name, g in loaded.items():
        pq, prq = g["policy_queries"], g["precedent_queries"]
        p_hits = 0
        for q in pq:
            got = pidx.search(q["query"], q.get("channel", "card_not_present"), k=1, min_score=ms)
            p_hits += bool(got) and got[0]["clause_id"] == q["expected"]
        r_hits = 0
        for q in prq:
            hits, _ = cidx.search(q["query"], exclude_customer="NONE", k=1, min_score=ms)
            if hits:
                r_hits += _fam_text(text_of[hits[0]["precedent_id"]], q["expected_family"])
        results["BM25 (production)"][name] = {"policy_top1": p_hits, "precedent_top1": r_hits}

    for label, repo in MODELS.items():
        model = SentenceTransformer(repo)
        qpre = BGE_QUERY_PREFIX if "bge" in label else ""
        c_emb = model.encode(clause_docs, normalize_embeddings=True)
        n_emb = model.encode(note_docs, normalize_embeddings=True)
        results[label] = {}
        for name, g in loaded.items():
            pq, prq = g["policy_queries"], g["precedent_queries"]
            pq_emb = model.encode([qpre + q["query"] for q in pq], normalize_embeddings=True)
            prq_emb = model.encode([qpre + q["query"] for q in prq], normalize_embeddings=True)
            p_hits = 0
            for i, q in enumerate(pq):
                channel = q.get("channel", "card_not_present")
                allowed = [j for j, c in enumerate(clauses) if c[3] in ("all", channel)]
                sims = c_emb[allowed] @ pq_emb[i]
                p_hits += clauses[allowed[int(np.argmax(sims))]][0] == q["expected"]
            r_hits = sum(_fam_text(note_docs[int(np.argmax(n_emb @ prq_emb[i]))], q["expected_family"])
                         for i, q in enumerate(prq))
            results[label][name] = {"policy_top1": p_hits, "precedent_top1": r_hits}

    table = {method: {name: {"policy_top1": f"{v['policy_top1']}/{len(loaded[name]['policy_queries'])}",
                             "precedent_top1": f"{v['precedent_top1']}/{len(loaded[name]['precedent_queries'])}"}
                      for name, v in per_set.items()}
             for method, per_set in results.items()}
    out = {"note": "precedent labels from note templates; golden set is contaminated (reference only)",
           "results": table}
    (ROOT / "reports" / "embedding_eval.json").write_text(json.dumps(out, indent=2))
    for method, per_set in table.items():
        for name, v in per_set.items():
            print(f"{method:22} {name:20} policy top-1 {v['policy_top1']:>6}   precedent top-1 {v['precedent_top1']:>6}")


if __name__ == "__main__":
    main()
