#!/usr/bin/env python3
"""Merge VM artifacts with the previous results and publish once."""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import chain  # noqa: E402
import crypto_box  # noqa: E402
import resume  # noqa: E402
import run_daily  # noqa: E402
from suchen import parse_suchen  # noqa: E402

WORK = run_daily.WORK
PLAIN = run_daily.PLAIN
SHOT = run_daily.SHOT


def load_artifacts(folder: Path, key_file: Path) -> list[dict]:
    loaded = []
    if not folder.exists():
        return loaded
    for artifact in sorted(p for p in folder.iterdir() if p.is_dir()):
        enc_files = list(artifact.glob("*.enc"))
        if not enc_files or any(p.suffix != ".enc" for p in artifact.iterdir() if p.is_file()):
            loaded.append({"missing": True, "name": artifact.name, "reason": "Artefakt fehlt oder ist nicht verschlüsselt."})
            continue
        plain = artifact / "plain"
        plain.mkdir(exist_ok=True)
        item = {"name": artifact.name, "rows": [], "stats": [], "searches": [], "message": "", "image": ""}
        try:
            for name in ("sizes.csv", "status.json", "images.zip", "failure.png"):
                src = artifact / f"{name}.enc"
                if src.exists():
                    crypto_box.decrypt_file(src, plain / name, key_file)
            if (plain / "sizes.csv").exists():
                import csv
                with (plain / "sizes.csv").open(encoding="utf-8") as fh:
                    item["rows"] = list(csv.DictReader(fh))
            if (plain / "status.json").exists():
                status = json.loads((plain / "status.json").read_text(encoding="utf-8"))
                item["stats"] = status.get("search_stats") or []
                item["searches"] = status.get("searches") or []
                item["message"] = status.get("message") or ""
                if (plain / "failure.png").exists():
                    item["image"] = str(plain / "failure.png")
            images = plain / "images"
            images.mkdir(exist_ok=True)
            if (plain / "images.zip").exists():
                import zipfile
                with zipfile.ZipFile(plain / "images.zip") as zf:
                    zf.extractall(images)
            item["images"] = images
        except Exception:
            item = {"missing": True, "name": artifact.name, "reason": "Artefakt konnte nicht entschlüsselt werden."}
        loaded.append(item)
    return loaded


def merge_vm_results(old_rows, artifacts, expected_terms, now):
    new_rows = []
    stats = []
    missing = []
    image_dirs = []
    failure = ""
    for item in artifacts:
        if item.get("missing"):
            missing.append(item.get("reason") or "Artefakt fehlt.")
            continue
        new_rows.extend(item.get("rows") or [])
        stats.extend(item.get("stats") or [])
        if item.get("images"):
            image_dirs.append(Path(item["images"]))
        if item.get("message"):
            missing.append(item["message"])
        if item.get("image") and not failure:
            failure = item["image"]
    seen_terms = set()
    for item in artifacts:
        if not item.get("missing"):
            for term in item.get("searches") or []:
                seen_terms.add(term.casefold())
    for term in expected_terms:
        if term.casefold() not in seen_terms:
            missing.append(f"Suche fehlt: {term}")
    merged = resume.merge_rows(old_rows, new_rows, expected_terms, now)
    return merged, stats, missing, image_dirs, failure


def vm_messages(artifacts: list[dict], expected_vms: int) -> list[str]:
    messages = []
    for item in artifacts:
        if item.get("missing"):
            messages.append(item.get("reason") or "")
        else:
            messages.append(item.get("message") or "")
    while len(messages) < expected_vms:
        messages.append("")
    return messages


def write_chain_input(status: str, messages: list[str], expected_vms: int) -> dict:
    decision = chain.account_stop(status, messages, expected_vms)
    payload = {
        "status": status,
        "vm_messages": messages,
        "expected_vms": expected_vms,
        "chain": "weiter" if decision["continue"] else "stopp",
        "chain_reason": decision["reason"],
    }
    run_daily.WORK.mkdir(parents=True, exist_ok=True)
    chain.INPUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def main() -> int:
    run_daily.mask_secrets()
    WORK.mkdir(parents=True, exist_ok=True)
    results_key = os.environ.get("RESULTS_KEY") or ""
    if not results_key:
        run_daily.log("RESULTS_KEY fehlt.")
        return 1
    key_file = crypto_box.write_key_file(WORK / "secret", results_key)
    searches = parse_suchen(ROOT / "suchen.txt")
    expected = [term for term, _ in searches]
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    old_rows = []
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
                old_rows = list((previous or {}).get("rows") or [])
                if previous and previous.get("images"):
                    dest = WORK / "images"
                    dest.mkdir(parents=True, exist_ok=True)
                    for image in Path(previous["images"]).iterdir():
                        if image.is_file():
                            shutil.copy2(image, dest / image.name)
    except resume.ResumeError:
        run_daily.log("Altes Ergebnis konnte nicht geladen werden. Abbruch ohne Überschreiben.")
        return 1

    artifacts = load_artifacts(Path(os.environ.get("ALIAS_ARTIFACTS", str(WORK / "artifacts"))), key_file)
    merged, stats, missing, image_dirs, failure = merge_vm_results(
        old_rows, artifacts, expected, dt.datetime.now().astimezone()
    )
    image_dir = WORK / "images"
    image_dir.mkdir(parents=True, exist_ok=True)
    for folder in image_dirs:
        for image in folder.iterdir():
            if image.is_file():
                shutil.copy2(image, image_dir / image.name)
    products = len({resume.shoe_key(r) for r in merged if r.get("sku") or r.get("product_name")})
    partial = bool(missing)
    status = run_daily.run_status(products, partial)
    message = " | ".join(missing)
    if failure:
        shutil.copy2(failure, SHOT)
    messages = vm_messages(artifacts, len(expected))
    chain_state = write_chain_input(status, messages, len(expected))
    chain_fields = {"chain": chain_state["chain"], "chain_reason": chain_state["chain_reason"]}
    if status == "error":
        run_daily.save_failure(
            results_key,
            message or "Kein Schuh gelesen.",
            "Kein Schuh gelesen.",
            extra_status=chain_fields,
        )
        return 1
    run_daily.write_plain_outputs(merged, image_dir)
    payload = {
        "status": status,
        "products": products,
        "searches": len(searches),
        "date": run_daily.berlin_today(),
        "search_stats": stats,
        "chain": chain_fields["chain"],
        "chain_reason": chain_fields["chain_reason"],
    }
    extra = {"status.json.enc": PLAIN / "status.json"}
    if partial:
        payload["message"] = message
        payload["image"] = "failure.png" if SHOT.exists() else ""
        if SHOT.exists():
            shutil.copy2(SHOT, PLAIN / "failure.png")
            extra["failure.png.enc"] = PLAIN / "failure.png"
    (PLAIN / "status.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    enc_dir = run_daily.encrypt_plain(key_file, extra)
    run_daily.publish(run_daily.berlin_today(), enc_dir, status, products, len(searches))
    run_daily.log(f"Fertig: {products} Schuhe, {len(searches)} Suchen")
    return run_daily.exit_code_for(status)


if __name__ == "__main__":
    raise SystemExit(main())
