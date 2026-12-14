"""Applicant name + gender/age/DOB pack (0 LLM)."""

from __future__ import annotations

import asyncio

from app.orchestration.generate_flow import GenerateStatus, run_generate_flow


class _Boom(Exception):
    """Raised if the LLM is invoked."""


class _NoLLM:
    async def generate(self, *_a, **_k):
        raise _Boom("LLM should not run for name+demographic pack")


def test_name_plus_demographic_pack_order_and_dob_field():
    prompt = (
        "create a section with the applicant name english and punjabi and "
        "create one more new section in that take gender dropdown , age feild "
        "and date of birth feild"
    )
    res = asyncio.run(run_generate_flow(prompt, _NoLLM()))
    assert res.status is GenerateStatus.PROPOSAL, res.errors
    ids = [s["id"] for s in res.form["sections"]]
    assert ids == ["applicant_name_section", "demographic_details_section"]
    demo = res.form["sections"][1]
    by_id = {f["id"]: f for f in demo["fields"]}
    assert by_id["date_of_birth"]["type"] == "date"
    assert by_id["age"]["formula"] == "calculateAge(date_of_birth)"
    assert by_id["gender"]["type"] == "select"