# >>> AGENT_GUIDE
# ActionBuilder (framework/action_builder.py) -> generates pages/<page>/<c>/<c>_action.js + registry + graph
# Methods:
#   read() · listFunctions() · editFunction(name, code, declarations, comment) · remake(comment) · save()
# declarations: {"signals": [{"name":...,"payloadSchema":{k:type},"comment":...}],
#   "emits": [{"signal":...,"payloadKeys":[...]}], "shapeQueries": [{"component":...,"method":...}],
#   "listeners": [{"event":...,"targetId":...}], "onScroll": bool, "refs": [fnName], "intent": "..."}
# Example:
#   b = ActionBuilder(".../pages/home/btn/btn_action.js")
#   b.editFunction("wireClick", "(ctx) => { ctx.declareSignal('CLICKED',{id:'string'},'btn click'); ctx.on('click','b1',()=>ctx.emit('CLICKED',{id:'b1'})); }",
#     {"signals": [{"name":"CLICKED","payloadSchema":{"id":"string"},"comment":"btn click"}], "emits": [{"signal":"CLICKED","payloadKeys":["id"]}]}, "init")
#   b.save()
# Do: declare every emitted signal in THIS same action file and keep payload keys matching payloadSchema.
# Do: query visuals only through registered shape capabilities (shapeQuery).
# Don't: create DOM, mutate styles, call fetch, call other components directly, or use eval/Function/dynamic imports.
# .save() rejects: empty comment, emit of undeclared signal, emit payload-key mismatch, shapeQuery missing in registry ("save <component>'s shape file first"), unknown ref.
# <<< AGENT_GUIDE
"""ActionBuilder (§6.3) — Python builder that GENERATES <component>_action.js.

Never executes JavaScript. Never scans JS source. Zero regex.
"""

import copy
import os

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load ActionBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load ActionBuilder: server_framework/core.py has not finished loading.")


class ActionBuilder:
    def __init__(self, file_path, agent_meta=None):
        root, page, component, comp_dir, abs_path = core.derive_frontend_context(file_path, "_action.js")
        self.project_root = root
        self.page = page
        self.component = component
        self.comp_dir = comp_dir
        self.file_path = abs_path
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.testament_path = os.path.join(self.comp_dir, core.ACTIONS_TESTAMENT)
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

    def _validate(self):
        signals = {}
        emits = []
        shape_queries = []
        intents = []
        all_refs = []

        for fn_name in self._order:
            decl = self._declarations.get(fn_name) or {}

            raw_signals = decl.get("signals", decl.get("declareSignal", []))
            if not isinstance(raw_signals, list):
                raise core.BuilderError(f"Action '{fn_name}' 'signals' must be a list.")
            for sig in raw_signals:
                if not isinstance(sig, dict):
                    raise core.BuilderError(
                        f"Each signal in '{fn_name}' must be a dict {{'name', 'payloadSchema', 'comment'}}."
                    )
                sname = sig.get("name")
                payload_schema = sig.get("payloadSchema", sig.get("payload"))
                scomment = sig.get("comment")
                if not isinstance(sname, str) or sname.strip() == "":
                    raise core.BuilderError(f"Signal declaration in '{fn_name}' is missing a name.")
                if not isinstance(payload_schema, dict):
                    raise core.BuilderError(
                        f"Signal '{sname}' must declare 'payloadSchema' as a dict of keys."
                    )
                if not isinstance(scomment, str) or scomment.strip() == "":
                    raise core.BuilderError(
                        f"Signal '{sname}' requires a non-empty comment."
                    )
                signals[sname.strip()] = {
                    "payload": copy.deepcopy(payload_schema),
                    "comment": scomment.strip(),
                }

            raw_emits = decl.get("emits", decl.get("emit", []))
            if not isinstance(raw_emits, list):
                raise core.BuilderError(f"Action '{fn_name}' 'emits' must be a list.")
            emits.extend(raw_emits)

            raw_queries = decl.get("shapeQueries", decl.get("shapeQuery", []))
            if not isinstance(raw_queries, list):
                raise core.BuilderError(f"Action '{fn_name}' 'shapeQueries' must be a list.")
            shape_queries.extend(raw_queries)

            if isinstance(decl.get("intent"), str) and decl["intent"].strip():
                intents.append(decl["intent"].strip())

            raw_refs = decl.get("refs", [])
            if not isinstance(raw_refs, list):
                raise core.BuilderError(f"Action '{fn_name}' 'refs' must be a list.")
            all_refs.extend(raw_refs)

        # §6.3 / §18.1: emit -> signal declared in SAME file; payload KEYS match schema.
        for em in emits:
            if not isinstance(em, dict):
                raise core.BuilderError("Each emit declaration must be a dict with 'signal' and 'payloadKeys' (or 'payload').")
            sig_name = em.get("signal")
            if not isinstance(sig_name, str) or sig_name.strip() == "":
                raise core.BuilderError("Emit declaration is missing 'signal' name.")
            sig_name = sig_name.strip()
            if sig_name not in signals:
                raise core.BuilderError(
                    f"Cannot emit signal '{sig_name}': signal '{sig_name}' is not declared in "
                    f"'{self.component}_action.js'. Declare it via signals/declareSignal in the same file first."
                )
            if "payloadKeys" in em:
                raw_keys = em["payloadKeys"]
                if not isinstance(raw_keys, list) or not all(isinstance(k, str) for k in raw_keys):
                    raise core.BuilderError(f"Emit '{sig_name}' 'payloadKeys' must be a list of key strings.")
                emitted_keys = set(raw_keys)
            elif "payload" in em:
                if not isinstance(em["payload"], dict):
                    raise core.BuilderError(f"Emit '{sig_name}' 'payload' must be a dict.")
                emitted_keys = set(em["payload"].keys())
            else:
                emitted_keys = set()
            expected_keys = set(signals[sig_name]["payload"].keys())
            if emitted_keys != expected_keys:
                missing = sorted(expected_keys - emitted_keys)
                extra = sorted(emitted_keys - expected_keys)
                raise core.BuilderError(
                    f"Cannot emit signal '{sig_name}': payload keys do not match its declared payloadSchema "
                    f"(missing={missing}, extra={extra})."
                )

        # §6.3 / §18.1: shapeQuery -> target exists in registry.capabilities; error says "save <component>'s shape file first".
        if shape_queries:
            reg_path = core.project_path(self.project_root, core.REGISTRY)
            reg = core.read_json(reg_path, default={}) or {}
            for sq in shape_queries:
                if not isinstance(sq, dict):
                    raise core.BuilderError("Each shapeQuery declaration must be {'component', 'method'}.")
                target_comp = sq.get("component")
                method = sq.get("method")
                if not isinstance(target_comp, str) or target_comp.strip() == "":
                    raise core.BuilderError("shapeQuery declaration is missing 'component'.")
                if not isinstance(method, str) or method.strip() == "":
                    raise core.BuilderError("shapeQuery declaration is missing 'method'.")
                target_comp = target_comp.strip()
                method = method.strip()
                caps = (reg.get(target_comp) or {}).get("capabilities") or {}
                if method not in caps:
                    raise core.BuilderError(
                        f"Cannot shapeQuery {target_comp}.{method}: capability '{method}' is not in registry.json. "
                        f"Save {target_comp}'s shape file first (frontend save order: shape -> action -> bridge -> placement)."
                    )

        for ref_name in all_refs:
            if ref_name not in self._functions:
                raise core.BuilderError(
                    f"Invalid ref('{ref_name}'): function '{ref_name}' is not defined in '{self.component}_action.js'."
                )

        return {
            "signals": signals,
            "behavior": {
                "signals": list(signals.keys()),
                "intent": "; ".join(intents),
            },
        }

    def save(self):
        """Canonical save: validate -> write _action.js -> registry.signals -> graph.behavior -> flush testament."""
        try:
            summary = self._validate()
            blocks = [(name, self._functions[name]) for name in self._order]
            content = core.compose_file([], blocks, core.JS)
            core.write_text(self.file_path, content)

            # Update registry.json (merge, no clobber on capabilities).
            reg_path = core.project_path(self.project_root, core.REGISTRY)
            reg = core.read_json(reg_path, default={}) or {}
            comp_reg = reg.get(self.component) or {}
            comp_reg.setdefault("capabilities", {})
            comp_reg["signals"] = summary["signals"]
            reg[self.component] = comp_reg
            core.write_json(reg_path, reg)

            # Update graph.json (merge, no clobber on visual/wiring).
            graph_path = core.project_path(self.project_root, core.GRAPH)
            graph = core.read_json(graph_path, default={}) or {}
            comp_graph = graph.get(self.component) or {}
            comp_graph["behavior"] = summary["behavior"]
            graph[self.component] = comp_graph
            core.write_json(graph_path, graph)

            entries = list(self._buffered_testament)
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return summary
        except BaseException:
            self._load_state()
            raise
