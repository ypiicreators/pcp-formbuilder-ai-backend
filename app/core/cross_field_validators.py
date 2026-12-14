"""Form-root crossFieldValidators: detect, extract, and apply without field clarify."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from app.core.form_index import build_index
from app.core.table_api_payload import _iter_json_objects

_CROSS_FIELD_RE = re.compile(
    r"\bcross[\s_-]?field(?:\s+validators?|\s+rules?)?\b"
    r"|crossfieldvalidators?",
    re.IGNORECASE,
)
_REMOVE_RE = re.compile(
    r"\b(?:remove|delete|clear|drop|strip)\b[\s\S]{0,160}\b(?:all\s+)?(?:the\s+)?"
    r"(?:cross[\s_-]?field(?:\s+validators?|\s+rules?)?|crossfieldvalidators?)\b",
    re.IGNORECASE,
)
_ADD_RE = re.compile(
    r"\b(?:add|create|insert|new|define|write)\b[\s\S]{0,160}\b"
    r"(?:a\s+)?(?:cross[\s_-]?field(?:\s+validators?|\s+rules?)|crossfieldvalidators?)\b",
    re.IGNORECASE,
)
_RULE_PHRASE_RE = re.compile(
    r"\bcross[\s_-]?field\s+rule\b",
    re.IGNORECASE,
)
def _extract_quoted_value_after_keyword(text: str, keyword: str) -> str | None:
    m = re.search(rf"\b{re.escape(keyword)}\b\s*[:=]\s*", text, re.IGNORECASE)
    if not m:
        return None
    rest = (text[m.end() :] or "").lstrip()
    if not rest or rest[0] not in "\"'":
        return None
    quote = rest[0]
    i = 1
    out: list[str] = []
    while i < len(rest):
        ch = rest[i]
        if ch == "\\" and i + 1 < len(rest):
            out.append(rest[i + 1])
            i += 2
            continue
        if ch == quote:
            return "".join(out).strip()
        out.append(ch)
        i += 1
    return None
_ERROR_EN_RE = re.compile(
    r'\berror(?:Message)?\b[\s\S]{0,40}?\ben["\']?\s*[:=]\s*["\'](.+?)["\']',
    re.IGNORECASE | re.DOTALL,
)
_ID_RE = re.compile(
    r'\b(?:validator\s+)?id\b\s*[:=]\s*["\']?([a-zA-Z][a-zA-Z0-9_-]*)["\']?',
    re.IGNORECASE,
)
_ID_BEFORE_EXPRESSION_RE = re.compile(
    r"\b(?:cross[\s-]?field\s+)?validator\s+id\s+([a-zA-Z][a-zA-Z0-9_-]+)\s+expression\b",
    re.IGNORECASE,
)
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_TYPO_NORMALIZE = (
    (re.compile(r"\bfeild\b", re.I), "field"),
    (re.compile(r"\bcorss\b", re.I), "cross"),
    (re.compile(r"\bcros\s+field\b", re.I), "cross field"),
)
_ADD_RULE_LOOSE_RE = re.compile(
    r"\b(?:add|append|insert|put|include)\b[\s\S]{0,200}\b"
    r"(?:cross[\s_-]?field\s+rules?|crossfieldvalidators?)\b",
    re.IGNORECASE,
)
_BOOL_EXPR_HINT = re.compile(r"==|!=|\bAND\b|\bOR\b|\bNOT\b", re.IGNORECASE)


def _normalize_instruction_typos(text: str) -> str:
    out = text or ""
    for pattern, repl in _TYPO_NORMALIZE:
        out = pattern.sub(repl, out)
    return out


def _extract_balanced_bool_expression(text: str) -> str | None:
    """Pull an unquoted cross-field expression (possibly with nested parens)."""
    if not text or not _BOOL_EXPR_HINT.search(text):
        return None
    best: str | None = None
    for match in re.finditer(r"\(", text):
        start = match.start()
        depth = 0
        end_paren = -1
        for i in range(start, len(text)):
            if text[i] == "(":
                depth += 1
            elif text[i] == ")":
                depth -= 1
                if depth == 0:
                    end_paren = i
                    break
        if end_paren < 0:
            continue
        expr = text[start : end_paren + 1]
        tail = text[end_paren + 1 :]
        extra = re.match(
            r"\s+AND\s+NOT\s+([a-zA-Z_][a-zA-Z0-9_]*)",
            tail,
            re.IGNORECASE,
        )
        if extra:
            expr = text[start : end_paren + 1 + extra.end()]
        if "==" not in expr and "!=" not in expr:
            continue
        if len(expr) > len(best or ""):
            best = expr.strip()
    if best:
        return best
    for line in (text or "").splitlines():
        line = line.strip().strip(".,;")
        if not line or not _BOOL_EXPR_HINT.search(line):
            continue
        if "==" in line or "!=" in line:
            p = line.find("(")
            if p >= 0:
                return line[p:].strip(".,;")
            if re.search(r"\bNOT\s+[a-zA-Z_][a-zA-Z0-9_]*\b", line):
                return line
    return None


def _default_error_message(expression: str) -> dict[str, str]:
    if "spouse_name" in expression:
        return {
            "en": (
                "Spouse name is required when Gender is Female and Marital Status "
                "is Married or Widowed."
            ),
            "pa": (
                "ਜਦੋਂ ਲਿੰਗ ਮਹਿਲਾ ਹੈ ਅਤੇ ਵਿਵਾਹਿਕ ਦਰਜਾ ਵਿਆਹਿਆ ਜਾਂ ਵਿਧਵਾ ਹੈ ਤਾਂ "
                "ਜੀਵਨ ਸਾਥੀ ਦਾ ਨਾਮ ਲੋੜੀਂਦਾ ਹੈ।"
            ),
        }
    return {"en": "Validation failed."}


def _default_rule_id(expression: str, used: set[str]) -> str:
    if "spouse_name" in expression and "gender" in expression:
        base = "spouse_name_required"
    else:
        base = expression[:48]
    return _unique_validator_id(base, used)


def looks_like_cross_field_validator_prompt(instruction: str | None) -> bool:
    text = _normalize_instruction_typos((instruction or "").strip())
    if not text:
        return False
    if _CROSS_FIELD_RE.search(text):
        return True
    return bool(_RULE_PHRASE_RE.search(text))


def looks_like_remove_cross_field_validators(instruction: str | None) -> bool:
    text = _normalize_instruction_typos((instruction or "").strip())
    if not text or not looks_like_cross_field_validator_prompt(text):
        return False
    return bool(_REMOVE_RE.search(text))


def looks_like_add_cross_field_validators(instruction: str | None) -> bool:
    text = _normalize_instruction_typos((instruction or "").strip())
    if not text:
        return False
    if looks_like_remove_cross_field_validators(text):
        return False
    bare = _extract_balanced_bool_expression(text)
    return bool(
        _ADD_RE.search(text)
        or _ADD_RULE_LOOSE_RE.search(text)
        or _RULE_PHRASE_RE.search(text)
        or (
            _CROSS_FIELD_RE.search(text)
            and (
                _extract_quoted_value_after_keyword(text, "expression")
                or bare
            )
        )
        or (_RULE_PHRASE_RE.search(text) and bare)
        or (_ADD_RULE_LOOSE_RE.search(text) and bare)
    )


def _unique_validator_id(base: str, used: set[str]) -> str:
    slug = _SLUG_RE.sub("_", (base or "cross_field_rule").lower()).strip("_")
    if not slug:
        slug = "cross_field_rule"
    candidate = slug[:60]
    n = 2
    while candidate in used:
        candidate = f"{slug[:50]}_{n}"
        n += 1
    return candidate


def _normalize_rule(raw: dict[str, Any], used_ids: set[str]) -> dict[str, Any] | None:
    expr = str(raw.get("expression") or "").strip()
    if not expr:
        return None
    rid = str(raw.get("id") or "").strip()
    if not rid:
        rid = _unique_validator_id(expr[:40], used_ids)
    else:
        rid = _unique_validator_id(rid, used_ids)
    err = raw.get("errorMessage")
    if isinstance(err, str) and err.strip():
        err = {"en": err.strip()}
    elif not isinstance(err, dict):
        err = {}
    if not str(err.get("en") or "").strip():
        err = {**err, "en": "Validation failed."}
    return {
        "id": rid,
        "type": "custom",
        "expression": expr,
        "errorMessage": err,
    }


def _extract_validator_dicts(instruction: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for obj in _iter_json_objects(instruction or ""):
        if not isinstance(obj, dict):
            continue
        if "expression" in obj and ("errorMessage" in obj or "id" in obj):
            found.append(obj)
            continue
        nested = obj.get("crossFieldValidators")
        if isinstance(nested, list):
            for item in nested:
                if isinstance(item, dict) and item.get("expression"):
                    found.append(item)
    return found


def extract_cross_field_rules_from_instruction(
    instruction: str,
    *,
    used_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Parse validator objects/expressions embedded in the admin prompt."""
    normalized = _normalize_instruction_typos(instruction or "")
    used = set(used_ids or ())
    out: list[dict[str, Any]] = []

    for raw in _extract_validator_dicts(instruction):
        rule = _normalize_rule(raw, used)
        if rule:
            out.append(rule)
            used.add(rule["id"])

    expr = _extract_quoted_value_after_keyword(normalized, "expression")
    if not expr and not out:
        expr = _extract_balanced_bool_expression(normalized)
    if expr and not out:
        raw: dict[str, Any] = {"expression": expr}
        id_m = _ID_BEFORE_EXPRESSION_RE.search(normalized) or _ID_RE.search(
            normalized
        )
        if id_m:
            raw["id"] = id_m.group(1)
        else:
            raw["id"] = _default_rule_id(expr, used)
        err_m = _ERROR_EN_RE.search(normalized)
        if err_m:
            raw["errorMessage"] = {"en": err_m.group(1).strip()}
        else:
            raw["errorMessage"] = _default_error_message(expr)
        rule = _normalize_rule(raw, used)
        if rule:
            out.append(rule)
    return out


def _existing_validator_ids(form: dict[str, Any]) -> set[str]:
    rows = form.get("crossFieldValidators")
    if not isinstance(rows, list):
        return set()
    return {
        str(r.get("id"))
        for r in rows
        if isinstance(r, dict) and r.get("id")
    }


def _validator_ids_mentioned(instruction: str, form: dict[str, Any]) -> list[str]:
    text = instruction or ""
    known = _existing_validator_ids(form)
    hits = [vid for vid in known if vid in text]
    return hits


def try_apply_cross_field_validators_edit(
    form: dict[str, Any],
    instruction: str,
) -> tuple[dict[str, Any], list[str]] | None:
    if not isinstance(form, dict) or not looks_like_cross_field_validator_prompt(
        instruction
    ):
        return None

    updated = copy.deepcopy(form)
    warnings: list[str] = []

    if looks_like_remove_cross_field_validators(instruction):
        rows = updated.get("crossFieldValidators")
        if not isinstance(rows, list) or not rows:
            updated.pop("crossFieldValidators", None)
            warnings.append("No crossFieldValidators were on the form (nothing to remove).")
            return updated, warnings
        specific = _validator_ids_mentioned(instruction, form)
        if specific:
            updated["crossFieldValidators"] = [
                r
                for r in rows
                if not (isinstance(r, dict) and str(r.get("id")) in specific)
            ]
            if not updated["crossFieldValidators"]:
                updated.pop("crossFieldValidators", None)
            warnings.append(
                f"Removed cross-field validator(s): {', '.join(specific)}."
            )
        else:
            updated.pop("crossFieldValidators", None)
            warnings.append(
                "Removed all crossFieldValidators from the form root "
                "(field visibleWhen / dependsOn / autofillWhen unchanged)."
            )
        return updated, warnings

    if not looks_like_add_cross_field_validators(instruction):
        return None

    new_rules = extract_cross_field_rules_from_instruction(
        instruction,
        used_ids=_existing_validator_ids(form),
    )
    if not new_rules:
        return None

    index = build_index(form)
    field_ids = index.all_field_ids()
    for rule in new_rules:
        refs = re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", rule["expression"])
        skip = {
            "AND",
            "OR",
            "NOT",
            "true",
            "false",
            "today",
            "yearOf",
            "currentYear",
        }
        missing = [r for r in refs if r not in skip and r not in field_ids]
        if missing:
            unique = sorted(set(missing))[:8]
            warnings.append(
                f"Rule '{rule['id']}' references field id(s) not on the form: "
                f"{', '.join(unique)}."
            )

    rows = updated.get("crossFieldValidators")
    if not isinstance(rows, list):
        rows = []
        updated["crossFieldValidators"] = rows
    by_id = {
        str(r.get("id")): r for r in rows if isinstance(r, dict) and r.get("id")
    }
    added: list[str] = []
    for rule in new_rules:
        rid = rule["id"]
        if rid in by_id:
            by_id[rid] = {**by_id[rid], **rule}
            added.append(f"{rid} (updated)")
        else:
            rows.append(rule)
            by_id[rid] = rule
            added.append(rid)
    updated["crossFieldValidators"] = list(by_id.values())
    warnings.insert(
        0,
        f"Added cross-field validator(s) on the form root: {', '.join(added)}.",
    )
    return updated, warnings