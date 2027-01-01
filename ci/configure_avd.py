#!/usr/bin/env python3
"""Match the emulator display to the proven 1080x2400 scraper coordinates."""
from __future__ import annotations

import os
from pathlib import Path

AVD = os.environ.get("ALIAS_AVD", "test")
CONFIG = Path.home() / ".android" / "avd" / f"{AVD}.avd" / "config.ini"

UPDATES = {
    "hw.lcd.width": "1080",
    "hw.lcd.height": "2400",
    "hw.lcd.density": "420",
    "hw.ramSize": "3072",
    "vm.heapSize": "512",
    "hw.keyboard": "yes",
    "disk.dataPartition.size": "6G",
}


def main() -> None:
    if not CONFIG.exists():
        raise SystemExit(f"AVD-Konfiguration fehlt: {CONFIG}")
    lines = CONFIG.read_text(encoding="utf-8").splitlines()
    seen = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in UPDATES:
            out.append(f"{key}={UPDATES[key]}")
            seen.add(key)
        else:
            out.append(line)
    for key, value in UPDATES.items():
        if key not in seen:
            out.append(f"{key}={value}")
    CONFIG.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("AVD auf 1080x2400 gesetzt")


if __name__ == "__main__":
    main()
