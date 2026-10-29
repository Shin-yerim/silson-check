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
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal, NamedTuple, Union, get_args

from pydantic import BaseModel, ConfigDict, Field, create_model

ROOT =Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    AMOUNT_STATUS_LABELS, ASK_TEMPLATES, BODY_PART_LABELS, CAUSE_LABELS, COVERAGE_LABELS, DISEASE_LABELS, DOC_LAYER_LABELS,
    REASON_INFO, SEVERITY_LABELS, TREATMENT_LABELS, WARNING_INFO, Answer, AnswerDraft, AnswerLayer, VisitItem, pages_overlap,
    CalcInput, CalcResult, Citation, CounterStatus, DiseaseCode, Evidence, ExperimentConfig, PolicyVersion,
    RetrievedChunk, SearchScope, SourceDoc, Usage, UserInput, VersionPick, ask_back_text, load_rule_table,
)
from rules.calc import calculate  # noqa: E402  CalcNotSupported·RuleTableError는 잡지 않고 그대로 올린다
from retrieval.embeddings import SERVICE_EMBEDDING  # noqa: E402
from retrieval.search import filter_args, load_chunks, search, searched_doc_ids  # noqa: E402
from retrieval.restrictions import (  # noqa: E402
    RestrictionReport, RetrievalResult, judge_restrictions, search_restrictions,
)

DOCUMENTS_PATH = ROOT / "data" / "processed" / "documents.json"
VERSIONS_PATH = ROOT / "data" / "processed" / "policy_versions.json"
RULES_PATH = ROOT / "rules" / "rule_table.csv"
logger = logging.getLogger(__name__)

EMBEDDING_MODEL = SERVICE_EMBEDDING  # 검색 임베딩 (ExperimentConfig에 칸이 없어 여기서 정함)
# v2 (2026-10-23 실제 gpt-4o-mini 5문항 점검 뒤): LLM이 쓴 쪽 번호가 실제 조각과 달라(5문항 중 4문항)
# 쪽 대신 검색 결과 번호 [n]만 쓰게 하고 코드가 쪽으로 바꾼다. ②에 약관 내용을 넣거나 관계없는 조각을 인용한 것도 막는다.
# v3 (같은 날 근거 고르기 뒤 점검): Q19에서 '공제 뒤 남은 금액의 30%'처럼 계산 방법을 틀리게 풀어 썼다(금액은 맞음).
# v4 (Streamlit 통합 점검): v3에서도 Q19에 '30,000원의 30%'처럼 계산을 틀리게 풀어 썼다.
# 계산 설명은 코드(formula_text)가 만들고, LLM은 계산을 다시 설명하지 않는다.
# v5 (PR #17 이력 세기 연결): 횟수·기간 현황(counters)도 코드가 층별로 보여 준다. LLM은 횟수를 새로 세지 않고,
# 금감원·복지부 기준의 횟수 초과를 약관상 지급 거절로 말하지 않는다.
# v6 (10/26 단순 피로 '모르겠어요'): 보상 여부를 가르는 조건이 확인 전이면 [확인 전 조건]을 주고, 보장도 거절도 단정하지 않게 한다.
# v7 (10/27 실제 50문항): 근거 번호를 문단 끝에 몰아 적어 문장별 근거를 알 수 없었다(H10). 사실 문장마다 번호를 적게 하고,
# 금감원 기준을 지급·거절 결정처럼 단정하지 않게 한다(H10·H17·Q05).
PROMPT_VERSION = "v7"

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
- 이전 치료 횟수, 보험연도, 남은 횟수·금액은 화면이 [계산 결과]의 counters로 따로 보여 줘요. 횟수를 새로 세거나
  계산하지 말고, 적힌 숫자 말고 다른 횟수를 쓰지 않아요.
- 금감원 기준·복지부 안내의 횟수(예: 체외충격파 부위당 횟수, 관리급여 도수 횟수)는 약관상 지급 조건이 아니에요.
  ②에서 주의점으로만 말하고, 그 기준을 넘었다고 보험금이 지급되지 않는다고 단정하지 않아요.
- [확인 전 조건]이 있으면 그 조건에 따라 보상 여부가 달라져요. 보장된다거나 보상되지 않는다고 단정하지 않아요.
- 사실을 말하는 문장마다 그 문장 끝에 그 내용이 실제로 적힌 검색 결과 번호를 [2]처럼 적고, 같은 번호를 그 층의
  source_ids에도 넣어요. 문단 끝에 번호를 몰아 적지 않아요. 번호가 없는 사실 문장은 화면에 나가지 않아요.
  쪽 번호는 직접 쓰지 않아요. 화면이 번호를 문서 이름과 쪽으로 바꿔 보여 줘요.
- 금감원 기준은 분쟁조정에서 보는 기준이에요. 보험사가 지급하거나 거절한다고 단정하지 말고 기준의 내용으로 말해요.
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


@lru_cache(maxsize=1)
def public_doc_generations() -> dict[str, frozenset[int]]:
    """세대가 정해진 공개 기준 문서 → 근거로 쓸 수 있는 세대.

    CONTRACT 4.1: 금융위 5세대 Q&A는 '5세대 설명 자료라 5세대에만 근거로 써요(10장 4번)'. 계약상 공개 기준 조각에는
    세대 칸이 없어서(Chunk.generation은 약관만), 규칙표에서 읽는다: 그 문서를 근거로 든 규칙 줄의 적용 대상(doc_ids)이
    모두 약관 판이면 그 판들의 세대에만 쓴다. 적용 대상이 기준 문서 자신이거나 규칙 줄이 없는 문서는 모든 세대에 쓴다.
    """
    versions = {v.doc_id: v.generation for v in load_versions()}
    targets: dict[str, set[str]] = {}
    for r in load_rules():
        doc = load_documents().get(r.evidence.doc_id)
        if doc is not None and doc.layer != "policy":
            targets.setdefault(doc.doc_id, set()).update(r.doc_ids)
    return {d: frozenset(versions[t] for t in ts) for d, ts in targets.items() if ts and all(t in versions for t in ts)}


def fits_generation(doc_id: str, generation: int | None) -> bool:
    """이 문서를 이 세대의 근거로 써도 되는지. 세대가 정해진 문서는 판을 모르면(generation=None) 쓰지 않는다."""
    gens = public_doc_generations().get(doc_id)
    return gens is None or generation in gens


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
    쪽이 없는 txt 문서(모든 조각이 page_pdf=1)는 조항마다 따로 남긴다. 쪽으로 합치면 복지부 Q&A의 Q11과 Q14가
    하나로 합쳐져 본문에 적힌 인용이 목록에서 빠졌다(PR #10 데이터 점검, 로컬 커밋 5552d5b가 main에 빠져 다시 넣음).
    조항 이름이 같은 txt 조각(보도자료 '본문' 두 조각)도 검색 조각이면 따로 남긴다. 합치면 근거 문장이 든 조각 대신 첫 조각이
    인용됐다(10/27 Q25: '개인적 필요 … 실손보험이 적용되지 않고'는 본문 둘째 조각에 있다). 계산 근거 인용은 같은 조항의 검색
    조각 인용이 있으면 뺀다.
    """
    seen, out, cited_articles = set(), [], set()
    for c in sorted(citations, key=lambda c: c.chunk_id is None):  # 안정 정렬: 같은 종류 안의 순서는 그대로
        doc = load_documents().get(c.doc_id)
        if doc is not None and doc.pages is None:
            if c.chunk_id:
                key = (c.doc_id, c.chunk_id)
                cited_articles.add((c.doc_id, c.article))
            elif (c.doc_id, c.article) in cited_articles:
                continue
            else:
                key = (c.doc_id, c.article)
        else:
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
_FORMULA_FLOOR_RE = re.compile(r"^max\((.*), 0\)$")


def _krw(s: str) -> int:
    return int(s.replace(",", ""))


def _won_list(costs: list[int]) -> str:
    return ("원과 " if len(costs) == 2 else "원, ").join(f"{c:,}" for c in costs) + "원"


def _cap_labels(calc: CalcResult, rules) -> list[str]:
    """식의 min(…, 한도)들이 어떤 한도인지, 안쪽(먼저 적용)부터. rules/calc.py는 1회·1일 한도 → 연간 금액 순으로 감싼다."""
    labels = []
    if "POLICY_VISIT_CAP" in calc.warnings:
        params = {r.param for r in rules if r.rule_id in calc.rule_ids}
        labels.append("통원 1일당 한도" if "cap_per_day_krw" in params else "통원 1회당 한도")
    if "POLICY_ANNUAL_AMOUNT" in calc.warnings:
        used = [c.used_amount_krw for c in calc.counters if c.period == "policy_year" and c.amount_limit_krw is not None]
        labels.append("연간 금액 한도 중 남은 금액" if used and used[0] else "연간 금액 한도")
    return labels


def formula_text(calc: CalcResult, rules=None, visit=None) -> str | None:
    """CalcResult.formula를 사람이 읽는 문장으로 (결정적, LLM 없음). 계산은 다시 하지 않고 식에 적힌 숫자만 옮긴다.

    식 모양(rules/calc.py):
      - '비용 - max(정액, 비율 금액)'. 같은 날 일반 통원 항목(외래+약국)은 비용이 합계다(공제 한 번)
      - '(비용1 - max(…)) + (비용2 - max(…))': 3대비급여는 같은 날이라도 치료마다 공제
      - 한도가 걸리면 'min(…, 한도)'로 감싼다(1회·1일 한도, 그다음 연간 금액 한도)
    공제 비율은 계산에 쓴 규칙 줄(rule_ids의 deductible_ratio)에서 읽는다. visit을 주면 같은 날 합계를 항목별 금액으로
    풀어 쓴다(항목 금액의 합이 식의 비용과 같을 때만). 모양이 다르거나 다시 맞춰 본 금액이 계산 결과와 다르면 None.
    """
    if not calc.formula:
        return None
    f, caps = calc.formula.strip(), []
    while (m := _FORMULA_MIN_RE.match(f)):
        f, caps = m.group("inner"), [_krw(m.group("cap"))] + caps
    pieces = f[1:-1].split(") + (") if f.startswith("(") and f.endswith(")") else [f]
    # 공제가 비용보다 크면 계산 쪽이 'max(비용 - max(…), 0)'으로 0원 하한을 드러낸다(PR #17 리뷰 반영 13abe8c)
    pieces = [m.group(1) if (m := _FORMULA_FLOOR_RE.match(p)) else p for p in pieces]
    matches = [_FORMULA_CORE_RE.match(p) for p in pieces]
    if not all(matches):
        return None
    rules = load_rules() if rules is None else rules
    ratio = next((r.value for r in rules if r.rule_id in calc.rule_ids and r.param == "deductible_ratio"), None)

    parts = []  # (비용, 정액, 비율 금액, 공제, 뺀 금액)
    for m in matches:
        cost, fixed, ratio_part = (_krw(m.group(k)) for k in ("cost", "fixed", "ratio"))
        deductible = max(fixed, ratio_part)
        parts.append((cost, fixed, ratio_part, deductible, max(cost - deductible, 0)))

    def ratio_txt(cost, ratio_part):
        return f"{cost:,}원의 {round(float(ratio) * 100):g}%인 {ratio_part:,}원" if ratio is not None else f"{ratio_part:,}원"

    if len(parts) == 1:
        cost, fixed, ratio_part, deductible, after = parts[0]
        costs = [it.cost_krw for it in visit.all_items()] if visit is not None else []
        paid = (f"같은 날 낸 {_won_list(costs)}을 합친 {cost:,}원" if len(costs) > 1 and None not in costs
                and sum(costs) == cost else f"본인이 낸 {cost:,}원")
        lines = [f"{paid}에서 공제금액 {deductible:,}원을 {'한 번 ' if paid.startswith('같은 날') else ''}빼요. "
                 f"공제금액은 {fixed:,}원과 {ratio_txt(cost, ratio_part)} 중 큰 금액이에요."]
        if deductible >= cost:
            lines.append("공제금액이 낸 금액보다 커서 보상할 금액은 0원이에요.")
    else:
        lines = [f"같은 날 받은 치료 {len(parts)}건은 치료마다 따로 공제해요."]
        for i, (cost, fixed, ratio_part, deductible, part_after) in enumerate(parts, 1):
            lines.append(f"{i}번째 치료: 본인이 낸 {cost:,}원에서 공제금액 {deductible:,}원"
                         f"({fixed:,}원과 {ratio_txt(cost, ratio_part)} 중 큰 금액)을 빼면 {part_after:,}원이에요.")
        lines.append(f"합치면 {sum(p[4] for p in parts):,}원이에요.")
    after = sum(p[4] for p in parts)
    labels = _cap_labels(calc, rules)
    for i, cap in enumerate(caps):
        label = labels[i] if len(labels) == len(caps) else "한도"
        if after > cap:
            lines.append(f"뺀 금액 {after:,}원이 {label} {cap:,}원보다 많아 {cap:,}원까지 보상해요.")
            after = cap
    if after != calc.amount_krw:  # 식을 잘못 읽었으면 설명하지 않는다(금액은 계산 결과가 정답)
        return None
    return " ".join(lines)


# ---------------------------------------------------------------------------
# 횟수·기간 현황 (CalcResult.counters, rules/counters.py). 계산이 센 숫자만 옮기고 새로 세지 않는다.
#   약관 보험연도(policy_year)는 ①층, 금감원 체외충격파(fss_eswt_year)·복지부(fiscal_year) 기간은 ②층.
#   금감원 기준은 분쟁조정 기준이라 넘어도 약관상 금액은 그대로다(계산도 주의 코드만 붙인다).
# ---------------------------------------------------------------------------

COUNTER_SOURCE = {"policy_year": "약관 보험연도", "fss_eswt_year": "금감원 체외충격파 기준의 1년",
                  "fiscal_year": "복지부 관리급여 기준의 연간"}  # 기간은 계산이 준 날짜로(2026년은 7/1~12/31, PR #23)
FSS_NOT_POLICY = ("금감원 체외충격파 기준은 분쟁조정에서 보는 기준이라, 약관상 예상 금액(①)은 이 기준으로 바꾸지 않았어요. "
                  "기준에 맞지 않으면 분쟁 시 인정되지 않을 수 있어요.")
FSS_LIMIT_WARNINGS = {"FSS_ESWT_NOT_INDICATION", "FSS_ESWT_PART_LIMIT", "FSS_ESWT_TOTAL_LIMIT", "FSS_ESWT_WEEKLY",
                      "FSS_ESWT_SAME_SESSION"}


def _group_label(group: str, rules) -> str:
    """한도 묶음 이름: 그 묶음 규칙 줄의 치료들(코드표 이름). 예: G4_3NB_MSK → 도수치료·체외충격파치료·증식치료.
    모든 치료에 걸리는 묶음(일반 통원)은 담보 이름. 예: G4_NBD_OUT → 질병비급여 실손의료비 통원."""
    group_rows = [r for r in rules if r.counter_group == group]
    treatments = dict.fromkeys(t for r in group_rows for t in r.treatments)
    if treatments:
        return "·".join(TREATMENT_LABELS[t].split(" (")[0] for t in treatments)
    coverage = next((r.coverage for r in group_rows if r.coverage), None)
    return f"{COVERAGE_LABELS[coverage].split(' (')[0]} 통원" if coverage else group


def counter_line(c: CounterStatus, rules=None, this_visit_items: int | None = None) -> str:
    """CounterStatus 하나를 문장으로. 남은 횟수·금액은 한도에서 쓴 만큼 뺀 것만 적는다(이번 치료 전 기준).

    this_visit_items: 이번 진료의 치료 항목 수. 1이면 약관 횟수에 '이번 치료는 N회째'를 붙인다(쓴 횟수 + 1).
    """
    rules = load_rules() if rules is None else rules
    period = f"({c.period_start}~{c.period_end})" if c.period_start and c.period_end else "(기간 모름)"
    head = f"{COUNTER_SOURCE.get(c.period, c.period)}{period}"
    if c.body_part:
        head += f" {BODY_PART_LABELS[c.body_part].split(' (')[0]}"
    elif c.period == "policy_year":
        head += f" {_group_label(c.counter_group, rules)} 합산"
    each = "부위당 연" if c.body_part else "연"
    out = [f"이번 치료 전 {c.used_count}회"]
    if c.count_limit is not None:
        out[0] += f" / {each} {c.count_limit}회"
        if c.period == "policy_year":
            out[0] += f" (남은 {max(c.count_limit - c.used_count, 0)}회)"
    if c.period == "policy_year" and this_visit_items == 1:
        out.append(f"이번 치료는 {c.used_count + 1}회째")
    if c.amount_limit_krw is not None:
        if c.used_amount_krw is not None:
            out.append(f"받은 보험금 {c.used_amount_krw:,}원 / 연 {c.amount_limit_krw:,}원 "
                       f"(남은 {max(c.amount_limit_krw - c.used_amount_krw, 0):,}원)")
        else:
            out.append(f"받은 보험금을 몰라 연 {c.amount_limit_krw:,}원 한도 전체를 기준으로 봤어요")
    if c.next_review_at is not None:
        out.append(f"증상 개선 확인이 필요한 다음 회차 {c.next_review_at}회째")
    line = f"{head}: " + ", ".join(out) + "."
    if c.assumed_paid_count:
        line += f" 보상 여부를 모르는 이전 치료 {c.assumed_paid_count}회는 보상받은 것으로 셌어요."
    return line


def _visit_limit_note(calc: CalcResult, user_input: UserInput | None, rules) -> str | None:
    """일반 비급여 통원은 이력을 몰라도 계산하고 연 100회(일)는 반영하지 않는다(CONTRACT 4.8). 그 사실을 알린다."""
    if user_input is None or user_input.history is not None or calc.amount_status != "computed":
        return None
    if any(c.period == "policy_year" for c in calc.counters):
        return None
    docs = {e.doc_id for e in calc.evidence}
    row = next((r for r in rules if r.param == "annual_visit_limit" and r.coverage == calc.coverage
                and docs & set(r.doc_ids)), None)
    if row is None:
        return None
    per_day = any(r.param == "cap_per_day_krw" for r in rules if r.rule_id in calc.rule_ids)  # 5세대 비중증은 통원 일수
    noun, unit = ("일수", "일") if per_day else ("횟수", "회")
    return f"이전 통원 {noun}를 몰라 약관의 연 {row.value}{unit} 통원 한도는 반영하지 않았어요."


# 이 되묻기가 남아 있으면 어떤 판·담보·공제 규칙이 적용되는지 아직 모른다(공제 기준 안내를 하지 않음)
_RULE_BLOCKING_ASKS = {"ASK_CERTIFICATE", "ASK_VERSION_LABEL", "ASK_CONTRACT_DATE", "ASK_REJOIN_DATE", "ASK_COVERAGES",
                       "ASK_SUM_INSURED", "ASK_VISIT_DATE", "ASK_VISIT_TYPE", "ASK_TREATMENT", "ASK_CAUSE", "ASK_SEVERITY",
                       "ASK_BILLING_CATEGORY", "ASK_FACILITY_TYPE"}


def deductible_guidance(calc: CalcResult, user_input: UserInput | None, doc_id: str | None) -> tuple[str, list[Citation]]:
    """금액을 계산하지 못한 정보 부족(needs_input)에서, 적용 조건이 모두 확인된 verified 공제 규칙만 코드가 한 줄로 안내한다.

    10/28 A/B Q27·Q11: ①의 금액·비율은 코드만 쓰는데(①③의 수치는 코드가), 정보 부족이면 코드가 공제 기준을 보여 주지 않아
    정상 설명이 사라졌다. 판·담보(증권 가입 확인)·진료일·통원·치료·영수증 칸이 정해지고, 그 조건을 되묻는 중이 아니며,
    규칙표에 그 판·담보·치료·진료일의 verified 공제 줄이 정액·비율 한 쌍으로만 있고, 그 인용 원문에 같은 숫자가 있을 때만 쓴다.
    지급 여부·금액은 말하지 않는다. 하나라도 불확실하면 빈 문자열이다.
    """
    if calc.amount_status != "needs_input" or not doc_id or not calc.coverage or user_input is None:
        return "", []
    if set(calc.ask_back) & _RULE_BLOCKING_ASKS:
        return "", []
    cert, v = user_input.certificate, user_input.visit
    if cert is None or not cert.coverages or calc.coverage not in {c.code for c in cert.coverages}:
        return "", []
    items = v.all_items()
    if len(items) != 1 or not v.visit_date or v.visit_type != "outpatient" or not items[0].treatment \
            or not items[0].billing_category:
        return "", []
    treatment = items[0].treatment
    rows = [r for r in load_rules() if doc_id in r.doc_ids and r.coverage == calc.coverage and r.param.startswith("deductible")
            and (not r.treatments or treatment in r.treatments)
            and (r.visit_from is None or r.visit_from <= v.visit_date) and (r.visit_to is None or v.visit_date <= r.visit_to)]
    fixed = [r for r in rows if r.param == "deductible_fixed_krw"]
    ratio = [r for r in rows if r.param == "deductible_ratio"]
    if len(rows) != 2 or len(fixed) != 1 or len(ratio) != 1 or any(r.status != "verified" for r in rows):
        return "", []
    fixed_krw, rate, quote = fixed[0].value, ratio[0].value, fixed[0].evidence.quote
    if isinstance(fixed_krw, bool) or not isinstance(fixed_krw, int) or isinstance(rate, bool) or not quote:
        return "", []
    if fixed_krw not in amounts_in(quote) or f"{round(rate * 100)}%" not in _compact(quote):
        return "", []  # 규칙표 숫자와 인용 원문이 맞을 때만
    return (f"이 치료에 적용되는 약관의 공제 기준은 '{quote}'이에요. 금액은 필요한 정보를 받은 뒤 계산해요.",
            [citation_from_evidence(fixed[0].evidence)])


def cap_within_text(calc: CalcResult, user_input: UserInput | None, rules) -> str | None:
    """계산에 쓴 통원 1회·1일 한도 규칙이 있고 금액이 그 한도 안이면 그 사실을 한 줄로(한도가 걸린 경우는 formula_text가 말한다).

    10/29 Q01·Q02·Q10: '통원 1일당 20만 원 한도 안'이 빠졌다. 한도 값은 규칙표 값, SUM_INSURED면 증권 담보의 통원 가입금액만 쓴다.
    """
    if calc.amount_status != "computed" or calc.amount_krw is None or "POLICY_VISIT_CAP" in calc.warnings:
        return None
    row = next((r for r in rules if r.rule_id in calc.rule_ids and r.param in ("cap_per_day_krw", "cap_per_visit_krw")), None)
    if row is None:
        return None
    cap = row.value
    if cap == "SUM_INSURED":
        cert = user_input.certificate if user_input else None
        item = next((c for c in (cert.coverages or []) if c.code == calc.coverage), None) if cert else None
        cap = item.outpatient_cap_krw if item else None
    if isinstance(cap, bool) or not isinstance(cap, int) or calc.amount_krw > cap:
        return None
    label = "통원 1일당 한도" if row.param == "cap_per_day_krw" else "통원 1회당 한도"
    text = f"보상할 금액 {calc.amount_krw:,}원은 {label} {cap:,}원 안이라 한도로 줄이지 않았어요."
    # 통원 횟수 한도 규칙을 계산에 썼으면 원문으로 함께 밝힌다(10/29 Q10 '연 100회 한도'가 빠졌다)
    visits = next((r for r in rules if r.rule_id in calc.rule_ids and r.param == "annual_visit_limit" and r.evidence.quote), None)
    if visits is not None:
        text += f" 약관의 통원 횟수 한도는 '{visits.evidence.quote}'예요."
    return text


_SAME_DAY_CLAUSE_RE = re.compile(r"2종류\s*이상의\s*치료를\s*받거나\s*동일한\s*치료를\s*2회\s*이상\s*받는\s*경우\s*각\s*치료행위를\s*1회로")


def same_day_guidance(calc: CalcResult, user_input: UserInput | None, doc_id: str | None) -> tuple[str, list[Citation]]:
    """같은 날 치료 항목이 둘 이상이면, 그 판·담보 약관의 '각 치료행위를 1회로 보고 각각 공제' 조항 원문을 그대로 안내한다.

    10/29 Q11: 어깨·발목 체외충격파를 같은 날 받았는데 '치료마다 공제·한도' 설명이 없었다(LLM 문장은 주장 분해 실패로 빠짐).
    계산(rules/calc.py)은 이 규칙을 코드로 적용하지만 규칙표에 줄이 없어, 근거는 약관 원문 줄로만 댄다.
    - 계산 담보가 정해지고 조항 제목이 그 담보를 가리켜야 한다(chunk_coverages). 보상 안 됨·범위 밖이면 쓰지 않는다
    - 그 줄에 이번 항목의 치료 이름(코드표 용어)이 모두 있어야 한다. 원문 줄은 고쳐 쓰지 않는다
    """
    if user_input is None or not doc_id or not calc.coverage or calc.amount_status not in ("computed", "needs_input"):
        return "", []
    items = user_input.visit.all_items()
    if len(items) < 2 or any(not it.treatment for it in items):
        return "", []
    generation = next((v.generation for v in load_versions() if v.doc_id == doc_id), None)
    names = {it.treatment: treatment_terms(it.treatment, generation) for it in items}
    for chunk in load_chunks():
        if chunk.layer != "policy" or chunk.doc_id != doc_id or calc.coverage not in chunk_coverages(chunk, doc_id):
            continue
        for span in source_spans(chunk.text, chunk.chunk_id):
            line = span["text"].strip()
            if _SAME_DAY_CLAUSE_RE.search(line) and all(any(_compact(t) in _compact(line) for t in terms)
                                                        for terms in names.values()):
                return (f"같은 날 여러 치료를 받은 경우 약관은 이렇게 정해요: “{line}”",
                        [Citation(doc_id=chunk.doc_id, page_pdf=chunk.page_pdf, page_pdf_end=chunk.page_pdf_end,
                                  page_printed=chunk.page_printed, article=chunk.article,
                                  quote=line if len(line) <= 200 else None, layer="policy", chunk_id=chunk.chunk_id)])
    return "", []


def amount_text(calc: CalcResult, user_input: UserInput | None = None, fatigue_alt: CalcResult | None = None) -> str:
    """① 금액 문장. fatigue_alt(단순 피로 확인 전, 단순 피로로 둔 calculate() 결과)가 있으면 금액을 조건으로 말한다."""
    rules = load_rules()
    lines = []
    conditional = fatigue_conditional_text(calc, fatigue_alt) if fatigue_alt is not None else None
    if conditional:
        lines.append(conditional)
    elif calc.amount_status == "computed":
        lines.append(f"약관상 예상 금액은 {calc.amount_krw:,}원이에요.")
    if calc.amount_status == "computed":
        if calc.formula:
            lines.append(f"계산: {calc.formula}")
            explained = formula_text(calc, rules, user_input.visit if user_input else None)
            if explained:
                lines.append(explained)
        within = cap_within_text(calc, user_input, rules)
        if within:
            lines.append(within)
    elif calc.reason:
        lines.append(REASON_INFO[calc.reason][1])
    elif calc.amount_status == "needs_input":
        lines.append("금액을 계산하려면 정보가 더 필요해요.")
    else:
        lines.append(f"금액 상태: {AMOUNT_STATUS_LABELS[calc.amount_status].split(' (')[0]}")
    n_items = len(user_input.visit.all_items()) if user_input else None
    lines += [counter_line(c, rules, n_items) for c in calc.counters if c.period == "policy_year"]
    note = _visit_limit_note(calc, user_input, rules)
    if note:
        lines.append(note)
    lines += [WARNING_INFO[w][1] for w in calc.warnings if WARNING_INFO[w][0] == "policy"]
    return "\n".join(lines)


def managed_before_text(user_input: UserInput | None) -> str | None:
    """도수치료 진료일이 관리급여 시행일(규칙표 복지부 줄의 visit_from) 전이면 그 기준을 쓰지 않았다는 점을 밝힌다.

    10/29 Q07: 6/15 도수치료에 '7/1 전 진료라 관리급여와 무관'이 빠졌다. 날짜는 코드에 쓰지 않고 규칙표에서 읽는다.
    """
    from rules.calc import MANAGED_DOSU_GROUP
    if user_input is None or user_input.visit.visit_date is None:
        return None
    items = user_input.visit.all_items()
    if not items or any(it.treatment != "manual_therapy" for it in items):
        return None
    days = [r.visit_from for r in load_rules() if r.counter_group == MANAGED_DOSU_GROUP and r.visit_from]
    if not days or user_input.visit.visit_date >= min(days):
        return None
    return (f"{CODEBOOK_PREFIX}진료일({user_input.visit.visit_date})이 도수치료 관리급여 시행일({min(days)}) 전이라 "
            f"관리급여 기준은 적용하지 않았어요.")


def public_warning_text(calc: CalcResult) -> str:
    """②의 주의 코드 문장과 공개 기준 기간의 횟수. 검색한 원문이 아니라 규칙표·코드표의 요약이라 앞에 그렇게 밝힌다."""
    lines = [CODEBOOK_PREFIX + WARNING_INFO[w][1] for w in calc.warnings if WARNING_INFO[w][0] != "policy"]
    public_counters = [c for c in calc.counters if c.period != "policy_year"]
    lines += [CODEBOOK_PREFIX + counter_line(c) for c in public_counters]
    if any(c.period == "fss_eswt_year" for c in public_counters) or FSS_LIMIT_WARNINGS & set(calc.warnings):
        lines.append(FSS_NOT_POLICY)
    return "\n".join(lines)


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
            if c.used_amount_krw is not None and c.amount_limit_krw is not None:  # 화면이 보여 주는 남은 금액
                allowed.add(max(c.amount_limit_krw - c.used_amount_krw, 0))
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


_COUNT_RE = re.compile(r"(\d+)\s*(?:회|번)")  # '6회', '13번째'


def counts_in(text: str) -> set[int]:
    """문장에 나온 횟수들 ('6회', '13번째')."""
    return {int(n) for n in _COUNT_RE.findall(text)}


def allowed_counts(calc: CalcResult | None, user_input: UserInput, sources: list[str]) -> set[int]:
    """LLM 문장에 나와도 되는 횟수: 계산이 센 횟수·한도·남은 횟수·다음 확인 회차, 이력 건수, 질문·검색 결과·주의 문장의 횟수.

    이번 회차(쓴 횟수 + 1)도 허용한다. 카운터를 LLM이 새로 세면(예: 금감원 연 12회를 약관 50회와 섞어 '38회 남음') 뺀다.
    """
    allowed = set()
    if calc is not None:
        for c in calc.counters:
            allowed |= {c.used_count, c.used_count + 1}
            if c.count_limit is not None:
                allowed |= {c.count_limit, max(c.count_limit - c.used_count, 0)}
            if c.next_review_at is not None:
                allowed.add(c.next_review_at)
            if c.assumed_paid_count:
                allowed.add(c.assumed_paid_count)
    if user_input.history is not None:
        allowed |= {len(user_input.history), len(user_input.history) + 1}
    for text in [user_input.question] + sources:
        allowed |= counts_in(text)
    return allowed


def drop_unsupported_amounts(text: str, allowed: set[int], years: set[int] | None = None,
                             counts: set[int] | None = None) -> tuple[str, list[str]]:
    """허용되지 않은 금액(또는 연도·횟수)이 든 문장을 뺀다. (남은 문장, 뺀 문장)."""
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        if (amounts_in(sentence) - allowed or (years is not None and years_in(sentence) - years)
                or (counts is not None and counts_in(sentence) - counts)):
            dropped.append(sentence)
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), dropped


_CALC_EXPLAIN_RE = re.compile(r"max\(|min\(|공제|차감|빼[면서고]|뺀|\d\s*%|계산식|계산되|산출"
                              r"|\d[\d,]*\s*원?\s*[-−×*]\s*\d")  # '80,000원 - 30,000원 = 50,000원' 같은 산식


# 보장을 단정하는 말 (E: 진료비 모름인데 '보장됩니다', 10/26 H16: 확인 전인데 '보장되는 금액은 50,000원입니다')
_AFFIRM_COVERED_RE = re.compile(
    r"(보장|보상|지급)(됩니다|돼요|되며|되지만|받을\s*수\s*있|받으실\s*수\s*있|해\s*드려요|해\s*드립니다)|받으실\s*수\s*있"
    r"|(보장|보상|지급)(되는|받는|받으실|받을)\s*(금액|보험금|돈)"           # '보장되는 금액은', '보상받으실 금액은'
    r"|(보장|보상)\s*대상(입니다|이에요|이며|이고)"
    r"|보험금[^.?!]{0,15}(나옵니다|나와요|지급됩니다|지급돼요)"
)
# LLM이 직접 정보를 요청하는 말 (되묻기는 화면이 ask_back으로 한다. E: 입력한 진료일을 다시 달라고 함)
#   무엇이 부족한지는 계산 결과의 되묻기 코드(코드표 템플릿)만 말한다. '진료일 정보가 부족'처럼 틀리게 짚었다(E)
_ASKS_INFO_RE = re.compile(r"(정보|비용|진료비|진료일|날짜|금액|서류|부위|질환)[^.?!]{0,20}"
                           r"(필요합니다|필요해요|필요할 수|부족|없어|알려\s*주|확인해\s*주)")


# 보상·지급을 단정해서 부정하는 말. '…않을 수 있어요'처럼 가능성으로 말한 문장은 _HEDGE_RE가 먼저 거른다
_DENY_RE = re.compile(r"(보상|지급|보장)(되지|하지|받지)\s*않(습니다|아요|는다|으며|고)"
                      r"|(보상|지급|보장)\s*(받을|받으실)\s*수\s*없"
                      r"|(보상|지급|보장)\s*(대상이\s*)?(아니에요|아니예요|아니라|아니며|아닙니다|아니다)"
                      r"|거절(돼요|됩니다|되며|된다)"
                      r"|(보상|보장|지급)\S{0,4}\s*(어려워요|어렵습니다|어렵다|어려울\s*것)"  # Q24 '보장받기 어려울 것으로'
                      # 10/26 H14: needs_input인데 '보험금 지급은 불가능할 것으로 보입니다'
                      r"|(보상|보장|지급|보험금)[^.?!]{0,12}(불가능|불가(합니다|해요))"
                      r"|(보상|보장|지급|보험금)[^.?!]{0,12}안\s*(됩니다|돼요|되며|된다)"
                      r"|보험금\S*\s*(나오지|지급되지)\s*않"
                      r"|(보상|보장)에서\s*제외(됩니다|돼요|되며|된다)"
                      # 면책 조항을 결론의 근거로 듦(10/27 Q24 되묻기인데 '이는 약관 제4조(보상하지 않는 사항)…에 따른 것입니다')
                      r"|보상하지\s*않는\s*사항")
# 가능성·조건·판단 보류로 말한 절. 단정이 아니라 어느 계산 상태에서도 남긴다('…않을 수 있어요', '보상 여부가 달라질 수')
_HEDGE_RE = re.compile(r"(않|없|달라|제한|제외|거절|인정되지|어렵|어려|줄어|감액)[^\s.,]*\s*수\s*(도\s*)?있"
                       r"|는지|인지|여부")
_CONDITIONAL_RE = re.compile(r"다면|라면|(인|일|한|된|받은)\s*경우")
_CONDITIONAL_END_RE = re.compile(r"(다면|라면|경우(에는|엔|에)?)\s*$")  # 이 말로 끝난 절의 조건은 바로 뒤 절까지 걸린다
_CLAUSE_SPLIT_RE = re.compile(r"(?<=지만)|(?<=으나)|(?<=는데)|(?<=으며)|(?<=하며)|(?<=되며)|,(?!\d)\s*")  # '50,000원'은 자르지 않음


def coverage_claims(sentence: str) -> set[str]:
    """문장이 단정하는 보장 여부: {'affirm'}·{'deny'}·둘 다·빈 집합(단정 없음).

    절('~지만·~으나·~는데·쉼표')마다 본다: '보장 여부는 확인할 수 없으나 … 보장됩니다'는 뒤 절이 보장 단정이다.
    가능성·판단 보류 절은 단정이 아니다. 조건('~였다면', '~인 경우')은 그 절과, 조건으로 끝난 절 바로 뒤 절에만 걸린다:
    '피로 해소가 목적이었다면, 보상하지 않아요'는 단정이 아니고, '…인한 경우에 보상되지만, 3대 비급여는 보상되지 않습니다'의
    뒤 절은 거절 단정이다(실제 Q16 출력).
    거절 표현('보장되지 않습니다')을 보장 표현보다 먼저 본다(같은 '보장' 말이 들어 있어서).
    """
    claims, carried = set(), False
    for clause in _CLAUSE_SPLIT_RE.split(sentence):
        if not clause.strip():
            continue
        conditional = carried or bool(_CONDITIONAL_RE.search(clause))
        carried = bool(_CONDITIONAL_END_RE.search(clause.strip()))
        if conditional or _HEDGE_RE.search(clause):
            continue
        if _DENY_RE.search(clause):
            claims.add("deny")
        elif _AFFIRM_COVERED_RE.search(clause):
            claims.add("affirm")
    return claims


# 계산이 '보상은 되지만 금액은 계산하지 않음'으로 정한 사유. 이때 보장 단정은 계산과 같은 말이라 남긴다
COVERED_NOT_CALCULATED = {"NCALC_BENEFIT_OUTPATIENT"}
# 공개 기준(②층) 문서를 가리키는 말. ①에 이런 문장이 오면 층을 섞은 것이다.
# 관리급여 횟수('급여로 청구할 수 없습니다')는 복지부 안내인데 Q24 실제 출력에서 ①에 약관 쪽을 달아 썼다
_PUBLIC_STANDARD_RE = re.compile(r"금감원|금융감독원|분쟁\s*조정|복지부|관리급여|급여로\s*(청구|인정|산정)")


# 사용자에게 보이면 안 되는 내부 코드 이름 (E: "금액 상태가 'needs_input'으로")
_INTERNAL_CODE_RE = re.compile(r"\b(computed|needs_input|not_covered|not_calculated|withheld|out_of_scope)\b"
                               r"|\b(ASK|NC|OOS|NCALC|WH|POLICY|FSS|DOSU|MANAGED)_[A-Z0-9_]+")


def drop_status_conflicts(text: str, calc: CalcResult, condition_unconfirmed: bool = False) -> tuple[str, list[str]]:
    """계산 상태와 어긋나거나, 정보를 직접 묻거나, 내부 코드가 보이는 LLM 문장을 뺀다.

    보장 여부 단정(coverage_claims)을 계산 상태와 맞춘다. 뺀 자리는 코드가 만든 ① 상태·금액 문장이 이미 채운다.
    - 보장 단정: 금액이 확정(computed)이고 조건도 확인됐을 때만 남긴다
    - 거절 단정: 계산이 보상 안 됨(not_covered)·범위 밖일 때만 남긴다
    - 정보 부족(needs_input)·조건 확인 전: 둘 다 뺀다(정보 부족을 보상 거절처럼 말하지 않게)
    condition_unconfirmed: 보상 여부를 가르는 조건(단순 피로 여부)이 확인 전. 금액이 계산됐어도 단정하지 않는다.
    """
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        claims = coverage_claims(sentence)
        if _INTERNAL_CODE_RE.search(sentence):
            dropped.append(f"[내부 코드] {sentence}")
        elif "affirm" in claims and (condition_unconfirmed or not (calc.amount_status == "computed"
                                                                  or calc.reason in COVERED_NOT_CALCULATED)):
            dropped.append(f"[상태와 어긋남] {sentence}")
        elif "deny" in claims and (calc.amount_status not in ("not_covered", "out_of_scope") or condition_unconfirmed):
            # 계산은 보상 안 됨이 아닌데 지급되지 않는다고 단정 (예: 금감원 횟수 초과를 약관상 거절로 말함, 정보 부족을 거절로 말함)
            dropped.append(f"[상태와 어긋남] {sentence}")
        elif _ASKS_INFO_RE.search(sentence):
            dropped.append(f"[되묻기는 화면이] {sentence}")
        else:
            kept.append(sentence)
    return " ".join(kept).strip(), dropped


# ---------------------------------------------------------------------------
# Fail-Closed: LLM 주장 검증. 검증할 수 없는 주장은 출력하지 않는다.
#   1) 결정적 점검(D1·D2·D5·D7, 문장별 근거 D3): 문장마다 그 문장이 직접 인용한 근거 번호로 판단한다.
#      층의 source_ids로 대신하지 않는다. 숫자가 원문에 있다고 그 주장이 옳다는 뜻은 아니다(필요조건).
#   2) 의미 검증(gpt-4o): 결정적 점검을 통과한 ①·② 사실 주장을 그 문장의 근거 원문과 대조한다(supported만 남김).
#   3) 앞 문장이 빠져 문맥을 잃은 문장('이는 …', '따라서 …')도 뺀다. 인용은 남은 문장의 근거로만 만든다.
# ---------------------------------------------------------------------------

# 금액·비율·한도 금액(①③은 코드 문장만, ②는 인용 원문에 있어야). 날짜 '6월 15일', 세대 '5세대', 조 '제3조', '7/1'은 아님
# 'N일 한도·이내·까지'는 기간 수치다. 'N월 N일까지'(날짜)는 아니다(10/28 A/B Q24 '12월 31일까지'가 원문 '12.31.까지'와 달라 빠짐)
_MONEY_RE = re.compile(r"\d[\d,.]*\s*(?:만\s*\d*\s*천?\s*원|만\s*원|천\s*원|원|%|퍼센트)"
                       r"|(?<![\d,.])(?<!월)(?<!월\s)\d+\s*(?:일당|일\s*(?:한도|이내|까지))")
# 횟수·개수. ①은 그 문장이 인용한 약관 조각 원문에 있어야 한다(Q11 '1개 부위에 대해서만'은 금감원 기준의 말이다).
# '개'를 금지하는 게 아니라 원문 대조다: 약관 원문에 있는 '연간 50회', '1회 통원하여 2종류 이상'은 남는다
_COUNT_QTY_RE = re.compile(r"\d+\s*(?:회|번째|번|개|종류|가지)")
# 계산 방법을 풀어 쓴 말(10/26 H10 '두 부위의 치료비를 합산하여 계산한 결과'). '계산하지 않아요'·'계산되지 않았습니다'는 아님
_CALC_METHOD_RE = re.compile(r"(합산|합쳐|더해)\S*\s*(계산|산정|산출)|계산(한|된|하면)\s*(결과|금액|값)?|산정(된|한|하여|되어)"
                             r"|산출|적용(한|하여|된)\s*(결과|금액)|max\(|min\("
                             r"|\d[\d,]*\s*원?\s+-\s+\d|\d\s*[−×*]\s*\d")  # '80,000원 - 30,000원'. 붙여 쓴 '52-53쪽'·'2026-07-01'은 아님
# 출처 주장: 사례가 있다 / 금감원·복지부 기준에 따르면 / 약관 근거는 …
_CASE_CLAIM_RE = re.compile(r"사례(가|는|도|에서|에\s*따르면|를\s*보면|처럼)")
_STANDARD_CLAIM_RE = re.compile(r"(금감원|금융감독원|복지부|보건복지부|금융위)[^.]{0,20}(에\s*따르면|에서는|에\s*명시|에서\s*(정|규정|안내))")
_POLICY_ATTR_RE = re.compile(r"약관[^.]{0,12}(근거|에\s*따르면|에\s*명시|에서\s*(규정|명시|정한|정하)|제\d+조)"
                             r"|(근거|조항)(는|은)\s*[\"'“‘「]|제\d+조[^.]{0,20}(에서|에\s*따라|에\s*근거|에\s*명시|규정)")
_NEGATED_RE = re.compile(r"확인할\s*수\s*없|확인되지\s*않|찾지\s*못|없습니다|없어요|없으며|없고|아닙니다")
# 인용 라벨: '(약관 제3조 [1][2])', '(근거: [1])', '(금감원 기준 [3])'처럼 번호와 함께 쓰는 출처 이름뿐인 말
#   10/27 Q04: '(약관 제3조 [1][2])'가 한 문장으로 떨어져 '(약관 제3조 )'가 화면에 나갔다
_CITATION_LABEL_RE = re.compile(r"(근거|출처|참고|약관|금감원|금융감독원|보건복지부|복지부|금융위|분쟁조정기준|분쟁해결기준|기준|조항"
                                r"|제\d+조|제\d+항|\d+호|\(\d+\)|및|와|과|등)*")
# 판단을 보류하거나 확인을 안내하는 말. 이런 말로 끝나는 문장도 지급 결과·조건을 말하면(payment_outcome) 사실 주장이다
_PURE_UNCERTAIN_RE = re.compile(r"확인할\s*수\s*없|확인되지\s*않|알\s*수\s*없|찾지\s*못|확정할\s*수\s*없"
                                r"|판단(하기|할\s*수|이|을\s*내릴\s*수)?\s*(어렵|없)")
_UNCERTAIN_RE = re.compile(_PURE_UNCERTAIN_RE.pattern + r"|달라질\s*수\s*있|확인(이|을)?\s*(필요|해\s*보)|문의")
# 지급 결과·조건: 같은 절에 지급 명사와 결과 말이 함께 있으면 가능성 표현이어도 지급에 관한 주장이다.
# '보상에 제한이 있을 수', '보장이 제한될 수'(10/27 Q19·Q27), '적응증에 따라 보장 여부가 달라질 수'(Q26·Q27 ①).
# '보장 여부는 확인할 수 없습니다'처럼 모른다는 말은 결과가 아니다(_PURE_UNCERTAIN_RE를 지우고 본다)
_PAYMENT_NOUN_RE = re.compile(r"보상|보장|지급|보험금|실손\s*보험?\s*(이|의|은)?\s*(적용|처리)|보험\s*적용")
_OUTCOME_RE = re.compile(r"제한|거절|불가|어렵|어려|않|없|안\s*(되|돼)|됩|돼|되며|되고|된다|되는|합니다|해요|하며|한다|받|감액"
                         r"|줄어|달라|결정")


def payment_outcome(body: str) -> bool:
    """문장이 보상·지급의 결과나 조건을 말하는지(가능성 표현 포함). 횟수 기준 설명('부위당 6회로 제한됩니다')은 아니다."""
    for clause in _CLAUSE_SPLIT_RE.split(body):
        if not clause:
            continue
        rest = _PURE_UNCERTAIN_RE.sub(" ", clause)
        if _PAYMENT_NOUN_RE.search(rest) and _OUTCOME_RE.search(_PAYMENT_NOUN_RE.sub(" ", rest)):
            return True
    return False
# 앞 절에 이런 말이 있으면 판단 내용이 든 절이다('이는 X 때문이며, 금액은 확인할 수 없습니다'의 앞 절)
_JUDGEMENT_WORD_RE = re.compile(r"보장|보상|지급|적용|해당|따라|따른|근거|기준|때문|제외|거절|인정")
_PAYMENT_WORD_RE = re.compile(r"보장|보상|지급|보험금|받|환급|공제|한도|부담|%|퍼센트")
# 앞 문장을 가리키는 말로 시작하는 문장. 앞 문장이 빠지면 근거 없이 결론만 남는다(Q24 '이는 약관 제4조(보상하지 않는 사항)와…')
_DEPENDENT_START_RE = re.compile(r"^\s*(이는|이것은|이와\s*(같은|같이|관련된?)|이러한|이런|이\s*(내용|기준|경우|때문|규정|조항)"
                                 r"|이에\s*따라|따라서|그래서|그러므로|그러나|하지만|즉|결국|그\s*결과)")


def _citation_fragment(part: str) -> bool:
    """근거 번호와 인용 라벨('약관 제3조', '근거:')만 있는 조각인지. 라벨 밖의 말이 하나라도 있으면 아니다('50회까지 [1]')."""
    if not _MARKER_RE.search(part):
        return False
    label = re.sub(r"(제\d+조)\([^()\[\]]{1,20}\)", r"\1", _MARKER_RE.sub("", part))  # '제3조(보장종목별 보상내용)'
    return _CITATION_LABEL_RE.fullmatch(re.sub(r"[()\s.,:·]", "", label)) is not None


def _claim_paragraphs(text: str) -> list[list[str]]:
    """줄(문단)마다 문장 목록. 근거 번호와 인용 라벨만 있는 조각은 앞 문장의 번호로 붙인다."""
    paras: list[list[str]] = []
    for line in text.split("\n"):
        out: list[str] = []
        for part in re.split(r"(?<=[.!?])\s+", line):
            if not part.strip():
                continue
            if _citation_fragment(part):  # 앞 문장의 근거 번호로 붙이고 라벨 글자는 버린다(내용 없는 문장으로 내보내지 않음)
                if out:
                    out[-1] += " " + " ".join(m.group(0) for m in _MARKER_RE.finditer(part))
            else:
                out.append(part.strip())
        if out:
            paras.append(out)
    return paras


def _body(sentence: str) -> str:
    return _PAGE_PAREN_RE.sub("", _MARKER_RE.sub("", sentence)).strip()


# 판단·결정의 주체를 단정하는 말('판단은 보험사에서 이루어집니다', '병원이 결정합니다'). 주체와 판단 행위가 원문에 함께 있어야 한다
_ACTOR = r"보험\s*회?사|병원|의사|의료\s*기관|금감원|금융감독원|복지부|보건복지부|정부|심평원"
_DECISION = r"판단|결정|판정|심사|분류"
_AUTHORITY_RES = (
    re.compile(rf"(?P<act>{_DECISION})(?:은|는|이|가|도)\s+(?:[^.,\s]+\s+){{0,2}}?(?P<who>{_ACTOR})\S*?\s*"
               r"(?:에서|가|이|께서)?\s*(?:이루어|내리|내립|하므로|합니다|해요|하며|한다|결정|담당|맡)"),
    re.compile(rf"(?P<who>{_ACTOR})\S*\s*(?:에서|가|이|께서)\s*[^.,]{{0,12}}?(?P<act>{_DECISION})(?:합니다|해요|하며|하므로|한다|을|를|이|하)"),
)


def authority_claim(body: str):
    """판단 주체 단정이면 (판단 행위, 주체) 표현, 아니면 None."""
    for rx in _AUTHORITY_RES:
        m = rx.search(body)
        if m:
            return m["act"], re.sub(r"\s+", "", m["who"])
    return None


def is_claim(body: str) -> bool:
    """사실 주장인지. 판단 보류·확인 안내('…확인할 수 없습니다', '추가 확인이 필요합니다')만 아니다.
    마지막 절이 보류이고, 앞 절에 판단 내용이 없고, 보장·거절 단정과 출처 주장이 없어야 한다.
    가능성 표현이어도 지급 결과·조건을 말하면 사실 주장이다(10/27 Q27 '보장 여부는 치료 횟수와 적응증에 따라 달라질 수
    있습니다'가 판단 보류로 분류돼 검증을 건너뛰었다). '심사'·'의료자문' 같은 낱말로 면제하지 않는다: 그 문장도 검증하고,
    근거가 계산·안내 문장(calc_facts)에 있으면 남는다."""
    if payment_outcome(body):
        return True
    if authority_claim(body):
        return True  # '…판단은 보험사에서 이루어지므로, … 확인할 수 없습니다'(10/29 Q23)도 판단 주체를 단정한 주장이다
    if re.search(r"(증상.*(개선|호전)|병변.*호전|치료.*적정성).*(증명|확인).*(필요|요구)", body):
        return True  # 개선 확인 요구는 단순한 판단 보류가 아니다. 미래 안내도 근거를 확인한다.
    core = re.sub(r"^\s*(또한|특히)\s*,?\s*", "", _DEPENDENT_START_RE.sub("", body)).lstrip(" ,")  # '따라서,'의 '따라'는 판단 내용이 아님
    clauses = [c for c in _CLAUSE_SPLIT_RE.split(core) if c and c.strip()]
    if not clauses or not _UNCERTAIN_RE.search(clauses[-1]):
        return True
    if any(_JUDGEMENT_WORD_RE.search(c) and not _UNCERTAIN_RE.search(c) for c in clauses[:-1]):
        return True
    return bool(coverage_claims(body)) or _unsupported_source_claim(body, []) is not None


def _input_cost_only(body: str, user_input: UserInput | None) -> bool:
    """①의 원 단위 숫자가 사용자가 낸 진료비뿐이고, 그 절이 지급·공제를 말하지 않는지(H15 '치료비 100,000원이 발생하였으나')."""
    costs = {it.cost_krw for it in user_input.visit.all_items() if it.cost_krw} if user_input else set()
    if not costs:
        return False
    for clause in _CLAUSE_SPLIT_RE.split(body):
        if clause and _MONEY_RE.search(clause):
            found = amounts_in(clause)
            if _PAYMENT_WORD_RE.search(clause) or not found or not found <= costs:
                return False
    return True


def _rule_coverages(doc_id: str | None) -> frozenset[str]:
    return frozenset(r.coverage for r in load_rules() if r.layer == "policy" and r.coverage and doc_id in r.doc_ids)


def chunk_coverages(chunk, doc_id: str | None) -> set[str]:
    """약관 조각의 조항 제목이 가리키는 담보 코드. 제목에 담보 이름이 없으면(제4조 공통 등) 빈 집합.
    5세대는 구역(특별약관1 중증·특별약관2 비중증)으로 중증·비중증을 가른다."""
    article, section = _compact(chunk.article), _compact(chunk.section)
    out = set()
    for code in _rule_coverages(doc_id):
        term = coverage_term(code)
        if not term or _compact(term) not in article:
            continue
        if code.startswith("nonsevere_") and "비중증" not in section:
            continue
        if code.startswith("severe_") and ("비중증" in section or "중증" not in section):
            continue
        out.add(code)
    return out


def calc_rule_coverages(calc: CalcResult, doc_id: str | None) -> set[str]:
    """계산이 실제로 쓴 약관 규칙(rule_ids)의 담보. 같은 날 다른 치료를 나눠 계산해 합치면(rules/calc.py _combine)
    담보가 섞여 CalcResult.coverage가 None이 되지만, 부분마다 쓴 담보는 계산이 정한 것이다."""
    used = set(calc.rule_ids)
    return {r.coverage for r in load_rules()
            if r.rule_id in used and r.layer == "policy" and r.coverage and doc_id in r.doc_ids}


def policy_chunk_applies(chunk, calc: CalcResult, user_input: UserInput | None, doc_id: str | None) -> bool:
    """약관 조각이 이번 진료의 담보 조항인지.

    - 계산이 담보를 정했으면 그 담보
    - 담보가 섞여 정하지 못했으면(coverage None) 계산이 실제로 쓴 규칙의 담보 중 하나(10/27 main 병합 뒤: 질병 일반 외래 +
      체외충격파에서 '(2) 질병비급여' 조항이 맞지 않는다고 빠졌다). 조항이 맞아도 문장 내용은 의미 검증이 따로 본다
    - 쓴 규칙이 없으면(되묻기 등) 입력으로 가능한 담보가 모두 이 조항에 해당해야 한다. 담보를 짐작해 정하지 않는다
      (10/26 H14: 상해·질병을 모르는 무릎 주사에 '(1) 상해비급여' 조항을 근거로 들었다)
    """
    codes = chunk_coverages(chunk, doc_id)
    if not codes:
        return True
    if calc.coverage:
        return calc.coverage in codes
    used = calc_rule_coverages(calc, doc_id)
    if used:
        return bool(codes & used)
    if user_input is None:
        return True
    possible = set(inferred_coverages(user_input, calc, doc_id))
    return bool(possible) and possible <= codes


def _set_markers(sentence: str, nums: list[int]) -> str:
    """문장의 근거 번호를 nums로 바꾼다(맞지 않는 번호는 지우고, 앞뒤 문장에서 이어받은 번호를 붙인다)."""
    body = re.sub(r"\s*\(?\s*근거\s*:\s*\)?", "", _MARKER_RE.sub("", sentence)).strip()
    body = re.sub(r"\s*\(\s*[,\s]*\)", "", body)
    return f"{body} [{', '.join(map(str, nums))}]" if nums else body


class _Claim:
    """LLM 문장 하나의 검증 기록."""

    def __init__(self, layer: str, para: int, sentence: str):
        self.layer, self.para, self.sentence = layer, para, sentence
        self.body = _body(sentence)
        self.claim = is_claim(self.body)
        self.nums: list[int] = []
        self.reason: str | None = None
        self.unmarked = False  # 번호가 없어 같은 층 후보로 의미 검증에 넘긴 문장
        self.provenance: list[dict] = []  # 문장 전체가 통과한 뒤에만 주장별 원문 구간·출처를 기록
        self.verbatim_quote = False  # 같은 판 약관 원문을 따옴표로 그대로 옮긴 ① 문장(출처만 가리키는 문장이 아님)


def label_only(body: str) -> bool:
    """근거 번호를 지운 뒤 서술어 없이 라벨만 남은 조각인지('(확인할 수 없는 사항: )', '(주의점 근거: )', '(주의점').
    10/28 A/B Q21: LLM이 '(확인할 수 없는 사항: [3])'처럼 번호만 든 라벨을 써 번호를 지운 뒤 빈 라벨이 화면에 나왔다."""
    s = body.strip()
    return (("(" in s or ":" in s) and re.fullmatch(r"\(?\s*[^()\n.:!?]{0,20}?\s*:?[\s,]*\)?\s*\.?", s) is not None
            and not re.search(r"(다|요|음|함|임)\s*\)?\.?$", s))


# ③의 대상 없는 판단 보류 문장. 무엇을 확인할 수 없는지 말하지 않는다(③ 고정 문구가 이미 심사·자문을 안내).
# '보장 여부를 확정할 수 없습니다'·'치료 이력이 필요합니다'처럼 대상이 있는 문장은 남긴다.
# '이와 관련된 사항/정보/내용/약관은 …'은 대상이 지시어뿐이다(B′ Q08·Q22·Q25). '보험사 심사와 관련된 사항은 …'은 남긴다
# 10/29 실제 30문항: '이 서비스에서는 확인할 수 없는 부분입니다', '이와 관련하여 확인할 수 없는 사항이 있습니다',
# '추가적인 정보가 필요할 경우, 해당 사항에 대한 확인이 필요합니다'(Q01·Q10·Q02)도 대상이 없다
_VACUOUS_UNKNOWN_RE = re.compile(
    r"(?:(?:현재로서는|현재|지금은|아직|이번에는)\s*)?"
    r"(?:(?:이\s*서비스에서는|이와\s*관련하여|이에\s*대해서는)\s*)?"
    r"(?:(?:이와|이에|이것과)\s*관련된\s*(?:사항|정보|내용|약관)\s*[은는이가]?\s*)?"
    r"(?:확인할\s*수\s*없는\s*(?:사항|부분|내용|상태)(?:입니다|이에요|예요|이\s*있습니다|이\s*있어요)"
    r"|확인할\s*수\s*없습니다|확인이\s*어렵습니다"
    r"|(?:추가적인\s*정보가\s*필요할\s*경우,?\s*)?(?:해당\s*사항에\s*대한\s*확인이\s*필요합니다|확인할\s*수\s*없습니다))\.?")


def screen_claim(c: _Claim, retrieved: list[RetrievedChunk], chunk_map: dict, calc: CalcResult,
                 user_input: UserInput | None, doc_id: str | None, recover_unmarked: bool = False) -> str | None:
    """결정적 점검. 빼야 하면 사유, 아니면 None. c.nums는 이 문장이 쓸 수 있는 근거 번호로 정한다.

    - D3 ①·②의 사실 주장은 그 문장이 직접 인용한 근거가 있어야 한다. 번호는 층에 맞아야(①약관·②공개 기준) 하고,
      약관 조각은 이번 진료의 담보 조항이어야 한다. 층의 source_ids로 대신하지 않는다. ③은 인용하지 않는다
    - D7 계산 방법을 풀어 쓴 문장은 층과 관계없이 뺀다(계산 설명은 코드 formula_text만)
    - D1 ①③의 금액·비율 숫자는 코드 문장만(①은 사용자가 낸 진료비를 말하는 절만 예외). ③은 횟수도 코드만.
      ①의 횟수·개수는 인용한 약관 조각 원문에 있어야 한다(Q11)
    - D2 ②의 숫자는 그 문장이 인용한 공개 기준 조각 원문에 있어야 한다(H11·H17 '연간 50회'는 약관 표의 숫자, H10 '1개 부위')
    - D5 출처 주장('사례가 있다', '금감원 기준에 따르면', '약관 근거는')은 맞는 종류의 문서를 그 문장이 인용해야 한다
    - 단순 피로 조건은 인용 원문에 피로 이야기가 있어야 한다(H16 ② '단순한 피로 해소가 아닌…'을 도수치료 분쟁 개요로 인용)
    """
    if label_only(c.body):
        return "내용 없는 라벨"
    # '또한, …'처럼 이어 주는 말로 시작해도 대상 없는 보류 문장이다(10/29 Q01: 앞 문장이 빠진 뒤 '또한'만 떼어져 남았다)
    if c.layer == "unknown" and _VACUOUS_UNKNOWN_RE.fullmatch(_LEAD_RE.sub("", c.body.strip(), count=1)):
        return "대상 없는 판단 보류"
    fits = {"policy_amount": lambda ch: ch.layer == "policy" and ch.doc_id == doc_id
                                        and policy_chunk_applies(ch, calc, user_input, doc_id),
            "public_caution": lambda ch: ch.layer != "policy"}.get(c.layer)
    marked = [n for n in dict.fromkeys(_marker_nums(c.sentence)) if 1 <= n <= len(retrieved)]
    fit = lambda ns: [n for n in ns if fits and retrieved[n - 1].chunk_id in chunk_map  # noqa: E731
                      and fits(chunk_map[retrieved[n - 1].chunk_id])]
    c.nums = fit(marked)
    needs_evidence = c.claim and c.layer in ("policy_amount", "public_caution")
    if not c.claim or c.layer == "unknown":
        c.nums = []  # 판단 보류 문장과 ③은 인용하지 않는다(검증하지 않은 근거를 인용 목록에 올리지 않게)
    elif not marked and recover_unmarked:
        # 번호를 빠뜨린 사실 문장(10/27 Q14·Q25): 이미 고른 근거 중 이 층에 맞는(①은 같은 판·담보 약관) 조각만 후보로
        # 의미 검증에 보낸다. 근거 문장(quote)이 든 조각만 인용으로 남고, 없으면 빠진다. 입력·계산 출처면 인용하지 않는다
        c.nums, c.unmarked = fit(range(1, len(retrieved) + 1)), True
    body = c.body
    money = [m.group(0) for m in _MONEY_RE.finditer(body)]
    counts = [m.group(0) for m in _COUNT_QTY_RE.finditer(body)]
    if _CALC_METHOD_RE.search(body):
        return "계산 방법은 코드가"
    if c.layer == "unknown" and (money or counts):
        return "①③의 수치는 코드가"
    if c.layer == "policy_amount" and money and not _input_cost_only(body, user_input):
        return "①③의 수치는 코드가"
    if needs_evidence and marked and not c.nums:
        return "근거 조항이 이번 진료에 맞지 않음"
    # 보상 제외 결론의 계산 근거에 약관이 없으면(정부 안내 분류) 그 결론을 약관 내용으로 말하지 않는다
    # (10/29 검증 A/B: Q23 '이는 약관에 명시된 내용으로, 7월 1일 이후 비급여 도수치료는 개인적 필요로…'를 검증 모델이 통과시켰다)
    no_policy_basis = (calc.amount_status == "not_covered" and calc.evidence
                       and not any((d := load_documents().get(e.doc_id)) is not None and d.layer == "policy"
                                   for e in calc.evidence))
    if c.layer == "policy_amount" and c.claim and no_policy_basis and _POLICY_ATTR_RE.search(body):
        return "정부 안내 분류를 약관 내용으로 씀"
    # '약관'이라는 말이 없어도 그 보상 제외 결론을 약관 조각 인용으로 단정하면 같은 혼동이다
    # (10/29 최종 실행 Q15: '이번 도수치료는 비급여로 진행되었기 때문에 실손의료보험에서 보장되지 않습니다. [약관 3대비급여 표]')
    if (c.layer == "policy_amount" and c.claim and no_policy_basis and "deny" in coverage_claims(body)
            and any(retrieved[n - 1].layer == "policy" for n in c.nums)):
        return "정부 안내 분류를 약관 근거로 인용"
    if needs_evidence and not marked and not c.unmarked:
        return "문장 근거 없음"
    cited = [chunk_map[retrieved[n - 1].chunk_id] for n in c.nums]
    if not c.unmarked:  # 번호 없는 문장은 근거 문장이 정해진 뒤(check_quote) 그 조각으로 본다
        reason = _quantity_reason(c, cited)
        if reason:
            return reason
        if c.claim and c.layer != "unknown" and _FATIGUE_WORD_RE.search(body) \
                and not any(_FATIGUE_WORD_RE.search(ch.text) for ch in cited):
            return "피로 조건이 인용 원문에 없음"
        return _unsupported_source_claim(body, cited)
    return None


def _quantity_reason(c: _Claim, cited: list) -> str | None:
    """①의 횟수·개수, ②의 숫자가 그 문장의 근거 조각 원문에 있는지(D1·D2). 없으면 사유."""
    money = [m.group(0) for m in _MONEY_RE.finditer(c.body)]
    counts = [m.group(0) for m in _COUNT_QTY_RE.finditer(c.body)]
    cited_text = " ".join(_compact(ch if isinstance(ch, str) else ch.text) for ch in cited)
    if c.layer == "policy_amount" and counts and not all(_compact(q) in cited_text for q in counts):
        return "①의 횟수가 인용 약관에 없음"
    if c.layer == "public_caution" and (money or counts) and not all(_compact(q) in cited_text for q in money + counts):
        return "②의 수치가 인용 원문에 없음"
    return None


def verify_claims(layer: str, text: str, retrieved: list[RetrievedChunk], chunk_map: dict, calc: CalcResult,
                  user_input: UserInput | None = None, doc_id: str | None = None,
                  recover_unmarked: bool = False) -> tuple[list[_Claim], list[str]]:
    """LLM 층 글(근거 번호 [n] 그대로)을 문장마다 결정적으로 점검한다. (문장 기록, 뺀 문장).

    근거 번호를 문단 끝에 몰아 적은 경우('A. B. C. [1]')는 번호가 없는 사실 주장 문장이 같은 문단에서 바로 뒤에 오는
    번호를 이어받는다. 층의 source_ids는 쓰지 않는다. 이어받은 번호도 그 문장의 근거로 다시 점검하고 의미 검증을 거친다.
    recover_unmarked: 번호가 하나도 없는 사실 문장을 빼지 않고 같은 층 후보로 의미 검증에 넘긴다(의미 검증이 있을 때만)
    """
    claims = [_Claim(layer, p, s) for p, para in enumerate(_claim_paragraphs(text)) for s in para]
    for i, c in enumerate(claims):
        if c.claim and not _marker_nums(c.sentence):
            nxt = next((d for d in claims[i + 1:] if d.para == c.para and _marker_nums(d.sentence)), None)
            if nxt is not None:
                c.sentence = f"{c.sentence} [{', '.join(map(str, _marker_nums(nxt.sentence)))}]"
    dropped = []
    for c in claims:
        c.reason = screen_claim(c, retrieved, chunk_map, calc, user_input, doc_id, recover_unmarked)
        if c.reason:
            dropped.append(f"[{c.reason}] {c.sentence}")
    return claims, dropped


def _unsupported_source_claim(body: str, cited_chunks: list) -> str | None:
    """출처 주장(D5)을 절마다 본다. 근거가 없는 주장이 있으면 그 사유, 없으면 None.

    없다고 말하는 절('사례는 확인할 수 없습니다'), 조건 절('사례가 있다면')은 주장이 아니다. 한 절의 부정이 다른 절의 존재
    주장을 면제하지 않는다(H20 '분쟁 사례는 있지만, … 것은 아닙니다')."""
    carried = False
    for clause in _CLAUSE_SPLIT_RE.split(body):
        if not clause or not clause.strip():
            continue
        conditional = carried or bool(_CONDITIONAL_RE.search(clause))
        carried = bool(_CONDITIONAL_END_RE.search(clause.strip()))
        if conditional or _NEGATED_RE.search(clause):
            continue
        if _CASE_CLAIM_RE.search(clause) and not any(c.layer == "fss_case" for c in cited_chunks):
            return "사례 출처를 인용하지 않음"
        if _STANDARD_CLAIM_RE.search(clause) and not any(c.layer != "policy" for c in cited_chunks):
            return "공개 기준 출처를 인용하지 않음"
        if _POLICY_ATTR_RE.search(clause) and not any(c.layer == "policy" for c in cited_chunks):
            return "약관 출처를 인용하지 않음"
    return None


# ①에서 코드 문장과 같은 말이라 뺀 문장(금액·계산 되풀이). 코드 문장이 그 자리에 있어 뒤 문장의 '이는'이 가리킬 것이 남는다
# (10/27 H19 '보험금은 0원입니다' 뒤의 '이는 5세대 … 비급여 주사 치료는 보상하지 않기 때문입니다')
_CODE_RESTATED = ("①③의 수치는 코드가", "계산 방법은 코드가", "계산 설명은 코드가")


def drop_orphans(claims: list[_Claim]) -> list[str]:
    """앞 문장이 빠져 문맥을 잃은 사실 주장을 뺀다(같은 층 초안에서 바로 앞 문장이 빠졌고 '이는·따라서…'로 시작). 연쇄로 본다.
    판단 보류 문장('따라서 … 확인할 수 없습니다')은 앞 문장 없이도 맞는 말이라 남긴다."""
    dropped, changed = [], True
    while changed:
        changed = False
        for prev, c in zip(claims, claims[1:]):
            lost = prev.reason is not None and not (prev.layer == "policy_amount" and prev.reason in _CODE_RESTATED)
            # 약관 원문을 그대로 옮긴 문장은 앞 문장 없이도 내용이 선다(verbatim_policy_quote)
            if c.reason is None and c.claim and lost and _DEPENDENT_START_RE.search(c.body) and not c.verbatim_quote:
                c.reason = "앞 문장이 빠져 문맥이 없음"
                dropped.append(f"[{c.reason}] {c.sentence}")
                changed = True
    return dropped


# ---- 의미 검증: 답변 생성(config.model)과 별도 설정 -------------------------
VERIFIER_MODEL = "gpt-4o-mini"
VERIFIER_TIMEOUT_S = 40


def verifier_model() -> str:
    """의미 검증 전용 설정. .env/환경의 SILSON_VERIFIER_MODEL로 기본값을 바꿀 수 있다.

    답변 생성은 기존 ExperimentConfig.model을 사용한다. 공개 스키마를 늘리지 않고 두 역할을 분리한다.
    """
    return os.environ.get("SILSON_VERIFIER_MODEL", "").strip() or VERIFIER_MODEL


# 기본 temperature(1)만 받는 추론 모델. temperature=0을 보내면 400으로 모든 검증 호출이 실패해 문장이 다 빠진다.
# 10/28 gpt-6-luna: "temperature does not support 0 … Only the default (1) value is supported", seed는 받음.
_DEFAULT_TEMPERATURE_ONLY = ("gpt-5", "gpt-6", "o1", "o3", "o4")


def verifier_llm_kwargs(model: str) -> dict:
    """의미 검증 ChatOpenAI 인자. gpt-4o-mini 등은 그대로 temperature=0이다."""
    kwargs = dict(model=model, seed=7, timeout=VERIFIER_TIMEOUT_S, max_retries=1)
    if not model.startswith(_DEFAULT_TEMPERATURE_ONLY):
        kwargs["temperature"] = 0
    return kwargs


VERIFIER_PROMPT = """\
당신은 보험 안내 문장의 근거를 검증하는 검증자예요. 문장을 고치거나 새 내용을 쓰지 않고 판정만 해요.

검증 대상은 item.sentence 하나이며, 그 문장의 evidence(직접 인용한 원문 조각)와 context만으로 판정해요.
일반 상식이나 다른 보험 지식으로 보충하지 않아요. context의 예문을 추가 검증 대상으로 취급하지 않아요.

- supported: evidence 원문이 그 문장의 주장(보장·지급·거절, 적용 조건, 대상 치료, 기준 내용, 사례 내용, 조항이 무엇을 정하는지)을
  직접 말하고, context의 계산 상태·사용자 조건과도 맞아요. 말을 바꿔 쓴 것은 괜찮아요.
- contradicted: evidence 원문이나 context의 계산 상태와 어긋나요.
- insufficient: 다음 중 하나라도 해당해요.
  · evidence에 그 주장이 없거나 일부만 있어요. 숫자나 낱말이 같아도 뜻(대상·조건·기간)이 다르면 없는 거예요.
  · 사용자 조건에서 확인되지 않은 사실(상해인지 질병인지, 입원·통원, 특약 가입, 치료 목적 등)을 사실로 전제해요.
  · 다른 담보·다른 세대·다른 판, 또는 진료일 뒤에 시행된 기준을 근거로 해요.
  · layer가 ①인데 금감원·복지부 같은 외부 기준의 내용을 약관상 조건이나 결론처럼 말해요.
  · layer가 ②인데 외부 기준(분쟁조정 기준·정부 안내)을 보험사의 확정 지급·거절 결정처럼 단정해요.
  · 분쟁 사례의 존재나 내용을 evidence의 사례 원문보다 넓게 말해요.
  · 사용자가 말한 개인 진료 사실을 일반 약관·기준 원문으로 입증하려고 해요(입력 자체는 user_input으로 확인해요).
- 분쟁조정 기준·사례 원문의 '(금융소비자 주장)', '(보험회사 주장)', '민원내용'은 당사자의 주장이에요. 금감원의 판단·기준이나
  확정된 지급·거절 사유가 아니에요. 문장이 당사자 주장을 기준·주의점·결론처럼 쓰면(예: 보험회사 주장을 근거로 '거절될 수
  있습니다') insufficient예요. 금감원의 판단은 '분쟁조정기준'·'처리결과'·'판단' 부분이에요. 판단 주체와 결론을 바꾸지 않아야 해요.
  evidence의 party_claims에 든 글은 당사자 주장이에요. quote는 party_claims가 아닌 부분에서 골라요. 문장이 그 당사자의
  주장이라고 밝히는 경우에만 party_claims에서 고를 수 있어요. 같은 뜻이 기준·배경 부분에도 있으면 그 부분을 골라요.
- 금감원 분쟁조정기준은 분쟁이 생겼을 때 보는 기준이에요. 문장 전체가 그 성격(분쟁조정에서 보는 기준)으로 읽혀야 해요.
  기준의 지급 범위를 보험사가 실제로 지급하거나 거절하는 결과처럼 단정하면, '금감원'·'기준'이라는 말이 있어도 insufficient예요.
- 기준의 조건이 이번 진료에 해당하지 않으면(context의 body_part_count가 1인데 '같은 회차 다수 부위' 조건, warnings에 없는
  기준 초과 등) 그 조건을 이번 진료의 주의점처럼 단정한 문장은 insufficient예요. '참고로 일반적으로는'처럼 이번 진료와
  구분해 기준 내용을 설명한 문장은 그 내용이 evidence에 있으면 supported예요.
- 계산 상태가 computed가 아니면(정보 필요·보상하지 않음 등) 그와 다른 보장·지급 단정은 contradicted예요.
- source: 문장의 근거가 있는 곳이에요.
  · evidence: 근거 조각(evidence) 원문. 약관·기준·사례가 정한 보장·지급 조건, 면책, 한도, 기준 내용은 모두 evidence예요.
  · user_input: context의 question·visit_facts에 있는 사용자 입력을 되풀이한 문장(예: '어깨와 발목을 같은 날 치료받으셨어요').
  · calc_result: context의 calc_facts에 있는 계산 결과·횟수 현황·되묻기·안내 문장과 같은 내용.
  입력 사실이나 계산 결과에 지급·보장 조건, 면책, 보상 여부를 새로 덧붙였으면 evidence로 판정하고 그 조건을 evidence로 검증해요.
- '…에 따라 달라질 수 있습니다', '제한될 수 있습니다' 같은 가능성 표현도 그 조건·결과가 evidence나 calc_facts에 있어야
  supported예요. 가능성 표현이라는 이유로 supported로 두지 않아요.
- calc_facts의 횟수 현황(이번 치료 회차, 증상 개선 확인이 필요한 다음 회차 등)과 맞지 않는 조건(예: 2회째인데 11회째부터의
  증상 개선 확인)을 이번 진료의 조건처럼 말하면 insufficient예요.
- 근거는 source에 맞는 원문 구간 ID로 지정해요. evidence는 선택 청크, user_input은 구조화된 입력 사실,
  calc_result는 계산·안내 사실의 구간이에요. 요약하거나 비연속 원문을 합치지 않아요. 여러 구간은 각각 지정해요.
- reason에는 판정 이유를 한 문장으로 써요. 확신이 없으면 insufficient로 판정해요."""


class ClaimVerdict(BaseModel):
    """의미 검증 결과 하나(이 모듈 안에서만 쓰는 기록). quote: 출처(source)에서 그대로 옮긴 뒷받침 글."""
    model_config = ConfigDict(extra="forbid")
    id: int
    verdict: Literal["supported", "contradicted", "insufficient"]
    reason: str
    quote: str
    source: Literal["evidence", "user_input", "calc_result"]
    atoms: list["AtomProof"] = Field(default_factory=list)


class AtomProof(BaseModel):
    """원문 문장의 연속 부분 주장. 모델이 새로 쓴 요약은 허용하지 않는다."""
    model_config = ConfigDict(extra="forbid")
    text: str
    verdict: Literal["supported", "contradicted", "insufficient"]
    source: Literal["evidence", "user_input", "calc_result"]
    span_ids: list[str]
    reason: str


class SentenceProof(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(strict=True)
    complete: bool = Field(strict=True)
    atoms: list[AtomProof]


class SentenceProofs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    results: list[SentenceProof]


def proof_schema(item: dict, context: dict) -> type[BaseModel]:
    """이 요청에 실제로 든 원문 구간 ID만 고를 수 있는 응답 모양(출처별 enum). 구간이 하나도 없으면 SentenceProof.

    10/27 문장별 mini: 구간 ID 자리에 청크 ID만 적어 supported 판정 문장 10개가 '출처 불일치'로 빠졌다.
    청크 ID는 계속 유효한 구간으로 인정하지 않는다(_check_proofs). 응답은 SentenceProof로 다시 검증한다.
    """
    ids = {"evidence": [s["id"] for e in item.get("evidence", []) for s in e["spans"]]}
    for s in context.get("source_spans", []):
        ids.setdefault(s["source"], []).append(s["id"])
    verdict = Literal["supported", "contradicted", "insufficient"]
    variants = []
    for source in ("evidence", "user_input", "calc_result"):
        found = tuple(dict.fromkeys(ids.get(source, [])))
        if found:
            variants.append(create_model(
                "".join(w.title() for w in source.split("_")) + "Atom", __config__=ConfigDict(extra="forbid"),
                text=(str, ...), verdict=(verdict, ...), source=(Literal[source], ...),
                span_ids=(list[Literal[found]], ...), reason=(str, ...)))
    if not variants:
        return SentenceProof
    atom = variants[0] if len(variants) == 1 else Union[tuple(variants)]
    return create_model("SentenceProof", __config__=ConfigDict(extra="forbid"),
                        id=(int, Field(strict=True)), complete=(bool, Field(strict=True)), atoms=(list[atom], ...))


PROOF_PROMPT = """
이번 요청의 검증 대상은 item.sentence 하나뿐이며 출력은 단일 SentenceProof 객체이다.
id는 item.id를 그대로 반환한다. results 배열이나 다른 문장의 결과를 반환하지 않는다.
context와 antecedent는 참고 자료이며 검증 대상 문장이 아니다.
문장을 고치거나 요약하지 않는다. sentence를 여러 주장으로 분해하되 모든 글자를 순서대로 보존한다.
required_boundaries는 독립 주장이 시작되는 문자 위치이다. 해당 위치를 가로지르는 atom은 만들지 않는다.
부정·예외·조건절은 그 조건이 걸리는 주장과 함께 둔다. 여러 독립 주장이나 나열된 지급 조건은 모두 검증한다.
나열된 조건을 하나의 atom에 두더라도 각각 지지되어야 supported이다.
complete는 문장 분해의 완결성이다. 근거가 부족한 주장도 생략하지 않고 insufficient로 반환한다.
문장 전체의 분해 자체가 불가능할 때만 complete=false이다.
각 atom의 source와 span_ids를 지정한다. span_ids는 입력으로 제공된 연속 원문 구간 ID만 사용한다.
서로 떨어진 표 행과 주석은 각각의 ID로 지정한다. quote를 합성하지 않는다.
evidence의 text 전체는 문맥이며 인용한 spans와 모든 필수 주장 사이에 실제 의미적 지지가 있어야 한다.
일반 조항·시행 발표·제목만으로 개인 치료 사실, 청구 안내, 구체적인 제도 변경을 입증하지 않는다.
antecedent가 있으면 출처 문장이 가리키는 그 주장 자체가 해당 조항으로 지지되어야 한다.
계산이 만든 금액·상태를 가리키는 출처 설명에서는 금액을 다시 계산하지 않는다.
calculation_evidence와 실제 조항 본문이 그 출처 연결을 지지하는지 확인한다. 제목 존재만으로 제도 변경을 입증하지 않는다.
user_input은 structured_visit와 일치하는 개인 사실, calc_result는 계산·안내 사실이다. 일반 약관을 개인 사실의 출처로 쓰지 않는다.
현재 회차와 counters의 next_review_at을 비교한다. 미래 조건을 현재 요구로 말하면 insufficient이다.
visit_date가 없으면 적용 여부 미상이지 적용 불가가 아니다. 시행일과 관리급여 등 적용 범위를 밝힌 일반 설명은 가능하다.
날짜 미상인데 이번 진료에 적용된다고 단정하는 문장은 insufficient이다. 최대 인정 횟수의 예외 조건을 생략하지 않는다.
required_policy_conditions가 있으면 그 조건을 확인하지 않은 현재 지급·보장 단정은 insufficient이다.
조건이 확인된 경우라는 가정과 실제로 확인됐다는 단정을 구분한다. 예상 금액 계산만으로 조건 충족을 추정하지 않는다.
supported가 아닌 atom도 생략하지 않는다. 모든 필수 atom이 supported일 때만 문장 전체가 지지된다.
"""


class ClaimVerdicts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    results: list[ClaimVerdict]


def _call_verifier(items: list[dict], context: dict) -> list[ClaimVerdict]:
    """문장마다 독립 호출한다. 목록 인터페이스는 조립기·로컬 평가 스크립트와의 연결용이다.

    한 문장의 실패는 그 문장만 거부하고 다음 문장을 계속 검증한다. 실제 API 호출 수는 items 수다.
    """
    from dotenv import load_dotenv
    from langchain_openai import ChatOpenAI

    ids = [item["id"] for item in items]
    if any(type(i) is not int for i in ids):
        raise ValueError("검증 요청의 문장 ID는 정수여야 해요")
    if len(ids) != len(set(ids)):
        raise ValueError("검증 요청의 문장 ID가 중복됐어요")
    if not items:
        return []
    load_dotenv(ROOT / ".env")
    llm = ChatOpenAI(**verifier_llm_kwargs(verifier_model()))
    results = []
    for item in items:
        try:
            structured = llm.with_structured_output(proof_schema(item, context), method="json_schema", strict=True,
                                                    include_raw=True)
            out = structured.invoke([("system", VERIFIER_PROMPT + PROOF_PROMPT),
                                     ("human", json.dumps({"context": context, "item": item}, ensure_ascii=False))])
            if out.get("parsing_error") is not None or out.get("parsed") is None:
                raise ValueError(f"의미 검증 출력을 읽지 못했어요: {out.get('parsing_error')}")
            parsed = out["parsed"]
            r = SentenceProof.model_validate(parsed.model_dump() if isinstance(parsed, BaseModel) else parsed)
            if r.id != item["id"]:
                raise ValueError(f"응답 문장 ID 불일치: 요청 {item['id']}, 응답 {r.id}")
            results.append(ClaimVerdict(id=r.id, verdict="supported" if r.complete and r.atoms else "insufficient",
                                       reason="주장 분해 완료" if r.complete else "주장 분해 불확실",
                                       quote="", source="evidence", atoms=r.atoms))
        except Exception as e:  # 한 문장 실패로 다른 문장의 판정을 잃지 않는다
            reason = f"의미 검증 실패: {type(e).__name__}: {e}"[:200]
            logger.warning("문장 %s 검증 실패: %s", item["id"], reason)
            results.append(ClaimVerdict(id=item["id"], verdict="insufficient", reason=reason,
                                       quote="", source="evidence"))
    return results


_LAYER_NAMES = {"policy_amount": "① 약관상 예상 금액", "public_caution": "② 공개 기준상 주의점", "unknown": "③ 확인할 수 없는 것"}


_VISIT_TYPE_KO = {"outpatient": "통원", "inpatient": "입원"}


# 입력 사실로 보낼 질환 이름. 코드표 라벨의 '…로 업무·일상생활에 지장이 없음'은 사용자가 말한 내용이 아니라 코드 정의다
_DISEASE_FACT_NAMES = {"simple_fatigue": "단순한 피로·권태"}


def visit_facts(user_input: UserInput | None) -> list[str]:
    """사용자 입력 사실을 화면 말로(의미 검증의 user_input 출처). 질문 문장은 따로 둔다."""
    if user_input is None:
        return []
    v, facts = user_input.visit, []
    if v.visit_date:
        facts.append(f"진료일 {v.visit_date:%Y-%m-%d} ({v.visit_date.year}년 {v.visit_date.month}월 {v.visit_date.day}일)")
    cert = user_input.certificate
    if cert is not None and cert.contract_date:
        d = cert.contract_date
        facts.append(f"계약일 {d:%Y-%m-%d} ({d.year}년 {d.month}월 {d.day}일 가입)")
    if v.visit_type:
        facts.append(_VISIT_TYPE_KO.get(v.visit_type, v.visit_type))
    if v.cause:
        facts.append(CAUSE_LABELS[v.cause])
    if v.severity:
        facts.append(SEVERITY_LABELS[v.severity])
    if v.disease and v.disease != "other":
        # 10/28 A/B Q17: 입력에 단순 피로가 있는데 이 목록에 없어 검증 모델이 '피로인지 확인되지 않음'으로 면책 설명을 뺐다.
        # 사용자가 입력한 사유를 긍정형 사실로 적는다('…아님' 같은 부정 표현은 사실 자체를 미확인으로 읽혔다, B′ Q17).
        # 의사 진단이라고 쓰지 않고, 입력에 없는 증상·일상생활 지장 여부도 붙이지 않는다(자유 서술 disease_text는 보내지 않음).
        facts.append(f"사용자가 입력한 진료 사유: {_DISEASE_FACT_NAMES.get(v.disease) or DISEASE_LABELS[v.disease].split(' (')[0]}")
    for it in v.all_items():
        parts = [TREATMENT_LABELS[it.treatment].split(" (")[0] if it.treatment else "치료 모름"]
        parts += [BODY_PART_LABELS[b] for b in (it.body_parts or [])]
        if it.cost_krw:
            parts.append(f"{it.cost_krw:,}원")
        if it.billing_category:
            parts.append({"nonbenefit": "비급여", "benefit": "급여"}.get(it.billing_category, it.billing_category))
        facts.append(" ".join(parts))
    return facts


def calc_facts(calc: CalcResult, user_input: UserInput | None, unknown_notes: list[str] | None = None,
               fatigue_alt: CalcResult | None = None) -> list[str]:
    """계산 결과·횟수 현황·되묻기·안내 문장(의미 검증의 calc_result 출처). 화면에 코드가 보이는 문장 그대로다.
    10/27 Q21: 의미 검증 맥락에 횟수 현황이 없어 2회째 진료에 11회째부터의 증상 개선 확인 조건을 승인했다."""
    n = len(user_input.visit.all_items()) if user_input else None
    facts = [amount_text(calc, user_input, fatigue_alt), public_warning_text(calc)]
    facts += [counter_line(c, None, n) for c in calc.counters]
    facts += [REASON_INFO[calc.reason][1]] if calc.reason else []
    facts += [WARNING_INFO[w][1] for w in calc.warnings]
    facts += [ASK_TEMPLATES.get(a, a) for a in calc.ask_back]
    facts += list(unknown_notes or []) + [INSURER_REVIEW]
    return [f for f in facts if f]


def _verifier_context(calc: CalcResult, user_input: UserInput | None, doc_id: str | None,
                      condition_unconfirmed: bool, facts: list[str] | None = None) -> dict:
    return {
        "structured_visit": structured_visit(user_input),
        "visit_date": str(user_input.visit.visit_date) if user_input and user_input.visit.visit_date else None,
        "counters": [c.model_dump(mode="json") for c in calc.counters],
        "required_policy_conditions": required_policy_conditions(calc),
        "calculation_evidence": [e.model_dump(mode="json") for e in calc.evidence],
        "question": user_input.question if user_input else None,  # answer()가 pii_masked를 확인한 질문만
        "visit_facts": visit_facts(user_input),
        "calc_facts": facts if facts is not None else calc_facts(calc, user_input),
        # 계산이 아직 정하지 못해 되묻는 정보(되묻기 문장). 지급 여부가 이 정보에 따라 달라진다는 문장의 근거가 된다
        "pending_facts": [ASK_TEMPLATES.get(a, a) for a in calc.ask_back],
        "policy_doc_id": doc_id,
        "amount_status": f"{calc.amount_status}: {AMOUNT_STATUS_LABELS[calc.amount_status]}",
        "coverage": COVERAGE_LABELS.get(calc.coverage) if calc.coverage else "정해지지 않음",
        "reason": REASON_INFO[calc.reason][1] if calc.reason else None,
        "warnings": [WARNING_INFO[w][1] for w in calc.warnings],
        "condition_unconfirmed": condition_unconfirmed,
        # 기준 조건이 이번 진료에 해당하는지 볼 수 있게(10/27 H17: 어깨 한 부위인데 '같은 회차 다수 부위' 조건을 주의점으로 씀)
        "body_part_count": len({p for it in user_input.visit.all_items() for p in (it.body_parts or [])}) if user_input else None,
        "same_day_item_count": len(user_input.visit.all_items()) if user_input else None,
    }


def required_policy_conditions(calc: CalcResult) -> list[dict]:
    """계산기가 남긴 약관 조건만 재사용한다. 공개 기준의 되묻기를 약관 지급 조건으로 바꾸지 않는다."""
    if "ASK_IMPROVEMENT" not in calc.ask_back and "POLICY_REVIEW_10" not in calc.warnings:
        return []
    used = set(calc.rule_ids)
    rules = [r for r in load_rules() if r.rule_id in used and r.layer == "policy"
             and r.param in ("first_block_count", "review_block_count")]
    return [{"code": "ASK_IMPROVEMENT", "description": "객관적인 검사결과에 따른 증상 개선·병변 호전 확인",
             "rules": [r.model_dump(mode="json") for r in rules]}]


_IMPROVEMENT_IF_RE = re.compile(
    r"(?:증상(?:의)?\s*개선|병변\s*호전)[^.!?;]{0,40}?(?:확인|입증)"
    r"(?:되면|된다면|받았다면|되었을\s*때|(?:된|되는|받은)\s*경우(?:에만|라면|에는|에|만)?(?=[,\s]))")


def mandatory_condition_reason(body: str, context: dict) -> str | None:
    """현재 지급 확정을 허용하지 않는 미확인 약관 조건. 숫자·회차 판단은 기존 계산기 결과에 따른다."""
    required = context.get("required_policy_conditions", [])
    if not required:
        return None
    positives = list(_AFFIRM_COVERED_RE.finditer(body)) + list(re.finditer(
        r"(?:보장|보상|지급)(?:이|은|을)?\s*(?:가능합니다|가능해요|합니다|해요|확정됩니다)", body))
    if not positives:
        return None
    current = re.search(r"이번|현재|귀하|고객|해당\s*치료|이\s*치료", body)
    if not current and re.search(r"약관|조항|일반|연간|회당|한도|기준", body):
        return None  # 일반 약관 설명은 현재 조건이 충족됐다는 주장이 아니다
    for positive in positives:
        # 다른 절의 면책·부정 표현으로 이 절의 지급 확정을 면제하지 않는다.
        boundaries = list(_CLAUSE_SPLIT_RE.finditer(body))
        clause_start = max((m.end() for m in boundaries if m.end() <= positive.start()), default=0)
        clause_end = min((m.start() for m in boundaries if m.start() >= positive.end()), default=len(body))
        if (_PURE_UNCERTAIN_RE.search(body[clause_start:clause_end]) and
                re.search(r"되는|받는|받으실|받을", positive.group(0))):
            continue
        if any(r["code"] == "ASK_IMPROVEMENT" for r in required):
            guarded = any(m.end() <= positive.start() and not re.search(
                r"[.!?;]|하지만|그러나|불구|상관없이|무관", body[m.end():positive.start()])
                for m in _IMPROVEMENT_IF_RE.finditer(body))
            if not guarded:
                return "미확인 약관 지급 조건을 생략한 보장·지급 확정"
    return None


def structured_visit(user_input: UserInput | None) -> dict | None:
    """검증에 필요한 기존 코드·수치만 전달한다. 질환 자유문장·영수증 원문을 추가 전송하지 않는다."""
    if user_input is None:
        return None
    v = user_input.visit
    fields = ("treatment", "body_parts", "cost_krw", "billing_category")
    return {"visit_date": str(v.visit_date) if v.visit_date else None, "visit_type": v.visit_type,
            "cause": v.cause, "severity": v.severity, "disease": v.disease,
            "items": [{k: getattr(it, k) for k in fields} for it in v.all_items()]}


_PARTY_SPAN_RE = re.compile(r"(?:▹\s*)?\(\s*(금융소비자|보험회사)\s*주장\s*\)|▣\s*민원\s*내용")


def party_claim_spans(text: str) -> list[dict]:
    """원문의 당사자 주장 구역(다음 구역 표시 ▹▣◈□ 전까지). 의미 검증에 '이 부분은 당사자 주장'이라고 따로 알린다."""
    spans = []
    for m in _PARTY_SPAN_RE.finditer(text):
        end = _SECTION_MARK_RE.search(text, m.end())
        spans.append({"party": f"{m.group(1)} 주장" if m.group(1) else "민원내용(신청인 주장)",
                      "text": text[m.end():end.start() if end else len(text)].strip()})
    return spans


def _verifier_item(i: int, c: _Claim, retrieved: list[RetrievedChunk], chunk_map: dict) -> dict:
    evidence = []
    for n in c.nums:
        r = retrieved[n - 1]
        ch = chunk_map[r.chunk_id]
        doc = load_documents().get(r.doc_id)
        evidence.append({"chunk_id": r.chunk_id, "doc_id": r.doc_id, "title": _doc_title(r.doc_id), "kind": DOC_LAYER_LABELS[r.layer].split(".")[0],
                         "section": ch.section, "article": ch.article,
                         "effective_from": str(ch.effective_from) if ch.effective_from else None,
                         "effective_to": str(ch.effective_to) if ch.effective_to else None,
                         "spans": source_spans(ch.text, r.chunk_id),
                         "text": ch.text, "party_claims": party_claim_spans(ch.text)})
    return {"id": i, "layer": _LAYER_NAMES[c.layer], "sentence": c.body, "evidence": evidence,
            "required_boundaries": claim_boundaries(c.body)}


def claim_boundaries(body: str) -> list[int]:
    """출처가 달라질 수 있는 명백한 독립 서술 경계만 강제한다. 조건절은 임의로 자르지 않는다."""
    return [m.end() for m in re.finditer(
        r"(?:청구되었으며|청구되었으나|확인할\s*수\s*없지만|확인할\s*수\s*없으며)[,\s]*", body)
        if m.end() < len(body)]


def source_spans(text: str, prefix: str) -> list[dict]:
    """줄 단위 연속 원문 구간. 위치는 정규화 전 원문 기준이며 전체 문맥은 별도로 전달한다."""
    return [{"id": f"{prefix}:{m.start()}:{m.end()}", "start": m.start(), "end": m.end(),
             "text": m.group(0)} for m in re.finditer(r"[^\r\n]+", text) if m.group(0).strip()]


def _context_spans(context: dict) -> list[dict]:
    out = []
    for source, key in (("user_input", "visit_facts"), ("calc_result", "calc_facts")):
        for i, text in enumerate(context.get(key, [])):
            out += [dict(s, source=source) for s in source_spans(text, f"{source}:{i}")]
    return out


def _personal_reason(body: str, context: dict) -> str | None:
    """개인 금액·부위·치료를 구조화된 입력과 대조한다. 일반 약관으로 대신 입증하지 않는다."""
    visit = context.get("structured_visit")
    if not visit or not re.search(r"치료|진료|청구|받으|지불|발생", body):
        return None
    facts = " ".join(context.get("visit_facts", []))
    money = amounts_in(body)
    items = visit.get("items") or [visit]
    costs = {it.get("cost_krw") for it in items if it.get("cost_krw") is not None}
    if money and not money <= costs:
        return "사용자 입력 금액과 다름"
    for name in ("어깨", "발목", "무릎", "허리", "팔꿈치", "손목", "발뒤꿈치"):
        if name in body and name not in facts:
            return "사용자 입력 부위와 다름"
    categories = {it.get("billing_category") for it in items}
    if (("비급여" in body and "nonbenefit" not in categories) or
            (re.search(r"(?<!비)급여", body) and "benefit" not in categories)):
        return "사용자 입력 청구 구분과 다름"
    if "입원" in body and visit.get("visit_type") != "inpatient":
        return "사용자 입력 진료 형태와 다름"
    if "통원" in body and visit.get("visit_type") != "outpatient":
        return "사용자 입력 진료 형태와 다름"
    for m in re.finditer(r"(20\d{2})[-년.]\s*(\d{1,2})[-월.]\s*(\d{1,2})일?", body):
        try:
            date = datetime(*map(int, m.groups())).date().isoformat()
        except ValueError:
            return "사용자 입력에 없는 날짜"
        if date != visit.get("visit_date"):
            return "사용자 입력 진료일과 다름"
    codes = {it.get("treatment") for it in items}
    for word, code in (("체외충격파", "eswt"), ("도수", "manual_therapy"), ("증식", "prolotherapy")):
        if word in body and code not in codes:
            return "사용자 입력 치료와 다름"
    return None


def _personal_fact(body: str) -> bool:
    return bool(re.search(r"치료받으셨|치료를\s*받으셨|지불하셨", body) or
                (re.search(r"청구되|발생하", body) and
                 (re.search(r"이번|사용자|고객|환자분", body) or _MONEY_RE.search(body))))


def _personal_count(body: str) -> bool:
    """이번 진료의 횟수 판단('12회를 초과하였고', '이번 치료는 13회째'). 기준 설명('초과할 경우')은 아니다."""
    return bool(re.search(r"(초과|넘)(하였|했|었)|이번\s*치료는\s*\d+\s*회째", body))


_COUNT_WORDS = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5}


def _personal_source(text: str, context: dict) -> tuple[str, str | None]:
    """검증 모델이 evidence로 분류한 개인 사실·횟수 판단을 구조화된 입력·계산 결과로 다시 확인한다. (출처, 거절 사유).

    10/28 문장별 mini: Q11 '어깨와 발목 두 부위를 같은 날 치료받으셨습니다'(입력 되풀이)를 약관 근거로 분류해 빠졌고,
    Q22 '연간 12회를 초과하였고'(계산 경고)를 금감원 기준 원문으로 인용했다. 일반 기준 원문은 개인 사실의 출처가 아니다.
    통과하면 인용 없이 남긴다. 지급·보상 조건이나 약관 출처를 섞은 문장은 이 길로 통과하지 못한다.
    """
    if payment_outcome(text) or _unsupported_source_claim(text, []) is not None:
        return "evidence", "개인 사실을 일반 약관·기준으로 입증"
    if _personal_count(text):
        nums = re.findall(r"(\d+)\s*회", text)
        if not nums or re.search(r"않|아니|없", text):
            return "calc_result", "개인 횟수 판단이 계산 결과에 없음"
        exceed = [f for f in context.get("calc_facts", []) if re.search(r"넘|초과", f)]
        for n in nums:
            if not any(re.search(rf"(?<!\d){n}\s*회", f) and ("부위" in f) == ("부위" in text)
                       and ("금감원" in f or "금감원" not in text) for f in exceed):
                return "calc_result", "개인 횟수 판단이 계산 결과에 없음"
        return "calc_result", None
    reason = _personal_reason(text, context)
    m = re.search(r"(한|두|세|네|다섯|\d+)\s*(?:개\s*)?부위", text)
    if not reason and m:
        visit = context.get("structured_visit") or {}
        parts = {b for it in (visit.get("items") or [visit]) for b in (it.get("body_parts") or [])}
        if _COUNT_WORDS.get(m.group(1), int(m.group(1)) if m.group(1).isdigit() else None) != len(parts):
            reason = "사용자 입력 부위 수와 다름"
    return "user_input", reason


_TREATMENT_WORDS = ("도수", "체외충격파", "증식")


def _support_reason(body: str, quote: str, context: dict) -> str | None:
    """모델의 supported에 더하는 필요조건. 낱말 존재만으로 의미적 지지를 승인하지 않는다."""
    q = _compact(quote)
    # 독립 조건은 모두 필요하다. 일치하는 한 단어로 다른 조건을 면제하지 않는다.
    for term, aliases in (("적응증", ("적응증", "치료대상")),
                          ("치료 횟수", ("회", "횟수")),
                          ("치료 목적", ("치료목적",)),
                          ("청구 구분", ("청구구분",)),
                          ("증상 개선", ("증상개선", "증상의개선", "병변호전")),
                          # 10/28 Q13: '기준이 모호해 분쟁'(배경 조각에 있음)을 연 12회 기준 구간으로 인용했다. 인용한 구간에 그 말이 있어야 한다
                          ("모호", ("모호", "명확")),
                          ("명확한 기준이 없", ("모호", "명확"))):
        if _compact(term) in _compact(body) and not any(a in q for a in aliases):
            return f"주장 조건이 근거에 없음: {term}"
    # '증상의 개선'·'증상 호전'처럼 낱말 사이에 조사가 있어도 같은 조건이다(10/29 Q22: 금감원 ㈏ 조각을 인용해
    # '이러한 경우, 보상 여부는 증상의 개선 확인이 필요할 수 있습니다'가 통과했다. 그 원문에는 증상 개선이 없다)
    if re.search(r"증상\S{0,2}\s*(개선|호전)|병변\S{0,2}\s*호전", body) and not re.search(r"증상\S{0,2}(개선|호전)|병변\S{0,2}호전", q):
        return "주장 조건이 근거에 없음: 증상 개선"
    authority = authority_claim(body)
    if authority and not (authority[0] in q and authority[1].replace("회사", "사") in q.replace("회사", "사")):
        return "판단 주체가 근거에 없음"
    named = {t for t in _TREATMENT_WORDS if t in _compact(body)}
    quoted = {t for t in _TREATMENT_WORDS if t in q}
    if named and quoted and not named & quoted:
        return "다른 치료의 근거로 주장"
    if ((re.search(r"개인적\s*필요", body) and "개인적필요" not in q) or
            ("관리급여" in body and re.search(r"전환|시행|적용", body) and "관리급여" not in q)):
        return "제도 변경 주장이 근거에 없음"
    # 개선 확인의 미래 회차를 현재 의무로 쓰지 않는다. 숫자는 기존 CounterStatus에서만 가져온다.
    # '…증상의 개선 여부에 따라 판단됩니다'도 지금의 조건을 말한다(10/29 Q21: 2회째 진료에 11회째부터의 조건을 승인했다)
    current_requirement = re.search(r"증명|확인.*필요|필요.*확인|따라\s*(?:판단|결정|달라)", body)
    review_quote = re.search(r"이후.*(증상|병변)|증상.*(개선|호전)", quote, re.S)
    future = re.search(r"향후|앞으로|이후|부터|일반적으로|참고로", body)
    if current_requirement and review_quote and not future:
        counters = [c for c in context.get("counters", []) if c["period"] == "policy_year" and c.get("next_review_at")]
        if counters and context.get("same_day_item_count") == 1:
            if all(c["used_count"] + 1 < c["next_review_at"] for c in counters):
                return "미래 회차 조건을 현재 요구로 설명"
    return None


def _check_proofs(c: _Claim, atoms: list[AtomProof], item: dict, context: dict,
                  retrieved: list[RetrievedChunk], chunk_map: dict) -> str | None:
    # 공백 소속만 원문 위치에 맞춘다. 글자·숫자·부정·조건이 바뀌면 복구하지 않는다.
    aligned = align_claim_atoms(c.body, atoms)
    if aligned is None:
        # 10/28 Q14: mini가 문장 전체 atom 뒤에 그 일부를 한 번 더 넣었다. 중복만 빼서 원문이 그대로 복원되고
        # 뺀 atom까지 모두 supported일 때만 받는다. 다른 글자·숫자·부정이 있으면 align_claim_atoms가 계속 거부한다.
        unique = dedupe_atoms(atoms)
        if len(unique) < len(atoms) and align_claim_atoms(c.body, unique) is not None:
            bad = next((a for a in atoms if a.verdict != "supported"), None)
            if bad:
                return f"주장 의미 검증 {bad.verdict}: {bad.reason}"
            aligned = align_claim_atoms(c.body, unique)
    if aligned is None:
        return "주장 분해가 원문 전체를 덮지 않음"
    atoms = aligned
    ends, at = set(), 0
    for a in atoms:
        at += len(a.text)
        ends.add(at)
    if not set(claim_boundaries(c.body)) <= ends:
        return "독립 주장 경계가 분해되지 않음"
    spans = {s["id"]: dict(s, source="evidence", chunk_id=e["chunk_id"])
             for e in item["evidence"] for s in e["spans"]}
    spans.update({s["id"]: s for s in context["source_spans"]})
    used, provenance = [], []
    for a in atoms:
        if len(_compact(a.text)) < 4:
            return "주장 분해가 의미 단위보다 짧음"
        if a.verdict != "supported":
            return f"주장 의미 검증 {a.verdict}: {a.reason}"
        if not a.span_ids or any(s not in spans or spans[s]["source"] != a.source for s in a.span_ids):
            return "주장 근거 구간 없음 또는 출처 불일치"
        selected = [spans[s] for s in dict.fromkeys(a.span_ids)]
        atom_nums = []
        if a.source == "evidence" and (_personal_fact(a.text) or _personal_count(a.text)):
            source, reason = _personal_source(a.text, context)
            if reason:
                return reason
            provenance.append({"text": a.text, "source": source, "spans": [], "nums": []})
            continue
        quote = "\n".join(s["text"] for s in selected)
        reason = _support_reason(a.text, quote, context)
        if reason:
            return reason
        if a.source == "evidence":
            # 실제 연속 구간을 각각 검사한다. 결합 문자열을 원문 quote로 취급하지 않는다.
            part = _Claim(c.layer, c.para, c.sentence)
            part.body = a.text
            reason = _quantity_reason(part, [s["text"] for s in selected])
            if reason:
                return reason
            # ②에서 실손의 지급 결과를 말하면 인용 구간에도 실손 이야기가 있어야 한다(10/29 Q24: 복지부 '병원이 급여로
            # 청구할 수 없음'에서 '실손보험에서도 보장되지 않을 수 있습니다'를 추론했다)
            if c.layer == "public_caution" and re.search(r"실손|실비", a.text) and payment_outcome(a.text) \
                    and not any(re.search(r"실손|실비", s["text"]) for s in selected):
                return "실손 결과가 인용 원문에 없음"
            for s in selected:
                part = _Claim(c.layer, c.para, c.sentence)
                part.body, part.nums, part.unmarked = a.text, [n for n in c.nums
                    if retrieved[n - 1].chunk_id == s["chunk_id"]], False
                reason = check_quote(part, s["text"], retrieved, chunk_map)
                if reason:
                    return reason
                atom_nums += part.nums
            reason = _applicability_reason(c.body, selected, context, chunk_map)
        else:
            part = _Claim(c.layer, c.para, c.sentence)
            part.body = a.text
            reason = _personal_reason(a.text, context) if a.source == "user_input" else None
            if a.source == "calc_result" and "에 따라" in a.text:
                # 여러 정보가 조건이면 한 정보만 일치해도 통과시키지 않는다.
                for term, aliases in (("가입 시기", ("가입일", "계약일", "가입시기")),
                                      ("진료일", ("진료일",)), ("적응증", ("적응증", "치료대상"))):
                    if _compact(term) in _compact(a.text) and not any(t in _compact(quote) for t in aliases):
                        reason = f"계산 안내에 조건 전체가 없음: {term}"
            # 입력·계산 구간의 위치는 각각 확인한 뒤, 여러 구간을 함께 의미 대조한다.
            if not reason:
                reason = check_context_quote(part, a.source, quote, dict(context,
                    visit_facts=[quote] if a.source == "user_input" else context.get("visit_facts", []),
                    calc_facts=[quote] if a.source == "calc_result" else context.get("calc_facts", [])))
        if reason:
            return reason
        atom_nums = list(dict.fromkeys(atom_nums))
        used += atom_nums
        provenance.append({"text": a.text, "source": a.source, "spans": selected, "nums": atom_nums})
    c.nums = list(dict.fromkeys(used))
    c.provenance = provenance
    return None


# 문장 맨 앞에서 주장 분해에 빠져도 되는 담화 표현. 단순 추가·강조와 앞 문장에서 이끄는 추론만 둔다.
# '다만·단·하지만·그러나'(예외·대조), '이는·이에 따라·즉'(앞 주장 지시)은 넣지 않는다. 빠지면 계속 분해 실패다.
_LEAD_ADDITIVE = r"또한|그리고|아울러|더불어|특히"
_LEAD_INFERENTIAL = r"따라서|그러므로|그래서"
_LEAD_RE = re.compile(rf"^(?:{_LEAD_ADDITIVE}|{_LEAD_INFERENTIAL})\s*,?\s*")


def inferential_lead(body: str) -> bool:
    """'따라서'처럼 앞 문장에서 결론을 이끄는 문장. 앞 주장이 빠지면 이 문장도 뺀다(semantic_check)."""
    return bool(re.match(rf"^(?:{_LEAD_INFERENTIAL})(?![가-힣])", body))


def dedupe_atoms(atoms: list[AtomProof]) -> list[AtomProof]:
    """다른 atom 안에 글자 그대로 들어 있는 atom을 뺀다(같으면 앞의 것을 둔다). 원문 복원은 align_claim_atoms가 따로 확인한다."""
    texts = [_compact(a.text) for a in atoms]
    return [a for j, a in enumerate(atoms)
            if not any(i != j and texts[j] in texts[i] and (texts[i] != texts[j] or i < j) for i in range(len(atoms)))]


def _match_atoms(body: str, atoms: list[AtomProof], at: int) -> list[int] | None:
    """atom 글자를 원문 at 위치부터 순서대로 맞춘 각 atom의 끝 위치. 공백은 어디서나, 쉼표는 atom 사이에서만 건너뛴다."""
    ends = []
    for k, atom in enumerate(atoms):
        while at < len(body) and (body[at].isspace() or (k and body[at] == ",")):
            at += 1
        for ch in atom.text:
            if ch.isspace():
                continue
            while at < len(body) and body[at].isspace():
                at += 1
            if at >= len(body) or body[at] != ch:
                return None
            at += 1
        ends.append(at)
    return ends if not body[at:].strip() else None


def align_claim_atoms(body: str, atoms: list[AtomProof]) -> list[AtomProof] | None:
    """모델이 복제한 공백 대신 원문 구간을 쓴다. 원문 인용 span 검사는 이 함수와 별개로 엄격히 유지한다.

    10/27 문장별 mini: atom 사이 쉼표와 맨 앞 '또한·특히·따라서'를 빼고 돌려줘 supported 문장 19개가 빠졌다.
    빠져도 되는 것은 atom 사이 쉼표와 _LEAD_RE의 담화 표현뿐이다. 다른 글자·숫자·부정·조건이 다르면 복구하지 않는다.
    빠진 글자는 원문 그대로 앞 atom에 붙여 화면 문장은 바뀌지 않는다.
    """
    if not atoms or any(not a.text.strip() for a in atoms):
        return None
    # 숫자 안의 공백·쉼표를 없애 서로 다른 숫자를 합치거나 나누는 복구는 금지한다.
    number = r"\d+(?:[,./-]\d+)*"
    if re.findall(number, "\n".join(a.text for a in atoms)) != re.findall(number, body):
        return None
    lead = _LEAD_RE.match(body)
    ends = _match_atoms(body, atoms, 0)
    if ends is None and lead:
        ends = _match_atoms(body, atoms, lead.end())
    if ends is None:
        return None
    aligned, start = [], 0
    for k, (atom, end) in enumerate(zip(atoms, ends)):
        if k + 1 < len(atoms):
            # 숫자·단어 중간을 잘라 지지/부정의 의미 단위를 바꾸지 않는다.
            if end < len(body) and body[end - 1].isalnum() and body[end].isalnum():
                return None
            if re.search(r"(?:하지|되지|할\s*수)$", body[start:end]) and re.match(r"[\s,]*(?:않|못|없)", body[end:]):
                return None
            while end < len(body) and (body[end].isspace() or body[end] == ","):
                end += 1
        else:
            end = len(body)
        aligned.append(atom.model_copy(update={"text": body[start:end]}))
        start = end
    return aligned


def claim_with_markers(c: _Claim) -> str:
    """원문 문장은 그대로 두고 근거가 있는 주장 뒤에만 인용 번호를 붙인다."""
    if not c.provenance:
        return _set_markers(c.sentence, c.nums)
    out = []
    for proof in c.provenance:
        text, nums = proof["text"], proof["nums"]
        if nums:
            tail = text[len(text.rstrip()):]
            text = text.rstrip() + " [" + ", ".join(map(str, nums)) + "]" + tail
        out.append(text)
    return "".join(out)


def _applicability_reason(body: str, spans: list[dict], context: dict, chunk_map: dict) -> str | None:
    general = bool(re.search(r"일반|참고|이후|부터", body)) and not re.search(r"이번|현재.*(적용|보상|보장)", body)
    for s in spans:
        ch = chunk_map[s["chunk_id"]]
        version = next((v for v in load_versions() if v.doc_id == context.get("policy_doc_id")), None)
        if not fits_generation(ch.doc_id, version.generation if version else None):
            return "보험 세대에 적용되지 않는 근거"
        if ch.layer == "policy":
            if ch.doc_id != context.get("policy_doc_id"):
                return "선택 판과 다른 약관 근거"
            continue  # 담보는 screen_claim에서 확인한 후보만 받는다
        date = context.get("visit_date")
        if date and ((ch.effective_from and date < str(ch.effective_from)) or
                     (ch.effective_to and date > str(ch.effective_to))):
            if not general:
                return "진료일에 적용되지 않는 근거"
        if not date and ch.effective_from:
            effective = ch.effective_from
            dated = (str(effective) in body or
                     bool(re.search(rf"{effective.year}년\s*{effective.month}월\s*{effective.day}일", body)))
            if not general or not dated:
                return "진료일 미상인 기준의 시행일·적용 범위를 밝히지 않음"
        # 상한 예외를 말한다면 구체적인 예외 조건도 문장에 있어야 한다.
        if re.search(r"최대|예외", body) and "수술이나 골절" in ch.text:
            if not (re.search(r"수술|골절", body) and re.search(r"관절\s*구축|강직", body)
                    and re.search(r"의사|의학적\s*판단", body)):
                return "예외 인정 조건이 문장에서 누락"
        if _conditional_count_missing(body, ch.text):
            return "예외 인정 조건이 문장에서 누락"
    return None


# 원문의 조건부 횟수: '…(조건)… 경우(에는) … N회'. 10/29 Q12: 복지부 Q&A Q11은 '수술 또는 골절 등으로 인한 … 경우 … 총 24회'라
# '수술이나 골절'만 보던 점검을 지나쳐 '의사의 판단에 따라 최대 24회'가 조건 없이 남았다
_CONDITIONAL_COUNT_RE = re.compile(r"(?P<cond>[^.()\n]{4,120}?)\s*(?:경우|때)(?:에는|에)?[^.()\n]{0,40}?(?P<n>\d+)\s*회")
_COND_PARTICLE_RE = re.compile(r"(이나|으로|에서|이라|의|이|가|을|를|은|는|과|와|도|로)$")
_COND_GENERIC = {"등", "인한", "또는", "있는", "뚜렷한", "소견", "경우", "인정", "연간", "최대", "예외적", "예외적으로", "따라"}


def _conditional_count_missing(body: str, source: str) -> bool:
    """문장이 원문의 조건부 횟수(N회)를 말하면서 그 조건의 핵심어를 두 개 이상(핵심어가 하나뿐이면 그것) 담지 않았는지."""
    compact_body = _compact(body)
    for m in _CONDITIONAL_COUNT_RE.finditer(source):
        if f"{m['n']}회" not in compact_body:
            continue
        cond = re.split(r"\d+\s*회[^,]*,|되며\s*,|하며\s*,|이며\s*,|[*:]", m["cond"])[-1]
        terms = list(dict.fromkeys(t for w in re.findall(r"[가-힣]{2,}", cond)
                                   if len(t := _COND_PARTICLE_RE.sub("", w)) >= 2 and t not in _COND_GENERIC))
        if terms and sum(t in compact_body for t in terms) < min(2, len(terms)):
            return True
    return False


# ---- 결정적 검증: 약관 제외 결론을 그대로 말하는 단순한 ① 문장 ----------------------------------------
# 10/29 실제 기록: 계산이 약관 제외 규칙으로 not_covered를 냈고 그 규칙 원문이 든 조각을 인용한 맞는 문장(Q13·Q14·Q20)을
# 검증 모델이 문장을 나눠 '계산 결과' 쪽을 contradicted로 판정해 지웠다. 같은 입력·프롬프트로도 판정이 바뀐다.
# 아래 조건을 모두 만족하는 문장만 모델 대신 코드가 판정한다. 하나라도 어긋나면 기존 모델 검증으로 보낸다(통과시키지 않음).
DETERMINISTIC_VERIFY = True
_DET_DENY_RE = re.compile(r"보상하지\s*않|보장하지\s*않|보상되지\s*않|보장되지\s*않|보상\s*제외")
# 숫자 날짜, 가능성, 조건, 예외, 외부 기준, 판단 주체, 미검증 조건이 있으면 단순한 결론이 아니다
_DET_COMPLEX_RE = re.compile(
    r"\d+\s*(?:월|일|년)|수\s*(?:도\s*)?있|경우|다면|라면|이면|으면|하면|만약|다만|단,|예외|제한"
    r"|금감원|금융감독원|복지부|보건복지부|금융위|정부|안내|분쟁|사례|기준"
    r"|적응증|금기증|치료\s*목적|증상|개선|호전|청구|병원|의사|보험\s*회?사|심사|의료자문|확인|가입|특약\s*미")
_DET_COVERAGE_RES = (re.compile(r"비중증"), re.compile(r"(?<!비)중증"), re.compile(r"3대\s*비급여"),
                     re.compile(r"질병\s*비급여"), re.compile(r"상해\s*비급여"), re.compile(r"특별약관\s*\d|특약\s*\d"))
_RANGE_HO_RE = re.compile(r"(\d+)\s*[~∼-]\s*(\d+)\s*호")


def deterministic_support(c: _Claim, retrieved: list[RetrievedChunk], chunk_map: dict, calc: CalcResult | None,
                          context: dict) -> tuple[list[int], str] | None:
    """코드가 지지를 확정할 수 있으면 (근거 번호, 뒷받침 글), 아니면 None(모델 검증으로). 근거 번호는 규칙 원문이 든 인용 조각,
    뒷받침 글은 그 조각 안에 그대로 있는 계산 규칙의 원문(quote)이다.

    1. 계산: not_covered이고 사유 코드가 있으며, 계산에 쓴 규칙(rule_ids) 중 verified 약관 제외 규칙(param excluded*)이 있다
    2. 문장: ①의 사실 주장, 보상하지 않는다는 말이 있고 보장 단정이 없다. 금액·횟수·날짜·조건·가능성·외부 기준·판단 주체·
       미검증 조건(_DET_COMPLEX_RE)이 없고 절은 둘 이하다
    3. 근거: 이 문장이 인용한 같은 판 약관 조각 중 그 규칙의 근거 자리이면서 규칙 원문(quote)이 든 조각이 있다
    4. 낱말: 문장의 치료·담보 용어, 'N세대', '제N조', '(N)', 'N호'가 그 조각(조항 이름·구역 포함)과 규칙에 맞는다.
       규칙 원문에 '경우' 조건이 있으면 그 조건의 핵심어가 문장에 있어야 한다 — 조건을 뺀 일반화는 모델로
    5. 기존 결정적 점검(_support_reason, 출처 주장)을 그 조각으로 다시 통과한다
    """
    if not DETERMINISTIC_VERIFY or calc is None or c.layer != "policy_amount" or not c.claim or not c.nums:
        return None
    if calc.amount_status != "not_covered" or not calc.reason or REASON_INFO[calc.reason][0] != "not_covered":
        return None
    doc_id = context.get("policy_doc_id")
    rows = [r for r in load_rules() if r.rule_id in calc.rule_ids and r.layer == "policy" and r.status == "verified"
            and r.param.startswith("excluded") and r.evidence.quote and doc_id in r.doc_ids]
    body = c.body
    if not rows or not doc_id or len(body) > 110 or len([x for x in _CLAUSE_SPLIT_RE.split(body) if x and x.strip()]) > 2:
        return None
    if not _DET_DENY_RE.search(body) or "affirm" in coverage_claims(body) or _DET_COMPLEX_RE.search(body):
        return None
    if _MONEY_RE.search(body) or _COUNT_QTY_RE.search(body) or authority_claim(body):
        return None
    from retrieval.restrictions import _contains
    held, used_rows = [], []
    for n in c.nums:
        if not (1 <= n <= len(retrieved)) or retrieved[n - 1].chunk_id not in chunk_map:
            continue
        ch = chunk_map[retrieved[n - 1].chunk_id]
        if ch.layer != "policy" or ch.doc_id != doc_id:
            continue
        hit = [r for r in rows if evidence_location_match(ch, r.evidence.model_copy(update={"doc_id": doc_id}))
               and _contains(ch.text, r.evidence.quote)]
        if hit:
            held.append(n)
            used_rows += hit
    if not held:
        return None
    chunks = [chunk_map[retrieved[n - 1].chunk_id] for n in held]
    where = _compact(" ".join(f"{ch.section or ''} {ch.article or ''} {ch.text}" for ch in chunks))
    cbody = _compact(body)
    generation = next((v.generation for v in load_versions() if v.doc_id == doc_id), None)
    # 치료 용어는 계산이 적용한 규칙의 원문에 있어야 한다. 같은 조각의 다른 호(예: 체외충격파 진료에 17호 근골격계 이학요법)는
    # 원문에는 있어도 계산이 뒷받침하지 않아 모델 검증으로 보낸다
    applied = _compact(" ".join(r.evidence.quote for r in used_rows))
    named = False
    for code in TREATMENT_LABELS:
        for t in treatment_terms(code, generation) + list(_TREATMENT_WORDS):
            # '근골격계 이학요법치료'를 '근골격계 이학요법'으로 줄여 써도 같은 치료다
            term = next((x for x in (_compact(t), _compact(t).removesuffix("치료")) if len(x) >= 2 and x in cbody), None)
            if term:
                named = True
                if term not in where or term not in applied:
                    return None
    # 치료를 말한다면 이번 진료의 치료가 들어 있어야 한다(같은 조항의 다른 치료만 말한 문장은 이번 진료의 근거가 아님)
    visit = context.get("structured_visit") or {}
    own = [t for it in visit.get("items", []) if it.get("treatment")
           for t in treatment_terms(it["treatment"], generation)]
    if named and not any(_compact(t) in cbody for t in own):
        return None
    for rx in _DET_COVERAGE_RES:
        if rx.search(body) and not rx.search(" ".join(f"{ch.section or ''} {ch.article or ''} {ch.text}" for ch in chunks)
                                             .replace("특약", "특별약관")):
            return None
    for g in re.findall(r"(\d)\s*세대", body):
        if int(g) != generation:
            return None
    numbers = {_article_no(ch.article) for ch in chunks}
    for m in re.finditer(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?", body):
        if (m[1], m[2]) not in numbers:
            return None
    for m in re.finditer(r"\((\d+)\)", body):
        if not any(f"({m[1]})" in _compact(ch.article) for ch in chunks):
            return None
    for m in re.finditer(r"(\d+)\s*호", body):
        n = int(m[1])
        named = {int(x) for r in used_rows for x in re.findall(r"(\d+)\s*호", r.evidence.article or "")}
        ranges = [(int(a), int(b)) for ch in chunks for a, b in _RANGE_HO_RE.findall(ch.article or "")]
        if not (n in named or (not named and any(a <= n <= b for a, b in ranges))):
            return None
    for r in used_rows:
        if "경우" in r.evidence.quote and _conditional_terms_missing(body, r.evidence.quote.split("경우")[0]):
            return None
    quote = "\n".join(dict.fromkeys(r.evidence.quote for r in used_rows))
    if _support_reason(body, quote, context) or _unsupported_source_claim(body, chunks):
        return None
    return held, quote


def _conditional_terms_missing(body: str, cond: str) -> bool:
    """조건 글의 핵심어(조사·일반어 뺀 두 글자 이상)를 문장이 두 개 이상(하나뿐이면 그것) 담지 않았는지."""
    cbody = _compact(body)
    terms = list(dict.fromkeys(t for w in re.findall(r"[가-힣]{2,}", cond)
                               if len(t := _COND_PARTICLE_RE.sub("", w)) >= 2 and t not in _COND_GENERIC))
    return bool(terms) and sum(t in cbody for t in terms) < min(2, len(terms))


def _article_no(article: str | None) -> tuple | None:
    m = re.match(r"^\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?", article or "")
    return (m[1], m[2]) if m else None


def semantic_check(claims: list[_Claim], verifier, retrieved: list[RetrievedChunk], chunk_map: dict,
                   context: dict, calc: CalcResult | None = None) -> list[str]:
    """결정적 점검을 통과한 사실 주장(①·②·③)을 의미 검증한다. supported가 아니면 뺀다. 검증 모델 오류·시간 초과·출력 오류,
    결과가 빠진 문장도 뺀다(Fail-Closed). 검증 모델의 글은 답변에 쓰지 않고 판정만 쓴다.
    출처마다 코드로 다시 확인한다: evidence는 근거 조각(check_quote), user_input·calc_result는 입력·계산 문장
    (check_context_quote)에 quote가 있어야 하고, 이때는 인용을 붙이지 않는다(10/27 Q11·Q21·Q27: 입력·상태를 되풀이한 문장에
    무관한 약관 인용이 붙었다)."""
    targets = [c for c in claims if c.reason is None and c.claim]
    if not targets:
        return []
    context = dict(context, source_spans=_context_spans(context))
    for c in targets:
        c.verbatim_quote = verbatim_policy_quote(c, retrieved, chunk_map, context.get("policy_doc_id"))
    items = [_verifier_item(i, c, retrieved, chunk_map) for i, c in enumerate(targets)]
    for c, item in zip(targets, items):
        at = claims.index(c)
        prev = claims[at - 1] if at else None
        if _reference_only(c.body) and not c.verbatim_quote and prev and prev.layer == c.layer and prev.para == c.para:
            item["antecedent"] = prev.body
            item["antecedent_replaced_by_calculation"] = prev.reason in _CODE_RESTATED
    # 코드가 확정한 문장은 모델에 보내지 않는다. 판정 뒤의 공통 점검(필수 조건·출처 설명·추론 접속어)은 똑같이 거친다
    det = {i: found for i, c in enumerate(targets)
           if (found := deterministic_support(c, retrieved, chunk_map, calc, context)) is not None}
    verdicts: dict[int, ClaimVerdict] = {
        i: ClaimVerdict(id=i, verdict="supported", reason="결정적 검증: 계산 제외 규칙 원문과 일치", source="evidence",
                        quote=quote)
        for i, (nums, quote) in det.items()}
    failure = None
    try:
        llm_items = [item for i, item in enumerate(items) if i not in det]
        for v in (verifier(llm_items, context) if llm_items else []):
            v = ClaimVerdict.model_validate(v.model_dump() if isinstance(v, BaseModel) else v)
            if v.id in verdicts:
                raise ValueError("같은 문장 ID의 중복 판정")
            verdicts[v.id] = v
    except Exception as e:  # noqa: BLE001  어떤 오류든 검증되지 않은 주장은 내보내지 않는다
        failure = f"{type(e).__name__}: {e}"[:200]
        verdicts = {i: v for i, v in verdicts.items() if i in det}  # 모델 판정만 버린다(코드 판정은 모델과 무관)
        logger.warning("의미 검증 실패, 문장 %d개를 뺌: %s", len(targets), failure)
    dropped = []
    for i, c in enumerate(targets):
        v = verdicts.get(i)
        if v is None:
            c.reason = f"의미 검증 실패: {failure or '판정 없음'}"
        elif v.verdict != "supported":
            c.reason = v.reason if v.reason.startswith("의미 검증 실패:") else f"의미 검증 {v.verdict}: {v.reason}"
        elif i in det:
            c.nums = det[i][0]
            c.provenance = [{"text": c.body, "source": "deterministic", "spans": [], "nums": det[i][0]}]
        elif v.atoms:
            c.reason = _check_proofs(c, v.atoms, items[i], context, retrieved, chunk_map)
        elif v.source == "evidence":
            # 가짜 검증기/과거 판정 인터페이스에서도 알려진 잘못된 supported를 차단한다.
            if _personal_fact(c.body) and context.get("structured_visit") and not payment_outcome(c.body):
                c.reason = _personal_reason(c.body, context)
                if not c.reason:
                    c.nums = []
            else:
                c.reason = check_quote(c, v.quote, retrieved, chunk_map) or _support_reason(c.body, v.quote, context)
        else:
            c.reason = check_context_quote(c, v.source, v.quote, context)
        if not c.reason:
            c.reason = mandatory_condition_reason(c.body, context)
        if not c.reason and _reference_only(c.body) and not c.verbatim_quote:
            at = claims.index(c)
            prev = claims[at - 1] if at else None
            if prev is None or prev.layer != c.layer or prev.para != c.para:
                c.reason = "출처 설명이 가리키는 주장 없음"
            elif prev.reason and prev.reason not in _CODE_RESTATED:
                c.reason = "출처 설명의 선행 주장이 검증되지 않음"
            elif prev.reason in _CODE_RESTATED and c.layer == "policy_amount" \
                    and not _cites_calculation_evidence(c, retrieved, chunk_map, context):
                # 가리키는 앞 문장이 코드 금액 문장이면 출처는 계산이 쓴 약관 조항이어야 한다(10/29 Q15: 정부 안내 분류를
                # '약관 제3조에서 확인할 수 있습니다'로 3대비급여 표에 연결해 통과했다)
                c.reason = "출처 설명이 계산 근거 조항이 아님"
            else:
                if v.atoms:
                    span_text = {s["id"]: s["text"] for e in items[i]["evidence"] for s in e["spans"]}
                    quote = "\n".join(span_text[s] for a in v.atoms for s in a.span_ids if s in span_text)
                else:
                    quote = v.quote
                c.reason = _support_reason(prev.body, quote, context)
        if not c.reason and inferential_lead(c.body):
            # '따라서 …'는 결론만 검증된다. 이끄는 앞 주장이 빠지면 근거 없는 추론으로 남으므로 함께 뺀다.
            at = claims.index(c)
            prev = claims[at - 1] if at else None
            if prev is None or prev.layer != c.layer or prev.para != c.para:
                c.reason = "추론 접속어가 가리키는 주장 없음"
            elif prev.reason and prev.reason not in _CODE_RESTATED:
                c.reason = "추론 접속어의 선행 주장이 검증되지 않음"
        logger.info("의미 검증 %s/%s | %s | %s | quote=%s", v.verdict if v else "없음", v.source if v else "-",
                    c.sentence, v.reason if v else failure, v.quote if v else None)
        if c.reason:
            dropped.append(f"[{c.reason}] {c.sentence}")
    return dropped


def _cites_calculation_evidence(c: _Claim, retrieved: list[RetrievedChunk], chunk_map: dict, context: dict) -> bool:
    """문장이 인용한 조각 중 계산이 실제로 쓴 약관 근거 조항(policy_evidence_match)이 있는지."""
    evidence = [Evidence.model_validate(e) for e in context.get("calculation_evidence", [])]
    return any(policy_evidence_match(chunk_map[retrieved[n - 1].chunk_id], e)
               for n in c.nums if 1 <= n <= len(retrieved) and retrieved[n - 1].chunk_id in chunk_map
               and retrieved[n - 1].layer == "policy" for e in evidence)


def _reference_only(body: str) -> bool:
    return bool(re.search(r"^(이\s*내용|이러한\s*(내용|기준)|이와\s*관련된|관련\s*약관).*"
                          r"(명시|확인|근거|정해|규정)", body))


_QUOTED_RE = re.compile(r"[\"“‘']([^\"“”‘’']{15,})[\"”’']")


def verbatim_policy_quote(c: _Claim, retrieved: list[RetrievedChunk], chunk_map: dict, policy_doc_id: str | None) -> bool:
    """① 문장의 따옴표 글이 모두 그 문장이 인용한 같은 판 약관 조각 원문에 글자 그대로(공백만 무시) 있는지.

    그런 문장은 '이와 관련된 약관 근거는 …'으로 시작해도 앞 주장을 가리키는 출처 문장이 아니라 원문 내용을 전하는 주장이다.
    10/28 A/B Q11: 앞 문장(틀린 결론)이 빠지자 공제 규칙 원문을 옮긴 문장도 '선행 주장 미검증'으로 함께 빠졌다.
    통과해도 숫자·적용 여부·의미 검증은 다른 문장과 똑같이 거친다. 공개 기준(②)·다른 판·말을 바꾼 인용은 대상이 아니다.
    """
    if c.layer != "policy_amount" or not policy_doc_id:
        return False
    quotes = _QUOTED_RE.findall(c.body)
    texts = [_compact(chunk_map[retrieved[n - 1].chunk_id].text) for n in c.nums
             if 1 <= n <= len(retrieved) and retrieved[n - 1].chunk_id in chunk_map
             and retrieved[n - 1].layer == "policy" and retrieved[n - 1].doc_id == policy_doc_id]
    return bool(quotes) and bool(texts) and all(any(_compact(q) in t for t in texts) for q in quotes)


def general_manual_guidance(user_input: UserInput | None, retrieved: list[RetrievedChunk],
                            chunk_map: dict) -> tuple[str, list[Citation]]:
    """진료일 미상의 도수치료: 선택된 정부 안내의 완전한 원문만 일반 기준으로 제시한다.

    적용 여부·지급 결과는 만들지 않는다. 최대 횟수만 잘라내지 않고 예외 조건이 든 줄 전체를 보존한다.
    질문/입력의 치료 코드가 확인되지 않았으면 이 안내도 만들지 않는다.
    """
    if user_input is None or user_input.visit.visit_date is not None:
        return "", []
    items = user_input.visit.all_items()
    if not items or any(it.treatment != "manual_therapy" for it in items):
        return "", []
    lines, citations, seen = [], [], set()
    for r in retrieved:
        ch = chunk_map.get(r.chunk_id)
        doc = load_documents().get(r.doc_id)
        if ch is None or doc is None or doc.issuer != "보건복지부" or ch.effective_from is None:
            continue
        for span in source_spans(ch.text, ch.chunk_id):
            text = span["text"]
            kind = ("시행" if "관리급여 적용은 고시 시행일" in text else
                    "횟수" if "인정 횟수" in text and "수술이나 골절" in text and "의학적 판단" in text else
                    "목적" if "개인적 필요에 의한 도수" in text and "본인부담" in text else None)
            if kind is None or kind in seen:
                continue
            seen.add(kind)
            lines.append(f"일반 기준({ch.effective_from:%Y-%m-%d} 시행): “{text}” [{cite_label(r, chunk_map)}]")
            citations.append(citation_from_retrieved(r, chunk_map))
    if not lines:
        return "진료일을 몰라 선택된 공개 기준이 이번 진료에 적용되는지 확인할 수 없어요.", []
    return ("진료일을 몰라 이번 진료의 적용 여부와 실제 보험금 지급 여부는 확인할 수 없어요. "
            "아래는 선택된 정부 안내의 일반 기준 원문이에요.\n" + "\n".join(lines), _dedupe(citations))


_COPAY_RATE_RE = re.compile(r"본인부담률\s*\d+\s*%")


def managed_benefit_guidance(calc: CalcResult, user_input: UserInput | None, scope: SearchScope,
                             chunk_map: dict) -> tuple[str, list[Citation]]:
    """관리급여 도수치료(영수증 급여 칸)를 실손에서 어떻게 보는지 약관에 없어 금액을 계산하지 않은 경우(NCALC_MANAGED_UNCONFIRMED),
    검색 범위 안의 복지부 안내에서 관리급여 본인부담률 줄과 개인적 필요 도수치료의 실손 미적용 줄을 원문 그대로 보여 준다.

    10/29 Q12: 규칙표 요약은 '약관에 정해진 문장이 없음'과 횟수만 말해, 관리급여가 급여(본인부담 95%)라는 점과 개인적 필요
    도수치료는 실손이 적용되지 않는다는 정부 안내가 빠졌다. 금액·지급 여부는 만들지 않는다. 진료일에 시행 중인 문서만 쓴다.
    """
    if (user_input is None or calc.reason != "NCALC_MANAGED_UNCONFIRMED" or user_input.visit.visit_date is None
            or any(it.treatment != "manual_therapy" for it in user_input.visit.all_items())):
        return "", []
    day = user_input.visit.visit_date
    kinds = (("본인부담률", lambda t: "관리급여" in t and _COPAY_RATE_RE.search(t)),
             ("목적", lambda t: "개인적 필요에 의한 도수" in t and "실손" in t))
    lines, citations, seen = [], [], set()
    for ch in sorted(chunk_map.values(), key=lambda c: c.chunk_id):
        doc = load_documents().get(ch.doc_id)
        if (doc is None or doc.issuer != "보건복지부" or ch.doc_id not in scope.doc_ids_searched or ch.effective_from is None
                or ch.effective_from > day or (ch.effective_to and day > ch.effective_to)):
            continue
        for span in source_spans(ch.text, ch.chunk_id):
            kind = next((k for k, ok in kinds if k not in seen and ok(span["text"])), None)
            if kind is None:
                continue
            seen.add(kind)
            lines.append(f"정부 안내({ch.effective_from:%Y-%m-%d} 시행): “{span['text'].strip()}” "
                         f"[{_doc_title(ch.doc_id)} · {_page_text(ch.doc_id, ch.page_pdf, ch.page_pdf_end, ch.page_printed)}"
                         + (f" · {ch.article}" if ch.article else "") + "]")
            citations.append(Citation(doc_id=ch.doc_id, page_pdf=ch.page_pdf, page_pdf_end=ch.page_pdf_end,
                                      page_printed=ch.page_printed, article=ch.article, layer=ch.layer, chunk_id=ch.chunk_id))
    if not lines:
        return "", []
    return "관리급여 도수치료에 관한 정부 안내 원문이에요. 실손 보상 금액은 이 원문으로 정하지 않았어요.\n" + "\n".join(lines), _dedupe(citations)


QUOTE_MIN_CHARS = 12  # 공백을 뺀 글자 수. '보상합니다'처럼 짧은 말은 어느 조각에나 있어 뒷받침이 되지 않는다
# 분쟁조정 원문의 당사자 주장 구역('▹(보험회사 주장)…'). 다음 구역 표시(▹▣◈□) 전까지다
_PARTY_SECTION_RE = re.compile(r"\((금융소비자|보험회사)주장\)|▣민원내용")
_SECTION_MARK_RE = re.compile(r"[▹▣◈□]")
_PARTY_ATTRIBUTION_RE = {
    "보험회사": re.compile(r"보험(회)?사[^.]{0,20}(주장|측|입장|은\s|는\s|이\s|가\s)"),
    "금융소비자": re.compile(r"(금융\s*소비자|소비자|신청인|민원인|가입자)[^.]{0,20}(주장|측|입장|민원)"),
    "민원내용": re.compile(r"(금융\s*소비자|소비자|신청인|민원인|가입자)[^.]{0,20}(주장|측|입장|민원)"),
}


def _party_of_quote(text: str, quote: str) -> str | None:
    """quote가 원문의 당사자 주장 구역 안에 있으면 그 당사자('보험회사'·'금융소비자'·'민원내용'), 아니면 None.
    위치는 공백을 뺀 글자로 찾는다(PDF 줄바꿈 차이만 맞춤)."""
    body, q = _compact(text), _compact(quote)
    at = body.find(q)
    if at < 0:
        return None
    party = None
    for m in _PARTY_SECTION_RE.finditer(body[:at]):
        party = (m.group(1) or "민원내용", m.end())
    if party is None or _SECTION_MARK_RE.search(body, party[1], at):
        return None  # 당사자 주장 구역이 아니거나, 그 뒤에 다른 구역(▹(실손보험 약관), ▣처리결과 등)이 시작됐다
    return party[0]


def check_quote(c: _Claim, quote: str, retrieved: list[RetrievedChunk], chunk_map: dict) -> str | None:
    """의미 검증이 supported로 판정한 문장의 quote를 코드로 확인한다. 통과하면 None, 아니면 뺄 사유.

    - quote가 너무 짧거나, 이 문장의 후보 근거 조각 원문에 없으면 뺀다(공백·줄바꿈 차이만 맞춤)
    - 최종 인용은 quote가 든 후보 조각으로만 좁힌다(후보에 없던 조각을 새로 인용하지 않음)
    - quote가 분쟁조정 원문의 당사자 주장 구역에 있으면, 문장이 그 당사자의 주장이라고 밝혀야 한다
      (10/27 Q26: 보험회사 주장을 '치료 목적이 인정되지 않는 경우에는 보험금 지급이 거절될 수 있습니다'로 썼다)
    원문 존재만으로 승인하지 않는다: 이 확인은 의미 검증의 supported 판정 위에 더하는 조건이다.
    """
    q = _compact(quote)
    short = len(q) < QUOTE_MIN_CHARS
    chunks = {n: chunk_map[retrieved[n - 1].chunk_id] for n in c.nums}
    # 짧은 quote는 조항 이름이 있는 조각의 목록 항목 한 줄 전체일 때만(10/27 Q17 '가. 단순한 피로 또는 권태')
    holding = [n for n, ch in chunks.items() if q and q in _compact(ch.text)
               and (not short or (ch.article and whole_list_item(quote, ch.text)))]
    if not holding:
        return "근거 문장 없음(의미 검증 quote가 짧거나 비었음)" if short else "근거 문장이 인용 원문에 없음"
    if c.unmarked:  # 번호를 빠뜨린 문장: 근거 문장이 든 조각으로 결정적 점검을 다시 한다
        cited = [chunks[n] for n in holding]
        reason = _quantity_reason(c, cited)
        if not reason and _FATIGUE_WORD_RE.search(c.body) and not any(_FATIGUE_WORD_RE.search(ch.text) for ch in cited):
            reason = "피로 조건이 인용 원문에 없음"
        reason = reason or _unsupported_source_claim(c.body, cited)
        if reason:
            return reason
    parties = {_party_of_quote(chunk_map[retrieved[n - 1].chunk_id].text, quote) for n in holding}
    for party in parties - {None}:
        if not _PARTY_ATTRIBUTION_RE[party].search(c.body):
            return f"{party} 주장을 기준·결론처럼 씀"
    if None in parties:
        # 금감원 문서(분쟁조정기준·사례·보도자료)의 내용으로 보상·지급 결과를 말하면 기준의 말로 전해야 한다(가능성 표현 포함).
        # 복지부·금융위 안내('개인적 필요의 도수치료는 실손이 적용되지 않습니다')는 그 기관이 정한 내용이라 이 확인을 하지 않는다
        fss = {("fss_case" if chunks[n].layer == "fss_case" else "fss_standard") for n in holding
               if (d := load_documents().get(chunks[n].doc_id)) is not None and d.issuer == "금융감독원"}
        if fss and payment_outcome(c.body) and not any(_STANDARD_FRAME_RE[k].search(c.body) for k in fss):
            return "공개 기준을 지급 결과처럼 씀"
    c.nums = holding
    return None


_LIST_ITEM_RE = re.compile(r"^\s*(?:[가-하]\.|\d{1,2}\.|[①-⑳]|\(\d{1,2}\)|\d{1,2}\))\s*")


def whole_list_item(quote: str, text: str) -> bool:
    """quote가 원문의 목록 항목 한 줄 전체(항목 표시 '가.'는 있어도 없어도)인지. 일부만 자른 말은 아니다."""
    q = _compact(quote).rstrip(".,")
    for line in text.split("\n"):
        m = _LIST_ITEM_RE.match(line)
        if m and q in {_compact(line).rstrip(".,"), _compact(line[m.end():]).rstrip(".,")}:
            return True
    return False


_CONTEXT_SOURCE_NAMES = {"user_input": ("사용자 입력", "사용자 입력으로"), "calc_result": ("계산 결과", "계산 결과로")}


def check_context_quote(c: _Claim, source: str, quote: str, context: dict) -> str | None:
    """의미 검증이 사용자 입력(user_input)·계산 결과(calc_result) 출처로 판정한 문장을 코드로 확인한다. 인용은 붙이지 않는다.

    - quote가 질문·입력 사실(visit_facts) 또는 계산·안내 문장(calc_facts)에 실제로 있어야 한다
    - 약관·기준 출처를 말하는 문장('약관 근거는 …')은 이 출처로 통과하지 못한다
    - 보상·지급 결과나 조건을 말하면(payment_outcome): 사용자 입력은 출처가 될 수 없다. 계산 결과는 그 결과를 말하는
      계산·안내 문장(보상·지급 명사가 든 quote)이거나, 정보 필요 상태의 되묻기 문장(_pending_condition)이어야 하고,
      'X에 따라'의 X가 그 quote에 있어야 한다('보험사 심사에 따라' ↔ '실제 지급액은 심사에 따라 달라질 수 있어요'.
      '치료 목적에 따라'는 그 안내 문장으로 뒷받침되지 않는다). 입력 사실에 지급 조건을 섞은 문장은 evidence로 검증해야 한다
    """
    name, by = _CONTEXT_SOURCE_NAMES[source]
    texts = ([context.get("question") or ""] + list(context.get("visit_facts") or [])) if source == "user_input" \
        else list(context.get("calc_facts") or [])
    q = _compact(quote)
    if len(q) < 4 or not any(q in _compact(t) for t in texts):
        return f"{name}에 없는 내용"
    if _unsupported_source_claim(c.body, []) is not None:
        return f"{by} 약관·기준 출처를 말함"
    if payment_outcome(c.body) and (source == "user_input" or not _condition_in_quote(c.body, quote) or not (
            _PAYMENT_NOUN_RE.search(quote) or _pending_condition(quote, context))):
        return f"{by} 보상·지급 조건을 말함"
    c.nums = []
    return None


# 조건 말에서 뺄 조사·흔한 말. 남은 말이 되묻기 문장에 있어야 그 조건이 되묻기 내용이다
_JOSA_RE = re.compile(r"(와|과|및|이나|나|의|을|를|이|가|은|는|에|도)$")
_GENERIC_TERMS = {"치료", "이번", "진료", "보험", "여부", "보장", "보상", "지급", "상황", "조건", "내용", "경우", "정도"}


def _pending_condition(quote: str, context: dict) -> bool:
    """quote가 계산이 아직 정하지 못해 되묻는 문장(정보 필요 상태의 되묻기, 조건 확인 전)인지.
    H15 '보험금 지급 여부는 가입 시기와 진료일에 따라 달라질 수 있습니다' ↔ 되묻기 '상품명과 가입일을 알려 주세요'."""
    if not (str(context.get("amount_status", "")).startswith("needs_input") or context.get("condition_unconfirmed")):
        return False
    return any(_compact(quote) in _compact(t) for t in context.get("pending_facts") or [])


def _condition_in_quote(body: str, quote: str) -> bool:
    """'X에 따라 … 달라질'의 X(조사·흔한 말 뺀 말 하나 이상)가 quote에 있는지. 'X에 따라'가 없으면 True.
    '가입 시기와 진료일에 따라' ↔ '가입일', '적응증에 따라'(Q27) ↔ 되묻기 문장에는 없음."""
    m = re.search(r"([^,.]{1,30}?)\s*(?:여부)?에\s*따라", body)
    if not m:
        return True
    q = _compact(quote)
    terms = [_JOSA_RE.sub("", w) for w in re.split(r"\s+|·|,", m.group(1)) if w]
    return any(t and t not in _GENERIC_TERMS and len(t) >= 2 and t[:2] in q for t in terms)


# 공개 기준의 내용을 기준의 말로 전하는 틀. '금감원'·'기준'이라는 낱말이 있는 것만으로는 아니다:
# '금감원 기준에 따라 … 보상됩니다'(H10)는 지급 결과 단정이고, '분쟁조정기준에서는 … 보상하는 것으로 봐요'는 기준의 내용이다
_STANDARD_FRAME_RE = {
    "fss_standard": re.compile(r"분쟁\s*(조정|해결)\s*(기준)?\s*(에서는|에서|상|으로는|에\s*따르면|시|할\s*때)"),
    "fss_case": re.compile(r"사례(에서는|에서|의\s*처리\s*결과|에\s*따르면)|처리\s*결과(에서는|에서|로는|에\s*따르면)"),
}


def drop_layer_mixing(layer: str, text: str) -> tuple[str, list[str]]:
    """층을 섞은 LLM 문장을 뺀다.

    - ①(약관상 금액)에 금감원·복지부 기준을 말한 문장: 기준은 ②에서 코드 요약과 원문 인용으로 보인다
    - ②(공개 기준)에서 금감원 기준을 근거로 지급 거절을 단정한 문장: 금감원 기준은 분쟁조정 기준이지 약관상 지급 조건이 아니다
      (정답 Q09·Q22: 부위당 6회·연 12회를 넘어도 약관상 금액은 계산된다)
    - ②에서 약관 내용을 말한 문장: 실제 출력(Q22, 4세대)에서 ②에 '5세대 약관에서는 증상 개선 확인이…'를 썼다
    """
    kept, dropped = [], []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        if not sentence.strip():
            continue
        if layer == "policy_amount" and _PUBLIC_STANDARD_RE.search(sentence):
            dropped.append(f"[②층 기준이 ①에] {sentence}")
        elif layer == "public_caution" and re.search(r"금감원|금융감독원|분쟁\s*조정", sentence) and "deny" in coverage_claims(sentence):
            dropped.append(f"[기준을 지급 거절로 단정] {sentence}")
        elif layer == "public_caution" and "약관" in sentence:
            dropped.append(f"[약관 내용이 ②에] {sentence}")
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


def _marker_nums(text: str) -> list[int]:
    """문장에 적힌 검색 결과 번호 [n]들."""
    return [int(x) for m in _MARKER_RE.finditer(text) for x in re.split(r"\s*,\s*", m.group(1))]


def render_citation_markers(text: str, retrieved: list[RetrievedChunk], chunk_map: dict,
                            allowed: set[int] | None = None) -> tuple[str, list[int]]:
    """LLM 문장의 쪽 표기를 지우고 [n]을 [약관 인쇄 78쪽]처럼 바꾼다. 범위 밖 번호는 지운다. (문장, 쓴 번호).

    대괄호로 쓰는 건 LLM이 '(근거: [1], [2])'처럼 괄호 안에 번호를 넣어도 괄호가 겹치지 않게 하려는 것이다.
    """
    text = _PAGE_PAREN_RE.sub("", text)
    used: list[int] = []

    def repl(m):
        nums = [int(x) for x in re.split(r"\s*,\s*", m.group(1))]
        valid = [n for n in nums if 1 <= n <= len(retrieved) and (allowed is None or n in allowed)]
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
                      doc_id: str | None, unconfirmed: list[str] | None = None) -> str:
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
        # 횟수 현황은 화면에 보이는 문장 그대로, 층을 나눠 준다(금감원 기간의 횟수를 약관 한도처럼 쓰지 않게)
        "counters_policy": [counter_line(c, None, len(user_input.visit.all_items()))
                            for c in calc.counters if c.period == "policy_year"],
        "counters_public_standard": [counter_line(c) + " (주의점만, 금액 계산에 반영하지 않음)"
                                     for c in calc.counters if c.period != "policy_year"],
        # 계산 근거(evidence)는 넣지 않는다: LLM이 그 PDF 쪽을 검색 결과처럼 인용했다(v1 점검). 근거 쪽은 코드가 붙인다.
    }
    lines = [
        "[질문]", user_input.question, "",
        "[약관 판]", doc_id or "모름(판을 고르지 못함)", "",
        "[진료 정보]", json.dumps(visit, ensure_ascii=False), "",
        "[계산 결과]", json.dumps(calc_view, ensure_ascii=False), "",
    ]
    if unconfirmed:
        lines += ["[확인 전 조건]", *unconfirmed, ""]
    lines += [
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


def inferred_coverages(user_input: UserInput, calc: CalcResult | None, doc_id: str | None = None) -> list[str]:
    """검색어와 약관 조항 관련성에 쓸 담보(계산에는 쓰지 않음).

    - 계산이 담보를 정했으면 그 담보
    - 정하지 않았으면(복지부 기준으로 정한 7/1 이후 비급여 도수, 금액 미계산, 되묻기) 영수증이 급여 칸이면 원인에 맞는
      기본형 급여 담보, 아니면 규칙표에서 그 판·치료에 걸린 약관 담보. 중증 여부·원인을 알면 그것으로 좁히고, 모르면 모두
      (10/26: 'Q15 3대비급여로 나오죠?'에 3대비급여 표가, 'Q26 산정특례 모름'에 특약1·특약2 조항이 모두 빠졌다)
    """
    if calc is not None and calc.coverage:
        return [calc.coverage]
    v = user_input.visit
    if v.billing_category == "benefit":
        return ["injury_benefit" if v.cause == "injury" else "disease_benefit"]
    treats = {it.treatment for it in v.all_items() if it.treatment}
    if doc_id is None or not treats:
        return []
    covs = {r.coverage for r in load_rules()
            if r.layer == "policy" and r.coverage and doc_id in r.doc_ids and treats & set(r.treatments)}
    if v.severity:
        covs = {c for c in covs if not c.startswith("nonsevere_" if v.severity == "severe" else "severe_")}
    if v.cause:
        covs = {c for c in covs if ("injury" if v.cause == "disease" else "disease") not in c}
    return sorted(covs)


def search_terms(user_input: UserInput, calc: CalcResult | None, generation: int | None,
                 doc_id: str | None = None) -> tuple[list[str], list[str]]:
    """(검색어에 더할 말, 관련성 판단에 쓸 말)."""
    v = user_input.visit
    relevance = []
    for item in v.all_items():
        relevance += treatment_terms(item.treatment, generation)
    for cov in (coverage_term(c) for c in inferred_coverages(user_input, calc, doc_id)):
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

# 공개 기준이 '비중증에서 보장을 뺀 이유·내용'을 말하는 문장. 중증(특약1) 진료에는 맞지 않는다(10/26 H01: 금융위 Q&A 2번)
_NONSEVERE_EXCLUSION_RE = re.compile(r"비중증[^.\n]{0,60}(제외|보장하지|보상하지)")
# 분쟁사례가 '선택 특약에 가입하지 않아 못 받음'을 쟁점으로 다룬 문장(072·157: 비급여 주사료 특약 미가입)
_RIDER_PURCHASE_RE = re.compile(r"특약\S*\s*(을|에)?\s*(미가입|가입하지\s*않|가입하여야|가입해야)|미가입")
# 가입 여부를 고르는 비급여 선택 특약. 이 담보를 파는 판에서만 '특약 미가입' 사례가 같은 뜻이다(5세대는 중증·비중증 특약 구조)
OPTIONAL_NONBENEFIT_RIDER = "three_nonbenefit"


@lru_cache(maxsize=1)
def rider_purchase_cases() -> frozenset[str]:
    """선택 특약 가입 여부를 쟁점으로 다룬 분쟁사례 문서(문서 단위, 조각 원문에서 읽음)."""
    return frozenset(c.doc_id for c in load_chunks() if c.layer == "fss_case" and _RIDER_PURCHASE_RE.search(c.text))


def public_fits(chunk, policy_doc_id: str | None, severe: bool) -> bool:
    """공개 기준 조각을 이 진료의 근거로 써도 되는지(계산 근거 쪽과 겹치는 조각은 이 판단 없이 쓴다).

    - 중증(특약1) 진료에는 비중증 제외를 설명하는 조각을 쓰지 않는다
    - '특약 미가입' 분쟁사례는 선택 비급여 특약(three_nonbenefit)을 파는 판에서만 쓴다. 판을 모르면 쓰지 않는다
      (10/26 H14·H19: 5세대 주사 질문에 3세대 '비급여 주사료 특약' 사례가 뽑혀 '별도 특약에 가입해야'라고 안내했다)
    """
    if severe and _NONSEVERE_EXCLUSION_RE.search(chunk.text):
        return False
    if chunk.doc_id in rider_purchase_cases():
        version = next((v for v in load_versions() if v.doc_id == policy_doc_id), None)
        return version is not None and OPTIONAL_NONBENEFIT_RIDER in version.coverages_offered
    return True


def evidence_location_match(chunk, e) -> bool:
    """조각이 계산 근거 e의 자리에 있는지. 쪽이 있는 문서는 쪽 범위가 겹치는지, 쪽이 없는 txt 문서는 조항 이름이 같은지.
    txt 문서는 모든 조각이 page_pdf=1이라 쪽으로 보면 문서 전체가 계산 근거가 됐다(10/27 Q26: 체외충격파 기준 9조각이
    모두 계산 근거로 잡혀 '분쟁 개요'가 '㈏ 치료횟수·방법'보다 앞섰다). 이름은 공백만 무시하고 같아야 한다
    (포함으로 보면 'Q1'이 'Q11'에, '3.'이 '3. ㈏ …'에 맞는다)."""
    if chunk.doc_id != e.doc_id:
        return False
    doc = load_documents().get(chunk.doc_id)
    if doc is not None and doc.pages is None:
        return bool(chunk.article and e.article) and _compact(chunk.article) == _compact(e.article)
    return pages_overlap(chunk, e)


def policy_evidence_match(chunk, e, title_has_term=None) -> bool:
    """약관 조각이 계산 근거와 같은 조항인지. 쪽만 겹치는 다른 조항은 아니다(10/26 H18: p.78–79의 '(2) 질병비급여 ⑧~⑨'가
    3대비급여 근거 p.79와 쪽이 겹쳐 1순위가 됐다). 규칙표 근거의 항 표시('(3)3대비급여', '(4)공통')가 조항 제목에
    있어야 하고, 항 표시가 없으면 조 번호('제5조'), 그것도 없으면 조항 제목의 치료·담보 용어(title_has_term)로 본다."""
    if not evidence_location_match(chunk, e):
        return False
    if not chunk.article or not e.article:
        return True
    key = re.search(r"\(\d+\)\s*[^\s<＜(]+", e.article) or re.search(r"제\d+조", e.article)
    if key:
        return _compact(key.group(0)) in _compact(chunk.article)
    return bool(title_has_term and title_has_term(chunk))


def has_party_claims(text: str) -> bool:
    """분쟁조정 원문의 당사자 주장 구역('▹(보험회사 주장)', '▣ 민원내용')이 든 조각인지."""
    return bool(_PARTY_SECTION_RE.search(_compact(text)))


# 질문이 당사자의 주장 자체를 묻는지. '거절'이라는 말만으로 보지 않는다: '보험사가 거절했는데 어떻게 되나요?'는
# 지급 기준을 묻는 질문이다. 주장의 주체와 주장(입장·논리), 또는 거절의 이유·사유를 묻는 말이 함께 있어야 한다
_PARTY_INTENT_RE = re.compile(
    r"(보험\s*회?사|소비자|신청인|민원인|당사자|양측)[^.?!\n]{0,12}(주장|입장|논리|반박)"
    r"|(거절|거부|부지급)\S{0,3}\s*(한|된|의|하는)?\s*(이유|사유|근거)"
    r"|분쟁\s*(사례|조정)[^.?!\n]{0,15}(쟁점|주장|입장)")


def party_claim_intent(question: str | None) -> bool:
    return bool(question and _PARTY_INTENT_RE.search(question))


def evidence_candidates(calc: CalcResult | None, chunk_map: dict, existing: list[RetrievedChunk],
                        layer_filter) -> list[RetrievedChunk]:
    """계산 근거 자리(evidence_location_match)의 조각 중 검색 후보에 없는 것을 뒤에 붙인다(10/26 H19: 계산 근거인 특약2
    제외 조항이 검색 상위 20 밖이라 LLM이 보지 못했다). layer_filter(chunk)가 True인 조각만."""
    if calc is None or not calc.evidence:
        return list(existing)
    have = {r.chunk_id for r in existing}
    extra = [c for c in chunk_map.values() if c.chunk_id not in have and layer_filter(c)
             and any(evidence_location_match(c, e) for e in calc.evidence)]
    start = max((r.rank for r in existing), default=0)
    return list(existing) + [RetrievedChunk(rank=start + i, chunk_id=c.chunk_id, doc_id=c.doc_id, layer=c.layer,
                                            page_pdf=c.page_pdf, page_pdf_end=c.page_pdf_end)
                             for i, c in enumerate(extra, 1)]


def select_evidence(candidates: list[RetrievedChunk], chunk_map: dict, calc: CalcResult | None,
                    relevance_terms: list[str], k: int, public_candidates: list[RetrievedChunk] | None = None,
                    public_quota: int = PUBLIC_QUOTA, public_terms: list[str] | None = None,
                    policy_doc_id: str | None = None, severe: bool = False,
                    question: str | None = None) -> list[RetrievedChunk]:
    """후보 중 관련 있는 조각만 최대 k개. 맞는 근거가 없으면 억지로 채우지 않는다(①은 근거 부족 문장을 붙인다).

    - 순서: 계산 근거 자리(쪽, txt 문서는 조항 이름) → 그 밖(관련 있는 것만), 같은 단계는 검색 순위
    - 공개 기준 중 당사자 주장 구역이 든 조각('분쟁 개요', 분쟁사례 '민원내용·쟁점')은 같은 단계 맨 뒤로 보낸다. ②는 금감원의
      기준·판단('분쟁의 배경', '심의 결과', '처리결과')을 먼저 근거로 쓴다(10/27 Q26·H09: 분쟁 개요의 보험회사 주장이
      주의점의 근거가 됐다). 후보에서 빼지는 않는다. 질문이 당사자 주장 자체를 물으면(party_claim_intent) 검색 순위 그대로
    - 약관 조각(계산 근거 쪽과 겹치지 않는 것)
      · 계산의 약관 근거가 있으면 그 구역(예: 특별약관2)의 조각만 쓴다. 공개 기준 문서의 구역 이름은 섞지 않는다
        (10/26 H08: 금융위 Q&A 구역 '5세대 실손'이 섞여 모든 약관 조각이 같은 단계가 됐다)
      · 조항 제목에 치료·담보 용어가 있어야 한다. 본문에 용어가 지나가기만 하는 조항은 쓰지 않는다
        (10/26 H18: '(2) 질병비급여'가 '3대비급여는 제외합니다'로, H01: '용어의 정의 – 결핵'이 정의 목록으로 뽑혔다)
        조항 제목이 없는 조각만 본문으로 본다
    - 약관과 공개 기준(기준·안내·사례)을 나눠 고르고, 관련 있는 공개 기준은 최대 public_quota칸까지 남겨 둔다.
      (Q07처럼 1/16 시행 금감원 도수치료 기준이 있는데 약관 조각에 밀려 ②가 비었다)
      계산 근거 자리(tier 0)는 관련성만 있는 조각에 밀리지 않는다: 공개 tier 0은 tier 1 약관에, 약관 tier 0은 공개
      tier 0에 밀리지 않는다(둘을 합쳐 k를 넘으면 약관 tier 0 먼저). 약관 후보가 있으면 약관은 1칸 이상
    - public_candidates: 공개 기준 층만 따로 검색한 후보(없으면 candidates에서 약관이 아닌 것)
    - public_terms: 공개 기준의 관련성 판단 용어(치료 용어). 기준·사례는 치료별 문서라 담보 용어('3대비급여')만 겹쳐서는
      관련 있다고 보지 않는다(6/30 체외충격파에 무릎주사 사례가 뽑혔다). 없으면 relevance_terms
    - 공개 기준은 public_fits(중증·비중증, 특약 미가입 사례와 판)도 맞아야 한다
    """
    evidence = list(calc.evidence) if calc else []
    policy_ev = [e for e in evidence if (d := load_documents().get(e.doc_id)) is not None and d.layer == "policy"]
    ev_sections = {c.section for c in chunk_map.values()
                   if c.layer == "policy" and c.section and any(pages_overlap(c, e) for e in policy_ev)}
    terms = [_compact(t) for t in relevance_terms if t]
    pub_terms = [_compact(t) for t in (public_terms if public_terms is not None else relevance_terms) if t]

    def title_has_term(chunk) -> bool:
        where = _compact(chunk.article) if chunk.article else _compact(chunk.text)
        return any(t in where for t in terms)

    party_intent = party_claim_intent(question)
    on_evidence_ids = set()  # 계산 근거 자리(tier 0) 조각. 칸 배정에서 관련성만 있는 조각에 밀리지 않게

    def ranked(rs):
        out = []
        for r in rs:
            chunk = chunk_map.get(r.chunk_id)
            if chunk is None:
                continue
            if chunk.layer == "policy":
                on_evidence = any(policy_evidence_match(chunk, e, title_has_term) for e in policy_ev)
            else:
                on_evidence = any(evidence_location_match(chunk, e) for e in evidence)
            if on_evidence:
                tier = 0
                on_evidence_ids.add(r.chunk_id)
            elif chunk.layer == "policy":
                if ev_sections and chunk.section not in ev_sections:
                    continue
                if not title_has_term(chunk):
                    continue  # 관련 없는 조각은 LLM에도 넘기지 않고 인용하지도 않는다
                tier = 1
            else:
                if not any(t in _compact(chunk.text) for t in pub_terms) or not public_fits(chunk, policy_doc_id, severe):
                    continue
                tier = 2 if has_party_claims(chunk.text) and not party_intent else 1
            out.append((tier, r.rank, r))
        out.sort(key=lambda x: (x[0], x[1]))
        return [r for _, _, r in out]

    policy = ranked([r for r in candidates if r.layer == "policy"])
    public_pool = public_candidates if public_candidates is not None else [r for r in candidates if r.layer != "policy"]
    public = ranked([r for r in public_pool if r.layer != "policy"])
    # 공개 tier 0 수만큼 공개 칸을 늘리되, 약관 tier 0 수(약관 후보가 있으면 최소 1칸)는 약관에 남긴다(합계 k 이하).
    # 10/28 Q24: 계산 근거인 복지부 Q9·본문이 tier 1 약관에 밀림. 반대로 Q14의 약관 제외 조항도 공개 tier 0에 밀리지 않게
    public_t0 = sum(r.chunk_id in on_evidence_ids for r in public)
    policy_t0 = sum(r.chunk_id in on_evidence_ids for r in policy)
    n_public = min(len(public), max(public_quota, k - len(policy), public_t0))
    n_public = max(0, min(n_public, k - max(policy_t0, 1 if policy else 0)))
    n_policy = min(len(policy), k - n_public)
    chosen = policy[:n_policy] + public[:n_public]
    return [r.model_copy(update={"rank": i}) for i, r in enumerate(chosen, 1)]


# ---------------------------------------------------------------------------
# 입력 정리 보조: 단순 피로 목적 (약속 v0.4 simple_fatigue, CONTRACT 10장 20번, 정답 Q17)
#   약관 면책은 calculate()가 visit.disease == simple_fatigue일 때만 판정한다. 여기서는 질문 문장에서 그 후보를 찾기만 하고
#   UserInput을 바꾸지 않는다. 값은 화면이 '이렇게 이해했어요'로 확인받은 뒤에만 채운다(CONTRACT 2장 14번).
#   '피로'라는 말만으로 정하지 않는다: 통증·진단·부상 같은 말이 함께 있으면 치료 목적이 모호하다고 돌려준다.
# ---------------------------------------------------------------------------

FATIGUE_CODE = "simple_fatigue"
# 피로를 '풀려는' 목적이 적힌 말 (피로골절은 피로가 아니라 골절이다)
_FATIGUE_PURPOSE_RE = re.compile(
    r"피로(?!\s*골절)\s*(?:를|을|도)?\s*(?:풀|푸|해소|회복|를 덜|가 풀)|피로\s*(?:해소|회복)\s*(?:목적|용|위해|하려)"
    r"|단순(?:한|히)?\s*피로|권태|피곤(?:해서|함을?\s*(?:풀|해소)|한 몸을?\s*풀)|몸이\s*피곤해서"
)
_FATIGUE_WORD_RE = re.compile(r"피로(?!\s*골절)|피곤|권태")
# 치료가 질병·상해 때문일 수 있다는 말. 있으면 '단순 피로'로 단정하지 않는다
_MEDICAL_RE = re.compile(
    r"통증|아파|아프|아픈|저림|저려|결림|결려|뻐근|디스크|협착|탈출|염좌|골절|파열|다쳐|다친|접질|부상|사고|질환|진단"
    r"|증후군|만성\s*피로|건염|관절염|근막|오십견|\S+염(?:으로|이라|이에요|진단)|지장이?\s*(?:있|생|줘|주|많)"
    r"|(?:일상|업무|생활)\S*\s*(?:어렵|힘들|불편|못)"
)


class FatigueSignal(NamedTuple):
    """질문 문장의 단순 피로 신호 (내부 보조값, 기록 모양 아님).

    kind: 'suggest' = 피로를 풀려는 목적만 적혀 있음 → 화면 확인용 후보로 code를 제안
          'ambiguous' = 피로 말과 함께 통증·진단 같은 말이 있거나 목적이 분명하지 않음 → 코드를 제안하지 않고 확인만 권함
    code: 제안하는 질환 코드. 약속 v0.4 전(schemas.DiseaseCode에 simple_fatigue가 없음)이면 None
    """

    kind: str
    code: str | None
    matched: tuple[str, ...]


def fatigue_signal(*texts: str | None) -> FatigueSignal | None:
    """질문·질환명 문장에서 단순 피로 목적 신호를 찾는다. 신호가 없으면 None. 판정(면책)은 하지 않는다."""
    text = " ".join(t for t in texts if t)
    words = _FATIGUE_WORD_RE.findall(text)
    if not words:
        return None
    purpose = [m.group(0) for m in _FATIGUE_PURPOSE_RE.finditer(text)]
    medical = [m.group(0) for m in _MEDICAL_RE.finditer(text)]
    code = FATIGUE_CODE if FATIGUE_CODE in get_args(DiseaseCode) else None
    if purpose and not medical:
        return FatigueSignal("suggest", code, tuple(purpose))
    return FatigueSignal("ambiguous", None, tuple(purpose + medical) or tuple(words))


FATIGUE_UNCONFIRMED = ("질문에 피로를 풀려고 받은 치료라는 말이 있어요. 약관은 단순한 피로·권태로 업무나 일상생활에 지장이 없는 "
                       "경우를 보상하지 않아요. 진단받은 질환 없이 피로 해소가 목적이었다면 보상되지 않을 수 있어, "
                       "치료 목적과 진단명을 확인해야 해요. 이 답변은 확인 전이라 단순 피로로 판정하지 않았어요.")
FATIGUE_AMBIGUOUS = ("질문에 피로 이야기가 있지만 통증·진단 같은 다른 사정도 함께 있어, 치료 목적이 단순한 피로 해소인지는 이 서비스가 "
                     "판단하지 않았어요. 단순한 피로·권태로 업무나 일상생활에 지장이 없는 경우는 약관상 보상하지 않는 사항이에요.")


def fatigue_unconfirmed(user_input: UserInput, calc: CalcResult) -> FatigueSignal | None:
    """단순 피로 여부가 확인 전인지. 질문·질환명에 피로 신호가 있고 질환 칸이 빈 항목이 있으면 그 신호를 돌려준다.

    - 질환 칸이 모두 채워져 있으면(단순 피로든 진단받은 질환이든) 확인된 것으로 본다. 화면의 치료 목적 칸·피로 확인이 채운다
    - 이미 다른 사유로 보상 안 됨·범위 밖이면 피로 여부가 결과를 바꾸지 않아 None
    - '피로'라는 말만으로 면책하지 않는다. 판정은 calculate()가 질환 코드로만 한다
    """
    items = user_input.visit.all_items()
    if calc.amount_status in ("not_covered", "out_of_scope") or all(it.disease is not None for it in items):
        return None
    return fatigue_signal(user_input.question, *(it.disease_text for it in items))


def fatigue_alternative(calc_input: CalcInput, rules) -> CalcResult | None:
    """질환 칸이 빈 항목을 단순 피로로 두었을 때의 calculate() 결과. 확인 전 답변이 '단순 피로였다면'의 결과를 LLM이 아니라
    계산 코드로 말하게 한다. 약속 v0.4 전이거나 계산이 멈추면 None."""
    if FATIGUE_CODE not in get_args(DiseaseCode):
        return None
    v = calc_input.visit
    items = [it.model_copy(update={"disease": FATIGUE_CODE}) if it.disease is None else it for it in (v.items or [])]
    visit = v.model_copy(update={"disease": v.disease or FATIGUE_CODE, "items": items if v.items is not None else None})
    try:
        from rules.calc import CalcNotSupported, RuleTableError
        return calculate(calc_input.model_copy(update={"visit": visit}), rules)
    except (CalcNotSupported, RuleTableError):
        return None


def fatigue_note(user_input: UserInput, calc: CalcResult) -> tuple[str | None, list[str]]:
    """③에 붙일 단순 피로 확인 문장과 더할 되묻기. 확인 전(fatigue_unconfirmed)일 때만.

    상태·금액은 바꾸지 않는다. 질환을 모르면 ASK_DISEASE(진단명)를 되묻기에 더한다.
    """
    signal = fatigue_unconfirmed(user_input, calc)
    if signal is None:
        return None, []
    asks = ["ASK_DISEASE"] if "ASK_DISEASE" not in calc.ask_back else []
    return (FATIGUE_UNCONFIRMED if signal.kind == "suggest" else FATIGUE_AMBIGUOUS), asks


# 확인 전 조건(되묻기)이나 입력한 중증 여부에 따라 결과가 갈리는 경우, 조건마다 calculate()를 다시 불러 결과를 함께 보여 준다.
#   10/29 실제 30문항: Q26 '산정특례(중증)이면 특약1, 아니면 특약2 제외', Q24 '비급여로 받으면 특약2 제외·개인적 필요',
#   Q13 '산정특례 대상 질환이면 특약1 중증 3대비급여'가 빠졌다. 상태·금액은 원래 계산 그대로이고 문장은 계산 결과로만 만든다.
_CHOICES = {
    "ASK_SEVERITY": ("severity", (("severe", "산정특례 대상 질환(중증)이면"), ("non_severe", "산정특례 대상이 아니면(비중증)"))),
    "ASK_BILLING_CATEGORY": ("billing_category", (("benefit", "영수증의 급여 칸이면"), ("nonbenefit", "영수증의 비급여 칸이면"))),
}


def _with_visit(calc_input: CalcInput, field: str, value: str) -> CalcInput:
    v = calc_input.visit
    items = [it.model_copy(update={field: value}) if field in VisitItem.model_fields and getattr(it, field) is None else it
             for it in (v.items or [])]
    visit = v.model_copy(update={field: value, "items": items if v.items is not None else None})
    return calc_input.model_copy(update={"visit": visit})


def _alternative_line(cond: str, alt: CalcResult) -> str | None:
    label = COVERAGE_LABELS[alt.coverage].split(" (")[0] if alt.coverage else None
    if alt.amount_status == "computed" and alt.amount_krw is not None:
        return f"{cond} 약관상 예상 금액은 {alt.amount_krw:,}원이에요" + (f"({label})." if label else ".")
    if alt.reason:
        return f"{cond} {REASON_INFO[alt.reason][1]}."
    if alt.amount_status == "needs_input" and label:
        return f"{cond} {label}로 계산하는 진료예요. 금액은 필요한 정보를 받은 뒤 계산해요."
    return None


def choice_alternatives(calc_input: CalcInput, calc: CalcResult, rules) -> tuple[str | None, list[Evidence]]:
    """조건별 결과 문장과 그 계산의 근거. 원래 결과와 같은 조건, 계산이 멈춘 조건은 뺀다. 갈릴 조건이 없으면 (None, [])."""
    from rules.calc import CalcNotSupported, RuleTableError
    options = [_CHOICES[a] for a in calc.ask_back if a in _CHOICES]
    if calc.reason == "NC_GEN5_NONSEVERE_EXCLUDED" and calc_input.visit.severity == "non_severe":
        options.append(("severity", (("severe", "산정특례 대상 질환(중증)이었다면"),)))  # 입력한 중증 여부가 결과를 가른다
    lines, evidence = [], []
    for field, values in options:
        for value, cond in values:
            if getattr(calc_input.visit, field) == value:
                continue
            try:
                alt = calculate(_with_visit(calc_input, field, value), rules)
            except (CalcNotSupported, RuleTableError):
                continue
            if (alt.amount_status, alt.amount_krw, alt.reason, alt.coverage) == (calc.amount_status, calc.amount_krw,
                                                                                 calc.reason, calc.coverage):
                continue
            line = _alternative_line(cond, alt)
            if line:
                lines.append(line)
                evidence += alt.evidence
    if not lines:
        return None, []
    return "확인 전이거나 입력과 다른 조건이면 계산 결과가 이렇게 달라져요.\n" + "\n".join(lines), evidence


def fatigue_conditional_text(calc: CalcResult, alt: CalcResult) -> str | None:
    """확인 전 금액 문장. 계산 결과(질환·통증 치료 가정)와 단순 피로 가정 결과를 둘 다 조건으로 말한다. 둘 다 calculate() 결과."""
    if calc.amount_status != "computed" or alt.amount_status != "not_covered":
        return None
    why = ("약관의 '보상하지 않는 사항'이라 보상하지 않아요" if alt.reason == "NC_POLICY_EXCLUSION"
           else f"보상하지 않아요({REASON_INFO[alt.reason][1]})" if alt.reason else "보상하지 않아요")
    return (f"치료 목적이 확인되지 않아 보상 여부를 아직 정하지 않았어요. 진단받은 질환·통증 치료였다면 약관상 예상 금액은 "
            f"{calc.amount_krw:,}원이에요. 진단 없이 단순한 피로를 풀려는 치료였다면 {why}. "
            f"아래 계산은 질환·통증 치료일 때의 계산이에요.")


# ---------------------------------------------------------------------------
# 입력 정리 보조: 실손이 아닌 보험상품에 관한 질문 (OOS_TOPIC, 정답 Q28)
#   질문의 대상이 다른 보험상품(운전자·자동차·암·종신보험 등)이나 그 상품에만 있는 담보(벌금, 교통사고처리지원금,
#   진단금 등)이고, 실손·의료비·치료 이야기가 없을 때만 범위 밖으로 본다. 상품 이름 하나만으로 거절하지 않는다:
#   '자동차보험으로 치료받았는데 실손도 되나요?'처럼 실손 맥락이 있으면 실손 질문으로 계산한다.
#   계약(ExtractedInput)에 주제 칸이 없어 코드로만 판정한다. 결과는 기존 코드 out_of_scope + OOS_TOPIC.
# ---------------------------------------------------------------------------

_OTHER_PRODUCT_RE = re.compile(
    r"운전자\s*보험|자동차\s*보험|암\s*보험|종신\s*보험|생명\s*보험|정기\s*보험|연금\s*보험|저축\s*보험|변액|"
    r"화재\s*보험|여행자?\s*보험|치아\s*보험|펫\s*보험|반려\s*동물\s*보험|간병\s*보험|치매\s*보험|배상\s*책임\s*보험|"
    r"벌금\s*(담보|보장|특약)?|교통사고\s*처리\s*지원금|변호사\s*(선임\s*)?비용|면허\s*(정지|취소)\s*위로금|"
    r"(암|뇌졸중|뇌혈관|심근경색|허혈성)\s*진단(금|비)|사망\s*보험금|해지\s*환급금|만기\s*환급금|"
    # 사고 배상·합의(실손이 아니라 상대방·자동차보험이 주는 돈). 10/26: '교통사고 합의금은 얼마예요?'를 놓쳤다
    r"합의금|형사\s*합의|위자료|휴업\s*손해|과실\s*비율|대인\s*(배상|보상)?|대물\s*(배상|보상)?"
)
# 실손·의료비 맥락. 있으면 다른 상품 말이 있어도 실손 질문으로 계산한다('자동차보험으로 치료받았는데 실손도 되나요?').
# '청구'·'급여'·'공제'처럼 어느 보험에나 쓰는 말은 넣지 않는다: '운전자보험 벌금 청구'를 실손 질문으로 잘못 봤다(10/26)
_TREATMENT_CONTEXT = (r"의료비|진료비|치료비|병원비|약값|약국|통원|외래|입원|진료|치료|처방|수술|검사|"
                      r"도수|체외충격파|증식|주사|MRI|엠알아이|비급여|급여\s*(칸|로\s*찍)")
_SILSON_CONTEXT_RE = re.compile(r"실손|실비|" + _TREATMENT_CONTEXT)
_TREATMENT_CONTEXT_RE = re.compile(_TREATMENT_CONTEXT)
# 보험금 계산이 아닌 계약·상품 질문(보험료·갱신·해지 환급·가입 권유·대출). '실손'이란 말이 있어도 치료·진료 맥락이 없으면 범위 밖
_NON_CLAIM_RE = re.compile(
    r"보험료|갱신|해지|환급금?|약관\s*대출|보험\s*계약\s*대출|"
    r"가입\s*(하는\s*게|할까|해야|하려|추천|권유|해도)|보험\s*추천|설계사|어떤\s*보험"
)


def out_of_topic(question: str) -> bool:
    """보험금 계산 범위 밖 질문인지. 두 경우만 True이고, 그 밖에는 실손 계산·되묻기로 넘긴다.

    1. 다른 보험상품·그 상품의 담보·사고 배상(합의금 등)을 말하고, 실손·의료비 맥락이 없음
    2. 보험료·해지 환급·가입 권유처럼 계약·상품 질문이고, 치료·진료 맥락이 없음('실손 보험료'도 범위 밖)
    """
    if _OTHER_PRODUCT_RE.search(question) and not _SILSON_CONTEXT_RE.search(question):
        return True
    return bool(_NON_CLAIM_RE.search(question)) and not _TREATMENT_CONTEXT_RE.search(question)


# ---------------------------------------------------------------------------
# 6단계: 3층 답변 조립
# ---------------------------------------------------------------------------

def _scope_text(scope: SearchScope) -> str:
    docs = ", ".join(scope.doc_ids_searched) or "없음"
    when = f"진료일 {scope.reference_date} 기준" if scope.reference_date else "진료일 필터 없이"
    return f"찾아본 범위: {docs} ({when})."


def assemble_layers(draft: AnswerDraft | None, calc: CalcResult, retrieved: list[RetrievedChunk], chunk_map: dict,
                    scope: SearchScope, allowed: set[int], years: set[int] | None = None,
                    counts: set[int] | None = None, user_input: UserInput | None = None,
                    unknown_notes: list[str] | None = None,
                    fatigue_alt: CalcResult | None = None, verifier=None) -> tuple[list[AnswerLayer], list[str]]:
    """3층을 만든다. 금액·횟수 현황·주의 코드 문장은 코드가, 설명은 LLM이. 세 층은 언제나 모두 나온다.

    - LLM 문장의 쪽 표기는 지우고 [n]을 실제 검색 조각의 문서·쪽으로 바꾼다. 인용(Citation)도 그 조각으로만 만든다.
    - 계산·검색 결과·입력에 없는 금액·연도·횟수가 든 문장은 뺀다.
    - ②의 LLM 문장은 약관이 아닌 검색 결과를 근거로 할 때만 남긴다(약관 내용을 ②에 넣지 않게).
    - ①에 금감원·복지부 기준을 말한 문장, ②에서 금감원 기준으로 지급 거절을 단정한 문장은 뺀다.
    - unknown_notes: 코드가 ③에 붙이는 확인 문장(예: 단순 피로 목적 확인)
    - fatigue_alt: 단순 피로 확인 전이면 단순 피로로 둔 calculate() 결과. ①이 금액을 조건으로 말하고 면책 조항 근거를 함께
      인용하며, LLM 문장은 보장도 거절도 단정하지 않게 한다
    - verifier: 의미 검증 함수(answer()는 _call_verifier). None이면 결정적 점검만 한다(단위 테스트용)
    순서: 문장별 결정적 점검(근거 연결 포함) → 기존 점검 → 의미 검증 → 앞 문장이 빠진 문장 → 남은 문장만 인용
    """

    condition_unconfirmed = fatigue_alt is not None and fatigue_conditional_text(calc, fatigue_alt) is not None
    llm_text: dict[str, list[str]] = {"policy_amount": [], "public_caution": [], "unknown": []}
    llm_cites: dict[str, list[Citation]] = {k: [] for k in llm_text}
    dropped: list[str] = []
    groups: list[list[_Claim]] = []  # 초안 층마다 문장 기록(앞 문장 판단은 같은 초안 층 안에서)
    seen: dict[str, set[str]] = {k: set() for k in llm_text}
    for layer in (draft.layers if draft else []):
        all_ids = [i for i in dict.fromkeys(list(layer.source_ids) + _marker_nums(layer.text)) if 1 <= i <= len(retrieved)]
        # ②의 근거 번호가 모두 약관이면 층을 뺀다. 번호가 하나도 없으면 문장마다 같은 층 후보로 검증한다(10/27 Q25)
        if layer.layer == "public_caution" and (all_ids or verifier is None)                 and not any(retrieved[i - 1].layer != "policy" for i in all_ids):
            if layer.text.strip():
                dropped.append(f"[②층 근거가 약관뿐] {layer.text}")
            continue
        # Fail-Closed: 근거 번호가 붙은 글 그대로 문장마다 검증한다. 문장의 근거는 그 문장의 번호뿐이다(층의 source_ids로
        # 대신하지 않음). LLM이 직접 쓴 쪽 메모('(약관 52-53쪽)')는 모든 점검보다 먼저 지운다('52-53'을 뺄셈으로 보지 않게)
        claims, rejected = verify_claims(layer.layer, _PAGE_PAREN_RE.sub("", layer.text), retrieved, chunk_map, calc,
                                         user_input, scope.doc_id, recover_unmarked=verifier is not None)
        dropped += rejected
        for c in claims:
            if c.reason:
                continue
            key = _compact(c.body)
            if key in seen[c.layer]:  # LLM이 같은 층을 두 번 내 같은 문장이 반복됐다(10/27 H01·Q06 ③)
                c.reason = "같은 문장 반복"
                dropped.append(f"[{c.reason}] {c.sentence}")
                continue
            seen[c.layer].add(key)
            # 기존 점검(계산 설명·층 섞임·계산 상태·금액·연도·횟수)을 문장마다. 하나라도 걸리면 그 문장을 뺀다
            checks = [lambda s: drop_layer_mixing(c.layer, s), lambda s: drop_status_conflicts(s, calc, condition_unconfirmed),
                      lambda s: drop_unsupported_amounts(s, allowed, years, counts)]
            if c.layer == "policy_amount" and calc.formula:
                checks.insert(0, drop_calc_explanations)  # 계산 설명은 코드가 만든다(formula_text)
            for check in checks:
                _, bad = check(_set_markers(c.sentence, c.nums))
                if bad:
                    tag = re.match(r"\[([^\]]+)\]", bad[0])
                    c.reason = tag.group(1) if tag else "근거에 없는 금액·연도·횟수"
                    dropped.append(bad[0] if tag else f"[{c.reason}] {bad[0]}")
                    break
        groups.append(claims)

    all_claims = [c for g in groups for c in g]
    if verifier is not None:
        # ①의 사실 주장은 계산이 실제로 쓴 약관 조항 조각(같은 판·담보, 고른 근거 안에 있는 것)도 후보 근거로 의미 검증에 보낸다.
        # 10/27 H19: LLM이 주사 면책을 '영양제 약제' 항목의 단서 괄호가 든 조각으로 인용해, 직접 근거인 16호(계산 근거)를
        # 검증 모델이 보지 못하고 근거 부족으로 판정했다. 더한 조각도 quote 원문 확인을 거치고, 인용은 quote가 든 조각만 남는다.
        # 자기 근거 번호가 있는 문장에만 더한다(문장별 근거 요구 D3는 그대로)
        calc_nums = [i for i, r in enumerate(retrieved, 1)
                     if r.layer == "policy" and r.doc_id == scope.doc_id and r.chunk_id in chunk_map
                     and policy_chunk_applies(chunk_map[r.chunk_id], calc, user_input, scope.doc_id)
                     and any(policy_evidence_match(chunk_map[r.chunk_id], e) for e in calc.evidence)]
        for c in all_claims:
            if c.reason is None and c.claim and c.layer == "policy_amount" and c.nums:
                c.nums = list(dict.fromkeys(c.nums + calc_nums))
        dropped += semantic_check(all_claims, verifier, retrieved, chunk_map,
                                  _verifier_context(calc, user_input, scope.doc_id, condition_unconfirmed,
                                                    calc_facts(calc, user_input, unknown_notes, fatigue_alt)), calc=calc)
    for g in groups:
        dropped += drop_orphans(g)
    for g in groups:
        kept = [c for c in g if c.reason is None]
        if not kept:
            continue
        layer_name = kept[0].layer
        texts = [claim_with_markers(c) for c in kept]
        if g.index(kept[0]) > 0:
            # 앞 문장이 모두 빠져 첫 문장이 된 '또한·따라서…'는 이어 주는 말만 뗀다(10/28 Q13 ③ '또한, 입력된 정보만으로는…')
            texts[0] = _LEAD_RE.sub("", texts[0], count=1)
        raw = " ".join(texts)
        text, used = render_citation_markers(raw, retrieved, chunk_map, allowed={n for c in kept for n in c.nums})
        if text:
            llm_text[layer_name].append(text)
        llm_cites[layer_name] += [citation_from_retrieved(retrieved[i - 1], chunk_map) for i in dict.fromkeys(used)]

    calc_cites = [citation_from_evidence(e) for e in calc.evidence]
    if condition_unconfirmed:  # '단순 피로였다면 보상하지 않음'의 근거(면책 조항)도 ①에 인용한다
        calc_cites += [citation_from_evidence(e) for e in fatigue_alt.evidence]
    deductible_text, deductible_cites = deductible_guidance(calc, user_input, scope.doc_id)
    calc_cites += deductible_cites
    same_day_text, same_day_cites = same_day_guidance(calc, user_input, scope.doc_id)
    if same_day_text:
        deductible_text = "\n".join(t for t in (deductible_text, same_day_text) if t)
        calc_cites += same_day_cites
    policy_cites = [c for c in calc_cites if c.layer == "policy"] + llm_cites["policy_amount"]
    public_cites = [c for c in calc_cites if c.layer != "policy"] + llm_cites["public_caution"]

    if scope.doc_id and not any(r.layer == "policy" for r in retrieved):
        # 관련 있는 약관 조각을 못 찾았으면 엉뚱한 조항 대신 근거 부족을 적는다
        # '규칙표 근거 쪽만 표시'는 ①에 보일 약관 근거 쪽이 있을 때만(10/26 H08: 계산 근거가 복지부·금융위뿐인데 이 문장이 나왔다)
        llm_text["policy_amount"].append(NO_POLICY_EVIDENCE_CALC if any(c.layer == "policy" for c in calc_cites)
                                         else NO_POLICY_EVIDENCE)

    public = [t for t in [public_warning_text(calc), managed_before_text(user_input)] + llm_text["public_caution"] if t]
    if verifier is not None and not public:
        guidance, guidance_cites = general_manual_guidance(user_input, retrieved, chunk_map)
        if guidance:
            public.append(guidance)
            public_cites += guidance_cites
    if verifier is not None:
        guidance, guidance_cites = managed_benefit_guidance(calc, user_input, scope, chunk_map)
        if guidance:
            public.append(guidance)
            public_cites += guidance_cites
    if not any(load_documents().get(d) and load_documents()[d].layer != "policy" for d in scope.doc_ids_searched):
        # 외부기준·안내·사례 원문이 검색 대상에 없으면 그 사실을 분명히 적는다(가상의 기준 내용을 만들지 않게)
        public = public + [NO_PUBLIC_DOCS]
    unknown = list(unknown_notes or []) + llm_text["unknown"] + [INSURER_REVIEW, _scope_text(scope)]

    # 어느 약관 판·담보로 계산했는지 밝힌다(10/29 Q19 '4세대 24.01판'·Q10 '3대비급여가 아니라 질병비급여 통원'이 빠졌다)
    basis = (f"적용 약관: {_doc_title(scope.doc_id)}"
             + (f" · 계산 담보: {COVERAGE_LABELS[calc.coverage].split(' (')[0]}" if calc.coverage else "")
             if scope.doc_id else None)
    layers = [
        AnswerLayer(layer="policy_amount",
                    text="\n".join([amount_text(calc, user_input, fatigue_alt)] + ([basis] if basis else [])
                                   + ([deductible_text] if deductible_text else []) + llm_text["policy_amount"]),
                    citations=_dedupe(policy_cites)),
        AnswerLayer(layer="public_caution", text="\n".join(public) if public else NO_PUBLIC_CAUTION,
                    citations=_dedupe(public_cites)),
        AnswerLayer(layer="unknown", text="\n".join(unknown), citations=_dedupe(llm_cites["unknown"])),
    ]
    return layers, dropped


OUT_OF_TOPIC_UNKNOWN = "다른 보험상품의 보장 내용은 그 상품의 약관과 보험사 안내로 확인해야 해요. 이 서비스는 그 약관을 갖고 있지 않아요."


def _out_of_scope_answer(user_input: UserInput, config: ExperimentConfig, pick: VersionPick | None, started: float,
                         reason: str | None = None) -> Answer:
    """지원 범위 밖이면 계산·검색·LLM 없이 답한다. 상태는 사유 코드의 금액 상태(REASON_INFO).

    사유: 판이 범위 밖이면 VersionPick.reason, 질문 주제가 범위 밖이면 reason(OOS_TOPIC, 판 고르기 전이라 pick=None).
    """
    reason = reason or pick.reason
    status, meaning = REASON_INFO[reason]
    sep = " " if meaning.endswith(".") else ". "  # 코드표 문장은 마침표 없이 끝난다
    unknown = [OUT_OF_TOPIC_UNKNOWN] if reason == "OOS_TOPIC" else []
    layers = [
        AnswerLayer(layer="policy_amount", text=f"{meaning}{sep}{SUPPORT_SCOPE}"),
        AnswerLayer(layer="public_caution", text="지원 범위 밖이라 공개 기준을 찾아보지 않았어요."),
        AnswerLayer(layer="unknown", text="\n".join(unknown + [INSURER_REVIEW])),
    ]
    asks = list(pick.ask_back) if pick else []
    return Answer(
        question=user_input.question, config_id=config.config_id, doc_id=pick.doc_id if pick else None, layers=layers,
        shown_status=status, shown_amount_krw=None, calc=None, ask_back=asks,
        ask_back_text=ask_back_text(asks), search_scope=None, created_at=datetime.now(timezone.utc),
        usage=Usage(latency_ms=int((time.perf_counter() - started) * 1000)),
    )


def answer(user_input: UserInput, config: ExperimentConfig) -> Answer:
    """기존 공개 입구. 반환 모양과 계산 상태·금액은 그대로 유지한다."""
    return answer_with_restrictions(user_input, config).answer


def answer_with_restrictions(user_input: UserInput, config: ExperimentConfig) -> RetrievalResult:
    """검색 내부 판단을 함께 받는 선택적 입구. 추가 LLM·임베딩 호출 없음.

    공개 스키마에는 새 필드를 넣지 않는다. API 담당자는 restrictions.to_dict()를
    별도 필드로 연결할 수 있다. 기존 호출자는 answer()를 그대로 사용한다.
    """
    reports: list[RestrictionReport] = []
    result = _answer(user_input, config, reports)
    return RetrievalResult(result, reports[0] if reports else RestrictionReport())


def _restriction_context(user_input: UserInput, calc: CalcResult, config: ExperimentConfig,
                         doc_id: str | None, generation: int | None, chunk_map: dict,
                         terms: list[str]) -> RestrictionReport:
    # 제한 판정은 필터를 끄는 실험 설정에서도 다른 판·미래 문서를 적용하지 않는다.
    severe = (calc.coverage or "").startswith("severe_") or user_input.visit.severity == "severe"
    documents = load_documents()
    day = user_input.visit.visit_date
    eligible = [c for c in chunk_map.values()
                if (d := documents.get(c.doc_id)) is not None and d.layer == c.layer
                and (day is not None or not (d.effective_from or d.effective_to))
                and not (day and ((d.effective_from and day < d.effective_from)
                                  or (d.effective_to and day > d.effective_to)))
                and fits_generation(c.doc_id, generation)
                and (policy_chunk_applies(c, calc, user_input, doc_id) if c.layer == "policy"
                     else public_fits(c, doc_id, severe))]
    context = search_restrictions(eligible, user_input, doc_id, terms,
                                  allowed_layers=list(config.index_layers)) if config.retrieval != "none" else []
    # 계산에 이미 연결된 제한은 검색 순위 밖이어도 원문과 대조한다.
    context += [c for c in eligible if c.layer in config.index_layers
                and any(evidence_location_match(c, e) for e in calc.evidence)]
    context = list({c.chunk_id: c for c in context}.values())
    return judge_restrictions(user_input, calc, context, load_rules(), doc_id, generation)


def _restriction_questions(finding, user_input: UserInput) -> list[str]:
    """새 입력 칸/코드를 만들지 않고, 확인이 필요한 사실만 자연어로 묻는다."""
    questions = []
    v = user_input.visit
    if finding.kind == "improvement":
        questions.append(ASK_TEMPLATES["ASK_IMPROVEMENT"])
    elif finding.kind == "treatment_purpose":
        questions.append("이번 치료는 질환 치료 목적인가요, 원문에 적힌 개인적 필요 목적인가요? 병원에서 청구 구분을 확인받았나요?")
    elif finding.kind == "clinical_condition":
        text = " ".join(e.quote for e in finding.evidence)
        if "금기증" in text:
            questions.append("아래 원문의 치료 금지대상에 해당하는 사항이 있는지 병원에서 확인받았나요?")
        elif "적응증" in text:
            if v.disease is None:
                questions.append(ASK_TEMPLATES["ASK_DISEASE"])
            if v.body_parts is None:
                questions.append(ASK_TEMPLATES["ASK_BODY_PART"])
            if not questions:
                questions.append("입력한 진단과 치료 부위가 아래 원문의 적응증에 해당한다고 병원에서 확인받았나요?")
        elif "검사" in text:
            questions.append("병원에서 치료 필요성과 효과를 평가한 객관적 검사 결과를 확인받았나요?")
    else:
        facts = finding.compared_facts
        if facts.get("period") == "fiscal_year" and v.billing_category is None:
            questions.append(ASK_TEMPLATES["ASK_BILLING_CATEGORY"])
        if user_input.history is None and finding.kind in ("public_limit", "policy_limit", "document_monthly_limit"):
            questions.append(ASK_TEMPLATES["ASK_HISTORY"])
        if facts.get("assumed_paid_count"):
            questions.append("보상 여부가 확인되지 않은 이전 치료의 실제 보상 여부를 확인해 주실 수 있나요?")
        if not questions and finding.status == "needs_info":
            questions.append("아래 원문의 적용 조건을 충족하는지 병원이나 보험사에서 확인받았나요?")
    return questions


def _restriction_restatement(line: str, findings: list) -> bool:
    """비교한 한도와 완전히 같은 단순 초과 문장만 중복으로 본다.

    숫자가 같더라도 기간·부위 한도가 다르거나 다른 조건을 덧붙인 문장은 남긴다.
    """
    claim = re.sub(r"\[[^\]]+\]", "", line).strip()
    claim = re.sub(r"^(?:이번\s*치료는\s*)?(?:(?:금감원|복지부|공개|분쟁조정)\s*기준(?:에\s*따라|상|으로|에서는|에서)?\s*)?", "", claim)
    atom = re.compile(r"(연간|전체|부위당|주)\s*(\d+)\s*회(?:를|도)?\s*(?:초과(?:하였|했|합|해|하)?|넘(?:었|어|습)?)(?:고|으며|습니다|어요|요|니다)?")
    matches = list(atom.finditer(claim))
    if not matches or re.sub(r"[\s,.;·]|그리고|및", "", atom.sub("", claim)):
        return False
    for m in matches:
        kind, limit = m[1], int(m[2])
        supported = False
        for f in findings:
            if f.status != "confirmed":
                continue
            facts = f.compared_facts
            if kind == "주":
                supported |= f.kind == "public_weekly_limit" and facts.get("weekly_limit") == limit
            elif f.kind == "public_limit" and facts.get("count_limit") == limit:
                supported |= bool(facts.get("body_part")) == (kind == "부위당")
        if not supported:
            return False
    return True


_SENTENCE_END_RE = re.compile(r"(?<=[가-힣][.!?])\s+")  # 'A.'·'Q7.' 같은 문항 표시 뒤에서는 자르지 않는다


def _purpose_excerpt(quote: str) -> str:
    """개인적 필요 분류의 근거 원문에서 '개인적 필요'가 든 문장만 원문 그대로 고른다. 없으면 원문 전체.

    10/29 Q23: 보도자료 조각 전체가 나와 급여 인정 횟수 예외(수술·골절 시 연 24회)와 가격·평가 계획 문장이 함께 보였다.
    문장은 줄과 한글 뒤 문장 끝(. ! ?)에서만 자르고 고쳐 쓰지 않는다.
    """
    sentences = [s.strip() for line in quote.splitlines() for s in _SENTENCE_END_RE.split(line) if s.strip()]
    picked = [s for s in sentences if _compact("개인적 필요") in _compact(s)]
    return "\n".join(picked) if picked else quote


def _restriction_layers(layers: list[AnswerLayer], report: RestrictionReport,
                        user_input: UserInput, calc: CalcResult | None = None,
                        ask_back: list[str] | None = None) -> list[AnswerLayer]:
    """기존 판단을 한 번만 문장으로 옮긴다. 검색/LLM/계산은 호출하지 않는다.

    확정된 공개 기준은 ②층을 앞으로 옮긴다. 층 코드와 금액은 바꾸지 않는다.
    확정 층은 결론 → 적용 조건·출처 → 예외·질문 → 기존 설명 순서다.
    미확정 약관 조건은 기존 조건부 금액 안내를 가리지 않고 뒤에 보충한다.
    ask_back: 답변의 되묻기 코드(없으면 calc.ask_back). 화면이 되묻기 칸에 따로 묻는 코드 문장은 본문에 다시 쓰지 않는다
    (10/29 Q05·Q06: '진단받은 질환명을 알려 주세요'가 ②와 되묻기 칸에 두 번 나왔다).
    """
    if report.status == "not_found" or not report.findings:
        return layers
    asked = {ASK_TEMPLATES[c] for c in (ask_back if ask_back is not None else (calc.ask_back if calc else []))}
    names = ("policy_amount", "public_caution", "unknown")
    texts = {k: [] for k in names}
    cites = {k: [] for k in names}
    findings_by_layer = {k: [] for k in names}
    replaced = {k: set() for k in names}
    priorities = {k: 2 for k in names}
    seen_findings, seen_questions, shown_sources, shown_heads = set(), set(), set(), set()
    ordered = sorted(report.findings, key=lambda f: {"excluded": 0, "confirmed": 1, "needs_info": 2}.get(f.status, 3))
    for finding in ordered:
        if not finding.evidence or finding.status not in ("excluded", "confirmed", "needs_info"):
            continue  # 출처 없는 판단은 문장으로 확정하지 않는다.
        # 근거 조각도 같아야 같은 판단이다. 설명 문장만 보면 적응증·금기증처럼 근거가 다른 임상 조건이 하나로 합쳐졌다(10/29 Q11)
        identity = (finding.status, finding.kind, finding.explanation,
                    json.dumps(finding.compared_facts, sort_keys=True, ensure_ascii=False),
                    tuple(e.chunk_id for e in finding.evidence))
        if identity in seen_findings:
            continue
        seen_findings.add(identity)
        target = "policy_amount" if all(e.layer == "policy" for e in finding.evidence) else "public_caution"
        findings_by_layer[target].append(finding)
        heading = {"excluded": "약관상 보상 제외", "confirmed": "기준 미충족 확인", "needs_info": "추가 확인 필요"}[finding.status]
        if finding.status == "excluded":
            reason = finding.compared_facts.get("reason")
            detail = REASON_INFO[reason][1] if reason in REASON_INFO else finding.explanation
            text = f"{heading}: {detail}"
            replaced[target].add(detail)
        else:
            authority = DOC_LAYER_LABELS[finding.evidence[0].layer].split(".")[0]
            text = f"{heading} ({authority}): {finding.explanation}"
        texts[target].append(text)
        replaced[target].add(finding.explanation)
        if finding.status in ("confirmed", "excluded"):
            priorities[target] = min(priorities[target], 0 if finding.status == "excluded" else 1)
        # 코드 요약을 구조화 판단으로 대체한다. 다른 층의 경고는 지우지 않는다.
        for code in finding.codes:
            if code in WARNING_INFO:
                source_layer, warning = WARNING_INFO[code]
                if ((source_layer != "policy" and target == "public_caution")
                        or (source_layer == "policy" and finding.kind == "improvement")):
                    replaced[target].update((warning, CODEBOOK_PREFIX + warning))

    if not seen_findings:
        return layers

    # 같은 층의 결론들을 먼저 모은 뒤 출처/질문을 붙여 다중 한도를 놓치지 않게 한다.
    for target in names:
        fs = findings_by_layer[target]
        if not fs:
            continue
        if target == "public_caution":
            replaced[target].add(NO_PUBLIC_CAUTION)
        day = user_input.visit.visit_date
        texts[target].append(f"적용 진료일: {day if day else '확인 전'}. "
                             f"약관 판: {_doc_title(fs[0].conditions.get('policy_doc_id')) if fs[0].conditions.get('policy_doc_id') else '확인 전'}.")
        if any(f.status == "confirmed" for f in fs):
            texts[target].append(report.disclaimer)
            replaced[target].add(FSS_NOT_POLICY)
        for finding in fs:
            facts = finding.compared_facts
            if facts.get("period_start") and facts.get("period_end"):
                texts[target].append(f"횟수 산정 기간: {facts['period_start']}~{facts['period_end']}.")
            for e in finding.evidence + finding.exceptions:
                if e.chunk_id not in shown_sources:
                    where = _page_text(e.doc_id, e.page_pdf, e.page_pdf_end, e.page_printed)
                    dates = (f" · 시행 {e.effective_from or '시작일 미기재'}~{e.effective_to or '종료일 미기재'}"
                             if e.effective_from or e.effective_to else "")
                    label = f"{_doc_title(e.doc_id)} · {where}" + (f" · {e.article}" if e.article else "") + dates
                    is_exception = e in finding.exceptions
                    texts[target].append(f"{'예외 근거(적용 여부 확인 전)' if is_exception else '근거'}: {label}")
                    # 한도 결론은 비교 사실로 이미 설명했다. 임상 조건·예외는 원문을 함께 제공한다.
                    if is_exception or finding.kind in ("clinical_condition", "treatment_purpose", "document_condition"):
                        quote = e.quote if is_exception or finding.kind != "treatment_purpose" else _purpose_excerpt(e.quote)
                        # 같은 문서 조각들의 첫 줄(구역 제목)은 층마다 한 번만. 나머지 원문 줄은 그대로다(10/29 체외충격파 ②)
                        head, _, rest = quote.partition("\n")
                        if rest.strip() and (e.doc_id, head) in shown_heads:
                            quote = rest
                        shown_heads.add((e.doc_id, head))
                        texts[target].append(f"공식 근거 원문: {quote}")
                    shown_sources.add(e.chunk_id)
                cites[target].append(Citation(doc_id=e.doc_id, page_pdf=e.page_pdf,
                    page_pdf_end=e.page_pdf_end, page_printed=e.page_printed, article=e.article,
                    quote=e.quote if len(e.quote) <= 200 else None, layer=e.layer, chunk_id=e.chunk_id))
            questions = _restriction_questions(finding, user_input) if finding.status == "needs_info" else []
            questions = [q for q in questions if q not in asked]
            if finding.exceptions:
                questions.append("위 예외 조건에 해당한다고 병원에서 확인받았나요? 예외 적용 여부는 아직 확인하지 못했어요.")
            for question in questions:
                if question not in seen_questions:
                    texts[target].append(question)
                    seen_questions.add(question)
            if finding.kind == "treatment_purpose":
                texts["policy_amount"].append("이 판단은 정부 안내에 따른 분류이며 약관 자체의 면책과 구분해요.")
                if day and user_input.history:
                    texts["unknown"].append(f"이번 계산 대상은 {day} 진료예요. 과거 다른 날짜의 진료까지 지급 여부를 한꺼번에 판단한 것은 아니에요.")
        # 설명한 횟수 현황을 코드 요약으로 다시 나열하지 않는다.
        if calc:
            for c in calc.counters:
                if c.period != "policy_year" and any(f.compared_facts.get("period") == c.period
                       and f.compared_facts.get("body_part") == c.body_part
                       and f.compared_facts.get("used_count") == c.used_count for f in fs):
                    replaced[target].update((counter_line(c), CODEBOOK_PREFIX + counter_line(c)))

    out = []
    for layer in layers:
        key = layer.layer
        prefix = "\n".join(dict.fromkeys(texts[key]))
        old = layer.text
        if prefix and old.startswith(prefix):  # 같은 결과를 다시 조립해도 중복하지 않는다.
            old = old[len(prefix):].lstrip()
        elif prefix and old.endswith(prefix):
            old = old[:-len(prefix)].rstrip()
        retained = []
        fs = findings_by_layer[key]
        for line in old.splitlines():
            clean = line.strip()
            if clean in replaced[key] or clean in texts[key]:
                continue
            # 같은 초과를 바꿔 쓴 단순 문장만 제외한다. 예외·부정·별도 조건은 남긴다.
            duplicate_claim = key == "public_caution" and _restriction_restatement(clean, fs)
            if not duplicate_claim and clean not in retained:
                retained.append(clean)
        parts = ([prefix] if prefix else []) + retained
        if key == "policy_amount" and priorities[key] == 2:
            parts = retained + ([prefix] if prefix else [])
        out.append(layer.model_copy(update={"text": "\n".join(parts),
                                             "citations": _dedupe(layer.citations + cites[key])}))
    return sorted(out, key=lambda layer: priorities[layer.layer])


def _answer(user_input: UserInput, config: ExperimentConfig, reports: list[RestrictionReport]) -> Answer:
    """질문 하나의 최종 답변. 화면과 평가가 같은 입구로 부른다(CONTRACT.md 3장)."""

    # 0. 개인정보를 가리지 않은 질문은 LLM에도 임베딩 API에도 보내지 않는다(CONTRACT.md 2장 12번)
    if not user_input.pii_masked:
        raise ValueError("개인정보 마스킹 후 LLM을 호출해야 합니다. (pii_masked=False)")
    if config.retrieval == "none" and config.calc == "none":
        return answer_baseline0(user_input, config)
    if config.calc != "rule_table":
        raise NotImplementedError(f"calc={config.calc!r}는 아직 지원하지 않아요 (지원: rule_table)")

    started = time.perf_counter()

    # 0-1. 실손이 아닌 보험상품에 관한 질문이면 판 고르기·계산·검색·LLM 없이 범위 밖으로 답한다(정답 Q28)
    if out_of_topic(user_input.question):
        return _out_of_scope_answer(user_input, config, None, started, reason="OOS_TOPIC")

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
    query_extra, relevance = search_terms(user_input, calc, calc_input.generation, calc_input.doc_id)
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
    # 세대가 정해진 공개 기준(금융위 5세대 Q&A)은 그 세대 진료에만 근거로 쓴다(CONTRACT 4.1). 실제 Q08(4세대 증식치료)에서
    # 5세대 비중증 제외를 설명한 Q&A 2번이 '증식치료' 용어로 관련 있다고 뽑혀 ②에 인용됐다
    gen = calc_input.generation
    candidates = [r for r in candidates if fits_generation(r.doc_id, gen)]
    if public_candidates is not None:
        public_candidates = [r for r in public_candidates if fits_generation(r.doc_id, gen)]
    # 계산 근거 쪽 조각은 검색 순위 밖이어도 근거 후보에 넣는다(그 판의 약관, 이번 검색 범위의 공개 기준만)
    searchable = set(searched_doc_ids(doc_id, visit_date, config))
    candidates = evidence_candidates(calc, chunk_map, candidates,
                                     lambda c: c.layer == "policy" and c.doc_id == doc_id and c.layer in config.index_layers)
    if public_candidates is not None:
        public_candidates = evidence_candidates(
            calc, chunk_map, public_candidates,
            lambda c: c.layer != "policy" and c.doc_id in searchable and fits_generation(c.doc_id, gen))
    severe = (calc.coverage or "").startswith("severe_") or user_input.visit.severity == "severe"
    retrieved = select_evidence(candidates, chunk_map, calc, relevance, config.top_k, public_candidates,
                                public_terms=treatment_only, policy_doc_id=doc_id, severe=severe,
                                question=user_input.question)
    restriction_report = _restriction_context(user_input, calc, config, doc_id, gen, chunk_map, treatment_only)
    reports.append(restriction_report)
    f_doc, f_date, layers = filter_args(doc_id, visit_date, config)
    scope = SearchScope(
        reference_date=f_date, doc_id=f_doc, layers=layers,
        doc_ids_searched=[d for d in searched_doc_ids(doc_id, visit_date, config) if fits_generation(d, gen)],
        top_k=config.top_k, retrieved=retrieved,
    )

    # 4-1. 단순 피로 목적이 확인 전이면 ③에 알리고 진단명을 되묻는다. '단순 피로였다면'의 결과도 계산 코드로 구해
    #      ①이 금액을 조건으로 말하게 한다(상태·금액은 calc 그대로)
    note, note_asks = fatigue_note(user_input, calc)
    alt = fatigue_alternative(calc_input, load_rules()) if note else None
    unconfirmed = [note] if alt is not None and fatigue_conditional_text(calc, alt) else None

    # 5. LLM 구조화 출력
    user_prompt = build_user_prompt(user_input, calc, retrieved, chunk_map, doc_id, unconfirmed)
    draft, usage = _call_llm(SYSTEM_PROMPT, user_prompt, config)

    # 6. 금액·상태는 CalcResult 그대로 (AnswerDraft의 amount_status·amount_krw는 쓰지 않는다)
    sources = [chunk_map[r.chunk_id].text for r in retrieved if r.chunk_id in chunk_map]
    sources += [WARNING_INFO[w][1] for w in calc.warnings]
    sources += [counter_line(c, None, len(user_input.visit.all_items())) for c in calc.counters]
    allowed = allowed_amounts(calc, user_input, sources)
    years = allowed_years(user_input, sources)
    counts = allowed_counts(calc, user_input, sources)
    layers_out, _dropped = assemble_layers(draft, calc, retrieved, chunk_map, scope, allowed, years, counts,
                                           user_input, [note] if note else None, alt, verifier=_call_verifier)
    choices, choice_evidence = choice_alternatives(calc_input, calc, load_rules())
    if choices:  # ①에 조건별 계산 결과와 그 계산의 약관 근거를 붙인다(상태·금액은 calc 그대로)
        cites = [citation_from_evidence(e) for e in choice_evidence]
        layers_out = [l.model_copy(update={"text": f"{l.text}\n{choices}",
                                           "citations": _dedupe(l.citations + [c for c in cites if c.layer == "policy"])})
                      if l.layer == "policy_amount" else l for l in layers_out]
    ask = list(dict.fromkeys(list(pick.ask_back) + list(calc.ask_back) + note_asks))
    layers_out = _restriction_layers(layers_out, restriction_report, user_input, calc, ask)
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
