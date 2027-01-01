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

    def test_escape_is_not_used(self):
        source = (ROOT / "ci" / "login.py").read_text(encoding="utf-8")
        self.assertNotIn("keyevent 111", source)


if __name__ == "__main__":
    unittest.main()
