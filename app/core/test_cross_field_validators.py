import json
from pathlib import Path

from app.core.change_set import Op, OpType, apply_change_set
from app.core.context_selector import select_context, ContextLevel
from app.core.cross_field_validators import (
    extract_cross_field_rules_from_instruction,
    try_apply_cross_field_validators_edit,
)
from app.core.target_resolver import resolve_target, Outcome
from app.core.form_index import build_index

_UNTITLED = Path(
    "/Users/yashashvipaliwal/.cursor/projects/Users-yashashvipaliwal-Documents-GitHub-pcp-admin-portal/uploads/Untitled-5-L1-L3925-0.txt"
)

_REMOVE_PROMPT = "Please remove all the Cross Field from this JSON"


def _untitled_form() -> dict:
    return json.loads(_UNTITLED.read_text())


def test_remove_all_cross_field_prompt_clears_root_array():
    form = _untitled_form()
    assert len(form.get("crossFieldValidators") or []) == 2
    out = try_apply_cross_field_validators_edit(form, _REMOVE_PROMPT)
    assert out is not None
    updated, warnings = out
    assert "crossFieldValidators" not in updated
    assert any("Removed all crossFieldValidators" in w for w in warnings)
    profile_ids = [
        f["id"] for f in updated["sections"][0]["fields"] if isinstance(f, dict)
    ]
    assert "permanent_address_line" in profile_ids


def test_remove_prompt_does_not_trigger_field_clarify():
    form = _untitled_form()
    sel = select_context(form, _REMOVE_PROMPT)
    assert sel.level is not ContextLevel.CLARIFY
    res = resolve_target(build_index(form), _REMOVE_PROMPT)
    assert res.outcome is not Outcome.AMBIGUOUS


def test_add_cross_field_rule_from_expression_in_prompt():
    form = {
        "sections": [
            {
                "id": "s",
                "fields": [
                    {"id": "gender", "type": "select"},
                    {"id": "spouse_name", "type": "text"},
                ],
            }
        ]
    }
    prompt = (
        "Add cross field validator id my_rule expression: "
        "\"(gender == 'Female') AND NOT spouse_name\" "
        'errorMessage en: "Spouse required"'
    )
    rules = extract_cross_field_rules_from_instruction(prompt)
    assert len(rules) == 1
    assert "spouse_name" in rules[0]["expression"]
    out = try_apply_cross_field_validators_edit(form, prompt)
    assert out is not None
    updated, _ = out
    assert len(updated["crossFieldValidators"]) == 1
    assert updated["crossFieldValidators"][0]["id"] == "my_rule"


def test_user_typo_prompt_with_bare_expression_on_next_line():
    p = Path(
        "/Users/yashashvipaliwal/.cursor/projects/Users-yashashvipaliwal-Documents-GitHub-pcp-admin-portal/uploads/Untitled-5-L1-L3831-0.txt"
    )
    form = json.loads(p.read_text())
    assert not form.get("crossFieldValidators")
    prompt = (
        "add this below cross feild rule in this json\n"
        "(gender == 'Female' AND (marital_status == 'Married' OR "
        "marital_status == 'widowed')) AND NOT spouse_name"
    )
    out = try_apply_cross_field_validators_edit(form, prompt)
    assert out is not None
    updated, warnings = out
    assert len(updated.get("crossFieldValidators") or []) == 1
    rule = updated["crossFieldValidators"][0]
    assert rule["id"] == "spouse_name_required"
    assert "spouse_name" in rule["expression"]
    assert "Female" in rule["expression"]
    assert any("Added cross-field" in w for w in warnings)


def test_change_set_add_and_clear_cross_field_validators():
    form = {
        "sections": [{"id": "s", "fields": [{"id": "a", "type": "text"}]}],
        "crossFieldValidators": [
            {
                "id": "old",
                "type": "custom",
                "expression": "NOT a",
                "errorMessage": {"en": "A"},
            }
        ],
    }
    applied = apply_change_set(
        form,
        [
            Op(
                type=OpType.ADD_CROSS_FIELD_VALIDATOR,
                value={
                    "id": "new_rule",
                    "expression": "NOT a",
                    "errorMessage": {"en": "Need A"},
                },
            ),
            Op(type=OpType.CLEAR_CROSS_FIELD_VALIDATORS),
        ],
    )
    assert applied.ok
    assert "crossFieldValidators" not in applied.form