"""판 고르기 테스트. 팀 정답 30문항의 증권과 경계 경우를 select_version()에 넣어 본다.

실행(저장소 맨 위에서): python -m unittest data.test_versions
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Certificate, GoldItem, PolicyVersion, read_jsonl  # noqa: E402
from data.versions import load_versions, select_version  # noqa: E402

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
OOS_PICK = {"OOS_VERSION", "OOS_INSURER", "OOS_GENERATION"}  # 판 고르기에서 나오는 범위 밖 사유


def cert(product_name=None, contract_date=None, rejoin_date=None, insurer="KB손해보험") -> Certificate:
    return Certificate(insurer=insurer, product_name=product_name, contract_date=contract_date,
                       rejoin_date=rejoin_date, source="form", masked=True)


class GoldTest(unittest.TestCase):
    def test_gold_items(self):
        """정답의 판(expected.doc_id)이나 범위 밖 사유가 그대로 나오는지. OOS_TOPIC(Q28)은 질문 주제라 판 고르기는 ok."""
        for g in read_jsonl(GOLD, GoldItem):
            with self.subTest(g.item_id):
                pick = select_version(g.input.certificate)
                exp = g.expected
                if exp.doc_id:
                    self.assertEqual((pick.status, pick.doc_id), ("ok", exp.doc_id))
                elif exp.reason in OOS_PICK:
                    self.assertEqual(pick.reason, exp.reason)
                    self.assertIn(pick.status, ("unsupported", "not_found"))
                elif g.input.certificate is None:
                    self.assertEqual((pick.status, pick.ask_back), ("ask", ["ASK_CERTIFICATE"]))


class RuleTest(unittest.TestCase):
    def test_label_ignores_spaces_and_one_digit_month(self):
        self.assertEqual(select_version(cert("KB손보 실손의료비보장보험 (무배당)(26.07)")).doc_id, "KB_5G_2607")
        self.assertEqual(select_version(cert("KB손보 실손의료비보장보험(무배당)(26.2)")).doc_id, "KB_4G_2602")

    def test_label_wins_over_date(self):
        # 판 이름이 있으면 계약일이 판매 기간 밖이어도 판 이름을 따른다
        pick = select_version(cert("KB손보 실손의료비보장보험(무배당)(24.01)", date(2026, 3, 10)))
        self.assertEqual((pick.doc_id, pick.matched_by), ("KB_4G_2401", "label"))

    def test_unknown_label_is_unsupported(self):
        pick = select_version(cert("KB손보 실손의료비보장보험(무배당)(26.09)", date(2026, 9, 15)))
        self.assertEqual((pick.status, pick.reason, pick.doc_id), ("unsupported", "OOS_VERSION", None))

    def test_other_kb_product_is_not_matched(self):
        # 같은 KB라도 실손이 아닌 상품의 판 이름으로 실손 판을 고르지 않는다
        pick = select_version(cert("KB손보 운전자보험(26.02)", date(2026, 3, 10)))
        self.assertEqual((pick.status, pick.reason), ("unsupported", "OOS_VERSION"))

    def test_sale_period(self):
        pick = select_version(cert("KB손보 실손의료비보장보험", date(2026, 7, 29)))
        self.assertEqual((pick.doc_id, pick.matched_by), ("KB_5G_2607", "sale_period"))
        # 판매 기간 양 끝 포함
        self.assertEqual(select_version(cert(None, date(2024, 3, 31))).doc_id, "KB_4G_2401")
        self.assertEqual(select_version(cert(None, date(2026, 2, 1))).doc_id, "KB_4G_2602")

    def test_rejoin_date_wins(self):
        pick = select_version(cert(None, contract_date=date(2019, 5, 10), rejoin_date=date(2026, 7, 29)))
        self.assertEqual((pick.doc_id, pick.matched_by), ("KB_5G_2607", "sale_period"))

    def test_before_gen4_is_out_of_scope(self):
        for d in (date(2019, 5, 10), date(2021, 6, 30)):
            pick = select_version(cert(None, d))
            self.assertEqual((pick.status, pick.reason), ("unsupported", "OOS_GENERATION"), d)

    def test_gen4_outside_list_asks_label(self):
        # 2021-07-01부터는 4세대지만 목록의 판매 기간 밖이면 판을 짐작하지 않고 판 이름을 묻는다
        for d in (date(2021, 7, 1), date(2025, 6, 1)):
            pick = select_version(cert(None, d))
            self.assertEqual((pick.status, pick.ask_back), ("ask", ["ASK_VERSION_LABEL"]), d)
        pick = select_version(cert("KB손보 실손의료비보장보험"))  # 판 이름도 날짜도 없음
        self.assertEqual(pick.ask_back, ["ASK_VERSION_LABEL"])

    def test_no_certificate(self):
        self.assertEqual(select_version(None).ask_back, ["ASK_CERTIFICATE"])
        self.assertEqual(select_version(cert()).ask_back, ["ASK_CERTIFICATE"])

    def test_insurer(self):
        self.assertEqual(select_version(cert("KB손보 실손의료비보장보험(무배당)(26.07)", insurer="KB 손해보험")).status, "ok")
        pick = select_version(cert("삼성화재 실손의료비보험(26.01)", insurer="삼성화재"))
        self.assertEqual((pick.status, pick.reason), ("not_found", "OOS_INSURER"))

    def test_unsupported_rows_in_list(self):
        """판 목록에 지원하지 않는 판·1~3세대 판을 넣으면 그 판으로 범위 밖을 알린다(대신 답하지 않음)."""
        extra = [
            PolicyVersion(doc_id="KB_5G_2609", product_name="KB손보 실손의료비보장보험(무배당)(26.09)",
                          version_label="26.09", generation=5, supported=False,
                          sale_from=date(2026, 9, 1), sale_to=date(2026, 12, 31)),
            PolicyVersion(doc_id="KB_3G_1704", product_name="KB손보 실손의료비보장보험(무배당)(17.04)",
                          version_label="17.04", generation=3, supported=False,
                          sale_from=date(2017, 4, 1), sale_to=date(2021, 6, 30)),
        ]
        versions = list(load_versions()) + extra
        pick = select_version(cert(None, date(2026, 9, 15)), versions)
        self.assertEqual((pick.status, pick.reason, pick.doc_id), ("unsupported", "OOS_VERSION", "KB_5G_2609"))
        pick = select_version(cert("KB손보 실손의료비보장보험(무배당)(17.04)"), versions)
        self.assertEqual((pick.status, pick.reason), ("unsupported", "OOS_GENERATION"))


if __name__ == "__main__":
    unittest.main()
