/**
 * engine.js — JS browser runtime engine (§6.6). Stays JavaScript.
 *
 * boot(pageName):
 *   1. Read placement_graph
 *   2. Load shared components allowed for pageName FIRST
 *   3. Then load page-local components for pageName
 *   4. Per component: shape -> action -> bridge (missing action/bridge safe)
 *   5. Execute marked functions via core.loadFunctions (FINALIZED C-4: each
 *      marked function called once with ctx in file order; helpers reachable via ref)
 *
 * DOM operations are guarded (headless-safe). Cross-component calls go ONLY
 * through live registered capabilities. Zero regex anywhere (§4).
 */
(function (root) {
  "use strict";

  const Core = root.IsolatedFrameworkCore;
  if (!Core || !Core.CORE_LOADED) {
    throw new Error("Cannot load framework/engine.js: framework/core.js must be loaded first.");
  }
  const BusLib = root.IsolatedFrameworkBus;

  function hasDom() {
    return typeof document !== "undefined" && document !== null && typeof document.createElement === "function";
  }

  function isAsciiLetter(code) {
    return (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
  }

  /**
   * Plain-string HTML markup detector (zero regex, §4).
   * Matches strings like "<style>...", "<div>...", "<!-- ... -->", "</p>" while
   * keeping math/plain strings like "2 < 5 and 8 > 3" as plain textContent.
   */
  function looksLikeHtmlMarkup(text) {
    if (typeof text !== "string" || text.length < 3) {
      return false;
    }
    const lt = text.indexOf("<");
    if (lt === -1 || lt + 1 >= text.length) {
      return false;
    }
    const gt = text.indexOf(">", lt + 1);
    if (gt === -1) {
      return false;
    }
    const nextCode = text.charCodeAt(lt + 1);
    return isAsciiLetter(nextCode) || nextCode === 47 || nextCode === 33; // A-Z, a-z, '/', '!'
  }

  function sanitizeDomTree(rootNode) {
    if (!rootNode || !rootNode.childNodes) {
      return;
    }
    const children = [];
    for (let i = 0; i < rootNode.childNodes.length; i += 1) {
      children.push(rootNode.childNodes[i]);
    }
    for (let i = 0; i < children.length; i += 1) {
      const child = children[i];
      if (!child || child.nodeType !== 1) {
        continue;
      }
      const tagUpper = String(child.tagName || "").toUpperCase();
      if (tagUpper === "SCRIPT") {
        if (child.parentNode) {
          child.parentNode.removeChild(child);
        }
        continue;
      }
      if (child.attributes && child.attributes.length > 0) {
        const toRemove = [];
        for (let a = 0; a < child.attributes.length; a += 1) {
          const attr = child.attributes[a];
          const attrName = String(attr.name || "").toLowerCase();
          const attrVal = String(attr.value || "").trim().toLowerCase();
          if (attrName.startsWith("on")) {
            toRemove.push(attr.name);
          } else if (
            (attrName === "href" || attrName === "src" || attrName === "action" || attrName === "formaction") &&
            (attrVal.startsWith("javascript:") || attrVal.startsWith("vbscript:"))
          ) {
            toRemove.push(attr.name);
          }
        }
        for (let r = 0; r < toRemove.length; r += 1) {
          child.removeAttribute(toRemove[r]);
        }
      }
      sanitizeDomTree(child);
    }
  }

  function appendSanitizedMarkup(parentEl, htmlString) {
    if (!parentEl || !hasDom()) {
      return;
    }
    const tpl = document.createElement("template");
    if (tpl && tpl.content && typeof tpl.innerHTML === "string") {
      tpl.innerHTML = String(htmlString);
      sanitizeDomTree(tpl.content);
      parentEl.appendChild(tpl.content);
      return;
    }
    const wrapper = document.createElement("div");
    wrapper.innerHTML = String(htmlString);
    sanitizeDomTree(wrapper);
    while (wrapper.firstChild) {
      parentEl.appendChild(wrapper.firstChild);
    }
  }

  function isDomNode(val) {
    return typeof Node !== "undefined" && val instanceof Node;
  }

  function applyProps(el, props) {
    if (!el || !props || typeof props !== "object") {
      return;
    }
    const keys = Object.keys(props);
    for (let i = 0; i < keys.length; i += 1) {
      const k = keys[i];
      const v = props[k];
      if (k === "style" && v && typeof v === "object") {
        const sk = Object.keys(v);
        for (let j = 0; j < sk.length; j += 1) {
          el.style[sk[j]] = v[sk[j]];
        }
      } else if (k === "className") {
        el.setAttribute("class", String(v));
      } else if ((k === "innerHTML" || k === "html") && typeof v === "string") {
        el.textContent = "";
        appendSanitizedMarkup(el, v);
      } else if (k === "textContent" && v !== undefined && v !== null) {
        el.textContent = String(v);
      } else if (typeof v === "boolean") {
        if (v) {
          el.setAttribute(k, "");
        } else {
          el.removeAttribute(k);
        }
        try {
          el[k] = v;
        } catch (_e) {}
      } else if (v !== undefined && v !== null) {
        el.setAttribute(k, String(v));
        if (k === "value") {
          try {
            el.value = String(v);
          } catch (_e) {}
        }
      }
    }
  }

  function createEngine(options) {
    const opts = options || {};
    const capabilities = {}; // component -> { methodName: fn }
    let activeBus = opts.bus || null;

    function getCapability(component, method) {
      if (capabilities[component] && typeof capabilities[component][method] === "function") {
        return capabilities[component][method];
      }
      return null;
    }

    function ensureBus(registry) {
      if (!activeBus) {
        if (!BusLib) {
          throw new Error("framework/bus.js must be loaded before Engine.boot() if no bus is supplied.");
        }
        activeBus = BusLib.createBus({
          registry: registry || {},
          fetchImpl: opts.fetchImpl,
          logSink: opts.logSink,
          getCapability: getCapability,
        });
      }
      return activeBus;
    }

    function makeShapeCtx(component, fns) {
      const ownElements = [];
      const ownById = {};
      if (!capabilities[component]) {
        capabilities[component] = {};
      }

      function attachContent(node, tagLower, content) {
        if (content === undefined || content === null) {
          return;
        }
        if (isDomNode(content)) {
          node.appendChild(content);
          return;
        }
        if (Array.isArray(content)) {
          for (let i = 0; i < content.length; i += 1) {
            attachContent(node, tagLower, content[i]);
          }
          return;
        }
        const text = String(content);
        if (
          tagLower === "style" ||
          tagLower === "textarea" ||
          tagLower === "script" ||
          tagLower === "code" ||
          tagLower === "pre"
        ) {
          node.textContent = text;
        } else if (looksLikeHtmlMarkup(text)) {
          appendSanitizedMarkup(node, text);
        } else if (node.childNodes && node.childNodes.length > 0) {
          node.appendChild(document.createTextNode(text));
        } else {
          node.textContent = text;
        }
      }

      return {
        html: function (tag, id, props, content) {
          let node;
          if (hasDom()) {
            const cleanTag = String(tag || "div").trim() || "div";
            node = document.createElement(cleanTag);
            if (id) {
              node.id = id;
            }
            applyProps(node, props);
            attachContent(node, cleanTag.toLowerCase(), content);
          } else {
            node = { kind: "html", tag: tag, id: id, props: props || {}, content: content || "" };
          }
          ownElements.push(node);
          if (id) {
            ownById[id] = node;
          }
          return node;
        },
        svg: function (id, pathData, props) {
          let node;
          if (hasDom() && typeof document.createElementNS === "function") {
            const ns = "http://www.w3.org/2000/svg";
            node = document.createElementNS(ns, "svg");
            if (id) {
              node.setAttribute("id", id);
            }
            applyProps(node, props);
            if (pathData) {
              const pathEl = document.createElementNS(ns, "path");
              pathEl.setAttribute("d", String(pathData));
              node.appendChild(pathEl);
            }
          } else {
            node = { kind: "svg", id: id, pathData: pathData || "", props: props || {} };
          }
          ownElements.push(node);
          if (id) {
            ownById[id] = node;
          }
          return node;
        },
        canvas: function (id, props) {
          let node;
          if (hasDom()) {
            node = document.createElement("canvas");
            if (id) {
              node.id = id;
            }
            applyProps(node, props);
          } else {
            node = { kind: "canvas", id: id, props: props || {} };
          }
          ownElements.push(node);
          if (id) {
            ownById[id] = node;
          }
          return node;
        },
        asset: function (assetId) {
          return "/assets/" + encodeURIComponent(String(assetId));
        },
        render: function (containerId) {
          if (!hasDom()) {
            return { mounted: ownElements.length, containerId: containerId, headless: true };
          }
          let container = containerId ? document.getElementById(containerId) : document.body;
          if (!container && containerId) {
            container = document.getElementById("app-root") || document.body;
          }
          if (!container) {
            return { mounted: 0, containerId: containerId, missing: true };
          }
          // Mount ONLY top-level elements owned by this component that are not already nested inside a parent (§6.6).
          let mounted = 0;
          for (let i = 0; i < ownElements.length; i += 1) {
            const el = ownElements[i];
            if (el && !el.parentNode) {
              container.appendChild(el);
              mounted += 1;
            }
          }
          return { mounted: mounted, containerId: container.id || containerId };
        },
        expose: function (name, fn, _comment) {
          if (typeof name !== "string" || name.trim() === "" || typeof fn !== "function") {
            throw new Error("ctx.expose(name, fn, comment) in '" + component + "' requires a name and function.");
          }
          capabilities[component][name.trim()] = fn;
        },
        hitTest: function (fn) {
          if (typeof fn !== "function") {
            throw new Error("ctx.hitTest(fn) in '" + component + "' requires a function.");
          }
          capabilities[component].hitTest = fn;
        },
        ref: function (fnName) {
          if (typeof fns[fnName] !== "function") {
            throw new Error("ctx.ref('" + fnName + "') not found in '" + component + "_shape.js'.");
          }
          return fns[fnName];
        },
      };
    }

    function makeActionCtx(component, fns, bus) {
      const declaredSignals = {};
      return {
        on: function (event, targetId, handler) {
          if (!hasDom() || typeof handler !== "function") {
            return false;
          }
          let cleanId = String(targetId || "").trim();
          if (cleanId.startsWith("#")) {
            cleanId = cleanId.slice(1);
          }
          if (!cleanId) {
            return false;
          }
          const el = document.getElementById(cleanId);
          if (!el) {
            return false;
          }
          el.addEventListener(event, handler);
          return true;
        },
        onScroll: function (handler) {
          if (typeof window === "undefined" || !hasDom() || typeof handler !== "function") {
            return false;
          }
          window.addEventListener("scroll", function () {
            const doc = document.documentElement;
            const max = (doc.scrollHeight || 0) - (window.innerHeight || 0);
            const percent = max > 0 ? Math.min(100, Math.max(0, (window.scrollY / max) * 100)) : 0;
            handler(percent);
          });
          return true;
        },
        declareSignal: function (name, payloadSchema, comment) {
          declaredSignals[name] = { payload: payloadSchema || {}, comment: comment || "" };
        },
        emit: function (signal, payload) {
          return bus.emit(component, signal, payload);
        },
        shapeQuery: function (targetComponent, method, args) {
          const fn = getCapability(targetComponent, method);
          if (!fn) {
            throw new Error(
              "Live capability '" + targetComponent + "." + method + "' is not registered in Engine."
            );
          }
          return Array.isArray(args) ? fn.apply(null, args) : fn(args);
        },
        ref: function (fnName) {
          if (typeof fns[fnName] !== "function") {
            throw new Error("ctx.ref('" + fnName + "') not found in '" + component + "_action.js'.");
          }
          return fns[fnName];
        },
      };
    }

    function makeBridgeCtx(component, fns, bus) {
      return {
        route: function (from, to) {
          bus.registerRoute(component, from, to);
        },
        endpoint: function (name, url, schema, routeId, options) {
          bus.registerEndpoint(component, name, url, schema, routeId, options);
        },
        validate: function (rule) {
          bus.registerValidator(component, rule);
        },
        declareFlow: function (name, steps, comment) {
          bus.registerFlow(component, name, steps, comment);
        },
        ref: function (fnName) {
          if (typeof fns[fnName] !== "function") {
            throw new Error("ctx.ref('" + fnName + "') not found in '" + component + "_bridge.js'.");
          }
          return fns[fnName];
        },
      };
    }

    /**
     * Execute each marked function once in file order (PROVISIONAL C-4, finalized at CP4).
     */
    function executeMarkedFile(sourceText, makeCtx) {
      const loaded = Core.loadFunctions(sourceText);
      const ctx = makeCtx(loaded.fns);
      for (let i = 0; i < loaded.names.length; i += 1) {
        const fn = loaded.fns[loaded.names[i]];
        fn(ctx);
      }
      return loaded.names;
    }

    function reportBootError(pageName, component, phase, err) {
      const msg = String(err && err.message ? err.message : err);
      if (typeof console !== "undefined" && typeof console.error === "function") {
        console.error("[TitanKron Engine] boot error in " + component + " (" + phase + "):", err);
      }
      if (typeof opts.logSink === "function") {
        try {
          opts.logSink({
            event: "boot_error",
            page: pageName,
            component: component,
            phase: phase,
            error: msg,
            timestamp: Core.now(),
          });
        } catch (_e) {}
      }
    }

    async function boot(pageName, bootOptions) {
      const cfg = bootOptions || {};
      const placementGraph = cfg.placementGraph || {};
      const registry = cfg.registry || {};
      const loadFile = cfg.loadFile;
      if (typeof loadFile !== "function") {
        throw new Error("Engine.boot requires a loadFile(relativePath) function.");
      }

      const bus = ensureBus(registry);
      const sharedList = [];
      const localList = [];

      const compNames = Object.keys(placementGraph).sort();
      for (let i = 0; i < compNames.length; i += 1) {
        const comp = compNames[i];
        const entry = placementGraph[comp];
        if (!entry || !Array.isArray(entry.pages) || entry.pages.indexOf(pageName) === -1) {
          continue;
        }
        if (entry.kind === "shared") {
          sharedList.push({ component: comp, folder: "pages/shared/" + comp });
        } else {
          localList.push({ component: comp, folder: "pages/" + pageName + "/" + comp });
        }
      }

      // §6.6: shared components allowed for this page FIRST -> then page-local.
      const ordered = sharedList.concat(localList);
      const loadedSources = [];
      const loadedOrder = [];
      const bootErrors = [];

      for (let i = 0; i < ordered.length; i += 1) {
        const item = ordered[i];
        const comp = item.component;
        const base = item.folder + "/" + comp;

        const shapeSrc = await loadFile(base + "_shape.js");
        if (shapeSrc === null || shapeSrc === undefined) {
          throw new Error("Missing required shape file for component '" + comp + "': " + base + "_shape.js");
        }
        const bridgeSrc = await loadFile(base + "_bridge.js");
        const actionSrc = await loadFile(base + "_action.js");
        loadedSources.push({
          component: comp,
          shapeSrc: shapeSrc,
          bridgeSrc: bridgeSrc,
          actionSrc: actionSrc,
        });
      }

      // Pass 1: Execute ALL shape files first so DOM nodes and ctx.expose capabilities exist.
      for (let i = 0; i < loadedSources.length; i += 1) {
        const item = loadedSources[i];
        try {
          executeMarkedFile(item.shapeSrc, function (fns) { return makeShapeCtx(item.component, fns); });
        } catch (err) {
          bootErrors.push({ component: item.component, phase: "shape", error: String(err && err.message ? err.message : err) });
          reportBootError(pageName, item.component, "shape", err);
        }
      }

      // Pass 2: Execute ALL bridge files BEFORE actions so init-time ctx.emit() routes cleanly.
      for (let i = 0; i < loadedSources.length; i += 1) {
        const item = loadedSources[i];
        if (typeof item.bridgeSrc === "string" && item.bridgeSrc.trim() !== "") {
          try {
            executeMarkedFile(item.bridgeSrc, function (fns) { return makeBridgeCtx(item.component, fns, bus); });
          } catch (err) {
            bootErrors.push({ component: item.component, phase: "bridge", error: String(err && err.message ? err.message : err) });
            reportBootError(pageName, item.component, "bridge", err);
          }
        }
      }

      // Pass 3: Execute ALL action files last (all DOM nodes, capabilities, and routes are ready).
      for (let i = 0; i < loadedSources.length; i += 1) {
        const item = loadedSources[i];
        if (typeof item.actionSrc === "string" && item.actionSrc.trim() !== "") {
          try {
            executeMarkedFile(item.actionSrc, function (fns) { return makeActionCtx(item.component, fns, bus); });
          } catch (err) {
            bootErrors.push({ component: item.component, phase: "action", error: String(err && err.message ? err.message : err) });
            reportBootError(pageName, item.component, "action", err);
          }
        }
        loadedOrder.push(item.component);
      }

      return { page: pageName, loaded: loadedOrder, bus: bus, bootErrors: bootErrors };
    }

    return {
      boot: boot,
      getCapability: getCapability,
      getBus: function () { return activeBus; },
    };
  }

  root.IsolatedFrameworkEngine = {
    createEngine: createEngine,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
