"""Check report tables, exports, both viewers, Home consent, and legacy gist reads/revocation.

    uv run --extra dev --with playwright python scripts/live_share.py

The browser uses an in-process app and GitHub is a fixture. No sign-in or upload.
Requires installed Chromium; set CHIEFOFSTAFF_TEST_BROWSER to use another Chromium executable.
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright


def main() -> int:
    # Resolve the installed browser before conftest switches to its synthetic HOME.
    if not os.environ.get("CHIEFOFSTAFF_TEST_BROWSER"):
        with sync_playwright() as pw:
            os.environ["CHIEFOFSTAFF_TEST_BROWSER"] = pw.chromium.executable_path
    os.environ["CHIEFOFSTAFF_TEST_SHARE_BROWSER"] = "1"
    os.environ["CHIEFOFSTAFF_TEST_TABLE_BROWSER"] = "1"
    tests = Path(__file__).resolve().parents[1] / "tests"
    return pytest.main(
        [
            "-q",
            str(tests / "test_offline_share_browser.py"),
            str(tests / "test_report_table_browser.py"),
            str(tests / "test_share_expiry.py"),
        ]
    )


if __name__ == "__main__":
    raise SystemExit(main())
