"""The core KB pack must be valid and its geography cascade must bind correctly."""

from app.kb.binder import bind_kb_to_form
from app.kb.core_pack import APIS, CORE_PACK, POLICIES
from app.kb.validate import validate_create


def _as_live(entries):
    return [
        {
            "key": e.key,
            "kind": e.kind.value,
            "title": e.title,
            "body": e.body,
            "appliesTo": e.appliesTo.model_dump(),
            "payload": e.payload,
        }
        for e in entries
    ]


def test_pack_entries_are_valid_and_unique():
    keys = [e.key for e in CORE_PACK]
    assert len(keys) == len(set(keys))
    for e in CORE_PACK:
        assert validate_create(e) == [], e.key


def test_every_policy_has_keywords_so_it_is_not_always_injected():
    for p in POLICIES:
        assert p.appliesTo.keywords, p.key


def test_address_policy_uses_reference_json_field_ids_in_order():
    policy = next(p for p in POLICIES if p.key == "policy.address_permanent_correspondence")
    body = policy.body
    permanent = [
        "permanent_address",
        "permanent_address_pa",
        "permanent_address_2",
        "permanent_address_pa_2",
        "state",
        "district",
        "tehsil",
        "tehsil_text",
        "tehsil_text_pa",
        "region_type",
        "ward",
        "village",
        "village_text",
        "village_text_pa",
        "pin_code",
    ]
    correspondence = [
        "same_as_permanent",
        "correspondance_address",
        "correspondance_address_pa",
        "correspondance_address_2",
        "correspondance_address_pa_2",
        "correspondance_state",
        "correspondance_district",
        "correspondance_tehsil",
        "correspondance_region_type",
        "correspondance_ward",
        "correspondance_village",
        "correspondance_pin_code",
        "correspondence_since_when_residing",
        "nearest_police_station_permanent",
    ]
    for fid in permanent + correspondence:
        assert fid in body, fid
    perm_pos = body.index("SECTION permanent_address_location_details")
    corr_pos = body.index("SECTION correspondance_address")
    assert perm_pos < corr_pos
    assert body.index("1. same_as_permanent") < body.index("2. correspondance_address")
    assert body.index("15. pin_code") < corr_pos
    assert "cor_state" not in body


def test_beneficiary_policy_uses_reference_json_field_ids_in_order():
    policy = next(p for p in POLICIES if p.key == "policy.beneficiary_details")
    body = policy.body
    ids = [
        "beneficiary_aadhaar_ekyc",
        "beneficiary_salutation",
        "applicant_name",
        "applicant_name_pa",
        "father_husband_name",
        "father_husband_name_pa",
        "mother_name",
        "mother_name_pa",
        "gender",
        "date_of_birth",
        "age",
        "marital_status",
        "spouse_name",
        "spouse_name_pa",
        "beneficiary_photo",
        "beneficiary_name",
        "beneficiary_name_pa",
    ]
    for fid in ids:
        assert fid in body, fid
    assert body.index("SECTION beneficiary_ekyc") < body.index(
        "SECTION applicant_details"
    )
    assert body.index("1. beneficiary_salutation") < body.index("2. applicant_name")
    assert body.index("8. gender") < body.index("9. date_of_birth")
    assert "8. gender" in body
    assert "9. date_of_birth" in body
    assert "4. father_husband_name" in body


def _sel(fid, label):
    return {"id": fid, "type": "select", "label": {"en": label}}


def test_geo_cascade_resolves_parent_ids_and_prefers_same_prefix():
    form = {
        "sections": [
            {
                "id": "s",
                "title": {"en": "Address"},
                "fields": [
                    _sel("state", "State"),
                    _sel("district", "District"),
                    _sel("tehsil", "Tehsil"),
                    _sel("village", "Village"),
                    _sel("muncipal_coorperation", "Municipal Corporation"),
                    _sel("ward", "Ward"),
                    _sel("cor_district", "Correspondence District"),
                    _sel("cor_tehsil", "Correspondence Tehsil"),
                ],
            }
        ]
    }
    bound, _ = bind_kb_to_form(form, _as_live(APIS), "address")
    f = {x["id"]: x for x in bound["sections"][0]["fields"]}

    def parent(fid):
        return f[fid]["datasource"]["payload"]["ApiParams"]["ParentId"]

    assert parent("tehsil") == "district"
    assert parent("village") == "tehsil"
    assert parent("muncipal_coorperation") == "tehsil"
    assert parent("ward") == "muncipal_coorperation"
    assert f["ward"]["dependsOnAny"] == ["muncipal_coorperation"]
    # correspondence tehsil must hang off cor_district, not the permanent district
    assert parent("cor_tehsil") == "cor_district"
    assert f["cor_tehsil"]["dependsOnAny"] == ["cor_district"]
    # no placeholder may leak into a bound form
    for x in f.values():
        if "datasource" not in x:  # state/district come from the admin's own entries
            continue
        assert "{district}" not in str(x["datasource"])
        assert "{tehsil}" not in str(x["datasource"])
        assert "{municipality}" not in str(x["datasource"])


def test_marital_status_api_binds_only_marital_field():
    form = {
        "sections": [
            {
                "id": "s",
                "title": {"en": "Applicant"},
                "fields": [
                    _sel("district", "District"),
                    {
                        "id": "marital_status",
                        "type": "select",
                        "label": {"en": "Marital Status"},
                        "options": [{"value": 1, "label": {"en": "Single"}}],
                    },
                ],
            }
        ]
    }
    bound, warnings = bind_kb_to_form(
        form, _as_live(APIS), "add API in marital status field"
    )
    fields = {x["id"]: x for x in bound["sections"][0]["fields"]}
    marital = fields["marital_status"]
    assert marital.get("kbKey") == "ref.marital_status_api"
    assert marital["datasource"]["url"] == "api/um/Config/GetRelationMappingList"
    assert marital["datasource"]["payload"]["ApiParams"]["RefType"] == "MaritalStatus"
    assert "options" not in marital
    assert fields["district"].get("datasource") is None
    assert any("ref.marital_status_api" in w for w in warnings)