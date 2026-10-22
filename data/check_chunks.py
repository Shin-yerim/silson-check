"""chunks.jsonl 점검 (완료 기준: 검색 대상 쪽이 빠짐없이 조각이 되고, 무작위 10쪽이 원문과 같음).

    python data/check_chunks.py                       약속 모양·쪽 빠짐·id 규칙을 본다
    python data/check_chunks.py --compare 10          무작위 10쪽을 원문(pdftotext)과 조각으로 나란히 써 둔다

--compare는 data/processed/compare_pages.md를 만든다. 사람이 열어 원문과 같은지 눈으로 대조한다.
"""

import argparse
import random
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

from chunk_policy import OUT_PATH, load_policy_docs  # noqa: E402
from schemas import Chunk, read_jsonl  # noqa: E402

ID_RE = re.compile(r"^(?P<doc>[A-Z0-9_]+)-p(?P<page>\d{3})-(?P<seq>\d{2})$")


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


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", default=str(OUT_PATH))
    ap.add_argument("--compare", type=int, default=0, help="무작위로 뽑아 대조할 쪽 수")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    chunks = read_jsonl(args.path, Chunk)
    print(f"read_jsonl: 조각 {len(chunks)}개를 약속 모양대로 읽었어요")
    problems = check(chunks)
    for p in problems:
        print("문제:", p)
    if args.compare:
        compare(chunks, args.compare, args.seed, ROOT / "data/processed/compare_pages.md")
    sys.exit(1 if problems else 0)
