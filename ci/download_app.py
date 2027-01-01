#!/usr/bin/env python3
"""Download the Alias XAPK at runtime. APKs are never stored in the repository."""
from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
URLS = [
    "https://d.apkpure.com/b/XAPK/org.alias?version=latest",
    "https://d.apkpure.net/b/XAPK/org.alias?version=latest",
]
MIN_BYTES = 50_000_000


def valid_xapk(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < MIN_BYTES:
        return False
    if path.read_bytes()[:2] != b"PK":
        return False
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile:
        return False
    return "org.alias.apk" in names and any(n.endswith(".apk") for n in names)


def download(url: str, dest: Path) -> None:
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urlopen(req, timeout=180) as resp:
        dest.write_bytes(resp.read())


def main() -> int:
    dest = Path(os.environ.get("ALIAS_XAPK", ".cache/alias/alias.xapk"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    cached = dest if valid_xapk(dest) else None
    errors = []
    for url in URLS:
        tmp = dest.with_suffix(".part")
        host = url.split("/")[2]
        try:
            print(f"Lade Alias-XAPK von {host}")
            download(url, tmp)
            if not valid_xapk(tmp):
                size = tmp.stat().st_size if tmp.exists() else 0
                errors.append(f"{host}: Antwort ist kein Alias-XAPK ({size} Bytes)")
                tmp.unlink(missing_ok=True)
                continue
            tmp.replace(dest)
            print(f"XAPK gespeichert ({dest.stat().st_size} Bytes)")
            return 0
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            errors.append(f"{host}: {type(exc).__name__}")
            tmp.unlink(missing_ok=True)
    if cached is not None:
        print("Download fehlgeschlagen, verwende zwischengespeichertes XAPK.")
        return 0
    print("Alias-XAPK konnte nicht geladen werden.")
    for item in errors:
        print(f"- {item}")
    print(
        "Erwartet wird ein ZIP mit org.alias.apk. "
        "Prüfe, ob APKPure die Datei noch unter d.apkpure.com oder d.apkpure.net ausliefert."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
