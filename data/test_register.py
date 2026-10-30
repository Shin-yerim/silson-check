"""새 판 등록(data/register.py) 테스트. 26.02판을 목록에서 뺀 사본에 다시 등록해, 원래와 같아지는지 본다.

실행(저장소 맨 위에서): python -m unittest data.test_register
- 진짜 data/processed·data/raw는 건드리지 않고 임시 폴더의 사본에 쓴다.
- PDF 한 개를 읽고 조각을 두 번 만들어서 1분쯤 걸린다.
"""

import csv
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "data"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from chunk_policy import POLICY_DIR, RANGES_CSV, load_policy_docs  # noqa: E402
from policy_layout import read_layout  # noqa: E402
from register import Paths, RegisterError, _write_json, plan, register_policy, write  # noqa: E402
from schemas import Chunk, FetchedPolicy, read_jsonl, write_jsonl  # noqa: E402

PROCESSED = ROOT / "data/processed"
DOC_ID = "KB_4G_2602"
PDF = POLICY_DIR / "KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf"


def _fetched(file: str, layout, source: str = "auto", **kw) -> FetchedPolicy:
    """에이전트(agent/fetch.py)가 넘기는 모양 그대로의 가져온 약관 정보."""
    return FetchedPolicy(product_name=layout.product_name, version_label=layout.version_label, product_code=layout.product_code,
                         file=file, pages=146, source=source, fetched_at=datetime(2026, 10, 28, 14, 5), **kw)


def _csv_rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _without_2602(tmp: Path) -> Paths:
    """임시 폴더에 네 파일을 복사하고 26.02판을 뺀다. PDF 폴더는 비어 있다(등록이 복사해 넣는다)."""
    paths = Paths(chunks=tmp / "chunks.jsonl", documents=tmp / "documents.json", versions=tmp / "policy_versions.json",
                  ranges_csv=tmp / RANGES_CSV.name, policy_dir=tmp / "data/raw/약관", root=tmp)
    for p in (paths.documents, paths.versions):
        _write_json(p, [r for r in json.loads((PROCESSED / p.name).read_text(encoding="utf-8")) if r["doc_id"] != DOC_ID])
    write_jsonl(paths.chunks, [c for c in read_jsonl(PROCESSED / "chunks.jsonl", Chunk) if c.doc_id != DOC_ID])
    lines = RANGES_CSV.read_bytes().decode("utf-8-sig").splitlines(keepends=True)
    paths.ranges_csv.write_bytes("".join(l for l in lines if not l.startswith(PDF.name)).encode("utf-8"))
    return paths


class ReRegisterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.paths = _without_2602(Path(cls.tmp.name))
        cls.orig_doc = next(d for d in json.loads((PROCESSED / "documents.json").read_text(encoding="utf-8")) if d["doc_id"] == DOC_ID)
        cls.orig_ver = next(v for v in json.loads((PROCESSED / "policy_versions.json").read_text(encoding="utf-8")) if v["doc_id"] == DOC_ID)
        cls.orig_chunks = read_jsonl(PROCESSED / "chunks.jsonl", Chunk)
        cls.layout = read_layout(PDF)
        cls.meta = {"sale_from": cls.orig_ver["sale_from"], "sale_to": cls.orig_ver["sale_to"], "product_code": "25091"}
        # 에이전트가 넘기는 FetchedPolicy를 그대로 넘긴다(칸을 골라내거나 경로를 바꾸지 않고)
        cls.fetched = _fetched(str(PDF), cls.layout, sale_from=date.fromisoformat(cls.meta["sale_from"]),
                               sale_to=date.fromisoformat(cls.meta["sale_to"]))
        cls.doc_id = register_policy(cls.fetched, cls.paths, layout=cls.layout)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_returns_doc_id_and_copies_pdf(self):
        self.assertEqual(self.doc_id, DOC_ID)
        self.assertEqual((self.paths.policy_dir / PDF.name).read_bytes(), PDF.read_bytes())  # 이름은 이미 규칙대로라 그대로

    def test_chunks_back_to_original(self):
        got = read_jsonl(self.paths.chunks, Chunk)
        self.assertEqual(len(got), len(self.orig_chunks))
        for doc_id in {c.doc_id for c in self.orig_chunks}:
            self.assertEqual([c.model_dump() for c in got if c.doc_id == doc_id],
                             [c.model_dump() for c in self.orig_chunks if c.doc_id == doc_id], doc_id)

    def test_document_entry(self):
        """문서 목록 줄은 원래 줄에 자동 등록 메모만 더해진다."""
        doc = next(d for d in json.loads(self.paths.documents.read_text(encoding="utf-8")) if d["doc_id"] == DOC_ID)
        note = doc.pop("note")
        self.assertIn("출처: 자동 수집, 가져온 때 2026-10-28 14:05", note)
        self.assertEqual(doc, self.orig_doc)

    def test_version_entry_is_supported(self):
        """판 목록 줄은 메모만 원래와 다르고 supported=true다(10/27 팀 정리 ③: 금액은 규칙 줄이 들어온 뒤에만)."""
        ver = next(v for v in json.loads(self.paths.versions.read_text(encoding="utf-8")) if v["doc_id"] == DOC_ID)
        self.assertIn("자동 등록", ver.pop("note"))
        self.assertIs(ver["supported"], True)
        self.assertEqual(ver, {k: v for k, v in self.orig_ver.items() if k != "note"})

    def test_ranges_csv_rebuilds_same_doc(self):
        """덧붙인 csv 줄로 chunk_policy.py가 같은 판 정보를 읽는다(다시 돌려도 같은 조각)."""
        got = load_policy_docs(self.paths.ranges_csv)[DOC_ID]
        want = load_policy_docs(RANGES_CSV)[DOC_ID]
        self.assertEqual((got.generation, got.version_label, got.pdf.name, [r[:2] for r in got.ranges]),
                         (want.generation, want.version_label, want.pdf.name, [r[:2] for r in want.ranges]))
        mine = [r for r in _csv_rows(self.paths.ranges_csv) if r["약관 파일"] == PDF.name]
        orig = [r for r in _csv_rows(RANGES_CSV) if r["약관 파일"] == PDF.name and r["검색 포함"] == "포함"]
        cols = ["세대", "쪽 차이(PDF-인쇄)", "인쇄 시작쪽", "인쇄 끝쪽", "PDF 시작쪽", "PDF 끝쪽", "검색 포함"]
        self.assertEqual([[r[c] for c in cols] for r in mine], [[r[c] for c in cols] for r in orig])

    def test_second_time_needs_replace(self):
        with self.assertRaises(RegisterError) as e:
            register_policy({"file": str(PDF), **self.meta}, self.paths, layout=self.layout)
        self.assertTrue(any("이미 목록에 있어요" in p for p in e.exception.problems))

    def test_fetched_must_match_cover(self):
        reg = plan(PDF, {"version_label": "25.10"}, self.paths, layout=self.layout, replace=True)
        self.assertTrue(any("표지의 '26.02'와 달라요" in p for p in reg.problems))
        with self.assertRaises(RegisterError):
            write(reg, self.paths)
        reg = plan(PDF, {"insurer": "삼성화재"}, self.paths, layout=self.layout, replace=True)
        self.assertTrue(any("보험사 '삼성화재'는 지원하지 않아요" in p for p in reg.problems))
        reg = plan(PDF, {"pages": 140}, self.paths, layout=self.layout, replace=True)  # 다른 파일이 저장된 경우
        self.assertTrue(any("쪽수 140가 PDF 쪽수 146와 달라요" in p for p in reg.problems))
        reg = plan(PDF, {"sale_form": "2026-02-01"}, self.paths, layout=self.layout, replace=True)  # 칸 이름 오타
        self.assertTrue(any("모르는 메타데이터 칸" in p for p in reg.problems))
        with self.assertRaises(RegisterError) as e:
            register_policy({"source": "upload"}, self.paths)
        self.assertIn("저장 위치(file)", str(e.exception))

    def test_sale_to_checked(self):
        # 판매 끝 날짜가 비면 등록은 하되 알리고(판 이름으로만 고름), 시작보다 빠르면 등록하지 않는다(CONTRACT 4.1)
        reg = plan(PDF, {"sale_from": "2026-02-01"}, self.paths, layout=self.layout, replace=True)
        self.assertEqual(reg.problems, [])
        self.assertTrue(any("판매 끝 날짜(sale_to)를 못 읽었어요" in w for w in reg.warnings))
        self.assertIn("판매 끝 날짜(sale_to)를 못 읽었어요", reg.version.note)
        self.assertIsNone(reg.version.sale_to)
        reg = plan(PDF, {"sale_from": "2026-04-30", "sale_to": "2026-02-01"}, self.paths, layout=self.layout, replace=True)
        self.assertTrue(any("시작 날짜 2026-04-30보다 빨라요" in p for p in reg.problems))
        reg = plan(PDF, self.meta, self.paths, layout=self.layout, replace=True)
        self.assertEqual(reg.warnings, [])


class UploadTest(unittest.TestCase):
    """사용자가 아무 이름으로 올린 PDF도 규칙 이름으로 data/raw/약관/에 복사해 등록한다."""

    def test_upload_gets_rule_name(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            paths = _without_2602(tmp)
            up = tmp / "uploads" / "내 약관.pdf"
            up.parent.mkdir()
            shutil.copy(PDF, up)
            # FetchedPolicy.file은 저장소 기준 상대 경로다. 실행 위치와 상관없이 저장소 맨 위(paths.root)에서 찾는다
            doc_id = register_policy(_fetched("uploads/내 약관.pdf", read_layout(up), source="upload"), paths)
            self.assertEqual(doc_id, DOC_ID)
            saved = paths.policy_dir / "KB_실손의료비보장보험_4세대_20260201_25091_자동등록.pdf"
            self.assertEqual(saved.read_bytes(), PDF.read_bytes())
            doc = next(d for d in json.loads(paths.documents.read_text(encoding="utf-8")) if d["doc_id"] == DOC_ID)
            self.assertEqual(doc["file"], "data/raw/약관/" + saved.name)
            self.assertIn("출처: 사용자 업로드", doc["note"])
            self.assertIn(DOC_ID, load_policy_docs(paths.ranges_csv))  # 새 이름으로도 chunk_policy.py가 같은 판으로 읽는다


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
