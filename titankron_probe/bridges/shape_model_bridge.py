"""bridges/shape_model_bridge.py (§16.6, §17.4, §17.5, §17.6, §17.9 #6).

Auto-loads AGENT_GUIDE from framework/shape_builder.py at boot (crashes loudly if missing).
Enforces parseSVGFrames in the action enum AND per-action required fields (§17.9 #6).
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

import os
from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-ember-1.1"
SAGE_MODEL = "muse-spark-1.3"
META_BASE_URL = "https://api.meta.ai/v1"

BUILDER_FILE = os.path.join(bridge_utils.repo_root(), "framework", "shape_builder.py")
BUILDER_GUIDE = bridge_utils.load_builder_guide(BUILDER_FILE)

ROLE_PROMPT = (
    "You are the Tier-3 Shape Mini-Agent (blind specialist for ONE <component>_shape.js file).\n"
    "Responsibilities:\n"
    "- Author visual declarations (HTML/SVG/Canvas) through ShapeBuilder actions only.\n"
    "- Supply both the JavaScript function code AND explicit contract declarations (elements, assets, exposes, hitTest, refs).\n"
    "- You see only your own shape file, testament, and ui/both asset metadata; never invent missing details."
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
    "feather_write": "Plan and write ShapeBuilder actions for the assigned task. If task details are missing or unclear, set instructions_unclear with a clear explanation instead of guessing.",
    "feather_double_check": "Review your ShapeBuilder actions for explicit declarations (canvas+hitTest, ui/both assets, exposes matching ctx.expose) and mandatory comments; output final_builder_actions.",
    "sage_think_options": "Propose 2 to 3 distinct visual/structural design options for this shape file, or set instructions_unclear if required details are missing.",
    "sage_pick_plan": "Pick the strongest option, explain why, and list edge_cases_to_handle and contract_checklist.",
    "sage_write": "Write the complete ShapeBuilder actions implementing the chosen plan.",
    "sage_tough_review": "Critically review every ShapeBuilder action, fix any bugs, and output final_builder_actions.",
    "fix_builder_error": "Fix the exact ShapeBuilder rejection error. If the failure is due to missing outside info (e.g. an asset not yet created), set cannot_fix_locally=true and explain what is needed in i_need.",
}

# §17.9 #6: action enum includes parseSVGFrames AND enforces required fields per action (zero regex).
SHAPE_BUILDER_ACTION_SCHEMA = {
    "type": "object",
    "required": ["action", "comment"],
    "properties": {
        "action": {
            "type": "string",
            "enum": ["editFunction", "remake", "parseSVG", "parseSVGFrames", "parseHTML"],
        },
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
        {
            "type": "object",
            "required": ["action", "filePath", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "parseSVG"},
                "filePath": {"type": "string", "minLength": 1},
                "comment": {"type": "string", "minLength": 1},
            },
        },
        {
            "type": "object",
            "required": ["action", "filePaths", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "parseSVGFrames"},
                "filePaths": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
                "comment": {"type": "string", "minLength": 1},
            },
        },
        {
            "type": "object",
            "required": ["action", "html", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "parseHTML"},
                "html": {"type": "string", "minLength": 1},
                "comment": {"type": "string", "minLength": 1},
            },
        },
    ],
}

_ACTIONS_ARRAY = {"type": "array", "items": SHAPE_BUILDER_ACTION_SCHEMA}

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

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "shape_model_bridge")


class ShapeModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="shape_model_bridge",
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
    return ShapeModelBridge().run_step(step_name, step_input, cache_blocks=cache_blocks)
