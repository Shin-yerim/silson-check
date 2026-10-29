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

    def test_policy_exception_only_from_same_article(self):
        """F1(10/28 Q14·Q15·Q23): 같은 구역이라는 이유만으로 제6조(보험료의 계산)의 '예외로 합니다'가 약관 근거의 예외로
        붙었다. 약관 예외는 근거와 같은 조(제N조)일 때만 연결한다."""
        from retrieval.restrictions import _article_no
        for key, g in self.gold.items():
            if g.expected.amount_status == "out_of_scope":
                continue
            with self.subTest(key=key):
                for f in self.report(key).findings:
                    for x in f.exceptions:
                        if x.layer == "policy":
                            self.assertIsNotNone(_article_no(x.article), x.article)
                            self.assertIn(_article_no(x.article), {_article_no(e.article) for e in f.evidence})
                        self.assertNotIn("보험료의 계산", x.article or "")

    def test_policy_exception_same_article_kept_other_or_unnumbered_dropped(self):
        """정상 예외 보존: 같은 조의 단서는 예외로 남고, 다른 조·조 번호 없는 조각은 같은 구역이어도 잇지 않는다."""
        ui, ci, calc = self.calculation("Q14")
        base = next(c for c in self.chunks if c.chunk_id == "KB_5G_2607-p101-02")
        text = "다만, 이 조의 예외로 보상하는 경우를 정한 단서 (합성)"
        same = base.model_copy(update={"chunk_id": "KB_5G_2607-p101-91", "text": text})
        other = base.model_copy(update={"chunk_id": "KB_5G_2607-p101-92", "text": text, "article": "제6조(보험료의 계산)"})
        bare = base.model_copy(update={"chunk_id": "KB_5G_2607-p101-93", "text": text, "article": None})
        r = judge_restrictions(ui, calc, [base, same, other, bare], P.load_rules(), ci.doc_id, ci.generation)
        f = next(f for f in r.findings if f.status == "excluded")
        self.assertEqual([x.chunk_id for x in f.exceptions], ["KB_5G_2607-p101-91"])
        self.assertEqual(f.exception_status, "needs_info")

    def test_not_covered_has_no_contradicting_document_condition(self):
        """F2(10/28 Q15·Q23): 계산이 not_covered인데 '원문만으로 지급 제외를 확정하지 않았어요'가 붙었다.
        정부 안내 분류의 치료 목적 되묻기는 실제로 필요한 정보라 남는다."""
        for key, g in self.gold.items():
            if g.expected.amount_status != "not_covered":
                continue
            with self.subTest(key=key):
                kinds = [f.kind for f in self.report(key).findings]
                self.assertNotIn("document_condition", kinds)
                if g.expected.reason == "NC_PERSONAL_NONBENEFIT":
                    self.assertIn("treatment_purpose", kinds)

    def test_policy_exclusion_has_no_public_clinical_question(self):
        """10/28 Q14: 약관상 보상 제외가 확정됐는데 금감원 임상 조건('객관적 검사 결과를 확인받았나요?')을 물었다.
        그 조건은 약관 제외를 바꾸지 못한다(Q13·Q17·Q20도 같은 구조)."""
        for key in ("Q13", "Q14", "Q17", "Q20"):
            with self.subTest(key=key):
                r = self.report(key)
                self.assertEqual(r.status, "excluded")
                self.assertEqual([f.kind for f in r.findings], ["policy_exclusion"])

    def test_personal_need_classification_has_no_benefit_count_exception(self):
        """10/28 Q15·Q23: 비급여 개인적 필요 분류에 급여 인정 횟수 예외(수술·골절 시 연 24회)가 예외 근거로 붙었다.
        같은 원문의 예외는 급여 횟수 판단(Q24)에는 그대로 붙는다."""
        for key in ("Q15", "Q23"):
            with self.subTest(key=key):
                f = next(f for f in self.report(key).findings if f.kind == "treatment_purpose")
                self.assertEqual(f.exceptions, [])
                self.assertEqual(f.exception_status, "not_checked")
                self.assertEqual(f.status, "needs_info")  # 치료 목적 되묻기는 남는다
        q24 = next(f for f in self.report("Q24").findings if f.kind == "public_limit")
        self.assertIn("MOHW_MANUAL_PR_2607-p001-02", [x.chunk_id for x in q24.exceptions])

    def test_clinical_conditions_kept_unless_policy_excluded(self):
        """정상 되묻기 보존: 약관 제외·개인적 필요 분류가 아닌 상태(computed·confirmed·needs_input)의 임상 조건은 남는다.
        관리급여(Q12)에 비급여 분쟁 기준을 적용할지는 팀 결정 전이라 지금 동작(남김)을 그대로 둔다."""
        for key in ("Q07", "Q09", "Q12", "Q24", "Q27"):
            with self.subTest(key=key):
                self.assertIn("clinical_condition", [f.kind for f in self.report(key).findings])

    def test_personal_need_classification_has_no_public_clinical_question(self):
        """10/29 Q15·Q23: 정부 안내의 개인적 필요 분류로 실손 미적용(NC_PERSONAL_NONBENEFIT)인데 금감원 도수치료 기준의
        '객관적 검사 결과를 확인받았나요?'를 물었다. 치료 목적 되묻기(treatment_purpose)는 남는다."""
        for key in ("Q15", "Q23"):
            with self.subTest(key=key):
                kinds = [f.kind for f in self.report(key).findings]
                self.assertNotIn("clinical_condition", kinds)
                self.assertIn("treatment_purpose", kinds)

    def test_definition_article_is_not_document_condition(self):
        """10/29 Q12(Q07·Q08 같은 조각): 제2조 용어의 정의 표의 '…도수치료를 하는 경우에 한함'이 document_condition이 됐다.
        다른 조항의 실제 제한 문장은 남고, 보상·지급과 관계없는 '경우에 한'만으로는 만들지 않는다."""
        for key in ("Q07", "Q08", "Q12"):
            with self.subTest(key=key):
                self.assertNotIn("document_condition", [f.kind for f in self.report(key).findings])
        ui, ci, calc = self.calculation("Q07")
        base = next(c for c in self.chunks if c.chunk_id == "KB_4G_2602-p075-04")
        self.assertIn("용어의 정의", base.article)
        limit = "도수치료는 의사의 처방이 있는 경우에 한하여 보상합니다 (합성)"
        cases = (("real", "제4조(보상하지 않는 사항) (합성)", limit, True),
                 ("definition", base.article, limit, False),
                 ("keyword_only", "제4조(보상하지 않는 사항) (합성)", "의사가 도수치료를 하는 경우에 한함 (합성)", False))
        for i, (name, article, text, expected) in enumerate(cases, 1):
            with self.subTest(case=name):
                ch = base.model_copy(update={"chunk_id": f"KB_4G_2602-p075-9{i}", "article": article, "text": text})
                r = judge_restrictions(ui, calc, [ch], P.load_rules(), ci.doc_id, ci.generation)
                self.assertEqual("document_condition" in [f.kind for f in r.findings], expected)

    def test_other_statuses_keep_needed_questions(self):
        """정상 되묻기 보존: not_covered가 아닌 계산 상태의 추가 확인은 그대로다(실제 제한 문장의 document_condition은
        test_definition_article_is_not_document_condition, test_unparsed_condition_is_information_needed_not_exclusion)."""
        self.assertIn("clinical_condition", [f.kind for f in self.report("Q07").findings])    # computed
        self.assertIn("improvement", [f.kind for f in self.report("Q08").findings])           # 증상 개선
        q24 = next(f for f in self.report("Q24").findings if f.kind == "public_limit")        # needs_input
        self.assertEqual(q24.status, "needs_info")
        self.assertTrue(any("예외적으로" in e.quote for e in q24.exceptions))

    def test_rendered_not_covered_text_has_no_false_exception_or_contradiction(self):
        """화면 문구: 보상 제외·정부 분류 답에 제6조 가짜 예외와 '지급 제외를 확정하지 않았어요'가 없다."""
        def fake_draft(*args):
            return AnswerDraft(layers=[], amount_status="needs_input", amount_krw=None), P.Usage()
        with patch.object(P, "_call_llm", side_effect=fake_draft), \
             patch.object(P, "_call_verifier", side_effect=AssertionError("추가 검증 호출")), \
             patch.object(S, "vector_search", side_effect=AssertionError("유료 검색 금지")):
            for key in ("Q14", "Q15", "Q17", "Q23"):
                with self.subTest(key=key):
                    a = P.answer(self.gold[key].input, CONFIG)
                    text = "\n".join(l.text for l in a.layers)
                    self.assertNotIn("보험료의 계산", text)
                    self.assertNotIn("원문만으로 지급 제외를 확정하지 않았어요", text)
                    self.assertNotIn("위 예외 조건에 해당한다고", text)
                    self.assertEqual(a.shown_status, "not_covered")
                    self.assertNotIn("객관적 검사 결과를 확인받았나요", text)  # 약관 제외·개인적 필요 분류(10/29 Q15·Q23)
                    if key in ("Q15", "Q23"):
                        self.assertIn("치료 목적인가요", text)
            a = P.answer(self.gold["Q07"].input, CONFIG)  # computed: 임상 조건 확인은 유지, 정의 표는 제한이 아님(10/29)
            text = "\n".join(l.text for l in a.layers)
            self.assertIn("객관적 검사 결과를 확인받았나요", text)
            self.assertNotIn("원문만으로 지급 제외를 확정하지 않았어요", text)
            self.assertNotIn("제2조(용어의 정의)", text)
            text = "\n".join(l.text for l in P.answer(self.gold["Q24"].input, CONFIG).layers)  # 급여 횟수 예외 유지
            self.assertIn("위 예외 조건에 해당한다고", text)
            self.assertIn("객관적 검사 결과를 확인받았나요", text)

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
            # 되묻기 칸(ask_back_text)이 묻는 코드 문장은 본문에 다시 쓰지 않는다: 둘을 합쳐 정확히 한 번(10/29 Q05)
            asked = P.ask_back_text(calc.ask_back) or ""
            self.assertEqual(text.count(question) + asked.count(question), 1)
            if key == "Q24":
                self.assertIn("예외 조건에 해당한다고 병원에서 확인받았나요?", text)

    def test_personal_need_source_shows_only_related_sentences(self):
        """10/29 Q23(Q15 같은 근거): 개인적 필요 분류의 '공식 근거 원문'에 보도자료 조각 전체가 나와 급여 인정 횟수 예외
        (수술·골절 시 연 24회)와 가격·평가 계획 문장이 섞였다. '개인적 필요'가 든 문장만 원문 그대로 보여 준다."""
        chunks = {c.chunk_id: c for c in self.chunks}
        for key in ("Q15", "Q23"):
            with self.subTest(key=key):
                ui, ci, calc = self.calculation(key)
                r = self.report(key)
                text = "\n".join(l.text for l in P._restriction_layers(self.layers(calc, ui), r, ui, calc))
                f = next(f for f in r.findings if f.kind == "treatment_purpose")
                quotes = [line.removeprefix("공식 근거 원문: ") for line in text.splitlines()
                          if line.startswith("공식 근거 원문: ")]
                self.assertEqual(len(quotes), len(f.evidence))
                for q in quotes:
                    self.assertIn("개인적 필요", q)
                    self.assertTrue(any(q in chunks[e.chunk_id].text for e in f.evidence), q)  # 고쳐 쓰지 않음
                self.assertNotIn("24회", text)
                self.assertNotIn("가격이 안정화", text)
                self.assertIn("A. 도수치료는", text)  # 문항 표시('A.') 뒤에서 자르지 않는다
        self.assertEqual(P._purpose_excerpt("관련 문장이 없는 원문이에요."), "관련 문장이 없는 원문이에요.")
        # 급여 횟수 판단(Q24)의 예외 원문은 그대로 전체를 보여 준다
        ui, ci, calc = self.calculation("Q24")
        text = "\n".join(l.text for l in P._restriction_layers(self.layers(calc, ui), self.report("Q24"), ui, calc))
        self.assertIn("예외적으로 연간 최대 24회", text)

    def test_clinical_conditions_with_different_sources_all_rendered(self):
        """10/29 Q11: 적응증(㈎)·금기증(㈐) 판단이 같은 설명 문장이라 하나로 합쳐져 개요 조각만 보였다. 근거가 다르면 모두
        보이고, 같은 판단·같은 예외 원문은 한 번만 보인다."""
        for key in ("Q05", "Q11", "Q22"):
            with self.subTest(key=key):
                ui, ci, calc = self.calculation(key)
                r = self.report(key)
                clinical = [f for f in r.findings if f.kind == "clinical_condition"]
                self.assertGreater(len({e.chunk_id for f in clinical for e in f.evidence}), 1)
                doubled = RestrictionReport(status=r.status, findings=r.findings + clinical[:1],
                                            searched_sources=r.searched_sources, disclaimer=r.disclaimer)
                out = P._restriction_layers(self.layers(calc, ui), doubled, ui, calc)
                text = "\n".join(l.text for l in out)
                for e in {e.chunk_id: e for f in clinical for e in f.evidence}.values():
                    self.assertEqual(text.count(f"근거: {P._doc_title(e.doc_id)} · 쪽 없음(문서 전체) · {e.article} ·"), 1,
                                     e.article)
                for x in {x.chunk_id: x for f in r.findings for x in f.exceptions}.values():
                    self.assertEqual(text.count(f"예외 근거(적용 여부 확인 전): {P._doc_title(x.doc_id)}"), 1)
                self.assertEqual(text.count(clinical[0].explanation), 1)
                self.assertIn("㈎", text)
                self.assertIn("㈐", text)
                self.assertEqual(P._restriction_layers(out, doubled, ui, calc), out)

    def test_ask_back_question_not_repeated_in_body(self):
        """10/29 Q05·Q06·Q19·Q26: '진단받은 질환명을 알려 주세요'가 ② 본문과 되묻기 칸에 두 번 나왔다. ask_back에 없는
        질문(병원 확인 질문)은 본문에 남는다."""
        for key in ("Q05", "Q06", "Q19", "Q26"):
            with self.subTest(key=key):
                ui, ci, calc = self.calculation(key)
                text = "\n".join(l.text for l in P._restriction_layers(self.layers(calc, ui), self.report(key), ui, calc))
                for code in calc.ask_back:
                    self.assertNotIn(P.ASK_TEMPLATES[code], text)
                self.assertIn("치료 금지대상에 해당하는 사항이 있는지", text)
        ui, ci, calc = self.calculation("Q05")  # ask_back을 따로 주지 않으면 본문이 묻는다(호출 방식 호환)
        out = P._restriction_layers(self.layers(calc, ui), self.report("Q05"), ui, calc, ask_back=[])
        self.assertIn(P.ASK_TEMPLATES["ASK_DISEASE"], "\n".join(l.text for l in out))

    def test_clinical_condition_has_no_unmet_criteria_exception(self):
        """10/29 실제 30문항: 기준 초과가 없는 체외충격파 답(Q05·06·19·21·26·27)에 '특수한 사정'(판단기준 일부 미충족 시
        종합 검토) 예외와 확인 질문이 붙었다. 기준 초과·같은 회차 판정(Q09·Q11·Q22)과 급여 횟수(Q24)의 예외는 남는다."""
        for key in ("Q05", "Q06", "Q19", "Q21", "Q26", "Q27"):
            with self.subTest(key=key):
                r = self.report(key)
                self.assertTrue(any(f.kind == "clinical_condition" for f in r.findings))
                self.assertFalse(any(f.exceptions for f in r.findings if f.kind == "clinical_condition"))
                ui, ci, calc = self.calculation(key)
                text = "\n".join(l.text for l in P._restriction_layers(self.layers(calc, ui), r, ui, calc))
                self.assertNotIn("위 예외 조건에 해당한다고", text)
        for key, kind in (("Q09", "public_limit"), ("Q11", "public_session_limit"), ("Q22", "public_limit"),
                          ("Q24", "public_limit")):
            with self.subTest(key=key):
                self.assertTrue(any(f.exceptions for f in self.report(key).findings if f.kind == kind))

    def test_improvement_states_rule_and_consequence(self):
        """10/29 Q08·Q22: 증상 개선 확인 회차인데 '확인되지 않으면 보상되지 않음'이 빠졌다. 규칙표 원문(약관 조각에 있는
        문장)과 계산이 확인된 경우로 금액을 냈다는 점을 밝힌다."""
        chunks = {c.chunk_id: c for c in self.chunks}
        for key in ("Q08", "Q22"):
            with self.subTest(key=key):
                f = next(f for f in self.report(key).findings if f.kind == "improvement")
                quote = next(r.evidence.quote for r in P.load_rules() if r.rule_id in f.rule_ids)
                self.assertIn(f"'{quote}'", f.explanation)
                from retrieval.restrictions import _contains  # row_at과 같은 정규화(기호·공백 무시)
                self.assertTrue(any(_contains(chunks[e.chunk_id].text, quote) for e in f.evidence))
                self.assertIn("확인되지 않으면 이번 회차는 약관상 보상되지 않아요", f.explanation)
                self.assertEqual(f.status, "needs_info")

    def test_same_session_states_per_part_count_without_choosing_part(self):
        """10/29 Q11: 같은 날 어깨·발목. '부위당 6회는 부위마다'와 '어느 부위로 인정할지 원문에 없음'이 빠졌다.
        부위별 규칙 원문이 근거 조각에 있을 때만 붙이고, 같은 회차 규칙 자체의 원문이 없으면 판정을 만들지 않는다."""
        f = next(f for f in self.report("Q11").findings if f.kind == "public_session_limit")
        self.assertIn("'치료대상 7개 부위별로 각 6회'", f.explanation)
        self.assertIn("부위마다 따로 세요", f.explanation)
        self.assertIn("어느 부위의 의료비로 인정할지는 이 서비스가 확인할 수 없어요", f.explanation)
        self.assertIn("FSS_ESWT_PART_ANNUAL", f.rule_ids)
        ui, ci, calc = self.calculation("Q11")
        part_only = [c for c in self.chunks if c.chunk_id == "FSS_ESWT_2607-p001-06"]
        part_only = [c.model_copy(update={"text": c.text.replace("동일 회차", "같은 날")}) for c in part_only]
        r = judge_restrictions(ui, calc, part_only, P.load_rules(), ci.doc_id, ci.generation)
        self.assertFalse(any(f.kind == "public_session_limit" for f in r.findings))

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
