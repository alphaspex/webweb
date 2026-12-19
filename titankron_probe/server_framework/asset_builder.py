# >>> AGENT_GUIDE
# AssetBuilder (server_framework/asset_builder.py) -> writes assets/*, assets.json, asset_testament.json
# Methods:
#   list_pending_assets() · list_assets() · read_asset_record(asset_id)
#   claim_pending(pending_filename, asset_id, description, lives_on, comment, component=None, asset_type=None)
#   create_text_asset(asset_id, content, asset_type, description, lives_on, comment, component=None, filename=None)
#   create_binary_asset(asset_id, data_bytes, asset_type, description, lives_on, comment, component=None, filename=None)
#   update_asset(asset_id, comment, content=None, data_bytes=None, description=None, lives_on=None)
#   promote_to_shared(asset_id, comment) · delete_asset(asset_id, comment) · save()
# Example:
#   b = AssetBuilder(project_root)
#   b.create_text_asset("hero_copy", "Hello", "txt", "Hero text", "ui", "add hero copy", component="hero")
#   b.save()
# Do: place reusable files in assets/shared/ (component=None) and single-component files in assets/<component>/.
# Do: supply a non-empty description, valid lives_on ("ui" | "server" | "both"), and a testament comment.
# Don't: touch files outside assets/ or call fetch_or_generate_media (OPEN, not approved).
# .save() rejects: duplicate asset_id, missing description, invalid lives_on, missing pending file, empty comment.
# <<< AGENT_GUIDE
"""AssetBuilder (§8) — AssetsSubAgent's builder for the universal assets pool."""

import copy
import os
import shutil

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load AssetBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load AssetBuilder: server_framework/core.py has not finished loading.")

VALID_LIVES_ON = ("ui", "server", "both")


def _clean_id(asset_id):
    if not isinstance(asset_id, str) or asset_id.strip() == "":
        raise core.BuilderError("Asset id is mandatory and must be a non-empty string.")
    cleaned = asset_id.strip()
    for bad in ("/", "\\", "..", "\x00"):
        if bad in cleaned:
            raise core.BuilderError(
                f"Invalid asset id '{asset_id}': must not contain path separators or '..'."
            )
    return cleaned


def _clean_segment(value, label):
    if not isinstance(value, str) or value.strip() == "":
        raise core.BuilderError(f"{label} must be a non-empty string.")
    cleaned = value.strip()
    for bad in ("/", "\\", "..", "\x00"):
        if bad in cleaned:
            raise core.BuilderError(f"Invalid {label} '{value}': must be a single safe name.")
    return cleaned


def _validate_lives_on(lives_on):
    if lives_on not in VALID_LIVES_ON:
        raise core.BuilderError(
            f"Invalid lives_on '{lives_on}': must be one of {VALID_LIVES_ON}. "
            f"The Architect decides placement (ui, server, or both)."
        )
    return lives_on


def _validate_description(description):
    if not isinstance(description, str) or description.strip() == "":
        raise core.BuilderError(
            "Asset description is mandatory on create. Supply a short human/agent-readable note."
        )
    return description.strip()


def _infer_type(filename, explicit_type):
    if isinstance(explicit_type, str) and explicit_type.strip() != "":
        return explicit_type.strip().lstrip(".").lower()
    if "." in filename:
        return filename.rsplit(".", 1)[1].strip().lower() or "bin"
    return "bin"


class AssetBuilder:
    def __init__(self, project_root, agent_meta=None):
        if not project_root:
            raise core.BuilderError("AssetBuilder requires a project_root path.")
        self.project_root = os.path.abspath(project_root)
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.assets_dir = core.project_path(self.project_root, core.ASSETS_DIR)
        self.pending_dir = core.project_path(self.project_root, core.ASSETS_PENDING_DIR)
        self.manifest_path = core.project_path(self.project_root, core.ASSETS_MANIFEST)
        self.testament_path = core.project_path(self.project_root, core.ASSET_TESTAMENT)
        self._manifest = copy.deepcopy(core.read_json(self.manifest_path, default={}) or {})
        self._ops = []
        self._buffered_testament = []

    def _reset_from_disk(self):
        self._manifest = copy.deepcopy(core.read_json(self.manifest_path, default={}) or {})
        self._ops = []
        self._buffered_testament = []

    def _confine_asset_path(self, rel_path):
        abs_path = core.project_path(self.project_root, rel_path)
        parent = os.path.dirname(abs_path)
        assets_real = os.path.realpath(self.assets_dir)
        # Ensure assets/ exists virtually for confinement check without touching disk yet.
        parent_check = os.path.realpath(parent) if os.path.exists(parent) else os.path.abspath(parent)
        assets_check = assets_real if os.path.exists(self.assets_dir) else os.path.abspath(self.assets_dir)
        try:
            common = os.path.commonpath([assets_check, parent_check])
        except ValueError:
            common = ""
        if common != assets_check:
            raise core.BuilderError(
                f"Asset path '{rel_path}' escapes the project's assets/ directory."
            )
        return abs_path

    def _target_rel_path(self, component, filename):
        safe_file = _clean_segment(filename, "filename")
        if component is None or str(component).strip() == "":
            return core.ASSETS_SHARED_DIR + "/" + safe_file
        safe_comp = _clean_segment(component, "component")
        if safe_comp in ("pending", "shared"):
            if safe_comp == "shared":
                return core.ASSETS_SHARED_DIR + "/" + safe_file
            raise core.BuilderError("Cannot place a claimed asset into assets/pending/.")
        return core.ASSETS_DIR + "/" + safe_comp + "/" + safe_file

    def list_pending_assets(self):
        if not os.path.isdir(self.pending_dir):
            return []
        names = [
            entry for entry in sorted(os.listdir(self.pending_dir))
            if os.path.isfile(os.path.join(self.pending_dir, entry))
        ]
        return names

    def list_assets(self):
        return copy.deepcopy(self._manifest)

    def read_asset_record(self, asset_id):
        key = _clean_id(asset_id)
        if key not in self._manifest:
            raise core.BuilderError(f"Asset '{key}' does not exist in assets.json.")
        return copy.deepcopy(self._manifest[key])

    def claim_pending(
        self, pending_filename, asset_id, description, lives_on, comment,
        component=None, asset_type=None,
    ):
        comment = core.require_comment(comment, "claim_pending")
        safe_pending = _clean_segment(pending_filename, "pending_filename")
        key = _clean_id(asset_id)
        if key in self._manifest:
            raise core.BuilderError(
                f"Cannot claim asset '{key}': an asset with id '{key}' already exists (ids must be unique)."
            )
        desc = _validate_description(description)
        placement = _validate_lives_on(lives_on)
        src_path = os.path.join(self.pending_dir, safe_pending)
        if not os.path.isfile(src_path) or not core.is_inside(self.pending_dir, src_path):
            raise core.BuilderError(
                f"Pending file '{safe_pending}' was not found inside assets/pending/."
            )
        rel_path = self._target_rel_path(component, safe_pending)
        self._confine_asset_path(rel_path)
        inferred_type = _infer_type(safe_pending, asset_type)
        record = {
            "id": key,
            "type": inferred_type,
            "description": desc,
            "path": rel_path,
            "lives_on": placement,
            "used_by": [],
            "version": 1,
        }
        self._manifest[key] = record
        self._ops.append({"op": "move", "src": src_path, "dst_rel": rel_path})
        self._buffered_testament.append({
            "action": "claim_pending",
            "asset_id": key,
            "path": rel_path,
            "lives_on": placement,
            "version": 1,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })
        return copy.deepcopy(record)

    def create_text_asset(
        self, asset_id, content, asset_type, description, lives_on, comment,
        component=None, filename=None,
    ):
        comment = core.require_comment(comment, "create_text_asset")
        key = _clean_id(asset_id)
        if key in self._manifest:
            raise core.BuilderError(
                f"Cannot create asset '{key}': an asset with id '{key}' already exists (ids must be unique)."
            )
        if not isinstance(content, str):
            raise core.BuilderError("create_text_asset requires string content.")
        desc = _validate_description(description)
        placement = _validate_lives_on(lives_on)
        clean_type = _infer_type(filename or "", asset_type)
        target_name = filename or f"{key}.{clean_type}"
        rel_path = self._target_rel_path(component, target_name)
        self._confine_asset_path(rel_path)
        record = {
            "id": key,
            "type": clean_type,
            "description": desc,
            "path": rel_path,
            "lives_on": placement,
            "used_by": [],
            "version": 1,
        }
        self._manifest[key] = record
        self._ops.append({"op": "write_text", "dst_rel": rel_path, "content": content})
        self._buffered_testament.append({
            "action": "create",
            "asset_id": key,
            "path": rel_path,
            "lives_on": placement,
            "version": 1,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })
        return copy.deepcopy(record)

    def create_binary_asset(
        self, asset_id, data_bytes, asset_type, description, lives_on, comment,
        component=None, filename=None,
    ):
        comment = core.require_comment(comment, "create_binary_asset")
        key = _clean_id(asset_id)
        if key in self._manifest:
            raise core.BuilderError(
                f"Cannot create asset '{key}': an asset with id '{key}' already exists (ids must be unique)."
            )
        if not isinstance(data_bytes, (bytes, bytearray)):
            raise core.BuilderError("create_binary_asset requires bytes content.")
        desc = _validate_description(description)
        placement = _validate_lives_on(lives_on)
        clean_type = _infer_type(filename or "", asset_type)
        target_name = filename or f"{key}.{clean_type}"
        rel_path = self._target_rel_path(component, target_name)
        self._confine_asset_path(rel_path)
        record = {
            "id": key,
            "type": clean_type,
            "description": desc,
            "path": rel_path,
            "lives_on": placement,
            "used_by": [],
            "version": 1,
        }
        self._manifest[key] = record
        self._ops.append({"op": "write_bytes", "dst_rel": rel_path, "data": bytes(data_bytes)})
        self._buffered_testament.append({
            "action": "create",
            "asset_id": key,
            "path": rel_path,
            "lives_on": placement,
            "version": 1,
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })
        return copy.deepcopy(record)

    def update_asset(
        self, asset_id, comment, content=None, data_bytes=None, description=None, lives_on=None,
    ):
        comment = core.require_comment(comment, "update_asset")
        key = _clean_id(asset_id)
        if key not in self._manifest:
            raise core.BuilderError(f"Cannot update asset '{key}': asset does not exist in assets.json.")
        if content is not None and data_bytes is not None:
            raise core.BuilderError("Pass either content (text) or data_bytes (binary), not both.")
        record = self._manifest[key]
        if description is not None:
            record["description"] = _validate_description(description)
        if lives_on is not None:
            record["lives_on"] = _validate_lives_on(lives_on)
        if content is not None:
            if not isinstance(content, str):
                raise core.BuilderError("update_asset content must be a string.")
            self._ops.append({"op": "write_text", "dst_rel": record["path"], "content": content})
        elif data_bytes is not None:
            if not isinstance(data_bytes, (bytes, bytearray)):
                raise core.BuilderError("update_asset data_bytes must be bytes.")
            self._ops.append({"op": "write_bytes", "dst_rel": record["path"], "data": bytes(data_bytes)})
        record["version"] = int(record.get("version", 1)) + 1
        self._buffered_testament.append({
            "action": "update",
            "asset_id": key,
            "path": record["path"],
            "lives_on": record["lives_on"],
            "version": record["version"],
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })
        return copy.deepcopy(record)

    def promote_to_shared(self, asset_id, comment):
        comment = core.require_comment(comment, "promote_to_shared")
        key = _clean_id(asset_id)
        if key not in self._manifest:
            raise core.BuilderError(f"Cannot promote asset '{key}': asset does not exist.")
        record = self._manifest[key]
        old_rel = record["path"]
        if old_rel.startswith(core.ASSETS_SHARED_DIR + "/"):
            raise core.BuilderError(f"Asset '{key}' is already in assets/shared/.")
        filename = old_rel.rsplit("/", 1)[-1]
        new_rel = core.ASSETS_SHARED_DIR + "/" + filename
        self._confine_asset_path(new_rel)
        src_abs = self._confine_asset_path(old_rel)
        record["path"] = new_rel
        record["version"] = int(record.get("version", 1)) + 1
        self._ops.append({"op": "move", "src": src_abs, "dst_rel": new_rel})
        self._buffered_testament.append({
            "action": "promote_to_shared",
            "asset_id": key,
            "from_path": old_rel,
            "path": new_rel,
            "version": record["version"],
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })
        return copy.deepcopy(record)

    def delete_asset(self, asset_id, comment):
        comment = core.require_comment(comment, "delete_asset")
        key = _clean_id(asset_id)
        if key not in self._manifest:
            raise core.BuilderError(f"Cannot delete asset '{key}': asset does not exist.")
        record = self._manifest.pop(key)
        self._ops.append({"op": "delete", "dst_rel": record["path"]})
        self._buffered_testament.append({
            "action": "delete",
            "asset_id": key,
            "path": record["path"],
            "comment": comment,
            "timestamp": core.now(),
            "agent": self.agent_meta,
        })

    def fetch_or_generate_media(self, *args, **kwargs):
        raise core.BuilderError(
            "fetch_or_generate_media is an OPEN blueprint item (§8, §19 OPEN #2) and is not approved."
        )

    def _validate_all(self):
        for key, rec in self._manifest.items():
            _clean_id(key)
            _validate_description(rec.get("description"))
            _validate_lives_on(rec.get("lives_on"))
            if not isinstance(rec.get("path"), str) or not rec["path"].startswith(core.ASSETS_DIR + "/"):
                raise core.BuilderError(f"Asset '{key}' has an invalid path '{rec.get('path')}'.")
            self._confine_asset_path(rec["path"])
        # Pre-check move sources exist before mutating anything on disk.
        created_rel = set()
        for op in self._ops:
            if op["op"] in ("write_text", "write_bytes"):
                created_rel.add(op["dst_rel"])
            elif op["op"] == "move":
                src_rel = core.relative_to_root(self.project_root, op["src"])
                if not os.path.isfile(op["src"]) and src_rel not in created_rel:
                    raise core.BuilderError(f"Asset source file is missing: '{op['src']}'.")
                created_rel.add(op["dst_rel"])

    def save(self):
        """Canonical save: validate -> file ops -> assets.json -> flush asset_testament + index."""
        try:
            self._validate_all()
            for op in self._ops:
                kind = op["op"]
                dst_abs = self._confine_asset_path(op["dst_rel"])
                if kind == "write_text":
                    core.write_text(dst_abs, op["content"])
                elif kind == "write_bytes":
                    core.write_bytes(dst_abs, op["data"])
                elif kind == "move":
                    core.ensure_dir(os.path.dirname(dst_abs))
                    shutil.move(op["src"], dst_abs)
                elif kind == "delete":
                    core.remove_file(dst_abs)
            core.write_json(self.manifest_path, self._manifest)
            entries = list(self._buffered_testament)
            self._ops = []
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return copy.deepcopy(self._manifest)
        except BaseException:
            self._reset_from_disk()
            raise
