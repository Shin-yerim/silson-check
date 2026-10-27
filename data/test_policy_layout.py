"""약관 PDF 읽기(data/policy_layout.py) 테스트. 팀 약관 3개를 '새로 들어온 판'으로 치고 다시 읽는다.

실행(저장소 맨 위에서): python -m unittest data.test_policy_layout
- PDF 3개를 읽고 조각까지 다시 만들어서 2분쯤 걸린다.
- 정답은 손으로 만든 data/raw/약관_검색범위.csv와 data/processed/policy_versions.json·chunks.jsonl이다.
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "data"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from chunk_policy import POLICY_DIR, chunk_doc  # noqa: E402
from policy_layout import csv_answer, detect_generation, page_offset, read_layout  # noqa: E402
from schemas import Chunk, read_jsonl  # noqa: E402

VERSIONS = ROOT / "data/processed/policy_versions.json"
CHUNKS = ROOT / "data/processed/chunks.jsonl"


class TeamPolicyLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.layouts = {p.name: read_layout(p) for p in sorted(POLICY_DIR.glob("*.pdf"))}
        cls.versions = {v["doc_id"]: v for v in json.loads(VERSIONS.read_text(encoding="utf-8"))}

    def test_three_team_pdfs(self):
        self.assertEqual(len(self.layouts), 3)
        for lay in self.layouts.values():
            self.assertEqual(lay.problems, [], lay.pdf.name)

    def test_same_as_hand_made_csv(self):
        """세대·쪽 차이·검색 포함 구간이 손으로 만든 약관_검색범위.csv와 같다."""
        for name, lay in self.layouts.items():
            gen, off, inc = csv_answer(name)
            self.assertEqual(lay.generation, gen, name)
            self.assertEqual(lay.page_offset, off, name)
            self.assertEqual(sorted((s, e) for s, e, _ in lay.ranges), inc, name)

    def test_cover_matches_version_list(self):
        """표지에서 읽은 doc_id·보종·판 이름·상품명이 판 목록과 같다."""
        for lay in self.layouts.values():
            v = self.versions[lay.doc_id]
            self.assertEqual((lay.product_code, lay.version_label, lay.generation, lay.product_name),
                             (v["product_code"], v["version_label"], v["generation"], v["product_name"]), lay.doc_id)
            searched = sorted({p for s, e, _ in lay.ranges for p in range(s, e + 1)})
            listed = sorted({p for r in v["search_pages"] for p in range(r["start"], r["end"] + 1)})
            self.assertEqual(searched, listed, lay.doc_id)

    def test_chunks_identical_to_saved(self):
        """읽은 정보로 만든 조각이 지금 chunks.jsonl의 그 판 조각과 칸 하나까지 같다."""
        saved = read_jsonl(CHUNKS, Chunk)
        for lay in self.layouts.values():
            got = [c.model_dump() for c in chunk_doc(lay.policy_doc())]
            want = [c.model_dump() for c in saved if c.doc_id == lay.doc_id]
            self.assertEqual(got, want, lay.doc_id)


class RuleTest(unittest.TestCase):
    """PDF 없이 판정 규칙만 본다."""

    def test_generation_from_special_titles(self):
        g5 = ["특별약관1(중증 비급여 실손의료비)【갱신계약】", "특별약관2(비중증 비급여 실손의료비) 【갱신계약】"]
        self.assertEqual(detect_generation(g5), 5)
        self.assertEqual(detect_generation(["비급여 실손의료비 【갱신계약】"]), 4)
        self.assertIsNone(detect_generation(["실손의료비 특별약관 (상해입원형)"]))  # 1~3세대 등
        self.assertIsNone(detect_generation(g5[:1]))  # 5세대 제목 하나만 있으면 판정하지 않음

    def test_page_offset_majority(self):
        printed = [None, None, 1, 2, 3, 4, 5, 117]  # 뒤표지 주소의 '117'은 소수라 무시된다
        self.assertEqual(page_offset(printed), (2, 5 / 6))
        self.assertEqual(page_offset([None, None]), (0, 0.0))


if __name__ == "__main__":
    unittest.main()
