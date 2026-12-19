# TitanKron Router Probe

This is a diagnostic snapshot of TitanKron's model-routing logic. It does not modify or deploy TitanKron.

## Source pin

- Source repository: https://github.com/alphaspex/TitanKron
- Source commit: a5a7c8fd8b33067bc8fc94afdda0c9e73697cdb6
- The files under `bridges/`, `server_framework/`, and `framework/` in this directory are copied verbatim from that commit. Their source and destination Git blob SHAs are recorded in `SOURCE_SNAPSHOT.json`.

## What is running

1. Original `bridges/model_gateway.py`: provider selection, environment resolution, HTTP transport, Meta request formatting, retry logic, error classification, /models diagnostic on model_not_found, token/cache accounting.
2. Original `bridges/bridge_utils.py`: prompt serialization, JSON parsing, Draft 2020-12 validation, retry decisions, status distinction.
3. Original model bridge modules: all per-agent/per-step model maps, system prompts, step prompts, and JSON schemas.
4. Original builder source files referenced by bridge modules: required so their AGENT_GUIDE blocks load exactly as in TitanKron.
5. Original `server_framework/core.py`: event sink dependency used by the gateway.

The only added code is `app.py`, an HTTP wrapper that imports the original modules and exposes read-only inspection plus a real `run_step` diagnostic. It does not alter the copied modules.

## Endpoints

- `GET /healthz`: runtime and key-presence status (never reveals key value).
- `GET /routing/config`: every bridge/step's selected provider and model configuration.
- `GET /routing/inspect?bridge=...&step=...`: exact layer 1 system prompt, layer 2 cache-block placement, layer 3 step prompt, schema, and selected model config.
- `POST /routing/probe`: invokes the original bridge's `run_step` with its original prompt/schema, gateway and retry logic. Returns the traced HTTP request body and normalized provider result. Authorization values are redacted.

## API key

The unchanged TitanKron gateway expects `META_API_KEY`. For convenience, the wrapper maps a service-level `MODEL_API_KEY` to `META_API_KEY` only when `META_API_KEY` is absent. Add the same key currently configured on the working Muse Render service as `MODEL_API_KEY` to this diagnostic service's environment. The value is never returned by any endpoint.

The diagnostic probe is rate-limited to five bridge runs per minute per client.
