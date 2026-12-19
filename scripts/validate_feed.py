"""Check a transaction feed (CSV) against the input contract before it is used.

  python scripts/validate_feed.py path/to/feed.csv

Writes reports/feed_validation.json. Exit code 1 if any row is rejected, so a pipeline can stop on bad data.
Rejected rows are never repaired. Their reasons are listed in the report.
"""
from __future__ import annotations

import csv
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fraud_copilot.ingest import validate_feed  # noqa: E402


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        print(__doc__)
        return 2
    path = pathlib.Path(argv[0])
    with open(path, newline="", encoding="utf-8") as fh:
        rows = []
        for row in csv.DictReader(fh):
            row = {k: (None if v == "" else v) for k, v in row.items()}
            if row.get("amount") is not None:
                try:
                    row["amount"] = float(row["amount"])
                except ValueError:
                    pass   # left as text, so the contract reports the wrong type
            rows.append(row)
    result = validate_feed(rows)
    out = {"file": str(path), **{k: v for k, v in result.items() if k != "accepted_rows"}}
    report = ROOT / "reports" / "feed_validation.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(out, indent=2))
    print(f"{path.name}: {result['accepted']} accepted, {result['rejected']} rejected, {result['warnings']} warnings")
    for r in result["rejections"][:20]:
        print(f"  row {r['row']} ({r['txn_id']}): {'; '.join(r['errors'])}")
    return 1 if result["rejected"] else 0


if __name__ == "__main__":
    sys.exit(main())
