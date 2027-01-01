#!/usr/bin/env python3
"""Parse suchen.txt: one search per line, `term; count`."""
from __future__ import annotations

from pathlib import Path

ALL_CAP = 500


def parse_suchen(path: Path) -> list[tuple[str, int | str]]:
    if not path.exists():
        raise SystemExit(f"Suchdatei fehlt: {path}")
    searches: list[tuple[str, int | str]] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ";" not in line:
            raise SystemExit(f"suchen.txt Zeile {lineno}: erwartet 'Begriff; Anzahl'")
        term, count_raw = line.split(";", 1)
        term = term.strip()
        count_raw = count_raw.strip()
        if not term:
            raise SystemExit(f"suchen.txt Zeile {lineno}: Suchbegriff fehlt")
        if count_raw.lower() in {"alle", "all"}:
            searches.append((term, "alle"))
            continue
        try:
            count = int(count_raw)
        except ValueError as exc:
            raise SystemExit(
                f"suchen.txt Zeile {lineno}: Anzahl muss eine Zahl oder 'alle' sein"
            ) from exc
        if count < 1:
            raise SystemExit(f"suchen.txt Zeile {lineno}: Anzahl muss mindestens 1 sein")
        searches.append((term, min(count, ALL_CAP)))
    if not searches:
        raise SystemExit("suchen.txt enthält keine Suchen.")
    return searches
