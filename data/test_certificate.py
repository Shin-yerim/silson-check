"""증권 읽기 테스트. 팀 증권(개인정보 제거본)을 읽어 팀 정답의 증권 값과 비교한다.

실행(저장소 맨 위에서): python -m unittest data.test_certificate
"""

import io
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import GoldItem, read_jsonl  # noqa: E402
from data.certificate import TEAM_CERT, CertificateRead, korean_amount, read_certificate, read_header  # noqa: E402
from data.versions import select_version  # noqa: E402

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
TEAM_ITEM = "Q26"  # 팀 증권(5세대 26.07, 2026-07-29 가입)을 그대로 쓴 정답 문항


def gold_cert():
    return next(g for g in read_jsonl(GOLD, GoldItem) if g.item_id == TEAM_ITEM).input.certificate


def without_printed(items):
    return [c.model_dump(exclude={"printed_name"}) for c in items]


class TeamCertificateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.read = read_certificate(TEAM_CERT)

    def test_coverages_match_gold(self):
        """담보 8개의 코드·가입금액·통원 한도·기준(1회당/1일당)이 정답지의 팀 증권 값과 같은지."""
        self.assertEqual(without_printed(self.read.coverages), without_printed(gold_cert().coverages))

    def test_missing_fields_are_not_guessed(self):
        # 팀 증권은 보장내용 쪽만 남긴 파일이라 상품명·가입일·보험사가 없다 → 짐작하지 않고 비워 둔다
        self.assertEqual(self.read.missing, ["insurer", "product_name", "contract_date"])
        self.assertEqual(self.read.unknown_coverages, [])

    def test_to_certificate_with_form_values(self):
        g = gold_cert()
        cert = self.read.to_certificate(insurer="KB손해보험", product_name=g.product_name, contract_date=g.contract_date)
        self.assertEqual((cert.source, cert.masked), ("upload", True))
        self.assertEqual(cert.contract_date, date(2026, 7, 29))
        self.assertEqual(select_version(cert).doc_id, "KB_5G_2607")

    def test_insurer_required(self):
        with self.assertRaises(ValueError):
            self.read.to_certificate()

    def test_bytes_and_file_object(self):
        data = TEAM_CERT.read_bytes()
        for source in (data, io.BytesIO(data)):
            self.assertEqual(without_printed(read_certificate(source).coverages), without_printed(self.read.coverages))


class HeaderTest(unittest.TestCase):
    def test_full_certificate_header(self):
        """원본 증권 첫 쪽처럼 상품명·계약일이 있으면 읽는다(띄어쓰기는 무시)."""
        text = "KB손해보험 보험증권\n상품명 KB손보 실손의료비보장보험 (무배당)(26.07)\n계약일자 : 2026.07.29\n보험기간 2026년 07월 29일 ~ 2027년 07월 28일"
        r = read_header(text, CertificateRead())
        self.assertEqual(r.insurer, "KB손해보험")
        self.assertEqual(r.product_name, "KB손보 실손의료비보장보험(무배당)(26.07)")
        self.assertEqual(r.contract_date, date(2026, 7, 29))

    def test_period_start_as_contract_date(self):
        r = read_header("보험기간: 2026-03-10 ~ 2027-03-09", CertificateRead())
        self.assertEqual(r.contract_date, date(2026, 3, 10))

    def test_no_header(self):
        r = read_header("보상종목 가입금액 보상하는 내용", CertificateRead())
        self.assertEqual((r.insurer, r.product_name, r.contract_date), (None, None, None))


class AmountTest(unittest.TestCase):
    def test_korean_amount(self):
        cases = {"5천만원": 50_000_000, "3백50만원": 3_500_000, "2백만원": 2_000_000, "1천만원": 10_000_000,
                 "20만원": 200_000, "6백만원": 6_000_000, "1억원": 100_000_000, "1억5천만원": 150_000_000}
        for s, want in cases.items():
            self.assertEqual(korean_amount(s), want, s)
        for s in ("가입금액", "통원", "만원", ""):
            self.assertIsNone(korean_amount(s), s)


if __name__ == "__main__":
    unittest.main()
