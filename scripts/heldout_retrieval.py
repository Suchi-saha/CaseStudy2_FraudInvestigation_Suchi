"""Score retrieval on the held-out set (synthetic_data/heldout_retrieval.json) and the old golden set.

  python scripts/heldout_retrieval.py

The held-out set was written before scoring and is not used for tuning. Writes reports/heldout_retrieval.json.
"""
from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from fraud_copilot.config import load_config, resolve  # noqa: E402
from run_eval import retrieval_eval  # noqa: E402

HELDOUT = ROOT / "synthetic_data" / "heldout_retrieval.json"
HELDOUT_2 = ROOT / "synthetic_data" / "heldout_retrieval_2.json"
HELDOUT_3 = ROOT / "synthetic_data" / "heldout_retrieval_3.json"
HELDOUT_4 = ROOT / "synthetic_data" / "heldout_retrieval_4.json"
GOLDEN = ROOT / "synthetic_data" / "golden_retrieval.json"


def main():
    cfg = load_config()
    db = resolve(cfg["data"]["db_path"])
    held = retrieval_eval(db, cfg, HELDOUT)
    held2 = retrieval_eval(db, cfg, HELDOUT_2)
    held3 = retrieval_eval(db, cfg, HELDOUT_3)
    held4 = retrieval_eval(db, cfg, HELDOUT_4)
    old = retrieval_eval(db, cfg, GOLDEN)
    strip = lambda r: {k: v for k, v in r.items() if not k.endswith("_detail")}
    out = {"heldout": strip(held), "heldout_2": strip(held2),
           "heldout_3": strip(held3),
           "heldout_4": strip(held4),
           "golden_contaminated": strip(old),
           "heldout_2_detail": {"policy": held2["policy_detail"], "precedent": held2["precedent_detail"]},
           "heldout_detail": {"policy": held["policy_detail"], "precedent": held["precedent_detail"]}}
    (ROOT / "reports" / "heldout_retrieval.json").write_text(json.dumps(out, indent=2))
    print(json.dumps({"heldout": out["heldout"], "heldout_2": out["heldout_2"], "heldout_3": out["heldout_3"], "heldout_4": out["heldout_4"]}, indent=2))
    for d in held3["policy_detail"]:
        if d["expected"] not in d["top_k"][:1]:
            print("SET3 POLICY MISS:", d["expected"], "| top-k:", d["top_k"], "|", d["query"])
    for d in held3["precedent_detail"]:
        if not d["match"]:
            print("SET3 PRECEDENT MISS:", d["expected_family"], "| top1:", d.get("top1_family"), "|", d["query"])
    for d in held2["policy_detail"]:
        if d["expected"] not in d["top_k"][:1]:
            print("SET2 POLICY MISS:", d["expected"], "| top-k:", d["top_k"], "|", d["query"])
    for d in held2["precedent_detail"]:
        if not d["match"]:
            print("SET2 PRECEDENT MISS:", d["expected_family"], "| top1:", d.get("top1_family"), "|", d["query"], "|", d["top1"])
    misses = [d for d in held["policy_detail"] if d["expected"] not in d["top_k"][:1]]
    for d in misses:
        print("POLICY MISS:", d["expected"], "| top-k:", d["top_k"], "|", d["query"])
    for d in held["precedent_detail"]:
        if not d["match"]:
            print("PRECEDENT MISS:", d["expected_family"], "|", d["query"], "| top1:", d["top1"])


if __name__ == "__main__":
    main()
