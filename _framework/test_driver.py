"""_framework/test_driver.py — Staging-only remote Chromium & HTTP driver exported into standalone products (ID-021).

Runs ON the deployed staging product host itself (so TitanKron Platform stays light on 512 MB RAM).
Security:
- Strictly disabled (404) unless `TITANKRON_TEST_DRIVER_ENABLED=1` is explicitly set in the host env.
- Every call requires constant-time Bearer auth matching `TITANKRON_LOG_INGEST_TOKEN`.
- Stdlib only (auto-uses local `playwright` or headless `google-chrome`/`chromium` if installed on the host).
- Zero regex anywhere.
"""

import http.cookiejar
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_PERSONA_LOCK = threading.Lock()
_PERSONA_JARS = {}        # persona_id -> http.cookiejar.CookieJar
_PERSONA_PROFILES = {}    # persona_id -> temp chrome profile dir


def is_driver_enabled():
    val = (os.environ.get("TITANKRON_TEST_DRIVER_ENABLED") or "").strip().lower()
    return val in ("1", "true", "yes")


def _find_chromium_binary():
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _has_playwright():
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except Exception:
        return False


def detect_driver_capabilities():
    chrom = _find_chromium_binary()
    pw = _has_playwright()
    return {
        "http": True,
        "chromium": bool(chrom or pw),
        "playwright": bool(pw),
        "chromium_cli": bool(chrom),
        "test_driver_enabled": is_driver_enabled(),
    }


def _get_persona_jar(persona):
    key = str(persona or "anon").strip()[:64] or "anon"
    with _PERSONA_LOCK:
        jar = _PERSONA_JARS.get(key)
        if jar is None:
            jar = http.cookiejar.CookieJar()
            _PERSONA_JARS[key] = jar
        return jar


def _get_persona_profile(persona):
    key = str(persona or "anon").strip()[:64] or "anon"
    with _PERSONA_LOCK:
        prof = _PERSONA_PROFILES.get(key)
        if prof is None or not os.path.isdir(prof):
            prof = tempfile.mkdtemp(prefix=f"tk_driver_{key}_")
            _PERSONA_PROFILES[key] = prof
        return prof


def reset_personas():
    with _PERSONA_LOCK:
        _PERSONA_JARS.clear()
        for prof in list(_PERSONA_PROFILES.values()):
            shutil.rmtree(prof, ignore_errors=True)
        _PERSONA_PROFILES.clear()


def _resolve_target_url(raw_url, local_base_url):
    clean = str(raw_url or "").strip()
    if not clean:
        return local_base_url.rstrip("/") + "/"
    if clean.startswith("/"):
        return local_base_url.rstrip("/") + clean
    if clean.startswith("http://") or clean.startswith("https://"):
        return clean
    return local_base_url.rstrip("/") + "/" + clean


def _exec_http_call(cmd, local_base_url):
    persona = cmd.get("persona") or "anon"
    method = str(cmd.get("method") or "GET").strip().upper()
    url = _resolve_target_url(cmd.get("url") or cmd.get("path") or "/", local_base_url)
    headers = dict(cmd.get("headers") or {})
    body = cmd.get("body")
    timeout = min(max(float(cmd.get("timeout", 10.0) or 10.0), 1.0), 30.0)

    data_bytes = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            if not any(k.lower() == "content-type" for k in headers):
                headers["Content-Type"] = "application/json"
        else:
            data_bytes = str(body).encode("utf-8")

    jar = _get_persona_jar(persona)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    t0 = time.monotonic()
    status = 0
    resp_headers = {}
    raw_body = b""
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(resp.status)
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            raw_body = resp.read(256 * 1024)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        resp_headers = {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])}
        try:
            raw_body = exc.read(256 * 1024)
        except Exception:
            raw_body = b""
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "status": 0,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    text_body = raw_body.decode("utf-8", errors="replace")
    parsed_json = None
    try:
        parsed_json = json.loads(text_body)
    except Exception:
        parsed_json = None

    return {
        "ok": True,
        "status": status,
        "headers": resp_headers,
        "json": parsed_json,
        "text": text_body[:8192],
        "elapsed_ms": elapsed_ms,
    }


def _exec_chromium_flow(cmd, local_base_url):
    """Run real Chromium actions on the deployed staging host (Playwright if present, else headless Chrome CLI)."""
    persona = cmd.get("persona") or "anon"
    url = _resolve_target_url(cmd.get("url") or cmd.get("path") or "/", local_base_url)
    verifier_id = str(cmd.get("verifier_id") or "").strip()
    steps = list(cmd.get("steps") or [])
    timeout_ms = int(min(max(float(cmd.get("timeout", 15.0) or 15.0), 2.0), 30.0) * 1000)

    if verifier_id and "#__tk_verify=" not in url:
        sep = "&" if "#" in url else "#"
        url = f"{url}{sep}__tk_verify={urllib.parse.quote(verifier_id, safe='')}"

    if _has_playwright():
        from playwright.sync_api import sync_playwright

        console_errors = []
        page_errors = []
        network_errors = []
        step_results = []
        t0 = time.monotonic()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-gpu"])
            try:
                context = browser.new_context()
                page = context.new_page()
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "response",
                    lambda r: network_errors.append({"url": r.url, "status": r.status}) if r.status >= 400 else None,
                )
                extra_headers = dict(cmd.get("headers") or {})
                if extra_headers:
                    page.set_extra_http_headers(extra_headers)
                page.goto(url, wait_until="networkidle", timeout=timeout_ms)
                for idx, st in enumerate(steps):
                    if not isinstance(st, dict):
                        continue
                    op = str(st.get("op") or "").strip().lower()
                    if op == "click":
                        page.locator(str(st["selector"])).first.click(timeout=5000)
                        step_results.append({"step": idx, "op": op, "ok": True})
                    elif op == "fill":
                        page.locator(str(st["selector"])).first.fill(str(st.get("value", "")), timeout=5000)
                        step_results.append({"step": idx, "op": op, "ok": True})
                    elif op == "wait_ms":
                        page.wait_for_timeout(min(int(st.get("ms", 300)), 5000))
                        step_results.append({"step": idx, "op": op, "ok": True})
                    elif op == "bus_emit":
                        res = page.evaluate(
                            "async ([comp, sig, payload]) => {"
                            "  const bus = (window.__TITANKRON_RUNTIME && window.__TITANKRON_RUNTIME.bus) || window.__TITANKRON_BUS__;"
                            "  if (!bus) return {ok: false, error: 'bus_unavailable'};"
                            "  return await bus.emit(comp, sig, payload);"
                            "}",
                            [st.get("component", ""), st.get("signal", ""), st.get("payload") or {}],
                        )
                        step_results.append({"step": idx, "op": op, "ok": True, "result": res})
                    elif op == "goto":
                        page.goto(_resolve_target_url(st.get("url", "/"), local_base_url), wait_until="networkidle", timeout=timeout_ms)
                        step_results.append({"step": idx, "op": op, "ok": True})
                title = page.title()
                final_url = page.url
                body_text = (page.inner_text("body") or "")[:4096]
                has_pill = page.locator("#titankron-verifier-pill").count() > 0
                context.close()
            finally:
                browser.close()
        return {
            "ok": True,
            "engine": "playwright",
            "final_url": final_url,
            "title": title,
            "verifier_pill_active": has_pill,
            "body_text": body_text,
            "step_results": step_results,
            "console_errors": console_errors[:50],
            "page_errors": page_errors[:50],
            "network_errors": network_errors[:50],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    chrom = _find_chromium_binary()
    if not chrom:
        return {"ok": False, "error": "chromium_unavailable", "capabilities": detect_driver_capabilities()}

    prof = _get_persona_profile(persona)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [
                chrom,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                f"--user-data-dir={prof}",
                "--virtual-time-budget=3500",
                "--dump-dom",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        dom = (proc.stdout or "")[:16384]
        return {
            "ok": proc.returncode == 0,
            "engine": "chromium_cli",
            "final_url": url,
            "verifier_pill_active": 'id="titankron-verifier-pill"' in dom,
            "dom_snippet": dom[:4096],
            "stderr": (proc.stderr or "")[:1024],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        return {"ok": False, "engine": "chromium_cli", "error": f"{type(exc).__name__}: {exc}"}


def execute_driver_command(cmd, local_base_url):
    """Dispatch one authenticated remote driver action on the staging host."""
    if not isinstance(cmd, dict):
        return {"ok": False, "error": "Driver command must be a JSON object."}
    action = str(cmd.get("action") or "").strip().lower()
    if action == "capabilities":
        return {"ok": True, "capabilities": detect_driver_capabilities()}
    if action == "reset_personas":
        reset_personas()
        return {"ok": True, "reset": True}
    if action == "http_call":
        return _exec_http_call(cmd, local_base_url)
    if action in ("chromium_visit", "chromium_flow"):
        return _exec_chromium_flow(cmd, local_base_url)
    return {"ok": False, "error": f"Unsupported driver action '{action}'."}
