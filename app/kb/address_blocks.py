"""Canonical permanent + correspondence address sections for citizen forms.

Used when an edit instruction asks to add those sections so the change-set
LLM path cannot drop them. Field ids and order match the reference form JSON.
"""

from __future__ import annotations

import copy
import re
from typing import Any

_ADD_ADDRESS_SECTIONS_RE = re.compile(
    r"\b(add|create|insert|new|include|build)\b[\s\S]{0,160}\b"
    r"(?:permanent|correspondence|correspondance|address(?:es)?)\b",
    re.IGNORECASE,
)
_GENERIC_ADDRESS_BLOCK_RE = re.compile(
    r"\baddress(?:es)?(?:\s+address(?:es)?)?\s+"
    r"(?:details|section|sections|information|block|fields?|form)\b"
    r"|"
    r"\b(add|create|insert|new|include|build)\b[\s\S]{0,80}\baddress(?:es)?\b",
    re.IGNORECASE,
)
_PERMANENT_RE = re.compile(r"\bpermanent\b", re.IGNORECASE)
_CORRESPONDENCE_RE = re.compile(r"\bcorrespond(?:e|a)nce\b", re.IGNORECASE)

PERMANENT_SECTION_ID = "permanent_address_location_details"
CORRESPONDENCE_SECTION_ID = "correspondance_address"
ADDRESS_POLICY_KEY = "policy.address_permanent_correspondence"
ADDRESS_BUNDLE_KEY = "bundle.address_permanent_correspondence"

def _geo(parent: str | int, geo_type_id: int) -> dict[str, Any]:
    return {
        "url": "api/um/GeoUnit/GetGeoUnitDList",
        "method": "POST",
        "payload": {
            "ApiKey": "",
            "OrgId": 1,
            "ApiParams": {"ParentId": parent, "GeoTypeId": geo_type_id},
        },
    }


_YES_NO = [
    {"value": "YES", "label": {"en": "Yes", "pa": "ਹਾਂ"}},
    {"value": "NO", "label": {"en": "No", "pa": "ਨਹੀਂ"}},
]
_URBAN_RURAL = [
    {"value": "Urban", "label": {"en": "Urban", "pa": "ਸ਼ਹਿਰੀ"}},
    {"value": "Rural", "label": {"en": "Rural", "pa": "ਪੇਂਡੂ"}},
]

_ADDR_EN_RE = (
    r"^(?=.*[A-Za-z0-9])(?!.*\s{2,})(?!.*([,.\-\/#'()&])\1{2,})"
    r"[A-Za-z0-9\s,.\-\/#'()&]{5,200}$"
)
_ADDR_PA_RE = (
    r"^(?=.*[\u0A00-\u0A7F0-9])(?!.*\s{2,})(?!.*([,.\-\/#'()&])\1{2,})"
    r"[\u0A00-\u0A7F0-9\s,.\-\/#'()&]{5,200}$"
)


def _lab(en: str, pa: str) -> dict[str, str]:
    return {"en": en, "pa": pa}


def _ph(en: str, pa: str) -> dict[str, str]:
    return {"en": en, "pa": pa}


def _addr_validators(*, punjabi: bool) -> list[dict[str, Any]]:
    return [
        {
            "type": "minLength",
            "value": 5,
            "errorMessage": _lab(
                "Address must be at least 5 characters",
                "ਪਤਾ ਘੱਟੋ-ਘੱਟ 5 ਅੱਖਰਾਂ ਦਾ ਹੋਣਾ ਚਾਹੀਦਾ ਹੈ।",
            ),
        },
        {"type": "maxLength", "value": 200},
        {
            "type": "regex",
            "pattern": _ADDR_PA_RE if punjabi else _ADDR_EN_RE,
            "errorMessage": _lab(
                "Only letters, numbers, spaces, and these special characters "
                "are allowed: , . - / # ' ( ) &."
                if not punjabi
                else "Only punjabi letters, numbers, spaces, and these special "
                "characters are allowed: , . - / # ' ( ) &.",
                "ਸਿਰਫ਼ ਅੱਖਰ, ਅੰਕ, ਖਾਲੀ ਥਾਂ ਅਤੇ ਇਹ ਵਿਸ਼ੇਸ਼ ਚਿੰਨ੍ਹ ਮਨਜ਼ੂਰ ਹਨ: , . - / # ' ( ) &"
                if not punjabi
                else "ਸਿਰਫ਼ ਪੰਜਾਬੀ ਅੱਖਰ, ਅੰਕ, ਖਾਲੀ ਥਾਂ ਅਤੇ ਇਹ ਵਿਸ਼ੇਸ਼ ਚਿੰਨ੍ਹ ਮਨਜ਼ੂਰ ਹਨ: , . - / # ' ( ) &",
            ),
        },
    ]


def _copy_when(source: str) -> dict[str, Any]:
    return {
        "field": "same_as_permanent",
        "value": "YES",
        "source": source,
        "lock": True,
    }


def _line(
    fid: str,
    *,
    punjabi: bool,
    line: int,
    required: bool,
    twin: str | None,
    copy_from: str | None = None,
    ekyc: list[str] | str | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    en = f"Address Line {line} ({'Punjabi' if punjabi else 'English'})"
    pa = f"ਪਤਾ ਲਾਈਨ {line} ({'ਪੰਜਾਬੀ' if punjabi else 'ਅੰਗਰੇਜ਼ੀ'})"
    field: dict[str, Any] = {
        "id": fid,
        "type": "textarea",
        "label": _lab(en, pa),
        "placeholder": _ph(
            "House No / Flat No / Building Name"
            if line == 1
            else "Street / Locality / Area / Landmark (optional)",
            "ਘਰ ਨੰਬਰ / ਫਲੈਟ ਨੰਬਰ / ਇਮਾਰਤ ਦਾ ਨਾਮ"
            if line == 1
            else "ਗਲੀ / ਇਲਾਕਾ / ਖੇਤਰ / ਨਿਸ਼ਾਨੀ (ਵਿਕਲਪਿਕ)",
        ),
        "required": required,
        "validators": _addr_validators(punjabi=punjabi),
    }
    if twin:
        field["transliteration"] = True
        field["transliterationField"] = twin
        field["transliterationWhen"] = {"targetEmpty": True, "on": ["blur", "change"]}
    if copy_from:
        field["autoFillWhen"] = _copy_when(copy_from)
    if ekyc:
        field["source"] = "beneficiary_aadhaar_ekyc"
        field["autoFillFormAadharEkyc"] = ekyc
    if profile:
        field["autofillFromProfile"] = profile
    return field


def permanent_address_section() -> dict[str, Any]:
    return {
        "id": PERMANENT_SECTION_ID,
        "title": _lab("Permanent Address & Location Details", "ਸਥਾਈ ਪਤਾ ਅਤੇ ਸਥਾਨ ਵੇਰਵੇ"),
        "fields": [
            _line(
                "permanent_address",
                punjabi=False,
                line=1,
                required=True,
                twin="permanent_address_pa",
                ekyc=["House", "Street"],
                profile="AadhaarAddress.en",
            ),
            _line(
                "permanent_address_pa",
                punjabi=True,
                line=1,
                required=True,
                twin=None,
            ),
            _line(
                "permanent_address_2",
                punjabi=False,
                line=2,
                required=False,
                twin="permanent_address_pa_2",
                ekyc=["Landmark", "Location", "Vtc"],
            ),
            _line(
                "permanent_address_pa_2",
                punjabi=True,
                line=2,
                required=False,
                twin=None,
            ),
            {
                "id": "state",
                "type": "select",
                "label": _lab("State", "ਰਾਜ"),
                "placeholder": _ph("Please select state", "ਕਿਰਪਾ ਕਰਕੇ ਰਾਜ ਚੁਣੋ"),
                "required": True,
                "datasource": _geo(95, 10),
                "autofillFromProfile": "StateMeta",
            },
            {
                "id": "district",
                "type": "select",
                "label": _lab("District", "ਜ਼ਿਲ੍ਹਾ"),
                "placeholder": _ph("Please select district", "ਕਿਰਪਾ ਕਰਕੇ ਜ਼ਿਲ੍ਹਾ ਚੁਣੋ"),
                "required": True,
                "dependsOn": ["state"],
                "datasource": _geo("state", 12),
            },
            {
                "id": "tehsil",
                "type": "select",
                "label": _lab("Tehsil", "ਤਹਿਸੀਲ"),
                "placeholder": _ph("Please select tehsil", "ਕਿਰਪਾ ਕਰਕੇ ਤਹਿਸੀਲ ਚੁਣੋ"),
                "required": True,
                "visibleWhen": {"state": ["242"]},
                "clearOnHide": True,
                "dependsOn": ["district"],
                "datasource": _geo("district", 13),
                "autofillFromProfile": "TehsilMeta",
            },
            {
                "id": "tehsil_text",
                "type": "text",
                "label": _lab("Tehsil (English)", "ਤਹਿਸੀਲ (ਅੰਗਰੇਜ਼ੀ)"),
                "required": True,
                "visibleWhen": {
                    "operator": "AND",
                    "conditions": [
                        {"field": "state", "operator": "not_equals", "value": ["242"]}
                    ],
                },
                "clearOnHide": True,
                "transliteration": True,
                "transliterationField": "tehsil_text_pa",
            },
            {
                "id": "tehsil_text_pa",
                "type": "text",
                "label": _lab("Tehsil (Punjabi)", "ਤਹਿਸੀਲ (ਪੰਜਾਬੀ)"),
                "required": True,
                "visibleWhen": {
                    "operator": "AND",
                    "conditions": [
                        {"field": "state", "operator": "not_equals", "value": ["242"]}
                    ],
                },
                "clearOnHide": True,
            },
            {
                "id": "region_type",
                "type": "radio",
                "label": _lab("Region Type", "ਇਲਾਕਾ ਕਿਸਮ"),
                "required": True,
                "options": copy.deepcopy(_URBAN_RURAL),
            },
            {
                "id": "ward",
                "type": "text",
                "label": _lab("Ward Number", "ਵਾਰਡ ਨੰਬਰ"),
                "required": True,
                "visibleWhen": {"region_type": ["Urban"]},
                "clearOnHide": True,
            },
            {
                "id": "village",
                "type": "select",
                "label": _lab("Village", "ਪਿੰਡ"),
                "required": True,
                "visibleWhen": {"region_type": ["Rural"], "state": ["242"]},
                "clearOnHide": True,
                "dependsOn": ["tehsil"],
                "datasource": _geo("tehsil", 15),
                "autofillFromProfile": "VillageMeta",
            },
            {
                "id": "village_text",
                "type": "text",
                "label": _lab("Village (English)", "ਪਿੰਡ (ਅੰਗਰੇਜ਼ੀ)"),
                "visibleWhen": {
                    "operator": "AND",
                    "conditions": [
                        {"field": "region_type", "operator": "in", "value": ["Rural"]},
                        {"field": "state", "operator": "not_equals", "value": "242"},
                    ],
                },
                "clearOnHide": True,
                "transliteration": True,
                "transliterationField": "village_text_pa",
            },
            {
                "id": "village_text_pa",
                "type": "text",
                "label": _lab("Village (Punjabi)", "ਪਿੰਡ (ਪੰਜਾਬੀ)"),
                "visibleWhen": {
                    "operator": "AND",
                    "conditions": [
                        {"field": "region_type", "operator": "in", "value": ["Rural"]},
                        {"field": "state", "operator": "not_equals", "value": "242"},
                    ],
                },
                "clearOnHide": True,
            },
            {
                "id": "pin_code",
                "type": "pincode",
                "label": _lab("PIN Code", "ਪਿੰਨ ਕੋਡ"),
                "placeholder": _ph("Enter 6-digit PIN code", "6 ਅੰਕਾਂ ਵਾਲਾ ਪਿੰਨ ਕੋਡ ਦਰਜ ਕਰੋ"),
                "required": True,
                "validators": [
                    {"type": "maxLength", "value": 6},
                    {
                        "type": "regex",
                        "pattern": "^[1-9][0-9]{5}$",
                        "errorMessage": _lab("Invalid PIN code", "ਅਵੈਧ ਪਿੰਨ ਕੋਡ"),
                    },
                ],
                "source": "beneficiary_aadhaar_ekyc",
                "autoFillFormAadharEkyc": "Pincode",
                "autofillFromProfile": "PinCode",
            },
        ],
    }


def correspondence_address_section() -> dict[str, Any]:
    return {
        "id": CORRESPONDENCE_SECTION_ID,
        "title": _lab("Correspondence Address", "ਪੱਤਰ ਵਿਹਾਰ ਪਤਾ"),
        "fields": [
            {
                "id": "same_as_permanent",
                "type": "radio",
                "label": _lab(
                    "Same as permanent address?",
                    "ਕੀ ਪੱਤਰ ਵਿਹਾਰ ਪਤਾ ਸਥਾਈ ਪਤੇ ਵਰਗਾ ਹੈ?",
                ),
                "required": True,
                "options": copy.deepcopy(_YES_NO),
            },
            _line(
                "correspondance_address",
                punjabi=False,
                line=1,
                required=True,
                twin="correspondance_address_pa",
                copy_from="permanent_address",
                ekyc=["House", "Street"],
                profile="AadhaarAddress.en",
            ),
            _line(
                "correspondance_address_pa",
                punjabi=True,
                line=1,
                required=True,
                twin=None,
                copy_from="permanent_address_pa",
            ),
            _line(
                "correspondance_address_2",
                punjabi=False,
                line=2,
                required=False,
                twin="correspondance_address_pa_2",
                copy_from="permanent_address_2",
                ekyc=["Landmark", "Location", "Vtc"],
            ),
            _line(
                "correspondance_address_pa_2",
                punjabi=True,
                line=2,
                required=False,
                twin=None,
                copy_from="permanent_address_pa_2",
            ),
            {
                "id": "correspondance_state",
                "type": "select",
                "label": _lab("State", "ਰਾਜ"),
                "required": True,
                "autoFillWhen": _copy_when("state"),
                "datasource": _geo(95, 10),
                "autofillFromProfile": "StateMeta",
            },
            {
                "id": "correspondance_district",
                "type": "select",
                "label": _lab("District", "ਜ਼ਿਲ੍ਹਾ"),
                "required": True,
                "autoFillWhen": _copy_when("district"),
                "datasource": _geo("correspondance_state", 12),
                "autofillFromProfile": "DistrictMeta",
            },
            {
                "id": "correspondance_tehsil",
                "type": "select",
                "label": _lab("Tehsil", "ਤਹਿਸੀਲ"),
                "required": True,
                "autoFillWhen": _copy_when("tehsil"),
                "dependsOn": ["correspondance_district"],
                "datasource": _geo("correspondance_district", 13),
                "autofillFromProfile": "TehsilMeta",
            },
            {
                "id": "correspondance_region_type",
                "type": "radio",
                "label": _lab("Region Type", "ਇਲਾਕਾ ਕਿਸਮ"),
                "required": True,
                "options": copy.deepcopy(_URBAN_RURAL),
                "autoFillWhen": _copy_when("region_type"),
            },
            {
                "id": "correspondance_ward",
                "type": "text",
                "label": _lab("Ward Number", "ਵਾਰਡ ਨੰਬਰ"),
                "required": True,
                "visibleWhen": {"correspondance_region_type": ["Urban"]},
                "clearOnHide": True,
                "autoFillWhen": _copy_when("ward"),
            },
            {
                "id": "correspondance_village",
                "type": "select",
                "label": _lab("Village", "ਪਿੰਡ"),
                "required": True,
                "visibleWhen": {"correspondance_region_type": ["Rural"]},
                "clearOnHide": True,
                "dependsOn": ["correspondance_tehsil"],
                "datasource": _geo("correspondance_tehsil", 15),
                "autoFillWhen": _copy_when("village"),
                "autofillFromProfile": "VillageMeta",
            },
            {
                "id": "correspondance_pin_code",
                "type": "pincode",
                "label": _lab("PIN Code", "ਪਿੰਨ ਕੋਡ"),
                "required": True,
                "validators": [
                    {"type": "maxLength", "value": 6},
                    {
                        "type": "regex",
                        "pattern": "^[1-9][0-9]{5}$",
                        "errorMessage": _lab("Invalid PIN code", "ਅਵੈਧ ਪਿੰਨ ਕੋਡ"),
                    },
                ],
                "autoFillWhen": _copy_when("pin_code"),
                "source": "beneficiary_aadhaar_ekyc",
                "autoFillFormAadharEkyc": "Pincode",
                "autofillFromProfile": "PinCode",
            },
            {
                "id": "correspondence_since_when_residing",
                "type": "date",
                "label": _lab(
                    "Since when Residing at Present Address",
                    "ਮੌਜੂਦਾ ਪਤੇ 'ਤੇ ਕਦੋਂ ਤੋਂ ਰਹਿ ਰਹੇ ਹੋ",
                ),
                "required": True,
                "validators": [{"type": "maxDate", "value": "today"}],
                "format": "DD/MM/YYYY",
            },
            {
                "id": "nearest_police_station_permanent",
                "type": "select",
                "label": _lab(
                    "Nearest Police Station (Permanent Address)",
                    "ਸਭ ਤੋਂ ਨੇੜਲਾ ਪੁਲਿਸ ਥਾਣਾ (ਸਥਾਈ ਪਤਾ)",
                ),
                "required": True,
                "dependsOn": ["correspondance_district"],
                "datasource": {
                    "url": "api/um/GeoUnit/GetPoliceStationDList",
                    "method": "POST",
                    "payload": {
                        "ApiKey": "",
                        "OrgId": 1,
                        "ApiParams": {"ParentId": "correspondance_district"},
                    },
                },
            },
        ],
    }


_ADDRESS_DETAILS_RE = re.compile(
    r"\baddress(?:es)?(?:\s+address(?:es)?)?\s+"
    r"(?:details|section|sections|information|block|fields?|form)\b",
    re.IGNORECASE,
)
_OTHER_FORM_INTENT_RE = re.compile(
    r"\b("
    r"applicant\s+name|full\s+name|date\s+of\s+birth|gender|mobile|"
    r"email|e-?kyc|document\s+upload|beneficiary"
    r")\b",
    re.IGNORECASE,
)


def looks_like_split_existing_addresses(instruction: str | None) -> bool:
    """True when the admin wants existing address fields moved into two sections.

    Distinct from adding canonical KB address sections (add/create/insert/new).
    """
    from app.core.split_field_groups import looks_like_split_existing_groups

    text = (instruction or "").strip()
    if not looks_like_split_existing_groups(text):
        return False
    return bool(_PERMANENT_RE.search(text) or _CORRESPONDENCE_RE.search(text))


def requested_address_section_ids(instruction: str | None) -> list[str]:
    """Which KB address sections the prompt is asking to add, in insert order.

    Generic phrasing such as "address details" / "add address" maps to the
    permanent-address field sequence. Correspondence is added only when named.
    Split/separate of fields already on the form is not a KB insert.
    """
    from app.kb.nl_typos import normalize_section_prompt_typos

    text = normalize_section_prompt_typos((instruction or "").strip())
    if not text:
        return []
    if looks_like_split_existing_addresses(text):
        return []
    want_corr = bool(_CORRESPONDENCE_RE.search(text))
    want_perm_word = bool(_PERMANENT_RE.search(text))
    mention_details = bool(_ADDRESS_DETAILS_RE.search(text))
    generic_add = bool(_GENERIC_ADDRESS_BLOCK_RE.search(text)) or bool(
        _ADD_ADDRESS_SECTIONS_RE.search(text)
    )
    want_perm = want_perm_word or mention_details or (generic_add and not want_corr)
    ids: list[str] = []
    if want_perm:
        ids.append(PERMANENT_SECTION_ID)
    if want_corr:
        ids.append(CORRESPONDENCE_SECTION_ID)
    return ids


def instruction_asks_for_address_sections(instruction: str | None) -> bool:
    return bool(requested_address_section_ids(instruction))


def prompt_is_address_block_only(instruction: str | None) -> bool:
    """True when generate can be served entirely from the address KB bundle."""
    if not requested_address_section_ids(instruction):
        return False
    return not bool(_OTHER_FORM_INTENT_RE.search(instruction or ""))


def address_bundle_key_from_kb(entries: list[dict[str, Any]] | None) -> str | None:
    """bundleKey from the published address policy, or the canonical bundle id."""
    for entry in entries or []:
        if entry.get("key") != ADDRESS_POLICY_KEY:
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
        key = str(payload.get("bundleKey") or "").strip()
        if key:
            return key
    for entry in entries or []:
        if entry.get("key") == ADDRESS_BUNDLE_KEY and entry.get("kind") == "bundle":
            return ADDRESS_BUNDLE_KEY
    return None
