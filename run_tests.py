"""One-command Sanity & Regression Test Runner for OrgPort (Unit / SIT / Security / E2E).

Usage:
    python run_tests.py            # Run Unit + SIT + Security + E2E
    python run_tests.py unit       # Run Unit tests only
    python run_tests.py sit        # Run System Integration Tests only
    python run_tests.py security   # Run Security & Privacy tests only
    python run_tests.py e2e        # Run End-to-End tests only
"""

from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path
from typing import Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parent
TESTS_DIR = ROOT_DIR / "tests"

TIERS: Dict[str, List[str]] = {
    "unit": [
        "test_org_parser",
        "test_storage_unit",
    ],
    "sit": [
        "test_api",
        "test_sit",
    ],
    "security": [
        "test_security",
    ],
    "e2e": [
        "test_e2e_portable",
        "test_e2e_browser",
    ],
}


def run_tiers(selected: List[str], verbosity: int = 2) -> int:
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))

    loader = unittest.defaultTestLoader
    overall_ok = True
    total_run = 0
    total_skipped = 0

    for tier in selected:
        modules = TIERS[tier]
        print(f"\n=== [{tier.upper()}] {', '.join(modules)} ===")
        suite = unittest.TestSuite()
        for mod in modules:
            suite.addTests(loader.loadTestsFromName(mod))

        runner = unittest.TextTestRunner(verbosity=verbosity)
        result = runner.run(suite)
        total_run += result.testsRun
        total_skipped += len(result.skipped)
        if not result.wasSuccessful():
            overall_ok = False

    status_label = "PASS" if overall_ok else "FAIL"
    print(f"\n=== SUMMARY: {status_label} (ran={total_run}, skipped={total_skipped}) ===")
    return 0 if overall_ok else 1


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="OrgPort Unit / SIT / Security / E2E Sanity Check Runner")
    parser.add_argument(
        "tiers",
        nargs="*",
        help="要執行的測試層級：unit、sit、security、e2e（預設全部）",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="精簡輸出",
    )
    args = parser.parse_args(argv)
    for tier in args.tiers:
        if tier not in TIERS:
            parser.error(f"不支援的測試層級：{tier!r}（可選：{', '.join(TIERS.keys())}）")
    selected = args.tiers if args.tiers else ["unit", "sit", "security", "e2e"]
    return run_tiers(selected, verbosity=1 if args.quiet else 2)


if __name__ == "__main__":
    raise SystemExit(main())
