from app.core.fast_edit import try_apply_section_move, try_build_section_move_ops


def _three_sections() -> dict:
    return {
        "sections": [
            {
                "id": "application_details",
                "title": {"en": "Application Details"},
                "fields": [
                    {"id": "applicant_name", "type": "text", "label": {"en": "Name"}},
                ],
            },
            {
                "id": "service_details",
                "title": {"en": "Service Details"},
                "fields": [
                    {"id": "service_name", "type": "text", "label": {"en": "Service"}},
                ],
            },
            {
                "id": "documents",
                "title": {"en": "Documents"},
                "fields": [
                    {"id": "id_proof", "type": "file", "label": {"en": "ID Proof"}},
                ],
            },
        ]
    }


def test_prompt_moves_whole_section_below():
    form = _three_sections()
    out = try_apply_section_move(
        form,
        "move the entire Application Details section below Service Details",
    )
    assert out is not None
    updated, _ = out
    assert [s["id"] for s in updated["sections"]] == [
        "service_details",
        "application_details",
        "documents",
    ]
    assert [f["id"] for f in updated["sections"][1]["fields"]] == ["applicant_name"]


def test_prompt_moves_section_above():
    form = _three_sections()
    out = try_apply_section_move(form, "move Documents above Application Details")
    assert out is not None
    updated, _ = out
    assert [s["id"] for s in updated["sections"]] == [
        "documents",
        "application_details",
        "service_details",
    ]


def test_prompt_moves_section_to_top():
    form = _three_sections()
    out = try_apply_section_move(form, "move section 3 to the top")
    assert out is not None
    updated, _ = out
    assert [s["id"] for s in updated["sections"]] == [
        "documents",
        "application_details",
        "service_details",
    ]


def test_field_rename_is_not_a_section_move():
    assert try_build_section_move_ops(_three_sections(), "rename applicant name to Full Name") is None
