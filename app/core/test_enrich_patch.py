from app.core.enrich_patch import (
    apply_enrich_patch,
    fields_needing_enrich,
    materialize_enrich_output,
)


def _form():
    return {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "A"},
                "fields": [
                    {"id": "full_name", "type": "text", "label": {"en": "Full Name"}},
                    {
                        "id": "state",
                        "type": "select",
                        "label": {"en": "State"},
                        "datasource": {"url": "/geo"},
                        "kbKey": "geo.state_api",
                    },
                    {
                        "id": "gender",
                        "type": "select",
                        "label": {"en": "Gender"},
                        "options": [{"value": 1, "label": {"en": "Option 1"}}],
                    },
                    {
                        "id": "relation",
                        "type": "select",
                        "label": {"en": "Relation"},
                        "options": [{"value": 1, "label": {"en": "Option 1"}}],
                    },
                ],
            }
        ]
    }


def test_text_with_dependency_is_enriched():
    form = _form()
    form["sections"][0]["fields"].append(
        {"id": "challan_no", "type": "text", "label": {"en": "Challan No."}}
    )
    need = fields_needing_enrich(
        form,
        [{"fieldId": "challan_no", "dependency": "Visible when Payment Mode is Challan"}],
    )
    assert "challan_no" in need


def test_skips_text_and_bound_geo():
    need = fields_needing_enrich(
        _form(),
        [{"fieldId": "relation", "dependency": "Visible when applying = NO"}],
    )
    assert need == ["gender", "relation"]


def test_merge_patch_keeps_skeleton_ids():
    form = apply_enrich_patch(
        _form(),
        {
            "gender": {
                "options": [
                    {"value": 1, "label": {"en": "Male"}},
                    {"value": 2, "label": {"en": "Female"}},
                ]
            },
            "full_name": {"id": "renamed", "type": "textarea"},
        },
    )
    by_id = {f["id"]: f for s in form["sections"] for f in s["fields"]}
    assert "renamed" not in by_id
    assert by_id["full_name"]["type"] == "text"
    assert by_id["gender"]["options"][1]["label"]["en"] == "Female"


def test_empty_fields_patch_keeps_skeleton():
    skel = _form()
    form, err = materialize_enrich_output('{"fields":{}}', skel)
    assert err == ""
    assert [f["id"] for f in form["sections"][0]["fields"]] == [
        "full_name",
        "state",
        "gender",
        "relation",
    ]


def test_materialize_accepts_patch_or_full_form():
    skel = _form()
    patched, err = materialize_enrich_output(
        '{"fields":{"gender":{"options":[{"value":1,"label":{"en":"Male"}}]}}}',
        skel,
    )
    assert err == ""
    assert patched["sections"][0]["fields"][2]["options"][0]["label"]["en"] == "Male"
    assert patched["sections"][0]["fields"][0]["id"] == "full_name"

    reprinted, err2 = materialize_enrich_output(
        '{"sections":[{"id":"s1","title":{"en":"A"},"fields":'
        '[{"id":"full_name","type":"text","label":{"en":"Full Name"}}]}]}',
        skel,
    )
    assert err2 == ""
    assert len(reprinted["sections"][0]["fields"]) == 1
