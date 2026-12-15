from app.core.form_autofix import ensure_form_l1_defaults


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