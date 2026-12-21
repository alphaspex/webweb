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
      } else if (v !== undefined && v !== null) {
        el.setAttribute(k, String(v));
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

      return {
        html: function (tag, id, props, content) {
          let node;
          if (hasDom()) {
            node = document.createElement(tag);
            if (id) {
              node.id = id;
            }
            applyProps(node, props);
            if (content !== undefined && content !== null) {
              node.textContent = String(content);
            }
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
          const container = containerId ? document.getElementById(containerId) : document.body;
          if (!container) {
            return { mounted: 0, containerId: containerId, missing: true };
          }
          // Mount ONLY this component's elements (§6.6).
          for (let i = 0; i < ownElements.length; i += 1) {
            container.appendChild(ownElements[i]);
          }
          return { mounted: ownElements.length, containerId: containerId };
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
          const el = document.getElementById(targetId);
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
      const loadedOrder = [];

      for (let i = 0; i < ordered.length; i += 1) {
        const item = ordered[i];
        const comp = item.component;
        const base = item.folder + "/" + comp;

        const shapeSrc = await loadFile(base + "_shape.js");
        if (shapeSrc === null || shapeSrc === undefined) {
          throw new Error("Missing required shape file for component '" + comp + "': " + base + "_shape.js");
        }
        executeMarkedFile(shapeSrc, function (fns) { return makeShapeCtx(comp, fns); });

        // Missing action/bridge files are safe (§6.6).
        const actionSrc = await loadFile(base + "_action.js");
        if (typeof actionSrc === "string" && actionSrc.trim() !== "") {
          executeMarkedFile(actionSrc, function (fns) { return makeActionCtx(comp, fns, bus); });
        }

        const bridgeSrc = await loadFile(base + "_bridge.js");
        if (typeof bridgeSrc === "string" && bridgeSrc.trim() !== "") {
          executeMarkedFile(bridgeSrc, function (fns) { return makeBridgeCtx(comp, fns, bus); });
        }

        loadedOrder.push(comp);
      }

      return { page: pageName, loaded: loadedOrder, bus: bus };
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
