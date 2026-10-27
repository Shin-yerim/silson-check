"""약관 PDF 3개를 조항 단위로 잘라 data/processed/chunks.jsonl(Chunk)을 만든다.

    python data/chunk_policy.py                      세 약관 전체 → data/processed/chunks.jsonl
    python data/chunk_policy.py --doc KB_5G_2607     한 약관만 (다른 문서의 조각은 그대로 둠)

- 원본은 팀 드라이브 구조 그대로인 data/raw/ 한 벌만 쓴다(CONTRACT 1장): PDF는 data/raw/약관/, 검색 대상 쪽은
  data/raw/약관_검색범위.csv의 '포함' 구간만 쓴다.
- 쪽마다 1단·2단을 판단해 왼쪽 칸 → 오른쪽 칸 순서로 읽는다(policy_pdf.py).
- `제N조(…)`가 나오면 새 조각을 시작하고, 긴 조항은 항(①②…) 경계에서 나눈다.
- 깨진 항 번호(U+F000)는 조항 안에서, 그리고 '(1) 상해비급여' 같은 보장종목 소제목마다 처음부터 ①②③으로 다시 붙인다.
- 공제금액·보장한도 같은 표는 따로 떼어 chunk_type=table로 둔다.
- 청구서류 안내의 '■ 상해사고' 같은 사고 종류 제목은 혼자 조각이 되지 않고, 뒤따르는 구비서류 표 첫 조각 앞에 붙는다.
  그 제목 아래 표 조각(다음 쪽으로 이어진 것 포함)의 article은 사고 종류(상해사고)다.
- 약관 조각은 generation·version_label을 채우고 시행일은 비운다(판으로 거름).
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
from kiwipiepy import Kiwi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

from policy_pdf import BROKEN_PARA_MARK, Line, Table, read_page  # noqa: E402
from schemas import Chunk, read_jsonl, write_jsonl  # noqa: E402

RANGES_CSV = ROOT / "data/raw/약관_검색범위.csv"
POLICY_DIR = ROOT / "data/raw/약관"
OUT_PATH = ROOT / "data/processed/chunks.jsonl"

MAX_CHARS = 1200        # 이보다 긴 조항은 항 경계에서 나눈다
PREAMBLE_CHARS = 900    # 조항 밖 글(청구 안내 등)은 이 길이 안팎으로 묶는다
PARA_NUMS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

# 문단이 새로 시작하는 줄
PARA_START = re.compile(
    r"^(" + BROKEN_PARA_MARK + r"|[①-⑳]|\(\d+\)\s*\S|\d+\.\s|[가-하]\.\s|주\)|※|[-•∙▶■□○◎]|【|[＜<]표\d|예\s?시|부\s?가\s?설\s?명)"
)
# 조항 제목은 그 줄에 제목만 있을 때만 인정한다. 본문 줄 첫머리의 참조('제4조([별표3]…')를 제목으로 읽지 않게
ARTICLE = re.compile(r"^제\s?(\d+)조(의\d+)?\s*\(((?:[^()\[\]]|\([^()\[\]]*\)){1,60})\)$")
# ↑ 제목 안 괄호 한 겹까지 허용: '제27조(보험료의 납입이 연체되는 경우 납입최고(독촉)와 계약의 해지)'
HO = re.compile(r"^(\d+)\.\s")                                       # 1. 2. … 호
SUBHEAD = re.compile(r"^\((\d+)\)\s*([0-9가-힣A-Za-z· ]{2,20})$")  # (3) 3대비급여
CHAPTER = re.compile(r"^제\s?\d+\s?[관장]\s")                        # 제 2관 회사가 보상하는 사항
# 테두리 상자의 이름표. 이름표 줄('용 어 풀 이 | 부활')은 혼자 한 문단이고, 그 아래 설명은 다음 문단이다
BOX_LABEL = re.compile(r"^(용\s?어\s?풀\s?이|부\s?가\s?설\s?명|관\s?련\s?법\s?규|유\s?의\s?사\s?항|예\s?시)(?=\s|$)")
TERM_LINE = re.compile(r"^∙\s?\S.{0,18}$")                         # '∙ 보험나이 계산'처럼 용어만 있는 줄
TABLE_TITLE = re.compile(r"^[＜<]표\d+[＞>]")
HEADER_ROW = re.compile(r"^(구\s?분|용\s?어\s?풀\s?이|항\s?목)\s*\|")
# 약관·특약 제목줄 → 조각의 section 이름
SECTION_HEADS = [
    (re.compile(r"기본형 실손의료보험\(급여 실손의료비\)\s*【갱신계약】"), "보통약관(기본형 급여 실손의료비)"),
    (re.compile(r"특별약관1\(중증 비급여 실손의료비\)\s*【갱신계약】"), "특별약관1(중증 비급여 실손의료비)"),
    (re.compile(r"특별약관2\(비중증 비급여 실손의료비\)\s*【갱신계약】"), "특별약관2(비중증 비급여 실손의료비)"),
    (re.compile(r"^비급여 실손의료비\s*【갱신계약】"), "비급여 실손의료비 특별약관"),
]
CLAIM_HEAD = re.compile(r"^■\s*([가-힣]{2,10})$")                   # 청구서류 안내의 사고 종류 제목: ■ 상해사고
DROP_LINES = re.compile(r"^(\(【갱신계약】은 자동갱신으로 운영합니다\)|보통약관|특별약관|제\d장 .*특별약관)$")


# ---------------------------------------------------------------------------
# 줄 잇기: 한국어 약관은 줄 끝에서 낱말 중간이 끊기기도 해서(예: '드는 비' / '용(공여…'),
# 줄 사이에 띄어쓰기를 넣을지 Kiwi의 띄어쓰기 교정으로 이음매만 판단한다.
# ---------------------------------------------------------------------------

_kiwi = None
_space_cache: dict[tuple[str, str], bool] = {}
WORD_END = set("고며")  # 넓히면 "합의 하지"·"의 료급여법"처럼 낱말 안을 띄운다
PARTICLE_START = set("은는이가을를의에와과도로만서며고")


def _needs_space(a: str, b: str) -> bool:
    global _kiwi
    if not a or not b:
        return False
    if a[-1] in ".,;:" or b[0] in "「｢(\"'" and a[-1] not in "(「｢":
        return True
    if a[-1] in "·「｢(‘“" or b[0] in "·」｣)’”":
        return False
    ta, tb = a.split()[-1], b.split()[0]
    if ta in ("및", "또는"):
        return True
    key = (ta, tb)
    if key not in _space_cache:
        _kiwi = _kiwi or Kiwi()
        spaced = _kiwi.space(ta + tb)
        n, i = len(ta.replace(" ", "")), 0
        for i, ch in enumerate(spaced):  # ta의 글자 수만큼 지난 자리에 공백이 있는지 본다
            if ch != " ":
                n -= 1
                if n == 0:
                    break
        space = i + 1 < len(spaced) and spaced[i + 1] == " "
        # Kiwi가 붙여 쓴 경우라도, 앞 낱말이 연결어미(-고·-며)로 끝나고 뒤가 조사로 시작하지 않으면 띄운다('돕고 건(힘줄)')
        if not space and len(ta) >= 2 and ta[-1] in WORD_END and tb[0] not in PARTICLE_START:
            space = True
        _space_cache[key] = space
    return _space_cache[key]


def join_lines(lines: list[str]) -> str:
    out = ""
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        out = ln if not out else out + (" " if _needs_space(out, ln) else "") + ln
    return out


# ---------------------------------------------------------------------------
# 검색 범위와 문서 정보
# ---------------------------------------------------------------------------

@dataclass
class PolicyDoc:
    doc_id: str
    generation: int
    version_label: str
    pdf: Path
    ranges: list[tuple[int, int, str]] = field(default_factory=list)  # (PDF 시작, 끝, 구간 이름)


def doc_id_from_filename(name: str) -> tuple[str, int, str]:
    """KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf → (KB_4G_2602, 4, '26.02')"""
    m = re.search(r"_(\d)세대_(\d{2})(\d{2})(\d{2})\d{2}_", name)
    if not m:
        raise ValueError(f"파일 이름에서 세대·판을 못 읽었어요: {name}")
    gen, yy, mm = int(m.group(1)), m.group(3), m.group(4)
    return f"KB_{gen}G_{yy}{mm}", gen, f"{yy}.{mm}"


def load_policy_docs(path: Path = RANGES_CSV) -> dict[str, PolicyDoc]:
    docs: dict[str, PolicyDoc] = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            if row["검색 포함"].strip() != "포함":
                continue
            doc_id, gen, label = doc_id_from_filename(row["약관 파일"])
            d = docs.setdefault(doc_id, PolicyDoc(doc_id, gen, label, POLICY_DIR / row["약관 파일"].strip()))
            d.ranges.append((int(row["PDF 시작쪽"]), int(row["PDF 끝쪽"]), row["구간"].strip()))
    for d in docs.values():
        d.ranges.sort()
    return docs


def merged_ranges(ranges: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """이어진 구간(특별약관1 80–92와 특별약관2 93–105)은 하나로 읽는다. 조항이 쪽 경계를 넘을 수 있어서."""
    out: list[list] = []
    for s, e, name in ranges:
        if out and s == out[-1][1] + 1:
            out[-1][1] = e
        else:
            out.append([s, e, name])
    return [tuple(r) for r in out]


def initial_section(range_name: str) -> str | None:
    if range_name.startswith("보험금 지급절차"):
        return "보험금 지급절차·청구서류 안내"
    if range_name.startswith("보통약관"):
        return "보통약관(기본형 급여 실손의료비)"
    if range_name.startswith("특별약관1"):
        return "특별약관1(중증 비급여 실손의료비)"
    if range_name.startswith("특별약관"):
        return "비급여 실손의료비 특별약관"
    return None


# ---------------------------------------------------------------------------
# 조각 만들기
# ---------------------------------------------------------------------------

@dataclass
class Para:
    text: str
    page: int
    para_no: str | None = None  # 이 문단이 시작하는 항 번호(①…)
    in_para: str | None = None  # 이 문단이 속한 항 번호
    ho: int | None = None       # 이 문단이 시작하는 호 번호(1. 2. …)
    head: bool = False          # 조항·소제목 머리글(이것만 있으면 조각으로 내지 않음)


@dataclass
class Builder:
    doc: PolicyDoc
    printed: dict[int, str]
    chunks: list[Chunk] = field(default_factory=list)
    seq: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    section: str | None = None
    article: str | None = None       # 제3조(보장종목별 보상내용)
    subhead: str | None = None       # (3) 3대비급여
    paras: list[Para] = field(default_factory=list)
    para_count: int = 0
    cur_para: str | None = None
    section_title: str | None = None  # 약관·특약 제목줄. 그 섹션 첫 조각 앞에 붙인다
    claim_kind: str | None = None     # 청구서류 안내의 사고 종류(상해사고). 그 아래 표 조각의 article
    claim_title: str | None = None    # '■ 상해사고' 줄. 그 아래 첫 표 조각 앞에 붙인다
    def label(self) -> str | None:
        if not self.article:
            return None
        return f"{self.article} {self.subhead}" if self.subhead else self.article

    def _emit(self, text: str, pages: list[int], article: str | None, chunk_type: str = "text"):
        first, last = min(pages), max(pages)
        self.seq[first] += 1
        p1, p2 = self.printed.get(first), self.printed.get(last)
        printed = p1 if first == last or not p2 else f"{p1}-{p2}"
        if self.section_title:
            text, self.section_title = f"{self.section_title}\n{text}", None
        self.chunks.append(Chunk(
            chunk_id=f"{self.doc.doc_id}-p{first:03d}-{self.seq[first]:02d}", doc_id=self.doc.doc_id, text=text,
            layer="policy", generation=self.doc.generation, version_label=self.doc.version_label,
            section=self.section, article=article, page_pdf=first, page_pdf_end=last if last != first else None,
            page_printed=printed, chunk_type=chunk_type,
        ))

    def flush(self):
        """모아 둔 문단을 조각으로 낸다. 길면 항 경계에서 나누고, 나눈 조각에도 조항 제목을 앞에 붙인다."""
        paras, self.paras = self.paras, []
        if all(p.head for p in paras):
            return
        label = self.label()
        if label is None:  # 조항 밖 글: 길이로 묶는다
            group: list[Para] = []
            for p in paras + [None]:
                if p is None or (group and sum(len(g.text) for g in group) + len(p.text) > PREAMBLE_CHARS):
                    if group:
                        self._emit("\n".join(g.text for g in group), [g.page for g in group], None)
                    group = []
                if p is not None:
                    group.append(p)
            return
        groups: list[list[Para]] = [[]]
        for p in paras:
            size = sum(len(g.text) for g in groups[-1])
            # 항 경계에서 나누고, 한 항이 너무 길면(5세대 제4조) 호 경계에서도 나눈다
            if groups[-1] and size + len(p.text) > MAX_CHARS and (p.para_no or (p.ho and size > MAX_CHARS * 0.5)):
                groups.append([])
            groups[-1].append(p)
        for i, g in enumerate(groups):
            text = "\n".join(x.text for x in g)
            art = label
            if len(groups) > 1:
                art = f"{label} {self._span(g)}".rstrip()
                if i > 0:
                    text = f"{label}\n{text}"
            self._emit(text, [x.page for x in g], art)

    @staticmethod
    def _span(g: list[Para]) -> str:
        """나눈 조각의 항·호 범위. 예: '①~③', '② 12~18호', '⑧ 2호~⑨'(⑧항 2호에서 시작해 ⑨항까지)"""
        def hos_label(ps: list[Para]) -> str:
            hos = [x.ho for x in ps if x.ho]
            if not hos:
                return ""
            if len(hos) == 1:
                return f" {hos[0]}호"
            return f" {hos[0]}~{hos[-1]}호" if hos == sorted(hos) else f" {hos[0]}호 이하"  # 목록 안에 다른 번호 목록이 섞임

        g = [x for x in g if not x.head] or g  # 조항·소제목 머리글은 항 번호가 없어 범위 계산에서 뺀다
        nos = [x.para_no for x in g if x.para_no]
        if g[0].para_no:
            start = g[0].para_no
        else:  # 항 중간에서 시작: 그 항 번호와, 다음 항이 나오기 전까지의 호 범위
            lead = g[:next((i for i, x in enumerate(g) if x.para_no), len(g))]
            start = ((g[0].in_para or "") + hos_label(lead)).strip()
        if nos and nos[-1] != (g[0].para_no or g[0].in_para):
            return f"{start}~{nos[-1]}"
        if g[0].para_no and not nos[1:]:
            return (start + hos_label(g[1:])).strip()
        return start

    def add_paragraph(self, text: str, page: int):
        text = text.strip()
        if text.startswith("(【갱신계약】") and self.section_title:
            self.section_title += f" {text}"
            return
        if not text or DROP_LINES.match(text):
            return
        for pat, name in SECTION_HEADS:
            if pat.search(text):
                self.flush()
                self.section, self.article, self.subhead = name, None, None
                self.section_title = text
                return
        m = CLAIM_HEAD.match(text)
        if m and not self.article:
            self.flush()
            self.claim_kind, self.claim_title = m.group(1), text
            return
        m = BOX_LABEL.match(text)
        if m:  # '용 어 풀 이 | 부활' → '용어풀이 | 부활'
            rest = text[m.end():].lstrip(" |")
            text = re.sub(r"\s", "", m.group(1)) + (f" | {rest}" if rest else "")
        if CHAPTER.match(text):
            self.flush()
            self.article, self.subhead = None, None
            return
        m = ARTICLE.match(text)
        if m:
            self.flush()
            self.article = f"제{m.group(1)}조{m.group(2) or ''}({m.group(3).strip()})"
            self.subhead, self.para_count, self.cur_para = None, 0, None
            rest = text[m.end():].strip()
            self.paras.append(Para(self.article, page, head=True))
            if rest:
                self.add_paragraph(rest, page)
            return
        m = SUBHEAD.match(text)
        if m and self.article:
            self.flush()
            self.subhead = f"({m.group(1)}) {m.group(2).strip()}"
            self.para_count, self.cur_para = 0, None
            self.paras.append(Para(f"{self.label()}", page, head=True))
            return
        text, para_no = self.number(text)
        if para_no:
            self.cur_para = para_no
        m = HO.match(text)
        self.paras.append(Para(text, page, para_no, self.cur_para, int(m.group(1)) if m else None))

    def number(self, text: str) -> tuple[str, str | None]:
        """문단 첫 글자가 깨진 항 번호면 조항(소제목) 안 순서대로 ①②③을 붙인다."""
        para_no = None
        if text.startswith(BROKEN_PARA_MARK) or text[:1] in PARA_NUMS:
            para_no = PARA_NUMS[min(self.para_count, len(PARA_NUMS) - 1)]
            self.para_count += 1
            text = para_no + text[1:].lstrip()
        return text.replace(BROKEN_PARA_MARK, ""), para_no

    def add_table(self, t: Table):
        rows = [r for r in t.rows if any(c.strip() for c in r)]
        if not rows:
            return
        title = None
        if self.paras and TABLE_TITLE.match(self.paras[-1].text):
            title = self.paras.pop().text
        elif len(rows[0]) == 1 and TABLE_TITLE.match(rows[0][0]):
            title = rows.pop(0)[0]
        self.flush()
        # 한 칸짜리 줄이 이어지면(표 아래 주) 문단이 줄마다 갈라진 것) 한 문단으로 잇는다
        lines: list[str] = []
        for r in rows:
            # 표 상자 안에 든 본문 문단(4세대 p.78 질병비급여 ①)도 항 번호 순서에 넣는다
            cells = [self.number(c.strip())[0] for c in r]
            if len(cells) == 1 and lines and not lines[-1].count(" | ") and not PARA_START.match(cells[0]):
                lines[-1] = join_lines([lines[-1], cells[0]])
            else:
                lines.append(" | ".join(cells))
        art = self.label() or self.claim_kind
        if title:
            art = f"{art} {title}" if art else title
        head = [x for x in (self.label(), title) if x]
        if self.claim_title:
            head, self.claim_title = [self.claim_title] + head, None
        # 긴 표(용어 정의 등)는 줄 단위로 나누고, 나눈 조각마다 머리줄(구 분 | 공제금액 …)을 다시 붙인다.
        # 조항 표시에는 그 조각 첫 줄의 첫 칸(용어 이름 등)을 덧붙인다.
        header = lines[0] if HEADER_ROW.match(lines[0]) else None
        data = lines[1:] if header else lines
        pieces: list[list[str]] = [[]]
        for ln in data:
            if pieces[-1] and sum(map(len, pieces[-1])) + len(ln) > MAX_CHARS:
                pieces.append([])
            pieces[-1].append(ln)
        for piece in pieces:
            piece_art = art
            if len(pieces) > 1 or header and header.replace(" ", "").startswith("용어풀이"):
                first = piece[0].split(" | ")
                name = first[-2] if len(first) >= 3 else first[0]  # 묶음 칸이 있으면 바로 앞 칸이 용어
                piece_art = f"{art} {name[:30].strip()}" if art else name[:30].strip()
            self._emit("\n".join(head + ([header] if header else []) + piece), [t.page], piece_art, "table")


def chunk_doc(doc: PolicyDoc) -> list[Chunk]:
    out: list[Chunk] = []
    with pdfplumber.open(doc.pdf) as pdf:
        for start, end, range_name in merged_ranges(doc.ranges):
            pages = [read_page(pdf, p, join=join_lines) for p in range(start, end + 1)]
            b = Builder(doc, {p.page: p.printed for p in pages if p.printed})
            b.section = initial_section(range_name)
            buf: list[Line] = []

            def close_para():
                if buf:
                    b.add_paragraph(join_lines([ln.text for ln in buf]), buf[0].page)
                    buf.clear()

            for page in pages:
                for blk in page.blocks:
                    if isinstance(blk, Table):
                        # 상자(표) 맨 위의 한 칸짜리 줄은 표가 아니라 앞 칸에서 이어지는 본문이다
                        # (5세대 p.72: 앞 칸 '…예외로' 다음 상자 첫 줄 '합니다.'). 본문 흐름에 돌려놓는다.
                        rows = list(blk.rows)
                        while rows and len(rows[0]) == 1 and not (TABLE_TITLE.match(rows[0][0]) or HEADER_ROW.match(rows[0][0])):
                            t = rows.pop(0)[0].strip()
                            if PARA_START.match(t) or BOX_LABEL.match(t):
                                close_para()
                            buf.append(Line(t, blk.page, blk.top, 0))
                        close_para()
                        if rows:
                            b.add_table(Table(rows, blk.page, blk.top))
                        continue
                    t = blk.text.strip()
                    # 제목줄(조항·소제목·약관 이름)은 앞뒤 문단과 섞이지 않게 혼자 한 문단으로 둔다
                    heading = bool(ARTICLE.match(t) or SUBHEAD.match(t) or DROP_LINES.match(t) or CHAPTER.match(t)
                                   or BOX_LABEL.match(t) or any(p.search(t) for p, _ in SECTION_HEADS))
                    if heading or PARA_START.match(t):
                        close_para()
                    buf.append(blk)
                    # 용어만 있는 줄('∙ 보험나이 계산')도 설명과 줄을 나눈다
                    if heading or (TERM_LINE.match(t) and " | " not in t):
                        close_para()
            close_para()
            b.flush()
            out.extend(b.chunks)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--doc", action="append", help="이 doc_id만 (여러 번 줄 수 있음)")
    ap.add_argument("--out", default=str(OUT_PATH))
    args = ap.parse_args(argv)
    docs = load_policy_docs()
    chunks: list[Chunk] = []
    for doc_id, doc in docs.items():
        if args.doc and doc_id not in args.doc:
            continue
        cs = chunk_doc(doc)
        print(f"{doc_id}: 조각 {len(cs)}개 (표 {sum(c.chunk_type == 'table' for c in cs)}개)")
        chunks.extend(cs)
    # 외부기준·분쟁사례 조각(chunk_text.py가 만든 것)과, --doc으로 고르지 않은 약관의 조각은 그대로 둔다
    out = Path(args.out)
    done = {c.doc_id for c in chunks}
    kept = [c for c in read_jsonl(out, Chunk) if c.doc_id not in done] if out.exists() else []
    n = write_jsonl(out, chunks + kept)
    print(f"→ {out} ({n}줄: 이번에 만든 약관 조각 {len(chunks)} + 그대로 둔 조각 {len(kept)})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
