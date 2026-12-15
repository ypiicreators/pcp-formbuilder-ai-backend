"""Core Knowledge Base pack for Digi Punjab citizen forms.

Distilled from `pattern/` (617 active service schemas): only the recurring business
modules, not every field. Observed corpus patterns are written as rules; the few
recommended (not observed) rules are labelled "recommended".

Install as DRAFTS (nothing goes live until an admin publishes a release):

    .venv/bin/python -m app.kb.core_pack

Existing keys are skipped, so it is safe to re-run and never overwrites admin edits.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.kb.address_blocks import (
    correspondence_address_section,
    permanent_address_section,
)
from app.kb.beneficiary_blocks import (
    beneficiary_details_section,
    beneficiary_ekyc_section,
)
from app.kb.catalog import KbCatalog
from app.kb.schemas import KbAppliesTo, KbCreateInput, KbKind

_GEO_URL = "api/um/GeoUnit/GetGeoUnitDList"


def _geo(parent: str | int, geo_type_id: int) -> dict[str, Any]:
    """GeoUnit datasource in the production envelope. `{role}` = parent field id."""
    return {
        "url": _GEO_URL,
        "method": "POST",
        "payload": {
            "ApiKey": "",
            "OrgId": 1,
            "ApiParams": {"ParentId": parent, "GeoTypeId": geo_type_id},
            "ResponseId": 0,
            "Path": "",
            "Module": "",
            "UserId": 0,
            "UserDetails": "",
            "UserSessionModel": "",
            "Language": "",
            "FormAction": 0,
        },
    }


def _entry(
    key: str,
    kind: KbKind,
    title: str,
    body: str,
    keywords: list[str],
    *,
    field_types: list[str] | None = None,
    payload: dict[str, Any] | None = None,
) -> KbCreateInput:
    return KbCreateInput(
        key=key,
        kind=kind,
        title=title,
        body=body.strip(),
        appliesTo=KbAppliesTo(
            modes=[], fieldTypes=field_types or [], keywords=keywords
        ),
        payload=payload,
    )


# --------------------------------------------------------------------------- #
# Policies — one per business module
# --------------------------------------------------------------------------- #

POLICIES: list[KbCreateInput] = [
    _entry(
        "policy.applicant_identity",
        KbKind.policy,
        "Applicant identity block",
        """
Every citizen service starts with the applicant (the logged-in citizen).
- Use the standard pair: applicant_name (text, English) + applicant_name_pa (text,
  Punjabi). Both required; the Punjabi field is filled by transliteration from the
  English one (transliteration + transliterationField), not a separate free input.
- Name rules: English 3-50 letters with single spaces only; Punjabi in Gurmukhi only.
- Locale pairs (always, even if the document only lists English): whenever the form
  has applicant_name, father_name (text, English), mother_name (text, English),
  spouse_name (text, English), or applicant_address (textarea, English), also emit
  the matching _pa sibling immediately after it. Do not wait for the document to
  mention Punjabi.
- Contact: mobile_number (phone) and email_id (email); normally filled from the
  citizen profile (see the profile autofill policy).
- Do not add extra applicant fields (father, address, etc.) unless the request asks
  or the uploaded spec lists them.
- Never rename an existing field id; ids are backend contract keys.
""",
        ["applicant", "citizen", "mobile number", "email id"],
    ),
    _entry(
        "policy.self_vs_beneficiary",
        KbKind.policy,
        "Self vs beneficiary routing",
        """
Use only when the service can be filed for someone other than the applicant.
1. applying_for_yourself: type applying_for, id exactly applying_for_yourself,
   options YES / NO (singleton).
2. apply_for_beneficiary: radio YES/NO ("existing profile member?"), visibleWhen
   applying_for_yourself = ["NO"].
3. profile_member: select from the profile-members API (ref.profile_member_api),
   visibleWhen applying_for_yourself = ["NO"] AND apply_for_beneficiary = ["YES"].
4. relation_with_beneficiary: select from the relation API (ref.relation_api),
   visibleWhen applying_for_yourself = ["NO"] AND apply_for_beneficiary = ["NO"].
5. beneficiary_* fields: for self they mirror the applicant (autofill); otherwise
   they come from the chosen member or are entered manually.
If the service is only ever for the citizen, skip this routing and the beneficiary_*
fields entirely. Hidden branch values must not be submitted.
""",
        [
            "beneficiary",
            "someone else",
            "on behalf",
            "family member",
            "applying for",
            "relation with",
        ],
    ),
    _entry(
        "policy.beneficiary_details",
        KbKind.policy,
        "Applicant / Beneficiary Details",
        """
Use these ids, types, and this exact field order. Do not invent beneficiary_gender,
beneficiary_dob, beneficiary_age, or father_name. Hidden concatenate fields keep
ids beneficiary_name / beneficiary_name_pa (they copy applicant_name / _pa).

SECTION beneficiary_ekyc
title: Applicant’s eKYC (Recommended for faster processing)
Add this section only when the admin asks for eKYC.
1. beneficiary_aadhaar_ekyc (type beneficiary_aadhaar_ekyc) — Applicant Aadhaar eKYC.

SECTION applicant_details
title: Applicant / Beneficiary Details
Fields in order:
1. beneficiary_salutation (select) — Applicant Title, required.
   Config GetConfigtDList RefType SalutationMeta. autofillFromProfile SalutationMeta.
2. applicant_name (text, English) — required, maxLength 50, letters+spaces.
   transliterationField applicant_name_pa. eKYC Name. lockAfterAutoFill.
   autofillFromProfile Name.en.
3. applicant_name_pa (text, Punjabi) — required, Gurmukhi only.
4. father_husband_name (text, English) — Father / Husband Name.
   transliterationField father_husband_name_pa. autofillFromProfile FatherName.en.
5. father_husband_name_pa (text, Punjabi).
6. mother_name (text, English) — transliterationField mother_name_pa.
   autofillFromProfile MotherName.en.
7. mother_name_pa (text, Punjabi).
8. gender (select) — required. dependsOn beneficiary_salutation.
   GetRelationMappingList RefType Gender, SalutationId = beneficiary_salutation.
   eKYC Gender. autofillFromProfile Gender.
9. date_of_birth (date) — required, maxDate today, format DD/MM/YYYY.
   eKYC DOB, lockAfterAutoFill. autofillFromProfile Dob.
10. age (calculated, readonly) — formula calculateAge(date_of_birth). Not typed.
11. marital_status (select) — required. dependsOn gender.
    GetRelationMappingList RefType MaritalStatus, GenderId = gender,
    SalutationId = beneficiary_salutation,
    RelationId = relation_with_beneficiary. autofillFromProfile MaritalStatus.
12. spouse_name (text, English) — visibleWhen marital_status = ["82"],
    dependsOn marital_status, clearOnHide. transliterationField spouse_name_pa.
13. spouse_name_pa (text, Punjabi) — same visibility as spouse_name.
14. beneficiary_photo (live_capture) — required, jpg/jpeg/png, max 3MB,
    minResolution 200x200.
15. beneficiary_name (concatenate, hidden, readonly) — concatenateFields
    [applicant_name].
16. beneficiary_name_pa (concatenate, hidden, readonly) — concatenateFields
    [applicant_name_pa].

On edit, insert the published bundle named in this policy's payload.bundleKey
(bundle.beneficiary_details). Do not invent a different layout.
""",
        [
            "beneficiary details",
            "applicant details",
            "beneficiary",
            "salutation",
            "applicant name",
            "father husband",
            "date of birth",
            "marital",
            "spouse",
        ],
        payload={"bundleKey": "bundle.beneficiary_details"},
    ),
    _entry(
        "policy.beneficiary_family_details",
        KbKind.policy,
        "Beneficiary and family details",
        """
Same field ids as policy.beneficiary_details (reference form JSON). Use:
beneficiary_salutation, applicant_name/_pa, father_husband_name/_pa,
mother_name/_pa, gender (not beneficiary_gender), date_of_birth (not
beneficiary_dob), age (calculated from date_of_birth, not beneficiary_age),
marital_status, spouse_name/_pa visibleWhen marital_status = ["82"],
beneficiary_photo, hidden concatenate beneficiary_name/_pa from applicant_name/_pa.
Do not use father_name; the JSON id is father_husband_name.
""",
        [
            "dob",
            "date of birth",
            "gender",
            "salutation",
            "marital",
            "spouse",
            "father",
            "mother",
            "guardian",
            "minor",
        ],
    ),
    _entry(
        "policy.address_permanent_correspondence",
        KbKind.policy,
        "Permanent and correspondence addresses",
        """
Two separate sections; never merge them or replace this block with a single
applicant_address field. Use these ids, types, and this exact field order.
Do not use the old cor_ field-id prefix.

SECTION permanent_address_location_details
title: Permanent Address & Location Details
Fields in order:
1. permanent_address (textarea, English) — Address Line 1, required. minLength 5,
   maxLength 200. transliterationField permanent_address_pa. eKYC House+Street.
   autofillFromProfile AadhaarAddress.en.
2. permanent_address_pa (textarea, Punjabi) — Address Line 1 Punjabi, required.
3. permanent_address_2 (textarea, English) — Address Line 2, optional.
   transliterationField permanent_address_pa_2. eKYC Landmark+Location+Vtc.
4. permanent_address_pa_2 (textarea, Punjabi) — Address Line 2 Punjabi.
5. state (select) — required. GeoUnit API. autofillFromProfile StateMeta.
6. district (select) — required. dependsOn state. GeoUnit ParentId = state.
7. tehsil (select) — required. visibleWhen state = [242] (Punjab). dependsOn district.
8. tehsil_text (text, English) — required. visibleWhen state is not 242.
   transliterationField tehsil_text_pa.
9. tehsil_text_pa (text, Punjabi) — required. visibleWhen state is not 242.
10. region_type (radio) — required. Static options Urban / Rural (string values
    "Urban" and "Rural", not 1/2).
11. ward (text) — Ward Number, required. visibleWhen region_type = ["Urban"].
12. village (select) — required. visibleWhen region_type = ["Rural"] AND
    state = [242]. dependsOn tehsil. GeoUnit village list.
13. village_text (text, English) — visibleWhen Rural AND state is not 242.
    transliterationField village_text_pa.
14. village_text_pa (text, Punjabi) — same visibility as village_text.
15. pin_code (pincode) — required, 6 digits, first digit not 0.
    eKYC Pincode. autofillFromProfile PinCode.

SECTION correspondance_address
title: Correspondence Address
Use the correspondance_ spelling (a, not e) for these ids.
Fields in order:
1. same_as_permanent (radio) — "Same as permanent address?", required, YES/NO.
2. correspondance_address (textarea, English) — Address Line 1. autoFillWhen
   same_as_permanent = YES from permanent_address (lock true).
3. correspondance_address_pa (textarea, Punjabi) — copy from permanent_address_pa.
4. correspondance_address_2 (textarea, English) — copy from permanent_address_2.
5. correspondance_address_pa_2 (textarea, Punjabi) — copy from permanent_address_pa_2.
6. correspondance_state (select) — State. copy from state.
7. correspondance_district (select) — dependsOn correspondance_state.
   copy from district.
8. correspondance_tehsil (select) — dependsOn correspondance_district.
   copy from tehsil.
9. correspondance_region_type (radio) — Urban / Rural strings. copy from region_type.
10. correspondance_ward (text) — visibleWhen correspondance_region_type = ["Urban"].
    copy from ward.
11. correspondance_village (select) — visibleWhen correspondance_region_type =
    ["Rural"]. dependsOn correspondance_tehsil. copy from village.
12. correspondance_pin_code (pincode) — copy from pin_code.
13. correspondence_since_when_residing (date) — Since when residing at present
    address, required, maxDate today, format DD/MM/YYYY. Do not auto-copy.
14. nearest_police_station_permanent (select) — Nearest Police Station, required.
    GeoUnit GetPoliceStationDList, ParentId correspondance_district,
    dependsOn correspondance_district. Do not auto-copy.

Same-as = YES: autoFillWhen copies the mapped permanent field onto every
correspondance_* address/geo/PIN field and lock true. Same-as = NO: those fields
are required and empty (except correspondence_since_when_residing and
nearest_police_station_permanent, which always show).
Line 1 must differ from line 2 (cross-field).
Only add the correspondence section when the service / admin asks for it.
On edit, insert the published bundle named in this policy's payload.bundleKey
(bundle.address_permanent_correspondence). Do not invent a different layout.
""",
        [
            "address",
            "permanent",
            "correspondence",
            "correspondance",
            "residence",
            "pin code",
            "pincode",
            "same as",
            "same as permanent",
        ],
        payload={"bundleKey": "bundle.address_permanent_correspondence"},
    ),
    _entry(
        "policy.geography_urban_rural",
        KbKind.policy,
        "Punjab geography cascade and urban/rural branching",
        """
Geography is a strict cascade of selects, each fed by the GeoUnit API (see the geo.*
Dropdown API entries) and depending on its parent:
state -> district -> tehsil -> Rural: village | Urban: municipal body -> ward.
Block / gram panchayat / patwar circle only when the service asks for them.
- Each child lists its parent in dependsOn / dependsOnAny; the datasource ParentId is
  the PARENT FIELD ID. Changing a parent must reset all descendants.
- region_type is a radio with two static options (Rural, Urban) and integer values
  (1 = Rural, 2 = Urban). village is visibleWhen region_type = [1]; municipal body
  and ward are visibleWhen region_type = [2]. For the correspondence group use
  cor_region and the cor_ ids the same way.
- Never use one static list for states/districts/tehsils; always the API.
- Never add region_type when the service has no village/ward level.
""",
        [
            "state",
            "district",
            "tehsil",
            "village",
            "ward",
            "municipal",
            "urban",
            "rural",
            "region",
            "geography",
        ],
    ),
    _entry(
        "policy.autofill_profile_aadhaar_ocr",
        KbKind.policy,
        "Profile, Aadhaar eKYC and OCR autofill",
        """
Every autofill must state its source, lock behaviour and manual-override policy.
Recommended precedence: Aadhaar eKYC > OCR > citizen profile > manual entry.
- Profile: autofillFromProfile = profile key, e.g. Name.en -> applicant_name,
  MobileNo -> mobile_number, Email -> email_id, PinCode -> pin_code,
  AadhaarAddress.en -> applicant_address, DistrictMeta -> district, TehsilMeta ->
  tehsil, Gender -> gender, FatherName.en -> father_name. Lock identity fields
  (lockAfterProfileAutofill true); keep address/contact editable.
- Aadhaar eKYC: place applicant_aadhaar_ekyc / beneficiary_aadhaar_ekyc, and set
  source (the eKYC TYPE, not a field id) + autoFillFormAadharEkyc (Name, DOB,
  Gender, Pincode...) + lockAfterAutoFill on the plain inputs. For someone else,
  gate beneficiary eKYC behind applying_for_aadhaar_ekyc = YES.
- OCR: the file field needs OCR true + doc_type; text/date fields use
  autofillFromOCR = that file field's id.
- Never use autoFillWhen form_load for profile data; that is only for static
  defaults (e.g. Punjab state id 242).
""",
        [
            "autofill",
            "auto fill",
            "prefill",
            "pre-fill",
            "profile",
            "aadhaar",
            "ekyc",
            "ocr",
            "lock",
        ],
    ),
    _entry(
        "policy.service_eligibility",
        KbKind.policy,
        "Service eligibility and cross-field rules",
        """
Eligibility and consistency are rules, not free text. Use visibleWhen /
requiredExpression for "required only when", and crossFieldValidators (type custom,
expression, errorMessage with en + pa) for "reject when". Add only what the service
needs. Recurring families:
- Age and chronology: child age above the service limit blocked; registration date
  not before the birth/event date; date_from < date_to (validity, visa);
  years_of_residence <= beneficiary_age.
- Relationship: relation vs salutation/gender must agree.
- Identity: beneficiary eKYC required when applying for someone else and opting
  for Aadhaar eKYC.
- Previous record: when a prior record is claimed (record_available = YES) require
  its number and date; a chosen proof type requires its own number field.
Every field id used in an expression must exist on the form. Thresholds (ages,
years, limits) must come from the request; never invent a number.
""",
        [
            "eligib",
            "age limit",
            "minimum age",
            "maximum age",
            "years of residence",
            "previous record",
            "cross field",
            "must not be",
        ],
    ),
    _entry(
        "policy.documents",
        KbKind.policy,
        "Document requirements and uploads",
        """
Group documents in one section. For each person needing proof use a proof-type
select plus a file upload:
- Names: applicant_identity_proof_type, beneficiary_identity_proof_type,
  beneficiary_address_proof_type (each with its matching file field).
- The proof-type select is a Dropdown API from the DMS document-type endpoint
  (docs.identity_proof_types for identity). For address / other categories use the
  same endpoint but do NOT guess the CategoryId; leave a TODO warning instead.
- Every upload is type file with allowedTypes ["pdf","jpg","jpeg","png"], minSizeKB
  (500), maxSizeMB (3), maxFiles (1) and a DocumentType label. Mandatory documents
  are required; "other document" is optional.
- Conditional documents use visibleWhen on the controlling field.
- Aadhaar card upload: OCR true + doc_type "aadhaar".
- Use the flat keys allowedTypes / maxSizeMB, not validators fileType / maxSize.
""",
        [
            "document",
            "upload",
            "uploader",
            "proof",
            "attachment",
            "certificate copy",
            "identity proof",
            "address proof",
        ],
    ),
    _entry(
        "policy.correction_workflow",
        KbKind.policy,
        "Correction workflow (original vs corrected values)",
        """
For correction / amendment services:
- Keep the ORIGINAL field (e.g. father_first_name) read-only and add a sibling with
  the suffix _corrected (father_first_name_corrected, mother_first_name_pa_corrected).
  Never overwrite or reuse the original id.
- One section per part being corrected (child / father / mother), each gated by a
  YES/NO toggle (correction_needed_child_section, correction_needed_father_section,
  correction_needed_mother_section). Corrected fields are visibleWhen the toggle is
  YES and required when visible.
- Each corrected English field has a Punjabi twin (..._pa_corrected) via
  transliteration.
- Every corrected part needs a supporting document upload (see the documents policy).
- Recommended: a cross-field rule that corrected != original, so a correction
  actually changes something.
""",
        [
            "correction",
            "correct the",
            "amend",
            "rectif",
            "to be corrected",
            "corrected",
        ],
    ),
    _entry(
        "policy.declaration_consent",
        KbKind.policy,
        "Declaration and consent",
        """
Close every citizen form with ONE declaration section as the LAST section, with no
inputs after it.
- A required checkbox with en + pa declaration text: id declaration_accepted
  (checkbox_declaration exists in older forms; do not rename existing ones).
- Add consents only when relevant: aadhaar_consent when Aadhaar eKYC is used,
  dpdp_consent for data-protection consent, applicant_declaration_consent and
  beneficiary_declaration_consent when applicant and beneficiary differ.
- The form must not be submittable unless the declaration is ticked.
- Use verify_declaration ({ aadhaar_ekyc?, declaration? }) only when the service
  asks for the declaration to be verified.
""",
        [
            "declaration",
            "consent",
            "undertaking",
            "i agree",
            "terms",
            "self declaration",
        ],
    ),
]


# --------------------------------------------------------------------------- #
# Dropdown APIs — approved datasources (bound after the LLM responds)
# Placeholders {district} / {tehsil} / {municipality} resolve to the parent field id.
# --------------------------------------------------------------------------- #

_SELECT = ["select"]

APIS: list[KbCreateInput] = [
    _entry(
        "geo.tehsil_api",
        KbKind.api_endpoint,
        "Tehsil dropdown (child of district)",
        "Tehsil list for the chosen district. GeoTypeId 13.",
        ["tehsil"],
        field_types=_SELECT,
        payload=_geo("{district}", 13),
    ),
    _entry(
        "geo.village_api",
        KbKind.api_endpoint,
        "Village dropdown (rural, child of tehsil)",
        "Village list for the chosen tehsil. GeoTypeId 15. Rural branch only.",
        ["village"],
        field_types=_SELECT,
        payload=_geo("{tehsil}", 15),
    ),
    _entry(
        "geo.municipality_api",
        KbKind.api_endpoint,
        "Municipal body dropdown (urban, child of tehsil)",
        "Municipal corporation / council list for the chosen tehsil. GeoTypeId 14. "
        "Urban branch only.",
        ["muncipal", "municipal"],
        field_types=_SELECT,
        payload=_geo("{tehsil}", 14),
    ),
    _entry(
        "geo.ward_api",
        KbKind.api_endpoint,
        "Ward dropdown (urban, child of municipal body)",
        "Ward list for the chosen municipal body. GeoTypeId 74. Urban branch only.",
        ["ward"],
        field_types=_SELECT,
        payload=_geo("{municipality}", 74),
    ),
    _entry(
        "ref.marital_status_api",
        KbKind.api_endpoint,
        "Marital status dropdown",
        "Marital status list from GetRelationMappingList (RefType MaritalStatus). "
        "Bind onto a marital_status select; do not use static options.",
        ["marital_status", "marital status", "marital"],
        field_types=_SELECT,
        payload={
            "url": "api/um/Config/GetRelationMappingList",
            "method": "POST",
            "payload": {
                "ApiKey": "",
                "OrgId": 0,
                "ApiParams": {
                    "RefType": "MaritalStatus",
                    "RelationId": "",
                    "SalutationId": "",
                    "GenderId": "",
                    "MaritalStatusId": None,
                },
                "ResponseId": 0,
                "Path": "",
                "Module": "",
                "UserId": 0,
                "UserDetails": "",
                "UserSessionModel": "",
                "Language": "",
                "FormAction": 0,
            },
        },
    ),
    _entry(
        "ref.relation_api",
        KbKind.api_endpoint,
        "Relation with beneficiary",
        "Relationship list (RefType Relation) for relation_with_beneficiary.",
        ["relation_with_beneficiary", "relation with beneficiary"],
        field_types=_SELECT,
        payload={
            "url": "api/publicservice/Config/GetConfigtDList",
            "method": "POST",
            "payload": {"ApiKey": "", "OrgId": 0, "ApiParams": {"RefType": "Relation"}},
        },
    ),
    _entry(
        "ref.profile_member_api",
        KbKind.api_endpoint,
        "Existing profile / family members",
        "Members saved on the citizen's profile; used by profile_member when the "
        "beneficiary is an existing member.",
        ["profile_member", "profile member"],
        field_types=_SELECT,
        payload={
            "url": "api/authentication/CitizenContoller/GetMemberDListByMobileNumber",
            "method": "POST",
            "payload": {"ApiKey": "", "OrgId": 0, "ApiParams": {}},
        },
    ),
    _entry(
        "docs.identity_proof_types",
        KbKind.api_endpoint,
        "Identity proof document types",
        "Document types for identity proof selects. CategoryId 5 is the identity "
        "category observed in production forms.",
        ["identity_proof_type", "identity proof"],
        field_types=_SELECT,
        payload={
            "url": "api/dms/ServiceDoc/GetDocTypeListByCategoryList",
            "method": "POST",
            "payload": {
                "SearchText": "",
                "CurrentPageNumber": 0,
                "PageSize": 0,
                "FilterType": 0,
                "SortBy": "",
                "SortOrder": "",
                "FilterParams": {"CategoryId": 5},
                "Language": "",
                "ExportFilterType": 0,
                "ExportType": 0,
                "AppliedFilter": "",
            },
        },
    ),
]


# --------------------------------------------------------------------------- #
# Field templates — canonical validation profiles (pattern/validation-profiles.json)
# --------------------------------------------------------------------------- #

TEMPLATES: list[KbCreateInput] = [
    _entry(
        "std.applying_for_yourself",
        KbKind.template,
        'Applying for yourself (fixed id)',
        'The single "Are you applying for yourself?" control: type applying_for, '
        'id exactly applying_for_yourself, options YES / NO. A template with an "id" '
        "pins the field id wherever the form is generated from a document.",
        ["applying for yourself", "applying for self", "apply for yourself"],
        # No field-type filter on purpose: a source document may call it "radio".
        payload={
            "id": "applying_for_yourself",
            "type": "applying_for",
            "required": True,
            "label": {
                "en": "Are you applying for yourself?",
                "pa": "ਕੀ ਤੁਸੀਂ ਆਪਣੇ ਲਈ ਅਰਜ਼ੀ ਦੇ ਰਹੇ ਹੋ?",
            },
            "options": [
                {"value": "YES", "label": {"en": "YES", "pa": "ਹਾਂ"}},
                {"value": "NO", "label": {"en": "NO", "pa": "ਨਹੀਂ"}},
            ],
        },
    ),
    _entry(
        "std.apply_for_beneficiary",
        KbKind.template,
        "Select beneficiary from existing member",
        "YES/NO radio shown when the citizen is not applying for themselves.",
        ["apply for beneficiary", "existing member?"],
        payload={
            "id": "apply_for_beneficiary",
            "type": "radio",
            "required": True,
            "label": {
                "en": "Select Beneficiary from existing member?",
                "pa": "ਮੌਜੂਦਾ ਮੈਂਬਰ ਵਿੱਚੋਂ ਲਾਭਪਾਤਰੀ ਚੁਣਨਾ ਚਾਹੁੰਦੇ ਹੋ?",
            },
            "visibleWhen": {"applying_for_yourself": ["NO"]},
            "options": [
                {"value": "YES", "label": {"en": "YES", "pa": "ਹਾਂ"}},
                {"value": "NO", "label": {"en": "NO", "pa": "ਨਹੀਂ"}},
            ],
        },
    ),
    _entry(
        "std.profile_member",
        KbKind.template,
        "Select profile member",
        "Family-member dropdown; visible when applying for someone else and "
        "choosing an existing profile member. Uses ref.profile_member_api.",
        ["profile_member", "profile member", "select member"],
        field_types=["select"],
        payload={
            "id": "profile_member",
            "type": "select",
            "required": True,
            "label": {"en": "Select Member", "pa": "ਸਦੱਸ ਚੁਣੋ"},
            "placeholder": {
                "en": "Please select member",
                "pa": "ਕਿਰਪਾ ਕਰਕੇ ਮੈਂਬਰ ਚੁਣੋ",
            },
            "visibleWhen": {
                "applying_for_yourself": ["NO"],
                "apply_for_beneficiary": ["YES"],
            },
            "clearOnHide": True,
            "kbKey": "ref.profile_member_api",
        },
    ),
    _entry(
        "std.relation_with_beneficiary",
        KbKind.template,
        "Relation with beneficiary",
        "Relation dropdown; visible when applying for someone else who is not "
        "an existing profile member. Uses ref.relation_api.",
        ["relation_with_beneficiary", "relation with beneficiary"],
        field_types=["select"],
        payload={
            "id": "relation_with_beneficiary",
            "type": "select",
            "required": True,
            "label": {
                "en": "Relation with Beneficiary",
                "pa": "ਲਾਭਪਾਤਰੀ ਨਾਲ ਸੰਬੰਧ",
            },
            "placeholder": {
                "en": "Please select relation",
                "pa": "ਕਿਰਪਾ ਕਰਕੇ ਸੰਬੰਧ ਚੁਣੋ",
            },
            "visibleWhen": {
                "applying_for_yourself": ["NO"],
                "apply_for_beneficiary": ["NO"],
            },
            "clearOnHide": True,
            "kbKey": "ref.relation_api",
        },
    ),
    _entry(
        "std.pincode",
        KbKind.template,
        "PIN code (INDIA_PINCODE)",
        "Exactly six digits; first digit cannot be zero.",
        ["pin_code", "pincode", "pin code"],
        field_types=["pincode"],
        payload={
            "type": "pincode",
            "validators": [
                {"type": "maxLength", "value": 6},
                {
                    "type": "regex",
                    "pattern": "^[1-9][0-9]{5}$",
                    "message": "Invalid PIN code",
                },
            ],
        },
    ),
    _entry(
        "std.mobile",
        KbKind.template,
        "Mobile number (INDIA_MOBILE)",
        "Ten digits starting 6-9.",
        ["mobile_number", "mobile number", "mobile"],
        field_types=["phone"],
        payload={
            "type": "phone",
            "validators": [
                {"type": "minLength", "value": 10},
                {"type": "maxLength", "value": 10},
                {
                    "type": "regex",
                    "pattern": "^[6-9][0-9]{9}$",
                    "message": "Invalid mobile number",
                },
            ],
        },
    ),
]


FOLLOW_UPS: list[KbCreateInput] = [
    _entry(
        "rec.missing_applying_for_yourself",
        KbKind.recommendation,
        "Suggest applying-for-yourself when the form has no gate",
        """
If the form has no applying_for_yourself field, ask whether to add it.
Yes inserts the field templates listed in this follow-up (gate + NO-branch
member and relation fields). No leaves the form unchanged.
""",
        ["applying for yourself", "beneficiary"],
        payload={
            "missingFieldId": "applying_for_yourself",
            "question": (
                "This form has no “Are you applying for yourself?” field. "
                "Do you want to add it?"
            ),
            "insertTemplates": [
                "std.applying_for_yourself",
                "std.apply_for_beneficiary",
                "std.profile_member",
                "std.relation_with_beneficiary",
            ],
            "insertAfterFieldId": "applicant_name_pa",
        },
    ),
]


BUNDLES: list[KbCreateInput] = [
    _entry(
        "bundle.beneficiary_details",
        KbKind.bundle,
        "Applicant / Beneficiary Details sections",
        "Inserts beneficiary eKYC and Applicant / Beneficiary Details using the "
        "field ids listed in policy.beneficiary_details.",
        ["beneficiary details", "applicant details", "beneficiary ekyc"],
        payload={
            "sections": [
                beneficiary_ekyc_section(),
                beneficiary_details_section(),
            ]
        },
    ),
    _entry(
        "bundle.address_permanent_correspondence",
        KbKind.bundle,
        "Permanent and correspondence address sections",
        "Inserts the two canonical address sections (permanent + correspondence) "
        "using the field ids listed in policy.address_permanent_correspondence. "
        "Publish this bundle with that policy so Assist can add the sections "
        "from the Knowledge Base instead of inventing fields.",
        ["permanent address", "correspondence address", "correspondance"],
        payload={
            "sections": [
                permanent_address_section(),
                correspondence_address_section(),
            ]
        },
    ),
]


CORE_PACK: list[KbCreateInput] = POLICIES + APIS + TEMPLATES + FOLLOW_UPS + BUNDLES

MARITAL_STATUS_API_KEY = "ref.marital_status_api"

#: Entries the applying-for-yourself follow-up needs live in Assist.

ADDRESS_SECTION_KEYS: list[str] = [
    "policy.address_permanent_correspondence",
    "bundle.address_permanent_correspondence",
]

BENEFICIARY_SECTION_KEYS: list[str] = [
    "policy.beneficiary_details",
    "policy.beneficiary_family_details",
    "bundle.beneficiary_details",
]

FOLLOWUP_TEST_KEYS: list[str] = [
    "std.applying_for_yourself",
    "std.apply_for_beneficiary",
    "std.profile_member",
    "std.relation_with_beneficiary",
    "ref.relation_api",
    "ref.profile_member_api",
    "rec.missing_applying_for_yourself",
]


async def install(dry_run: bool = False) -> dict[str, list[str]]:
    """Create missing entries as drafts. Returns {created, skipped}."""
    from app.db import mongo
    from app.kb import repository as repo
    from app.kb import service

    result: dict[str, list[str]] = {"created": [], "skipped": []}
    if dry_run:
        result["created"] = [e.key for e in CORE_PACK]
        return result

    await mongo.connect()
    try:
        db = mongo.get_db()
        await repo.ensure_indexes(db)
        for entry in CORE_PACK:
            if await repo.get_entry(db, entry.key, KbCatalog.form):
                result["skipped"].append(entry.key)
                continue
            await service.create_entry(db, entry, actor="core-pack")
            result["created"].append(entry.key)
    finally:
        await mongo.close()
    return result


async def upsert_and_publish_keys(
    keys: list[str],
    *,
    note: str,
) -> dict[str, list[str]]:
    """Create/update pack entries and publish pending versions of those keys."""
    from app.db import mongo
    from app.kb import repository as repo
    from app.kb import service
    from app.kb.schemas import KbPublishInput, KbUpdateInput

    by_key = {e.key: e for e in CORE_PACK}
    result: dict[str, list[str]] = {
        "created": [],
        "updated": [],
        "unchanged": [],
        "published": [],
    }

    await mongo.connect()
    try:
        db = mongo.get_db()
        await repo.ensure_indexes(db)
        pending: list[str] = []
        for key in keys:
            spec = by_key[key]
            existing = await repo.get_entry(db, key, KbCatalog.form)
            if not existing:
                await service.create_entry(db, spec, actor="core-pack")
                result["created"].append(key)
                pending.append(key)
                continue
            if existing.get("archived"):
                await service.set_archived(
                    db, key, False, catalog=KbCatalog.form, actor="core-pack"
                )
                existing = await repo.get_entry(db, key, KbCatalog.form)
            inp = KbUpdateInput(
                kind=spec.kind,
                title=spec.title,
                body=spec.body,
                appliesTo=spec.appliesTo,
                payload=spec.payload,
                expectedVersion=int(existing["version"]),
            )
            before = int(existing["version"])
            saved = await service.update_entry(
                db, key, inp, catalog=KbCatalog.form, actor="core-pack"
            )
            if saved.version != before:
                result["updated"].append(key)
            else:
                result["unchanged"].append(key)
            if saved.publishedVersion != saved.version:
                pending.append(key)

        if pending:
            release = await service.publish(
                db,
                KbPublishInput(
                    note=note,
                    keys=pending,
                ),
                actor="core-pack",
            )
            result["published"] = pending
            result["release"] = [release.id]
        else:
            result["published"] = []
    finally:
        await mongo.close()
    return result


def main() -> None:
    import sys

    if "--publish-followup" in sys.argv:
        out = asyncio.run(
            upsert_and_publish_keys(
                FOLLOWUP_TEST_KEYS,
                note=(
                    "Publish applying-for-yourself follow-up and field "
                    "templates for Assist testing."
                ),
            )
        )
        for label, items in out.items():
            print(f"{label} ({len(items)}):", *items, sep="\n  " if items else " ")
        return

    if "--publish-beneficiary-details" in sys.argv:
        out = asyncio.run(
            upsert_and_publish_keys(
                BENEFICIARY_SECTION_KEYS,
                note=(
                    "Publish applicant/beneficiary details policy and "
                    "insert bundle for Assist testing."
                ),
            )
        )
        for label, items in out.items():
            print(f"{label} ({len(items)}):", *items, sep="\n  " if items else " ")
        return

    if "--publish-address-sections" in sys.argv:
        out = asyncio.run(
            upsert_and_publish_keys(
                ADDRESS_SECTION_KEYS,
                note=(
                    "Publish permanent/correspondence address policy and "
                    "insert bundle for Assist testing."
                ),
            )
        )
        for label, items in out.items():
            print(f"{label} ({len(items)}):", *items, sep="\n  " if items else " ")
        return

    if "--publish-marital-status" in sys.argv:
        out = asyncio.run(
            upsert_and_publish_keys(
                [MARITAL_STATUS_API_KEY],
                note="Publish marital status dropdown API (GetRelationMappingList).",
            )
        )
        for label, items in out.items():
            print(f"{label} ({len(items)}):", *items, sep="\n  " if items else " ")
        return

    out = asyncio.run(install(dry_run="--dry-run" in sys.argv))
    print(f"created ({len(out['created'])}):", *out["created"], sep="\n  ")
    print(f"skipped, already exist ({len(out['skipped'])}):", *out["skipped"], sep="\n  ")


if __name__ == "__main__":
    main()
