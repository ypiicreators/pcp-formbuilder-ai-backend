from app.kb.address_blocks import ADDRESS_BUNDLE_KEY, ADDRESS_POLICY_KEY
from app.kb.code_owned import apply_code_owned_overrides


def test_code_owned_strips_tehsil_text_from_bundle_payload():
    stale = {
        "key": ADDRESS_BUNDLE_KEY,
        "kind": "bundle",
        "title": "x",
        "body": "",
        "appliesTo": {"modes": [], "fieldTypes": [], "keywords": []},
        "payload": {
            "sections": [
                {
                    "id": "permanent_address_location_details",
                    "fields": [{"id": "tehsil_text"}, {"id": "village_text"}],
                }
            ]
        },
    }
    out = apply_code_owned_overrides([stale])
    perm = out[0]["payload"]["sections"][0]
    ids = [f["id"] for f in perm["fields"]]
    assert "tehsil" in ids
    assert "tehsil_text" not in ids
    assert "village_text" not in ids


def test_code_owned_refreshes_policy_body():
    stale = {
        "key": ADDRESS_POLICY_KEY,
        "kind": "policy",
        "title": "x",
        "body": "tehsil_text (text, English)",
        "appliesTo": {"modes": [], "fieldTypes": [], "keywords": []},
        "payload": None,
    }
    out = apply_code_owned_overrides([stale])
    assert "tehsil_text" not in out[0]["body"]
    assert "never tehsil_text" in out[0]["body"]