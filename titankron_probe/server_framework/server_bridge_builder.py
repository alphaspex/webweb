# >>> AGENT_GUIDE
# ServerBridgeBuilder (server_framework/server_bridge_builder.py) -> writes server/<c>/<c>_bridge.py + server_graph.json
# Methods:
#   read() · listFunctions() · editFunction(name, code, declarations, comment) · remake(comment) · save()
# Main function: "declare_bridge" (helper functions in this file may be referenced via ctx.ref(fn_name)).
# declare_bridge(ctx) body MUST call ctx.route(path, method, route_id), ctx.feeds(logic_component), and optionally ctx.validate(rule).
# declarations: {"routes": [{"path": "/api/...", "method": "POST", "route_id": "..."}], "feeds": "<logic_component>", "validation": [...], "purpose": "...", "refs": [...]}
# Example:
#   b = ServerBridgeBuilder(".../server/calc/calc_bridge.py")
#   b.editFunction("declare_bridge", "def declare_bridge(ctx):\n    ctx.route('/api/calc', 'POST', 'r_calc')\n    ctx.feeds('calc')", {"routes": [{"path": "/api/calc", "method": "POST", "route_id": "r_calc"}], "feeds": "calc"}, "wire route")
#   b.save()
# Do: pair every route with its Tier-1 assigned route_id, any HTTP method, and a root-relative "/" path (static or dynamic ':param' / '*wildcard').
# Do: save the target logic component first (backend save order: logic -> server bridge).
# Do: declare all backend validation rules here via ctx.validate(rule) (callable or dict); ServerEngine runs them at runtime.
# Do: pass a non-empty testament comment on every editFunction/remake and call save() to commit.
# Don't: return a dict from declare_bridge(ctx) instead of calling ctx.route/ctx.feeds; put no business logic here.
# .save() rejects: empty comment, missing declare_bridge, feeds target without saved logic ("save logic first"),
#   route missing route_id or non-root-relative path, unknown ref.
# <<< AGENT_GUIDE
"""ServerBridgeBuilder (§7.3) — writes <component>_bridge.py (the only backend door).

Explicit declarations (approved G-02); zero source scanning, zero regex.
"""

import copy
import os

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load ServerBridgeBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError(
        "Cannot load ServerBridgeBuilder: server_framework/core.py has not finished loading."
    )


class ServerBridgeBuilder:
    def __init__(self, file_path, agent_meta=None):
        root, component, comp_dir, abs_path = core.derive_backend_context(file_path, "_bridge.py")
        self.project_root = root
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
            blocks = core.read_blocks(core.read_text(self.file_path), core.PY)
            for name, source in blocks:
                self._functions[name] = source
                self._order.append(name)
                decl = core.latest_declarations(history, name)
                if decl is not None:
                    self._declarations[name] = copy.deepcopy(decl)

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
            raise core.BuilderError(f"Invalid function name '{name}': must be a valid Python identifier.")
        if not isinstance(code, str) or code.strip() == "":
            raise core.BuilderError(f"Code for '{name}' must be a non-empty Python function string.")
        decl = copy.deepcopy(declarations) if declarations is not None else {}
        if not isinstance(decl, dict) or not core.json_safe(decl):
            raise core.BuilderError(f"Declarations for '{name}' must be a JSON-serializable dict.")
        action = "edit" if name in self._functions else "create"
        self._functions[name] = code.strip("\n")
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

    def _validate(self):
        if "declare_bridge" not in self._functions:
            raise core.BuilderError(
                f"Cannot save '{self.component}_bridge.py': 'declare_bridge' function is missing."
            )

        routes = []
        feeds = None
        validation = []
        purpose = ""
        all_refs = []

        for fn_name in self._order:
            decl = self._declarations.get(fn_name) or {}
            raw_routes = decl.get("routes")
            if raw_routes is None and "route" in decl:
                raw_routes = [decl["route"]] if isinstance(decl["route"], dict) else decl["route"]
            if raw_routes is not None:
                if not isinstance(raw_routes, list):
                    raise core.BuilderError("Bridge 'routes' declaration must be a list of route dicts.")
                for entry in raw_routes:
                    if not isinstance(entry, dict):
                        raise core.BuilderError("Each backend route must be a dict with path, method, and route_id.")
                    raw_path = entry.get("path")
                    norm_path = core.normalize_url_path(raw_path)
                    if norm_path is None:
                        raise core.BuilderError(
                            f"Invalid backend route path '{raw_path}': must be a root-relative path starting with '/'."
                        )
                    method = entry.get("method")
                    if not isinstance(method, str) or method.strip() == "":
                        raise core.BuilderError(
                            f"Backend route '{norm_path}' is missing an HTTP method (e.g. 'POST')."
                        )
                    route_id = entry.get("route_id")
                    if not isinstance(route_id, str) or route_id.strip() == "":
                        raise core.BuilderError(
                            f"Backend route '{norm_path}' is missing 'route_id'. "
                            f"Every component door requires an Architect-assigned route_id (§14)."
                        )
                    routes.append({
                        "path": norm_path,
                        "method": method.strip().upper(),
                        "route_id": route_id.strip(),
                    })

            if "feeds" in decl and decl["feeds"] is not None:
                if not isinstance(decl["feeds"], str) or decl["feeds"].strip() == "":
                    raise core.BuilderError("Bridge 'feeds' must be a non-empty logic component name.")
                feeds = decl["feeds"].strip()

            raw_val = decl.get("validation", decl.get("validate"))
            if raw_val is not None:
                if not isinstance(raw_val, list):
                    raise core.BuilderError("Bridge 'validation' must be a list of rule declarations.")
                validation.extend(copy.deepcopy(raw_val))

            if isinstance(decl.get("purpose"), str) and decl["purpose"].strip():
                purpose = decl["purpose"].strip()

            raw_refs = decl.get("refs", [])
            if not isinstance(raw_refs, list):
                raise core.BuilderError(f"Function '{fn_name}' 'refs' must be a list of function names.")
            all_refs.extend(raw_refs)

        if not routes:
            raise core.BuilderError(
                f"Cannot save '{self.component}_bridge.py': declare at least one route with path, method, and route_id."
            )
        if not feeds:
            raise core.BuilderError(
                f"Cannot save '{self.component}_bridge.py': 'feeds' target is required."
            )

        # Anti-fake check (§7.3, §18.1): feeds target must exist in server_graph WITH a saved logic entry.
        sg_path = core.project_path(self.project_root, core.SERVER_GRAPH)
        sg = core.read_json(sg_path, default={}) or {}
        target_entry = sg.get(feeds)
        if not isinstance(target_entry, dict) or not target_entry.get("logic"):
            raise core.BuilderError(
                f"Cannot feed logic component '{feeds}': save {feeds}'s logic file first "
                f"(backend save order: logic -> server bridge)."
            )

        for ref_name in all_refs:
            if ref_name not in self._functions:
                raise core.BuilderError(
                    f"Invalid ref('{ref_name}'): function '{ref_name}' is not defined in '{self.component}_bridge.py'."
                )

        return {
            "route": routes,
            "feeds": feeds,
            "validation": validation,
            "purpose": purpose,
        }

    def save(self):
        """Canonical save: validate -> write _bridge.py -> server_graph.json -> flush bridge_testament + index."""
        try:
            bridge_record = self._validate()
            blocks = [(name, self._functions[name]) for name in self._order]
            content = core.compose_file([], blocks, core.PY)
            core.write_text(self.file_path, content)

            sg_path = core.project_path(self.project_root, core.SERVER_GRAPH)
            sg = core.read_json(sg_path, default={}) or {}
            comp_entry = sg.get(self.component) or {}
            comp_entry["bridge"] = bridge_record
            sg[self.component] = comp_entry
            core.write_json(sg_path, sg)

            entries = list(self._buffered_testament)
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return bridge_record
        except BaseException:
            self._load_state()
            raise
