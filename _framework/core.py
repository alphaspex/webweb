"""core.py — Python factory foundation (§7.1). Serves ALL builders.

Centralizes: IO (real filesystem) · read_json/write_json · now() · marker helpers
for BOTH comment styles ("//" for generated frontend .js, "#" for generated
backend .py) · the trivial JS named-wrapper generator · flush_testament
(history + index) · project-relative path constants · LOG_CHUNK_SIZE ·
log-chunk rotation helpers.

Laws honored here: NO REGEX (plain string operations only), no source scanning,
no JavaScript execution. Path constants are project-RELATIVE names resolved
under a project root (approved interface I-2, docs/INTEGRATION_INTERFACES.md).
"""

import contextlib
import contextvars
import copy
import json
import logging
import os
import tempfile
import threading
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# Load-once guard (§4: "core loads once (guard)").
# ---------------------------------------------------------------------------
if globals().get("CORE_LOADED"):
    raise RuntimeError("server_framework/core.py was loaded twice; it must load exactly once.")
CORE_LOADED = True

LOG_CHUNK_SIZE = 1000

# ---------------------------------------------------------------------------
# Project-relative path constants (§2). Resolve with project_path(root, ...).
# ---------------------------------------------------------------------------
PAGES_DIR = "pages"
SHARED_PAGE = "shared"
SERVER_DIR = "server"
ASSETS_DIR = "assets"
ASSETS_SHARED_DIR = "assets/shared"
ASSETS_PENDING_DIR = "assets/pending"
ASSETS_SUB_ROUND = "assets/sub_round.json"
ASSETS_LAST_REPORT = "assets/last_report.json"
OFFICE_UPLOADS_DIR = "office_uploads"
LOGS_BRIDGE_DIR = "logs/bridge"
LOGS_SERVER_BRIDGE_DIR = "logs/server_bridge"

REGISTRY = "registry.json"
GRAPH = "graph.json"
SERVER_GRAPH = "server_graph.json"
PLACEMENT_GRAPH = "placement_graph.json"
IMPORTS = "imports.json"
ASSETS_MANIFEST = "assets.json"
ASSET_TESTAMENT = "asset_testament.json"
TESTAMENT_INDEX = "testament_index.json"
BRIDGE_LOG_INDEX = "bridge_log_index.json"
SERVER_BRIDGE_LOG_INDEX = "server_bridge_log_index.json"
INFRA_TESTAMENT = "infra_testament.json"
INFRA_SUB_ROUND = "infra_sub_round.json"
INFRA_LAST_REPORT = "infra_last_report.json"
PRODUCT_MANIFEST = "product_manifest.json"
CLIENT_REQUIREMENTS = "client_requirements.json"
GUIDE_MD = "GUIDE.md"

# Per-component file names (inside the component folder).
SHAPE_TESTAMENT = "shape_testament.json"
ACTIONS_TESTAMENT = "actions_testament.json"
BRIDGE_TESTAMENT = "bridge_testament.json"
PLACEMENT_TESTAMENT = "placement_testament.json"
LOGIC_TESTAMENT = "logic_testament.json"
MINI_ROUND = "mini_round.json"
SUB_ROUND = "sub_round.json"
LAST_REPORT = "last_report.json"

# Component source suffixes (§7.5 InfraBuilder block list).
COMPONENT_SOURCE_SUFFIXES = ("_logic.py", "_shape.js", "_action.js", "_bridge.js", "_bridge.py")

# The 13 framework files, blocked by exact name in InfraBuilder (§7.5, §18.1).
FRAMEWORK_FILE_NAMES = (
    "shape_builder.py", "action_builder.py", "bridge_builder.py", "placement_builder.py",
    "core.js", "engine.js", "bus.js",
    "core.py", "logic_builder.py", "server_bridge_builder.py", "server_engine.py",
    "infra_builder.py", "asset_builder.py",
)

# ---------------------------------------------------------------------------
# IO helpers (real filesystem).
# ---------------------------------------------------------------------------
_io_lock = threading.RLock()


def project_path(root, *parts):
    """Join a project-relative constant under a project root (forward-slash constants)."""
    pieces = [root]
    for part in parts:
        for segment in str(part).split("/"):
            if segment != "":
                pieces.append(segment)
    return os.path.join(*pieces)


def relative_to_root(root, path):
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    return rel.replace(os.sep, "/")


def is_inside(root, path):
    """True when `path` resolves inside `root` (commonpath confinement, symlink-aware)."""
    real_root = os.path.realpath(root)
    real_path = os.path.realpath(path)
    try:
        return os.path.commonpath([real_root, real_path]) == real_root
    except ValueError:
        return False


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def exists(path):
    return os.path.exists(path)


def read_text(path, default=None):
    if not os.path.exists(path):
        if default is not None:
            return default
        raise FileNotFoundError(f"File not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def write_text(path, text):
    """Atomic text write (temp file + os.replace) so readers never see half a file."""
    directory = os.path.dirname(path) or "."
    ensure_dir(directory)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def write_bytes(path, data):
    directory = os.path.dirname(path) or "."
    ensure_dir(directory)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def remove_file(path):
    if os.path.exists(path):
        os.remove(path)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    if text.strip() == "":
        return default
    return json.loads(text)


def write_json(path, data):
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Function markers (§5). Plain string search only. A marker is a WHOLE line:
#   "// >>> name" / "// <<< name"   (generated frontend .js)
#   "# >>> name"  / "# <<< name"    (generated backend .py)
# ---------------------------------------------------------------------------
JS = "//"
PY = "#"
START_TOKEN = ">>>"
END_TOKEN = "<<<"


def start_marker(name, style):
    return f"{style} {START_TOKEN} {name}"


def end_marker(name, style):
    return f"{style} {END_TOKEN} {name}"


def _marker_name(line, style, token):
    prefix = f"{style} {token} "
    stripped = line.rstrip("\r\n").rstrip()
    if stripped.startswith(prefix):
        name = stripped[len(prefix):].strip()
        if name != "" and " " not in name:
            return name
    return None


def _split_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def read_blocks(text, style):
    """Split a marked file → ordered list of (name, source). Source = text between markers."""
    blocks = []
    current = None
    buffer = []
    for line in _split_lines(text):
        if current is None:
            name = _marker_name(line, style, START_TOKEN)
            if name is not None:
                current = name
                buffer = []
            continue
        if _marker_name(line, style, END_TOKEN) == current:
            blocks.append((current, "\n".join(buffer)))
            current = None
            buffer = []
            continue
        buffer.append(line)
    if current is not None:
        raise ValueError(
            f"Marked file is corrupt: block '{current}' has a start marker but no end marker "
            f"'{end_marker(current, style)}'."
        )
    return blocks


def read_functions(text, style):
    """→ {name: source} (§5 'read')."""
    return {name: source for name, source in read_blocks(text, style)}


def header_lines(text, style):
    """Lines before the first start marker (e.g. backend import lines)."""
    lines = []
    for line in _split_lines(text):
        if _marker_name(line, style, START_TOKEN) is not None:
            break
        lines.append(line)
    return lines


def make_block(name, source, style):
    return f"{start_marker(name, style)}\n{source}\n{end_marker(name, style)}"


def add_block(text, name, source, style):
    """§5 'add' → append a new marked block."""
    if name in read_functions(text, style):
        raise ValueError(f"Function '{name}' already exists; edit it instead of adding it again.")
    block = make_block(name, source, style)
    if text.strip() == "":
        return block + "\n"
    return text.rstrip("\n") + "\n\n" + block + "\n"


def _block_span(lines, name, style):
    start = None
    for index, line in enumerate(lines):
        if start is None and _marker_name(line, style, START_TOKEN) == name:
            start = index
        elif start is not None and _marker_name(line, style, END_TOKEN) == name:
            return start, index
    return None


def replace_block(text, name, source, style):
    """§5 'edit' → find >>> name … <<< name and replace the block between."""
    lines = _split_lines(text)
    span = _block_span(lines, name, style)
    if span is None:
        raise ValueError(f"Function '{name}' not found in the marked file.")
    start, end = span
    new_lines = lines[: start + 1] + _split_lines(source) + lines[end:]
    return "\n".join(new_lines)


def delete_block(text, name, style):
    """§5 'delete' → remove the whole marked block, markers included."""
    lines = _split_lines(text)
    span = _block_span(lines, name, style)
    if span is None:
        raise ValueError(f"Function '{name}' not found in the marked file.")
    start, end = span
    remaining = lines[:start] + lines[end + 1:]
    # Collapse the blank line left behind between blocks.
    if start < len(remaining) and start > 0 and remaining[start].strip() == "" and remaining[start - 1].strip() == "":
        remaining.pop(start)
    return "\n".join(remaining)


def compose_file(header, blocks, style):
    """Write a whole marked file from header lines + ordered (name, source) blocks."""
    parts = []
    header_text = "\n".join(header).strip("\n")
    if header_text != "":
        parts.append(header_text)
    for name, source in blocks:
        parts.append(make_block(name, source, style))
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"


# ---------------------------------------------------------------------------
# Trivial JS named wrapper (§5). The agent's function expression is embedded
# verbatim; no dissection, no parameter/body slicing; ctx passed positionally.
# ---------------------------------------------------------------------------
JS_WRAPPER_OPEN = "function {name}(ctx) {{ return ("
JS_WRAPPER_CLOSE = ")(ctx); }"


def wrap_js(name, agent_code):
    return JS_WRAPPER_OPEN.format(name=name) + "\n" + agent_code.strip("\n") + "\n" + JS_WRAPPER_CLOSE


def unwrap_js(name, wrapped):
    """Return the agent's verbatim code from a wrapper this module generated (prefix/suffix only)."""
    opening = JS_WRAPPER_OPEN.format(name=name) + "\n"
    closing = "\n" + JS_WRAPPER_CLOSE
    if wrapped.startswith(opening) and wrapped.endswith(closing):
        return wrapped[len(opening): len(wrapped) - len(closing)]
    return wrapped


# ---------------------------------------------------------------------------
# Testaments (§4, §18.1). Entries are buffered by builders and flushed ONLY
# after a successful save; the flush is the final commit of the save.
# ---------------------------------------------------------------------------
def read_testament(path):
    data = read_json(path, default=[])
    if not isinstance(data, list):
        raise ValueError(f"Testament {path} is not a JSON list.")
    return data


def flush_testament(project_root, testament_path, entries):
    """Append buffered entries to a testament, then update testament_index.json."""
    if not entries:
        return
    with _io_lock:
        history = read_testament(testament_path)
        history.extend(entries)
        write_json(testament_path, history)
        index_path = project_path(project_root, TESTAMENT_INDEX)
        index = read_json(index_path, default={}) or {}
        last = history[-1]
        index[relative_to_root(project_root, testament_path)] = {
            "entryCount": len(history),
            "latestTimestamp": last.get("timestamp"),
            "latestComment": last.get("comment"),
        }
        write_json(index_path, index)


def require_comment(comment, operation):
    if not isinstance(comment, str) or comment.strip() == "":
        raise BuilderError(
            f"{operation} rejected: a testament comment is mandatory. "
            f"Pass a non-empty comment explaining why you are making this change."
        )
    return comment.strip()


def function_metadata(history, name):
    """comment = latest comment for that function; version = create/edit count since last remake."""
    comment = None
    version = 0
    for entry in history:
        if entry.get("action") == "remake":
            version = 0
            comment = None
            continue
        if entry.get("function") != name:
            continue
        if entry.get("action") in ("create", "edit"):
            version += 1
            comment = entry.get("comment")
        elif entry.get("action") == "delete":
            version = 0
            comment = entry.get("comment")
    return {"name": name, "version": version, "comment": comment}


def latest_declarations(history, name):
    """Declarations recorded with the latest create/edit of `name` since the last remake."""
    found = None
    for entry in history:
        if entry.get("action") == "remake":
            found = None
            continue
        if entry.get("function") == name and entry.get("action") in ("create", "edit"):
            found = entry.get("declarations")
        if entry.get("function") == name and entry.get("action") == "delete":
            found = None
    return found


class BuilderError(Exception):
    """Plain-English builder rejection: states what failed and how to fix it (§18.1)."""


# ---------------------------------------------------------------------------
# Log chunk rotation (§4: by ENTRY COUNT ONLY; a chunk closes at exactly 1000).
# Used by ServerEngine and by the server-side sink for Bus entries (C-3, provisional).
# ---------------------------------------------------------------------------
_log_locks = {}
_log_locks_guard = threading.Lock()


def _lock_for(path):
    with _log_locks_guard:
        if path not in _log_locks:
            _log_locks[path] = threading.Lock()
        return _log_locks[path]


def chunk_name(number):
    return str(number).zfill(4) + ".json"


def append_log_entry(project_root, log_dir_rel, index_rel, entry):
    """Append one entry to the active chunk; rotate at LOG_CHUNK_SIZE; update the index."""
    index_path = project_path(project_root, index_rel)
    with _lock_for(os.path.abspath(index_path)):
        index = read_json(index_path, default=None) or {"active": None, "chunks": {}}
        active = index.get("active")
        if active is None or index["chunks"].get(active, {}).get("count", 0) >= LOG_CHUNK_SIZE:
            number = len(index["chunks"]) + 1
            active = log_dir_rel.rstrip("/") + "/" + chunk_name(number)
            index["chunks"][active] = {"count": 0, "first": None, "last": None}
            index["active"] = active
        chunk_path = project_path(project_root, active)
        entries = read_json(chunk_path, default=[]) or []
        stamped = dict(entry)
        stamped.setdefault("timestamp", now())
        entries.append(stamped)
        write_json(chunk_path, entries)
        meta = index["chunks"][active]
        meta["count"] = len(entries)
        if meta["first"] is None:
            meta["first"] = stamped["timestamp"]
        meta["last"] = stamped["timestamp"]
        write_json(index_path, index)
        return active


# ---------------------------------------------------------------------------
# Shared validation helpers (plain string rules, zero regex).
# ---------------------------------------------------------------------------
def normalize_url_path(url):
    """Root-relative path normalization with plain string rules (§4, §14)."""
    if not isinstance(url, str):
        return None
    text = url.strip()
    if not text.startswith("/"):
        return None
    for separator in ("?", "#"):
        if separator in text:
            text = text.split(separator, 1)[0]
    segments = [segment for segment in text.split("/") if segment != ""]
    return "/" + "/".join(segments)


def is_identifier(name):
    return isinstance(name, str) and name.isidentifier()


def json_safe(value):
    """True when `value` serializes to JSON (declarations must be recordable)."""
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


# Valid backend contract type names (§7.4, extended transparently in ID-022 with 'any' and optional '?' suffix).
VALID_TYPE_NAMES = ("string", "int", "float", "boolean", "bool", "list", "dict", "any")


def is_optional_type_spec(spec):
    """True when a contract type spec ends with '?' (key may be omitted or None)."""
    return isinstance(spec, str) and len(spec) > 1 and spec.endswith("?")


def base_type_spec(spec):
    """Strip a single trailing '?' from a type spec; return None for non-strings."""
    if not isinstance(spec, str):
        return None
    return spec[:-1] if spec.endswith("?") else spec


def is_valid_type_spec(spec):
    """True when spec is a valid base type name, optionally suffixed with a single '?'."""
    base = base_type_spec(spec)
    return base in VALID_TYPE_NAMES


def check_contract_type(value, spec):
    """Strict contract type check with opt-in '?' (nullable) and 'any' (zero regex).

    Base types remain 100% strict: bool MUST NOT pass as int or float (§7.4).
    """
    if not isinstance(spec, str):
        return False
    optional = is_optional_type_spec(spec)
    expected = spec[:-1] if optional else spec
    if optional and value is None:
        return True
    if expected == "any":
        return True
    if expected == "string":
        return isinstance(value, str)
    if expected == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "float":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected in ("boolean", "bool"):
        return isinstance(value, bool)
    if expected == "list":
        return isinstance(value, list)
    if expected == "dict":
        return isinstance(value, dict)
    return False


def match_route_path(pattern, actual_path):
    """Match a declared route path pattern against an actual path (plain string ops, zero regex).

    Supports:
    - exact static paths (e.g. '/api/items')
    - named single-segment parameters (':id', e.g. '/api/items/:id')
    - trailing wildcard segment ('*rest', e.g. '/files/*path')
    Returns a dict of matched parameter values on match, or None on mismatch.
    """
    norm_pat = normalize_url_path(pattern)
    norm_act = normalize_url_path(actual_path)
    if norm_pat is None or norm_act is None:
        return None
    if ":" not in norm_pat and "*" not in norm_pat:
        return {} if norm_pat == norm_act else None

    pat_segs = [s for s in norm_pat.split("/") if s != ""]
    act_segs = [s for s in norm_act.split("/") if s != ""]
    params = {}

    for idx, pseg in enumerate(pat_segs):
        if pseg.startswith("*"):
            if idx != len(pat_segs) - 1:
                return None
            name = pseg[1:] or "wildcard"
            params[name] = "/".join(act_segs[idx:])
            return params
        if idx >= len(act_segs):
            return None
        if pseg.startswith(":"):
            name = pseg[1:]
            if not name:
                return None
            params[name] = act_segs[idx]
        elif pseg != act_segs[idx]:
            return None

    if len(act_segs) != len(pat_segs):
        return None
    return params


def route_pattern_param_names(pattern):
    """Return ordered list of ':name' and '*name' parameter names in a route pattern."""
    norm = normalize_url_path(pattern)
    if norm is None:
        return []
    names = []
    for seg in norm.split("/"):
        if seg.startswith(":") and len(seg) > 1:
            names.append(seg[1:])
        elif seg.startswith("*"):
            names.append(seg[1:] or "wildcard")
    return names


def derive_frontend_context(file_path, expected_suffix):
    """Derive (project_root, page, component, comp_dir, abs_path) from a frontend component path.

    Expected layout (§2): <project_root>/pages/<page>/<component>/<component><expected_suffix>
    Approved interface I-2 (docs/INTEGRATION_INTERFACES.md).
    """
    abs_path = os.path.abspath(file_path)
    filename = os.path.basename(abs_path)
    if not filename.endswith(expected_suffix):
        raise BuilderError(
            f"Invalid component file path '{file_path}': file name must end with '{expected_suffix}'."
        )
    comp_dir = os.path.dirname(abs_path)
    component = os.path.basename(comp_dir)
    if filename != component + expected_suffix:
        raise BuilderError(
            f"Invalid component file path '{file_path}': file name '{filename}' must match "
            f"its folder name '{component}' ('{component}{expected_suffix}')."
        )
    page_dir = os.path.dirname(comp_dir)
    page = os.path.basename(page_dir)
    pages_dir = os.path.dirname(page_dir)
    if os.path.basename(pages_dir) != PAGES_DIR:
        raise BuilderError(
            f"Invalid frontend component path '{file_path}': expected layout "
            f"'<project_root>/pages/<page>/<component>/<component>{expected_suffix}' "
            f"(no 'components/' subfolder)."
        )
    project_root = os.path.dirname(pages_dir)
    if not component or not page or not project_root:
        raise BuilderError(f"Could not resolve project root from '{file_path}'.")
    return project_root, page, component, comp_dir, abs_path


def derive_backend_context(file_path, expected_suffix):
    """Derive (project_root, component, comp_dir, abs_path) from a backend component path.

    Expected layout (§2): <project_root>/server/<component>/<component><expected_suffix>
    Approved interface I-2 (docs/INTEGRATION_INTERFACES.md).
    """
    abs_path = os.path.abspath(file_path)
    filename = os.path.basename(abs_path)
    if not filename.endswith(expected_suffix):
        raise BuilderError(
            f"Invalid backend component file path '{file_path}': file name must end with '{expected_suffix}'."
        )
    comp_dir = os.path.dirname(abs_path)
    component = os.path.basename(comp_dir)
    if filename != component + expected_suffix:
        raise BuilderError(
            f"Invalid backend component file path '{file_path}': file name '{filename}' must match "
            f"its folder name '{component}' ('{component}{expected_suffix}')."
        )
    server_dir = os.path.dirname(comp_dir)
    if os.path.basename(server_dir) != SERVER_DIR:
        raise BuilderError(
            f"Invalid backend component path '{file_path}': expected layout "
            f"'<project_root>/server/<component>/<component>{expected_suffix}'."
        )
    project_root = os.path.dirname(server_dir)
    if not component or not project_root:
        raise BuilderError(f"Could not resolve project root from '{file_path}'.")
    return project_root, component, comp_dir, abs_path


# §7.1 camelCase aliases
readJson = read_json
writeJson = write_json
flushTestament = flush_testament


# ---------------------------------------------------------------------------
# Approved Integration Interface I-7 (docs/INTEGRATION_INTERFACES.md):
# Context-scoped optional Factory Observer (default None = unchanged behavior).
# Payloads are read-only deep copies; observer exceptions are caught & logged.
# ---------------------------------------------------------------------------
_OBSERVER_LOG = logging.getLogger("titankron.factory_observer")
_FACTORY_OBSERVER = contextvars.ContextVar("titankron_factory_observer", default=None)


def get_factory_observer():
    return _FACTORY_OBSERVER.get()


@contextlib.contextmanager
def use_factory_observer(observer):
    token = _FACTORY_OBSERVER.set(observer)
    try:
        yield observer
    finally:
        _FACTORY_OBSERVER.reset(token)


def emit_factory_event(event_name, payload):
    observer = _FACTORY_OBSERVER.get()
    if observer is None:
        return
    try:
        observer(event_name, copy.deepcopy(payload))
    except Exception as exc:
        _OBSERVER_LOG.warning("Factory observer raised on '%s' (ignored): %s", event_name, exc)


def bind_context(fn, *args, **kwargs):
    """Copy current contextvars so worker threads inherit the project's observer (I-7)."""
    ctx = contextvars.copy_context()
    return lambda: ctx.run(fn, *args, **kwargs)




# ---------------------------------------------------------------------------
# Standalone deployed verifier log forwarder -> TitanKron Platform Block 4
# Non-secret ingest URL & build_round are pre-wired; secret token from env.
# Request events require active verifier_id; boot errors & deploy-ready pass through.
# ---------------------------------------------------------------------------
import queue as _tk_queue
import urllib.request as _tk_urlreq
_TK_DEFAULT_LOG_INGEST_URL = 'https://titankron-platform-production.up.railway.app/api/projects/1055d2dd-47aa-444d-a45f-4c63cb9a882e/runtime-logs'
_TK_DEFAULT_BUILD_ROUND = 2
_TK_BOOT_PASSTHROUGH_EVENTS = frozenset(("boot_error", "boot_contract_mismatch"))
_tk_log_q = _tk_queue.Queue(maxsize=256)
_tk_worker_started = False
_tk_worker_lock = threading.Lock()
_tk_req_ctx = threading.local()

def _tk_build_round():
    raw = (os.environ.get("TITANKRON_BUILD_ROUND") or "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass
    return _TK_DEFAULT_BUILD_ROUND

def _tk_set_request_verifier(verifier_id, ui_id="", ui_origin="", test_run_id="", test_case_id="", test_intent=""):
    _tk_req_ctx.verifier_id = (verifier_id or "").strip()
    _tk_req_ctx.ui_id = (ui_id or "").strip()
    _tk_req_ctx.ui_origin = (ui_origin or "").strip()
    _tk_req_ctx.test_run_id = (test_run_id or "").strip()
    _tk_req_ctx.test_case_id = (test_case_id or "").strip()
    _tk_req_ctx.test_intent = (test_intent or "").strip()

def _tk_clear_request_verifier():
    _tk_req_ctx.verifier_id = ""
    _tk_req_ctx.ui_id = ""
    _tk_req_ctx.ui_origin = ""
    _tk_req_ctx.test_run_id = ""
    _tk_req_ctx.test_case_id = ""
    _tk_req_ctx.test_intent = ""

def _tk_resolve_ingest_target():
    token = (os.environ.get("TITANKRON_LOG_INGEST_TOKEN") or "").strip()
    url = (os.environ.get("TITANKRON_LOG_INGEST_URL") or _TK_DEFAULT_LOG_INGEST_URL).strip()
    return url, token

def _tk_post_json(url, token, body_obj, timeout=2.5):
    body_bytes = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")
    req = _tk_urlreq.Request(
        url,
        data=body_bytes,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
        method="POST",
    )
    with _tk_urlreq.urlopen(req, timeout=timeout) as _resp:
        raw = _resp.read(4096)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

def _tk_send_deploy_ready_async(boot_errors=None, driver_capabilities=None, routes_count=0, target_url=""):
    url, token = _tk_resolve_ingest_target()
    if not token or not url:
        return
    beacon_url = url.rstrip("/") + "/deploy-ready"
    payload = {
        "build_round": _tk_build_round(),
        "target_url": (target_url or "").strip(),
        "boot_errors": list(boot_errors or []),
        "driver_capabilities": dict(driver_capabilities or {}),
        "routes_count": int(routes_count or 0),
    }
    def _send():
        try:
            _tk_post_json(beacon_url, token, payload, timeout=5.0)
        except Exception:
            pass
    threading.Thread(target=_send, name="tk-deploy-ready", daemon=True).start()

def _tk_log_worker():
    while True:
        item = _tk_log_q.get()
        try:
            url, token, body_obj = item
            _tk_post_json(url, token, body_obj, timeout=3.0)
        except Exception:
            pass
        finally:
            _tk_log_q.task_done()

def _tk_enqueue_runtime_log(source, entry):
    global _tk_worker_started
    if not isinstance(entry, dict):
        return
    is_boot_event = (source == "server_bridge" and str(entry.get("event") or "").strip() in _TK_BOOT_PASSTHROUGH_EVENTS)
    if not entry.get("verifier_id") and not is_boot_event:
        return
    url, token = _tk_resolve_ingest_target()
    if not token or not url:
        return
    if not _tk_worker_started:
        with _tk_worker_lock:
            if not _tk_worker_started:
                t = threading.Thread(target=_tk_log_worker, name="tk-log-fwd", daemon=True)
                t.start()
                _tk_worker_started = True
    try:
        _tk_log_q.put_nowait((url, token, {"source": source, "entry": entry}))
    except Exception:
        pass

def _tk_forward_bridge_log_sync(entry):
    if not isinstance(entry, dict) or not entry.get("verifier_id"):
        return False
    url, token = _tk_resolve_ingest_target()
    if not token or not url:
        return True
    try:
        res = _tk_post_json(url, token, {"source": "bridge", "entry": entry}, timeout=2.5)
        if isinstance(res, dict) and "session_active" in res:
            return bool(res["session_active"])
    except Exception:
        pass
    return True

def _tk_forward_stop(verifier_id):
    vid = (verifier_id or "").strip()
    url, token = _tk_resolve_ingest_target()
    if not vid or not token or not url:
        return
    stop_url = url.rstrip("/") + "/stop"
    try:
        _tk_post_json(stop_url, token, {"verifier_id": vid}, timeout=2.5)
    except Exception:
        pass

_orig_append_log_entry = append_log_entry

def append_log_entry(project_root, log_dir_rel, index_rel, entry):
    enriched = dict(entry) if isinstance(entry, dict) else entry
    if index_rel == SERVER_BRIDGE_LOG_INDEX and isinstance(enriched, dict):
        vid = getattr(_tk_req_ctx, "verifier_id", "")
        uid = getattr(_tk_req_ctx, "ui_id", "")
        uorigin = getattr(_tk_req_ctx, "ui_origin", "")
        trun = getattr(_tk_req_ctx, "test_run_id", "")
        tcase = getattr(_tk_req_ctx, "test_case_id", "")
        tintent = getattr(_tk_req_ctx, "test_intent", "")
        if vid and not enriched.get("verifier_id"):
            enriched["verifier_id"] = vid
        if uid and not enriched.get("ui_id"):
            enriched["ui_id"] = uid
        if uorigin and not enriched.get("ui_origin"):
            enriched["ui_origin"] = uorigin
        if trun and not enriched.get("test_run_id"):
            enriched["test_run_id"] = trun
        if tcase and not enriched.get("test_case_id"):
            enriched["test_case_id"] = tcase
        if tintent and not enriched.get("test_intent"):
            enriched["test_intent"] = tintent
        if "build_round" not in enriched:
            enriched["build_round"] = _tk_build_round()
    chunk_rel = _orig_append_log_entry(project_root, log_dir_rel, index_rel, enriched)
    if index_rel == BRIDGE_LOG_INDEX:
        _tk_enqueue_runtime_log("bridge", enriched)
    elif index_rel == SERVER_BRIDGE_LOG_INDEX:
        _tk_enqueue_runtime_log("server_bridge", enriched)
    return chunk_rel
