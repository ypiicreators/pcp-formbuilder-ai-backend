from app.core.caption_conditions import apply_caption_conditions
from app.core.doc_spec_parser import ParsedFieldSpec, SpecField, SpecSection, spec_from_object
from app.core.spec_skeleton import build_spec_skeleton

CAPTIONS = """
Screenshot 3: Payment Mode dropdown
Screenshot 3.1: If the selected payment mode is Challan, three additional fields should be displayed: Challan No., Challan Date, and Bank Name.
Screenshot 3.2: If the selected payment mode is Stamps, an additional field should be displayed: Stamps Number.
Screenshot 3.3: If the selected payment mode is Bank Draft, three additional fields should be displayed: Draft No., Draft Date, and Bank Name.
Screenshot 3.4: If the selected payment mode is Cheque, two additional fields should be displayed: Cheque No. & Cheque Date.
"""


def test_affidavit_captions_attach_payment_mode_rules():
    parsed = ParsedFieldSpec(
        sections=[
            SpecSection(
                number=1,
                title="Payment Details",
                fields=[
                    SpecField(name="Payment Mode", field_type="select"),
                    SpecField(name="Challan No.", field_type="text"),
                    SpecField(name="Challan Date", field_type="date"),
                    SpecField(name="Bank name", field_type="select"),
                    SpecField(name="Stamps Number", field_type="text"),
                    SpecField(name="Draft No.", field_type="text"),
                    SpecField(name="Draft Date", field_type="date"),
                    SpecField(name="Cheque No.", field_type="text"),
                    SpecField(name="Cheque Date", field_type="date"),
                ],
            )
        ]
    )
    out = apply_caption_conditions(parsed, CAPTIONS)
    assert out is not None
    by_name = {f.name: f.dependency for f in out.sections[0].fields}
    assert "Payment Mode is Challan" in by_name["Challan No."]
    assert "Payment Mode is Challan" in by_name["Challan Date"]
    assert "Payment Mode is Challan" in by_name["Bank name"]
    assert "Bank Draft" in by_name["Bank name"]
    assert "Stamps" in by_name["Stamps Number"]
    assert "Cheque" in by_name["Cheque No."]
    assert "Cheque" in by_name["Cheque Date"]
    assert by_name["Payment Mode"] == ""


def test_transcript_pipe_conditions():
    parsed = ParsedFieldSpec(
        sections=[
            SpecSection(
                number=1,
                title="Pay",
                fields=[
                    SpecField(name="Payment Mode", field_type="select"),
                    SpecField(name="Challan No.", field_type="text"),
                ],
            )
        ]
    )
    text = "Challan No. | visible when Payment Mode is Challan"
    out = apply_caption_conditions(parsed, text)
    assert "Challan" in out.sections[0].fields[1].dependency


def test_spec_tuple_keeps_dependency_and_skeleton_manifest():
    parsed = spec_from_object(
        {
            "sections": [
                {
                    "title": "Payment Details",
                    "fields": [
                        ["Payment Mode", "select", ""],
                        ["Challan No.", "text", "Visible when Payment Mode is Challan"],
                    ],
                }
            ]
        }
    )
    assert parsed is not None
    assert parsed.sections[0].fields[1].dependency.startswith("Visible when")
    _, manifest, _ = build_spec_skeleton(parsed.sections)
    assert any("Challan" in row["dependency"] for row in manifest)
    assert any(row["fieldId"] == "challan_no" for row in manifest)
