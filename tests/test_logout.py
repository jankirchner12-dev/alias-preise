#!/usr/bin/env python3
"""Logout and list-end checks during a search. No emulator."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))

import alias_scraper as scraper  # noqa: E402


def node(text, clazz="android.widget.TextView", package="org.alias", password=False, y=100):
    return scraper.Node(text, "", clazz, False, (0, y, 400, y + 40), package, password)


class LogoutTests(unittest.TestCase):
    def test_logout_on_results_while_scrolling(self):
        nodes = [
            node("Sign Up", y=2000),
            node("Sign In if you already have an alias account", y=2200),
        ]
        self.assertTrue(scraper.detect_logged_out(nodes))
        with self.assertRaises(scraper.LoggedOutError):
            scraper.guard_screen(nodes)

    def test_logout_on_product_or_sell(self):
        nodes = [node("alias or Email", "android.widget.EditText"), node("", "android.widget.EditText", password=True, y=200)]
        self.assertTrue(scraper.detect_logged_out(nodes))

    def test_logout_when_returning_to_list(self):
        nodes = [node("Sign In"), node("", "android.widget.EditText", y=180)]
        self.assertTrue(scraper.detect_logged_out(nodes))

    def test_security_dialog(self):
        nodes = [node("Verify"), node("Enter the code"), node("OK")]
        # verification wording plus code
        nodes = [node("Verification"), node("Enter the code"), node("OK")]
        self.assertTrue(scraper.detect_logged_out(nodes))
        blocked = [node("Account locked"), node("OK")]
        self.assertTrue(scraper.detect_logged_out(blocked))

    def test_product_name_is_not_a_logout(self):
        nodes = [node("INFO"), node("SELL"), node("Barcode Runner Code")]
        self.assertFalse(scraper.detect_logged_out(nodes))

    def test_empty_screen_that_is_not_the_result_list_is_not_finished(self):
        nodes = [node("Something else")]
        self.assertFalse(scraper.is_results_list(nodes, "Nike"))

    def test_real_list_end_is_the_result_list(self):
        nodes = [
            node("Nike", "android.widget.EditText"),
            node("DD1391 100", y=300),
        ]
        self.assertTrue(scraper.is_results_list(nodes, "Nike"))

    def test_other_package_is_not_finished(self):
        nodes = [node("Launcher", package="com.android.launcher")]
        self.assertFalse(scraper.app_in_foreground(nodes))
        with self.assertRaises(scraper.ScrapeError):
            scraper.guard_screen(nodes)


if __name__ == "__main__":
    unittest.main()
