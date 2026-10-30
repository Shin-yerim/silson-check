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
from schemas import CalcResult, CounterStatus, DiseaseCode, Evidence, VisitInfo, pages_overlap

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


class FakeVerifier:
    """의미 검증 가짜. verdicts(문장 일부 → 판정)에 맞는 문장만 그 판정, 나머지는 supported. error면 예외.
    sources(문장 일부 → 출처)가 없으면 근거 조각이 있으면 evidence, 없으면 calc_result.
    quotes(문장 일부 → quote)가 없으면 evidence는 첫 근거 조각 원문의 앞부분, calc_result는 마지막 계산·안내 문장
    (보험사 심사 안내), user_input은 질문 앞부분(모두 실제로 있는 글)."""

    def __init__(self, verdicts=None, error=None, quotes=None, sources=None):
        self.verdicts, self.error, self.quotes, self.calls = dict(verdicts or {}), error, dict(quotes or {}), []
        self.sources = dict(sources or {})

    def __call__(self, items, context):
        self.calls.append((items, context))
        if self.error:
            raise self.error
        out = []
        for it in items:
            verdict = next((v for k, v in self.verdicts.items() if k in it["sentence"]), "supported")
            source = next((v for k, v in self.sources.items() if k in it["sentence"]),
                          "evidence" if it["evidence"] else "calc_result")
            default = {"evidence": it["evidence"][0]["text"][:40] if it["evidence"] else "",
                       "calc_result": (context.get("calc_facts") or [""])[-1],
                       "user_input": (context.get("question") or "")[:20]}[source]
            quote = next((q for k, q in self.quotes.items() if k in it["sentence"]), default)
            out.append({"id": it["id"], "verdict": verdict, "reason": "가짜 판정", "source": source,
                        "quote": quote if verdict == "supported" else ""})
        return out


_module_patches = []
_real_verifier = P._call_verifier  # 실제 함수도 ChatOpenAI를 mock하여 입출력 계약만 검사한다.


def setUpModule():
    # answer()가 부르는 의미 검증도 가짜로(유료 API를 부르지 않음). 판정을 바꾸는 테스트는 따로 patch한다
    p = patch.object(P, "_call_verifier", FakeVerifier())
    p.start()
    _module_patches.append(p)


def tearDownModule():
    for p in _module_patches:
        p.stop()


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
        # 숫자 없는 정상 문장은 [1]로, 거짓 금액 문장은 [2]로 인용한다. 빠진 문장의 근거는 인용에 남지 않는다.
        self.llm.layers = [
            DraftLayer(layer="policy_amount",
                       text="이번 치료는 999,999원을 받으실 수 있어요 [2]. 도수치료 내용은 3대비급여 표에 정리되어 있어요 [1].",
                       source_ids=[1, 2]),
            DraftLayer(layer="public_caution", text="", source_ids=[]),
            DraftLayer(layer="unknown", text="병원의 진단 내용은 확인할 수 없어요.", source_ids=[]),
        ]
        # 이 검사는 LLM에서 제거된 문장의 고아 인용만 검사한다. 별도 BM25로
        # 검증된 제한 근거의 추가는 test_restrictions에서 검사한다.
        with patch.object(P, "_restriction_layers", side_effect=lambda layers, *args: layers):
            a = P.answer(self.gold["Q07"].input, FINAL)
        by_id = {c.chunk_id: c for c in S.load_chunks()}
        ranked = [r.chunk_id for r in a.search_scope.retrieved]
        self.assertEqual([by_id[ranked[0]].layer, by_id[ranked[1]].layer], ["policy", "policy"])  # 두 문장 모두 ①에 맞는 근거
        retrieved = set(ranked)
        cites = [c for l in a.layers for c in l.citations if c.chunk_id]
        self.assertNotIn("999,999", a.layers[0].text)
        self.assertIn("3대비급여 표에 정리되어", a.layers[0].text)
        self.assertEqual({c.chunk_id for c in cites}, {ranked[0]})  # 남은 문장의 근거만, 빠진 문장의 [2]는 없음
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
        print(f"\n[정답 {len(self.gold)}문항] {outcome}")
        self.assertEqual(sum(v for k, v in outcome.items() if k != "match_gold"), len(self.gold))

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
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="이번 도수치료는 보장됩니다 [1]. 3대비급여 표가 근거예요 [1].",
                                         source_ids=[1])])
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
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="이번 도수치료는 보장됩니다 [1].", source_ids=[1])])
        with patch.object(P, "_call_llm", llm):
            yes = P.answer(self.q17_with("simple_fatigue"), FINAL)
            no = P.answer(self.q17_with("other"), FINAL)
        self.assertEqual((yes.shown_status, yes.calc.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
        self.assertEqual((no.shown_status, no.shown_amount_krw), ("computed", 50000))
        self.assertTrue(no.layers[0].text.startswith("약관상 예상 금액은 50,000원이에요."))
        self.assertIn("이번 도수치료는 보장됩니다.", no.layers[0].text)          # 확인된 계산이면 LLM 보장 문장을 남김(문장 근거 [1])
        self.assertNotIn("[확인 전 조건]", llm.calls[-1][1])
        for a in (yes, no):
            self.assertNotIn("ASK_DISEASE", a.ask_back)
            self.assertNotIn(P.FATIGUE_UNCONFIRMED, a.layers[2].text)


class CoverageClaimConflictTest(unittest.TestCase):
    """10/26 고난도 평가(로컬 hard20)의 실제 출력. 계산 상태와 모순되는 보장·거절 단정을 뺀다.

    - H16: 단순 피로 확인 전(①이 조건부)인데 '이번 도수치료에 대해 보장되는 금액은 50,000원입니다.'가 남았다
    - H14: needs_input(입원·통원 모름)인데 '해당 치료에 대한 보험금 지급은 불가능할 것으로 보입니다.'가 남았다
    """

    COMPUTED = CalcResult(amount_status="computed", amount_krw=50000, formula="80,000 - max(30,000, 24,000)")
    NEEDS = CalcResult(amount_status="needs_input", ask_back=["ASK_VISIT_TYPE"])
    NOT_COVERED = CalcResult(amount_status="not_covered", reason="NC_POLICY_EXCLUSION")

    AFFIRM = [
        "이번 도수치료에 대해 보장되는 금액은 50,000원입니다.",   # H16 실제
        "보상받으실 금액은 50,000원이에요.",
        "보험금은 50,000원이 나옵니다.",
        "이번 치료는 실손 보장 대상입니다.",
        "50,000원이 지급됩니다.",
        "따라서 최종적으로 50,000원이 보장됩니다.",
    ]
    DENY = [
        "해당 치료에 대한 보험금 지급은 불가능할 것으로 보입니다.",  # H14 실제
        "이번 치료는 보상받기 어렵습니다.",
        "실손 보상 대상이 아닙니다.",
        "보험금이 나오지 않습니다.",
        "보험금 지급이 안 됩니다.",
        "이 치료는 보상에서 제외됩니다.",
    ]
    HEDGED = [  # 가능성·조건으로 말한 문장, 판단 보류 문장은 어느 상태에서도 남긴다
        "단순한 피로 해소가 목적이었다면 보상되지 않을 수 있어요.",
        "치료 목적에 따라 보상 여부가 달라질 수 있어요.",
        "보장되는지는 입원·통원 여부를 알아야 판단할 수 있어요.",
        "비중증이면 보상에서 제외될 수 있습니다.",
    ]

    def test_unconfirmed_condition_drops_affirm_and_deny(self):
        for s in self.AFFIRM + self.DENY:
            text, dropped = P.drop_status_conflicts(s, self.COMPUTED, condition_unconfirmed=True)
            self.assertEqual((text, len(dropped)), ("", 1), s)

    def test_needs_input_drops_affirm_and_deny(self):
        for s in self.AFFIRM + self.DENY:
            text, dropped = P.drop_status_conflicts(s, self.NEEDS)
            self.assertEqual((text, len(dropped)), ("", 1), s)

    def test_confirmed_states_keep_consistent_claims(self):
        for s in self.AFFIRM:  # 계산이 확정한 보장은 그대로
            self.assertEqual(P.drop_status_conflicts(s, self.COMPUTED), (s, []), s)
        for s in self.DENY:    # 계산 상태가 보상 안 됨이면 거절 문장은 그대로
            self.assertEqual(P.drop_status_conflicts(s, self.NOT_COVERED), (s, []), s)
        for s in self.DENY:    # 계산은 금액이 나왔는데 거절 단정은 뺀다
            self.assertEqual(len(P.drop_status_conflicts(s, self.COMPUTED)[1]), 1, s)
        for s in self.AFFIRM:  # 보상 안 됨인데 보장 단정은 뺀다
            self.assertEqual(len(P.drop_status_conflicts(s, self.NOT_COVERED)[1]), 1, s)

    def test_hedged_sentences_are_kept(self):
        for calc, unconfirmed in ((self.COMPUTED, True), (self.NEEDS, False), (self.COMPUTED, False)):
            for s in self.HEDGED:
                self.assertEqual(P.drop_status_conflicts(s, calc, condition_unconfirmed=unconfirmed), (s, []), s)

    def test_condition_reaches_only_its_clause(self):
        """조건은 그 절과 조건으로 끝난 바로 뒤 절에만 걸린다. 실제 Q16(needs_input, 4세대 무릎 주사) 출력의 뒤 절은 거절 단정이다."""
        q16 = "약관에 따르면, 비급여 치료는 상해 또는 질병으로 인한 경우에 보상되지만, 3대 비급여에 해당하는 치료는 보상되지 않습니다."
        self.assertEqual(P.coverage_claims(q16), {"deny"})
        self.assertEqual(len(P.drop_status_conflicts(q16, self.NEEDS)[1]), 1)
        for s in ("단순한 피로를 풀려는 치료였다면, 보상하지 않아요.", "산정특례 대상인 경우에는, 보상받을 수 있어요."):
            self.assertEqual(P.coverage_claims(s), set(), s)

    def test_covered_but_not_calculated_keeps_affirm(self):
        """5세대 관리급여 도수(NCALC_BENEFIT_OUTPATIENT)는 계산이 '보상되지만 금액은 계산하지 않음'으로 정했다."""
        benefit = CalcResult(amount_status="not_calculated", reason="NCALC_BENEFIT_OUTPATIENT")
        out_of_range = CalcResult(amount_status="not_calculated", reason="NCALC_OUT_OF_CALC_RANGE")
        s = "관리급여로 받은 도수치료는 급여로 보상돼요."
        self.assertEqual(P.drop_status_conflicts(s, benefit), (s, []))
        self.assertEqual(len(P.drop_status_conflicts(s, out_of_range)[1]), 1)
        self.assertEqual(len(P.drop_status_conflicts("보험금 지급은 불가능합니다.", benefit)[1]), 1)

    def test_exclusion_explanation_kept_when_not_covered(self):
        s = "약관의 '보상하지 않는 사항'에 해당해 이번 치료는 보상되지 않습니다."
        self.assertEqual(P.drop_status_conflicts(s, self.NOT_COVERED), (s, []))


class FailClosedClaimTest(unittest.TestCase):
    """Fail-Closed 1차(D1·D2·D5·D7). 10/26 고난도 평가(로컬 hard20)의 실제 출력 문장과 그 변형.

    - D1: ①의 LLM 문장은 금액·횟수·비율·한도 숫자를 쓰지 않는다(금액·횟수는 코드 문장만)
    - D2: ②의 LLM 문장 숫자는 그 문장이 인용한 공개 기준 조각 원문에 있어야 한다(약관 조각은 ② 근거가 아님)
    - D5: '사례가 있다', '약관 근거는 …' 같은 출처 주장은 그 문장이 맞는 종류의 문서를 인용해야 한다
    - D7: 계산 방법을 풀어 쓴 LLM 문장은 층과 관계없이 뺀다(계산 설명은 코드 formula_text만)
    """

    POLICY, ESWT_RULE, MANUAL_STD, CASE = ("KB_4G_2602-p079-02", "FSS_ESWT_2607-p001-06", "FSS_MANUAL_2601-p001-01",
                                           "FSS_CASE_072-p001-02")

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}
        self.retrieved = [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id, layer=self.cm[cid].layer,
                                         page_pdf=self.cm[cid].page_pdf, page_pdf_end=self.cm[cid].page_pdf_end)
                          for i, cid in enumerate([self.POLICY, self.ESWT_RULE, self.MANUAL_STD, self.CASE], 1)]
        self.scope = P.SearchScope(reference_date=date(2026, 9, 10), doc_id="KB_4G_2602", layers=["policy", "fss_standard"],
                                   doc_ids_searched=["KB_4G_2602", "FSS_ESWT_2607", "FSS_MANUAL_2601", "FSS_CASE_072"],
                                   top_k=5, retrieved=self.retrieved)
        self.calc = CalcResult(amount_status="computed", amount_krw=50000, formula="80,000 - max(30,000, 24,000)",
                               coverage="three_nonbenefit")

    def layers(self, policy="", public="", unknown="", calc=None, policy_ids=(), public_ids=()):
        draft = AnswerDraft(amount_status="computed", amount_krw=1, layers=[
            DraftLayer(layer="policy_amount", text=policy, source_ids=list(policy_ids)),
            DraftLayer(layer="public_caution", text=public, source_ids=list(public_ids)),
            DraftLayer(layer="unknown", text=unknown, source_ids=[])])
        calc = calc or self.calc
        allowed = P.allowed_amounts(calc, gold_items()["Q07"].input, [c.text for c in self.cm.values()
                                                                      if c.chunk_id in {r.chunk_id for r in self.retrieved}])
        layers, dropped = P.assemble_layers(draft, calc, self.retrieved, self.cm, self.scope, allowed)
        return {l.layer: l.text for l in layers}, dropped

    def test_h16_amount_restatements_dropped(self):
        """H16 실제 출력. 확인 전이 아니어도 ①의 LLM 금액 문장은 코드 금액 문장과 겹치므로 뺀다(표현을 바꿔도)."""
        bad = ["이번 도수치료에 대해 보장 여부는 확인되었으며, 지급될 보험금은 50,000원입니다.",
               "따라서 최종 지급액은 50,000원이 됩니다.", "보험금으로 5만 원을 받게 돼요.", "환급액은 5만원이에요."]
        out, _ = self.layers(policy=" ".join(bad) + " 도수치료 보장 내용은 3대비급여 표에 있어요 [1].", policy_ids=[1])
        for s in bad:
            self.assertNotIn(s, out["policy_amount"])
        self.assertIn("도수치료 보장 내용은 3대비급여 표에 있어요", out["policy_amount"])
        self.assertTrue(out["policy_amount"].startswith("약관상 예상 금액은 50,000원이에요."))  # 금액은 코드 문장

    def test_h10_calc_method_and_total_dropped(self):
        out, dropped = self.layers(policy="총 비용은 140,000원이 보장됩니다. 따라서 두 부위의 치료비를 합산하여 계산한 결과입니다. "
                                          "어깨와 팔꿈치는 각각 7회로 봐요. 어깨와 팔꿈치 치료는 3대비급여 조항을 따라요 [1].",
                                   policy_ids=[1])
        self.assertNotIn("140,000원이 보장", out["policy_amount"])
        self.assertNotIn("합산하여 계산한 결과", out["policy_amount"])
        self.assertNotIn("각각 7회로", out["policy_amount"])         # ①의 횟수는 인용한 약관 원문에 있어야(D1)
        self.assertIn("3대비급여 조항을 따라요", out["policy_amount"])
        self.assertTrue(any("합산하여 계산" in d for d in dropped))

    def test_h11_h17_policy_count_in_public_dropped(self):
        """H11·H17 실제 출력: ②에 약관 횟수('연간 50회까지 보장')를 공개 기준을 인용하며 썼다. 인용 조각에 '50회'가 없다."""
        out, _ = self.layers(public="도수치료는 연간 50회까지 보장되며, 10회 단위로 증상의 개선 확인이 필요합니다 [3]. "
                                    "체외충격파 치료는 연간 50회까지 보장되지만, 치료의 적정성 기준이 있습니다 [2]. "
                                    "금감원 기준에 따르면 체외충격파 치료는 연간 12회, 부위당 6회로 제한되어 있습니다 [2].",
                             public_ids=[2, 3])
        self.assertNotIn("50회", out["public_caution"])
        self.assertIn("연간 12회, 부위당 6회로 제한되어 있습니다", out["public_caution"])  # 인용 조각 원문에 있는 숫자는 남김

    def test_public_number_needs_public_chunk_citation(self):
        """②의 숫자가 약관 조각에만 있으면(약관 인용) 남기지 않는다. 문장에 근거 번호가 없으면 층의 번호로 대신하지 않는다(D3)."""
        out, _ = self.layers(public="공제금액은 1회당 3만원과 30% 중 큰 금액이에요 [1].", public_ids=[1, 2])
        self.assertNotIn("3만원", out["public_caution"])
        out, _ = self.layers(public="금감원 기준은 부위당 6회까지 봐요.", public_ids=[2])  # 문장 번호 없음: 층 번호로 통과시키지 않음(D3)
        self.assertNotIn("부위당 6회까지 봐요", out["public_caution"])
        out, _ = self.layers(public="금감원 기준은 부위당 6회까지 봐요 [2].", public_ids=[2])
        self.assertIn("부위당 6회까지 봐요", out["public_caution"])

    def test_h20_unsupported_case_existence_dropped(self):
        """H20 이전 실행: ③ 'MRI 치료에 대한 분쟁 사례는 있지만…'. 수집 사례에 MRI가 없고 사례 인용도 없다."""
        out, _ = self.layers(unknown="MRI 치료에 대한 분쟁 사례는 있지만, 특정 사례가 모든 경우에 적용되는 것은 아닙니다. "
                                     "MRI 비급여 진료에 대한 분쟁 사례는 확인할 수 없습니다.")
        self.assertNotIn("분쟁 사례는 있지만", out["unknown"])
        self.assertIn("분쟁 사례는 확인할 수 없습니다", out["unknown"])  # 없다고 말하는 문장은 남김
        out, _ = self.layers(public="무릎 주사 분쟁 사례에서는 특약 가입 여부가 쟁점이었어요 [4].", public_ids=[4])
        self.assertIn("분쟁 사례에서는 특약 가입 여부가 쟁점", out["public_caution"])  # 사례를 인용하면 남김

    def test_h20_case_claim_checked_per_clause(self):
        """H20: 한 절의 부정('…것은 아닙니다')이 다른 절의 사례 존재 주장('분쟁 사례는 있지만')을 면제하면 안 된다."""
        cases = {  # 문장: 남아야 하는지(사례 인용 없음)
            "MRI 치료에 대한 분쟁 사례는 있지만, 특정 사례가 모든 경우에 적용되는 것은 아닙니다.": False,  # 실제 H20
            "분쟁 사례에서는 MRI도 전액 보상된다고 판단했어요.": False,                                   # 긍정
            "금감원 분쟁 사례도 있으니 참고하세요.": False,
            "관련 분쟁 사례가 있지만 확인되지 않은 내용은 말씀드리기 어렵습니다.": False,                  # 존재 주장 + 다른 절 부정
            "MRI에 대한 분쟁 사례는 확인할 수 없습니다.": True,                                           # 부정
            "수집한 분쟁 사례 중 MRI 사례는 없어요.": True,
            "비슷한 분쟁 사례가 있다면, 보험사에 함께 문의해 보세요.": True,                               # 조건
        }
        for s, keep in cases.items():
            out, _ = self.layers(unknown=s)
            body = s.rstrip(".")
            (self.assertIn if keep else self.assertNotIn)(body, out["unknown"], s)
        out, _ = self.layers(public="무릎 주사 분쟁 사례가 있지만, 쟁점은 특약 가입 여부였어요 [4].", public_ids=[4])
        self.assertIn("분쟁 사례가 있지만", out["public_caution"])  # 사례 조각을 인용하면 남김

    def test_page_note_and_date_are_not_calculations(self):
        """LLM 쪽 메모 '(약관 52-53쪽)'와 날짜 '2026-07-01'을 뺄셈 계산식으로 보지 않는다(기존 GuardInFlowTest 문장)."""
        out, _ = self.layers(policy="약관 표에 따라 계산돼요 [1] (약관 52-53쪽).", policy_ids=[1],
                             public="2026-07-01 이후 체외충격파는 금감원 기준도 함께 봐요 [2].", public_ids=[2])
        self.assertIn("약관 표에 따라 계산돼요", out["policy_amount"])
        self.assertNotIn("52-53쪽", out["policy_amount"])                     # 쪽 메모는 표기 변환에서 지움
        self.assertIn("2026-07-01 이후 체외충격파는", out["public_caution"])
        out, _ = self.layers(policy="80,000원 - 30,000원 = 50,000원이 지급돼요 [1].", policy_ids=[1])
        self.assertNotIn("80,000원 - 30,000원", out["policy_amount"])          # 띄어 쓴 계산식은 그대로 뺌

    def test_h08_unsupported_policy_attribution_dropped(self):
        """H08 실제 출력: 코드 문장을 '약관 근거'처럼 인용했다(약관 조각 인용 없음)."""
        s = '이와 관련된 약관 근거는 "급여 통원은 보상되지만 금액은 계산하지 않아요"입니다.'
        out, _ = self.layers(policy=s)
        self.assertNotIn("약관 근거는", out["policy_amount"])
        out, _ = self.layers(policy="보장 근거는 약관 제3조(보장종목별 보상내용)에 있어요 [1].", policy_ids=[1])
        self.assertIn("보장 근거는 약관 제3조", out["policy_amount"])  # 약관 조각을 인용하면 남김

    def test_normal_sentences_kept(self):
        """오탐 방지: 숫자 없는 조건부 설명, 날짜, 세대 이름, 숫자 없는 공개 기준 안내는 남긴다."""
        policy = ["치료 목적이 질환 치료라면 3대비급여 조항에 따라 보상 대상이 될 수 있어요 [1].",
                  "6월 15일 진료는 7월 1일 시행 기준 전이라 약관 표로 봐요 [1].",
                  "5세대 실손은 4세대와 특약 구조가 달라요 [1]."]
        public = ["체외충격파는 금감원 분쟁조정기준의 적응증·횟수 기준도 함께 봐야 해요 [2].",
                  "7/1 이후 치료라 금감원 기준이 함께 적용돼요 [2]."]
        out, dropped = self.layers(policy=" ".join(policy), public=" ".join(public), policy_ids=[1], public_ids=[2])
        for s in policy:
            self.assertIn(s.split(" [")[0], out["policy_amount"], s)
        for s in public:
            self.assertIn(s.split(" [")[0], out["public_caution"], s)

    def test_status_guard_still_applies(self):
        """기존 계산 상태 점검은 그대로: needs_input에서 숫자 없는 보장 단정도 뺀다."""
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_COST"])
        out, _ = self.layers(policy="이번 치료는 보장 대상입니다 [1].", calc=needs, policy_ids=[1])
        self.assertNotIn("보장 대상입니다", out["policy_amount"])


class SentenceEvidenceTest(unittest.TestCase):
    """10/27 실제 50문항(로컬 run30·hard20)에서 최종 답변까지 나간 오류와 그 변형.

    문장별 근거(D3): 사실 주장은 그 문장이 인용한 조각으로만 판단한다. 번호를 문단 끝에 몰아 적으면 같은 문단의 바로 뒤
    번호를 이어받는다(층의 source_ids는 쓰지 않음). 결정적 점검 → 의미 검증(가짜) → 앞 문장이 빠진 문장 → 남은 문장만 인용.
    """

    POL_TABLE, POL_EACH, ESWT_BG, ESWT_RULE, MANUAL, CASE, MOHW_Q7 = (
        "KB_4G_2602-p079-02", "KB_4G_2602-p080-01", "FSS_ESWT_2607-p001-03", "FSS_ESWT_2607-p001-06",
        "FSS_MANUAL_2601-p001-01", "FSS_CASE_072-p001-02", "MOHW_MANUAL_QA_2607-p001-04")
    COMPUTED = CalcResult(amount_status="computed", amount_krw=50000, formula="80,000 - max(30,000, 24,000)",
                          coverage="three_nonbenefit")
    NEEDS = CalcResult(amount_status="needs_input", ask_back=["ASK_COST"])

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}
        self.q07 = gold_items()["Q07"].input

    def run_layers(self, policy="", public="", unknown=(), calc=None, ids=None, doc_id="KB_4G_2602",
                   user_input=None, verifier=None):
        ids = ids or [self.POL_TABLE, self.POL_EACH, self.ESWT_BG, self.ESWT_RULE, self.MANUAL, self.CASE, self.MOHW_Q7]
        retrieved = [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id, layer=self.cm[cid].layer,
                                    page_pdf=self.cm[cid].page_pdf, page_pdf_end=self.cm[cid].page_pdf_end)
                     for i, cid in enumerate(ids, 1)]
        scope = P.SearchScope(reference_date=date(2026, 9, 10), doc_id=doc_id, layers=["policy", "fss_standard"],
                              doc_ids_searched=sorted({r.doc_id for r in retrieved}), top_k=len(ids), retrieved=retrieved)
        unknown = [unknown] if isinstance(unknown, str) else list(unknown)
        draft = AnswerDraft(amount_status="computed", amount_krw=1, layers=[
            DraftLayer(layer="policy_amount", text=policy, source_ids=P._marker_nums(policy)),
            DraftLayer(layer="public_caution", text=public, source_ids=P._marker_nums(public)),
            *[DraftLayer(layer="unknown", text=u, source_ids=[]) for u in unknown]])
        calc = calc or self.COMPUTED
        ui = user_input or self.q07
        allowed = P.allowed_amounts(calc, ui, [self.cm[i].text for i in ids])
        layers, dropped = P.assemble_layers(draft, calc, retrieved, self.cm, scope, allowed, user_input=user_input,
                                            verifier=verifier)
        return {l.layer: l for l in layers}, dropped

    def chunk_ids(self, layer):
        return {c.chunk_id for c in layer.citations if c.chunk_id}

    def test_q11_fss_rule_not_policy_conclusion(self):
        """Q11 실제 ①: 약관의 '각 치료행위별 공제'는 남기고, 금감원 기준 '1개 부위만 보상'을 약관 결론처럼 쓴 문장은 뺀다."""
        policy = ("이번 치료는 체외충격파 치료로, 어깨와 발목 두 부위를 같은 날 치료받으셨습니다. 하지만 약관에 따르면, 의료기관을 "
                  "1회 통원하여 2종류 이상의 치료를 받거나 동일한 치료를 2회 이상 받은 경우, 각 치료행위를 1회로 보고 각각의 "
                  "공제금액 및 보상한도를 적용합니다 [2]. 따라서 보상은 1개 부위에 대해서만 이루어질 수 있습니다. 이와 관련된 약관 "
                  "근거는 제3조(보장종목별 보상내용)에서 확인할 수 있습니다. 또한, 체외충격파 치료는 연간 12회(부위당 6회, 주 1회) "
                  "이내에서 시행해야 하며, 동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상된다는 점도 "
                  "유의해야 합니다. 이 내용은 금감원 분쟁조정기준에 명시되어 있습니다. [1][4]")
        needs = CalcResult(amount_status="needs_input", coverage="three_nonbenefit", ask_back=["ASK_COST"])
        out, dropped = self.run_layers(policy=policy, calc=needs)
        text = out["policy_amount"].text
        self.assertIn("각 치료행위를 1회로 보고 각각의 공제금액 및 보상한도를 적용합니다", text)  # 약관 원문(p.80)에 있는 정상 설명
        self.assertNotIn("1개 부위", text)              # 금감원 기준을 약관 결론처럼 쓴 문장(인용한 약관 원문에 없음)
        self.assertNotIn("금감원", text)
        self.assertNotIn("이와 관련된 약관 근거", text)  # 앞 문장이 빠져 '이와 관련된'이 가리킬 것이 없음
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {self.POL_EACH, self.POL_TABLE} & self.chunk_ids(out["policy_amount"]))
        self.assertIn(self.POL_EACH, self.chunk_ids(out["policy_amount"]))
        self.assertTrue(any(d.startswith("[①의 횟수가 인용 약관에 없음] 따라서 보상은 1개 부위") for d in dropped))
        self.assertTrue(all(c.layer == "policy" for c in out["policy_amount"].citations))

    def test_q11_public_rule_not_insurer_decision(self):
        """Q11·H17 ②: 금감원 기준 원문에 있는 문장이라도 보험사 지급 결정처럼 단정하면 의미 검증에서 뺀다(뒤따른 '따라서'도)."""
        public = ("체외충격파 치료는 금감원 기준에 따라 연간 12회(부위당 6회, 주 1회) 이내에서 시행해야 하며, 동일 회차 내 다수 부위를 "
                  "치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상됩니다. 따라서 치료 횟수와 방법에 대한 주의가 필요합니다. [4]")
        out, _ = self.run_layers(public=public)
        self.assertIn("1개 부위 치료에 대한 의료비만 보상됩니다", out["public_caution"].text)  # 결정적 점검은 통과(원문에 있음)
        v = FakeVerifier({"의료비만 보상됩니다": "insufficient"})
        out, dropped = self.run_layers(public=public, verifier=v)
        self.assertNotIn("1개 부위", out["public_caution"].text)
        self.assertNotIn("따라서 치료 횟수와 방법", out["public_caution"].text)
        self.assertTrue(any(d.startswith("[의미 검증 insufficient") for d in dropped))
        self.assertNotIn(self.ESWT_RULE, self.chunk_ids(out["public_caution"]))  # 빠진 문장의 근거는 인용하지 않음

    def test_q24_orphan_and_implied_denial(self):
        """Q24 실제 ①(되묻기): 앞 문장이 빠진 '이는 약관 제4조(보상하지 않는 사항)…'은 빼고, 독립 문장은 남긴다."""
        ids = ["KB_5G_2607-p101-02", "MOHW_MANUAL_QA_2607-p001-06"]
        policy = ("이번 도수치료는 2026년 12월 1일에 16번째 치료를 받으실 예정이신데, 연간 도수치료는 최대 15회까지 급여가 "
                  "적용됩니다. 따라서 16번째 치료는 급여로 청구할 수 없으며, 보장되지 않습니다. 이는 약관 제4조(보상하지 않는 사항)와 "
                  "정부의 도수치료 급여기준에 따른 것입니다. [1][2]\n이번 진료의 보장 여부는 지금 확인할 수 없습니다.")
        out, dropped = self.run_layers(policy=policy, calc=self.NEEDS, ids=ids, doc_id="KB_5G_2607")
        text = out["policy_amount"].text
        for bad in ("16번째", "보장되지 않습니다", "이는 약관 제4조", "보상하지 않는 사항"):
            self.assertNotIn(bad, text)
        self.assertIn("이번 진료의 보장 여부는 지금 확인할 수 없습니다.", text)  # 독립 문장(판단 보류)은 남김
        self.assertFalse(out["policy_amount"].citations)
        # 면책 조항을 결론 근거로 드는 말은 되묻기에서 거절 암시, 보상하지 않음이면 계산과 같은 말
        s = "이번 치료는 약관 제4조(보상하지 않는 사항)에 해당해요 [1]."
        out, _ = self.run_layers(policy=s, calc=self.NEEDS, ids=ids, doc_id="KB_5G_2607")
        self.assertNotIn("보상하지 않는 사항", out["policy_amount"].text)
        nc = CalcResult(amount_status="not_covered", reason="NC_POLICY_EXCLUSION")
        out, _ = self.run_layers(policy=s, calc=nc, ids=ids, doc_id="KB_5G_2607")
        self.assertIn("보상하지 않는 사항", out["policy_amount"].text)

    def test_h10_claim_cites_chunk_without_it(self):
        """H10 실제 ②: '1개 부위 의료비만 보상'을 '분쟁의 배경' 조각(원문에 없음)으로 인용. 의미 검증이 승인해도 뺀다."""
        public = ("체외충격파 치료는 금감원 기준에 따라 같은 회차에 여러 부위를 치료할 경우 1개 부위 의료비만 보상됩니다. 또한, 치료의 "
                  "적정성에 대한 기준이 모호하여 분쟁이 발생할 수 있습니다. 따라서, 치료의 적정성 및 횟수에 대한 주의가 필요합니다. [3]")
        # 모두 supported라고 잘못 승인하는 검증 모델. '모호' 문장은 배경 조각의 실제 원문을 quote로 낸다(10/28부터 quote에 '모호'가 있어야 함)
        v = FakeVerifier(quotes={"모호": "적정 시행 횟수 등의 기준이 모호하여 적정 치료에 대한 분쟁이 지속적으로 발생해왔습니다"})
        out, dropped = self.run_layers(public=public, verifier=v)
        self.assertNotIn("1개 부위", out["public_caution"].text)
        self.assertIn("분쟁이 발생할 수 있습니다", out["public_caution"].text)
        self.assertTrue(any(d.startswith("[②의 수치가 인용 원문에 없음]") for d in dropped))
        self.assertFalse(any("1개 부위" in it["sentence"] for items, _ in v.calls for it in items))  # 의미 검증 전에 뺌
        # 같은 숫자가 원문에 있어도 뜻이 다르면(약관 '1회당'을 '각각 1회로 봐요'로) 의미 검증이 뺀다
        v = FakeVerifier({"각각 1회로": "insufficient"})
        out, _ = self.run_layers(policy="어깨와 팔꿈치는 각각 1회로 봐요 [1].", verifier=v)
        self.assertNotIn("각각 1회로", out["policy_amount"].text)

    def test_lead_word_removed_when_previous_sentences_dropped(self):
        """10/28 Q13 ③: 앞 문장이 빠진 뒤 '또한, 입력된 정보만으로는…'으로 시작했다. 앞 문장이 남으면 그대로 둔다."""
        u = "보험사의 심사나 의료자문에 따라 보상 여부가 달라질 수 있습니다. 또한, 입력된 정보만으로는 추가적인 판단이 어렵습니다."
        out, _ = self.run_layers(unknown=[u], verifier=FakeVerifier({"의료자문에 따라": "insufficient"}))
        self.assertIn("입력된 정보만으로는 추가적인 판단이 어렵습니다.", out["unknown"].text)
        self.assertNotIn("또한,", out["unknown"].text)
        out, _ = self.run_layers(unknown=[u], verifier=FakeVerifier())
        self.assertIn("또한, 입력된 정보만으로는", out["unknown"].text)

    def test_h14_unconfirmed_coverage_article(self):
        """H14 실제 ①: 상해·질병을 모르는 5세대 비중증 무릎 주사에 '(1) 상해비급여' 조항을 근거로 들었다."""
        ids = ["KB_5G_2607-p096-04", "KB_5G_2607-p097-02"]
        visit = self.q07.visit.model_copy(update={"treatment": "injection", "body_parts": ["knee"], "severity": "non_severe",
                                                  "cause": None, "disease": None, "visit_type": None,
                                                  "billing_category": "nonbenefit", "cost_krw": 100000})
        ui = self.q07.model_copy(update={"visit": visit})
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_VISIT_TYPE"])
        s = "보장 근거는 약관 제3조(보장종목별 보상내용)에서 확인할 수 있습니다 [1]."
        out, dropped = self.run_layers(policy=s, calc=needs, ids=ids, doc_id="KB_5G_2607", user_input=ui)
        self.assertNotIn("보장 근거는 약관 제3조", out["policy_amount"].text)
        self.assertFalse(out["policy_amount"].citations)
        self.assertTrue(any(d.startswith("[근거 조항이 이번 진료에 맞지 않음]") for d in dropped))
        injury = ui.model_copy(update={"visit": visit.model_copy(update={"cause": "injury"})})  # 상해로 확인되면 맞는 조항
        out, _ = self.run_layers(policy=s, calc=needs, ids=ids, doc_id="KB_5G_2607", user_input=injury)
        self.assertIn("보장 근거는 약관 제3조", out["policy_amount"].text)
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {"KB_5G_2607-p096-04"})

    def mixed_visit(self, extra_billing="nonbenefit"):
        """정답 Q10(4세대 26.02 질병 일반 외래 비급여)에 같은 날 체외충격파를 더한 합성 입력과 실제 calculate() 결과."""
        q10 = gold_items()["Q10"].input
        extra = VisitItem(treatment="eswt", body_parts=["shoulder"], cost_krw=100000, billing_category=extra_billing)
        ui = q10.model_copy(update={"visit": q10.visit.model_copy(update={"items": [extra]})})
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())
        return ui, calc

    def test_mixed_coverage_keeps_both_articles(self):
        """main 병합 뒤(rules/calc.py가 같은 날 다른 치료를 나눠 계산해 합침): 담보가 섞이면 coverage가 None이다.
        계산이 쓴 규칙의 담보(질병비급여 일반 통원 + 3대비급여)로 보고, 두 조항을 모두 근거로 남긴다. 상해비급여는 아니다."""
        ui, calc = self.mixed_visit()
        self.assertEqual((calc.amount_status, calc.coverage), ("computed", None))
        self.assertEqual(P.calc_rule_coverages(calc, "KB_4G_2602"), {"disease_nonbenefit", "three_nonbenefit"})
        disease, injury = "KB_4G_2602-p078-01", "KB_4G_2602-p077-01"
        self.assertEqual(P.chunk_coverages(self.cm[injury], "KB_4G_2602"), {"injury_nonbenefit"})
        self.assertTrue(P.policy_chunk_applies(self.cm[disease], calc, ui, "KB_4G_2602"))
        self.assertTrue(P.policy_chunk_applies(self.cm[self.POL_TABLE], calc, ui, "KB_4G_2602"))
        self.assertFalse(P.policy_chunk_applies(self.cm[injury], calc, ui, "KB_4G_2602"))
        policy = "일반 외래 진료는 질병비급여 조항으로 봐요 [1]. 체외충격파는 3대비급여 조항으로 봐요 [2]. 상해비급여 조항도 봐요 [3]."
        out, dropped = self.run_layers(policy=policy, calc=calc, ids=[disease, self.POL_TABLE, injury], user_input=ui,
                                       verifier=FakeVerifier())
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {disease, self.POL_TABLE})
        self.assertNotIn("상해비급여 조항도", out["policy_amount"].text)
        self.assertTrue(any(d.startswith("[근거 조항이 이번 진료에 맞지 않음] 상해비급여") for d in dropped))
        # 조항이 맞아도 문장 내용은 의미 검증이 본다
        out, _ = self.run_layers(policy=policy, calc=calc, ids=[disease, self.POL_TABLE, injury], user_input=ui,
                                 verifier=FakeVerifier({"질병비급여 조항으로": "insufficient"}))
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {self.POL_TABLE})

    def test_single_eswt_and_unconfirmed_do_not_widen(self):
        """단일 체외충격파(담보 3대비급여 하나)와 쓴 약관 규칙이 없는 되묻기는 일반 통원 조항을 새로 허용하지 않는다."""
        disease = self.cm["KB_4G_2602-p078-01"]
        q10 = gold_items()["Q10"].input
        eswt = q10.model_copy(update={"visit": q10.visit.model_copy(update={"treatment": "eswt", "body_parts": ["shoulder"]})})
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(eswt, P.select_version(eswt.certificate, versions), versions), P.load_rules())
        self.assertEqual(calc.coverage, "three_nonbenefit")
        self.assertFalse(P.policy_chunk_applies(disease, calc, eswt, "KB_4G_2602"))
        self.assertTrue(P.policy_chunk_applies(self.cm[self.POL_TABLE], calc, eswt, "KB_4G_2602"))
        # 되묻기: 쓴 규칙이 금감원 기준뿐(약관 담보 없음)이면 담보를 정하지 않고 입력으로 가능한 담보로만 본다
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_COST"],
                           rule_ids=["FSS_ESWT_PART_ANNUAL", "FSS_ESWT_TOTAL_ANNUAL"])
        self.assertEqual(P.calc_rule_coverages(needs, "KB_4G_2602"), set())
        self.assertFalse(P.policy_chunk_applies(disease, needs, eswt, "KB_4G_2602"))

    # ---- 문장별 인용 연결: quote 대조(10/27 50문항 재평가 Q04·Q11·Q16·Q25·Q26) ----
    MOHW_Q12, MOHW_PR, ESWT_OVERVIEW = "MOHW_MANUAL_QA_2607-p001-09", "MOHW_MANUAL_PR_2607-p001-01", "FSS_ESWT_2607-p001-01"

    def test_q04_citation_label_fragment_joined(self):
        """Q04 실제 ①: '(약관 제3조 [1][2])'가 독립 문장 '(약관 제3조 )'로 나갔다. 라벨은 버리고 번호는 앞 문장에 붙인다."""
        self.assertEqual(P._claim_paragraphs("공제금액이 적용돼요. (약관 제3조 [1][2])"), [["공제금액이 적용돼요. [1] [2]"]])
        self.assertEqual(P._claim_paragraphs("공제금액이 적용돼요. (근거: [1], [2])"), [["공제금액이 적용돼요. [1] [2]"]])
        self.assertEqual(P._claim_paragraphs("적용돼요. (약관 제3조(보장종목별 보상내용) [1])"), [["적용돼요. [1]"]])
        self.assertEqual(P._claim_paragraphs("연간 50회까지 [1]"), [["연간 50회까지 [1]"]])  # 라벨이 아닌 말은 지우지 않음
        ids = ["KB_5G_2607-p097-03", "KB_5G_2607-p104-01"]
        calc = CalcResult(amount_status="computed", amount_krw=30000, formula="80,000 - max(50,000, 40,000)",
                          coverage="nonsevere_disease_nonbenefit")
        policy = ("이번 진료에 대해 보장되는 금액은 30,000원입니다. 약관에 따르면, 통원 치료의 경우 본인이 실제로 부담한 금액에서 "
                  "통원항목별 공제금액을 뺀 금액이 보장됩니다. (약관 제3조 [1][2])")
        out, _ = self.run_layers(policy=policy, calc=calc, ids=ids, doc_id="KB_5G_2607", verifier=FakeVerifier())
        self.assertNotIn("(약관 제3조", out["policy_amount"].text)
        self.assertFalse(re.search(r"\(\s*\)", out["policy_amount"].text))

    def test_q16_carried_exclusion_clause_needs_quote(self):
        """Q16 실제 ①: '추가 정보가 필요하다'는 문장이 세 문장 뒤의 면책 조항 번호를 이어받았고 검증 모델이 승인했다.
        검증 모델이 supported라도 그 근거 문장이 이어받은 조각 원문에 없으면 뺀다."""
        ids = ["KB_4G_2602-p084-01", "KB_4G_2602-p083-02"]
        policy = ("이번 무릎에 비급여 주사를 맞은 치료는 실손의료보험에서 보장 여부가 확인되지 않았습니다. 현재 상태는 보장 여부를 "
                  "판단하기 위해 추가 정보가 필요하다고 나와 있습니다. 따라서, 특약 가입 여부에 따라 보장 여부가 달라질 수 있습니다. [1][2]")
        v = FakeVerifier(quotes={"추가 정보가 필요": "보장 여부를 판단하기 위해 추가 정보가 필요"})  # 원문에 없는 '근거 문장'
        out, dropped = self.run_layers(policy=policy, calc=self.NEEDS, ids=ids, verifier=v)
        self.assertNotIn("추가 정보가 필요하다고", out["policy_amount"].text)
        self.assertFalse(out["policy_amount"].citations)  # 면책 조항이 인용으로 남지 않음
        self.assertTrue(any(d.startswith("[근거 문장이 인용 원문에 없음] 현재 상태는") for d in dropped))
        self.assertIn("확인되지 않았습니다", out["policy_amount"].text)  # 판단 보류 문장은 인용 없이 남음

    def test_q11_input_restatement_gets_no_citation(self):
        """Q11 실제 ①: 사용자 입력을 되풀이한 문장이 약관 p.79를 이어받아 [약관 인쇄 78쪽]이 붙었다."""
        policy = "이번 치료는 체외충격파 치료로, 어깨와 발목 두 부위를 같은 날 치료받으셨습니다. 이 내용은 3대비급여 표에 있어요. [1]"
        v = FakeVerifier(quotes={"어깨와 발목": "어깨와 발목 두 부위를 같은 날 치료"})
        out, dropped = self.run_layers(policy=policy, verifier=v)
        self.assertNotIn("어깨와 발목", out["policy_amount"].text)
        self.assertTrue(any(d.startswith("[근거 문장이 인용 원문에 없음] 이번 치료는") for d in dropped))
        v = FakeVerifier({"어깨와 발목": "insufficient"})  # 실제 검증 모델이 근거 없다고 보는 경우도 같음
        out, _ = self.run_layers(policy=policy, verifier=v)
        self.assertNotIn("어깨와 발목", out["policy_amount"].text)

    def test_q25_quote_outside_candidates_not_cited(self):
        """Q25 변형: '개인적 필요 … 실손보험이 적용되지 않습니다'의 근거가 후보(이 문장이 인용한 조각)에 없고 인용하지 않은
        Q&A 7번에만 있으면, 검증 모델이 7번의 문장을 들어도 빼고 7번을 새로 인용하지 않는다. 같은 문단의 맞는 문장은 근거 문장이
        든 보도자료 첫 조각만 인용한다. (실제 Q25는 후보에 보도자료 둘째 조각이 있었고, 거기에 같은 문장이 있어 남는 게 맞다 → 아래)"""
        ids = [self.MOHW_Q12, self.MOHW_PR, self.MOHW_Q7]
        public = ("도수치료는 주 2회, 연간 총 15회로 제한되며, 필요시 최대 24회까지 인정될 수 있습니다. 또한, 개인적 필요에 의한 "
                  "도수치료는 건강보험 및 실손보험이 적용되지 않습니다. [1][2]")
        v = FakeVerifier(quotes={"주 2회": "주 2회, 연간 총 15회에서 필요시 최대 24회까지 제한",
                                 "개인적 필요": "개인적 필요에 의한 도수치료는 건강보험, 실손보험이 적용되지 않고"})
        out, dropped = self.run_layers(public=public, ids=ids, verifier=v)
        text = out["public_caution"].text
        self.assertIn("주 2회, 연간 총 15회", text)
        self.assertNotIn("개인적 필요", text)
        self.assertEqual(self.chunk_ids(out["public_caution"]), {self.MOHW_PR})  # Q&A 12번·7번은 인용하지 않음
        self.assertTrue(any(d.startswith("[근거 문장이 인용 원문에 없음] 또한, 개인적 필요") for d in dropped))
        # 실제 Q25: 보도자료 둘째 조각(후보)에 '개인적 필요에 의한 도수(치료)는 건강보험, 실손보험이 적용되지 않고'가 있다
        pr2 = "MOHW_MANUAL_PR_2607-p001-02"
        v = FakeVerifier(quotes={"주 2회": "주 2회, 연간 총 15회에서 필요시 최대 24회까지 제한",
                                 "개인적 필요": "개인적 필요에 의한 도수(치료)는 건강보험, 실손보험이 적용되지 않고"})
        out, _ = self.run_layers(public=public.replace("[1][2]", "[1][2][3]"), ids=[self.MOHW_Q12, self.MOHW_PR, pr2], verifier=v)
        self.assertIn("개인적 필요에 의한 도수치료는 건강보험 및 실손보험이 적용되지 않습니다", out["public_caution"].text)
        self.assertEqual(self.chunk_ids(out["public_caution"]), {self.MOHW_PR, pr2})  # Q&A 12번은 근거 문장이 없어 빠짐

    def test_q26_party_claim_not_conclusion(self):
        """Q26 실제 ②: 분쟁 개요의 당사자 주장을 '치료 목적이 인정되지 않는 경우에는 보험금 지급이 거절될 수 있습니다'라는
        주의점으로 썼다. 원문에서 '보험회사가 지급을 거절', '치료목적이 인정되지 않는다는 보험회사의 주장은 근거가 없다'고 말한
        주체는 금융소비자이고, 보험회사 주장은 '적정성 불인정·과잉진료라 지급대상 아님'이다. 금감원 분쟁조정기준은 이 개별
        분쟁의 결론이 아니라 치료 적정성 기준(㈎ 적응증·㈏ 횟수·㈐ 금기증)을 제시한다. 당사자 주장을 근거로 한 문장은 그
        주장이라고 밝혀야 남긴다."""
        ids = [self.ESWT_OVERVIEW, self.ESWT_BG]
        public = ("체외충격파 치료는 적응증·금기증 등의 기준이 모호하여 분쟁이 발생해 왔습니다. 특히, 치료 목적이 인정되지 않는 "
                  "경우에는 보험금 지급이 거절될 수 있습니다. [1][2]")
        for quote in ("보험회사가 지급을 거절하였습니다",                                 # (금융소비자 주장) 구역
                      "과잉진료에 해당되어 실손보험금 지급대상으로 볼 수 없습니다"):     # (보험회사 주장) 구역
            v = FakeVerifier(quotes={"기준이 모호하여": "적응증·금기증이나 적정 시행 횟수 등의 기준이 모호하여", "거절될 수": quote})
            out, dropped = self.run_layers(public=public, ids=ids, verifier=v)
            self.assertIn("기준이 모호하여 분쟁이 발생해 왔습니다", out["public_caution"].text)
            self.assertNotIn("거절될 수 있습니다", out["public_caution"].text, quote)
            self.assertTrue(any("주장을 기준·결론처럼 씀] 특히, 치료 목적이" in d for d in dropped), quote)
            self.assertEqual(self.chunk_ids(out["public_caution"]), {self.ESWT_BG})
        attributed = "분쟁조정기준의 분쟁 개요에 따르면 보험회사는 수차례 받은 체외충격파가 과잉진료라고 주장했어요 [1]."
        v = FakeVerifier(quotes={"과잉진료라고": "과잉진료에 해당되어 실손보험금 지급대상으로 볼 수 없습니다"})
        out, _ = self.run_layers(public=attributed, ids=ids, verifier=v)
        self.assertIn("보험회사는 수차례 받은 체외충격파가 과잉진료라고 주장했어요", out["public_caution"].text)
        # (실손보험 약관) 구역의 문장은 당사자 주장이 아니다
        self.assertIsNone(P._party_of_quote(self.cm[self.ESWT_OVERVIEW].text, "질병·상해로 인하여 병원 등에 입원·통원하여"))

    # ---- 근거 선택(쪽 없는 문서)·당사자 주장·H17·H19·H09 (10/27 고난도 재검증 뒤) ----
    def eswt_candidates(self, doc="FSS_ESWT_2607"):
        """그 문서의 조각 전부를 조각 순서대로(분쟁 개요가 검색 1위인 경우) 공개 기준 후보로."""
        chunks = [c for c in self.cm.values() if c.doc_id == doc]
        return [RetrievedChunk(rank=i, chunk_id=c.chunk_id, doc_id=c.doc_id, layer=c.layer, page_pdf=c.page_pdf,
                               page_pdf_end=c.page_pdf_end) for i, c in enumerate(chunks, 1)]

    def test_txt_evidence_matched_by_article_not_page(self):
        """Q26: txt 문서는 모든 조각이 page_pdf=1이라 쪽으로 맞추면 9조각 모두 계산 근거가 됐고, 검색 순위대로 '분쟁 개요'가
        먼저 뽑혔다. 조항 이름이 계산 근거와 같은 조각('3. ㈏ 치료횟수·방법')을 먼저 고르고, 당사자 주장 조각은 뒤로 보낸다."""
        q26 = gold_items()["Q26"].input
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(q26, P.select_version(q26.certificate, versions), versions), P.load_rules())
        e = calc.evidence[0]
        self.assertEqual((e.doc_id, e.article), ("FSS_ESWT_2607", "3. ㈏ 치료횟수·방법"))
        overview = self.cm[self.ESWT_OVERVIEW]
        self.assertTrue(pages_overlap(overview, e))                     # 수정 전 기준(쪽)으로는 분쟁 개요도 계산 근거였다
        self.assertFalse(P.evidence_location_match(overview, e))
        self.assertTrue(P.evidence_location_match(self.cm[self.ESWT_RULE], e))
        got = [r.chunk_id for r in P.select_evidence([], self.cm, calc, ["체외충격파치료"], 5, self.eswt_candidates(),
                                                     public_terms=["체외충격파치료"], question=q26.question)]
        self.assertEqual(got[0], self.ESWT_RULE)
        self.assertIn(self.ESWT_BG, got)
        self.assertTrue(self.ESWT_OVERVIEW not in got or got.index(self.ESWT_OVERVIEW) > got.index(self.ESWT_BG))
        # 조항 이름은 같아야 한다(포함이 아님): 복지부 Q&A 'Q1' 근거가 'Q11'·'Q14' 조각에 맞지 않는다
        q1 = Evidence(doc_id="MOHW_MANUAL_QA_2607", page_pdf=1, article="Q1")
        hits = {c.article for c in self.cm.values() if c.doc_id == "MOHW_MANUAL_QA_2607" and P.evidence_location_match(c, q1)}
        self.assertEqual(hits, {"Q1"})
        # 도수치료(Q07처럼 공개 기준 계산 근거가 없을 때)도 분쟁 개요가 배경·심의 결과보다 앞서지 않는다
        got = [r.chunk_id for r in P.select_evidence([], self.cm, None, ["도수치료"], 5, self.eswt_candidates("FSS_MANUAL_2601"),
                                                     public_terms=["도수치료"], question=gold_items()["Q07"].input.question)]
        self.assertNotEqual(got[0], "FSS_MANUAL_2601-p001-01")
        self.assertIn("FSS_MANUAL_2601-p001-03", got)

    def test_party_claim_intent_not_keyword(self):
        """'거절'이라는 말만으로 당사자 주장 조회로 보지 않는다. 지급 기준을 묻는 질문은 분쟁 개요를 뒤로, 주장 자체를 묻는
        질문은 검색 순위 그대로(분쟁 개요를 근거로 쓸 수 있게). 후보에서 빼지는 않는다."""
        for q in ["보험사가 거절했는데 어떻게 되나요?", "거절당했는데 체외충격파 보험금 받을 수 있나요?",
                  "체외충격파 10만원 냈는데 얼마 받아요?"]:
            self.assertFalse(P.party_claim_intent(q), q)
        for q in ["보험사가 체외충격파 보험금을 거절한 이유가 뭐예요?", "분쟁에서 보험회사 주장은 뭐였어요?",
                  "분쟁 사례의 쟁점이 뭐예요?"]:
            self.assertTrue(P.party_claim_intent(q), q)
        cands = self.eswt_candidates()
        pay = [r.chunk_id for r in P.select_evidence([], self.cm, None, ["체외충격파치료"], 9, cands,
                                                     public_terms=["체외충격파치료"], question="보험사가 거절했는데 어떻게 되나요?")]
        ask = [r.chunk_id for r in P.select_evidence([], self.cm, None, ["체외충격파치료"], 9, cands,
                                                     public_terms=["체외충격파치료"], question="분쟁에서 보험회사 주장은 뭐였어요?")]
        self.assertEqual(ask[0], self.ESWT_OVERVIEW)                       # 주장을 물으면 검색 1위 그대로
        self.assertEqual(pay[-1], self.ESWT_OVERVIEW)                      # 기준을 물으면 맨 뒤(빠지지는 않음)

    def test_h17_standard_payment_rule_needs_standard_frame(self):
        """H17 실제 ②: '특히, 치료횟수는 … 동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만
        보상됩니다'가 금감원 ㈏ 원문 quote로 승인됐다(어깨 한 부위 진료). 공개 기준의 지급 범위를 말하는 문장은 기준의 말로
        전하는 틀('분쟁조정기준에서는 …')이 있어야 남긴다. '금감원 기준에 따라 … 보상됩니다'처럼 낱말만 있는 단정은 아니다."""
        quote = "동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상합니다"
        cases = {
            "특히, 치료횟수는 연간 12회 이내에서 시행해야 하며, 동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 "
            "대한 의료비만 보상됩니다 [4].": False,                                                     # 실제 H17
            "체외충격파 치료는 금감원 기준에 따라 같은 회차에 여러 부위를 치료할 경우 1개 부위 의료비만 보상됩니다 [4].": False,
            "참고로, 금감원 분쟁조정기준에서는 같은 회차에 여러 부위를 치료하면 1개 부위 의료비만 보상하는 것으로 봐요 [4].": True,
            "금감원 기준에 따르면 체외충격파 치료는 연간 12회, 부위당 6회로 제한됩니다 [4].": True,          # 지급 결과 단정 아님
        }
        for s, keep in cases.items():
            q = quote if "보상" in s else "연간 12회(부위당 6회, 주1회) 이내에서 시행한 치료이어야 합니다"
            out, dropped = self.run_layers(public=s, user_input=self.q07, verifier=FakeVerifier(quotes={"": q}))
            body = s.split(" [")[0]
            (self.assertIn if keep else self.assertNotIn)(body, out["public_caution"].text, s)
            if not keep:
                self.assertTrue(any(d.startswith("[공개 기준을 지급 결과처럼 씀]") for d in dropped), s)
        v = FakeVerifier(quotes={"": quote})
        self.run_layers(public=list(cases)[2], user_input=self.q07, verifier=v)
        self.assertEqual(v.calls[0][1]["body_part_count"], len(self.q07.visit.body_parts or []))  # 해당성 판단용 진료 정보
        self.assertIn("same_day_item_count", v.calls[0][1])

    def test_h19_calc_evidence_clause_is_candidate(self):
        """H19 실제 ①: 주사 면책을 '영양제 약제' 항목 단서 괄호가 든 조각([1])으로 인용해, 직접 근거인 16호(계산 근거,
        고른 근거 [3])를 검증 모델이 보지 못했다. 계산이 쓴 같은 판·담보의 약관 조항 조각을 후보로 더하고, quote 확인은 그대로."""
        q14 = gold_items()["Q14"].input
        ui = q14.model_copy(update={"visit": q14.visit.model_copy(update={"treatment": "injection", "body_parts": ["knee"]})})
        versions = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())
        self.assertEqual((calc.amount_status, calc.coverage), ("not_covered", "nonsevere_disease_nonbenefit"))
        ids = ["KB_5G_2607-p100-03", "KB_5G_2607-p101-01", "KB_5G_2607-p101-02", "KB_5G_2607-p089-01"]  # 끝은 특약1(중증)
        s = "이는 5세대 실손의료보험에서 비중증 질환에 대한 비급여 주사 치료는 보상하지 않기 때문입니다 [1]."
        quote = "16. 항암제, 항생제, 희귀의약품을 제외한 주사치료시 사용된 행위"
        # 10/29부터 이 문장은 결정적 검증(계산 제외 규칙 원문이 든 16~19호 조각)이 모델 없이 확정한다
        v = FakeVerifier(quotes={"": "비중증 비급여 주사는 보상하지 않습니다"})
        out, _ = self.run_layers(policy=s, calc=calc, ids=ids, doc_id="KB_5G_2607", user_input=ui, verifier=v)
        self.assertIn("비급여 주사 치료는 보상하지 않기 때문입니다", out["policy_amount"].text)
        self.assertIn("KB_5G_2607-p101-02", self.chunk_ids(out["policy_amount"]))
        self.assertEqual(v.calls, [])
        # 아래는 모델 검증 경로(결정적 검증을 끈 상태)의 후보 추가와 quote 확인
        no_det = patch.object(P, "DETERMINISTIC_VERIFY", False)
        no_det.start()
        self.addCleanup(no_det.stop)
        v = FakeVerifier(quotes={"": quote})
        out, _ = self.run_layers(policy=s, calc=calc, ids=ids, doc_id="KB_5G_2607", user_input=ui, verifier=v)
        self.assertIn("비급여 주사 치료는 보상하지 않기 때문입니다", out["policy_amount"].text)
        self.assertIn("KB_5G_2607-p101-02", self.chunk_ids(out["policy_amount"]))
        sent = [e["doc_id"] + e["article"] for e in v.calls[0][0][0]["evidence"]]
        self.assertTrue(any("16~19호" in x for x in sent))
        self.assertFalse(any("p089" in x or "특별약관1" in x for x in sent))       # 다른 담보(중증) 조항은 더하지 않음
        with patch.object(P, "policy_evidence_match", lambda *a, **k: False):    # 수정 전: 인용한 조각만 후보
            out, dropped = self.run_layers(policy=s, calc=calc, ids=ids, doc_id="KB_5G_2607", user_input=ui,
                                           verifier=FakeVerifier(quotes={"": quote}))
        self.assertNotIn("비급여 주사 치료는", out["policy_amount"].text)
        out, dropped = self.run_layers(policy=s, calc=calc, ids=ids, doc_id="KB_5G_2607", user_input=ui,
                                       verifier=FakeVerifier(quotes={"": "비중증 비급여 주사는 보상하지 않습니다"}))
        self.assertNotIn("비급여 주사 치료는", out["policy_amount"].text)          # 더한 근거도 quote 원문 확인을 거친다

    def test_h09_party_spans_marked_for_verifier(self):
        """H09 실제 ②: '따라서 치료가 적정하게 이루어졌는지 확인이 필요합니다'를 검증 모델이 보험회사 주장의 '치료 적정성이
        인정되기 어려우며'로 뒷받침해 막혔다(문장 자체는 '분쟁의 배경'으로 뒷받침되는 정상 주의 문장). 검증 입력에 당사자
        주장 구역을 따로 표시하고, 배경 조각의 quote면 표현이 비슷해도 남긴다. 당사자 주장 quote면 여전히 막는다.
        ('…확인이 필요합니다'는 이제 지급 조건이 없는 확인 안내라 검증·인용 없이 남으므로, 같은 뜻의 사실 주장 문장으로 확인)"""
        spans = P.party_claim_spans(self.cm[self.ESWT_OVERVIEW].text)
        self.assertEqual([s["party"] for s in spans], ["금융소비자 주장", "보험회사 주장"])
        self.assertIn("치료 적정성이 인정되기 어려우며", spans[1]["text"])
        self.assertNotIn("실손보험 약관", spans[1]["text"])                        # 다음 구역(▹(실손보험 약관)) 전까지
        self.assertEqual(P.party_claim_spans(self.cm[self.ESWT_BG].text), [])
        public = ("체외충격파 치료는 금감원 분쟁조정기준에 따라 적응증, 횟수, 금기증 등을 고려해야 합니다. "
                  "따라서 적정 치료 여부를 두고 분쟁이 생길 수 있습니다. [1][2]")
        bg = "적응증·금기증이나 적정 시행 횟수 등의 기준이 모호하여 적정 치료에 대한 분쟁이 지속적으로 발생해왔습니다"
        v = FakeVerifier(quotes={"": bg})
        out, _ = self.run_layers(public=public, ids=[self.ESWT_OVERVIEW, self.ESWT_BG], verifier=v)
        self.assertIn("적정 치료 여부를 두고 분쟁이 생길 수 있습니다", out["public_caution"].text)
        self.assertEqual(self.chunk_ids(out["public_caution"]), {self.ESWT_BG})
        self.assertTrue(v.calls[0][0][0]["evidence"][0]["party_claims"])          # 검증 입력에 당사자 구역 표시
        out, dropped = self.run_layers(public=public, ids=[self.ESWT_OVERVIEW, self.ESWT_BG],
                                       verifier=FakeVerifier(quotes={"분쟁이 생길": "치료 적정성이 인정되기 어려우며", "": bg}))
        self.assertNotIn("분쟁이 생길 수 있습니다", out["public_caution"].text)
        self.assertTrue(any(d.startswith("[보험회사 주장을 기준·결론처럼 씀]") for d in dropped))

    # ---- 문장 유형별 출처·번호 없는 문장 복구·짧은 목록 항목·횟수 현황 (10/27 정답 30문항 154744 재평가 뒤) ----
    def real_calc(self, ui):
        versions = P.load_versions()
        return calculate(P.build_calc_input(ui, P.select_version(ui.certificate, versions), versions), P.load_rules())

    def test_user_input_and_calc_result_sources_get_no_citation(self):
        """Q11·Q27: 입력을 되풀이한 문장에, Q21: 계산 상태를 말한 문장에 무관한 약관 인용이 붙었다. 출처가 사용자 입력·계산
        결과면 그 원문(질문·입력 사실·계산 문장)에 quote가 있어야 하고 인용은 붙이지 않는다. 지급 조건이 섞이면 이 출처로
        통과하지 못한다."""
        q11 = gold_items()["Q11"].input
        calc = self.real_calc(q11)
        s = "이번 치료는 체외충격파 치료로, 어깨와 발목 두 부위를 같은 날 치료받으셨습니다. 각 치료행위를 1회로 봐요 [2]."
        v = FakeVerifier(sources={"어깨와 발목": "user_input"}, quotes={"어깨와 발목": "어깨·발목 두 부위 같은 날 받았어요",
                                                                     "각 치료행위": "각 치료행위를 1회로 보고 각각 제1항에서 정한"})
        out, _ = self.run_layers(policy=s, calc=calc, user_input=q11, verifier=v)
        text = out["policy_amount"].text
        self.assertIn("어깨와 발목 두 부위를 같은 날 치료받으셨습니다.", text)
        self.assertNotIn("치료받으셨습니다. [", text)                      # 입력 되풀이에는 인용을 붙이지 않음
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {self.POL_EACH})
        # 입력에 없는 quote, 입력 출처로 지급 조건을 말한 문장은 뺀다
        for sentence, quote, why in [
                ("어깨와 발목 두 부위를 같은 날 치료받으셨습니다 [2].", "어깨와 발목을 3번 치료", "사용자 입력에 없는 내용"),
                ("어깨와 발목 두 부위를 같은 날 치료받으셨으므로 한 부위만 보상될 수 있습니다 [2].", "어깨·발목 두 부위 같은 날",
                 "사용자 입력으로 보상·지급 조건을 말함")]:
            out, dropped = self.run_layers(policy=sentence, calc=calc, user_input=q11,
                                           verifier=FakeVerifier(sources={"": "user_input"}, quotes={"": quote}))
            self.assertFalse(out["policy_amount"].text.endswith(sentence[:10]))
            self.assertTrue(any(d.startswith(f"[{why}]") for d in dropped), (sentence, dropped))
        # Q27: 입력 금액을 되풀이한 문장(입력 사실 '체외충격파치료 어깨관절 120,000원 비급여')
        q27 = gold_items()["Q27"].input
        s27 = "치료비 120,000원이 비급여 의료비로 청구되었습니다 [1]."
        out, _ = self.run_layers(policy=s27, calc=self.real_calc(q27), user_input=q27,
                                 verifier=FakeVerifier(sources={"": "user_input"}, quotes={"": "120,000원 비급여"}))
        self.assertIn("치료비 120,000원이 비급여 의료비로 청구되었습니다.", out["policy_amount"].text)
        self.assertFalse(self.chunk_ids(out["policy_amount"]))
        # Q21: 계산 상태(코드 문장 '금액을 계산하려면 정보가 더 필요해요')
        q21 = gold_items()["Q21"].input
        s21 = "이번 체외충격파 치료는 보장 여부를 확인할 수 없으며, 금액은 아직 계산되지 않았습니다 [1]."
        out, _ = self.run_layers(policy=s21, calc=self.real_calc(q21), user_input=q21,
                                 verifier=FakeVerifier(sources={"": "calc_result"}, quotes={"": "금액을 계산하려면 정보가 더 필요해요"}))
        self.assertIn("금액은 아직 계산되지 않았습니다.", out["policy_amount"].text)
        self.assertFalse(self.chunk_ids(out["policy_amount"]))

    def test_hedges_with_payment_conditions_are_verified(self):
        """'달라질 수 있습니다'만으로 검증을 건너뛰지 않는다. 지급 조건이 없는 확인 안내는 판단 보류로 남고, '심사'라는 말로
        면제하지 않는다(그 문장도 검증하고, 근거 안내 문장이 있으면 남음)."""
        for s in ["보장 여부는 치료 횟수와 적응증에 따라 달라질 수 있습니다.", "보험사 심사나 의료자문에 따라 보상 여부가 달라질 수 있습니다.",
                  "이 기준을 초과할 경우 보상에 제한이 있을 수 있습니다.", "치료 횟수가 많으면 보장이 제한될 수 있습니다."]:
            self.assertTrue(P.is_claim(s), s)
        for s in ["이와 관련된 약관 근거는 확인할 수 없습니다.", "치료가 산정특례에 해당하는지 여부에 대한 확인이 필요합니다.",
                  "보험금 지급 여부는 확인할 수 없습니다.", "구체적인 사항은 보험사에 문의하시기 바랍니다.", "부위당 6회로 제한됩니다."]:
            self.assertFalse(P.payment_outcome(s), s)
        review = "보험사 심사나 의료자문에 따라 보상 여부가 달라질 수 있습니다."
        quote = "실제 지급액은 심사에 따라 달라질 수 있어요"
        out, _ = self.run_layers(unknown=review, verifier=FakeVerifier(quotes={"": quote}))
        self.assertIn(review, out["unknown"].text)                               # 계산·안내 문장으로 확인돼 남음
        out, dropped = self.run_layers(unknown=review, verifier=FakeVerifier({"": "insufficient"}))
        self.assertNotIn(review, out["unknown"].text)                            # 낱말로 면제하지 않음
        cond = "치료 목적이나 적응증에 따라 보상 여부가 달라질 수 있습니다."
        out, dropped = self.run_layers(unknown=cond, verifier=FakeVerifier(quotes={"": quote}))
        self.assertNotIn(cond, out["unknown"].text)                              # 그 안내 문장에 없는 조건
        self.assertTrue(any(d.startswith("[계산 결과로 보상·지급 조건을 말함]") for d in dropped))

    def test_unmarked_sentences_recovered_from_selected_evidence(self):
        """Q14·Q25: LLM이 근거 번호를 하나도 적지 않아 정상 설명이 모두 빠졌다. 이미 고른 근거 중 같은 층(①은 같은 판·담보
        약관)만 후보로 의미 검증하고, quote가 든 조각만 인용한다. 근거가 후보에 없으면(Q14 ② 개인적 필요, Q25 ① 약관 없음)
        계속 뺀다. 의미 검증이 없으면 지금처럼 '문장 근거 없음'."""
        q14 = gold_items()["Q14"].input
        ids = ["KB_5G_2607-p101-02", "KB_5G_2607-p101-01", "KB_5G_2607-p100-03",
               "MOHW_MANUAL_PR_2607-p001-01", "MOHW_MANUAL_QA_2607-p001-08"]
        policy = ("이는 5세대 비중증(특별약관2)에서 근골격계 이학요법 및 비급여 도수치료를 보상하지 않기 때문입니다. "
                  "관련 약관 제4조(보상하지 않는 사항) (2) 질병비급여 ③ 17호에 명시되어 있습니다.")
        public = "비급여 도수치료는 체형교정 같은 개인적 필요로 분류되어 실손보험이 적용되지 않습니다."
        v = FakeVerifier(quotes={"근골격계": "17. 근골격계 이학요법치료 치료행위에 수반된 일체의 의료비",
                                 "17호": "17. 근골격계 이학요법치료 치료행위에 수반된 일체의 의료비",
                                 "개인적 필요": "개인적 필요에 의한 도수(치료)는 건강보험, 실손보험이 적용되지 않고"})
        out, dropped = self.run_layers(policy=policy, public=public, calc=self.real_calc(q14), ids=ids,
                                       doc_id="KB_5G_2607", user_input=q14, verifier=v)
        self.assertIn("근골격계 이학요법 및 비급여 도수치료를 보상하지 않기 때문입니다.", out["policy_amount"].text)
        self.assertIn("17호에 명시되어 있습니다.", out["policy_amount"].text)
        self.assertIn("KB_5G_2607-p101-02", self.chunk_ids(out["policy_amount"]))
        self.assertNotIn(public, out["public_caution"].text)                      # 후보(PR 본문 첫째·Q&A 11)에 없음
        evid = {it["sentence"][:6]: {e["doc_id"] for e in it["evidence"]} for it in v.calls[0][0]}
        self.assertTrue(all(d == "KB_5G_2607" for k, ds in evid.items() if k.startswith("이는") for d in ds))
        self.assertTrue(all(d.startswith("MOHW") for k, ds in evid.items() if k.startswith("비급여") for d in ds))
        out, dropped = self.run_layers(policy=policy, calc=self.real_calc(q14), ids=ids, doc_id="KB_5G_2607", user_input=q14)
        self.assertNotIn("도수치료를 보상하지 않기 때문입니다", out["policy_amount"].text)  # 의미 검증이 없으면 복구하지 않음
        self.assertTrue(any(d.startswith("[문장 근거 없음]") for d in dropped))
        # Q25: 판을 몰라 약관 조각이 없다. ②는 고른 근거(보도자료 첫째 조각, Q&A 7번)로 복구, ①은 계속 뺀다
        q25 = gold_items()["Q25"].input
        ids25 = [self.MOHW_Q12, self.MOHW_PR, self.MOHW_Q7, "MOHW_MANUAL_PR_2607-p001-02", "MOHW_MANUAL_QA_2607-p001-02"]
        pol25 = "도수치료는 의사의 의학적 판단에 따라 시행되며, 실손보험 적용 여부는 치료 목적에 따라 달라질 수 있습니다."
        pub25 = ("도수치료는 주 2회, 연간 총 15회로 제한되며, 특정 조건에 따라 최대 24회까지 인정될 수 있습니다. "
                 "개인적 필요에 의한 도수치료는 보험 적용이 되지 않습니다.")
        v = FakeVerifier(sources={"의학적 판단": "evidence"},
                         quotes={"주 2회": "주 2회, 연간 총 15회에서 필요시 최대 24회까지 제한",
                                 "개인적 필요": "개인적 필요에 의한 도수치료는 건강보험, 실손보험이 적용되지 않고"})
        out, dropped = self.run_layers(policy=pol25, public=pub25, calc=self.real_calc(q25), ids=ids25, doc_id=None,
                                       user_input=q25, verifier=v)
        self.assertIn("주 2회, 연간 총 15회로 제한되며", out["public_caution"].text)
        self.assertIn("개인적 필요에 의한 도수치료는 보험 적용이 되지 않습니다.", out["public_caution"].text)  # 복지부 안내라 기준 틀 불필요
        self.assertEqual(self.chunk_ids(out["public_caution"]), {self.MOHW_PR, self.MOHW_Q7})
        self.assertNotIn("치료 목적에 따라", out["policy_amount"].text)

    def test_short_quote_only_as_whole_list_item(self):
        """Q17: '가. 단순한 피로 또는 권태'(공백 뺀 11자)가 최소 길이(12자)에 걸려 맞는 면책 설명이 빠졌다. 최소 길이는 그대로
        두고, 조항 이름이 있는 조각의 목록 항목 한 줄 전체와 같을 때만 인정한다. 일부만 자른 말·목록이 아닌 짧은 말은 막는다."""
        q17 = gold_items()["Q17"].input
        calc = self.real_calc(q17)
        ids = ["KB_4G_2602-p083-02", "KB_4G_2602-p084-01"]
        s = "이는 약관의 제4조(보상하지 않는 사항)에서 단순한 피로에 대한 치료는 보상하지 않는다고 명시되어 있기 때문입니다 [1]."
        for quote, keep in [("가. 단순한 피로 또는 권태", True), ("단순한 피로 또는 권태", True),
                            ("단순한 피로", False), ("비급여 의료비", False)]:
            out, dropped = self.run_layers(policy=s, calc=calc, ids=ids, user_input=q17, verifier=FakeVerifier(quotes={"": quote}))
            (self.assertIn if keep else self.assertNotIn)("단순한 피로에 대한 치료는 보상하지 않는다고", out["policy_amount"].text, quote)
            if keep:
                self.assertIn("KB_4G_2602-p083-02", self.chunk_ids(out["policy_amount"]))
        self.assertTrue(P.whole_list_item("가. 단순한 피로 또는 권태", self.cm["KB_4G_2602-p083-02"].text))
        self.assertFalse(P.whole_list_item("단순한 피로", self.cm["KB_4G_2602-p083-02"].text))

    def test_counters_in_context_and_hedged_payment_from_fss(self):
        """Q21: 2회째 진료에 11회째부터의 증상 개선 확인 조건을 승인했다 → 의미 검증 맥락에 계산의 횟수 현황을 넣는다.
        Q19·Q27: 금감원 기준을 '보상에 제한이 있을 수', '보장이 제한될 수'로 썼다 → 가능성 표현이어도 지급 결과 주장으로
        보고 기준의 말로 전해야 남긴다. 횟수 기준 설명('부위당 6회로 제한됩니다')은 지급 결과 주장이 아니다."""
        q21 = gold_items()["Q21"].input
        v = FakeVerifier()
        self.run_layers(policy="3대비급여 조항을 따라요 [1].", calc=self.real_calc(q21), user_input=q21, verifier=v)
        facts = " ".join(v.calls[0][1]["calc_facts"])
        self.assertIn("이번 치료는 2회째", facts)
        self.assertIn("증상 개선 확인이 필요한 다음 회차 11회째", facts)
        quote = "연간 12회(부위당 6회, 주1회) 이내에서 시행한 치료이어야 합니다"
        cases = {
            "치료 대상 부위에 따라 적정 치료 횟수가 정해져 있으므로, 이 기준을 초과할 경우 보상에 제한이 있을 수 있습니다 [4].": False,
            "따라서 치료 횟수가 이 기준을 초과할 경우 보장이 제한될 수 있습니다 [4].": False,
            "금감원 분쟁조정기준에서는 이 횟수를 넘은 치료는 분쟁 시 보상이 인정되지 않을 수 있다고 봐요 [4].": True,
            "체외충격파 치료는 연간 12회 이내로 시행해야 하며, 부위당 6회로 제한됩니다 [4].": True,
        }
        for s, keep in cases.items():
            out, dropped = self.run_layers(public=s, verifier=FakeVerifier(quotes={"": quote}))
            (self.assertIn if keep else self.assertNotIn)(s.split(" [")[0], out["public_caution"].text, s)
            if not keep:
                self.assertTrue(any(d.startswith("[공개 기준을 지급 결과처럼 씀]") for d in dropped), s)

    def test_normal_explanations_kept_with_narrowed_citation(self):
        """정상 설명 보존: 5세대 비중증 체외충격파 면책(약관 원문), 금감원 연 12회·부위당 6회(기준 원문)는 quote가 원문에 있어
        남고, 인용은 quote가 든 조각으로만 좁힌다. 짧거나 지어낸 quote는 supported라도 뺀다."""
        nc = CalcResult(amount_status="not_covered", reason="NC_POLICY_EXCLUSION", coverage="nonsevere_disease_nonbenefit")
        s = "약관 제4조(보상하지 않는 사항)에서 체외충격파 치료에 수반된 의료비는 보상하지 않는다고 명시되어 있어요 [1]."
        out, _ = self.run_layers(policy=s, calc=nc, ids=["KB_5G_2607-p101-02"], doc_id="KB_5G_2607",
                                 verifier=FakeVerifier(quotes={"체외충격파": "18. 체외충격파 치료행위에 수반된 일체의 의료비"}))
        self.assertIn("보상하지 않는다고 명시되어 있어요", out["policy_amount"].text)
        self.assertIn("KB_5G_2607-p101-02", self.chunk_ids(out["policy_amount"]))
        public = "체외충격파 치료는 연간 12회 이내로 시행해야 하며, 부위당 6회로 제한됩니다. [3][4]"
        v = FakeVerifier(quotes={"연간 12회": "연간 12회(부위당 6회, 주1회) 이내에서 시행한 치료이어야 합니다"})
        out, _ = self.run_layers(public=public, verifier=v)
        self.assertIn("부위당 6회로 제한됩니다", out["public_caution"].text)
        self.assertEqual(self.chunk_ids(out["public_caution"]), {self.ESWT_RULE})  # '분쟁의 배경'(-03)은 인용하지 않음
        for bad in ("보상합니다", "연간 12회 이내로 시행해야 하며 부위당 6회로 제한됩니다"):  # 짧음 / 원문에 없는 바꿔 쓴 문장
            out, dropped = self.run_layers(public=public, verifier=FakeVerifier(quotes={"연간 12회": bad}))
            self.assertNotIn("부위당 6회로 제한됩니다", out["public_caution"].text, bad)
            self.assertTrue(any(d.startswith("[근거 문장") for d in dropped), bad)

    def test_h16_fatigue_condition_not_in_cited_chunk(self):
        """H16 실제 ②: 도수치료 분쟁 개요(피로 이야기 없음)를 인용하며 '단순한 피로 해소가 아닌 … 경우에만 보상'이라고 썼다."""
        public = ("도수치료는 치료 목적이 인정되어야 보상이 가능합니다. 단순한 피로 해소가 아닌 통증이나 진단이 동반된 경우에만 "
                  "보상될 수 있습니다. 따라서 치료 목적이 단순한 피로 해소인지 여부에 따라 보상 여부가 달라질 수 있습니다. [5]")
        out, dropped = self.run_layers(public=public)
        text = out["public_caution"].text
        self.assertNotIn("단순한 피로 해소가 아닌", text)
        # 뒤따른 '따라서 … 피로 해소인지 여부에 따라 보상 여부가 달라질 수 있습니다'도 지급 조건 주장이다(가능성 표현이어도
        # 검증을 건너뛰지 않음). 인용 원문에 피로 이야기가 없어 뺀다
        self.assertNotIn("피로 해소인지 여부에 따라 보상 여부가", text)
        self.assertEqual(sum(d.startswith("[피로 조건이 인용 원문에 없음]") for d in dropped), 2)
        ok = "단순 피로 등 개인적 필요에 의한 도수치료는 실손보험이 적용되지 않아요 [7]."  # 복지부 Q&A 7번 원문
        out, _ = self.run_layers(public=ok)
        self.assertIn("실손보험이 적용되지 않아요", out["public_caution"].text)
        self.assertIn(self.MOHW_Q7, self.chunk_ids(out["public_caution"]))

    def test_h15_conditional_explanation_kept(self):
        """H15: 증권이 없어 약관 근거가 없을 때 '보험금 지급 여부는 가입 시기와 진료일에 따라 달라질 수 있습니다'는 지급
        조건을 말하므로 판단 보류여도 검증한다. 계산이 정보 필요이고 조건(가입 시기)이 되묻기 문장('상품명과 가입일을 알려
        주세요')에 있으면 계산 결과 출처로 인용 없이 남는다. 되묻기에 없는 조건('적응증에 따라')은 같은 quote여도 빠진다.
        '약관 근거는 확인할 수 없습니다'는 지급 조건이 없는 판단 보류라 그대로 남는다."""
        visit = self.q07.visit.model_copy(update={"cost_krw": 100000})
        ui = self.q07.model_copy(update={"visit": visit})
        cond = "치료비 100,000원이 발생하였으나, 보험금 지급 여부는 가입 시기와 진료일에 따라 달라질 수 있습니다."
        hold = "이와 관련된 약관 근거는 확인할 수 없습니다."
        drop = ["치료비 100,000원 중 70,000원이 지급될 수 있습니다.", "이 치료는 약관상 보장 대상입니다."]
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_CERTIFICATE"])
        policy = " ".join([cond, hold] + drop)
        v = FakeVerifier(sources={"가입 시기": "calc_result"}, quotes={"가입 시기": "상품명과 가입일을 알려 주세요"})
        out, dropped = self.run_layers(policy=policy, calc=needs, ids=[self.MANUAL], doc_id=None, user_input=ui, verifier=v)
        text = out["policy_amount"].text
        self.assertIn(hold, text)
        for s in drop:
            self.assertNotIn(s, text)
        self.assertEqual([it["sentence"] for it in v.calls[0][0] if "가입 시기" in it["sentence"]], [cond])  # 검증함
        self.assertIn(cond, text)                              # 조건이 되묻기 내용이라 남음
        self.assertFalse(out["policy_amount"].citations)      # 계산 결과 출처라 약관 인용을 붙이지 않음
        bad = "따라서 보장 여부는 치료 횟수와 적응증에 따라 달라질 수 있습니다."
        out, dropped = self.run_layers(policy=bad, calc=needs, ids=[self.MANUAL], doc_id=None, user_input=ui,
                                       verifier=FakeVerifier(sources={"": "calc_result"},
                                                             quotes={"": "상품명과 가입일을 알려 주세요"}))
        self.assertNotIn("적응증에 따라", out["policy_amount"].text)
        self.assertTrue(any(d.startswith("[계산 결과로 보상·지급 조건을 말함]") for d in dropped))
        # 계산·안내 문장 중 지급을 말하는 문장('실제 지급액은 심사에 따라 달라질 수 있어요')이 근거면 인용 없이 남는다
        s2 = "보험사 심사에 따라 실제 지급액이 달라질 수 있습니다."
        out, _ = self.run_layers(policy=s2, calc=needs, ids=[self.MANUAL], doc_id=None, user_input=ui,
                                 verifier=FakeVerifier(quotes={"심사": "실제 지급액은 심사에 따라 달라질 수 있어요"}))
        self.assertIn(s2, out["policy_amount"].text)
        self.assertFalse(out["policy_amount"].citations)

    def test_h20_case_existence_in_public(self):
        """H20: 분쟁사례를 인용하지 않고 '사례는 있지만'이라고 한 문장은 ②에서도 뺀다. 사례를 인용하면 남긴다."""
        out, _ = self.run_layers(public="MRI 치료에 대한 분쟁 사례는 있지만, 조건에 따라 보상 여부가 달라질 수 있습니다 [5].")
        self.assertNotIn("분쟁 사례는 있지만", out["public_caution"].text)
        out, _ = self.run_layers(public="무릎 주사 분쟁 사례에서는 특약 가입 여부가 쟁점이었어요 [6].")
        self.assertIn("특약 가입 여부가 쟁점", out["public_caution"].text)

    def test_normal_policy_explanation_and_citation_kept(self):
        """정상 문장: 근거 번호를 문단 끝에 몰아 적어도 같은 문단의 문장은 그 번호로 검증해 남기고, 그 조각만 인용한다."""
        policy = "도수치료는 3대비급여 조항에서 보상해요. 연간 50회까지 보상해요 [1]."
        v = FakeVerifier()
        out, dropped = self.run_layers(policy=policy, verifier=v)
        self.assertIn("도수치료는 3대비급여 조항에서 보상해요.", out["policy_amount"].text)
        self.assertIn("연간 50회까지 보상해요", out["policy_amount"].text)  # 약관 원문에 있는 횟수
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {self.POL_TABLE})
        items = v.calls[0][0]
        self.assertEqual(len(items), 2)
        self.assertTrue(all([e["text"] for e in it["evidence"]] == [self.cm[self.POL_TABLE].text] for it in items))
        self.assertEqual(v.calls[0][1]["amount_status"].split(":")[0], "computed")
        self.assertFalse(dropped)

    def test_verifier_failure_is_fail_closed(self):
        """의미 검증 모델 오류·시간 초과·잘못된 출력·결과 누락이면 사실 주장을 내보내지 않는다(코드 문장은 남음)."""
        policy = "도수치료는 3대비급여 조항에서 보상해요 [1]."
        unknown = "보험사 심사 결과는 확인할 수 없어요."
        broken = [FakeVerifier(error=TimeoutError("timeout")), FakeVerifier(error=ValueError("parse")),
                  lambda items, ctx: [{"id": 0, "verdict": "maybe", "reason": "?"}],  # 판정 값이 틀림
                  lambda items, ctx: []]                                              # 결과 누락
        for v in broken:
            out, dropped = self.run_layers(policy=policy, unknown=unknown, verifier=v)
            self.assertNotIn("3대비급여 조항에서 보상해요", out["policy_amount"].text)
            self.assertTrue(out["policy_amount"].text.startswith("약관상 예상 금액은 50,000원이에요."))
            self.assertIn(unknown, out["unknown"].text)  # 판단 보류 문장은 검증 대상이 아님
            self.assertFalse(self.chunk_ids(out["policy_amount"]))
            self.assertTrue(any(d.startswith("[의미 검증 실패") for d in dropped))

    def test_verifier_false_rejection_drops_only_that_sentence(self):
        """검증 모델이 정상 문장을 잘못 막으면 그 문장만 빠진다(사유가 기록되고, 다른 문장·코드 금액·계산 근거 인용은 그대로)."""
        policy = "도수치료는 3대비급여 조항에서 보상해요 [1]. 같은 날 치료가 여럿이면 치료마다 공제해요 [2]."
        out, dropped = self.run_layers(policy=policy, calc=self.NEEDS, verifier=FakeVerifier({"3대비급여 조항": "contradicted"}))
        self.assertNotIn("3대비급여 조항에서 보상해요", out["policy_amount"].text)
        self.assertIn("치료마다 공제해요", out["policy_amount"].text)
        self.assertEqual(self.chunk_ids(out["policy_amount"]), {self.POL_EACH})
        self.assertTrue(any(d.startswith("[의미 검증 contradicted: 가짜 판정]") for d in dropped))

    def test_unknown_duplicates_removed(self):
        """10/27 H01·Q06: LLM이 ③을 두 번 내 같은 문장이 두 번 보였다."""
        s = "치료가 산정특례에 해당하는지 여부에 대한 확인이 필요합니다."
        out, dropped = self.run_layers(unknown=[s, s])
        self.assertEqual(out["unknown"].text.count(s), 1)
        self.assertTrue(any(d.startswith("[같은 문장 반복]") for d in dropped))

    def test_answer_calls_verifier_with_claims(self):
        """answer()는 의미 검증을 부르고, 의미 검증 실패면 LLM 사실 주장 없이 계산 결과만 남는다."""
        use_fake_embedding(self)
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", text="도수치료 내용은 3대비급여 표에 있어요 [1].", source_ids=[1])])
        for verifier, kept in ((FakeVerifier(), True), (FakeVerifier(error=TimeoutError()), False)):
            with patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", llm), \
                    patch.object(P, "_call_verifier", verifier):
                a = P.answer(self.q07, FINAL)
            self.assertEqual(len(verifier.calls), 1)
            (self.assertIn if kept else self.assertNotIn)("3대비급여 표에 있어요", a.layers[0].text)
            self.assertEqual((a.shown_status, a.shown_amount_krw), ("computed", 50000))


class ClaimProofTest(unittest.TestCase):
    """실제 유료 호출 없이 주장별 구간 증명과 잘못된 supported 판정을 검증한다."""

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}
        self.gold = gold_items()
        self.table = "KB_4G_2602-p079-02"
        self.standard = "FSS_ESWT_2607-p001-06"

    def check(self, sentences, specs, q="Q21", ids=None, layer="policy_amount", pre_reasons=None):
        ui = self.gold[q].input
        vs = P.load_versions()
        ci = P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs)
        calc = calculate(ci, P.load_rules())
        ids = ids or [self.table, self.standard]
        ret = [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id,
                              layer=self.cm[cid].layer, page_pdf=self.cm[cid].page_pdf)
               for i, cid in enumerate(ids, 1)]
        claims = [P._Claim(layer, 0, s) for s in sentences]
        for c in claims:
            c.nums = list(range(1, len(ret) + 1))
        for c, reason in zip(claims, pre_reasons or []):
            c.reason = reason
        context = P._verifier_context(calc, ui, ci.doc_id, False)

        def verifier(items, ctx):
            out = []
            for it, atom_specs in zip(items, specs):
                spans = [(s, "evidence") for e in it["evidence"] for s in e["spans"]]
                spans += [(s, s["source"]) for s in ctx["source_spans"]]
                atoms = []
                for text, source, needles in atom_specs:
                    chosen = []
                    for needle in needles:
                        matches = [s["id"] for s, src in spans if src == source and needle in s["text"]]
                        self.assertTrue(matches, needle)
                        chosen.append(matches[0])
                    atoms.append(dict(text=text, source=source, span_ids=chosen,
                                      verdict="supported", reason="일부러 모두 승인"))
                out.append(dict(id=it["id"], verdict="supported", reason="가짜", quote="",
                                source="evidence", atoms=atoms))
            return out

        dropped = P.semantic_check(claims, verifier, ret, self.cm, context)
        return claims, dropped

    def test_q27_each_condition_needs_support(self):
        s = "따라서 보장 여부는 치료 횟수와 적응증에 따라 달라질 수 있습니다."
        c, dropped = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]], q="Q27")
        self.assertIn("적응증", c[0].reason)
        self.assertTrue(dropped)

    def test_q27_personal_fact_cannot_use_general_policy(self):
        s = "이번 어깨 치료비 120,000원이 비급여 의료비로 청구되었습니다."
        c, _ = self.check([s], [[(s, "evidence", ["본인이 실제로 부담한 비급여의료비"])]], q="Q27")
        # 10/28부터 입력과 일치하면 입력 사실로 남기되 약관 인용은 붙이지 않는다(Q11). 다른 금액은 계속 뺀다.
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])
        self.assertEqual([p["source"] for p in c[0].provenance], ["user_input"])
        wrong = s.replace("120,000원", "130,000원")
        c, _ = self.check([wrong], [[(wrong, "evidence", ["본인이 실제로 부담한 비급여의료비"])]], q="Q27")
        self.assertIn("금액과 다름", c[0].reason)

    def test_personal_fact_from_structured_input_has_no_policy_citation(self):
        s = "이번 어깨 치료비 120,000원이 비급여 의료비로 청구되었습니다."
        c, _ = self.check([s], [[(s, "user_input", ["120,000원 비급여"])]], q="Q27")
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])

    def test_wrong_personal_amount_blocked_even_with_real_input_span(self):
        s = "이번 어깨 치료비 130,000원이 비급여 의료비로 청구되었습니다."
        c, _ = self.check([s], [[(s, "user_input", ["120,000원 비급여"])]], q="Q27")
        self.assertIn("금액과 다름", c[0].reason)

    def test_q21_current_requirement_blocked(self):
        s = "또한, 치료의 적정성에 대한 증명이 필요합니다."
        c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]])
        self.assertEqual(c[0].reason, "미래 회차 조건을 현재 요구로 설명")

    def test_future_review_guidance_preserved(self):
        s = "향후 증상 개선 확인이 필요한 회차부터 검사 결과 확인이 필요합니다."
        c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]])
        self.assertIsNone(c[0].reason)

    def test_q19_two_real_spans_preserve_normal_explanation(self):
        s = "연간 50회까지 보상하며, 치료의 적정성에 대한 기준도 적용됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["350만원 이내에서 50회", "최초 10회 보장하고"])]], q="Q19",
                          ids=["KB_4G_2401-p079-02"])
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [1])

    def test_q17_short_list_item_still_accepted(self):
        s = "단순한 피로를 원인으로 한 도수치료는 보장되지 않습니다."
        c, _ = self.check([s], [[(s, "evidence", ["가. 단순한 피로 또는 권태"])]], q="Q17",
                          ids=["KB_4G_2602-p083-02"])
        self.assertIsNone(c[0].reason)

    def test_q14_exclusion_and_correct_reference_preserved(self):
        a = "근골격계 이학요법 및 비급여 도수치료를 보상하지 않습니다."
        b = "관련 약관 제4조 17호에 명시되어 있습니다."
        spec = lambda s: [(s, "evidence", ["17. 근골격계 이학요법치료"])]
        c, _ = self.check([a, b], [spec(a), spec(b)], q="Q14", ids=["KB_5G_2607-p101-02"])
        self.assertTrue(all(x.reason is None for x in c))

    def test_q15_header_cannot_support_institutional_change(self):
        a = "관리급여 전환 이후 개인적 필요로 분류됩니다."
        b = "이 내용은 약관 제4조에서 확인할 수 있습니다."
        spec = lambda s: [(s, "evidence", ["공통주)회사는"])]
        c, _ = self.check([a, b], [spec(a), spec(b)], q="Q15", ids=["KB_4G_2602-p083-02"])
        self.assertIsNotNone(c[0].reason)
        self.assertIn("선행 주장", c[1].reason)

    def test_unresolved_reference_is_not_a_standalone_claim(self):
        s = "이 내용은 약관 제3조에서 확인할 수 있습니다."
        c, _ = self.check([s], [[(s, "evidence", ["제3조(보장종목별 보상내용)"])]])
        self.assertIn("가리키는 주장 없음", c[0].reason)

    def test_incomplete_decomposition_rejected(self):
        s = "연간 50회까지 보상하며, 적응증 확인도 필요합니다."
        c, _ = self.check([s], [[("연간 50회까지 보상하며, ", "evidence", ["350만원 이내에서 50회"])]])
        self.assertIn("원문 전체", c[0].reason)

    def test_multiple_atoms_all_required_and_original_text_preserved(self):
        a, b = "연간 50회까지 보상하며, ", "적응증 확인도 필요합니다."
        c, _ = self.check([a + b], [[(a, "evidence", ["350만원 이내에서 50회"]),
                                   (b, "evidence", ["최초 10회 보장하고"])]])
        self.assertIn("적응증", c[0].reason)
        self.assertEqual(c[0].sentence, a + b)

    def test_mixed_sources_in_one_sentence_preserved(self):
        a, b = "치료비 120,000원이 비급여 의료비로 청구되었으며, ", "연간 50회까지 보상합니다."
        c, _ = self.check([a + b], [[(a, "user_input", ["120,000원 비급여"]),
                                   (b, "evidence", ["350만원 이내에서 50회"])]], q="Q27")
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [1])

    def test_q25_unknown_date_is_not_inapplicable(self):
        s = "일반적으로 2026년 7월 1일부터 관리급여 도수치료는 주 2회, 연간 총 15회로 제한됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["주 2회, 연간 총 15회"])]], q="Q25",
                          ids=["MOHW_MANUAL_PR_2607-p001-01"], layer="public_caution")
        self.assertIsNone(c[0].reason)

    def test_unknown_date_cannot_assert_current_application(self):
        s = "이번 도수치료는 주 2회, 연간 총 15회로 제한됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["주 2회, 연간 총 15회"])]], q="Q25",
                          ids=["MOHW_MANUAL_PR_2607-p001-01"], layer="public_caution")
        self.assertIn("진료일 미상", c[0].reason)

    def test_known_date_before_effective_date_blocked(self):
        s = "이번 도수치료는 주 2회, 연간 총 15회로 제한됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["주 2회, 연간 총 15회"])]], q="Q17",
                          ids=["MOHW_MANUAL_PR_2607-p001-01"], layer="public_caution")
        self.assertEqual(c[0].reason, "진료일에 적용되지 않는 근거")

    def test_exception_requires_full_conditions(self):
        s = "일반적으로 2026년 7월 1일부터 관리급여 도수치료는 의사의 판단에 따라 최대 24회 인정됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["수술이나 골절"])]], q="Q25",
                          ids=["MOHW_MANUAL_PR_2607-p001-02"], layer="public_caution")
        self.assertIn("예외 인정 조건", c[0].reason)

    def test_q25_fallback_keeps_exact_exception_source_and_limit(self):
        ids = ["MOHW_MANUAL_QA_2607-p001-02", "MOHW_MANUAL_PR_2607-p001-02"]
        ret = [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id,
                              layer=self.cm[cid].layer, page_pdf=1) for i, cid in enumerate(ids, 1)]
        text, cites = P.general_manual_guidance(self.gold["Q25"].input, ret, self.cm)
        self.assertIn("적용 여부와 실제 보험금 지급 여부는 확인할 수 없어요", text)
        line = next(x for x in self.cm[ids[1]].text.splitlines() if "수술이나 골절" in x)
        self.assertIn(line, text)
        self.assertIn("2026-07-01", text)
        self.assertEqual({c.chunk_id for c in cites}, set(ids))

    def test_source_span_offsets_roundtrip(self):
        for cid in [self.table, "KB_4G_2602-p083-02"]:
            text = self.cm[cid].text
            for s in P.source_spans(text, cid):
                self.assertEqual(text[s["start"]:s["end"]], s["text"])

    def test_fabricated_span_id_is_rejected(self):
        c = P._Claim("policy_amount", 0, "연간 50회까지 보상합니다.")
        atom = P.AtomProof(text=c.body, verdict="supported", source="evidence",
                           span_ids=["invented:0:100"], reason="가짜")
        reason = P._check_proofs(c, [atom], {"evidence": []}, {"source_spans": []}, [], self.cm)
        self.assertIn("구간 없음", reason)

    def test_span_source_cannot_be_changed_to_user_input(self):
        c = P._Claim("policy_amount", 0, "연간 50회까지 보상합니다.")
        span = P.source_spans(self.cm[self.table].text, self.table)[0]
        atom = P.AtomProof(text=c.body, verdict="supported", source="user_input",
                           span_ids=[span["id"]], reason="가짜")
        item = {"evidence": [{"chunk_id": self.table, "spans": [span]}]}
        reason = P._check_proofs(c, [atom], item, {"source_spans": []}, [], self.cm)
        self.assertIn("출처 불일치", reason)

    def test_atom_insufficient_rejects_whole_sentence(self):
        c = P._Claim("policy_amount", 0, "연간 50회까지 보상합니다.")
        atom = P.AtomProof(text=c.body, verdict="insufficient", source="evidence",
                           span_ids=[], reason="조건 불명")
        reason = P._check_proofs(c, [atom], {"evidence": []}, {"source_spans": []}, [], self.cm)
        self.assertIn("주장 의미 검증 insufficient", reason)

    def test_other_policy_edition_is_rejected(self):
        s = "연간 50회까지 보상합니다."
        c, _ = self.check([s], [[(s, "evidence", ["350만원 이내에서 50회"])]],
                          ids=["KB_4G_2401-p079-02"])
        self.assertEqual(c[0].reason, "선택 판과 다른 약관 근거")

    def test_q25_fallback_is_used_in_assembly_without_paid_api(self):
        case = SentenceEvidenceTest()
        case.setUp()
        ui = self.gold["Q25"].input
        ids = ["MOHW_MANUAL_QA_2607-p001-02", "MOHW_MANUAL_PR_2607-p001-02"]
        out, _ = case.run_layers(calc=case.real_calc(ui), ids=ids, doc_id=None,
                                 user_input=ui, verifier=FakeVerifier())
        self.assertIn("일반 기준(2026-07-01 시행)", out["public_caution"].text)
        self.assertIn("관절 구축 또는 강직", out["public_caution"].text)
        self.assertIn("정보가 더 필요해요", out["policy_amount"].text)

    def test_noncontinuous_quote_is_not_accepted_as_one_span(self):
        s = "연간 50회까지 보상합니다."
        c = P._Claim("policy_amount", 0, s)
        c.nums = [1]
        ret = [RetrievedChunk(rank=1, chunk_id=self.table, doc_id="KB_4G_2602", layer="policy", page_pdf=79)]
        text = self.cm[self.table].text
        row = next(x for x in text.splitlines() if "350만원 이내에서 50회" in x)
        note = next(x for x in text.splitlines() if "주) 도수치료" in x)
        self.assertIsNotNone(P.check_quote(c, row + note, ret, self.cm))

    def test_real_verifier_uses_required_atom_schema_but_no_network(self):
        result = P.SentenceProof(id=0, complete=False, atoms=[])
        with patch("langchain_openai.ChatOpenAI") as llm:
            structured = llm.return_value.with_structured_output.return_value
            structured.invoke.return_value = {"parsed": result, "parsing_error": None}
            verdicts = _real_verifier([{"id": 0, "sentence": "검증 문장"}], {})
            self.assertEqual(llm.return_value.with_structured_output.call_args.args[0], P.SentenceProof)
            self.assertEqual(verdicts[0].verdict, "insufficient")

    def test_verifier_defaults_to_mini_independently_of_answer_model(self):
        import os
        with patch.dict(os.environ, {"SILSON_VERIFIER_MODEL": ""}):
            self.assertEqual(P.verifier_model(), "gpt-4o-mini")
            answer_config = FINAL.model_copy(update={"model": "gpt-4o"})
            self.assertEqual(answer_config.model, "gpt-4o")
            self.assertEqual(P.verifier_model(), "gpt-4o-mini")

    def test_verifier_model_override_does_not_change_answer_config(self):
        import os
        with patch.dict(os.environ, {"SILSON_VERIFIER_MODEL": " gpt-4o "}):
            self.assertEqual(P.verifier_model(), "gpt-4o")
            self.assertEqual(FINAL.model, ExperimentConfig.model_fields["model"].default)

    def test_default_temperature_only_model_gets_no_temperature(self):
        """10/28 gpt-6-luna는 temperature=0을 400으로 거부한다. mini는 그대로 temperature=0."""
        import os
        result = P.SentenceProof(id=0, complete=False, atoms=[])
        for model, has_temperature in (("gpt-4o-mini", True), ("gpt-4o", True), ("gpt-6-luna", False), ("gpt-5-mini", False)):
            with self.subTest(model=model), patch.dict(os.environ, {"SILSON_VERIFIER_MODEL": model}), \
                    patch("langchain_openai.ChatOpenAI") as llm:
                llm.return_value.with_structured_output.return_value.invoke.return_value = {
                    "parsed": result, "parsing_error": None}
                _real_verifier([{"id": 0, "sentence": "검증 문장"}], {})
                kwargs = llm.call_args.kwargs
                self.assertEqual(kwargs["model"], model)
                self.assertEqual(kwargs["seed"], 7)
                self.assertEqual("temperature" in kwargs, has_temperature)
                if has_temperature:
                    self.assertEqual(kwargs["temperature"], 0)

    def test_actual_verifier_constructor_uses_separate_setting(self):
        import os
        result = P.SentenceProof(id=0, complete=False, atoms=[])
        with patch.dict(os.environ, {"SILSON_VERIFIER_MODEL": "gpt-4o-mini"}), \
                patch("langchain_openai.ChatOpenAI") as llm:
            llm.return_value.with_structured_output.return_value.invoke.return_value = {
                "parsed": result, "parsing_error": None}
            _real_verifier([{"id": 0, "sentence": "검증 문장"}], {})
            self.assertEqual(llm.call_args.kwargs["model"], "gpt-4o-mini")
            self.assertEqual(llm.return_value.with_structured_output.call_args.args[0], P.SentenceProof)

    def test_duplicate_sentence_verdicts_fail_closed(self):
        c = P._Claim("policy_amount", 0, "연간 50회까지 보상합니다.")
        verdict = dict(id=0, verdict="supported", source="evidence", quote="", reason="중복")
        P.semantic_check([c], lambda items, ctx: [verdict, verdict], [], self.cm, {})
        self.assertIn("중복 판정", c.reason)

    def test_known_independent_claims_cannot_be_approved_as_one_atom(self):
        s = "치료비 120,000원이 청구되었으며, 연간 50회까지 보상합니다."
        c, _ = self.check([s], [[(s, "evidence", ["350만원 이내에서 50회"])]], q="Q27")
        self.assertEqual(c[0].reason, "독립 주장 경계가 분해되지 않음")

    def test_benefit_and_nonbenefit_are_not_substring_matches(self):
        s = "이번 치료비 120,000원이 급여 의료비로 청구되었습니다."
        c, _ = self.check([s], [[(s, "user_input", ["120,000원 비급여"])]], q="Q27")
        self.assertIn("청구 구분과 다름", c[0].reason)

    def test_user_date_is_checked_against_structured_date(self):
        s = "이번 진료일은 2026년 9월 15일입니다."
        c, _ = self.check([s], [[(s, "user_input", ["진료일 2026-09-14"])]], q="Q27")
        self.assertIn("진료일과 다름", c[0].reason)

    def test_general_rule_not_mistaken_for_personal_fact(self):
        self.assertFalse(P._personal_fact("통원하여 발생한 비급여 의료비를 보상합니다."))

    def test_verifier_does_not_add_free_text_medical_input(self):
        ui = self.gold["Q27"].input
        ui = ui.model_copy(update={"visit": ui.visit.model_copy(update={"disease_text": "전송하지 않을 자유문장"})})
        self.assertNotIn("전송하지 않을", str(P.structured_visit(ui)))

    def test_citation_is_attached_only_to_evidence_atom(self):
        a = "치료비 120,000원이 비급여로 청구되었으며, "
        b = "연간 50회까지 보상하며, "
        d = "보험사 심사에 따라 지급액이 달라질 수 있습니다."
        c, _ = self.check([a + b + d], [[(a, "user_input", ["120,000원 비급여"]),
                                        (b, "evidence", ["350만원 이내에서 50회"]),
                                        (d, "calc_result", ["실제 지급액은 심사에 따라"])]], q="Q27")
        self.assertIsNone(c[0].reason)
        rendered = P.claim_with_markers(c[0])
        self.assertEqual(rendered, a + b.rstrip() + " [1] " + d)
        proof = c[0].provenance[1]["spans"][0]
        self.assertEqual(self.cm[proof["chunk_id"]].text[proof["start"]:proof["end"]], proof["text"])

    def test_current_review_requirement_is_not_exempt_as_uncertainty(self):
        s = "증상 개선 확인이 필요합니다."
        self.assertTrue(P.is_claim(s))
        c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]])
        self.assertEqual(c[0].reason, "미래 회차 조건을 현재 요구로 설명")

    def test_plain_judgment_reservation_is_preserved_without_quote(self):
        for s in ["또한, 입력된 정보만으로는 추가적인 판단이 어렵습니다.",
                  "입력된 정보만으로는 추가적인 판단을 내릴 수 없습니다."]:
            self.assertFalse(P.is_claim(s), s)
            c, dropped = self.check([s], [])
            self.assertIsNone(c[0].reason)
            self.assertFalse(dropped)

    def test_q01_q03_normal_source_links_to_code_amount_preserved(self):
        for q, cid in [("Q01", "KB_5G_2607-p097-02"), ("Q03", "KB_5G_2607-p096-04")]:
            with self.subTest(q=q):
                a = f"보장 금액은 {self.gold[q].expected.amount_krw:,}원입니다."
                b = "이 내용은 약관 제3조와 제5조에 근거합니다."
                c, _ = self.check([a, b], [[(b, "evidence", ["①회사는"])]], q=q, ids=[cid],
                                  pre_reasons=["①③의 수치는 코드가"])
                self.assertIsNone(c[1].reason)


    def test_q08_unconditional_payout_blocked_even_when_model_supports(self):
        for s in ["이번 증식치료는 보장됩니다.", "이번 증식치료는 보상 대상입니다.",
                  "보험금이 지급됩니다.", "이번 치료는 지급이 가능합니다.",
                  "영수증이 있다면 이번 증식치료는 보장됩니다.",
                  "증상 개선이 확인된 경우이므로 이번 증식치료는 보장됩니다."]:
            with self.subTest(sentence=s):
                c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]], q="Q08")
                self.assertIn("미확인 약관 지급 조건", c[0].reason)

    def test_q08_conditional_guidance_preserved(self):
        s = "증상 개선이 확인된 경우에만 이번 증식치료는 보장됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]], q="Q08")
        self.assertIsNone(c[0].reason)

    def test_q08_mentioning_condition_does_not_claim_it_was_satisfied(self):
        s = "증상 개선 확인이 필요하지만 이번 증식치료는 보장됩니다."
        c, _ = self.check([s], [[(s, "evidence", ["최초 10회 보장하고"])]], q="Q08")
        self.assertIn("미확인 약관 지급 조건", c[0].reason)

    def test_required_condition_applies_to_other_treatments(self):
        for treatment in ("eswt", "manual_therapy", "prolotherapy"):
            ui = self.gold["Q08"].input
            changes = {"treatment": treatment}
            if treatment == "manual_therapy":
                changes["visit_date"] = date(2026, 6, 20)  # 관리급여 전환 전의 약관상 3대비급여 사례
            ui = ui.model_copy(update={"visit": ui.visit.model_copy(update=changes)})
            vs = P.load_versions()
            calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs), P.load_rules())
            context = P._verifier_context(calc, ui, "KB_4G_2602", False)
            self.assertTrue(context["required_policy_conditions"])
            self.assertIsNotNone(P.mandatory_condition_reason("이번 치료는 보장됩니다.", context))

    def test_required_condition_follows_calculator_rule_threshold(self):
        ui = self.gold["Q08"].input
        ui = ui.model_copy(update={"history": ui.history[:3]})
        rules = [r.model_copy(update={"value": 3}) if r.param in ("first_block_count", "review_block_count")
                 else r for r in P.load_rules()]
        vs = P.load_versions()
        calc = calculate(P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs), rules)
        self.assertIn("ASK_IMPROVEMENT", calc.ask_back)
        with patch.object(P, "load_rules", return_value=rules):
            context = P._verifier_context(calc, ui, "KB_4G_2602", False)
        self.assertIsNotNone(P.mandatory_condition_reason("이번 치료는 보장됩니다.", context))
        self.assertTrue(all(r["value"] == 3 for r in context["required_policy_conditions"][0]["rules"]))

    def test_public_standard_asks_do_not_become_policy_payout_conditions(self):
        calc = CalcResult(amount_status="computed", amount_krw=50000,
                          ask_back=["ASK_BODY_PART", "ASK_DISEASE"], warnings=["FSS_ESWT_APPLIES"])
        self.assertEqual(P.required_policy_conditions(calc), [])

    def test_q19_general_rule_explanation_is_not_current_payout(self):
        calc = CalcResult(amount_status="computed", amount_krw=50000, ask_back=["ASK_IMPROVEMENT"])
        context = {"required_policy_conditions": P.required_policy_conditions(calc)}
        self.assertIsNone(P.mandatory_condition_reason("약관은 연간 한도 내에서 보상해요.", context))

    def test_condition_before_one_clause_does_not_exempt_later_unconditional_payout(self):
        context = {"required_policy_conditions": [{"code": "ASK_IMPROVEMENT"}]}
        s = "증상 개선이 확인되면 보장됩니다. 하지만 이번 치료는 보장됩니다."
        self.assertIsNotNone(P.mandatory_condition_reason(s, context))

    def test_exclusion_reference_does_not_exempt_later_payout(self):
        context = {"required_policy_conditions": [{"code": "ASK_IMPROVEMENT"}]}
        s = "보상하지 않는 사항도 있지만 이번 증식치료는 보장됩니다."
        self.assertIsNotNone(P.mandatory_condition_reason(s, context))

    def test_unknown_payment_amount_is_not_payment_confirmation(self):
        context = {"required_policy_conditions": [{"code": "ASK_IMPROVEMENT"}]}
        self.assertIsNone(P.mandatory_condition_reason("이번 보장되는 금액은 확인할 수 없습니다.", context))

    def test_q19_spacing_difference_keeps_annual_and_review_explanation(self):
        a, b = "또한, 연간 50회까지 보상하며,", "치료의 적정성에 대한 기준도 적용됩니다."
        original = a + " " + b
        c, _ = self.check([original], [[(a, "evidence", ["최초 10회 보장하고"]),
                                       (b, "evidence", ["최초 10회 보장하고"])]],
                          q="Q19", ids=["KB_4G_2401-p079-02"])
        self.assertIsNone(c[0].reason)
        self.assertEqual(P._body(P.claim_with_markers(c[0])).replace("  ", " "), original)

    def test_q27_leading_space_in_second_atom_keeps_original_boundary(self):
        a = "이번 어깨 체외충격파 치료에 대해 보장 여부는 확인할 수 없지만,"
        b = " 치료비 120,000원이 비급여 의료비로 청구되었습니다."
        c, _ = self.check([a + b], [[(a, "calc_result", ["금액을 계산하려면 정보가 더 필요해요"]),
                                    (b, "user_input", ["120,000원 비급여"])]], q="Q27")
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])
        self.assertEqual(P.claim_with_markers(c[0]), a + b)

    def test_q21_calculation_status_survives_whitespace_boundary_change(self):
        a = "이번 치료는 보장 여부를 확인할 수 없으며,"
        b = "금액은 아직 계산되지 않았습니다."
        c, _ = self.check([a + " " + b], [[(a, "calc_result", ["금액을 계산하려면 정보가 더 필요해요"]),
                                         (b, "calc_result", ["금액을 계산하려면 정보가 더 필요해요"])]])
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])

    def test_atom_alignment_does_not_allow_number_or_negation_changes(self):
        for original, changed in [("연간 50회까지 보상합니다.", "연간 60회까지 보상합니다."),
                                  ("보상하지 않습니다.", "보상합니다."),
                                  ("최초 10회 이후 확인이 필요합니다.", "확인이 필요합니다."),
                                  ("연간 12회입니다.", "연간 1 2회입니다.")]:
            atom = P.AtomProof(text=changed, verdict="supported", source="evidence", span_ids=[], reason="가짜")
            self.assertIsNone(P.align_claim_atoms(original, [atom]))

    def test_atom_boundary_cannot_separate_negation(self):
        atoms = [P.AtomProof(text=s, verdict="supported", source="evidence", span_ids=[], reason="가짜")
                 for s in ("이 치료는 보상하지 ", "않습니다.")]
        self.assertIsNone(P.align_claim_atoms("이 치료는 보상하지 않습니다.", atoms))

    @staticmethod
    def atoms(*texts):
        return [P.AtomProof(text=t, verdict="supported", source="evidence", span_ids=[], reason="가짜") for t in texts]

    def test_atom_alignment_restores_comma_between_atoms(self):
        """10/27 문장별 mini Q19·Q22: atom 사이 쉼표만 빼고 돌려줘 정상 설명이 빠졌다."""
        body = "체외충격파 치료는 연간 12회 이내로 시행해야 하며, 부위당 6회로 제한됩니다."
        aligned = P.align_claim_atoms(body, self.atoms("체외충격파 치료는 연간 12회 이내로 시행해야 하며", "부위당 6회로 제한됩니다."))
        self.assertEqual("".join(a.text for a in aligned), body)
        self.assertEqual(aligned[0].text, "체외충격파 치료는 연간 12회 이내로 시행해야 하며, ")

    def test_atom_alignment_restores_additive_lead_only(self):
        """'또한·특히'는 원문 그대로 앞 atom에 붙인다. 예외·대조·지시 표현이 빠지면 계속 실패한다."""
        rest = "연간 50회까지 보상하며, 치료의 적정성에 대한 기준도 적용됩니다."
        for lead in ("또한, ", "특히 ", "따라서 "):
            aligned = P.align_claim_atoms(lead + rest, self.atoms("연간 50회까지 보상하며", "치료의 적정성에 대한 기준도 적용됩니다."))
            self.assertEqual("".join(a.text for a in aligned), lead + rest)
            self.assertTrue(aligned[0].text.startswith(lead.strip()))
        for lead in ("다만, ", "단, ", "하지만 ", "그러나 ", "이는 ", "즉, ", "이에 따라 ", "하지만 약관에 따르면, "):
            with self.subTest(lead=lead):
                self.assertIsNone(P.align_claim_atoms(lead + rest, self.atoms(rest)))

    def test_atom_alignment_still_blocks_changed_content(self):
        cases = [("연간 1,000원을 공제합니다.", ("연간 1", "000원을 공제합니다.")),  # 숫자 안 쉼표로 나누기
                 ("보상하지 않으며, 연간 50회입니다.", ("보상하며", "연간 50회입니다.")),  # 부정 삭제
                 ("시행해야 하며, 부위당 6회입니다.", ("시행해야 한다.", "부위당 6회입니다.")),  # 10/27 Q13: 어미 변경
                 ("또한, 연간 50회입니다.", ("또한 연간 60회입니다.",)),  # 접속어가 맞아도 숫자 변경
                 ("또한, 연간 50회, 부위당 6회입니다.", ("또한, 연간 50회 부위당 6회입니다.",)),  # atom 안 쉼표 누락
                 ("보상하지, 않습니다.", ("보상하지", "않습니다."))]  # 쉼표를 건너 부정 분리
        for body, texts in cases:
            with self.subTest(body=body):
                self.assertIsNone(P.align_claim_atoms(body, self.atoms(*texts)))

    def test_inferential_lead_needs_kept_antecedent(self):
        """'따라서'로 분해에서 빠진 접속어를 복구하되, 이끄는 앞 문장이 빠지면 결론 문장도 뺀다."""
        a = "단순한 피로를 원인으로 한 치료는 보상하지 않습니다."
        b = "따라서 피로를 원인으로 한 도수치료는 보장되지 않습니다."
        tail = "피로를 원인으로 한 도수치료는 보장되지 않습니다."
        specs = [[(a, "evidence", ["가. 단순한 피로 또는 권태"])], [(tail, "evidence", ["가. 단순한 피로 또는 권태"])]]
        c, _ = self.check([a, b], specs, q="Q17", ids=["KB_4G_2602-p083-02"])
        self.assertEqual([x.reason for x in c], [None, None])
        self.assertTrue(P.claim_with_markers(c[1]).startswith("따라서 "))
        c, _ = self.check([a, b], specs[1:], q="Q17", ids=["KB_4G_2602-p083-02"], pre_reasons=["가짜 삭제"])
        self.assertEqual(c[1].reason, "추론 접속어의 선행 주장이 검증되지 않음")
        c, _ = self.check([b], specs[1:], q="Q17", ids=["KB_4G_2602-p083-02"])
        self.assertEqual(c[0].reason, "추론 접속어가 가리키는 주장 없음")

    def test_q13_claim_not_in_cited_standard_is_blocked(self):
        """10/28 Q13: '기준이 모호해 분쟁'(배경 조각 p001-03에 있음)을 연 12회 기준 구간(p001-06)으로 인용해 통과했다."""
        s = "체외충격파 치료는 적응증 및 시행 횟수에 대한 기준이 모호하여 분쟁이 발생할 수 있습니다."
        c, _ = self.check([s], [[(s, "evidence", ["연간 12회(부위당 6회"])]], q="Q13", ids=[self.standard],
                          layer="public_caution")
        self.assertEqual(c[0].reason, "주장 조건이 근거에 없음: 모호")
        self.assertEqual(P._support_reason("체외충격파 치료는 연 12회로 제한돼요.", "도수치료는 주 2회로 제한", {}),
                         "다른 치료의 근거로 주장")
        self.assertIsNone(P._support_reason("도수치료는 기준이 모호해요.", "도수치료의 경우 기준이 모호하여", {}))

    def test_q22_personal_count_uses_calc_not_standard_citation(self):
        """10/28 Q22: 이번 치료의 기준 초과는 계산 경고로만 확인하고 금감원 기준 원문을 인용하지 않는다."""
        a = "이번 치료는 금감원 기준에 따라 연간 12회를 초과하였고, "
        b = "부위당 6회도 초과하였습니다."
        spec = [[(a, "evidence", ["연간 12회(부위당 6회"]), (b, "evidence", ["연간 12회(부위당 6회"])]]
        c, _ = self.check([a + b], spec, q="Q22", ids=[self.standard], layer="public_caution")
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])
        self.assertEqual([p["source"] for p in c[0].provenance], ["calc_result", "calc_result"])
        # 계산 경고에 없는 횟수(연 15회 초과)는 기준 원문으로도 계산으로도 통과하지 못한다
        wrong = "이번 치료는 연간 15회를 초과하였습니다."
        c, _ = self.check([wrong], [[(wrong, "evidence", ["연간 12회(부위당 6회"])]], q="Q22", ids=[self.standard],
                          layer="public_caution")
        self.assertEqual(c[0].reason, "개인 횟수 판단이 계산 결과에 없음")
        # Q21(2회째, 경고 없음)에서는 같은 초과 문장이 통과하지 못한다
        c, _ = self.check([a + b], spec, q="Q21", ids=[self.standard], layer="public_caution")
        self.assertEqual(c[0].reason, "개인 횟수 판단이 계산 결과에 없음")

    def test_q11_input_restatement_classified_as_evidence_is_rechecked_against_input(self):
        s = "이번 치료는 체외충격파 치료로, 어깨와 발목 두 부위를 같은 날 치료받으셨습니다."
        c, _ = self.check([s], [[(s, "evidence", ["연간 12회(부위당 6회"])]], q="Q11", ids=[self.standard],
                          layer="public_caution")
        self.assertIsNone(c[0].reason)
        self.assertEqual(c[0].nums, [])
        for wrong, why in [(s.replace("발목", "무릎"), "부위와 다름"), (s.replace("두 부위", "세 부위"), "부위 수와 다름"),
                           ("어깨와 발목 두 부위를 치료받으셨으므로 각각 보상됩니다.", "일반 약관·기준으로 입증")]:
            with self.subTest(wrong=wrong):
                c, _ = self.check([wrong], [[(wrong, "evidence", ["연간 12회(부위당 6회"])]], q="Q11",
                                  ids=[self.standard], layer="public_caution")
                self.assertIn(why, c[0].reason)

    def test_q14_duplicate_atom_restored_only_when_exact_and_all_supported(self):
        s = "단순한 피로를 원인으로 한 도수치료는 보장되지 않습니다."
        tail = "도수치료는 보장되지 않습니다."
        spec = [(s, "evidence", ["가. 단순한 피로 또는 권태"]), (tail, "evidence", ["가. 단순한 피로 또는 권태"])]
        c, _ = self.check([s], [spec], q="Q17", ids=["KB_4G_2602-p083-02"])
        self.assertIsNone(c[0].reason)
        self.assertEqual(P.claim_with_markers(c[0]).count("도수치료"), 1)
        atoms = self.atoms(s, tail)
        self.assertEqual(P.dedupe_atoms(atoms), atoms[:1])
        self.assertEqual(P.dedupe_atoms(self.atoms(s, s)), self.atoms(s))
        # 중복을 빼도 숫자·부정이 다르면 복원되지 않는다
        self.assertIsNone(P.align_claim_atoms(s, P.dedupe_atoms(self.atoms(s.replace("않습니다", "습니다"), tail))))
        # 중복 atom이 supported가 아니면 문장 전체를 뺀다
        def verifier(items, ctx):
            span = next(x["id"] for e in items[0]["evidence"] for x in e["spans"] if "단순한 피로" in x["text"])
            return [dict(id=0, verdict="supported", reason="가짜", quote="", source="evidence", atoms=[
                dict(text=s, source="evidence", span_ids=[span], verdict="supported", reason="가짜"),
                dict(text=tail, source="evidence", span_ids=[span], verdict="insufficient", reason="가짜 부족")])]
        claim = P._Claim("policy_amount", 0, s)
        claim.nums = [1]
        ret = [RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p083-02", doc_id="KB_4G_2602", layer="policy", page_pdf=83)]
        P.semantic_check([claim], verifier, ret, self.cm, P._verifier_context(*self.calc_args("Q17")))
        self.assertIn("insufficient", claim.reason)

    def calc_args(self, q):
        ui = self.gold[q].input
        vs = P.load_versions()
        ci = P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs)
        return calculate(ci, P.load_rules()), ui, ci.doc_id, False

    def test_chunk_id_only_span_is_not_a_valid_citation(self):
        """10/27 문장별 mini Q01·Q14·Q17: 구간 대신 청크 ID만 적은 응답은 계속 근거로 인정하지 않는다."""
        s = "단순한 피로를 원인으로 한 도수치료는 보장되지 않습니다."
        c = P._Claim("policy_amount", 0, s)
        c.nums = [1]
        ret = [RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p083-02", doc_id="KB_4G_2602", layer="policy", page_pdf=83)]
        atom = dict(text=s, source="evidence", span_ids=["KB_4G_2602-p083-02"], verdict="supported", reason="가짜")
        P.semantic_check([c], lambda items, ctx: [dict(id=0, verdict="supported", reason="가짜", quote="",
                                                       source="evidence", atoms=[atom])], ret, self.cm, {})
        self.assertEqual(c.reason, "주장 근거 구간 없음 또는 출처 불일치")


class ExplanationKeepTest(unittest.TestCase):
    """10/28 A/B: B가 정상 설명을 지운 경로(P1~P6). 안전 검사는 그대로인지 함께 본다. 유료 호출 없음."""

    def setUp(self):
        self.case = SentenceEvidenceTest()
        self.case.setUp()
        self.cm = self.case.cm
        self.gold = gold_items()

    def calc_of(self, ui):
        vs = P.load_versions()
        ci = P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs)
        return calculate(ci, P.load_rules()), ci.doc_id

    # P1 ---------------------------------------------------------------------------------------------
    def test_p1_visit_facts_has_user_entered_disease_not_diagnosis(self):
        facts = P.visit_facts(self.gold["Q17"].input)
        line = next(f for f in facts if "진료 사유" in f)
        self.assertEqual(line, "사용자가 입력한 진료 사유: 단순한 피로·권태")
        # B′ Q17: '(…의사 진단 확인 아님)'의 부정 표현을 검증 모델이 사실 미확인으로 읽었다. 긍정형으로만 쓴다
        for banned in ("아님", "않", "미확인", "진단", "일상생활", "지장", "보상하지 않는"):
            self.assertNotIn(banned, line)  # 부정·진단 동일시·입력에 없는 조건(일상생활 지장)·결론을 붙이지 않는다
        ui = self.gold["Q17"].input
        v = ui.visit.model_copy(update={"disease": "plantar_fasciitis"})
        self.assertIn("사용자가 입력한 진료 사유: 족저근막염", P.visit_facts(ui.model_copy(update={"visit": v})))
        for disease, text in ((None, None), ("other", "개인 메모 질환명")):
            v = ui.visit.model_copy(update={"disease": disease, "disease_text": text})
            facts = P.visit_facts(ui.model_copy(update={"visit": v}))
            self.assertFalse(any("진료 사유" in f for f in facts))
            self.assertFalse(any("개인 메모" in f for f in facts))  # 자유 서술은 보내지 않는다

    # P2 ---------------------------------------------------------------------------------------------
    def each_rule_line(self):
        line = next(x for x in self.cm[self.case.POL_EACH].text.splitlines() if "2종류(회) 이상" in x)
        return line[line.index("의료기관"):line.index("적용합니다") + len("적용합니다")]

    def test_p2_verbatim_policy_quote_detection(self):
        quote = self.each_rule_line()
        ret = [RetrievedChunk(rank=1, chunk_id=self.case.POL_EACH, doc_id="KB_4G_2602", layer="policy", page_pdf=80),
               RetrievedChunk(rank=2, chunk_id=self.case.CASE, doc_id="FSS_CASE_072", layer="fss_case", page_pdf=1)]

        def claim(text, layer="policy_amount", nums=(1,)):
            c = P._Claim(layer, 0, text)
            c.nums = list(nums)
            return c
        s = f'이와 관련된 약관 근거는 다음과 같습니다: "{quote}"'
        self.assertTrue(P.verbatim_policy_quote(claim(s), ret, self.cm, "KB_4G_2602"))
        changed = s.replace("2회 이상", "3회 이상")
        self.assertFalse(P.verbatim_policy_quote(claim(changed), ret, self.cm, "KB_4G_2602"))  # 말을 바꾼 인용
        self.assertFalse(P.verbatim_policy_quote(claim(s), ret, self.cm, "KB_5G_2607"))  # 다른 판
        self.assertFalse(P.verbatim_policy_quote(claim(s, "public_caution"), ret, self.cm, "KB_4G_2602"))
        case_line = next(x for x in self.cm[self.case.CASE].text.splitlines() if len(x.strip()) > 30).strip()[:40]
        self.assertFalse(P.verbatim_policy_quote(claim(f'관련 약관에 "{case_line}"라고 명시되어 있습니다', nums=(2,)),
                                                 ret, self.cm, "KB_4G_2602"))  # 사례·당사자 주장 조각은 대상 아님
        self.assertFalse(P.verbatim_policy_quote(claim("이와 관련된 약관 근거는 제3조에 명시되어 있습니다"), ret, self.cm, "KB_4G_2602"))

    def test_p2_verbatim_quote_survives_dropped_antecedent_but_paraphrase_does_not(self):
        quote = self.each_rule_line()
        wrong = "따라서 보상은 1개 부위에 대해서만 이루어질 수 있습니다 [2]. "
        # 실제 Q11처럼 정보 부족(계산식 없음). 계산된 경우의 공제 설명은 기존대로 코드만 쓴다('계산 설명은 코드가')
        needs = CalcResult(amount_status="needs_input", ask_back=["ASK_COST"], coverage="three_nonbenefit")
        for body, kept in ((f'이와 관련된 약관 근거는 다음과 같습니다: "{quote}" [2].', True),
                           (f'이와 관련된 약관 근거는 다음과 같습니다: "{quote.replace("동일한", "같은")}" [2].', False)):
            with self.subTest(kept=kept):
                v = FakeVerifier({"1개 부위": "insufficient"}, quotes={"이와 관련된": quote})
                out, dropped = self.case.run_layers(policy=wrong + body, calc=needs, verifier=v)
                self.assertNotIn("1개 부위에 대해서만", out["policy_amount"].text)
                (self.assertIn if kept else self.assertNotIn)(quote[:20], out["policy_amount"].text)
        out, _ = self.case.run_layers(policy=wrong + f'이와 관련된 약관 근거는 다음과 같습니다: "{quote}" [2].',
                                      verifier=FakeVerifier({"1개 부위": "insufficient"}, quotes={"이와 관련된": quote}))
        self.assertNotIn(quote[:20], out["policy_amount"].text)  # 계산된 경우: 기존 '계산 설명은 코드가' 그대로

    # P3 ---------------------------------------------------------------------------------------------
    def test_p3_deductible_rule_only_when_conditions_confirmed(self):
        ui = self.gold["Q27"].input
        calc, doc = self.calc_of(ui)
        text, cites = P.deductible_guidance(calc, ui, doc)
        self.assertIn("1회당 3만원과 보장대상의료비의 30% 중 큰 금액", text)
        self.assertEqual([(c.doc_id, c.page_pdf, c.layer) for c in cites], [("KB_4G_2602", 79, "policy")])
        self.assertIsNone(re.search(r"보상됩니다|지급|받을 수|예상 금액|원이에요", text))  # 지급 여부·금액을 말하지 않는다
        cert = ui.certificate
        blocked = {
            "담보 모름": (calc, ui.model_copy(update={"certificate": cert.model_copy(update={"coverages": None})})),
            "특약 미가입": (calc, ui.model_copy(update={"certificate": cert.model_copy(update={
                "coverages": [c for c in cert.coverages if c.code != "three_nonbenefit"]})})),
            "원인 되묻기 중": (calc.model_copy(update={"ask_back": calc.ask_back + ["ASK_CAUSE"]}), ui),
            "금액 계산됨": (CalcResult(amount_status="computed", amount_krw=1, coverage=calc.coverage), ui),
            "진료일 모름": (calc, ui.model_copy(update={"visit": ui.visit.model_copy(update={"visit_date": None})})),
            "영수증 칸 모름": (calc, ui.model_copy(update={"visit": ui.visit.model_copy(update={"billing_category": None})})),
        }
        for name, (c, u) in blocked.items():
            with self.subTest(name):
                self.assertEqual(P.deductible_guidance(c, u, doc), ("", []))
        q11 = self.gold["Q11"].input  # 같은 날 두 항목: 어느 항목의 공제인지 한 줄로 말하지 않는다
        self.assertEqual(P.deductible_guidance(self.calc_of(q11)[0], q11, doc)[0], "")
        draft_rules = [r.model_copy(update={"status": "draft"}) if r.rule_id.startswith("G4_3NB_MSK_DED") else r
                       for r in P.load_rules()]
        with patch.object(P, "load_rules", lambda: draft_rules):
            self.assertEqual(P.deductible_guidance(calc, ui, doc), ("", []))

    def test_p3_in_answer_and_llm_numbers_still_code_only(self):
        """①에 코드 공제 안내가 붙고, LLM이 쓴 공제 숫자 문장(B1의 틀린 '…중 큰 금액이 보상됩니다')은 계속 빠진다."""
        use_fake_embedding(self)
        llm = FakeLLM(layers=[DraftLayer(layer="policy_amount", source_ids=[1],
                                         text="체외충격파 치료는 1회당 30,000원과 보장대상의료비의 30% 중 큰 금액이 보상됩니다 [1].")])
        with patch.object(P, "EMBEDDING_MODEL", FAKE), patch.object(P, "_call_llm", llm):
            a = P.answer(self.gold["Q27"].input, FINAL)
        first = a.layers[0].text
        self.assertEqual((a.shown_status, a.shown_amount_krw), ("needs_input", None))
        self.assertIn("약관의 공제 기준은 '1회당 3만원과 보장대상의료비의 30% 중 큰 금액'", first)
        self.assertNotIn("큰 금액이 보상됩니다", first)
        self.assertIn(("KB_4G_2602", 79), [(c.doc_id, c.page_pdf) for c in a.layers[0].citations])

    # P4 ---------------------------------------------------------------------------------------------
    def test_p4_dates_are_not_period_quantities(self):
        s = "도수치료는 연간 총 15회로 제한되며, 2026년의 경우 7월 1일부터 12월 31일까지 15회가 적용됩니다."
        self.assertEqual([m.group(0) for m in P._MONEY_RE.finditer(s)], [])
        src = self.cm["MOHW_MANUAL_QA_2607-p001-08"].text
        self.assertIsNone(P._quantity_reason(P._Claim("public_caution", 0, s), [src]))
        # 기간 수치는 계속 원문과 대조한다
        self.assertEqual([m.group(0) for m in P._MONEY_RE.finditer("30일 이내, 90일까지, 1일당 2만원")],
                         ["30일 이내", "90일까지", "1일당", "2만원"])
        self.assertIsNotNone(P._quantity_reason(P._Claim("public_caution", 0, "도수치료는 90일 이내에 15회까지예요."), [src]))

    # P5·P6 ------------------------------------------------------------------------------------------
    def test_p5_label_without_content_is_removed(self):
        out, dropped = self.case.run_layers(unknown="(확인할 수 없는 사항: [3])", public="(주의점 근거: [3])",
                                            verifier=FakeVerifier())
        self.assertNotIn("확인할 수 없는 사항:", out["unknown"].text)
        self.assertNotIn("(주의점", out["public_caution"].text)
        self.assertTrue(any(d.startswith("[내용 없는 라벨]") for d in dropped))
        out, _ = self.case.run_layers(unknown="(확인할 수 없는 사항: 보험사 심사 결과)", verifier=FakeVerifier())
        self.assertIn("보험사 심사 결과", out["unknown"].text)  # 내용이 있으면 남긴다

    def test_p6_vacuous_unknown_removed_but_specific_kept(self):
        u = "현재로서는 확인할 수 없는 사항입니다. 현재로서는 보장 여부를 확정할 수 없습니다. 이전 치료 이력이 필요합니다."
        out, dropped = self.case.run_layers(unknown=u, verifier=FakeVerifier())
        self.assertNotIn("확인할 수 없는 사항입니다", out["unknown"].text)
        self.assertIn("보장 여부를 확정할 수 없습니다", out["unknown"].text)
        self.assertIn("이전 치료 이력이 필요합니다", out["unknown"].text)
        self.assertTrue(any(d.startswith("[대상 없는 판단 보류]") for d in dropped))

    def test_p6_referential_vacuous_removed_but_named_target_kept(self):
        """B′ Q08·Q22·Q25: '이와 관련된 사항/정보/약관은 확인할 수 없습니다'는 대상이 지시어뿐이다."""
        for s in ("이와 관련된 사항은 확인할 수 없습니다.", "이와 관련된 정보는 확인할 수 없습니다.",
                  "이와 관련된 약관은 확인할 수 없습니다.", "현재로서는 이와 관련된 내용은 확인할 수 없습니다."):
            self.assertIsNotNone(P._VACUOUS_UNKNOWN_RE.fullmatch(s), s)
        for s in ("보험사 심사나 의료자문과 관련된 사항은 확인할 수 없습니다.", "필요 서류와 관련된 정보는 확인할 수 없습니다.",
                  "이와 관련된 진료비 영수증이 필요합니다.", "이전 치료 이력과 관련된 정보는 확인할 수 없습니다."):
            self.assertIsNone(P._VACUOUS_UNKNOWN_RE.fullmatch(s), s)
        u = "이와 관련된 정보는 확인할 수 없습니다. 보험사 심사나 의료자문과 관련된 사항은 확인할 수 없습니다."
        out, dropped = self.case.run_layers(unknown=u, verifier=FakeVerifier())
        self.assertNotIn("이와 관련된 정보는", out["unknown"].text)
        self.assertIn("보험사 심사나 의료자문과 관련된 사항은 확인할 수 없습니다", out["unknown"].text)

    # 안전: 그대로 막혀야 하는 것 --------------------------------------------------------------------
    def test_safety_status_conflict_and_party_claim_still_blocked(self):
        s = "체외충격파 치료는 동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상됩니다."
        self.assertEqual(len(P.drop_status_conflicts(s, CalcResult(amount_status="needs_input", ask_back=["ASK_COST"]))[1]), 1)
        party = "보험회사가 지급을 거절할 수 있습니다 [6]."
        out, dropped = self.case.run_layers(public=party, calc=self.case.NEEDS, verifier=FakeVerifier())
        self.assertNotIn("거절할 수 있습니다", out["public_caution"].text)


class IndependentVerifierTest(unittest.TestCase):
    """단일 문장 API 계약. 모든 API 객체는 mock이며 실제 네트워크를 사용하지 않는다."""

    def response(self, item_id, text="약관을 설명합니다."):
        return {"parsed": P.SentenceProof(id=item_id, complete=True, atoms=[P.AtomProof(
            text=text, source="evidence", span_ids=["synthetic:0:10"], verdict="supported", reason="가짜")]),
                "parsing_error": None}

    def test_each_sentence_has_an_independent_request_and_single_response(self):
        import json
        items = [{"id": 7, "sentence": "첫 문장"}, {"id": 12, "sentence": "둘째 문장"}]
        with patch("langchain_openai.ChatOpenAI") as llm:
            structured = llm.return_value.with_structured_output.return_value
            structured.invoke.side_effect = [self.response(7), self.response(12)]
            results = _real_verifier(items, {"visit_facts": ["공통 입력"]})
            self.assertEqual([r.id for r in results], [7, 12])
            self.assertEqual(structured.invoke.call_count, len(items))
            self.assertEqual(llm.return_value.with_structured_output.call_args.args[0], P.SentenceProof)
            for call, expected in zip(structured.invoke.call_args_list, items):
                payload = json.loads(call.args[0][1][1])
                self.assertNotIn("items", payload)
                self.assertEqual(payload["item"], expected)

    def test_schema_offers_only_request_span_ids_per_source(self):
        """10/27 문장별 mini: 청크 ID만 적은 응답 21건. 응답 모양에서 이 요청의 구간 ID만 고르게 한다."""
        item = {"id": 0, "sentence": "가짜", "evidence": [{"chunk_id": "C1", "spans": [{"id": "C1:0:5"}, {"id": "C1:6:9"}]}]}
        context = {"source_spans": [{"id": "user_input:0:0:4", "source": "user_input"}]}
        schema = P.proof_schema(item, context)
        self.assertIsNot(schema, P.SentenceProof)
        atom = dict(text="가짜", verdict="supported", source="evidence", span_ids=["C1:6:9"], reason="가짜")
        schema.model_validate(dict(id=0, complete=True, atoms=[atom]))
        for bad in (dict(atom, span_ids=["C1"]), dict(atom, span_ids=["C2:0:5"]),
                    dict(atom, source="user_input"), dict(atom, source="calc_result", span_ids=["user_input:0:0:4"])):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                schema.model_validate(dict(id=0, complete=True, atoms=[bad]))
        import json
        from openai.lib._pydantic import to_strict_json_schema
        text = json.dumps(to_strict_json_schema(schema))
        self.assertIn('"C1:0:5"', text)
        self.assertNotIn('"C1"', text)

    def test_dynamic_schema_used_per_request_and_result_rechecked(self):
        item = {"id": 3, "sentence": "가짜", "evidence": [{"chunk_id": "C1", "spans": [{"id": "C1:0:5"}]}]}
        with patch("langchain_openai.ChatOpenAI") as llm:
            def parse(messages):
                schema = llm.return_value.with_structured_output.call_args.args[0]
                return {"parsed": schema(id=3, complete=True, atoms=[dict(
                    text="가짜", verdict="supported", source="evidence", span_ids=["C1:0:5"], reason="가짜")]),
                        "parsing_error": None}
            llm.return_value.with_structured_output.return_value.invoke.side_effect = parse
            result = _real_verifier([item], {})
            self.assertIsNot(llm.return_value.with_structured_output.call_args.args[0], P.SentenceProof)
        self.assertEqual(result[0].verdict, "supported")
        self.assertEqual(result[0].atoms[0].span_ids, ["C1:0:5"])

    def test_missing_response_does_not_remove_other_sentences(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            structured = llm.return_value.with_structured_output.return_value
            structured.invoke.side_effect = [{"parsed": None, "parsing_error": None}, self.response(1)]
            result = _real_verifier([{"id": 0, "sentence": "누락"}, {"id": 1, "sentence": "정상"}], {})
        self.assertEqual(result[0].verdict, "insufficient")
        self.assertIn("의미 검증 실패", result[0].reason)
        self.assertEqual(result[1].verdict, "supported")

    def test_wrong_response_id_is_not_reassigned_and_approved(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            llm.return_value.with_structured_output.return_value.invoke.return_value = self.response(999)
            result = _real_verifier([{"id": 4, "sentence": "대상"}], {})
        self.assertEqual(result[0].id, 4)
        self.assertEqual(result[0].verdict, "insufficient")
        self.assertIn("ID 불일치", result[0].reason)

    def test_response_id_is_not_coerced_from_string_or_boolean(self):
        for item_id in ("0", False):
            with self.subTest(item_id=item_id), patch("langchain_openai.ChatOpenAI") as llm:
                parsed = self.response(0)["parsed"].model_dump()
                parsed["id"] = item_id
                llm.return_value.with_structured_output.return_value.invoke.return_value = {
                    "parsed": parsed, "parsing_error": None}
                self.assertEqual(_real_verifier([{"id": 0, "sentence": "대상"}], {})[0].verdict, "insufficient")

    def test_array_of_results_is_not_a_single_sentence_response(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            llm.return_value.with_structured_output.return_value.invoke.return_value = {
                "parsed": {"results": [self.response(0)["parsed"].model_dump()]}, "parsing_error": None}
            result = _real_verifier([{"id": 0, "sentence": "대상"}], {})
        self.assertEqual(result[0].verdict, "insufficient")

    def test_duplicate_input_ids_rejected_before_any_request(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            with self.assertRaises(ValueError):
                _real_verifier([{"id": 0}, {"id": 0}], {})
            llm.assert_not_called()

    def test_empty_input_does_not_call_api(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            self.assertEqual(_real_verifier([], {}), [])
            llm.assert_not_called()

    def test_timeout_and_parse_failure_are_isolated_per_sentence(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            structured = llm.return_value.with_structured_output.return_value
            structured.invoke.side_effect = [TimeoutError("synthetic timeout"),
                                             {"parsed": None, "parsing_error": ValueError("synthetic parse")},
                                             self.response(2)]
            result = _real_verifier([{"id": i, "sentence": str(i)} for i in range(3)], {})
        self.assertEqual([r.verdict for r in result], ["insufficient", "insufficient", "supported"])

    def test_complete_without_proof_is_not_supported(self):
        with patch("langchain_openai.ChatOpenAI") as llm:
            llm.return_value.with_structured_output.return_value.invoke.return_value = {
                "parsed": P.SentenceProof(id=0, complete=True, atoms=[]), "parsing_error": None}
            result = _real_verifier([{"id": 0, "sentence": "대상"}], {})
        self.assertEqual(result[0].verdict, "insufficient")

    def test_single_failure_isolated_in_final_assembly(self):
        import json
        case = SentenceEvidenceTest()
        case.setUp()
        def respond(messages):
            item = json.loads(messages[1][1])["item"]
            if item["id"] == 0:
                return {"parsed": None, "parsing_error": ValueError("synthetic")}
            span = next(s for e in item["evidence"] for s in e["spans"] if "350만원 이내에서 50회" in s["text"])
            return {"parsed": P.SentenceProof(id=item["id"], complete=True, atoms=[P.AtomProof(
                text=item["sentence"], source="evidence", span_ids=[span["id"]], verdict="supported", reason="가짜")]),
                    "parsing_error": None}
        with patch("langchain_openai.ChatOpenAI") as llm:
            structured = llm.return_value.with_structured_output.return_value
            structured.invoke.side_effect = respond
            out, dropped = case.run_layers(policy="도수치료는 보상해요 [1]. 연간 50회까지 보상해요 [1].",
                                            verifier=_real_verifier)
        self.assertNotIn("도수치료는 보상해요", out["policy_amount"].text)
        self.assertIn("연간 50회까지 보상해요", out["policy_amount"].text)
        self.assertEqual(structured.invoke.call_count, 2)
        self.assertTrue(any("의미 검증 실패" in d for d in dropped))


class EvidenceFitTest(unittest.TestCase):
    """10/26 고난도 평가(로컬 hard20)에서 관계없는 근거가 뽑힌 실제 조각으로 확인한다(LLM·검색 없이 select_evidence만)."""

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}
        self.gold = gold_items()
        self.versions = P.load_versions()

    def rcs(self, ids):
        return [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id, layer=self.cm[cid].layer,
                               page_pdf=self.cm[cid].page_pdf, page_pdf_end=self.cm[cid].page_pdf_end)
                for i, cid in enumerate(ids, 1)]

    def calc(self, ui):
        return calculate(P.build_calc_input(ui, P.select_version(ui.certificate, self.versions), self.versions),
                         P.load_rules())

    def with_visit(self, gid, **visit):
        ui = self.gold[gid].input
        return ui.model_copy(update={"visit": ui.visit.model_copy(update=visit), "history": []})

    def select(self, ui, policy_ids, public_ids=(), severe=False):
        calc = self.calc(ui)
        gen = 5 if ui.certificate.product_name.endswith("(26.07)") else 4
        doc = P.select_version(ui.certificate, self.versions).doc_id
        _, rel = P.search_terms(ui, calc, gen)
        tonly = [t for it in ui.visit.all_items() for t in P.treatment_terms(it.treatment, gen)]
        got = P.select_evidence(self.rcs(policy_ids), self.cm, calc, rel, 5, self.rcs(public_ids), public_terms=tonly,
                                policy_doc_id=doc, severe=severe)
        return [r.chunk_id for r in got]

    def test_other_coverage_articles_not_selected(self):
        """H18: 4세대 체외충격파(3대비급여)에 '(2) 질병비급여'·'(1) 상해비급여' 조항이 '3대비급여는 제외' 문구로,
        p.78–79 '(2) 질병비급여 ⑧~⑨'가 근거 쪽 p.79와 겹쳐서 뽑혔다."""
        ui = self.gold["Q09"].input  # 4세대 26.02 체외충격파
        got = self.select(ui, ["KB_4G_2602-p079-02", "KB_4G_2602-p078-01", "KB_4G_2602-p076-05", "KB_4G_2602-p078-04",
                               "KB_4G_2602-p080-01"])
        self.assertEqual(got[:2], ["KB_4G_2602-p079-02", "KB_4G_2602-p080-01"])
        for bad in ("KB_4G_2602-p078-01", "KB_4G_2602-p076-05", "KB_4G_2602-p078-04"):
            self.assertNotIn(bad, got)

    def test_definition_and_other_section_not_selected(self):
        """H01·H19: '용어의 정의 – 자기공명영상진단·결핵'이 정의 목록 속 용어로, 다른 특약 구역(특약1 3대비급여 표)이
        치료 용어로 뽑혔다. 계산 근거 구역과 조항 제목으로 거른다."""
        severe = self.with_visit("Q05", treatment="prolotherapy", cost_krw=200000, severity="severe")  # 5세대 중증 증식치료
        got = self.select(severe, ["KB_5G_2607-p081-02", "KB_5G_2607-p086-01", "KB_5G_2607-p082-01", "KB_5G_2607-p086-02"],
                          severe=True)
        self.assertEqual(got, ["KB_5G_2607-p086-01", "KB_5G_2607-p086-02"])
        inj = self.with_visit("Q13", treatment="injection", cost_krw=100000, body_parts=["knee"])  # 5세대 비중증 주사 → 제외
        got = self.select(inj, ["KB_5G_2607-p086-01", "KB_5G_2607-p084-01", "KB_5G_2607-p097-02", "KB_5G_2607-p101-02"])
        self.assertNotIn("KB_5G_2607-p086-01", got)   # 특약1 3대비급여 표
        self.assertNotIn("KB_5G_2607-p084-01", got)   # 특약1 질병비급여
        self.assertEqual(got[0], "KB_5G_2607-p101-02")  # 계산 근거(특약2 제4조 16호)

    def test_benefit_question_does_not_cite_nonbenefit_articles(self):
        """H08: 5세대 관리급여(급여) 도수에 특약1 3대비급여 표·특약2 비급여 제외 조항이 뽑혔다. 맞는 약관 조각이 없으면 고르지 않는다."""
        ui = self.with_visit("Q14", billing_category="benefit", cost_krw=20000, visit_date=date(2026, 9, 15))
        got = self.select(ui, ["KB_5G_2607-p086-01", "KB_5G_2607-p101-02", "KB_5G_2607-p102-03"])
        self.assertEqual(got, [])

    def test_severe_visit_skips_nonsevere_exclusion_explanation(self):
        """H01: 5세대 중증 증식치료에 금융위 Q&A 2번(비중증에서 근골격계 치료를 뺀 이유)이 뽑혔다. 비중증 진료에는 그대로 쓴다."""
        q2 = "FSC_GEN5_QA_2605-p002-02"
        severe = self.with_visit("Q05", treatment="prolotherapy", cost_krw=200000, severity="severe")
        self.assertNotIn(q2, self.select(severe, ["KB_5G_2607-p086-01"], [q2], severe=True))
        nonsevere = self.gold["Q14"].input  # 5세대 비중증 도수 → 제외
        self.assertIn(q2, self.select(nonsevere, ["KB_5G_2607-p101-02"], [q2]))

    def test_rider_purchase_cases_only_where_rider_is_sold(self):
        """H14·H19: 5세대 주사 질문에 3세대 '비급여 주사료 특약 미가입' 사례(072·157)가 뽑혀 '별도 특약에 가입해야'라고 했다.
        선택 비급여 특약(3대비급여)을 파는 4세대에는 그대로 쓴다(팀 정답 Q16의 참고 근거)."""
        self.assertEqual(P.rider_purchase_cases(), frozenset({"FSS_CASE_072", "FSS_CASE_157"}))
        cases = ["FSS_CASE_072-p001-02", "FSS_CASE_157-p001-01", "FSS_CASE_128-p001-01"]
        g5 = self.with_visit("Q13", treatment="injection", cost_krw=100000, body_parts=["knee"])
        got5 = self.select(g5, ["KB_5G_2607-p101-02"], cases)
        self.assertNotIn("FSS_CASE_072-p001-02", got5)
        self.assertNotIn("FSS_CASE_157-p001-01", got5)
        got4 = self.select(self.gold["Q16"].input, ["KB_4G_2602-p079-02"], cases)  # 4세대 무릎 주사
        self.assertIn("FSS_CASE_072-p001-02", got4)
        self.assertIn("FSS_CASE_157-p001-01", got4)

    def test_calc_evidence_chunk_added_when_search_missed_it(self):
        """H19: 계산 근거(특약2 제4조 16호, p.101)가 검색 상위 20 밖이라 LLM이 보지 못했다."""
        ui = self.with_visit("Q13", treatment="injection", cost_krw=100000, body_parts=["knee"])
        calc = self.calc(ui)
        got = P.evidence_candidates(calc, self.cm, self.rcs(["KB_5G_2607-p097-02"]),
                                    lambda c: c.layer == "policy" and c.doc_id == "KB_5G_2607")
        ids = [r.chunk_id for r in got]
        self.assertEqual(ids[0], "KB_5G_2607-p097-02")
        self.assertIn("KB_5G_2607-p101-02", ids)
        self.assertEqual([r.rank for r in got], list(range(1, len(got) + 1)))

    def test_no_policy_evidence_sentence_matches_citations(self):
        """H08: 계산 근거가 공개 기준(복지부·금융위)뿐인데 ①이 '규칙표 근거 쪽만 표시했어요'라고 했다(① 인용은 없음)."""
        from schemas import Evidence
        calc = CalcResult(amount_status="not_calculated", reason="NCALC_BENEFIT_OUTPATIENT",
                          evidence=[Evidence(doc_id="FSC_GEN5_QA_2605", page_pdf=4, article="6번")])
        scope = P.SearchScope(reference_date=None, doc_id="KB_5G_2607", layers=["policy"], doc_ids_searched=["KB_5G_2607"],
                              top_k=5, retrieved=[])
        layers, _ = P.assemble_layers(None, calc, [], self.cm, scope, set())
        self.assertIn(P.NO_POLICY_EVIDENCE, layers[0].text)
        self.assertNotIn(P.NO_POLICY_EVIDENCE_CALC, layers[0].text)
        self.assertFalse(layers[0].citations)

    def test_fatigue_exclusion_evidence_kept(self):
        """단순 피로 면책 근거('(4)공통 1호 가목', p.83)는 조항 제목에 담보 용어가 없어도 계산 근거라 남는다(정답 Q17)."""
        got = self.select(self.gold["Q17"].input, ["KB_4G_2602-p083-01", "KB_4G_2602-p083-02", "KB_4G_2602-p079-02"])
        self.assertTrue(any(self.cm[c].page_pdf == 83 for c in got), got)

    def select_k(self, gid, policy_ids, public_ids, k):
        """answer()처럼 판(doc_id)을 넘긴 관련성 용어로 고른다."""
        ui = self.gold[gid].input
        calc = self.calc(ui)
        doc = P.select_version(ui.certificate, self.versions).doc_id
        gen = 5 if doc.startswith("KB_5G") else 4
        _, rel = P.search_terms(ui, calc, gen, doc)
        tonly = [t for it in ui.visit.all_items() for t in P.treatment_terms(it.treatment, gen)]
        got = P.select_evidence(self.rcs(policy_ids), self.cm, calc, rel, k, self.rcs(public_ids), public_terms=tonly,
                                policy_doc_id=doc)
        self.assertLessEqual(len(got), k)
        self.assertEqual([r.rank for r in got], list(range(1, len(got) + 1)))
        return [r.chunk_id for r in got]

    def test_public_calc_evidence_not_displaced_by_related_policy(self):
        """10/28 Q24(5세대 급여 도수): 계산 근거인 복지부 Q9·보도자료 본문이 관련성만 있는 약관(질병비급여 p.84·97)에
        밀려 빠졌다. 공개 tier 0은 남기고, 약관 후보가 있으면 약관은 1칸 이상."""
        policy = ["KB_5G_2607-p101-02", "KB_5G_2607-p084-01", "KB_5G_2607-p097-02"]
        public = ["MOHW_MANUAL_QA_2607-p001-08", "MOHW_MANUAL_QA_2607-p001-09", "MOHW_MANUAL_QA_2607-p001-07",
                  "MOHW_MANUAL_PR_2607-p001-01", "MOHW_MANUAL_QA_2607-p001-06"]  # Q11·Q12(관련만)·Q10·본문·Q9
        got = self.select_k("Q24", policy, public, 5)
        self.assertEqual(got, ["KB_5G_2607-p101-02", "MOHW_MANUAL_QA_2607-p001-08", "MOHW_MANUAL_QA_2607-p001-07",
                               "MOHW_MANUAL_PR_2607-p001-01", "MOHW_MANUAL_QA_2607-p001-06"])
        self.assertEqual(self.select_k("Q24", policy, public, 3)[0], "KB_5G_2607-p101-02")  # 칸이 적어도 약관 1칸

    def test_policy_calc_evidence_not_displaced_by_public_calc_evidence(self):
        """10/28 Q14(5세대 비중증 도수, 약관상 제외): 공개 tier 0을 늘려도 약관 제외 조항(tier 0)은 밀리지 않는다.
        약관 tier 0이 k보다 많으면 약관이 먼저 칸을 쓴다."""
        policy = ["KB_5G_2607-p101-02", "KB_5G_2607-p101-01", "KB_5G_2607-p100-03"]
        public = ["MOHW_MANUAL_PR_2607-p001-01", "MOHW_MANUAL_QA_2607-p001-08", "MOHW_MANUAL_QA_2607-p001-06",
                  "MOHW_MANUAL_QA_2607-p001-07"]
        got = self.select_k("Q14", policy, public, 5)
        self.assertEqual(got[:3], policy)
        self.assertEqual(got[3:], ["MOHW_MANUAL_PR_2607-p001-01", "MOHW_MANUAL_QA_2607-p001-08"])
        self.assertEqual(self.select_k("Q14", policy, public, 2), policy[:2])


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


class SourceGroundedGuidanceTest(unittest.TestCase):
    """10/29 실제 30문항(gpt-4o-mini)에서 찾은 누락·오통과. 코드 문장은 규칙표·증권·원문 줄만 쓰고, 검증은 결정적으로 막는다."""

    check = ClaimProofTest.check

    def setUp(self):
        self.cm = {c.chunk_id: c for c in S.load_chunks()}
        self.gold = gold_items()
        self.table = "KB_4G_2602-p079-02"
        self.standard = "FSS_ESWT_2607-p001-06"

    def calc_of(self, key):
        ui = self.gold[key].input
        vs = P.load_versions()
        ci = P.build_calc_input(ui, P.select_version(ui.certificate, vs), vs)
        return ui, ci, calculate(ci, P.load_rules())

    def test_same_day_clause_quoted_from_policy(self):
        """Q11: 같은 날 어깨·발목 체외충격파. 약관 ④ 1호('각 치료행위를 1회로 보고 각각 … 공제')를 원문 그대로 안내한다."""
        ui, ci, calc = self.calc_of("Q11")
        text, cites = P.same_day_guidance(calc, ui, ci.doc_id)
        self.assertIn("각 치료행위를 1회로 보고 각각", text)
        line = text.split("“", 1)[1].rsplit("”", 1)[0]
        ch = self.cm[cites[0].chunk_id]
        self.assertIn(line, ch.text)
        self.assertEqual((ch.doc_id, ch.layer, cites[0].layer), (ci.doc_id, "policy", "policy"))
        self.assertIn(calc.coverage, P.chunk_coverages(ch, ci.doc_id))
        for key in ("Q09", "Q13"):  # 항목 하나(Q09), 보상 안 됨(Q13)
            ui, ci, calc = self.calc_of(key)
            self.assertEqual(P.same_day_guidance(calc, ui, ci.doc_id), ("", []))

    def test_managed_benefit_guidance_quotes_government_lines(self):
        """Q12: 관리급여 미확정. 복지부 원문의 본인부담률 줄과 개인적 필요 실손 미적용 줄을 그대로 보여 준다."""
        ui, ci, calc = self.calc_of("Q12")
        scope = P.SearchScope(reference_date=ui.visit.visit_date, doc_id=ci.doc_id, layers=list(FINAL.index_layers),
                              doc_ids_searched=P.searched_doc_ids(ci.doc_id, ui.visit.visit_date, FINAL), top_k=5)
        text, cites = P.managed_benefit_guidance(calc, ui, scope, self.cm)
        self.assertIn("본인부담률 95%", text)
        self.assertIn("개인적 필요에 의한 도수", text)
        for quote in re.findall(r"“([^”]+)”", text):
            self.assertTrue(any(quote in self.cm[c.chunk_id].text for c in cites), quote)
        self.assertTrue(all(c.layer == "notice" for c in cites))
        self.assertNotRegex(text, r"\d{1,3}(,\d{3})*원을 (받|보상)")  # 실손 금액을 만들지 않는다
        for key in ("Q07", "Q23", "Q24"):  # 7/1 전, 개인적 필요 분류, 관리급여 횟수(사유 다름)
            ui, ci, calc = self.calc_of(key)
            self.assertEqual(P.managed_benefit_guidance(calc, ui, scope, self.cm), ("", []))

    def test_cap_within_uses_rule_and_certificate_only(self):
        """Q01·Q10: 한도 안이라는 점이 빠졌다. 한도가 걸린 Q03은 formula_text가 말하고, 한도 규칙이 없는 3대비급여는 말하지 않는다."""
        for key, label in (("Q01", "통원 1일당 한도 200,000원"), ("Q10", "통원 1회당 한도 200,000원")):
            with self.subTest(key=key):
                ui, ci, calc = self.calc_of(key)
                self.assertIn(label, P.cap_within_text(calc, ui, P.load_rules()))
                self.assertIn(label, P.amount_text(calc, ui))
        for key in ("Q03", "Q05", "Q13"):
            with self.subTest(key=key):
                ui, ci, calc = self.calc_of(key)
                self.assertIsNone(P.cap_within_text(calc, ui, P.load_rules()))

    def test_managed_before_start_date_from_rule_table(self):
        """Q07: 6/15 도수치료에 '7/1 전이라 관리급여 기준을 적용하지 않음'이 빠졌다. 시행일은 규칙표에서 읽는다."""
        start = min(r.visit_from for r in P.load_rules() if r.counter_group == "MOHW_DOSU" and r.visit_from)
        ui, ci, calc = self.calc_of("Q07")
        text = P.managed_before_text(ui)
        self.assertIn(f"시행일({start}) 전", text)
        self.assertTrue(text.startswith(P.CODEBOOK_PREFIX))
        for key in ("Q12", "Q23", "Q09"):  # 시행일 뒤 도수치료, 체외충격파
            ui, ci, calc = self.calc_of(key)
            self.assertIsNone(P.managed_before_text(ui))

    def test_conditional_count_needs_its_condition(self):
        """Q12: 복지부 Q&A Q11의 '수술 또는 골절 등으로 인한 … 경우 … 총 24회'를 '의사의 판단에 따라 최대 24회'로 일반화했다.
        원문의 조건부 횟수를 말하면 그 조건의 핵심어가 문장에 있어야 한다(원문 표현이 '수술이나'든 '수술 또는'이든)."""
        qa, pr = self.cm["MOHW_MANUAL_QA_2607-p001-08"].text, self.cm["MOHW_MANUAL_PR_2607-p001-02"].text
        bad = "2026년에는 7월 1일부터 12월 31일까지 15회 또는 의사의 판단에 따라 최대 24회까지 가능합니다."
        good = "수술 또는 골절 등으로 관절 구축·강직 소견이 있으면 의사의 의학적 판단에 따라 총 24회까지 가능합니다."
        for source in (qa, pr):
            self.assertTrue(P._conditional_count_missing(bad, source))
            self.assertFalse(P._conditional_count_missing(good, source))
            self.assertFalse(P._conditional_count_missing("2026년은 7월 1일부터 12월 31일까지 15회 산정이 가능합니다.", source))
        claims, _ = self.check([bad], [[(bad, "evidence", ["총 24회"])]], q="Q12",
                               ids=["MOHW_MANUAL_QA_2607-p001-08"], layer="public_caution")
        self.assertEqual(claims[0].reason, "예외 인정 조건이 문장에서 누락")

    def test_authority_assertion_is_a_claim_and_needs_source(self):
        """Q23 ③: '…판단은 보험사에서 이루어지므로, … 확인할 수 없습니다'가 판단 보류 문장으로 분류돼 검증 없이 남았다.
        판단 주체 단정은 사실 주장이고, 주체와 판단 행위가 원문(또는 계산·안내 문장)에 함께 있어야 한다."""
        s = "또한, 개인적 필요로 분류된 경우에 대한 판단은 보험사에서 이루어지므로, 이에 대한 추가적인 정보는 확인할 수 없습니다."
        self.assertEqual(P.authority_claim(s), ("판단", "보험사"))
        self.assertTrue(P.is_claim(P._body(s)))
        self.assertEqual(P._support_reason(s, P.INSURER_REVIEW, {}), "판단 주체가 근거에 없음")
        self.assertIsNone(P._support_reason("최종 지급 여부는 보험사에서 심사합니다.", P.INSURER_REVIEW, {}))
        for keep in ("보험사 심사나 의료자문에 따라 보상 여부가 달라질 수 있습니다.",
                     "이번 치료에 대한 보험사의 심사나 의료자문 결과는 확인할 수 없습니다."):
            self.assertIsNone(P.authority_claim(keep), keep)
        self.assertFalse(P.is_claim(P._body("이번 치료에 대한 보험사의 심사나 의료자문 결과는 확인할 수 없습니다.")))

    def test_choice_alternatives_come_from_calculate(self):
        """Q26(중증 되묻기)·Q24(영수증 칸 되묻기)·Q13(입력한 비중증으로 제외): 조건마다 calculate()를 다시 불러 결과를 보인다.
        문장의 금액·사유는 그 계산 결과와 같고, 엔진이 결론을 내지 못한 조건(Q26 비중증은 상해·질병 되묻기)은 말하지 않는다."""
        rules = P.load_rules()
        ui, ci, calc = self.calc_of("Q26")
        text, _ = P.choice_alternatives(ci, calc, rules)
        severe = calculate(P._with_visit(ci, "severity", "severe"), rules)
        self.assertIn(f"산정특례 대상 질환(중증)이면 약관상 예상 금액은 {severe.amount_krw:,}원이에요", text)
        self.assertNotIn("산정특례 대상이 아니면", text)
        ui, ci, calc = self.calc_of("Q24")
        text, evidence = P.choice_alternatives(ci, calc, rules)
        nonbenefit = calculate(P._with_visit(ci, "billing_category", "nonbenefit"), rules)
        self.assertIn(f"영수증의 비급여 칸이면 {P.REASON_INFO[nonbenefit.reason][1]}", text)
        self.assertTrue(evidence)
        ui, ci, calc = self.calc_of("Q13")
        text, _ = P.choice_alternatives(ci, calc, rules)
        self.assertIn("산정특례 대상 질환(중증)이었다면 중증 3대비급여", text)
        for key in ("Q01", "Q09", "Q11", "Q17"):  # 갈릴 조건 없음
            ui, ci, calc = self.calc_of(key)
            self.assertEqual(P.choice_alternatives(ci, calc, rules), (None, []))

    def test_answer_names_policy_version_and_coverage_without_changing_status(self):
        """Q19('4세대 24.01판')·Q10(3대비급여가 아닌 질병비급여 통원): ①에 적용 약관과 계산 담보를 밝힌다. 상태·금액은 그대로."""
        def fake(*args):
            return AnswerDraft(layers=[], amount_status="needs_input", amount_krw=None), P.Usage()
        with patch.object(P, "_call_llm", side_effect=fake), patch.object(P, "_call_verifier", side_effect=AssertionError):
            for key, version, coverage in (("Q19", "(24.01)", "3대비급여 실손의료비"), ("Q10", "(26.02)", "질병비급여 실손의료비"),
                                           ("Q26", "(26.07)", None)):
                with self.subTest(key=key):
                    g = self.gold[key]
                    a = P.answer(g.input, FINAL.model_copy(update={"retrieval": "bm25"}))  # 유료 임베딩 없이
                    first = next(l for l in a.layers if l.layer == "policy_amount").text
                    line = next(l for l in first.splitlines() if l.startswith("적용 약관: "))
                    self.assertIn(version, line)
                    if coverage:
                        self.assertIn(f"계산 담보: {coverage}", line)
                    else:
                        self.assertNotIn("계산 담보", line)  # 담보를 정하지 못했으면 짐작하지 않는다
                    self.assertEqual((a.shown_status, a.shown_amount_krw), (g.expected.amount_status, g.expected.amount_krw))

    def test_government_classification_not_attributed_to_policy(self):
        """Q23·Q15: 계산 근거가 복지부 안내뿐인 not_covered(개인적 필요)를 '약관에 명시된 내용'으로 말한 ① 문장은 뺀다.
        약관 근거로 보상 제외가 정해진 Q17에서는 같은 표현이 이 이유로 빠지지 않는다."""
        s = "이는 약관에 명시된 내용으로, 7월 1일 이후 비급여 도수치료는 개인적 필요로 분류되어 실손보험이 적용되지 않는다고 되어 있습니다. [1]"
        for key, blocked in (("Q23", True), ("Q15", True), ("Q17", False)):
            with self.subTest(key=key):
                ui, ci, calc = self.calc_of(key)
                ret = [RetrievedChunk(rank=1, chunk_id=self.table, doc_id="KB_4G_2602", layer="policy", page_pdf=79)]
                c = P._Claim("policy_amount", 0, s)
                reason = P.screen_claim(c, ret, self.cm, calc, ui, ci.doc_id)
                self.assertEqual(reason == "정부 안내 분류를 약관 내용으로 씀", blocked, reason)
        # 최종 실행 Q15: '약관'이라는 말 없이 같은 결론을 약관 표 인용으로 단정한 문장. 정부 안내 인용이면 이 이유로 빠지지 않는다
        s = "이번 도수치료는 비급여로 진행되었기 때문에 실손의료보험에서 보장되지 않습니다. [1]"
        for key, cid, layer, blocked in (("Q15", self.table, "policy", True), ("Q23", self.table, "policy", True),
                                         ("Q17", "KB_4G_2602-p083-02", "policy", False)):
            with self.subTest(key=key, cite=cid):
                ui, ci, calc = self.calc_of(key)
                ret = [RetrievedChunk(rank=1, chunk_id=cid, doc_id=self.cm[cid].doc_id, layer=layer,
                                      page_pdf=self.cm[cid].page_pdf)]
                reason = P.screen_claim(P._Claim("policy_amount", 0, s), ret, self.cm, calc, ui, ci.doc_id)
                self.assertEqual(reason == "정부 안내 분류를 약관 근거로 인용", blocked, reason)

    def test_improvement_condition_wording_variants_need_source(self):
        """Q22 ②: 금감원 ㈏(횟수) 조각만 인용해 '보상 여부는 증상의 개선 확인이 필요할 수 있습니다'가 통과했다.
        '증상의 개선'처럼 조사가 끼어도 인용 원문에 증상 개선이 있어야 한다. 약관 표(10회 단위 확인)를 인용하면 이 이유로 빠지지 않는다."""
        s = "이러한 경우, 보상 여부는 증상의 개선 확인이 필요할 수 있습니다."
        fss = self.cm[self.standard].text
        self.assertEqual(P._support_reason(s, fss, {}), "주장 조건이 근거에 없음: 증상 개선")
        self.assertNotEqual(P._support_reason(s, self.cm[self.table].text, {}), "주장 조건이 근거에 없음: 증상 개선")
        claims, _ = self.check([s], [[(s, "evidence", ["동일 회차 내 다수 부위"])]], q="Q22", ids=[self.standard],
                               layer="public_caution")
        self.assertEqual(claims[0].reason, "주장 조건이 근거에 없음: 증상 개선")

    def det(self, key, sentence, ids, layer="policy_amount"):
        ui, ci, calc = self.calc_of(key)
        ret = [RetrievedChunk(rank=i, chunk_id=cid, doc_id=self.cm[cid].doc_id, layer=self.cm[cid].layer,
                              page_pdf=self.cm[cid].page_pdf) for i, cid in enumerate(ids, 1)]
        c = P._Claim(layer, 0, sentence)
        c.nums = list(range(1, len(ids) + 1))
        return P.deterministic_support(c, ret, self.cm, calc, P._verifier_context(calc, ui, ci.doc_id, False))

    def test_deterministic_support_only_for_simple_policy_exclusion(self):
        """10/29 실제 기록 Q13·Q14·Q20: 계산의 약관 제외 결론과 같은 말을 하고 그 규칙 원문이 든 조각을 인용한 맞는 문장을
        검증 모델이 contradicted로 지웠다(같은 입력으로도 판정이 바뀜). 그런 단순한 문장만 코드가 확정하고, 아래처럼 하나라도
        다른 주장이 섞이면 None(모델 검증으로)."""
        excl = ["KB_5G_2607-p101-02"]
        ok = (("Q13", "이는 5세대 실손의료보험 약관에 따라 비중증 질환에 대한 체외충격파 치료는 보상하지 않기 때문입니다."),
              ("Q14", "관련 약관 제4조(보상하지 않는 사항) (2) 질병비급여 17호에 명시되어 있습니다."),
              ("Q20", "이는 5세대 실손의료보험에서 비중증 체외충격파 치료에 대해 보상하지 않기 때문입니다."))
        for key, s in ok:
            with self.subTest(ok=key):
                nums, quote = self.det(key, s, excl)
                self.assertEqual(nums, [1])
                self.assertIn(quote.split("\n")[0], self.cm[excl[0]].text.replace("\n", " ") + quote)
        bad = (("Q13", "이는 비중증 체외충격파 치료는 보상하지 않아 보험금은 0원입니다.", excl),           # 금액
               ("Q13", "2026년 9월 진료라 비중증 체외충격파 치료는 보상하지 않습니다.", excl),            # 날짜
               ("Q13", "비중증 체외충격파 치료는 보상하지 않지만, 중증이면 보상됩니다.", excl),             # 조건·보장 단정
               ("Q13", "비중증 체외충격파 치료는 보상되지 않을 수 있습니다.", excl),                      # 가능성
               ("Q14", "관련 약관 제4조(보상하지 않는 사항) (2) 질병비급여 18호에 명시되어 있습니다.", excl),  # 다른 호
               ("Q13", "이는 4세대 실손 약관에 따라 체외충격파 치료는 보상하지 않기 때문입니다.", excl),       # 다른 세대
               ("Q13", "금감원 기준에 따라 비중증 체외충격파 치료는 보상하지 않습니다.", excl),             # 외부 기준
               ("Q13", "비중증 도수치료와 체외충격파 치료는 보상하지 않습니다.", excl),                    # 원문에 없는 치료
               ("Q20", "관련 약관에 따르면, 근골격계 이학요법 및 체외충격파 치료는 보상하지 않는 사항으로 명시되어 있습니다.",
                excl),                                                    # 계산이 적용하지 않은 같은 조각의 다른 호(17호)
               ("Q13", "비중증 체외충격파 치료는 보상하지 않습니다.", ["FSS_ESWT_2607-p001-06"]),         # 약관 아닌 인용
               ("Q13", "비중증 체외충격파 치료는 보상하지 않습니다.", ["KB_5G_2607-p100-03"]),            # 규칙 원문 없는 조각
               ("Q13", "체외충격파 치료 보상 여부는 보험사가 판단합니다만 비중증은 보상하지 않습니다.", excl),  # 판단 주체
               ("Q15", "7월 이후 비급여 도수치료는 약관에 따라 보상하지 않습니다.", ["KB_4G_2602-p079-02"]),  # 정부 분류
               ("Q17", "약관 제4조에서 단순한 피로 또는 권태에 대한 치료는 보상하지 않는다고 명시되어 있습니다.",
                ["KB_4G_2602-p083-02"]),                                                          # '경우' 조건 생략
               ("Q09", "체외충격파 치료는 보상하지 않습니다.", ["KB_4G_2602-p079-02"]))                # computed
        for key, s, ids in bad:
            with self.subTest(bad=s):
                self.assertIsNone(self.det(key, s, ids))
        kept = "약관 제4조는 업무 또는 일상생활에 지장이 없는 단순한 피로 또는 권태에 대한 치료는 보상하지 않는다고 정해요."
        self.assertIsNotNone(self.det("Q17", kept, ["KB_4G_2602-p083-02"]))  # 원문 조건까지 말하면 확정
        with patch.object(P, "DETERMINISTIC_VERIFY", False):
            self.assertIsNone(self.det(*ok[0], excl))

    def test_deterministic_path_skips_model_but_keeps_post_checks(self):
        """확정된 문장은 모델에 보내지 않고, 앞 문장이 검증되지 않은 출처 설명은 그대로 뺀다. 모델 오류가 나도 코드 판정은 남는다."""
        ui, ci, calc = self.calc_of("Q14")
        ret = [RetrievedChunk(rank=1, chunk_id="KB_5G_2607-p101-02", doc_id="KB_5G_2607", layer="policy", page_pdf=101)]
        claims = [P._Claim("policy_amount", 0, s) for s in (
            "비중증 도수치료는 별도 특약에 가입하면 보상됩니다. [1]",
            "관련 약관 제4조(보상하지 않는 사항) (2) 질병비급여 17호에 명시되어 있습니다. [1]")]
        for c in claims:
            c.nums = [1]
        seen = []

        def verifier(items, ctx):
            seen.extend(it["sentence"] for it in items)
            return [dict(id=it["id"], verdict="insufficient", reason="가짜", quote="", source="evidence") for it in items]
        P.semantic_check(claims, verifier, ret, self.cm, P._verifier_context(calc, ui, ci.doc_id, False), calc=calc)
        self.assertEqual(seen, [claims[0].body])                          # 출처 문장은 모델에 안 감
        self.assertEqual(claims[1].reason, "출처 설명의 선행 주장이 검증되지 않음")  # 공통 점검은 그대로
        self.assertIsNone(self.det("Q14", "비중증 체외충격파 치료는 보상하지 않습니다.", ["KB_5G_2607-p101-02"]))  # 다른 진료의 치료
        c = P._Claim("policy_amount", 0, "이는 5세대 비중증 질환의 근골격계 이학요법치료는 보상하지 않기 때문입니다. [1]")
        c.nums = [1]
        P.semantic_check([c], lambda items, ctx: (_ for _ in ()).throw(TimeoutError("시간 초과")), ret, self.cm,
                         P._verifier_context(calc, ui, ci.doc_id, False), calc=calc)
        self.assertIsNone(c.reason)
        self.assertEqual(c.provenance[0]["source"], "deterministic")

    def test_future_review_condition_phrased_as_judgement(self):
        """Q21(2회째): '치료의 적정성은 증상의 개선 여부에 따라 판단됩니다'를 검증 모델이 통과시켰다. 11회째부터의 조건을 지금의
        조건처럼 말한 문장이다. 11회째인 Q08의 같은 조건 문장은 이 이유로 빠지지 않는다."""
        table = self.cm[self.table].text
        s = "또한, 치료의 적정성은 증상의 개선 여부에 따라 판단됩니다."
        for key, blocked in (("Q21", True), ("Q08", False)):
            ui, ci, calc = self.calc_of(key)
            reason = P._support_reason(s, table, P._verifier_context(calc, ui, ci.doc_id, False))
            self.assertEqual(reason == "미래 회차 조건을 현재 요구로 설명", blocked, (key, reason))

    def test_vacuous_unknown_with_leading_connective(self):
        """Q01 ③: '또한, 추가적인 정보가 필요할 경우 확인할 수 없습니다.'가 '또한' 때문에 대상 없는 문장 패턴을 비켜 갔다."""
        ui, ci, calc = self.calc_of("Q01")
        for s, vacuous in (("또한, 추가적인 정보가 필요할 경우 확인할 수 없습니다.", True),
                           ("또한, 이전 치료 이력은 확인할 수 없습니다.", False)):
            c = P._Claim("unknown", 0, s)
            self.assertEqual(P.screen_claim(c, [], self.cm, calc, ui, ci.doc_id) == "대상 없는 판단 보류", vacuous, s)

    def test_more_vacuous_unknown_sentences(self):
        for s in ("이 서비스에서는 확인할 수 없는 부분입니다.", "이와 관련하여 확인할 수 없는 사항이 있습니다.",
                  "추가적인 정보가 필요할 경우, 해당 사항에 대한 확인이 필요합니다.",
                  "추가적인 정보가 필요할 경우 확인할 수 없습니다."):
            self.assertIsNotNone(P._VACUOUS_UNKNOWN_RE.fullmatch(s), s)
        for s in ("현재 치료에 대한 구체적인 비용이나 보상 여부는 확인할 수 없습니다.",
                  "이 서비스에서는 보험사의 심사 결과를 확인할 수 없습니다.", "현재로서는 보장 여부를 확정할 수 없습니다."):
            self.assertIsNone(P._VACUOUS_UNKNOWN_RE.fullmatch(s), s)

    def test_reference_to_code_amount_must_cite_calculation_clause(self):
        """Q15: 정부 안내 분류(not_covered)의 코드 문장 뒤 '이 내용은 약관 제3조에서 확인할 수 있습니다'가 3대비급여 표를
        인용해 통과했다. 계산 근거가 그 약관 조항인 Q06에서는 같은 문장이 이 이유로 빠지지 않는다."""
        prev, ref = "따라서 보장 금액은 0원으로 확정되었습니다.", "이 내용은 약관 제3조(보장종목별 보상내용)에서 확인할 수 있습니다."
        spec = [[(ref, "evidence", ["제3조(보장종목별 보상내용) (3) 3대비급여"])]]
        claims, _ = self.check([prev, ref], spec, q="Q15", ids=[self.table], pre_reasons=["①③의 수치는 코드가"])
        self.assertEqual(claims[1].reason, "출처 설명이 계산 근거 조항이 아님")
        claims, _ = self.check([prev, ref], spec, q="Q06", ids=[self.table], pre_reasons=["①③의 수치는 코드가"])
        self.assertNotEqual(claims[1].reason, "출처 설명이 계산 근거 조항이 아님")

    def test_public_caution_silson_outcome_needs_silson_in_source(self):
        """Q24: 복지부 Q11(급여 청구 횟수)만 인용하고 '실손보험에서도 보장되지 않을 수 있습니다'를 추론했다.
        실손 이야기가 있는 원문(Q7)을 인용하면 이 이유로는 빠지지 않는다."""
        s = "연간 횟수를 넘으면 실손보험에서 보장되지 않을 수 있습니다."
        claims, _ = self.check([s], [[(s, "evidence", ["산정이 가능합니다"])]], q="Q24",
                               ids=["MOHW_MANUAL_QA_2607-p001-08"], layer="public_caution")
        self.assertEqual(claims[0].reason, "실손 결과가 인용 원문에 없음")
        claims, _ = self.check([s], [[(s, "evidence", ["실손보험이 적용되지 않고"])]], q="Q24",
                               ids=["MOHW_MANUAL_QA_2607-p001-04"], layer="public_caution")
        self.assertNotEqual(claims[0].reason, "실손 결과가 인용 원문에 없음")


if __name__ == "__main__":
    unittest.main()
