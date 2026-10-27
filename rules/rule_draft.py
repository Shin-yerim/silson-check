"""새 판 규칙표 초안과 검증 (새 판 자동 등록 4·5단계, 10/27 역할 분담).

흐름에서의 자리: 수집(PDF) → 읽기·등록(chunks.jsonl·documents.json·policy_versions.json에 새 판, supported=false)
→ **규칙표 초안(draft)** → **사람이 원문 대조(verified)** → **판을 supported=true로** → 기존 answer() 흐름.
앞 단계와는 파일로만 주고받는다. 새 판의 조각(chunks.jsonl)·문서 목록(documents.json)·판 목록(policy_versions.json)을 읽고,
rules/rule_table.csv에 새 판 줄을 붙인다.

    python rules/rule_draft.py draft KB_4G_2510            같은 세대 기존 판 줄을 옮긴 초안을 보여 준다(파일은 그대로)
    python rules/rule_draft.py draft KB_4G_2510 --write    rule_table.csv 끝에 status=draft로 붙인다
    python rules/rule_draft.py llm KB_4G_2510              못 찾은 줄의 LLM 호출 수만 센다(부르지 않음)
    python rules/rule_draft.py llm KB_4G_2510 --yes        세어 본 수만큼 실제로 부른다(비용이 들어요)
    python rules/rule_draft.py sheet KB_4G_2510            원문 대조표 CSV를 만든다(지난번 엑셀 대조표와 같은 칸)
    python rules/rule_draft.py apply 대조표.csv             대조 결과 '맞음'인 줄을 verified·checked_by로
    python rules/rule_draft.py promote KB_4G_2510          새 판 줄이 모두 verified면 판 목록에서 supported=true로

초안 줄은 금액에 쓰지 않는다. 판이 supported=false인 동안은 판 고르기가 OOS_VERSION으로 막고,
누가 판을 먼저 supported=true로 바꿔도 draft 줄이 남아 있으면 calc.calculate()가 CalcNotSupported로 멈춘다.

옮기는 방법(줄마다):
  1. 인용 문장(evidence_quote)을 새 판 조각에서 찾는다. 띄어쓰기·표 칸 구분(|)·가운뎃점·쉼표는 무시한다.
     여러 쪽에 같은 문장이 있으면(담보마다 같은 표) 옛 쪽 + 판 전체의 쪽 차이에 가장 가까운 쪽을 고른다.
  2. 문장은 있는데 숫자만 다르면 [숫자 다름]. 값은 옛 판 값 그대로 두고 LLM·사람이 본다.
  3. 인용이 빈 줄은 같은 쪽·같은 조항의 인용 있는 줄(형제 줄)을 따라간다.
  4. 어디서도 못 찾으면 [못 찾음]. 쪽은 쪽 차이로 짐작한 값이다.
  5. 약관이 아닌 기준·안내 줄 중 옛 판에 걸리던 줄(예: 금융위 5세대 Q&A)은 근거를 그대로 두고 [기준 줄]로 옮긴다.
note 맨 앞의 [표시]로 상태를 남긴다. llm 명령은 [숫자 다름]·[못 찾음] 줄만 부른다.
"""

import argparse
import csv
import io
import json
import re
import statistics
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    RULE_TABLE_COLUMNS, Chunk, Evidence, ExtractedNumbers, PolicyVersion, RuleRow, load_rule_table,
)

RULES_PATH = ROOT / "rules/rule_table.csv"
CHUNKS_PATH = ROOT / "data/processed/chunks.jsonl"
DOCUMENTS_PATH = ROOT / "data/processed/documents.json"
VERSIONS_PATH = ROOT / "data/processed/policy_versions.json"

# note 맨 앞 표시. 사람이 대조표에서 보고, llm 명령이 대상을 고른다.
MARK_NUMBER = "[숫자 다름]"
MARK_NOT_FOUND = "[못 찾음]"
MARK_MULTI = "[여러 쪽]"
MARK_STANDARD = "[기준 줄]"
MARK_LLM = "[LLM 추출]"
MARK_LLM_FAILED = "[LLM 못 찾음]"
LLM_TARGETS = (MARK_NUMBER, MARK_NOT_FOUND)

# 새 판 줄 rule_id = 옛 줄 id + _V + 판 doc_id 끝(예: G4_3NB_MSK_DED_FIXED_V2510). 옮긴 줄을 또 옮기면 꼬리를 바꾼다.
VERSION_TAIL_RE = re.compile(r"_V\d{4}$")

# LLM에 보여 줄 쪽 범위(짐작한 쪽 앞뒤). 표가 쪽을 넘어가는 경우가 있어서.
LLM_PAGE_MARGIN = 1

# 인용을 찾을 때 짐작한 쪽에서 이만큼까지만 본다. 5세대는 중증·비중증 표가 10쪽 넘게 떨어져 비슷한 문장이 또 있다.
PAGE_WINDOW = 3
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

def load_chunks(doc_id: str, path: Path = CHUNKS_PATH) -> list[Chunk]:
    with open(path, encoding="utf-8") as f:
        return [c for c in (Chunk.model_validate_json(line) for line in f if line.strip()) if c.doc_id == doc_id]


def load_versions(path: Path = VERSIONS_PATH) -> list[PolicyVersion]:
    with open(path, encoding="utf-8") as f:
        return [PolicyVersion.model_validate(v) for v in json.load(f)]


def load_documents(path: Path = DOCUMENTS_PATH) -> dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return {d["doc_id"]: d for d in json.load(f)}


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
    """규칙표를 글자 그대로 읽는다. 고친 줄 말고는 한 글자도 바꾸지 않고 다시 쓰려고."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_table_cells(cells: list[dict[str, str]], path: Path = RULES_PATH) -> None:
    """규칙표를 쓴다. 지금 파일과 같이 BOM 없는 UTF-8, 줄 끝 LF. 쓴 뒤 load_rule_table()로 약속을 다시 확인한다."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=RULE_TABLE_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(cells)
    old = path.read_bytes() if path.exists() else None
    path.write_text(buf.getvalue(), encoding="utf-8", newline="")
    try:
        load_rule_table(path)
    except ValueError:
        if old is not None:
            path.write_bytes(old)
        raise


# ---------------------------------------------------------------------------
# 인용 문장 찾기
# ---------------------------------------------------------------------------

def norm(text: str | None) -> str:
    """찾기용으로 띄어쓰기·표 칸 구분(|)·가운뎃점·쉼표를 지운다. 인용은 '개선·병변', 원문은 '개선, 병변'처럼 달라서."""
    return re.sub(r"[\s|·ㆍ・,，]+", "", text or "")


def _number_pattern(quote_norm: str) -> re.Pattern:
    """숫자만 달라도 걸리는 정규식. '350만원' → '\\d+만원'."""
    parts = re.split(r"(\d+(?:\.\d+)?)", quote_norm)
    return re.compile("".join(r"\d+(?:\.\d+)?" if i % 2 else re.escape(p) for i, p in enumerate(parts)))


@dataclass
class Hit:
    start: int          # 조각 첫 쪽(PDF)
    end: int            # 조각 끝 쪽(PDF)
    found: str          # 조각에서 찾은 글(찾기용으로 지운 모양)


def find_quote(quote: str, chunks: list[Chunk]) -> tuple[list[Hit], list[Hit]]:
    """(글자 그대로 맞은 곳, 숫자만 다른 곳). 숫자만 다른 곳은 글자 그대로 맞은 곳이 없을 때만 찾는다."""
    q = norm(quote)
    exact = [Hit(c.page_pdf, c.page_pdf_end or c.page_pdf, q) for c in chunks if q in norm(c.text)]
    if exact or not re.search(r"\d", q):
        return exact, []
    pat = _number_pattern(q)
    near = []
    for c in chunks:
        m = pat.search(norm(c.text))
        if m:
            near.append(Hit(c.page_pdf, c.page_pdf_end or c.page_pdf, m.group(0)))
    return [], near


def _distance(h: Hit, page: int) -> int:
    return 0 if h.start <= page <= h.end else min(abs(h.start - page), abs(h.end - page))


def _page_in(h: Hit, expected: int) -> int:
    """조각이 여러 쪽에 걸치면 짐작한 쪽에 가장 가까운 쪽."""
    return min(max(expected, h.start), h.end)


def pick_page(hits: list[Hit], expected: int) -> tuple[Hit, int, list[int]]:
    """짐작한 쪽에 가장 가까운 곳. (고른 곳, 쪽, 같은 거리에 있는 다른 쪽들). 같은 거리면 앞쪽을 고르고 사람이 본다."""
    best = min(_distance(h, expected) for h in hits)
    tied = sorted((h for h in hits if _distance(h, expected) == best), key=lambda h: _page_in(h, expected))
    h = tied[0]
    page = _page_in(h, expected)
    others = sorted({_page_in(x, expected) for x in tied} - {page})
    return h, page, others


# ---------------------------------------------------------------------------
# 초안 만들기
# ---------------------------------------------------------------------------

@dataclass
class Draft:
    row: RuleRow
    source_id: str
    how: str            # quote / sibling / number / not_found / standard
    detail: str = ""


def source_version(new: PolicyVersion, versions: list[PolicyVersion]) -> PolicyVersion:
    """같은 세대의 지원하는 판 중 판매 시작이 가장 늦은 판. 새 판과 가장 비슷할 판이다."""
    same = [v for v in versions if v.generation == new.generation and v.supported and v.doc_id != new.doc_id]
    if not same:
        raise ValueError(f"{new.doc_id}와 같은 {new.generation}세대의 지원하는 판이 없어 옮길 규칙이 없어요")
    return max(same, key=lambda v: (v.sale_from or v.sale_to or date.min, v.doc_id))


def new_rule_id(old_id: str, new_doc_id: str) -> str:
    return f"{VERSION_TAIL_RE.sub('', old_id)}_V{new_doc_id.rsplit('_', 1)[-1]}"


def _note(mark: str, source_id: str, detail: str, old_note: str | None) -> str:
    parts = [f"{mark} " if mark else "", f"← {source_id}"]
    if detail:
        parts.append(f": {detail}")
    if old_note:
        parts.append(f" / 옛 메모: {old_note}")
    return "".join(parts)


def _page_shift(located: list[tuple[RuleRow, Hit]]) -> int:
    """판 전체의 쪽 차이(새 쪽 - 옛 쪽). 한 쪽에서만 맞은 줄로 잰다. 표지·안내 쪽 수가 바뀌면 판마다 달라진다."""
    diffs = [h.start - r.evidence.page_pdf for r, h in located if h.start == h.end]
    return round(statistics.median(diffs)) if diffs else 0


def make_drafts(new_doc_id: str, rules: list[RuleRow], versions: list[PolicyVersion], chunks: list[Chunk],
                documents: dict[str, dict], source_doc_id: str | None = None) -> list[Draft]:
    """같은 세대 기존 판의 줄을 새 판으로 옮긴 초안. 파일은 쓰지 않는다."""
    by_id = {v.doc_id: v for v in versions}
    if new_doc_id not in by_id:
        raise ValueError(f"{new_doc_id}가 판 목록(policy_versions.json)에 없어요. 읽기·등록 단계를 먼저 해요")
    new = by_id[new_doc_id]
    if new.supported:
        raise ValueError(f"{new_doc_id}는 이미 supported=true예요. 규칙 초안은 지원 전 판에만 만들어요")
    if not chunks:
        raise ValueError(f"{new_doc_id}의 조각이 chunks.jsonl에 없어요. 읽기·등록 단계를 먼저 해요")
    if any(new_doc_id in r.doc_ids for r in rules):
        raise ValueError(f"규칙표에 이미 {new_doc_id} 줄이 있어요. 다시 만들려면 그 줄을 먼저 지워요")
    src = by_id[source_doc_id] if source_doc_id else source_version(new, versions)
    if src.generation != new.generation:
        raise ValueError(f"세대가 달라요: {src.doc_id}({src.generation}세대) → {new_doc_id}({new.generation}세대)")
    offset = (documents.get(new_doc_id) or {}).get("page_offset")
    source_rows = [r for r in rules if src.doc_id in r.doc_ids]

    def printed(page: int) -> str | None:
        return str(page - offset) if offset is not None and page - offset >= 1 else None

    # 1. 인용 있는 약관 줄부터 찾는다. 쪽 차이는 한 쪽에서만 맞은 줄로 잰다.
    found: dict[str, tuple[list[Hit], list[Hit]]] = {}
    for r in source_rows:
        if r.layer == "policy" and r.evidence.quote:
            found[r.rule_id] = find_quote(r.evidence.quote, chunks)
    single = [(r, hits[0][0]) for r in source_rows if (hits := found.get(r.rule_id)) and len(hits[0]) == 1]
    shift = _page_shift(single)

    drafts: dict[str, Draft] = {}
    for r in source_rows:
        if r.rule_id not in found:
            continue
        expected = r.evidence.page_pdf + shift
        # 쪽 차이로 짐작한 쪽에서 멀리 떨어진 곳은 다른 담보의 비슷한 표라 쓰지 않는다.
        exact, near = ([h for h in hs if _distance(h, expected) <= PAGE_WINDOW] for hs in found[r.rule_id])
        far = sorted({h.start for hs in found[r.rule_id] for h in hs} - {h.start for h in exact + near})
        if exact or near:
            hit, page, others = pick_page(exact or near, expected)
            how = "quote" if exact else "number"
            mark = MARK_NUMBER if near else (MARK_MULTI if others else "")
            detail = f"새 판 문장 '{hit.found}'" if near else (f"같은 문장이 p.{others}에도 있어 p.{page}를 고름" if others else "")
            quote = r.evidence.quote if exact else None
        else:
            how, page, mark, quote = "not_found", max(1, expected), MARK_NOT_FOUND, None
            detail = f"인용 문장이 없어요. 쪽은 p.{r.evidence.page_pdf}{shift:+d}로 짐작" + (f" (먼 쪽 p.{far}에 비슷한 문장)" if far else "")
        drafts[r.rule_id] = Draft(_copy(r, new_doc_id, page, printed(page), quote, _note(mark, r.rule_id, detail, r.note)),
                                  r.rule_id, how, detail)

    # 2. 인용이 빈 약관 줄은 같은 쪽·같은 조항의 형제 줄을 따라간다.
    for r in source_rows:
        if r.layer != "policy" or r.rule_id in drafts:
            continue
        sibs = [drafts[s.rule_id] for s in source_rows if s.rule_id in drafts and s.evidence.doc_id == r.evidence.doc_id
                and s.evidence.page_pdf == r.evidence.page_pdf and s.evidence.article == r.evidence.article
                and drafts[s.rule_id].how in ("quote", "number")]
        # 형제 줄 중 하나라도 숫자가 달라졌으면 같은 표의 이 줄도 숫자가 달라졌을 수 있다.
        sib = next((s for s in sibs if s.how == "number"), sibs[0] if sibs else None)
        if sib is None:
            page = max(1, r.evidence.page_pdf + shift)
            drafts[r.rule_id] = Draft(_copy(r, new_doc_id, page, printed(page), None,
                                            _note(MARK_NOT_FOUND, r.rule_id, "인용이 빈 줄이고 따라갈 형제 줄도 없어요", r.note)),
                                      r.rule_id, "not_found")
            continue
        page = sib.row.evidence.page_pdf
        mark = MARK_NUMBER if sib.how == "number" else ""
        detail = f"인용 없음, {sib.source_id}와 같은 쪽" + (" (형제 줄 숫자가 달라졌어요)" if mark else "")
        drafts[r.rule_id] = Draft(_copy(r, new_doc_id, page, printed(page), None, _note(mark, r.rule_id, detail, r.note)),
                                  r.rule_id, "number" if mark else "sibling", detail)

    # 3. 기준·안내 줄 중 옛 판에 걸리던 줄. 근거는 바깥 문서라 그대로 두고, 새 판에도 걸리는지는 사람이 정한다.
    for r in source_rows:
        if r.layer == "policy":
            continue
        row = r.model_copy(update={"rule_id": new_rule_id(r.rule_id, new_doc_id), "doc_ids": [new_doc_id],
                                   "status": "draft", "checked_by": None,
                                   "note": _note(MARK_STANDARD, r.rule_id, "새 판에도 이 기준을 적용하는지 확인", r.note)})
        drafts[r.rule_id] = Draft(RuleRow.model_validate(row.model_dump()), r.rule_id, "standard")

    return [drafts[r.rule_id] for r in source_rows if r.rule_id in drafts]


def _copy(r: RuleRow, new_doc_id: str, page: int, page_printed: str | None, quote: str | None, note: str) -> RuleRow:
    """옛 줄을 새 판 한 판짜리 줄로. 값·담보·치료·기간은 그대로, 근거는 새 판 쪽, status는 draft."""
    data = r.model_dump()
    data.update(rule_id=new_rule_id(r.rule_id, new_doc_id), doc_ids=[new_doc_id], status="draft", checked_by=None, note=note,
                evidence=Evidence(doc_id=new_doc_id, page_pdf=page, page_printed=page_printed,
                                  article=r.evidence.article, quote=quote).model_dump())
    return RuleRow.model_validate(data)


def summarize(drafts: list[Draft]) -> str:
    counts = {k: sum(d.how == k for d in drafts) for k in ("quote", "sibling", "number", "not_found", "standard")}
    multi = sum(MARK_MULTI in (d.row.note or "") for d in drafts)
    lines = [f"옮긴 줄 {len(drafts)}개: 인용 찾음 {counts['quote']}(여러 쪽 중 고름 {multi}) · 형제 줄 따라감 {counts['sibling']}"
             f" · 숫자 다름 {counts['number']} · 못 찾음 {counts['not_found']} · 기준 줄 {counts['standard']}"]
    for d in drafts:
        if d.how in ("number", "not_found") or MARK_MULTI in (d.row.note or ""):
            lines.append(f"  {d.row.rule_id:34} p.{d.row.evidence.page_pdf:<4} {d.row.note}")
    targets = sum(d.how in ("number", "not_found") for d in drafts)
    lines.append(f"LLM으로 다시 뽑을 줄(숫자 다름 + 못 찾음): {targets}개 → 호출 {targets}번")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 못 찾은 줄: LLM으로 그 쪽 표에서 값 뽑기
# ---------------------------------------------------------------------------

def llm_targets(rules: list[RuleRow], doc_id: str) -> list[RuleRow]:
    return [r for r in rules if r.status == "draft" and doc_id in r.doc_ids and r.layer == "policy"
            and (r.note or "").startswith(LLM_TARGETS)]


LLM_SYSTEM = """보험 약관 조각에서 규칙 하나의 숫자를 찾아 옮겨요.
- 조각에 실제로 적힌 숫자만 옮겨요. 없으면 items를 빈 목록으로 둬요.
- param은 물어본 규칙 종류 그대로 써요.
- 30%는 0.3, 3만원은 30000, 350만원은 3500000, 50회는 50으로 적어요. '해당함/보상하지 않음' 같은 줄은 참이면 1이에요.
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
    if unit == "bool":
        return x >= 0.5
    if unit in ("krw", "count"):
        return int(round(x)) if abs(x - round(x)) < 1e-9 else x
    return x


def apply_llm(r: RuleRow, page_chunks: list[Chunk], out: ExtractedNumbers) -> RuleRow:
    """LLM 결과를 줄에 넣는다. 그 param 값이 하나로 모이지 않거나 단위에 안 맞으면 값은 그대로 두고 [LLM 못 찾음]."""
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


def run_llm(rules: list[RuleRow], doc_id: str, chunks: list[Chunk], extract=openai_extract) -> list[RuleRow]:
    """[숫자 다름]·[못 찾음] 줄마다 짐작한 쪽 앞뒤 조각을 보여 주고 값을 뽑는다. 줄 하나에 호출 한 번."""
    out = []
    for r in llm_targets(rules, doc_id):
        p = r.evidence.page_pdf
        near = [c for c in chunks if c.page_pdf <= p + LLM_PAGE_MARGIN and (c.page_pdf_end or c.page_pdf) >= p - LLM_PAGE_MARGIN]
        if not near:
            out.append(r.model_copy(update={"note": f"{MARK_LLM_FAILED} p.{p} 앞뒤에 조각이 없어요 / {r.note}"}))
            continue
        out.append(apply_llm(r, near, extract(LLM_SYSTEM, llm_prompt(r, near))))
    return out


# ---------------------------------------------------------------------------
# 원문 대조와 지원 전환
# ---------------------------------------------------------------------------

def sheet_rows(rules: list[RuleRow], doc_id: str, documents: dict[str, dict]) -> list[dict[str, str]]:
    """새 판 줄을 지난번 대조표 모양으로. 노란 칸(①~③·결과·대조자·대조 메모)은 비워 둔다."""
    out = []
    for n, r in enumerate((r for r in rules if doc_id in r.doc_ids), 1):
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
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS)
        w.writeheader()
        w.writerows(rows)


def apply_sheet(cells: list[dict[str, str]], sheet: list[dict[str, str]]) -> tuple[list[str], list[str]]:
    """대조 결과가 '맞음'이고 대조자가 있는 줄을 verified·checked_by로. (바꾼 줄, 그대로 둔 줄과 이유). cells를 고친다."""
    by_id = {c["rule_id"]: c for c in cells}
    done, left = [], []
    for s in sheet:
        rid, result, who = s.get("rule_id", "").strip(), s.get("결과", "").strip(), s.get("대조자", "").strip()
        c = by_id.get(rid)
        if c is None:
            left.append(f"{rid}: 규칙표에 없어요")
        elif result != "맞음" or not who:
            left.append(f"{rid}: 결과 '{result or '빈칸'}', 대조자 '{who or '빈칸'}'")
        elif (s.get("값", "").strip(), s.get("PDF 쪽", "").strip()) != (c["value"], c["evidence_page_pdf"]):
            left.append(f"{rid}: 대조표를 만든 뒤 규칙표의 값·쪽이 바뀌었어요. 대조표를 다시 만들어요")
        else:
            c["status"], c["checked_by"] = "verified", who
            done.append(rid)
    return done, left


def promote(rules: list[RuleRow], versions_raw: list[dict], doc_id: str) -> list[str]:
    """새 판 줄이 모두 verified면 판 목록의 그 판을 supported=true로 바꾼다(versions_raw를 고친다). 남은 draft 줄 id를 돌려준다."""
    v = next((v for v in versions_raw if v["doc_id"] == doc_id), None)
    if v is None:
        raise ValueError(f"{doc_id}가 판 목록에 없어요")
    if v.get("supported"):
        raise ValueError(f"{doc_id}는 이미 supported=true예요")
    mine = [r for r in rules if doc_id in r.doc_ids]
    if not mine:
        raise ValueError(f"규칙표에 {doc_id} 줄이 없어요. 초안부터 만들어요")
    drafts = [r.rule_id for r in mine if r.status != "verified"]
    if drafts:
        return drafts
    v["supported"] = True
    PolicyVersion.model_validate(v)
    return []


# ---------------------------------------------------------------------------
# 명령
# ---------------------------------------------------------------------------

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="새 판 규칙표 초안과 검증")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("draft", help="같은 세대 기존 판 줄을 새 판으로 옮긴다")
    p.add_argument("doc_id")
    p.add_argument("--from", dest="source", help="옮겨 올 판(기본: 같은 세대 지원 판 중 가장 최근)")
    p.add_argument("--write", action="store_true", help="rule_table.csv에 붙인다")
    p = sub.add_parser("llm", help="[숫자 다름]·[못 찾음] 줄을 LLM으로 다시 뽑는다")
    p.add_argument("doc_id")
    p.add_argument("--yes", action="store_true", help="실제로 부른다(비용)")
    p = sub.add_parser("sheet", help="원문 대조표 CSV를 만든다")
    p.add_argument("doc_id")
    p.add_argument("-o", "--out", help="저장할 곳(기본: 지금 폴더의 대조표_<doc_id>.csv. 대조표는 커밋하지 않아요)")
    p = sub.add_parser("apply", help="대조표의 '맞음' 줄을 verified로")
    p.add_argument("sheet")
    p = sub.add_parser("promote", help="새 판 줄이 모두 verified면 supported=true로")
    p.add_argument("doc_id")
    a = ap.parse_args(argv)

    rules = load_rule_table(RULES_PATH)

    if a.cmd == "draft":
        drafts = make_drafts(a.doc_id, rules, load_versions(), load_chunks(a.doc_id), load_documents(), a.source)
        print(summarize(drafts))
        if a.write:
            write_table_cells(read_table_cells() + [row_to_csv(d.row) for d in drafts])
            print(f"{RULES_PATH.relative_to(ROOT)}에 {len(drafts)}줄을 status=draft로 붙였어요")
        else:
            print("(파일은 그대로예요. 붙이려면 --write)")
        return 0

    if a.cmd == "llm":
        targets = llm_targets(rules, a.doc_id)
        print(f"{a.doc_id}: LLM으로 다시 뽑을 줄 {len(targets)}개 → 호출 {len(targets)}번({LLM_MODEL})")
        for r in targets:
            print(f"  {r.rule_id:34} p.{r.evidence.page_pdf:<4} {r.note}")
        if not a.yes or not targets:
            print("(부르지 않았어요. 호출 수를 단톡방에 알린 뒤 --yes로 불러요)" if targets else "")
            return 0
        new_rows = {r.rule_id: r for r in run_llm(rules, a.doc_id, load_chunks(a.doc_id))}
        cells = [row_to_csv(new_rows[c["rule_id"]]) if c["rule_id"] in new_rows else c for c in read_table_cells()]
        write_table_cells(cells)
        for r in new_rows.values():
            print(f"  {r.rule_id:34} {r.value!s:>10} p.{r.evidence.page_pdf:<4} {r.note}")
        return 0

    if a.cmd == "sheet":
        out = Path(a.out) if a.out else Path(f"대조표_{a.doc_id}.csv")
        rows = sheet_rows(rules, a.doc_id, load_documents())
        if not rows:
            print(f"규칙표에 {a.doc_id} 줄이 없어요")
            return 1
        write_sheet(rows, out)
        print(f"{out}에 {len(rows)}줄. 노란 칸(①~③·결과·대조자·대조 메모)을 채워 돌려받은 뒤 apply로 반영해요")
        return 0

    if a.cmd == "apply":
        with open(a.sheet, encoding="utf-8-sig", newline="") as f:
            sheet = list(csv.DictReader(f))
        cells = read_table_cells()
        done, left = apply_sheet(cells, sheet)
        if done:
            write_table_cells(cells)
        print(f"verified로 바꾼 줄 {len(done)}개, 그대로 둔 줄 {len(left)}개")
        for s in left:
            print(f"  {s}")
        return 0

    if a.cmd == "promote":
        with open(VERSIONS_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        left = promote(rules, raw, a.doc_id)
        if left:
            print(f"{a.doc_id}: 아직 verified가 아닌 줄 {len(left)}개라 supported=false 그대로예요")
            for rid in left:
                print(f"  {rid}")
            return 1
        VERSIONS_PATH.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{a.doc_id}를 supported=true로 바꿨어요. 이제 판 고르기·계산이 이 판을 써요")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
