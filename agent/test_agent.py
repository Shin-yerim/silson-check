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

    def test_draft_check_object(self):
        """rules/draft.py의 DraftCheck 모양(passed·flagged·version_flags)도 받는다."""
        from types import SimpleNamespace as NS
        ok = NS(passed=True, flagged=[], version_flags=[])
        held = NS(passed=False, flagged=[NS(rule_id="G4_FATIGUE_V2605", source_id="G4_FATIGUE", reason="text_changed", detail="")],
                  version_flags=[])
        only_version = NS(passed=False, flagged=[], version_flags=[NS(reason="article_added", detail="제4조의3")])
        self.assertEqual(self.run_with(lambda d: ok)[0].stage, "ready")
        self.assertEqual(self.run_with(lambda d: held)[0].failed_rules, ["G4_FATIGUE_V2605"])
        r = self.run_with(lambda d: only_version)[0]
        self.assertEqual((r.stage, r.failed_rules), ("amount_on_hold", ["ARTICLE_ADDED"]))

    def test_real_register_refuses_existing_version(self):
        """진짜 등록 함수(data/register.py)는 이미 있는 26.02판을 다시 등록하지 않는다(파일은 그대로).
        검색 패키지(kiwipiepy)가 없는 환경이면 등록 기능을 불러오지 못해 '준비 중'으로 끝난다. 어느 쪽이든 failed."""
        run = run_agent(cert("26.02"), PDF_2602.read_bytes())
        self.assertEqual(run.stage, "failed")
        self.assertTrue(run.message)

    def test_auto_fetch_failure_suggests_upload(self):
        def offline(name, label):
            raise FetchError("KB 상품공시실에 연결하지 못했어요(URLError). 약관 PDF를 직접 올려 주세요.")
        run = run_agent(cert("26.05"), fetch=offline)
        self.assertEqual(run.stage, "failed")
        self.assertIn("직접 올려 주세요", run.message)


# 공시실 화면 조각(10/27 agent/explore_kb.py로 기록한 상세 화면에서 표 부분만, 목록은 같은 화면 모양으로 만듦)
LIST_HTML = """<table><tbody>
<tr><td>판매중지</td><td>기타보험</td><td>25091</td><td><a href="#" onclick="goDetail('25091','1');">KB손보 실손의료비보장보험(무배당)(26.02)</a></td></tr>
<tr><td>판매중지</td><td>기타보험</td><td>25184</td><td><a href="#" onclick="goDetail('25184','1');">KB손보 실손의료비보장보험(무배당)(26.05)</a></td></tr>
<tr><td>판매중</td><td>기타보험</td><td>25477</td><td><a href="#" onclick="goDetail('25477','1');">KB손보 실손의료비보장보험(무배당)(26.09)</a></td></tr>
<tr><td>판매중</td><td>기타보험</td><td>25500</td><td>KB손보 간편가입 실손의료비보장보험(무배당)(26.09)</td></tr>
</tbody></table>"""
DETAIL_HTML = """<thead><tr><th scope="col">판매시작일</th><th scope="col">판매종료일</th><th scope="col">보험약관</th>
<th scope="col">사업방법서</th><th scope="col">상품요약서</th></tr></thead><tbody><tr>
<td class="vfont_s02">20260201</td> <td class="vfont_s02">20260430</td>
<td> <a href="/CG802030003.ec?fileNm=25091_1_1.pdf"><img src="/images/common/button/btn_check_pdf.gif" alt="보험약관 PDF 보기"></a> </td>
<td> <a href="/CG802030003.ec?fileNm=25091_1_2.pdf"><img alt="사업방법서 PDF 보기"></a> </td></tr></tbody>"""


class FakeKB:
    """공시실 대신 위 화면 조각과 팀 26.02 PDF를 돌려준다(네트워크 없음). 받은 요청을 기록한다."""

    def __init__(self):
        self.calls = []

    def html(self, path, form=None):
        self.calls.append((path, dict(form or {})))
        return LIST_HTML if path == "/CG802030001.ec" else DETAIL_HTML

    def pdf(self, path):
        self.calls.append((path, None))
        return PDF_2602.read_bytes()


class KbSiteTest(unittest.TestCase):
    def test_parse_list_only_this_product(self):
        from agent.fetch import parse_list
        rows = parse_list(LIST_HTML)
        self.assertEqual([(r["version_label"], r["product_code"], r["on_sale"]) for r in rows],
                         [("26.02", "25091", False), ("26.05", "25184", False), ("26.09", "25477", True)])

    def test_parse_detail(self):
        from datetime import date
        from agent.fetch import parse_detail
        d = parse_detail(DETAIL_HTML)
        self.assertEqual((d["sale_from"], d["sale_to"], d["policy_path"]),
                         (date(2026, 2, 1), date(2026, 4, 30), "/CG802030003.ec?fileNm=25091_1_1.pdf"))

    def test_fetch_policy_pdf(self):
        from datetime import date
        from agent.fetch import fetch_policy_pdf
        kb = FakeKB()
        f = fetch_policy_pdf("KB손보 실손의료비보장보험(무배당)(26.02)", "26.02", client=kb)
        self.assertEqual((f.source, f.product_code, f.sale_from, f.sale_to), ("auto", "25091", date(2026, 2, 1), date(2026, 4, 30)))
        self.assertEqual(f.file, "data/raw/약관/KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf")  # 같은 파일이라 다시 쓰지 않음
        detail = next(form for path, form in kb.calls if path == "/CG802030002.ec")
        self.assertEqual((detail["bojongNo"], detail["bojongSeq"]), ("25091", "1"))
        self.assertTrue(f.source_url.endswith("fileNm=25091_1_1.pdf"))

    def test_fetch_cover_mismatch_stops(self):
        """공시 목록은 26.05인데 받은 PDF 표지가 26.02면 멈춘다."""
        from agent.fetch import fetch_policy_pdf
        with self.assertRaisesRegex(FetchError, "표지는 26.02판"):
            fetch_policy_pdf("KB손보 실손의료비보장보험(무배당)(26.05)", "26.05", client=FakeKB())

    def test_unknown_version(self):
        from agent.fetch import fetch_policy_pdf
        with self.assertRaisesRegex(FetchError, "25.10판 실손의료비보장보험이 없어요"):
            fetch_policy_pdf("KB손보 실손의료비보장보험(무배당)(25.10)", "25.10", client=FakeKB())


if __name__ == "__main__":
    unittest.main()
