#!/usr/bin/env python3
"""Local Alias price app. Python standard library only. Serves http://127.0.0.1:8765"""
from __future__ import annotations

import csv
import hashlib
import re
import datetime as dt
import io
import json
import threading
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import alias_scraper as scraper
import cloud_results

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
HISTORY = ROOT / "history"
PRESETS = ROOT / "presets.json"
IMAGES = OUT / "images"
HOST = "127.0.0.1"
PORT = 8765

lock = threading.Lock()
cancel_event = threading.Event()
state = {
    "running": False,
    "cancelling": False,
    "cancelled": False,
    "message": "Bereit",
    "current": 0,
    "total": 0,
    "error": "",
    "run_id": "",
    "rows": [],
    "term": "",
}


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def load_presets() -> list:
    if not PRESETS.exists():
        return []
    try:
        data = json.loads(PRESETS.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_presets(items: list) -> None:
    PRESETS.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def list_history() -> list:
    HISTORY.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(HISTORY.glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, list):
            first = data[0] if data else {}
            data = {"created": first.get("timestamp", ""), "term": first.get("search_term", ""), "rows": data}
        items.append({
            "id": p.stem,
            "created": data.get("created", ""),
            "term": data.get("term", ""),
            "max_items": data.get("max_items", 0),
            "rows": len(scraper.aggregate_shoes(data.get("rows", []))),
            "products": data.get("products", 0),
            "elapsed_sec": data.get("elapsed_sec", 0),
            "error": data.get("error", ""),
            "cancelled": data.get("cancelled", False),
        })
    return items


def parse_count(value, clamp: bool = True):
    if scraper.is_all(value):
        return "all"
    try:
        count = int(value or 3)
    except Exception:
        count = 3
    return max(1, min(30, count)) if clamp else count


def frontend_assets():
    html = (ROOT / "page.html").read_text(encoding="utf-8")
    version = hashlib.sha256(html.encode("utf-8")).hexdigest()[:12]
    files = {}
    scripts = 0

    def script_repl(match):
        nonlocal scripts
        scripts += 1
        name = f"/app-{scripts}.js"
        files[name] = ("application/javascript; charset=utf-8", match.group(1).encode("utf-8"))
        return f'<script src="{name}?v={version}"></script>'

    def style_repl(match):
        name = "/app.css"
        files[name] = ("text/css; charset=utf-8", match.group(1).encode("utf-8"))
        return f'<link rel="stylesheet" href="{name}?v={version}">'

    html = re.sub(r"<script>(.*?)</script>", script_repl, html, flags=re.S)
    html = re.sub(r"<style>(.*?)</style>", style_repl, html, flags=re.S)
    html = html.replace("<head>", f'<head>\n<meta name="app-version" content="{version}">', 1)
    return version, html.encode("utf-8"), files


def progress_cb(ev: dict) -> None:
    with lock:
        if ev.get("message") and not cancel_event.is_set():
            state["message"] = ev["message"]
        if "rows" in ev:
            state["rows"] = ev["rows"]
        if "current" in ev:
            state["current"] = ev["current"]
        if "total" in ev:
            state["total"] = ev["total"]


def run_job(term: str, max_items) -> None:
    run_id = dt.datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    with lock:
        state.update(
            running=True,
            cancelling=cancel_event.is_set(),
            cancelled=False,
            message="Startet…",
            current=0,
            total=None if scraper.is_all(max_items) else max_items,
            error="",
            run_id=run_id,
            rows=[],
            term=term,
        )
    error = ""
    result = {"rows": [], "products": 0, "elapsed_sec": 0}
    try:
        result = scraper.scrape(
            term,
            max_items,
            out_dir=OUT,
            progress=progress_cb,
            image_dir=IMAGES / run_id,
            cancel=cancel_event,
        )
    except Exception as exc:
        error = str(exc)
        result = getattr(exc, "partial_result", result)
        traceback.print_exc()
    cancelled = bool(result.get("cancelled", False))
    raw_rows = result.get("rows", [])
    rows = scraper.aggregate_shoes(raw_rows)
    HISTORY.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": run_id,
        "created": now_iso(),
        "term": term,
        "max_items": max_items,
        "products": result.get("products", 0),
        "elapsed_sec": result.get("elapsed_sec", 0),
        "error": error,
        "cancelled": cancelled,
        "rows": rows,
        "size_rows": raw_rows,
    }
    if rows:
        scraper.write_outputs(raw_rows, OUT, "latest")
        scraper.write_outputs(raw_rows, HISTORY, run_id)
    (HISTORY / f"{run_id}.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    with lock:
        state["running"] = False
        state["cancelling"] = False
        state["cancelled"] = cancelled
        state["rows"] = rows
        state["error"] = error
        message = f"Fertig: {len(rows)} Schuhe"
        if cancelled:
            message = f"Abgebrochen: {len(rows)} Schuhe gespeichert"
        elif result.get("limit_reached"):
            message += " · Sicherheitsgrenze erreicht"
        state["message"] = error or message
        state["run_id"] = run_id

class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def _json(self, code: int, payload) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        assets = frontend_assets() if path in {"/", "/index.html", "/app.css", "/app-1.js", "/app-2.js"} else None
        if path in {"/", "/index.html"} or (assets and path in assets[2]):
            if path in {"/", "/index.html"}:
                content_type, raw = "text/html; charset=utf-8", assets[1]
            else:
                content_type, raw = assets[2][path]
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/cloud/status":
            dates = []
            error = ""
            try:
                dates = cloud_results.list_dates()
            except Exception as exc:
                error = str(exc)
            self._json(200, {"has_key": cloud_results.has_key(), "dates": dates, "error": error})
            return
        if path == "/api/cloud/load":
            qs = parse_qs(parsed.query)
            date = (qs.get("date") or [""])[0]
            try:
                self._json(200, cloud_results.load_day(date))
            except Exception as exc:
                self._json(400, {"error": str(exc)})
            return
        if path == "/api/cloud/csv":
            qs = parse_qs(parsed.query)
            date = (qs.get("date") or [""])[0]
            try:
                loaded = cloud_results.load_day(date)
            except Exception as exc:
                self._json(400, {"error": str(exc)})
                return
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=scraper.SUMMARY_FIELDS, extrasaction="ignore")
            w.writeheader()
            for r in scraper.aggregate_shoes(loaded.get("rows") or []):
                w.writerow({k: r.get(k, "") for k in scraper.SUMMARY_FIELDS})
            raw = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f"attachment; filename=alias_cloud_{date}.csv")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/status":
            with lock:
                payload = dict(state)
            payload["version"] = frontend_assets()[0]
            self._json(200, payload)
            return
        if path == "/api/presets":
            self._json(200, {"presets": load_presets()})
            return
        if path == "/api/history":
            self._json(200, {"history": list_history()})
            return
        if path.startswith("/api/history/"):
            rid = path.split("/api/history/", 1)[1]
            fp = HISTORY / f"{rid}.json"
            if (not fp.exists()) or "/" in rid or ".." in rid:
                self._json(404, {"error": "Lauf nicht gefunden"})
                return
            item = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(item, list):
                item = {"id": rid, "rows": item}
            item["rows"] = scraper.aggregate_shoes(item.get("size_rows") or item.get("rows", []))
            item.pop("size_rows", None)
            self._json(200, item)
            return
        if path == "/api/csv":
            qs = parse_qs(parsed.query)
            run = (qs.get("run") or [""])[0]
            rows = []
            if run and (HISTORY / f"{run}.json").exists() and "/" not in run and ".." not in run:
                item = json.loads((HISTORY / f"{run}.json").read_text(encoding="utf-8"))
                rows = item if isinstance(item, list) else (item.get("size_rows") or item.get("rows", []))
            else:
                with lock:
                    rows = list(state.get("rows") or [])
                if not rows and (OUT / "latest.json").exists():
                    rows = json.loads((OUT / "latest.json").read_text(encoding="utf-8"))
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=scraper.SUMMARY_FIELDS, extrasaction="ignore")
            w.writeheader()
            for r in scraper.aggregate_shoes(rows):
                w.writerow({k: r.get(k, "") for k in scraper.SUMMARY_FIELDS})
            raw = buf.getvalue().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", "attachment; filename=alias_preise.csv")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/image":
            qs = parse_qs(parsed.query)
            raw_path = (qs.get("path") or [""])[0]
            fp = Path(raw_path)
            allowed = False
            for base in (ROOT.resolve(), cloud_results.CACHE.resolve(), (Path.home() / "alias-scraper").resolve()):
                try:
                    fp.resolve().relative_to(base)
                    allowed = True
                    break
                except Exception:
                    continue
            if not allowed:
                self.send_error(403)
                return
            if not fp.exists() or fp.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                self.send_error(404)
                return
            data = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg" if fp.suffix.lower() in {".jpg", ".jpeg"} else "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except Exception:
            self._json(400, {"error": "Ungültige Anfrage"})
            return
        if path == "/api/cloud/key":
            key = str(body.get("key") or "").strip()
            if not key:
                self._json(400, {"error": "Bitte den RESULTS_KEY eintragen."})
                return
            cloud_results.save_key(key)
            self._json(200, {"ok": True})
            return
        if path == "/api/start":
            term = str(body.get("term") or "").strip()
            max_items = parse_count(body.get("max_items"))
            if not term:
                self._json(400, {"error": "Bitte einen Suchbegriff eingeben."})
                return
            with lock:
                if state["running"]:
                    self._json(409, {"error": "Es läuft bereits eine Suche."})
                    return
                cancel_event.clear()
                state.update(running=True, cancelling=False, cancelled=False, message="Startet…",
                             current=0, total=None if scraper.is_all(max_items) else max_items,
                             error="", rows=[], term=term)
            threading.Thread(target=run_job, args=(term, max_items), daemon=True).start()
            self._json(200, {"ok": True})
            return
        if path == "/api/cancel":
            with lock:
                if not state["running"]:
                    self._json(409, {"error": "Es läuft keine Suche."})
                    return
                cancel_event.set()
                state["cancelling"] = True
                state["message"] = "Wird abgebrochen…"
            self._json(200, {"ok": True})
            return
        if path == "/api/presets":
            name = str(body.get("name") or "").strip()
            term = str(body.get("term") or "").strip()
            max_items = parse_count(body.get("max_items"), clamp=False)
            if not name or not term:
                self._json(400, {"error": "Name und Suchbegriff sind nötig."})
                return
            items = load_presets()
            pid = str(body.get("id") or "").strip()
            if pid:
                found = False
                for it in items:
                    if it.get("id") == pid:
                        it.update(name=name, term=term, max_items=max_items)
                        found = True
                        break
                if not found:
                    items.append({"id": pid, "name": name, "term": term, "max_items": max_items})
            else:
                items.append({"id": uuid.uuid4().hex[:10], "name": name, "term": term, "max_items": max_items})
            save_presets(items)
            self._json(200, {"presets": items})
            return
        if path == "/api/presets/delete":
            pid = str(body.get("id") or "")
            items = [it for it in load_presets() if it.get("id") != pid]
            save_presets(items)
            self._json(200, {"presets": items})
            return
        self.send_error(404)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    HISTORY.mkdir(parents=True, exist_ok=True)
    if not PRESETS.exists():
        save_presets([])
    # Restore the most recent successful run after a restart.
    for h in list_history():
        if h["rows"]:
            item = json.loads((HISTORY / f"{h['id']}.json").read_text(encoding="utf-8"))
            if isinstance(item, list):
                item = {"rows": item}
            restored = scraper.aggregate_shoes(item.get("size_rows") or item.get("rows", []))
            state.update(rows=restored, run_id=h["id"], term=h["term"],
                         message=f"Letzte Suche: {h['term']} · {len(restored)} Schuhe")
            break
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Alias Preise: http://{HOST}:{PORT}")
    httpd.serve_forever()


if __name__ == "__main__":
    main()
