#!/usr/bin/env python3
"""Load, skip and merge Alias results across daily runs."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import crypto_box

SKIP_DAYS = 7
KEEP_DAYS = 60


class ResumeError(RuntimeError):
    """Previous results exist but could not be loaded. Do not overwrite them."""


def parse_time(value: str) -> dt.datetime | None:
    if not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp


def shoe_key(row: dict) -> tuple[str, str]:
    term = (row.get("search_term") or "").strip().casefold()
    sku = (row.get("sku") or "").strip() or (row.get("product_name") or "").strip()
    return term, sku


def saved_skus(rows: list[dict], term: str) -> set[str]:
    want = term.strip().casefold()
    found = set()
    for row in rows:
        if (row.get("search_term") or "").strip().casefold() != want:
            continue
        sku = (row.get("sku") or "").strip()
        if sku:
            found.add(sku)
    return found


def refresh_skus(rows: list[dict], term: str, now: dt.datetime, days: int = SKIP_DAYS) -> list[str]:
    """Saved shoes older than `days`, oldest timestamp first."""
    want = term.strip().casefold()
    oldest: dict[str, dt.datetime] = {}
    for row in rows:
        if (row.get("search_term") or "").strip().casefold() != want:
            continue
        sku = (row.get("sku") or "").strip()
        stamp = parse_time(row.get("timestamp") or "")
        if not sku or stamp is None:
            continue
        if now - stamp <= dt.timedelta(days=days):
            continue
        if sku not in oldest or stamp < oldest[sku]:
            oldest[sku] = stamp
    return [sku for sku, _stamp in sorted(oldest.items(), key=lambda item: item[1])]


def recent_skus(rows: list[dict], term: str, now: dt.datetime, days: int = SKIP_DAYS) -> set[str]:
    want = term.strip().casefold()
    found = set()
    for row in rows:
        if (row.get("search_term") or "").strip().casefold() != want:
            continue
        stamp = parse_time(row.get("timestamp") or "")
        if stamp is None:
            continue
        if now - stamp <= dt.timedelta(days=days):
            sku = (row.get("sku") or "").strip()
            if sku:
                found.add(sku)
    return found


def merge_rows(
    old_rows: list[dict],
    new_rows: list[dict],
    active_terms: list[str],
    now: dt.datetime,
    keep_days: int = KEEP_DAYS,
) -> list[dict]:
    active = {term.strip().casefold() for term in active_terms}
    merged: dict[tuple[str, str], list[dict]] = {}

    def absorb(rows: list[dict], replace: bool) -> None:
        grouped: dict[tuple[str, str], list[dict]] = {}
        for row in rows:
            grouped.setdefault(shoe_key(row), []).append(row)
        for key, group in grouped.items():
            term, _sku = key
            if term not in active:
                continue
            stamp = parse_time(group[0].get("timestamp") or "")
            if stamp is None or now - stamp > dt.timedelta(days=keep_days):
                continue
            if replace or key not in merged:
                merged[key] = group

    absorb(old_rows, replace=False)
    absorb(new_rows, replace=True)
    out = []
    for group in merged.values():
        out.extend(group)
    return out


def http_get(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": "alias-preise-ci", "Cache-Control": "no-cache"})
    try:
        with urlopen(req, timeout=60) as resp:
            return resp.read()
    except HTTPError as exc:
        if exc.code == 404:
            raise
        raise ResumeError(f"Ergebnis-Download fehlgeschlagen ({exc.code}).") from exc
    except URLError as exc:
        raise ResumeError("Ergebnis-Download fehlgeschlagen (Netzwerk).") from exc


def newest_data_date(index: dict) -> str | None:
    """Newest day whose status is ok or partial. Error days are ignored."""
    runs = index.get("runs") or []
    good = [
        r.get("date") or ""
        for r in runs
        if r.get("date") and r.get("status") in {"ok", "partial"}
    ]
    good.sort(reverse=True)
    return good[0] if good else None


def results_sha_from_ls_remote(output: str) -> str | None:
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "refs/heads/results":
            return parts[0]
    return None


def clone_results(remote: str, dest: Path, auth: list[str] | None = None) -> str | None:
    """Clone results if the branch exists. Return its commit SHA, or None if it is absent.

    A failed ls-remote or a failed clone of an existing branch raises ResumeError.
    """
    auth = auth or []
    # Run outside the project checkout. actions/checkout may already store an
    # Authorization header there; a second one makes GitHub answer 400.
    git_cwd = tempfile.mkdtemp(prefix="alias-git-")
    listed = subprocess.run(
        ["git", *auth, "ls-remote", remote, "refs/heads/results"],
        cwd=git_cwd,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        raise ResumeError("results-Branch konnte nicht geprüft werden.")
    sha = results_sha_from_ls_remote(listed.stdout or "")
    if not sha:
        return None
    if dest.exists():
        subprocess.run(["rm", "-rf", str(dest)], check=False)
    cloned = subprocess.run(
        ["git", *auth, "clone", "--depth", "1", "--branch", "results", remote, str(dest)],
        cwd=git_cwd,
        capture_output=True,
        text=True,
    )
    if cloned.returncode != 0:
        raise ResumeError("results konnte nicht geladen werden.")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=dest, capture_output=True, text=True)
    if head.returncode != 0 or head.stdout.strip() != sha:
        raise ResumeError("results hat sich während des Ladens geändert.")
    return sha


def load_previous_from_dir(clone: Path, key_file: Path, work: Path) -> dict | None:
    """Load the newest ok/partial day from an already cloned results branch."""
    index_path = clone / "index.json"
    if not index_path.exists():
        return None
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ResumeError("index.json ist unlesbar.") from exc
    date = newest_data_date(index)
    if not date:
        return None
    day = clone / date
    work.mkdir(parents=True, exist_ok=True)
    plain = {}
    for name in ("data.json", "sizes.csv"):
        enc = day / f"{name}.enc"
        if not enc.exists():
            raise ResumeError(f"{name} fehlt im neuesten Ergebnis.")
        dest = work / name
        try:
            crypto_box.decrypt_file(enc, dest, key_file)
        except Exception as exc:
            raise ResumeError("Altes Ergebnis konnte nicht entschlüsselt werden.") from exc
        plain[name] = dest
    # images.zip lives on the newest day that still has one.
    zip_enc = None
    for folder in sorted((p for p in clone.iterdir() if p.is_dir()), reverse=True):
        candidate = folder / "images.zip.enc"
        if candidate.exists():
            zip_enc = candidate
            break
    images = work / "images"
    images.mkdir(exist_ok=True)
    if zip_enc is not None:
        dest = work / "images.zip"
        try:
            crypto_box.decrypt_file(zip_enc, dest, key_file)
        except Exception as exc:
            raise ResumeError("Altes Ergebnis konnte nicht entschlüsselt werden.") from exc
        with zipfile.ZipFile(dest) as zf:
            zf.extractall(images)
    rows = list(csv.DictReader(io.StringIO(plain["sizes.csv"].read_text(encoding="utf-8"))))
    return {"date": date, "rows": rows, "images": images}
