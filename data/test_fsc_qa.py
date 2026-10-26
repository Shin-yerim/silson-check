"""금융위 5세대 실손 출시 Q&A(FSC_GEN5_QA_2605) 조각 테스트.

실행(저장소 맨 위에서): python -m unittest data.test_fsc_qa
"""

import re
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, chunk_passes, read_jsonl  # noqa: E402
from data.chunk_text import chunk_fsc_qa, load_documents  # noqa: E402

DOC_ID = "FSC_GEN5_QA_2605"
CHUNKS = ROOT / "data/processed/chunks.jsonl"
LAYERS = ["policy", "fss_standard", "fss_case", "notice"]


class FscQaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = next(d for d in load_documents() if d.doc_id == DOC_ID)
        cls.chunks = chunk_fsc_qa(cls.doc)
        cls.by = {c.article: c for c in cls.chunks}

    def test_document_entry(self):
        """문서 목록: 정부·기관 안내(notice), 관리급여 시행일부터 적용(10/26 팀 결정)."""
        self.assertEqual((self.doc.layer, self.doc.issued_date, self.doc.effective_from),
                         ("notice", date(2026, 5, 6), date(2026, 7, 1)))
        self.assertTrue((ROOT / self.doc.file).exists())

    def test_one_chunk_per_question(self):
        """질문 15개가 하나씩, 그리고 질문이 아닌 참고 상자 하나. 목차(1쪽)는 조각이 아니다."""
        self.assertEqual([f"Q{n}" for n in range(1, 16)], [c.article for c in self.chunks if c.article.startswith("Q")])
        self.assertEqual(sum(c.article.startswith("참고") for c in self.chunks), 1)
        self.assertNotIn(1, {c.page_pdf for c in self.chunks})
        for c in self.chunks:
            if c.article.startswith("Q"):
                self.assertTrue(c.text.startswith(c.article[1:] + ". "), c.article)  # 조각이 자기 질문으로 시작

    def test_pages_and_sections(self):
        """PDF 쪽과 인쇄 쪽(좌우 나눔), 목차의 묶음 이름."""
        self.assertEqual((self.by["Q2"].page_pdf, self.by["Q2"].page_printed), (2, "2"))  # 2쪽 오른쪽 = 인쇄 2쪽
        self.assertEqual((self.by["Q6"].page_pdf, self.by["Q6"].page_printed), (4, "6"))
        self.assertEqual((self.by["Q15"].page_pdf, self.by["Q15"].page_printed), (8, "13"))  # 8쪽은 세로 한 쪽
        self.assertEqual(self.by["Q6"].section, "5세대 실손")
        self.assertEqual(self.by["Q8"].section, "구세대 실손 관리방안")

    def test_key_answers(self):
        """답변에 쓰일 2번(비중증 제외 이유)과 6번(관리급여 도수치료는 실손에서 급여로 보상)."""
        q2, q6 = self.by["Q2"].text, self.by["Q6"].text
        for word in ("도수·체외충격파·증식치료", "비급여 주사제", "특약2(비중증)의 보장대상에서 제외"):
            self.assertIn(word, q2)
        for word in ("관리급여", "실손보험에서도 급여로 보상", "통원의 경우에는 95%를 부담"):
            self.assertIn(word, q6)

    def test_tables_keep_columns(self):
        """표·상자는 칸을 ' | '로 나눈 한 줄씩(원문 대조 10/26 반영)."""
        q5, q6 = self.by["Q5"].text, self.by["Q6"].text
        note = next(c.text for c in self.chunks if c.article.startswith("참고"))
        self.assertIn("\n주계약+특약2 | 급여+비중증 비급여 치료비\n", q5)
        self.assertIn("\n관리급여 | · 과잉·남용 우려가 큰 일부 비급여 중 가격·기준·이용량 관리가 필요한 진료 | 95\n", q6)
        self.assertIn("\n[1] 기본적 고려\n: 「연간 실손보험료 납입액」", note)
        self.assertIn("\n2세대 | 126,773 | 5세대 전환3) | 42,539 | -66.4%\n", note)

    def test_no_doubled_or_broken_characters(self):
        """굵은 글자가 겹쳐 찍힌 '555세세세'·깨진 글머리표가 남지 않는다."""
        for c in self.chunks:
            self.assertIsNone(re.search(r"([^\s·.─-])\1\1\1", c.text), c.article)
            self.assertNotIn("", c.text, c.article)

    def test_date_filter(self):
        """7/1 시행이라 6/30 진료에는 검색 대상에서 빠지고, 7/1 진료부터 들어온다."""
        q2 = self.by["Q2"]
        self.assertFalse(chunk_passes(q2, "KB_5G_2607", date(2026, 6, 30), LAYERS))
        self.assertTrue(chunk_passes(q2, "KB_5G_2607", date(2026, 7, 1), LAYERS))

    def test_saved_in_chunks_file(self):
        """chunks.jsonl에 들어간 조각이 지금 코드로 만든 조각과 같다(파일을 다시 만들지 않았으면 여기서 걸림)."""
        saved = [c for c in read_jsonl(CHUNKS, Chunk) if c.doc_id == DOC_ID]
        self.assertEqual(saved, self.chunks)


if __name__ == "__main__":
    unittest.main()
