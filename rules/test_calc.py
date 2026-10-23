"""규칙·계산 인수 테스트. 팀 정답(eval/gold/gold_team_v0.jsonl)의 금액 문항을 calculate()에 넣어 expected와 비교한다.

테스트하는 곳은 calculate() 하나다(내부 함수는 테스트하지 않아 구조를 바꿔도 깨지지 않는다).
규칙은 실제 rules/rule_table.csv를 읽으므로, 규칙표 숫자가 틀려도 이 테스트가 잡는다.

실행(저장소 맨 위에서): python -m unittest rules.test_calc
"""

import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import CalcInput, GoldItem, PolicyVersion, load_rule_table, read_jsonl  # noqa: E402
from rules.calc import calculate  # noqa: E402

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
VERSIONS = ROOT / "eval" / "gold" / "team_policy_versions_v0.json"
RULES = ROOT / "rules" / "rule_table.csv"

# 계산이 맞춰야 할 정답 문항. 한 문항씩 늘린다.
GOLD_ITEMS = ["Q01", "Q03", "Q07", "Q10", "Q05", "Q11", "Q15", "Q12", "Q16", "Q19"]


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

    def test_visit_date_unknown_asks(self):
        """진료일을 모르면 7/1 전후를 짐작하지 않는다."""
        r = self.run_with(visit_date=None)
        self.assertEqual(r.amount_status, "needs_input")
        self.assertIn("ASK_VISIT_DATE", r.ask_back)


class OutOfCalcRangeTest(unittest.TestCase):
    """규칙표에 공제 줄이 없는 항목은 금액을 짐작하지 않고 not_calculated로 돌려준다(CONTRACT 4.8)."""

    @classmethod
    def setUpClass(cls):
        GoldItemsTest.setUpClass.__func__(cls)

    def test_gen5_nonsevere_mri_has_no_rows(self):
        """5세대 비중증 MRI는 특약2가 아닌 별도 담보(nonsevere_mri, p.96 '비급여 자기공명영상진단은 제외')이고 규칙 줄이 없다."""
        base = calc_input_from_gold(self.gold["Q01"], self.generations)  # 5세대 비중증 질병 비급여 8만 원
        ci = base.model_copy(update={"visit": base.visit.model_copy(update={"treatment": "mri"})})
        r = calculate(ci, self.rules)
        self.assertEqual((r.amount_status, r.reason, r.coverage), ("not_calculated", "NCALC_OUT_OF_CALC_RANGE", "nonsevere_mri"))


if __name__ == "__main__":
    unittest.main()
