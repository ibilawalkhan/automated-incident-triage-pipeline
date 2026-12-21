"""Run the golden incident evaluation offline.

Usage (from the project root, Git Bash):
    python tests/evals/run_golden.py

Exit code 0 when every case passes, 1 otherwise. It needs no credentials and
makes no network calls.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "src"))

from golden_runner import format_summary, run_all


def main() -> int:
    summary = run_all()

    print(format_summary(summary))

    return 0 if summary.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
