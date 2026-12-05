"""String option values are coerced before L2 so document enrich need not repair."""

from app.orchestration.generate_flow import _parse_and_validate


def test_parse_and_validate_accepts_string_select_values():
    raw = """{
      "sections": [
        {
          "id": "application_details",
          "title": {"en": "Application Details"},
          "fields": [
            {
              "id": "gender",
              "type": "select",
              "label": {"en": "Gender"},
              "options": [
                {"value": "male", "label": {"en": "Male"}},
                {"value": "female", "label": {"en": "Female"}}
              ]
            }
          ]
        }
      ]
    }"""
    outcome = _parse_and_validate(raw)
    assert outcome.ok, outcome.errors
    opts = outcome.form["sections"][0]["fields"][0]["options"]
    assert [o["value"] for o in opts] == [1, 2]
    assert [o["label"]["en"] for o in opts] == ["Male", "Female"]


def test_parse_and_validate_fills_missing_select_options_and_label():
    raw = """{
      "sections": [
        {
          "id": "s1",
          "title": {"en": "S"},
          "fields": [
            {"id": "status", "type": "select"}
          ]
        }
      ]
    }"""
    outcome = _parse_and_validate(raw)
    assert outcome.ok, outcome.errors
    field = outcome.form["sections"][0]["fields"][0]
    assert field["label"]["en"]
    assert field["options"][0]["value"] == 1
