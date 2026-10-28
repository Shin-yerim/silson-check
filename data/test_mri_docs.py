"""심평원 척추 MRI 급여기준(HIRA_MRI_SPINE_2401) 조각 테스트.

실행(저장소 맨 위에서): python -m unittest data.test_mri_docs
"""

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, chunk_passes, read_jsonl  # noqa: E402
from data.chunk_text import chunk_document, load_documents  # noqa: E402

DOC_ID = "HIRA_MRI_SPINE_2401"
CHUNKS = ROOT / "data/processed/chunks.jsonl"
LAYERS = ["policy", "fss_standard", "fss_case", "notice"]
TITLE = "척추 자기공명영상진단(MRI) 급여기준"


class SpineMriTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = next(d for d in load_documents() if d.doc_id == DOC_ID)
        cls.chunks = chunk_document(cls.doc)
        cls.by = {c.article: c for c in cls.chunks}

    def test_document_entry(self):
        """문서 목록: 정부·기관 안내(notice), 고시 시행일 2024-01-01부터."""
        self.assertEqual((self.doc.layer, self.doc.issued_date, self.doc.effective_from),
                         ("notice", date(2023, 12, 29), date(2024, 1, 1)))
        self.assertTrue((ROOT / self.doc.file).exists())

    def test_items(self):
        """1.의 가.~라.와 2. 비급여가 한 조각씩. 가.~라. 안의 1)·가)·(1) 목록은 자르지 않는다."""
        self.assertEqual([c.article for c in self.chunks],
                         ["1. 가. 급여대상", "1. 나. 급여횟수", "1. 다. 산정특례", "1. 라. 산정기준", "2. 비급여"])

    def test_title_on_every_chunk(self):
        """'허리 MRI' 질문에 어느 조각이 걸려도 무슨 고시인지 보이게, 모든 조각이 고시 제목으로 시작한다."""
        for c in self.chunks:
            self.assertTrue(c.text.startswith(TITLE + "\n"), c.article)
        self.assertIn("고시 제2023-293호", self.chunks[0].text)  # 고시 번호·시행일 줄은 첫 조각에만
        self.assertNotIn("고시 제2023-293호", self.chunks[1].text)

    def test_key_sentences(self):
        """급여·비급여를 가르는 문장(퇴행성 질환 조건, 급여횟수 초과, 해당하지 않으면 비급여)."""
        self.assertIn("2) 퇴행성 질환은 명백한 신경학적 이상 증상 및 진료 결과 이상 소견이 있어 그 결과를 기록한 경우 인정",
                      self.by["1. 가. 급여대상"].text)
        self.assertIn("퇴행성 질환의 경우에는 급여횟수 초과 시 비급여함", self.by["1. 나. 급여횟수"].text)
        self.assertTrue(self.by["2. 비급여"].text.endswith("2. 상기 1.에 해당하지 않는 경우 비급여하되, 이때 담당 진료의가 충분히 설명하여야 함."))

    def test_filler_lines_dropped(self):
        """원문의 '- 아 래 -' 연결 줄은 조각에 넣지 않는다(원본 txt에는 그대로 있음)."""
        self.assertIn("- 아 래 -", (ROOT / self.doc.file).read_text(encoding="utf-8"))
        for c in self.chunks:
            self.assertNotIn("- 아 래 -", c.text)

    def test_date_filter(self):
        """2024-01-01 시행이라 지원하는 판의 진료일(2024년 이후)에는 모두 검색 대상이다."""
        c = self.chunks[0]
        self.assertFalse(chunk_passes(c, "KB_4G_2401", date(2023, 12, 31), LAYERS))
        self.assertTrue(chunk_passes(c, "KB_4G_2401", date(2024, 1, 1), LAYERS))
        self.assertTrue(chunk_passes(c, "KB_5G_2607", date(2026, 9, 10), LAYERS))

    def test_saved_in_chunks_file(self):
        """chunks.jsonl에 들어간 조각이 지금 코드로 만든 조각과 같다."""
        saved = [c for c in read_jsonl(CHUNKS, Chunk) if c.doc_id == DOC_ID]
        self.assertEqual(saved, self.chunks)


if __name__ == "__main__":
    unittest.main()
