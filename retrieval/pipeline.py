"""답변 흐름 (검색·답변 담당). 입구는 answer(user_input, config) -> Answer (CONTRACT.md 3장 5단계).

    answer(user_input, config)
      0 pii_masked가 False면 아무것도 부르지 않고 오류 (질문이 LLM·임베딩 API로 나가기 전에 막음)
      1 select_version(cert, versions)        data/versions.py (데이터 담당)
      2 build_calc_input(user_input, pick, versions)
      3 calculate(calc_input, rules)          rules/calc.py (규칙 담당). 금액·상태는 이 결과만 쓴다
      4 search(question, doc_id, visit_date, config)
      5 LLM → AnswerDraft (구조화 출력). 금액 칸은 쓰지 않고 CalcResult로 덮어쓴다
      6 Answer: 3층 + 인용(문서·쪽) + 되묻기 + 찾아본 범위

- 금액 문장은 코드가 CalcResult로 만든다(CONTRACT.md 3장). LLM 문장에 계산 결과·검색 결과에 없는 원 단위 금액이 있으면 그 문장을 뺀다.
- CalcNotSupported·RuleTableError는 바꾸지 않고 그대로 올린다. 처리 방식이 CONTRACT.md에 아직 없어서다.
- 판이 지원 범위 밖(VersionPick status=unsupported·not_found)이면 계산·검색·LLM을 부르지 않고,
  VersionPick.reason의 금액 상태(schemas.REASON_INFO)로 답한다.
"""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    AMOUNT_STATUS_LABELS, CAUSE_LABELS, COVERAGE_LABELS, DOC_LAYER_LABELS, REASON_INFO, SEVERITY_LABELS,
    TREATMENT_LABELS, WARNING_INFO, Answer, AnswerDraft, AnswerLayer, pages_overlap,
    CalcInput, CalcResult, Citation, Evidence, ExperimentConfig, PolicyVersion, RetrievedChunk, SearchScope,
    SourceDoc, Usage, UserInput, VersionPick, ask_back_text, load_rule_table,
)
from rules.calc import calculate  # noqa: E402  CalcNotSupported·RuleTableError는 잡지 않고 그대로 올린다
from retrieval.embeddings import SERVICE_EMBEDDING  # noqa: E402
from retrieval.search import filter_args, load_chunks, search, searched_doc_ids  # noqa: E402

DOCUMENTS_PATH = ROOT / "data" / "processed" / "documents.json"
VERSIONS_PATH = ROOT / "data" / "processed" / "policy_versions.json"
RULES_PATH = ROOT / "rules" / "rule_table.csv"

EMBEDDING_MODEL = SERVICE_EMBEDDING  # 검색 임베딩 (ExperimentConfig에 칸이 없어 여기서 정함)
# v2 (2026-10-23 실제 gpt-4o-mini 5문항 점검 뒤): LLM이 쓴 쪽 번호가 실제 조각과 달라(5문항 중 4문항)
# 쪽 대신 검색 결과 번호 [n]만 쓰게 하고 코드가 쪽으로 바꾼다. ②에 약관 내용을 넣거나 관계없는 조각을 인용한 것도 막는다.
# v3 (같은 날 근거 고르기 뒤 점검): Q19에서 '공제 뒤 남은 금액의 30%'처럼 계산 방법을 틀리게 풀어 썼다(금액은 맞음).
# v4 (Streamlit 통합 점검): v3에서도 Q19에 '30,000원의 30%'처럼 계산을 틀리게 풀어 썼다.
# 계산 설명은 코드(formula_text)가 만들고, LLM은 계산을 다시 설명하지 않는다.
PROMPT_VERSION = "v4"

SUPPORT_SCOPE = "실손Check는 KB손해보험 4세대(24.01·26.02판)·5세대(26.07판) 실손의 통원 치료만 안내해요."
NO_PUBLIC_CAUTION = "찾아본 공개 기준(금감원 기준·정부 안내·분쟁 사례)에서 이번 진료에 해당하는 주의점은 확인하지 못했어요."
NO_PUBLIC_DOCS = "금감원 기준·정부 안내·분쟁 사례 원문은 아직 검색 대상에 없어, 이번 답변에서 원문을 확인하지 못했어요."
CODEBOOK_PREFIX = "규칙표 요약: "  # ②의 주의 코드 문장(코드표)과 검색한 원문 인용을 구분한다
INSURER_REVIEW = "보험사의 의료자문과 내부 심사 결과는 이 서비스가 알 수 없어요. 실제 지급액은 심사에 따라 달라질 수 있어요."

SYSTEM_PROMPT = """\
당신은 KB손해보험 실손의료보험(4세대 24.01·26.02판, 5세대 26.07판) 통원 치료 보험금을 안내하는 상담 도우미예요.
사용자에게는 존댓말(해요체)로 답해요.

받는 자료
- [계산 결과]: 규칙표와 계산 코드가 낸 결과예요. 금액 상태와 금액은 이것이 최종이에요.
- [검색 결과]: [1]부터 번호가 붙은 약관·공개 기준 원문 조각이에요. 조각마다 문서 이름, 문서 종류, 쪽이 적혀 있어요.

답변은 아래 세 층으로 나눠 layers에 넣고, 세 층을 모두 넣어요.
- policy_amount (① 약관상 예상 금액): 보장 여부와 금액을 [계산 결과] 그대로 설명하고, 그렇게 되는 약관 근거를 덧붙여요.
- public_caution (② 공개 기준상 주의점): 금감원 기준·정부 안내·분쟁 사례 중 이번 진료에 해당하는 주의점이에요.
  해당하는 검색 결과가 없으면 찾아본 공개 기준에서 확인하지 못했다고만 써요.
- unknown (③ 확인할 수 없는 것): 보험사 심사·의료자문처럼 이 서비스가 알 수 없는 것, 입력이 부족해 판단하지 못한 것이에요.

꼭 지킬 것
- 금액을 새로 계산하거나 바꾸지 않아요. 원 단위 금액은 [계산 결과]나 [검색 결과]에 적힌 숫자만 그대로 써요.
- 금액과 계산 방법(공제금액, 한도 적용)은 화면이 [계산 결과]로 따로 보여 줘요. ①에서 계산을 다시 풀어 쓰지 말고,
  보장되는 이유와 약관 근거만 써요.
- amount_status와 amount_krw에는 [계산 결과]의 값을 그대로 옮겨요. 금액 상태가 computed가 아니면 금액을 말하지 않아요.
- 보장 여부도 [계산 결과]와 다르게 말하지 않아요. 금액 상태가 computed가 아니면 보장된다고 단정하지 않아요.
- 근거가 필요한 문장 끝에는 근거로 쓴 검색 결과 번호를 [2]처럼 적고, 같은 번호를 그 층의 source_ids에도 넣어요.
  쪽 번호는 직접 쓰지 않아요. 화면이 번호를 문서 이름과 쪽으로 바꿔 보여 줘요.
- 질문과 관계없는 검색 결과는 근거로 쓰지 않아요. 맞는 근거가 없으면 번호를 붙이지 않아요.
- ②에는 문서 종류가 약관이 아닌 검색 결과(금감원 기준·정부 안내·분쟁 사례)만 근거로 써요. 약관 내용(청구 서류, 한도 등)은 ①에 써요.
- 검색 결과에 없는 내용은 추측하지 않아요. 근거가 없으면 ③에 확인할 수 없다고 써요.
- 검색 결과에 없는 문서나 다른 판의 약관을 인용하지 않아요. 날짜와 연도도 자료에 적힌 것만 써요.
- 문장 수나 항목 수를 채우려고 내용을 지어내지 않아요. 할 말만 써요.
- amount_status 값이나 ASK_… 같은 코드 이름은 사용자에게 쓰지 않아요.
- 더 필요한 정보는 화면이 [계산 결과]의 되묻기 목록(ask_back)으로 따로 물어봐요. 정보를 직접 요청하지 말고,
  [진료 정보]에 이미 있는 값을 모른다고 하지 않아요.
"""


# ---------------------------------------------------------------------------
# 공용 자료 (데이터·규칙 담당 파일을 읽기만 함)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def load_versions() -> list[PolicyVersion]:
    return [PolicyVersion.model_validate(v) for v in json.loads(VERSIONS_PATH.read_text(encoding="utf-8"))]


@lru_cache(maxsize=1)
def load_documents() -> dict[str, SourceDoc]:
    return {d["doc_id"]: SourceDoc.model_validate(d) for d in json.loads(DOCUMENTS_PATH.read_text(encoding="utf-8"))}


@lru_cache(maxsize=1)
def load_rules():
    return load_rule_table(RULES_PATH)


def select_version(cert, versions: list[PolicyVersion]) -> VersionPick:
    """판 고르기는 데이터 담당의 data/versions.py select_version()을 그대로 부른다(CONTRACT.md 3장 1단계)."""
    try:
        from data.versions import select_version as data_select_version
    except ImportError as e:
        raise NotImplementedError(
            "data/versions.py의 select_version(cert, versions)이 아직 없어요(데이터 담당). 올라오면 그대로 연결돼요."
        ) from e
    return data_select_version(cert, versions)


# ---------------------------------------------------------------------------
# 2단계: 계산 입력
# ---------------------------------------------------------------------------

def build_calc_input(user_input: UserInput, pick: VersionPick, versions: list[PolicyVersion]) -> CalcInput:
    """UserInput과 판 고르기 결과로 CalcInput을 만든다. 판을 못 골랐으면 doc_id·generation은 None(모름)."""

    doc_id = pick.doc_id if pick.status == "ok" else None
    version = None
    if doc_id is not None:
        version = next((v for v in versions if v.doc_id == doc_id), None)
        if version is None:
            raise ValueError(f"판 목록(policy_versions.json)에 없는 판이에요: {doc_id}")

    cert = user_input.certificate
    return CalcInput(
        doc_id=doc_id,
        generation=version.generation if version else None,
        contract_date=cert.contract_date if cert else None,
        rejoin_date=cert.rejoin_date if cert else None,
        coverages=cert.coverages if cert else None,
        visit=user_input.visit,
        history=user_input.history,
    )


# ---------------------------------------------------------------------------
# 근거 → 인용
# ---------------------------------------------------------------------------

def _layer_of(doc_id: str, fallback: str = "notice") -> str:
    doc = load_documents().get(doc_id)
    return doc.layer if doc else fallback


def _doc_title(doc_id: str) -> str:
    doc = load_documents().get(doc_id)
    return doc.title if doc else doc_id


def citation_from_evidence(e: Evidence) -> Citation:
    return Citation(layer=_layer_of(e.doc_id), **e.model_dump())


def citation_from_retrieved(r: RetrievedChunk, chunk_map: dict) -> Citation:
    chunk = chunk_map.get(r.chunk_id)
    return Citation(
        doc_id=r.doc_id,
        page_pdf=r.page_pdf,
        page_pdf_end=r.page_pdf_end,
        page_printed=chunk.page_printed if chunk else None,
        article=chunk.article if chunk else None,
        layer=_layer_of(r.doc_id, r.layer),
        chunk_id=r.chunk_id,
    )


def _dedupe(citations: list[Citation]) -> list[Citation]:
    """같은 문서·쪽 범위는 한 번만. 검색 조각 인용(chunk_id 있음)을 계산 근거 인용보다 먼저 남긴다.

    화면의 '원문 보기'는 쪽으로 조각을 찾아서, 같은 쪽 인용이 둘이면 같은 원문이 두 번 보였다.
    """
    seen, out = set(), []
    for c in sorted(citations, key=lambda c: c.chunk_id is None):  # 안정 정렬: 같은 종류 안의 순서는 그대로
        key = (c.doc_id, c.page_pdf, c.page_pdf_end or c.page_pdf)
        if key not in seen:
            seen.add(key)
            out.append(c)
    return out


def _page_text(doc_id: str, page_pdf: int, page_pdf_end: int | None, page_printed: str | None) -> str:
    doc = load_documents().get(doc_id)
    if doc is not None and doc.pages is None:
        return "쪽 없음(문서 전체)"  # txt 문서는 page_pdf=1 (CONTRACT.md 2장 6번)
    if page_printed:
        return f"인쇄 {page_printed}쪽"
    return f"PDF {page_pdf}쪽" + (f"~{page_pdf_end}쪽" if page_pdf_end and page_pdf_end != page_pdf else "")


# ---------------------------------------------------------------------------
# 금액 문장 (코드가 CalcResult로 만든다)
# ---------------------------------------------------------------------------

_FORMULA_CORE_RE = re.compile(r"^(?P<cost>[\d,]+) - max\((?P<fixed>[\d,]+), (?P<ratio>[\d,]+)\)$")
_FORMULA_MIN_RE = re.compile(r"^min\((?P<inner>.*), (?P<cap>[\d,]+)\)$")


def _krw(s: str) -> int:
    return int(s.replace(",", ""))


def formula_text(calc: CalcResult, rules=None) -> str | None:
    """CalcResult.formula를 사람이 읽는 문장으로 (결정적, LLM 없음). 계산은 다시 하지 않고 식에 적힌 숫자만 옮긴다.

    식 모양(rules/calc.py): '비용 - max(정액, 비율 금액)', 한도가 걸리면 'min(…, 한도)'로 감싼다.
    공제 비율은 계산에 쓴 규칙 줄(rule_ids의 deductible_ratio)에서 읽는다. 모양이 다르면 None.
    """
    if not calc.formula:
        return None
    f, caps = calc.formula.strip(), []
    while (m := _FORMULA_MIN_RE.match(f)):
        f, caps = m.group("inner"), [_krw(m.group("cap"))] + caps
    m = _FORMULA_CORE_RE.match(f)
    if not m:
        return None
    cost, fixed, ratio_part = (_krw(m.group(k)) for k in ("cost", "fixed", "ratio"))
    rules = load_rules() if rules is None else rules
    ratio = next((r.value for r in rules if r.rule_id in calc.rule_ids and r.param == "deductible_ratio"), None)
    ratio_txt = f"{cost:,}원의 {round(float(ratio) * 100):g}%인 {ratio_part:,}원" if ratio is not None else f"{ratio_part:,}원"
    deductible = max(fixed, ratio_part)
    after = max(cost - deductible, 0)
    lines = [f"본인이 낸 {cost:,}원에서 공제금액 {deductible:,}원을 빼요. "
             f"공제금액은 {fixed:,}원과 {ratio_txt} 중 큰 금액이에요."]
    for cap in caps:
        if after > cap:
            lines.append(f"뺀 금액 {after:,}원이 한도 {cap:,}원보다 많아 {cap:,}원까지 보상해요.")
            after = cap
    if after != calc.amount_krw:  # 식을 잘못 읽었으면 설명하지 않는다(금액은 계산 결과가 정답)
        return None
    return " ".join(lines)


def amount_text(calc: CalcResult) -> str:
    lines = []
    if calc.amount_status == "computed":
        lines.append(f"약관상 예상 금액은 {calc.amount_krw:,}원이에요.")
        if calc.formula:
            lines.append(f"계산: {calc.formula}")
            explained = formula_text(calc)
            if explained:
                lines.append(explained)
    elif calc.reason:
        lines.append(REASON_INFO[calc.reason][1])
    elif calc.amount_status == "needs_input":
        lines.append("금액을 계산하려면 정보가 더 필요해요.")
    else:
        lines.append(f"금액 상태: {AMOUNT_STATUS_LABELS[calc.amount_status].split(' (')[0]}")
    for c in calc.counters:
        if c.count_limit is not None:
            lines.append(f"한도 현황: 이번 치료 전 {c.used_count}회 / 연 {c.count_limit}회")
        if c.assumed_paid_count:
            lines.append(f"보상 여부를 모르는 이전 치료 {c.assumed_paid_count}회는 보상받은 것으로 셌어요.")
    lines += [WARNING_INFO[w][1] for w in calc.warnings if WARNING_INFO[w][0] == "policy"]
    return "\n".join(lines)


def public_warning_text(calc: CalcResult) -> str:
    """②의 주의 코드 문장. 검색한 원문이 아니라 규칙표·코드표의 요약이라 앞에 그렇게 밝힌다."""
    return "\n".join(CODEBOOK_PREFIX + WARNING_INFO[w][1] for w in calc.warnings if WARNING_INFO[w][0] != "policy")


# ---------------------------------------------------------------------------
# LLM 문장 점검: 계산 결과·검색 결과에 없는 원 단위 금액이 있는 문장은 뺀다
# ---------------------------------------------------------------------------

_AMOUNT_RE = re.compile(
    r"(?P<man>\d+(?:\.\d+)?)\s*만\s*(?:(?P<cheon>\d+)\s*천)?\s*원"   # 8만 4천원, 3만원, 3.5만 원
    r"|(?P<cheon_only>\d+)\s*천\s*원"                               # 5천원
    r"|(?P<plain>\d{1,3}(?:,\d{3})+|\d+)\s*원"                      # 84,000원, 30000원
)


def amounts_in(text: str) -> set[int]:
    """문장에 나온 원 단위 금액들 (만·천 표기를 원으로 바꿈)."""
    out = set()
    for m in _AMOUNT_RE.finditer(text):
        if m.group("man"):
            value = float(m.group("man")) * 10000 + int(m.group("cheon") or 0) * 1000
        elif m.group("cheon_only"):
            value = int(m.group("cheon_only")) * 1000
        else:
            value = int(m.group("plain").replace(",", ""))
        out.add(int(round(value)))
    return out


def allowed_amounts(calc: CalcResult | None, user_input: UserInput, sources: list[str]) -> set[int]:
    """LLM 문장에 나와도 되는 금액: 계산 결과(금액·공제·식·한도), 사용자가 낸 금액, 검색 결과·주의 문장의 금액."""
    allowed = set()
    if calc is not None:
        allowed |= {x for x in (calc.amount_krw, calc.deductible_krw) if x is not None}
        allowed |= {int(x.replace(",", "")) for x in re.findall(r"\d[\d,]*", calc.formula or "")}  # 식은 '원' 없이 숫자만
        for c in calc.counters:
            allowed |= {x for x in (c.used_amount_krw, c.amount_limit_krw) if x is not None}
    for item in user_input.visit.all_items():
        if item.cost_krw is not None:
            allowed.add(item.cost_krw)
    if user_input.certificate and user_input.certificate.coverages:
        for cov in user_input.certificate.coverages:  # 증권의 가입금액(사용자 입력)
            allowed |= {x for x in (cov.annual_limit_krw, cov.outpatient_cap_krw) if x is not None}
    allowed |= amounts_in(user_input.question)
    for text in sources:
        allowed |= amounts_in(text)
    return allowed


_YEAR_RE = re.compile(r"(20\d{2})\s*년")


def years_in(text: str) -> set[int]:
    return {int(y) for y in _YEAR_RE.findall(text)}


def allowed_years(user_input: UserInput, sources: list[str]) -> set[int]:
    """LLM 문장에 나와도 되는 연도: 진료일·가입일·이력 날짜, 질문·검색 결과·주의 문장에 적힌 연도."""
    dates = [user_input.visit.visit_date] + [h.date for h in (user_input.history or [])]
    if user_input.certificate:
        dates += [user_input.certificate.contract_date, user_input.certificate.rejoin_date]
    allowed = {d.year for d in dates if d is not None}
    allowed |= {int(y) for t in [user_input.question] + sources for y in re.findall(r"20\d{2}", t)}
    return allowed


def drop_unsupported_amounts(text: str, allowed: set[int], years: set[int] | None = None) -> tuple[str, list[str]]:
    """허용되지 않은 금액(또는 연도)이 든 문장을 뺀다. (남은 문장, 뺀 문장)."""
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        if amounts_in(sentence) - allowed or (years is not None and years_in(sentence) - years):
            dropped.append(sentence)
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), dropped


_CALC_EXPLAIN_RE = re.compile(r"max\(|min\(|공제|차감|빼[면서고]|뺀|\d\s*%|계산식|계산되|산출"
                              r"|\d[\d,]*\s*원?\s*[-−×*]\s*\d")  # '80,000원 - 30,000원 = 50,000원' 같은 산식


# 금액 상태가 computed가 아닌데 보장을 단정하는 말 (E: 진료비 모름인데 '보장됩니다')
_AFFIRM_COVERED_RE = re.compile(r"(보장|보상|지급)(됩니다|돼요|되며|받을 수 있|받으실 수 있|해 드려요)|받으실 수 있")
# LLM이 직접 정보를 요청하는 말 (되묻기는 화면이 ask_back으로 한다. E: 입력한 진료일을 다시 달라고 함)
#   무엇이 부족한지는 계산 결과의 되묻기 코드(코드표 템플릿)만 말한다. '진료일 정보가 부족'처럼 틀리게 짚었다(E)
_ASKS_INFO_RE = re.compile(r"(정보|비용|진료비|진료일|날짜|금액|서류|부위|질환)[^.?!]{0,20}"
                           r"(필요합니다|필요해요|필요할 수|부족|없어|알려\s*주|확인해\s*주)")


# 사용자에게 보이면 안 되는 내부 코드 이름 (E: "금액 상태가 'needs_input'으로")
_INTERNAL_CODE_RE = re.compile(r"\b(computed|needs_input|not_covered|not_calculated|withheld|out_of_scope)\b"
                               r"|\b(ASK|NC|OOS|NCALC|WH|POLICY|FSS|DOSU|MANAGED)_[A-Z0-9_]+")


def drop_status_conflicts(text: str, calc: CalcResult) -> tuple[str, list[str]]:
    """계산 상태와 어긋나거나(computed가 아닌데 보장 단정), 정보를 직접 묻거나, 내부 코드가 보이는 LLM 문장을 뺀다."""
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        if _INTERNAL_CODE_RE.search(sentence):
            dropped.append(f"[내부 코드] {sentence}")
        elif calc.amount_status != "computed" and _AFFIRM_COVERED_RE.search(sentence):
            dropped.append(f"[상태와 어긋남] {sentence}")
        elif _ASKS_INFO_RE.search(sentence):
            dropped.append(f"[되묻기는 화면이] {sentence}")
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), dropped


def drop_calc_explanations(text: str) -> tuple[str, list[str]]:
    """①의 LLM 문장 중 계산을 다시 풀어 쓴 문장을 뺀다. 실제 출력에서 공제 순서·비율을 틀리게 설명했다(Q19)."""
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        (dropped if _CALC_EXPLAIN_RE.search(sentence) else kept).append(sentence)
    return " ".join(kept).strip(), [f"[계산 설명은 코드가] {s}" for s in dropped]


# LLM이 직접 쓴 쪽 표기 "(… 79쪽)"는 지우고, 검색 결과 번호 [n]을 실제 조각의 문서·쪽으로 바꾼다
_PAGE_PAREN_RE = re.compile(r"\s*\([^()]*\d+\s*(?:-|~)?\s*\d*\s*쪽[^()]*\)")
_MARKER_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def cite_label(r: RetrievedChunk, chunk_map: dict) -> str:
    """본문 인용 표기. 약관은 '약관 인쇄 78쪽', 쪽이 없는 txt 문서는 '문서 이름 · 조항'."""
    chunk = chunk_map.get(r.chunk_id)
    name = "약관" if r.layer == "policy" else _doc_title(r.doc_id)
    doc = load_documents().get(r.doc_id)
    if doc is not None and doc.pages is None:
        return f"{name} · {chunk.article}" if chunk and chunk.article else name
    return f"{name} {_page_text(r.doc_id, r.page_pdf, r.page_pdf_end, chunk.page_printed if chunk else None)}"


def render_citation_markers(text: str, retrieved: list[RetrievedChunk], chunk_map: dict) -> tuple[str, list[int]]:
    """LLM 문장의 쪽 표기를 지우고 [n]을 [약관 인쇄 78쪽]처럼 바꾼다. 범위 밖 번호는 지운다. (문장, 쓴 번호).

    대괄호로 쓰는 건 LLM이 '(근거: [1], [2])'처럼 괄호 안에 번호를 넣어도 괄호가 겹치지 않게 하려는 것이다.
    """
    text = _PAGE_PAREN_RE.sub("", text)
    used: list[int] = []

    def repl(m):
        nums = [int(x) for x in re.split(r"\s*,\s*", m.group(1))]
        valid = [n for n in nums if 1 <= n <= len(retrieved)]
        used.extend(valid)
        labels = list(dict.fromkeys(cite_label(retrieved[n - 1], chunk_map) for n in valid))
        return f" [{', '.join(labels)}]" if labels else ""

    text = _MARKER_RE.sub(repl, text)
    text = re.sub(r"(\[[^\[\]]+\])(?:\s*,?\s*\1)+", r"\1", text)  # 같은 쪽 조각 두 개면 표기는 한 번만
    text = re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]+([.,])", r"\1", text))
    return text.strip(), used


# ---------------------------------------------------------------------------
# 5단계: LLM (구조화 출력)
# ---------------------------------------------------------------------------

def build_user_prompt(user_input: UserInput, calc: CalcResult, retrieved: list[RetrievedChunk], chunk_map: dict,
                      doc_id: str | None) -> str:
    visit = user_input.visit.model_dump(mode="json", exclude_none=True)
    calc_view = {
        "amount_status": calc.amount_status,
        "amount_status_meaning": AMOUNT_STATUS_LABELS[calc.amount_status],
        "amount_krw": calc.amount_krw,
        "formula": calc.formula,
        "reason": calc.reason,
        "reason_meaning": REASON_INFO[calc.reason][1] if calc.reason else None,
        "warnings": [f"{w}: {WARNING_INFO[w][1]}" for w in calc.warnings],
        "ask_back": calc.ask_back,
        "counters": [c.model_dump(mode="json", exclude_none=True) for c in calc.counters],
        # 계산 근거(evidence)는 넣지 않는다: LLM이 그 PDF 쪽을 검색 결과처럼 인용했다(v1 점검). 근거 쪽은 코드가 붙인다.
    }
    lines = [
        "[질문]", user_input.question, "",
        "[약관 판]", doc_id or "모름(판을 고르지 못함)", "",
        "[진료 정보]", json.dumps(visit, ensure_ascii=False), "",
        "[계산 결과]", json.dumps(calc_view, ensure_ascii=False), "",
        "[검색 결과]",
    ]
    if not retrieved:
        lines.append("(검색 결과 없음)")
    for i, r in enumerate(retrieved, 1):
        chunk = chunk_map.get(r.chunk_id)
        page = _page_text(r.doc_id, r.page_pdf, r.page_pdf_end, chunk.page_printed if chunk else None)
        kind = DOC_LAYER_LABELS[r.layer].split(".")[0]
        head = f"[{i}] {_doc_title(r.doc_id)} · {kind} · {page}"
        if chunk and chunk.article:
            head += f" · {chunk.article}"
        lines += [head, chunk.text if chunk else "", ""]
    return "\n".join(lines)


def _call_llm(system: str, user: str, config: ExperimentConfig) -> tuple[AnswerDraft, Usage]:
    """OpenAI 구조화 출력(strict)으로 AnswerDraft를 받는다. 비용이 드는 LLM 호출 지점은 여기 하나다."""
    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    load_dotenv(ROOT / ".env")
    llm = ChatOpenAI(model=config.model, temperature=config.temperature, seed=config.seed)
    structured = llm.with_structured_output(AnswerDraft, method="json_schema", strict=True, include_raw=True)
    out = structured.invoke([("system", system), ("human", user)])
    if out.get("parsing_error") is not None or out.get("parsed") is None:
        raise ValueError(f"LLM 구조화 출력을 읽지 못했어요: {out.get('parsing_error')}")
    meta = getattr(out["raw"], "usage_metadata", None) or {}
    return out["parsed"], Usage(prompt_tokens=meta.get("input_tokens"), completion_tokens=meta.get("output_tokens"))


# ---------------------------------------------------------------------------
# 4단계 보조: 검색어 보강과 근거 고르기
#   검색어: 질문 + 코드표의 치료·담보 용어 + 계산에 쓴 규칙의 근거 조항 이름(CalcResult.evidence.article)
#   근거: 넉넉히 받은 후보 중 관련 있는 조각만 남긴다. 관련 = 계산 근거 쪽과 겹치거나 치료·담보 용어를 담은 조각.
#   정답 쪽이나 평가셋은 쓰지 않는다. 용어는 schemas의 코드표(TREATMENT_LABELS·COVERAGE_LABELS 등)에서만 꺼낸다.
# ---------------------------------------------------------------------------

EVIDENCE_POOL = 20  # 근거 후보 수 (config.top_k보다 넉넉히 받아 고른다)
NO_POLICY_EVIDENCE = "검색된 약관 조각 중 이번 진료의 직접 근거를 찾지 못했어요."
NO_POLICY_EVIDENCE_CALC = "검색된 약관 조각 중 이번 진료의 직접 근거를 찾지 못해, 계산에 쓴 규칙표 근거 쪽만 표시했어요."


def _compact(text: str | None) -> str:
    return re.sub(r"\s+", "", text or "")


def treatment_terms(treatment: str | None, generation: int | None) -> list[str]:
    """치료 코드 → 약관에서 찾을 용어. 라벨의 '…'는 그 세대 약관의 이름이다(예: 5세대 '근골격계 이학요법치료')."""
    if treatment is None:
        return []
    label = TREATMENT_LABELS[treatment]
    terms = [label.split(" (")[0].strip()]
    paren = re.search(r"\(([^)]*)\)", label)
    if paren:
        inner = paren.group(1)
        gen = re.match(r"(\d)세대", inner)
        quoted = re.findall(r"'([^']+)'", inner)
        if quoted:
            if gen is None or generation == int(gen.group(1)):
                terms += quoted
        elif gen is None:  # '(주사치료)', '(MRI·MRA, …)' 같은 다른 이름. '외래'·'처방'처럼 짧고 흔한 말은 뺀다
            terms += [t for t in re.split(r"[·,]\s*", inner) if len(t) >= 3 and " " not in t]
    return list(dict.fromkeys(terms))


def coverage_term(coverage: str | None) -> str | None:
    """담보 코드 → 약관 조항 이름. 예: 'nonsevere_disease_nonbenefit' → '질병비급여', 'three_nonbenefit' → '3대비급여'."""
    if coverage is None:
        return None
    core = COVERAGE_LABELS[coverage].split(" (")[0].replace("실손의료비", "").split()
    return core[-1] if core else None


def search_terms(user_input: UserInput, calc: CalcResult | None, generation: int | None) -> tuple[list[str], list[str]]:
    """(검색어에 더할 말, 관련성 판단에 쓸 말)."""
    v = user_input.visit
    relevance = []
    for item in v.all_items():
        relevance += treatment_terms(item.treatment, generation)
    cov = coverage_term(calc.coverage if calc else None)
    if cov:
        relevance.append(cov)
    query = list(relevance)
    if v.billing_category == "nonbenefit":
        query.append("비급여")
    if v.cause:
        query.append(CAUSE_LABELS[v.cause])
    if generation == 5 and v.severity:
        query.append(SEVERITY_LABELS[v.severity].split(":")[0])
    if calc:
        query += [e.article for e in calc.evidence if e.article]
    return list(dict.fromkeys(query)), list(dict.fromkeys(relevance))


def build_search_query(question: str, extra: list[str]) -> str:
    extra = [t for t in extra if _compact(t) not in _compact(question)]
    return question if not extra else f"{question} {' '.join(extra)}"


PUBLIC_QUOTA = 2  # 근거 k칸 중 공개 기준(약관이 아닌 층)에 남겨 두는 칸. 약관 조각이 칸을 다 채워 ②가 비지 않게


def select_evidence(candidates: list[RetrievedChunk], chunk_map: dict, calc: CalcResult | None,
                    relevance_terms: list[str], k: int, public_candidates: list[RetrievedChunk] | None = None,
                    public_quota: int = PUBLIC_QUOTA, public_terms: list[str] | None = None) -> list[RetrievedChunk]:
    """후보 중 관련 있는 조각만 최대 k개.

    - 순서: 계산 근거 쪽과 겹침 → 계산 근거와 같은 약관 구역 → 그 밖, 같은 단계는 검색 순위
    - 약관과 공개 기준(기준·안내·사례)을 나눠 고르고, 관련 있는 공개 기준은 최대 public_quota칸까지 남겨 둔다.
      (Q07처럼 1/16 시행 금감원 도수치료 기준이 있는데 약관 조각에 밀려 ②가 비었다)
    - public_candidates: 공개 기준 층만 따로 검색한 후보(없으면 candidates에서 약관이 아닌 것)
    - public_terms: 공개 기준의 관련성 판단 용어(치료 용어). 기준·사례는 치료별 문서라 담보 용어('3대비급여')만 겹쳐서는
      관련 있다고 보지 않는다(6/30 체외충격파에 무릎주사 사례가 뽑혔다). 없으면 relevance_terms
    """
    evidence = list(calc.evidence) if calc else []
    ev_sections = {c.section for c in chunk_map.values() for e in evidence if c.section and pages_overlap(c, e)}
    terms = [_compact(t) for t in relevance_terms if t]
    pub_terms = [_compact(t) for t in (public_terms if public_terms is not None else relevance_terms) if t]

    def ranked(rs):
        out = []
        for r in rs:
            chunk = chunk_map.get(r.chunk_id)
            if chunk is None:
                continue
            on_evidence = any(pages_overlap(chunk, e) for e in evidence)
            has_term = any(t in _compact(chunk.text) for t in (terms if chunk.layer == "policy" else pub_terms))
            if not (on_evidence or has_term):
                continue  # 관련 없는 조각은 LLM에도 넘기지 않고 인용하지도 않는다
            tier = 0 if on_evidence else (1 if (not ev_sections or chunk.section in ev_sections) else 2)
            out.append((tier, r.rank, r))
        out.sort(key=lambda x: (x[0], x[1]))
        return [r for _, _, r in out]

    policy = ranked([r for r in candidates if r.layer == "policy"])
    public_pool = public_candidates if public_candidates is not None else [r for r in candidates if r.layer != "policy"]
    public = ranked([r for r in public_pool if r.layer != "policy"])
    n_public = min(len(public), max(public_quota, k - len(policy)))
    n_policy = min(len(policy), k - n_public)
    chosen = policy[:n_policy] + public[:n_public]
    return [r.model_copy(update={"rank": i}) for i, r in enumerate(chosen, 1)]


# ---------------------------------------------------------------------------
# 6단계: 3층 답변 조립
# ---------------------------------------------------------------------------

def _scope_text(scope: SearchScope) -> str:
    docs = ", ".join(scope.doc_ids_searched) or "없음"
    when = f"진료일 {scope.reference_date} 기준" if scope.reference_date else "진료일 필터 없이"
    return f"찾아본 범위: {docs} ({when})."


def assemble_layers(draft: AnswerDraft | None, calc: CalcResult, retrieved: list[RetrievedChunk], chunk_map: dict,
                    scope: SearchScope, allowed: set[int],
                    years: set[int] | None = None) -> tuple[list[AnswerLayer], list[str]]:
    """3층을 만든다. 금액·주의 코드 문장은 코드가, 설명은 LLM이. 세 층은 언제나 모두 나온다.

    - LLM 문장의 쪽 표기는 지우고 [n]을 실제 검색 조각의 문서·쪽으로 바꾼다. 인용(Citation)도 그 조각으로만 만든다.
    - 계산·검색 결과·입력에 없는 금액이나 연도가 든 문장은 뺀다.
    - ②의 LLM 문장은 약관이 아닌 검색 결과를 근거로 할 때만 남긴다(약관 내용을 ②에 넣지 않게).
    """

    llm_text: dict[str, list[str]] = {"policy_amount": [], "public_caution": [], "unknown": []}
    llm_cites: dict[str, list[Citation]] = {k: [] for k in llm_text}
    dropped: list[str] = []
    for layer in (draft.layers if draft else []):
        text, used = render_citation_markers(layer.text, retrieved, chunk_map)
        ids = [i for i in dict.fromkeys(list(layer.source_ids) + used) if 1 <= i <= len(retrieved)]
        if layer.layer == "public_caution" and not any(retrieved[i - 1].layer != "policy" for i in ids):
            if text:
                dropped.append(f"[②층 근거가 약관뿐] {text}")
            continue
        if layer.layer == "policy_amount" and calc.formula:
            text, recalculated = drop_calc_explanations(text)  # 계산 설명은 코드가 만든다(formula_text)
            dropped += recalculated
        text, conflicts = drop_status_conflicts(text, calc)
        dropped += conflicts
        text, bad = drop_unsupported_amounts(text, allowed, years)
        dropped += bad
        if text:
            llm_text[layer.layer].append(text)
        llm_cites[layer.layer] += [citation_from_retrieved(retrieved[i - 1], chunk_map) for i in ids]

    calc_cites = [citation_from_evidence(e) for e in calc.evidence]
    policy_cites = [c for c in calc_cites if c.layer == "policy"] + llm_cites["policy_amount"]
    public_cites = [c for c in calc_cites if c.layer != "policy"] + llm_cites["public_caution"]

    if scope.doc_id and not any(r.layer == "policy" for r in retrieved):
        # 관련 있는 약관 조각을 못 찾았으면 엉뚱한 조항 대신 근거 부족을 적는다
        llm_text["policy_amount"].append(NO_POLICY_EVIDENCE_CALC if calc.evidence else NO_POLICY_EVIDENCE)

    public = [t for t in [public_warning_text(calc)] + llm_text["public_caution"] if t]
    if not any(load_documents().get(d) and load_documents()[d].layer != "policy" for d in scope.doc_ids_searched):
        # 외부기준·안내·사례 원문이 검색 대상에 없으면 그 사실을 분명히 적는다(가상의 기준 내용을 만들지 않게)
        public = public + [NO_PUBLIC_DOCS]
    unknown = llm_text["unknown"] + [INSURER_REVIEW, _scope_text(scope)]

    layers = [
        AnswerLayer(layer="policy_amount", text="\n".join([amount_text(calc)] + llm_text["policy_amount"]),
                    citations=_dedupe(policy_cites)),
        AnswerLayer(layer="public_caution", text="\n".join(public) if public else NO_PUBLIC_CAUTION,
                    citations=_dedupe(public_cites)),
        AnswerLayer(layer="unknown", text="\n".join(unknown), citations=_dedupe(llm_cites["unknown"])),
    ]
    return layers, dropped


def _out_of_scope_answer(user_input: UserInput, config: ExperimentConfig, pick: VersionPick, started: float) -> Answer:
    """판이 지원 범위 밖이면 계산·검색·LLM 없이 답한다. 상태는 VersionPick.reason의 금액 상태(REASON_INFO)."""
    status, meaning = REASON_INFO[pick.reason]
    sep = " " if meaning.endswith(".") else ". "  # 코드표 문장은 마침표 없이 끝난다
    layers = [
        AnswerLayer(layer="policy_amount", text=f"{meaning}{sep}{SUPPORT_SCOPE}"),
        AnswerLayer(layer="public_caution", text="지원 범위 밖이라 공개 기준을 찾아보지 않았어요."),
        AnswerLayer(layer="unknown", text=INSURER_REVIEW),
    ]
    return Answer(
        question=user_input.question, config_id=config.config_id, doc_id=pick.doc_id, layers=layers,
        shown_status=status, shown_amount_krw=None, calc=None, ask_back=list(pick.ask_back),
        ask_back_text=ask_back_text(pick.ask_back), search_scope=None, created_at=datetime.now(timezone.utc),
        usage=Usage(latency_ms=int((time.perf_counter() - started) * 1000)),
    )


def answer(user_input: UserInput, config: ExperimentConfig) -> Answer:
    """질문 하나의 최종 답변. 화면과 평가가 같은 입구로 부른다(CONTRACT.md 3장)."""

    # 0. 개인정보를 가리지 않은 질문은 LLM에도 임베딩 API에도 보내지 않는다(CONTRACT.md 2장 12번)
    if not user_input.pii_masked:
        raise ValueError("개인정보 마스킹 후 LLM을 호출해야 합니다. (pii_masked=False)")
    if config.retrieval == "none" and config.calc == "none":
        return answer_baseline0(user_input, config)
    if config.calc != "rule_table":
        raise NotImplementedError(f"calc={config.calc!r}는 아직 지원하지 않아요 (지원: rule_table)")

    started = time.perf_counter()

    # 1. 판 고르기
    versions = load_versions()
    pick = select_version(user_input.certificate, versions)
    if pick.status in ("unsupported", "not_found"):
        return _out_of_scope_answer(user_input, config, pick, started)

    # 2~3. 계산 (CalcNotSupported·RuleTableError는 그대로 올라간다)
    calc_input = build_calc_input(user_input, pick, versions)
    calc = calculate(calc_input, load_rules())

    # 4. 검색 (판을 모르면 search()가 약관 층을 빼고 기준·안내·사례만 찾는다)
    #    검색어를 코드표 용어·계산 근거 조항 이름으로 보강하고, 넉넉한 후보 중 관련 있는 조각만 근거로 고른다
    doc_id = calc_input.doc_id
    visit_date = user_input.visit.visit_date
    chunk_map = {c.chunk_id: c for c in load_chunks()}
    query_extra, relevance = search_terms(user_input, calc, calc_input.generation)
    pool_config = config.model_copy(update={"top_k": max(config.top_k, EVIDENCE_POOL)})
    query = build_search_query(user_input.question, query_extra)
    candidates = search(query, doc_id, visit_date, pool_config, embedding_model=EMBEDDING_MODEL)
    public_layers = [layer for layer in config.index_layers if layer != "policy"]
    public_candidates = None
    if public_layers:  # 공개 기준 층만 따로 한 번 더(약관 조각에 밀려 후보에도 못 들어오지 않게)
        public_config = pool_config.model_copy(update={"index_layers": public_layers})
        public_candidates = search(query, doc_id, visit_date, public_config, embedding_model=EMBEDDING_MODEL)
    treatment_only = [t for item in user_input.visit.all_items()
                      for t in treatment_terms(item.treatment, calc_input.generation)]
    retrieved = select_evidence(candidates, chunk_map, calc, relevance, config.top_k, public_candidates,
                                public_terms=treatment_only)
    f_doc, f_date, layers = filter_args(doc_id, visit_date, config)
    scope = SearchScope(
        reference_date=f_date, doc_id=f_doc, layers=layers,
        doc_ids_searched=searched_doc_ids(doc_id, visit_date, config), top_k=config.top_k, retrieved=retrieved,
    )

    # 5. LLM 구조화 출력
    user_prompt = build_user_prompt(user_input, calc, retrieved, chunk_map, doc_id)
    draft, usage = _call_llm(SYSTEM_PROMPT, user_prompt, config)

    # 6. 금액·상태는 CalcResult 그대로 (AnswerDraft의 amount_status·amount_krw는 쓰지 않는다)
    sources = [chunk_map[r.chunk_id].text for r in retrieved if r.chunk_id in chunk_map]
    sources += [WARNING_INFO[w][1] for w in calc.warnings]
    allowed = allowed_amounts(calc, user_input, sources)
    years = allowed_years(user_input, sources)
    layers_out, _dropped = assemble_layers(draft, calc, retrieved, chunk_map, scope, allowed, years)
    ask = list(dict.fromkeys(list(pick.ask_back) + list(calc.ask_back)))
    usage.latency_ms = int((time.perf_counter() - started) * 1000)

    return Answer(
        question=user_input.question,
        config_id=config.config_id,
        doc_id=doc_id,
        layers=layers_out,
        shown_status=calc.amount_status,
        shown_amount_krw=calc.amount_krw,
        calc=calc,
        ask_back=ask,
        ask_back_text=ask_back_text(ask),
        search_scope=scope,
        created_at=datetime.now(timezone.utc),
        usage=usage,
    )


# ---------------------------------------------------------------------------
# Baseline 0: 검색·계산 없이 LLM만 (기준선 실험용, 기존 인터페이스 유지)
# ---------------------------------------------------------------------------

def baseline0_llm(question: str, config: ExperimentConfig) -> str:
    """문서 검색 없이 LLM만 사용하여 답변"""
    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    load_dotenv(ROOT / ".env")
    llm = ChatOpenAI(
        model = config.model,
        temperature = config.temperature,
        seed = config.seed,
    )

    messages = [
        (
            "system",
            "당신은 실손보험 관련 질문에 답하는 AI입니다."
            "보험약관이나 외부 문서를 검색하지 않고 답변합니다."
            "확인되지 않은 보장조건이나 보험금 액수를 확정하지 마세요"
            "정보가 부족하면 어떤 정보가 필요한지 설명하세요"
        ),
        ("human", question),
    ]
    response = llm.invoke(messages)

    return response.content

def answer_baseline0(
        user_input: UserInput,
        config:ExperimentConfig,
)->Answer:
    """검색 없이 LLM 답변을 생성하는 Baseline 0"""

    # 1. Baseline 0 설정인지 확인
    # baseline 0 인데 검색 기능이 활성화되어 있으면 오류를 발생시키기 때문에 실험 조건이 섞이지 않게 함
    if config.retrieval != "none" or config.calc != "none":
        raise ValueError("Baseline 0은 retrieval='none', calc='none'이어야 합니다.")

    # 2. 개인정보 마스킹 여부 확인
    # 개인 정보 마스킹이 확인된 질문만 llm으로 전달함
    if not user_input.pii_masked:
        raise ValueError("개인정보 마스킹 후 LLM을 호출해야 합니다.")

    # 3. 검색 없이 LLM 호출
    llm_answer = baseline0_llm(
        question = user_input.question,
        config=config,
    )

    # 4. 팀 공통 answer 형식으로 변환
    # needs_input은 우선 사용할 임시값임 (검색·계산을 하지 않은 답에 쓸 상태 코드가 아직 없음)
    return Answer(
        question = user_input.question,
        config_id=config.config_id,
        doc_id=None,
        layers = [
            AnswerLayer(
                layer="unknown",
                text=llm_answer,
                citations=[],
            )
        ],
        shown_status="needs_input",
        shown_amount_krw=None,
        calc=None,
        search_scope=None,
        created_at=datetime.now(timezone.utc),
    )
