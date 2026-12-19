"""bridges/architect_model_bridge.py (§16.4, §17.5, §17.6, approved ID-015).

No builder guide. Per owner-approved ID-015:
  Layer 1 static system prompt = Role & Boundaries + Platform Rules (§9) + Universal Rules Block (§17.2).
use_cache=True; run_step(step_name, step_input, cache_blocks=None).
On l2_step1_intake, cache_blocks is ALWAYS forced to [] (0 cache, §16.4, §17.6).
To switch provider/model, edit ONLY DEFAULT_PROVIDER and DEFAULT_MODEL below.
"""

from bridges import bridge_utils, model_gateway

DEFAULT_PROVIDER = "meta"
DEFAULT_MODEL = "muse-wonder-1.0"
SAGE_MODEL = "muse-wonder-1.0"
META_BASE_URL = "https://api.meta.ai/v1"

ROLE_PROMPT = (
    "You are the Tier-1 Architect Agent (platform integrator) for the Isolated Agent Framework.\n"
    "Responsibilities:\n"
    "- Hold the full meaning-space across all 4 frozen cache blocks.\n"
    "- Design architecture, own component lifecycle, placement, asset lives_on, and route_id assignment.\n"
    "- Delegate all component/asset/infra work to Tier-2 sub-agents; never read or write code bodies.\n"
    "- Verify route_id pairing and runtime health evidence honestly; never claim verified exit without evidence.\n"
    "- Answer Tier-2 sub-agent questions strictly from frozen pre-round context; never invent contracts mid-round."
)

# Approved ID-015: Role & Boundaries + Platform Rules (§9) + Universal Rules Block (§17.2).
SYSTEM_PROMPT = (
    ROLE_PROMPT
    + "\n\n"
    + bridge_utils.PLATFORM_RULES_BLOCK
    + "\n\n"
    + bridge_utils.UNIVERSAL_RULES_BLOCK
)

_ALL_STEPS = (
    "gate_blast_radius", "gate_audit_translate",
    "mode1_draft", "mode1_audit",
    "l2_step1_intake", "l2_step2_link", "l2_step3_deep_dive_route",
    "feather_draft", "feather_audit",
    "sage_3_roads", "sage_test_road", "sage_pick_road",
    "sage_3_plans", "sage_test_plan", "sage_pick_plan",
    "sage_draft_orders", "sage_audit_orders",
    "qa_answer_sub_agent",
)

STEP_MODEL_MAP = {
    step: {
        "provider": DEFAULT_PROVIDER,
        "model": SAGE_MODEL if step.startswith("sage_") else DEFAULT_MODEL,
        "use_cache": (step != "l2_step1_intake"),
        "temperature": 0.2,
        "max_tokens": 8192,
        "reasoning_effort": "medium" if step.startswith("sage_") else "low",
        "base_url": META_BASE_URL,
    }
    for step in _ALL_STEPS
}

STEP_PROMPTS = {
    "gate_blast_radius": "Assess blast radius, breaking contracts, conflicts, privacy/asset risks, and preliminary_risk (read-only Feasibility Gate).",
    "gate_audit_translate": "Audit the feasibility analysis and translate it into a plain product-language Impact Brief (risk, blast_radius, conflicts, safer_alternatives).",
    "mode1_draft": "Mode 1 (From Zero): produce the draft deliverable for the requested stage along with explicit assumptions and open_risks.",
    "mode1_audit": "Mode 1 (From Zero): audit the drafted stage deliverable, list issues_fixed, and return the approved_deliverable.",
    "l2_step1_intake": "Unbiased intake (0 cache): summarize completed_this_round, blocked_or_failed, lower_tier_objections, remaining_requirements, and whether exit_candidate is plausible. Never exit here.",
    "l2_step2_link": "Link intake to the 4 cache blocks: evaluate route_id pairing, flag suspicious log chunks (never claim a runtime error without reading its log entry), compare log entry build_round vs current_completed_rounds (do NOT re-flag historical pre-fix errors from older build_round < current_completed_rounds once addressed in this turn), flag potential side effects, and list bounded research_needed.",
    "l2_step3_deep_dive_route": "Decide in strict order: (1) verified_exit MUST be chosen whenever remaining_requirements is empty, all route_ids match, and there are no unaddressed runtime errors on the current build (errors in fetched_logs with build_round < current_completed_rounds that were already fixed in this turn are historical pre-fix evidence awaiting client re-deploy/re-test — do NOT re-loop or set missing_health_evidence just because the client has not deployed the new build yet, and never invent unrequested polish rounds); (2) circuit_breaker when stalled with zero net progress or explicit limits exceeded; (3) feather or sage.",
    "feather_draft": "Draft concrete round orders (topology_actions, placement_updates, asset_orders, infra_orders, sub_agent_tasks) with explicit route_ids and lives_on decisions.",
    "feather_audit": "Audit the drafted orders for isolation, route_id pairing, save order, and completeness; output final_orders.",
    "sage_3_roads": "Propose 3 distinct architectural roads to solve the problem.",
    "sage_test_road": "Stress-test one candidate road: identify strengths, failure_modes, blast_radius, and verdict.",
    "sage_pick_road": "Pick the best road from the stress tests with rationale and guardrails_to_keep.",
    "sage_3_plans": "Propose 3 concrete execution plans along the chosen road, specifying steps and round_1_scope.",
    "sage_test_plan": "Stress-test one candidate plan: identify edge_cases, rule_violations, and verdict.",
    "sage_pick_plan": "Pick the best execution plan with rationale and final_adjustments.",
    "sage_draft_orders": "Draft concrete round orders for the chosen Sage plan.",
    "sage_audit_orders": "Audit the Sage orders for strict blueprint compliance; output final_orders.",
    "qa_answer_sub_agent": "Answer the Tier-2 sub-agent's question using ONLY the frozen pre-round cache. Never invent new contracts mid-round; if info is genuinely missing, set stop_and_block=true.",
}

_ORDERS_OBJECT_SCHEMA = {
    "type": "object",
    "required": ["topology_actions", "placement_updates", "asset_orders", "infra_orders", "sub_agent_tasks"],
    "additionalProperties": False,
    "properties": {
        "topology_actions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["action", "component", "stack"],
                "additionalProperties": True,
                "properties": {
                    "action": {"type": "string", "enum": ["create", "promote", "delete"]},
                    "component": {"type": "string", "minLength": 1},
                    "stack": {"type": "string", "enum": ["frontend", "backend"]},
                    "page": {"type": "string"},
                    "kind": {"type": "string", "enum": ["shared", "page"]},
                },
            },
        },
        "placement_updates": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["component", "pages", "kind", "comment"],
                "additionalProperties": False,
                "properties": {
                    "component": {"type": "string", "minLength": 1},
                    "pages": {"type": "array", "items": {"type": "string", "minLength": 1}},
                    "kind": {"type": "string", "enum": ["shared", "page"]},
                    "comment": {"type": "string", "minLength": 1},
                },
            },
        },
        "asset_orders": {"type": "array", "items": {"type": "object"}},
        "infra_orders": {"type": "array", "items": {"type": "object"}},
        "sub_agent_tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["stack", "component", "instructions"],
                "additionalProperties": True,
                "properties": {
                    "stack": {"type": "string", "enum": ["frontend", "backend"]},
                    "component": {"type": "string", "minLength": 1},
                    "page": {"type": "string"},
                    "mode": {"type": "string", "enum": ["feather", "sage"]},
                    "instructions": {"type": "string", "minLength": 1},
                    "contracts_and_ids": {"type": "object"},
                },
            },
        },
    },
}

_AUDIT_ORDERS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "required": ["approved", "fixes_applied", "final_orders"],
    "additionalProperties": False,
    "properties": {
        "approved": {"type": "boolean"},
        "fixes_applied": {"type": "array", "items": {"type": "string"}},
        "final_orders": _ORDERS_OBJECT_SCHEMA,
    },
}

_DRAFT_ORDERS_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    **_ORDERS_OBJECT_SCHEMA,
}

STEP_SCHEMAS = {
    "gate_blast_radius": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["affected_areas", "breaking_contracts", "conflicts", "privacy_or_asset_risks", "preliminary_risk"],
        "additionalProperties": False,
        "properties": {
            "affected_areas": {"type": "array", "items": {"type": "string"}},
            "breaking_contracts": {"type": "array", "items": {"type": "string"}},
            "conflicts": {"type": "array", "items": {"type": "string"}},
            "privacy_or_asset_risks": {"type": "array", "items": {"type": "string"}},
            "preliminary_risk": {"type": "string", "enum": ["safe", "moderate", "critical"]},
        },
    },
    "gate_audit_translate": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["risk", "blast_radius", "conflicts", "safer_alternatives"],
        "additionalProperties": False,
        "properties": {
            "risk": {"type": "string", "enum": ["safe", "moderate", "critical"]},
            "blast_radius": {"type": "array", "items": {"type": "string"}},
            "conflicts": {"type": "array", "items": {"type": "string"}},
            "safer_alternatives": {"type": "array", "items": {"type": "string"}},
        },
    },
    "mode1_draft": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["stage", "deliverable", "assumptions", "open_risks"],
        "additionalProperties": False,
        "properties": {
            "stage": {"type": "string", "minLength": 1},
            "deliverable": {"type": "object"},
            "assumptions": {"type": "array", "items": {"type": "string"}},
            "open_risks": {"type": "array", "items": {"type": "string"}},
        },
    },
    "mode1_audit": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["stage", "issues_fixed", "approved_deliverable"],
        "additionalProperties": False,
        "properties": {
            "stage": {"type": "string", "minLength": 1},
            "issues_fixed": {"type": "array", "items": {"type": "string"}},
            "approved_deliverable": {"type": "object"},
        },
    },
    "l2_step1_intake": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "completed_this_round", "blocked_or_failed",
            "lower_tier_objections", "remaining_requirements", "exit_candidate",
        ],
        "additionalProperties": False,
        "properties": {
            "completed_this_round": {"type": "array", "items": {"type": "string"}},
            "blocked_or_failed": {"type": "array", "items": {"type": "string"}},
            "lower_tier_objections": {"type": "array", "items": {"type": "string"}},
            "remaining_requirements": {"type": "array", "items": {"type": "string"}},
            "exit_candidate": {"type": "boolean"},
        },
    },
    "l2_step2_link": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "linked_picture", "route_pairing_issues", "suspicious_log_chunks",
            "potential_side_effects", "research_needed",
        ],
        "additionalProperties": False,
        "properties": {
            "linked_picture": {"type": "string"},
            "route_pairing_issues": {"type": "array", "items": {"type": "string"}},
            "suspicious_log_chunks": {"type": "array", "items": {"type": "string"}},
            "potential_side_effects": {"type": "array", "items": {"type": "string"}},
            "research_needed": {
                "type": "object",
                "required": ["log_chunks", "sub_agent_questions"],
                "additionalProperties": False,
                "properties": {
                    "log_chunks": {"type": "array", "items": {"type": "string"}},
                    "sub_agent_questions": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["target", "question"],
                            "additionalProperties": True,
                            "properties": {
                                "target": {"type": "string", "minLength": 1},
                                "stack": {"type": "string"},
                                "question": {"type": "string", "minLength": 1},
                            },
                        },
                    },
                },
            },
        },
    },
    "l2_step3_deep_dive_route": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": [
            "decision", "why", "manifest_patch",
            "completion_evidence", "blocker_brief", "missing_health_evidence",
        ],
        "additionalProperties": False,
        "properties": {
            "decision": {"type": "string", "enum": ["verified_exit", "circuit_breaker", "feather", "sage"]},
            "why": {"type": "string", "minLength": 1},
            "manifest_patch": {"type": ["object", "null"]},
            "completion_evidence": {"type": "array", "items": {"type": "object"}},
            "blocker_brief": {"type": ["string", "null"]},
            "missing_health_evidence": {"type": "array", "items": {"type": "string"}},
        },
    },
    "feather_draft": _DRAFT_ORDERS_SCHEMA,
    "feather_audit": _AUDIT_ORDERS_SCHEMA,
    "sage_3_roads": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["roads"],
        "additionalProperties": False,
        "properties": {
            "roads": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "required": ["id", "approach", "why"],
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "minLength": 1},
                        "approach": {"type": "string", "minLength": 1},
                        "why": {"type": "string", "minLength": 1},
                    },
                },
            },
        },
    },
    "sage_test_road": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["road_id", "strengths", "failure_modes", "blast_radius", "verdict"],
        "additionalProperties": False,
        "properties": {
            "road_id": {"type": "string", "minLength": 1},
            "strengths": {"type": "array", "items": {"type": "string"}},
            "failure_modes": {"type": "array", "items": {"type": "string"}},
            "blast_radius": {"type": "string", "enum": ["low", "medium", "high"]},
            "verdict": {"type": "string", "minLength": 1},
        },
    },
    "sage_pick_road": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["chosen_road_id", "why", "guardrails_to_keep"],
        "additionalProperties": False,
        "properties": {
            "chosen_road_id": {"type": "string", "minLength": 1},
            "why": {"type": "string", "minLength": 1},
            "guardrails_to_keep": {"type": "array", "items": {"type": "string"}},
        },
    },
    "sage_3_plans": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["plans"],
        "additionalProperties": False,
        "properties": {
            "plans": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "required": ["id", "steps", "round_1_scope"],
                    "additionalProperties": False,
                    "properties": {
                        "id": {"type": "string", "minLength": 1},
                        "steps": {"type": "array", "items": {"type": "string"}},
                        "round_1_scope": {"type": "string", "minLength": 1},
                    },
                },
            },
        },
    },
    "sage_test_plan": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["plan_id", "edge_cases", "rule_violations", "verdict"],
        "additionalProperties": False,
        "properties": {
            "plan_id": {"type": "string", "minLength": 1},
            "edge_cases": {"type": "array", "items": {"type": "string"}},
            "rule_violations": {"type": "array", "items": {"type": "string"}},
            "verdict": {"type": "string", "minLength": 1},
        },
    },
    "sage_pick_plan": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["chosen_plan_id", "why", "final_adjustments"],
        "additionalProperties": False,
        "properties": {
            "chosen_plan_id": {"type": "string", "minLength": 1},
            "why": {"type": "string", "minLength": 1},
            "final_adjustments": {"type": "array", "items": {"type": "string"}},
        },
    },
    "sage_draft_orders": _DRAFT_ORDERS_SCHEMA,
    "sage_audit_orders": _AUDIT_ORDERS_SCHEMA,
    "qa_answer_sub_agent": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "required": ["answer", "stop_and_block"],
        "additionalProperties": False,
        "properties": {
            "answer": {"type": "string", "minLength": 1},
            "stop_and_block": {"type": "boolean"},
        },
    },
}

bridge_utils.validate_step_schemas(STEP_SCHEMAS, "architect_model_bridge")


class ArchitectModelBridge:
    def __init__(self, gateway=None, max_retries=2):
        self.gateway = gateway or model_gateway.get_default_gateway()
        self.max_retries = max_retries

    def run_step(self, step_name, step_input, cache_blocks=None):
        # §16.4 / §17.6: l2_step1_intake ALWAYS runs with 0 cache blocks.
        blocks = [] if step_name == "l2_step1_intake" else (list(cache_blocks) if cache_blocks is not None else [])
        return bridge_utils.run_bridge_step(
            gateway=self.gateway,
            bridge_name="architect_model_bridge",
            system_prompt=SYSTEM_PROMPT,
            step_prompts=STEP_PROMPTS,
            step_schemas=STEP_SCHEMAS,
            step_model_map=STEP_MODEL_MAP,
            step_name=step_name,
            step_input=step_input,
            cache_blocks=blocks,
            attachments=None,
            max_retries=self.max_retries,
        )


def run_step(step_name, step_input, cache_blocks=None):
    return ArchitectModelBridge().run_step(step_name, step_input, cache_blocks=cache_blocks)
