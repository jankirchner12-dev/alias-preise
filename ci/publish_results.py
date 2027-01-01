#!/usr/bin/env python3
"""Replace the results branch with one orphan commit. Never touches main."""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS_REF = "refs/heads/results"
KEEP_DAYS = 30


def git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True)


def should_keep_existing(existing_status: str, new_status: str) -> bool:
    """A failed run must not replace a good result from the same day."""
    return new_status == "error" and existing_status in {"ok", "partial"}


def assert_results_only(ref: str) -> None:
    if ref != RESULTS_REF:
        raise SystemExit("Abbruch: es darf nur refs/heads/results geschrieben werden.")


def keep_recent_days(dest: Path, today: str, keep_days: int = KEEP_DAYS) -> None:
    cutoff = dt.date.fromisoformat(today) - dt.timedelta(days=keep_days)
    for child in list(dest.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        try:
            day = dt.date.fromisoformat(child.name)
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(child)
        elif child.name != today and (dest / today / "images.zip.enc").exists():
            old_zip = child / "images.zip.enc"
            if old_zip.exists():
                old_zip.unlink()


def main() -> int:
    date = os.environ["ALIAS_RESULT_DATE"]
    status = os.environ["ALIAS_RESULT_STATUS"]
    products = int(os.environ["ALIAS_RESULT_PRODUCTS"])
    searches = int(os.environ["ALIAS_RESULT_SEARCHES"])
    enc_dir = Path(os.environ["ALIAS_ENC_DIR"])
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    remote_override = os.environ.get("ALIAS_RESULTS_REMOTE", "")
    if not remote_override and (not repo or not token):
        raise SystemExit("GITHUB_REPOSITORY oder GITHUB_TOKEN fehlt.")

    remote = remote_override or f"https://github.com/{repo}.git"
    auth: list[str] = []
    if token and not remote_override:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        print(f"::add-mask::{basic}", flush=True)
        auth = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]

    def git_auth(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *auth, *args], cwd=cwd, check=check, capture_output=True, text=True)

    assert_results_only(RESULTS_REF)
    with tempfile.TemporaryDirectory() as tmp:
        previous = Path(tmp) / "previous"
        git_cwd = Path(tmp) / "git"
        git_cwd.mkdir()
        listed = git_auth(["ls-remote", remote, RESULTS_REF], git_cwd, check=False)
        if listed.returncode != 0:
            print(" results-Branch konnte nicht geprüft werden.")
            return 1
        remote_sha = ""
        for line in (listed.stdout or "").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] == RESULTS_REF:
                remote_sha = parts[0]
        expected = os.environ.get("ALIAS_RESULTS_SHA", "")
        if expected and remote_sha and expected != remote_sha:
            print("results hat sich seit dem Laden geändert. Abbruch ohne Überschreiben.")
            return 1
        dest = Path(tmp) / "fresh"
        dest.mkdir()
        if remote_sha:
            fetched = git_auth(["clone", "--depth", "1", "--branch", "results", remote, str(previous)], git_cwd, check=False)
            if fetched.returncode != 0:
                print("results konnte nicht geladen werden. Abbruch ohne Überschreiben.")
                return 1
            cloned = git(["rev-parse", "HEAD"], previous).stdout.strip()
            if cloned != remote_sha:
                print("results hat sich seit dem Laden geändert. Abbruch ohne Überschreiben.")
                return 1
            for child in previous.iterdir():
                if child.name == ".git":
                    continue
                target = dest / child.name
                if child.is_dir():
                    shutil.copytree(child, target)
                else:
                    shutil.copy2(child, target)

        index_path = dest / "index.json"
        index = {"runs": []}
        if index_path.exists():
            try:
                index = json.loads(index_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                index = {"runs": []}
        existing = next((r for r in index.get("runs", []) if r.get("date") == date), None)
        if existing and should_keep_existing(str(existing.get("status", "")), status):
            print("Vorhandenes Ergebnis dieses Tages bleibt erhalten.")
            return 0

        day = dest / date
        if day.exists():
            shutil.rmtree(day)
        day.mkdir(parents=True)
        for src in sorted(enc_dir.glob("*.enc")):
            shutil.copy2(src, day / src.name)

        keep_recent_days(dest, date)
        runs = [r for r in index.get("runs", []) if r.get("date") != date]
        runs.append({"date": date, "status": status, "products": products, "searches": searches})
        cutoff = (dt.date.fromisoformat(date) - dt.timedelta(days=KEEP_DAYS)).isoformat()
        runs = [r for r in runs if (r.get("date") or "") >= cutoff]
        runs.sort(key=lambda r: r.get("date", ""), reverse=True)
        index_path.write_text(json.dumps({"runs": runs}, indent=2) + "\n", encoding="utf-8")

        git(["init"], dest)
        git(["checkout", "-b", "results"], dest)
        git(["config", "user.name", "github-actions[bot]"], dest)
        git(["config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], dest)
        git(["add", "-A"], dest)
        git(["commit", "-m", f"Encrypted results {date}"], dest)
        # Safety: the push target is the results ref and nothing else.
        assert_results_only(RESULTS_REF)
        push_args = ["push", remote, f"HEAD:{RESULTS_REF}"]
        if remote_sha:
            push_args = ["push", f"--force-with-lease={RESULTS_REF}:{remote_sha}", remote, f"HEAD:{RESULTS_REF}"]
        pushed = git_auth(push_args, dest, check=False)
        if pushed.returncode != 0:
            print("Push auf den Branch results ist fehlgeschlagen.")
            return 1
    print(f"Verschlüsselte Ergebnisse für {date} veröffentlicht.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
