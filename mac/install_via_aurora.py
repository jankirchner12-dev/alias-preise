#!/usr/bin/env python3
"""
Automates Aurora Store onboarding (Anonymous login) -> install org.alias (arm64-v8a) -> launch org.alias.
"""
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ADB = os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")
OUT = Path(os.path.expanduser("~/alias-scraper"))
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


def adb(*args, check=False, timeout=30):
    p = subprocess.run([ADB, *args], capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(f"adb {args} failed: {p.stderr}")
    return p.stdout.strip()


def dump_nodes():
    adb("shell", "uiautomator dump /data/local/tmp/ui.xml")
    xml_path = OUT / "ui_step.xml"
    adb("pull", "/data/local/tmp/ui.xml", str(xml_path))
    if not xml_path.exists():
        return []
    root = ET.parse(xml_path).getroot()
    nodes = []
    for el in root.iter("node"):
        m = BOUNDS_RE.match(el.attrib.get("bounds", ""))
        if not m:
            continue
        b = tuple(int(g) for g in m.groups())
        nodes.append({
            "text": el.attrib.get("text", ""),
            "desc": el.attrib.get("content-desc", ""),
            "id": el.attrib.get("resource-id", ""),
            "clickable": el.attrib.get("clickable", "false") == "true",
            "bounds": b,
            "cx": (b[0] + b[2]) // 2,
            "cy": (b[1] + b[3]) // 2,
        })
    return nodes


def tap_matching(nodes, *keywords):
    for kw in keywords:
        kwl = kw.lower()
        for n in nodes:
            lbl = (n["text"] or n["desc"]).strip().lower()
            if lbl == kwl or (len(kwl) >= 4 and kwl in lbl):
                print(f"  Tapping {lbl!r} at ({n['cx']}, {n['cy']})")
                adb("shell", f"input tap {n['cx']} {n['cy']}")
                return lbl
    return None


def screencap(name):
    p = subprocess.run([ADB, "exec-out", "screencap", "-p"], capture_output=True, timeout=30)
    if p.stdout:
        (OUT / name).write_bytes(p.stdout)


def is_alias_installed():
    return "package:org.alias" in adb("shell", "pm list packages org.alias")


def main():
    print("=== Launching Aurora Store ===")
    adb("shell", "am start -n com.aurora.store/.MainActivity")
    time.sleep(4)

    # Walk through Aurora Store onboarding / Anonymous sign-in (up to 12 taps)
    for step in range(12):
        nodes = dump_nodes()
        labels = [n["text"] or n["desc"] for n in nodes if (n["text"] or n["desc"]).strip()]
        print(f"Step {step}: visible={labels[:12]}")
        # If we're on the main Aurora home screen (has Apps / Games / Updates / Search), break
        joined = " | ".join(l.lower() for l in labels)
        if ("apps" in joined and "games" in joined) or "for you" in joined or "search" in joined:
            if "anonymous" not in joined and "next" not in joined and "get started" not in joined:
                print("Reached Aurora Store main screen!")
                break
        tapped = tap_matching(
            nodes,
            "anonymous",
            "allow",
            "while using the app",
            "next",
            "finish",
            "get started",
            "continue",
            "grant",
            "ok",
            "skip",
            "accept",
        )
        if not tapped:
            print("  No matching onboarding button; waiting 3s...")
            time.sleep(3)
        else:
            time.sleep(3)

    # Open org.alias directly in Aurora Store
    print("=== Opening org.alias in Aurora Store ===")
    adb("shell", 'am start -a android.intent.action.VIEW -d "market://details?id=org.alias" com.aurora.store')
    time.sleep(6)
    screencap("screen_aurora_alias.png")

    for attempt in range(5):
        nodes = dump_nodes()
        labels = [n["text"] or n["desc"] for n in nodes if (n["text"] or n["desc"]).strip()]
        print(f"Detail screen attempt {attempt}: {labels[:12]}")
        tapped = tap_matching(nodes, "install", "download", "open", "allow")
        if tapped:
            time.sleep(4)
            break
        time.sleep(3)

    # Wait up to 180s for org.alias to download & install (confirming any system install dialog)
    print("=== Waiting for org.alias installation (up to 180s) ===")
    for i in range(36):
        if is_alias_installed():
            print(f"org.alias installed after {i*5}s!")
            break
        # Check for Android package installer confirmation button
        if i % 2 == 1:
            nodes = dump_nodes()
            tap_matching(nodes, "install", "allow", "update", "ok")
        time.sleep(5)

    if not is_alias_installed():
        screencap("screen_aurora_stuck.png")
        print("org.alias not installed yet; saved screen_aurora_stuck.png")
        return 1

    print("=== Launching org.alias ===")
    adb("shell", "monkey -p org.alias -c android.intent.category.LAUNCHER 1")
    time.sleep(12)
    print("Focus:", adb("shell", "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp' | head -n 3"))
    print("PID:", adb("shell", "pidof org.alias"))
    screencap("screen_launch.png")
    adb("shell", "uiautomator dump /data/local/tmp/ui_launch.xml")
    adb("pull", "/data/local/tmp/ui_launch.xml", str(OUT / "ui_launch.xml"))
    print("Saved screen_launch.png and ui_launch.xml!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
