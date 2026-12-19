# >>> AGENT_GUIDE
# BridgeBuilder (framework/bridge_builder.py) -> generates pages/<page>/<c>/<c>_bridge.js + graph.wiring
# Methods:
#   read() · readContext() · listFunctions() · editFunction(name, code, declarations, comment) · remake(comment) · save()
# declarations: {"endpoints": [{"name":...,"url":"/api/...","schema":{},"route_id":...,"method":"POST(opt)"}],
#   "routes": [{"from":"<signal>","to":"<localEndpoint or comp.capability>"}],
#   "flows": [{"name":...,"steps":[...],"comment":...}], "validate": [...], "refs": [fnName]}
# Example:
#   b = BridgeBuilder(".../pages/home/btn/btn_bridge.js")
#   b.editFunction("wire", "(ctx) => { ctx.endpoint('submitApi','/api/submit',{id:'string'},'r_sub'); ctx.route('CLICKED','submitApi'); }",
#     {"endpoints": [{"name":"submitApi","url":"/api/submit","schema":{"id":"string"},"route_id":"r_sub"}], "routes": [{"from":"CLICKED","to":"submitApi"}]}, "init")
#   b.save()
# Do: use root-relative "/" URLs (static or ':param') and Tier-1 route_id on every endpoint (POST default; optional 5th arg {method, headers, credentials}).
# Do: in generated JS use ONLY ctx.endpoint, ctx.route, ctx.validate, ctx.declareFlow, and ctx.ref; read contracts via readContext().
# Don't: render DOM, bind listeners, read component internals, invent extra ctx methods, route to another bridge's endpoint, or use eval/Function.
# .save() rejects: empty comment, unregistered route.from ("save action file first"), cross-bridge endpoints, unknown route.to, missing route_id or "/" url.
# <<< AGENT_GUIDE
"""BridgeBuilder (§6.4) — Python builder that GENERATES <component>_bridge.js.

Never executes JavaScript. Never scans JS source. Zero regex.
"""

import copy
import os

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load BridgeBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load BridgeBuilder: server_framework/core.py has not finished loading.")

CROSS_BRIDGE_ERROR = (
    "endpoints are local to this bridge; route to a capability instead "
    "(each bridge owns its own server doors)"
)


class BridgeBuilder:
    def __init__(self, file_path, agent_meta=None):
        root, page, component, comp_dir, abs_path = core.derive_frontend_context(file_path, "_bridge.js")
        self.project_root = root
        self.page = page
        self.component = component
        self.comp_dir = comp_dir
        self.file_path = abs_path
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.testament_path = os.path.join(self.comp_dir, core.BRIDGE_TESTAMENT)
        self._load_state()

    def _load_state(self):
        self._functions = {}
        self._order = []
        self._declarations = {}
        self._buffered_testament = []
        history = core.read_testament(self.testament_path)
        if core.exists(self.file_path):
            blocks = core.read_blocks(core.read_text(self.file_path), core.JS)
            for name, source in blocks:
                self._functions[name] = source
                self._order.append(name)
                decl = core.latest_declarations(history, name)
                if decl is not None:
                    self._declarations[name] = copy.deepcopy(decl)

    def readContext(self):
        """Full registry.json, never component internals (§6.4)."""
        reg_path = core.project_path(self.project_root, core.REGISTRY)
        return copy.deepcopy(core.read_json(reg_path, default={}) or {})

    read_context = readContext

    def read(self):
        history = core.read_testament(self.testament_path)
        result = {}
        for name in self._order:
            meta = core.function_metadata(history, name)
            result[name] = {
                "name": name,
                "source": self._functions[name],
                "version": meta["version"],
                "comment": meta["comment"],
                "declarations": copy.deepcopy(self._declarations.get(name)),
            }
        return result

    def listFunctions(self):
        history = core.read_testament(self.testament_path)
        return [core.function_metadata(history, name) for name in self._order]

    list_functions = listFunctions

    def editFunction(self, name, code, declarations, comment):
        comment = core.require_comment(comment, "editFunction")
        if not core.is_identifier(name):
            raise core.BuilderError(f"Invalid function name '{name}': must be a valid identifier.")
        if not isinstance(code, str) or code.strip() == "":
            raise core.BuilderError(f"JavaScript code for '{name}' must be a non-empty string.")
        decl = copy.deepcopy(declarations) if declarations is not None else {}
        if not isinstance(decl, dict) or not core.json_safe(decl):
            raise core.BuilderError(f"Declarations for '{name}' must be a JSON-serializable dict.")
        action = "edit" if name in self._functions else "create"
        self._functions[name] = core.wrap_js(name, code)
        if name not in self._order:
            self._order.append(name)
        self._declarations[name] = decl
        self._buffered_testament.append({
            "action": action,
            "function": name,
            "declarations": copy.deepcopy(decl),
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    edit_function = editFunction

    def remake(self, comment):
        comment = core.require_comment(comment, "remake")
        archive = {name: self._functions[name] for name in self._order}
        self._functions = {}
        self._order = []
        self._declarations = {}
        self._buffered_testament.append({
            "action": "remake",
            "archived_functions": archive,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    def _signal_exists(self, signal_ref, registry):
        if not isinstance(signal_ref, str) or signal_ref.strip() == "":
            return False, self.component
        ref = signal_ref.strip()
        if "." in ref:
            comp, sig = ref.split(".", 1)
            sigs = (registry.get(comp) or {}).get("signals") or {}
            return (sig in sigs), comp
        # Unqualified: check this component first, then any component in registry.
        own_sigs = (registry.get(self.component) or {}).get("signals") or {}
        if ref in own_sigs:
            return True, self.component
        for comp, entry in registry.items():
            if ref in ((entry or {}).get("signals") or {}):
                return True, comp
        return False, self.component

    def _other_bridge_endpoints(self, graph):
        other_qualified = set()
        other_bare = set()
        for comp, entry in graph.items():
            if comp == self.component:
                continue
            wiring = (entry or {}).get("wiring") or {}
            for ep in wiring.get("endpoints") or []:
                ep_name = ep.get("name")
                if ep_name:
                    other_qualified.add(f"{comp}.{ep_name}")
                    other_bare.add(ep_name)
        return other_qualified, other_bare

    def _capability_exists(self, target, registry):
        if isinstance(target, dict):
            comp = target.get("component")
            cap = target.get("capability") or target.get("method")
            if comp and cap:
                caps = (registry.get(comp) or {}).get("capabilities") or {}
                return cap in caps
            return False
        if not isinstance(target, str) or target.strip() == "":
            return False
        ref = target.strip()
        if "." in ref:
            comp, cap = ref.split(".", 1)
            caps = (registry.get(comp) or {}).get("capabilities") or {}
            return cap in caps
        own_caps = (registry.get(self.component) or {}).get("capabilities") or {}
        if ref in own_caps:
            return True
        for entry in registry.values():
            if ref in ((entry or {}).get("capabilities") or {}):
                return True
        return False

    def _validate(self):
        endpoints = []
        local_endpoint_names = set()
        routes = []
        flows = []
        all_refs = []

        for fn_name in self._order:
            decl = self._declarations.get(fn_name) or {}

            raw_eps = decl.get("endpoints", decl.get("endpoint", []))
            if not isinstance(raw_eps, list):
                raise core.BuilderError(f"Bridge '{fn_name}' 'endpoints' must be a list.")
            for ep in raw_eps:
                if not isinstance(ep, dict):
                    raise core.BuilderError("Each endpoint must be a dict {'name', 'url', 'schema', 'route_id'}.")
                ename = ep.get("name")
                if not isinstance(ename, str) or ename.strip() == "":
                    raise core.BuilderError("Endpoint declaration is missing 'name'.")
                ename = ename.strip()
                norm_url = core.normalize_url_path(ep.get("url"))
                if norm_url is None:
                    raise core.BuilderError(
                        f"Invalid endpoint url '{ep.get('url')}' on '{ename}': "
                        f"frontend endpoint URLs must be root-relative paths starting with '/'."
                    )
                route_id = ep.get("route_id")
                if not isinstance(route_id, str) or route_id.strip() == "":
                    raise core.BuilderError(
                        f"Endpoint '{ename}' is missing 'route_id'. "
                        f"Every frontend endpoint requires an Architect-assigned route_id (§14)."
                    )
                schema = ep.get("schema")
                if schema is None:
                    schema = {}
                if not isinstance(schema, dict):
                    raise core.BuilderError(f"Endpoint '{ename}' 'schema' must be a dict.")
                if ename in local_endpoint_names:
                    raise core.BuilderError(f"Duplicate endpoint name '{ename}' in '{self.component}_bridge.js'.")
                local_endpoint_names.add(ename)
                ep_record = {
                    "name": ename,
                    "url": norm_url,
                    "schema": copy.deepcopy(schema),
                    "route_id": route_id.strip(),
                }
                if "method" in ep and ep["method"] is not None:
                    if not isinstance(ep["method"], str) or ep["method"].strip() == "":
                        raise core.BuilderError(f"Endpoint '{ename}' 'method' must be a non-empty HTTP method string.")
                    ep_record["method"] = ep["method"].strip().upper()
                if "headers" in ep and ep["headers"] is not None:
                    if not isinstance(ep["headers"], dict):
                        raise core.BuilderError(f"Endpoint '{ename}' 'headers' must be a dict.")
                    ep_record["headers"] = copy.deepcopy(ep["headers"])
                if "credentials" in ep and ep["credentials"] is not None:
                    if not isinstance(ep["credentials"], str) or ep["credentials"].strip() == "":
                        raise core.BuilderError(f"Endpoint '{ename}' 'credentials' must be a non-empty string.")
                    ep_record["credentials"] = ep["credentials"].strip()
                endpoints.append(ep_record)

            raw_routes = decl.get("routes", decl.get("route", []))
            if not isinstance(raw_routes, list):
                raise core.BuilderError(f"Bridge '{fn_name}' 'routes' must be a list.")
            routes.extend(copy.deepcopy(raw_routes))

            raw_flows = decl.get("flows", decl.get("declareFlow", []))
            if not isinstance(raw_flows, list):
                raise core.BuilderError(f"Bridge '{fn_name}' 'flows' must be a list.")
            for fl in raw_flows:
                if not isinstance(fl, dict) or not fl.get("name"):
                    raise core.BuilderError("Each flow declaration must be a dict with 'name', 'steps', 'comment'.")
                flows.append(copy.deepcopy(fl))

            raw_refs = decl.get("refs", [])
            if not isinstance(raw_refs, list):
                raise core.BuilderError(f"Bridge '{fn_name}' 'refs' must be a list.")
            all_refs.extend(raw_refs)

        registry = self.readContext()
        graph = core.read_json(core.project_path(self.project_root, core.GRAPH), default={}) or {}
        other_ep_qualified, other_ep_bare = self._other_bridge_endpoints(graph)

        validated_routes = []
        for rt in routes:
            if not isinstance(rt, dict) or "from" not in rt or "to" not in rt:
                raise core.BuilderError("Each route must be a dict {'from': <signal>, 'to': <endpoint or capability>}.")
            src = rt["from"]
            dst = rt["to"]

            found_sig, sig_comp = self._signal_exists(src, registry)
            if not found_sig:
                raise core.BuilderError(
                    f"Cannot route signal '{src}': signal is not in registry.json. "
                    f"Save {sig_comp}'s action file first (frontend save order: shape -> action -> bridge -> placement)."
                )

            # Check explicit cross-bridge endpoint dict or qualified/bare name.
            if isinstance(dst, dict) and dst.get("endpoint") and dst.get("component") not in (None, self.component):
                raise core.BuilderError(f"Cannot route to '{dst}': {CROSS_BRIDGE_ERROR}.")

            if isinstance(dst, str) and dst.strip() in local_endpoint_names:
                validated_routes.append({"from": src.strip(), "to": dst.strip()})
                continue

            if isinstance(dst, dict) and dst.get("endpoint") in local_endpoint_names and dst.get("component") in (None, self.component):
                validated_routes.append({"from": src.strip(), "to": dst["endpoint"]})
                continue

            if isinstance(dst, str) and (dst.strip() in other_ep_qualified or dst.strip() in other_ep_bare):
                if not self._capability_exists(dst, registry):
                    raise core.BuilderError(f"Cannot route to '{dst}': {CROSS_BRIDGE_ERROR}.")

            if self._capability_exists(dst, registry):
                validated_routes.append({"from": src.strip(), "to": dst})
                continue

            raise core.BuilderError(
                f"Cannot route '{src}' to '{dst}': target is neither a local endpoint of "
                f"'{self.component}_bridge.js' nor a registered capability in registry.json."
            )

        for ref_name in all_refs:
            if ref_name not in self._functions:
                raise core.BuilderError(
                    f"Invalid ref('{ref_name}'): function '{ref_name}' is not defined in '{self.component}_bridge.js'."
                )

        return {
            "routes": validated_routes,
            "flows": flows,
            "endpoints": endpoints,
        }

    def save(self):
        """Canonical save: validate -> write _bridge.js -> graph.wiring -> flush bridge_testament + index."""
        try:
            wiring = self._validate()
            blocks = [(name, self._functions[name]) for name in self._order]
            content = core.compose_file([], blocks, core.JS)
            core.write_text(self.file_path, content)

            graph_path = core.project_path(self.project_root, core.GRAPH)
            graph = core.read_json(graph_path, default={}) or {}
            comp_graph = graph.get(self.component) or {}
            comp_graph["wiring"] = wiring
            graph[self.component] = comp_graph
            core.write_json(graph_path, graph)

            entries = list(self._buffered_testament)
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return wiring
        except BaseException:
            self._load_state()
            raise
