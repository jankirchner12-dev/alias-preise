#!/usr/bin/env python3
"""Login helpers that can be checked without the emulator or credentials."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))

import login  # noqa: E402

ONBOARDING = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="Sign Up" class="android.widget.TextView" clickable="false" password="false" bounds="[467,2047][614,2098]" />
  <node text="Sign In if you already have an alias account" class="android.widget.TextView" clickable="false" password="false" bounds="[209,2209][871,2253]" />
</hierarchy>
"""

SAME_PAGE = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="" content-desc="Email" class="android.widget.EditText" clickable="true" password="false" bounds="[80,700][1000,800]" />
  <node text="" content-desc="Password" class="android.widget.EditText" clickable="true" password="true" bounds="[80,860][1000,960]" />
  <node text="Sign In" class="android.widget.Button" clickable="true" password="false" bounds="[80,1040][1000,1160]" />
</hierarchy>
"""

EMAIL_ONLY = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="" content-desc="Email" class="android.widget.EditText" clickable="true" password="false" bounds="[80,700][1000,800]" />
  <node text="Continue" class="android.widget.Button" clickable="true" password="false" bounds="[80,900][1000,1020]" />
</hierarchy>
"""

SIGN_IN_PAGE = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="Sign In" class="android.widget.TextView" clickable="false" password="false" bounds="[120,140][360,210]" />
  <node text="Welcome back" class="android.widget.TextView" clickable="false" password="false" bounds="[80,260][500,320]" />
  <node text="alias or Email" content-desc="Email" class="android.widget.EditText" clickable="true" password="false" bounds="[80,400][1000,500]" />
  <node text="" content-desc="Password" class="android.widget.EditText" clickable="true" password="true" bounds="[80,560][1000,660]" />
  <node text="FORGOT PASSWORD?" class="android.widget.TextView" clickable="true" password="false" bounds="[80,700][480,760]" />
  <node text="Sign In" class="android.widget.Button" clickable="true" password="false" bounds="[80,2100][1000,2240]" />
</hierarchy>
"""


class SignInTapTests(unittest.TestCase):
    def test_taps_left_sign_in_not_the_middle_of_the_sentence(self):
        nodes = login.nodes_from_xml(ONBOARDING)
        points = login.sign_in_points(nodes)
        self.assertTrue(points)
        line = next(n for n in nodes if "already have" in n.label)
        for x, y in points:
            self.assertLess(x, line.x1 + 90)
            self.assertGreaterEqual(x, line.x1)
            self.assertEqual(y, line.cy)
            self.assertNotEqual(x, line.cx)

    def test_prefers_a_dedicated_sign_in_node(self):
        xml = ONBOARDING.replace(
            "</hierarchy>",
            '<node text="Sign In" class="android.widget.TextView" clickable="true" password="false" bounds="[209,2209][340,2253]" /></hierarchy>',
        )
        points = login.sign_in_points(login.nodes_from_xml(xml))
        self.assertEqual(points[0], (274, 2231))


class FieldLayoutTests(unittest.TestCase):
    def test_same_page_finds_email_and_password(self):
        nodes = login.nodes_from_xml(SAME_PAGE)
        mail = login.email_field(nodes)
        secret = login.password_field(nodes)
        self.assertIsNotNone(mail)
        self.assertIsNotNone(secret)
        self.assertNotEqual(mail, secret)
        self.assertFalse(login.is_password_field(mail))
        self.assertTrue(login.is_password_field(secret))
        self.assertTrue(login.is_login_form(nodes))

    def test_email_only_step_has_no_password_field(self):
        nodes = login.nodes_from_xml(EMAIL_ONLY)
        self.assertIsNotNone(login.email_field(nodes))
        self.assertIsNone(login.password_field(nodes))

    def test_sign_in_button_is_the_lower_match_below_password(self):
        nodes = login.nodes_from_xml(SIGN_IN_PAGE)
        chosen = login.choose_sign_in_button(nodes)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.clazz, "android.widget.Button")
        self.assertGreater(chosen.y1, 2000)
        heading = next(n for n in nodes if n.label == "Sign In" and n.y1 < 300)
        self.assertNotEqual((chosen.cx, chosen.cy), (heading.cx, heading.cy))

    def test_escape_is_not_used(self):
        source = (ROOT / "ci" / "login.py").read_text(encoding="utf-8")
        self.assertNotIn("keyevent 111", source)


CURRENCY = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="alias" class="android.widget.TextView" clickable="false" password="false" bounds="[40,80][180,140]" />
  <node text="START LISTING" class="android.widget.Button" clickable="true" password="false" bounds="[80,900][1000,1020]" />
  <node text="View Local Currency" class="android.widget.TextView" clickable="false" password="false" bounds="[120,700][900,780]" />
  <node text="Update to EUR" class="android.widget.Button" clickable="true" password="false" bounds="[120,1500][960,1620]" />
  <node text="Update Later" class="android.widget.Button" clickable="true" password="false" bounds="[120,1660][960,1780]" />
</hierarchy>
"""

HOME = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="alias" class="android.widget.TextView" clickable="false" password="false" bounds="[40,80][180,140]" />
  <node text="Finish Account Setup" class="android.widget.TextView" clickable="false" password="false" bounds="[80,220][700,280]" />
  <node text="START LISTING" class="android.widget.Button" clickable="true" password="false" bounds="[80,900][1000,1020]" />
  <node text="Link Accounts" class="android.widget.Button" clickable="true" password="false" bounds="[80,1100][1000,1200]" />
  <node text="Add Payment Method" class="android.widget.Button" clickable="true" password="false" bounds="[80,1260][1000,1360]" />
  <node text="SEARCH" class="android.widget.TextView" clickable="true" password="false" bounds="[200,2200][360,2300]" />
</hierarchy>
"""

UNKNOWN = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="Please confirm this device" class="android.widget.TextView" clickable="false" password="false" bounds="[120,700][900,780]" />
  <node text="Continue" class="android.widget.Button" clickable="true" password="false" bounds="[120,1500][960,1620]" />
</hierarchy>
"""


class PostLoginTests(unittest.TestCase):
    def test_currency_dialog_chooses_update_later_only(self):
        nodes = login.nodes_from_xml(CURRENCY)
        self.assertTrue(login.is_currency_dialog(nodes))
        chosen = login.update_later_node(nodes)
        self.assertIsNotNone(chosen)
        self.assertEqual(chosen.label, "Update Later")
        self.assertNotEqual(chosen.label, "Update to EUR")
        self.assertFalse(login.login_succeeded(nodes))
        source = (ROOT / "ci" / "login.py").read_text(encoding="utf-8")
        self.assertIn('node.label.lower() == "update later"', source)
        self.assertNotIn('tap(.*Update to EUR', source)

    def test_home_page_counts_as_login_success(self):
        nodes = login.nodes_from_xml(HOME)
        self.assertTrue(login.is_home(nodes))
        self.assertTrue(login.login_succeeded(nodes))
        self.assertFalse(login.is_unknown_dialog(nodes))
        self.assertIsNone(login.update_later_node(nodes))

    def test_home_with_currency_window_is_not_success_yet(self):
        nodes = login.nodes_from_xml(CURRENCY)
        self.assertTrue(login.is_currency_dialog(nodes))
        self.assertFalse(login.login_succeeded(nodes))
        self.assertEqual(login.update_later_node(nodes).label, "Update Later")

    def test_maybesource_dialog_taps_ok_at_most_three_times(self):
        xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="alias" class="android.widget.TextView" clickable="false" password="false" bounds="[40,80][180,140]" />
  <node text="Error" class="android.widget.TextView" clickable="false" password="false" bounds="[200,800][400,860]" />
  <node text="The MaybeSource is empty" class="android.widget.TextView" clickable="false" password="false" bounds="[200,900][800,960]" />
  <node text="OK" class="android.widget.Button" clickable="true" password="false" bounds="[700,1100][860,1180]" />
</hierarchy>
"""
        nodes = login.nodes_from_xml(xml)
        self.assertTrue(login.is_maybesource_dialog(nodes))
        self.assertFalse(login.is_unknown_dialog(nodes))
        taps = []
        original = login.tap
        login._maybesource_ok_taps = 0
        login.tap = lambda node: taps.append(node.label)
        try:
            for _ in range(3):
                self.assertTrue(login.dismiss_maybesource(nodes))
            self.assertEqual(taps, ["OK", "OK", "OK"])
            with self.assertRaises(login.LoginError):
                login.dismiss_maybesource(nodes)
            self.assertEqual(len(taps), 3)
        finally:
            login.tap = original
            login._maybesource_ok_taps = 0

    def test_other_error_text_stays_out_of_the_public_message(self):
        xml = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="Error" class="android.widget.TextView" clickable="false" password="false" bounds="[200,800][400,860]" />
  <node text="Something else failed" class="android.widget.TextView" clickable="false" password="false" bounds="[200,900][800,960]" />
  <node text="OK" class="android.widget.Button" clickable="true" password="false" bounds="[700,1100][860,1180]" />
</hierarchy>
"""
        nodes = login.nodes_from_xml(xml)
        self.assertFalse(login.is_maybesource_dialog(nodes))
        text = login.other_error_text(nodes)
        self.assertIn("Something else failed", text)
        err = login.LoginError(
            f"Fehlerfenster der Alias-App: {text}",
            public_message="Anmeldung fehlgeschlagen. Die Alias-App hat ein Fehlerfenster gezeigt.",
        )
        self.assertIn("Something else failed", str(err))
        self.assertNotIn("Something else failed", err.public_message)
        source = (ROOT / "ci" / "run_daily.py").read_text(encoding="utf-8")
        self.assertIn("public_message", source)
        self.assertIn("log(public_message or message)", source)

    def test_loading_home_is_not_unknown(self):
        header_only = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="alias" class="android.widget.TextView" clickable="false" password="false" bounds="[40,80][180,140]" />
</hierarchy>
"""
        spinner = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy>
  <node text="alias" class="android.widget.TextView" clickable="false" password="false" bounds="[40,80][180,140]" />
  <node text="" class="android.widget.ProgressBar" clickable="false" password="false" bounds="[480,1100][600,1220]" />
</hierarchy>
"""
        for xml in (header_only, spinner):
            nodes = login.nodes_from_xml(xml)
            self.assertTrue(login.is_loading(nodes))
            self.assertFalse(login.is_unknown_dialog(nodes))
            self.assertFalse(login.login_succeeded(nodes))

    def test_unknown_dialog_is_rejected(self):
        nodes = login.nodes_from_xml(UNKNOWN)
        self.assertTrue(login.is_unknown_dialog(nodes))
        self.assertFalse(login.login_succeeded(nodes))
        self.assertFalse(login.is_home(nodes))
        self.assertFalse(login.is_currency_dialog(nodes))


if __name__ == "__main__":
    unittest.main()
