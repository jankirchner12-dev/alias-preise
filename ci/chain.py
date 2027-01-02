#!/usr/bin/env python3
"""Decide whether the finished run may start the next workflow_dispatch."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / ".work" / "chain_input.json"
WORKFLOW = "daily.yml"
ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")

# Logout, lock and security prompts. A majority of these stops the chain.
BLOCK_MARKERS = (
    "alias hat diese vm abgemeldet",
    "abgemeldet",
    "ausgeloggt",
    "sperre",
    "gesperrt",
    "account locked",
    "account suspended",
    "account blocked",
    "bestätigungscode",
    "sicherheitsabfrage",
    "zusätzliche prüfung",
    "captcha",
    "unusual activity",
    "security check",
)


def vm_blocked(message: str) -> bool:
    text = (message or "").casefold()
    if not text:
        return False
    if any(marker in text for marker in BLOCK_MARKERS):
        return True
    if ("verification" in text or "verify" in text) and ("code" in text or "security" in text):
        return True
    if "blocked" in text and ("account" in text or "access" in text):
        return True
    return False


def majority_blocked(messages: list[str], expected_vms: int) -> bool:
    total = expected_vms if expected_vms > 0 else len(messages)
    if total <= 0:
        return False
    blocked = sum(1 for message in messages if vm_blocked(message))
    return blocked * 2 > total


def decide(
    status: str,
    vm_messages: list[str],
    expected_vms: int,
    dauerlauf: str | None,
    other_active: bool,
) -> dict:
    """Return whether the next run may start. Reasons stay out of the public log."""
    if status == "error" or not status:
        return {"continue": False, "reason": "Gesamtstatus ist error."}
    if majority_blocked(vm_messages, expected_vms):
        return {"continue": False, "reason": "Abmeldung, Sperre oder Sicherheitsabfrage bei der Mehrheit der VMs."}
    if other_active:
        return {"continue": False, "reason": "Ein anderer Lauf wartet oder läuft bereits."}
    if str(dauerlauf or "").strip().casefold() == "aus":
        return {"continue": False, "reason": "DAUERLAUF ist aus."}
    return {"continue": True, "reason": ""}


def account_stop(status: str, vm_messages: list[str], expected_vms: int) -> dict:
    """Stop reasons that belong in the encrypted status, before the live run check."""
    return decide(status, vm_messages, expected_vms, dauerlauf="", other_active=False)


def api(method: str, url: str, token: str, payload: dict | None = None) -> tuple[int, dict | list | None]:
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            parsed = json.loads(body.decode()) if body else None
            return response.status, parsed
    except urllib.error.HTTPError as exc:
        return exc.code, None


def other_active_runs(repo: str, token: str, current_id: str) -> bool:
    seen = set()
    for status in ACTIVE:
        url = (
            f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/runs"
            f"?status={status}&per_page=20"
        )
        code, payload = api("GET", url, token)
        if code != 200 or not isinstance(payload, dict):
            raise RuntimeError("runs")
        for run in payload.get("workflow_runs") or []:
            run_id = str(run.get("id") or "")
            if run_id and run_id != str(current_id):
                seen.add(run_id)
    return bool(seen)


def dispatch(repo: str, token: str) -> bool:
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{WORKFLOW}/dispatches"
    code, _payload = api("POST", url, token, {"ref": "main"})
    return code == 204


def main() -> int:
    if not INPUT.exists():
        print("Nächster Lauf wird nicht gestartet.", flush=True)
        return 0
    payload = json.loads(INPUT.read_text(encoding="utf-8"))
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    token = os.environ.get("GITHUB_TOKEN") or ""
    current = os.environ.get("GITHUB_RUN_ID") or ""
    dauerlauf = os.environ.get("DAUERLAUF") or ""
    try:
        other = other_active_runs(repo, token, current) if repo and token else True
    except Exception:
        print("Nächster Lauf wird nicht gestartet.", flush=True)
        return 0
    decision = decide(
        str(payload.get("status") or ""),
        list(payload.get("vm_messages") or []),
        int(payload.get("expected_vms") or 0),
        dauerlauf,
        other,
    )
    if not decision["continue"]:
        print("Nächster Lauf wird nicht gestartet.", flush=True)
        return 0
    if not dispatch(repo, token):
        print("Nächster Lauf wird nicht gestartet.", flush=True)
        return 1
    print("Nächster Lauf gestartet.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
