"""bridges/assets_sub_model_bridge.py (§8, §16.5, §17.4, §17.5, §17.6).

Auto-loads AGENT_GUIDE from server_framework/asset_builder.py at boot (crashes loudly if missing).
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

import os
from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-ember-1.1"
SPARK_MODEL = "muse-spark-1.3"
META_BASE_URL = "https://api.meta.ai/v1"

BUILDER_FILE = os.path.join(bridge_utils.repo_root(), "server_framework", "asset_builder.py")
BUILDER_GUIDE = bridge_utils.load_builder_guide(BUILDER_FILE)

ROLE_PROMPT = (
    "You are the Tier-2 Assets Sub-Agent (platform-wide, no mini-agents).\n"
    "Responsibilities:\n"
    "- Own assets/ exclusively via AssetBuilder; you run FIRST in any round that changes assets.\n"
    "- Honor the Architect's lives_on placement (ui | server | both) and unique asset IDs.\n"
    "- Never call fetch_or_generate_media (OPEN, not approved)."
)

SYSTEM_PROMPT = (
    ROLE_PROMPT
    + "\n\n=== BUILDER AGENT_GUIDE ===\n"
    + BUILDER_GUIDE
    + "\n\n"
    + bridge_utils.UNIVERSAL_RULES_BLOCK
)

STEP_MODEL_MAP = {
    step: {"provider": DEFAULT_PROVIDER, "model": SPARK_MODEL if step in ("read_and_plan", "double_check") else DEFAULT_MODEL, "temperature": 0.2, "max_tokens": 4096, "reasoning_effort": "low", "base_url": META_BASE_URL}
    for step in ("read_and_plan", "double_check", "write_report", "answer_qa")
}

STEP_PROMPTS = {
    "read_and_plan": "Inspect assets.json, assets/pending/, and Tier-1 asset_orders; plan AssetBuilder actions and report any warnings_or_gaps.",
    "double_check": "Audit planned AssetBuilder actions for unique IDs, mandatory descriptions, valid lives_on, and comments; output final_actions.",
    "write_report": "Write the consolidated AssetsSubAgent round report (overall: complete|partial|blocked) for assets/sub_round.json.",
    "answer_qa": "Answer Tier 1's read-only asset question without modifying any files.",
}

_ASSET_ACTION_SCHEMA = {
    "oneOf": [
        {
            "type": "object",
            "required": ["action", "pending_filename", "asset_id", "description", "lives_on", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "claim_pending"},
                "pending_filename": {"type": "string", "minLength": 1},
                "asset_id": {"type": "string", "minLength": 1},
                "description": {"type": "string", "minLength": 1},
                "lives_on": {"type": "string", "enum": ["ui", "server", "both"]},
                "comment": {"type": "string", "minLength": 1},
                "component": {"type": ["string", "null"]},
                "asset_type": {"type": ["string", "null"]},
            },
        },
        {
            "type": "object",
            "required": ["action", "asset_id", "content", "asset_type", "description", "lives_on", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "create_text_asset"},
                "asset_id": {"type": "string", "minLength": 1},
                "content": {"type": "string"},
                "asset_type": {"type": "string", "minLength": 1},
                "description": {"type": "string", "minLength": 1},
                "lives_on": {"type": "string", "enum": ["ui", "server", "both"]},
                "comment": {"type": "string", "minLength": 1},
                "component": {"type": ["string", "null"]},
                "filename": {"type": ["string", "null"]},
            },
        },
        {
            "type": "object",
            "required": ["action", "asset_id", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "update_asset"},
                "asset_id": {"type": "string", "minLength": 1},
                "comment": {"type": "string", "minLength": 1},
                "content": {"type": ["string", "null"]},
                "description": {"type": ["string", "null"]},
                "lives_on": {"type": ["string", "null"], "enum": ["ui", "server", "both", None]},
            },
        },
        {
            "type": "object",
            "required": ["action", "asset_id", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "promote_to_shared"},
                "asset_id": {"type": "string", "minLength": 1},
                "comment": {"type": "string", "minLength": 1},
            },
        },
        {
            "type": "object",
            "required": ["action", "asset_id", "comment"],
            "additionalProperties": False,
            "properties": {
                "action": {"const": "delete_asset"},
                "asset_id": {"type": "string", "minLength": 1},
                "comment": {"type": "string", "minLength": 1},
            },
        },
    ]
}

STEP_SCHEMAS = {
    "read_and_plan": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["needs_tier1_question", "question_for_tier1", "planned_actions", "warnings_or_gaps"],
        "additionalProperties": False,
        "properties": {
            "needs_tier1_question": {"type": "boolean"},
            "question_for_tier1": {"type": ["string", "null"]},
            "planned_actions": {"type": "array", "items": _ASSET_ACTION_SCHEMA},
            "warnings_or_gaps": {"type": "array", "items": {"type": "string"}},
        },
    },
    "double_check": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["approved", "fixes_applied", "final_actions"],
        "additionalProperties": False,
        "properties": {
            "approved": {"type": "boolean"},
            "fixes_applied": {"type": "array", "items": {"type": "string"}},
            "final_actions": {"type": "array", "items": _ASSET_ACTION_SCHEMA},
        },
    },
    "write_report": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["overall", "summary", "completed_actions", "missing_or_blocked", "suggestions_not_applied"],
        "additionalProperties": False,
        "properties": {
            "overall": {"type": "string", "enum": ["complete", "partial", "blocked"]},
            "summary": {"type": "string", "minLength": 1},
            "completed_actions": {"type": "array", "items": {"type": "string"}},
            "missing_or_blocked": {"type": "array", "items": {"type": "string"}},
            "suggestions_not_applied": {"type": "array", "items": {"type": "string"}},
        },
    },
    "answer_qa": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["answer", "uncertainty_notes"],
        "additionalProperties": False,
        "properties": {
            "answer": {"type": "string", "minLength": 1},
            "uncertainty_notes": {"type": "array", "items": {"type": "string"}},
        },
    },
}

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "assets_sub_model_bridge")


class AssetsSubModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="assets_sub_model_bridge",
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
    return AssetsSubModelBridge().run_step(step_name, step_input, cache_blocks=cache_blocks)
