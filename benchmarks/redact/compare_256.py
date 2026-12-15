"""Re-check the exact short-fragment regression cohort from the previous benchmark."""
import csv
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import check_focused, compare, previous_runs


def comparison(archive, current):
    # Freeze membership from the archived samples, before reading new timings.
    older = dict(previous_runs(archive))
    for row in compare(archive, current):
        case = (row["family"], row["rules"], row["load"], row["chunk"])
        row["original_initial"] = older[case]
        # Compare the published four-decimal speeds without ratio rounding.
        row["original_regression"] = int(
            round(row["original_previous"] * 10000) * 100
            <= round(older[case] * 10000) * 95
        )
        yield row


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "results"
    current = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "redact-256"
    check_focused(current / "general-clean.csv")
    literal_checks = [current / f"literal-{count}.csv" for count in (16, 128)]
    if any(path.exists() for path in literal_checks):
        for path in literal_checks:
            check_focused(path)
    rows = list(comparison(root / "redact-followup", current))
    assert len(rows) == 415 and sum(r["original_regression"] for r in rows) == 23
    writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
