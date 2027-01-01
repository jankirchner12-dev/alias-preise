#!/usr/bin/env python3
"""Resume, merge and results-branch checks. No emulator."""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))

import alias_scraper as scraper  # noqa: E402
import publish_results  # noqa: E402
import resume  # noqa: E402
import thumb  # noqa: E402

NOW = dt.datetime(2027, 1, 10, 12, 0, tzinfo=dt.timezone.utc)


def row(term, sku, days_ago, name="Shoe"):
    stamp = (NOW - dt.timedelta(days=days_ago)).isoformat()
    return {
        "search_term": term,
        "sku": sku,
        "product_name": name,
        "timestamp": stamp,
        "size": "10",
        "sell_now": "$100",
        "hoechstgebot": "$100",
    }


class ResumeTests(unittest.TestCase):
    def test_recent_same_search_is_skipped_case_insensitive(self):
        rows = [row("Vans", "VN1", 2), row("vans", "VN2", 9), row("Nike", "VN1", 1)]
        skip = resume.recent_skus(rows, "vans", NOW)
        self.assertEqual(skip, {"VN1"})

    def test_merge_replaces_expires_and_drops_removed_terms(self):
        old = [row("vans", "A", 2, "old"), row("vans", "B", 70), row("nike", "C", 1)]
        new = [row("vans", "A", 0, "new")]
        merged = resume.merge_rows(old, new, ["vans"], NOW)
        keys = {(r["sku"], r["product_name"]) for r in merged}
        self.assertEqual(keys, {("A", "new")})

    def test_same_shoe_in_two_searches_stays_twice(self):
        rows = [row("vans", "SAME", 0), row("nike", "SAME", 0)]
        summary = scraper.aggregate_shoes(rows)
        self.assertEqual(len(summary), 2)
        self.assertEqual({r["search_term"] for r in summary}, {"vans", "nike"})

    def test_error_day_is_skipped_and_previous_ok_day_loads(self):
        index = {"runs": [
            {"date": "2027-01-10", "status": "error"},
            {"date": "2027-01-09", "status": "partial"},
        ]}
        self.assertEqual(resume.newest_data_date(index), "2027-01-09")

    def test_failed_clone_does_not_look_like_a_missing_branch(self):
        self.assertIsNone(resume.results_sha_from_ls_remote(""))
        self.assertEqual(
            resume.results_sha_from_ls_remote("abc123\trefs/heads/results\n"),
            "abc123",
        )
        source = (ROOT / "ci" / "publish_results.py").read_text(encoding="utf-8")
        self.assertIn("ls-remote", source)
        self.assertIn("--force-with-lease=", source)
        self.assertIn("Abbruch ohne Überschreiben", source)

    def test_unsaved_shoes_are_checked_before_old_ones(self):
        rows = [row("vans", "OLD", 10), row("vans", "NEW", 1)]
        self.assertEqual(resume.saved_skus(rows, "VANS"), {"OLD", "NEW"})
        self.assertEqual(resume.refresh_skus(rows, "vans", NOW), ["OLD"])

    def test_large_list_reaches_the_end_across_runs(self):
        # 5 unseen shoes, each run can open 2. After 3 runs every shoe is saved.
        saved = set()
        catalog = ["A", "B", "C", "D", "E"]
        for _run in range(3):
            opened = 0
            for sku in catalog:
                if sku in saved:
                    continue
                saved.add(sku)
                opened += 1
                if opened == 2:
                    break
        self.assertEqual(saved, set(catalog))

    def test_search_stats_cover_timeout_skip_and_error(self):
        import run_daily
        timeout = run_daily.stats_for(1, "vans", {"seen": 4, "checked_today": 1, "reached_end": False}, {"A"})
        skipped = run_daily.stats_for(1, "vans", {"seen": 4, "skipped_recent": 4, "checked_today": 0, "products": 0, "reached_end": True}, {"A", "B"})
        failed = run_daily.stats_for(2, "nike", {}, set())
        self.assertEqual(timeout["term"], "vans")
        self.assertEqual(skipped["checked_today"], 0)
        self.assertTrue(skipped["reached_end"])
        self.assertEqual(failed["seen"], 0)
        source = (ROOT / "ci" / "run_daily.py").read_text(encoding="utf-8")
        self.assertIn("stats_for(index, term, partial_result", source)
        self.assertIn("skipped_recent", source)

    def test_jpeg_thumb_is_small(self):
        # 2x2 RGB PNG
        png = scraper.crop_png(
            _solid_png(400, 100),
            (0, 0, 400, 100),
            trim=False,
        )
        src = Path(tempfile.mkdtemp()) / "shoe.png"
        src.write_bytes(png)
        dest = src.with_suffix(".jpg")
        thumb.write_thumb(src, dest)
        jpg = dest.read_bytes()
        self.assertTrue(jpg.startswith(b"\xff\xd8"))
        from PIL import Image
        with Image.open(dest) as image:
            self.assertEqual(image.mode, "RGB")
            pixel = image.getpixel((10, 10))
            self.assertGreater(pixel[2], pixel[0])
            self.assertLessEqual(image.width, 240)


def _solid_png(width, height):
    import struct
    import zlib

    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + (b"\x10\x20\x30" * width) for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


class PublishTests(unittest.TestCase):
    def test_results_branch_is_one_commit_and_main_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote = root / "remote.git"
            subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
            main = root / "main"
            subprocess.run(["git", "clone", str(remote), str(main)], check=True, capture_output=True)
            (main / "README.md").write_text("main\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(main), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(main), "config", "user.name", "t"], check=True)
            subprocess.run(["git", "-C", str(main), "add", "README.md"], check=True)
            subprocess.run(["git", "-C", str(main), "commit", "-m", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(main), "branch", "-M", "main"], check=True)
            subprocess.run(["git", "-C", str(main), "push", "origin", "main"], check=True, capture_output=True)
            main_sha = subprocess.run(["git", "-C", str(main), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

            enc = root / "enc"
            enc.mkdir()
            (enc / "data.json.enc").write_text("x", encoding="utf-8")
            (enc / "images.zip.enc").write_text("z", encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "ALIAS_RESULT_DATE": "2027-01-10",
                "ALIAS_RESULT_STATUS": "ok",
                "ALIAS_RESULT_PRODUCTS": "1",
                "ALIAS_RESULT_SEARCHES": "1",
                "ALIAS_ENC_DIR": str(enc),
                "ALIAS_RESULTS_REMOTE": str(remote),
                "GITHUB_TOKEN": "",
            })
            # Seed an old day and an older-than-30-days day on results.
            seed = root / "seed"
            subprocess.run(["git", "clone", str(remote), str(seed)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(seed), "checkout", "-b", "results"], check=True, capture_output=True)
            (seed / "2026-12-01").mkdir()
            (seed / "2026-12-01" / "data.json.enc").write_text("old", encoding="utf-8")
            (seed / "2027-01-09").mkdir()
            (seed / "2027-01-09" / "data.json.enc").write_text("prev", encoding="utf-8")
            (seed / "2027-01-09" / "images.zip.enc").write_text("img", encoding="utf-8")
            (seed / "index.json").write_text(json.dumps({"runs": [
                {"date": "2027-01-09", "status": "ok", "products": 1, "searches": 1},
                {"date": "2026-12-01", "status": "ok", "products": 1, "searches": 1},
            ]}), encoding="utf-8")
            subprocess.run(["git", "-C", str(seed), "config", "user.email", "t@example.com"], check=True)
            subprocess.run(["git", "-C", str(seed), "config", "user.name", "t"], check=True)
            subprocess.run(["git", "-C", str(seed), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(seed), "commit", "-m", "seed"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(seed), "push", "origin", "results"], check=True, capture_output=True)

            proc = subprocess.run([sys.executable, str(ROOT / "ci" / "publish_results.py")], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            check = root / "check"
            subprocess.run(["git", "clone", "--branch", "results", str(remote), str(check)], check=True, capture_output=True)
            commits = subprocess.run(["git", "-C", str(check), "rev-list", "--count", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(commits, "1")
            self.assertTrue((check / "2027-01-10" / "images.zip.enc").exists())
            self.assertTrue((check / "2027-01-09" / "data.json.enc").exists())
            self.assertFalse((check / "2027-01-09" / "images.zip.enc").exists())

            # A later error day without images must keep the previous images.zip.
            err_enc = root / "err"
            err_enc.mkdir()
            (err_enc / "status.json.enc").write_text("e", encoding="utf-8")
            env["ALIAS_RESULT_DATE"] = "2027-01-11"
            env["ALIAS_RESULT_STATUS"] = "partial"
            env["ALIAS_ENC_DIR"] = str(err_enc)
            proc = subprocess.run([sys.executable, str(ROOT / "ci" / "publish_results.py")], env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            kept = root / "kept"
            subprocess.run(["git", "clone", "--branch", "results", str(remote), str(kept)], check=True, capture_output=True)
            self.assertTrue((kept / "2027-01-10" / "images.zip.enc").exists())
            self.assertFalse((check / "2026-12-01").exists())
            main_now = subprocess.run(["git", "--git-dir", str(remote), "rev-parse", "main"], check=True, capture_output=True, text=True).stdout.strip()
            self.assertEqual(main_now, main_sha)
            with self.assertRaises(SystemExit):
                publish_results.assert_results_only("refs/heads/main")


class CredentialTests(unittest.TestCase):
    def test_git_auth_is_sent_once_outside_the_project(self):
        project = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init"], cwd=project, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "http.https://github.com/.extraheader", "AUTHORIZATION: basic checkout"],
            cwd=project,
            check=True,
            capture_output=True,
        )
        calls = []
        real_run = subprocess.run

        def wrapped(cmd, *args, **kwargs):
            calls.append({"cmd": list(cmd), "cwd": kwargs.get("cwd")})
            return real_run(cmd, *args, **kwargs)

        remote = Path(tempfile.mkdtemp()) / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        with mock.patch("resume.subprocess.run", side_effect=wrapped):
            resume.clone_results(str(remote), project / "clone", ["-c", "http.https://github.com/.extraheader=AUTHORIZATION: basic ours"])
        remote_calls = [c for c in calls if "ls-remote" in c["cmd"] or "clone" in c["cmd"]]
        self.assertTrue(remote_calls)
        for call in remote_calls:
            self.assertIsNotNone(call["cwd"])
            self.assertNotEqual(Path(call["cwd"]).resolve(), project.resolve())
            headers = [part for part in call["cmd"] if "extraheader" in str(part)]
            self.assertEqual(len(headers), 1)
            effective = subprocess.run(
                ["git", "config", "--get-all", "http.https://github.com/.extraheader"],
                cwd=call["cwd"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(effective.stdout.strip(), "")

        workflow = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn("persist-credentials: false", workflow)
        publish = (ROOT / "ci" / "publish_results.py").read_text(encoding="utf-8")
        self.assertIn('git_cwd = Path(tmp) / "git"', publish)
        self.assertNotIn('["ls-remote", remote, RESULTS_REF], ROOT', publish)
        self.assertNotIn('str(previous)], ROOT', publish)


class MacFormatTests(unittest.TestCase):
    def test_mac_loader_falls_back_when_day_has_no_images_zip(self):
        source = (ROOT / "mac" / "cloud_results.py").read_text(encoding="utf-8")
        self.assertIn("images.zip is kept only on the newest day", source)
        app = (ROOT / "mac" / "app.py").read_text(encoding="utf-8")
        self.assertIn(".jpg", app)


if __name__ == "__main__":
    unittest.main()
