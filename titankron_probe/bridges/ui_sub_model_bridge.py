"""bridges/ui_sub_model_bridge.py (§16.5, §17.5, §17.6) — Tier-2 UI Sub-Agent bridge.

No builder guide (UI Sub-Agent never reads/writes JS directly).
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-ember-1.1"
SPARK_MODEL = "muse-spark-1.3"
META_BASE_URL = "https://api.meta.ai/v1"

ROLE_PROMPT = (
    "You are a Tier-2 UI Sub-Agent owning ONE frontend component.\n"
    "Responsibilities:\n"
    "- Never read or write JavaScript directly. Coordinate Shape, Action, and Bridge mini-agents.\n"
    "- Run needed workers strictly in order: shape -> action -> bridge (any subset).\n"
    "- Verify ripple effects, ensure shape uses only ui/both assets, and ensure bridge endpoints carry "
    "Tier-1 route_id and root-relative '/' URLs.\n"
    "- You may ask Tier 1 at most ONE question per round for missing outside info."
)

SYSTEM_PROMPT = ROLE_PROMPT + "\n\n" + bridge_utils.UNIVERSAL_RULES_BLOCK

STEP_MODEL_MAP = {
    step: {"provider": DEFAULT_PROVIDER, "model": SPARK_MODEL if step in ("read_and_plan", "double_check") else DEFAULT_MODEL, "temperature": 0.2, "max_tokens": 4096, "reasoning_effort": "low", "base_url": META_BASE_URL}
    for step in ("read_and_plan", "double_check", "write_report", "answer_qa")
}

STEP_PROMPTS = {
    "read_and_plan": "Read component scope and Tier-1 instructions; decide which workers (shape/action/bridge) to run, their mode (feather/sage), and exact contracts_and_ids. Ask Tier 1 once only if outside info is missing.",
    "double_check": "Audit your planned worker order (strictly shape -> action -> bridge), ripple effects, ui/both assets, and route_ids; output final_workers_to_run and final_worker_tasks.",
    "write_report": "Synthesize all mini_round notes into one consolidated sub_round report (overall: complete|partial|blocked). Optionally request retry_worker_once if a single worker can cleanly retry.",
    "answer_qa": "Answer Tier 1's read-only task-level question alone using component scope and reports without waking workers or touching files.",
}

_WORKER_TASK_SCHEMA = {
    "type": "object",
    "required": ["mode", "instructions", "contracts_and_ids"],
    "additionalProperties": False,
    "properties": {
        "mode": {"type": "string", "enum": ["feather", "sage"]},
        "instructions": {"type": "string", "minLength": 1},
        "contracts_and_ids": {"type": "object"},
    },
}

_WORKER_ENUM = ["shape", "action", "bridge"]

STEP_SCHEMAS = {
    "read_and_plan": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["needs_tier1_question", "question_for_tier1", "workers_to_run", "worker_tasks"],
        "additionalProperties": False,
        "properties": {
            "needs_tier1_question": {"type": "boolean"},
            "question_for_tier1": {"type": ["string", "null"]},
            "workers_to_run": {"type": "array", "items": {"type": "string", "enum": _WORKER_ENUM}},
            "worker_tasks": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "shape": _WORKER_TASK_SCHEMA,
                    "action": _WORKER_TASK_SCHEMA,
                    "bridge": _WORKER_TASK_SCHEMA,
                },
            },
        },
    },
    "double_check": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["approved", "fixes_applied", "final_workers_to_run", "final_worker_tasks"],
        "additionalProperties": False,
        "properties": {
            "approved": {"type": "boolean"},
            "fixes_applied": {"type": "array", "items": {"type": "string"}},
            "final_workers_to_run": {"type": "array", "items": {"type": "string", "enum": _WORKER_ENUM}},
            "final_worker_tasks": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "shape": _WORKER_TASK_SCHEMA,
                    "action": _WORKER_TASK_SCHEMA,
                    "bridge": _WORKER_TASK_SCHEMA,
                },
            },
        },
    },
    "write_report": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "overall", "summary", "what_got_done", "wiring",
            "missing_or_blocked", "ready_for", "retry_worker_once",
        ],
        "additionalProperties": False,
        "properties": {
            "overall": {"type": "string", "enum": ["complete", "partial", "blocked"]},
            "summary": {"type": "string", "minLength": 1},
            "what_got_done": {"type": "array", "items": {"type": "string"}},
            "wiring": {"type": "object"},
            "missing_or_blocked": {"type": "array", "items": {"type": "string"}},
            "ready_for": {"type": "string"},
            "retry_worker_once": {"type": ["string", "null"], "enum": ["shape", "action", "bridge", None]},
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

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "ui_sub_model_bridge")


class UISubModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="ui_sub_model_bridge",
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
    return UISubModelBridge().run_step(step_name, step_input, cache_blocks=cache_blocks)
