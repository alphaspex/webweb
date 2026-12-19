"""Read-only TitanKron model-routing diagnostic wrapper.

The files under bridges/, server_framework/, and framework/ are byte-for-byte
snapshots from alphaspex/TitanKron at TITANKRON_SOURCE_COMMIT. This wrapper
imports those original modules and exposes inspection/probe endpoints.
"""
import copy
import os
import threading
import time

# Reuse the same Render secret name as the working webweb service. The original
# TitanKron gateway itself is unchanged and still resolves META_API_KEY.
if not os.environ.get("META_API_KEY", "").strip() and os.environ.get("MODEL_API_KEY", "").strip():
    os.environ["META_API_KEY"] = os.environ["MODEL_API_KEY"]

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from bridges import (
    action_model_bridge,
    architect_model_bridge,
    assets_sub_model_bridge,
    bridge_model_bridge,
    infra_sub_model_bridge,
    logic_model_bridge,
    model_gateway,
    office_model_bridge,
    server_bridge_model_bridge,
    server_sub_model_bridge,
    shape_model_bridge,
    testing_sub_model_bridge,
    ui_sub_model_bridge,
)
from bridges import bridge_utils

TITANKRON_SOURCE_COMMIT = "a5a7c8fd8b33067bc8fc94afdda0c9e73697cdb6"
TITANKRON_SOURCE_REPO = "alphaspex/TitanKron"

BRIDGES = {
    "office_model_bridge": (office_model_bridge, office_model_bridge.OfficeModelBridge),
    "architect_model_bridge": (architect_model_bridge, architect_model_bridge.ArchitectModelBridge),
    "ui_sub_model_bridge": (ui_sub_model_bridge, ui_sub_model_bridge.UISubModelBridge),
    "server_sub_model_bridge": (server_sub_model_bridge, server_sub_model_bridge.ServerSubModelBridge),
    "assets_sub_model_bridge": (assets_sub_model_bridge, assets_sub_model_bridge.AssetsSubModelBridge),
    "infra_sub_model_bridge": (infra_sub_model_bridge, infra_sub_model_bridge.InfraSubModelBridge),
    "testing_sub_model_bridge": (testing_sub_model_bridge, testing_sub_model_bridge.TestingSubModelBridge),
    "shape_model_bridge": (shape_model_bridge, shape_model_bridge.ShapeModelBridge),
    "action_model_bridge": (action_model_bridge, action_model_bridge.ActionModelBridge),
    "bridge_model_bridge": (bridge_model_bridge, bridge_model_bridge.BridgeModelBridge),
    "logic_model_bridge": (logic_model_bridge, logic_model_bridge.LogicModelBridge),
    "server_bridge_model_bridge": (server_bridge_model_bridge, server_bridge_model_bridge.ServerBridgeModelBridge),
}

_rate_lock = threading.Lock()
_rate_buckets = {}


class TracingModelGateway(model_gateway.ModelGateway):
    """Observability-only subclass; delegates every provider operation unchanged."""

    def __init__(self, request_meta_api_key=None):
        super().__init__(timeout_seconds=120.0)
        self.traces = []
        self._request_meta_api_key = request_meta_api_key

    def _resolve_api_key(self, provider, model_config):
        # Wrapper-only injection: the original ModelGateway implementation remains verbatim.
        if provider == "meta" and self._request_meta_api_key:
            return self._request_meta_api_key, None
        return super()._resolve_api_key(provider, model_config)

    def _post_openai_compatible(self, provider, model, url, api_key, body):
        event = {
            "provider": provider,
            "model": model,
            "url": url,
            "authorization_header": "Bearer <redacted>" if api_key else None,
            "request_body": copy.deepcopy(body),
        }
        self.traces.append(event)
        result = super()._post_openai_compatible(provider, model, url, api_key, body)
        event["normalized_result"] = copy.deepcopy(result)
        return result


def _rate_limit(request):
    host = request.client.host if request.client else "unknown"
    now = time.time()
    with _rate_lock:
        recent = [t for t in _rate_buckets.get(host, []) if now - t < 60]
        if len(recent) >= 5:
            _rate_buckets[host] = recent
            return False
        recent.append(now)
        _rate_buckets[host] = recent
    return True


def _safe_config(config):
    # Never expose credentials, even if a future bridge config includes them.
    return {k: v for k, v in config.items() if k not in ("api_key", "authorization", "headers")}


def _resolve_bridge_and_step(bridge_name, step_name):
    if bridge_name not in BRIDGES:
        raise KeyError("Unknown bridge. See GET /routing/config for valid bridge names.")
    module, bridge_class = BRIDGES[bridge_name]
    step_map = getattr(module, "STEP_MODEL_MAP", {})
    prompts = getattr(module, "STEP_PROMPTS", {})
    schemas = getattr(module, "STEP_SCHEMAS", {})
    if step_name not in step_map or step_name not in prompts or step_name not in schemas:
        raise KeyError(f"Unknown step '{step_name}' for bridge '{bridge_name}'.")
    return module, bridge_class, step_map[step_name]


def _config_snapshot():
    output = {}
    for name, (module, _bridge_class) in BRIDGES.items():
        step_map = getattr(module, "STEP_MODEL_MAP", {})
        output[name] = {
            "default_provider": getattr(module, "DEFAULT_PROVIDER", None),
            "default_model": getattr(module, "DEFAULT_MODEL", None),
            "spark_model": getattr(module, "SPARK_MODEL", None),
            "sage_model": getattr(module, "SAGE_MODEL", None),
            "steps": {step: _safe_config(cfg) for step, cfg in step_map.items()},
        }
    return output


async def healthz(_request):
    return JSONResponse({
        "ok": True,
        "service": "titankron-router-probe",
        "source_repo": TITANKRON_SOURCE_REPO,
        "source_commit": TITANKRON_SOURCE_COMMIT,
        "bridge_modules_loaded": len(BRIDGES),
        "meta_api_key_configured": bool(os.environ.get("META_API_KEY", "").strip()),
        "meta_base_url_default": model_gateway.PROVIDER_DEFAULTS["meta"]["base_url"],
        "meta_chat_completions_path": "/chat/completions",
    })


async def routing_config(_request):
    return JSONResponse({
        "source_repo": TITANKRON_SOURCE_REPO,
        "source_commit": TITANKRON_SOURCE_COMMIT,
        "meta_api_key_configured": bool(os.environ.get("META_API_KEY", "").strip()),
        "bridge_modules": _config_snapshot(),
        "provider_defaults": model_gateway.PROVIDER_DEFAULTS,
        "meta_adapter": {
            "reasoning_effort_default": "low",
            "endpoint_suffix": "/chat/completions",
            "retry_attempts": 2,
            "retry_delay_seconds": 1.5,
            "model_not_found_probe_suffix": "/models",
        },
    })


async def routing_inspect(request: Request):
    bridge_name = request.query_params.get("bridge", "architect_model_bridge")
    module, _bridge_class, config = _resolve_bridge_and_step(
        bridge_name, request.query_params.get("step", "")
    )
    step_name = request.query_params.get("step", "")
    return JSONResponse({
        "bridge": bridge_name,
        "step": step_name,
        "model_config": _safe_config(config),
        "layer_1_system_prompt": getattr(module, "SYSTEM_PROMPT", ""),
        "layer_2_cache_blocks": {
            "source": "supplied by caller at run time",
            "default": [],
            "ordering": "preserved between system_prompt and step_prompt",
        },
        "layer_3_step_prompt": module.STEP_PROMPTS[step_name],
        "json_schema_draft_2020_12": module.STEP_SCHEMAS[step_name],
    })


async def routing_probe(request: Request):
    if not _rate_limit(request):
        return JSONResponse({"ok": False, "error": "Probe rate limit: 5 requests per minute per client."}, status_code=429)
    try:
        payload = await request.json()
        bridge_name = payload.get("bridge", "architect_model_bridge")
        step_name = payload.get("step", "")
        _module, bridge_class, config = _resolve_bridge_and_step(bridge_name, step_name)
        step_input = payload.get("step_input", {})
        if not isinstance(step_input, dict):
            return JSONResponse({"ok": False, "error": "step_input must be a JSON object."}, status_code=400)
        if len(str(step_input)) > 12000:
            return JSONResponse({"ok": False, "error": "step_input exceeds 12,000 characters."}, status_code=413)
        cache_blocks = payload.get("cache_blocks", [])
        if not isinstance(cache_blocks, list):
            return JSONResponse({"ok": False, "error": "cache_blocks must be a JSON array."}, status_code=400)

        forwarded_key = request.headers.get("x-titankron-meta-key", "").strip()
        gateway = TracingModelGateway(request_meta_api_key=forwarded_key or None)
        bridge = bridge_class(gateway=gateway, max_retries=2)
        try:
            result = await run_in_threadpool(bridge.run_step, step_name, step_input, cache_blocks)
            return JSONResponse({
                "ok": True,
                "bridge": bridge_name,
                "step": step_name,
                "selected_model_config": _safe_config(config),
                "result": result,
                "gateway_trace": gateway.traces,
            })
        except bridge_utils.ModelStatusError as exc:
            return JSONResponse({
                "ok": False,
                "bridge": bridge_name,
                "step": step_name,
                "selected_model_config": _safe_config(config),
                "error_type": "ModelStatusError",
                "status_kind": exc.status_kind,
                "detail": exc.detail,
                "provider_response": exc.response,
                "gateway_trace": gateway.traces,
            }, status_code=502)
        except bridge_utils.BridgeValidationError as exc:
            return JSONResponse({
                "ok": False,
                "bridge": bridge_name,
                "step": step_name,
                "selected_model_config": _safe_config(config),
                "error_type": "BridgeValidationError",
                "detail": str(exc),
                "attempts": exc.attempts,
                "validation_errors": exc.errors,
                "gateway_trace": gateway.traces,
            }, status_code=422)
        finally:
            gateway.close()
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"ok": False, "error_type": type(exc).__name__, "error": str(exc)}, status_code=500)


routes = [
    Route("/healthz", healthz, methods=["GET"]),
    Route("/routing/config", routing_config, methods=["GET"]),
    Route("/routing/inspect", routing_inspect, methods=["GET"]),
    Route("/routing/probe", routing_probe, methods=["POST"]),
]
app = Starlette(debug=False, routes=routes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://tzone-ui.onrender.com"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)
