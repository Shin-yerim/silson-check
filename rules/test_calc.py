"""규칙·계산 인수 테스트. 팀 정답(eval/gold/gold_team_v0.jsonl)의 금액 문항을 calculate()에 넣어 expected와 비교한다.

테스트하는 곳은 calculate() 하나다(내부 함수는 테스트하지 않아 구조를 바꿔도 깨지지 않는다).
규칙은 실제 rules/rule_table.csv를 읽으므로, 규칙표 숫자가 틀려도 이 테스트가 잡는다.

실행(저장소 맨 위에서): python -m unittest rules.test_calc
"""

import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import CalcInput, Chunk, GoldItem, HistoryItem, PolicyVersion, RuleRow, VisitItem, load_rule_table, read_jsonl  # noqa: E402
from rules.calc import CalcNotSupported, RuleTableError, calculate  # noqa: E402

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
VERSIONS = ROOT / "data" / "processed" / "policy_versions.json"  # 판 목록 정본(aeedc96)
RULES = ROOT / "rules" / "rule_table.csv"

# 계산이 맞춰야 할 정답 문항. 한 문항씩 늘린다.
GOLD_ITEMS = ["Q01", "Q02", "Q03", "Q07", "Q10", "Q05", "Q11", "Q15", "Q12", "Q16", "Q19", "Q21", "Q23", "Q26", "Q04", "Q13", "Q14", "Q20", "Q06", "Q08", "Q09", "Q22", "Q24", "Q27", "Q25"]


def calc_input_from_gold(item: GoldItem, generations: dict[str, int]) -> CalcInput:
    """정답 문항 → CalcInput. 제품에서는 build_calc_input()(검색·답변)이 만들고, 여기서는 판을 expected.doc_id로 정한다."""
    ui = item.input
    cert = ui.certificate
    doc_id = item.expected.doc_id
    return CalcInput(
        doc_id=doc_id,
        generation=generations.get(doc_id),
        contract_date=cert.contract_date if cert else None,
        rejoin_date=cert.rejoin_date if cert else None,
        coverages=cert.coverages if cert else None,
        visit=ui.visit,
        history=ui.history,
    )


class GoldItemsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rule_table(RULES)
        cls.gold = {g.item_id: g for g in read_jsonl(GOLD, GoldItem)}
        versions = [PolicyVersion.model_validate(v) for v in json.loads(VERSIONS.read_text(encoding="utf-8"))]
        cls.generations = {v.doc_id: v.generation for v in versions}

    def test_gold_items(self):
        """정답의 금액 상태·금액·사유가 같고, 정답이 요구한 되묻기·주의 코드가 결과에 들어 있어야 한다(더 있어도 됨)."""
        for item_id in GOLD_ITEMS:
            with self.subTest(item_id):
                exp = self.gold[item_id].expected
                result = calculate(calc_input_from_gold(self.gold[item_id], self.generations), self.rules)
                self.assertEqual(result.amount_status, exp.amount_status)
                self.assertEqual(result.amount_krw, exp.amount_krw)
                self.assertEqual(result.reason, exp.reason)
                self.assertLessEqual(set(exp.must_ask), set(result.ask_back), "되묻기 코드가 빠졌어요")
                self.assertLessEqual(set(exp.must_warn), set(result.warnings), "주의 코드가 빠졌어요")


    # 아직 고칠 수 없어 기대와 다르게 나오는 문항. 고치면 여기서 지운다.
    KNOWN_MISMATCH = {
        "Q17": "피로 면책: 계산은 v0.4 simple_fatigue로 판단하지만, 정답 입력에 질병 코드가 없고 글(disease_text)만 있음(평가 담당에 제안)",
    }

    def test_no_silent_wrong(self):
        """판이 정해진 정답 문항은 모두 정답과 같거나, CalcNotSupported로 멈춰야 한다. 그럴듯한 다른 결과를 내면 실패."""
        for item_id, item in self.gold.items():
            exp = item.expected
            if exp.doc_id is None:
                continue
            with self.subTest(item_id):
                if item_id in self.KNOWN_MISMATCH:
                    # 알려진 불일치도 최소한 금액을 지어내지는 않아야 한다.
                    try:
                        r = calculate(calc_input_from_gold(item, self.generations), self.rules)
                        self.assertNotEqual(r.amount_status, "computed", self.KNOWN_MISMATCH[item_id])
                    except CalcNotSupported:
                        pass
                    continue
                try:
                    r = calculate(calc_input_from_gold(item, self.generations), self.rules)
                except CalcNotSupported:
                    continue
                self.assertEqual((r.amount_status, r.amount_krw, r.reason), (exp.amount_status, exp.amount_krw, exp.reason))
                self.assertLessEqual(set(exp.must_ask), set(r.ask_back))
                self.assertLessEqual(set(exp.must_warn), set(r.warnings))
                self.assertEqual(len(r.ask_back), len(set(r.ask_back)), "되묻기 코드가 중복됐어요")


class ManagedDosuBoundaryTest(unittest.TestCase):
    """7/1 전후 도수치료 분기(CONTRACT 4.8 표). Q15(4세대, 비급여 도수 10만 원)의 진료일·영수증 칸만 바꿔 본다."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.base = calc_input_from_gold(cls.gold["Q15"], cls.generations)

    def run_with(self, **visit_changes):
        ci = self.base.model_copy(update={"visit": self.base.visit.model_copy(update=visit_changes)})
        return calculate(ci, self.rules)

    def test_0630_nonbenefit_is_three_nonbenefit(self):
        r = self.run_with(visit_date=date(2026, 6, 30))
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))  # 100,000 - max(30,000, 30,000)

    def test_0701_nonbenefit_not_covered(self):
        r = self.run_with(visit_date=date(2026, 7, 1))
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_PERSONAL_NONBENEFIT"))

    def test_0701_billing_unknown_asks(self):
        r = self.run_with(visit_date=date(2026, 7, 1), billing_category=None)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_BILLING_CATEGORY", r.ask_back)

    def test_gen5_severity_unknown_asks(self):
        """5세대 7/1 이후 비급여 도수: 중증이면 NC_PERSONAL_NONBENEFIT, 비중증이면 특약2 제외라 중증 여부를 되묻는다."""
        q14 = calc_input_from_gold(self.gold["Q14"], self.generations)  # 5세대, 8월 비급여 도수
        r = calculate(vary(q14, severity=None), self.rules)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_SEVERITY", r.ask_back)

    def test_visit_date_unknown_asks(self):
        """진료일을 모르면 7/1 전후를 짐작하지 않는다."""
        r = self.run_with(visit_date=None)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_VISIT_DATE", r.ask_back)

    def test_gen5_benefit_is_benefit_outpatient(self):
        """5세대 7/1 이후 급여 칸 도수: 금융위 5세대 Q&A 6번대로 급여 통원이고 금액은 계산하지 않는다. 근거는 Q&A PDF 4쪽(10장 4번)."""
        q14 = calc_input_from_gold(self.gold["Q14"], self.generations)  # 5세대, 8월 도수
        r = calculate(vary(q14, billing_category="benefit"), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_calculated", "NCALC_BENEFIT_OUTPATIENT"))
        self.assertLessEqual({"DOSU_MANAGED_BENEFIT", "DOSU_MANAGED_LIMIT"}, set(r.warnings))
        self.assertNotIn("MANAGED_UNCONFIRMED", r.warnings)
        self.assertIn(("FSC_GEN5_QA_2605", 4), {(e.doc_id, e.page_pdf) for e in r.evidence})

    def test_gen5_qa_not_used_for_gen4(self):
        """금융위 5세대 Q&A는 5세대 설명 자료라, 4세대 급여 도수(정답 Q12)는 보험사 확인 그대로이고 근거에도 넣지 않는다."""
        r = calculate(calc_input_from_gold(self.gold["Q12"], self.generations), self.rules)
        self.assertEqual(r.reason, "NCALC_MANAGED_UNCONFIRMED")
        self.assertNotIn("FSC_GEN5_QA_2605", {e.doc_id for e in r.evidence})

    def test_gen5_qa_not_cited_for_nonbenefit(self):
        """Q&A 6번의 '급여로 보상'은 급여 칸 결과에만 근거로 붙인다. 비급여 0원 결과(정답 Q14)에 붙으면 보상된다고 읽힐 수 있다."""
        r = calculate(calc_input_from_gold(self.gold["Q14"], self.generations), self.rules)
        self.assertEqual(r.reason, "NC_GEN5_NONSEVERE_EXCLUDED")
        self.assertNotIn("FSC_GEN5_QA_2605", {e.doc_id for e in r.evidence})

    def test_personal_nonbenefit_cites_qa7(self):
        """7/1 이후 비급여 도수(정답 Q15·Q23)의 근거는 복지부 Q&A Q7('개인적 필요 도수치료는 실손 미적용')이다.
        관리급여(급여) 횟수·본인부담 줄(Q9–Q11, 보도자료)은 이 결론의 근거가 아니다(10/29 PR #50 '규칙 담당께')."""
        r = self.run_with(visit_date=date(2026, 7, 1))
        self.assertEqual(r.reason, "NC_PERSONAL_NONBENEFIT")
        self.assertEqual([("MOHW_MANUAL_QA_2607", "Q7")], [(e.doc_id, e.article) for e in r.evidence])

    def test_personal_warning_cites_qa7_not_counts(self):
        """약관 사유가 먼저인 비급여 도수(정답 Q14, 5세대 비중증)도 DOSU_PERSONAL_NONBENEFIT의 근거는 Q7만 붙는다."""
        r = calculate(calc_input_from_gold(self.gold["Q14"], self.generations), self.rules)
        self.assertIn("DOSU_PERSONAL_NONBENEFIT", r.warnings)
        notices = {(e.doc_id, e.article) for e in r.evidence if e.doc_id.startswith("MOHW")}
        self.assertEqual({("MOHW_MANUAL_QA_2607", "Q7")}, notices)

    def test_benefit_dosu_keeps_count_rows_without_qa7(self):
        """급여 칸(정답 Q12)과 칸 모름(정답 Q24)은 관리급여 횟수 줄을 그대로 쓰고, 급여 칸에는 Q7을 붙이지 않는다."""
        q12 = calculate(calc_input_from_gold(self.gold["Q12"], self.generations), self.rules)
        self.assertLessEqual({"Q9", "Q10", "Q11"}, {e.article for e in q12.evidence})
        self.assertNotIn("Q7", {e.article for e in q12.evidence})
        q24 = calculate(calc_input_from_gold(self.gold["Q24"], self.generations), self.rules)
        self.assertIn("Q11", {e.article for e in q24.evidence})


class OutOfCalcRangeTest(unittest.TestCase):
    """규칙표에 공제 줄이 없는 항목은 금액을 짐작하지 않고 not_calculated로 돌려준다(CONTRACT 4.8)."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)

    def test_coverage_without_deductible_rows(self):
        """공제 줄을 뺀 규칙표로 5세대 비중증 MRI(nonsevere_mri)를 계산하면 금액 없이 not_calculated."""
        base = calc_input_from_gold(self.gold["Q01"], self.generations)  # 5세대 비중증 질병 비급여 8만 원
        ci = base.model_copy(update={"visit": base.visit.model_copy(update={"treatment": "mri"})})
        rules = [r for r in self.rules if not (r.coverage == "nonsevere_mri" and r.param.startswith("deductible"))]
        r = calculate(ci, rules)
        self.assertEqual((r.amount_status, r.reason, r.coverage), ("not_calculated", "NCALC_OUT_OF_CALC_RANGE", "nonsevere_mri"))


class Gen5NonsevereMriTest(unittest.TestCase):
    """5세대 비중증 MRI(특약2 제3조 (3) 비급여 자기공명영상진단, 담보 nonsevere_mri).
    <표1>(p.98): 공제 '1회당 5만원과 보장대상의료비의 50% 중 큰 금액', 보장한도 연 200만 원.
    p.99 ③: 2개 이상 부위·같은 부위 2회 이상이면 진단행위마다 공제·한도. p.104 제5조 ③: 통원 1일당 한도 대신 위 보장한도.
    5세대 비중증 질병 비급여 Q01(증권에 nonsevere_mri 연 200만 원, 이전 치료 없음)의 치료만 MRI로 바꿔 본다."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.base = vary(calc_input_from_gold(cls.gold["Q01"], cls.generations), treatment="mri")

    def amount(self, ci):
        r = calculate(ci, self.rules)
        return r.amount_status, r.amount_krw

    def test_deductible_is_larger_of_50000_and_half(self):
        self.assertEqual(self.amount(vary(self.base, cost_krw=300000)), ("computed", 150000))  # 300,000 - max(50,000, 150,000)
        self.assertEqual(self.amount(vary(self.base, cost_krw=80000)), ("computed", 30000))  # 80,000 - max(50,000, 40,000)
        r = calculate(vary(self.base, cost_krw=300000), self.rules)
        self.assertEqual((r.coverage, r.deductible_krw), ("nonsevere_mri", 150000))
        self.assertIn(("KB_5G_2607", 98), [(e.doc_id, e.page_pdf) for e in r.evidence])

    def test_no_per_day_cap(self):
        """일반 비중증 비급여의 통원 1일당 20만 원 한도는 MRI에 걸리지 않는다: 1,000,000 - max(50,000, 500,000) = 500,000."""
        r = calculate(vary(self.base, cost_krw=1_000_000), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 500000))
        self.assertNotIn("POLICY_VISIT_CAP", r.warnings)

    def test_annual_amount_200man(self):
        """연 200만 원: 같은 보험연도에 MRI로 180만 원을 받았으면 남은 20만 원까지."""
        hist = [HistoryItem(date=date(2026, 8, 20), treatment="mri", billing_category="nonbenefit", paid_krw=1_800_000)]
        ci = vary(self.base, cost_krw=1_000_000).model_copy(update={"history": hist})
        r = calculate(ci, self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 200000))
        self.assertIn("POLICY_ANNUAL_AMOUNT", r.warnings)
        full = [h.model_copy(update={"paid_krw": 2_000_000}) for h in hist]
        r = calculate(ci.model_copy(update={"history": full}), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_ANNUAL_LIMIT_REACHED"))

    def test_history_unknown_asks(self):
        """이력을 모르면 연간 금액 한도가 결과를 바꿀 수 있어 되묻는다(3대비급여와 같은 규칙, CONTRACT 4.8 '이력을 아예 모르면')."""
        r = calculate(vary(self.base, cost_krw=300000).model_copy(update={"history": None}), self.rules)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_HISTORY", r.ask_back)

    def test_two_parts_same_day_each_deducted(self):
        """같은 날 2개 부위: 진단행위마다 공제. (300,000 - 150,000) + (300,000 - 150,000) = 300,000."""
        second = VisitItem(treatment="mri", body_parts=["knee"], cost_krw=300000, billing_category="nonbenefit")
        ci = vary(self.base, cost_krw=300000, body_parts=["spine"], items=[second])
        r = calculate(ci, self.rules)
        self.assertEqual((r.amount_status, r.amount_krw, r.deductible_krw), ("computed", 300000, 300000))

    def test_coverage_check(self):
        """증권 담보를 모르면 되묻고, 담보 목록에 비중증 MRI가 없으면 보상 안 됨."""
        r = calculate(vary(self.base, cost_krw=300000).model_copy(update={"coverages": None}), self.rules)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_COVERAGES", r.ask_back)
        without = [c for c in self.base.coverages if c.code != "nonsevere_mri"]
        r = calculate(vary(self.base, cost_krw=300000).model_copy(update={"coverages": without}), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_NO_COVERAGE"))

    def test_severe_mri_unchanged(self):
        """중증 MRI는 특약1 3대비급여(3만 원·30%): 300,000 - max(30,000, 90,000) = 210,000."""
        r = calculate(vary(self.base, cost_krw=300000, severity="severe"), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw, r.coverage), ("computed", 210000, "severe_three_nonbenefit"))


class Gen5NonsevereExclusionTest(unittest.TestCase):
    """5세대 비중증 특약2 제외 항목(도수·체외충격파·주사 등, p.100–102). 정답 Q13·Q14·Q20 밖의 경계."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q14 = calc_input_from_gold(cls.gold["Q14"], cls.generations)  # 5세대 비중증, 8/12 비급여 도수

    def test_before_0701_dosu_is_policy_exclusion_only(self):
        """7/1 전 비급여 도수는 관리급여와 무관해 약관 제외 사유만(4.8 표 첫 줄)."""
        r = calculate(vary(self.q14, visit_date=date(2026, 6, 30), cost_krw=80000), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_GEN5_NONSEVERE_EXCLUDED"))
        self.assertNotIn("DOSU_PERSONAL_NONBENEFIT", r.warnings)

    def test_exclusion_needs_no_coverage_list(self):
        """특약2 제외 항목은 어느 담보로도 보상되지 않아, 증권 담보 목록을 몰라도 되묻지 않고 확정한다."""
        q13 = calc_input_from_gold(self.gold["Q13"], self.generations)
        r = calculate(q13.model_copy(update={"coverages": None}), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_GEN5_NONSEVERE_EXCLUDED"))


class FatigueExclusionTest(unittest.TestCase):
    """약관 '보상하지 않는 사항' 1호 가목 단순한 피로·권태(v0.4 simple_fatigue). 4세대 p.83, 5세대 p.91·103."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q17 = calc_input_from_gold(cls.gold["Q17"], cls.generations)  # 4세대, 6/20 피로 풀려고 비급여 도수

    def test_gen4_fatigue_with_cost_not_covered(self):
        """비용을 넣어도 금액을 내지 않는다(전에는 50,000원이 나왔다)."""
        r = calculate(vary(self.q17, disease="simple_fatigue", cost_krw=80000), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
        self.assertIn(("KB_4G_2602", 83), [(e.doc_id, e.page_pdf) for e in r.evidence])

    def test_fatigue_without_cost_does_not_ask_cost(self):
        r = calculate(vary(self.q17, disease="simple_fatigue"), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_POLICY_EXCLUSION"))

    def test_gen5_nonsevere_fatigue_outpatient(self):
        """5세대 비중증 일반 외래도 특약2 (4)공통으로 면책(p.103)."""
        q01 = calc_input_from_gold(self.gold["Q01"], self.generations)
        r = calculate(vary(q01, disease="simple_fatigue"), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
        self.assertIn(("KB_5G_2607", 103), [(e.doc_id, e.page_pdf) for e in r.evidence])

    def test_after_0701_dosu_fatigue_policy_reason_first(self):
        """7/1 이후 비급여 도수 + 피로: 약관 사유가 먼저, 정부 안내는 주의로(4.8)."""
        r = calculate(vary(self.q17, disease="simple_fatigue", visit_date=date(2026, 8, 20)), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_POLICY_EXCLUSION"))
        self.assertIn("DOSU_PERSONAL_NONBENEFIT", r.warnings)


def vary(ci: CalcInput, **visit_changes) -> CalcInput:
    """진료 칸 몇 개만 바꾼 복사본."""
    return ci.model_copy(update={"visit": ci.visit.model_copy(update=visit_changes)})


class InputConditionTest(unittest.TestCase):
    """calculate()가 직접 보는 입력 조건: 판, 입원/통원, 담보 가입, 통원 가입금액(10/23 리뷰 결정 4·16)."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q10 = calc_input_from_gold(cls.gold["Q10"], cls.generations)  # 4세대 질병비급여 통원 10만 원
        cls.q19 = calc_input_from_gold(cls.gold["Q19"], cls.generations)  # 4세대 24.01 체외충격파 10만 원

    def assert_status(self, ci, status, reason=None, ask=None):
        r = calculate(ci, self.rules)
        self.assertEqual((r.amount_status, r.reason), (status, reason))
        if ask:
            self.assertIn(ask, r.ask_back)

    def test_treatment_unknown_asks(self):
        """치료를 모르면 일반 통원으로 짐작하지 않는다(7/1 이후 도수였다면 보상 안 됨이 맞다)."""
        q15 = calc_input_from_gold(self.gold["Q15"], self.generations)
        self.assert_status(vary(q15, treatment=None), "needs_input", ask="ASK_TREATMENT")

    def test_inpatient_wins_over_unknown_version(self):
        """입원은 어느 판이든 범위 밖이라 판을 되묻기 전에 끝난다."""
        ci = vary(self.q10, visit_type="inpatient").model_copy(update={"doc_id": None, "generation": None})
        self.assert_status(ci, "out_of_scope", "OOS_INPATIENT")

    def test_version_unknown_asks_certificate(self):
        self.assert_status(self.q10.model_copy(update={"doc_id": None, "generation": None}), "needs_input", ask="ASK_CERTIFICATE")

    def test_version_unknown_collects_version_free_asks(self):
        """증권이 없어도 판과 무관하게 정할 수 있는 되묻기는 함께 돌려준다(정답 Q25, 되묻기 모으기 10/23 결정):
        입원/통원, 시행일(7/1)이 걸린 치료의 진료일, 어느 지원 판에서든 횟수를 세는 치료의 이력. 영수증 칸·비용은 묻지 않는다."""
        q25 = calc_input_from_gold(self.gold["Q25"], self.generations)  # 증권이 없고 진료 칸은 치료(도수, 문장에서 확인)만 있음
        r = calculate(q25, self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("needs_input", None))
        self.assertEqual(r.ask_back, ["ASK_CERTIFICATE", "ASK_VISIT_TYPE", "ASK_VISIT_DATE", "ASK_HISTORY"])

    def test_version_unknown_does_not_ask_what_may_not_matter(self):
        """치료를 모르면 진료일·이력이 필요한지 정할 수 없어 묻지 않는다. 일반 통원은 시행일 있는 줄도, 이력 없이 못 하는 계산도 없다.
        정답 Q25 입력에 치료가 들어가서(937b7d4) 치료 모름은 Q25에서 치료를 지워 만든다."""
        no_treatment = vary(calc_input_from_gold(self.gold["Q25"], self.generations), treatment=None)
        self.assertEqual(calculate(no_treatment, self.rules).ask_back, ["ASK_CERTIFICATE", "ASK_VISIT_TYPE", "ASK_TREATMENT"])
        general = vary(self.q10, visit_date=None).model_copy(update={"doc_id": None, "generation": None, "history": None})
        self.assertEqual(calculate(general, self.rules).ask_back, ["ASK_CERTIFICATE"])

    def test_inpatient_out_of_scope(self):
        self.assert_status(vary(self.q10, visit_type="inpatient"), "out_of_scope", "OOS_INPATIENT")

    def test_visit_type_unknown_asks(self):
        self.assert_status(vary(self.q10, visit_type=None), "needs_input", ask="ASK_VISIT_TYPE")

    def test_coverages_unknown_asks(self):
        self.assert_status(self.q19.model_copy(update={"coverages": None}), "needs_input", ask="ASK_COVERAGES")

    def test_coverage_not_enrolled(self):
        covs = [c for c in self.q19.coverages if c.code != "three_nonbenefit"]
        self.assert_status(self.q19.model_copy(update={"coverages": covs}), "not_covered", "NC_NO_COVERAGE")

    def test_sum_insured_unknown_asks(self):
        covs = [c.model_copy(update={"outpatient_cap_krw": None}) if c.code == "disease_nonbenefit" else c for c in self.q10.coverages]
        self.assert_status(self.q10.model_copy(update={"coverages": covs}), "needs_input", ask="ASK_SUM_INSURED")


class LimitAndEvidenceTest(unittest.TestCase):
    """첫 청구의 연간 금액 한도(리뷰 결정 18)와 근거 보존(리뷰 결정 5·19)."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)

    def test_first_claim_annual_amount_cap(self):
        """3대비급여 연 350만 원은 첫 청구에도 걸린다: 10,000,000 - max(30,000, 3,000,000) = 7,000,000 → 3,500,000."""
        ci = vary(calc_input_from_gold(self.gold["Q07"], self.generations), cost_krw=10_000_000)
        r = calculate(ci, self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 3_500_000))
        self.assertIn("POLICY_ANNUAL_AMOUNT", r.warnings)

    def test_evidence_keeps_quote(self):
        """같은 쪽의 공제 고정액 줄 인용이 비율 줄(인용 없음)에 덮이지 않는다."""
        r = calculate(calc_input_from_gold(self.gold["Q10"], self.generations), self.rules)
        p78 = [e for e in r.evidence if e.page_pdf == 78]
        self.assertTrue(p78 and all(e.quote for e in p78), p78)

    def test_evidence_uses_selected_version(self):
        """여러 판을 묶은 줄의 근거 문서는 고른 판(Q19 = 24.01판)."""
        r = calculate(calc_input_from_gold(self.gold["Q19"], self.generations), self.rules)
        self.assertIn(("KB_4G_2401", 79), [(e.doc_id, e.page_pdf) for e in r.evidence])
        self.assertNotIn("KB_4G_2602", [e.doc_id for e in r.evidence])

    def test_ask_back_keeps_coverage_terms_as_evidence(self):
        """금액을 못 내고 되묻더라도 담보를 정했으면 그 담보의 약관 쪽을 근거로 돌려준다(금액은 그대로 없음).
        Q16 무릎 비급여 주사는 진료비가 없어 ASK_COST지만, 4세대 3대비급여 주사료 줄(p.79 공제·연 250만·50회)은 정해져 있다.
        10/29 최종 실행에서 계산 근거가 0개라 검색 순위만으로 근거를 골랐고, p.79가 p.84 아래 2위였다."""
        r = calculate(calc_input_from_gold(self.gold["Q16"], self.generations), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("needs_input", None))
        self.assertIn(("KB_4G_2602", 79), [(e.doc_id, e.page_pdf) for e in r.evidence])
        self.assertIn("G4_3NB_INJ_ANNUAL_AMOUNT", r.rule_ids)
        self.assertNotIn("G4_3NB_EXCL_FATIGUE", r.rule_ids)  # 면책 줄은 면책 판정 때만 근거

    def test_ask_back_with_standards_adds_policy_terms(self):
        """Q11 체외충격파 두 부위(ASK_COST): 금감원 기준만 근거였는데 약관 3대비급여 쪽도 함께."""
        r = calculate(calc_input_from_gold(self.gold["Q11"], self.generations), self.rules)
        pages = [(e.doc_id, e.page_pdf) for e in r.evidence]
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn(("KB_4G_2602", 79), pages)
        self.assertIn("FSS_ESWT_2607", [d for d, _ in pages])


class NotSupportedGuardTest(unittest.TestCase):
    """아직 만들지 않은 범위는 금액을 내지 않고 CalcNotSupported로 멈춘다(리뷰 결정 3·15·17)."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q10 = calc_input_from_gold(cls.gold["Q10"], cls.generations)

    def test_same_day_part_out_of_range(self):
        """같은 날 다른 치료 중 일부가 계산하지 않는 범위(급여 통원)면 일부만 계산한 합계를 내지 않는다."""
        ci = vary(self.q10, items=[VisitItem(treatment="eswt", body_parts=["shoulder"], billing_category="benefit", cost_krw=50000)])
        with self.assertRaises(CalcNotSupported):
            calculate(ci, self.rules)

    def test_same_day_mixed_billing(self):
        """같은 치료라도 영수증 칸(급여·비급여)이 섞이면 첫 항목으로 확정하지 않는다."""
        q15 = calc_input_from_gold(self.gold["Q15"], self.generations)  # 8/18 비급여 도수
        ci = vary(q15, items=[VisitItem(treatment="manual_therapy", billing_category="benefit", cost_krw=40000)])
        with self.assertRaises(CalcNotSupported):
            calculate(ci, self.rules)



def days_from(start: date, n: int, **fields) -> list[HistoryItem]:
    """start부터 하루씩 n건의 이전 치료."""
    return [HistoryItem(date=start + timedelta(days=k), **fields) for k in range(n)]


class HistoryCountTest(unittest.TestCase):
    """이전 치료 이력 세기(CONTRACT 4.8·10장 6·10·18·19번). 정답 Q06·Q08·Q09·Q22·Q24·Q27 밖의 경계."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q07 = calc_input_from_gold(cls.gold["Q07"], cls.generations)  # 4세대 26.02, 계약 3/10, 6/15 비급여 도수 8만
        cls.q10 = calc_input_from_gold(cls.gold["Q10"], cls.generations)  # 4세대 질병비급여 통원, 9/3, 10만

    def run_hist(self, ci, hist):
        return calculate(ci.model_copy(update={"history": hist}), self.rules)

    def test_annual_count_50_used_up(self):
        """같은 보험연도(3/10~)에 3대비급여를 50회 보상받았으면 51회째는 보상 안 됨."""
        r = self.run_hist(self.q07, days_from(date(2026, 3, 11), 50, treatment="manual_therapy", paid_krw=30000))
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_ANNUAL_LIMIT_REACHED"))

    def test_annual_amount_remaining_caps(self):
        """350만 원 중 이미 349만 원을 받았으면 남은 1만 원까지만: min(50,000, 10,000)."""
        hist = [HistoryItem(date=date(2026, 3, 20), treatment="eswt", paid_krw=1_163_334),
                HistoryItem(date=date(2026, 4, 20), treatment="eswt", paid_krw=1_163_333),
                HistoryItem(date=date(2026, 5, 20), treatment="eswt", paid_krw=1_163_333)]
        r = self.run_hist(self.q07, hist)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 10000))
        self.assertIn("POLICY_ANNUAL_AMOUNT", r.warnings)

    def test_previous_policy_year_not_counted(self):
        """보험연도가 바뀌면(계약해당일 3/10 전) 이전 이력은 세지 않는다: 2025년 50회 → 이번엔 1회째."""
        r = self.run_hist(self.q07, days_from(date(2025, 3, 10), 50, treatment="manual_therapy", paid_krw=30000))
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 50000))

    def test_unpaid_history_not_counted(self):
        """보상받지 못한 회차(paid_krw=0)는 '보상한 횟수'에 넣지 않는다: 10회 미지급 → 이번엔 1회째, 개선 확인 없음."""
        r = self.run_hist(self.q07, days_from(date(2026, 3, 11), 10, treatment="manual_therapy", paid_krw=0))
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 50000))
        self.assertNotIn("ASK_IMPROVEMENT", r.ask_back)

    def test_assumed_paid_count_recorded(self):
        """보상 여부를 모르는 이력은 보상한 것으로 세고 assumed_paid_count에 적는다(정답 Q06)."""
        r = calculate(calc_input_from_gold(self.gold["Q06"], self.generations), self.rules)
        msk = [c for c in r.counters if c.counter_group == "G4_3NB_MSK"]
        self.assertEqual([(c.used_count, c.assumed_paid_count, c.next_review_at) for c in msk], [(2, 2, 11)])

    def test_general_outpatient_100_visits(self):
        """일반 비급여 통원은 보험연도에 100회까지: 100회 보상 뒤 101회째는 보상 안 됨."""
        r = self.run_hist(self.q10, days_from(date(2026, 3, 11), 100, treatment="outpatient_general", paid_krw=10000))
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_ANNUAL_LIMIT_REACHED"))

    def test_visit_date_unknown_first_claim(self):
        """진료일을 몰라도 이력이 '없음'이면 셀 것이 없어 계산한다(증식치료는 시행일 있는 기준이 없음). fuzz로 찾은 오류."""
        r = calculate(vary(self.q07, treatment="prolotherapy", visit_date=None), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 50000))

    def test_visit_date_unknown_with_history_asks(self):
        """이력이 있으면 어느 보험연도인지 정해야 해서 진료일을 되묻는다."""
        hist = [HistoryItem(date=date(2026, 4, 1), treatment="prolotherapy", paid_krw=50000)]
        r = calculate(vary(self.q07, treatment="prolotherapy", visit_date=None).model_copy(update={"history": hist}), self.rules)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_VISIT_DATE", r.ask_back)

    def test_general_outpatient_with_short_history(self):
        """연 100회에 한참 못 미치면 그대로 계산(전에는 이력이 오면 멈췄다)."""
        r = self.run_hist(self.q10, [HistoryItem(date=date(2026, 4, 1), treatment="outpatient_general", paid_krw=10000)])
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))

    def test_managed_dosu_fiscal_year_counter(self):
        """복지부 관리급여 도수 연간 횟수도 현황으로 낸다(정답 Q24, 답변 ②층). 2026년은 시행일 7/1~12/31,
        12/1 진료 전 급여 도수 15회 / 연 15회(복지부 Q11)."""
        r = calculate(calc_input_from_gold(self.gold["Q24"], self.generations), self.rules)
        mohw = [(c.counter_group, c.period, c.period_start, c.period_end, c.used_count, c.count_limit) for c in r.counters]
        self.assertEqual(mohw, [("MOHW_DOSU", "fiscal_year", date(2026, 7, 1), date(2026, 12, 31), 15, 15)])
        self.assertIn("DOSU_MANAGED_LIMIT", r.warnings)

    def test_managed_dosu_next_year_from_jan_1(self):
        """2027년부터는 1/1이 시행일보다 늦어 기간이 1/1~12/31. 2026년 15회와 비급여 도수는 세지 않는다: 1회 / 연 15회."""
        q24 = calc_input_from_gold(self.gold["Q24"], self.generations)
        hist = q24.history + [HistoryItem(date=date(2027, 1, 11), treatment="manual_therapy", billing_category="benefit"),
                              HistoryItem(date=date(2027, 1, 18), treatment="manual_therapy", billing_category="nonbenefit")]
        r = calculate(vary(q24, visit_date=date(2027, 2, 1)).model_copy(update={"history": hist}), self.rules)
        mohw = [(c.period_start, c.period_end, c.used_count, c.count_limit) for c in r.counters]
        self.assertEqual(mohw, [(date(2027, 1, 1), date(2027, 12, 31), 1, 15)])
        self.assertNotIn("DOSU_MANAGED_LIMIT", r.warnings)


class SameDayItemsTest(unittest.TestCase):
    """같은 날 여러 항목(리뷰 결정 11). 일반 비급여 통원은 합쳐서 공제 한 번, 3대비급여는 치료마다 공제."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)

    def with_items(self, item_id, *extra, **visit_changes):
        ci = calc_input_from_gold(self.gold[item_id], self.generations)
        return calculate(vary(ci, items=list(extra), **visit_changes), self.rules)

    def test_gen4_outpatient_and_pharmacy_one_visit(self):
        """4세대 질병비급여 통원: 외래 10만 + 약국 3만 = 13만 - max(3만, 3.9만) = 91,000."""
        r = self.with_items("Q10", VisitItem(treatment="outpatient_general", cost_krw=30000, billing_category="nonbenefit"))
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 91000))
        # 식 모양은 '비용 - max(정액, 비율 금액)'을 지킨다. 검색 쪽 formula_text()가 이 모양만 사람 말로 풀어 준다.
        self.assertEqual(r.formula, "130,000 - max(30,000, 39,000)")

    def test_gen5_nonsevere_day_cap_after_sum(self):
        """5세대 비중증: 외래 40만 + 약국 20만 = 60만 - max(5만, 30만) = 30만 → 1일 한도 20만."""
        r = self.with_items("Q01", VisitItem(treatment="outpatient_general", cost_krw=200000, billing_category="nonbenefit"),
                            cost_krw=400000)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 200000))
        self.assertIn("POLICY_VISIT_CAP", r.warnings)

    def test_three_nonbenefit_each_treatment(self):
        """4세대 3대비급여는 치료행위마다 공제(p.80 ④ 1호). 어깨 10만·발목 8만:
        (100,000 - max(30,000, 30,000)) + (80,000 - max(30,000, 24,000)) = 70,000 + 50,000 = 120,000.
        금감원 기준(동일 회차 1개 부위)은 금액이 아니라 주의로만 붙는다."""
        ci = calc_input_from_gold(self.gold["Q11"], self.generations)
        second = ci.visit.items[0].model_copy(update={"cost_krw": 80000})
        r = calculate(vary(ci, cost_krw=100000, items=[second]), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 120000))
        self.assertIn("FSS_ESWT_SAME_SESSION", r.warnings)

    def test_three_nonbenefit_annual_cap_on_total(self):
        """치료마다 공제한 뒤 합계에 연 350만 원: (300만 - 90만) × 2 = 420만 → 350만."""
        ci = calc_input_from_gold(self.gold["Q11"], self.generations)
        second = ci.visit.items[0].model_copy(update={"cost_krw": 3_000_000})
        r = calculate(vary(ci, cost_krw=3_000_000, items=[second]), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 3_500_000))
        self.assertIn("POLICY_ANNUAL_AMOUNT", r.warnings)


class ReviewFixesTest(unittest.TestCase):
    """10/23 두 검토(서브에이전트·Codex)에서 재현된 정확성 문제. 주의 코드는 '포함'이 아니라 정확히 비교한다."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q10 = calc_input_from_gold(cls.gold["Q10"], cls.generations)  # 4세대 질병비급여 통원 10만, 9/3
        cls.q09 = calc_input_from_gold(cls.gold["Q09"], cls.generations)  # 4세대 체외충격파 어깨 10만, 계약 3/10

    # 1. 같은 날 항목: 단순 피로 면책을 첫 항목만 보던 문제(순서만 바꿔도 140,000원 ↔ 보상 안 됨)
    def test_same_day_fatigue_mixed_same_in_either_order(self):
        """피로 항목만 빼고 계산한다. 순서를 바꿔도 같다(전에는 첫 항목만 보고 140,000원 ↔ 보상 안 됨으로 갈렸다)."""
        other = VisitItem(treatment="outpatient_general", cost_krw=100000, billing_category="nonbenefit")
        tired = other.model_copy(update={"disease": "simple_fatigue"})
        q10 = vary(self.q10, cost_krw=100000)
        for name, ci in (("피로가 둘째", vary(q10, items=[tired])),
                         ("피로가 첫째", vary(q10, disease="simple_fatigue", items=[other]))):
            with self.subTest(name):
                r = calculate(ci, self.rules)
                self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))  # 100,000 - max(30,000, 30,000)

    def test_same_day_all_fatigue_not_covered(self):
        tired = VisitItem(treatment="outpatient_general", disease="simple_fatigue", cost_krw=100000, billing_category="nonbenefit")
        r = calculate(vary(self.q10, disease="simple_fatigue", items=[tired]), self.rules)
        self.assertEqual((r.amount_status, r.reason), ("not_covered", "NC_POLICY_EXCLUSION"))

    # 2. 금감원 '연간'은 원문이 첫 1년(7/1 이후 첫 치료일부터)만 정한다. 끝난 기간의 횟수로 주의를 붙이지 않는다.
    def fss_history(self):
        return [HistoryItem(date=date(2026, 7, 6) + timedelta(weeks=k), treatment="eswt", body_parts=["shoulder"],
                            billing_category="nonbenefit", paid_krw=70000) for k in range(12)]  # 7/6~9/21 매주 12회

    def test_fss_after_first_year_no_count_warnings(self):
        """2027-08-02 진료: 첫 1년(2026-07-06~2027-07-05)이 끝나 횟수 주의·현황 없음, 기준 적용 주의만."""
        r = calculate(vary(self.q09, visit_date=date(2027, 8, 2)).model_copy(update={"history": self.fss_history()}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))  # 약관 보험연도(2027-03-10~)엔 이력 0회
        self.assertEqual(r.warnings, ["FSS_ESWT_APPLIES"])
        self.assertNotIn("FSS_ESWT", [c.counter_group for c in r.counters])

    def test_fss_within_first_year_exact_warnings(self):
        """2026-09-28 진료(13회째): 연 12회·어깨 6회 초과, 약관 11회째 이후 개선 확인. 주 1회는 지킴(다른 주)."""
        r = calculate(vary(self.q09, visit_date=date(2026, 9, 28)).model_copy(update={"history": self.fss_history()}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertEqual(set(r.warnings), {"FSS_ESWT_APPLIES", "FSS_ESWT_TOTAL_LIMIT", "FSS_ESWT_PART_LIMIT", "POLICY_REVIEW_10"})
        self.assertEqual(r.ask_back, ["ASK_IMPROVEMENT"])

    # 3. 일반 통원은 날짜로 센다: 보상 여부를 모르는 횟수도 같은 단위(날짜)로
    def test_general_outpatient_assumed_paid_counted_by_day(self):
        """4/1에 모름 2건(→ 1일), 4/2에 보상 1건 + 모름 1건(→ 보상한 날): 쓴 2일 중 모름 1일."""
        hist = [HistoryItem(date=date(2026, 4, 1), treatment="outpatient_general"),
                HistoryItem(date=date(2026, 4, 1), treatment="outpatient_general"),
                HistoryItem(date=date(2026, 4, 2), treatment="outpatient_general", paid_krw=10000),
                HistoryItem(date=date(2026, 4, 2), treatment="outpatient_general")]
        r = calculate(self.q10.model_copy(update={"history": hist}), self.rules)
        c = next(c for c in r.counters if c.counter_group == "G4_NBD_OUT")
        self.assertEqual((c.used_count, c.assumed_paid_count), (2, 1))

    # 4. 공제가 비용보다 크면 0원: 식에도 0원 하한이 보여야 한다(전에는 '10,000 - max(30,000, 3,000)' = -20,000처럼 보임)
    def test_floor_shown_in_formula(self):
        q07 = calc_input_from_gold(self.gold["Q07"], self.generations)
        r = calculate(vary(q07, cost_krw=10000), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 0))
        self.assertEqual(r.formula, "max(10,000 - max(30,000, 3,000), 0)")

    def test_floor_shown_per_treatment(self):
        """3대비급여 치료마다: 어깨 10만 → 70,000, 발목 2만 → 0원(공제 3만이 더 큼)."""
        q11 = calc_input_from_gold(self.gold["Q11"], self.generations)
        second = q11.visit.items[0].model_copy(update={"cost_krw": 20000})
        r = calculate(vary(q11, cost_krw=100000, items=[second]), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertEqual(r.formula, "(100,000 - max(30,000, 30,000)) + (max(20,000 - max(30,000, 6,000), 0))")


class RuleTableTest(unittest.TestCase):
    """규칙표 편집 실수를 잡는다: 규칙 종류↔단위, 시행 기간 순서, 같은 규칙 종류가 둘 맞는 경우(리뷰 결정 20)."""

    # 규칙 종류(param) → 단위. 표에 새 param이 생기면 여기에도 적어야 테스트가 통과한다.
    PARAM_UNIT = {
        "deductible_fixed_krw": "krw", "deductible_ratio": "ratio", "cap_per_visit_krw": "krw", "cap_per_day_krw": "krw",
        "annual_amount_krw": "krw", "annual_count": "count", "first_block_count": "count", "review_block_count": "count",
        "annual_visit_limit": "count", "part_annual_count": "count", "weekly_count": "count", "daily_count": "count",
        "excluded": "bool", "excluded_simple_fatigue": "bool", "requires_severe": "bool", "same_session_one_part": "bool", "copay_rate": "ratio",
        "covered_as_benefit": "bool", "benefit_criteria": "bool",
    }

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)

    def test_param_unit_matches(self):
        for r in self.rules:
            with self.subTest(r.rule_id):
                self.assertEqual(r.unit, self.PARAM_UNIT.get(r.param), f"{r.param}의 단위")

    def test_visit_period_order(self):
        for r in self.rules:
            if r.visit_from and r.visit_to:
                self.assertLessEqual(r.visit_from, r.visit_to, r.rule_id)

    def test_two_rows_same_param_is_error(self):
        """기간 칸만 다른 공제 줄이 있으면 줄 순서로 결과가 바뀌지 않게 오류로 멈춘다."""
        fixed = next(r for r in self.rules if r.rule_id == "G4_3NB_MSK_DED_FIXED")
        extra = RuleRow.model_validate({**fixed.model_dump(), "rule_id": "X_DED_FIXED", "value": 50000, "period": "policy_year"})
        with self.assertRaises(RuleTableError):
            calculate(calc_input_from_gold(self.gold["Q07"], self.generations), self.rules + [extra])


class SpineMriCriteriaTest(unittest.TestCase):
    """심평원 척추 MRI 급여기준 고시(HIRA_MRI_SPINE_2401)와 급여 MRI(10/28 팀 결정, PR #42 댓글 1·2번).
    - 척추 MRI면 금액은 그대로 두고 ②층 주의 HIRA_SPINE_MRI_CRITERIA와 고시 근거만 붙인다. 고시는 척추만 다룬다.
    - 영수증 급여 칸 MRI는 멈추지 않고 급여 통원(not_calculated)으로 돌려준다. 그래야 답변이 검색까지 가서 고시가 ②층에 붙는다.
    4세대는 Q06, 5세대는 Q01(비중증 질병 비급여)의 치료만 MRI 30만 원으로 바꿔 본다."""

    NOTICE = ("HIRA_MRI_SPINE_2401", 1)

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        mri = {"treatment": "mri", "cost_krw": 300000}
        cls.gen4 = vary(calc_input_from_gold(cls.gold["Q06"], cls.generations), **mri).model_copy(update={"history": []})
        cls.gen5 = vary(calc_input_from_gold(cls.gold["Q01"], cls.generations), **mri)

    def evidence(self, r):
        return {(e.doc_id, e.page_pdf) for e in r.evidence}

    def test_spine_mri_gets_criteria_notice(self):
        """금액 상태·금액·사유는 고시가 없을 때와 같고, 주의 코드와 고시 근거만 더해진다."""
        cases = [  # (이름, 입력, 금액 상태, 금액, 사유)
            ("4세대 비급여", vary(self.gen4, body_parts=["spine"]), "computed", 210000, None),  # 300,000 - max(30,000, 90,000)
            ("5세대 비중증 비급여", vary(self.gen5, body_parts=["spine"]), "computed", 150000, None),  # 300,000 - max(50,000, 150,000)
            ("4세대 급여", vary(self.gen4, body_parts=["spine"], billing_category="benefit"),
             "not_calculated", None, "NCALC_BENEFIT_OUTPATIENT"),
        ]
        for name, ci, status, amount, reason in cases:
            with self.subTest(name):
                r = calculate(ci, self.rules)
                self.assertEqual((r.amount_status, r.amount_krw, r.reason), (status, amount, reason))
                self.assertIn("HIRA_SPINE_MRI_CRITERIA", r.warnings)
                self.assertIn(self.NOTICE, self.evidence(r))

    def test_other_or_unknown_part_no_notice(self):
        """무릎 MRI나 부위를 모르는 MRI에는 척추 고시를 근거로 붙이지 않고, 부위를 되묻지도 않는다."""
        for parts in (["knee"], None):
            with self.subTest(parts):
                r = calculate(vary(self.gen4, body_parts=parts), self.rules)
                self.assertEqual((r.amount_status, r.amount_krw), ("computed", 210000))
                self.assertNotIn("HIRA_SPINE_MRI_CRITERIA", r.warnings)
                self.assertNotIn(self.NOTICE, self.evidence(r))

    def test_benefit_mri_is_benefit_outpatient(self):
        """급여 칸 MRI는 부위와 상관없이 급여 통원이다. 5세대도 급여는 중증 여부와 상관없어 되묻지 않는다."""
        cases = [
            ("4세대", vary(self.gen4, billing_category="benefit")),
            ("5세대 비중증", vary(self.gen5, billing_category="benefit")),
            ("5세대 중증 모름", vary(self.gen5, billing_category="benefit", severity=None)),
        ]
        for name, ci in cases:
            with self.subTest(name):
                r = calculate(ci, self.rules)
                self.assertEqual((r.amount_status, r.reason), ("not_calculated", "NCALC_BENEFIT_OUTPATIENT"))

    def test_criteria_row_without_warning_code_is_error(self):
        """급여기준 줄의 근거 문서에 주의 코드가 정해지지 않았으면 조용히 넘어가지 않고 규칙표 오류로 멈춘다."""
        row = next(r for r in self.rules if r.param == "benefit_criteria")
        other = RuleRow.model_validate({**row.model_dump(), "rule_id": "X_CRITERIA",
                                        "evidence": {**row.evidence.model_dump(), "doc_id": "FSS_ESWT_2607"}})
        with self.assertRaises(RuleTableError):
            calculate(vary(self.gen4, body_parts=["spine"]), self.rules + [other])

    def test_notice_quote_is_in_chunk(self):
        """규칙표 줄의 인용문이 그 조항 조각에 글자 그대로 있다(옮겨 적은 txt를 PDF와 대조한 것은 PR #42)."""
        row = next(r for r in self.rules if r.param == "benefit_criteria")
        chunk = next(c for c in read_jsonl(ROOT / "data" / "processed" / "chunks.jsonl", Chunk)
                     if c.doc_id == row.evidence.doc_id and c.article == row.evidence.article)
        self.assertIn(row.evidence.quote, chunk.text)


if __name__ == "__main__":
    unittest.main()


class SameDayMixedTest(unittest.TestCase):
    """같은 날 서로 다른 치료: 치료마다 담보를 정해 따로 계산하고 합친다(이윤지, 10/27).
    3대비급여는 치료마다 공제, 일반 비급여 통원은 같은 날 합쳐 한 번 공제, 보상 안 되는 치료는 0원."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)
        cls.q10 = calc_input_from_gold(cls.gold["Q10"], cls.generations)  # 4세대 26.02, 질병 일반 비급여 통원

    def visit4(self, treatment, cost, items, history=()):
        nb = "nonbenefit"
        # 7/1 전 진료: 7/1 이후 비급여 도수는 복지부 안내로 보상 안 됨이라(정답 Q15) 합치기 시험에 섞이지 않게
        return vary(self.q10, visit_date=date(2026, 6, 20), treatment=treatment, cost_krw=cost, billing_category=nb, body_parts=None,
                    items=[VisitItem(treatment=t, cost_krw=c, billing_category=nb, body_parts=["shoulder"] if t == "eswt" else None)
                           for t, c in items])

    def test_general_plus_three(self):
        """진찰 10만(일반: 10만 - max(3만, 3만)) + 체외충격파 10만(3대비급여: 10만 - max(3만, 3만)) = 14만."""
        r = calculate(self.visit4("outpatient_general", 100000, [("eswt", 100000)]).model_copy(update={"history": []}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 140000))

    def test_three_different_groups(self):
        """도수 10만(7만) + 주사 5만(5만 - max(3만, 1.5만) = 2만) = 9만. 각자 담보 줄로 공제."""
        r = calculate(self.visit4("manual_therapy", 100000, [("injection", 50000)]).model_copy(update={"history": []}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 90000))

    def test_general_items_share_one_deductible(self):
        """일반 통원끼리는 합쳐 한 번 공제: (2만 + 3만) - max(3만, 1.5만) = 2만. 따로 하면 0 + 0이 된다."""
        r = calculate(self.visit4("outpatient_general", 20000, [("msk_physio_other", 30000)]).model_copy(update={"history": []}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 20000))

    def test_shared_three_group_counts_together(self):
        """도수·체외충격파는 같은 연간 묶음: 이전 9회 + 오늘 2회 = 11회째라 개선 확인을 함께 묻는다."""
        ci = self.visit4("manual_therapy", 100000, [("eswt", 100000)])
        hist = [HistoryItem(date=ci.visit.visit_date - timedelta(days=7 * (k + 1)), treatment="manual_therapy",
                            billing_category="nonbenefit", paid_krw=70000) for k in range(9)]
        r = calculate(ci.model_copy(update={"history": hist}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 140000))
        self.assertIn("ASK_IMPROVEMENT", r.ask_back)
        self.assertIn("POLICY_REVIEW_10", r.warnings)

    def test_after_0701_dosu_is_zero_part(self):
        """7/1 이후 비급여 도수는 보상 안 됨(0원)이고, 같은 날 진찰은 그대로 계산: 10만 - max(3만, 3만) = 7만."""
        ci = vary(self.visit4("outpatient_general", 100000, [("manual_therapy", 100000)]), visit_date=date(2026, 8, 18))
        r = calculate(ci.model_copy(update={"history": []}), self.rules)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertIn("DOSU_PERSONAL_NONBENEFIT", r.warnings)

    def test_missing_cost_asks(self):
        r = calculate(self.visit4("outpatient_general", None, [("manual_therapy", None)]).model_copy(update={"history": []}), self.rules)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_COST", r.ask_back)

