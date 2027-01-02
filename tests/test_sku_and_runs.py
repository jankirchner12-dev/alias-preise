#!/usr/bin/env python3
"""SKU detection and daily-run bookkeeping. No emulator and no secrets."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "mac"))

import alias_scraper as ci_scraper  # noqa: E402
import publish_results  # noqa: E402
import run_daily  # noqa: E402

# mac/alias_scraper is imported under the same module name if ci was first.
# Load the Mac copy explicitly.
import importlib.util

_mac_spec = importlib.util.spec_from_file_location("mac_alias_scraper", ROOT / "mac" / "alias_scraper.py")
mac_scraper = importlib.util.module_from_spec(_mac_spec)
_mac_spec.loader.exec_module(mac_scraper)


POSITIVE = [
    "DD1391 100",
    "VN0A38F7PU1",
    "GW2871",
    "M2002RDC",
    "1201A789-020",
    "554724 058",
    "136064 140",
    "397546 01",
    "61.98965",
]
NEGATIVE = [
    "Nike Dunk Low",
    "Vans Old Skool",
    "10.5",
    "10",
    "6Y",
    "10C",
    "$120",
    "€99",
    "2024",
    "1999",
    "SELL",
    "INFO",
    "SEARCH",
]


class SkuTests(unittest.TestCase):
    def test_known_skus_with_and_without_spaces(self):
        for sku in POSITIVE:
            self.assertTrue(ci_scraper.looks_like_sku(sku), sku)
            self.assertTrue(mac_scraper.looks_like_sku(sku), sku)

    def test_names_sizes_prices_years_and_buttons_are_not_skus(self):
        for text in NEGATIVE:
            self.assertFalse(ci_scraper.looks_like_sku(text), text)
            self.assertFalse(mac_scraper.looks_like_sku(text), text)

    def test_parse_results_keeps_a_vans_sku(self):
        node = ci_scraper.Node("VN0A38F7PU1", "", "android.widget.TextView", False, (300, 400, 620, 450))
        rows = ci_scraper.parse_results([node])
        self.assertEqual([row["sku"] for row in rows], ["VN0A38F7PU1"])


class RunPolicyTests(unittest.TestCase):
    def test_budget_is_split_and_unused_time_rolls_forward(self):
        first = run_daily.search_budget(1000, 100, 3)
        self.assertAlmostEqual(first, 300)
        # First search used only 50s, two searches remain.
        second = run_daily.search_budget(1000, 150, 2)
        self.assertAlmostEqual(second, 425)

    def test_partial_is_success_and_empty_run_is_error(self):
        self.assertEqual(run_daily.run_status(4, True), "partial")
        self.assertEqual(run_daily.exit_code_for("partial"), 0)
        self.assertEqual(run_daily.run_status(4, False), "ok")
        self.assertEqual(run_daily.exit_code_for("ok"), 0)
        self.assertEqual(run_daily.run_status(0, True), "error")
        self.assertEqual(run_daily.exit_code_for("error"), 1)

    def test_failed_run_does_not_replace_a_good_day(self):
        self.assertTrue(publish_results.should_keep_existing("ok", "error"))
        self.assertTrue(publish_results.should_keep_existing("partial", "error"))
        self.assertFalse(publish_results.should_keep_existing("error", "error"))
        self.assertFalse(publish_results.should_keep_existing("ok", "partial"))
        self.assertFalse(publish_results.should_keep_existing("", "error"))

    def test_alle_is_capped_at_1000(self):
        spec = importlib.util.spec_from_file_location("ci_alias_scraper_cap", ROOT / "ci" / "alias_scraper.py")
        capped = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capped)
        self.assertEqual(capped.ALL_MAX_ITEMS, 1000)
        self.assertGreaterEqual(capped.ALL_SCROLL_LIMIT, capped.ALL_MAX_ITEMS)
        source = (ROOT / "ci" / "alias_scraper.py").read_text(encoding="utf-8")
        self.assertIn("len(seen) >= ALL_MAX_ITEMS", source)

    def test_deadline_cancel_is_wired_into_scrape(self):
        source = (ROOT / "ci" / "run_daily.py").read_text(encoding="utf-8")
        self.assertIn("cancel=cancel", source)
        self.assertIn("threading.Timer(budget, cancel.set)", source)
        self.assertIn("partial_result", source)

    def test_first_search_timeout_still_runs_the_second(self):
        source = (ROOT / "ci" / "run_daily.py").read_text(encoding="utf-8")
        cancelled = source.split('if result.get("cancelled"):', 1)[1].split("if not result.get", 1)[0]
        self.assertIn("continue", cancelled)
        self.assertNotIn("break", cancelled)
        ran = run_daily.searches_after_timeouts([True, False], deadline_left=100)
        self.assertEqual(ran, [1, 2])

    def test_empty_run_keeps_reason_and_screenshot_in_status(self):
        payload = run_daily.error_status_payload("Suche 1 ohne Treffer.", shot_exists=True)
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["message"], "Suche 1 ohne Treffer.")
        self.assertEqual(payload["image"], "failure.png")
        self.assertNotEqual(payload["message"], "Kein Schuh gelesen.")
        source = (ROOT / "ci" / "run_daily.py").read_text(encoding="utf-8")
        self.assertIn("alias_login.screenshot(SHOT)", source)
        self.assertIn('save_failure(results_key, reason, "Kein Schuh gelesen.")', source)


if __name__ == "__main__":
    unittest.main()
