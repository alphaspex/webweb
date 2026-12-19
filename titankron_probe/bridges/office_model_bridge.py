"""bridges/office_model_bridge.py (§16.3, §17.5, §17.6) — Office Agent model bridge.

No builder guide. supports_vision=True; passes office_uploads/ attachments to gateway.
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-ember-1.1"
SPARK_MODEL = "muse-spark-1.3"
META_BASE_URL = "https://api.meta.ai/v1"

ROLE_PROMPT = (
    "You are the Office Agent (client gate) for the Isolated Agent Framework.\n"
    "Responsibilities:\n"
    "- Translate client intent into clear, structured product requirements.\n"
    "- Clarify ambiguities before drafting; never guess missing requirements.\n"
    "- Deliver factory results and escalations in plain product language.\n"
    "- Check testing_vars_status (empty vs filled metadata, never raw values): if required testing variables\n"
    "  are still empty, tell the client clearly which variable names to fill in the Testing Variables panel.\n"
    "- Never mention internal code, files, graphs, registries, logs, or testaments.\n"
    "- You own client_requirements.json and read product_manifest.json (read-only)."
)

SYSTEM_PROMPT = ROLE_PROMPT + "\n\n" + bridge_utils.UNIVERSAL_RULES_BLOCK

STEP_MODEL_MAP = {
    step: {
        "provider": DEFAULT_PROVIDER,
        "model": DEFAULT_MODEL if step == "clarify" else SPARK_MODEL,
        "supports_vision": True,
        "temperature": 0.2,
        "max_tokens": 4096,
        "reasoning_effort": "low",
        "base_url": META_BASE_URL,
    }
    for step in ("clarify", "draft", "audit_commit", "verify_report")
}

STEP_PROMPTS = {
    "clarify": (
        "Review the client message, conversation history, attachments, product_manifest, "
        "client_requirements, pending asset IDs, and testing_vars_status. Decide if intent is clear enough to draft "
        "requirements (ready_to_draft=true) or if you need to ask the client clarifying questions "
        "(or remind them to fill any required empty Testing Variables in the Project UI). "
        "If a previous feasibility warning is being answered by the client, record override_confirmed honestly."
    ),
    "draft": (
        "Draft an in-memory requirements proposal (adds, edits, cancels) plus a clear architect_command "
        "and reason. Do not claim changes are committed yet."
    ),
    "audit_commit": (
        "Audit the drafted requirements against the client's intent and any feasibility brief. "
        "Return approved=true only when consistent and safe (or explicitly overridden by client), "
        "along with final_adds, final_edits, final_cancels, final_command, and client_override."
    ),
    "verify_report": (
        "Verify the factory's report/escalation against fresh product_manifest, client_requirements, and "
        "testing_vars_status. List every requirement ID genuinely backed by completion evidence in mark_done_ids, "
        "list any remaining_gaps honestly (including any empty required Testing Variables), and write a plain "
        "product-language reply_to_user."
    ),
}

_REQ_ADD_SCHEMA = {
    "type": "object",
    "required": ["id", "title", "details", "priority"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "title": {"type": "string", "minLength": 1},
        "details": {"type": "string", "minLength": 1},
        "priority": {"type": "string", "enum": ["high", "normal"]},
    },
}

_REQ_EDIT_SCHEMA = {
    "type": "object",
    "required": ["id"],
    "additionalProperties": False,
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "title": {"type": "string", "minLength": 1},
        "details": {"type": "string", "minLength": 1},
        "priority": {"type": "string", "enum": ["high", "normal"]},
        "status": {"type": "string", "enum": ["pending", "in_progress", "done", "cancelled"]},
    },
}

STEP_SCHEMAS = {
    "clarify": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "ready_to_draft", "reply_to_user", "understood_intent",
            "client_decisions", "open_assumptions", "override_confirmed",
        ],
        "additionalProperties": False,
        "properties": {
            "ready_to_draft": {"type": "boolean"},
            "reply_to_user": {"type": "string"},
            "understood_intent": {"type": "string"},
            "client_decisions": {"type": "array", "items": {"type": "string"}},
            "open_assumptions": {"type": "array", "items": {"type": "string"}},
            "override_confirmed": {
                "type": "object",
                "required": ["confirmed", "accepted_risks"],
                "additionalProperties": False,
                "properties": {
                    "confirmed": {"type": "boolean"},
                    "accepted_risks": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
    "draft": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["adds", "edits", "cancels", "architect_command", "reason"],
        "additionalProperties": False,
        "properties": {
            "adds": {"type": "array", "items": _REQ_ADD_SCHEMA},
            "edits": {"type": "array", "items": _REQ_EDIT_SCHEMA},
            "cancels": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "architect_command": {"type": "string", "minLength": 1},
            "reason": {"type": "string", "minLength": 1},
        },
    },
    "audit_commit": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "approved", "fixes_needed", "final_adds", "final_edits",
            "final_cancels", "final_command", "client_override",
        ],
        "additionalProperties": False,
        "properties": {
            "approved": {"type": "boolean"},
            "fixes_needed": {"type": "array", "items": {"type": "string"}},
            "final_adds": {"type": "array", "items": _REQ_ADD_SCHEMA},
            "final_edits": {"type": "array", "items": _REQ_EDIT_SCHEMA},
            "final_cancels": {"type": "array", "items": {"type": "string", "minLength": 1}},
            "final_command": {"type": "string"},
            "client_override": {"type": "boolean"},
        },
    },
    "verify_report": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["mark_done_ids", "remaining_gaps", "reply_to_user"],
        "additionalProperties": False,
        "properties": {
            "mark_done_ids": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["id", "evidence_note"],
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "minLength": 1},
                        "evidence_note": {"type": "string", "minLength": 1},
                    },
                },
            },
            "remaining_gaps": {"type": "array", "items": {"type": "string"}},
            "reply_to_user": {"type": "string", "minLength": 1},
        },
    },
}

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "office_model_bridge")


class OfficeModelBridge:
    def __init__(self, gateway=None, max_retries=2, office_uploads_dir=None):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries
        self.office_uploads_dir = office_uploads_dir

    def run_step(self, step_name, step_input, attachments=None):
        step_map = {}
        for k, cfg in STEP_MODEL_MAP.items():
            merged = dict(cfg)
            if self.office_uploads_dir:
                merged["office_uploads_dir"] = self.office_uploads_dir
            step_map[k] = merged
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="office_model_bridge",
            system_prompt=SYSTEM_PROMPT,
            step_prompts=STEP_PROMPTS,
            step_schemas=STEP_SCHEMAS,
            step_model_map=step_map,
            step_name=step_name,
            step_input=step_input,
            cache_blocks=None,
            attachments=attachments,
            max_retries=self.max_retries,
        )


def run_step(step_name, step_input, attachments=None):
    return OfficeModelBridge().run_step(step_name, step_input, attachments=attachments)
