from app.workflow_intent.compiler import compile_intent, move_action, move_from, move_to


def _is_terminal_key(stage_key: str) -> bool:
    return stage_key in ("approved", "rejected", "citizen_return")
from app.workflow_intent.extract import looks_like_sop
from app.workflow_intent.portal_initial import (
    apply_portal_initial,
    ensure_first_processing_officer,
)
from app.workflow_intent import policy
from app.workflow_intent.validator import validate_intent


DOMICILE = """
The applicant submits the application through the portal, which is assigned to the
Dealing Assistant for document scrutiny (SLA: 2 working days). The Dealing Assistant
has the following action buttons: Forward to Tehsildar and Send Back to Citizen is
not available at this level.

The Tehsildar reviews the application (SLA: 3 working days) and has the following
action buttons: Forward for Field Verification, Recommend to SDM, and Send Back to
Dealing Assistant.

The Field Verification Officer receives the application for verification (SLA: 5
working days) and has the following action buttons: Submit Verification Report and
Send Back for Clarification.

The SDM (Approving Authority) examines the application (SLA: 3 working days) and has
the following action buttons: Approve, Reject, Send Back to Tehsildar, and Send Back
to Citizen.

Whenever the SDM uses Send Back to Citizen, the application is returned to the
applicant. After resubmission, the application must be routed back to the SDM for
further processing.

Once the citizen resubmits the application, the workflow must restart from the first
processing level, i.e., Dealing Assistant.
"""

# Naive LLM output: loops, DA citizen send-back, resubmit edges.
LLM_DOMICILE = {
    "stages": [
        {
            "key": "da",
            "stepName": "Dealing Assistant",
            "slaWorkingDays": 2,
            "isInitial": True,
        },
        {"key": "tehsildar", "stepName": "Tehsildar", "slaWorkingDays": 3},
        {
            "key": "fvo",
            "stepName": "Field Verification Officer",
            "slaWorkingDays": 5,
        },
        {"key": "sdm", "stepName": "SDM", "slaWorkingDays": 3},
        {
            "key": "da_after_resubmit",
            "stepName": "Dealing Assistant after citizen resubmit",
        },
    ],
    "moves": [
        {
            "from": "da",
            "to": "tehsildar",
            "actionLabel": "Forward to Tehsildar",
            "roleLabel": "Dealing Assistant",
        },
        {
            "from": "tehsildar",
            "to": "fvo",
            "actionLabel": "Forward for Field Verification",
            "roleLabel": "Tehsildar",
        },
        {
            "from": "tehsildar",
            "to": "sdm",
            "actionLabel": "Recommend to SDM",
            "roleLabel": "Tehsildar",
        },
        {
            "from": "tehsildar",
            "to": "da",
            "actionLabel": "Send Back to Dealing Assistant",
            "roleLabel": "Tehsildar",
        },
        {
            "from": "fvo",
            "to": "tehsildar",
            "actionLabel": "Submit Verification Report",
            "roleLabel": "Field Verification Officer",
        },
        {
            "from": "tehsildar",
            "to": "fvo",
            "actionLabel": "Send Back to Field Verification Officer",
            "roleLabel": "Tehsildar",
        },
        {
            "from": "sdm",
            "to": "approved",
            "actionLabel": "Approve",
            "roleLabel": "SDM",
        },
        {
            "from": "sdm",
            "to": "rejected",
            "actionLabel": "Reject",
            "roleLabel": "SDM",
        },
        {
            "from": "sdm",
            "to": "tehsildar",
            "actionLabel": "Send Back to Tehsildar",
            "roleLabel": "SDM",
        },
        {
            "from": "sdm",
            "to": "citizen",
            "actionLabel": "Send Back to Citizen",
            "roleLabel": "SDM",
        },
        {
            "from": "da",
            "to": "citizen",
            "actionLabel": "Send Back to Citizen",
            "roleLabel": "Dealing Assistant",
        },
        {
            "from": "citizen_return",
            "to": "da",
            "actionLabel": "Resubmit",
            "roleLabel": "Citizen",
        },
        {
            "from": "citizen_return",
            "to": "sdm",
            "actionLabel": "Resubmit to SDM",
            "roleLabel": "Citizen",
        },
    ],
    "policies": {},
    "questions": [{"key": "resubmit_route", "prompt": "Where after resubmit?"}],
}


def test_domicile_looks_like_sop():
    assert looks_like_sop(DOMICILE) is True
    assert looks_like_sop("Add Reject on SDM") is False


def test_compiler_fixes_naive_domicile_llm():
    out = compile_intent(LLM_DOMICILE, DOMICILE)
    keys = {s["key"] for s in out["stages"]}
    names = " ".join(str(s.get("stepName") or "") for s in out["stages"]).lower()

    assert "approved" in keys
    assert "rejected" in keys
    assert "citizen_return" in keys
    assert "da_after_resubmit" not in keys
    assert "resubmit" not in names

    citizen = next(s for s in out["stages"] if s["key"] == "citizen_return")
    assert citizen.get("isFinal") is True

    assert out["policies"]["onCitizenResubmit"] == "restart_workflow"
    assert not any(q.get("key") == "resubmit_route" for q in out["questions"])

    citizen_from = [
        move_from(m)
        for m in out["moves"]
        if "citizen" in move_action(m).lower()
    ]
    assert citizen_from
    assert all(frm == "sdm" or "sdm" in frm for frm in citizen_from)
    assert "da" not in citizen_from

    assert not any(move_from(m) == "citizen_return" for m in out["moves"])

    send_back_da = next(
        m
        for m in out["moves"]
        if "send back" in move_action(m).lower()
        and "dealing assistant" in move_action(m).lower()
    )
    assert move_to(send_back_da) == "da"

    send_back_teh = next(
        m
        for m in out["moves"]
        if "send back" in move_action(m).lower()
        and "tehsildar" in move_action(m).lower()
        and move_from(m) == "sdm"
    )
    assert move_to(send_back_teh) == "tehsildar"

    tehs = [s for s in out["stages"] if "tehsildar" in str(s.get("key"))]
    assert len(tehs) >= 2

    issues = validate_intent(out, DOMICILE)
    errors = [i for i in issues if i["severity"] == "error"]
    assert errors == []
    names = [str(s.get("stepName") or "").strip().lower() for s in out["stages"]]
    assert all(names)
    assert len(names) == len(set(names))


def test_normalize_adds_terminals():
    data = {
        "stages": [{"key": "sdm", "stepName": "SDM", "isInitial": True}],
        "moves": [
            {"from": "sdm", "to": "somewhere", "actionLabel": "Approve", "roleLabel": "SDM"},
            {
                "from": "sdm",
                "to": "x",
                "actionLabel": "Send Back to Citizen",
                "roleLabel": "SDM",
            },
        ],
        "policies": {},
        "questions": [],
    }
    out = compile_intent(data, DOMICILE)
    keys = {s["key"] for s in out["stages"]}
    assert "approved" in keys
    assert "citizen_return" in keys
    assert out["policies"]["onCitizenResubmit"] == "restart_workflow"


def test_inserts_dealing_assistant_when_llm_skips_to_tehsildar():
    intro = (
        "The applicant submits through the portal, assigned to the Dealing Assistant "
        "for document scrutiny (SLA: 2 working days)."
    )
    data = {
        "stages": [{"key": "tehsildar", "stepName": "Tehsildar", "slaWorkingDays": 3}],
        "moves": [
            {
                "from": "tehsildar",
                "to": "approved",
                "actionLabel": "Approve",
                "roleLabel": "Tehsildar",
            },
        ],
        "policies": {},
        "questions": [],
    }
    graph = {
        "nodes": [
            {
                "stepId": 10,
                "name": "Assigned for application verification",
                "isInitial": True,
            }
        ],
        "edges": [],
    }
    out = ensure_first_processing_officer(compile_intent(data, intro), intro)
    out, _ = apply_portal_initial(out, graph, source_text=intro)
    assert any(
        "dealing assistant" in str(s.get("stepName") or "").lower()
        for s in out["stages"]
    )
    portal = next(m for m in out["moves"] if move_from(m) == policy.PORTAL_INITIAL_KEY)
    assert move_to(portal) != "tehsildar"
    assert "dealing assistant" in portal.get("roleLabel", "").lower()


def test_portal_initial_reuses_canvas_card():
    graph = {
        "nodes": [
            {
                "stepId": 99,
                "name": "Assigned for application verification",
                "isInitial": True,
            }
        ],
        "edges": [],
    }
    data = compile_intent(LLM_DOMICILE, DOMICILE)
    out, portal_id = apply_portal_initial(data, graph, source_text=DOMICILE)
    assert portal_id == 99
    assert not any(s.get("isInitial") for s in out["stages"])
    assert not any(
        "assigned for application verification"
        in str(s.get("stepName") or "").lower()
        for s in out["stages"]
    )
    portal_move = next(
        m for m in out["moves"] if move_from(m) == policy.PORTAL_INITIAL_KEY
    )
    assert move_to(portal_move) == "da"
    errors = validate_intent(out, DOMICILE, portal_initial_step_id=99)
    assert [e for e in errors if e["severity"] == "error"] == []


def test_send_back_reuses_desk_when_same_actions():
    stages = [
        {"key": "da", "stepName": "Dealing Assistant", "isInitial": True},
        {"key": "tehsildar", "stepName": "Tehsildar"},
    ]
    moves = [
        {
            "from": "da",
            "to": "tehsildar",
            "actionLabel": "Forward to Tehsildar",
            "roleLabel": "Dealing Assistant",
        },
        {
            "from": "tehsildar",
            "to": "da",
            "actionLabel": "Send Back to Dealing Assistant",
            "roleLabel": "Tehsildar",
        },
    ]
    out = compile_intent({"stages": stages, "moves": moves, "policies": {}}, "")
    send_back = next(m for m in out["moves"] if "send back" in move_action(m).lower())
    assert move_to(send_back) == "da"
    assert len(out["stages"]) == 2
    errors = [i for i in validate_intent(out) if i["severity"] == "error"]
    assert errors == []


def test_tehsildar_patwari_loop_reuses_tehsildar_card():
    data = {
        "stages": [
            {"key": "tehsildar", "stepName": "Tehsildar", "isInitial": True},
            {"key": "patwari", "stepName": "Patwari"},
        ],
        "moves": [
            {
                "from": "tehsildar",
                "to": "patwari",
                "actionLabel": "Forward to Patwari",
                "roleLabel": "Tehsildar",
            },
            {
                "from": "patwari",
                "to": "tehsildar",
                "actionLabel": "Forward to Tehsildar",
                "roleLabel": "Patwari",
            },
        ],
        "policies": {},
        "questions": [],
    }
    out = compile_intent(data, "")
    tehs = [s for s in out["stages"] if s["key"] == "tehsildar"]
    assert len(tehs) == 1
    loop = next(m for m in out["moves"] if move_from(m) == "patwari")
    assert move_to(loop) == "tehsildar"
    assert [i for i in validate_intent(out) if i["severity"] == "error"] == []


def test_second_tehsildar_visit_with_new_actions_keeps_two_cards():
    data = {
        "stages": [
            {"key": "tehsildar", "stepName": "Tehsildar", "isInitial": True},
            {"key": "patwari", "stepName": "Patwari"},
            {
                "key": "tehsildar_after_patwari",
                "stepName": "Tehsildar – After Patwari",
            },
        ],
        "moves": [
            {
                "from": "tehsildar",
                "to": "patwari",
                "actionLabel": "Forward to Patwari",
                "roleLabel": "Tehsildar",
            },
            {
                "from": "patwari",
                "to": "tehsildar_after_patwari",
                "actionLabel": "Return to Tehsildar",
                "roleLabel": "Patwari",
            },
            {
                "from": "tehsildar_after_patwari",
                "to": "approved",
                "actionLabel": "Approve Section",
                "roleLabel": "Tehsildar",
            },
        ],
        "policies": {},
        "questions": [],
    }
    out = compile_intent(data, "")
    tehs_keys = {
        s["key"]
        for s in out["stages"]
        if "tehsildar" in str(s.get("key")) and not _is_terminal_key(s["key"])
    }
    assert "tehsildar" in tehs_keys
    assert "tehsildar_after_patwari" in tehs_keys
    assert len(tehs_keys) >= 2
    assert [i for i in validate_intent(out) if i["severity"] == "error"] == []
