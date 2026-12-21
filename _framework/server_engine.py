"""ServerEngine (§7.4) — Python backend runtime + request verifier + static /assets/<id>.

Stdlib only. Transport-agnostic. Uses core.py. Zero regex. No AGENT_GUIDE.
The ONLY backend logger: writes logs/server_bridge/NNNN.json, rotates at 1000,
updates server_bridge_log_index.json.

Per approved decision G-02 (docs/INTEGRATION_INTERFACES.md), ServerEngine
executes declare_contract(ctx) and declare_bridge(ctx) at boot and checks for
mismatches against server_graph.json (logging mismatches loudly).

NOTE on production security (Phase 12): ServerEngine runs generated Python
modules in-process for testing/isolated runtimes. Customer-generated Python is
NOT executed in the shared production Platform process until an approved
execution sandbox exists.
"""

import asyncio
import concurrent.futures
import copy
import csv
import importlib.util
import inspect
import io
import json
import mimetypes
import os
import traceback
import uuid

try:
    try:
        from server_framework import core
    except ImportError:
        import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load ServerEngine: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError(
        "Cannot load ServerEngine: server_framework/core.py has not finished loading."
    )

TEXT_ASSET_TYPES = frozenset(("json", "csv", "txt"))


class _ContractCtx:
    """Runtime ctx passed to declare_contract(ctx) in <component>_logic.py."""

    def __init__(self):
        self.inputs_schema = {}
        self.outputs_schema = {}
        self.libraries = []
        self.data_assets = []

    def inputs(self, schema):
        if not isinstance(schema, dict):
            raise ValueError("ctx.inputs(schema) expects a dict.")
        if "_assets" in schema:
            raise ValueError("'_assets' is reserved by ServerEngine and cannot be in ctx.inputs.")
        self.inputs_schema = dict(schema)

    def outputs(self, schema):
        if not isinstance(schema, dict):
            raise ValueError("ctx.outputs(schema) expects a dict.")
        self.outputs_schema = dict(schema)

    def uses(self, lib):
        if not isinstance(lib, str) or lib.strip() == "":
            raise ValueError("ctx.uses(lib) expects a non-empty library name.")
        if lib.strip() not in self.libraries:
            self.libraries.append(lib.strip())

    def data(self, asset_id):
        if not isinstance(asset_id, str) or asset_id.strip() == "":
            raise ValueError("ctx.data(id) expects a non-empty asset ID.")
        if asset_id.strip() not in self.data_assets:
            self.data_assets.append(asset_id.strip())


class _BridgeCtx:
    """Runtime ctx passed to declare_bridge(ctx) in <component>_bridge.py."""

    def __init__(self, module_dict):
        self._module_dict = module_dict
        self.routes = []
        self.feeds_target = None
        self.rules = []

    def route(self, path, method, route_id):
        norm = core.normalize_url_path(path)
        if norm is None:
            raise ValueError(f"ctx.route path '{path}' must be a root-relative path starting with '/'.")
        if not isinstance(method, str) or method.strip() == "":
            raise ValueError("ctx.route requires a non-empty HTTP method.")
        if not isinstance(route_id, str) or route_id.strip() == "":
            raise ValueError("ctx.route requires a non-empty route_id.")
        self.routes.append({
            "path": norm,
            "method": method.strip().upper(),
            "route_id": route_id.strip(),
        })

    def feeds(self, logic_component):
        if not isinstance(logic_component, str) or logic_component.strip() == "":
            raise ValueError("ctx.feeds requires a non-empty logic component name.")
        self.feeds_target = logic_component.strip()

    def validate(self, rule):
        self.rules.append(rule)

    def ref(self, fn_name):
        fn = self._module_dict.get(fn_name)
        if not callable(fn):
            raise ValueError(f"ctx.ref('{fn_name}'): function not found in this bridge file.")
        return fn


def _check_type(value, expected_type):
    """§7.4 + ID-022 type check: strict base types (bool != int/float) + opt-in '?' / 'any'."""
    return core.check_contract_type(value, expected_type)


def _validate_dict_against_schema(data, schema, label):
    if not isinstance(data, dict):
        return f"{label} must be a dict, got {type(data).__name__}."
    if label == "inputs" and "_assets" in data:
        return "Client payload must never include reserved key '_assets'."
    required_keys = {k for k, t in schema.items() if not core.is_optional_type_spec(t)}
    allowed_keys = set(schema.keys())
    actual_keys = set(data.keys())
    missing = sorted(required_keys - actual_keys)
    extra = sorted(actual_keys - allowed_keys)
    if missing or extra:
        return f"{label} key mismatch (missing={missing}, extra={extra})."
    for key, expected_type in schema.items():
        if key not in data:
            continue
        val = data[key]
        if not _check_type(val, expected_type):
            return (
                f"{label}['{key}'] failed type check: expected {expected_type}, "
                f"got {type(val).__name__}."
            )
    return None


def _accepts_transport_arg(handle_fn):
    """True if handle_fn accepts a 2nd positional argument (transport) or *args."""
    try:
        sig = inspect.signature(handle_fn)
    except (TypeError, ValueError):
        return False
    positional = 0
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return True
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 2


def _run_awaitable_sync(coro):
    """Run an awaitable synchronously, safely handling already-running event loops."""
    try:
        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False
    if not in_loop:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _apply_rule(rule, inputs):
    """Apply a bridge-declared validation rule (callable or declarative dict, zero regex)."""
    if callable(rule):
        res = rule(copy.deepcopy(inputs))
        if isinstance(res, tuple) and len(res) == 2:
            ok, reason = res
            return bool(ok), (None if ok else str(reason))
        if isinstance(res, bool):
            return res, (None if res else "Bridge validation rule returned False.")
        return False, f"Bridge validation callable returned invalid result: {res!r}."

    if isinstance(rule, dict):
        field = rule.get("field")
        if field is not None and field not in inputs:
            return False, f"Validation rule failed: missing field '{field}'."
        val = inputs.get(field) if field is not None else inputs
        if rule.get("not_empty") is True:
            if val is None or val == "" or val == [] or val == {}:
                return False, f"Validation rule failed: '{field}' must not be empty."
        if "min" in rule and isinstance(val, (int, float)) and not isinstance(val, bool):
            if val < rule["min"]:
                return False, f"Validation rule failed: '{field}' ({val}) < min ({rule['min']})."
        if "max" in rule and isinstance(val, (int, float)) and not isinstance(val, bool):
            if val > rule["max"]:
                return False, f"Validation rule failed: '{field}' ({val}) > max ({rule['max']})."
        if "min_length" in rule and hasattr(val, "__len__"):
            if len(val) < rule["min_length"]:
                return False, f"Validation rule failed: len('{field}') < {rule['min_length']}."
        if "max_length" in rule and hasattr(val, "__len__"):
            if len(val) > rule["max_length"]:
                return False, f"Validation rule failed: len('{field}') > {rule['max_length']}."
        if "one_of" in rule and isinstance(rule["one_of"], list):
            if val not in rule["one_of"]:
                return False, f"Validation rule failed: '{field}' must be one of {rule['one_of']}."
        return True, None

    return False, f"Unsupported validation rule object: {rule!r}."


def _load_python_module(file_path, tag):
    module_name = f"_titankron_runtime_{tag}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not create module spec for '{file_path}'.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ServerEngine:
    def __init__(self, project_root):
        if not project_root:
            raise ValueError("ServerEngine requires a project_root path.")
        self.project_root = os.path.abspath(project_root)
        self.routes = {}   # (normalized_path, METHOD) -> route descriptor
        self.logic_modules = {}
        self.boot_errors = []

    def _log(self, entry):
        core.append_log_entry(
            self.project_root,
            core.LOGS_SERVER_BRIDGE_DIR,
            core.SERVER_BRIDGE_LOG_INDEX,
            entry,
        )

    def boot(self):
        """Scan server/ -> load logic contracts + bridge routes -> build route table (§7.4)."""
        self.routes = {}
        self.logic_modules = {}
        self.boot_errors = []

        server_dir = core.project_path(self.project_root, core.SERVER_DIR)
        server_graph = core.read_json(core.project_path(self.project_root, core.SERVER_GRAPH), default={}) or {}

        if not os.path.isdir(server_dir):
            return self.routes

        components = sorted(
            name for name in os.listdir(server_dir)
            if os.path.isdir(os.path.join(server_dir, name))
        )

        # Pass 1: load all logic modules first so bridges can feed any component's logic.
        for comp in components:
            logic_path = os.path.join(server_dir, comp, f"{comp}_logic.py")
            if not os.path.isfile(logic_path):
                continue
            try:
                mod = _load_python_module(logic_path, f"logic_{comp}")
                declare_fn = getattr(mod, "declare_contract", None)
                handle_fn = getattr(mod, "handle", None)
                if not callable(declare_fn) or not callable(handle_fn):
                    raise RuntimeError(f"'{comp}_logic.py' must define declare_contract and handle.")
                ctx = _ContractCtx()
                declare_fn(ctx)
                self.logic_modules[comp] = {
                    "handle": handle_fn,
                    "inputs": ctx.inputs_schema,
                    "outputs": ctx.outputs_schema,
                    "libraries": ctx.libraries,
                    "data": ctx.data_assets,
                }
                # Check runtime declaration vs build-time server_graph (approved G-02).
                declared_graph = (server_graph.get(comp) or {}).get("logic")
                if isinstance(declared_graph, dict):
                    mismatches = []
                    if declared_graph.get("inputs") != ctx.inputs_schema:
                        mismatches.append("inputs")
                    if declared_graph.get("outputs") != ctx.outputs_schema:
                        mismatches.append("outputs")
                    if declared_graph.get("data", []) != ctx.data_assets:
                        mismatches.append("data")
                    if mismatches:
                        self._log({
                            "event": "boot_contract_mismatch",
                            "component": comp,
                            "fields": mismatches,
                            "detail": "Runtime declare_contract(ctx) differs from server_graph.json.",
                        })
            except Exception as exc:
                msg = f"Failed to load logic '{comp}': {exc}"
                self.boot_errors.append(msg)
                self._log({"event": "boot_error", "component": comp, "stage": "logic", "error": msg})

        # Pass 2: load all bridge modules and register routes.
        for comp in components:
            bridge_path = os.path.join(server_dir, comp, f"{comp}_bridge.py")
            if not os.path.isfile(bridge_path):
                continue
            try:
                mod = _load_python_module(bridge_path, f"bridge_{comp}")
                declare_fn = getattr(mod, "declare_bridge", None)
                if not callable(declare_fn):
                    raise RuntimeError(f"'{comp}_bridge.py' must define declare_bridge.")
                bctx = _BridgeCtx(vars(mod))
                declare_fn(bctx)
                if not bctx.feeds_target or bctx.feeds_target not in self.logic_modules:
                    raise RuntimeError(
                        f"Bridge '{comp}' feeds '{bctx.feeds_target}', which is not loaded in server/."
                    )
                logic_info = self.logic_modules[bctx.feeds_target]
                for rt in bctx.routes:
                    key = (rt["path"], rt["method"])
                    self.routes[key] = {
                        "component": comp,
                        "logic_component": bctx.feeds_target,
                        "route_id": rt["route_id"],
                        "path": rt["path"],
                        "method": rt["method"],
                        "handle": logic_info["handle"],
                        "inputs": logic_info["inputs"],
                        "outputs": logic_info["outputs"],
                        "rules": list(bctx.rules),
                        "data": list(logic_info["data"]),
                    }
            except Exception as exc:
                msg = f"Failed to load bridge '{comp}': {exc}"
                self.boot_errors.append(msg)
                self._log({"event": "boot_error", "component": comp, "stage": "bridge", "error": msg})

        return self.routes

    def _resolve_data_assets(self, asset_ids):
        """Step 4 (§7.4): resolve declared data assets (json/csv/txt) for inputs['_assets'][id]."""
        if not asset_ids:
            return {}, None
        manifest = core.read_json(core.project_path(self.project_root, core.ASSETS_MANIFEST), default={}) or {}
        assets_dir = core.project_path(self.project_root, core.ASSETS_DIR)
        injected = {}
        for aid in asset_ids:
            rec = manifest.get(aid)
            if not isinstance(rec, dict):
                return None, f"Declared data asset '{aid}' not found in assets.json."
            lives_on = rec.get("lives_on")
            if lives_on not in ("server", "both"):
                return None, f"Asset '{aid}' has lives_on='{lives_on}'; backend requires 'server' or 'both'."
            asset_type = str(rec.get("type", "")).lower()
            if asset_type not in TEXT_ASSET_TYPES:
                return None, (
                    f"Asset '{aid}' has type '{asset_type}'; server-side binary asset injection is OPEN "
                    f"(§8, §19 OPEN #3). Only text types (json/csv/txt) are injectable."
                )
            rel_path = rec.get("path", "")
            abs_path = core.project_path(self.project_root, rel_path)
            if not core.is_inside(assets_dir, abs_path) or not os.path.isfile(abs_path):
                return None, f"Asset '{aid}' file is missing or outside assets/: '{rel_path}'."
            try:
                raw = core.read_text(abs_path)
                if asset_type == "json":
                    injected[aid] = json.loads(raw)
                elif asset_type == "csv":
                    injected[aid] = list(csv.reader(io.StringIO(raw)))
                else:
                    injected[aid] = raw
            except Exception as exc:
                return None, f"Failed to read/parse asset '{aid}' ({asset_type}): {exc}"
        return injected, None

    def serve_asset(self, asset_id):
        """Framework static asset route /assets/<id> (§7.4, §8). Only serves lives_on in {ui, both}."""
        clean_id = (asset_id or "").strip()
        if not clean_id or "/" in clean_id or "\\" in clean_id or ".." in clean_id:
            self._log({"event": "asset_rejected", "asset_id": asset_id, "reason": "invalid asset id"})
            return {"status": 400, "ok": False, "error": "Invalid asset id."}
        manifest = core.read_json(core.project_path(self.project_root, core.ASSETS_MANIFEST), default={}) or {}
        rec = manifest.get(clean_id)
        if not isinstance(rec, dict):
            self._log({"event": "asset_not_found", "asset_id": clean_id})
            return {"status": 404, "ok": False, "error": f"Asset '{clean_id}' not found."}
        if rec.get("lives_on") not in ("ui", "both"):
            self._log({
                "event": "asset_forbidden",
                "asset_id": clean_id,
                "reason": "server-only asset cannot be publicly served",
            })
            return {"status": 403, "ok": False, "error": f"Asset '{clean_id}' is private to the server."}
        assets_dir = core.project_path(self.project_root, core.ASSETS_DIR)
        abs_path = core.project_path(self.project_root, rec.get("path", ""))
        if not core.is_inside(assets_dir, abs_path) or not os.path.isfile(abs_path):
            self._log({"event": "asset_missing_on_disk", "asset_id": clean_id})
            return {"status": 404, "ok": False, "error": f"Asset '{clean_id}' file missing on disk."}
        with open(abs_path, "rb") as handle:
            body = handle.read()
        content_type, _ = mimetypes.guess_type(abs_path)
        if not content_type:
            content_type = "application/octet-stream"
        self._log({"event": "asset_served", "asset_id": clean_id, "bytes": len(body)})
        return {
            "status": 200,
            "ok": True,
            "asset_id": clean_id,
            "content_type": content_type,
            "body_bytes": body,
        }

    def _match_route(self, norm_path, upper_method):
        """Match exact static route O(1) first, then dynamic ':param' / '*wildcard' routes."""
        exact = self.routes.get((norm_path, upper_method))
        if exact is not None:
            return exact, {}
        param_candidates = []
        wildcard_candidates = []
        for (pat_path, pat_method), rt in self.routes.items():
            if pat_method != upper_method:
                continue
            if "*" in pat_path:
                wildcard_candidates.append((pat_path, rt))
            elif ":" in pat_path:
                param_candidates.append((pat_path, rt))
        for candidates in (sorted(param_candidates, key=lambda item: item[0]), sorted(wildcard_candidates, key=lambda item: item[0])):
            for pat_path, rt in candidates:
                params = core.match_route_path(pat_path, norm_path)
                if params is not None:
                    return rt, params
        return None, {}

    def _prepare_request(self, path, method, payload=None, transport=None):
        """Steps 1-4 of backend pipeline (§7.4 + ID-022). Returns (prepared_dict, early_response_or_None)."""
        norm_path = core.normalize_url_path(path)
        upper_method = (method or "").strip().upper()
        if norm_path is None:
            self._log({"event": "invalid_path", "path": path, "method": upper_method})
            return None, {"status": 400, "ok": False, "error": f"Invalid path '{path}': must start with '/'."}

        # Framework static asset route /assets/<id> (§7.4, §8).
        if upper_method == "GET" and norm_path.startswith("/assets/"):
            asset_id = norm_path[len("/assets/"):]
            return None, self.serve_asset(asset_id)

        # 1. Match route (exact fast path, then dynamic ':param' / '*wildcard').
        route, matched_params = self._match_route(norm_path, upper_method)
        if route is None:
            self._log({"event": "route_not_found", "path": norm_path, "method": upper_method})
            return None, {"status": 404, "ok": False, "error": f"No route registered for {upper_method} {norm_path}."}

        # Prepare transparent transport envelope (never mutates caller's dict).
        transport_ctx = copy.deepcopy(transport) if isinstance(transport, dict) else {}
        transport_ctx.setdefault("method", upper_method)
        transport_ctx.setdefault("path", norm_path)
        transport_ctx.setdefault("headers", {})
        transport_ctx.setdefault("cookies", {})
        transport_ctx.setdefault("query", {})
        merged_params = dict(transport_ctx.get("params") or {})
        merged_params.update(matched_params)
        transport_ctx["params"] = merged_params
        transport_ctx.setdefault("raw_body", b"")

        client_inputs = {} if payload is None else (dict(payload) if isinstance(payload, dict) else payload)
        # Auto-populate matched URL params into client_inputs ONLY when declared in route['inputs'].
        if isinstance(client_inputs, dict) and matched_params:
            for pname, pval in matched_params.items():
                if pname in route["inputs"] and pname not in client_inputs:
                    client_inputs[pname] = pval

        # 2. Validate client input TYPES against declared contract.
        err = _validate_dict_against_schema(client_inputs, route["inputs"], "inputs")
        if err:
            self._log({
                "event": "input_validation_failed",
                "component": route["component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "method": upper_method,
                "reason": err,
            })
            return None, {"status": 400, "ok": False, "error": err}

        # 3. Apply bridge's DECLARED validation rules.
        for rule in route["rules"]:
            try:
                ok, reason = _apply_rule(rule, client_inputs)
            except Exception as exc:
                self._log({
                    "event": "bridge_validation_crash",
                    "component": route["component"],
                    "route_id": route["route_id"],
                    "path": norm_path,
                    "error": str(exc),
                })
                return None, {"status": 500, "ok": False, "error": f"Validation rule crashed: {exc}"}
            if not ok:
                self._log({
                    "event": "bridge_validation_rejected",
                    "component": route["component"],
                    "route_id": route["route_id"],
                    "path": norm_path,
                    "reason": reason,
                })
                return None, {"status": 422, "ok": False, "error": reason}

        # 4. Resolve declared data assets and inject into RESERVED inputs["_assets"][id].
        injected_assets, asset_err = self._resolve_data_assets(route["data"])
        if asset_err:
            self._log({
                "event": "asset_injection_failed",
                "component": route["component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "reason": asset_err,
            })
            return None, {"status": 500, "ok": False, "error": asset_err}

        call_inputs = copy.deepcopy(client_inputs)
        if route["data"]:
            call_inputs["_assets"] = injected_assets

        return {
            "route": route,
            "norm_path": norm_path,
            "upper_method": upper_method,
            "call_inputs": call_inputs,
            "transport_ctx": transport_ctx,
        }, None

    def _finalize_response(self, route, norm_path, upper_method, outputs):
        """Steps 6-7 of backend pipeline (§7.4 + transparent _response pass-through ID-022)."""
        if isinstance(outputs, dict) and "_response" in outputs:
            resp_meta = outputs.get("_response")
            if not isinstance(resp_meta, dict):
                out_err = "outputs['_response'] must be a dict when provided."
                self._log({
                    "event": "output_validation_failed",
                    "component": route["component"],
                    "logic_component": route["logic_component"],
                    "route_id": route["route_id"],
                    "path": norm_path,
                    "reason": out_err,
                })
                return {"status": 500, "ok": False, "error": out_err}

            clean_outputs = {k: v for k, v in outputs.items() if k != "_response"}
            default_status = 302 if resp_meta.get("redirect") else 200
            try:
                status = int(resp_meta.get("status", default_status))
            except (TypeError, ValueError):
                status = 500
            has_raw_payload = (
                ("body_bytes" in resp_meta)
                or ("stream" in resp_meta)
                or bool(resp_meta.get("redirect"))
            )
            # Validate JSON output contract on 2xx JSON responses; let redirects/binary/streams/4xx/5xx flow freely.
            if 200 <= status < 300 and not has_raw_payload:
                out_err = _validate_dict_against_schema(clean_outputs, route["outputs"], "outputs")
                if out_err:
                    self._log({
                        "event": "output_validation_failed",
                        "component": route["component"],
                        "logic_component": route["logic_component"],
                        "route_id": route["route_id"],
                        "path": norm_path,
                        "reason": out_err,
                    })
                    return {"status": 500, "ok": False, "error": out_err}

            is_ok = 200 <= status < 300
            self._log({
                "event": "request_ok" if is_ok else "request_response",
                "component": route["component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "method": upper_method,
                "status": status,
            })
            res = {"status": status, "ok": is_ok}
            if "body_bytes" in resp_meta:
                res["body_bytes"] = resp_meta["body_bytes"]
            if "stream" in resp_meta:
                res["stream"] = resp_meta["stream"]
            if "content_type" in resp_meta:
                res["content_type"] = str(resp_meta["content_type"])
            if isinstance(resp_meta.get("headers"), dict):
                res["headers"] = dict(resp_meta["headers"])
            if isinstance(resp_meta.get("cookies"), list):
                res["cookies"] = list(resp_meta["cookies"])
            if resp_meta.get("redirect"):
                res["redirect"] = str(resp_meta["redirect"])
            if not has_raw_payload:
                res["data"] = clean_outputs
                if not is_ok and "error" in clean_outputs:
                    res["error"] = clean_outputs["error"]
            return res

        # 6. Validate output types/keys against declared contract.
        out_err = _validate_dict_against_schema(outputs, route["outputs"], "outputs")
        if out_err:
            self._log({
                "event": "output_validation_failed",
                "component": route["component"],
                "logic_component": route["logic_component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "reason": out_err,
            })
            return {"status": 500, "ok": False, "error": out_err}

        # 7. Return outputs (and log success).
        self._log({
            "event": "request_ok",
            "component": route["component"],
            "route_id": route["route_id"],
            "path": norm_path,
            "method": upper_method,
            "status": 200,
        })
        return {"status": 200, "ok": True, "data": outputs}

    def handle_request(self, path, method, payload=None, transport=None):
        """Canonical 7-step backend pipeline (§7.4, §14, ID-022). Transport-agnostic; runs sync or async handlers."""
        prepared, early = self._prepare_request(path, method, payload=payload, transport=transport)
        if early is not None:
            return early
        route = prepared["route"]
        norm_path = prepared["norm_path"]
        upper_method = prepared["upper_method"]

        # 5. Call handle(inputs) or handle(inputs, transport), sync or async.
        try:
            handle_fn = route["handle"]
            if _accepts_transport_arg(handle_fn):
                outputs = handle_fn(prepared["call_inputs"], prepared["transport_ctx"])
            else:
                outputs = handle_fn(prepared["call_inputs"])
            if inspect.isawaitable(outputs):
                outputs = _run_awaitable_sync(outputs)
        except Exception as exc:
            self._log({
                "event": "handle_crash",
                "component": route["component"],
                "logic_component": route["logic_component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })
            return {"status": 500, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

        return self._finalize_response(route, norm_path, upper_method, outputs)

    async def handle_request_async(self, path, method, payload=None, transport=None):
        """Async entry point for ASGI/Uvicorn/WebSocket/worker hosts wrapping ServerEngine (ID-022)."""
        prepared, early = self._prepare_request(path, method, payload=payload, transport=transport)
        if early is not None:
            return early
        route = prepared["route"]
        norm_path = prepared["norm_path"]
        upper_method = prepared["upper_method"]

        try:
            handle_fn = route["handle"]
            if _accepts_transport_arg(handle_fn):
                outputs = handle_fn(prepared["call_inputs"], prepared["transport_ctx"])
            else:
                outputs = handle_fn(prepared["call_inputs"])
            if inspect.isawaitable(outputs):
                outputs = await outputs
        except Exception as exc:
            self._log({
                "event": "handle_crash",
                "component": route["component"],
                "logic_component": route["logic_component"],
                "route_id": route["route_id"],
                "path": norm_path,
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
            })
            return {"status": 500, "ok": False, "error": f"{type(exc).__name__}: {exc}"}

        return self._finalize_response(route, norm_path, upper_method, outputs)
