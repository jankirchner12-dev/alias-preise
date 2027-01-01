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

SIGN_IN_LINE = "sign in if you already have an alias account"


class LoginError(RuntimeError):
    def __init__(self, message: str, public_message: str | None = None):
        super().__init__(message)
        self.public_message = public_message or message


# Shared across login() and goto_search() for one process/run.
_maybesource_ok_taps = 0
MAYBESOURCE_OK_LIMIT = 3


class Node:
    def __init__(self, text, desc, clazz, clickable, password, bounds, resource_id=""):
        self.text = (text or "").replace("\n", " ").strip()
        self.desc = (desc or "").strip()
        self.clazz = clazz or ""
        self.clickable = clickable
        self.password = password
        self.resource_id = resource_id or ""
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


def nodes_from_xml(xml_text: str) -> list[Node]:
    root = ET.fromstring(xml_text)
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
                el.attrib.get("resource-id", ""),
            )
        )
    return nodes


def dump_nodes(tmp: Path) -> list[Node]:
    tmp.parent.mkdir(parents=True, exist_ok=True)
    shell("uiautomator dump /data/local/tmp/alias_ui.xml")
    adb("pull", "/data/local/tmp/alias_ui.xml", str(tmp))
    if not tmp.exists():
        return []
    return nodes_from_xml(tmp.read_text(encoding="utf-8", errors="replace"))


def labels(nodes: list[Node]) -> str:
    return " | ".join(n.label for n in nodes if n.label)


def screenshot(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = adb("exec-out", "screencap", "-p", binary=True)
    if data:
        path.write_bytes(data)


def tap_xy(x: int, y: int) -> None:
    shell(f"input tap {int(x)} {int(y)}")


def tap(node: Node) -> None:
    lab = node.label.lower()
    if any(word in lab for word in FORBIDDEN):
        raise LoginError("Abbruch: eine Schaltfläche zum Einstellen oder für die Registrierung wurde erkannt.")
    tap_xy(node.cx, node.cy)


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


def edit_fields(nodes: list[Node]) -> list[Node]:
    fields = [n for n in nodes if "EditText" in n.clazz]
    fields.sort(key=lambda n: (n.y1, n.x1))
    return fields


def is_onboarding(nodes: list[Node]) -> bool:
    if edit_fields(nodes):
        return False
    blob = labels(nodes).lower()
    return "sign up" in blob and "sign in" in blob


def is_search(nodes: list[Node]) -> bool:
    blob = labels(nodes).lower()
    if "what do you want to sell?" in blob:
        return True
    return any("EditText" in n.clazz for n in nodes) and "search" in blob and not is_onboarding(nodes)


def is_login_form(nodes: list[Node]) -> bool:
    if is_onboarding(nodes) or is_search(nodes):
        return False
    return bool(edit_fields(nodes))


def is_currency_dialog(nodes: list[Node]) -> bool:
    return "view local currency" in labels(nodes).lower()


def update_later_node(nodes: list[Node]) -> Node | None:
    """The only currency action this run may tap. Never 'Update to EUR'."""
    for node in nodes:
        if node.label.lower() == "update later":
            return node
    return None


def has_alias_header(nodes: list[Node]) -> bool:
    for node in nodes:
        if node.label.lower() == "alias" and node.y1 < 500:
            return True
    return False


def is_home(nodes: list[Node]) -> bool:
    """Logged-in start page. The currency dialog may still cover it."""
    if edit_fields(nodes):
        return False
    blob = labels(nodes).lower()
    if "sign in" in blob:
        return False
    return (
        has_alias_header(nodes)
        or "finish account setup" in blob
        or "start listing" in blob
    )


def is_known_screen(nodes: list[Node]) -> bool:
    if is_currency_dialog(nodes) or is_home(nodes) or is_search(nodes) or is_loading(nodes):
        return True
    if is_maybesource_dialog(nodes) or other_error_text(nodes):
        return True
    if is_login_form(nodes) or is_onboarding(nodes) or needs_verification(nodes):
        return True
    texts = {node.text for node in nodes}
    if "INFO" in texts and "SELL" in texts:
        return True
    blob = labels(nodes).lower()
    if "permission" in blob or blob.strip() in {"allow", "while using the app"}:
        return True
    return False


def is_loading(nodes: list[Node]) -> bool:
    """Home page still loading: only the alias header and/or a progress indicator."""
    if any("ProgressBar" in node.clazz for node in nodes):
        labels_seen = [node.label for node in nodes if node.label]
        if not labels_seen or all(label.lower() == "alias" for label in labels_seen):
            return True
        # A progress bar while the rest of home is not ready yet.
        if has_alias_header(nodes) and not is_home_ready(nodes):
            return True
    labels_seen = [node.label for node in nodes if node.label]
    return bool(labels_seen) and all(label.lower() == "alias" for label in labels_seen)


def is_home_ready(nodes: list[Node]) -> bool:
    if edit_fields(nodes) or "sign in" in labels(nodes).lower():
        return False
    blob = labels(nodes).lower()
    return "finish account setup" in blob or "start listing" in blob or (
        has_alias_header(nodes) and "search" in blob
    )


def visible_labels(nodes: list[Node]) -> list[str]:
    return [node.label for node in nodes if node.label]


def is_maybesource_dialog(nodes: list[Node]) -> bool:
    seen = {label.lower() for label in visible_labels(nodes)}
    return "error" in seen and "the maybesource is empty" in seen and "ok" in seen


def maybesource_ok_node(nodes: list[Node]) -> Node | None:
    for node in nodes:
        if node.label.lower() == "ok":
            return node
    return None


def other_error_text(nodes: list[Node]) -> str | None:
    """An Error dialog that is not the known MaybeSource message."""
    if is_maybesource_dialog(nodes):
        return None
    seen = visible_labels(nodes)
    lowered = {label.lower() for label in seen}
    if "error" not in lowered or "ok" not in lowered:
        return None
    parts = [label for label in seen if label.lower() not in {"error", "ok"}]
    return " | ".join(parts) if parts else "Error"


def dismiss_maybesource(nodes: list[Node]) -> bool:
    global _maybesource_ok_taps
    if not is_maybesource_dialog(nodes):
        return False
    if _maybesource_ok_taps >= MAYBESOURCE_OK_LIMIT:
        raise LoginError(
            "Das Fenster „The MaybeSource is empty“ kam öfter als dreimal.",
            public_message="Anmeldung fehlgeschlagen. Ein bekanntes Fehlerfenster blieb bestehen.",
        )
    button = maybesource_ok_node(nodes)
    if button is None:
        return False
    tap(button)
    _maybesource_ok_taps += 1
    return True


def is_unknown_dialog(nodes: list[Node]) -> bool:
    if not nodes or is_known_screen(nodes) or is_loading(nodes) or is_maybesource_dialog(nodes):
        return False
    if other_error_text(nodes):
        return False
    return True


def login_succeeded(nodes: list[Node]) -> bool:
    if is_currency_dialog(nodes) or is_unknown_dialog(nodes):
        return False
    if edit_fields(nodes) and not is_search(nodes):
        return False
    if "sign in" in labels(nodes).lower():
        return False
    return is_home_ready(nodes) or is_search(nodes)


def dismiss_currency(nodes: list[Node]) -> bool:
    if not is_currency_dialog(nodes):
        return False
    later = update_later_node(nodes)
    if later is None:
        raise LoginError(
            "Währungsfenster ohne „Update Later“. Abbruch, es wird nichts an der Währung geändert."
        )
    if later.label.lower() != "update later":
        raise LoginError("Abbruch: unerwartete Währungsschaltfläche.")
    tap(later)
    return True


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
            shell(f"input tap {node.cx} {node.cy}")
            time.sleep(1.0)
            return True
    return False


def sign_in_points(nodes: list[Node]) -> list[tuple[int, int]]:
    """Tap points for the onboarding Sign In control.

    Only the left "Sign In" part of the line is clickable. The center of the
    full sentence misses that control and leaves the onboarding screen open.
    """
    points: list[tuple[int, int]] = []

    def add(x: int, y: int) -> None:
        point = (int(x), int(y))
        if point not in points:
            points.append(point)

    for node in nodes:
        if node.label.lower() == "sign in":
            add(node.cx, node.cy)
            add(node.x1 + 12, node.cy)

    line = None
    for node in nodes:
        if SIGN_IN_LINE in node.label.lower() or node.label.lower().startswith("sign in if you already"):
            line = node
            break
    if line is not None:
        # "Sign In" sits at the left edge of the sentence.
        add(line.x1 + 16, line.cy)
        add(line.x1 + 36, line.cy)
        add(line.x1 + 64, line.cy)
        add(line.x1 + 8, line.cy)
    return points


def type_text(value: str) -> None:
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
    tap_xy(node.cx, node.cy)
    time.sleep(0.3)
    shell("input keyevent 123")
    for _ in range(48):
        shell("input keyevent 67")


def field_hint(node: Node) -> str:
    return " ".join(part for part in (node.text, node.desc, node.resource_id) if part).lower()


def is_password_field(node: Node) -> bool:
    if node.password:
        return True
    hint = field_hint(node)
    return "password" in hint or "passwort" in hint


def email_field(nodes: list[Node]) -> Node | None:
    fields = [n for n in edit_fields(nodes) if not is_password_field(n)]
    for node in fields:
        hint = field_hint(node)
        if "mail" in hint or "email" in hint:
            return node
    return fields[0] if fields else None


def password_field(nodes: list[Node]) -> Node | None:
    fields = [n for n in edit_fields(nodes) if is_password_field(n)]
    if fields:
        return fields[0]
    plain = edit_fields(nodes)
    # Two-step form: after the email step only the password field remains.
    if len(plain) == 1 and email_field(nodes) is None:
        return plain[0]
    return None


def sign_in_matches(nodes: list[Node]) -> list[Node]:
    return [node for node in nodes if node.label.lower() == "sign in"]


def choose_sign_in_button(nodes: list[Node]) -> Node | None:
    """Pick the Sign In button, not the heading with the same text.

    The heading sits at the top. The button is the lowest match below the
    password field. If no password field is visible, use the lowest match.
    """
    matches = sign_in_matches(nodes)
    if not matches:
        return None
    secret = password_field(nodes)
    if secret is not None:
        below = [node for node in matches if node.cy > secret.y2]
        if not below:
            return None
        return max(below, key=lambda node: (node.cy, node.y1))
    return max(matches, key=lambda node: (node.cy, node.y1))


def submit(nodes: list[Node]) -> bool:
    button = choose_sign_in_button(nodes)
    if button is not None:
        tap(button)
        return True
    # Email-only step: Continue/Next, never the Sign In heading.
    for label in ("log in", "login", "continue", "next", "anmelden", "weiter"):
        found = [node for node in nodes if node.label.lower() == label]
        if found:
            tap(max(found, key=lambda node: (node.cy, node.y1)))
            return True
    return False


def launch_app() -> None:
    shell(f"am start -n {ACTIVITY}")
    time.sleep(3)


def wait_for_login_screen(tmp: Path, shot: Path, timeout: float = 120) -> list[Node]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        launch_app()
        nodes = dump_nodes(tmp)
        if dismiss_permissions(nodes):
            continue
        if (
            is_onboarding(nodes)
            or is_search(nodes)
            or edit_fields(nodes)
            or is_home(nodes)
            or is_currency_dialog(nodes)
        ):
            screenshot(shot)
            return nodes
        time.sleep(2)
    screenshot(shot)
    raise LoginError("Login-Bildschirm der Alias-App wurde nicht erreicht.")


def open_sign_in(tmp: Path, shot: Path) -> list[Node]:
    nodes = dump_nodes(tmp)
    if is_login_form(nodes) or (is_search(nodes) and not is_onboarding(nodes)):
        return nodes
    points = sign_in_points(nodes)
    if not points:
        screenshot(shot)
        raise LoginError("Schaltfläche zum Anmelden wurde auf dem Startbildschirm nicht gefunden.")
    for x, y in points:
        # Stay on the left "Sign In" target. Never tap the Sign Up button above it.
        tap_xy(x, y)
        time.sleep(1.8)
        nodes = dump_nodes(tmp)
        if dismiss_permissions(nodes):
            nodes = dump_nodes(tmp)
        if is_login_form(nodes):
            print("Anmeldeseite geöffnet.")
            return nodes
        if is_search(nodes) and not is_onboarding(nodes):
            return nodes
    screenshot(shot)
    raise LoginError("Die Anmeldeseite hat sich nach dem Tippen auf Sign In nicht geöffnet.")


def require_login_form(tmp: Path, shot: Path) -> list[Node]:
    nodes = dump_nodes(tmp)
    if is_login_form(nodes):
        return nodes
    screenshot(shot)
    if is_onboarding(nodes):
        raise LoginError("Die Anmeldeseite wurde verlassen. Der Startbildschirm ist wieder sichtbar.")
    raise LoginError("Nach der Eingabe ist die Anmeldeseite nicht mehr sichtbar.")


def fill_field(node: Node, value: str) -> None:
    clear_field(node)
    type_text(value)
    time.sleep(0.4)


def raise_other_error(nodes: list[Node], shot: Path) -> None:
    text = other_error_text(nodes)
    if not text:
        return
    screenshot(shot)
    raise LoginError(
        f"Fehlerfenster der Alias-App: {text}",
        public_message="Anmeldung fehlgeschlagen. Die Alias-App hat ein Fehlerfenster gezeigt.",
    )


def finish_submit(tmp: Path, shot: Path, timeout: float = 60) -> None:
    """After Sign In, wait until the home page is ready. Do not submit again."""
    deadline = time.time() + timeout
    unknown_since = None
    while time.time() < deadline:
        nodes = dump_nodes(tmp)
        if dismiss_permissions(nodes):
            unknown_since = None
            continue
        if needs_verification(nodes):
            screenshot(shot)
            raise LoginError(
                "Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung. "
                "Der Lauf wurde abgebrochen."
            )
        if dismiss_maybesource(nodes):
            unknown_since = None
            time.sleep(1.0)
            continue
        raise_other_error(nodes, shot)
        if is_currency_dialog(nodes):
            dismiss_currency(nodes)
            unknown_since = None
            time.sleep(1.2)
            continue
        if login_succeeded(nodes):
            print("Anmeldung erfolgreich.")
            return
        if is_loading(nodes) or is_login_form(nodes) or is_onboarding(nodes):
            unknown_since = None
            time.sleep(1.0)
            continue
        if is_unknown_dialog(nodes):
            now = time.time()
            if unknown_since is None:
                unknown_since = now
            elif now - unknown_since >= 15:
                screenshot(shot)
                raise LoginError(
                    "Unbekanntes Fenster nach der Anmeldung. "
                    "Es wurde nichts angetippt."
                )
            time.sleep(1.0)
            continue
        unknown_since = None
        time.sleep(1.0)
    screenshot(shot)
    nodes = dump_nodes(tmp)
    if needs_verification(nodes):
        raise LoginError(
            "Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung. "
            "Der Lauf wurde abgebrochen."
        )
    if is_login_form(nodes) or sign_in_matches(nodes):
        raise LoginError(
            "Sign-In-Button gedrückt, aber Anmeldeseite noch sichtbar – "
            "Login fehlgeschlagen oder falsche Zugangsdaten"
        )
    if is_unknown_dialog(nodes):
        raise LoginError(
            "Unbekanntes Fenster nach der Anmeldung. Es wurde nichts angetippt."
        )
    raise LoginError("Anmeldung hat die Startseite nicht erreicht. Unerwarteter App-Zustand.")


def email_was_entered(nodes: list[Node], email: str) -> bool | None:
    """True/False when the field text is visible. None when the dump hides it."""
    field = email_field(nodes)
    if field is None:
        return False
    visible = field.text.strip()
    if not visible or visible.lower() in {"email", "e-mail", "mail"}:
        return None
    return visible == email or email in visible


def login(email: str, password: str, work: Path) -> None:
    tmp = work / "ui.xml"
    shot = work / "login_state.png"
    nodes = wait_for_login_screen(tmp, shot)
    if is_currency_dialog(nodes):
        dismiss_currency(nodes)
        time.sleep(1.2)
        nodes = dump_nodes(tmp)
    if login_succeeded(nodes):
        print("Alias ist bereits angemeldet.")
        return

    if is_onboarding(nodes):
        nodes = open_sign_in(tmp, shot)
        if is_currency_dialog(nodes):
            dismiss_currency(nodes)
            time.sleep(1.2)
            nodes = dump_nodes(tmp)
        if login_succeeded(nodes):
            print("Alias ist bereits angemeldet.")
            return

    deadline = time.time() + 90
    typed_email = False
    typed_password = False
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
        if is_currency_dialog(nodes):
            dismiss_currency(nodes)
            time.sleep(1.2)
            continue
        if login_succeeded(nodes):
            print("Anmeldung erfolgreich.")
            return
        if is_onboarding(nodes):
            nodes = open_sign_in(tmp, shot)
            continue
        if dismiss_maybesource(nodes):
            time.sleep(1.0)
            continue
        raise_other_error(nodes, shot)
        if is_loading(nodes):
            time.sleep(1.0)
            continue

        fields = edit_fields(nodes)
        mail = email_field(nodes)
        secret = password_field(nodes)
        # Second step of a two-page form: one remaining field, email already entered.
        if typed_email and not typed_password and secret is None and len(fields) == 1:
            secret = fields[0]
            mail = None
        same_page = mail is not None and secret is not None and mail is not secret

        if same_page and not typed_email:
            print("E-Mail- und Passwortfeld stehen auf derselben Seite.")
            fill_field(mail, email)
            nodes = require_login_form(tmp, shot)
            entered = email_was_entered(nodes, email)
            if entered is False:
                screenshot(shot)
                raise LoginError("Die E-Mail wurde nicht in das Anmeldefeld übernommen.")
            typed_email = True
            secret = password_field(nodes)
            if secret is None:
                screenshot(shot)
                raise LoginError("Passwortfeld wurde nach der E-Mail-Eingabe nicht gefunden.")
            fill_field(secret, password)
            nodes = require_login_form(tmp, shot)
            typed_password = True
            if not submit(nodes):
                # ENTER only submits the still-visible login form. ESCAPE is not used:
                # it can close the page, and that could not be ruled out here.
                shell("input keyevent 66")
            finish_submit(tmp, shot)
            return

        if mail is not None and secret is None and not typed_email:
            print("Zuerst nur das E-Mail-Feld sichtbar.")
            fill_field(mail, email)
            nodes = require_login_form(tmp, shot)
            entered = email_was_entered(nodes, email)
            if entered is False:
                screenshot(shot)
                raise LoginError("Die E-Mail wurde nicht in das Anmeldefeld übernommen.")
            typed_email = True
            if not submit(nodes):
                shell("input keyevent 66")
            time.sleep(1.8)
            continue

        if secret is not None and not typed_password and (typed_email or mail is None):
            print("Passwortfeld sichtbar.")
            fill_field(secret, password)
            nodes = require_login_form(tmp, shot)
            typed_password = True
            if not submit(nodes):
                shell("input keyevent 66")
            finish_submit(tmp, shot)
            return

        if typed_email and typed_password:
            blob = labels(nodes).lower()
            if any(word in blob for word in ("incorrect", "invalid", "wrong password", "try again", "couldn't", "unable")):
                screenshot(shot)
                raise LoginError("Anmeldung fehlgeschlagen. Bitte ALIAS_EMAIL und ALIAS_PASSWORD prüfen.")
            time.sleep(1.5)
            continue
        time.sleep(1.2)

    screenshot(shot)
    nodes = dump_nodes(tmp)
    if needs_verification(nodes):
        raise LoginError(
            "Alias verlangt einen Bestätigungscode oder eine zusätzliche Prüfung. "
            "Der Lauf wurde abgebrochen."
        )
    if is_onboarding(nodes):
        raise LoginError("Anmeldung hat den Suchbildschirm nicht erreicht. Der Startbildschirm ist noch sichtbar.")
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
