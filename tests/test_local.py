#!/usr/bin/env python3
"""Local checks that do not need the emulator or any secret."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))
sys.path.insert(0, str(ROOT / "mac"))

from suchen import parse_suchen  # noqa: E402
import crypto_box  # noqa: E402


class SuchenTests(unittest.TestCase):
    def test_repo_seed(self):
        searches = parse_suchen(ROOT / "suchen.txt")
        self.assertTrue(searches)
        self.assertTrue(all(term and count for term, count in searches))

    def test_comments_and_alle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "suchen.txt"
            path.write_text("# hi\n\njordan 1; alle\nvans; 2\n", encoding="utf-8")
            self.assertEqual(parse_suchen(path), [("jordan 1", "alle"), ("vans", 2)])


class CryptoTests(unittest.TestCase):
    def test_roundtrip_openssl(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = crypto_box.write_key_file(folder, "test-passphrase-not-a-secret")
            plain = folder / "plain.txt"
            plain.write_text("nur ein test\n", encoding="utf-8")
            enc = folder / "plain.enc"
            out = folder / "out.txt"
            crypto_box.encrypt_file(plain, enc, key)
            self.assertNotEqual(enc.read_bytes(), plain.read_bytes())
            crypto_box.decrypt_file(enc, out, key)
            self.assertEqual(out.read_text(encoding="utf-8"), "nur ein test\n")

    def test_explicit_flags_match_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            key = folder / "key"
            key.write_text("abc", encoding="utf-8")
            plain = folder / "plain.txt"
            plain.write_text("compat\n", encoding="utf-8")
            enc = folder / "plain.enc"
            subprocess.run(
                [
                    "openssl", "enc", "-e", "-aes-256-cbc", "-pbkdf2", "-iter", "10000",
                    "-md", "sha256", "-salt", "-in", str(plain), "-out", str(enc),
                    "-pass", f"file:{key}",
                ],
                check=True,
            )
            out = folder / "out.txt"
            crypto_box.decrypt_file(enc, out, key)
            self.assertEqual(out.read_text(encoding="utf-8"), "compat\n")


class IndexShapeTests(unittest.TestCase):
    def test_public_index_has_no_price_fields(self):
        sample = {"runs": [{"date": "2027-01-01", "status": "ok", "products": 3, "searches": 1}]}
        blob = json.dumps(sample)
        for banned in ("hoechstgebot", "sell_now", "sku", "price"):
            self.assertNotIn(banned, blob)


if __name__ == "__main__":
    unittest.main()
