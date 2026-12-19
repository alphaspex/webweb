# >>> AGENT_GUIDE
# LogicBuilder (server_framework/logic_builder.py) -> writes server/<c>/<c>_logic.py + imports.json + server_graph.json
# Methods:
#   read() · listFunctions() · editFunction(name, code, declarations, comment) · remake(comment) · save()
# Allowed functions (exactly two): "declare_contract" and "handle".
# declare_contract(ctx) body MUST call ctx.inputs({...}), ctx.outputs({...}), and optionally ctx.uses("lib") / ctx.data("id").
# declarations for declare_contract: {"inputs": {k: type}, "outputs": {k: type}, "uses": [lib], "data": [asset_id], "purpose": "..."}
# Valid types: string, int, float, boolean, bool, list, dict, any (append '?' for optional/nullable, e.g. 'string?').
# Example:
#   b = LogicBuilder(".../server/calc/calc_logic.py")
#   b.editFunction("declare_contract", "def declare_contract(ctx):\n    ctx.inputs({'x':'int'})\n    ctx.outputs({'y':'int'})\n    ctx.uses('math')", {"inputs": {"x": "int"}, "outputs": {"y": "int"}, "uses": ["math"], "data": []}, "init contract")
#   b.editFunction("handle", "def handle(inputs):\n    return {'y': math.floor(inputs['x'])}", {}, "init handle"); b.save()
# Do: write sync or async handle(inputs) (or handle(inputs, transport) to read headers/cookies/query/params/raw_body); read assets via inputs["_assets"][id].
# Do: optionally return "_response": {"status", "headers", "cookies", "body_bytes", "content_type", "redirect", "stream"} for transparent HTTP pass-through.
# Do: declare every needed library in uses (builder writes `import <lib>` at the top on save) and call ctx.uses() in declare_contract.
# Do: save logic BEFORE server bridge (backend save order: logic -> server bridge).
# Do: keep declare_contract(ctx) calls consistent with declarations; ServerEngine runs declare_contract(ctx) at boot.
# Don't: return a dict from declare_contract(ctx) instead of calling ctx.inputs/ctx.outputs; never import other components.
# .save() rejects: empty comment, unknown function name, missing declare_contract or handle, missing/invalid contract, "_assets" in inputs.
# <<< AGENT_GUIDE
"""LogicBuilder (§7.2) — writes <component>_logic.py (blind black box).

Follows approved decision G-02 (docs/INTEGRATION_INTERFACES.md): contract
declarations are passed explicitly; LogicBuilder NEVER executes or scans agent
Python. ServerEngine executes declare_contract at runtime and catches mismatches.
"""

import copy
import os

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load LogicBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load LogicBuilder: server_framework/core.py has not finished loading.")

ALLOWED_FUNCTIONS = ("declare_contract", "handle")


def _validate_schema(schema, label):
    if not isinstance(schema, dict):
        raise core.BuilderError(
            f"Logic contract '{label}' must be a dict mapping field names to type names "
            f"({', '.join(core.VALID_TYPE_NAMES)})."
        )
    cleaned = {}
    for field, type_name in schema.items():
        if not isinstance(field, str) or field.strip() == "":
            raise core.BuilderError(f"Logic contract '{label}' contains an empty field name.")
        if label == "inputs" and field == "_assets":
            raise core.BuilderError(
                "Field '_assets' is reserved by ServerEngine for injected data assets "
                "and must never be declared in ctx.inputs."
            )
        if not core.is_valid_type_spec(type_name):
            raise core.BuilderError(
                f"Logic contract '{label}.{field}' has unsupported type '{type_name}'. "
                f"Supported types: {', '.join(core.VALID_TYPE_NAMES)} (optionally suffixed with '?')."
            )
        cleaned[field] = type_name
    return cleaned


def _validate_module_name(lib):
    if not isinstance(lib, str) or lib.strip() == "":
        raise core.BuilderError("Each entry in 'uses' must be a non-empty library name string.")
    cleaned = lib.strip()
    parts = cleaned.split(".")
    if not all(core.is_identifier(part) for part in parts):
        raise core.BuilderError(
            f"Invalid library name '{lib}' in uses: must be a valid Python module name (e.g. 'math' or 'urllib.parse')."
        )
    return cleaned


class LogicBuilder:
    def __init__(self, file_path, agent_meta=None):
        root, component, comp_dir, abs_path = core.derive_backend_context(file_path, "_logic.py")
        self.project_root = root
        self.component = component
        self.comp_dir = comp_dir
        self.file_path = abs_path
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.testament_path = os.path.join(self.comp_dir, core.LOGIC_TESTAMENT)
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
        if name not in ALLOWED_FUNCTIONS:
            raise core.BuilderError(
                f"LogicBuilder allows only 'declare_contract' and 'handle' (one handle per file); "
                f"cannot define '{name}'."
            )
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
        if "declare_contract" not in self._functions:
            raise core.BuilderError(
                f"Cannot save '{self.component}_logic.py': 'declare_contract' is missing. "
                f"Declare both 'declare_contract' and 'handle' before saving."
            )
        if "handle" not in self._functions:
            raise core.BuilderError(
                f"Cannot save '{self.component}_logic.py': 'handle' is missing. "
                f"Declare both 'declare_contract' and 'handle' before saving."
            )
        contract = self._declarations.get("declare_contract")
        if not isinstance(contract, dict) or ("inputs" not in contract or "outputs" not in contract):
            raise core.BuilderError(
                f"Cannot save '{self.component}_logic.py': 'declare_contract' must include explicit "
                f"'inputs' and 'outputs' contract declarations."
            )
        inputs = _validate_schema(contract.get("inputs"), "inputs")
        outputs = _validate_schema(contract.get("outputs"), "outputs")

        raw_uses = contract.get("uses", [])
        if not isinstance(raw_uses, list):
            raise core.BuilderError("Logic contract 'uses' must be a list of library names.")
        uses = []
        for lib in raw_uses:
            cleaned = _validate_module_name(lib)
            if cleaned not in uses:
                uses.append(cleaned)

        raw_data = contract.get("data", [])
        if not isinstance(raw_data, list) or not all(isinstance(d, str) and d.strip() != "" for d in raw_data):
            raise core.BuilderError("Logic contract 'data' must be a list of non-empty asset IDs.")
        data = []
        for asset_id in raw_data:
            cid = asset_id.strip()
            if cid not in data:
                data.append(cid)

        purpose = contract.get("purpose", "")
        if purpose is None:
            purpose = ""
        if not isinstance(purpose, str):
            raise core.BuilderError("Logic contract 'purpose' must be a string.")

        return {
            "purpose": purpose,
            "inputs": inputs,
            "outputs": outputs,
            "libraries": uses,
            "data": data,
        }

    def save(self):
        """Canonical save: validate -> write _logic.py (with top imports) -> imports.json -> server_graph.json -> flush testament."""
        try:
            contract = self._validate()
            # Header = declared `import <lib>` lines at the TOP of the file (§7.2).
            header = [f"import {lib}" for lib in contract["libraries"]]
            blocks = [(name, self._functions[name]) for name in ("declare_contract", "handle")]
            content = core.compose_file(header, blocks, core.PY)
            core.write_text(self.file_path, content)

            # Update imports.json (merge, no clobber).
            imports_path = core.project_path(self.project_root, core.IMPORTS)
            imports = core.read_json(imports_path, default={}) or {}
            imports[self.component] = list(contract["libraries"])
            core.write_json(imports_path, imports)

            # Update server_graph.json (merge, no clobber on bridge).
            sg_path = core.project_path(self.project_root, core.SERVER_GRAPH)
            sg = core.read_json(sg_path, default={}) or {}
            comp_entry = sg.get(self.component) or {}
            comp_entry["logic"] = contract
            sg[self.component] = comp_entry
            core.write_json(sg_path, sg)

            entries = list(self._buffered_testament)
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return contract
        except BaseException:
            self._load_state()
            raise
