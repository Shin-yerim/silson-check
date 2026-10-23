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
from schemas import (
    ASK_TEMPLATES, AnswerDraft, DraftLayer, ExperimentConfig, GoldItem, RetrievedChunk, UserInput, VersionPick, VisitItem,
    read_jsonl,
)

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

    def test_calc_not_supported_is_not_converted(self):
        # 아직 계산하지 않는 범위의 예: 같은 날 치료가 다른 항목(일반 외래 + 체외충격파). 정답 30문항에는 이제 이런 문항이 없다
        # (rules/same-day-items에서 Q13이 not_covered로 계산되도록 바뀜).
        q10 = self.gold["Q10"].input
        extra = VisitItem(treatment="eswt", body_parts=["shoulder"], cost_krw=50000, billing_category="nonbenefit")
        ui = q10.model_copy(update={"visit": q10.visit.model_copy(update={"items": [extra]})})
        with self.assertRaises(CalcNotSupported):
            self.direct_calc(ui)
        with self.assertRaises(CalcNotSupported):
            P.answer(ui, FINAL)
        self.assertEqual(self.llm.calls, [])

    def test_team_gold_30_status_matches_calculate(self):
        """정답 30문항: answer()의 상태·금액은 calculate()와 같고, 계산이 멈추면 answer()도 같은 예외로 멈춘다."""
        outcome = {"same_as_calc": 0, "calc_not_supported": 0, "out_of_scope_by_version": 0, "match_gold": 0}
        for gid, g in self.gold.items():
            ui = g.input
            pick = P.select_version(ui.certificate, P.load_versions())
            if pick.status in ("unsupported", "not_found"):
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
        q03 = P.formula_text(self.calc_of("Q03"))  # 한도가 걸린 식 min(…, 200,000)
        self.assertIn("뺀 금액 300,000원이 한도 200,000원보다 많아 200,000원까지 보상해요.", q03)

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
