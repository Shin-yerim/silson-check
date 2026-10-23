"""첫날 견본: 세 약관에서 체외충격파·도수(5세대는 근골격계 이학요법) 조항 조각 10개를 고른다.

    python data/make_sample.py      data/processed/chunks.jsonl → data/processed/sample_chunks.jsonl

조각 id는 청킹을 바꾸면 달라지므로, 문서·조항 표시로 고른다.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from schemas import Chunk, read_jsonl, write_jsonl  # noqa: E402

CHUNKS = ROOT / "data/processed/chunks.jsonl"
OUT = ROOT / "data/processed/sample_chunks.jsonl"

# (doc_id, section 앞부분, article 앞부분, chunk_type, 고른 이유)
PICKS = [
    ("KB_5G_2607", "특별약관1", "제2조(용어의 정의) 근골격계 이학요법치료", "table",
     "5세대 용어: 도수치료가 '근골격계 이학요법치료'에 들어감 + 체외충격파 정의"),
    ("KB_5G_2607", "특별약관1", "제3조(보장종목별 보상내용) (3) 3대비급여 ＜표1＞", "table",
     "5세대 중증 3대비급여 공제 max(3만, 30%)·350만 원·50회, 최초 10회 뒤 10회 단위"),
    ("KB_5G_2607", "특별약관1", "제3조(보장종목별 보상내용) (3) 3대비급여 ①~④", "text",
     "보상기간 예시, 같은 날 2종류(회) 이상이면 각 1회 (④ 1호)"),
    ("KB_5G_2607", "특별약관2", "제4조(보상하지 않는 사항) (2) 질병비급여 ③ 16~19호", "text",
     "5세대 비중증: 17호 근골격계 이학요법·18호 체외충격파 보상하지 않음 → 0원"),
    ("KB_4G_2602", "비급여", "제2조(용어의 정의) 도수치료", "table",
     "4세대 용어: 도수치료·체외충격파치료·증식치료 정의"),
    ("KB_4G_2602", "비급여", "제3조(보장종목별 보상내용) (3) 3대비급여 ＜표1＞", "table",
     "4세대 3대비급여 표(인쇄 78쪽): 84,000원 예시 질문의 근거"),
    ("KB_4G_2602", "비급여", "제3조(보장종목별 보상내용) (3) 3대비급여 ①~④", "text",
     "보상기간 예시(보상한 횟수로 셈), 같은 날 여러 치료는 각 1회"),
    ("KB_4G_2401", "비급여", "제2조(용어의 정의) 도수치료", "table",
     "24.01판 같은 정의. 판 필터가 없으면 26.02판과 섞이는지 볼 수 있음"),
    ("KB_4G_2401", "비급여", "제3조(보장종목별 보상내용) (3) 3대비급여 ＜표1＞", "table",
     "24.01판 3대비급여 표. 26.02판과 숫자가 같음"),
    ("KB_4G_2401", "비급여", "제3조(보장종목별 보상내용) (3) 3대비급여 ①~④", "text",
     "24.01판 예시. 날짜(2022년)만 26.02판과 다름"),
]


def pick(chunks: list[Chunk]) -> list[tuple[Chunk, str]]:
    out = []
    for doc_id, section, article, chunk_type, why in PICKS:
        found = [c for c in chunks if c.doc_id == doc_id and (c.section or "").startswith(section)
                 and (c.article or "").startswith(article) and c.chunk_type == chunk_type]
        if len(found) != 1:
            raise SystemExit(f"견본 조건에 맞는 조각이 {len(found)}개예요: {doc_id} / {article}")
        out.append((found[0], why))
    return out


if __name__ == "__main__":
    picked = pick(read_jsonl(CHUNKS, Chunk))
    write_jsonl(OUT, [c for c, _ in picked])
    read_jsonl(OUT, Chunk)  # 약속 모양대로 다시 읽히는지
    for c, why in picked:
        print(f"{c.chunk_id:22} PDF p.{c.page_pdf}{'-' + str(c.page_pdf_end) if c.page_pdf_end else ''}"
              f" (인쇄 {c.page_printed}) {c.chunk_type:5} {why}")
    print(f"→ {OUT} ({len(picked)}개)")
