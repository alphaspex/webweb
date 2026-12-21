/**
 * bus.js — JS browser runtime message bus (§6.7). Stays JavaScript.
 * THE ONLY frontend logger.
 *
 * Message path (§6.7, §14):
 *   emit -> signal exists in registry -> payload KEYS match schema ->
 *   apply the bridge's DECLARED validate rules -> route.
 * Route classification happens AT SEND TIME (endpoint vs capability), order-independent.
 * Frontend endpoints always send POST JSON via fetch (POST fixed default).
 *
 * FINALIZED (C-3, owner-approved at Checkpoint 4): Bus builds log entries and passes
 * them to a pluggable logSink (POST /_framework/logs/bridge in browser); server-side
 * persistence uses core.py rotation at 1000 and updates bridge_log_index.json.
 * Zero regex anywhere (§4).
 */
(function (root) {
  "use strict";

  const Core = root.IsolatedFrameworkCore;
  if (!Core || !Core.CORE_LOADED) {
    throw new Error("Cannot load framework/bus.js: framework/core.js must be loaded first.");
  }

  function isOptionalSpec(val) {
    return typeof val === "string" && val.length > 1 && val.charAt(val.length - 1) === "?";
  }

  function sameKeySet(payloadObj, schemaObj) {
    if (!payloadObj || typeof payloadObj !== "object" || Array.isArray(payloadObj)) {
      return { ok: false, missing: Object.keys(schemaObj || {}), extra: ["<non-object>"] };
    }
    const expected = Object.keys(schemaObj || {});
    const actual = Object.keys(payloadObj);
    const missing = [];
    const extra = [];
    for (let i = 0; i < expected.length; i += 1) {
      const k = expected[i];
      if (!Object.prototype.hasOwnProperty.call(payloadObj, k) && !isOptionalSpec(schemaObj[k])) {
        missing.push(k);
      }
    }
    for (let i = 0; i < actual.length; i += 1) {
      if (!Object.prototype.hasOwnProperty.call(schemaObj || {}, actual[i])) {
        extra.push(actual[i]);
      }
    }
    return { ok: missing.length === 0 && extra.length === 0, missing: missing, extra: extra };
  }

  function isRawBodyValue(val) {
    if (typeof val === "string") return true;
    if (typeof FormData !== "undefined" && val instanceof FormData) return true;
    if (typeof Blob !== "undefined" && val instanceof Blob) return true;
    if (typeof ArrayBuffer !== "undefined" && val instanceof ArrayBuffer) return true;
    if (typeof Uint8Array !== "undefined" && val instanceof Uint8Array) return true;
    return false;
  }

  function resolveEndpointUrl(urlPattern, payload, appendQuery) {
    const consumed = {};
    let resolved = urlPattern;
    if (urlPattern.indexOf(":") !== -1 || urlPattern.indexOf("*") !== -1) {
      const segs = urlPattern.split("/");
      const outSegs = [];
      for (let i = 0; i < segs.length; i += 1) {
        const seg = segs[i];
        if (seg.length > 1 && seg.charAt(0) === ":" && payload && typeof payload === "object") {
          const name = seg.slice(1);
          if (Object.prototype.hasOwnProperty.call(payload, name) && payload[name] !== undefined && payload[name] !== null) {
            consumed[name] = true;
            outSegs.push(encodeURIComponent(String(payload[name])));
            continue;
          }
        } else if (seg.length > 0 && seg.charAt(0) === "*" && payload && typeof payload === "object") {
          const wname = seg.slice(1) || "wildcard";
          if (Object.prototype.hasOwnProperty.call(payload, wname) && payload[wname] !== undefined && payload[wname] !== null) {
            consumed[wname] = true;
            outSegs.push(String(payload[wname]));
            continue;
          }
        }
        outSegs.push(seg);
      }
      resolved = outSegs.join("/");
    }
    if (appendQuery && payload && typeof payload === "object" && !Array.isArray(payload)) {
      const qParts = [];
      const keys = Object.keys(payload);
      for (let i = 0; i < keys.length; i += 1) {
        const k = keys[i];
        if (consumed[k] || payload[k] === undefined || payload[k] === null) continue;
        const v = payload[k];
        if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") {
          qParts.push(encodeURIComponent(k) + "=" + encodeURIComponent(String(v)));
        }
      }
      if (qParts.length > 0) {
        resolved += (resolved.indexOf("?") === -1 ? "?" : "&") + qParts.join("&");
      }
    }
    return resolved;
  }

  function applyDeclaredRule(rule, signal, payload) {
    if (typeof rule === "function") {
      const res = rule(payload, signal);
      if (res === true) {
        return { ok: true, reason: null };
      }
      if (res === false) {
        return { ok: false, reason: "Bridge validator returned false." };
      }
      if (res && typeof res === "object") {
        return { ok: Boolean(res.ok), reason: res.reason || "Blocked by bridge validator." };
      }
      return { ok: false, reason: "Invalid bridge validator result." };
    }
    if (rule && typeof rule === "object") {
      if (rule.signal && rule.signal !== signal) {
        return { ok: true, reason: null };
      }
      const field = rule.field;
      const val = field ? payload[field] : payload;
      if (rule.not_empty === true && (val === undefined || val === null || val === "")) {
        return { ok: false, reason: "Field '" + field + "' must not be empty." };
      }
      if (typeof rule.min === "number" && typeof val === "number" && val < rule.min) {
        return { ok: false, reason: "Field '" + field + "' < min " + rule.min + "." };
      }
      if (typeof rule.max === "number" && typeof val === "number" && val > rule.max) {
        return { ok: false, reason: "Field '" + field + "' > max " + rule.max + "." };
      }
      if (Array.isArray(rule.one_of) && rule.one_of.indexOf(val) === -1) {
        return { ok: false, reason: "Field '" + field + "' is not in allowed values." };
      }
      return { ok: true, reason: null };
    }
    return { ok: true, reason: null };
  }

  function createBus(options) {
    const opts = options || {};
    const registry = opts.registry || {};
    const fetchImpl = opts.fetchImpl || (typeof fetch === "function" ? fetch.bind(root) : null);
    const getCapability = typeof opts.getCapability === "function" ? opts.getCapability : function () { return null; };
    const logBuffer = Core.createLogBuffer(opts.logSink || null);

    // Bridge-registered state (order-independent; classified at send time).
    const endpointsByBridge = {};   // component -> { epName: { name, url, schema, route_id } }
    const routes = [];              // [{ component, from, to }]
    const validators = [];          // [{ component, rule }]
    const flows = [];               // [{ component, name, steps, comment }]

    function lookupSignal(sourceComponent, signalName) {
      if (typeof signalName !== "string" || signalName.trim() === "") {
        return null;
      }
      const clean = signalName.trim();
      const dot = clean.indexOf(".");
      if (dot !== -1) {
        const comp = clean.slice(0, dot);
        const sig = clean.slice(dot + 1);
        const entry = registry[comp] && registry[comp].signals && registry[comp].signals[sig];
        return entry ? { component: comp, signal: sig, spec: entry } : null;
      }
      if (sourceComponent && registry[sourceComponent] && registry[sourceComponent].signals && registry[sourceComponent].signals[clean]) {
        return { component: sourceComponent, signal: clean, spec: registry[sourceComponent].signals[clean] };
      }
      const comps = Object.keys(registry);
      for (let i = 0; i < comps.length; i += 1) {
        const c = comps[i];
        if (registry[c] && registry[c].signals && registry[c].signals[clean]) {
          return { component: c, signal: clean, spec: registry[c].signals[clean] };
        }
      }
      return null;
    }

    function registerEndpoint(component, name, url, schema, routeId, options) {
      const norm = Core.normalizeUrlPath(url);
      if (norm === null) {
        throw new Error("Endpoint '" + name + "' URL must be a root-relative path starting with '/'.");
      }
      if (!routeId) {
        throw new Error("Endpoint '" + name + "' requires a route_id.");
      }
      if (!endpointsByBridge[component]) {
        endpointsByBridge[component] = {};
      }
      const cfg = (options && typeof options === "object") ? options : {};
      const method = (typeof cfg.method === "string" && cfg.method.trim() !== "")
        ? cfg.method.trim().toUpperCase()
        : "POST";
      const headers = (cfg.headers && typeof cfg.headers === "object") ? Object.assign({}, cfg.headers) : null;
      const credentials = (typeof cfg.credentials === "string" && cfg.credentials.trim() !== "")
        ? cfg.credentials.trim()
        : null;
      endpointsByBridge[component][name] = {
        name: name,
        url: norm,
        schema: schema || {},
        route_id: routeId,
        method: method,
        headers: headers,
        credentials: credentials,
      };
    }

    function registerRoute(component, fromSignal, toTarget) {
      routes.push({ component: component, from: fromSignal, to: toTarget });
    }

    function registerValidator(component, rule) {
      validators.push({ component: component, rule: rule });
    }

    function registerFlow(component, name, steps, comment) {
      flows.push({ component: component, name: name, steps: steps || [], comment: comment || "" });
    }

    function resolveCapabilityTarget(bridgeComp, toTarget) {
      if (toTarget && typeof toTarget === "object" && toTarget.component && (toTarget.capability || toTarget.method)) {
        const m = toTarget.capability || toTarget.method;
        return { component: toTarget.component, method: m, fn: getCapability(toTarget.component, m) };
      }
      if (typeof toTarget === "string") {
        const dot = toTarget.indexOf(".");
        if (dot !== -1) {
          const comp = toTarget.slice(0, dot);
          const method = toTarget.slice(dot + 1);
          return { component: comp, method: method, fn: getCapability(comp, method) };
        }
        const ownFn = getCapability(bridgeComp, toTarget);
        if (ownFn) {
          return { component: bridgeComp, method: toTarget, fn: ownFn };
        }
      }
      return null;
    }

    async function emit(sourceComponent, signalName, payload) {
      // 1. Signal exists in registry.
      const sig = lookupSignal(sourceComponent, signalName);
      if (!sig) {
        const reason = "Signal '" + signalName + "' is not registered in registry.json.";
        logBuffer.append({
          event: "blocked",
          source: sourceComponent,
          signal: signalName,
          reason: reason,
        });
        return { ok: false, blocked: true, reason: reason };
      }

      // 2. Payload KEYS match declared schema (shape consistency only).
      const declaredPayload = sig.spec.payload || {};
      const allowRaw = isRawBodyValue(payload) && Object.keys(declaredPayload).length === 0;
      const keyCheck = allowRaw ? { ok: true, missing: [], extra: [] } : sameKeySet(payload, declaredPayload);
      if (!keyCheck.ok) {
        const reason =
          "Payload keys mismatch for signal '" + sig.signal + "' (missing=" +
          JSON.stringify(keyCheck.missing) + ", extra=" + JSON.stringify(keyCheck.extra) + ").";
        logBuffer.append({
          event: "blocked",
          source: sourceComponent,
          signal: sig.signal,
          reason: reason,
        });
        return { ok: false, blocked: true, reason: reason };
      }

      // 3. Apply bridge-declared validate rules (Bus owns NO policy of its own).
      for (let i = 0; i < validators.length; i += 1) {
        const v = validators[i];
        let verdict;
        try {
          verdict = applyDeclaredRule(v.rule, sig.signal, payload);
        } catch (err) {
          const reason = "Validator error in bridge '" + v.component + "': " + String(err && err.message ? err.message : err);
          logBuffer.append({
            event: "blocked",
            source: sourceComponent,
            bridge: v.component,
            signal: sig.signal,
            reason: reason,
          });
          return { ok: false, blocked: true, reason: reason };
        }
        if (!verdict.ok) {
          logBuffer.append({
            event: "blocked",
            source: sourceComponent,
            bridge: v.component,
            signal: sig.signal,
            reason: verdict.reason,
          });
          return { ok: false, blocked: true, reason: verdict.reason };
        }
      }

      // 4. Find matching routes (order-independent, classified AT SEND TIME).
      const qualified = sig.component + "." + sig.signal;
      const matching = [];
      for (let i = 0; i < routes.length; i += 1) {
        const rt = routes[i];
        if (rt.from === sig.signal || rt.from === qualified) {
          matching.push(rt);
        }
      }

      if (matching.length === 0) {
        logBuffer.append({
          event: "unrouted",
          source: sourceComponent,
          signal: sig.signal,
          message: "emitted, not routed",
        });
        return { ok: true, routed: false, results: [] };
      }

      const results = [];
      for (let i = 0; i < matching.length; i += 1) {
        const rt = matching[i];
        const localEps = endpointsByBridge[rt.component] || {};
        const ep = typeof rt.to === "string" ? localEps[rt.to] : null;

        if (ep) {
          // Endpoint route: POST JSON by default (§6.7, §14); transparent to optional method/headers/credentials/raw body (ID-022).
          if (!fetchImpl) {
            const errMsg = "No fetch implementation available to call endpoint '" + ep.name + "'.";
            logBuffer.append({
              event: "endpoint_error",
              bridge: rt.component,
              signal: sig.signal,
              endpoint: ep.name,
              url: ep.url,
              route_id: ep.route_id,
              error: errMsg,
            });
            results.push({ kind: "endpoint", ok: false, endpoint: ep.name, error: errMsg });
            continue;
          }
          const reqMethod = (ep.method || "POST").toUpperCase();
          const noBodyMethod = (reqMethod === "GET" || reqMethod === "HEAD");
          const targetUrl = resolveEndpointUrl(ep.url, payload, noBodyMethod);
          try {
            const fetchInit = { method: reqMethod };
            if (noBodyMethod) {
              if (ep.headers) {
                fetchInit.headers = Object.assign({}, ep.headers);
              }
            } else if (isRawBodyValue(payload)) {
              if (ep.headers) {
                fetchInit.headers = Object.assign({}, ep.headers);
              }
              fetchInit.body = payload;
            } else {
              fetchInit.headers = Object.assign({ "Content-Type": "application/json" }, ep.headers || {});
              fetchInit.body = JSON.stringify(payload);
            }
            if (ep.credentials) {
              fetchInit.credentials = ep.credentials;
            }
            const resp = await fetchImpl(targetUrl, fetchInit);
            let body = null;
            try {
              body = await resp.json();
            } catch (_e) {
              try {
                body = typeof resp.text === "function" ? await resp.text() : null;
              } catch (_e2) {
                body = null;
              }
            }
            logBuffer.append({
              event: "endpoint_response",
              bridge: rt.component,
              signal: sig.signal,
              endpoint: ep.name,
              url: targetUrl,
              method: reqMethod,
              route_id: ep.route_id,
              status: resp.status,
              ok: Boolean(resp.ok),
              response: body,
            });
            results.push({ kind: "endpoint", ok: Boolean(resp.ok), status: resp.status, data: body });
          } catch (err) {
            const errMsg = String(err && err.message ? err.message : err);
            logBuffer.append({
              event: "endpoint_error",
              bridge: rt.component,
              signal: sig.signal,
              endpoint: ep.name,
              url: targetUrl,
              method: reqMethod,
              route_id: ep.route_id,
              error: errMsg,
            });
            results.push({ kind: "endpoint", ok: false, endpoint: ep.name, error: errMsg });
          }
          continue;
        }

        // Otherwise classify as a live capability call.
        const cap = resolveCapabilityTarget(rt.component, rt.to);
        if (cap && typeof cap.fn === "function") {
          try {
            const ret = cap.fn(payload);
            logBuffer.append({
              event: "capability_called",
              bridge: rt.component,
              signal: sig.signal,
              target: cap.component + "." + cap.method,
              ok: true,
            });
            results.push({ kind: "capability", ok: true, target: cap.component + "." + cap.method, value: ret });
          } catch (err) {
            const errMsg = String(err && err.message ? err.message : err);
            logBuffer.append({
              event: "capability_error",
              bridge: rt.component,
              signal: sig.signal,
              target: cap.component + "." + cap.method,
              error: errMsg,
            });
            results.push({ kind: "capability", ok: false, target: cap.component + "." + cap.method, error: errMsg });
          }
          continue;
        }

        const unresolved = "Route target '" + String(rt.to) + "' is neither a local endpoint nor a live capability.";
        logBuffer.append({
          event: "route_error",
          bridge: rt.component,
          signal: sig.signal,
          target: rt.to,
          error: unresolved,
        });
        results.push({ kind: "unknown", ok: false, error: unresolved });
      }

      return { ok: true, routed: true, results: results };
    }

    return {
      registerEndpoint: registerEndpoint,
      registerRoute: registerRoute,
      registerValidator: registerValidator,
      registerFlow: registerFlow,
      emit: emit,
      getLogIndex: logBuffer.getIndex,
      getLogEntries: logBuffer.getEntries,
      getFlows: function () { return flows.slice(); },
    };
  }

  root.IsolatedFrameworkBus = {
    createBus: createBus,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
