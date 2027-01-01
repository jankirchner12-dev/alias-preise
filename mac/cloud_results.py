#!/usr/bin/env python3
"""Fetch and decrypt daily Alias results. Standard library only."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

APP_DIR = Path(__file__).resolve().parent
KEY_PATH = Path.home() / "alias-scraper" / "cloud_key.txt"
CACHE = Path.home() / "alias-scraper" / "cloud_cache"
OPENSSL = "/usr/bin/openssl"
REPO_FILE = APP_DIR / "cloud_repo.txt"
DEFAULT_REPO = "jankirchner12-dev/alias-preise"

# Must match ci/crypto_box.py and macOS LibreSSL 3.3.6.
OPENSSL_ARGS = [
    "enc",
    "-d",
    "-aes-256-cbc",
    "-pbkdf2",
    "-iter",
    "10000",
    "-md",
    "sha256",
    "-salt",
]


def repo_slug() -> str:
    if REPO_FILE.exists():
        value = REPO_FILE.read_text(encoding="utf-8").strip()
        if value:
            return value
    return DEFAULT_REPO


def raw_url(path: str) -> str:
    return f"https://raw.githubusercontent.com/{repo_slug()}/results/{path}"


def http_get(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": "alias-preise-mac", "Cache-Control": "no-cache"})
    with urlopen(req, timeout=60) as resp:
        return resp.read()


def has_key() -> bool:
    return KEY_PATH.exists() and KEY_PATH.read_text(encoding="utf-8").strip() != ""


def save_key(value: str) -> None:
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    KEY_PATH.write_text(value.strip() + "\n", encoding="utf-8")
    os.chmod(KEY_PATH, 0o600)


def list_dates() -> list[dict]:
    try:
        raw = http_get(raw_url("index.json"))
    except HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    data = json.loads(raw.decode("utf-8"))
    runs = data.get("runs", [])
    return runs if isinstance(runs, list) else []


def decrypt_file(src: Path, dest: Path) -> None:
    if not Path(OPENSSL).exists():
        raise RuntimeError("/usr/bin/openssl wurde nicht gefunden.")
    if not has_key():
        raise RuntimeError("Bitte zuerst den RESULTS_KEY speichern.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [OPENSSL, *OPENSSL_ARGS, "-in", str(src), "-out", str(dest), "-pass", f"file:{KEY_PATH}"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError("Entschlüsselung fehlgeschlagen. RESULTS_KEY prüfen.")


def load_day(date: str) -> dict:
    if len(date) != 10 or date[4] != "-" or date[7] != "-":
        raise RuntimeError("Datum muss YYYY-MM-DD sein.")
    day_cache = CACHE / date
    if day_cache.exists():
        shutil.rmtree(day_cache)
    day_cache.mkdir(parents=True)
    names = ["data.json.enc", "shoes.csv.enc", "sizes.csv.enc", "images.zip.enc", "status.json.enc", "failure.png.enc"]
    fetched = []
    for name in names:
        try:
            blob = http_get(raw_url(f"{date}/{name}"))
        except HTTPError as exc:
            if exc.code == 404:
                continue
            raise
        except URLError as exc:
            raise RuntimeError(f"Download fehlgeschlagen: {exc.reason}") from exc
        enc_path = day_cache / name
        enc_path.write_bytes(blob)
        plain = day_cache / name[: -len(".enc")]
        decrypt_file(enc_path, plain)
        fetched.append(name)
    if "data.json.enc" not in fetched and "status.json.enc" not in fetched:
        raise RuntimeError(f"Keine Cloud-Ergebnisse für {date}.")
    rows = []
    data_path = day_cache / "data.json"
    if data_path.exists():
        rows = json.loads(data_path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            rows = []
    images = day_cache / "images"
    images.mkdir(exist_ok=True)
    zip_path = day_cache / "images.zip"
    if not zip_path.exists():
        # images.zip is kept only on the newest day.
        try:
            runs = list_dates()
        except Exception:
            runs = []
        newest = runs[0]["date"] if runs else ""
        if newest and newest != date:
            try:
                blob = http_get(raw_url(f"{newest}/images.zip.enc"))
                enc_path = day_cache / "images.zip.enc"
                enc_path.write_bytes(blob)
                decrypt_file(enc_path, zip_path)
            except HTTPError as exc:
                if exc.code != 404:
                    raise
    if zip_path.exists():
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(images)
    for row in rows:
        image_name = Path(str(row.get("image") or "")).name
        local = images / image_name
        row["image"] = str(local) if image_name and local.exists() else ""
    status = {}
    status_path = day_cache / "status.json"
    if status_path.exists():
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            status = {}
    failure = day_cache / "failure.png"
    return {
        "date": date,
        "rows": rows,
        "status": status,
        "failure_image": str(failure) if failure.exists() else "",
        "files": fetched,
    }
