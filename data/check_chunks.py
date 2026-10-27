"""chunks.jsonl 점검 (완료 기준: 검색 대상 쪽이 빠짐없이 조각이 되고, 무작위 10쪽이 원문과 같음).

    python data/check_chunks.py                       약속 모양·쪽 빠짐·id 규칙·제목만 있는 조각·문서 목록과의 일치·시행일 필터를 본다
    python data/check_chunks.py --compare 10          무작위 10쪽을 원문(pdftotext)과 조각으로 나란히 써 둔다
    python data/check_chunks.py --doc FSC_GEN5_QA_2605   한 문서의 조각을 PDF 쪽·인쇄 쪽과 함께 모두 써 둔다

--compare는 data/processed/compare_pages.md, --doc은 data/processed/{doc_id}_compare.md를 만든다.
사람이 PDF를 옆에 띄우고 원문과 같은지 눈으로 대조한다.
"""

import argparse
import random
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

from chunk_policy import OUT_PATH, load_policy_docs  # noqa: E402
from chunk_text import load_documents  # noqa: E402
from schemas import Chunk, chunk_passes, read_jsonl  # noqa: E402

ID_RE = re.compile(r"^(?P<doc>[A-Z0-9_]+)-p(?P<page>\d{3})-(?P<seq>\d{2})$")
TITLE_ONLY = re.compile(r"^■\s*\S{1,20}$")  # '■ 상해사고'만 있는 조각: 제목은 뒤따르는 표 조각에 붙어야 한다


def check(chunks: list[Chunk]) -> list[str]:
    problems = []
    docs = load_policy_docs()
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        problems.append("조각 id가 겹쳐요")
    for c in chunks:
        m = ID_RE.match(c.chunk_id)
        if not m or m["doc"] != c.doc_id or int(m["page"]) != c.page_pdf:
            problems.append(f"{c.chunk_id}: id가 {{doc_id}}-p{{쪽}}-{{순번}} 규칙과 달라요")
    for doc_id, d in docs.items():
        covered = set()
        for c in chunks:
            if c.doc_id == doc_id:
                covered.update(range(c.page_pdf, (c.page_pdf_end or c.page_pdf) + 1))
        want = {p for s, e, _ in d.ranges for p in range(s, e + 1)}
        missing = sorted(want - covered)
        outside = sorted(covered - want)
        if missing:
            problems.append(f"{doc_id}: 조각이 없는 검색 대상 쪽 {missing}")
        if outside:
            problems.append(f"{doc_id}: 검색 범위 밖 쪽의 조각 {outside}")
    for c in chunks:
        if TITLE_ONLY.match(c.text):
            problems.append(f"{c.chunk_id}: 제목만 있는 조각이에요({c.text!r})")
    problems += check_documents(chunks)
    return problems


def check_documents(chunks: list[Chunk]) -> list[str]:
    """문서 목록(documents.json)의 모든 문서에 조각이 있고, 층·적용 기간이 문서 목록과 같은지."""
    problems = []
    docs = {d.doc_id: d for d in load_documents()}
    for doc_id in docs:
        if not any(c.doc_id == doc_id for c in chunks):
            problems.append(f"{doc_id}: 조각이 하나도 없어요")
    for c in chunks:
        d = docs.get(c.doc_id)
        if d is None:
            problems.append(f"{c.chunk_id}: 문서 목록에 없는 문서예요")
        elif c.layer != d.layer or (c.effective_from, c.effective_to) != (d.effective_from, d.effective_to):
            problems.append(f"{c.chunk_id}: 층·적용 기간이 문서 목록과 달라요")
    # 시행일 필터: 7/1 시행 기준은 6/30 진료에는 빠지고 7/1 진료에는 들어와야 해요(CONTRACT.md 6장 예시)
    layers = ["policy", "fss_standard", "fss_case", "guideline", "notice"]
    for visit, want in ((date(2026, 6, 30), False), (date(2026, 7, 1), True)):
        got = any(chunk_passes(c, "KB_4G_2602", visit, layers) for c in chunks if c.doc_id == "FSS_ESWT_2607")
        if got != want:
            problems.append(f"진료일 {visit}에 금감원 체외충격파 기준이 {'빠져야' if not want else '들어와야'} 해요")
    return problems


def compare(chunks: list[Chunk], n: int, seed: int, out: Path):
    docs = load_policy_docs()
    pages = [(doc_id, p) for doc_id, d in docs.items() for s, e, _ in d.ranges for p in range(s, e + 1)]
    rnd = random.Random(seed)
    lines = [f"# 무작위 {n}쪽 원문 대조 (seed {seed})", "",
             "왼쪽 원문(pdftotext -layout)과 그 쪽에서 시작하거나 걸친 조각을 비교해, 빠진 문장·섞인 칸·틀린 항 번호를 적어요.", ""]
    for doc_id, p in sorted(rnd.sample(pages, n)):
        raw = subprocess.run(["pdftotext", "-f", str(p), "-l", str(p), "-layout", str(docs[doc_id].pdf), "-"],
                             capture_output=True, text=True).stdout
        lines += [f"## {doc_id} PDF p.{p}", "", "### 원문", "", "```text", raw.rstrip(), "```", "", "### 조각", ""]
        for c in chunks:
            if c.doc_id == doc_id and c.page_pdf <= p <= (c.page_pdf_end or c.page_pdf):
                lines += [f"**{c.chunk_id}** · {c.section} · {c.article} · {c.chunk_type}", "", "```text", c.text, "```", ""]
        lines += ["- [ ] 원문과 같음 / 문제: ", ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"→ {out}")


def compare_doc(chunks: list[Chunk], doc_id: str, out: Path):
    doc = next(d for d in load_documents() if d.doc_id == doc_id)
    mine = [c for c in chunks if c.doc_id == doc_id]
    lines = [f"# {doc.title} 원문 대조 ({doc_id}, 조각 {len(mine)}개)", "",
             f"PDF: `{doc.file}`. PDF 한 쪽에 원문 두 쪽이 좌우로 있으면 왼쪽이 앞(홀수) 인쇄 쪽이에요.",
             "조각마다 PDF의 같은 곳과 비교해, 빠진 문장·좌우가 섞인 곳·틀린 번호를 적어요.", ""]
    for c in mine:
        pdf_pages = f"{c.page_pdf}" + (f"~{c.page_pdf_end}" if c.page_pdf_end else "")
        lines += [f"## {c.article} · PDF {pdf_pages}쪽 · 인쇄 {c.page_printed}쪽", "",
                  f"`{c.chunk_id}` · {c.section} · {c.chunk_type} · 적용 {c.effective_from}", "",
                  "```text", c.text, "```", "", "- [ ] 원문과 같음 / 문제:", ""]
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"→ {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default=str(OUT_PATH))
    ap.add_argument("--compare", type=int, default=0, help="무작위로 뽑아 대조할 쪽 수")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--doc", help="이 문서의 조각을 모두 대조표로 써 둔다. 예: FSC_GEN5_QA_2605")
    args = ap.parse_args()
    chunks = read_jsonl(args.path, Chunk)
    n_policy = sum(c.layer == "policy" for c in chunks)
    print(f"read_jsonl: 조각 {len(chunks)}개(약관 {n_policy} + 외부기준·분쟁사례 {len(chunks) - n_policy})를 약속 모양대로 읽었어요")
    problems = check(chunks)
    for p in problems:
        print("문제:", p)
    if args.compare:
        compare(chunks, args.compare, args.seed, ROOT / "data/processed/compare_pages.md")
    if args.doc:
        compare_doc(chunks, args.doc, ROOT / f"data/processed/{args.doc}_compare.md")
    sys.exit(1 if problems else 0)
