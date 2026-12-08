from app.reports.logic import format_report_id, json_unchanged, normalize_work_status


def test_format_report_id_pads_sequence():
    assert format_report_id("20261208", 1) == "FAI-20261208-0001"
    assert format_report_id("20261208", 42) == "FAI-20261208-0042"


def test_json_unchanged_when_after_missing():
    assert json_unchanged({"sections": []}, None) is True


def test_json_unchanged_when_equal():
    form = {"sections": [{"id": "a", "fields": []}]}
    assert json_unchanged(form, {"sections": [{"id": "a", "fields": []}]}) is True


def test_json_changed_when_field_added():
    before = {"sections": []}
    after = {"sections": [{"id": "s1"}]}
    assert json_unchanged(before, after) is False


def test_normalize_work_status_defaults_unknown():
    assert normalize_work_status("in_progress") == "in_progress"
    assert normalize_work_status(None) == "not_done"
    assert normalize_work_status("nope") == "not_done"
