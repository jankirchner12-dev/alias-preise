#!/usr/bin/env python3
"""Alias price scraper. Read-only: searches and reads prices. Never lists or sells.

Uses only the Python standard library and the local adb binary.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import struct
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Callable, Optional

ROOT = Path(__file__).resolve().parent
# CI runs on Linux with adb on PATH. ALIAS_ADB overrides the binary.
ADB = Path(os.environ["ALIAS_ADB"]) if os.environ.get("ALIAS_ADB") else Path("adb")
PACKAGE = "org.alias"
ACTIVITY = "org.alias/com.onesell.android.main.MainActivity"

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
SKU_RE = re.compile(r"^[A-Z0-9]{2,12}(?:[- ][A-Z0-9]{1,6}){0,2}$")
SKU_BUTTONS = {"SELL", "INFO", "SEARCH", "SHOES", "APPAREL", "ALL", "NEW", "SOLD"}
SIZE_RE = re.compile(r"^\d{1,2}(?:\.5)?$")
PRICE_RE = re.compile(r"^[\$€£]\s?[\d.,]+\s?[KkMm]?$")
LAST_SOLD_RE = re.compile(
    r"([\$€£]\s?[\d.,]+\s?[KkMm]?)\s*\|\s*([\d.]+)\s*(US\s*[MWY]?)?\s*SOLD",
    re.I,
)

Progress = Optional[Callable[[dict], None]]
ALL_MAX_ITEMS = 1000  # "alle" checks at most the first 1000 shoes of a search.
ALL_SCROLL_LIMIT = 1500
_active_cancel = None


class ScrapeCancelled(Exception):
    pass


def is_all(value) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"all", "alle"}


def check_cancel() -> None:
    if _active_cancel is not None and _active_cancel.is_set():
        raise ScrapeCancelled()


def pause(seconds: float) -> None:
    if _active_cancel is not None:
        if _active_cancel.wait(seconds):
            raise ScrapeCancelled()
    else:
        time.sleep(seconds)


class ScrapeError(RuntimeError):
    def __init__(self, message: str, public_message: str | None = None):
        super().__init__(message)
        self.public_message = public_message or message


class LoggedOutError(ScrapeError):
    """Alias logged this VM out, locked it, or asked for a security check."""


class Node:
    def __init__(self, text, desc, clazz, clickable, bounds, package="", password=False):
        self.text = (text or "").replace("\n", " ").strip()
        self.desc = (desc or "").strip()
        self.clazz = clazz or ""
        self.clickable = clickable
        self.package = package or ""
        self.password = password
        self.x1, self.y1, self.x2, self.y2 = bounds

    @property
    def cx(self):
        return (self.x1 + self.x2) // 2

    @property
    def cy(self):
        return (self.y1 + self.y2) // 2

    @property
    def label(self):
        return self.text or self.desc


def adb_bin() -> str:
    if os.environ.get("ALIAS_ADB"):
        return os.environ["ALIAS_ADB"]
    return "adb"


def adb(*args: str, timeout: int = 40, binary: bool = False):
    check_cancel()
    proc = subprocess.run(
        [adb_bin(), *args],
        capture_output=True,
        timeout=timeout,
    )
    if binary:
        return proc.stdout
    return proc.stdout.decode("utf-8", "replace").strip()


def shell(cmd: str, timeout: int = 40) -> str:
    return adb("shell", cmd, timeout=timeout)


def devices_online() -> bool:
    out = adb("devices")
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            return True
    return False


def dump_nodes(tmp: Path) -> list[Node]:
    tmp.parent.mkdir(parents=True, exist_ok=True)
    shell("uiautomator dump /data/local/tmp/alias_ui.xml")
    adb("pull", "/data/local/tmp/alias_ui.xml", str(tmp))
    if not tmp.exists():
        return []
    root = ET.parse(tmp).getroot()
    nodes: list[Node] = []
    for el in root.iter("node"):
        m = BOUNDS_RE.match(el.attrib.get("bounds", ""))
        if not m:
            continue
        bounds = tuple(int(g) for g in m.groups())
        nodes.append(
            Node(
                el.attrib.get("text", ""),
                el.attrib.get("content-desc", ""),
                el.attrib.get("class", ""),
                el.attrib.get("clickable", "false") == "true",
                bounds,
                el.attrib.get("package", ""),
                el.attrib.get("password", "false") == "true",
            )
        )
    guard_screen(nodes)
    return nodes


def detect_logged_out(nodes: list[Node]) -> bool:
    """True for login, onboarding, lock and security screens. Not for product names."""
    if not nodes:
        return False
    blob = labels(nodes).lower()
    packages = {n.package for n in nodes if n.package}
    if packages and PACKAGE not in packages:
        return False
    if any(n.password for n in nodes):
        return True
    if "alias or email" in blob or "alias or e-mail" in blob:
        return True
    if "sign up" in blob and "sign in" in blob:
        return True
    if any(n.label.lower() == "sign in" for n in nodes) and any("EditText" in n.clazz for n in nodes):
        return True
    phrases = (
        "session expired",
        "log in again",
        "login again",
        "unusual activity",
        "captcha",
        "account locked",
        "account suspended",
        "account blocked",
    )
    if any(phrase in blob for phrase in phrases):
        return True
    if ("verification" in blob or "verify" in blob) and ("code" in blob or "security" in blob):
        return True
    if "blocked" in blob and ("account" in blob or "access" in blob):
        return True
    return False


def app_in_foreground(nodes: list[Node]) -> bool:
    packages = {n.package for n in nodes if n.package}
    if not packages:
        return True
    return PACKAGE in packages


def guard_screen(nodes: list[Node]) -> None:
    if detect_logged_out(nodes):
        raise LoggedOutError("Alias hat diese VM abgemeldet")
    if nodes and not app_in_foreground(nodes):
        raise ScrapeError("Alias ist nicht im Vordergrund.")


def is_results_list(nodes: list[Node], term: str) -> bool:
    if not nodes or detect_logged_out(nodes) or not app_in_foreground(nodes):
        return False
    want = (term or "").strip().lower()
    field = next((n for n in nodes if "EditText" in n.clazz), None)
    if field and want and want in (field.text or "").lower():
        return True
    if field and parse_results(nodes):
        return True
    if any(n.text == "What do you want to sell?" for n in nodes) and parse_results(nodes):
        return True
    return False


def confirm_results_list(tmp: Path, term: str) -> list[Node]:
    nodes = dump_nodes(tmp)
    if is_results_list(nodes, term):
        return nodes
    if detect_logged_out(nodes):
        raise LoggedOutError("Alias hat diese VM abgemeldet")
    raise ScrapeError("Die Trefferliste ist nicht mehr sichtbar.")


def screencap_bytes() -> bytes:
    return adb("exec-out", "screencap", "-p", binary=True)


def tap(x: int, y: int) -> None:
    shell(f"input tap {int(x)} {int(y)}")


def swipe(x1, y1, x2, y2, ms=420) -> None:
    shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")


def back() -> None:
    shell("input keyevent 4")


def find_text(nodes: list[Node], text: str, exact: bool = True) -> Optional[Node]:
    want = text.lower()
    for n in nodes:
        lab = n.label.lower()
        if exact and lab == want:
            return n
        if not exact and want in lab:
            return n
    return None


def labels(nodes: list[Node]) -> str:
    return " | ".join(n.label for n in nodes if n.label)


def is_login(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    return "sign in" in blob or "sign up" in blob or "anmelden" in blob


def is_product(nodes: list[Node]) -> bool:
    texts = {n.text for n in nodes}
    return "INFO" in texts and "SELL" in texts


def is_search(nodes: list[Node]) -> bool:
    return any("EditText" in n.clazz for n in nodes) or any(
        n.text == "What do you want to sell?" for n in nodes
    )


def hide_keyboard() -> None:
    # ESC hides the keyboard without leaving the screen on most Android builds.
    shell("input keyevent 111")
    pause(0.4)


def ensure_app() -> None:
    if not devices_online():
        raise ScrapeError("Kein Android-Emulator per adb erreichbar.")
    shell(f"am start -n {ACTIVITY}")
    pause(2.0)


def goto_search(tmp: Path) -> list[Node]:
    import login as alias_login

    ensure_app()
    deadline = time.time() + 60
    unknown_since = None
    while time.time() < deadline:
        nodes = dump_nodes(tmp)
        login_nodes = alias_login.dump_nodes(tmp)
        try:
            if alias_login.dismiss_maybesource(login_nodes):
                unknown_since = None
                pause(1.0)
                continue
        except alias_login.LoginError as exc:
            alias_login.screenshot(tmp.parent / "login_state.png")
            raise ScrapeError(str(exc), getattr(exc, "public_message", str(exc))) from exc
        other = alias_login.other_error_text(login_nodes)
        if other:
            alias_login.screenshot(tmp.parent / "login_state.png")
            raise ScrapeError(
                f"Fehlerfenster der Alias-App: {other}",
                "Die Alias-App hat ein Fehlerfenster gezeigt.",
            )
        if alias_login.is_currency_dialog(login_nodes):
            try:
                alias_login.dismiss_currency(login_nodes)
            except alias_login.LoginError as exc:
                alias_login.screenshot(tmp.parent / "login_state.png")
                raise ScrapeError(str(exc)) from exc
            unknown_since = None
            pause(1.2)
            continue
        if alias_login.is_loading(login_nodes):
            unknown_since = None
            pause(1.0)
            continue
        if alias_login.is_unknown_dialog(login_nodes):
            now = time.time()
            if unknown_since is None:
                unknown_since = now
                pause(1.0)
                continue
            if now - unknown_since < 15:
                pause(1.0)
                continue
            alias_login.screenshot(tmp.parent / "login_state.png")
            raise ScrapeError(
                "Unbekanntes Fenster in der Alias-App. Es wurde nichts angetippt."
            )
        unknown_since = None
        if is_login(nodes) and not alias_login.is_home(login_nodes):
            raise ScrapeError(
                "Alias ist ausgeloggt. Bitte im Emulator selbst einloggen und erneut starten."
            )
        if is_search(nodes) and not is_product(nodes):
            return nodes
        # Home page: open SEARCH only. Never START LISTING, Link Accounts,
        # Add Payment Method, or Update to EUR.
        search_tab = find_text(nodes, "SEARCH")
        if search_tab and not is_product(nodes):
            tap(search_tab.cx, search_tab.cy)
            pause(1.5)
            field = None
            nodes = dump_nodes(tmp)
            for n in nodes:
                if "EditText" in n.clazz:
                    field = n
                    break
            if field:
                tap(field.cx, field.cy)
                pause(1.0)
            continue
        if is_product(nodes) or find_text(nodes, "Back") or any(n.desc == "Back" for n in nodes):
            back()
            pause(1.2)
            continue
        alias_login.screenshot(tmp.parent / "login_state.png")
        raise ScrapeError(
            "Unbekannte Seite in der Alias-App. Es wurde nichts angetippt."
        )
    nodes = dump_nodes(tmp)
    if is_login(nodes):
        raise ScrapeError(
            "Alias ist ausgeloggt. Bitte im Emulator selbst einloggen und erneut starten."
        )
    if not is_search(nodes):
        raise ScrapeError("Suchfeld der Alias-App wurde nicht gefunden.")
    return nodes


def clear_and_type(nodes: list[Node], term: str) -> None:
    field = next((n for n in nodes if "EditText" in n.clazz), None)
    if field is None:
        raise ScrapeError("Suchfeld nicht gefunden.")
    tap(field.cx, field.cy)
    pause(0.6)
    clear = next((n for n in nodes if n.desc == "Clear"), None)
    if clear:
        tap(clear.cx, clear.cy)
        pause(0.4)
    else:
        shell("input keyevent 123")
        for _ in range(40):
            shell("input keyevent 67")
    safe = (
        term.replace("\\", "")
        .replace('"', "")
        .replace("'", "")
        .replace(" ", "%s")
    )
    shell(f'input text "{safe}"')
    pause(3.2)


def looks_like_sku(text: str) -> bool:
    """True for Nike, Vans, adidas, New Balance and Asics style SKUs.

    Names, sizes, prices, years and buttons are not SKUs. A space is allowed
    but not required.
    """
    t = (text or "").strip()
    if not t or t.upper() in SKU_BUTTONS:
        return False
    if SIZE_RE.match(t) or PRICE_RE.match(t):
        return False
    if re.fullmatch(r"(?:19|20)\d{2}", t):
        return False
    # Youth and kids sizes such as 6Y, 10C, 10.5C. Plain sizes are already rejected.
    if re.fullmatch(r"\d{1,2}(?:\.5)?[A-Za-z]", t):
        return False
    # On Running and similar dotted SKUs, for example 61.98965.
    if re.fullmatch(r"\d{2}\.\d{4,6}", t):
        return True
    if not SKU_RE.match(t):
        return False
    if not any(c.isdigit() for c in t):
        return False
    if any(c.isalpha() for c in t):
        return True
    # Jordan and Puma SKUs are digits with a space, for example 554724 058.
    return " " in t


def parse_results(nodes: list[Node]) -> list[dict]:
    skus = []
    for n in nodes:
        t = n.text.strip()
        if n.x1 < 250 or n.x1 > 700:
            continue
        if looks_like_sku(t):
            skus.append(n)
    skus.sort(key=lambda n: n.y1)
    rows = []
    for sku in skus:
        name = ""
        last_sold = ""
        last_size = ""
        for n in nodes:
            if n.x1 < 250 or n.x1 > 900:
                continue
            if n.y1 < sku.y1 - 10 or n.y1 > sku.y2 + 220:
                continue
            if n is sku:
                continue
            if LAST_SOLD_RE.search(n.text):
                m = LAST_SOLD_RE.search(n.text)
                last_sold = m.group(1).replace(" ", "")
                last_size = (m.group(2) + (" " + m.group(3).strip() if m.group(3) else "")).strip()
            elif n.text and n.text != sku.text and not n.text.startswith("ALL") and n.text not in {"SELL", "SHOES", "APPAREL"}:
                if not name and len(n.text) > 3:
                    name = n.text
        # tap point: left/center of the row, away from the SELL button on the right
        rows.append(
            {
                "sku": sku.text,
                "name": name,
                "last_sold": last_sold,
                "last_sold_size": last_size,
                "tap_x": 520,
                "tap_y": sku.cy + 40,
                "y": sku.y1,
            }
        )
    # drop duplicates
    uniq = []
    seen = set()
    for r in rows:
        key = r["sku"]
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    return uniq


def prepare_results(tmp: Path, adaptive: bool = False) -> None:
    hide_keyboard()
    pause(0.6)
    # Results can lag behind typing. Wait until at least one SKU is visible.
    for _ in range(8):
        if parse_results(dump_nodes(tmp)):
            break
        pause(1.0)
    # Scroll back to the top of the result list.
    for _ in range(4):
        swipe(540, 800, 540, 1750, 350)
        pause(0.5)
    marker = tmp.parent / ".deep_results"
    if adaptive or marker.exists():
        previous = None
        for _ in range(ALL_SCROLL_LIMIT):
            nodes = dump_nodes(tmp)
            sig = tuple((c["sku"], c["y"]) for c in parse_results(nodes))
            if previous is not None and sig == previous:
                break
            previous = sig
            swipe(540, 800, 540, 1750, 350)
            pause(0.7)
        if marker.exists():
            marker.unlink()


def collect_result_cards(tmp: Path, want) -> list[dict]:
    if is_all(want):
        return list(iter_all_result_cards(tmp))
    prepare_results(tmp)
    found: list[dict] = []
    seen = set()
    stagnant = 0
    for _ in range(12):
        nodes = dump_nodes(tmp)
        cards = parse_results(nodes)
        added = 0
        for c in cards:
            if c["sku"] in seen:
                continue
            # ignore cards mostly off-screen at the bottom edge
            if c["y"] > 2050:
                continue
            seen.add(c["sku"])
            found.append(c)
            added += 1
            if len(found) >= want:
                return found[:want]
        if added == 0:
            stagnant += 1
        else:
            stagnant = 0
        if stagnant >= 2:
            confirm_results_list(tmp, "")
            break
        swipe(540, 1750, 540, 780, 450)
        pause(1.2)
    return found[:want]


def iter_all_result_cards(tmp: Path, ctx: Optional[dict] = None):
    """Yield each new card while discovery continues, ending after 3 stale scrolls."""
    prepare_results(tmp)
    seen = set()
    stagnant = 0
    for attempt in range(ALL_SCROLL_LIMIT + 1):
        check_cancel()
        nodes = dump_nodes(tmp)
        if is_product(nodes):
            back()
            pause(1.0)
            nodes = dump_nodes(tmp)
        added = 0
        for c in parse_results(nodes):
            if c["sku"] in seen or c["y"] > 2050:
                continue
            seen.add(c["sku"])
            added += 1
            yield c
            if len(seen) >= ALL_MAX_ITEMS:
                if ctx is not None:
                    ctx["limit_reached"] = True
                return
        stagnant = stagnant + 1 if added == 0 else 0
        if stagnant >= 3:
            confirm_results_list(tmp, ctx.get("term", "") if ctx else "")
            if ctx is not None:
                ctx["reached_end"] = True
            return
        if attempt >= ALL_SCROLL_LIMIT:
            if ctx is not None:
                ctx["limit_reached"] = True
            return
        (tmp.parent / ".deep_results").touch()
        swipe(540, 1750, 540, 780, 450)
        pause(1.2 if stagnant == 0 else 2.0)


def open_all_card(tmp: Path, card: dict, order: dict) -> bool:
    target = order[card["sku"]]
    previous = None
    unchanged = 0
    for attempt in range(30):
        nodes = dump_nodes(tmp)
        if is_product(nodes):
            back()
            pause(1.0)
            continue
        visible = parse_results(nodes)
        match = next((c for c in visible if c["sku"] == card["sku"]), None)
        if match and 150 <= match["y"] < 2000:
            tap(match["tap_x"], match["tap_y"])
            pause(2.2)
            return True
        sig = tuple((c["sku"], c["y"]) for c in visible)
        unchanged = unchanged + 1 if sig == previous else 0
        previous = sig
        if unchanged >= 3:
            return False
        indices = [order[c["sku"]] for c in visible if c["sku"] in order]
        down = True
        if match:
            down = match["y"] >= 2000
        elif indices:
            if min(indices) > target:
                down = False
            elif max(indices) < target:
                down = True
            else:
                down = attempt % 2 == 0
        else:
            down = attempt % 4 >= 2
        if down:
            swipe(540, 1450, 540, 950, 400)
        else:
            swipe(540, 950, 540, 1450, 400)
        pause(0.8)
    return False


def detail_value(nodes: list[Node], label: str) -> str:
    lab = find_text(nodes, label)
    if not lab:
        return ""
    best = ""
    best_dx = 10**9
    for n in nodes:
        if n is lab or not n.text:
            continue
        if abs(n.cy - lab.cy) > 40:
            continue
        if n.x1 <= lab.x2:
            continue
        dx = n.x1 - lab.x2
        if dx < best_dx:
            best_dx = dx
            best = n.text
    return best


def read_info(tmp: Path) -> dict:
    # scroll down until DETAILS / SKU is visible
    info = {"sku": "", "release_date": "", "colorway": "", "brand": "", "retail_price": "", "nickname": ""}
    for _ in range(4):
        nodes = dump_nodes(tmp)
        if find_text(nodes, "Brand") and find_text(nodes, "Release Date"):
            info["sku"] = detail_value(nodes, "SKU")
            info["release_date"] = detail_value(nodes, "Release Date")
            info["colorway"] = detail_value(nodes, "Colorway")
            info["brand"] = detail_value(nodes, "Brand")
            info["retail_price"] = detail_value(nodes, "Retail Price")
            info["nickname"] = detail_value(nodes, "Nickname")
            return info
        swipe(540, 1750, 540, 800, 420)
        pause(0.9)
    return info


def open_sell_tab(tmp: Path) -> list[Node]:
    for _ in range(3):
        nodes = dump_nodes(tmp)
        sell = find_text(nodes, "SELL")
        if sell and find_text(nodes, "INFO"):
            tap(max(sell.cx, 810), sell.cy)
            pause(1.8)
            nodes = dump_nodes(tmp)
            if find_text(nodes, "Sell Now") or find_text(nodes, "NEW"):
                return nodes
        # scroll product back to top so tabs are visible
        swipe(540, 700, 540, 1700, 350)
        pause(0.8)
    nodes = dump_nodes(tmp)
    return nodes


def parse_size_rows(nodes: list[Node]) -> list[dict]:
    # Header "Sell Now" can scroll away; caller ensures we are on the SELL tab.
    sizes = [
        n
        for n in nodes
        if SIZE_RE.match(n.text) and n.x1 < 220 and 560 < n.y1 < 2140
    ]
    prices = [n for n in nodes if PRICE_RE.match(n.text)]
    rows = []
    for s in sizes:
        row = {"size": s.text, "sell_now": "", "sell_fast": "", "lowest": "", "max_profit": ""}
        for p in prices:
            if abs(p.cy - s.cy) > 70 or p.x1 < 160:
                continue
            if p.cx < 450:
                row["sell_now"] = p.text
            elif p.cx < 660:
                row["sell_fast"] = p.text
            elif p.cx < 870:
                row["lowest"] = p.text
            else:
                row["max_profit"] = p.text
        rows.append(row)
    return rows


def collect_sell_sizes(tmp: Path) -> list[dict]:
    seen: dict[str, dict] = {}
    stagnant = 0
    on_sell = False
    for _ in range(16):
        nodes = dump_nodes(tmp)
        if find_text(nodes, "Sell Now") or find_text(nodes, "Max Profit"):
            on_sell = True
        if not on_sell:
            return []
        rows = parse_size_rows(nodes)
        added = 0
        for r in rows:
            if r["size"] not in seen:
                seen[r["size"]] = r
                added += 1
            else:
                # fill blanks if a later dump has more columns
                for k, v in r.items():
                    if v and not seen[r["size"]].get(k):
                        seen[r["size"]][k] = v
        if added == 0:
            stagnant += 1
        else:
            stagnant = 0
        if stagnant >= 2:
            break
        swipe(540, 1850, 540, 900, 450)
        pause(1.1)
    def sk(size: str) -> float:
        try:
            return float(size)
        except ValueError:
            return 999.0
    return [seen[s] for s in sorted(seen, key=sk)]


def price_number(value: str) -> Optional[float]:
    if not value:
        return None
    s = value.strip().replace("€", "").replace("$", "").replace("£", "").replace(" ", "")
    mult = 1.0
    if s[-1:] in "Kk":
        mult = 1000.0
        s = s[:-1]
    elif s[-1:] in "Mm":
        mult = 1_000_000.0
        s = s[:-1]
    s = s.replace(",", "")
    try:
        return float(s) * mult
    except ValueError:
        return None


def crop_png(data: bytes, box: tuple, trim: bool = True) -> bytes:
    """Crop an 8-bit RGB/RGBA PNG using only the standard library."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Kein PNG-Bild")
    pos = 8
    idat = []
    width = height = bpp = 0
    color_type = 6
    while pos < len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            if depth != 8 or color_type not in (2, 6) or interlace:
                raise ValueError("PNG-Format wird nicht unterstützt")
            bpp = 4 if color_type == 6 else 3
        elif kind == b"IDAT":
            idat.append(chunk)
        elif kind == b"IEND":
            break
    x1, y1, x2, y2 = [int(v) for v in box]
    x1, x2 = max(0, x1), min(width, x2)
    y1, y2 = max(0, y1), min(height, y2)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("Ungültiger Bildausschnitt")
    raw = zlib.decompress(b"".join(idat))
    stride = width * bpp
    prev = bytearray(stride)
    offset = 0
    lines = []
    for y in range(y2):
        ft = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif ft == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                if i >= bpp:
                    a = line[i - bpp]
                    c = prev[i - bpp]
                else:
                    a = c = 0
                b = prev[i]
                q = a + b - c
                pa, pb, pc = abs(q - a), abs(q - b), abs(q - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 255
        elif ft != 0:
            raise ValueError("Unbekannter PNG-Filter")
        prev = line
        if y >= y1:
            lines.append(bytes(line[x1 * bpp:x2 * bpp]))

    cw, ch = x2 - x1, y2 - y1
    if trim and cw > 20 and ch > 20:
        # Remove uniform margins around the shoe.
        bg = lines[0][10 * bpp:10 * bpp + 3]
        minx, miny, maxx, maxy = cw, ch, -1, -1
        for yy in range(0, ch, 2):
            ln = lines[yy]
            for xx in range(2, cw - 2, 2):
                j = xx * bpp
                if (abs(ln[j] - bg[0]) + abs(ln[j + 1] - bg[1]) + abs(ln[j + 2] - bg[2])) > 60:
                    if xx < minx: minx = xx
                    if xx > maxx: maxx = xx
                    if yy < miny: miny = yy
                    if yy > maxy: maxy = yy
        if maxx > minx and maxy > miny:
            pad = 24
            tx1, ty1 = max(0, minx - pad), max(0, miny - pad)
            tx2, ty2 = min(cw, maxx + pad + 1), min(ch, maxy + pad + 1)
            lines = [ln[tx1 * bpp:tx2 * bpp] for ln in lines[ty1:ty2]]
            cw, ch = tx2 - tx1, ty2 - ty1

    def chunk_out(kind: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + kind + payload
                + struct.pack(">I", zlib.crc32(kind + payload) & 0xffffffff))

    body = b"".join(b"\x00" + ln for ln in lines)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk_out(b"IHDR", struct.pack(">IIBBBBB", cw, ch, 8, color_type, 0, 0, 0))
            + chunk_out(b"IDAT", zlib.compress(body, 6))
            + chunk_out(b"IEND", b""))


def product_image_bounds(nodes: list[Node]) -> tuple:
    """Bounds of the large product image on the product page."""
    info = find_text(nodes, "INFO")
    limit = info.y1 if info else 2400
    candidates = [
        n for n in nodes
        if (n.desc in ("Image", "ProductImage") or n.clazz.endswith("ImageView"))
        and n.desc != "Back"
        and (n.x2 - n.x1) > 400
        and (n.y2 - n.y1) > 150
        and n.y1 >= 100
        and n.y2 <= limit
    ]
    if candidates:
        n = max(candidates, key=lambda c: (c.x2 - c.x1) * (c.y2 - c.y1))
        return (n.x1, n.y1, n.x2, n.y2)
    bottom = limit - 30 if info and limit > 400 else 818
    return (0, 307, 1080, bottom)


def save_image(dest: Path, nodes: Optional[list[Node]] = None) -> str:
    data = screencap_bytes()
    if not data:
        return ""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        box = product_image_bounds(nodes or [])
        cropped = dest.with_name(dest.stem + "_shoe.png")
        cropped.write_bytes(crop_png(data, box))
        if os.environ.get("ALIAS_CI") == "1":
            import thumb
            jpg = cropped.with_suffix(".jpg")
            thumb.write_thumb(cropped, jpg)
            cropped.unlink(missing_ok=True)
            return str(jpg)
        return str(cropped)
    except Exception as exc:
        if os.environ.get("ALIAS_CI") != "1":
            print(f"Bild konnte nicht zugeschnitten werden: {exc}")
        dest.write_bytes(data)
        return str(dest)


FIELDS = [
    "timestamp",
    "search_term",
    "product_name",
    "sku",
    "size",
    "hoechstgebot",
    "sell_now",
    "sell_fast",
    "lowest",
    "max_profit",
    "last_sold",
    "last_sold_size",
    "retail_price",
    "release_date",
    "colorway",
    "brand",
    "image",
]


def scrape(
    term: str,
    max_items=5,
    out_dir: Optional[Path] = None,
    progress: Progress = None,
    image_dir: Optional[Path] = None,
    cancel=None,
    skip_skus=None,
    refresh_skus=None,
) -> dict:
    global _active_cancel
    ctx = {
        "records": [],
        "started": time.time(),
        "stamp": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "cancelled": False,
        "limit_reached": False,
        "seen": 0,
        "skipped_recent": 0,
        "reached_end": False,
        "checked_today": 0,
    }
    previous = _active_cancel
    _active_cancel = cancel
    try:
        _scrape(term, max_items, out_dir, progress, image_dir, ctx, skip_skus or set(), refresh_skus or [])
    except ScrapeCancelled:
        ctx["cancelled"] = True
    except Exception as exc:
        exc.partial_result = _result(term, max_items, ctx)
        raise
    finally:
        _active_cancel = previous
    result = _result(term, max_items, ctx)
    if progress:
        label = "Abgebrochen" if result["cancelled"] else "Fertig"
        progress({"phase": "done", "message": f"{label}: {result['products']} Schuhe"})
    return result


def _result(term, max_items, ctx) -> dict:
    records = list(ctx["records"])
    return {
        "search_term": term,
        "max_items": max_items,
        "products": len({r["sku"] for r in records}),
        "rows": records,
        "elapsed_sec": round(time.time() - ctx["started"], 1),
        "started": ctx["stamp"],
        "cancelled": ctx["cancelled"],
        "limit_reached": ctx["limit_reached"],
        "seen": ctx.get("seen", 0),
        "skipped_recent": ctx.get("skipped_recent", 0),
        "reached_end": ctx.get("reached_end", False),
        "checked_today": ctx.get("checked_today", 0),
    }


def wait_for_product(tmp: Path, timeout: float = 4.0) -> list[Node]:
    deadline = time.time() + timeout
    nodes = dump_nodes(tmp)
    while time.time() < deadline:
        if is_product(nodes):
            return nodes
        pause(0.3)
        nodes = dump_nodes(tmp)
    return nodes


def _scrape(term, max_items, out_dir, progress, image_dir, ctx, skip_skus, refresh_order) -> None:
    out_dir = Path(out_dir or (ROOT / "output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    image_dir = Path(image_dir or (out_dir / "images"))
    image_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / ".ui.xml"
    def emit(**kwargs):
        if progress:
            progress(kwargs)

    ctx["term"] = term
    all_mode = is_all(max_items)
    initial_total = None if all_mode else max_items
    initial_message = f"Suche „{term}“ wird vorbereitet"
    if all_mode:
        initial_message = "0/? Produkte · " + initial_message
    emit(phase="start", message=initial_message, current=0, total=initial_total)
    nodes = goto_search(tmp)
    clear_and_type(nodes, term)
    emit(phase="results", message="0/? Produkte" if all_mode else f"Ergebnisse für „{term}“ werden gelesen",
         current=0, total=initial_total)
    records: list[dict] = ctx["records"]
    order: dict = {}
    if all_mode:
        cards = []
        iterator = iter_all_result_cards(tmp, ctx)
    else:
        cards = collect_result_cards(tmp, max_items)
        if not cards:
            confirm_results_list(tmp, term)
            raise ScrapeError(f"Keine Treffer für „{term}“ gefunden.")
        iterator = iter(cards)

    idx = 0
    discovered = {}
    for idx, card in enumerate(iterator, 1):
        check_cancel()
        screen = dump_nodes(tmp)
        blob = labels(screen).lower()
        if ("sign in" in blob or "sign up" in blob) and not is_product(screen) and not is_search(screen):
            raise ScrapeError("Alias hat diese VM abgemeldet")
        if any(word in blob for word in ("verification", "security check", "bestätigungscode")):
            raise ScrapeError("Alias hat diese VM abgemeldet")
        ctx["seen"] = idx
        order[card["sku"]] = idx
        discovered[card["sku"]] = card
        # First pass: only shoes that are not stored yet.
        if all_mode and card["sku"] in skip_skus:
            ctx["skipped_recent"] = ctx.get("skipped_recent", 0) + 1
            continue
        total = None if all_mode else len(cards)
        emit(
            phase="product",
            message=f"{idx}/{total if total is not None else '?'} Produkte",
            current=idx,
            total=total,
            product=card.get("name") or card.get("sku"),
        )
        # Re-find the card on the current results screen; scroll if needed.
        opened = open_all_card(tmp, card, order) if all_mode else False
        for _ in range(0 if all_mode else 8):
            nodes = dump_nodes(tmp)
            if is_product(nodes):
                back()
                pause(1.0)
                continue
            visible = parse_results(nodes)
            match = next((c for c in visible if c["sku"] == card["sku"] and c["y"] < 2000), None)
            if match:
                tap(match["tap_x"], match["tap_y"])
                wait_for_product(tmp)
                opened = True
                break
            swipe(540, 900, 540, 1650, 400)
            pause(0.8)
        if not opened and not all_mode:
            # try scrolling down from top-ish
            for _ in range(6):
                nodes = dump_nodes(tmp)
                visible = parse_results(nodes)
                match = next((c for c in visible if c["sku"] == card["sku"] and c["y"] < 2000), None)
                if match:
                    tap(match["tap_x"], match["tap_y"])
                    pause(2.2)
                    opened = True
                    break
                swipe(540, 1700, 540, 800, 420)
                pause(0.8)
        if not opened:
            continue

        nodes = dump_nodes(tmp)
        if not is_product(nodes):
            pause(1.5)
            nodes = dump_nodes(tmp)
        if not is_product(nodes):
            back()
            pause(1.0)
            continue

        page_name = ""
        for n in nodes:
            if not n.text or n.y1 < 700 or n.y1 > 1000:
                continue
            if n.text in {"INFO", "SELL"} or n.text == card["sku"]:
                continue
            if n.text.startswith("$") or n.text.startswith("€") or "%" in n.text:
                continue
            if len(n.text) > 6:
                page_name = n.text
                break
        if page_name:
            card["name"] = page_name

        img_name = f"{re.sub(r'[^A-Za-z0-9]+', '_', card['sku']).strip('_')}.png"
        img_path = image_dir / img_name
        saved_image = save_image(img_path, nodes)

        # INFO is skipped. Name, SKU, sizes and bids are enough.
        info = {"sku": "", "release_date": "", "colorway": "", "brand": "", "retail_price": "", "nickname": ""}
        name = card.get("name") or ""
        if (not name) or name.startswith("$") or name.startswith("€") or "%" in name:
            name = card.get("name") or ""
        # Prefer the title shown on the product page, captured before scrolling.
        # It sits directly under the SKU, above the INFO/SELL tabs.

        open_sell_tab(tmp)
        sizes = collect_sell_sizes(tmp)
        now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        sku = info.get("sku") or card["sku"]
        if not sizes:
            sizes = [{"size": "", "sell_now": "", "sell_fast": "", "lowest": "", "max_profit": ""}]
        for s in sizes:
            records.append(
                {
                    "timestamp": now,
                    "search_term": term,
                    "product_name": name,
                    "sku": sku,
                    "size": s.get("size", ""),
                    "hoechstgebot": s.get("sell_now", ""),
                    "sell_now": s.get("sell_now", ""),
                    "sell_fast": s.get("sell_fast", ""),
                    "lowest": s.get("lowest", ""),
                    "max_profit": s.get("max_profit", ""),
                    "last_sold": card.get("last_sold", ""),
                    "last_sold_size": card.get("last_sold_size", ""),
                    "retail_price": info.get("retail_price", ""),
                    "release_date": info.get("release_date", ""),
                    "colorway": info.get("colorway", ""),
                    "brand": info.get("brand", ""),
                    "image": saved_image,
                }
            )
        emit(rows=aggregate_shoes(records))
        ctx["checked_today"] = ctx.get("checked_today", 0) + 1
        back()
        pause(1.3)

    # Second pass, only if the list was finished and time remains:
    # recheck stored shoes older than 7 days, oldest first.
    if all_mode and not ctx.get("limit_reached"):
        ctx["reached_end"] = True
    if all_mode and refresh_order and ctx.get("reached_end"):
        for sku in refresh_order:
            check_cancel()
            card = discovered.get(sku)
            if card is None:
                continue
            if not open_all_card(tmp, card, order):
                continue
            nodes = wait_for_product(tmp)
            if not is_product(nodes):
                back()
                pause(1.0)
                continue
            page_name = card.get("name") or ""
            for n in nodes:
                if not n.text or n.y1 < 700 or n.y1 > 1000:
                    continue
                if n.text in {"INFO", "SELL"} or n.text == card["sku"]:
                    continue
                if n.text.startswith("$") or n.text.startswith("€") or "%" in n.text:
                    continue
                if len(n.text) > 6:
                    page_name = n.text
                    break
            img_name = f"{re.sub(r'[^A-Za-z0-9]+', '_', card['sku']).strip('_')}.png"
            saved_image = save_image(image_dir / img_name, nodes)
            open_sell_tab(tmp)
            sizes = collect_sell_sizes(tmp)
            now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            if not sizes:
                sizes = [{"size": "", "sell_now": "", "sell_fast": "", "lowest": "", "max_profit": ""}]
            for s in sizes:
                records.append(
                    {
                        "timestamp": now,
                        "search_term": term,
                        "product_name": page_name,
                        "sku": card["sku"],
                        "size": s.get("size", ""),
                        "hoechstgebot": s.get("sell_now", ""),
                        "sell_now": s.get("sell_now", ""),
                        "sell_fast": s.get("sell_fast", ""),
                        "lowest": s.get("lowest", ""),
                        "max_profit": s.get("max_profit", ""),
                        "last_sold": card.get("last_sold", ""),
                        "last_sold_size": card.get("last_sold_size", ""),
                        "retail_price": "",
                        "release_date": "",
                        "colorway": "",
                        "brand": "",
                        "image": saved_image,
                    }
                )
            ctx["checked_today"] = ctx.get("checked_today", 0) + 1
            back()
            pause(1.3)

    if all_mode:
        if idx == 0:
            confirm_results_list(tmp, term)
            raise ScrapeError(f"Keine Treffer für „{term}“ gefunden.")
        if not ctx.get("reached_end") and not ctx.get("limit_reached"):
            confirm_results_list(tmp, term)
            ctx["reached_end"] = True
        emit(phase="end", message=f"{idx}/{idx} Produkte", current=idx, total=idx)


SUMMARY_FIELDS = [
    "image",
    "product_name",
    "sku",
    "brand",
    "hoechstgebot",
    "size",
    "last_sold",
    "last_sold_size",
    "timestamp",
    "search_term",
]


def aggregate_shoes(rows: list[dict]) -> list[dict]:
    """One row per shoe: the highest Sell Now bid across all sizes."""
    groups: dict[str, dict] = {}
    best: dict[str, Optional[float]] = {}
    for r in rows:
        sku = (r.get("sku") or "").strip() or (r.get("product_name") or "").strip()
        key = ((r.get("search_term") or "").strip().casefold(), sku)
        bid = r.get("hoechstgebot") or r.get("sell_now") or ""
        value = price_number(bid)
        if key not in groups:
            groups[key] = {k: r.get(k, "") for k in SUMMARY_FIELDS}
            groups[key]["hoechstgebot"] = ""
            groups[key]["size"] = ""
            best[key] = None
        g = groups[key]
        for k in SUMMARY_FIELDS:
            if k not in ("hoechstgebot", "size") and not g.get(k) and r.get(k):
                g[k] = r.get(k)
        if value is not None and (best[key] is None or value > best[key]):
            best[key] = value
            g["hoechstgebot"] = bid
            g["size"] = r.get("size", "")
    return sorted(
        groups.values(),
        key=lambda g: (
            price_number(g.get("hoechstgebot", "")) is not None,
            price_number(g.get("hoechstgebot", "")) or 0,
        ),
        reverse=True,
    )


def write_outputs(rows: list[dict], out_dir: Path, stem: str = "latest") -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"{stem}.csv"
    json_path = out_dir / f"{stem}.json"
    summary = aggregate_shoes(rows)
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SUMMARY_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in summary:
            w.writerow({k: r.get(k, "") for k in SUMMARY_FIELDS})
    json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    with (out_dir / f"{stem}_sizes.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in FIELDS})
    return csv_path, json_path


def main() -> int:
    p = argparse.ArgumentParser(description="Alias-Preise aus dem Emulator lesen (nur lesen).")
    p.add_argument("--terms", nargs="+", default=["Jordan 1", "Nike Dunk"])
    def count_arg(value):
        return "all" if is_all(value) else int(value)
    p.add_argument("--max-items", type=count_arg, default=5, help="Anzahl oder all/alle")
    p.add_argument("--out-dir", default=str(ROOT / "output"))
    args = p.parse_args()
    out_dir = Path(args.out_dir).expanduser()
    all_rows: list[dict] = []
    summary = []
    for term in args.terms:
        result = scrape(term, args.max_items, out_dir=out_dir, progress=lambda e: print(e.get("message", "")))
        all_rows.extend(result["rows"])
        summary.append(
            {
                "term": term,
                "products": result["products"],
                "rows": len(result["rows"]),
                "elapsed_sec": result["elapsed_sec"],
            }
        )
        print(json.dumps(summary[-1], ensure_ascii=False))
    csv_path, json_path = write_outputs(all_rows, out_dir, "latest")
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    write_outputs(all_rows, out_dir, f"alias_prices_{stamp}")
    print(f"CSV: {csv_path}")
    print(f"JSON: {json_path}")
    print(f"rows: {len(aggregate_shoes(all_rows))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
