"""새 판 규칙표 만들고 자동 확인 (약관 자동 수집 에이전트 ③단계, 10/27 팀 약속).

흐름에서의 자리: ① 약관 PDF 가져오기(agent/fetch.py) → ② 읽고 등록(data/register.py, 새 판 doc_id)
→ **③ draft_rules(doc_id)** → 기존 answer() 흐름. 앞 단계와는 파일로만 주고받는다.
읽는 것: 조각(chunks.jsonl)·문서 목록(documents.json, page_offset)·판 목록(policy_versions.json, 세대).

    from rules.draft import draft_rules
    result = draft_rules("KB_4G_2510")    # result.passed, result.flagged(걸린 줄 목록), result.written_to

    python rules/draft.py check KB_4G_2510    자동 확인만 해 보고 결과를 보여 준다(파일은 그대로)
    python rules/draft.py run KB_4G_2510      draft_rules()와 같다: 통과면 rule_table.csv, 걸리면 rules/drafts/에 쓴다
    python rules/draft.py state KB_4G_2510    그 판의 규칙 상태(자동 확인 / 사람 확인 / 금액 보류 / 없음)
    python rules/draft.py sheet KB_4G_2510    걸린 줄 원문 대조표 CSV(10/26 엑셀 대조표와 같은 칸)
    python rules/draft.py apply 대조표.csv     대조 결과 '맞음'인 줄을 rules/drafts/ 파일에서 verified로
    python rules/draft.py llm KB_4G_2510      걸린 줄을 LLM으로 다시 뽑을 호출 수만 센다(--yes일 때만 부름, 비용)
    python rules/draft.py accept KB_4G_2510   rules/drafts/ 파일의 줄이 모두 verified면 rule_table.csv로 옮긴다

자동 승인 규칙(10/27 팀 약속): 같은 세대 기존 판 규칙을 복사한 뒤 줄마다
  ✓ 인용 문장이 새 판에 글자 그대로 있나 (띄어쓰기·표 칸 구분 |는 무시, 가운뎃점은 쉼표와 같은 글자로 봄)
  ✓ 숫자가 기존 판과 같나
확인 방법(locate): 인용 문장에서 숫자만 비운 틀이 옛 판 근거 문서와 새 판 **전체**에 나오는 곳을 차례대로 견준다.
같은 문장이 담보·특약마다 되풀이되는 표(예: 3대비급여 <표1>의 도수·주사·MRI 줄)가 있어서, 한 곳만 숫자가 바뀌거나
다른 특약의 같은 문장에 붙는 것을 막으려는 것이다. 글·숫자·나온 횟수·약관 이름이 같고, 근거 쪽 근처의 쪽 간격이 같고,
**그 줄의 조각 전체 글이 옛 판과 같아야** 통과한다(인용 밖에서 '다만, … 보상하지 않습니다'가 더해진 것도 걸리게, 10/27 결정).
쪽 간격이 곳마다 달라 조각 쪽으로 새 쪽을 못 정하면(글은 같고 쪽 경계만 옮겨진 판, 10/28 26.05판) PDF 쪽 글로 한 번 더
본다(pdf_page). 쪽만 거기서 정하고 나머지 확인은 같다. 그래도 못 정하면 걸린다.
줄의 값은 '3만원'·'30%'·'50회'처럼 그 인용 문장 안에 있어야 한다. 인용이 빈 줄(공제 비율·연간 횟수)은
같은 쪽·같은 조항의 인용 있는 줄이 모두 통과하고 그 인용 안에 값이 있어야 통과한다.
줄과 별개로 판 단위 확인(version_flags)도 한다: 문서 전체에서 조항이 더해지거나 빠졌는지, 규칙이 인용하는 특약의
조항 글(날짜 예시 뺌)이 인용 밖에서 달라졌는지, PDF 표지의 보종·판 이름이 판 목록과 같은지. 줄 확인은 인용 조각만
보므로 그 밖의 변화와 비슷한 다른 상품 PDF를 여기서 건다. 걸리면 줄이 모두 통과해도 금액을 보류한다.
- 모두 통과 → 규칙표(rules/rule_table.csv)에 status=verified, checked_by=자동확인으로 넣는다. 금액까지 답한다.
- 하나라도 걸림 → 규칙표에 넣지 않고 rules/drafts/<doc_id>.csv에 따로 둔다. 규칙 줄이 없으니 계산은 금액 없이
  답하고(NCALC_OUT_OF_CALC_RANGE), 근거·주의점은 기존 흐름이 답한다. 사람은 걸린 줄(status=draft)만 고쳐
  verified·checked_by로 바꾼 뒤 accept로 옮긴다. 판 단위 확인에 걸린 내용은 rules/drafts/<doc_id>_판확인.txt에
  적히고, 사람이 읽고 지워야 accept가 된다.
금액은 여전히 규칙표와 계산 코드로만 나온다. 자동 확인에는 LLM을 쓰지 않는다.
"""

import argparse
import csv
import difflib
import io
import json
import re
import statistics
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    RULE_TABLE_COLUMNS, Chunk, Evidence, ExtractedNumbers, PolicyVersion, RuleRow, load_rule_table,
)

RULES_PATH = ROOT / "rules/rule_table.csv"
DRAFTS_DIR = ROOT / "rules/drafts"
CHUNKS_PATH = ROOT / "data/processed/chunks.jsonl"
DOCUMENTS_PATH = ROOT / "data/processed/documents.json"
VERSIONS_PATH = ROOT / "data/processed/policy_versions.json"

# 자동 확인을 통과한 줄의 checked_by. 답변이 '새로 들여온 약관이라 자동 확인만 된 상태' 한 줄을 붙일지 이것으로 안다.
AUTO_CHECKER = "자동확인"

# note 맨 앞 표시. 걸린 이유를 사람이 대조표에서 본다.
MARK_AUTO = "[자동 확인]"
MARK_NUMBER = "[숫자 다름]"
MARK_NOT_FOUND = "[못 찾음]"
MARK_COUNT = "[나온 횟수 다름]"
MARK_PAGE = "[쪽 불분명]"
MARK_CONTEXT = "[조각 글 다름]"
MARK_HUMAN = "[대조 다름]"
MARK_VALUE = "[값 확인 안 됨]"
MARK_SIBLING = "[같은 표 걸림]"
MARK_STANDARD = "[기준 줄 확인]"
MARK_LLM = "[LLM 추출]"
MARK_LLM_FAILED = "[LLM 못 찾음]"
# LLM으로 다시 뽑아 볼 만한 줄(값이 바뀌었을 수 있음). 쪽만 불분명한 줄은 값이 같아 뽑을 것이 없다.
LLM_TARGETS = (MARK_NUMBER, MARK_NOT_FOUND, MARK_COUNT, MARK_VALUE, MARK_SIBLING)

# 걸린 이유 코드(DraftCheck.flagged[].reason) → 사람이 읽을 말과 note 표시
REASONS = {
    "number_changed": ("인용 문장은 있는데 숫자가 달라요", MARK_NUMBER),
    "quote_not_found": ("인용 문장을 새 판(또는 옛 판 근거 쪽)에서 못 찾았어요", MARK_NOT_FOUND),
    "occurrences_changed": ("같은 틀의 문장이 근처에 나오는 횟수가 옛 판과 달라요", MARK_COUNT),
    "page_unclear": ("같은 문장들 사이의 쪽 간격이 옛 판과 달라 근거 쪽을 하나로 못 정해요", MARK_PAGE),
    "context_changed": ("인용은 같은데 그 조각의 다른 글이 옛 판과 달라요(조항이 바뀌었을 수 있음)", MARK_CONTEXT),
    "value_unconfirmed": ("줄의 값이 인용 문장 안에 없어요", MARK_VALUE),
    "sibling_flagged": ("인용이 빈 줄인데 같은 쪽·같은 조항의 인용 있는 줄이 걸렸어요", MARK_SIBLING),
    "standard_quote_missing": ("기준 줄의 인용 문장을 그 기준 문서에서 못 찾았어요", MARK_STANDARD),
}

# 판 단위 확인(줄과 별개, version_flags). 걸리면 줄이 모두 통과해도 규칙표에 넣지 않고 rules/drafts/에 둔다.
# 줄 확인은 '규칙이 인용하는 조각'만 보므로, 인용하지 않는 곳에 조항이 더해지거나 바뀐 것과 다른 상품의 PDF는 여기서 건다.
VERSION_REASONS = {
    "article_added": "옛 판에 없던 조항이 새 판에 있어요(규칙이 인용하지 않는 곳이라 줄 확인에는 안 걸려요)",
    "article_removed": "옛 판에 있던 조항이 새 판에 없어요",
    "article_changed": "규칙이 인용하는 특약에서 조항 글이 옛 판과 달라요(인용 밖, 날짜 예시는 뺌)",
    "cover_mismatch": "표지의 보종·판 이름이 판 목록과 달라요(다른 상품·판의 PDF일 수 있어요)",
    "cover_unreadable": "표지에서 보종·판 이름을 읽지 못했어요",
}
# 판 확인에 걸린 내용을 적어 두는 파일(rules/drafts/<doc_id>_판확인.txt). 사람이 읽고 지워야 accept가 된다.
VERSION_NOTE_SUFFIX = "_판확인.txt"
# 조항 이름 뒤의 조각 경계 표시(①~④·④1~8호 등). 조항 하나가 여러 조각으로 나뉘어 있어 조항 단위로 합친다.
ARTICLE_TAIL_RE = re.compile(r"[①-⑳].*$")
# 조항 글 비교에서 빼는 날짜 예시(판마다 바뀜). 금액·횟수·비율 숫자는 남긴다.
DATE_RE = re.compile(r"\d{4}\.\s?\d{1,2}\.\s?\d{1,2}\.?|\d{4}년")
# 표지: '보종 25369 | 장기상품개발파트 2026년 7월 제작' / 'KB손보 실손의료비보장보험(무배당)(26.07)'
COVER_CODE_RE = re.compile(r"보종\s*(\d{4,6})")
COVER_LABEL_RE = re.compile(r"\((\d{2}\.\d{2})\)")
COVER_PAGES = 3

# 새 판 줄 rule_id = 옛 줄 id + _V + 판 doc_id 끝(예: G4_3NB_MSK_DED_FIXED_V2510). 옮긴 줄을 또 옮기면 꼬리를 바꾼다.
VERSION_TAIL_RE = re.compile(r"_V\d{4}$")

# (doc_id, PDF 쪽) → 그 쪽 글(찾기용 모양), 없으면 None. 쪽 불분명 줄의 쪽을 PDF로 정할 때 쓴다(PdfPages, 테스트는 가짜 함수).
PageText = Callable[[str, int], "str | None"]

# 인용을 찾는 범위: 근거 쪽 앞뒤 이만큼. 5세대는 중증·비중증 표가 10쪽 넘게 떨어져 비슷한 문장이 또 있다.
PAGE_WINDOW = 3

# 숫자 하나(1,000·0.5 포함)
NUM = r"\d+(?:[.,]\d+)*"

# LLM에 보여 줄 쪽 범위(짐작한 쪽 앞뒤). 표가 쪽을 넘어가는 경우가 있어서.
LLM_PAGE_MARGIN = 1
LLM_MODEL = "gpt-4o-mini"

# 대조표 칸. 지난번 엑셀 대조표(실손Check_규칙표_대조표_20261026.xlsx '대조표' 시트)와 같은 순서다.
SHEET_COLUMNS = [
    "번호", "rule_id", "적용 판", "담보", "치료", "무엇(param)", "값", "단위", "기간", "시행 시작", "시행 끝",
    "근거 문서", "원문 파일", "PDF 쪽", "인쇄 쪽", "조항", "인용", "규칙 담당 메모",
    "① 그 쪽에 인용·조항 있음", "② 값·단위 일치", "③ 판·시행일 맞음", "결과", "대조자", "대조 메모(다르면 원문 문장)",
]


# ---------------------------------------------------------------------------
# 읽기·쓰기
# ---------------------------------------------------------------------------

def load_chunks_by_doc(path: Path = CHUNKS_PATH) -> dict[str, list[Chunk]]:
    out: dict[str, list[Chunk]] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                c = Chunk.model_validate_json(line)
                out.setdefault(c.doc_id, []).append(c)
    return out


def load_versions(path: Path = VERSIONS_PATH) -> list[PolicyVersion]:
    with open(path, encoding="utf-8") as f:
        return [PolicyVersion.model_validate(v) for v in json.load(f)]


def load_documents(path: Path = DOCUMENTS_PATH) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return {d["doc_id"]: d for d in json.load(f)}


def drafts_path(doc_id: str, drafts_dir: Path = DRAFTS_DIR) -> Path:
    return Path(drafts_dir) / f"{doc_id}.csv"


def sheet_path(doc_id: str, drafts_dir: Path = DRAFTS_DIR) -> Path:
    return Path(drafts_dir) / f"{doc_id}_대조표.csv"


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def row_to_csv(r: RuleRow) -> dict[str, str]:
    """RuleRow → rule_table.csv 한 줄. load_rule_table()의 반대."""
    e = r.evidence
    return {
        "rule_id": r.rule_id, "layer": r.layer, "doc_ids": ";".join(r.doc_ids), "coverage": _cell(r.coverage),
        "treatments": ";".join(r.treatments) if r.treatments else "*", "param": r.param, "value": _cell(r.value),
        "unit": r.unit, "period": _cell(r.period), "counter_group": _cell(r.counter_group),
        "visit_from": _cell(r.visit_from), "visit_to": _cell(r.visit_to), "evidence_doc_id": e.doc_id,
        "evidence_page_pdf": str(e.page_pdf), "evidence_page_printed": _cell(e.page_printed),
        "evidence_article": _cell(e.article), "evidence_quote": _cell(e.quote), "status": r.status,
        "checked_by": _cell(r.checked_by), "note": _cell(r.note),
    }


def read_table_cells(path: Path = RULES_PATH) -> list[dict[str, str]]:
    """규칙표 모양 CSV를 글자 그대로 읽는다. 고친 줄 말고는 한 글자도 바꾸지 않고 다시 쓰려고."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except UnicodeDecodeError as e:
        raise ValueError(f"{path}가 UTF-8이 아니에요. 엑셀에서는 'CSV UTF-8(쉼표로 분리)'로 저장하세요") from e


def write_table_cells(cells: list[dict[str, str]], path: Path = RULES_PATH, bom: bool | None = None) -> None:
    """규칙표 모양 CSV를 쓴다. 줄 끝 LF. BOM은 지금 파일을 따른다(rule_table.csv는 없음, rules/drafts/는 있음).
    새 파일이면 bom으로 정한다(기본 없음). drafts 파일은 사람이 엑셀로 고쳐서 BOM이 없으면 한글이 깨진다.
    쓴 뒤 load_rule_table()로 약속(칸·코드·겹침)을 다시 확인하고, 어긋나면 쓰기 전 내용으로 되돌린다."""
    path = Path(path)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=RULE_TABLE_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(cells)
    old = path.read_bytes() if path.exists() else None
    if bom is None:
        bom = old is not None and old.startswith(b"\xef\xbb\xbf")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(buf.getvalue(), encoding="utf-8-sig" if bom else "utf-8", newline="")
    try:
        load_rule_table(path)
    except ValueError:
        if old is None:
            path.unlink()
        else:
            path.write_bytes(old)
        raise


# ---------------------------------------------------------------------------
# 인용 문장 찾기
# ---------------------------------------------------------------------------

def norm(text: str | None) -> str:
    """찾기용 모양. 띄어쓰기·표 칸 구분(|)은 지우고, 가운뎃점(여러 모양)은 쉼표로 맞춘다.
    인용은 '개선·병변', 원문은 '개선, 병변'처럼 달라서. 지우지 않고 맞추는 것은 '1·2호'가 '12호'와 같아지지 않게."""
    return re.sub(r"[·ㆍ・･‧∙，]", ",", re.sub(r"[\s|]+", "", text or ""))


def quote_regex(quote: str) -> re.Pattern:
    """인용 문장에서 숫자만 비운 틀. 숫자로 시작·끝나면 앞뒤가 다른 숫자에 붙지 않게 한다('5만원과'가 '15만원과'에 걸리지 않게)."""
    q = norm(quote)
    parts = re.split(f"({NUM})", q)
    body = "".join(NUM if i % 2 else re.escape(p) for i, p in enumerate(parts))
    head = r"(?<!\d)(?<!\d,)(?<!\d\.)" if re.match(r"\d", q) else ""
    tail = r"(?![.,]?\d)" if re.search(r"\d$", q) else ""
    return re.compile(head + body + tail)


@dataclass
class Occ:
    """인용 틀이 나온 곳 하나."""
    start: int              # 조각 첫 쪽(PDF)
    end: int                # 조각 끝 쪽(PDF)
    text: str               # 나온 글(찾기용 모양). 인용과 같으면 글자 그대로, 다르면 숫자만 다름
    section: str | None     # 조각의 약관 이름(특별약관1·2 등). 같은 문장이 다른 특약에 있을 때 가른다
    chunk: str              # 조각 전체 글(찾기용 모양). 인용 밖에서 조항이 바뀌었는지 본다


def occurrences(rx: re.Pattern, chunks: list[Chunk], center: int | None = None) -> list[Occ]:
    """문서 차례(쪽 → 조각 번호)대로 틀이 나온 곳. center가 있으면 그 쪽 ±PAGE_WINDOW에 걸친 조각만 본다."""
    out = []
    for c in sorted(chunks, key=lambda c: (c.page_pdf, c.chunk_id)):
        end = c.page_pdf_end or c.page_pdf
        if center is not None and (end < center - PAGE_WINDOW or c.page_pdf > center + PAGE_WINDOW):
            continue
        text = norm(c.text)
        out += [Occ(c.page_pdf, end, m.group(0), c.section, text) for m in rx.finditer(text)]
    return out


def text_diff(old: str, new: str, limit: int = 3) -> str:
    """두 글의 다른 곳을 짧게. 예: "'(흉터)' 빠짐; '1년' → '2년'"."""
    def cut(s):
        return s if len(s) <= 30 else s[:30] + "…"
    ops = [op for op in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if op[0] != "equal"]
    parts = []
    for tag, i1, i2, j1, j2 in ops[:limit]:
        if tag == "delete":
            parts.append(f"'{cut(old[i1:i2])}' 빠짐")
        elif tag == "insert":
            parts.append(f"'{cut(new[j1:j2])}' 더해짐")
        else:
            parts.append(f"'{cut(old[i1:i2])}' → '{cut(new[j1:j2])}'")
    return "; ".join(parts) + (f" 외 {len(ops) - limit}곳" if len(ops) > limit else "")


def value_texts(value, unit: str) -> list[str] | None:
    """줄의 값이 약관 글에 적히는 모양(찾기용). 숫자가 아닌 값(true·SUM_INSURED)은 None: 인용 문장만 확인한다."""
    if isinstance(value, bool) or value == "SUM_INSURED":
        return None
    if unit == "ratio":
        pct = value * 100
        return [norm(f"{round(pct)}%")] if abs(pct - round(pct)) < 1e-9 else [norm(f"{pct:g}%")]
    if unit == "count":
        return [norm(f"{value}{u}") for u in ("회", "일", "개")]
    if unit == "krw":
        out = [norm(f"{value:,}원"), norm(f"{value}원")]
        if value % 10000 == 0:
            out.append(norm(f"{value // 10000:,}만원"))
        return out
    return None


def value_in(r: RuleRow, quotes: list[str]) -> bool | None:
    """줄의 값이 인용 문장들 안에 있나(숫자 경계 지킴: 50회가 150회 안에서 걸리지 않게). 숫자가 아닌 값이면 None."""
    texts = value_texts(r.value, r.unit)
    if texts is None:
        return None
    return any(re.search(r"(?<!\d)(?<!\d,)" + re.escape(t), norm(q)) for q in quotes for t in texts)


@dataclass
class Located:
    passed: bool
    page: int
    reason: str | None = None
    detail: str = ""


def locate(r: RuleRow, old_chunks: list[Chunk], new_chunks: list[Chunk], shift: int,
           page_text: PageText | None = None) -> Located:
    """인용 있는 약관 줄 하나를 새 판에서 찾고 자동 확인한다. old_chunks는 옛 줄 근거 문서(evidence.doc_id)의 조각.

    1. 문서 전체에서 틀(숫자만 비운 인용)이 나온 곳을 옛·새 차례대로 견준다: 글(숫자 포함)·나온 횟수·약관 이름이 같아야 한다.
       같은 문장이 담보·특약마다 되풀이돼서, 한 곳만 바뀌거나 다른 특약 문장에 붙는 것을 막는다.
    2. 짝지은 곳 중 옛 근거 쪽 ±3쪽에 있는 곳의 쪽 차이(조각 첫 쪽·끝 쪽 모두)가 하나로 같아야 새 쪽을 정한다.
       갈리면 page_text(doc_id, 쪽) → 쪽 글이 있을 때 PDF 쪽 글로 정해 본다(pdf_page). 못 정하면 쪽 불분명으로 건다.
    3. 이 줄의 조각(옛 근거 쪽이 든 조각, 없으면 가장 가까운 조각) 전체 글이 옛 판과 같아야 한다.
       인용 밖에서 조항이 바뀐 것(예: '다만, … 보상하지 않습니다' 더해짐)을 막는다(10/27 결정: 조각이 다르면 건다).
    4. 줄의 값이 인용 안에 있어야 한다."""
    q = norm(r.evidence.quote)
    rx = quote_regex(r.evidence.quote)
    old, new = occurrences(rx, old_chunks), occurrences(rx, new_chunks)
    expected = max(1, r.evidence.page_pdf + shift)
    if not any(o.text == q for o in old):
        return Located(False, expected, "quote_not_found", f"옛 판 근거 {r.evidence.doc_id}에서도 인용을 못 찾았어요")
    if not new:
        return Located(False, expected, "quote_not_found", f"쪽은 p.{r.evidence.page_pdf}{shift:+d}로 짐작")
    if [(o.text, o.section) for o in old] != [(n.text, n.section) for n in new]:
        if len(old) == len(new) and [o.section for o in old] == [n.section for n in new]:
            diffs = [f"p.{n.start} '{o.text}' → '{n.text}'" for o, n in zip(old, new) if o.text != n.text]
            return Located(False, expected, "number_changed", "; ".join(diffs))
        return Located(False, expected, "occurrences_changed",
                       f"옛 판 {len(old)}곳(p.{sorted({o.start for o in old})}) → 새 판 {len(new)}곳(p.{sorted({n.start for n in new})})")
    p = r.evidence.page_pdf
    near = [(o, n) for o, n in zip(old, new) if _distance(o, p) <= PAGE_WINDOW]
    deltas = sorted({d for o, n in near for d in (n.start - o.start, n.end - o.end)})
    how = ""
    if len(deltas) == 1:
        page = max(1, p + deltas[0])
    else:
        page = pdf_page(r, rx, old, new, new_chunks[0].doc_id, page_text)
        if page is None:
            return Located(False, expected, "page_unclear", f"쪽 차이가 곳마다 {deltas}")
        how = f"쪽은 PDF 쪽 글로 정함(조각 쪽 차이 {deltas})"
    best = min(_distance(o, p) for o, _ in near)
    own = [(o, n) for o, n in near if _distance(o, p) == best]
    changed = [(o, n) for o, n in own if o.chunk != n.chunk]
    if changed:
        o, n = changed[0]
        return Located(False, page, "context_changed", f"p.{n.start} 조각: {text_diff(o.chunk, n.chunk)}")
    if value_in(r, [r.evidence.quote]) is False:
        return Located(False, page, "value_unconfirmed", f"값 {r.value}이 인용 문장에 없어요")
    return Located(True, page, None, how)


class PdfPages:
    """PDF 한 쪽의 글(찾기용 모양). 쪽 불분명 줄의 쪽을 정할 때만 연다(pdf_page). 조각을 만들 때와 같은 쪽 읽기
    (data/policy_pdf.read_page: 2단·표 칸)를 쓴다. pdfplumber extract_text로는 2단 편집의 통원 한도 문장이 잡히지 않았다.
    문서 목록(documents.json)의 file로 열고, 파일이 없거나 못 읽는 쪽은 None(그 줄은 그대로 쪽 불분명으로 건다)."""

    def __init__(self, documents: dict[str, dict], root: Path = ROOT):
        self.documents, self.root = documents, root
        self.pdfs: dict = {}
        self.texts: dict[tuple[str, int], str | None] = {}

    def __call__(self, doc_id: str, page: int) -> str | None:
        if (doc_id, page) not in self.texts:
            self.texts[doc_id, page] = self._read(doc_id, page)
        return self.texts[doc_id, page]

    def _read(self, doc_id: str, page: int) -> str | None:
        import pdfplumber  # 여기서만 쓴다(테스트 대부분은 PDF 없이 돈다)
        from data.policy_pdf import Table, read_page

        if doc_id not in self.pdfs:
            file = (self.documents.get(doc_id) or {}).get("file")
            path = (Path(file) if Path(file).is_absolute() else self.root / file) if file else None
            try:
                self.pdfs[doc_id] = pdfplumber.open(path) if path and path.exists() else None
            except Exception:  # noqa: BLE001  깨진 PDF면 쪽을 정하지 않고 건다
                self.pdfs[doc_id] = None
        pdf = self.pdfs[doc_id]
        if pdf is None or not 1 <= page <= len(pdf.pages):
            return None
        try:
            blocks = read_page(pdf, page).blocks
        except Exception:  # noqa: BLE001
            return None
        return norm(" ".join(" ".join(" ".join(row) for row in b.rows) if isinstance(b, Table) else b.text for b in blocks))

    def close(self) -> None:
        for pdf in self.pdfs.values():
            if pdf is not None:
                pdf.close()
        self.pdfs.clear()


def _page_occurrences(rx: re.Pattern, occs: list[Occ], doc_id: str, page_text: PageText) -> list[tuple[int, str, str]] | None:
    """틀이 나온 곳을 PDF 쪽 글에서 다시 찾는다: (쪽, 나온 글, 바로 앞 글). 조각이 걸친 쪽만 읽는다.
    조각에서 찾은 곳(occs)과 하나하나 맞아야 한다(횟수·글이 같고 쪽이 그 조각 범위 안). 안 맞으면 None: PDF를 믿지 않는다."""
    out = []
    for p in sorted({p for o in occs for p in range(o.start, o.end + 1)}):
        text = page_text(doc_id, p)
        if text is None:
            return None
        out += [(p, m.group(0), text[max(0, m.start() - 12):m.start()]) for m in rx.finditer(text)]
    if len(out) != len(occs) or any(not o.start <= p <= o.end or t != o.text for (p, t, _), o in zip(out, occs)):
        return None
    return out


def pdf_page(r: RuleRow, rx: re.Pattern, old: list[Occ], new: list[Occ], new_doc_id: str,
             page_text: PageText | None) -> int | None:
    """조각 쪽으로 못 정한 줄(쪽 차이가 곳마다 다름)의 새 판 쪽을 PDF 쪽 글로 정한다. 못 정하면 None.

    글이 같고 쪽 경계만 옮겨진 경우다(10/28 26.05판: 26.07판 p.91~92 조각이 p.90 한 쪽에 들어감). 옛·새 PDF에서 틀이
    나온 곳을 쪽 단위로 차례대로 짝짓고, 옛 근거 쪽에 있던 곳의 새 쪽을 쓴다. 옛 근거 쪽에 같은 문장이 둘 이상이고
    새 쪽이 갈리면(보상 조항 단서와 면책 호) 조항의 호 번호('15호' → 바로 앞 '15.')로 고르고, 그래도 못 고르면 None."""
    if page_text is None:
        return None
    olds = _page_occurrences(rx, old, r.evidence.doc_id, page_text)
    news = _page_occurrences(rx, new, new_doc_id, page_text)
    if olds is None or news is None:
        return None
    pairs = [(o, n) for o, n in zip(olds, news) if o[0] == r.evidence.page_pdf]
    if len({n[0] for _, n in pairs}) > 1:
        item = re.findall(r"(\d+)호", r.evidence.article or "")
        mark = re.compile(rf"(?<!\d){item[-1]}\.$") if item else None
        pairs = [(o, n) for o, n in pairs if mark and mark.search(o[2]) and mark.search(n[2])]
    pages = {n[0] for _, n in pairs}
    return pages.pop() if len(pages) == 1 else None


def _distance(o: Occ, page: int) -> int:
    return 0 if o.start <= page <= o.end else min(abs(o.start - page), abs(o.end - page))


def page_shift(rows: list[RuleRow], chunks_by_doc: dict[str, list[Chunk]], new_chunks: list[Chunk]) -> int:
    """판 전체의 쪽 차이(새 쪽 - 옛 쪽). 옛 문서와 새 판에서 글자 그대로 한 번씩만 나오는 인용으로 잰다."""
    diffs = []
    for r in rows:
        q = norm(r.evidence.quote)
        rx = quote_regex(r.evidence.quote)
        old = [o for o in occurrences(rx, chunks_by_doc.get(r.evidence.doc_id, [])) if o.text == q]
        new = [o for o in occurrences(rx, new_chunks) if o.text == q]
        if len(old) == 1 and len(new) == 1:
            diffs.append(new[0].start - old[0].start)
    return round(statistics.median(diffs)) if diffs else 0


# ---------------------------------------------------------------------------
# 규칙 옮기기와 자동 확인
# ---------------------------------------------------------------------------

@dataclass
class Draft:
    row: RuleRow                # 새 판 줄. 통과면 verified·자동확인, 걸리면 draft
    source_id: str              # 옮겨 온 옛 줄 id
    passed: bool
    reason: str | None = None   # 걸린 이유 코드(REASONS)
    detail: str = ""


@dataclass
class Flag:
    """걸린 줄 하나."""
    rule_id: str
    source_id: str
    reason: str
    detail: str


@dataclass
class VersionFlag:
    """판 단위로 걸린 것 하나(줄이 아니라 판 전체에 붙는다)."""
    reason: str                 # VERSION_REASONS의 키
    detail: str


@dataclass
class DraftCheck:
    """draft_rules()가 돌려주는 자동 확인 결과."""
    doc_id: str
    source_doc_id: str
    passed: bool                                    # 모든 줄이 통과하고 판 확인도 걸린 것이 없나 → 금액까지 답함
    rows: int                                       # 옮긴 줄 수
    flagged: list[Flag] = field(default_factory=list)    # 걸린 줄 목록 → 사람은 이것만 확인
    version_flags: list[VersionFlag] = field(default_factory=list)   # 판 단위로 걸린 것(조항 추가·변경, 표지 불일치)
    written_to: str | None = None                   # 쓴 파일. 통과면 rules/rule_table.csv, 걸리면 rules/drafts/<doc_id>.csv

    def summary(self) -> str:
        if self.passed:
            tail = "모두 자동 확인 통과 → 금액까지 답해요"
        elif self.flagged:
            tail = f"{len(self.flagged)}줄이 걸림" + (f", 판 확인 {len(self.version_flags)}건" if self.version_flags else "") \
                + " → 금액은 보류하고 근거·주의점만 답해요"
        else:
            tail = f"줄은 모두 통과했지만 판 확인 {len(self.version_flags)}건이 걸림 → 금액은 보류하고 근거·주의점만 답해요"
        head = f"{self.doc_id}: {self.source_doc_id}의 규칙 {self.rows}줄을 옮겨 {tail}"
        lines = [head] + [f"  판 확인 {VERSION_REASONS[f.reason]}: {f.detail}" for f in self.version_flags] \
            + [f"  걸림 {f.rule_id:34} {REASONS[f.reason][0]}: {f.detail}" for f in self.flagged]
        if self.written_to:
            lines.append(f"쓴 파일: {self.written_to}")
        return "\n".join(lines)


def _compact(s: str | None) -> str:
    return re.sub(r"\s+", "", s or "")


def source_version(new: PolicyVersion, versions: list[PolicyVersion], rules: list[RuleRow]) -> PolicyVersion:
    """같은 보험사·상품 계열·세대에서 규칙표에 약관 줄이 있는 판 중 판매 시작이 새 판과 가장 가까운 판(같으면 뒤 판).
    새 판과 문장이 가장 비슷할 판이다. 사용자가 들고 오는 판은 대개 지금 판보다 예전 판이라 '가장 최근'이 아니다."""
    # 자동 확인만 된 판은 원본으로 쓰지 않는다(사람 확인 없이 자동 확인이 대를 이어 가지 않게).
    policy = [r for r in rules if r.layer == "policy"]
    auto = {d for r in policy if r.checked_by == AUTO_CHECKER for d in r.doc_ids}
    with_rules = {d for r in policy for d in r.doc_ids} - auto
    same = [v for v in versions if v.doc_id != new.doc_id and v.doc_id in with_rules and v.generation == new.generation
            and _compact(v.insurer) == _compact(new.insurer) and _compact(v.line) == _compact(new.line)]
    if not same:
        raise ValueError(f"{new.doc_id}와 같은 상품 계열·{new.generation}세대에 사람이 확인한 규칙표가 있는 판이 없어 옮길 규칙이 없어요")
    if new.sale_from is None:
        return max(same, key=lambda v: (v.sale_from or date.min, v.doc_id))
    return min(same, key=lambda v: (abs(((v.sale_from or date.min) - new.sale_from).days), -(v.sale_from or date.min).toordinal()))


def new_rule_id(old_id: str, new_doc_id: str) -> str:
    return f"{VERSION_TAIL_RE.sub('', old_id)}_V{new_doc_id.rsplit('_', 1)[-1]}"


def base_note(note: str | None) -> str | None:
    """옛 줄 note에서 사람이 쓴 메모만 남긴다. 옮긴 줄을 또 옮길 때 표시·'← 옛 줄'이 대를 이어 쌓이지 않게."""
    if not note:
        return None
    if " / 옛 메모: " in note:
        return note.split(" / 옛 메모: ", 1)[1] or None
    return None if re.match(r"^(\[[^\]]+\]\s*)+← ", note) else note


def _note(mark: str, source_id: str, source_doc: str, detail: str, old_note: str | None) -> str:
    """'[표시] ← 옛 줄 (옮겨 온 판): 자세히 / 옛 메모: 사람이 쓴 메모'. accept가 옮겨 온 판을 여기서 읽는다."""
    out = f"{mark} ← {source_id} ({source_doc})" + (f": {detail}" if detail else "")
    kept = base_note(old_note)
    return out + (f" / 옛 메모: {kept}" if kept else "")


def make_drafts(new_doc_id: str, rules: list[RuleRow], versions: list[PolicyVersion], chunks_by_doc: dict[str, list[Chunk]],
                documents: dict[str, dict], source_doc_id: str | None = None,
                page_text: PageText | None = None) -> tuple[str, list[Draft]]:
    """같은 세대 기존 판의 줄을 새 판으로 옮기고 줄마다 자동 확인한다. 파일은 쓰지 않는다. (원본 판 doc_id, 줄들).
    chunks_by_doc: 문서 id → 조각. 새 판·옛 줄 근거 문서·기준 문서의 조각을 여기서 꺼낸다.
    page_text: 주면 쪽 불분명 줄을 PDF 쪽 글로 다시 본다(draft_rules는 PdfPages를 넘김). 없으면 조각만 본다."""
    by_id = {v.doc_id: v for v in versions}
    if new_doc_id not in by_id:
        raise ValueError(f"{new_doc_id}가 판 목록(policy_versions.json)에 없어요. 읽고 등록하는 단계를 먼저 해요")
    new = by_id[new_doc_id]
    new_chunks = chunks_by_doc.get(new_doc_id, [])
    if not new_chunks:
        raise ValueError(f"{new_doc_id}의 조각이 chunks.jsonl에 없어요. 읽고 등록하는 단계를 먼저 해요")
    if any(new_doc_id in r.doc_ids for r in rules):
        raise ValueError(f"규칙표에 이미 {new_doc_id} 줄이 있어요")
    if source_doc_id is not None:
        if source_doc_id == new_doc_id or source_doc_id not in by_id:
            raise ValueError(f"옮겨 올 판 {source_doc_id}가 판 목록에 없거나 새 판과 같아요")
        src = by_id[source_doc_id]
    else:
        src = source_version(new, versions, rules)
    if src.generation != new.generation:
        raise ValueError(f"세대가 달라요: {src.doc_id}({src.generation}세대) → {new_doc_id}({new.generation}세대)")
    source_rows = [r for r in rules if src.doc_id in r.doc_ids]
    policy_rows = [r for r in source_rows if r.layer == "policy"]
    if not policy_rows:
        raise ValueError(f"{src.doc_id}에 약관 규칙 줄이 없어요")
    offset = (documents.get(new_doc_id) or {}).get("page_offset")

    def printed(page: int) -> str | None:
        return str(page - offset) if offset is not None and page - offset >= 1 else None

    def draft(r: RuleRow, page: int | None, quote: str | None, loc: Located) -> Draft:
        """옛 줄을 새 판 한 판짜리 줄로. 값·담보·치료·기간은 그대로. 약관 줄은 근거를 새 판 쪽으로, 기준 줄(page=None)은 그대로."""
        row = r.model_dump()
        reason_text, mark = REASONS[loc.reason] if loc.reason else ("", MARK_AUTO)
        row.update(rule_id=new_rule_id(r.rule_id, new_doc_id), doc_ids=[new_doc_id],
                   status="verified" if loc.passed else "draft", checked_by=AUTO_CHECKER if loc.passed else None,
                   note=_note(mark, r.rule_id, src.doc_id, loc.detail, r.note))
        if page is not None:
            row["evidence"] = Evidence(doc_id=new_doc_id, page_pdf=page, page_printed=printed(page),
                                       article=r.evidence.article, quote=quote).model_dump()
        return Draft(RuleRow.model_validate(row), r.rule_id, loc.passed, loc.reason, loc.detail)

    shift = page_shift([r for r in policy_rows if r.evidence.quote], chunks_by_doc, new_chunks)
    drafts: dict[str, Draft] = {}
    located: dict[str, Located] = {}

    # 1. 인용 있는 약관 줄
    for r in policy_rows:
        if r.evidence.quote:
            loc = locate(r, chunks_by_doc.get(r.evidence.doc_id, []), new_chunks, shift, page_text)
            located[r.rule_id] = loc
            drafts[r.rule_id] = draft(r, loc.page, r.evidence.quote if loc.passed else None, loc)

    # 2. 인용이 빈 약관 줄: 같은 쪽·같은 조항의 인용 있는 줄이 모두 통과하고 그 인용 안에 값이 있어야 통과
    for r in policy_rows:
        if r.evidence.quote:
            continue
        sibs = [s for s in policy_rows if s.evidence.quote and s.evidence.doc_id == r.evidence.doc_id
                and s.evidence.page_pdf == r.evidence.page_pdf and s.evidence.article == r.evidence.article]
        failed = [s.rule_id for s in sibs if not located[s.rule_id].passed]
        if not sibs:
            loc = Located(False, max(1, r.evidence.page_pdf + shift), "quote_not_found", "인용이 빈 줄이고 같은 쪽·조항에 인용 있는 줄도 없어요")
        elif failed:
            loc = Located(False, located[failed[0]].page, "sibling_flagged", ", ".join(failed))
        else:
            page = located[sibs[0].rule_id].page - sibs[0].evidence.page_pdf + r.evidence.page_pdf
            if value_in(r, [s.evidence.quote for s in sibs]) is False:
                loc = Located(False, page, "value_unconfirmed", f"값 {r.value}이 같은 쪽·조항의 인용 문장들에 없어요")
            else:
                loc = Located(True, page, None, f"인용 없음, 같은 쪽·조항의 {', '.join(s.rule_id for s in sibs)}로 확인")
        drafts[r.rule_id] = draft(r, loc.page, None, loc)

    # 3. 기준·안내 줄 중 옛 판에 걸리던 줄(예: 금융위 5세대 Q&A). 근거는 바깥 문서라 그대로 두고, 인용이 그 문서에
    #    글자 그대로 있으면 통과한다. 그 기준이 세대 전체에 걸린다는 것은 옛 판 줄을 사람이 대조할 때 확인됐다.
    for r in source_rows:
        if r.layer == "policy":
            continue
        q = norm(r.evidence.quote)
        ok = bool(q) and any(o.text == q for o in occurrences(quote_regex(r.evidence.quote), chunks_by_doc.get(r.evidence.doc_id, [])))
        loc = Located(True, 0, None, "기준 줄, 인용이 기준 문서에 그대로 있어요") if ok else \
            Located(False, 0, "standard_quote_missing", r.evidence.doc_id)
        drafts[r.rule_id] = draft(r, None, None, loc)

    return src.doc_id, [drafts[r.rule_id] for r in source_rows if r.rule_id in drafts]


# ---------------------------------------------------------------------------
# 판 단위 확인: 조항 추가·삭제·변경(인용 밖), 표지 보종·판 이름
# ---------------------------------------------------------------------------

def version_note_path(doc_id: str, drafts_dir: Path = DRAFTS_DIR) -> Path:
    return Path(drafts_dir) / f"{doc_id}{VERSION_NOTE_SUFFIX}"


def article_key(c: Chunk) -> tuple[str, str] | None:
    """조각이 속한 (약관 이름, 조항 이름). 조각 경계 표시를 떼어 조항 하나로 모은다. 조항이 없는 조각(제목·표지)은 None."""
    if not c.article:
        return None
    return _compact(c.section), ARTICLE_TAIL_RE.sub("", _compact(c.article))


def structure_norm(text: str | None) -> str:
    """조항 글 비교용 모양. 띄어쓰기·문장부호·표 칸 구분은 지우고 날짜 예시는 #으로. 금액·횟수·비율 숫자는 남긴다."""
    return re.sub(r"[^가-힣A-Za-z0-9%#]", "", DATE_RE.sub("#", text or ""))


def article_body(c: Chunk, key: tuple[str, str]) -> str:
    """조각 글의 비교용 모양. 조각마다 첫 줄에 되풀이되는 조항 제목은 뺀다(조각 경계가 옮겨지면 제목 위치만 달라지므로)."""
    first, _, rest = (c.text or "").partition("\n")
    if structure_norm(first) == structure_norm(key[1]):
        return structure_norm(rest)
    return structure_norm(c.text)


def article_texts(chunks: list[Chunk]) -> dict[tuple[str, str], tuple[int, str]]:
    """조항 → (첫 쪽, 조항 글 전체). 문서 차례대로 조각 글을 이어 붙인다."""
    out: dict[tuple[str, str], tuple[int, str]] = {}
    for c in sorted(chunks, key=lambda c: (c.page_pdf, c.chunk_id)):
        key = article_key(c)
        if key is None:
            continue
        page, text = out.get(key, (c.page_pdf, ""))
        out[key] = (page, text + article_body(c, key))
    return out


def context_diff(old: str, new: str, limit: int = 3, around: int = 12) -> str:
    """두 글의 다른 곳을 앞뒤 글자와 함께. 조항 글은 길어서 다른 글자만 보이면('9' → '8') 사람이 어디인지 모른다."""
    ops = [op for op in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes() if op[0] != "equal"]
    parts = []
    for tag, i1, i2, j1, j2 in ops[:limit]:
        a = old[max(0, i1 - around):i2 + around]
        b = new[max(0, j1 - around):j2 + around]
        parts.append(f"'{a}' → '{b}'" if tag == "replace" else (f"'{a}' 빠짐" if tag == "delete" else f"'{b}' 더해짐"))
    return "; ".join(parts) + (f" 외 {len(ops) - limit}곳" if len(ops) > limit else "")


def sections_at(chunks: list[Chunk], page: int) -> set[str]:
    return {_compact(c.section) for c in chunks if c.section and c.page_pdf <= page <= (c.page_pdf_end or c.page_pdf)}


def _article_names(keys, texts, limit: int = 5) -> str:
    names = [f"{k[1]} (p.{texts[k][0]})" for k in keys]
    return ", ".join(names[:limit]) + (f" 외 {len(names) - limit}개" if len(names) > limit else "")


def structure_flags(src_doc_id: str, new_doc_id: str, chunks_by_doc: dict[str, list[Chunk]],
                    policy_rows: list[RuleRow]) -> list[VersionFlag]:
    """옛 판과 새 판의 조항 짜임을 견준다. 줄 확인이 보지 않는 곳을 보려는 것이다.
    - 문서 전체에서 조항이 더해지거나 빠졌으면 건다(규칙이 인용하지 않는 조항도).
    - 규칙이 인용하는 특약(약관 이름)에서는 조항 글 전체(날짜 예시 뺌)가 다르면 건다. 인용 조각 밖의 변화를 잡는다."""
    old_chunks, new_chunks = chunks_by_doc.get(src_doc_id, []), chunks_by_doc.get(new_doc_id, [])
    old, new = article_texts(old_chunks), article_texts(new_chunks)
    flags = []
    added = [k for k in new if k not in old]
    removed = [k for k in old if k not in new]
    if added:
        flags.append(VersionFlag("article_added", _article_names(added, new)))
    if removed:
        flags.append(VersionFlag("article_removed", _article_names(removed, old)))
    cited = set()
    for r in policy_rows:
        if r.evidence.doc_id == src_doc_id:
            cited |= sections_at(old_chunks, r.evidence.page_pdf)
    for k in old:
        if k in new and k[0] in cited and old[k][1] != new[k][1]:
            flags.append(VersionFlag("article_changed", f"{k[1]} (새 판 p.{new[k][0]}): {context_diff(old[k][1], new[k][1])}"))
    return flags


def read_cover(pdf_path: Path, pages: int = COVER_PAGES) -> tuple[str | None, str | None]:
    """약관 PDF 앞쪽에서 (보종 코드, 판 이름). KB 표지는 1쪽에 '보종 25369'와 '(26.07)'이 있다. 못 읽으면 (None, None)."""
    import pdfplumber  # 여기서만 쓴다(테스트 대부분은 PDF 없이 돈다)

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages[:pages]:
            text = page.extract_text() or ""
            code, label = COVER_CODE_RE.search(text), COVER_LABEL_RE.search(text)
            if code or label:
                return (code.group(1) if code else None), (label.group(1) if label else None)
    return None, None


def cover_flags(new: PolicyVersion, documents: dict[str, dict], root: Path = ROOT) -> list[VersionFlag]:
    """새 판 PDF 표지의 보종·판 이름이 판 목록과 같은지. 읽고 등록하는 단계(data/register.py)가 먼저 보지만,
    비슷한 다른 상품 PDF(유병자·단체 실손 등)는 문장이 거의 같아 줄 확인을 다 통과하므로 여기서 한 번 더 본다."""
    file = (documents.get(new.doc_id) or {}).get("file")
    if not file:
        return [VersionFlag("cover_unreadable", f"문서 목록에 {new.doc_id}의 파일 경로(file)가 없어요")]
    path = Path(file) if Path(file).is_absolute() else root / file
    if not path.exists():
        return [VersionFlag("cover_unreadable", f"{path} 파일이 없어요")]
    try:
        code, label = read_cover(path)
    except Exception as e:  # noqa: BLE001  PDF가 깨졌거나 글자층이 없어도 멈추지 않고 건다
        return [VersionFlag("cover_unreadable", f"{path.name}: {type(e).__name__}: {e}")]
    if label is None:
        return [VersionFlag("cover_unreadable", f"{path.name} 앞 {COVER_PAGES}쪽에 '(YY.MM)' 판 표시가 없어요")]
    bad = []
    if label != new.version_label:
        bad.append(f"판 이름 표지 {label} ≠ 목록 {new.version_label}")
    if new.product_code and code != new.product_code:
        bad.append(f"보종 표지 {code or '없음'} ≠ 목록 {new.product_code}")
    return [VersionFlag("cover_mismatch", f"{path.name}: " + ", ".join(bad))] if bad else []


def version_flags(new_doc_id: str, src_doc_id: str, rules: list[RuleRow], chunks_by_doc: dict[str, list[Chunk]],
                  documents: dict[str, dict], versions: list[PolicyVersion], *, check_cover: bool = True,
                  root: Path = ROOT) -> list[VersionFlag]:
    """판 단위 확인 전부. check_cover=False면 표지는 보지 않는다(PDF 없이 조각만으로 시험할 때)."""
    policy_rows = [r for r in rules if r.layer == "policy" and src_doc_id in r.doc_ids]
    flags = structure_flags(src_doc_id, new_doc_id, chunks_by_doc, policy_rows)
    if check_cover:
        new = next((v for v in versions if v.doc_id == new_doc_id), None)
        if new is None:
            raise ValueError(f"{new_doc_id}가 판 목록(policy_versions.json)에 없어요")
        flags += cover_flags(new, documents, root)
    return flags


def version_note_text(result: "DraftCheck") -> str:
    lines = [f"{result.doc_id}: 판 단위 확인에 걸린 것 {len(result.version_flags)}건 (옮겨 온 판 {result.source_doc_id})",
             "줄 확인은 규칙이 인용하는 조각만 보므로, 아래는 사람이 원문에서 확인해야 해요.",
             "문제가 없으면 이 파일을 지운 뒤 accept해요. 문제가 있으면 걸린 줄처럼 rules/drafts/<doc_id>.csv를 고쳐요.", ""]
    lines += [f"- {VERSION_REASONS[f.reason]}: {f.detail}" for f in result.version_flags]
    return "\n".join(lines) + "\n"


def check_result(doc_id: str, source_doc_id: str, drafts: list[Draft],
                 version_flags: list[VersionFlag] | None = None) -> DraftCheck:
    flagged = [Flag(d.row.rule_id, d.source_id, d.reason, d.detail) for d in drafts if not d.passed]
    vflags = list(version_flags or [])
    return DraftCheck(doc_id, source_doc_id, not flagged and not vflags, len(drafts), flagged, vflags)


def draft_rules(doc_id: str, *, write: bool = True, source_doc_id: str | None = None, check_cover: bool = True,
                read_pages: bool = True,
                rules_path: Path = RULES_PATH, drafts_dir: Path = DRAFTS_DIR, chunks_path: Path = CHUNKS_PATH,
                versions_path: Path = VERSIONS_PATH, documents_path: Path = DOCUMENTS_PATH) -> DraftCheck:
    """③단계: 새 판(doc_id) 규칙을 같은 세대 기존 판에서 옮기고 자동 확인한다.

    통과 → rule_table.csv에 붙임(금액까지 답함). 걸림 → rules/drafts/<doc_id>.csv에 따로 둠(금액 보류).
    줄은 모두 통과했는데 판 단위 확인(조항 추가·변경, 표지)에 걸리면 줄은 verified 그대로 drafts에 두고
    rules/drafts/<doc_id>_판확인.txt에 걸린 내용을 적는다. 사람이 읽고 그 파일을 지워야 accept가 된다.
    write=False면 확인만 하고 파일은 쓰지 않는다. 앞 단계 결과가 없으면 ValueError(무엇이 없는지 한국어로).
    이미 규칙표에 그 판 줄이 있거나 drafts 파일이 있으면(사람이 고치는 중일 수 있어) 덮어쓰지 않고 ValueError.
    check_cover=False면 표지는 보지 않는다(PDF 없이 조각만으로 시험할 때). read_pages=False면 쪽 불분명 줄을
    PDF 쪽 글로 다시 보지 않고 그대로 건다."""
    rules = load_rule_table(rules_path)
    pending = drafts_path(doc_id, drafts_dir)
    if write and pending.exists():
        raise ValueError(f"{pending}가 이미 있어요(걸린 줄 확인 중). 다 고쳤으면 accept, 처음부터 다시 하려면 그 파일을 지워요")
    versions, chunks_by_doc = load_versions(versions_path), load_chunks_by_doc(chunks_path)
    documents = load_documents(documents_path)
    pages = PdfPages(documents) if read_pages else None
    try:
        src, drafts = make_drafts(doc_id, rules, versions, chunks_by_doc, documents, source_doc_id, page_text=pages)
    finally:
        if pages:
            pages.close()
    vflags = version_flags(doc_id, src, rules, chunks_by_doc, documents, versions, check_cover=check_cover)
    result = check_result(doc_id, src, drafts, vflags)
    if not write:
        return result
    new_cells = [row_to_csv(d.row) for d in drafts]
    if result.passed:
        write_table_cells(read_table_cells(rules_path) + new_cells, rules_path)
        result.written_to = str(rules_path)
    else:
        write_table_cells(new_cells, pending, bom=True)
        result.written_to = str(pending)
        note = version_note_path(doc_id, drafts_dir)
        if result.version_flags:
            note.write_text(version_note_text(result), encoding="utf-8")
        elif note.exists():
            note.unlink()
    return result


def version_state(doc_id: str, rules: list[RuleRow] | None = None, drafts_dir: Path = DRAFTS_DIR) -> str | None:
    """그 판의 규칙 상태. 답변이 한 줄을 붙일지 정할 때 쓴다.
    - auto_checked: 규칙표에 있고 자동 확인으로 들어간 줄이 있음 → '새로 들여온 약관이라 자동 확인만 된 상태'
    - checked: 규칙표에 있고 모두 사람이 확인함
    - held: 규칙표에 없고 rules/drafts/에 걸린 줄을 확인 중 → 금액 보류
    - None: 규칙 줄이 없음(새 판이 아니거나 아직 ③단계 전)
    규칙표에 그 판 draft 줄이 섞여 있으면(손으로 넣은 경우) 계산이 CalcNotSupported로 멈추므로 held로 본다."""
    rules = load_rule_table(RULES_PATH) if rules is None else rules
    mine = [r for r in rules if doc_id in r.doc_ids and r.layer == "policy"]
    if mine and any(r.status == "draft" for r in rules if doc_id in r.doc_ids):
        return "held"
    if mine:
        return "auto_checked" if any(r.checked_by == AUTO_CHECKER for r in mine) else "checked"
    return "held" if drafts_path(doc_id, drafts_dir).exists() else None


SOURCE_RE = re.compile(r"← [A-Z0-9_]+ \(([A-Z0-9]+(?:_[A-Z0-9]+)+)\)")


def accept_drafts(doc_id: str, rules_path: Path = RULES_PATH, drafts_dir: Path = DRAFTS_DIR) -> list[str]:
    """rules/drafts/<doc_id>.csv의 줄이 모두 verified(checked_by까지)면 규칙표로 옮기고 drafts 파일·대조표를 지운다.
    옮기지 못하는 이유(아직 안 된 줄, 빠진 줄, 다른 판 줄, 남아 있는 판 확인 파일)를 돌려준다. 있으면 아무것도 바꾸지 않는다."""
    pending = drafts_path(doc_id, drafts_dir)
    if not pending.exists():
        raise ValueError(f"{pending}가 없어요")
    rows = load_rule_table(pending)
    rules = load_rule_table(rules_path)
    problems = [f"{r.rule_id}: 아직 verified·checked_by가 아니에요" for r in rows if r.status != "verified" or not r.checked_by]
    note = version_note_path(doc_id, drafts_dir)
    if note.exists():
        problems.append(f"{note.name}: 판 단위 확인에 걸린 것이 남아 있어요. 읽고 문제없으면 그 파일을 지운 뒤 다시 accept해요")
    problems += [f"{r.rule_id}: 적용 판이 {doc_id} 하나가 아니에요" for r in rows if r.doc_ids != [doc_id]]
    # 사람이 고치다 줄을 지웠으면(예: 통원 한도 줄) 한도 없이 계산되므로, 옮겨 온 판의 줄이 모두 있는지 본다.
    src_docs = {m.group(1) if m else None for r in rows for m in [SOURCE_RE.search(r.note or "")]}
    if len(src_docs) != 1 or None in src_docs:
        problems.append("메모의 '← 옛 줄'로 옮겨 온 판을 하나로 정하지 못했어요")
    else:
        src = src_docs.pop()
        have = {r.rule_id for r in rows}
        problems += [f"{new_rule_id(r.rule_id, doc_id)}: 옮겨 온 판 {src}의 {r.rule_id}에 해당하는 줄이 없어요"
                     for r in rules if src in r.doc_ids and new_rule_id(r.rule_id, doc_id) not in have]
    if problems:
        return problems
    # 엑셀에 열려 있으면 지우기가 실패해 '규칙표엔 들어갔는데 drafts도 남은' 상태가 된다. 먼저 이름을 바꿔 잠금을 확인한다.
    moved = []
    try:
        for f in (pending, sheet_path(doc_id, drafts_dir)):
            if f.exists():
                tmp = f.with_name(f.name + ".accepting")
                f.rename(tmp)
                moved.append((f, tmp))
    except OSError as e:
        for f, tmp in moved:
            tmp.rename(f)
        return [f"{e.filename}를 옮길 수 없어요(엑셀 등에서 열려 있으면 닫아 주세요): {e.strerror}"]
    try:
        write_table_cells(read_table_cells(rules_path) + read_table_cells(moved[0][1]), rules_path)
    except Exception:
        for f, tmp in moved:
            tmp.rename(f)
        raise
    for _, tmp in moved:
        tmp.unlink()
    return []


# ---------------------------------------------------------------------------
# 걸린 줄 돕기: 원문 대조표, 대조 반영, LLM으로 다시 뽑기(사람 확인 전 참고값)
# ---------------------------------------------------------------------------

def sheet_rows(rules: list[RuleRow], doc_id: str, documents: dict[str, dict], only_flagged: bool = True) -> list[dict[str, str]]:
    """새 판 줄을 지난번 대조표 모양으로. 기본은 걸린 줄(draft)만. 노란 칸(①~③·결과·대조자·대조 메모)은 비워 둔다."""
    out = []
    rows = [r for r in rules if doc_id in r.doc_ids and (r.status == "draft" or not only_flagged)]
    for n, r in enumerate(rows, 1):
        c = row_to_csv(r)
        out.append({
            "번호": str(n), "rule_id": r.rule_id, "적용 판": c["doc_ids"], "담보": c["coverage"], "치료": c["treatments"],
            "무엇(param)": r.param, "값": c["value"], "단위": r.unit, "기간": c["period"], "시행 시작": c["visit_from"],
            "시행 끝": c["visit_to"], "근거 문서": r.evidence.doc_id,
            "원문 파일": (documents.get(r.evidence.doc_id) or {}).get("file", ""),
            "PDF 쪽": c["evidence_page_pdf"], "인쇄 쪽": c["evidence_page_printed"], "조항": c["evidence_article"],
            "인용": c["evidence_quote"], "규칙 담당 메모": c["note"],
            **{k: "" for k in SHEET_COLUMNS[18:]},
        })
    return out


def write_sheet(rows: list[dict[str, str]], path: Path) -> None:
    """엑셀에서 바로 열리게 BOM 있는 UTF-8 CSV로 쓴다."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(rows)


def _same_value(a: str, b: str) -> bool:
    """엑셀을 거치면 true → TRUE, 3500000 → 3,500,000처럼 바뀌어도 같은 값으로 본다."""
    a, b = a.strip().replace(",", ""), b.strip().replace(",", "")
    if a.lower() == b.lower():
        return True
    try:
        return float(a) == float(b)
    except ValueError:
        return False


def apply_sheet(cells: list[dict[str, str]], sheet: list[dict[str, str]]) -> tuple[list[str], list[str]]:
    """대조 결과가 '맞음'이고 대조자가 있는 draft 줄을 verified·checked_by로. (바꾼 줄, 그대로 둔 줄과 이유). cells를 고친다.
    대조표에 같은 rule_id가 두 번 나오면 그 줄은 건드리지 않는다."""
    by_id = {c["rule_id"]: c for c in cells}
    ids = [s.get("rule_id", "").strip() for s in sheet]
    done, left = [], []
    for s in sheet:
        rid, result, who = s.get("rule_id", "").strip(), s.get("결과", "").strip(), s.get("대조자", "").strip()
        c = by_id.get(rid)
        if c is None:
            left.append(f"{rid}: 대상 파일에 없어요")
        elif ids.count(rid) > 1:
            left.append(f"{rid}: 대조표에 두 번 나와요")
        elif c["checked_by"] == AUTO_CHECKER and result in ("다름", "모르겠음"):
            # 자동 확인으로 통과한 줄을 사람이 '다름'으로 보면 다시 걸린 줄로 돌린다(accept 전에 고치게).
            c["status"], c["checked_by"] = "draft", ""
            c["note"] = f"{MARK_HUMAN} {who or '대조자'}: {s.get('대조 메모(다르면 원문 문장)', '').strip()} / {c['note']}"
            left.append(f"{rid}: 자동 확인 줄인데 결과 '{result}' → draft로 돌림")
        elif c["status"] != "draft":
            left.append(f"{rid}: 이미 {c['status']}예요")
        elif result != "맞음" or not who:
            left.append(f"{rid}: 결과 '{result or '빈칸'}', 대조자 '{who or '빈칸'}'")
        elif not (_same_value(s.get("값", ""), c["value"]) and _same_value(s.get("PDF 쪽", ""), c["evidence_page_pdf"])):
            left.append(f"{rid}: 대조표를 만든 뒤 값·쪽이 바뀌었어요. 대조표를 다시 만들어요")
        else:
            c["status"], c["checked_by"] = "verified", who
            done.append(rid)
    return done, sorted(set(left), key=left.index)


def llm_targets(rules: list[RuleRow], doc_id: str) -> list[RuleRow]:
    """LLM으로 다시 뽑아 볼 걸린 줄. 숫자가 아닌 값(true·SUM_INSURED)은 빼요: LLM이 '가입금액' 표시를 숫자로 덮거나
    면책 줄을 false로 바꾸면 안 되니까."""
    return [r for r in rules if r.status == "draft" and doc_id in r.doc_ids and r.layer == "policy"
            and (r.note or "").startswith(LLM_TARGETS) and value_texts(r.value, r.unit) is not None]


LLM_SYSTEM = """보험 약관 조각에서 규칙 하나의 숫자를 찾아 옮겨요.
- 조각에 실제로 적힌 숫자만 옮겨요. 없으면 items를 빈 목록으로 둬요.
- param은 물어본 규칙 종류 그대로 써요.
- 30%는 0.3, 3만원은 30000, 350만원은 3500000, 50회는 50으로 적어요.
- source_id에는 숫자가 나온 조각 번호를 적어요."""


def llm_prompt(r: RuleRow, chunks: list[Chunk]) -> str:
    lines = [
        f"규칙 종류(param): {r.param} (단위 {r.unit})",
        f"담보: {r.coverage or '-'} / 치료: {';'.join(r.treatments) or '모든 치료'} / 기간: {r.period or '-'}",
        f"조항: {r.evidence.article or '-'}",
        "", "조각:",
    ]
    for i, c in enumerate(chunks, 1):
        lines += [f"[{i}] p.{c.page_pdf}" + (f" · {c.article}" if c.article else ""), c.text, ""]
    return "\n".join(lines)


def _value_for(unit: str, x: float):
    if unit in ("krw", "count"):
        return int(round(x)) if abs(x - round(x)) < 1e-9 else x
    return x


def apply_llm(r: RuleRow, page_chunks: list[Chunk], out: ExtractedNumbers) -> RuleRow:
    """LLM 결과를 줄에 넣는다(status는 draft 그대로, 사람이 확인). 그 param 값이 하나로 모이지 않거나 단위에 안 맞으면
    값은 그대로 두고 [LLM 못 찾음]."""
    old_note = re.sub(r"^\[[^\]]+\]\s*", "", r.note or "")
    items = [it for it in out.items if it.param == r.param and 1 <= it.source_id <= len(page_chunks)]
    values = {_value_for(r.unit, it.value) for it in items}
    if len(values) == 1:
        value = values.pop()
        src = page_chunks[items[0].source_id - 1]
        page = r.evidence.page_pdf if src.page_pdf <= r.evidence.page_pdf <= (src.page_pdf_end or src.page_pdf) else src.page_pdf
        data = r.model_dump()
        offset = None if r.evidence.page_printed is None else r.evidence.page_pdf - int(r.evidence.page_printed)
        data["value"] = value
        data["evidence"] = {**data["evidence"], "page_pdf": page,
                            "page_printed": None if offset is None else str(page - offset)}
        data["note"] = f"{MARK_LLM} 값 {r.value} → {value} / {old_note}"
        try:
            return RuleRow.model_validate(data)
        except ValueError:
            pass
    shown = ", ".join(sorted(str(v) for v in values)) or "없음"
    return r.model_copy(update={"note": f"{MARK_LLM_FAILED} LLM 값 {shown} / {old_note}"})


def openai_extract(system: str, user: str) -> ExtractedNumbers:
    """OpenAI 구조화 출력(strict)으로 ExtractedNumbers를 받는다. 이 파일에서 비용이 드는 곳은 여기 하나다."""
    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    load_dotenv(ROOT / ".env")
    llm = ChatOpenAI(model=LLM_MODEL, temperature=0, seed=0)
    structured = llm.with_structured_output(ExtractedNumbers, method="json_schema", strict=True, include_raw=True)
    out = structured.invoke([("system", system), ("human", user)])
    if out.get("parsing_error") is not None or out.get("parsed") is None:
        raise ValueError(f"LLM 구조화 출력을 읽지 못했어요: {out.get('parsing_error')}")
    return out["parsed"]


def run_llm(rules: list[RuleRow], doc_id: str, chunks: list[Chunk], extract=openai_extract) -> tuple[list[RuleRow], Exception | None]:
    """걸린 줄마다 짐작한 쪽 앞뒤의 그 판 조각을 보여 주고 값을 뽑는다. 줄 하나에 호출 한 번.
    호출이 실패하면 거기서 멈추고 (그때까지 뽑은 줄, 오류)를 돌려준다. 이미 돈을 낸 결과를 버리지 않게."""
    chunks = [c for c in chunks if c.doc_id == doc_id]
    out = []
    for r in llm_targets(rules, doc_id):
        p = r.evidence.page_pdf
        near = [c for c in chunks if c.page_pdf <= p + LLM_PAGE_MARGIN and (c.page_pdf_end or c.page_pdf) >= p - LLM_PAGE_MARGIN]
        if not near:
            out.append(r.model_copy(update={"note": f"{MARK_LLM_FAILED} p.{p} 앞뒤에 조각이 없어요 / {r.note}"}))
            continue
        try:
            answer = extract(LLM_SYSTEM, llm_prompt(r, near))
        except Exception as e:  # noqa: BLE001  (네트워크·한도 등 무엇이든 그때까지 결과는 남긴다)
            return out, e
        out.append(apply_llm(r, near, answer))
    return out, None


# ---------------------------------------------------------------------------
# 명령
# ---------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="새 판 규칙표 만들고 자동 확인")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("check", "자동 확인만(파일 그대로)"), ("run", "자동 확인 후 규칙표 또는 rules/drafts/에 씀")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("doc_id")
        p.add_argument("--from", dest="source", help="옮겨 올 판(기본: 같은 계열·세대에서 판매 시작이 가장 가까운 판)")
        p.add_argument("--no-cover", action="store_true", help="표지 보종·판 이름 대조를 건너뜀(PDF 없이 조각만 있을 때)")
    sub.add_parser("state", help="그 판의 규칙 상태").add_argument("doc_id")
    p = sub.add_parser("sheet", help="걸린 줄 원문 대조표 CSV")
    p.add_argument("doc_id")
    p.add_argument("--all", action="store_true", help="통과한 줄도 넣음")
    p.add_argument("-o", "--out", help="저장할 곳(기본: rules/drafts/<doc_id>_대조표.csv)")
    sub.add_parser("apply", help="대조표의 '맞음' 줄을 rules/drafts/ 파일에서 verified로").add_argument("sheet")
    p = sub.add_parser("llm", help="걸린 줄을 LLM으로 다시 뽑는다(사람 확인 전 참고값)")
    p.add_argument("doc_id")
    p.add_argument("--yes", action="store_true", help="실제로 부른다(비용)")
    sub.add_parser("accept", help="rules/drafts/ 파일이 모두 verified면 규칙표로 옮긴다").add_argument("doc_id")
    a = ap.parse_args(argv)

    if a.cmd in ("check", "run"):
        result = draft_rules(a.doc_id, write=a.cmd == "run", source_doc_id=a.source, check_cover=not a.no_cover)
        print(result.summary())
        if a.cmd == "check":
            print("(파일은 그대로예요. 쓰려면 run)")
        elif result.version_flags:
            print(f"판 확인 내용: {version_note_path(a.doc_id)} (읽고 문제없으면 지운 뒤 accept)")
        return 0

    if a.cmd == "state":
        print(version_state(a.doc_id) or "없음")
        return 0

    if a.cmd == "accept":
        problems = accept_drafts(a.doc_id)
        if problems:
            print(f"{a.doc_id}: 아래 이유로 옮기지 않았어요")
            for s in problems:
                print(f"  {s}")
            return 1
        print(f"{a.doc_id} 줄을 규칙표로 옮기고 {drafts_path(a.doc_id)}를 지웠어요. 이제 금액까지 답해요")
        return 0

    if a.cmd == "apply":
        try:
            with open(a.sheet, encoding="utf-8-sig", newline="") as f:
                sheet = list(csv.DictReader(f))
        except UnicodeDecodeError:
            print(f"{a.sheet}가 UTF-8이 아니에요. 엑셀에서는 'CSV UTF-8(쉼표로 분리)'로 저장하세요")
            return 1
        doc_ids = {d for s in sheet for d in s.get("적용 판", "").split(";") if d}
        if len(doc_ids) != 1:
            print(f"대조표의 '적용 판'이 한 판이 아니에요: {sorted(doc_ids)}")
            return 1
        pending = drafts_path(doc_ids.pop())
        if not pending.exists():
            print(f"{pending}가 없어요. 걸린 줄이 있는 판의 대조표만 반영해요")
            return 1
        cells = read_table_cells(pending)
        before = [dict(c) for c in cells]
        done, left = apply_sheet(cells, sheet)
        if cells != before:
            write_table_cells(cells, pending)
        print(f"{pending}: verified로 바꾼 줄 {len(done)}개, 그대로 둔 줄 {len(left)}개")
        for s in left:
            print(f"  {s}")
        return 0

    pending = drafts_path(a.doc_id)
    if not pending.exists():
        print(f"{pending}가 없어요. 걸린 줄이 있는 판만 이 명령을 써요")
        return 1
    rows = load_rule_table(pending)

    if a.cmd == "sheet":
        out = Path(a.out) if a.out else sheet_path(a.doc_id)
        if out.resolve() in (pending.resolve(), RULES_PATH.resolve()):
            print(f"{out}는 규칙 줄 파일이에요. 대조표는 다른 이름으로 저장해요")
            return 1
        sheet = sheet_rows(rows, a.doc_id, load_documents(), only_flagged=not a.all)
        write_sheet(sheet, out)
        print(f"{out}에 {len(sheet)}줄. 노란 칸(①~③·결과·대조자·대조 메모)을 채워 돌려받은 뒤 apply로 반영해요")
        return 0

    if a.cmd == "llm":
        targets = llm_targets(rows, a.doc_id)
        print(f"{a.doc_id}: LLM으로 다시 뽑을 줄 {len(targets)}개 → 호출 {len(targets)}번({LLM_MODEL})")
        for r in targets:
            print(f"  {r.rule_id:34} p.{r.evidence.page_pdf:<4} {r.note}")
        if not a.yes or not targets:
            if targets:
                print("(부르지 않았어요. 호출 수를 단톡방에 알린 뒤 --yes로 불러요)")
            return 0
        done, error = run_llm(rows, a.doc_id, load_chunks_by_doc().get(a.doc_id, []))
        new_rows = {r.rule_id: r for r in done}
        if new_rows:
            cells = [row_to_csv(new_rows[c["rule_id"]]) if c["rule_id"] in new_rows else c for c in read_table_cells(pending)]
            write_table_cells(cells, pending)
        for r in done:
            print(f"  {r.rule_id:34} {r.value!s:>10} p.{r.evidence.page_pdf:<4} {r.note}")
        if error is not None:
            print(f"{len(done)}줄까지 저장하고 멈췄어요: {error}. 다시 돌리면 남은 줄만 불러요")
            return 1
        print("LLM 값은 참고값이에요. 사람이 원문과 대조해 verified·checked_by로 바꾼 뒤 accept해요")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
