#!/usr/bin/env python3
"""Plan, merge and artifact checks for the parallel VM run."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))

import plan  # noqa: E402
import save_run  # noqa: E402
import worker  # noqa: E402

NOW = __import__("datetime").datetime(2027, 1, 10, tzinfo=__import__("datetime").timezone.utc)


def shoe(term, sku):
    return {"search_term": term, "sku": sku, "product_name": sku, "timestamp": NOW.isoformat(), "size": "10", "sell_now": "$10"}


class PlanTests(unittest.TestCase):
    def test_distribution_for_one_three_and_ten_searches(self):
        one = plan.distribute([("Nike", "alle")], vms=10)
        three = plan.distribute([("Nike", "alle"), ("Jordan", "alle"), ("Vans", "alle")], vms=10)
        ten = plan.distribute([(f"M{i}", "alle") for i in range(10)], vms=10)
        self.assertEqual(len(one), 1)
        self.assertEqual(len(three), 3)
        self.assertEqual(len(ten), 10)
        self.assertEqual(plan.VMS, 13)
        brands = [
            "Nike", "Jordan", "Vans", "New Balance", "adidas", "UGG", "On",
            "Salomon", "Asics", "Timberland", "Hoka", "Puma", "Converse",
        ]
        thirteen = plan.distribute([(name, "alle") for name in brands], vms=13)
        self.assertEqual(len(thirteen), 13)
        self.assertTrue(all(len(item["searches"]) == 1 for item in thirteen))
        self.assertEqual([item["searches"][0]["term"] for item in thirteen], brands)
        twelve = plan.distribute([(f"M{i}", "alle") for i in range(12)], vms=10)
        self.assertEqual(len(twelve), 10)
        self.assertEqual(sum(len(item["searches"]) for item in twelve), 12)


class MergeTests(unittest.TestCase):
    def test_merge_keeps_same_shoe_in_two_searches(self):
        artifacts = [
            {"searches": ["Nike"], "rows": [shoe("Nike", "SAME")], "stats": [{"term": "Nike"}], "message": ""},
            {"searches": ["Jordan"], "rows": [shoe("Jordan", "SAME")], "stats": [{"term": "Jordan"}], "message": ""},
        ]
        merged, stats, missing, _dirs, _fail = save_run.merge_vm_results([], artifacts, ["Nike", "Jordan"], NOW)
        self.assertEqual(len(merged), 2)
        self.assertEqual(len(stats), 2)
        self.assertEqual(missing, [])

    def test_one_failed_vm_keeps_old_shoes_and_saves_the_others(self):
        old = [shoe("Vans", "OLD")]
        artifacts = [
            {"missing": True, "reason": "Artefakt fehlt."},
            {"searches": ["Nike"], "rows": [shoe("Nike", "N1")], "stats": [], "message": ""},
        ]
        merged, _stats, missing, _dirs, _fail = save_run.merge_vm_results(old, artifacts, ["Vans", "Nike"], NOW)
        skus = {(r["search_term"], r["sku"]) for r in merged}
        self.assertIn(("Vans", "OLD"), skus)
        self.assertIn(("Nike", "N1"), skus)
        self.assertTrue(missing)

    def test_all_vms_failed_and_no_shoes_is_empty(self):
        artifacts = [{"missing": True, "reason": "Artefakt fehlt."}]
        merged, _stats, missing, _dirs, _fail = save_run.merge_vm_results([], artifacts, ["Nike"], NOW)
        self.assertEqual(merged, [])
        self.assertTrue(missing)

    def test_logout_reason_does_not_relogin(self):
        self.assertEqual(worker.logout_reason(RuntimeError("Alias ist ausgeloggt.")), worker.LOGOUT_REASON)
        source = (ROOT / "ci" / "worker.py").read_text(encoding="utf-8")
        self.assertIn("Alias hat diese VM abgemeldet", source)
        self.assertEqual(source.count("alias_login.login("), 1)

    def test_artifact_folder_accepts_only_encrypted_files(self):
        folder = Path(tempfile.mkdtemp())
        good = folder / "vm-0"
        good.mkdir()
        (good / "status.json.enc").write_text("x", encoding="utf-8")
        bad = folder / "vm-1"
        bad.mkdir()
        (bad / "status.json").write_text("{}", encoding="utf-8")
        loaded = save_run.load_artifacts(folder, Path("/tmp/no-key"))
        by_name = {item["name"]: item for item in loaded}
        self.assertTrue(by_name["vm-1"].get("missing"))
        workflow = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn("path: .work/artifact/*.enc", workflow)
        self.assertIn("retention-days: 3", workflow)
        self.assertIn("fail-fast: false", workflow)
        self.assertIn("bash ci/enable_kvm.sh", workflow)
        script = (ROOT / "ci" / "enable_kvm.sh").read_text(encoding="utf-8")
        self.assertIn("udevadm settle", script)
        self.assertIn("chmod 666", script)
        self.assertIn('! -w "$dev"', script)


if __name__ == "__main__":
    unittest.main()
