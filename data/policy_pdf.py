"""약관 PDF 한 쪽을 읽는 순서대로 '줄'과 '표'로 바꾼다.

KB 약관은 A4 가로에 쪽마다 1단·2단이 섞여 있어, 그냥 추출하면 좌우 칸 문장이 섞인다.
그래서 쪽마다 가운데 빈 세로 띠(단 사이)를 찾아 칸을 나누고, 왼쪽 칸 → 오른쪽 칸 순서로 읽는다.

    python data/policy_pdf.py data/raw/약관/KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf 79
           한 쪽을 읽은 결과를 출력한다(눈으로 대조용)
"""

import re
import sys
from dataclasses import dataclass, field

import pdfplumber

FOOTER_TOP = 515        # 이 아래(y)는 바닥글: 인쇄 쪽 번호와 상품명
SIDE_TAB_X0 = 750       # 이 오른쪽(x)은 세로 색인 글자(별표·약관·특약…)
GUTTER_SEARCH = (300, 540)  # 단 사이 빈 띠를 찾는 x 범위
GUTTER_MIN_WIDTH = 8    # 이만큼 비어 있어야 2단으로 본다
LINE_TOL = 3            # 같은 줄로 묶는 y 차이
CELL_GAP = 12           # 한 줄 안 단어 사이가 이보다 넓으면 다른 칸이다(본문 2~4pt, 용어풀이 상자의 이름과 내용 사이 약 20pt)
BROKEN_PARA_MARK = ""  # 깨진 항 번호(①②③…). 조항 안에서 순서대로 다시 붙인다


@dataclass
class Line:
    text: str
    page: int
    top: float
    x0: float


@dataclass
class Table:
    rows: list[list[str]]   # 칸이 둘 이상인 줄만 '|'로 나눠 보여 준다
    page: int
    top: float


@dataclass
class Page:
    page: int
    printed: str | None                     # 바닥글의 인쇄 쪽 번호
    columns: int                            # 1 또는 2
    blocks: list[Line | Table] = field(default_factory=list)


def _group_lines(words: list[dict], page: int) -> list[Line]:
    """단어를 y로 묶어 줄로 만든다. 한 줄 안에서는 x 순서."""
    words = sorted(words, key=lambda w: (round(w["top"]), w["x0"]))
    lines: list[list[dict]] = []
    for w in words:
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= LINE_TOL:
            lines[-1].append(w)
        else:
            lines.append([w])
    out = []
    for ws in lines:
        ws.sort(key=lambda w: w["x0"])
        text = ws[0]["text"]
        for a, b in zip(ws, ws[1:]):
            # '용 어 풀 이 | 부활', '∙ 보험가입금액 제한 | 피보험자가…'처럼 상자 안 두 칸을 ' | '로 나눈다
            text += (" | " if b["x0"] - a["x1"] > CELL_GAP else " ") + b["text"]
        out.append(Line(text, page, ws[0]["top"], ws[0]["x0"]))
    return out


def find_gutter(words: list[dict]) -> float | None:
    """2단이면 단 사이 x를, 1단이면 None을 돌려준다. 가장 넓은 빈 세로 띠를 찾는다."""
    lo, hi = GUTTER_SEARCH
    filled = bytearray(hi - lo)
    for w in words:
        a, b = max(int(w["x0"]), lo), min(int(w["x1"]) + 1, hi)
        for x in range(a, b):
            filled[x - lo] = 1
    best, start = (0, None), None
    for i, v in enumerate(list(filled) + [1]):
        if not v and start is None:
            start = i
        elif v and start is not None:
            if i - start > best[0]:
                best = (i - start, lo + (start + i) / 2)
            start = None
    return best[1] if best[0] >= GUTTER_MIN_WIDTH else None


def _header_boxes(page_obj) -> list[tuple[float, float, float]]:
    """색칠한 머리줄 상자가 둘 이상 붙어 있는 줄(용 어 풀 이 | 정 의 등)의 (x0, x1, top)."""
    boxes = sorted((r for r in page_obj.rects if 8 < r["height"] < 25 and r["width"] > 30), key=lambda r: (round(r["top"]), r["x0"]))
    out, row = [], []
    for r in boxes + [None]:
        if r is not None and row and abs(row[-1]["top"] - r["top"]) < 2 and abs(row[-1]["x1"] - r["x0"]) < 2:
            row.append(r)
            continue
        if len(row) >= 2:
            out.append((row[0]["x0"], row[-1]["x1"], row[0]["top"]))
        row = [r] if r is not None else []
    return out


def _tables_in(page_obj, x_range: tuple[float, float]) -> list:
    """칸 범위 안에 있는 표 후보. 진짜 표인지는 칸을 채운 뒤 _is_real_table로 가린다.

    용어 정의 표는 가로줄만 있고 바깥 세로 테두리가 없어서 pdfplumber가 표로 못 잡는다(5세대 p.94).
    머리줄 상자 아래 영역만 잘라, 상자 양 끝을 세로선으로 넣어 다시 찾는다.
    """
    inside = lambda t: t.bbox[0] >= x_range[0] - 2 and t.bbox[2] <= x_range[1] + 2
    found = [t for t in page_obj.find_tables() if inside(t)]
    verticals = [ln for ln in page_obj.lines if abs(ln["x0"] - ln["x1"]) < 1.5]
    for x0, x1, top in _header_boxes(page_obj):
        if not (x_range[0] - 2 <= x0 and x1 <= x_range[1] + 2):
            continue
        # 표 안쪽 세로선이 내려간 데까지만 바깥 테두리를 그린다(무한히 그리면 아래 다른 표·본문까지 엮인다)
        inner = [ln for ln in verticals if x0 < ln["x0"] < x1 and abs(ln["top"] - top) < 30]
        if not inner:
            continue
        bottom = max(ln["bottom"] for ln in inner)
        edge = lambda x: {"object_type": "line", "x0": x, "x1": x, "top": top, "bottom": bottom,
                          "width": 0, "height": bottom - top}
        settings = {"explicit_vertical_lines": [edge(x0), edge(x1)]}
        extra = [t for t in page_obj.find_tables(table_settings=settings)
                 if abs(t.bbox[1] - top) < 3 and abs(t.bbox[0] - x0) < 3]
        if extra:
            t = extra[0]
            found = [f for f in found if not _overlaps(f.bbox, t.bbox)] + [t]
    return found


def _overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _is_real_table(rows: list[list[str]]) -> bool:
    """글이 든 칸이 둘 이상인 줄이 두 줄 이상이면 표다.

    KB 약관은 문단·예시·용어풀이를 테두리 상자로 감싸서, 상자만 보고 표로 치면 본문이 표 조각으로 빠진다.
    """
    return sum(len(r) >= 2 for r in rows) >= 2


def _contains_other(c, cells) -> bool:
    """다른 칸을 품은 바깥 상자인지(표 전체를 감싼 테두리 등)."""
    return any(o is not c and o[0] >= c[0] - 1 and o[1] >= c[1] - 1 and o[2] <= c[2] + 1 and o[3] <= c[3] + 1
               and (o[2] - o[0]) * (o[3] - o[1]) < (c[2] - c[0]) * (c[3] - c[1]) for o in cells)


def _table_rows(t, words: list[dict], page: int, join) -> list[list[str]]:
    """표의 칸마다 가운데가 그 칸에 드는 단어를 모아 글자를 만든다.

    pdfplumber의 extract()는 여러 줄 칸의 끝 글자를 빠뜨리는 경우가 있어(4세대 p.79 '치료재료대 포함)'),
    단어 위치로 직접 모은다. 다른 칸을 품은 바깥 상자는 건너뛴다.
    """
    cells = [c for c in t.cells if not _contains_other(c, t.cells)]
    tops = sorted({round(c[1]) for c in cells})
    rows: dict[float, list] = {top: [] for top in tops}
    for c in cells:
        # 여러 줄에 걸친 합친 칸(진단금, 대인, '3대 비급여' 묶음)은 걸친 줄마다 넣는다. 첫 줄에만 붙으면
        # 아래 줄 조각을 따로 읽을 때 어느 묶음인지 알 수 없다.
        for top in tops:
            if round(c[1]) <= top < c[3] - 1:
                rows[top].append(c)
    rightmost = max(c[2] for c in cells) if cells else 0
    text_of: dict[tuple, str] = {}
    out = []
    for top in tops:
        texts = []
        for c in sorted(rows[top], key=lambda c: c[0]):
            if c not in text_of:
                right = c[2] + (8 if c[2] >= rightmost - 1 else 0)  # 맨 오른쪽 칸만 테두리 넘는 글자를 받는다
                ws = [w for w in words if c[0] <= (w["x0"] + w["x1"]) / 2 <= right and c[1] <= (w["top"] + w["bottom"]) / 2 <= c[3]]
                lines = [ln.text for ln in _group_lines(ws, page)]
                spans = sum(1 for tp in tops if round(c[1]) <= tp < c[3] - 1) > 1
                # 합친 칸의 글은 좁은 칸에 세로로 끊겨 있어('「근 / 골격계이학 / 요법치료·') 띄어쓰기 없이 잇는다
                text_of[c] = ("".join(lines) if spans else join(lines)) if lines else ""
            if text_of[c]:
                texts.append(text_of[c])
        if texts:
            out.append(texts)
    return out


def read_page(pdf, page_no: int, join=None) -> Page:
    """PDF 한 쪽(1부터)을 읽는다. join은 여러 줄 칸을 이을 함수(기본: 공백으로 잇기)."""
    join = join or (lambda ls: " ".join(ls))
    pg = pdf.pages[page_no - 1]
    words = pg.extract_words(keep_blank_chars=False, use_text_flow=False)
    footer = [w for w in words if w["top"] >= FOOTER_TOP]
    printed = next((w["text"] for w in footer if re.fullmatch(r"\d{1,3}", w["text"])), None)
    body = [w for w in words if w["top"] < FOOTER_TOP and w["x0"] < SIDE_TAB_X0]

    gutter = find_gutter(body)
    cols = [(0, gutter), (gutter, SIDE_TAB_X0)] if gutter else [(0, SIDE_TAB_X0)]
    result = Page(page_no, printed, len(cols))
    for x_lo, x_hi in cols:
        col_words = [w for w in body if x_lo <= w["x0"] < x_hi]
        # 표 오른쪽 테두리를 살짝 넘는 글자(4세대 p.79 주)의 '10회')가 있어 가운데 점으로 판단한다
        in_table = lambda w, t: (t.bbox[0] <= (w["x0"] + w["x1"]) / 2 <= t.bbox[2] + 8
                                 and t.bbox[1] <= (w["top"] + w["bottom"]) / 2 <= t.bbox[3])
        tables = []
        # 바닥글 위 가로줄이 표 아래쪽 테두리로 잡혀 본문이 표 칸에 들어가지 않게 바닥글을 잘라 낸다
        for t in _tables_in(pg.crop((0, 0, pg.width, FOOTER_TOP)), (x_lo, x_hi)):
            rows = _table_rows(t, [w for w in col_words if in_table(w, t)], page_no, join)
            if _is_real_table(rows):
                tables.append((t, rows))
        free = [w for w in col_words if not any(in_table(w, t) for t, _ in tables)]
        blocks: list[Line | Table] = _group_lines(free, page_no)
        for t, rows in tables:
            blocks.append(Table(rows, page_no, t.bbox[1]))
        blocks.sort(key=lambda b: b.top)
        result.blocks.extend(blocks)
    return result


if __name__ == "__main__":
    path, pages = sys.argv[1], [int(p) for p in sys.argv[2:]]
    with pdfplumber.open(path) as pdf:
        for p in pages:
            page = read_page(pdf, p)
            print(f"=== PDF p.{p} (인쇄 {page.printed}, {page.columns}단)")
            for b in page.blocks:
                if isinstance(b, Table):
                    print("  [표]")
                    for r in b.rows:
                        print("    " + " | ".join(r))
                else:
                    print("  " + b.text)
