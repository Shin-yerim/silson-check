"""answer() 흐름 테스트 (저장소 맨 위에서: python -m unittest retrieval.test_pipeline).

유료 API는 부르지 않는다.
- select_version(): data/versions.py(데이터 담당) 진짜를 그대로 부른다(main a1319f2부터).
- calculate(): rules/calc.py(규칙 담당) 진짜를 그대로 부른다. 금액 규칙을 새로 만들지 않는다.
- LLM: 정해진 AnswerDraft를 돌려주는 가짜. 일부러 틀린 금액을 넣어 덮어쓰기·문장 빼기를 확인한다.
- 임베딩: 가짜(test_search.FakeEmbedding), 색인은 임시 폴더.
"""

import re
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from retrieval import pipeline as P
from retrieval import search as S
from retrieval.test_search import FAKE, use_fake_embedding
from rules.calc import CalcNotSupported, calculate
from typing import get_args

from schemas import (
    ASK_TEMPLATES, AnswerDraft, DraftLayer, ExperimentConfig, GoldItem, RetrievedChunk, UserInput, VersionPick, VisitItem,
    read_jsonl,
)
from schemas import CalcResult, CounterStatus, DiseaseCode, VisitInfo

V04 = "simple_fatigue" in get_args(DiseaseCode)  # 약속 v0.4(PR #17)가 들어왔는지

ROOT = Path(__file__).resolve().parents[1]
GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
FINAL = ExperimentConfig(
    config_id="final", title="Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산", retrieval="hybrid",
    index_layers=["policy", "fss_standard", "fss_case", "notice"], version_filter=True, date_filter=True,
    aliases=True, calc="rule_table",
)


class FakeLLM:
    """정해진 초안을 돌려준다. 일부러 계산과 다른 금액(999,999원)과 status를 넣는다."""

    def __init__(self, layers=None):
        self.calls = []
        self.layers = layers

    def __call__(self, system, user, config):
        self.calls.append((system, user, config))
        n = len(re.findall(r"^\[\d+\] ", user, flags=re.M))
        layers = self.layers if self.layers is not None else [
            DraftLayer(layer="policy_amount",
                       text="이번 치료는 999,999원을 받으실 수 있어요. 공제는 1회당 3만원과 30% 중 큰 금액이에요.",
                       source_ids=[1] if n else []),
            DraftLayer(layer="public_caution", text="공개 기준에서는 치료 횟수 기준도 함께 봐요.",
                       source_ids=[2, 99] if n >= 2 else []),
            DraftLayer(layer="unknown", text="병원의 진단 내용은 확인할 수 없어요.", source_ids=[]),
        ]
        draft = AnswerDraft(layers=layers, amount_status="computed", amount_krw=999999)
        return draft, P.Usage(prompt_tokens=100, completion_tokens=50)


def gold_items() -> dict[str, GoldItem]:
    return {g.item_id: g for g in read_jsonl(GOLD, GoldItem)}


class PipelineTest(unittest.TestCase):

    def setUp(self):
        use_fake_embedding(self)
        self.llm = FakeLLM()
        for p in [patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", self.llm)]:
            p.start()
            self.addCleanup(p.stop)
        self.gold = gold_items()

    def direct_calc(self, ui: UserInput):
        versions = P.load_versions()
        return calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())

    # ---- 개인정보 ----
    def test_unmasked_input_calls_nothing(self):
        ui = self.gold["Q07"].input.model_copy(update={"pii_masked": False})
        sv, se, llm = MagicMock(), MagicMock(), MagicMock()
        with patch.object(P, "select_version", sv), patch.object(P, "search", se), patch.object(P, "_call_llm", llm), \
                patch.object(S, "get_vector_index", MagicMock()) as idx:
            with self.assertRaises(ValueError):
                P.answer(ui, FINAL)
        for m in (sv, se, llm, idx):
            m.assert_not_called()

    # ---- 금액은 계산 결과 그대로 ----
    def test_amount_comes_from_calc_not_llm(self):
        ui = self.gold["Q07"].input  # 4세대 26.02, 6/15 비급여 도수 8만 원 → 50,000원(팀 정답)
        expected = self.direct_calc(ui)
        a = P.answer(ui, FINAL)

        self.assertEqual(a.calc, expected)
        self.assertEqual((a.shown_status, a.shown_amount_krw), (expected.amount_status, expected.amount_krw))
        self.assertEqual(a.shown_amount_krw, 50000)
        self.assertEqual([l.layer for l in a.layers], ["policy_amount", "public_caution", "unknown"])
        policy = a.layers[0]
        self.assertIn("50,000원", policy.text)
        self.assertNotIn("999,999", policy.text)          # LLM이 만든 금액 문장은 빠짐
        self.assertNotIn("공제는 1회당", policy.text)       # LLM의 계산 설명 문장은 빠지고
        self.assertIn("공제금액은 30,000원과 80,000원의 30%인 24,000원 중 큰 금액이에요.", policy.text)  # 코드가 설명
        self.assertTrue(any(c.doc_id == "KB_4G_2602" and c.page_pdf == 79 for c in policy.citations))
        self.assertTrue(all(c.layer == "policy" for c in policy.citations))
        self.assertEqual(a.doc_id, "KB_4G_2602")
        self.assertEqual(a.config_id, "final")
        self.assertIsNotNone(a.usage.latency_ms)

    def test_citations_have_pages_from_retrieved_chunks(self):
        a = P.answer(self.gold["Q07"].input, FINAL)
        by_id = {c.chunk_id: c for c in S.load_chunks()}
        retrieved = {r.chunk_id for r in a.search_scope.retrieved}
        cites = [c for l in a.layers for c in l.citations if c.chunk_id]
        self.assertTrue(cites)
        for c in cites:
            self.assertIn(c.chunk_id, retrieved)  # 검색에 실제로 나온 조각만 인용
            chunk = by_id[c.chunk_id]
            self.assertEqual((c.doc_id, c.page_pdf, c.page_pdf_end, c.page_printed),
                             (chunk.doc_id, chunk.page_pdf, chunk.page_pdf_end, chunk.page_printed))

    def test_search_scope_and_prompt(self):
        ui = self.gold["Q07"].input
        a = P.answer(ui, FINAL)
        scope = a.search_scope
        self.assertEqual(scope.doc_id, "KB_4G_2602")
        self.assertEqual(scope.reference_date, ui.visit.visit_date)
        self.assertIn("KB_4G_2602", scope.doc_ids_searched)
        self.assertFalse({"KB_4G_2401", "KB_5G_2607"} & set(scope.doc_ids_searched))
        self.assertLessEqual(len(scope.retrieved), FINAL.top_k)
        self.assertIn("찾아본 범위", a.layers[2].text)

        system, user, config = self.llm.calls[-1]
        self.assertIs(config, FINAL)
        for must in ["존댓말", "세 층을 모두", "금액을 새로 계산하거나 바꾸지 않아요", "추측하지 않아요", "쪽"]:
            self.assertIn(must, system)
        self.assertNotRegex(system, r"정확히 \d+개|\d+개만|\d+문장")  # 개수를 강제하지 않음 (AGENTS 7번)
        self.assertIn('"amount_krw": 50000', user)
        self.assertIn("[1] ", user)

    def test_three_layers_even_if_llm_omits(self):
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="약관 근거는 표1이에요.", source_ids=[])])
        with patch.object(P, "_call_llm", llm):
            a = P.answer(self.gold["Q07"].input, FINAL)
        self.assertEqual([l.layer for l in a.layers], ["policy_amount", "public_caution", "unknown"])
        self.assertTrue(a.layers[1].text)
        self.assertTrue(a.layers[2].text)

    # ---- 상태를 바꾸지 않음 ----
    def test_needs_input_keeps_calc_status_and_ask_template(self):
        ui = self.gold["Q25"].input  # 증권 없음
        a = P.answer(ui, FINAL)
        expected = self.direct_calc(ui)
        self.assertEqual(a.shown_status, expected.amount_status)
        self.assertIn("ASK_CERTIFICATE", a.ask_back)
        self.assertIn(ASK_TEMPLATES["ASK_CERTIFICATE"], a.ask_back_text)
        self.assertIsNone(a.shown_amount_krw)
        self.assertTrue(all(r.layer != "policy" for r in a.search_scope.retrieved))  # 판을 모르면 약관 검색 안 함

    def test_out_of_scope_insurer_skips_calc_search_llm(self):
        ui = self.gold["Q29"].input  # 삼성화재
        se, llm = MagicMock(), MagicMock()
        with patch.object(P, "search", se), patch.object(P, "_call_llm", llm), patch.object(P, "calculate") as calc:
            a = P.answer(ui, FINAL)
        self.assertEqual(a.shown_status, "out_of_scope")
        self.assertIsNone(a.calc)
        self.assertIn("아니에요. 실손Check는", a.layers[0].text)  # 코드표 문장과 안내 문장 사이 마침표
        for m in (se, llm, calc):
            m.assert_not_called()

    def test_out_of_topic_skips_version_calc_search_llm(self):
        """정답 Q28: 운전자보험 벌금 담보 질문은 실손 계산으로 답하지 않는다(out_of_scope + OOS_TOPIC)."""
        ui = self.gold["Q28"].input
        sv, se, llm = MagicMock(), MagicMock(), MagicMock()
        with patch.object(P, "select_version", sv), patch.object(P, "search", se), patch.object(P, "_call_llm", llm), \
                patch.object(P, "calculate") as calc:
            a = P.answer(ui, FINAL)
        self.assertEqual((a.shown_status, a.shown_amount_krw), ("out_of_scope", None))
        self.assertIsNone(a.calc)
        self.assertIsNone(a.doc_id)
        self.assertIn("약관과 수집한 기준으로 답할 수 없는 질문이에요. 실손Check는", a.layers[0].text)
        self.assertNotRegex(" ".join(l.text for l in a.layers), r"\d[\d,]*\s*원")  # 금액을 만들지 않음
        for m in (sv, se, llm, calc):
            m.assert_not_called()

    def test_out_of_topic_only_without_silson_context(self):
        for q in ("운전자보험 벌금 담보는 얼마까지 나오나요?", "자동차보험 교통사고처리지원금 한도가 궁금해요.",
                  "암보험 진단금은 언제 나와요?", "종신보험 해지환급금이 얼마예요?"):
            self.assertTrue(P.out_of_topic(q), q)
        for q in ("자동차보험으로 치료받았는데 실손도 청구되나요?", "운전자보험이랑 실손이랑 중복으로 받을 수 있나요?",
                  "암보험 있는데 도수치료는 실비로 나와요?", "보험 들었는데 체외충격파 10만원 얼마 나와요?",
                  "6월 15일에 목 디스크로 도수치료 8만원을 비급여로 냈어요."):
            self.assertFalse(P.out_of_topic(q), q)
        for gid, g in self.gold.items():  # 정답 30문항 중 범위 밖 주제는 Q28 하나
            self.assertEqual(P.out_of_topic(g.input.question), gid == "Q28", gid)

    def test_out_of_topic_boundary_cases(self):
        """10/26 보강: 목록 밖 사고 배상(합의금 등), '청구'가 든 다른 상품 질문, 계약·상품 질문(보험료·해지·가입 권유)."""
        for q in ("교통사고 합의금은 얼마예요?", "교통사고 합의금 청구하면 얼마 받아요?", "휴업손해 위자료는 얼마나 나와요?",
                  "자동차보험 대인 보상 한도가 어떻게 돼요?", "운전자보험 벌금 청구는 어떻게 해요?",
                  "종신보험 사망보험금 청구 서류가 뭐예요?", "실손 보험료가 내년에 얼마나 올라요?",
                  "실손 해지하면 환급금 있어요?", "어떤 보험에 가입하는 게 좋을까요?"):
            self.assertTrue(P.out_of_topic(q), q)
        for q in ("교통사고로 다쳐서 치료받았는데 실손 되나요?", "교통사고 합의 끝났는데 병원 치료비는 실손으로 되나요?",
                  "도수치료 받으면 내년 보험료 오르나요?", "실손 청구는 어떻게 해요?", "얼마 받을 수 있어요?",
                  "영수증에 급여로 찍혀 있는데 청구하면 얼마예요?", "2019년에 가입한 실손인데 도수치료 받으면 얼마 나와요?"):
            self.assertFalse(P.out_of_topic(q), q)  # 실손·치료 맥락이 있거나 주제를 모르면 계산·되묻기로

    def test_calc_not_supported_is_not_converted(self):
        # 아직 계산하지 않는 범위의 예: 같은 날 다른 치료 중 일부가 계산 범위 밖(일반 외래 + 급여 칸 체외충격파).
        # 같은 날 다른 치료는 이제 치료마다 계산해 합치지만(rules/mixed-items), 급여 통원이 섞이면 합계를 내지 않는다.
        q10 = self.gold["Q10"].input
        extra = VisitItem(treatment="eswt", body_parts=["shoulder"], cost_krw=50000, billing_category="benefit")
        ui = q10.model_copy(update={"visit": q10.visit.model_copy(update={"items": [extra]})})
        with self.assertRaises(CalcNotSupported):
            self.direct_calc(ui)
        with self.assertRaises(CalcNotSupported):
            P.answer(ui, FINAL)
        self.assertEqual(self.llm.calls, [])

    def test_team_gold_30_status_matches_calculate(self):
        """정답 30문항: answer()의 상태·금액은 calculate()와 같고, 계산이 멈추면 answer()도 같은 예외로 멈춘다."""
        outcome = {"same_as_calc": 0, "calc_not_supported": 0, "out_of_scope_by_version": 0, "out_of_scope_by_topic": 0,
                   "match_gold": 0}
        for gid, g in self.gold.items():
            ui = g.input
            pick = P.select_version(ui.certificate, P.load_versions())
            if P.out_of_topic(ui.question):  # 실손이 아닌 상품 질문: 계산하지 않고 범위 밖(OOS_TOPIC)
                a = P.answer(ui, FINAL)
                self.assertEqual((a.shown_status, a.shown_amount_krw, a.calc), ("out_of_scope", None, None), gid)
                outcome["out_of_scope_by_topic"] += 1
            elif pick.status in ("unsupported", "not_found"):
                a = P.answer(ui, FINAL)
                self.assertEqual(a.shown_status, "out_of_scope", gid)
                outcome["out_of_scope_by_version"] += 1
            else:
                try:
                    expected = self.direct_calc(ui)
                except CalcNotSupported:
                    with self.assertRaises(CalcNotSupported, msg=gid):
                        P.answer(ui, FINAL)
                    outcome["calc_not_supported"] += 1
                    continue
                a = P.answer(ui, FINAL)
                self.assertEqual(a.calc, expected, gid)
                self.assertEqual((a.shown_status, a.shown_amount_krw), (expected.amount_status, expected.amount_krw), gid)
                self.assertTrue(set(expected.ask_back) <= set(a.ask_back), gid)
                self.assertNotIn("999,999", " ".join(l.text for l in a.layers), gid)
                outcome["same_as_calc"] += 1
            if (a.shown_status, a.shown_amount_krw) == (g.expected.amount_status, g.expected.amount_krw):
                outcome["match_gold"] += 1
        print(f"\n[정답 30문항] {outcome}")
        self.assertEqual(sum(v for k, v in outcome.items() if k != "match_gold"), 30)

    # ---- 그 밖의 입구 ----
    def test_unsupported_calc_mode_and_baseline_route(self):
        with self.assertRaises(NotImplementedError):
            P.answer(self.gold["Q07"].input, FINAL.model_copy(update={"calc": "llm_extract"}))
        base = FINAL.model_copy(update={"config_id": "baseline0", "retrieval": "none", "calc": "none", "index_layers": []})
        with patch.object(P, "answer_baseline0", return_value="baseline") as b0:
            self.assertEqual(P.answer(self.gold["Q07"].input, base), "baseline")
        b0.assert_called_once()

    def test_select_version_is_data_function(self):
        """answer()의 판 고르기는 data/versions.py의 select_version() 결과 그대로다(30문항 모두)."""
        from data.versions import select_version as data_select_version
        versions = P.load_versions()
        for gid, g in self.gold.items():
            self.assertEqual(P.select_version(g.input.certificate, versions),
                             data_select_version(g.input.certificate, versions), gid)


class AmountGuardTest(unittest.TestCase):

    def test_amounts_in(self):
        self.assertEqual(P.amounts_in("8만 4천원과 84,000원, 3만원, 5천원, 120000원"), {84000, 30000, 5000, 120000})
        self.assertEqual(P.amounts_in("350만원 이내에서 50회"), {3500000})

    def test_drop_unsupported_amounts(self):
        text, dropped = P.drop_unsupported_amounts("약 9만원을 받아요. 공제는 3만원이에요.", {30000})
        self.assertEqual(text, "공제는 3만원이에요.")
        self.assertEqual(dropped, ["약 9만원을 받아요."])

    def test_year_guard(self):
        """실제 출력(v1)에서 '2023년 7월 1일 이후'라고 지어낸 연도가 나왔다. 자료에 없는 연도 문장은 뺀다."""
        text, dropped = P.drop_unsupported_amounts("2023년 7월 1일 이후 적용돼요. 2026년 진료예요.", set(), {2026})
        self.assertEqual(text, "2026년 진료예요.")
        self.assertEqual(dropped, ["2023년 7월 1일 이후 적용돼요."])

    def test_citation_markers_become_real_pages(self):
        """실제 출력(v1)에서 LLM이 쓴 쪽이 조각과 달랐다(79쪽 ↔ 인쇄 78쪽). LLM 쪽 표기는 지우고 [n]을 실제 쪽으로."""
        chunks = {c.chunk_id: c for c in S.load_chunks()}
        r = [RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p079-02", doc_id="KB_4G_2602", layer="policy", page_pdf=79),
             RetrievedChunk(rank=2, chunk_id="KB_5G_2607-p101-02", doc_id="KB_5G_2607", layer="policy",
                            page_pdf=101, page_pdf_end=102)]
        text, used = P.render_citation_markers("공제는 3만원이에요 (약관 79쪽) [1]. 제외예요 [2]. 없는 번호 [7].", r, chunks)
        self.assertEqual(text, "공제는 3만원이에요 [약관 인쇄 78쪽]. 제외예요 [약관 인쇄 99-100쪽]. 없는 번호.")
        self.assertEqual(used, [1, 2])
        text, _ = P.render_citation_markers("근거가 있어요 (근거: [1], [2]).", r, chunks)
        self.assertEqual(text, "근거가 있어요 (근거: [약관 인쇄 78쪽], [약관 인쇄 99-100쪽]).")
        same = r + [RetrievedChunk(rank=3, chunk_id="KB_4G_2602-p079-01", doc_id="KB_4G_2602", layer="policy", page_pdf=79)]
        text, _ = P.render_citation_markers("표에 있어요 [1] [3].", same, chunks)  # 둘 다 인쇄 78쪽
        self.assertEqual(text, "표에 있어요 [약관 인쇄 78쪽].")


class EvidenceSelectionTest(unittest.TestCase):
    """실제 검색(v2)에서 Q19는 관계없는 제9조, Q01은 청구 안내가 근거로 올라왔다. 관련 있는 조각만 근거로 고른다."""

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}

    def rc(self, rank, cid):
        c = self.cm[cid]
        return RetrievedChunk(rank=rank, chunk_id=cid, doc_id=c.doc_id, layer=c.layer, page_pdf=c.page_pdf,
                              page_pdf_end=c.page_pdf_end)

    def test_terms_from_codebook(self):
        self.assertIn("근골격계 이학요법치료", P.treatment_terms("manual_therapy", 5))   # 5세대 약관 이름
        self.assertNotIn("근골격계 이학요법치료", P.treatment_terms("manual_therapy", 4))
        self.assertEqual(P.treatment_terms("injection", 4), ["비급여 주사료", "주사치료"])
        self.assertEqual(P.treatment_terms("outpatient_general", 4), ["그 밖의 통원 진료"])  # '외래'·'처방'은 뺌
        self.assertEqual(P.coverage_term("nonsevere_disease_nonbenefit"), "질병비급여")
        self.assertEqual(P.coverage_term("three_nonbenefit"), "3대비급여")
        self.assertIsNone(P.coverage_term(None))
        q = P.build_search_query("체외충격파 받았어요", ["체외충격파", "3대비급여"])
        self.assertEqual(q, "체외충격파 받았어요 3대비급여")

    def test_irrelevant_chunks_are_dropped_and_evidence_first(self):
        ui = gold_items()["Q19"].input
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())
        cands = [self.rc(1, "KB_4G_2401-p058-02"), self.rc(2, "KB_4G_2401-p037-01"),   # 제9조, 청구 안내
                 self.rc(3, "KB_4G_2401-p080-01"), self.rc(9, "KB_4G_2401-p079-02")]   # 3대비급여 조항
        got = P.select_evidence(cands, self.cm, calc, ["체외충격파치료", "3대비급여"], 5)
        ids = [r.chunk_id for r in got]
        self.assertNotIn("KB_4G_2401-p058-02", ids)
        self.assertNotIn("KB_4G_2401-p037-01", ids)
        self.assertEqual(ids[0], "KB_4G_2401-p079-02")  # 계산 근거 쪽(p.79)과 겹치는 조각이 먼저
        self.assertEqual([r.rank for r in got], list(range(1, len(got) + 1)))

    def test_no_relevant_chunk_means_no_citation(self):
        cands = [self.rc(1, "KB_4G_2401-p058-02"), self.rc(2, "KB_4G_2401-p037-01")]
        self.assertEqual(P.select_evidence(cands, self.cm, None, ["체외충격파치료"], 5), [])

    def test_no_policy_evidence_sentence(self):
        """관련 있는 약관 조각이 없으면 엉뚱한 조항 대신 근거 부족을 적는다."""
        ui = gold_items()["Q07"].input
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())
        scope = P.SearchScope(reference_date=None, doc_id="KB_4G_2602", layers=["policy"],
                              doc_ids_searched=["KB_4G_2602"], top_k=5, retrieved=[])
        layers, _ = P.assemble_layers(None, calc, [], self.cm, scope, set())
        self.assertIn(P.NO_POLICY_EVIDENCE_CALC, layers[0].text)
        self.assertTrue(all(c.chunk_id is None for c in layers[0].citations))  # 계산 근거 쪽만


class FormulaTextTest(unittest.TestCase):
    """실제 출력(v3)에서 Q19를 '30,000원의 30%'처럼 틀리게 풀어 썼다. 계산 설명은 formula로 코드가 만든다."""

    def calc_of(self, gid):
        ui = gold_items()[gid].input
        versions = P.load_versions()
        return calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())

    def test_formula_text_matches_formula(self):
        self.assertEqual(P.formula_text(self.calc_of("Q19")),
                         "본인이 낸 100,000원에서 공제금액 30,000원을 빼요. "
                         "공제금액은 30,000원과 100,000원의 30%인 30,000원 중 큰 금액이에요.")
        self.assertIn("50,000원과 80,000원의 50%인 40,000원", P.formula_text(self.calc_of("Q01")))  # 5세대 비중증 50%
        q03 = P.formula_text(self.calc_of("Q03"))  # 한도가 걸린 식 min(…, 200,000). 5세대 비중증은 1일당 한도
        self.assertIn("뺀 금액 300,000원이 통원 1일당 한도 200,000원보다 많아 200,000원까지 보상해요.", q03)

    def test_every_computed_gold_item_is_explained(self):
        versions = P.load_versions()
        for gid, g in gold_items().items():
            pick = P.select_version(g.input.certificate, versions)
            try:
                c = calculate(P.build_calc_input(g.input, pick, versions), P.load_rules())
            except CalcNotSupported:
                continue
            if c.amount_status == "computed":
                self.assertIsNotNone(P.formula_text(c), gid)

    def test_unknown_formula_shape_is_not_explained(self):
        c = self.calc_of("Q07").model_copy(update={"formula": "알 수 없는 식"})
        self.assertIsNone(P.formula_text(c))
        wrong = self.calc_of("Q07").model_copy(update={"amount_krw": 1})  # 식과 금액이 다르면 설명하지 않음
        self.assertIsNone(P.formula_text(wrong))

    def test_llm_calc_explanation_dropped(self):
        text, dropped = P.drop_calc_explanations(
            "보장돼요. 100,000원에서 30,000원을 공제한 뒤 30%를 적용했어요. 3대비급여 표에 근거해요.")
        self.assertEqual(text, "보장돼요. 3대비급여 표에 근거해요.")
        self.assertEqual(len(dropped), 1)

    def test_status_conflicts_dropped(self):
        """화면 점검(E: 진료비 모름)에서 '보장됩니다'라고 단정하고, 입력한 진료일을 다시 달라고 했다."""
        needs = self.calc_of("Q07").model_copy(update={"amount_status": "needs_input", "amount_krw": None,
                                                        "formula": None, "ask_back": ["ASK_COST"]})
        text, dropped = P.drop_status_conflicts(
            "보장 여부는 확인할 수 없으나 도수치료는 비급여로 보장됩니다. 3대비급여 표가 근거예요. "
            "치료 비용이나 진료일에 대한 정보가 필요합니다.", needs)
        self.assertEqual(text, "3대비급여 표가 근거예요.")
        self.assertEqual(len(dropped), 2)
        text, dropped = P.drop_status_conflicts("현재는 진료일과 관련된 정보가 부족하여 안내드릴 수 없습니다.", needs)
        self.assertEqual((text, len(dropped)), ("", 1))
        text, dropped = P.drop_status_conflicts("금액 상태가 'needs_input'으로 되어 있어요. 표가 근거예요.", needs)
        self.assertEqual(text, "표가 근거예요.")
        text, _ = P.drop_calc_explanations("최종 보장금액은 80,000원 - 30,000원 = 50,000원이 됩니다. 제3조에 근거해요.")
        self.assertEqual(text, "제3조에 근거해요.")
        chunks = {c.chunk_id: c for c in S.load_chunks()}
        r = [RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p079-02", doc_id="KB_4G_2602", layer="policy", page_pdf=79),
             RetrievedChunk(rank=2, chunk_id="KB_4G_2602-p079-01", doc_id="KB_4G_2602", layer="policy", page_pdf=79)]
        text, _ = P.render_citation_markers("근거예요 (근거: [1], [2]).", r, chunks)
        self.assertEqual(text, "근거예요 (근거: [약관 인쇄 78쪽]).")
        computed = self.calc_of("Q07")  # 금액이 나왔으면 보장 문장은 남긴다
        text, dropped = P.drop_status_conflicts("이번 도수치료는 보장됩니다.", computed)
        self.assertEqual((text, dropped), ("이번 도수치료는 보장됩니다.", []))

    def test_same_page_cited_once(self):
        """같은 쪽을 계산 근거와 검색 조각이 둘 다 인용하면 '원문 보기'가 같은 원문을 두 번 보였다."""
        from schemas import Citation
        ev = Citation(doc_id="KB_4G_2602", page_pdf=79, page_printed="78", article="규칙표 근거", layer="policy")
        ch = Citation(doc_id="KB_4G_2602", page_pdf=79, page_printed="78", article="제3조", layer="policy",
                      chunk_id="KB_4G_2602-p079-02")
        ch2 = ch.model_copy(update={"chunk_id": "KB_4G_2602-p079-01"})
        got = P._dedupe([ev, ch, ch2])
        self.assertEqual([c.chunk_id for c in got], ["KB_4G_2602-p079-02"])

    def test_layer_cites_only_its_own_documents(self):
        """최종 30문항 실제 출력(Q11·Q16): LLM이 ①의 근거 번호에 금감원 기준·분쟁 사례를 넣었다. ①은 약관만, ②는 공개 기준만."""
        chunks = {c.chunk_id: c for c in S.load_chunks()}
        r = [RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p079-02", doc_id="KB_4G_2602", layer="policy", page_pdf=79),
             RetrievedChunk(rank=2, chunk_id="FSS_ESWT_2607-p001-06", doc_id="FSS_ESWT_2607", layer="fss_standard",
                            page_pdf=1)]
        draft = AnswerDraft(amount_status="computed", amount_krw=1, layers=[
            DraftLayer(layer="policy_amount", text="3대비급여 표가 근거예요 [1], [2].", source_ids=[1, 2]),
            DraftLayer(layer="public_caution", text="부위당 횟수를 함께 봐요 [1], [2].", source_ids=[1, 2])])
        calc = self.calc_of("Q07")
        scope = P.SearchScope(reference_date=None, doc_id="KB_4G_2602", layers=["policy", "fss_standard"],
                              doc_ids_searched=["KB_4G_2602", "FSS_ESWT_2607"], top_k=5, retrieved=r)
        layers, _ = P.assemble_layers(draft, calc, r, chunks, scope, set())
        policy, public, _ = layers
        self.assertTrue(policy.citations)
        self.assertTrue(all(c.layer == "policy" for c in policy.citations))
        self.assertNotIn("체외충격파 치료 관련", policy.text)          # ①의 [2](금감원) 표기도 지움
        self.assertTrue(public.citations)
        self.assertTrue(all(c.layer != "policy" for c in public.citations))
        self.assertNotIn("[약관", public.text)                          # ②의 [1](약관) 표기도 지움

    def test_txt_document_keeps_each_article(self):
        """쪽이 없는 txt 문서는 조각이 모두 page_pdf=1이라, 쪽으로 합치면 Q11·Q14 인용 중 하나가 빠졌다.
        (로컬 커밋 5552d5b의 수정이 main에 빠져 있었다. 실제 출력 Q06·Q09에서 '분쟁 개요'·'3. ㈏' 중 하나만 남음)"""
        from schemas import Citation
        q11 = Citation(doc_id="MOHW_MANUAL_QA_2607", page_pdf=1, article="Q11", layer="notice",
                       chunk_id="MOHW_MANUAL_QA_2607-p001-08")
        q14 = q11.model_copy(update={"article": "Q14", "chunk_id": "MOHW_MANUAL_QA_2607-p001-11"})
        dup = q11.model_copy()
        got = P._dedupe([q11, q14, dup])
        self.assertEqual([c.article for c in got], ["Q11", "Q14"])


class PublicEvidenceTest(unittest.TestCase):
    """PR #10 데이터(병합 전 사본)로 점검: Q07(6/15 도수)에 유효한 금감원 도수치료 기준이 약관 조각에 밀려 ②가 비었다."""

    def setUp(self):
        from retrieval.test_search import synthetic_external_chunks
        self.ext = synthetic_external_chunks()
        self.cm = {c.chunk_id: c for c in list(S.load_chunks()) + self.ext}

    def rc(self, rank, cid):
        c = self.cm[cid]
        return RetrievedChunk(rank=rank, chunk_id=cid, doc_id=c.doc_id, layer=c.layer, page_pdf=c.page_pdf,
                              page_pdf_end=c.page_pdf_end)

    def test_public_quota_keeps_relevant_standard(self):
        policy = [self.rc(i, cid) for i, cid in enumerate(
            ["KB_4G_2602-p079-02", "KB_4G_2602-p079-01", "KB_4G_2602-p080-01", "KB_4G_2602-p075-03",
             "KB_4G_2602-p080-02", "KB_4G_2602-p080-03"], 1)]
        public = [self.rc(1, "FSS_ESWT_2607-p001-91"), self.rc(2, "FSS_CASE_157-p001-91")]  # 사례는 관련 용어 없음
        terms = ["체외충격파", "3대비급여"]  # 약관 후보 6개가 모두 관련 있어 5칸을 넘칠 때
        got = P.select_evidence(policy, self.cm, None, terms, 5, public_candidates=public)
        ids = [r.chunk_id for r in got]
        self.assertEqual(len(ids), 5)
        self.assertIn("FSS_ESWT_2607-p001-91", ids)          # 관련 있는 공개 기준은 칸을 받는다
        self.assertNotIn("FSS_CASE_157-p001-91", ids)        # 관련 없는 것은 칸이 남아도 넣지 않는다
        self.assertEqual(sum(r.layer == "policy" for r in got), 4)
        self.assertEqual([r.rank for r in got], [1, 2, 3, 4, 5])
        # 공개 기준 후보가 없으면 약관이 k칸을 다 쓴다
        self.assertEqual(len(P.select_evidence(policy, self.cm, None, terms, 5, public_candidates=[])), 5)

    def test_public_needs_treatment_term(self):
        """담보 용어만 겹치는 다른 치료의 분쟁사례는 공개 기준 근거로 뽑지 않는다."""
        case = self.ext[3].model_copy(update={"text": self.ext[3].text + " 3대비급여 특약"})  # 무릎 주사 사례
        cm = dict(self.cm, **{case.chunk_id: case})
        public = [self.rc(1, case.chunk_id)]
        got = P.select_evidence([], cm, None, ["체외충격파치료", "3대비급여"], 5, public_candidates=public,
                                public_terms=["체외충격파치료"])
        self.assertEqual(got, [])

    def test_txt_citation_label_uses_article(self):
        r = self.rc(1, "FSS_ESWT_2607-p001-91")
        label = P.cite_label(r, self.cm)
        self.assertNotIn("쪽 없음", label)
        self.assertTrue(label.endswith("· 3. ㈏ 치료횟수·방법"), label)

    def test_codebook_summary_is_labelled(self):
        ui = gold_items()["Q19"].input
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())
        self.assertTrue(P.public_warning_text(calc).startswith(P.CODEBOOK_PREFIX))


def three_nb_counters(used=6, used_amount=420000, assumed=0, fss_part=6):
    """정답 Q09 모양(PR #17 rules/counters.py 결과): 약관 보험연도 3대비급여 합산 + 금감원 1년 전체·어깨 부위."""
    return [
        CounterStatus(counter_group="G4_3NB_MSK", period="policy_year", period_start=date(2026, 3, 10),
                      period_end=date(2027, 3, 9), used_count=used, count_limit=50, used_amount_krw=used_amount,
                      amount_limit_krw=3500000, next_review_at=11, assumed_paid_count=assumed),
        CounterStatus(counter_group="FSS_ESWT", period="fss_eswt_year", period_start=date(2026, 7, 5),
                      period_end=date(2027, 7, 4), used_count=fss_part, count_limit=12),
        CounterStatus(counter_group="FSS_ESWT", period="fss_eswt_year", period_start=date(2026, 7, 5),
                      period_end=date(2027, 7, 4), used_count=fss_part, count_limit=6, body_part="shoulder"),
    ]


def computed(amount, formula, rule_ids, warnings=(), counters=()):
    return CalcResult(amount_status="computed", amount_krw=amount, formula=formula, rule_ids=list(rule_ids),
                      warnings=list(warnings), counters=list(counters))


class FormulaShapesTest(unittest.TestCase):
    """PR #17 식 모양: 같은 날 합산(공제 한 번), 3대비급여 치료마다 공제 '(…) + (…)', 1회·1일·연간 금액 한도.
    계산 결과(CalcResult)를 직접 만들어 main(v0.3)과 PR #17 어느 쪽 계산 코드에서도 같은 것을 확인한다."""

    def test_same_day_sum_names_items(self):
        c = computed(30000, "80,000 - max(50,000, 40,000)", ["G5_NSD_OUT_DED_RATIO"])  # 정답 Q04
        visit = VisitInfo(cost_krw=50000, items=[VisitItem(treatment="outpatient_general", cost_krw=30000)])
        self.assertEqual(P.formula_text(c, visit=visit),
                         "같은 날 낸 50,000원과 30,000원을 합친 80,000원에서 공제금액 50,000원을 한 번 빼요. "
                         "공제금액은 50,000원과 80,000원의 50%인 40,000원 중 큰 금액이에요.")
        self.assertTrue(P.formula_text(c).startswith("본인이 낸 80,000원에서"))  # 항목을 모르면 합계만
        odd = VisitInfo(cost_krw=50000, items=[VisitItem(cost_krw=20000)])  # 항목 합이 식과 다르면 풀어 쓰지 않음
        self.assertTrue(P.formula_text(c, visit=odd).startswith("본인이 낸 80,000원에서"))

    def test_three_nonbenefit_per_treatment(self):
        c = computed(175000, "(100,000 - max(30,000, 30,000)) + (150,000 - max(30,000, 45,000))",
                     ["G4_3NB_MSK_DED_RATIO"])
        text = P.formula_text(c)
        self.assertIn("같은 날 받은 치료 2건은 치료마다 따로 공제해요.", text)
        self.assertIn("1번째 치료: 본인이 낸 100,000원에서 공제금액 30,000원(30,000원과 100,000원의 30%인 30,000원 중 큰 금액)을 빼면 70,000원이에요.", text)
        self.assertIn("2번째 치료: 본인이 낸 150,000원에서 공제금액 45,000원", text)
        self.assertIn("합치면 175,000원이에요.", text)
        self.assertIsNone(P.formula_text(c.model_copy(update={"amount_krw": 170000})))  # 금액이 다르면 설명 안 함
        bad = c.model_copy(update={"formula": "(100,000 - max(30,000, 30,000)) + (알 수 없음)"})
        self.assertIsNone(P.formula_text(bad))

    def test_zero_floor(self):
        """PR #17 리뷰 반영(13abe8c): 공제가 비용보다 크면 식이 'max(비용 - max(…), 0)'이다."""
        single = computed(0, "max(20,000 - max(30,000, 6,000), 0)", ["G4_3NB_MSK_DED_RATIO"])
        text = P.formula_text(single)
        self.assertIn("본인이 낸 20,000원에서 공제금액 30,000원을 빼요.", text)
        self.assertIn("보상할 금액은 0원이에요.", text)
        multi = computed(70000, "(max(20,000 - max(30,000, 6,000), 0)) + (100,000 - max(30,000, 30,000))",
                         ["G4_3NB_MSK_DED_RATIO"])
        text = P.formula_text(multi)
        self.assertIn("1번째 치료: 본인이 낸 20,000원에서 공제금액 30,000원", text)
        self.assertIn("빼면 0원이에요.", text)
        self.assertIn("합치면 70,000원이에요.", text)

    def test_cap_labels(self):
        per_visit = computed(200000, "min(500,000 - max(30,000, 150,000), 200,000)",
                             ["G4_NBD_OUT_DED_RATIO", "G4_NBD_OUT_CAP_VISIT"], ["POLICY_VISIT_CAP"])
        self.assertIn("뺀 금액 350,000원이 통원 1회당 한도 200,000원보다 많아 200,000원까지 보상해요.",
                      P.formula_text(per_visit))
        # 3대비급여 연간 금액 한도: 받은 금액을 알면 남은 금액까지(PR #17 리뷰 결정 18)
        annual = computed(10000, "min(100,000 - max(30,000, 30,000), 10,000)", ["G4_3NB_MSK_DED_RATIO"],
                          ["POLICY_ANNUAL_AMOUNT"], three_nb_counters(used=49, used_amount=3490000)[:1])
        self.assertIn("뺀 금액 70,000원이 연간 금액 한도 중 남은 금액 10,000원보다 많아 10,000원까지 보상해요.",
                      P.formula_text(annual))
        both = computed(100000, "min(min(500,000 - max(30,000, 150,000), 200,000), 100,000)",
                        ["G4_NBD_OUT_DED_RATIO", "G4_NBD_OUT_CAP_VISIT"], ["POLICY_VISIT_CAP", "POLICY_ANNUAL_AMOUNT"],
                        three_nb_counters(used_amount=3400000)[:1])
        text = P.formula_text(both)
        self.assertLess(text.index("통원 1회당 한도 200,000원"), text.index("연간 금액 한도 중 남은 금액 100,000원"))


class CounterTextTest(unittest.TestCase):
    """CalcResult.counters(PR #17)를 층을 나눠 그대로 옮긴다. 금감원 기간의 횟수를 약관 한도처럼 ①에 쓰지 않는다."""

    def setUp(self):
        self.ui = gold_items()["Q09"].input

    def q09(self, **kw):
        return computed(70000, "100,000 - max(30,000, 30,000)", ["G4_3NB_MSK_DED_RATIO"],
                        ["FSS_ESWT_APPLIES", "FSS_ESWT_PART_LIMIT"], three_nb_counters(**kw))

    def test_policy_counter_in_layer1_fss_in_layer2(self):
        c = self.q09()
        policy = P.amount_text(c, self.ui)
        self.assertIn("약관 보험연도(2026-03-10~2027-03-09) 도수치료·체외충격파치료·증식치료 합산: "
                      "이번 치료 전 6회 / 연 50회 (남은 44회), 이번 치료는 7회째", policy)
        self.assertIn("받은 보험금 420,000원 / 연 3,500,000원 (남은 3,080,000원)", policy)
        self.assertIn("증상 개선 확인이 필요한 다음 회차 11회째", policy)
        self.assertNotIn("12회", policy)        # 금감원 연 12회는 ①에 없다
        self.assertNotIn("부위당", policy)
        public = P.public_warning_text(c)
        self.assertIn(P.CODEBOOK_PREFIX + "금감원 체외충격파 기준의 1년(2026-07-05~2027-07-04) 어깨관절: "
                      "이번 치료 전 6회 / 부위당 연 6회.", public)
        self.assertIn("이번 치료 전 6회 / 연 12회.", public)
        self.assertIn(P.FSS_NOT_POLICY, public)  # 기준은 약관상 지급 거절 조건이 아님
        self.assertEqual((c.amount_status, c.amount_krw), ("computed", 70000))

    def test_managed_dosu_fiscal_counter_in_layer2(self):
        """PR #23 모양: 복지부 관리급여 도수 연간 횟수(fiscal_year)는 ②. 2026년은 시행일 7/1부터라 '1/1~12/31'을 적지 않는다."""
        c = CalcResult(amount_status="needs_input", ask_back=["ASK_BILLING_CATEGORY"], warnings=["DOSU_MANAGED_LIMIT"],
                       counters=[CounterStatus(counter_group="MOHW_DOSU", period="fiscal_year", period_start=date(2026, 7, 1),
                                               period_end=date(2026, 12, 31), used_count=15, count_limit=15)])
        ui = gold_items()["Q24"].input
        self.assertNotIn("15회", P.amount_text(c, ui))
        public = P.public_warning_text(c)
        self.assertIn(P.CODEBOOK_PREFIX + "복지부 관리급여 기준의 연간(2026-07-01~2026-12-31): 이번 치료 전 15회 / 연 15회.", public)
        self.assertNotIn("1/1~12/31", public)
        self.assertNotIn(P.FSS_NOT_POLICY, public)

    def test_unknown_paid_history(self):
        c = self.q09(used=2, used_amount=None, assumed=2)
        policy = P.amount_text(c, self.ui)
        self.assertIn("받은 보험금을 몰라 연 3,500,000원 한도 전체를 기준으로 봤어요", policy)
        self.assertIn("보상 여부를 모르는 이전 치료 2회는 보상받은 것으로 셌어요.", policy)

    def test_no_fss_note_without_fss_counts(self):
        c = CalcResult(amount_status="not_covered", reason="NC_GEN5_NONSEVERE_EXCLUDED", warnings=["FSS_ESWT_APPLIES"])
        self.assertNotIn(P.FSS_NOT_POLICY, P.public_warning_text(c))  # 정답 Q13: 금감원 횟수를 세지 않았다

    def test_visit_limit_not_counted_note(self):
        """일반 비급여 통원은 이력을 몰라도 계산하고 연 100회(5세대 비중증 100일)는 반영하지 않았다고 알린다(CONTRACT 4.8)."""
        for gid, want in (("Q01", "이전 통원 일수를 몰라 약관의 연 100일 통원 한도는 반영하지 않았어요."),
                          ("Q10", "이전 통원 횟수를 몰라 약관의 연 100회 통원 한도는 반영하지 않았어요.")):
            known = gold_items()[gid].input                        # 정답은 '이전 치료 없음'([])
            unknown = known.model_copy(update={"history": None})
            versions = P.load_versions()
            c = calculate(P.build_calc_input(unknown, P.select_version(unknown.certificate, versions), versions),
                          P.load_rules())
            self.assertEqual(c.amount_status, "computed", gid)
            self.assertIn(want, P.amount_text(c, unknown), gid)
            self.assertNotIn("반영하지 않았어요", P.amount_text(c, known), gid)

    def test_prompt_gets_layered_counter_text(self):
        user = P.build_user_prompt(self.ui, self.q09(), [], {}, "KB_4G_2602")
        self.assertIn('"counters_policy"', user)
        self.assertIn("주의점만, 금액 계산에 반영하지 않음", user)
        self.assertNotIn('"counter_group"', user)  # 날것 카운터(코드 이름·기간 종류)를 주지 않음

    def test_llm_counts_and_layer_mixing_dropped(self):
        c = self.q09()
        counts = P.allowed_counts(c, self.ui, [P.counter_line(x) for x in c.counters])
        text, dropped = P.drop_unsupported_amounts("남은 횟수는 5회예요. 이번 치료 전 6회를 보상받았어요. 이번이 7번째예요.",
                                                   set(), None, counts)
        self.assertEqual(text, "이번 치료 전 6회를 보상받았어요. 이번이 7번째예요.")
        self.assertEqual(dropped, ["남은 횟수는 5회예요."])
        text, dropped = P.drop_layer_mixing("policy_amount", "금감원 기준상 부위당 6회를 넘었어요. 3대비급여 조항이 근거예요.")
        self.assertEqual(text, "3대비급여 조항이 근거예요.")
        text, dropped = P.drop_layer_mixing(
            "public_caution", "금감원 기준을 넘어 보험금이 지급되지 않아요. 금감원 기준을 넘으면 분쟁 시 인정되지 않을 수 있어요.")
        self.assertEqual(text, "금감원 기준을 넘으면 분쟁 시 인정되지 않을 수 있어요.")
        self.assertEqual(len(dropped), 1)
        text, _ = P.drop_layer_mixing("public_caution", "금감원 기준은 부위당 연 6회예요. 5세대 약관에서는 개선 확인이 필요해요.")
        self.assertEqual(text, "금감원 기준은 부위당 연 6회예요.")
        # Q24 실제 출력: 복지부 관리급여 횟수를 ①에 약관 근거로 쓰고, needs_input인데 보장이 어렵다고 판단했다
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_BILLING_CATEGORY"])
        text, _ = P.drop_layer_mixing("policy_amount", "16번째 치료는 급여로 청구할 수 없습니다. 영수증 칸을 봐야 해요.")
        self.assertEqual(text, "영수증 칸을 봐야 해요.")
        text, dropped = P.drop_status_conflicts("따라서 실손보험에서 보장받기 어려울 것으로 보입니다. 보장이 어려울 수 있어요.", needs)
        self.assertEqual((text, len(dropped)), ("보장이 어려울 수 있어요.", 1))  # 가능성으로 말한 문장은 남김
        text, dropped = P.drop_status_conflicts("이번 치료는 보상되지 않아요.", c)  # 계산은 computed
        self.assertEqual((text, len(dropped)), ("", 1))
        nc = CalcResult(amount_status="not_covered", reason="NC_POLICY_EXCLUSION")
        self.assertEqual(P.drop_status_conflicts("이번 치료는 보상되지 않아요.", nc), ("이번 치료는 보상되지 않아요.", []))


class FatigueInputTest(unittest.TestCase):
    """약속 v0.4 simple_fatigue(PR #17, 정답 Q17). 질문 문장에서 후보만 찾고, 판정은 calculate()가 질환 코드로 한다."""

    def setUp(self):
        use_fake_embedding(self)
        self.llm = FakeLLM()
        for p in [patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", self.llm)]:
            p.start()
            self.addCleanup(p.stop)
        self.gold = gold_items()

    def test_purpose_phrases_suggest(self):
        for q in ("피로 풀려고 도수치료 받았어요.", "단순한 피로를 풀기 위한 치료였어요.",
                  "업무나 일상에 지장이 없는 피로 해소 목적이에요.", self.gold["Q17"].input.question):
            s = P.fatigue_signal(q)
            self.assertEqual(s.kind, "suggest", q)
            self.assertEqual(s.code, "simple_fatigue" if V04 else None, q)  # v0.4 전에는 코드를 제안하지 않음

    def test_fatigue_word_alone_does_not_decide(self):
        for q in ("목 디스크로 아파서 도수치료 받았는데 피로도 풀렸어요.", "만성피로 증후군 진단을 받고 치료했어요.",
                  "요즘 피곤해요. 어깨가 결려서 도수치료 받았어요.", "피곤한 날이 많아요. 도수치료 받았어요."):
            s = P.fatigue_signal(q)
            self.assertEqual((s.kind, s.code), ("ambiguous", None), q)
        self.assertIsNone(P.fatigue_signal("발 피로골절로 체외충격파를 받았어요."))
        self.assertIsNone(P.fatigue_signal("어깨 체외충격파 15만원 냈어요."))

    def test_q17_answer_keeps_calc_status_and_asks(self):
        """단순 피로가 확인되기 전(질환 코드 없음). 정답 Q17은 c54be31부터 simple_fatigue가 들어 있어,
        정답 파일에 기대지 않고 질환 칸을 비운 합성 입력을 만든다."""
        q17 = self.gold["Q17"].input
        ui = q17.model_copy(update={"visit": q17.visit.model_copy(update={"disease": None, "disease_text": None}),
                                    "filled_from_text": []})
        expected = PipelineTest.direct_calc(self, ui)
        a = P.answer(ui, FINAL)
        self.assertEqual((a.shown_status, a.shown_amount_krw), (expected.amount_status, expected.amount_krw))
        self.assertNotEqual(a.shown_status, "not_covered")      # '피로'라는 말만으로 면책하지 않음
        self.assertNotEqual(a.calc.reason, "NC_POLICY_EXCLUSION")
        self.assertIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)  # ③: 확인 전이라 판정하지 않았음
        self.assertIn("ASK_DISEASE", a.ask_back)
        self.assertIsNone(ui.visit.disease)                     # 입력을 바꾸지 않음

    def test_no_note_without_fatigue(self):
        a = P.answer(self.gold["Q07"].input, FINAL)
        self.assertNotIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)
        self.assertNotIn(P.FATIGUE_AMBIGUOUS, a.layers[2].text)

    @unittest.skipUnless(V04, "약속 v0.4(PR #17) 병합 뒤에 확인")
    def test_confirmed_simple_fatigue_is_not_covered_by_calc(self):
        q17 = self.gold["Q17"].input
        ui = q17.model_copy(update={"visit": q17.visit.model_copy(update={"disease": "simple_fatigue"}),
                                    "filled_from_text": ["visit.disease"]})
        for case in (ui, self.gold["Q17"].input):  # 합성 입력과 지금 정답 Q17(c54be31: simple_fatigue 포함)
            a = P.answer(case, FINAL)
            expected = PipelineTest.direct_calc(self, case)
            self.assertEqual((a.shown_status, a.shown_amount_krw), (expected.amount_status, expected.amount_krw))
            self.assertEqual((a.shown_status, a.calc.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
            self.assertNotIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)
            self.assertNotIn("ASK_DISEASE", a.ask_back)

    def q17_with(self, disease):
        """정답 Q17(6/20 비급여 도수, '피로 풀려고')에 비용 8만 원을 넣고 질환 칸만 바꾼 합성 입력."""
        q17 = self.gold["Q17"].input
        return q17.model_copy(update={"visit": q17.visit.model_copy(update={"disease": disease, "cost_krw": 80000})})

    @unittest.skipUnless(V04, "약속 v0.4(PR #17) 병합 뒤에 확인")
    def test_unconfirmed_fatigue_amount_is_conditional(self):
        """10/26: 화면에서 '모르겠어요'면 50,000원이 확정처럼 보였다. 상태·금액은 calculate() 그대로 두고,
        ①은 '질환 치료라면 50,000원 / 단순 피로였다면 보상하지 않음'을 둘 다 계산 코드 결과로 말한다."""
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="이번 도수치료는 보장됩니다. 3대비급여 표가 근거예요.",
                                         source_ids=[])])
        with patch.object(P, "_call_llm", llm):
            ui = self.q17_with(None)
            a = P.answer(ui, FINAL)
        expected = PipelineTest.direct_calc(self, ui)
        self.assertEqual((a.shown_status, a.shown_amount_krw), (expected.amount_status, expected.amount_krw))
        self.assertEqual((a.shown_status, a.shown_amount_krw), ("computed", 50000))  # 금액을 덮어쓰지 않음
        policy = a.layers[0].text
        self.assertTrue(policy.startswith("치료 목적이 확인되지 않아 보상 여부를 아직 정하지 않았어요."))
        self.assertIn("진단받은 질환·통증 치료였다면 약관상 예상 금액은 50,000원이에요.", policy)
        self.assertIn("단순한 피로를 풀려는 치료였다면 약관의 '보상하지 않는 사항'이라 보상하지 않아요.", policy)
        self.assertNotIn("약관상 예상 금액은 50,000원이에요.\n", policy)        # 조건 없는 단정 문장이 없음
        self.assertNotIn("보장됩니다", policy)                                     # LLM의 보장 단정은 뺌
        self.assertIn("3대비급여 표가 근거예요.", policy)
        self.assertTrue(any(c.page_pdf in (83, 84) and c.doc_id == "KB_4G_2602" for c in a.layers[0].citations))  # 면책 조항
        self.assertIn("ASK_DISEASE", a.ask_back)
        self.assertIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)
        self.assertIn("[확인 전 조건]", llm.calls[-1][1])

    @unittest.skipUnless(V04, "약속 v0.4(PR #17) 병합 뒤에 확인")
    def test_confirmed_conditions_keep_normal_answer(self):
        """조건 충족(단순 피로) → not_covered, 불충족(질환 치료 확인) → 기존 금액 답변 그대로. 둘 다 확인 안내·되묻기 없음."""
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="이번 도수치료는 보장됩니다.", source_ids=[])])
        with patch.object(P, "_call_llm", llm):
            yes = P.answer(self.q17_with("simple_fatigue"), FINAL)
            no = P.answer(self.q17_with("other"), FINAL)
        self.assertEqual((yes.shown_status, yes.calc.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
        self.assertEqual((no.shown_status, no.shown_amount_krw), ("computed", 50000))
        self.assertTrue(no.layers[0].text.startswith("약관상 예상 금액은 50,000원이에요."))
        self.assertIn("이번 도수치료는 보장됩니다.", no.layers[0].text)          # 확인된 계산이면 LLM 보장 문장을 남김
        self.assertNotIn("[확인 전 조건]", llm.calls[-1][1])
        for a in (yes, no):
            self.assertNotIn("ASK_DISEASE", a.ask_back)
            self.assertNotIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)


class GenerationScopedDocTest(unittest.TestCase):
    """CONTRACT 4.1: 금융위 5세대 Q&A는 5세대에만 근거로 쓴다. 실제 Q08(4세대 26.02 증식치료)의 ②에 Q&A 2번이 인용됐다."""

    FSC_Q2 = "FSC_GEN5_QA_2605-p002-02"  # 2번: 5세대 비중증 근골격계 제외(증식치료·도수치료 등)

    def setUp(self):
        use_fake_embedding(self)
        for p in [patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", FakeLLM())]:
            p.start()
            self.addCleanup(p.stop)
        self.gold = gold_items()
        self.cm = {c.chunk_id: c for c in S.load_chunks()}

    def test_scope_comes_from_rule_table(self):
        scoped = P.public_doc_generations()
        self.assertEqual(scoped, {"FSC_GEN5_QA_2605": frozenset({5})})   # 규칙표 FSC_G5_MANAGED_BENEFIT의 적용 판 = 5세대
        self.assertTrue(P.fits_generation("FSC_GEN5_QA_2605", 5))
        self.assertFalse(P.fits_generation("FSC_GEN5_QA_2605", 4))
        self.assertFalse(P.fits_generation("FSC_GEN5_QA_2605", None))    # 판을 모르면 세대 전용 문서는 쓰지 않음
        for doc in ("FSS_ESWT_2607", "FSS_MANUAL_2601", "MOHW_MANUAL_QA_2607", "FSS_CASE_157"):
            self.assertTrue(P.fits_generation(doc, 4) and P.fits_generation(doc, 5) and P.fits_generation(doc, None), doc)

    def answer_with_fsc_candidate(self, gid):
        """search()가 금융위 Q&A 2번을 공개 기준 후보 1순위로 돌려줄 때(실제 Q08 검색 결과)의 answer()."""
        real_search = S.search
        c = self.cm[self.FSC_Q2]
        fsc = RetrievedChunk(rank=1, chunk_id=c.chunk_id, doc_id=c.doc_id, layer=c.layer, page_pdf=c.page_pdf)

        def fake_search(query, doc_id, visit_date, config, **kw):
            rs = real_search(query, doc_id, visit_date, config, **kw)
            return [fsc] + [r.model_copy(update={"rank": r.rank + 1}) for r in rs if r.chunk_id != fsc.chunk_id]

        real_select = P.select_evidence
        self.public_pool = []

        def spy_select(candidates, chunk_map, calc, terms, k, public_candidates=None, **kw):
            self.public_pool = [r.chunk_id for r in (public_candidates or [])]
            return real_select(candidates, chunk_map, calc, terms, k, public_candidates, **kw)

        with patch.object(P, "search", fake_search), patch.object(P, "select_evidence", spy_select):
            return P.answer(self.gold[gid].input, FINAL)

    def test_gen4_does_not_cite_gen5_qa(self):
        a = self.answer_with_fsc_candidate("Q08")  # 4세대 26.02 증식치료
        self.assertEqual(a.doc_id, "KB_4G_2602")
        self.assertNotIn(self.FSC_Q2, self.public_pool)                          # 근거 후보에서 빠짐
        self.assertNotIn(self.FSC_Q2, [r.chunk_id for r in a.search_scope.retrieved])
        self.assertFalse(any(c.doc_id == "FSC_GEN5_QA_2605" for l in a.layers for c in l.citations))
        self.assertTrue(self.public_pool)                                         # 다른 공개 기준 후보는 남음
        self.assertNotIn("FSC_GEN5_QA_2605", a.search_scope.doc_ids_searched)
        self.assertIn("FSS_MANUAL_2601", a.search_scope.doc_ids_searched)       # 다른 공개 기준은 그대로
        self.assertEqual((a.shown_status, a.shown_amount_krw), ("computed", 140000))

    def test_gen5_keeps_gen5_qa(self):
        """5세대에서는 금융위 Q&A가 근거 후보로 그대로 넘어간다. 최종 근거로 뽑힐지는 기존 근거 고르기(계산 근거 쪽 우선)가
        정한다(Q14는 계산 근거인 복지부 안내가 먼저라 실제 출력에서도 복지부를 인용했다)."""
        a = self.answer_with_fsc_candidate("Q14")  # 5세대 비중증 도수치료
        self.assertEqual(a.doc_id, "KB_5G_2607")
        self.assertEqual(self.public_pool[0], self.FSC_Q2)
        self.assertIn("FSC_GEN5_QA_2605", a.search_scope.doc_ids_searched)
        self.assertEqual((a.shown_status, a.calc.reason), ("not_covered", "NC_GEN5_NONSEVERE_EXCLUDED"))


class GuardInFlowTest(unittest.TestCase):

    def setUp(self):
        use_fake_embedding(self)
        layers = [
            DraftLayer(layer="policy_amount", text="약관 표에 따라 계산돼요 [2] (약관 52-53쪽).", source_ids=[]),
            DraftLayer(layer="public_caution", text="청구 서류를 꼭 챙기세요 [1].", source_ids=[1]),  # 근거가 약관뿐
            DraftLayer(layer="unknown", text="2023년 기준은 알 수 없어요.", source_ids=[]),          # 지어낸 연도
        ]
        self.llm = FakeLLM(layers=layers)
        for p in [patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", self.llm)]:
            p.start()
            self.addCleanup(p.stop)

    def test_guards_in_answer(self):
        a = P.answer(gold_items()["Q07"].input, FINAL)
        policy, public, unknown = a.layers
        self.assertNotIn("52-53쪽", policy.text)
        r2 = a.search_scope.retrieved[1]
        self.assertTrue(any(c.chunk_id == r2.chunk_id for c in policy.citations))  # [2]가 인용으로 들어감
        self.assertNotIn("청구 서류", public.text)               # 약관 근거만 있는 ② 문장은 뺌
        documents = P.load_documents()
        has_public_docs = any(documents[d].layer != "policy" for d in a.search_scope.doc_ids_searched)
        if has_public_docs:  # PR #10 뒤: 외부기준이 검색 대상이면 '원문이 없다'고 하지 않는다
            self.assertNotIn(P.NO_PUBLIC_DOCS, public.text)
        else:                # 외부기준 원문이 없으면 그 사실을 적는다
            self.assertIn(P.NO_PUBLIC_DOCS, public.text)
        self.assertTrue(all(c.layer != "policy" for c in public.citations))
        self.assertNotIn("2023년", unknown.text)
        self.assertEqual((a.shown_status, a.shown_amount_krw), ("computed", 50000))


    def test_guards_without_public_documents(self):
        """공개 기준을 검색하지 않아도 약관만 근거로 든 ② 문장을 제거한다."""
        config = FINAL.model_copy(update={"index_layers": ["policy"]})
        a = P.answer(gold_items()["Q07"].input, config)
        public = a.layers[1]
        self.assertTrue(a.search_scope.doc_ids_searched)
        documents = P.load_documents()
        self.assertTrue(all(documents[d].layer == "policy" for d in a.search_scope.doc_ids_searched))
        self.assertIn(P.NO_PUBLIC_DOCS, public.text)
        self.assertNotIn("청구 서류", public.text)
        self.assertFalse(public.citations)
        self.assertEqual(a.calc.amount_krw, a.shown_amount_krw)


if __name__ == "__main__":
    unittest.main()
