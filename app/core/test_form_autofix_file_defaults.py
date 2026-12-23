from app.core.form_autofix import (
    ensure_form_l1_defaults,
    try_apply_fill_placeholders_edit,
)


def test_file_field_gets_builder_upload_defaults():
    form = {
        "sections": [
            {
                "id": "docs",
                "title": {"en": "Documents"},
                "fields": [
                    {
                        "id": "id_proof",
                        "type": "file",
                        "label": {"en": "ID"},
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    f = form["sections"][0]["fields"][0]
    assert f["allowedTypes"] == ["pdf", "jpg", "jpeg", "png"]
    assert f["minSizeKB"] == 500
    assert f["maxSizeMB"] == 3
    assert f["maxFiles"] == 1


def test_mistaken_max_size_kb_normalized_to_max_size_mb():
    form = {
        "sections": [
            {
                "id": "docs",
                "fields": [
                    {
                        "id": "scan",
                        "type": "file",
                        "label": {"en": "Scan"},
                        "maxSizeKB": 5,
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    f = form["sections"][0]["fields"][0]
    assert "maxSizeKB" not in f
    assert f["maxSizeMB"] == 3


def test_legacy_max_size_mb_five_becomes_three():
    form = {
        "sections": [
            {
                "id": "docs",
                "fields": [
                    {
                        "id": "scan",
                        "type": "file",
                        "label": {"en": "Scan"},
                        "maxSizeMB": 5,
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    assert form["sections"][0]["fields"][0]["maxSizeMB"] == 3


def test_mistaken_max_size_kb_three_stays_three_mb():
    form = {
        "sections": [
            {
                "id": "docs",
                "fields": [
                    {
                        "id": "scan",
                        "type": "file",
                        "label": {"en": "Scan"},
                        "maxSizeKB": 3,
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    f = form["sections"][0]["fields"][0]
    assert "maxSizeKB" not in f
    assert f["maxSizeMB"] == 3


def test_file_keeps_explicit_min_size_kb():
    form = {
        "sections": [
            {
                "id": "docs",
                "fields": [
                    {
                        "id": "scan",
                        "type": "file",
                        "label": {"en": "Scan"},
                        "minSizeKB": 200,
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    assert form["sections"][0]["fields"][0]["minSizeKB"] == 200


def test_missing_placeholder_uses_label_string():
    form = {
        "sections": [
            {
                "id": "s1",
                "title": {"en": "Basic"},
                "fields": [
                    {
                        "id": "full_name",
                        "type": "text",
                        "label": {"en": "Full Name", "pa": "ਪੂਰਾ ਨਾਮ"},
                    },
                    {
                        "id": "gender",
                        "type": "select",
                        "label": {"en": "Gender", "pa": "ਲਿੰਗ"},
                        "options": [{"value": 1, "label": {"en": "Male"}}],
                    },
                    {
                        "id": "notes",
                        "type": "textarea",
                        "label": {"en": "Notes", "pa": "ਨੋਟਸ"},
                        "placeholder": {"en": "", "pa": ""},
                    },
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    fields = form["sections"][0]["fields"]
    assert fields[0]["placeholder"]["en"] == "Enter Full Name"
    assert fields[0]["placeholder"]["pa"] == "ਪੂਰਾ ਨਾਮ ਦਰਜ ਕਰੋ"
    assert fields[1]["placeholder"]["en"] == "Select Gender"
    assert fields[1]["placeholder"]["pa"] == "ਲਿੰਗ ਚੁਣੋ"
    assert fields[2]["placeholder"]["en"] == "Enter Notes"
    assert fields[2]["placeholder"]["pa"] == "ਨੋਟਸ ਦਰਜ ਕਰੋ"


def test_existing_placeholder_is_not_overwritten():
    form = {
        "sections": [
            {
                "id": "s1",
                "fields": [
                    {
                        "id": "email",
                        "type": "email",
                        "label": {"en": "Email ID"},
                        "placeholder": {"en": "Enter official email", "pa": "ਈਮੇਲ"},
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    ph = form["sections"][0]["fields"][0]["placeholder"]
    assert ph["en"] == "Enter official email"
    assert ph["pa"] == "ਈਮੇਲ"


def test_table_column_placeholder_filled_file_skipped():
    form = {
        "sections": [
            {
                "id": "s1",
                "fields": [
                    {
                        "id": "members",
                        "type": "table",
                        "label": {"en": "Members"},
                        "columns": [
                            {
                                "id": "member_name",
                                "type": "text",
                                "label": {"en": "Member Name"},
                            },
                            {
                                "id": "proof",
                                "type": "file",
                                "label": {"en": "Proof"},
                            },
                        ],
                    }
                ],
            }
        ]
    }
    ensure_form_l1_defaults(form)
    table = form["sections"][0]["fields"][0]
    assert "placeholder" not in table
    assert table["columns"][0]["placeholder"]["en"] == "Enter Member Name"
    assert "placeholder" not in table["columns"][1]


def test_add_placeholders_prompt_fills_imported_form():
    form = {
        "sections": [
            {
                "id": "applicant_details",
                "fields": [
                    {
                        "id": "select_member",
                        "type": "select",
                        "label": {"en": "Select Member"},
                        "placeholder": {
                            "en": "Please select member",
                            "pa": "ਕਿਰਪਾ ਕਰਕੇ ਮੈਂਬਰ ਚੁਣੋ",
                        },
                    },
                    {
                        "id": "applicant_name",
                        "type": "text",
                        "label": {
                            "en": "Applicant Full Name (English)",
                            "pa": "ਅਰਜ਼ੀ ਦਾਤੇ ਦਾ ਪੂਰਾ ਨਾਂ (ਅੰਗ੍ਰੇਜ਼ੀ)",
                        },
                    },
                    {
                        "id": "gender",
                        "type": "select",
                        "label": {"en": "Gender", "pa": "ਲਿੰਗ"},
                    },
                    {
                        "id": "name",
                        "type": "text",
                        "label": {"en": "Applicant Name", "pa": "ਨਾਮ"},
                        "placeholder": {"en": "Enter Applicant Name"},
                    },
                    {
                        "id": "enter_aadhaar_number",
                        "type": "text",
                        "label": {
                            "en": "Enter Aadhaar Number",
                            "pa": "ਆਧਾਰ ਨੰਬਰ ਦਰਜ ਕਰੋ",
                        },
                    },
                    {
                        "id": "beneficiary_photo",
                        "type": "live_capture",
                        "label": {"en": "Date of Birth (dd/mm/yyyy)"},
                    },
                ],
            }
        ]
    }
    out = try_apply_fill_placeholders_edit(form, "add the placeholders in this json")
    assert out is not None
    updated, warnings = out
    by_id = {f["id"]: f for f in updated["sections"][0]["fields"]}
    assert by_id["select_member"]["placeholder"]["en"] == "Please select member"
    assert by_id["select_member"]["placeholder"]["pa"] == "ਕਿਰਪਾ ਕਰਕੇ ਮੈਂਬਰ ਚੁਣੋ"
    assert by_id["applicant_name"]["placeholder"]["en"] == (
        "Enter Applicant Full Name (English)"
    )
    assert by_id["applicant_name"]["placeholder"]["pa"] == (
        "ਅਰਜ਼ੀ ਦਾਤੇ ਦਾ ਪੂਰਾ ਨਾਂ (ਅੰਗ੍ਰੇਜ਼ੀ) ਦਰਜ ਕਰੋ"
    )
    assert by_id["gender"]["placeholder"]["en"] == "Select Gender"
    assert by_id["gender"]["placeholder"]["pa"] == "ਲਿੰਗ ਚੁਣੋ"
    assert by_id["name"]["placeholder"]["en"] == "Enter Applicant Name"
    assert by_id["name"]["placeholder"]["pa"] == "ਨਾਮ ਦਰਜ ਕਰੋ"
    assert by_id["enter_aadhaar_number"]["placeholder"]["en"] == "Enter Aadhaar Number"
    assert by_id["enter_aadhaar_number"]["placeholder"]["pa"] == "ਆਧਾਰ ਨੰਬਰ ਦਰਜ ਕਰੋ"
    assert "placeholder" not in by_id["beneficiary_photo"]
    assert form["sections"][0]["fields"][1].get("placeholder") is None
    assert any("Added placeholders" in w for w in warnings)


def test_add_placeholders_prompt_ignored_for_other_edits():
    assert try_apply_fill_placeholders_edit(
        {"sections": []}, "make applicant_name required"
    ) is None