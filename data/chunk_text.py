"""외부기준·분쟁사례 txt를 항목·문답 단위로 잘라 data/processed/chunks.jsonl에 더한다.

    python data/chunk_text.py          documents.json의 약관 밖 문서(txt 9개) → chunks.jsonl (약관 조각은 그대로 둠)

- 문서 id·층·적용 기간은 data/processed/documents.json(정본)에서 가져온다. 기준·안내 조각은 effective_from을 채우고,
  분쟁사례는 날짜로 거르지 않아 비워 둔다(CONTRACT.md 6장).
- txt는 쪽이 없어서 page_pdf=1, 조각 id는 {doc_id}-p001-{순번}이다.
- 자르는 단위는 문서 모양을 따른다.
  - 금감원 분쟁조정·해결기준: 분쟁 개요 / 1. / 2. / 3.(체외충격파는 ㈎·㈏·㈐·아울러로 나눔) / 관련 규정
  - 금감원 보도자료: Ⅰ / Ⅱ 기본방향 / Ⅱ.1 (가)·(나)·(다) / Ⅱ.2 / Ⅲ
  - 복지부 질의응답: 문답 하나(chunk_type=qa, article=Q11)
  - 복지부 보도자료: 본문 문단을 길이로 묶음 / 붙임
  - 분쟁사례: 민원내용·쟁점 / 처리결과·소비자 유의사항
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

# 문서 id 앞부분 → (자르는 규칙, 조각 종류, 문단을 길이로 묶을지, 상위 제목 없이 쓸 기본 표시)
STYLES = {
    "FSS_ESWT_PR_": (FSS_PR, "text", False, None),
    "FSS_ESWT_": (FSS_ESWT_STANDARD, "text", False, None),
    "FSS_MANUAL_": (FSS_STANDARD, "text", False, None),
    "MOHW_MANUAL_QA_": (MOHW_QA, "qa", False, None),
    "MOHW_MANUAL_PR_": (MOHW_PR, "text", True, "본문"),
    "FSS_CASE_": (FSS_CASE, "text", False, None),
}
SKIP_LINE = re.compile(r"^(출처|등록일|첨부|담당부서)\s*:")


@dataclass
class Block:
    label: str | None
    parent: str | None        # 상위 제목 줄(원문 그대로)
    lines: list[str] = field(default_factory=list)
    heading: bool = False     # 상위 제목(level 1)으로 시작한 덩어리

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
                blocks.append(Block(label, None, [line], heading=True))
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
        if (b.heading and len(b.lines) == 1) or len(b.body) < MIN_CHARS:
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
        if head and blocks and chunk_type != "qa":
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
