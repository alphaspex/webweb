# >>> AGENT_GUIDE
# ShapeBuilder (framework/shape_builder.py) -> generates pages/<page>/<c>/<c>_shape.js + registry + graph
# Methods:
#   read() · listFunctions() · editFunction(name, code, declarations, comment) · remake(comment) · save()
#   parseSVG(filePath, comment) · parseSVGFrames(filePaths, comment) · parseHTML(html, comment)
# declarations: {"elements": [{"kind":"html"|"svg"|"canvas","id":...}], "renders": [containerId],
#   "assets": [assetId], "exposes": [{"name":...,"comment":...}], "hitTest": bool, "refs": [fnName], "intent": "..."}
# Example:
#   b = ShapeBuilder(".../pages/home/btn/btn_shape.js")
#   b.editFunction("draw", "(ctx) => { const el = ctx.html('button','b1',{},'Go'); ctx.expose('setText', (t)=>{ el.textContent=t; }, 'set label'); ctx.render('app-root'); }",
#     {"elements": [{"kind": "html", "id": "b1"}], "exposes": [{"name": "setText", "comment": "set label"}]}, "init")
#   b.save()
# Do: call ctx.html/svg/canvas BEFORE ctx.render(containerId); declare every canvas hitTest, asset(id), and expose(name, comment).
# Do: in generated JS, call ctx.expose(name, fn, comment) matching your declared expose names; use only ctx.html/svg/canvas/asset/render/expose/hitTest/ref.
# Don't: add events, fetch, bridge access, other components, eval/Function, or dynamic imports.
# .save() rejects: empty comment, canvas without hitTest, missing asset or asset with lives_on=="server", unknown ref.
# <<< AGENT_GUIDE
"""ShapeBuilder (§6.2) — Python builder that GENERATES <component>_shape.js.

Never executes JavaScript. Never scans JS source. Zero regex.
"""

import copy
import json
import os
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

try:
    from server_framework import core
except ImportError as exc:
    raise RuntimeError(
        "Cannot load ShapeBuilder: server_framework/core.py is missing. Load core.py first."
    ) from exc
if not getattr(core, "CORE_LOADED", False):
    raise RuntimeError("Cannot load ShapeBuilder: server_framework/core.py has not finished loading.")


def _strip_ns(tag):
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _safe_fn_suffix(text):
    out = []
    for ch in text:
        if ch.isalnum() or ch == "_":
            out.append(ch)
        else:
            out.append("_")
    result = "".join(out).strip("_") or "item"
    if result[0].isdigit():
        result = "n_" + result
    return result


def _parse_svg_file(file_path, frame_index=None):
    if not isinstance(file_path, str) or file_path.strip() == "":
        raise core.BuilderError("SVG file path must be a non-empty string.")
    if not os.path.isfile(file_path):
        raise core.BuilderError(f"SVG file not found: '{file_path}'.")
    raw = core.read_text(file_path)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise core.BuilderError(f"SVG parsererror in '{file_path}': {exc}") from exc
    if _strip_ns(root.tag).lower() != "svg":
        raise core.BuilderError(
            f"SVG parsererror in '{file_path}': root element must be <svg>, got <{_strip_ns(root.tag)}>."
        )
    paths = []
    base_props = dict(root.attrib)
    if frame_index is not None:
        base_props["frameIndex"] = frame_index
    for idx, elem in enumerate(root.iter()):
        tag = _strip_ns(elem.tag).lower()
        if tag == "svg":
            continue
        attrs = dict(elem.attrib)
        if frame_index is not None:
            attrs["frameIndex"] = frame_index
        paths.append({
            "tag": tag,
            "id": attrs.get("id") or f"svg_el_{idx}",
            "d": attrs.get("d", ""),
            "props": attrs,
            "text": (elem.text or "").strip(),
        })
    return {
        "svgProps": base_props,
        "items": paths,
    }


class _BodyChildrenHTMLParser(HTMLParser):
    """Lenient HTML parser extracting top-level body children only (§6.2)."""

    VOID_TAGS = frozenset((
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    ))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._has_body = False
        self._in_body = False
        self._depth = 0
        self._current = None
        self._stack = []
        self.body_children = []
        self.fragment_children = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "body":
            self._has_body = True
            self._in_body = True
            self._stack = []
            return
        if self._has_body and not self._in_body:
            return
        node = {
            "tag": t,
            "props": {k: (v if v is not None else "") for k, v in attrs},
            "content": "",
            "children": [],
        }
        if not self._stack:
            target = self.body_children if self._has_body else self.fragment_children
            target.append(node)
        else:
            self._stack[-1]["children"].append(node)
        if t not in self.VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        t = tag.lower()
        if self._has_body and not self._in_body:
            return
        node = {
            "tag": t,
            "props": {k: (v if v is not None else "") for k, v in attrs},
            "content": "",
            "children": [],
        }
        if not self._stack:
            target = self.body_children if self._has_body else self.fragment_children
            target.append(node)
        else:
            self._stack[-1]["children"].append(node)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "body":
            self._in_body = False
            self._stack = []
            return
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i]["tag"] == t:
                del self._stack[i:]
                break

    def handle_data(self, data):
        if self._stack and data:
            self._stack[-1]["content"] += data

    def result(self):
        return self.body_children if self._has_body else self.fragment_children


class ShapeBuilder:
    def __init__(self, file_path, agent_meta=None):
        root, page, component, comp_dir, abs_path = core.derive_frontend_context(file_path, "_shape.js")
        self.project_root = root
        self.page = page
        self.component = component
        self.comp_dir = comp_dir
        self.file_path = abs_path
        self.agent_meta = dict(agent_meta) if agent_meta else {}
        self.testament_path = os.path.join(self.comp_dir, core.SHAPE_TESTAMENT)
        self._load_state()

    def _load_state(self):
        self._functions = {}       # name -> wrapped JS source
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
        # Trivial wrapper embeds the agent's JS function verbatim (§5); zero scanning, zero execution.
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

    def _resolve_input_path(self, file_path):
        if os.path.isabs(file_path):
            return file_path
        return core.project_path(self.project_root, file_path)

    def parseSVG(self, filePath, comment):
        """Parse an SVG file (hard-fail if missing or parsererror) into a self-contained JS function (§6.2)."""
        comment = core.require_comment(comment, "parseSVG")
        resolved = self._resolve_input_path(filePath)
        parsed = _parse_svg_file(resolved)
        stem = _safe_fn_suffix(os.path.splitext(os.path.basename(resolved))[0])
        fn_name = f"parsedSvg_{stem}"
        baked = json.dumps(parsed, ensure_ascii=False)
        agent_code = (
            "(ctx) => {\n"
            f"  const data = {baked};\n"
            "  for (const item of data.items) {\n"
            "    ctx.svg(item.id, item.d, item.props);\n"
            "  }\n"
            "  return data;\n"
            "}"
        )
        elements = [
            {"kind": "svg", "id": item["id"], "props": item["props"]}
            for item in parsed["items"]
        ]
        self.editFunction(fn_name, agent_code, {"elements": elements, "intent": f"parsed SVG from {filePath}"}, comment)
        return fn_name

    def parseSVGFrames(self, filePaths, comment):
        """Parse multiple SVG frames with explicit frameIndex in props (§6.2)."""
        comment = core.require_comment(comment, "parseSVGFrames")
        if not isinstance(filePaths, list) or len(filePaths) == 0:
            raise core.BuilderError("parseSVGFrames requires a non-empty list of SVG file paths.")
        frames = []
        elements = []
        for idx, path in enumerate(filePaths):
            resolved = self._resolve_input_path(path)
            parsed = _parse_svg_file(resolved, frame_index=idx)
            frames.append({"frameIndex": idx, "svgProps": parsed["svgProps"], "items": parsed["items"]})
            for item in parsed["items"]:
                elements.append({
                    "kind": "svg",
                    "id": f"frame_{idx}_{item['id']}",
                    "props": item["props"],
                })
        stem = _safe_fn_suffix(os.path.splitext(os.path.basename(filePaths[0]))[0])
        fn_name = f"parsedSvgFrames_{stem}"
        baked = json.dumps(frames, ensure_ascii=False)
        agent_code = (
            "(ctx) => {\n"
            f"  const frames = {baked};\n"
            "  for (const frame of frames) {\n"
            "    for (const item of frame.items) {\n"
            "      ctx.svg('frame_' + frame.frameIndex + '_' + item.id, item.d, item.props);\n"
            "    }\n"
            "  }\n"
            "  return frames;\n"
            "}"
        )
        self.editFunction(
            fn_name,
            agent_code,
            {"elements": elements, "intent": f"parsed {len(frames)} SVG frames"},
            comment,
        )
        return fn_name

    def parseHTML(self, html, comment):
        """Lenient HTML import extracting top-level body children only (§6.2)."""
        comment = core.require_comment(comment, "parseHTML")
        if not isinstance(html, str):
            raise core.BuilderError("parseHTML requires an HTML string.")
        parser = _BodyChildrenHTMLParser()
        parser.feed(html)
        parser.close()
        nodes = parser.result()
        fn_name = f"parsedHtml_{self.component}"
        baked = json.dumps(nodes, ensure_ascii=False)
        agent_code = (
            "(ctx) => {\n"
            f"  const nodes = {baked};\n"
            "  nodes.forEach((node, idx) => {\n"
            "    const id = (node.props && node.props.id) || ('html_' + idx);\n"
            "    ctx.html(node.tag, id, node.props || {}, node.content || '');\n"
            "  });\n"
            "  return nodes;\n"
            "}"
        )
        elements = [
            {
                "kind": "html",
                "tag": node["tag"],
                "id": node["props"].get("id") or f"html_{idx}",
                "props": node["props"],
            }
            for idx, node in enumerate(nodes)
        ]
        self.editFunction(fn_name, agent_code, {"elements": elements, "intent": "parsed HTML import"}, comment)
        return fn_name

    def _collect_elements(self, decl):
        collected = []
        raw_elements = decl.get("elements", [])
        if not isinstance(raw_elements, list):
            raise core.BuilderError("Shape 'elements' declaration must be a list.")
        collected.extend(copy.deepcopy(raw_elements))
        for kind in ("html", "svg", "canvas"):
            if kind in decl and decl[kind] is not None:
                items = decl[kind]
                if not isinstance(items, list):
                    raise core.BuilderError(f"Shape '{kind}' declaration must be a list.")
                for entry in items:
                    item = copy.deepcopy(entry) if isinstance(entry, dict) else {"id": str(entry)}
                    item["kind"] = kind
                    collected.append(item)
        return collected

    def _validate(self):
        elements = []
        assets = []
        capabilities = {}
        has_canvas = False
        has_hit_test = False
        intents = []
        all_refs = []

        for fn_name in self._order:
            decl = self._declarations.get(fn_name) or {}
            fn_elements = self._collect_elements(decl)
            for el in fn_elements:
                if not isinstance(el, dict) or el.get("kind") not in ("html", "svg", "canvas"):
                    raise core.BuilderError(
                        f"Shape element in '{fn_name}' must be a dict with kind 'html', 'svg', or 'canvas'."
                    )
                if el["kind"] == "canvas":
                    has_canvas = True
                elements.append(el)

            if decl.get("hitTest"):
                has_hit_test = True

            raw_assets = decl.get("assets", [])
            if not isinstance(raw_assets, list):
                raise core.BuilderError(f"Shape '{fn_name}' 'assets' must be a list of asset IDs.")
            for aid in raw_assets:
                if not isinstance(aid, str) or aid.strip() == "":
                    raise core.BuilderError(f"Shape '{fn_name}' contains an empty asset ID.")
                if aid.strip() not in assets:
                    assets.append(aid.strip())

            raw_exposes = decl.get("exposes", [])
            if not isinstance(raw_exposes, list):
                raise core.BuilderError(f"Shape '{fn_name}' 'exposes' must be a list.")
            for exp in raw_exposes:
                if not isinstance(exp, dict):
                    raise core.BuilderError(
                        f"Each expose in '{fn_name}' must be a dict {{'name': ..., 'comment': ...}}."
                    )
                ename = exp.get("name")
                ecomment = exp.get("comment")
                if not isinstance(ename, str) or ename.strip() == "":
                    raise core.BuilderError(f"Shape '{fn_name}' has an expose with an empty name.")
                if not isinstance(ecomment, str) or ecomment.strip() == "":
                    raise core.BuilderError(
                        f"Shape expose '{ename}' requires a non-empty comment explaining the capability."
                    )
                capabilities[ename.strip()] = {"comment": ecomment.strip()}

            if isinstance(decl.get("intent"), str) and decl["intent"].strip():
                intents.append(decl["intent"].strip())

            raw_refs = decl.get("refs", [])
            if not isinstance(raw_refs, list):
                raise core.BuilderError(f"Shape '{fn_name}' 'refs' must be a list of function names.")
            all_refs.extend(raw_refs)

        # §6.2 / §18.1: canvas without hitTest -> reject.
        if has_canvas and not has_hit_test:
            raise core.BuilderError(
                f"Cannot save '{self.component}_shape.js': a canvas element was declared without hitTest. "
                f"Declare hitTest (hitTest: true) whenever a shape uses canvas."
            )
        # §6.6: hitTest registers as capability 'hitTest' (reachable via shapeQuery).
        if has_hit_test and "hitTest" not in capabilities:
            capabilities["hitTest"] = {"comment": "Canvas hitTest capability"}

        # §6.2 / §8 / §18.1: asset(id) must exist AND lives_on in {ui, both}.
        if assets:
            manifest_path = core.project_path(self.project_root, core.ASSETS_MANIFEST)
            manifest = core.read_json(manifest_path, default={}) or {}
            for aid in assets:
                if aid not in manifest:
                    raise core.BuilderError(
                        f"Cannot reference asset '{aid}' in '{self.component}_shape.js': "
                        f"asset '{aid}' does not exist in assets.json. Have AssetsSubAgent create or claim it first."
                    )
                lives_on = manifest[aid].get("lives_on")
                if lives_on not in ("ui", "both"):
                    raise core.BuilderError(
                        f"Cannot reference asset '{aid}' in '{self.component}_shape.js': "
                        f"asset '{aid}' has lives_on='{lives_on}', which is private to the server. "
                        f"UI shapes may only reference assets with lives_on in ('ui', 'both')."
                    )

        # §6.2: ref(fnName) own file only.
        for ref_name in all_refs:
            if ref_name not in self._functions:
                raise core.BuilderError(
                    f"Invalid ref('{ref_name}'): function '{ref_name}' is not defined in '{self.component}_shape.js'."
                )

        return {
            "capabilities": capabilities,
            "visual": {
                "elements": elements,
                "intent": "; ".join(intents),
                "assets": assets,
            },
        }

    def save(self):
        """Canonical save: validate -> write _shape.js -> registry.capabilities -> graph.visual -> flush testament."""
        try:
            summary = self._validate()
            blocks = [(name, self._functions[name]) for name in self._order]
            content = core.compose_file([], blocks, core.JS)
            core.write_text(self.file_path, content)

            # Update registry.json (merge, no clobber on signals).
            reg_path = core.project_path(self.project_root, core.REGISTRY)
            reg = core.read_json(reg_path, default={}) or {}
            comp_reg = reg.get(self.component) or {}
            comp_reg["capabilities"] = summary["capabilities"]
            comp_reg.setdefault("signals", {})
            reg[self.component] = comp_reg
            core.write_json(reg_path, reg)

            # Update graph.json (merge, no clobber on behavior/wiring).
            graph_path = core.project_path(self.project_root, core.GRAPH)
            graph = core.read_json(graph_path, default={}) or {}
            comp_graph = graph.get(self.component) or {}
            comp_graph["visual"] = summary["visual"]
            graph[self.component] = comp_graph
            core.write_json(graph_path, graph)

            entries = list(self._buffered_testament)
            self._buffered_testament = []
            core.flush_testament(self.project_root, self.testament_path, entries)
            return summary
        except BaseException:
            self._load_state()
            raise
