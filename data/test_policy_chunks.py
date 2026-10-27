"""약관 조각(chunks.jsonl의 policy 층) 테스트. PDF를 다시 읽지 않고 저장된 조각만 본다.

실행(저장소 맨 위에서): python -m unittest data.test_policy_chunks
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, read_jsonl  # noqa: E402
from data.check_chunks import TITLE_ONLY  # noqa: E402

CHUNKS = ROOT / "data/processed/chunks.jsonl"
CLAIM = "보험금 지급절차·청구서류 안내"
KINDS = ["교통사고", "상해사고", "질병사고", "치아보험", "재물사고", "골프사고", "도난사고", "배상사고"]


class ClaimTitleTest(unittest.TestCase):
    """청구서류 안내의 '■ 상해사고' 같은 제목은 혼자 조각이 되지 않고 구비서류 표 조각 앞에 붙는다."""

    @classmethod
    def setUpClass(cls):
        cls.chunks = [c for c in read_jsonl(CHUNKS, Chunk) if c.layer == "policy"]

    def test_no_title_only_chunk(self):
        self.assertEqual([c.chunk_id for c in self.chunks if TITLE_ONLY.match(c.text)], [])

    def test_title_heads_its_table(self):
        """세 약관 모두 사고 종류마다 표 조각 하나가 '■ 사고 종류'로 시작하고, article이 그 사고 종류다."""
        for doc_id in ("KB_4G_2401", "KB_4G_2602", "KB_5G_2607"):
            heads = [c for c in self.chunks if c.doc_id == doc_id and c.section == CLAIM and c.text.startswith("■ ")
                     and c.chunk_type == "table"]
            self.assertEqual([c.article for c in heads], KINDS, doc_id)
            for c in heads:
                self.assertTrue(c.text.startswith(f"■ {c.article}\n구분 | 구비서류"), c.chunk_id)

    def test_title_not_left_at_end_of_previous_chunk(self):
        """예전에는 '■ 교통사고'·'■ 골프사고'가 앞 조각 꼬리에 붙어 있었다."""
        for c in self.chunks:
            self.assertFalse(c.text.rstrip().split("\n")[-1].startswith("■ ") and len(c.text.split("\n")[-1]) <= 12,
                             c.chunk_id)

    def test_following_tables_keep_kind(self):
        """다음 쪽으로 이어진 표 조각도 같은 사고 종류(5세대 상해사고 표는 p.40~41 세 조각)."""
        injury = [c.chunk_id for c in self.chunks if c.doc_id == "KB_5G_2607" and c.article == "상해사고"]
        self.assertEqual(injury, ["KB_5G_2607-p040-02", "KB_5G_2607-p041-01", "KB_5G_2607-p041-02"])
        tail = next(c for c in self.chunks if c.doc_id == "KB_5G_2607" and c.text.startswith("※ 보험금 청구에 대한"))
        self.assertIsNone(tail.article)  # 맨 끝 안내는 모든 사고에 걸리는 글이라 사고 종류를 붙이지 않는다


if __name__ == "__main__":
    unittest.main()
