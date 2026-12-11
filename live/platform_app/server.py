"""
Multi-threaded Stdlib HTTP Server for the TikTok LIVE Multi-Agent Gift Pipeline Platform.
Zero external web dependencies required — runs directly on Python 3.12 + PIL + numpy.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from engine import ASSETS_DIR, PLATFORM_DIR, PLATFORM_RUNS_DIR, RUN4_ARCHIVE_DIR, PlatformEngine, existing_file

STATIC_DIR = PLATFORM_DIR / "static"
MAX_BODY_BYTES = 16 * 1024 * 1024  # replacement PNG uploads from the human page stay well under this
mimetypes.add_type("image/webp", ".webp")


def _safe_resolve(base: Path, rel: str) -> Path | None:
    try:
        candidate = (base / unquote(rel).lstrip("/")).resolve()
        base_resolved = base.resolve()
        if base_resolved == candidate or base_resolved in candidate.parents:
            return candidate
    except Exception:
        pass
    return None


def make_handler(engine: PlatformEngine) -> type[BaseHTTPRequestHandler]:
    class PlatformHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep server stdout concise
            pass

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, file_path: Path, download: bool = False) -> None:
            found = existing_file(file_path)
            if found is None or not found.is_file():
                self._send_json({"error": "File not found"}, status=404)
                return
            file_path = found
            mime, _ = mimetypes.guess_type(str(file_path))
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            if length > MAX_BODY_BYTES:
                raise ValueError("request body too large")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            download = qs.get("download", ["0"])[0] == "1"

            if path == "/" or path == "/index.html":
                self._send_file(STATIC_DIR / "index.html")
                return

            if path.startswith("/static/"):
                fp = _safe_resolve(STATIC_DIR, path[len("/static/") :])
                if fp is None:
                    self._send_json({"error": "Forbidden"}, status=403)
                    return
                self._send_file(fp, download=download)
                return

            if path.startswith("/media/platform_runs/"):
                fp = _safe_resolve(engine.runs_dir, path[len("/media/platform_runs/") :])
                if fp is None:
                    self._send_json({"error": "Forbidden"}, status=403)
                    return
                self._send_file(fp, download=download)
                return

            if path.startswith("/media/assets/"):
                fp = _safe_resolve(ASSETS_DIR, path[len("/media/assets/") :])
                if fp is None:
                    self._send_json({"error": "Forbidden"}, status=403)
                    return
                self._send_file(fp, download=download)
                return

            if path.startswith("/media/run4/"):
                fp = _safe_resolve(RUN4_ARCHIVE_DIR, path[len("/media/run4/") :])
                if fp is None:
                    self._send_json({"error": "Forbidden"}, status=403)
                    return
                self._send_file(fp, download=download)
                return

            if path == "/api/health":
                self._send_json({"ok": True})
                return

            if path == "/api/bootstrap":
                self._send_json(engine.get_bootstrap())
                return

            if path.startswith("/api/runs/"):
                run_id = path[len("/api/runs/") :].strip("/")
                run = engine.get_run(run_id)
                if run is None:
                    self._send_json({"error": f"Run not found: {run_id}"}, status=404)
                    return
                self._send_json(run)
                return

            self._send_json({"error": f"Unknown endpoint: {path}"}, status=404)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON body: {exc}"}, status=400)
                return

            try:
                if path == "/api/runs":
                    run = engine.submit_run(body, synchronous=bool(body.get("synchronous", False)))
                    self._send_json(run, status=HTTPStatus.ACCEPTED)
                    return

                if path == "/api/batches":
                    batch = engine.submit_batch(body)
                    self._send_json(batch, status=HTTPStatus.ACCEPTED)
                    return

                if path.startswith("/api/runs/") and path.endswith("/revise"):
                    parent_id = path[len("/api/runs/") : -len("/revise")].strip("/")
                    run = engine.submit_revision(
                        parent_run_id=parent_id,
                        revision_feedback=str(body.get("revision_feedback", "")),
                        use_prev_as_reference=bool(body.get("use_prev_as_reference", True)),
                        execution_mode=body.get("execution_mode"),
                        synchronous=bool(body.get("synchronous", False)),
                    )
                    self._send_json(run, status=HTTPStatus.ACCEPTED)
                    return

                if path.startswith("/api/dlq/") and path.endswith("/action"):
                    dlq_id = path[len("/api/dlq/") : -len("/action")].strip("/")
                    updated = engine.handle_dlq_action(
                        dlq_id=dlq_id,
                        action=str(body.get("action", "")),
                        human_notes=str(body.get("human_notes", "")),
                        replacement_png_b64=body.get("replacement_png_b64"),
                    )
                    self._send_json(updated)
                    return

                if path.startswith("/api/gaps/") and path.endswith("/curate"):
                    gap_id = path[len("/api/gaps/") : -len("/curate")].strip("/")
                    updated = engine.mark_gap_curated(gap_id)
                    self._send_json(updated)
                    return

                if path.startswith("/api/regions/") and path.endswith("/canary"):
                    region_code = path[len("/api/regions/") : -len("/canary")].strip("/")
                    run = engine.trigger_canary_run(
                        region_code=region_code,
                        execution_mode=str(body.get("execution_mode", "live_ark")),
                        synchronous=bool(body.get("synchronous", False)),
                    )
                    self._send_json(run, status=HTTPStatus.ACCEPTED)
                    return

                self._send_json({"error": f"Unknown POST endpoint: {path}"}, status=404)
            except KeyError as exc:
                self._send_json({"error": str(exc)}, status=404)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception as exc:
                self._send_json({"error": f"Server error: {exc}"}, status=500)

    return PlatformHandler


def create_server(host: str = "127.0.0.1", port: int = 8765, engine: PlatformEngine | None = None) -> ThreadingHTTPServer:
    eng = engine or PlatformEngine()
    return ThreadingHTTPServer((host, port), make_handler(eng))


def main() -> None:
    parser = argparse.ArgumentParser()
    # Hosting platforms pass the port in $PORT; locally the defaults keep the server on 127.0.0.1:8765.
    parser.add_argument("--host", default="0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    args = parser.parse_args()
    srv = create_server(args.host, args.port)
    print(f"TikTok LIVE Multi-Agent Gift Platform listening at http://{args.host}:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
