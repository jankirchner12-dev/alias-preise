#!/usr/bin/env python3
"""Read-only Alias login. Never creates a listing or changes account settings."""
from __future__ import annotations

import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path

PACKAGE = "org.alias"
ACTIVITY = "org.alias/com.onesell.android.main.MainActivity"
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")

# Buttons that would list, sell, or change the account. Never tapped.
FORBIDDEN = (
    "start listing",
    "list now",
    "confirm listing",
    "place ask",
    "sell now",
    "sign up",
    "create account",
    "delete account",
    "log out",
    "logout",
    "sign out",
)

VERIFY_MARKERS = (
    "verification",
    "verify",
    "one-time",
    "one time",
    "passcode",
    "security code",
    "enter the code",
    "6-digit",
    "two-factor",
    "2fa",
    "authenticator",
    "bestätigungscode",
    "bestatigungscode",
    "sms code",
)

PERMISSION_LABELS = (
    "allow",
    "while using the app",
    "only this time",
    "don't allow",
    "dont allow",
)


class LoginError(RuntimeError):
    pass


class Node:
    def __init__(self, text, desc, clazz, clickable, password, bounds):
        self.text = (text or "").replace("\n", " ").strip()
        self.desc = (desc or "").strip()
        self.clazz = clazz or ""
        self.clickable = clickable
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


def adb(*args: str, timeout: int = 40, binary: bool = False):
    proc = subprocess.run(["adb", *args], capture_output=True, timeout=timeout)
    if binary:
        return proc.stdout
    return proc.stdout.decode("utf-8", "replace").strip()


def shell(cmd: str, timeout: int = 40) -> str:
    return adb("shell", cmd, timeout=timeout)


def dump_nodes(tmp: Path) -> list[Node]:
    tmp.parent.mkdir(parents=True, exist_ok=True)
    shell("uiautomator dump /data/local/tmp/alias_ui.xml")
    adb("pull", "/data/local/tmp/alias_ui.xml", str(tmp))
    if not tmp.exists():
        return []
    root = ET.parse(tmp).getroot()
    nodes = []
    for el in root.iter("node"):
        match = BOUNDS_RE.match(el.attrib.get("bounds", ""))
        if not match:
            continue
        bounds = tuple(int(g) for g in match.groups())
        nodes.append(
            Node(
                el.attrib.get("text", ""),
                el.attrib.get("content-desc", ""),
                el.attrib.get("class", ""),
                el.attrib.get("clickable", "false") == "true",
                el.attrib.get("password", "false") == "true",
                bounds,
            )
        )
    return nodes


def labels(nodes: list[Node]) -> str:
    return " | ".join(n.label for n in nodes if n.label)


def screenshot(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = adb("exec-out", "screencap", "-p", binary=True)
    if data:
        path.write_bytes(data)


def tap(node: Node) -> None:
    lab = node.label.lower()
    if any(word in lab for word in FORBIDDEN):
        raise LoginError("Abbruch: eine Schaltfläche zum Einstellen oder für die Registrierung wurde erkannt.")
    shell(f"input tap {node.cx} {node.cy}")


def find_label(nodes: list[Node], *needles: str, exact: bool = False) -> Node | None:
    wants = [n.lower() for n in needles]
    for node in nodes:
        lab = node.label.lower()
        if not lab:
            continue
        for want in wants:
            if exact and lab == want:
                return node
            if not exact and want in lab:
                return node
    return None


def is_onboarding(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    return "sign up" in blob and "sign in" in blob


def is_search(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    if "what do you want to sell?" in blob:
        return True
    return any("EditText" in n.clazz for n in nodes) and "search" in blob and not is_onboarding(nodes)


def needs_verification(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    return any(marker in blob for marker in VERIFY_MARKERS)


def dismiss_permissions(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    if "permission" not in blob and "allow" not in blob:
        return False
    for label in ("while using the app", "allow", "only this time"):
        node = find_label(nodes, label, exact=True)
        if node:
            # Permission labels are exact system buttons, not listing actions.
            shell(f"input tap {node.cx} {node.cy}")
            time.sleep(1.0)
            return True
    return False


def type_text(value: str) -> None:
    # Pass the value as one argv element to the device shell via adb, quoted.
    escaped = (
        value.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace(" ", "%s")
        .replace("'", "'\\''")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("&", "\\&")
        .replace("<", "\\<")
        .replace(">", "\\>")
        .replace("|", "\\|")
        .replace(";", "\\;")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("*", "\\*")
    )
    subprocess.run(
        ["adb", "shell", f"input text '{escaped}'"],
        capture_output=True,
        timeout=40,
        check=False,
    )


def clear_field(node: Node) -> None:
    shell(f"input tap {node.cx} {node.cy}")
    time.sleep(0.3)
    shell("input keyevent 123")
    for _ in range(48):
        shell("input keyevent 67")


def edit_fields(nodes: list[Node]) -> list[Node]:
    fields = [n for n in nodes if "EditText" in n.clazz]
    fields.sort(key=lambda n: n.y1)
    return fields


def submit(nodes: list[Node]) -> bool:
    for label in ("sign in", "log in", "login", "continue", "next", "anmelden", "weiter"):
        node = find_label(nodes, label, exact=True)
        if node and "sign up" not in node.label.lower():
            tap(node)
            return True
    # Some screens use a button whose text is a child; fall back to a contains match
    # that still excludes Sign Up.
    node = find_label(nodes, "sign in", "log in", "continue", "next")
    if node and "sign up" not in node.label.lower() and "already have" not in node.label.lower():
        tap(node)
        return True
    return False


def launch_app() -> None:
    shell(f"am start -n {ACTIVITY}")
    time.sleep(3)


def wait_for_login_screen(tmp: Path, shot: Path, timeout: float = 120) -> list[Node]:
    deadline = time.time() + timeout
    last = []
    while time.time() < deadline:
        launch_app()
        nodes = dump_nodes(tmp)
        last = nodes
        if dismiss_permissions(nodes):
            continue
        if is_onboarding(nodes) or is_search(nodes) or edit_fields(nodes):
            screenshot(shot)
            return nodes
        time.sleep(2)
    screenshot(shot)
    raise LoginError("Login-Bildschirm der Alias-App wurde nicht erreicht.")


def login(email: str, password: str, work: Path) -> None:
    tmp = work / "ui.xml"
    shot = work / "login_state.png"
    nodes = wait_for_login_screen(tmp, shot)
    if is_search(nodes) and not is_onboarding(nodes):
        print("Alias ist bereits angemeldet.")
        return

    if is_onboarding(nodes):
        sign_in = find_label(nodes, "sign in if you already have an alias account")
        if sign_in is None:
            sign_in = find_label(nodes, "sign in")
        if sign_in is None or "sign up" == sign_in.label.lower():
            screenshot(shot)
            raise LoginError("Schaltfläche zum Anmelden wurde auf dem Startbildschirm nicht gefunden.")
        # The visible label is not itself marked clickable; tapping its center opens Sign In.
        shell(f"input tap {sign_in.cx} {sign_in.cy}")
        time.sleep(2.0)

    typed_email = False
    typed_password = False
    deadline = time.time() + 90
    while time.time() < deadline:
        nodes = dump_nodes(tmp)
        if dismiss_permissions(nodes):
            continue
        if needs_verification(nodes):
            screenshot(shot)
            raise LoginError(
                "Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung. "
                "Der Lauf wurde abgebrochen."
            )
        if is_search(nodes) and not edit_fields(nodes):
            print("Anmeldung erfolgreich.")
            return
        if is_search(nodes) and "what do you want to sell?" in labels(nodes).lower():
            print("Anmeldung erfolgreich.")
            return

        fields = edit_fields(nodes)
        password_fields = [n for n in fields if n.password]
        if fields and not typed_email and not password_fields:
            clear_field(fields[0])
            type_text(email)
            typed_email = True
            time.sleep(0.4)
            shell("input keyevent 111")
            time.sleep(0.4)
            nodes = dump_nodes(tmp)
            if not submit(nodes):
                shell("input keyevent 66")
            time.sleep(1.6)
            continue
        if password_fields and not typed_password:
            clear_field(password_fields[0])
            type_text(password)
            typed_password = True
            time.sleep(0.4)
            shell("input keyevent 111")
            time.sleep(0.4)
            nodes = dump_nodes(tmp)
            if not submit(nodes):
                shell("input keyevent 66")
            time.sleep(2.5)
            continue
        if fields and typed_email and not typed_password and len(fields) >= 2:
            # Email and password on the same screen.
            clear_field(fields[0])
            type_text(email)
            clear_field(fields[1])
            type_text(password)
            typed_password = True
            shell("input keyevent 111")
            time.sleep(0.4)
            nodes = dump_nodes(tmp)
            submit(nodes)
            time.sleep(2.5)
            continue
        if typed_email and typed_password:
            blob = labels(nodes).lower()
            if any(word in blob for word in ("incorrect", "invalid", "wrong password", "try again", "couldn't", "unable")):
                screenshot(shot)
                raise LoginError("Anmeldung fehlgeschlagen. Bitte ALIAS_EMAIL und ALIAS_PASSWORD prüfen.")
            time.sleep(1.5)
            continue
        time.sleep(1.2)

    screenshot(shot)
    if needs_verification(dump_nodes(tmp)):
        raise LoginError(
            "Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung. "
            "Der Lauf wurde abgebrochen."
        )
    raise LoginError("Anmeldung hat den Suchbildschirm nicht erreicht. Unerwarteter App-Zustand.")


def require_secrets() -> tuple[str, str, str]:
    missing = [name for name in ("ALIAS_EMAIL", "ALIAS_PASSWORD", "RESULTS_KEY") if not os.environ.get(name)]
    if missing:
        raise LoginError(
            "Fehlende Repository-Secrets: "
            + ", ".join(missing)
            + ". Unter GitHub: Settings → Secrets and variables → Actions diese Secrets anlegen. "
            "Der Emulator, die Installation und der Login-Bildschirm wurden geprüft."
        )
    return os.environ["ALIAS_EMAIL"], os.environ["ALIAS_PASSWORD"], os.environ["RESULTS_KEY"]
