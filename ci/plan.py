#!/usr/bin/env python3
"""Split suchen.txt across VMs. The VM count lives only here."""
from __future__ import annotations

import json
import os
from pathlib import Path

from suchen import parse_suchen

VMS = 13


def distribute(searches: list[tuple[str, int | str]], vms: int = VMS) -> list[dict]:
    """Round-robin. Fewer searches than VMs means fewer VMs."""
    if not searches:
        return []
    count = min(vms, len(searches))
    buckets = [[] for _ in range(count)]
    for index, (term, amount) in enumerate(searches):
        buckets[index % count].append({"term": term, "count": amount})
    matrix = []
    for index, items in enumerate(buckets):
        matrix.append({"index": index, "searches": items})
    return matrix


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    searches = parse_suchen(root / "suchen.txt")
    matrix = distribute(searches)
    payload = json.dumps({"include": matrix}, ensure_ascii=False)
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"matrix={payload}\n")
            fh.write(f"vms={len(matrix)}\n")
    print(f"VMs: {len(matrix)}")
    print(f"Suchen: {len(searches)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
