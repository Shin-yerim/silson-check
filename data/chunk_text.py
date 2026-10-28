"""외부기준·분쟁사례 문서를 항목·문답 단위로 잘라 data/processed/chunks.jsonl에 더한다.

    python data/chunk_text.py          documents.json의 약관 밖 문서(txt 10개 + 금융위 Q&A PDF) → chunks.jsonl (약관 조각은 그대로 둠)

- 문서 id·층·적용 기간은 data/processed/documents.json(정본)에서 가져온다. 기준·안내 조각은 effective_from을 채우고,
  분쟁사례는 날짜로 거르지 않아 비워 둔다(CONTRACT.md 6장).
- txt는 쪽이 없어서 page_pdf=1, 조각 id는 {doc_id}-p001-{순번}이다.
- 자르는 단위는 문서 모양을 따른다.
  - 금감원 분쟁조정·해결기준: 분쟁 개요 / 1. / 2. / 3.(체외충격파는 ㈎·㈏·㈐·아울러로 나눔) / 관련 규정
  - 금감원 보도자료: Ⅰ / Ⅱ 기본방향 / Ⅱ.1 (가)·(나)·(다) / Ⅱ.2 / Ⅲ
  - 복지부 질의응답: 문답 하나(chunk_type=qa, article=Q11)
  - 복지부 보도자료: 본문 문단을 길이로 묶음 / 붙임
  - 심평원 MRI 급여기준 고시: 1.의 가.(급여대상)·나.(급여횟수)·다.·라. / 2.(비급여). 조각마다 고시 제목을 앞에 붙인다
    ('허리 MRI' 질문에 '나. 급여횟수' 조각도 찾히게)
  - 분쟁사례: 민원내용·쟁점 / 처리결과·소비자 유의사항
  - 금융위 5세대 실손 Q&A(PDF): 질문 하나(chunk_type=qa, article=Q2). A4 가로 한 쪽에 원문 2쪽이 좌우로 붙어 있어
    좌우를 나눠 읽고, page_pdf는 PDF 쪽, page_printed는 바닥의 인쇄 쪽(예: '9-10')이다. 아래 chunk_fsc_qa() 참고
- 상위 항목 아래로 나눈 조각에는 상위 제목 줄을 앞에 붙여, 조각만 읽어도 어느 기준의 무엇인지 알 수 있게 한다.
"""

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pdfplumber

from schemas import Chunk, SourceDoc, read_jsonl, write_jsonl  # noqa: E402

DOCUMENTS = ROOT / "data/processed/documents.json"
OUT_PATH = ROOT / "data/processed/chunks.jsonl"

MIN_CHARS = 60    # 상위 제목 줄만 있거나 이보다 짧은 덩어리는 다음 덩어리와 합친다
MAX_CHARS = 900   # 문단을 길이로 묶을 때의 상한(복지부 보도자료 본문)


@dataclass
class Rule:
    """줄 첫머리가 pattern에 맞으면 새 덩어리를 시작한다. level 1은 상위 제목(아래 덩어리에 앞줄로 붙음)."""

    pattern: str
    label: str            # article 표시. {1}·{2}는 pattern의 묶음
    level: int = 2
    prefix: str | None = None  # level 1일 때 아래 항목 표시 앞에 붙일 짧은 표시. 예: '3.' → '3. ㈏'
    last: bool = False    # 이 제목 뒤로는 더 자르지 않는다(관련 규정 안의 '1. 2.' 목록을 제목으로 읽지 않게)
    keep: bool = False    # 짧아도 앞뒤와 합치지 않는다(심평원 고시의 '2. 비급여' 한 줄)
    regex: re.Pattern = field(init=False)

    def __post_init__(self):
        self.regex = re.compile(self.pattern)


FSS_STANDARD = [
    Rule(r"^분쟁 개요$", "분쟁 개요", 1),
    Rule(r"^(\d)\.\s*(.+)$", "{1}. {2}", 1, prefix="{1}."),
    Rule(r"^(㈎|㈏|㈐)", "{1}"),
    Rule(r"^아울러", "특수한 사정"),
    Rule(r"^※ 관련 규정", "관련 규정", 1, last=True),
]
# 금감원 체외충격파 기준은 3. 첫 문장이 ㈎·㈏·㈐에 이름을 붙여 둔다('㈏치료횟수·방법'). 그 이름까지 표시해
# 규칙표 근거(evidence_article '3. ㈏ 치료횟수·방법')와 같은 조항이 같은 이름으로 인용되게 한다.
ESWT_ITEMS = {"㈎": "치료대상(적응증)", "㈏": "치료횟수·방법", "㈐": "치료 금지대상(금기증)"}
FSS_ESWT_STANDARD = [
    Rule(r"^분쟁 개요$", "분쟁 개요", 1),
    Rule(r"^(\d)\.\s*(.+)$", "{1}. {2}", 1, prefix="{1}."),
    *[Rule(f"^({mark})", f"{{1}} {name}") for mark, name in ESWT_ITEMS.items()],
    Rule(r"^아울러", "특수한 사정"),
    Rule(r"^※ 관련 규정", "관련 규정", 1, last=True),
]
FSS_PR = [
    Rule(r"^(Ⅰ|Ⅱ|Ⅲ)\.\s*(.+)$", "{1}. {2}", 1, prefix=""),
    Rule(r"^◈\s*\(기본방향\)", "기본방향"),
    Rule(r"^(\d)\.\s*(.+)$", "{1}. {2}", 1, prefix=""),
    Rule(r"^\(([가-다])\)\s*\[([^\]]+)\]", "({1}) {2}"),
]
MOHW_QA = [Rule(r"^(Q\d+)\.", "{1}")]
MOHW_PR = [Rule(r"^\[붙임\]\s*(.+)$", "붙임 {1}", 1)]
FSS_CASE = [Rule(r"^▣\s*(.+)$", "{1}")]
# 심평원 고시는 '1. … 요양급여함.' 아래 가.~마. 항목이 있고, '2. 상기 1.에 해당하지 않는 경우 비급여'가 따로 온다.
# 항목 표시는 짧은 이름만 쓴다('1. 나. 급여횟수'). 가.~마. 안의 1)·가)·(1) 목록은 자르지 않는다.
HIRA_MRI = [
    Rule(r"^2\.\s*상기 1\.에 해당하지 않는", "2. 비급여", 1, prefix="2.", keep=True),
    Rule(r"^(\d)\.\s", "{1}.", 1, prefix="{1}."),
    Rule(r"^([가-마])\.\s*(급여대상|급여횟수|산정기준)", "{1}. {2}"),
    Rule(r"^([가-마])\.\s*「본인일부부담금 산정특례", "{1}. 산정특례"),
]

# 문서 id 앞부분 → (자르는 규칙, 조각 종류, 문단을 길이로 묶을지, 상위 제목 없이 쓸 기본 표시)
STYLES = {
    "FSS_ESWT_PR_": (FSS_PR, "text", False, None),
    "FSS_ESWT_": (FSS_ESWT_STANDARD, "text", False, None),
    "FSS_MANUAL_": (FSS_STANDARD, "text", False, None),
    "MOHW_MANUAL_QA_": (MOHW_QA, "qa", False, None),
    "MOHW_MANUAL_PR_": (MOHW_PR, "text", True, "본문"),
    "FSS_CASE_": (FSS_CASE, "text", False, None),
    "HIRA_MRI_": (HIRA_MRI, "text", False, None),
}
TITLE_EVERY = ("HIRA_MRI_",)  # 문서 제목 줄을 모든 조각 앞에 붙이는 문서
SKIP_LINE = re.compile(r"^(출처|등록일|첨부|담당부서)\s*:|^-\s*(아\s*래|다\s*음)\s*-$")  # 심평원 고시의 '- 아 래 -'는 조각에서 뺀다


@dataclass
class Block:
    label: str | None
    parent: str | None        # 상위 제목 줄(원문 그대로)
    lines: list[str] = field(default_factory=list)
    heading: bool = False     # 상위 제목(level 1)으로 시작한 덩어리
    keep: bool = False        # 짧아도 합치지 않는 덩어리

    @property
    def body(self) -> str:
        return "\n".join(self.lines)


def style_for(doc_id: str):
    for prefix, style in STYLES.items():
        if doc_id.startswith(prefix):
            return style
    raise ValueError(f"자르는 규칙이 없는 문서예요: {doc_id}. chunk_text.py STYLES에 더해 주세요")


def split_blocks(lines: list[str], rules: list[Rule], default_label: str | None) -> tuple[list[str], list[Block]]:
    """줄을 덩어리로 나눈다. 첫 제목 전 줄(문서 머리)은 따로 돌려준다."""
    head: list[str] = []
    blocks: list[Block] = []
    parent_line, parent_prefix, stopped = None, None, False
    for raw in lines:
        line = raw.strip()
        if not line or SKIP_LINE.match(line):
            continue
        rule = None if stopped else next((r for r in rules if r.regex.match(line)), None)
        if rule:
            m = rule.regex.match(line)
            fmt = lambda t: t.format(m.group(0), *m.groups())
            label = fmt(rule.label)
            if rule.level == 1:
                parent_line = line
                parent_prefix = fmt(rule.prefix) if rule.prefix is not None else label
                blocks.append(Block(label, None, [line], heading=True, keep=rule.keep))
            else:
                full = f"{parent_prefix} {label}".strip() if parent_prefix else label
                blocks.append(Block(full, parent_line, [line]))
            stopped = rule.last
            continue
        if blocks:
            blocks[-1].lines.append(line)
        elif default_label:
            blocks.append(Block(default_label, None, [line]))
        else:
            head.append(line)
    return head, blocks


def merge_small(blocks: list[Block]) -> list[Block]:
    """짧은 덩어리(상위 제목 + 도입 한 줄 등)는 다음 덩어리 앞에 붙인다. 표시는 두 덩어리를 '·'로 잇는다."""
    out: list[Block] = []
    carry: Block | None = None
    for b in blocks:
        if carry is not None:
            # 상위 제목 덩어리를 그 아래 첫 항목에 붙이면 표시는 아래 항목 것만 쓴다('3. ㈎').
            # 합친 덩어리에 상위 제목 줄이 이미 들어 있으면 앞줄로 또 붙이지 않는다.
            under = b.parent is not None and b.parent in carry.lines
            label = b.label if under else _join_labels(carry.label, b.label)
            b = Block(label, None if under else b.parent, carry.lines + b.lines)
            carry = None
        if not b.keep and ((b.heading and len(b.lines) == 1) or len(b.body) < MIN_CHARS):
            carry = b
            continue
        out.append(b)
    if carry is not None:
        if out:
            out[-1].lines += carry.lines
            out[-1].label = _join_labels(out[-1].label, carry.label)
        else:
            out.append(carry)
    return out


def _join_labels(a: str | None, b: str | None) -> str | None:
    if not a or not b:
        return a or b
    return f"{a}·{b}"


def pair_case(blocks: list[Block]) -> list[Block]:
    """분쟁사례는 '민원내용·쟁점'과 '처리결과·소비자 유의사항' 두 조각으로 묶는다(사례 하나가 1~2천 자)."""
    split = next((i for i, b in enumerate(blocks) if (b.label or "").startswith("처리결과")), len(blocks))
    out = []
    for group in (blocks[:split], blocks[split:]):
        if group:
            out.append(Block("·".join(b.label for b in group if b.label), None, [ln for b in group for ln in b.lines]))
    return out


def pack_paragraphs(blocks: list[Block]) -> list[Block]:
    """본문 문단을 MAX_CHARS 안팎으로 묶는다(복지부 보도자료처럼 제목 없이 문단만 이어지는 글)."""
    out: list[Block] = []
    for b in blocks:
        cur: list[str] = []
        for ln in b.lines:
            if cur and sum(map(len, cur)) + len(ln) > MAX_CHARS:
                out.append(Block(b.label, b.parent, cur))
                cur = []
            cur.append(ln)
        if cur:
            out.append(Block(b.label, b.parent, cur))
    return out


def chunk_document(doc: SourceDoc) -> list[Chunk]:
    if doc.doc_id.startswith("FSC_GEN5_QA_"):
        return chunk_fsc_qa(doc)
    rules, chunk_type, pack, default_label = style_for(doc.doc_id)
    text = (ROOT / doc.file).read_text(encoding="utf-8-sig")
    head, blocks = split_blocks(text.splitlines(), rules, default_label)
    if doc.layer == "fss_case":
        # 사례는 제목 줄(머리)을 각 조각 앞에 붙인다
        title = next((h for h in head if h.startswith("제목")), None)
        blocks = pair_case(blocks)
        head_lines = [title] if title else []
    else:
        head_lines = head  # 기준·보도자료의 문서 제목 줄
        blocks = pack_paragraphs(blocks) if pack else merge_small(blocks)
        if doc.doc_id.startswith(TITLE_EVERY):
            head_lines = head[:1]  # 고시 제목만 모든 조각에, 고시 번호·시행일 줄은 첫 조각에만
            blocks[0].lines = head[1:] + blocks[0].lines
        elif head and blocks and chunk_type != "qa":
            # 문서 제목은 첫 조각에만 붙인다
            blocks[0].lines = head + blocks[0].lines
            head_lines = []
        elif chunk_type == "qa":
            head_lines = []
    chunks = []
    for i, b in enumerate(blocks, 1):
        lines = list(head_lines)
        if b.parent and b.parent not in b.lines:
            lines.append(b.parent)
        lines += b.lines
        chunks.append(Chunk(
            chunk_id=f"{doc.doc_id}-p001-{i:02d}", doc_id=doc.doc_id, text="\n".join(lines), layer=doc.layer,
            article=b.label, page_pdf=1, effective_from=doc.effective_from, effective_to=doc.effective_to,
            chunk_type=chunk_type,
        ))
    return chunks


# ---------------------------------------------------------------------------
# 금융위 5세대 실손 출시 Q&A (원본 PDF)
# - 1쪽: 표지(왼쪽)와 목차(오른쪽). 목차는 질문 제목을 되풀이해 검색을 방해하므로 조각으로 만들지 않고,
#   '<5세대 실손>'·'<구세대 실손 관리방안>' 묶음 이름만 읽어 질문의 section으로 쓴다.
# - 2~7쪽: A4 가로 한 쪽에 원문 2쪽(왼쪽 홀수·오른쪽 짝수 인쇄 쪽). 8쪽은 세로 한 쪽(인쇄 13쪽).
# - 굵은 글자가 같은 자리에 여러 번 찍혀 있어('555세세세') dedupe_chars()로 하나로 합친다.
# ---------------------------------------------------------------------------

QA_QUESTION = re.compile(r"^(\d{1,2})\.\s*\S")        # '2. 비중증 비급여(특약2)에서 …' (번호는 1부터 차례로만 인정)
QA_FOOTER = re.compile(r"^-\s*(\d{1,2})\s*-$")          # 바닥의 인쇄 쪽 '- 9 -'
QA_SECTION = re.compile(r"^<\s*(.+?)\s*>$")            # 목차의 묶음 이름, 본문 표 제목('< 국민건강보험 관리체계 >')
QA_NOTE_BOX = re.compile(r"^참고\s+(.+)$")              # 질문이 아닌 참고 상자('참고 소비자 판단 기준(예시, …)')
QA_PARA = re.compile(r"^(□|ㅇ|◇|\*|※|→|-\s|➊|➋|➌|<|•|\d\))")  # 새 문단을 시작하는 기호


# 표·상자 자리: (PDF 쪽, 좌우(0 왼쪽·1 오른쪽), 위 y, 아래 y, 바꿔 넣을 줄)
# 이 문서의 표와 그림 상자는 테두리가 일부만 있어 pdfplumber가 칸을 못 잡거나(머리줄만, 칸 빠짐) 줄 순서가 꼬인다.
# 그래서 이 자리의 줄은 원문을 칸 단위로 옮겨 적은 줄로 바꾼다(신예림 원문 대조 10/26). 옮겨 적을 때 틀리지 않게,
# 그 자리의 원문 단어가 바꿔 넣은 줄에 모두 있는지 _qa_check_table()이 확인하고, 없으면 멈춘다.
QA_TABLES = [
    (4, 0, 250, 325, [  # 5번 < 5세대 실손 가입 유형 및 보장범위 >
        "가입 유형 | 실손 보장범위",
        "주계약 | 급여 치료비",
        "주계약+특약1 | 급여+중증 비급여 치료비",
        "주계약+특약2 | 급여+비중증 비급여 치료비",
        "주계약+특약1+특약2 | 급여+비급여 전체 치료비",
    ]),
    (4, 1, 410, 512, [  # 6번 < 국민건강보험 관리체계 >
        "구분 | 정의 | 자기부담률(%)",
        "급여(요양급여) | · 건강보험이 통상 적용되는 기본 진료 | 입원 20, 통원 30~60",
        "선별급여 | · 보장 필요성은 있지만 경제성·치료 효과성이 불확실하거나 추가검증이 필요한 진료 | 100 이하 (통상 30~80)",
        "관리급여 | · 과잉·남용 우려가 큰 일부 비급여 중 가격·기준·이용량 관리가 필요한 진료 | 95",
        "비급여 | · 급여에서 제외되는 진료 | 100",
    ]),
    (6, 0, 165, 186, [  # 참고 상자: 네모 안 1번
        "[1] 기본적 고려",
        ": 「연간 실손보험료 납입액」과 「예상 실손보험 보험금 수령액*」 비교",
    ]),
    (6, 0, 255, 333, [  # 참고 상자: 비교 그림
        "연간 보험료 납입액(1세대 60대 여성 연 216만원) < 예상 연간 실손보험금 수령액 ⇨ 기존 실손 유지*",
        "연간 보험료 납입액(1세대 60대 여성 연 216만원) > 예상 연간 실손보험금 수령액 ⇨ 선택형 할인 특약 및 계약전환 할인",
    ]),
    (6, 0, 393, 397, [  # 참고 상자: 네모 안 2번
        "[2] 「선택형 할인 특약」과 「계약전환 할인」을 고려하는 소비자 예시",
    ]),
    (6, 0, 488, 533, [  # Case1 상자
        "「선택형 할인 특약」으로 도수치료 등 면책시 연간 보험료 인하액(1세대 60대 여성 보험료 연 216만원 기준 20% 할인 → 연간 약 43.2만원 인하)"
        " > 도수치료 등 연간 보험금 수령 예상액",
    ]),
    (6, 1, 236, 280, [  # Case3 상자
        "「계약전환 할인」 시 3년간 보험료 인하액(1세대 40대 남성 보험료 7.8만원, 5세대 1.6만원 기준 월 7만원, 연 84만원, 3년간 252만원 인하)"
        " > 비중증 비급여 이용에 따른 실손보험금 수령 예상액",
    ]),
    (6, 1, 345, 485, [  # ※ 보험료 예시 표
        "※ 1·2세대 및 5세대 실손과 「선택형 할인 특약」, 「계약전환 할인」 보험료(예시 : 60대 여성)",
        "(단위: 원)",
        "구분 | 현재 월보험료1) | 선택형 할인특약·계약전환 등 선택 후 | 선택시 월보험료(예시) | 절감률(예시)",
        "1세대 | 178,489 | 선택형 특약가입(옵션 1~3 전부가입시)1) | 107,093 | -40.0%",
        "1세대 | 178,489 | 전환할인(전환후 3년간)2) | 21,270 | -88.1%",
        "1세대 | 178,489 | 5세대 전환3) | 42,539 | -76.2%",
        "2세대 | 126,773 | 선택형 특약가입(옵션 1~3 전부가입시)1) | 88,741 | -30.0%",
        "2세대 | 126,773 | 전환할인(전환후 3년간)2) | 21,270 | -83.2%",
        "2세대 | 126,773 | 5세대 전환3) | 42,539 | -66.4%",
    ]),
]


def _qa_check_table(half, page_no: int, side: int, top: float, bottom: float, rows: list[str]):
    """바꿔 넣을 줄에 그 자리의 원문 단어가 모두 있는지(띄어쓰기 무시). 하나라도 없으면 옮겨 적기가 틀린 것이다."""
    have = re.sub(r"\s+", "", "".join(rows))
    missing = [w["text"] for w in half.extract_words() if top <= w["top"] <= bottom
               and (t := re.sub(r"\s+", "", w["text"].replace("\uf000", ""))) and t not in have]
    if missing:
        raise ValueError(f"QA_TABLES p.{page_no}{'좌우'[side]} {top}~{bottom}: 원문 단어 {missing}가 바꿔 넣은 줄에 없어요")


def _qa_halves(page) -> list:
    """가로 쪽은 가운데에서 좌우로 나누고, 세로 쪽은 그대로 돌려준다(읽는 순서: 왼쪽 → 오른쪽)."""
    page = page.dedupe_chars()
    if page.width <= page.height:
        return [page]
    mid = page.width / 2
    return [page.crop((0, 0, mid, page.height)), page.crop((mid, 0, page.width, page.height))]


def _qa_sections(toc_page) -> dict[int, str]:
    """목차에서 질문 번호 → 묶음 이름."""
    sections, current = {}, None
    for half in _qa_halves(toc_page):
        for line in (half.extract_text() or "").splitlines():
            line = line.strip()
            m = QA_SECTION.match(line)
            if m:
                current = m.group(1)
            elif (q := QA_QUESTION.match(line)) and current:
                sections[int(q.group(1))] = current
    return sections


def _qa_text(lines: list[tuple[str, bool]]) -> str:
    """줄바꿈으로 끊긴 문장은 잇고(약관과 같은 Kiwi 이음매 판단), 기호로 시작하는 줄은 새 문단으로 둔다.
    표·상자 줄(QA_TABLES, fixed=True)은 한 줄씩 그대로 두고 앞뒤 줄과 잇지 않는다."""
    from chunk_policy import join_lines  # Kiwi를 쓰는 줄 잇기(약관 청킹과 같은 규칙)

    paras: list[list[str]] = []
    after_fixed = False
    for line, fixed in lines:
        line = line.replace("\uf000", "•")  # PDF의 깨진 글머리표
        if fixed or after_fixed or not paras or QA_PARA.match(line) or QA_QUESTION.match(line) or QA_NOTE_BOX.match(line):
            paras.append([line])
        else:
            paras[-1].append(line)
        after_fixed = fixed
    return "\n".join(join_lines(p) for p in paras)


@dataclass
class QaItem:
    label: str
    section: str | None
    lines: list[tuple[str, bool]] = field(default_factory=list)  # (줄, 표·상자 줄인지)
    pages: list[int] = field(default_factory=list)
    printed: list[str] = field(default_factory=list)


def chunk_fsc_qa(doc: SourceDoc) -> list[Chunk]:
    """질문 하나(또는 참고 상자 하나)가 조각 하나. 질문이 좌우·다음 쪽으로 넘어가면 이어 붙인다."""
    sys.path.insert(0, str(ROOT / "data"))
    items: list[QaItem] = []
    with pdfplumber.open(ROOT / doc.file) as pdf:
        sections = _qa_sections(pdf.pages[0])
        expect = 1
        for page_no, page in enumerate(pdf.pages[1:], 2):
            for side, half in enumerate(_qa_halves(page)):
                touched: list[QaItem] = []
                printed = None
                tables = [t for t in QA_TABLES if t[:2] == (page_no, side)]
                for t in tables:
                    _qa_check_table(half, *t)
                done = set()
                for text_line in half.extract_text_lines():
                    line, top = text_line["text"].strip(), text_line["top"]
                    if not line:
                        continue
                    table = next((t for t in tables if t[2] <= top <= t[3]), None)
                    if table:  # 표·상자 자리: 처음 만난 줄에서 옮겨 적은 줄을 한 번 넣고, 나머지 원문 줄은 건너뜀
                        if id(table) not in done and items:
                            done.add(id(table))
                            items[-1].lines += [(row, True) for row in table[4]]
                            if items[-1] not in touched:
                                touched.append(items[-1])
                        continue
                    if m := QA_FOOTER.match(line):
                        printed = m.group(1)
                        continue
                    q = QA_QUESTION.match(line)
                    if q and int(q.group(1)) == expect:  # 본문 안 '1) 2)' 목록과 헷갈리지 않게 차례로 오는 번호만
                        items.append(QaItem(f"Q{expect}", sections.get(expect)))
                        expect += 1
                    elif (n := QA_NOTE_BOX.match(line)) and items:
                        items.append(QaItem(f"참고 {n.group(1)}", items[-1].section))
                    if not items:
                        continue
                    items[-1].lines.append((line, False))
                    if items[-1] not in touched:
                        touched.append(items[-1])
                if len(done) != len(tables):
                    raise ValueError(f"p.{page_no} QA_TABLES 자리 {len(tables)}곳 중 {len(done)}곳만 찾았어요")
                for it in touched:
                    it.pages.append(page_no)
                    if printed:
                        it.printed.append(printed)
    chunks, seq = [], {}
    for it in items:
        first, last = min(it.pages), max(it.pages)
        seq[first] = seq.get(first, 0) + 1
        printed = sorted(set(it.printed), key=int)
        chunks.append(Chunk(
            chunk_id=f"{doc.doc_id}-p{first:03d}-{seq[first]:02d}", doc_id=doc.doc_id, text=_qa_text(it.lines),
            layer=doc.layer, section=it.section, article=it.label, page_pdf=first,
            page_pdf_end=last if last != first else None,
            page_printed=(printed[0] if len(printed) == 1 else f"{printed[0]}-{printed[-1]}") if printed else None,
            effective_from=doc.effective_from, effective_to=doc.effective_to, chunk_type="qa",
        ))
    return chunks


def load_documents(path: Path = DOCUMENTS) -> list[SourceDoc]:
    with open(path, encoding="utf-8") as f:
        return [SourceDoc.model_validate(d) for d in json.load(f)]


def main() -> int:
    docs = [d for d in load_documents() if d.layer != "policy"]
    new: list[Chunk] = []
    for d in docs:
        cs = chunk_document(d)
        print(f"{d.doc_id:20} {d.layer:12} 조각 {len(cs)}개  적용 {d.effective_from or '-'}")
        new.extend(cs)
    # 약관 조각(chunk_policy.py가 만든 것)은 그대로 두고, 약관 밖 조각만 바꿔 쓴다
    kept = [c for c in read_jsonl(OUT_PATH, Chunk) if c.layer == "policy"] if OUT_PATH.exists() else []
    n = write_jsonl(OUT_PATH, kept + new)
    print(f"→ {OUT_PATH} ({n}줄: 약관 {len(kept)} + 외부기준·분쟁사례 {len(new)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
