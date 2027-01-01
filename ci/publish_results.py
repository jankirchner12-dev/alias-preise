#!/usr/bin/env python3
"""Commit encrypted daily files to the results branch. Plaintext stays off git."""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True)


def should_keep_existing(existing_status: str, new_status: str) -> bool:
    """A failed run must not replace a good result from the same day."""
    return new_status == "error" and existing_status in {"ok", "partial"}


def main() -> int:
    date = os.environ["ALIAS_RESULT_DATE"]
    status = os.environ["ALIAS_RESULT_STATUS"]
    products = int(os.environ["ALIAS_RESULT_PRODUCTS"])
    searches = int(os.environ["ALIAS_RESULT_SEARCHES"])
    enc_dir = Path(os.environ["ALIAS_ENC_DIR"])
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    if not repo or not token:
        raise SystemExit("GITHUB_REPOSITORY oder GITHUB_TOKEN fehlt.")

    remote = f"https://github.com/{repo}.git"
    # GitHub accepts only Basic auth for git over HTTPS.
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    print(f"::add-mask::{basic}", flush=True)
    auth = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]

    def git_auth(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *auth, *args], cwd=cwd, check=check, capture_output=True, text=True)

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "results"
        fetched = git_auth(["clone", "--depth", "1", "--branch", "results", remote, str(dest)], ROOT, check=False)
        if fetched.returncode != 0:
            dest.mkdir(parents=True)
            git(["init"], dest)
            git(["checkout", "-b", "results"], dest)
            git(["remote", "add", "origin", remote], dest)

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

        runs = [r for r in index.get("runs", []) if r.get("date") != date]
        runs.append({"date": date, "status": status, "products": products, "searches": searches})
        runs.sort(key=lambda r: r.get("date", ""), reverse=True)
        index_path.write_text(json.dumps({"runs": runs}, indent=2) + "\n", encoding="utf-8")

        git(["config", "user.name", "github-actions[bot]"], dest)
        git(["config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], dest)
        git(["add", "index.json", date], dest)
        staged = git(["diff", "--cached", "--quiet"], dest, check=False)
        if staged.returncode == 0:
            print("Keine neuen Ergebnisdateien.")
            return 0
        git(["commit", "-m", f"Encrypted results {date}"], dest)
        pushed = git_auth(["push", "origin", "HEAD:results"], dest, check=False)
        if pushed.returncode != 0:
            # Do not print the remote URL; it contains the token.
            print("Push auf den Branch results ist fehlgeschlagen.")
            return 1
    print(f"Verschlüsselte Ergebnisse für {date} veröffentlicht.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
