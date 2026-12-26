"""Canonical Applicant / Beneficiary Details sections from the reference form JSON.

eKYC is a separate section and is inserted only when the prompt names eKYC.
"""

from __future__ import annotations

import copy
import re
from typing import Any

EKYC_SECTION_ID = "beneficiary_ekyc"
DETAILS_SECTION_ID = "applicant_details"
NAME_PAIR_SECTION_ID = "applicant_name_section"
DEMOGRAPHIC_SECTION_ID = "demographic_details_section"
CONTACT_SECTION_ID = "contact_details_section"

_NAME_PAIR_RE = re.compile(
    r"\b(applicant\s+name|full\s+name|name\s+in\s+english|name\s+english)\b",
    re.IGNORECASE,
)
BENEFICIARY_POLICY_KEY = "policy.beneficiary_details"
BENEFICIARY_BUNDLE_KEY = "bundle.beneficiary_details"

_DETAILS_RE = re.compile(
    r"\b(?:beneficiary|applicant)(?:\s+(?:beneficiary|applicant))?\s+"
    r"(?:details|section|sections|information|block|fields?|identity)\b"
    r"|"
    r"\bapplicant\s*/\s*beneficiary\b",
    re.IGNORECASE,
)
_EKYC_RE = re.compile(
    r"\b(?:beneficiary|applicant).{0,40}e-?kyc\b|\be-?kyc\b",
    re.IGNORECASE,
)
_OTHER_FORM_INTENT_RE = re.compile(
    r"\b("
    r"address|permanent|correspondence|correspondance|mobile|email|"
    r"document\s+upload|weapon|occupation|declaration|pan\s*number|"
    r"communication"
    r")\b",
    re.IGNORECASE,
)

_NAME_EN_RE = r"^(?!.*\s{2})[A-Za-z\s]+$"
_NAME_PA_RE = r"^[\u0A00-\u0A7F]+(?:\s[\u0A00-\u0A7F]+)*$"


def _lab(en: str, pa: str) -> dict[str, str]:
    return {"en": en, "pa": pa}


def _ph(en: str, pa: str) -> dict[str, str]:
    return {"en": en, "pa": pa}


def _config(ref_type: str) -> dict[str, Any]:
    return {
        "url": "api/um/Config/GetConfigtDList",
        "method": "POST",
        "payload": {
            "ApiKey": "",
            "OrgId": 0,
            "ApiParams": {"RefType": ref_type},
        },
    }


def _relation_mapping(params: dict[str, Any]) -> dict[str, Any]:
    return {
        "url": "api/um/Config/GetRelationMappingList",
        "method": "POST",
        "payload": {
            "ApiKey": "",
            "OrgId": 0,
            "ApiParams": params,
        },
    }


def _name(
    fid: str,
    *,
    en: str,
    pa: str,
    placeholder_en: str,
    placeholder_pa: str,
    punjabi: bool,
    twin: str | None = None,
    required: bool = True,
    ekyc: str | None = None,
    profile: str | None = None,
    lock: bool = False,
    visible_when: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
) -> dict[str, Any]:
    field: dict[str, Any] = {
        "id": fid,
        "type": "text",
        "label": _lab(en, pa),
        "placeholder": _ph(placeholder_en, placeholder_pa),
        "required": required,
        "validators": [
            {"type": "maxLength", "value": 50},
            {
                "type": "regex",
                "pattern": _NAME_PA_RE if punjabi else _NAME_EN_RE,
                "errorMessage": _lab(
                    "Enter valid Punjabi name" if punjabi else "Enter valid name",
                    "ਵੈਧ ਪੰਜਾਬੀ ਨਾਮ ਦਰਜ ਕਰੋ" if punjabi else "ਵੈਧ ਨਾਮ ਦਰਜ ਕਰੋ",
                ),
            },
        ],
    }
    if twin:
        field["transliteration"] = True
        field["transliterationField"] = twin
    if ekyc:
        field["source"] = "beneficiary_aadhaar_ekyc"
        field["autoFillFormAadharEkyc"] = ekyc
    if profile:
        field["autofillFromProfile"] = profile
    if lock:
        field["lockAfterAutoFill"] = True
    if visible_when:
        field["visibleWhen"] = visible_when
        field["clearOnHide"] = True
    if depends_on:
        field["dependsOn"] = depends_on
    return field


def beneficiary_ekyc_section() -> dict[str, Any]:
    return {
        "id": EKYC_SECTION_ID,
        "title": _lab(
            "Applicant’s eKYC (Recommended for faster processing)",
            "ਬਿਨੈਕਾਰ ਦੀ eKYC (ਪ੍ਰਕਿਰਿਆ ਤੇਜ਼ ਕਰਨ ਲਈ ਵਿਕੱਲਪ ਚੁਣਿਆ ਜਾ ਸਕਦਾ ਹੈ ) ",
        ),
        "fields": [
            {
                "id": "beneficiary_aadhaar_ekyc",
                "type": "beneficiary_aadhaar_ekyc",
                "label": _lab("Applicant Aadhaar eKYC", "ਬਿਨੈਕਾਰ ਆਧਾਰ ਈ-ਕੇਵਾਈਸੀ"),
            }
        ],
    }


def applicant_name_pair_section() -> dict[str, Any]:
    """KB Applicant Name (English) + Punjabi with transliteration on English."""
    details = beneficiary_details_section()
    fields = [
        copy.deepcopy(f)
        for f in details.get("fields") or []
        if isinstance(f, dict) and f.get("id") in {"applicant_name", "applicant_name_pa"}
    ]
    return {
        "id": NAME_PAIR_SECTION_ID,
        "title": _lab("Applicant Name", "ਬਿਨੈਕਾਰ ਦਾ ਨਾਮ"),
        "fields": fields,
    }


def requested_applicant_name_pair(instruction: str | None) -> bool:
    """True when the prompt asks for the name EN/PA pair, not full applicant details."""
    text = (instruction or "").strip()
    if not text or requested_beneficiary_section_ids(text):
        return False
    return bool(_NAME_PAIR_RE.search(text))


def requested_demographic_gender_age_dob(instruction: str | None) -> bool:
    """Gender plus age and/or date of birth in a new section (not full applicant_details)."""
    text = (instruction or "").strip()
    if not text or requested_beneficiary_section_ids(text):
        return False
    has_gender = bool(re.search(r"\bgender\b", text, re.IGNORECASE))
    has_age = bool(re.search(r"\bage\b", text, re.IGNORECASE))
    has_dob = bool(
        re.search(r"\b(date\s+of\s+birth|dob)\b", text, re.IGNORECASE)
    )
    return has_gender and (has_age or has_dob)


def demographic_gender_age_dob_section() -> dict[str, Any]:
    """Minimal gender + DOB + calculated age (canonical ids for Punjab forms)."""
    return {
        "id": DEMOGRAPHIC_SECTION_ID,
        "title": _lab("Demographic Details", "ਜਨਸੰਖਿਆ ਸਬੰਧੀ ਵੇਰਵੇ"),
        "fields": [
            {
                "id": "gender",
                "type": "select",
                "label": _lab("Gender", "ਲਿੰਗ"),
                "required": True,
                "options": [
                    {
                        "value": 1,
                        "label": _lab("Male", "ਪੁਰਖ"),
                    },
                    {
                        "value": 2,
                        "label": _lab("Female", "ਮਾਦਾ"),
                    },
                    {
                        "value": 3,
                        "label": _lab("Other", "ਹੋਰ"),
                    },
                ],
            },
            {
                "id": "date_of_birth",
                "type": "date",
                "label": _lab("Date of Birth", "ਜਨਮ ਦੀ ਤਾਰੀਖ"),
                "placeholder": _ph("DD/MM/YYYY", "ਦਿਨ/ਮਹੀਨਾ/ਸਾਲ"),
                "required": True,
                "validators": [
                    {
                        "type": "pastOnly",
                        "errorMessage": _lab(
                            "Date of birth must be in the past",
                            "ਜਨਮ ਦੀ ਤਾਰੀਖ ਭੂਤਕਾਲ ਵਿੱਚ ਹੋਣੀ ਚਾਹੀਦੀ ਹੈ",
                        ),
                    }
                ],
                "format": "DD/MM/YYYY",
                "maxDate": "today",
            },
            {
                "id": "age",
                "type": "calculated",
                "label": _lab("Age", "ਉਮਰ"),
                "readonly": True,
                "formula": "calculateAge(date_of_birth)",
            },
        ],
    }


def _scrub_basic_details_pack_keywords(text: str) -> str:
    """Remove keywords served by the basic-details KB pack before other-intent checks."""
    return re.sub(
        r"\b("
        r"mobile(?:\s+number)?|phone|contact\s+number|basic\s+details|section|sections|"
        r"create|add|with|and|full\s+name|date\s+of\s+birth|dob|gender|age"
        r")\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )


def requested_mobile_number(instruction: str | None) -> bool:
    text = (instruction or "").strip()
    return bool(re.search(r"\b(mobile|phone)\b", text, re.IGNORECASE))


def mobile_contact_section() -> dict[str, Any]:
    """Canonical mobile_number (phone) with INDIA_MOBILE validators."""
    return {
        "id": CONTACT_SECTION_ID,
        "title": _lab("Contact Details", "ਸੰਪਰਕ ਵੇਰਵੇ"),
        "fields": [
            {
                "id": "mobile_number",
                "type": "phone",
                "label": _lab("Mobile Number", "ਮੋਬਾਈਲ ਨੰਬਰ"),
                "placeholder": _ph(
                    "Enter 10-digit mobile number",
                    "10 ਅੰਕਾਂ ਦਾ ਮੋਬਾਈਲ ਨੰਬਰ ਦਾਖਲ ਕਰੋ",
                ),
                "required": True,
                "autofillFromProfile": "MobileNo",
                "validators": [
                    {"type": "minLength", "value": 10},
                    {"type": "maxLength", "value": 10},
                    {
                        "type": "regex",
                        "pattern": "^[6-9][0-9]{9}$",
                        "errorMessage": _lab(
                            "Invalid mobile number",
                            "ਅਵੈਧ ਮੋਬਾਈਲ ਨੰਬਰ",
                        ),
                    },
                ],
            }
        ],
    }


def prompt_is_basic_details_pack(description: str | None) -> bool:
    """
    Form-builder quick action: Full Name + DOB + Gender + Mobile — all from KB, no LLM.
    """
    text = description or ""
    if not requested_applicant_name_pair(text):
        return False
    if not requested_demographic_gender_age_dob(text):
        return False
    if not requested_mobile_number(text):
        return False
    scrubbed = _scrub_basic_details_pack_keywords(text)
    if _OTHER_FORM_INTENT_RE.search(scrubbed):
        return False
    return True


def prompt_is_name_plus_demographic_pack(description: str | None) -> bool:
    """Applicant name EN/PA section plus gender/age/DOB — serve from KB helpers, no LLM."""
    text = description or ""
    if not requested_applicant_name_pair(text):
        return False
    if not requested_demographic_gender_age_dob(text):
        return False
    if requested_mobile_number(text):
        return False
    scrubbed = _scrub_basic_details_pack_keywords(text)
    if _OTHER_FORM_INTENT_RE.search(scrubbed):
        return False
    return True


def beneficiary_details_section() -> dict[str, Any]:
    married = {"marital_status": ["82"]}
    return {
        "id": DETAILS_SECTION_ID,
        "title": _lab(
            "Applicant / Beneficiary Details",
            "ਬਿਨੈਕਾਰ / ਲਾਭਪਾਤਰੀ ਦੇ ਵੇਰਵੇ",
        ),
        "fields": [
            {
                "id": "beneficiary_salutation",
                "type": "select",
                "label": _lab("Applicant Title", "ਅਰਜ਼ੀਕਾਰ ਦਾ ਸਿਰਲੇਖ"),
                "placeholder": _ph("Select Title", "ਸਿਰਲੇਖ ਚੁਣੋ"),
                "required": True,
                "datasource": _config("SalutationMeta"),
                "autofillFromProfile": "SalutationMeta",
            },
            _name(
                "applicant_name",
                en="Name (English)",
                pa="ਨਾਮ (ਅੰਗਰੇਜ਼ੀ)",
                placeholder_en="Full Name",
                placeholder_pa="ਪੂਰਾ ਨਾਮ",
                punjabi=False,
                twin="applicant_name_pa",
                ekyc="Name",
                profile="Name.en",
                lock=True,
            ),
            _name(
                "applicant_name_pa",
                en="Name (Punjabi)",
                pa="ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_en="ਪੂਰਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_pa="ਪੂਰਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                punjabi=True,
            ),
            _name(
                "father_husband_name",
                en="Father / Husband Name (English)",
                pa="ਪਿਤਾ / ਪਤੀ ਦਾ ਨਾਮ (ਅੰਗਰੇਜ਼ੀ)",
                placeholder_en="Father/Husband Name",
                placeholder_pa="ਪਿਤਾ/ਪਤੀ ਦਾ ਨਾਮ",
                punjabi=False,
                twin="father_husband_name_pa",
                profile="FatherName.en",
            ),
            _name(
                "father_husband_name_pa",
                en="Father / Husband Name (Punjabi)",
                pa="ਪਿਤਾ / ਪਤੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_en="ਪਿਤਾ/ਪਤੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_pa="ਪਿਤਾ/ਪਤੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                punjabi=True,
            ),
            _name(
                "mother_name",
                en="Mother's Name (English)",
                pa="ਮਾਤਾ ਦਾ ਨਾਮ (ਅੰਗਰੇਜ਼ੀ)",
                placeholder_en="Mother's Name",
                placeholder_pa="ਮਾਤਾ ਦਾ ਨਾਮ",
                punjabi=False,
                twin="mother_name_pa",
                profile="MotherName.en",
            ),
            _name(
                "mother_name_pa",
                en="Mother's Name (Punjabi)",
                pa="ਮਾਤਾ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_en="ਮਾਤਾ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_pa="ਮਾਤਾ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                punjabi=True,
            ),
            {
                "id": "gender",
                "type": "select",
                "label": _lab("Gender", "ਲਿੰਗ"),
                "placeholder": _ph("Select gender", "ਲਿੰਗ ਚੁਣੋ"),
                "required": True,
                "datasource": _relation_mapping(
                    {
                        "RefType": "Gender",
                        "SalutationId": "beneficiary_salutation",
                        "GenderId": None,
                        "MaritalStatusId": None,
                    }
                ),
                "dependsOn": ["beneficiary_salutation"],
                "source": "beneficiary_aadhaar_ekyc",
                "autoFillFormAadharEkyc": "Gender",
                "autofillFromProfile": "Gender",
            },
            {
                "id": "date_of_birth",
                "type": "date",
                "label": _lab("Date of Birth", "ਜਨਮ ਤਾਰੀਖ"),
                "placeholder": _ph("DD/MM/YYYY", "ਦਿਨ/ਮਹੀਨਾ/ਸਾਲ"),
                "required": True,
                "validators": [{"type": "maxDate", "value": "today"}],
                "source": "beneficiary_aadhaar_ekyc",
                "autoFillFormAadharEkyc": "DOB",
                "lockAfterAutoFill": True,
                "autofillFromProfile": "Dob",
                "format": "DD/MM/YYYY",
            },
            {
                "id": "age",
                "type": "calculated",
                "label": _lab("Age (Auto-calculated)", "ਉਮਰ (ਆਟੋ ਕੈਲਕੁਲੇਟਿਡ)"),
                "readonly": True,
                "formula": "calculateAge(date_of_birth)",
            },
            {
                "id": "marital_status",
                "type": "select",
                "label": _lab("Marital Status", "ਵਿਆਹਿਕ ਸਥਿਤੀ"),
                "placeholder": _ph(
                    "Select marital status", "ਵਿਆਹੁਤਾ ਸਥਿਤੀ ਦੀ ਚੋਣ ਕਰੋ"
                ),
                "required": True,
                "datasource": _relation_mapping(
                    {
                        "RefType": "MaritalStatus",
                        "RelationId": "relation_with_beneficiary",
                        "SalutationId": "beneficiary_salutation",
                        "GenderId": "gender",
                        "MaritalStatusId": None,
                    }
                ),
                "dependsOn": ["gender"],
                "autofillFromProfile": "MaritalStatus",
            },
            _name(
                "spouse_name",
                en="Spouse Name (English)",
                pa="ਪਤੀ/ਪਤਨੀ ਦਾ ਨਾਮ (ਅੰਗਰੇਜ਼ੀ)",
                placeholder_en="Spouse Name",
                placeholder_pa="ਜੀਵਨ ਸਾਥੀ ਦਾ ਨਾਮ",
                punjabi=False,
                twin="spouse_name_pa",
                profile="SpouseName.en",
                visible_when=married,
                depends_on=["marital_status"],
            ),
            _name(
                "spouse_name_pa",
                en="Spouse Name (Punjabi)",
                pa="ਪਤੀ/ਪਤਨੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_en="ਜੀਵਨ ਸਾਥੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                placeholder_pa="ਜੀਵਨ ਸਾਥੀ ਦਾ ਨਾਮ (ਪੰਜਾਬੀ)",
                punjabi=True,
                visible_when=married,
                depends_on=["marital_status"],
            ),
            {
                "id": "beneficiary_photo",
                "type": "live_capture",
                "label": _lab(
                    "Upload Beneficiary Photograph",
                    "ਲਾਭਪਾਤਰੀ ਦੀ ਲਾਈਵ ਫੋਟੋ",
                ),
                "required": True,
                "validators": [{"type": "minResolution", "width": 200, "height": 200}],
                "allowedTypes": ["jpg", "jpeg", "png"],
                "maxSizeMB": 3,
                "DocumentType": _lab(
                    "Beneficiary Photograph", "ਲਾਭਪਾਤਰੀ ਦੀ ਤਸਵੀਰ"
                ),
            },
            {
                "id": "beneficiary_name",
                "type": "concatenate",
                "label": _lab("beneficiary_name", "ਜੋੜੇ ਗਏ ਫੀਲਡ"),
                "placeholder": _ph(
                    "Combined values will appear here",
                    "ਸੰਯੁਕਤ ਮੁੱਲ ਇੱਥੇ ਦਿਖਾਈ ਦੇਣਗੇ",
                ),
                "readonly": True,
                "hidden": True,
                "concatenateFields": ["applicant_name"],
                "concatenateSeparator": " ",
            },
            {
                "id": "beneficiary_name_pa",
                "type": "concatenate",
                "label": _lab(
                    "beneficiary_name (Punjabi)",
                    "ਜੋੜੇ ਗਏ ਫੀਲਡ (Copy)",
                ),
                "placeholder": _ph(
                    "Combined values will appear here",
                    "ਸੰਯੁਕਤ ਮੁੱਲ ਇੱਥੇ ਦਿਖਾਈ ਦੇਣਗੇ",
                ),
                "readonly": True,
                "hidden": True,
                "concatenateFields": ["applicant_name_pa"],
                "concatenateSeparator": " ",
            },
        ],
    }


def requested_beneficiary_section_ids(instruction: str | None) -> list[str]:
    """Which beneficiary sections the prompt is asking to add.

    Generic “beneficiary details” / “applicant details” maps to applicant_details
    in JSON field order. eKYC is added only when named.
    """
    from app.kb.nl_typos import normalize_section_prompt_typos

    text = normalize_section_prompt_typos((instruction or "").strip())
    if not text:
        return []
    from app.core.fast_edit import looks_like_section_reorder
    from app.core.split_field_groups import looks_like_split_existing_groups

    adding = bool(
        re.search(r"\b(add|insert|create|include|new|build)\b", text, re.IGNORECASE)
    )
    if looks_like_section_reorder(text) and not adding:
        return []
    if looks_like_split_existing_groups(text) and not adding:
        return []
    want_details = bool(_DETAILS_RE.search(text))
    want_ekyc = bool(_EKYC_RE.search(text))
    ids: list[str] = []
    if want_ekyc:
        ids.append(EKYC_SECTION_ID)
    if want_details:
        ids.append(DETAILS_SECTION_ID)
    return ids


def instruction_asks_for_beneficiary_sections(instruction: str | None) -> bool:
    return bool(requested_beneficiary_section_ids(instruction))


def prompt_is_beneficiary_block_only(instruction: str | None) -> bool:
    if not requested_beneficiary_section_ids(instruction):
        return False
    return not bool(_OTHER_FORM_INTENT_RE.search(instruction or ""))


def beneficiary_bundle_key_from_kb(entries: list[dict[str, Any]] | None) -> str | None:
    for entry in entries or []:
        if entry.get("key") != BENEFICIARY_POLICY_KEY:
            continue
        payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
        key = str(payload.get("bundleKey") or "").strip()
        if key:
            return key
    for entry in entries or []:
        if entry.get("key") == BENEFICIARY_BUNDLE_KEY and entry.get("kind") == "bundle":
            return BENEFICIARY_BUNDLE_KEY
    return None
