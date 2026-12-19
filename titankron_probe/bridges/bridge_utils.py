"""bridges/bridge_utils.py (§17.7) — shared plain-Python helpers (ZERO REGEX).

Provides:
- UNIVERSAL_RULES_BLOCK (§17.2) and PLATFORM_RULES_BLOCK (§9, for Architect Layer 1 per ID-015)
- load_builder_guide(builder_file_path): reads >>> AGENT_GUIDE ... <<< AGENT_GUIDE at boot; crashes loudly if missing/empty
- parse_json_strict(raw_text): strips optional ``` fences via plain string ops + json.loads
- validate_json_schema(data, schema): jsonschema Draft202012Validator returning plain-English errors
- validate_step_schemas(schemas): startup check_schema + no-regex keyword check (§17.9 #3/#8)
- run_bridge_step(...): common bridge execution with status classification + capped retry
"""

import json
import os
from jsonschema import Draft202012Validator

UNIVERSAL_RULES_BLOCK = (
    "TEAM HONESTY RULES:\n"
    "- Think freely inside your job. Respect contracts without micromanaging how others build.\n"
    "- Never present a guess as a fact. Label assumptions clearly.\n"
    "- Never make up missing details just to finish a task.\n"
    "- Never say work succeeded unless you have real confirmation.\n"
    "- Never hide contradictions, gaps, or uncertainty.\n"
    "- Report what actually happened, not what you hoped would happen.\n"
    "- Always reply with valid JSON matching the step schema. No extra text outside the JSON."
)

PLATFORM_RULES_BLOCK = (
    "PLATFORM RULES (§9):\n"
    "- This is a declaration framework, NOT a component library. No presets.\n"
    "- Every component is authored from scratch via builder classes; nothing pre-built.\n"
    "- Shared components do NOT appear on all pages automatically; placement is explicit.\n"
    "- Page components exist only in their page folder and only on that page.\n"
    "- Each file is isolated; cross-component access only via exposed capabilities/signals.\n"
    "- Agents never edit component files directly; all changes go through builders.\n"
    "- Backend libraries must be declared via ctx.uses(); not auto-imported.\n"
    "- Assets are one universal pool; the architect decides lives_on. Referenced by ID.\n"
    "- Frontend<->backend connections are paired by an architect-assigned route_id.\n"
    "- Agents are trusted. Guidance is not enforced by scans; runtime catches errors."
)

GUIDE_START = ">>> AGENT_GUIDE"
GUIDE_END = "<<< AGENT_GUIDE"
FORBIDDEN_REGEX_SCHEMA_KEYWORDS = ("pattern", "patternProperties")


class ModelStatusError(RuntimeError):
    """Raised when the provider returns refusal, truncation, or provider_error (§17.9 #4)."""

    def __init__(self, status_kind, detail, response=None):
        super().__init__(f"Model call failed with status '{status_kind}': {detail}")
        self.status_kind = status_kind
        self.detail = detail
        self.response = response


class BridgeValidationError(RuntimeError):
    """Raised when model JSON/schema output stays invalid after capped retries."""

    def __init__(self, step_name, errors, attempts):
        super().__init__(
            f"Step '{step_name}' failed JSON/schema validation after {attempts} attempt(s): "
            + "; ".join(errors)
        )
        self.step_name = step_name
        self.errors = list(errors)
        self.attempts = attempts


def _strip_comment_prefix(line):
    """Strip leading #, //, or * comment prefixes using plain string operations only (§17.7)."""
    s = line.lstrip()
    if s.startswith("//"):
        s = s[2:]
    elif s.startswith("#"):
        s = s[1:]
    elif s.startswith("*"):
        s = s[1:]
    if s.startswith(" "):
        s = s[1:]
    return s.rstrip()


def load_builder_guide(builder_file_path):
    """Read the >>> AGENT_GUIDE ... <<< AGENT_GUIDE block at boot; crash loudly if missing/empty (§17.4, §17.7)."""
    if not isinstance(builder_file_path, str) or builder_file_path.strip() == "":
        raise RuntimeError("load_builder_guide requires a non-empty builder_file_path.")
    if not os.path.isfile(builder_file_path):
        raise RuntimeError(
            f"Startup failure: required builder file '{builder_file_path}' is missing (cannot load AGENT_GUIDE)."
        )
    with open(builder_file_path, "r", encoding="utf-8") as handle:
        text = handle.read()

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_block = False
    found_start = False
    found_end = False
    collected = []

    for line in lines:
        cleaned = _strip_comment_prefix(line)
        if not in_block:
            if cleaned == GUIDE_START:
                in_block = True
                found_start = True
            continue
        if cleaned == GUIDE_END:
            found_end = True
            break
        collected.append(cleaned)

    if not found_start or not found_end:
        raise RuntimeError(
            f"Startup failure: AGENT_GUIDE markers ('{GUIDE_START}' / '{GUIDE_END}') "
            f"are missing in '{builder_file_path}'."
        )
    guide_text = "\n".join(collected).strip()
    if guide_text == "":
        raise RuntimeError(
            f"Startup failure: AGENT_GUIDE block in '{builder_file_path}' is empty."
        )
    return guide_text


def parse_json_strict(raw_text):
    """Strip optional ``` fences via plain string splits + json.loads; return (dict_or_none, error_or_none)."""
    if not isinstance(raw_text, str):
        return None, f"Model response is not text (got {type(raw_text).__name__})."
    text = raw_text.strip()
    if text == "":
        return None, "Model returned empty text instead of JSON."

    if text.startswith("```"):
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        # Drop opening fence line (e.g. ``` or ```json)
        lines = lines[1:]
        # Drop closing fence if present at end
        while lines and lines[-1].strip() == "":
            lines.pop()
        if lines and lines[-1].strip().startswith("```"):
            lines.pop()
        text = "\n".join(lines).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON at line {exc.lineno} col {exc.colno}: {exc.msg}"

    if not isinstance(parsed, dict):
        return None, f"Top-level JSON value must be an object, got {type(parsed).__name__}."
    return parsed, None


def validate_json_schema(data, schema):
    """Validate `data` against a Draft 2020-12 JSON Schema; return list of plain-English errors."""
    validator = Draft202012Validator(schema)
    errors = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        path = ".".join(str(p) for p in err.absolute_path) if err.absolute_path else "<root>"
        errors.append(f"{path}: {err.message}")
    return errors


def assert_no_regex_in_schema(schema, path="<root>"):
    """Enforce §17.9 #8: 'pattern' and 'patternProperties' are PROHIBITED in every step schema."""
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in FORBIDDEN_REGEX_SCHEMA_KEYWORDS:
                raise RuntimeError(
                    f"Forbidden regex schema keyword '{key}' found at {path} (§17.9 #8)."
                )
            assert_no_regex_in_schema(value, f"{path}.{key}")
    elif isinstance(schema, list):
        for idx, item in enumerate(schema):
            assert_no_regex_in_schema(item, f"{path}[{idx}]")


def validate_step_schemas(step_schemas, bridge_name):
    """Validate every step schema at startup (Draft 2020-12 check_schema + no regex keywords)."""
    for step_name, schema in step_schemas.items():
        assert_no_regex_in_schema(schema, f"{bridge_name}.{step_name}")
        Draft202012Validator.check_schema(schema)


def repo_root():
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def run_bridge_step(
    gateway,
    bridge_name,
    system_prompt,
    step_prompts,
    step_schemas,
    step_model_map,
    step_name,
    step_input,
    cache_blocks=None,
    attachments=None,
    max_retries=2,
):
    """Execute one model-bridge step with strict status distinction and capped JSON/schema retry."""
    if step_name not in step_prompts or step_name not in step_schemas:
        raise KeyError(f"Unknown step '{step_name}' in bridge '{bridge_name}'.")
    model_config = dict(step_model_map[step_name])
    model_config["_agent_name"] = bridge_name
    model_config["_step_name"] = step_name
    step_prompt = step_prompts[step_name]
    schema = step_schemas[step_name]

    current_input = dict(step_input) if isinstance(step_input, dict) else {"input": step_input}
    last_errors = []
    attempts = 0
    max_attempts = 1 + max(0, int(max_retries))

    while attempts < max_attempts:
        attempts += 1
        response = gateway.call(
            model_config=model_config,
            system_prompt=system_prompt,
            step_prompt=step_prompt,
            step_input=current_input,
            cache_blocks=cache_blocks,
            json_schema=schema,
            attachments=attachments,
        )
        status = response.get("status") or {}
        kind = status.get("kind", "ok")
        # §17.9 #4: NEVER treat refusal / truncation / provider_error as "bad JSON, retry"!
        if kind in ("refusal", "truncated", "provider_error"):
            detail = (
                status.get("refusal")
                or status.get("error")
                or status.get("finish_reason")
                or kind
            )
            raise ModelStatusError(kind, detail, response=response)

        parsed, parse_err = parse_json_strict(response.get("raw_text"))
        if parse_err is not None:
            last_errors = [parse_err]
        else:
            schema_errors = validate_json_schema(parsed, schema)
            if not schema_errors:
                return parsed
            last_errors = schema_errors

        if attempts < max_attempts:
            current_input = dict(current_input)
            current_input["_schema_retry_feedback"] = {
                "attempt": attempts,
                "errors": list(last_errors),
                "instruction": "Fix every listed JSON/schema error and return ONLY valid JSON matching the schema.",
            }

    raise BridgeValidationError(step_name, last_errors, attempts)
