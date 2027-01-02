#!/usr/bin/env python3
"""Daily Alias price run inside the GitHub Actions emulator. Read-only."""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import alias_scraper as scraper  # noqa: E402
import crypto_box  # noqa: E402
import login as alias_login  # noqa: E402
import resume  # noqa: E402
from suchen import parse_suchen  # noqa: E402

WORK = ROOT / ".work"
PLAIN = WORK / "plain"
SHOT = WORK / "login_state.png"
# Leave headroom under the workflow timeout so encrypted results can still be pushed.
DEADLINE_SEC = 270 * 60


def log(message: str) -> None:
    print(message, flush=True)


def mask_secrets() -> None:
    for name in ("ALIAS_EMAIL", "ALIAS_PASSWORD", "RESULTS_KEY"):
        value = os.environ.get(name) or ""
        if value:
            print(f"::add-mask::{value}", flush=True)


def adb(*args: str, timeout: int = 60) -> str:
    proc = subprocess.run(["adb", *args], capture_output=True, timeout=timeout)
    return proc.stdout.decode("utf-8", "replace").strip()


def wait_boot() -> None:
    adb("wait-for-device", timeout=120)
    deadline = time.time() + 180
    while time.time() < deadline:
        if adb("shell", "getprop", "sys.boot_completed") == "1":
            return
        time.sleep(2)
    raise SystemExit("Emulator ist nicht vollständig gestartet.")


def force_display() -> None:
    adb("shell", "wm", "size", "1080x2400")
    adb("shell", "wm", "density", "420")
    size = adb("shell", "wm", "size")
    log(f"Display: {size.replace(chr(10), ' ')}")


def install_app(xapk: Path) -> None:
    extract = WORK / "xapk"
    if extract.exists():
        shutil.rmtree(extract)
    extract.mkdir(parents=True)
    with zipfile.ZipFile(xapk) as zf:
        zf.extractall(extract)
    apks = sorted(extract.glob("*.apk"))
    if not any(p.name == "org.alias.apk" for p in apks):
        raise SystemExit("XAPK enthält org.alias.apk nicht.")
    cmd = ["adb", "install-multiple", "-r", "-g", *[str(p) for p in apks]]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or "Success" not in out:
        # Some emulator images reject -g. Retry without granting runtime permissions.
        proc = subprocess.run(
            ["adb", "install-multiple", "-r", *[str(p) for p in apks]],
            capture_output=True,
            text=True,
            timeout=180,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 or "Success" not in out:
        raise SystemExit("Installation der Alias-App ist fehlgeschlagen.")
    packages = adb("shell", "pm", "list", "packages", "org.alias")
    if "package:org.alias" not in packages:
        raise SystemExit("org.alias ist nach der Installation nicht vorhanden.")
    log(f"App installiert ({len(apks)} APK-Teile).")


def search_budget(deadline_at: float, now: float, remaining_searches: int) -> float:
    """Fair share of the remaining time. Unused time stays available later."""
    left = max(0.0, deadline_at - now)
    if remaining_searches <= 0:
        return 0.0
    return left / remaining_searches


def run_status(products: int, incomplete: bool) -> str:
    if products <= 0:
        return "error"
    if incomplete:
        return "partial"
    return "ok"


def exit_code_for(status: str) -> int:
    return 0 if status in {"ok", "partial"} else 1


def searches_after_timeouts(cancelled_flags: list[bool], deadline_left: float) -> list[int]:
    """A search that uses up its own slice does not skip the searches after it."""
    ran = []
    for index, _cancelled in enumerate(cancelled_flags, 1):
        if deadline_left <= 1:
            break
        ran.append(index)
    return ran


def stats_for(index: int, term: str, result: dict, saved: set) -> dict:
    return {
        "term": term,
        "search": index,
        "seen": result.get("seen", 0),
        "saved": len(saved),
        "checked_today": result.get("checked_today", result.get("products", 0)),
        "reached_end": bool(result.get("reached_end")),
    }


def error_status_payload(reason: str, shot_exists: bool) -> dict:
    return {
        "status": "error",
        "message": reason,
        "image": "failure.png" if shot_exists else "",
    }


def berlin_today() -> str:
    # Runner clock is UTC. Results are filed by the Europe/Berlin calendar date.
    try:
        from zoneinfo import ZoneInfo
        now = dt.datetime.now(ZoneInfo("Europe/Berlin"))
    except Exception:
        now = dt.datetime.now().astimezone()
    return now.date().isoformat()


def write_plain_outputs(rows: list[dict], image_dir: Path) -> None:
    PLAIN.mkdir(parents=True, exist_ok=True)
    summary = scraper.aggregate_shoes(rows)
    # Store image file names only, never runner paths.
    for row in summary:
        image = Path(str(row.get("image") or "")).name
        row["image"] = image
    for row in rows:
        row["image"] = Path(str(row.get("image") or "")).name

    import thumb

    used = []
    for row in list(summary) + list(rows):
        name = Path(str(row.get("image") or "")).name
        if name and name not in used:
            used.append(name)
    renamed = {}
    for name in used:
        src = image_dir / name
        if not src.exists():
            continue
        jpg_name = Path(name).with_suffix(".jpg").name
        dest = image_dir / jpg_name
        if src.suffix.lower() != ".jpg" or src.name != jpg_name:
            thumb.write_thumb(src, dest)
        elif src.resolve() != dest.resolve():
            thumb.write_thumb(src, dest)
        else:
            thumb.write_thumb(src, dest)
        renamed[name] = jpg_name
    for row in summary:
        row["image"] = renamed.get(Path(str(row.get("image") or "")).name, "")
    for row in rows:
        row["image"] = renamed.get(Path(str(row.get("image") or "")).name, "")

    with (PLAIN / "shoes.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=scraper.SUMMARY_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in summary:
            writer.writerow({k: row.get(k, "") for k in scraper.SUMMARY_FIELDS})
    (PLAIN / "data.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    with (PLAIN / "sizes.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=scraper.FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in scraper.FIELDS})

    images_zip = PLAIN / "images.zip"
    with zipfile.ZipFile(images_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(set(renamed.values())):
            path = image_dir / name
            if path.exists():
                zf.write(path, arcname=name)


def encrypt_plain(key_file: Path, extra: dict[str, Path] | None = None) -> Path:
    enc_dir = WORK / "enc"
    if enc_dir.exists():
        shutil.rmtree(enc_dir)
    enc_dir.mkdir(parents=True)
    files = {
        "shoes.csv.enc": PLAIN / "shoes.csv",
        "sizes.csv.enc": PLAIN / "sizes.csv",
        "data.json.enc": PLAIN / "data.json",
        "images.zip.enc": PLAIN / "images.zip",
    }
    if extra:
        files.update(extra)
    for name, src in files.items():
        if src.exists():
            crypto_box.encrypt_file(src, enc_dir / name, key_file)
    return enc_dir


def publish(date: str, enc_dir: Path, status: str, products: int, searches: int) -> None:
    env = os.environ.copy()
    env["ALIAS_RESULT_DATE"] = date
    env["ALIAS_RESULT_STATUS"] = status
    env["ALIAS_RESULT_PRODUCTS"] = str(products)
    env["ALIAS_RESULT_SEARCHES"] = str(searches)
    env["ALIAS_ENC_DIR"] = str(enc_dir)
    proc = subprocess.run([sys.executable, str(ROOT / "ci" / "publish_results.py")], env=env)
    if proc.returncode != 0:
        raise SystemExit("Verschlüsselte Ergebnisse konnten nicht auf den Branch results geschrieben werden.")


def save_failure(key: str | None, message: str, public_message: str | None = None, extra_status: dict | None = None) -> None:
    log(public_message or message)
    if not key:
        log("Kein RESULTS_KEY: Screenshot wird nicht veröffentlicht.")
        return
    key_file = crypto_box.write_key_file(WORK / "secret", key)
    PLAIN.mkdir(parents=True, exist_ok=True)
    status = {
        "status": "error",
        "message": message,
        "date": berlin_today(),
        "image": "failure.png" if SHOT.exists() else "",
    }
    if extra_status:
        status.update(extra_status)
    (PLAIN / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    extra = {"status.json.enc": PLAIN / "status.json"}
    if SHOT.exists():
        extra["failure.png.enc"] = SHOT
    # Empty tables so the Mac app can still open the day.
    if not (PLAIN / "shoes.csv").exists():
        write_plain_outputs([], WORK / "images")
    enc_dir = encrypt_plain(key_file, extra)
    publish(berlin_today(), enc_dir, "error", 0, 0)


def main() -> int:
    os.environ["ALIAS_CI"] = "1"
    mask_secrets()
    started = time.time()
    WORK.mkdir(parents=True, exist_ok=True)
    xapk = Path(os.environ.get("ALIAS_XAPK", str(ROOT / ".cache" / "alias" / "alias.xapk")))

    log("Emulator: warte auf vollständigen Start")
    wait_boot()
    force_display()
    log("Emulator bereit")

    install_app(xapk)

    try:
        nodes = alias_login.wait_for_login_screen(WORK / "ui.xml", SHOT)
    except alias_login.LoginError as exc:
        key = os.environ.get("RESULTS_KEY") or None
        save_failure(key, str(exc))
        return 1
    if (
        alias_login.is_onboarding(nodes)
        or alias_login.is_search(nodes)
        or alias_login.edit_fields(nodes)
        or alias_login.is_home(nodes)
        or alias_login.is_currency_dialog(nodes)
    ):
        log("Login-Bildschirm erreicht")
    else:
        save_failure(os.environ.get("RESULTS_KEY") or None, "Login-Bildschirm wurde nicht erkannt.")
        return 1

    try:
        email, password, results_key = alias_login.require_secrets()
    except alias_login.LoginError as exc:
        log(str(exc))
        return 1

    try:
        alias_login.login(email, password, WORK)
    except alias_login.LoginError as exc:
        save_failure(results_key, str(exc), getattr(exc, "public_message", str(exc)))
        return 1

    searches = parse_suchen(ROOT / "suchen.txt")
    log(f"Suchen: {len(searches)}")
    image_dir = WORK / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    key_file = crypto_box.write_key_file(WORK / "secret", results_key)
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    previous = None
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
            os.environ["ALIAS_RESULTS_SHA"] = sha or ""
            if sha:
                previous = resume.load_previous_from_dir(WORK / "results_clone", key_file, WORK / "previous")
    except resume.ResumeError:
        log("Altes Ergebnis konnte nicht geladen werden. Abbruch ohne Überschreiben.")
        return 1
    old_rows = list((previous or {}).get("rows") or [])
    if previous and previous.get("images") and Path(previous["images"]).exists():
        for image in Path(previous["images"]).iterdir():
            if image.is_file():
                shutil.copy2(image, image_dir / image.name)
    log(f"Vorherige Schuhe: {len({(r.get('search_term'), r.get('sku')) for r in old_rows})}")
    all_rows: list[dict] = []
    products = 0
    partial = False
    search_stats = []

    def progress(event: dict) -> None:
        # Counts only. No product names, SKUs, or prices.
        if event.get("phase") in {"product", "done", "end"} and event.get("message"):
            current = event.get("current")
            total = event.get("total")
            if current is not None:
                log(f"Fortschritt: {current}/{total if total is not None else '?'}")

    deadline_at = started + DEADLINE_SEC
    last_reason = ""
    for index, (term, count) in enumerate(searches, 1):
        remaining = len(searches) - index + 1
        budget = search_budget(deadline_at, time.time(), remaining)
        if budget <= 1:
            partial = True
            log("Zeitgrenze erreicht, bisherige Ergebnisse werden gespeichert.")
            break
        log(f"Suche {index}/{len(searches)} gestartet")
        cancel = threading.Event()
        timer = threading.Timer(budget, cancel.set)
        timer.daemon = True
        timer.start()
        try:
            skip = set()
            refresh = []
            if scraper.is_all(count):
                known = old_rows + all_rows
                skip = resume.saved_skus(known, term)
                refresh = resume.refresh_skus(known, term, dt.datetime.now().astimezone())
            result = scraper.scrape(
                term,
                count,
                out_dir=WORK / "scrape",
                progress=progress,
                image_dir=image_dir,
                cancel=cancel,
                skip_skus=skip,
                refresh_skus=refresh,
            )
        except Exception as exc:
            partial = True
            partial_result = getattr(exc, "partial_result", None) or {}
            all_rows.extend(partial_result.get("rows") or [])
            products = len({r.get("sku") for r in all_rows if r.get("sku")})
            last_reason = str(exc) if str(exc) else f"Suche {index} fehlgeschlagen."
            alias_login.screenshot(SHOT)
            search_stats.append(stats_for(index, term, partial_result, skip if scraper.is_all(count) else set()))
            log(f"Suche {index}/{len(searches)} ohne vollständiges Ergebnis, weiter mit der nächsten.")
            continue
        finally:
            timer.cancel()
        all_rows.extend(result.get("rows") or [])
        products = len({r.get("sku") for r in all_rows if r.get("sku")})
        if result.get("cancelled"):
            partial = True
            last_reason = f"Suche {index} hat ihren Zeitanteil aufgebraucht."
            alias_login.screenshot(SHOT)
            search_stats.append(stats_for(index, term, result, skip if scraper.is_all(count) else set()))
            log(f"Suche {index}/{len(searches)} hat ihren Zeitanteil aufgebraucht, weiter mit der nächsten.")
            continue
        if not result.get("products") and not result.get("skipped_recent"):
            partial = True
            last_reason = f"Suche {index} ohne Treffer."
            alias_login.screenshot(SHOT)
            search_stats.append(stats_for(index, term, result, set()))
            log(f"Suche {index}/{len(searches)} ohne Treffer, weiter mit der nächsten.")
            continue
        search_stats.append(stats_for(index, term, result, skip if scraper.is_all(count) else set()))
        log(
            f"Suche {index}/{len(searches)}: gesehen {result.get('seen', 0)}, "
            f"aktuell {result.get('skipped_recent', 0)}, ende {1 if result.get('reached_end') else 0}"
        )
        if result.get("reached_end") is False and scraper.is_all(count):
            partial = True
        log(f"Suche {index}/{len(searches)} fertig: {result.get('products', 0)} Schuhe")

    merged = resume.merge_rows(
        old_rows,
        all_rows,
        [term for term, _count in searches],
        dt.datetime.now().astimezone(),
    )
    products = len({resume.shoe_key(r) for r in merged if r.get("sku") or r.get("product_name")})
    status = run_status(products, partial)
    if status == "error":
        alias_login.screenshot(SHOT)
        reason = last_reason or "Kein Schuh gelesen."
        save_failure(results_key, reason, "Kein Schuh gelesen.")
        return 1

    write_plain_outputs(merged, image_dir)
    status_payload = {
        "status": status,
        "products": products,
        "searches": len(searches),
        "date": berlin_today(),
        "search_stats": search_stats,
    }
    extra = {"status.json.enc": PLAIN / "status.json"}
    new_today = sum(item.get("checked_today", 0) for item in search_stats)
    if new_today == 0 and last_reason:
        status_payload["status"] = "partial"
        status_payload["message"] = last_reason
        status_payload["image"] = "failure.png" if SHOT.exists() else ""
        if SHOT.exists():
            shutil.copy2(SHOT, PLAIN / "failure.png")
            # failure image is encrypted with the other outputs
    (PLAIN / "status.json").write_text(json.dumps(status_payload, ensure_ascii=False), encoding="utf-8")
    if (PLAIN / "failure.png").exists() and new_today == 0 and last_reason:
        extra["failure.png.enc"] = PLAIN / "failure.png"
    enc_dir = encrypt_plain(key_file, extra)
    publish(berlin_today(), enc_dir, status_payload["status"], products, len(searches))
    log(f"Fertig: {products} Schuhe, {len(searches)} Suchen")
    return exit_code_for(status)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        # Never echo exception text; it could include UI content.
        log("Unerwarteter Fehler im Tageslauf.")
        key = os.environ.get("RESULTS_KEY") or None
        try:
            alias_login.screenshot(SHOT)
        except Exception:
            pass
        try:
            save_failure(key, "Unerwarteter Fehler im Tageslauf.")
        except Exception:
            pass
        raise SystemExit(1)
