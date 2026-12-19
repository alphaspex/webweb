"""bridges/model_gateway.py (§17.8, §17.9) — ONE shared plug for Meta, OpenAI, Anthropic, Gemini.

Laws honored:
- NO native LLM tool calling anywhere. Strict text/JSON completions only.
- NO REGEX anywhere.
- Plain URL strings in PROVIDER_DEFAULTS (§17.9 #1).
- Exact 3-layer prompt ordering preserved: Layer 1 (system_prompt) -> Layer 2 (cache_blocks) -> Layer 3 (step_prompt + step_input).
- Model-aware caching verified ONLY through usage.cached_tokens (§17.8, §17.9 #2).
- Provider-specific schema normalization while keeping local Draft 2020-12 authoritative (§17.9 #3).
- Status preserves refusal / truncation / provider_error distinctly from JSON errors (§17.9 #4/#7).
- Attachments are MIME-aware, provider-compatible, and strictly confined to office_uploads/ (§17.9 #5).
- Thread-safe lazy client initialization for concurrent run_parallel calls (§17.8, §17.9 #7).
"""

import base64
import copy
import json
import mimetypes
import os
import threading
import httpx
from server_framework import core

PROVIDER_DEFAULTS = {
    "meta": {
        "api_key_env": "META_API_KEY",
        "base_url_env": "META_BASE_URL",
        "base_url": "https://api.meta.ai/v1",
    },
    "openai": {
        "api_key_env": "OPENAI_API_KEY",
        "base_url_env": None,
        "base_url": "https://api.openai.com/v1",
    },
    "anthropic": {
        "api_key_env": "ANTHROPIC_API_KEY",
        "base_url_env": None,
        "base_url": "https://api.anthropic.com",
    },
    "gemini": {
        "api_key_env": "GEMINI_API_KEY",
        "base_url_env": None,
        "base_url": None,
    },
}

GEMINI_DEFAULT_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
ANTHROPIC_API_VERSION = "2023-06-01"

IMAGE_MIMES = frozenset(("image/png", "image/jpeg", "image/webp", "image/gif"))
PROVIDER_SUPPORTED_MIMES = {
    "meta": IMAGE_MIMES | frozenset(("application/pdf",)),
    "openai": IMAGE_MIMES | frozenset(("application/pdf",)),
    "anthropic": IMAGE_MIMES | frozenset(("application/pdf",)),
    "gemini": IMAGE_MIMES | frozenset(("application/pdf",)),
}

# Models that accept OpenAI reasoning_effort parameter.
OPENAI_REASONING_PREFIXES = ("o1", "o3", "o4", "gpt-5")


class AttachmentError(ValueError):
    """Raised when an attachment escapes office_uploads/ or has an unsupported MIME type."""


def _is_inside(root_dir, target_path):
    real_root = os.path.realpath(root_dir)
    real_target = os.path.realpath(target_path)
    try:
        return os.path.commonpath([real_root, real_target]) == real_root
    except ValueError:
        return False


def _detect_mime(path, explicit_mime=None):
    if isinstance(explicit_mime, str) and explicit_mime.strip():
        return explicit_mime.strip().lower()
    guessed, _ = mimetypes.guess_type(path)
    if guessed:
        return guessed.lower()
    lower = path.lower()
    if lower.endswith(".webp"):
        return "image/webp"
    if lower.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"


def _load_attachments(attachments, provider, model_config):
    """Validate and base64-encode attachments strictly inside office_uploads/ (§17.9 #5)."""
    if not attachments:
        return []
    if not model_config.get("supports_vision", False):
        raise AttachmentError(
            f"Attachments were supplied for provider '{provider}' model '{model_config.get('model')}', "
            f"but model_config.supports_vision is False."
        )
    allowed_mimes = PROVIDER_SUPPORTED_MIMES.get(provider, frozenset())
    uploads_root = model_config.get("office_uploads_dir")
    loaded = []

    for item in attachments:
        if isinstance(item, str):
            raw_path = item
            explicit_mime = None
        elif isinstance(item, dict) and isinstance(item.get("path"), str):
            raw_path = item["path"]
            explicit_mime = item.get("mime_type")
        else:
            raise AttachmentError("Each attachment must be a file path or {'path', 'mime_type'} dict.")

        abs_path = os.path.abspath(raw_path)
        if uploads_root:
            if not _is_inside(uploads_root, abs_path):
                raise AttachmentError(
                    f"Attachment '{raw_path}' is outside the project's office_uploads/ directory."
                )
        else:
            # Even without explicit office_uploads_dir, require resolved parent directory to be office_uploads.
            real_path = os.path.realpath(abs_path)
            parts = real_path.replace("\\", "/").split("/")
            if "office_uploads" not in parts:
                raise AttachmentError(
                    f"Attachment '{raw_path}' is not inside an office_uploads/ directory."
                )
            idx = len(parts) - 1 - parts[::-1].index("office_uploads")
            inferred_uploads = "/".join(parts[: idx + 1]) or "/"
            if not _is_inside(inferred_uploads, real_path):
                raise AttachmentError(
                    f"Attachment '{raw_path}' escapes office_uploads/."
                )

        if not os.path.isfile(abs_path):
            raise AttachmentError(f"Attachment file does not exist: '{raw_path}'.")

        mime = _detect_mime(abs_path, explicit_mime)
        if mime not in allowed_mimes:
            raise AttachmentError(
                f"Attachment '{os.path.basename(abs_path)}' has MIME '{mime}', which is not supported "
                f"by provider '{provider}' (supported: {sorted(allowed_mimes)})."
            )

        with open(abs_path, "rb") as handle:
            encoded = base64.b64encode(handle.read()).decode("ascii")
        loaded.append({
            "filename": os.path.basename(abs_path),
            "mime_type": mime,
            "data_b64": encoded,
        })
    return loaded


def _serialize_step_layer(step_prompt, step_input, json_schema):
    payload = json.dumps(step_input, indent=2, ensure_ascii=False, sort_keys=True)
    parts = [
        "=== STEP INSTRUCTIONS ===\n" + str(step_prompt).strip(),
        "=== STEP INPUT (JSON) ===\n" + payload,
    ]
    if json_schema is not None:
        parts.append(
            "=== REQUIRED OUTPUT JSON SCHEMA (Draft 2020-12) ===\n"
            + json.dumps(json_schema, indent=2, ensure_ascii=False, sort_keys=True)
            + "\nReply ONLY with valid JSON matching this schema."
        )
    return "\n\n".join(parts)


def _format_cache_block(block, idx):
    if isinstance(block, str):
        return block
    if isinstance(block, dict):
        title = block.get("title") or block.get("name") or f"CACHE BLOCK {idx + 1}"
        content = block.get("content", block)
        if not isinstance(content, str):
            content = json.dumps(content, indent=2, ensure_ascii=False, sort_keys=True)
        return f"=== {title} ===\n{content}"
    return json.dumps(block, indent=2, ensure_ascii=False, sort_keys=True)


def _to_openai_strict_schema(schema):
    """Convert Draft 2020-12 schema to OpenAI strict json_schema subset; return None if incompatible."""
    if not isinstance(schema, dict):
        return None
    # OpenAI strict mode forbids dynamic additionalProperties dicts (e.g. type: object with no fixed properties).
    if schema.get("type") == "object" and not schema.get("properties") and schema.get("additionalProperties", True) is not False:
        return None
    if "oneOf" in schema or "if" in schema or "then" in schema:
        # OpenAI strict json_schema does not support Draft 2020-12 conditional if/then or oneOf directly.
        return None

    out = {}
    for k, v in schema.items():
        if k in ("$schema", "$id", "$defs", "title", "default", "minLength", "maxLength", "minItems", "maxItems", "minimum", "maximum"):
            continue
        if k == "properties" and isinstance(v, dict):
            props = {}
            for pk, pv in v.items():
                converted = _to_openai_strict_schema(pv)
                if converted is None:
                    return None
                props[pk] = converted
            out["properties"] = props
        elif k == "items":
            converted = _to_openai_strict_schema(v)
            if converted is None:
                return None
            out["items"] = converted
        elif k == "anyOf" and isinstance(v, list):
            branches = []
            for b in v:
                cb = _to_openai_strict_schema(b)
                if cb is None:
                    return None
                branches.append(cb)
            out["anyOf"] = branches
        else:
            out[k] = copy.deepcopy(v)

    if out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        out["required"] = list(out["properties"].keys())
    return out


def _to_gemini_response_schema(schema):
    """Convert Draft 2020-12 schema to Gemini responseSchema subset; return None if incompatible."""
    if not isinstance(schema, dict):
        return None
    if "oneOf" in schema or "if" in schema or "then" in schema or "anyOf" in schema:
        return None
    if schema.get("type") == "object" and not schema.get("properties"):
        return None

    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        non_null = [t for t in raw_type if t != "null"]
        if len(non_null) != 1:
            return None
        gtype = non_null[0]
        nullable = "null" in raw_type
    else:
        gtype = raw_type
        nullable = False

    type_map = {
        "object": "OBJECT",
        "array": "ARRAY",
        "string": "STRING",
        "integer": "INTEGER",
        "number": "NUMBER",
        "boolean": "BOOLEAN",
    }
    if gtype not in type_map:
        return None

    out = {"type": type_map[gtype]}
    if nullable:
        out["nullable"] = True
    if "description" in schema:
        out["description"] = schema["description"]
    if "enum" in schema:
        out["enum"] = list(schema["enum"])
    if "const" in schema:
        out["enum"] = [schema["const"]]
    if gtype == "object" and "properties" in schema:
        props = {}
        for pk, pv in schema["properties"].items():
            converted = _to_gemini_response_schema(pv)
            if converted is None:
                return None
            props[pk] = converted
        out["properties"] = props
        if "required" in schema:
            out["required"] = list(schema["required"])
    elif gtype == "array" and "items" in schema:
        converted = _to_gemini_response_schema(schema["items"])
        if converted is None:
            return None
        out["items"] = converted
    return out


def _uniform(provider, model, raw_text="", input_tokens=0, output_tokens=0, cached_tokens=0,
             kind="ok", finish_reason=None, refusal=None, error=None):
    cached = int(cached_tokens or 0)
    return {
        "raw_text": raw_text or "",
        "provider": provider,
        "model": model,
        "usage": {
            "input_tokens": int(input_tokens or 0),
            "output_tokens": int(output_tokens or 0),
            "cached_tokens": cached,
        },
        "status": {
            "kind": kind,
            "finish_reason": finish_reason,
            "refusal": refusal,
            "error": error,
            "cache_hit_verified": cached > 0,
        },
    }


class ModelGateway:
    """Single shared model gateway for all 11 agent bridges (§17.8)."""

    def __init__(self, transports=None, timeout_seconds=120.0):
        """`transports`: optional dict {provider: httpx.BaseTransport} for mock testing."""
        self._transports = dict(transports) if transports else {}
        self._timeout = float(timeout_seconds)
        self._clients = {}
        self._client_lock = threading.Lock()
        self._gemini_cache_handles = {}
        self._gemini_cache_lock = threading.Lock()

    def _get_client(self, provider):
        """Thread-safe lazy per-provider httpx.Client initialization (§17.8, §17.9 #7)."""
        client = self._clients.get(provider)
        if client is not None:
            return client
        with self._client_lock:
            client = self._clients.get(provider)
            if client is None:
                transport = self._transports.get(provider)
                client = httpx.Client(timeout=self._timeout, transport=transport)
                self._clients[provider] = client
            return client

    def close(self):
        with self._client_lock:
            for client in self._clients.values():
                client.close()
            self._clients.clear()

    def _resolve_api_key(self, provider, model_config):
        if model_config.get("api_key"):
            return model_config["api_key"]
        env_name = PROVIDER_DEFAULTS[provider]["api_key_env"]
        key = os.environ.get(env_name, "").strip()
        if not key:
            return None, f"Missing API key environment variable '{env_name}' for provider '{provider}'."
        return key, None

    def _resolve_base_url(self, provider, model_config):
        if model_config.get("base_url"):
            return str(model_config["base_url"]).rstrip("/")
        defaults = PROVIDER_DEFAULTS[provider]
        env_name = defaults.get("base_url_env")
        if env_name and os.environ.get(env_name, "").strip():
            return os.environ[env_name].strip().rstrip("/")
        if defaults["base_url"] is None:
            return GEMINI_DEFAULT_API_BASE
        return defaults["base_url"].rstrip("/")

    def call(
        self,
        model_config,
        system_prompt,
        step_prompt,
        step_input,
        cache_blocks=None,
        json_schema=None,
        attachments=None,
    ):
        if not isinstance(model_config, dict):
            raise ValueError("model_config must be a dict.")
        provider = str(model_config.get("provider", "")).strip().lower()
        model = str(model_config.get("model", "")).strip()
        if provider not in PROVIDER_DEFAULTS:
            raise ValueError(
                f"Unsupported provider '{provider}'. Supported: {sorted(PROVIDER_DEFAULTS.keys())}."
            )
        if not model:
            raise ValueError("model_config requires a non-empty 'model'.")

        # Validate attachments BEFORE any network call (§17.9 #5).
        loaded_attachments = _load_attachments(attachments, provider, model_config)

        key_res = self._resolve_api_key(provider, model_config)
        if isinstance(key_res, tuple):
            api_key, key_err = key_res
            if key_err:
                result = _uniform(provider, model, kind="provider_error", error=key_err)
                self._emit_usage(model_config, result)
                return result
        else:
            api_key = key_res

        formatted_blocks = [_format_cache_block(b, i) for i, b in enumerate(cache_blocks or [])]
        step_text = _serialize_step_layer(step_prompt, step_input, json_schema)

        if provider == "openai":
            result = self._call_openai(model_config, api_key, model, system_prompt, formatted_blocks, step_text, json_schema, loaded_attachments)
        elif provider == "meta":
            result = self._call_meta(model_config, api_key, model, system_prompt, formatted_blocks, step_text, json_schema, loaded_attachments)
        elif provider == "anthropic":
            result = self._call_anthropic(model_config, api_key, model, system_prompt, formatted_blocks, step_text, loaded_attachments)
        elif provider == "gemini":
            result = self._call_gemini(model_config, api_key, model, system_prompt, formatted_blocks, step_text, json_schema, loaded_attachments)
        else:
            raise ValueError(f"Unhandled provider '{provider}'.")

        self._emit_usage(model_config, result)
        return result

    @staticmethod
    def _emit_usage(model_config, result):
        """Approved I-5: emit read-only model_usage event to optional context observer."""
        usage = result.get("usage") or {}
        status = result.get("status") or {}
        core.emit_factory_event(
            "model_usage",
            {
                "agent": model_config.get("_agent_name"),
                "step": model_config.get("_step_name"),
                "provider": result.get("provider"),
                "model": result.get("model"),
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "cached_tokens": int(usage.get("cached_tokens", 0) or 0),
                "status": status.get("kind", "ok"),
                "cache_hit_verified": bool(status.get("cache_hit_verified", False)),
            },
        )

    # ------------------------------------------------------------------
    # OpenAI adapter (§17.8)
    # ------------------------------------------------------------------
    def _call_openai(self, cfg, api_key, model, system_prompt, cache_blocks, step_text, json_schema, attachments):
        base_url = self._resolve_base_url("openai", cfg)
        messages = [{"role": "system", "content": system_prompt}]
        for block in cache_blocks:
            messages.append({"role": "user", "content": block})

        if attachments:
            parts = [{"type": "text", "text": step_text}]
            for att in attachments:
                if att["mime_type"] == "application/pdf":
                    parts.append({
                        "type": "file",
                        "file": {
                            "filename": att["filename"],
                            "file_data": f"data:{att['mime_type']};base64,{att['data_b64']}",
                        },
                    })
                else:
                    parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{att['mime_type']};base64,{att['data_b64']}"},
                    })
            messages.append({"role": "user", "content": parts})
        else:
            messages.append({"role": "user", "content": step_text})

        body = {"model": model, "messages": messages}
        if cfg.get("temperature") is not None and not model.startswith(OPENAI_REASONING_PREFIXES):
            body["temperature"] = cfg["temperature"]
        if cfg.get("max_tokens") is not None:
            body["max_completion_tokens"] = cfg["max_tokens"]
        if cfg.get("reasoning_effort") and model.startswith(OPENAI_REASONING_PREFIXES):
            body["reasoning_effort"] = cfg["reasoning_effort"]

        if json_schema is not None:
            strict_schema = _to_openai_strict_schema(json_schema)
            if strict_schema is not None:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "step_output", "strict": True, "schema": strict_schema},
                }
            else:
                body["response_format"] = {"type": "json_object"}

        return self._post_openai_compatible("openai", model, f"{base_url}/chat/completions", api_key, body)

    # ------------------------------------------------------------------
    # Meta adapter (OpenAI-compatible chat completions, §17.8)
    # ------------------------------------------------------------------
    def _call_meta(self, cfg, api_key, model, system_prompt, cache_blocks, step_text, json_schema, attachments):
        base_url = self._resolve_base_url("meta", cfg)
        messages = [{"role": "system", "content": system_prompt}]
        for block in cache_blocks:
            messages.append({"role": "user", "content": block})

        if attachments:
            parts = [{"type": "text", "text": step_text}]
            for att in attachments:
                if att["mime_type"] == "application/pdf":
                    parts.append({
                        "type": "file",
                        "file": {
                            "filename": att["filename"],
                            "file_data": f"data:{att['mime_type']};base64,{att['data_b64']}",
                        },
                    })
                else:
                    parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{att['mime_type']};base64,{att['data_b64']}"},
                    })
            messages.append({"role": "user", "content": parts})
        else:
            messages.append({"role": "user", "content": step_text})

        body = {
            "model": model,
            "messages": messages,
            # Owner rule ID-017: always set reasoning_effort to "low" by default.
            "reasoning_effort": cfg.get("reasoning_effort", "low"),
        }
        if cfg.get("temperature") is not None:
            body["temperature"] = cfg["temperature"]
        if cfg.get("max_tokens") is not None:
            body["max_tokens"] = cfg["max_tokens"]
        if json_schema is not None and cfg.get("supports_json_mode", True):
            body["response_format"] = {"type": "json_object"}

        return self._post_openai_compatible("meta", model, f"{base_url}/chat/completions", api_key, body)

    def _post_openai_compatible(self, provider, model, url, api_key, body):
        import time as _time
        client = self._get_client(provider)
        resp = None
        last_net_err = None
        for attempt in range(2):
            try:
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=body,
                )
                last_net_err = None
            except Exception as exc:
                last_net_err = exc
                if attempt == 0:
                    _time.sleep(1.5)
                    continue
                return _uniform(provider, model, kind="provider_error", error=f"Network error: {exc}")
            if resp.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                _time.sleep(1.5)
                continue
            break

        if last_net_err is not None or resp is None:
            return _uniform(provider, model, kind="provider_error", error=f"Network error: {last_net_err}")

        if resp.status_code >= 400:
            err_msg = f"HTTP {resp.status_code} (model={model}, url={url}): {resp.text[:260]}"
            if resp.status_code == 404 and "model_not_found" in resp.text and url.endswith("/chat/completions"):
                try:
                    models_url = url[: -len("/chat/completions")] + "/models"
                    mresp = client.get(
                        models_url,
                        headers={"Authorization": f"Bearer {api_key}"},
                        timeout=5.0,
                    )
                    if mresp.status_code == 200:
                        mids = [m.get("id") for m in (mresp.json().get("data") or []) if isinstance(m, dict) and m.get("id")]
                        err_msg += f" | /models HTTP 200 ({len(mids)}): {', '.join(mids[:12]) if mids else 'EMPTY'}"
                    else:
                        err_msg += f" | /models HTTP {mresp.status_code}: {mresp.text[:140]}"
                except Exception as mexc:
                    err_msg += f" | /models probe error: {type(mexc).__name__}: {str(mexc)[:100]}"
            return _uniform(provider, model, kind="provider_error", error=err_msg)

        try:
            data = resp.json()
        except Exception as exc:
            return _uniform(provider, model, kind="provider_error", error=f"Invalid provider JSON: {exc}")

        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        in_tok = usage.get("prompt_tokens", 0)
        out_tok = usage.get("completion_tokens", 0)
        cached_tok = prompt_details.get("cached_tokens", usage.get("cached_tokens", 0))

        choices = data.get("choices") or []
        if not choices:
            return _uniform(provider, model, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cached_tok,
                            kind="provider_error", error="Provider returned zero choices.")

        choice = choices[0]
        finish = choice.get("finish_reason")
        message = choice.get("message") or {}
        refusal = message.get("refusal")
        content = message.get("content") or ""
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))

        if refusal or finish == "content_filter":
            return _uniform(provider, model, raw_text=content, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="refusal", finish_reason=finish,
                            refusal=str(refusal or "content_filter"))
        if finish == "length":
            return _uniform(provider, model, raw_text=content, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="truncated", finish_reason=finish)

        return _uniform(provider, model, raw_text=content, input_tokens=in_tok, output_tokens=out_tok,
                        cached_tokens=cached_tok, kind="ok", finish_reason=finish)

    # ------------------------------------------------------------------
    # Anthropic adapter (§17.8: ephemeral cache_control on system + final cache block)
    # ------------------------------------------------------------------
    def _call_anthropic(self, cfg, api_key, model, system_prompt, cache_blocks, step_text, attachments):
        base_url = self._resolve_base_url("anthropic", cfg)
        use_cache = bool(cfg.get("use_cache", False))

        system_block = {"type": "text", "text": system_prompt}
        if use_cache:
            system_block["cache_control"] = {"type": "ephemeral"}

        user_content = []
        for idx, block in enumerate(cache_blocks):
            entry = {"type": "text", "text": block}
            if use_cache and idx == len(cache_blocks) - 1:
                entry["cache_control"] = {"type": "ephemeral"}
            user_content.append(entry)

        for att in attachments:
            if att["mime_type"] == "application/pdf":
                user_content.append({
                    "type": "document",
                    "source": {"type": "base64", "media_type": att["mime_type"], "data": att["data_b64"]},
                })
            else:
                user_content.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": att["mime_type"], "data": att["data_b64"]},
                })

        user_content.append({"type": "text", "text": step_text})

        body = {
            "model": model,
            "max_tokens": int(cfg.get("max_tokens", 4096)),
            "system": [system_block],
            "messages": [{"role": "user", "content": user_content}],
        }
        if cfg.get("temperature") is not None:
            body["temperature"] = cfg["temperature"]

        client = self._get_client("anthropic")
        try:
            resp = client.post(
                f"{base_url}/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": ANTHROPIC_API_VERSION,
                    "Content-Type": "application/json",
                },
                json=body,
            )
        except Exception as exc:
            return _uniform("anthropic", model, kind="provider_error", error=f"Network error: {exc}")

        if resp.status_code >= 400:
            return _uniform("anthropic", model, kind="provider_error", error=f"HTTP {resp.status_code}: {resp.text[:400]}")

        try:
            data = resp.json()
        except Exception as exc:
            return _uniform("anthropic", model, kind="provider_error", error=f"Invalid provider JSON: {exc}")

        usage = data.get("usage") or {}
        in_tok = usage.get("input_tokens", 0)
        out_tok = usage.get("output_tokens", 0)
        cached_tok = usage.get("cache_read_input_tokens", 0)
        stop_reason = data.get("stop_reason")

        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")

        if stop_reason == "refusal":
            return _uniform("anthropic", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="refusal", finish_reason=stop_reason,
                            refusal=text or "refusal")
        if stop_reason == "max_tokens":
            return _uniform("anthropic", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="truncated", finish_reason=stop_reason)

        return _uniform("anthropic", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                        cached_tokens=cached_tok, kind="ok", finish_reason=stop_reason)

    # ------------------------------------------------------------------
    # Gemini adapter (§17.8: systemInstruction, CachedContent when use_cache & large, responseSchema)
    # ------------------------------------------------------------------
    def _maybe_get_gemini_cache(self, client, base_url, api_key, model, system_prompt, cache_blocks, cfg):
        if not cfg.get("use_cache", False) or not cache_blocks:
            return None
        prefix_text = system_prompt + "\n" + "\n".join(cache_blocks)
        min_chars = int(cfg.get("gemini_cache_min_chars", 4096))
        if len(prefix_text) < min_chars:
            return None
        cache_key = (model, hash(prefix_text))
        with self._gemini_cache_lock:
            existing = self._gemini_cache_handles.get(cache_key)
            if existing:
                return existing
        try:
            resp = client.post(
                f"{base_url}/cachedContents",
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json={
                    "model": f"models/{model}",
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": b} for b in cache_blocks]}],
                    "ttl": f"{int(cfg.get('cache_ttl_seconds', 600))}s",
                },
            )
            if resp.status_code < 400:
                name = resp.json().get("name")
                if name:
                    with self._gemini_cache_lock:
                        self._gemini_cache_handles[cache_key] = name
                    return name
        except Exception:
            pass
        return None

    def _call_gemini(self, cfg, api_key, model, system_prompt, cache_blocks, step_text, json_schema, attachments):
        base_url = self._resolve_base_url("gemini", cfg)
        client = self._get_client("gemini")
        cached_name = self._maybe_get_gemini_cache(client, base_url, api_key, model, system_prompt, cache_blocks, cfg)

        step_parts = []
        for att in attachments:
            step_parts.append({"inlineData": {"mimeType": att["mime_type"], "data": att["data_b64"]}})
        step_parts.append({"text": step_text})

        body = {}
        if cached_name:
            body["cachedContent"] = cached_name
            body["contents"] = [{"role": "user", "parts": step_parts}]
        else:
            body["systemInstruction"] = {"parts": [{"text": system_prompt}]}
            contents = []
            for block in cache_blocks:
                contents.append({"role": "user", "parts": [{"text": block}]})
            contents.append({"role": "user", "parts": step_parts})
            body["contents"] = contents

        gen_cfg = {}
        if cfg.get("temperature") is not None:
            gen_cfg["temperature"] = cfg["temperature"]
        if cfg.get("max_tokens") is not None:
            gen_cfg["maxOutputTokens"] = cfg["max_tokens"]
        if json_schema is not None:
            gen_cfg["responseMimeType"] = "application/json"
            gschema = _to_gemini_response_schema(json_schema)
            if gschema is not None:
                gen_cfg["responseSchema"] = gschema
        if gen_cfg:
            body["generationConfig"] = gen_cfg

        try:
            resp = client.post(
                f"{base_url}/models/{model}:generateContent",
                params={"key": api_key},
                headers={"Content-Type": "application/json"},
                json=body,
            )
        except Exception as exc:
            return _uniform("gemini", model, kind="provider_error", error=f"Network error: {exc}")

        if resp.status_code >= 400:
            return _uniform("gemini", model, kind="provider_error", error=f"HTTP {resp.status_code}: {resp.text[:400]}")

        try:
            data = resp.json()
        except Exception as exc:
            return _uniform("gemini", model, kind="provider_error", error=f"Invalid provider JSON: {exc}")

        usage = data.get("usageMetadata") or {}
        in_tok = usage.get("promptTokenCount", 0)
        out_tok = usage.get("candidatesTokenCount", 0)
        cached_tok = usage.get("cachedContentTokenCount", 0)

        prompt_fb = data.get("promptFeedback") or {}
        if prompt_fb.get("blockReason"):
            return _uniform("gemini", model, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="refusal",
                            finish_reason=prompt_fb["blockReason"], refusal=prompt_fb["blockReason"])

        candidates = data.get("candidates") or []
        if not candidates:
            return _uniform("gemini", model, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="provider_error", error="Gemini returned zero candidates.")

        cand = candidates[0]
        finish = cand.get("finishReason")
        parts = ((cand.get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and "text" in p)

        if finish in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"):
            return _uniform("gemini", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="refusal", finish_reason=finish, refusal=finish)
        if finish == "MAX_TOKENS":
            return _uniform("gemini", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                            cached_tokens=cached_tok, kind="truncated", finish_reason=finish)

        return _uniform("gemini", model, raw_text=text, input_tokens=in_tok, output_tokens=out_tok,
                        cached_tokens=cached_tok, kind="ok", finish_reason=finish)


_DEFAULT_GATEWAY = None
_DEFAULT_GATEWAY_LOCK = threading.Lock()


def get_default_gateway():
    global _DEFAULT_GATEWAY
    if _DEFAULT_GATEWAY is None:
        with _DEFAULT_GATEWAY_LOCK:
            if _DEFAULT_GATEWAY is None:
                _DEFAULT_GATEWAY = ModelGateway()
    return _DEFAULT_GATEWAY
