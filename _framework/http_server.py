"""runtime/http_server.py (§19, §7.4, §8, finalized C-3) — stdlib Python HTTP listener for ServerEngine.

Zero external dependencies (stdlib only). Zero regex.
Responsibilities:
- Serves the browser HTML shell at GET / and GET /page/<page_name>.
- Serves the shared JS browser runtime files strictly from allowlist:
  /_framework/core.js, /_framework/bus.js, /_framework/engine.js.
- Serves read-only runtime boot metadata strictly from allowlist:
  /_framework/placement_graph.json, /_framework/registry.json.
- Serves generated frontend component JS files strictly under <project_root>/pages/
  via /_framework/pages/<page>/<component>/<component>_{shape,action,bridge}.js
  (symlink-aware commonpath confinement).
- Accepts POST /_framework/logs/bridge (finalized C-3) and appends to
  logs/bridge/NNNN.json + bridge_log_index.json via core.append_log_entry (rotates at 1000).
- Delegates GET /assets/<id> and all component API routes to ServerEngine.handle_request().
"""

import http.cookies
import http.server
import json
import os
import urllib.parse

import hmac
import sys
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import core
import test_driver
from server_engine import ServerEngine
_TK_BAKED_ALLOWED_ORIGINS = []

def _tk_allowed_origins():
    origins = set(_TK_BAKED_ALLOWED_ORIGINS)
    raw_env = (os.environ.get("TITANKRON_ALLOWED_ORIGINS") or "").strip()
    if raw_env:
        for part in raw_env.split(","):
            val = part.strip().rstrip("/")
            if val and val != "*":
                origins.add(val)
    return origins

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
FRAMEWORK_DIR = os.path.dirname(os.path.abspath(__file__))
SHELL_HTML_PATH = os.path.join(os.path.dirname(__file__), "shell.html")

ALLOWED_RUNTIME_JS = frozenset(("core.js", "bus.js", "engine.js"))
ALLOWED_BOOT_JSON = {
    "placement_graph.json": core.PLACEMENT_GRAPH,
    "registry.json": core.REGISTRY,
}
ALLOWED_COMPONENT_JS_SUFFIXES = ("_shape.js", "_action.js", "_bridge.js")


def _format_cookie_header(cookie_item):
    """Format a Set-Cookie header from either a raw string or a dict (stdlib, zero regex)."""
    if isinstance(cookie_item, str):
        return cookie_item.strip()
    if not isinstance(cookie_item, dict):
        return None
    name = str(cookie_item.get("name") or "").strip()
    if not name:
        return None
    jar = http.cookies.SimpleCookie()
    jar[name] = str(cookie_item.get("value", ""))
    morsel = jar[name]
    if "path" in cookie_item:
        morsel["path"] = str(cookie_item["path"])
    if "domain" in cookie_item and cookie_item["domain"]:
        morsel["domain"] = str(cookie_item["domain"])
    if "max_age" in cookie_item and cookie_item["max_age"] is not None:
        morsel["max-age"] = str(int(cookie_item["max_age"]))
    if "expires" in cookie_item and cookie_item["expires"]:
        morsel["expires"] = str(cookie_item["expires"])
    if cookie_item.get("secure"):
        morsel["secure"] = True
    if cookie_item.get("httponly") or cookie_item.get("http_only"):
        morsel["httponly"] = True
    if "samesite" in cookie_item and cookie_item["samesite"]:
        morsel["samesite"] = str(cookie_item["samesite"])
    return morsel.OutputString()


def _known_frontend_pages(abs_root):
    """Collect declared frontend page slugs from placement_graph.json (excluding 'shared')."""
    pg = core.read_json(core.project_path(abs_root, core.PLACEMENT_GRAPH), default={}) or {}
    pages = set()
    if isinstance(pg, dict):
        for entry in pg.values():
            if not isinstance(entry, dict):
                continue
            for p in entry.get("pages") or []:
                slug = str(p or "").strip()
                if slug and slug != core.SHARED_PAGE and "/" not in slug:
                    pages.add(slug)
    return pages


def _build_handler_class(project_root, engine):
    abs_root = os.path.abspath(project_root)
    pages_dir = core.project_path(abs_root, core.PAGES_DIR)

    class ProductHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Keep stdout/stderr clean; ServerEngine & Bus own structured logging.
            pass

        def _tk_matched_origin(self):
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and origin in _tk_allowed_origins():
                return origin
            return None

        def _send_cors_headers(self):
            origin = self._tk_matched_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Credentials", "true")
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, Authorization, X-TitanKron-Verifier-Id, X-TitanKron-UI-Id, X-TitanKron-UI-Origin, X-TitanKron-Test-Run-Id, X-TitanKron-Test-Case-Id, X-TitanKron-Test-Intent",
                )

        def _send_bytes(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status, obj):
            self._send_bytes(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _read_raw_body(self):
            raw_len = self.headers.get("Content-Length", "0").strip()
            try:
                length = int(raw_len)
            except ValueError:
                return None, "Invalid Content-Length header."
            if length <= 0:
                return b"", None
            return self.rfile.read(length), None

        def _read_json_body(self):
            raw, err = self._read_raw_body()
            if err:
                return None, err
            if not raw:
                return {}, None
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                return None, f"Invalid JSON request body: {exc}"
            return parsed, None

        def _parse_transport(self, parsed_url, method, raw_bytes):
            headers = {str(k).lower(): str(v) for k, v in self.headers.items()}
            cookies = {}
            raw_cookie = self.headers.get("Cookie")
            if raw_cookie:
                jar = http.cookies.SimpleCookie()
                try:
                    jar.load(raw_cookie)
                    for cname, morsel in jar.items():
                        cookies[cname] = morsel.value
                except Exception:
                    pass
            query = {}
            for qk, qvals in urllib.parse.parse_qs(parsed_url.query, keep_blank_values=True).items():
                query[qk] = qvals[0] if len(qvals) == 1 else list(qvals)
            return {
                "method": method,
                "headers": headers,
                "cookies": cookies,
                "query": query,
                "raw_body": raw_bytes,
                "client": self.client_address[0] if self.client_address else "",
            }

        def _send_transport_response(self, result):
            status = int(result.get("status", 500))
            custom_headers = result.get("headers") if isinstance(result.get("headers"), dict) else {}
            cookies = result.get("cookies") if isinstance(result.get("cookies"), list) else []
            redirect_url = result.get("redirect")
            has_stream = "stream" in result and result["stream"] is not None
            has_bytes = "body_bytes" in result
            has_custom_envelope = bool(custom_headers or cookies or redirect_url or has_stream)

            if has_bytes and not has_custom_envelope:
                self._send_bytes(status, result["body_bytes"], result.get("content_type", "application/octet-stream"))
                return
            if not has_bytes and not has_custom_envelope:
                self._send_json(status, result)
                return

            lower_custom = {str(k).lower() for k in custom_headers.keys()}
            if has_stream:
                content_type = result.get("content_type", "application/octet-stream")
                self.send_response(status)
                if "content-type" not in lower_custom:
                    self.send_header("Content-Type", content_type)
                if "cache-control" not in lower_custom:
                    self.send_header("Cache-Control", "no-store")
                if redirect_url and "location" not in lower_custom:
                    self.send_header("Location", str(redirect_url))
                for hk, hv in custom_headers.items():
                    if str(hk).lower() != "content-length":
                        self.send_header(str(hk), str(hv))
                for ck in cookies:
                    hdr = _format_cookie_header(ck)
                    if hdr:
                        self.send_header("Set-Cookie", hdr)
                if hasattr(self, "_send_cors_headers"):
                    self._send_cors_headers()
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                for chunk in result["stream"]:
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    if chunk:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                return

            if has_bytes:
                body = result["body_bytes"]
                if isinstance(body, str):
                    body = body.encode("utf-8")
                content_type = result.get("content_type", "application/octet-stream")
            elif redirect_url and "data" not in result:
                body = b""
                content_type = result.get("content_type", "text/plain; charset=utf-8")
            elif status in (204, 304):
                body = b""
                content_type = None
            else:
                body = json.dumps(result, ensure_ascii=False).encode("utf-8")
                content_type = result.get("content_type", "application/json; charset=utf-8")

            self.send_response(status)
            if content_type and "content-type" not in lower_custom:
                self.send_header("Content-Type", content_type)
            if "content-length" not in lower_custom:
                self.send_header("Content-Length", str(len(body)))
            if "cache-control" not in lower_custom:
                self.send_header("Cache-Control", "no-store")
            if redirect_url and "location" not in lower_custom:
                self.send_header("Location", str(redirect_url))
            for hk, hv in custom_headers.items():
                if str(hk).lower() != "content-length":
                    self.send_header(str(hk), str(hv))
            for ck in cookies:
                hdr = _format_cookie_header(ck)
                if hdr:
                    self.send_header("Set-Cookie", hdr)
            if hasattr(self, "_send_cors_headers"):
                self._send_cors_headers()
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _handle_framework_get(self, norm_path):
            sub = norm_path[len("/_framework/"):]

            if sub in ALLOWED_RUNTIME_JS:
                fpath = os.path.join(FRAMEWORK_DIR, sub)
                with open(fpath, "rb") as handle:
                    self._send_bytes(200, handle.read(), "application/javascript; charset=utf-8")
                return

            if sub in ALLOWED_BOOT_JSON:
                jpath = core.project_path(abs_root, ALLOWED_BOOT_JSON[sub])
                data = core.read_json(jpath, default={}) or {}
                self._send_json(200, data)
                return

            if sub.startswith("pages/"):
                rel_after_pages = sub[len("pages/"):]
                # Reject any traversal segments immediately before path resolution.
                segments = rel_after_pages.split("/")
                if len(segments) != 3 or any(s in ("", ".", "..") or "\\" in s for s in segments):
                    self._send_json(403, {"ok": False, "error": "Invalid component path."})
                    return
                _page, comp, fname = segments
                if not any(fname == comp + suffix for suffix in ALLOWED_COMPONENT_JS_SUFFIXES):
                    self._send_json(403, {"ok": False, "error": "Only generated component JS files may be loaded."})
                    return
                target = core.project_path(abs_root, core.PAGES_DIR, _page, comp, fname)
                if not os.path.isfile(target):
                    self._send_json(404, {"ok": False, "error": "Component file not found."})
                    return
                if not core.is_inside(pages_dir, target):
                    self._send_json(403, {"ok": False, "error": "Component path escapes pages/."})
                    return
                with open(target, "rb") as handle:
                    self._send_bytes(200, handle.read(), "application/javascript; charset=utf-8")
                return

            self._send_json(404, {"ok": False, "error": f"Unknown framework resource '{norm_path}'."})

        def _dispatch(self, method):
            parsed_url = urllib.parse.urlsplit(self.path)
            raw_path = urllib.parse.unquote(parsed_url.path)
            # Block explicit traversal attempts before path normalization collapses segments.
            if ".." in raw_path.split("/") or "\\" in raw_path:
                self._send_json(403, {"ok": False, "error": "Path traversal is forbidden."})
                return

            norm_path = core.normalize_url_path(raw_path)
            if norm_path is None:
                self._send_json(400, {"ok": False, "error": "Path must start with '/'."})
                return

            # Browser HTML shell routes (/, /page/<name>, and clean /<page_name> from placement_graph.json)
            if method == "GET":
                is_shell_route = (norm_path == "/" or norm_path.startswith("/page/"))
                if not is_shell_route and norm_path.count("/") == 1 and (norm_path, "GET") not in engine.routes:
                    slug = norm_path[1:]
                    if slug and slug in _known_frontend_pages(abs_root):
                        is_shell_route = True
                if is_shell_route:
                    with open(SHELL_HTML_PATH, "rb") as handle:
                        self._send_bytes(200, handle.read(), "text/html; charset=utf-8")
                    return

            # ID-021: Deploy health & build_round readiness endpoint.
            if method == "GET" and norm_path == "/_framework/health":
                self._send_json(200, {
                    "ok": True,
                    "build_round": core._tk_build_round(),
                    "routes_count": len(engine.routes),
                    "boot_errors": list(engine.boot_errors),
                    "driver_capabilities": test_driver.detect_driver_capabilities(),
                })
                return

            # Framework static runtime & boot metadata routes
            if method == "GET" and norm_path.startswith("/_framework/"):
                self._handle_framework_get(norm_path)
                return

            # ID-021: Deploy health & build_round readiness endpoint.
            if method == "GET" and norm_path == "/_framework/health":
                self._send_json(200, {
                    "ok": True,
                    "build_round": core._tk_build_round(),
                    "routes_count": len(engine.routes),
                    "boot_errors": list(engine.boot_errors),
                    "driver_capabilities": test_driver.detect_driver_capabilities(),
                })
                return

            # ID-021: Staging-only remote Chromium & HTTP driver endpoint (disabled 404 unless env explicitly enabled).
            if method == "POST" and norm_path == "/_framework/driver/exec":
                if not test_driver.is_driver_enabled():
                    self._send_json(404, {"ok": False, "error": "Not found."})
                    return
                expected_tok = (os.environ.get("TITANKRON_LOG_INGEST_TOKEN") or "").strip()
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                supplied_tok = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
                if not expected_tok or not supplied_tok or not hmac.compare_digest(supplied_tok, expected_tok):
                    self._send_json(401, {"ok": False, "error": "Unauthorized test driver request."})
                    return
                payload, err = self._read_json_body()
                if err or not isinstance(payload, dict):
                    self._send_json(400, {"ok": False, "error": err or "Driver payload must be a JSON object."})
                    return
                srv_port = self.server.server_address[1]
                local_base = f"http://127.0.0.1:{srv_port}"
                res = test_driver.execute_driver_command(payload, local_base)
                self._send_json(200, res)
                return

            # ID-019: Floating OFF button deactivates verifier session on TitanKron Platform too.
            if method == "POST" and norm_path == "/_framework/verifier/stop":
                payload, err = self._read_json_body()
                vid = (payload.get("verifier_id") if isinstance(payload, dict) else None) or self.headers.get("X-TitanKron-Verifier-Id")
                core._tk_forward_stop(vid)
                self._send_json(200, {"ok": True})
                return

            # Finalized C-3 + ID-019 + ID-020 + ID-021: Bus log-ingest route -> local chunk + Platform Block 4 (verifier-gated).
            if method == "POST" and norm_path == "/_framework/logs/bridge":
                payload, err = self._read_json_body()
                if err or not isinstance(payload, dict):
                    self._send_json(400, {"ok": False, "error": err or "Log entry must be a JSON object."})
                    return
                vid = payload.get("verifier_id") or (self.headers.get("X-TitanKron-Verifier-Id") or "").strip()
                uid = payload.get("ui_id") or (self.headers.get("X-TitanKron-UI-Id") or "").strip()
                uorigin = (
                    payload.get("ui_origin")
                    or (self.headers.get("X-TitanKron-UI-Origin") or "").strip()
                    or (self.headers.get("Origin") or "").strip()
                )
                trun = payload.get("test_run_id") or (self.headers.get("X-TitanKron-Test-Run-Id") or "").strip()
                tcase = payload.get("test_case_id") or (self.headers.get("X-TitanKron-Test-Case-Id") or "").strip()
                tintent = payload.get("test_intent") or (self.headers.get("X-TitanKron-Test-Intent") or "").strip()
                if vid:
                    payload["verifier_id"] = vid
                if uid:
                    payload["ui_id"] = uid
                if uorigin:
                    payload["ui_origin"] = uorigin
                if trun:
                    payload["test_run_id"] = trun
                if tcase:
                    payload["test_case_id"] = tcase
                if tintent:
                    payload["test_intent"] = tintent
                if "build_round" not in payload:
                    payload["build_round"] = core._tk_build_round()
                chunk = core._orig_append_log_entry(abs_root, core.LOGS_BRIDGE_DIR, core.BRIDGE_LOG_INDEX, payload)
                session_active = core._tk_forward_bridge_log_sync(payload)
                self._send_json(200, {"ok": True, "chunk": chunk, "session_active": session_active})
                return

            # Framework /assets/<id> and all component API routes -> ServerEngine
            raw_bytes, err = self._read_raw_body()
            if err:
                self._send_json(400, {"ok": False, "error": err})
                return

            transport = self._parse_transport(parsed_url, method, raw_bytes)
            payload = None
            if raw_bytes:
                ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype == "application/json" or ctype.endswith("+json"):
                    try:
                        payload = json.loads(raw_bytes.decode("utf-8"))
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": f"Invalid JSON request body: {exc}"})
                        return
                elif ctype == "":
                    try:
                        payload = json.loads(raw_bytes.decode("utf-8"))
                    except Exception:
                        payload = {}
                elif ctype == "application/x-www-form-urlencoded":
                    form = urllib.parse.parse_qs(raw_bytes.decode("utf-8", errors="replace"), keep_blank_values=True)
                    payload = {k: (v[0] if len(v) == 1 else list(v)) for k, v in form.items()}
                else:
                    payload = {}
            elif method in ("POST", "PUT", "PATCH", "DELETE"):
                payload = {}

            _vid = (self.headers.get("X-TitanKron-Verifier-Id") or "").strip()
            _uid = (self.headers.get("X-TitanKron-UI-Id") or "").strip()
            _uorigin = (
                (self.headers.get("X-TitanKron-UI-Origin") or "").strip()
                or (self.headers.get("Origin") or "").strip()
            )
            _trun = (self.headers.get("X-TitanKron-Test-Run-Id") or "").strip()
            _tcase = (self.headers.get("X-TitanKron-Test-Case-Id") or "").strip()
            _tintent = (self.headers.get("X-TitanKron-Test-Intent") or "").strip()
            core._tk_set_request_verifier(_vid, _uid, _uorigin, _trun, _tcase, _tintent)
            try:
                result = engine.handle_request(norm_path, method, payload=payload, transport=transport)
            finally:
                core._tk_clear_request_verifier()
            self._send_transport_response(result)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_PATCH(self):
            self._dispatch("PATCH")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def do_OPTIONS(self):
            origin = self._tk_matched_origin()
            if not origin:
                self._send_json(403, {"ok": False, "error": "Origin not allowed."})
                return
            self.send_response(204)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

    return ProductHTTPRequestHandler


def create_product_http_server(project_root, host="127.0.0.1", port=0, engine=None):
    """Boot ServerEngine (if not supplied) and bind a stdlib ThreadingHTTPServer around it."""
    eng = engine or ServerEngine(project_root)
    if engine is None:
        eng.boot()
    handler_cls = _build_handler_class(project_root, eng)
    server = http.server.ThreadingHTTPServer((host, int(port)), handler_cls)
    server.engine = eng
    return server


if __name__ == "__main__":
    _host = os.environ.get("HOST", "0.0.0.0")
    _port = int(os.environ.get("PORT", "8000"))
    _srv = create_product_http_server(REPO_ROOT, host=_host, port=_port)
    _pub_url = (os.environ.get("TITANKRON_PUBLIC_URL") or "").strip()
    if not _pub_url and os.environ.get("RAILWAY_PUBLIC_DOMAIN"):
        _pub_url = "https://" + os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
    core._tk_send_deploy_ready_async(
        boot_errors=list(_srv.engine.boot_errors),
        driver_capabilities=test_driver.detect_driver_capabilities(),
        routes_count=len(_srv.engine.routes),
        target_url=_pub_url,
    )
    print(f"Serving standalone product from {REPO_ROOT} on http://{_host}:{_port}", flush=True)
    try:
        _srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        _srv.server_close()
