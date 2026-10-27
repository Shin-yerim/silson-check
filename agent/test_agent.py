"""약관 자동 수집 에이전트 테스트. LLM·네트워크 없이 팀 약관 PDF로 돈다.

    python -m unittest agent.test_agent
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from schemas import Certificate  # noqa: E402
from agent.fetch import FetchError, accept_uploaded_pdf, read_cover  # noqa: E402
from agent.run import run_agent  # noqa: E402

RAW = ROOT / "data" / "raw" / "약관"
PDF_2602 = RAW / "KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf"


def cert(label: str) -> Certificate:
    return Certificate(insurer="KB손해보험", product_name=f"KB손보 실손의료비보장보험(무배당)({label})", source="form", masked=True)


class CoverTest(unittest.TestCase):
    def test_team_pdfs(self):
        """팀 약관 3개의 표지에서 판·보종 코드·쪽 수를 읽는다(data/raw/메타데이터_약관버전.csv와 같은 값)."""
        expect = {"KB_실손의료비보장보험_4세대_20240101_24270_비교.pdf": ("24.01", "24270", 146),
                  "KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf": ("26.02", "25091", 146),
                  "KB_실손의료비보장보험_5세대_20260701_25369_메인.pdf": ("26.07", "25369", 163)}
        for name, (label, code, pages) in expect.items():
            with self.subTest(name):
                c = read_cover((RAW / name).read_bytes())
                self.assertEqual((c["version_label"], c["product_code"], c["pages"]), (label, code, pages))
                self.assertEqual(c["product_name"], f"KB손보 실손의료비보장보험(무배당)({label})")

    def test_not_pdf(self):
        with self.assertRaises(FetchError):
            read_cover(b"not a pdf")


class UploadTest(unittest.TestCase):
    def test_same_file_is_reused(self):
        """이미 있는 팀 PDF를 올리면 새로 쓰지 않고 그 경로를 쓴다."""
        f = accept_uploaded_pdf(PDF_2602.read_bytes(), cert("26.02"))
        self.assertEqual(f.file, "data/raw/약관/KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf")
        self.assertEqual((f.version_label, f.product_code, f.source), ("26.02", "25091", "upload"))

    def test_new_file_is_stored(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            f = accept_uploaded_pdf(PDF_2602.read_bytes(), cert("26.02"), raw_dir=tmp)
            self.assertTrue(f.file.endswith("KB_실손의료비보장보험_판2602_25091_수집.pdf"), f.file)
        finally:
            shutil.rmtree(tmp)

    def test_version_mismatch_stops(self):
        with self.assertRaisesRegex(FetchError, "26.02판인데 증권은 25.10판"):
            accept_uploaded_pdf(PDF_2602.read_bytes(), cert("25.10"))


class RunAgentTest(unittest.TestCase):
    """등록·규칙 함수는 가짜로 바꿔 끼운다(담당자 함수가 오기 전 흐름 확인)."""

    def run_with(self, check, register=lambda f: "KB_4G_2602"):
        seen = []
        run = run_agent(cert("26.02"), PDF_2602.read_bytes(), register=register, check_rules=check,
                        on_update=lambda r: seen.append(r.stage))
        return run, seen

    def test_ready(self):
        run, seen = self.run_with(lambda doc_id: [])
        self.assertEqual(run.stage, "ready")
        self.assertEqual(seen, ["fetching", "registering", "checking_rules", "ready"])
        self.assertEqual(run.doc_id, "KB_4G_2602")

    def test_amount_on_hold(self):
        run, _ = self.run_with(lambda doc_id: ["G4_3NB_MSK_ANNUAL_AMOUNT"])
        self.assertEqual((run.stage, run.failed_rules), ("amount_on_hold", ["G4_3NB_MSK_ANNUAL_AMOUNT"]))

    def test_register_error_is_failed_with_step(self):
        def boom(f):
            raise ValueError("쪽 차이를 못 찾음")
        run, seen = self.run_with(lambda d: [], register=boom)
        self.assertEqual(run.stage, "failed")
        self.assertIn("약관 등록 중 오류", run.message)
        self.assertEqual(seen[-2:], ["registering", "failed"])

    def test_without_teammate_functions(self):
        """data/register.py가 아직 없으면 등록 단계에서 '준비 중'으로 끝난다."""
        run = run_agent(cert("26.02"), PDF_2602.read_bytes())
        self.assertEqual(run.stage, "failed")
        self.assertIn("준비 중", run.message)

    def test_auto_fetch_not_ready(self):
        run = run_agent(cert("25.10"))
        self.assertEqual(run.stage, "failed")
        self.assertIn("직접 올려 주세요", run.message)


if __name__ == "__main__":
    unittest.main()
