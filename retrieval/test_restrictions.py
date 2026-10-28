"""지급 제한 판단·기존 Answer 호환성. 모든 검색은 BM25, 모든 LLM은 가짜."""
import json
import unittest
from datetime import date
from unittest.mock import patch

from retrieval import pipeline as P
from retrieval import search as S
from retrieval.restrictions import RestrictionReport, judge_restrictions, search_restrictions
from rules.calc import calculate
from schemas import Answer, AnswerDraft, CalcResult, Chunk, ExperimentConfig, GoldItem, read_jsonl

CONFIG = ExperimentConfig(config_id="restriction_test", title="제한 판단 테스트", retrieval="bm25",
    index_layers=["policy", "fss_standard", "fss_case", "notice"],
    version_filter=True, date_filter=True, aliases=True, calc="rule_table")


class RestrictionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gold = {g.item_id: g for g in read_jsonl(P.ROOT / "eval/gold/gold_team_v0.jsonl", GoldItem)}
        cls.chunks = P.load_chunks()

    def calculation(self, key):
        ui = self.gold[key].input
        ci = P.build_calc_input(ui, P.select_version(ui.certificate, P.load_versions()), P.load_versions())
        return ui, ci, calculate(ci, P.load_rules())

    def report(self, key):
        ui, ci, calc = self.calculation(key)
        terms = [t for it in ui.visit.all_items() for t in P.treatment_terms(it.treatment, ci.generation)]
        return P._restriction_context(ui, calc, CONFIG, ci.doc_id, ci.generation,
                                      {c.chunk_id: c for c in self.chunks}, terms)

    def test_detected_public_limits_and_exceptions(self):
        for key, count in (("Q09", 1), ("Q22", 2)):
            with self.subTest(key=key):
                r = self.report(key)
                limits = [f for f in r.findings if f.kind == "public_limit"]
                self.assertEqual(r.status, "confirmed")
                self.assertEqual(len(limits), count)
                for f in limits:
                    self.assertEqual(f.status, "confirmed")
                    self.assertGreater(f.compared_facts["total_count"], f.compared_facts["count_limit"])
                    self.assertTrue(f.evidence)
                    self.assertTrue(f.exceptions)
                    self.assertEqual(f.exception_status, "needs_info")
                    self.assertIn("generation", f.conditions)
                self.assertIn("최종 지급 결정은 달라요", r.disclaimer)

    def test_improvement_and_government_exception_need_information(self):
        r = self.report("Q08")
        self.assertEqual(r.status, "needs_info")
        self.assertTrue(any(f.kind == "improvement" for f in r.findings))
        r = self.report("Q24")
        self.assertEqual(r.status, "needs_info")
        f = next(f for f in r.findings if f.kind == "public_limit")
        self.assertEqual(f.status, "needs_info")
        self.assertTrue(any("예외적으로" in e.quote for e in f.exceptions))

    def test_old_policy_version_keeps_improvement_condition(self):
        r = self.report("Q22")
        f = next(f for f in r.findings if f.kind == "improvement")
        self.assertTrue(all(e.doc_id == self.gold["Q22"].expected.doc_id for e in f.evidence))

    def test_excluded_is_policy_not_public_limit(self):
        for key in ("Q13", "Q14", "Q17", "Q20"):
            with self.subTest(key=key):
                r = self.report(key)
                self.assertEqual(r.status, "excluded")
                f = next(f for f in r.findings if f.status == "excluded")
                self.assertTrue(all(e.layer == "policy" for e in f.evidence))

    def test_government_classification_is_not_policy_exclusion(self):
        for key in ("Q15", "Q23"):
            r = self.report(key)
            self.assertEqual(r.status, "needs_info")
            f = next(f for f in r.findings if f.kind == "treatment_purpose")
            self.assertTrue(all(e.layer == "notice" for e in f.evidence))
            self.assertTrue(any("개인적 필요" in e.quote for e in f.evidence))

    def test_manual_therapy_official_decision_not_background(self):
        r = self.report("Q07")
        f = next(f for f in r.findings if f.kind == "clinical_condition")
        self.assertIn("객관적인 검사결과", f.evidence[0].quote)
        self.assertNotIn("분쟁의 배경", f.evidence[0].article)
        self.assertEqual(f.status, "needs_info")

    def test_same_session_limit(self):
        r = self.report("Q11")
        self.assertTrue(any(f.kind == "public_session_limit" and f.status == "confirmed" for f in r.findings))

    def test_existing_weekly_warning_is_grounded_in_source_and_history(self):
        ui, ci, _ = self.calculation("Q09")
        ui = ui.model_copy(update={"history": [ui.history[0].model_copy(update={"date": date(2026, 9, 18)})]})
        ci = ci.model_copy(update={"history": ui.history})
        calc = calculate(ci, P.load_rules())
        self.assertIn("FSS_ESWT_WEEKLY", calc.warnings)
        ch = next(c for c in self.chunks if c.chunk_id == "FSS_ESWT_2607-p001-06")
        r = judge_restrictions(ui, calc, [ch], P.load_rules(), ci.doc_id, ci.generation)
        f = next(f for f in r.findings if f.kind == "public_weekly_limit")
        self.assertEqual(f.status, "confirmed")
        self.assertIn("가정", f.compared_facts["week_definition"])

    def test_application_warning_does_not_confirm_violation(self):
        for key in ("Q05", "Q06", "Q12", "Q19", "Q26", "Q27"):
            with self.subTest(key=key):
                r = self.report(key)
                self.assertFalse(any(f.status in ("confirmed", "excluded") for f in r.findings))

    def monthly(self, value=2, **updates):
        label = P.TREATMENT_LABELS["eswt"].split(" (")[0]
        return Chunk(chunk_id="new-monthly", doc_id="FSS_NEW", layer="fss_standard", page_pdf=3,
            article="치료횟수", text=f"{label}는 매월 {value}회 이내에서 인정합니다.",
            effective_from=date(2026, 1, 1), **updates)

    def test_unregistered_limit_found_and_compared_without_rule_numbers(self):
        ui, ci, calc = self.calculation("Q09")
        for value in (1, 2, 3):
            ch = self.monthly(value)
            found = search_restrictions([ch], ui, ci.doc_id, ["체외충격파"], allowed_layers=["fss_standard"])
            self.assertEqual(found, [ch])
            # 9월 이력 두 번 + 이번 한 번. 실제 calc.counters에는 없는 월간 기준이다.
            hist = [h.model_copy(update={"date": date(2026, 9, day)}) for h, day in zip(ui.history, (1, 8))]
            synthetic = ui.model_copy(update={"history": hist})
            r = judge_restrictions(synthetic, calc, found, [], ci.doc_id, ci.generation)
            self.assertEqual(r.status, "confirmed" if value < 3 else "not_found")
            if value < 3:
                self.assertEqual(r.findings[0].compared_facts["monthly_count"], 3)
                self.assertEqual(r.findings[0].rule_ids, [])

    def test_unregistered_limit_missing_history_or_exception_not_assumed(self):
        ui, ci, calc = self.calculation("Q09")
        for text, missing in ((self.monthly().text, True), (self.monthly().text + " 다만 질환에 따라 달라집니다.", False)):
            ch = self.monthly().model_copy(update={"text": text})
            u = ui.model_copy(update={"history": None}) if missing else ui
            r = judge_restrictions(u, calc, [ch], [], ci.doc_id, ci.generation)
            self.assertEqual(r.status, "needs_info")

    def test_retrieved_party_claim_is_not_a_standard(self):
        ui, ci, calc = self.calculation("Q09")
        ch = self.monthly().model_copy(update={"layer": "fss_case", "article": "보험회사 주장"})
        r = judge_restrictions(ui, calc, [ch], [], ci.doc_id, ci.generation)
        self.assertEqual(r.status, "not_found")

    def test_future_expired_unknown_date_wrong_version_are_not_judged(self):
        ui, ci, calc = self.calculation("Q09")
        ch = self.monthly()
        for chunk, u in (
            (ch.model_copy(update={"effective_from": date(2027, 1, 1)}), ui),
            (ch.model_copy(update={"effective_to": date(2026, 2, 1)}), ui),
            (ch, ui.model_copy(update={"visit": ui.visit.model_copy(update={"visit_date": None})})),
            (ch.model_copy(update={"layer": "policy", "doc_id": "OTHER", "generation": 5}), ui),
        ):
            r = judge_restrictions(u, calc, [chunk], [], ci.doc_id, ci.generation)
            self.assertEqual(r.status, "not_found")

    def test_fabricated_counter_without_source_never_confirms(self):
        ui, ci, calc = self.calculation("Q09")
        r = judge_restrictions(ui, calc, [], P.load_rules(), ci.doc_id, ci.generation)
        self.assertEqual(r.status, "not_found")
        self.assertIn("보장한다는 뜻은 아니에요", r.disclaimer)

    def test_unparsed_condition_is_information_needed_not_exclusion(self):
        ui, ci, calc = self.calculation("Q09")
        label = P.TREATMENT_LABELS["eswt"].split(" (")[0]
        ch = self.monthly().model_copy(update={"text": f"{label}는 치료 목적이 확인된 경우에 한하여 인정합니다."})
        r = judge_restrictions(ui, calc, [ch], [], ci.doc_id, ci.generation)
        self.assertEqual(r.status, "needs_info")
        self.assertEqual(r.findings[0].kind, "document_condition")

    def test_monthly_transition_and_same_day_history_need_information(self):
        ui, ci, calc = self.calculation("Q09")
        ch = self.monthly().model_copy(update={"effective_from": date(2026, 9, 10)})
        r = judge_restrictions(ui, calc, [ch], [], ci.doc_id, ci.generation)
        self.assertEqual(r.status, "needs_info")
        hist = [ui.history[0].model_copy(update={"date": ui.visit.visit_date})]
        r = judge_restrictions(ui.model_copy(update={"history": hist}), calc,
                               [self.monthly()], [], ci.doc_id, ci.generation)
        self.assertEqual(r.status, "needs_info")

    def test_draft_rule_cannot_confirm_a_counter(self):
        ui, ci, calc = self.calculation("Q09")
        ch = next(c for c in self.chunks if c.chunk_id == "FSS_ESWT_2607-p001-06")
        rules = [r.model_copy(update={"status": "draft"}) for r in P.load_rules()]
        r = judge_restrictions(ui, calc, [ch], rules, ci.doc_id, ci.generation)
        self.assertFalse(any(f.status == "confirmed" for f in r.findings))

    def test_additional_citations_have_real_source_metadata(self):
        ui, ci, calc = self.calculation("Q07")
        r = self.report("Q07")
        layers = [P.AnswerLayer(layer=k, text="기존 문장") for k in ("policy_amount", "public_caution", "unknown")]
        result = P._restriction_layers(layers, r, ui)
        chunks = {c.chunk_id: c for c in self.chunks}
        self.assertTrue(any(c.chunk_id for layer in result for c in layer.citations))
        for layer in result:
            for c in layer.citations:
                ch = chunks[c.chunk_id]
                self.assertEqual((c.doc_id, c.page_pdf, c.page_printed), (ch.doc_id, ch.page_pdf, ch.page_printed))
                self.assertEqual(layer.layer == "policy_amount", ch.layer == "policy")
                if c.quote:
                    self.assertIn(c.quote, ch.text)

    def test_generation_specific_public_source_filtered(self):
        ui, ci, calc = self.calculation("Q09")
        wrong = self.monthly().model_copy(update={"doc_id": "FSC_GEN5_QA_2605"})
        with patch.object(P, "load_rules", return_value=[]):
            r = P._restriction_context(ui, calc, CONFIG, ci.doc_id, ci.generation, {wrong.chunk_id: wrong}, ["체외충격파"])
        self.assertFalse(r.searched_sources)

    def layers(self, calc, ui, public="기존 공개 기준 설명"):
        return [P.AnswerLayer(layer="policy_amount", text=P.amount_text(calc, ui)),
                P.AnswerLayer(layer="public_caution", text=public),
                P.AnswerLayer(layer="unknown", text=P.INSURER_REVIEW)]

    def test_confirmed_explanation_precedes_amount_layer_and_has_sources(self):
        for key in ("Q09", "Q22", "Q11"):
            ui, ci, calc = self.calculation(key)
            r = self.report(key)
            layers = P._restriction_layers(self.layers(calc, ui), r, ui, calc)
            self.assertEqual(layers[0].layer, "public_caution")
            self.assertTrue(layers[0].text.startswith("기준 미충족 확인"))
            self.assertIn(r.disclaimer, layers[0].text)
            self.assertIn(str(ui.visit.visit_date), layers[0].text)
            self.assertIn("시행", layers[0].text)
            self.assertIn("근거", layers[0].text)
            self.assertTrue(layers[0].citations)
            if calc.amount_krw is not None:
                self.assertIn(f"{calc.amount_krw:,}원", next(l for l in layers if l.layer == "policy_amount").text)

    def test_excluded_is_explicit_and_first(self):
        ui, ci, calc = self.calculation("Q17")
        layers = P._restriction_layers(self.layers(calc, ui), self.report("Q17"), ui, calc)
        self.assertEqual(layers[0].layer, "policy_amount")
        self.assertTrue(layers[0].text.startswith("약관상 보상 제외:"))
        self.assertEqual(layers[0].text.count(P.REASON_INFO[calc.reason][1]), 1)

    def test_needs_info_asks_specific_questions_and_never_changes_to_confirmed(self):
        for key, question in (("Q08", P.ASK_TEMPLATES["ASK_IMPROVEMENT"]),
                              ("Q24", P.ASK_TEMPLATES["ASK_BILLING_CATEGORY"]),
                              ("Q15", "이번 치료는 질환 치료 목적인가요"),
                              ("Q07", "객관적 검사 결과를 확인받았나요?")):
            ui, ci, calc = self.calculation(key)
            r = self.report(key)
            layers = P._restriction_layers(self.layers(calc, ui), r, ui, calc)
            text = "\n".join(l.text for l in layers)
            self.assertIn("추가 확인 필요", text)
            self.assertNotIn("기준 미충족 확인", text)
            self.assertEqual(text.count(question), 1)
            if key == "Q24":
                self.assertIn("예외 조건에 해당한다고 병원에서 확인받았나요?", text)

    def test_not_found_is_exactly_unchanged(self):
        ui, ci, calc = self.calculation("Q01")
        layers = self.layers(calc, ui)
        self.assertIs(P._restriction_layers(layers, RestrictionReport(), ui, calc), layers)

    def test_restatement_dedup_retains_exceptions_negations_and_other_periods(self):
        r = self.report("Q22")
        duplicate = "이번 치료는 금감원 기준에 따라 연간 12회를 초과하였고, 부위당 6회도 초과하였습니다."
        self.assertTrue(P._restriction_restatement(duplicate, r.findings))
        for other in (duplicate + " 다만 예외가 있을 수 있어요.",
                      "이번 치료는 금감원 기준의 주 6회를 초과하였어요.",
                      "이번 치료는 금감원 기준의 연간 12회를 초과하지 않았어요.",
                      duplicate + " 치료 목적 확인도 필요해요."):
            self.assertFalse(P._restriction_restatement(other, r.findings))

    def test_render_once_and_remove_old_repeated_caution(self):
        ui, ci, calc = self.calculation("Q22")
        r = self.report("Q22")
        duplicate = "이번 치료는 금감원 기준에 따라 연간 12회를 초과하였고, 부위당 6회도 초과하였습니다."
        layers = self.layers(calc, ui, P.public_warning_text(calc) + "\n" + duplicate)
        out = P._restriction_layers(layers, r, ui, calc)
        text = "\n".join(l.text for l in out)
        self.assertNotIn(duplicate, text)
        for f in r.findings:
            self.assertEqual(text.count(f.explanation), 1)
        self.assertEqual(P._restriction_layers(out, r, ui, calc), out)
        for e in {e.chunk_id: e for f in r.findings for e in f.exceptions}.values():
            self.assertEqual(text.count(e.quote), 1)

    def test_all_gold_answers_keep_amount_status_and_no_extra_llm_calls(self):
        def fake_draft(*args):
            return AnswerDraft(layers=[], amount_status="needs_input", amount_krw=None), P.Usage()
        with patch.object(P, "_call_llm", side_effect=fake_draft) as llm, \
             patch.object(P, "_call_verifier", side_effect=AssertionError("추가 검증 호출")), \
             patch.object(P, "_restriction_context", wraps=P._restriction_context) as context, \
             patch.object(P, "search", wraps=S.search) as search, \
             patch.object(S, "vector_search", side_effect=AssertionError("유료 검색 금지")):
            for key, g in self.gold.items():
                with self.subTest(key=key):
                    result = P.answer_with_restrictions(g.input, CONFIG)
                    a = result.answer
                    self.assertIsInstance(a, Answer)
                    self.assertEqual(Answer.model_validate(a.model_dump()), a)
                    self.assertEqual((a.shown_status, a.shown_amount_krw),
                                     (g.expected.amount_status, g.expected.amount_krw))
                    json.dumps(result.restrictions.to_dict(), ensure_ascii=False)
                    if key == "Q07":
                        self.assertIn("객관적인 검사결과", next(l for l in a.layers if l.layer == "public_caution").text)
                    if key in ("Q15", "Q23"):
                        self.assertIn("정부 안내", a.layers[0].text)
                    text = "\n".join(l.text for l in a.layers)
                    for f in result.restrictions.findings:
                        if f.status != "excluded":
                            self.assertEqual(text.count(f.explanation), 1)
            self.assertEqual(llm.call_count, 26)
            self.assertEqual(context.call_count, 26)
            self.assertEqual(search.call_count, 52)


if __name__ == "__main__":
    unittest.main()
