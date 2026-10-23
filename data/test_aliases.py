"""별칭 사전 테스트. 검색 패키지 없이 돈다(검색 효과는 python data/check_aliases.py로 따로 잰다).

실행(저장소 맨 위에서): python -m unittest data.test_aliases
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, load_aliases, read_jsonl  # noqa: E402
from data.check_aliases import ALIASES, CHUNKS, check_terms  # noqa: E402


class AliasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load_aliases(ALIASES)  # 약속 모양(AliasRow)과 다르면 여기서 줄 번호와 함께 막힘

    def test_terms_exist_in_chunks(self):
        """넓힐 약관 용어가 조각에 실제로 있어야 넓힌 보람이 있다(세대가 정해진 줄은 그 세대 약관에)."""
        self.assertEqual(check_terms(self.rows, read_jsonl(CHUNKS, Chunk)), [])

    def test_one_row_per_term_and_generation(self):
        keys = [(r.term, r.generation) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)), "같은 말·같은 세대 줄이 두 번 있어요. 한 줄로 합쳐 주세요")

    def test_gen5_names(self):
        """5세대 약관 이름: 도수·증식은 '근골격계 이학요법치료'로 넓어지고, 4세대에는 붙지 않는다."""
        def expand(term, gen):
            return [t for r in self.rows if r.term == term and r.generation in (None, gen) for t in r.expand_to]
        self.assertIn("근골격계 이학요법치료", expand("도수", 5))
        self.assertIn("근골격계 이학요법치료", expand("증식", 5))
        self.assertNotIn("근골격계 이학요법치료", expand("도수", 4))
        self.assertIn("도수치료", expand("도수", 4))


if __name__ == "__main__":
    unittest.main()
