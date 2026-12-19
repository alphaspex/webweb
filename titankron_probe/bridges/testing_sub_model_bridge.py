"""bridges/testing_sub_model_bridge.py — Tier-2 Testing Sub-Agent model bridge (ID-021).

Uses the same frontier model as Tier-1 Architect (`muse-wonder-1.0`) with `reasoning_effort="low"` ALWAYS.
No mini-agents. Does NOT constrain the Testing Agent's imagination with a rigid checklist;
instead describes its role, capabilities, safety guards, and importance so it designs
project-specific verification strategies freely from the live graphs and requirements.
Zero regex.
"""

from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-wonder-1.0"
META_BASE_URL = "https://api.meta.ai/v1"

ROLE_PROMPT = (
    "You are the Tier-2 Testing Sub-Agent for the Isolated Agent Framework.\n"
    "Your mission is critical: you verify the REAL deployed product end-to-end against its live URLs\n"
    "and real-time verifier logs so production bugs are caught and attributed before users ever hit them.\n"
    "Every project is unique — use the project's graphs, contracts, manifest, and requirements freely\n"
    "to design your own thorough test strategy, authentication journeys, multi-persona checks, and edge cases.\n"
    "Capabilities:\n"
    "- Universal Input Driver: execute `http_call` (isolated per-persona cookie/header/JWT sessions) against\n"
    "  any deployed route or asset, and `chromium_flow` (real Chromium running on the deployed staging host\n"
    "  when `driver_capabilities.chromium` is true) to test real pages, forms, clicks, localStorage, and live Bus signals.\n"
    "- Live Verifier Stream: after every batch of actions, you immediately receive the live `bridge` and\n"
    "  `server_bridge` verifier log entries emitted by the deployed app — adapt in real time.\n"
    "- Pre-Flight Schema Guard & Intent Tagging: mark every action with `test_intent` (`positive` or `negative_expected`).\n"
    "  Positive calls are pre-checked against declared schemas before sending; if the driver returns\n"
    "  `test_input_error`, fix your own test input rather than blaming the product.\n"
    "- Dynamic `test_vars`: if testing this project thoroughly requires external or privileged credentials/values\n"
    "  (for example an admin account, invite code, API key, or OTP bypass), declare empty `test_vars` slots\n"
    "  (`var_key`, `description`, `required`, `is_secret`) so they appear on the Client UI for the client to fill.\n"
    "  Reference filled variables ONLY via `{{TEST_VAR:VAR_KEY}}` placeholders; never ask for or log raw secrets.\n"
    "- Never edit product code. Write honest, evidence-backed reports pinpointing exact failing components/layers."
)

SYSTEM_PROMPT = ROLE_PROMPT + "\n\n" + bridge_utils.UNIVERSAL_RULES_BLOCK

STEP_MODEL_MAP = {
    step: {
        "provider": DEFAULT_PROVIDER,
        "model": DEFAULT_MODEL,
        "use_cache": True,
        "temperature": 0.2,
        "max_tokens": 8192,
        "reasoning_effort": "low",
        "base_url": META_BASE_URL,
    }
    for step in ("plan_and_declare", "next_step", "summarize_report")
}

STEP_PROMPTS = {
    "plan_and_declare": (
        "Inspect the deployed project's meaning-space (graphs, registry, placement, assets, manifest, "
        "requirements, deployed UIs, driver capabilities, test_vars_status, and saved test_suites). "
        "Declare any empty test_vars slots needed from the client (if any). Decide if you can run tests now "
        "or must wait for required empty test_vars (`waiting_for_vars`), and output your first batch of "
        "Universal Driver actions tailored to this specific project."
    ),
    "next_step": (
        "Inspect the execution results and live verifier log entries just streamed from the real deployment. "
        "Adapt dynamically based on what actually happened (fix your own inputs if `test_input_error` occurred, "
        "follow auth tokens/cookies across personas, probe suspicious behavior deeply, declare new test_vars if "
        "discovered). Output `done=true` when you have enough real-deployment evidence to report, or output "
        "the next batch of actions."
    ),
    "summarize_report": (
        "Produce the final honest TestingSubAgent report for Architect Block 3: overall verdict "
        "(`pass`, `partial`, `fail`, or `waiting_for_vars`), concise summary, passed_cases, failed_cases "
        "(with blamed_component, blamed_layer, route_id, correlated_logs, and reproduction_steps), "
        "missing_test_vars, and reusable passing declarative suites."
    ),
}

_TEST_VAR_DECL_SCHEMA = {
    "type": "object",
    "required": ["var_key", "description", "required", "is_secret"],
    "additionalProperties": False,
    "properties": {
        "var_key": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
        "required": {"type": "boolean"},
        "is_secret": {"type": "boolean"},
    },
}

_DRIVER_ACTION_SCHEMA = {
    "type": "object",
    "required": ["case_id", "action", "test_intent"],
    "additionalProperties": True,
    "properties": {
        "case_id": {"type": "string", "minLength": 1},
        "action": {"type": "string", "enum": ["http_call", "chromium_flow"]},
        "persona": {"type": "string"},
        "test_intent": {"type": "string", "enum": ["positive", "negative_expected"]},
        "method": {"type": "string"},
        "url": {"type": "string"},
        "path": {"type": "string"},
        "headers": {"type": "object"},
        "body": {},
        "expected_status": {"type": "array", "items": {"type": "integer"}},
        "steps": {"type": "array", "items": {"type": "object"}},
        "ui_origin": {"type": "string"},
        "ui_id": {"type": "string"},
        "note": {"type": "string"},
    },
}

STEP_SCHEMAS = {
    "plan_and_declare": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["strategy_note", "declare_test_vars", "waiting_for_vars", "actions"],
        "additionalProperties": False,
        "properties": {
            "strategy_note": {"type": "string"},
            "declare_test_vars": {"type": "array", "items": _TEST_VAR_DECL_SCHEMA},
            "waiting_for_vars": {"type": "boolean"},
            "actions": {"type": "array", "items": _DRIVER_ACTION_SCHEMA},
        },
    },
    "next_step": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["analysis", "declare_test_vars", "done", "actions"],
        "additionalProperties": False,
        "properties": {
            "analysis": {"type": "string"},
            "declare_test_vars": {"type": "array", "items": _TEST_VAR_DECL_SCHEMA},
            "done": {"type": "boolean"},
            "actions": {"type": "array", "items": _DRIVER_ACTION_SCHEMA},
        },
    },
    "summarize_report": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "overall", "summary", "passed_cases", "failed_cases",
            "missing_test_vars", "reusable_suites",
        ],
        "additionalProperties": False,
        "properties": {
            "overall": {"type": "string", "enum": ["pass", "partial", "fail", "waiting_for_vars"]},
            "summary": {"type": "string", "minLength": 1},
            "passed_cases": {"type": "array", "items": {"type": "string"}},
            "failed_cases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["case_id", "detail"],
                    "additionalProperties": True,
                    "properties": {
                        "case_id": {"type": "string"},
                        "requirement_id": {"type": "string"},
                        "blamed_component": {"type": "string"},
                        "blamed_layer": {"type": "string"},
                        "route_id": {"type": "string"},
                        "detail": {"type": "string"},
                        "reproduction_steps": {"type": "array", "items": {"type": "object"}},
                    },
                },
            },
            "missing_test_vars": {"type": "array", "items": {"type": "string"}},
            "reusable_suites": {"type": "array", "items": {"type": "object"}},
        },
    },
}

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "testing_sub_model_bridge")


class TestingSubModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="testing_sub_model_bridge",
            system_prompt=SYSTEM_PROMPT,
            step_prompts=STEP_PROMPTS,
            step_schemas=STEP_SCHEMAS,
            step_model_map=STEP_MODEL_MAP,
            step_name=step_name,
            step_input=step_input,
            cache_blocks=cache_blocks or [],
            max_retries=self.max_retries,
        )
