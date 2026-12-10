from datetime import date

from django.test import SimpleTestCase

from .tax import compare_regimes, compute_tax, filing_timeline, recommend_itr_form


def profile(**kw):
    base = dict(age=30, resident=True, property_self_occupied=True)
    base.update(kw)
    return base


class NewRegimeTests(SimpleTestCase):
    def test_zero_tax_up_to_12_75_lakh_salary(self):
        r = compute_tax(profile(salary_gross=1_275_000), "new")
        self.assertEqual(r["total_income"], 1_200_000)
        self.assertEqual(r["tax_on_slab_income"], 60_000)
        self.assertEqual(r["rebate_87a"], 60_000)
        self.assertEqual(r["total_tax"], 0)

    def test_marginal_relief_just_above_12_lakh(self):
        r = compute_tax(profile(salary_gross=1_285_000), "new")  # total income 12,10,000
        self.assertEqual(r["total_tax"], 10_400)  # tax limited to 10,000 + 4% cess

    def test_16_lakh(self):
        r = compute_tax(profile(salary_gross=1_675_000), "new")
        self.assertEqual(r["total_tax"], 124_800)

    def test_old_deductions_ignored(self):
        r = compute_tax(profile(salary_gross=1_675_000, deduction_80c=150_000), "new")
        self.assertEqual(r["total_tax"], 124_800)
        self.assertTrue(any("not allowed in the new regime" in n for n in r["notes"]))

    def test_surcharge_above_50_lakh_with_marginal_relief(self):
        r = compute_tax(profile(salary_gross=5_085_000), "new")  # total income 50,10,000
        base_at_50l = compute_tax(profile(salary_gross=5_075_000), "new")["total_tax"] / 1.04
        self.assertLessEqual(r["total_tax"], round((base_at_50l + 10_000) * 1.04) + 1)


class OldRegimeTests(SimpleTestCase):
    def test_salary_with_80c(self):
        r = compute_tax(profile(salary_gross=1_050_000, deduction_80c=150_000), "old")
        self.assertEqual(r["total_income"], 850_000)
        self.assertEqual(r["total_tax"], 85_800)

    def test_80c_capped(self):
        r = compute_tax(profile(salary_gross=1_050_000, deduction_80c=250_000), "old")
        self.assertEqual(r["total_income"], 850_000)

    def test_rebate_at_5_lakh(self):
        r = compute_tax(profile(salary_gross=550_000), "old")
        self.assertEqual(r["total_tax"], 0)

    def test_senior_citizen_exemption(self):
        r = compute_tax(profile(age=65, salary_gross=0, other_income=600_000), "old")
        self.assertEqual(r["tax_on_slab_income"], 30_000)  # 10,000 (3-5L) + 20,000 (5-6L)


class CapitalGainsTests(SimpleTestCase):
    def test_ltcg_exemption_and_rate(self):
        r = compute_tax(profile(salary_gross=1_675_000, ltcg_112a=325_000), "new")
        self.assertEqual(r["tax_on_capital_gains"], 25_000)  # 12.5% of 2,00,000

    def test_unused_exemption_against_stcg(self):
        r = compute_tax(profile(stcg_111a=300_000), "new")
        self.assertEqual(r["tax_on_capital_gains"], 0)  # covered by the 4L basic exemption


class CompareAndFormTests(SimpleTestCase):
    def test_compare_picks_cheaper(self):
        c = compare_regimes(profile(salary_gross=1_500_000, hra_exemption=300_000, deduction_80c=150_000,
                                    deduction_80d=50_000, home_loan_interest=200_000, deduction_80ccd_1b=50_000))
        self.assertEqual(c["recommended_regime"], "old")

    def test_forms(self):
        f = dict(resident=True, total_income=1_000_000, has_business_income=False, presumptive_taxation=False,
                 house_properties=1, stcg_111a=0, ltcg_112a=0, other_capital_gains=False,
                 foreign_assets_or_income=False, director_or_unlisted_shares=False, agricultural_income=0)
        self.assertEqual(recommend_itr_form(**f)["form"], "ITR-1 (Sahaj)")
        self.assertEqual(recommend_itr_form(**{**f, "stcg_111a": 10}).get("form"), "ITR-2")
        self.assertEqual(recommend_itr_form(**{**f, "has_business_income": True, "presumptive_taxation": True})["form"], "ITR-4 (Sugam)")
        self.assertEqual(recommend_itr_form(**{**f, "has_business_income": True})["form"], "ITR-3")


class TimelineTests(SimpleTestCase):
    def test_belated(self):
        t = filing_timeline(900_000, 20_000, False, as_of=date(2026, 12, 10))
        self.assertEqual(t["status"], "belated_window_open")
        self.assertEqual(t["days_left"], 21)
        self.assertEqual(t["months_late"], 5)
        self.assertEqual(t["interest_234a"], 1_000)
        self.assertEqual(t["late_fee_234f"], 5_000)

    def test_small_income_fee(self):
        self.assertEqual(filing_timeline(400_000, 0, False, as_of=date(2026, 9, 1))["late_fee_234f"], 1_000)


# ---------------------------------------------------------------- documents, MCP, evals

import json  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

from django.test import override_settings  # noqa: E402

from . import documents, evals  # noqa: E402
from .management.commands.make_sample_docs import AIS, FORM16, build_pdf, write_samples  # noqa: E402


class _TempStore(SimpleTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(documents, "STORE", Path(self._tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)


def _fake_client(args: dict):
    """An object shaped like openai.OpenAI that returns one forced function call."""
    call = SimpleNamespace(function=SimpleNamespace(arguments=json.dumps(args)))
    resp = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))],
                           usage=SimpleNamespace(prompt_tokens=900, completion_tokens=100, prompt_tokens_details=None))
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: resp)))


class DocumentTests(_TempStore):
    def test_form16_rules(self):
        doc = documents.process_pdf(build_pdf(FORM16), "f16.pdf")
        f = {k: v["value"] for k, v in doc["fields"].items()}
        self.assertEqual(doc["doc_type"], "form16")
        self.assertEqual(doc["assessment_year"], "2026-27")
        # 80C takes the deductible column (1,50,000), not the gross (1,82,000)
        self.assertEqual(f, {"salary_gross": 1675000, "hra_exemption": 240000, "deduction_80c": 150000,
                             "deduction_80d": 25000, "deduction_80ccd_1b": 50000, "tds_paid": 124800})
        self.assertNotIn("ABCDE1234F", doc["text"])  # PAN masked before storage

    def test_ais_rules(self):
        f = {k: v["value"] for k, v in documents.process_pdf(build_pdf(AIS), "ais.pdf")["fields"].items()}
        self.assertEqual(f["other_income"], 12450 + 48000 + 6500)
        self.assertEqual((f["stcg_111a"], f["ltcg_112a"]), (85000, 210000))

    def test_ai_conflict_is_flagged(self):
        client = _fake_client({"doc_type": "form16", "fields": {"salary_gross": 1675000, "deduction_80c": 182000,
                                                                 "deduction_80ccd_2": 30000}})
        doc = documents.process_pdf(build_pdf(FORM16), "f16.pdf", client=client, model="m",
                                    price={"input": 1, "output": 1, "cache_read": 1, "cache_write": 1})
        self.assertEqual(doc["fields"]["salary_gross"]["status"], "agree")
        self.assertEqual(doc["fields"]["deduction_80c"]["status"], "conflict")
        self.assertEqual(doc["fields"]["deduction_80c"]["value"], 150000)  # rule value kept
        self.assertEqual(doc["fields"]["deduction_80ccd_2"]["status"], "ai_only")
        self.assertEqual(sorted(doc["needs_review"]), ["deduction_80c", "deduction_80ccd_2"])
        self.assertGreater(doc["cost_usd"], 0)
        summary = documents.summary_for_agent(documents.load(doc["document_id"]))
        self.assertIn("deduction_80c", summary["needs_review"])

    def test_ai_failure_falls_back_to_rules(self):
        bad = _fake_client({"fields": {"salary_gross": "lots"}})
        doc = documents.process_pdf(build_pdf(FORM16), "f16.pdf", client=bad, model="m")
        self.assertEqual(doc["parser"], "rules (AI failed)")
        self.assertEqual(doc["fields"]["salary_gross"]["value"], 1675000)

    def test_locked_and_invalid(self):
        with tempfile.TemporaryDirectory() as d:
            locked = (Path(write_samples(Path(d))[2])).read_bytes()
        with self.assertRaisesMessage(documents.DocumentError, "password"):
            documents.process_pdf(locked, "x.pdf")
        doc = documents.process_pdf(locked, "x.pdf", password="abcde1234f01011990")
        self.assertEqual(doc["fields"]["tds_paid"]["value"], 124800)
        with self.assertRaisesMessage(documents.DocumentError, "not a PDF"):
            documents.process_pdf(b"hello", "x.pdf")
        with self.assertRaises(documents.DocumentError):
            documents.load("../../etc/passwd")

    def test_get_document_fields_tool(self):
        from .tools import ToolInputError, run_tool
        doc = documents.process_pdf(build_pdf(FORM16), "f16.pdf")
        out = run_tool("get_document_fields", {"document_id": doc["document_id"]})
        self.assertEqual(out["fields"]["salary_gross"], 1675000)
        with self.assertRaises(ToolInputError):
            run_tool("get_document_fields", {"document_id": "doc_0000000000000000"})

    @override_settings(ALLOWED_HOSTS=["localhost"])
    def test_upload_view_rules_only(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import Client

        from . import agent
        with mock.patch.object(agent, "_get_client", side_effect=agent.ConfigError("no model")):
            c = Client(HTTP_HOST="localhost")
            r = c.post("/api/documents", {"file": SimpleUploadedFile("f16.pdf", build_pdf(FORM16), "application/pdf")})
            self.assertEqual(r.status_code, 200, r.content)
            body = r.json()
            self.assertNotIn("text", body)
            self.assertEqual(body["parser"], "rules")
            self.assertEqual(c.get(f"/api/documents/{body['document_id']}").status_code, 200)
            r = c.post("/api/documents", {"file": SimpleUploadedFile("x.pdf", b"nope", "application/pdf")})
            self.assertEqual(r.status_code, 400)


class MCPServerTests(SimpleTestCase):
    def test_list_and_call_in_process(self):
        import anyio
        from mcp import Client

        from .mcp_server import build_server

        async def go():
            async with Client(build_server()) as c:
                names = [t.name for t in (await c.list_tools()).tools]
                ok = await c.call_tool("filing_timeline", {"total_income": 800000, "unpaid_tax": 0, "audit_case": False})
                bad = await c.call_tool("filing_timeline", {"total_income": 800000})
                return names, ok, bad

        names, ok, bad = anyio.run(go)
        self.assertEqual(names, ["compare_regimes", "recommend_itr_form", "filing_timeline", "get_document_fields"])
        self.assertFalse(ok.is_error)
        self.assertEqual(ok.structured_content["assessment_year"], "2026-27")
        self.assertTrue(bad.is_error)
        self.assertIn("missing", bad.structured_content["error"])


class EvalGradingTests(SimpleTestCase):
    def test_numbers_in(self):
        n = evals.numbers_in("Tax Rs 1,24,800 (about 1.25 lakh); fee ₹5,000 or 5k; 124800")
        self.assertTrue({124800, 125000, 5000}.issubset(n))
        self.assertTrue(evals.mentions("about Rs 1.25 lakh", 124800))
        self.assertFalse(evals.mentions("Rs 1,40,000", 124800))

    def _summary(self, calls, stop="stop"):
        return {"tool_calls": calls, "model_calls": [{}, {}], "stop_reason": stop, "text_tool_calls": 0}

    def test_grade_pass_and_fail(self):
        case = next(c for c in evals.CASES if c["id"] == "salaried_new_regime")
        args = {"profile": dict(case["reference"])}
        good = self._summary([{"name": "compare_regimes", "ok": False, "args": None},
                              {"name": "compare_regimes", "ok": True, "args": args}])
        g = evals.grade(case, good, "Pick the **new regime**: tax Rs 1,24,800.")
        self.assertTrue(g["passed"], g)
        self.assertEqual(g["broken_tool_calls"], 1)
        g = evals.grade(case, good, "Pick the old regime: tax Rs 3,12,000.")
        self.assertFalse(g["passed"])
        self.assertIn("regime", g["failed_checks"])
        g = evals.grade(case, self._summary([]), "The new regime, Rs 1,24,800.")
        self.assertEqual(g["tool_recall"], 0.0)
        self.assertFalse(g["passed"])

    def test_clarify_case(self):
        case = next(c for c in evals.CASES if c["id"] == "vague_needs_clarification")
        self.assertTrue(evals.grade(case, self._summary([]), "What is your annual salary?")["passed"])
        self.assertFalse(evals.grade(case, self._summary([]), "You owe Rs 50,000.")["passed"])

    def test_cases_reference_engine(self):
        for case in evals.CASES:
            if case.get("reference"):
                evals.tax.compare_regimes(case["reference"])  # every reference profile is valid
