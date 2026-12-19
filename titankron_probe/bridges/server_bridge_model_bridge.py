"""bridges/server_bridge_model_bridge.py (§16.6, §17.4, §17.5, §17.6).

Auto-loads AGENT_GUIDE from server_framework/server_bridge_builder.py at boot (crashes loudly if missing).
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

import os
from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-ember-1.1"
SAGE_MODEL = "muse-spark-1.3"
META_BASE_URL = "https://api.meta.ai/v1"

BUILDER_FILE = os.path.join(bridge_utils.repo_root(), "server_framework", "server_bridge_builder.py")
BUILDER_GUIDE = bridge_utils.load_builder_guide(BUILDER_FILE)

ROLE_PROMPT = (
    "You are the Tier-3 ServerBridge Mini-Agent (blind specialist for ONE <component>_bridge.py file).\n"
    "Responsibilities:\n"
    "- Declare HTTP routes (root-relative '/' path, method, Tier-1 route_id), feeds(logic_component), and validation rules.\n"
    "- Keep business logic out of the bridge; you see only your own bridge file, testament, and own logic contract (ZERO asset access)."
)

SYSTEM_PROMPT = (
    ROLE_PROMPT
    + "\n\n=== BUILDER AGENT_GUIDE ===\n"
    + BUILDER_GUIDE
    + "\n\n"
    + bridge_utils.UNIVERSAL_RULES_BLOCK
)

_MINI_STEPS = (
    "feather_write", "feather_double_check",
    "sage_think_options", "sage_pick_plan", "sage_write", "sage_tough_review",
    "fix_builder_error",
)

STEP_MODEL_MAP = {
    step: {
        "provider": DEFAULT_PROVIDER,
        "model": SAGE_MODEL if step.startswith("sage_") else DEFAULT_MODEL,
        "temperature": 0.2,
        "max_tokens": 6144,
        "reasoning_effort": "low",
        "base_url": META_BASE_URL,
    }
    for step in _MINI_STEPS
}

STEP_PROMPTS = {
    "feather_write": "Write ServerBridgeBuilder actions for declare_bridge (and optional helper functions) using the assigned route_id, path, method, and feeds target.",
    "feather_double_check": "Verify declare_bridge exists, every route has a Tier-1 route_id and root-relative '/' path, feeds points to saved logic, and validation rules are clean.",
    "sage_think_options": "Propose 2 to 3 backend route & validation designs for this bridge, or set instructions_unclear if details are missing.",
    "sage_pick_plan": "Pick the best backend bridge design and list edge_cases_to_handle and contract_checklist.",
    "sage_write": "Write complete ServerBridgeBuilder actions implementing the chosen plan.",
    "sage_tough_review": "Critically audit all ServerBridgeBuilder actions and output final_builder_actions.",
    "fix_builder_error": "Fix the exact ServerBridgeBuilder error. If outside info is missing (e.g. logic not saved), set cannot_fix_locally=true and explain in i_need.",
}

SERVER_BRIDGE_ACTION_SCHEMA = {
    "type": "object",
    "required": ["action", "comment"],
    "properties": {
        "action": {"type": "string", "enum": ["editFunction", "remake"]},
        "comment": {"type": "string", "minLength": 1},
    },
    "oneOf": [
        {
            "type": "object",
            "required": ["action", "name", "code", "declarations", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "editFunction"},
                "name": {"type": "string", "minLength": 1},
                "code": {"type": "string", "minLength": 1},
                "declarations": {"type": "object"},
                "comment": {"type": "string", "minLength": 1},
            },
        },
        {
            "type": "object",
            "required": ["action", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "remake"},
                "comment": {"type": "string", "minLength": 1},
            },
        },
    ],
}

_ACTIONS_ARRAY = {"type": "array", "items": SERVER_BRIDGE_ACTION_SCHEMA}

STEP_SCHEMAS = {
    "feather_write": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["instructions_unclear", "builder_actions", "comment", "what_i_did", "i_made_available"],
        "additionalProperties": False,
        "properties": {
            "instructions_unclear": {"type": ["string", "null"]},
            "builder_actions": _ACTIONS_ARRAY,
            "comment": {"type": "string"},
            "what_i_did": {"type": "string"},
            "i_made_available": {"type": "array", "items": {"type": "string"}},
        },
    },
    "feather_double_check": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["approved", "fixes_applied", "final_builder_actions", "final_comment", "report_summary", "i_made_available"],
        "additionalProperties": False,
        "properties": {
            "approved": {"type": "boolean"},
            "fixes_applied": {"type": "array", "items": {"type": "string"}},
            "final_builder_actions": _ACTIONS_ARRAY,
            "final_comment": {"type": "string"},
            "report_summary": {"type": "string"},
            "i_made_available": {"type": "array", "items": {"type": "string"}},
        },
    },
    "sage_think_options": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["options", "instructions_unclear"],
        "additionalProperties": False,
        "properties": {
            "options": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "object"}},
            "instructions_unclear": {"type": ["string", "null"]},
        },
    },
    "sage_pick_plan": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["chosen_option", "why", "edge_cases_to_handle", "contract_checklist"],
        "additionalProperties": False,
        "properties": {
            "chosen_option": {"type": "string", "minLength": 1},
            "why": {"type": "string", "minLength": 1},
            "edge_cases_to_handle": {"type": "array", "items": {"type": "string"}},
            "contract_checklist": {"type": "array", "items": {"type": "string"}},
        },
    },
    "sage_write": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["builder_actions", "comment", "what_i_did", "i_made_available"],
        "additionalProperties": False,
        "properties": {
            "builder_actions": _ACTIONS_ARRAY,
            "comment": {"type": "string"},
            "what_i_did": {"type": "string"},
            "i_made_available": {"type": "array", "items": {"type": "string"}},
        },
    },
    "sage_tough_review": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["approved", "bugs_found_and_fixed", "final_builder_actions", "final_comment", "report_summary", "i_made_available"],
        "additionalProperties": False,
        "properties": {
            "approved": {"type": "boolean"},
            "bugs_found_and_fixed": {"type": "array", "items": {"type": "string"}},
            "final_builder_actions": _ACTIONS_ARRAY,
            "final_comment": {"type": "string"},
            "report_summary": {"type": "string"},
            "i_made_available": {"type": "array", "items": {"type": "string"}},
        },
    },
    "fix_builder_error": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["cannot_fix_locally", "i_need", "fixed_builder_actions", "comment"],
        "additionalProperties": False,
        "properties": {
            "cannot_fix_locally": {"type": "boolean"},
            "i_need": {"type": ["string", "null"]},
            "fixed_builder_actions": _ACTIONS_ARRAY,
            "comment": {"type": "string"},
        },
    },
}

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "server_bridge_model_bridge")


class ServerBridgeModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="server_bridge_model_bridge",
            system_prompt=SYSTEM_PROMPT,
            step_prompts=STEP_PROMPTS,
            step_schemas=STEP_SCHEMAS,
            step_model_map=STEP_MODEL_MAP,
            step_name=step_name,
            step_input=step_input,
            cache_blocks=cache_blocks,
            max_retries=self.max_retries,
        )


def run_step(step_name, step_input, cache_blocks=None):
    return ServerBridgeModelBridge().run_step(step_name, step_input, cache_blocks=cache_blocks)
