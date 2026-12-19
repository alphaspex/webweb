# >>> AGENT_GUIDE
# InfraBuilder (server_framework/infra_builder.py) -> edits safe config/build files + infra_testament.json
# Methods:
#   list_infra_files() · read(path)
#   create(path, content, comment) · edit(path, changes, comment) · delete(path, comment) · save()
#   show_imports_to_agent() · draft_requirements_from_imports()
# Example:
#   b = InfraBuilder(project_root)
#   b.create("requirements.txt", "\n".join(b.draft_requirements_from_imports()) + "\n", "add deps")
#   b.save()
# Do: pass a non-empty testament comment on every create/edit/delete; call save() to commit.
# Do: use draft_requirements_from_imports() as a suggestion only when requirements are requested.
# Do: when requested (e.g. ASGI/WebSockets/workers), you may wrap ServerEngine (handle_request / handle_request_async) in a custom entrypoint.
# Don't: force Docker, Railway, or any hosting config unless explicitly requested.
# Don't: write secrets unless explicitly requested; never touch components, assets/, or framework files.
# .save() rejects: empty comment, paths outside project root, component files (*_logic.py/_shape.js/
#   _action.js/_bridge.js/_bridge.py), anything in assets/, and all 13 framework files by exact name.
# <<< AGENT_GUIDE
"""InfraBuilder (§7.5) — safe infrastructure/config editor for InfraSubAgent.

Enforces FILE-ACCESS BOUNDARIES only (commonpath confinement + blocked paths/names).
Zero source-code scanning, zero regex, never forces any host or file (§18.2).
"""

import os
import sys

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load InfraBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load InfraBuilder: server_framework/core.py has not finished loading.")


class InfraBuilder:
    def __init__(self, project_root, agent_meta=None):
        if not project_root:
            raise core.BuilderError("InfraBuilder requires a project_root path.")
        self.project_root = os.path.abspath(project_root)
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.testament_path = core.project_path(self.project_root, core.INFRA_TESTAMENT)
        self._ops = []
        self._buffered_testament = []

    def _discard(self):
        self._ops = []
        self._buffered_testament = []

    def _resolve_safe_path(self, rel_or_abs):
        if not isinstance(rel_or_abs, str) or rel_or_abs.strip() == "":
            raise core.BuilderError("Infra path must be a non-empty string.")
        raw = rel_or_abs.strip()
        if os.path.isabs(raw):
            candidate = os.path.abspath(raw)
        else:
            candidate = os.path.abspath(os.path.join(self.project_root, raw))

        real_root = os.path.realpath(self.project_root)
        # Walk up until an existing ancestor is found so symlinks in any parent are caught.
        probe = candidate
        tail = []
        while not os.path.exists(probe):
            parent = os.path.dirname(probe)
            if parent == probe:
                break
            tail.append(os.path.basename(probe))
            probe = parent
        resolved = os.path.join(os.path.realpath(probe), *reversed(tail)) if tail else os.path.realpath(probe)
        try:
            common = os.path.commonpath([real_root, resolved])
        except ValueError:
            common = ""
        if common != real_root or resolved == real_root:
            raise core.BuilderError(
                f"Access denied for '{rel_or_abs}': path must stay strictly inside the project root."
            )

        rel = os.path.relpath(resolved, real_root).replace(os.sep, "/")
        parts = rel.split("/")
        basename = parts[-1]

        # Block the assets/ tree (§7.5, §18.1).
        if parts[0] == core.ASSETS_DIR:
            raise core.BuilderError(
                f"Access denied for '{rel}': InfraBuilder cannot touch the assets/ tree "
                f"(assets are owned exclusively by AssetsSubAgent)."
            )

        # Block component source files by exact suffix (§7.5, §18.1).
        for suffix in core.COMPONENT_SOURCE_SUFFIXES:
            if basename.endswith(suffix):
                raise core.BuilderError(
                    f"Access denied for '{rel}': InfraBuilder cannot touch component source files "
                    f"ending with '{suffix}'."
                )

        # Block all 13 framework files by exact name (§7.5, §18.1).
        if basename in core.FRAMEWORK_FILE_NAMES:
            raise core.BuilderError(
                f"Access denied for '{rel}': '{basename}' is a protected framework file."
            )

        return resolved, rel

    def _is_blocked(self, rel_path):
        try:
            self._resolve_safe_path(rel_path)
            return False
        except core.BuilderError:
            return True

    def list_infra_files(self):
        if not os.path.isdir(self.project_root):
            return []
        found = []
        for dirpath, dirnames, filenames in os.walk(self.project_root):
            # Prune blocked assets/ tree from traversal.
            rel_dir = os.path.relpath(dirpath, self.project_root).replace(os.sep, "/")
            if rel_dir == core.ASSETS_DIR or rel_dir.startswith(core.ASSETS_DIR + "/"):
                dirnames[:] = []
                continue
            dirnames[:] = sorted(d for d in dirnames if not (rel_dir == "." and d == core.ASSETS_DIR))
            for fname in sorted(filenames):
                rel = fname if rel_dir == "." else rel_dir + "/" + fname
                if not self._is_blocked(rel):
                    found.append(rel)
        return found

    def read(self, path):
        resolved, rel = self._resolve_safe_path(path)
        if not os.path.isfile(resolved):
            raise core.BuilderError(f"Infra file '{rel}' does not exist.")
        return core.read_text(resolved)

    def create(self, path, content, comment):
        comment = core.require_comment(comment, "create")
        if not isinstance(content, str):
            raise core.BuilderError("InfraBuilder.create requires string content.")
        resolved, rel = self._resolve_safe_path(path)
        self._ops.append({"op": "create", "resolved": resolved, "rel": rel, "content": content})
        self._buffered_testament.append({
            "action": "create",
            "path": rel,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    def edit(self, path, changes, comment):
        """Buffer an edit. `changes` may be full replacement str, a {old, new} dict, or list of {old, new}."""
        comment = core.require_comment(comment, "edit")
        resolved, rel = self._resolve_safe_path(path)
        if not isinstance(changes, (str, dict, list)):
            raise core.BuilderError(
                "InfraBuilder.edit requires changes as a string, {'old', 'new'} dict, or list of {'old', 'new'}."
            )
        self._ops.append({"op": "edit", "resolved": resolved, "rel": rel, "changes": changes})
        self._buffered_testament.append({
            "action": "edit",
            "path": rel,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    def delete(self, path, comment):
        comment = core.require_comment(comment, "delete")
        resolved, rel = self._resolve_safe_path(path)
        self._ops.append({"op": "delete", "resolved": resolved, "rel": rel})
        self._buffered_testament.append({
            "action": "delete",
            "path": rel,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    def _apply_changes(self, original, changes, rel):
        if isinstance(changes, str):
            return changes
        items = [changes] if isinstance(changes, dict) else changes
        text = original
        for item in items:
            if not isinstance(item, dict) or "old" not in item or "new" not in item:
                raise core.BuilderError(
                    f"Invalid edit change for '{rel}': each item must have 'old' and 'new' strings."
                )
            old = item["old"]
            new = item["new"]
            if not isinstance(old, str) or not isinstance(new, str) or old == "":
                raise core.BuilderError(
                    f"Invalid edit change for '{rel}': 'old' must be non-empty string and 'new' a string."
                )
            if old not in text:
                raise core.BuilderError(
                    f"Cannot edit '{rel}': target text was not found in the file."
                )
            text = text.replace(old, new, 1)
        return text

    def save(self):
        """Canonical save: validate all ops in memory -> write/delete files -> flush infra_testament + index."""
        try:
            # Simulate in-memory state so a bad op fails BEFORE any disk write.
            virtual = {}
            planned = []
            for op in self._ops:
                resolved, rel = self._resolve_safe_path(op["rel"])
                kind = op["op"]
                if kind == "create":
                    existed = (rel in virtual and virtual[rel] is not None) or (
                        rel not in virtual and os.path.exists(resolved)
                    )
                    if existed:
                        raise core.BuilderError(
                            f"Cannot create '{rel}': file already exists. Use edit() instead."
                        )
                    virtual[rel] = op["content"]
                    planned.append(("write", resolved, op["content"]))
                elif kind == "edit":
                    if rel in virtual:
                        current = virtual[rel]
                        if current is None:
                            raise core.BuilderError(f"Cannot edit '{rel}': file was deleted.")
                    elif os.path.isfile(resolved):
                        current = core.read_text(resolved)
                    else:
                        raise core.BuilderError(
                            f"Cannot edit '{rel}': file does not exist. Use create() instead."
                        )
                    updated = self._apply_changes(current, op["changes"], rel)
                    virtual[rel] = updated
                    planned.append(("write", resolved, updated))
                elif kind == "delete":
                    existed = (rel in virtual and virtual[rel] is not None) or (
                        rel not in virtual and os.path.isfile(resolved)
                    )
                    if not existed:
                        raise core.BuilderError(f"Cannot delete '{rel}': file does not exist.")
                    virtual[rel] = None
                    planned.append(("delete", resolved, None))

            for action, resolved, payload in planned:
                if action == "write":
                    core.write_text(resolved, payload)
                elif action == "delete":
                    core.remove_file(resolved)

            entries = list(self._buffered_testament)
            self._discard()
            core.flush_testament(self.project_root, self.testament_path, entries)
            return True
        except BaseException:
            self._discard()
            raise

    def show_imports_to_agent(self):
        """Read imports.json so InfraSubAgent can inspect declared backend libraries (§7.5)."""
        path = core.project_path(self.project_root, core.IMPORTS)
        return core.read_json(path, default={}) or {}

    def draft_requirements_from_imports(self):
        """Suggestion ONLY — excludes real stdlib via sys.stdlib_module_names; never auto-writes (§7.5)."""
        imports = self.show_imports_to_agent()
        stdlib = sys.stdlib_module_names
        third_party = set()
        for libs in imports.values():
            if not isinstance(libs, list):
                continue
            for lib in libs:
                if not isinstance(lib, str) or lib.strip() == "":
                    continue
                top_level = lib.strip().split(".", 1)[0]
                if top_level and top_level not in stdlib:
                    third_party.add(top_level)
        return sorted(third_party)
