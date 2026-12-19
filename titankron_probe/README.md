# TitanKron Router Probe

This is a diagnostic snapshot of TitanKron's model-routing logic. It does not modify, commit to, or deploy TitanKron.

## Immutable source snapshot

- Source repository: https://github.com/alphaspex/TitanKron
- Source commit: `a5a7c8fd8b33067bc8fc94afdda0c9e73697cdb6`
- The 22 files under `bridges/`, `server_framework/`, and `framework/` are byte-for-byte copies from that commit.
- `SOURCE_SNAPSHOT.json` records each source path and matching source/target Git blob SHA. For all copied files the two SHAs match.

## Exact logic that is loaded

1. Original `bridges/model_gateway.py`: provider selection and config resolution, Meta HTTP transport, request formatting, retries, model-not-found `/models` diagnostic, error classification, response normalization, token/cache accounting.
2. Original `bridges/bridge_utils.py`: system/step prompt assembly, JSON parse, Draft 2020-12 schema validation, retry feedback, refusal/truncation/provider-error handling.
3. Original 12 bridge modules: per-agent/per-step model selection, system prompts, step prompts, and JSON schemas.
4. Original builder source files referenced by those bridges: loads the original AGENT_GUIDE prompt blocks.
5. Original `server_framework/core.py`: event sink dependency referenced by the original gateway.

All 12 bridge modules import successfully on Render. The only new code in this folder is `app.py`, an HTTP inspection/probe wrapper. Its tracing subclass delegates to the unchanged original `ModelGateway`; it adds redacted request tracing and can supply a request-scoped API key through the same key-resolution hook. The original gateway source file is unchanged.

## Diagnostic endpoints

- `GET /healthz`: runtime/source identity and gateway endpoint.
- `GET /routing/config`: every bridge/step's selected provider and model configuration.
- `GET /routing/inspect?bridge=...&step=...`: exact layer 1 system prompt, layer 2 cache-block placement, layer 3 step prompt, output schema, and selected model config.
- `POST /routing/probe`: invokes the original bridge `run_step`, original prompt/schema, original gateway request formatter, and original retry/validation path. It returns the outgoing body and normalized provider response; Authorization is always redacted.

The UI is served from https://tzone-ui.onrender.com/titankron-router.html.

## API key handling

The working Node service `muse-ember-11` retains `MODEL_API_KEY`. The browser never receives this value. Its `/api/titankron/probe` route forwards the request to this diagnostic service and places the key in the server-to-server `X-TitanKron-Meta-Key` header. `app.py` passes that value into the tracing gateway's key resolver for that request only; otherwise the original gateway resolver is used. No key value is stored in this diagnostic service or returned from any endpoint.

For local/manual operation, the original gateway still accepts its normal `META_API_KEY` environment variable. The diagnostic service's own `meta_api_key_configured` health field refers only to a key set directly on that service; it can be false while browser probes work through the webweb proxy.

The probe is rate-limited to five bridge runs per minute per client, with an additional limit on the webweb proxy.

## Render probe verification

Minimal no-op bridge inputs were run through the original `run_step` implementation and passed the original output schema validation:

| Bridge step | Selected model | Endpoint | Reasoning | Result |
|---|---|---|---|---|
| Office `clarify` | `muse-ember-1.1` | `/v1/chat/completions` | low | Passed |
| UI Sub-Agent `read_and_plan` | `muse-spark-1.3` | `/v1/chat/completions` | low | Passed |
| Architect `gate_blast_radius` | `muse-wonder-1.0` | `/v1/chat/completions` | low | Passed |
| Architect `sage_3_roads` | `muse-wonder-1.0` | `/v1/chat/completions` | medium | Passed |

Each probe returned Meta status `ok`, finish reason `stop`, and schema-valid JSON on the first attempt. These results show that the three model IDs, `/v1/chat/completions`, and both low/medium reasoning settings work on this Render path with the key configured on `muse-ember-11`. They do not by themselves prove that TitanKron's Railway environment uses the same key or effective base URL.
