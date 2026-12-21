/**
 * core.js — JS browser runtime foundation (§6.1). Stays JavaScript.
 * Serves Engine and Bus ONLY (Python builders use server_framework/core.py).
 *
 * Global laws honored:
 * - Load-once guard (§4).
 * - NO REGEX anywhere (plain string operations only, §4).
 * - LOG_CHUNK_SIZE = 1000 (entry count only, §4).
 * - Browser runtime executes its own validated generated JS files via loadFunctions (§4, §6.6).
 */
(function (root) {
  "use strict";

  if (root.__ISOLATED_CORE_LOADED__) {
    throw new Error("framework/core.js was loaded twice; core.js must load exactly once.");
  }
  root.__ISOLATED_CORE_LOADED__ = true;

  const LOG_CHUNK_SIZE = 1000;
  const START_PREFIX = "// >>> ";
  const END_PREFIX = "// <<< ";

  function now() {
    return new Date().toISOString();
  }

  function splitLines(text) {
    return String(text || "").split("\r\n").join("\n").split("\r").join("\n").split("\n");
  }

  function markerName(line, prefix) {
    const trimmed = line.trimEnd();
    if (trimmed.startsWith(prefix)) {
      const name = trimmed.slice(prefix.length).trim();
      if (name.length > 0 && name.indexOf(" ") === -1) {
        return name;
      }
    }
    return null;
  }

  /**
   * Plain-string marker reader (§5, §6.1). Returns ordered [{name, source}].
   */
  function readBlocks(text) {
    const lines = splitLines(text);
    const blocks = [];
    let current = null;
    let buffer = [];
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (current === null) {
        const start = markerName(line, START_PREFIX);
        if (start !== null) {
          current = start;
          buffer = [];
        }
        continue;
      }
      if (markerName(line, END_PREFIX) === current) {
        blocks.push({ name: current, source: buffer.join("\n") });
        current = null;
        buffer = [];
        continue;
      }
      buffer.push(line);
    }
    if (current !== null) {
      throw new Error("Corrupt marked JS file: block '" + current + "' is missing its end marker.");
    }
    return blocks;
  }

  function readFunctionNames(text) {
    const blocks = readBlocks(text);
    const names = [];
    for (let i = 0; i < blocks.length; i += 1) {
      names.push(blocks[i].name);
    }
    return names;
  }

  /**
   * Framework-level loader for generated component JS files (§4, §6.1, §6.6).
   * Function names come strictly from markers; executes the generated named functions
   * and returns an ordered { names, fns } map.
   */
  function loadFunctions(sourceText) {
    const names = readFunctionNames(sourceText);
    const exportPairs = [];
    for (let i = 0; i < names.length; i += 1) {
      const name = names[i];
      exportPairs.push(JSON.stringify(name) + ": (typeof " + name + " === 'function' ? " + name + " : null)");
    }
    const wrapperBody =
      '"use strict";\n' +
      String(sourceText || "") +
      "\nreturn { " + exportPairs.join(", ") + " };";
    const loader = new Function(wrapperBody);
    const fns = loader();
    for (let i = 0; i < names.length; i += 1) {
      if (typeof fns[names[i]] !== "function") {
        throw new Error("Marked function '" + names[i] + "' did not define a callable JS function.");
      }
    }
    return { names: names, fns: fns };
  }

  /**
   * Plain-string root-relative URL normalizer (zero regex, §4, §14).
   */
  function normalizeUrlPath(url) {
    if (typeof url !== "string") {
      return null;
    }
    let text = url.trim();
    if (!text.startsWith("/")) {
      return null;
    }
    const q = text.indexOf("?");
    if (q !== -1) {
      text = text.slice(0, q);
    }
    const h = text.indexOf("#");
    if (h !== -1) {
      text = text.slice(0, h);
    }
    const rawParts = text.split("/");
    const parts = [];
    for (let i = 0; i < rawParts.length; i += 1) {
      if (rawParts[i] !== "") {
        parts.push(rawParts[i]);
      }
    }
    return "/" + parts.join("/");
  }

  function chunkName(number) {
    let s = String(number);
    while (s.length < 4) {
      s = "0" + s;
    }
    return s + ".json";
  }

  function formatLogEntry(entry) {
    const copy = {};
    const keys = Object.keys(entry || {});
    for (let i = 0; i < keys.length; i += 1) {
      copy[keys[i]] = entry[keys[i]];
    }
    if (!copy.timestamp) {
      copy.timestamp = now();
    }
    return copy;
  }

  /**
   * In-browser chunk tracker helper (tracks 1000-entry chunks and forwards entries
   * to a pluggable sink — FINALIZED C-3).
   */
  function createLogBuffer(sink) {
    const index = { active: null, chunks: {} };
    const entriesByChunk = {};

    function append(entry) {
      const stamped = formatLogEntry(entry);
      let active = index.active;
      if (active === null || index.chunks[active].count >= LOG_CHUNK_SIZE) {
        const nextNum = Object.keys(index.chunks).length + 1;
        active = "logs/bridge/" + chunkName(nextNum);
        index.chunks[active] = { count: 0, first: null, last: null };
        entriesByChunk[active] = [];
        index.active = active;
      }
      entriesByChunk[active].push(stamped);
      const meta = index.chunks[active];
      meta.count = entriesByChunk[active].length;
      if (meta.first === null) {
        meta.first = stamped.timestamp;
      }
      meta.last = stamped.timestamp;

      if (typeof sink === "function") {
        try {
          sink(stamped, { active: active, index: index });
        } catch (_err) {
          // Never break app execution because of a log transport error.
        }
      }
      return { chunk: active, entry: stamped };
    }

    return {
      append: append,
      getIndex: function () { return index; },
      getEntries: function (chunkPath) { return entriesByChunk[chunkPath] || []; },
    };
  }

  root.IsolatedFrameworkCore = {
    CORE_LOADED: true,
    LOG_CHUNK_SIZE: LOG_CHUNK_SIZE,
    now: now,
    readBlocks: readBlocks,
    readFunctionNames: readFunctionNames,
    loadFunctions: loadFunctions,
    normalizeUrlPath: normalizeUrlPath,
    chunkName: chunkName,
    formatLogEntry: formatLogEntry,
    createLogBuffer: createLogBuffer,
  };
})(typeof globalThis !== "undefined" ? globalThis : window);
