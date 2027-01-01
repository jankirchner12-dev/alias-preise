#!/usr/bin/env python3
"""Load, skip and merge Alias results across daily runs."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import crypto_box

SKIP_DAYS = 7
KEEP_DAYS = 30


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
    runs = index.get("runs") or []
    dates = sorted((r.get("date") or "" for r in runs if r.get("date")), reverse=True)
    return dates[0] if dates else None


def load_previous(repo: str, key_file: Path, work: Path) -> dict | None:
    """Return previous rows and images, or None when no result exists yet.

    Network, server and decrypt failures raise ResumeError.
    """
    base = f"https://raw.githubusercontent.com/{repo}/results"
    try:
        raw_index = http_get(f"{base}/index.json")
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise ResumeError(f"Ergebnis-Download fehlgeschlagen ({exc.code}).") from exc
    try:
        index = json.loads(raw_index.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ResumeError("index.json ist unlesbar.") from exc
    date = newest_data_date(index)
    if not date:
        return None

    work.mkdir(parents=True, exist_ok=True)
    plain = {}
    for name in ("data.json", "sizes.csv", "images.zip"):
        url = f"{base}/{date}/{name}.enc"
        try:
            blob = http_get(url)
        except HTTPError as exc:
            if exc.code == 404 and name == "images.zip":
                continue
            if exc.code == 404:
                raise ResumeError(f"{name} fehlt im neuesten Ergebnis.") from exc
            raise
        enc = work / f"{name}.enc"
        enc.write_bytes(blob)
        dest = work / name
        try:
            crypto_box.decrypt_file(enc, dest, key_file)
        except Exception as exc:
            raise ResumeError("Altes Ergebnis konnte nicht entschlüsselt werden.") from exc
        plain[name] = dest

    rows = []
    if "sizes.csv" in plain:
        text = plain["sizes.csv"].read_text(encoding="utf-8")
        rows = list(csv.DictReader(io.StringIO(text)))
    elif "data.json" in plain:
        data = json.loads(plain["data.json"].read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else []
    images = work / "images"
    images.mkdir(exist_ok=True)
    if "images.zip" in plain:
        with zipfile.ZipFile(plain["images.zip"]) as zf:
            zf.extractall(images)
    return {"date": date, "rows": rows, "images": images}
