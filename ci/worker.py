#!/usr/bin/env python3
"""One VM: scrape only the assigned searches and write encrypted artifacts. Does not publish."""
from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alias_scraper as scraper  # noqa: E402
import crypto_box  # noqa: E402
import login as alias_login  # noqa: E402
import resume  # noqa: E402
import run_daily  # noqa: E402

WORK = run_daily.WORK
SHOT = run_daily.SHOT
OUT = WORK / "artifact"
DEADLINE_SEC = 270 * 60
LOGOUT_REASON = "Alias hat diese VM abgemeldet"


def assigned_searches() -> list[tuple[str, int | str]]:
    raw = os.environ.get("ALIAS_SEARCHES", "[]")
    items = json.loads(raw)
    searches = []
    for item in items:
        count = item["count"]
        if isinstance(count, str) and count.strip().lower() in {"alle", "all"}:
            count = "alle"
        searches.append((item["term"], count))
    return searches


def logout_reason(exc: BaseException) -> str | None:
    text = str(exc).lower()
    markers = ("ausgeloggt", "sign in", "anmeldebildschirm", "bestätigungscode", "verification", "sicherheit")
    if any(marker in text for marker in markers):
        return LOGOUT_REASON
    return None


def write_artifact(rows: list[dict], image_dir: Path, status: dict, key_file: Path) -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    plain = WORK / "worker_plain"
    if plain.exists():
        shutil.rmtree(plain)
    plain.mkdir()
    run_daily.PLAIN = plain
    run_daily.write_plain_outputs(rows, image_dir)
    (plain / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    for name in ("sizes.csv", "data.json", "images.zip", "status.json"):
        src = plain / name
        if src.exists():
            crypto_box.encrypt_file(src, OUT / f"{name}.enc", key_file)
    if SHOT.exists() and status.get("image"):
        crypto_box.encrypt_file(SHOT, OUT / "failure.png.enc", key_file)
    # Artifacts must contain encrypted files only.
    for path in OUT.iterdir():
        if path.suffix != ".enc":
            path.unlink()


def main() -> int:
    os.environ["ALIAS_CI"] = "1"
    run_daily.mask_secrets()
    started = time.time()
    WORK.mkdir(parents=True, exist_ok=True)
    index = int(os.environ.get("ALIAS_VM_INDEX", "0"))
    searches = assigned_searches()
    xapk = Path(os.environ.get("ALIAS_XAPK", str(ROOT / ".cache" / "alias" / "alias.xapk")))

    run_daily.log("Emulator: warte auf vollständigen Start")
    run_daily.wait_boot()
    run_daily.force_display()
    run_daily.install_app(xapk)

    # Stagger logins. The emulator is already up.
    delay = index * 180
    if delay:
        run_daily.log(f"Warte {delay} Sekunden vor der Anmeldung")
        time.sleep(delay)

    try:
        nodes = alias_login.wait_for_login_screen(WORK / "ui.xml", SHOT)
    except alias_login.LoginError as exc:
        run_daily.log("Login-Bildschirm wurde nicht erreicht.")
        return 1
    try:
        email, password, results_key = alias_login.require_secrets()
    except alias_login.LoginError as exc:
        run_daily.log(str(exc))
        return 1
    try:
        alias_login.login(email, password, WORK)
    except alias_login.LoginError as exc:
        run_daily.log("Anmeldung fehlgeschlagen.")
        key_file = crypto_box.write_key_file(WORK / "secret", results_key)
        write_artifact([], WORK / "images", {
            "status": "error",
            "message": str(exc),
            "searches": [term for term, _ in searches],
            "rows": 0,
            "search_stats": [],
            "image": "failure.png" if SHOT.exists() else "",
        }, key_file)
        return 1

    key_file = crypto_box.write_key_file(WORK / "secret", results_key)
    image_dir = WORK / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    old_rows = []
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    try:
        if repo:
            remote = f"https://github.com/{repo}.git"
            auth = []
            if token:
                import base64
                basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
                print(f"::add-mask::{basic}", flush=True)
                auth = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]
            sha = resume.clone_results(remote, WORK / "results_clone", auth)
            if sha:
                previous = resume.load_previous_from_dir(WORK / "results_clone", key_file, WORK / "previous")
                old_rows = list((previous or {}).get("rows") or [])
    except resume.ResumeError:
        run_daily.log("Altes Ergebnis konnte nicht geladen werden.")
        return 1

    rows: list[dict] = []
    stats = []
    reason = ""
    deadline_at = time.time() + DEADLINE_SEC
    for number, (term, count) in enumerate(searches, 1):
        budget = run_daily.search_budget(deadline_at, time.time(), len(searches) - number + 1)
        if budget <= 1:
            reason = reason or "Zeitgrenze erreicht."
            break
        cancel = threading.Event()
        timer = threading.Timer(budget, cancel.set)
        timer.daemon = True
        timer.start()
        skip = resume.saved_skus(old_rows + rows, term) if scraper.is_all(count) else set()
        refresh = resume.refresh_skus(old_rows + rows, term, __import__("datetime").datetime.now().astimezone()) if scraper.is_all(count) else []
        try:
            result = scraper.scrape(
                term, count, out_dir=WORK / "scrape", image_dir=image_dir,
                cancel=cancel, skip_skus=skip, refresh_skus=refresh,
            )
        except Exception as exc:
            partial = getattr(exc, "partial_result", None) or {}
            rows.extend(partial.get("rows") or [])
            reason = logout_reason(exc) or (str(exc) if str(exc) else "Suche fehlgeschlagen.")
            if isinstance(exc, scraper.LoggedOutError):
                reason = LOGOUT_REASON
            alias_login.screenshot(SHOT)
            stats.append(run_daily.stats_for(number, term, partial, skip))
            if reason == LOGOUT_REASON:
                break
            continue
        finally:
            timer.cancel()
        rows.extend(result.get("rows") or [])
        stats.append(run_daily.stats_for(number, term, result, skip))
        run_daily.log(
            f"Suche {number}: gesehen {result.get('seen', 0)}, neu {result.get('checked_today', 0)}, "
            f"ende {1 if result.get('reached_end') else 0}"
        )
        if result.get("cancelled"):
            reason = reason or "Zeitanteil aufgebraucht."

    status = {
        "status": "ok" if rows or stats else "error",
        "message": reason,
        "searches": [term for term, _ in searches],
        "search_stats": stats,
        "image": "failure.png" if reason and SHOT.exists() else "",
        "checked_today": sum(item.get("checked_today", 0) for item in stats),
    }
    write_artifact(rows, image_dir, status, key_file)
    run_daily.log(f"Artefakt: {len(rows)} Zeilen, {len(stats)} Suchen")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        run_daily.log("Unerwarteter Fehler auf dieser VM.")
        raise SystemExit(1)
