"""새 판 등록(data/register_policy.py) 테스트. 26.02판을 목록에서 뺀 사본에 다시 등록해, 원래와 같아지는지 본다.

실행(저장소 맨 위에서): python -m unittest data.test_register_policy
- 진짜 data/processed·약관_검색범위.csv는 건드리지 않고 임시 폴더의 사본에 쓴다.
- PDF 한 개를 읽고 조각을 만들어서 40초쯤 걸린다.
"""

import csv
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "data"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from chunk_policy import POLICY_DIR, RANGES_CSV, load_policy_docs  # noqa: E402
from policy_layout import read_layout  # noqa: E402
from register_policy import Paths, _write_json, plan, write  # noqa: E402
from schemas import Chunk, read_jsonl, write_jsonl  # noqa: E402

PROCESSED = ROOT / "data/processed"
DOC_ID = "KB_4G_2602"
PDF = POLICY_DIR / "KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf"


def _csv_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class ReRegisterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = Path(cls.tmp.name)
        for name in ("chunks.jsonl", "documents.json", "policy_versions.json"):
            shutil.copy(PROCESSED / name, t / name)
        shutil.copy(RANGES_CSV, t / RANGES_CSV.name)
        cls.paths = Paths(chunks=t / "chunks.jsonl", documents=t / "documents.json", versions=t / "policy_versions.json",
                          ranges_csv=t / RANGES_CSV.name, root=ROOT)
        cls.orig_doc = next(d for d in json.loads((PROCESSED / "documents.json").read_text(encoding="utf-8")) if d["doc_id"] == DOC_ID)
        cls.orig_ver = next(v for v in json.loads((PROCESSED / "policy_versions.json").read_text(encoding="utf-8")) if v["doc_id"] == DOC_ID)
        cls.orig_chunks = read_jsonl(PROCESSED / "chunks.jsonl", Chunk)

        # 26.02판이 아직 없다고 치고 네 파일에서 뺀다
        for p in (cls.paths.documents, cls.paths.versions):
            _write_json(p, [r for r in json.loads(p.read_text(encoding="utf-8")) if r["doc_id"] != DOC_ID])
        write_jsonl(cls.paths.chunks, [c for c in cls.orig_chunks if c.doc_id != DOC_ID])
        lines = cls.paths.ranges_csv.read_bytes().decode("utf-8-sig").splitlines(keepends=True)
        cls.paths.ranges_csv.write_bytes("".join(l for l in lines if not l.startswith(PDF.name)).encode("utf-8"))

        cls.layout = read_layout(PDF)
        cls.meta = {"sale_from": cls.orig_ver["sale_from"], "sale_to": cls.orig_ver["sale_to"], "product_code": "25091"}
        cls.reg = plan(PDF, cls.meta, cls.paths, layout=cls.layout)
        write(cls.reg, cls.paths)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_problems(self):
        self.assertEqual(self.reg.problems, [])
        self.assertTrue(self.reg.written)

    def test_chunks_back_to_original(self):
        got = read_jsonl(self.paths.chunks, Chunk)
        self.assertEqual(len(got), len(self.orig_chunks))
        for doc_id in {c.doc_id for c in self.orig_chunks}:
            self.assertEqual([c.model_dump() for c in got if c.doc_id == doc_id],
                             [c.model_dump() for c in self.orig_chunks if c.doc_id == doc_id], doc_id)

    def test_document_entry(self):
        """문서 목록 줄은 원래 줄에 자동 등록 메모만 더해진다."""
        doc = next(d for d in json.loads(self.paths.documents.read_text(encoding="utf-8")) if d["doc_id"] == DOC_ID)
        self.assertIn("자동 등록", doc.pop("note"))
        self.assertEqual(doc, self.orig_doc)

    def test_version_entry_is_unsupported(self):
        """판 목록 줄은 supported=false와 메모만 원래와 다르다(규칙표 대조 전에는 금액을 계산하지 않음)."""
        ver = next(v for v in json.loads(self.paths.versions.read_text(encoding="utf-8")) if v["doc_id"] == DOC_ID)
        self.assertIs(ver.pop("supported"), False)
        self.assertIn("자동 등록", ver.pop("note"))
        want = {k: v for k, v in self.orig_ver.items() if k not in ("supported", "note")}
        self.assertEqual(ver, want)

    def test_ranges_csv_rebuilds_same_doc(self):
        """덧붙인 csv 줄로 chunk_policy.py가 같은 판 정보를 읽는다(다시 돌려도 같은 조각)."""
        got = load_policy_docs(self.paths.ranges_csv)[DOC_ID]
        want = load_policy_docs(RANGES_CSV)[DOC_ID]
        self.assertEqual((got.generation, got.version_label, got.pdf, [r[:2] for r in got.ranges]),
                         (want.generation, want.version_label, want.pdf, [r[:2] for r in want.ranges]))
        mine = [r for r in _csv_rows(self.paths.ranges_csv) if r["약관 파일"] == PDF.name]
        orig = [r for r in _csv_rows(RANGES_CSV) if r["약관 파일"] == PDF.name and r["검색 포함"] == "포함"]
        cols = ["세대", "쪽 차이(PDF-인쇄)", "인쇄 시작쪽", "인쇄 끝쪽", "PDF 시작쪽", "PDF 끝쪽", "검색 포함"]
        self.assertEqual([[r[c] for c in cols] for r in mine], [[r[c] for c in cols] for r in orig])

    def test_second_time_needs_replace(self):
        reg = plan(PDF, self.meta, self.paths, layout=self.layout)
        self.assertTrue(any("이미 목록에 있어요" in p for p in reg.problems))
        with self.assertRaises(ValueError):
            write(reg, self.paths)

    def test_meta_must_match_cover(self):
        reg = plan(PDF, {"version_label": "25.10"}, self.paths, layout=self.layout, replace=True)
        self.assertTrue(any("표지의 '26.02'와 달라요" in p for p in reg.problems))
        reg = plan(PDF, {"sale_form": "2026-02-01"}, self.paths, layout=self.layout, replace=True)  # 칸 이름 오타
        self.assertTrue(any("모르는 메타데이터 칸" in p for p in reg.problems))


class FileFormatTest(unittest.TestCase):
    def test_json_rewrite_keeps_bytes(self):
        """목록 파일을 그대로 다시 쓰면 바이트까지 같다(줄 끝 CRLF/LF, 마지막 줄바꿈 유지)."""
        with tempfile.TemporaryDirectory() as t:
            for name in ("documents.json", "policy_versions.json"):
                p = Path(t) / name
                shutil.copy(PROCESSED / name, p)
                before = p.read_bytes()
                _write_json(p, json.loads(before.decode("utf-8")))
                self.assertEqual(p.read_bytes(), before, name)


if __name__ == "__main__":
    unittest.main()
