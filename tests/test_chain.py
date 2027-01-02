#!/usr/bin/env python3
"""Chain decision: continue only when the account and the workflow allow it."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))

import chain  # noqa: E402

LOGOUT = "Alias hat diese VM abgemeldet"


def messages(blocked: int, total: int = 13, text: str = LOGOUT) -> list[str]:
    return [text] * blocked + [""] * (total - blocked)


class ChainDecisionTests(unittest.TestCase):
    def test_partial_run_continues(self):
        decision = chain.decide("partial", messages(0), 13, "", False)
        self.assertTrue(decision["continue"])

    def test_error_status_does_not_continue(self):
        decision = chain.decide("error", messages(0), 13, "", False)
        self.assertFalse(decision["continue"])
        self.assertIn("error", decision["reason"])

    def test_all_vms_logged_out_does_not_continue(self):
        decision = chain.decide("partial", messages(13), 13, "", False)
        self.assertFalse(decision["continue"])

    def test_majority_logout_lock_or_security_does_not_continue(self):
        logout = chain.decide("ok", messages(7), 13, "", False)
        locked = chain.decide("partial", messages(7, text="account locked"), 13, "", False)
        security = chain.decide(
            "partial",
            messages(7, text="Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung."),
            13,
            "",
            False,
        )
        self.assertFalse(logout["continue"])
        self.assertFalse(locked["continue"])
        self.assertFalse(security["continue"])

    def test_minority_logout_still_continues(self):
        decision = chain.decide("partial", messages(6), 13, "", False)
        self.assertTrue(decision["continue"])

    def test_other_running_or_queued_run_does_not_continue(self):
        decision = chain.decide("ok", messages(0), 13, "", True)
        self.assertFalse(decision["continue"])

    def test_dauerlauf_aus_stops_the_chain(self):
        decision = chain.decide("ok", messages(0), 13, "aus", False)
        self.assertFalse(decision["continue"])
        default_on = chain.decide("ok", messages(0), 13, "", False)
        self.assertTrue(default_on["continue"])
        other_value = chain.decide("ok", messages(0), 13, "an", False)
        self.assertTrue(other_value["continue"])

    def test_workflow_starts_only_by_dispatch_and_chains_from_save(self):
        workflow = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("schedule:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertNotIn("Zeitfenster", workflow)
        self.assertIn("python3 ci/chain.py", workflow)
        self.assertIn("vars.DAUERLAUF", workflow)
        self.assertIn("actions: write", workflow)
        save = workflow.split("save:", 1)[1]
        self.assertIn("actions: write", save)
        prices = workflow.split("prices:", 1)[1].split("save:", 1)[0]
        self.assertNotIn("actions: write", prices)
        source = (ROOT / "ci" / "chain.py").read_text(encoding="utf-8")
        self.assertIn("Nächster Lauf wird nicht gestartet.", source)
        self.assertNotIn("decision[\"reason\"]", source.split("def main", 1)[1])


if __name__ == "__main__":
    unittest.main()
