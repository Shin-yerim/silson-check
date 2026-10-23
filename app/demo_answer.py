"""화면을 먼저 돌려 보기 위한 임시 답변 흐름. 검색·LLM은 쓰지 않는다.

진짜 입구는 retrieval/pipeline.py의 answer()(검색·답변 담당)다. 그게 올라오기 전까지 화면(app/app.py)은 이 파일의
answer_demo()를 부른다. 판 고르기도 data/versions.py의 select_version()(데이터 담당)이 올라오기 전까지 쓰는 임시판이다.

    흐름: 증권 → 임시 판 고르기 → CalcInput → rules.calc.calculate()(진짜) → 3층 Answer

- 금액은 규칙표·계산 결과만 쓴다(LLM 없음). 계산이 아직 안 되는 경우(CalcNotSupported)는 멈추지 않고 안내 문장으로 바꾼다.
- ② 층은 계산 결과의 주의 코드 문장(코드표)만 보여 준다. 금감원·복지부 문서 검색은 answer()가 붙으면 생긴다.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    REASON_INFO, WARNING_INFO, Answer, AnswerLayer, CalcInput, CalcResult, Certificate, Chunk, Citation,
    PolicyVersion, SourceDoc, UserInput, VersionPick, ask_back_text, load_rule_table, read_jsonl,
)
from rules.calc import CalcNotSupported, RuleTableError, calculate  # noqa: E402

DOCUMENTS = ROOT / "data" / "processed" / "documents.json"
VERSIONS = ROOT / "data" / "processed" / "policy_versions.json"
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
RULES = ROOT / "rules" / "rule_table.csv"

KB = "KB손해보험"
GEN4_START = date(2021, 7, 1)  # 10/23 팀 결정: 판 목록에 없으면 이 날 이전 계약은 1~3세대
LABEL_RE = re.compile(r"\((\d{2}\.\d{2})\)\s*$")
CONFIG_ID = "app_demo"
UNKNOWN_TEXT = "보험사의 의료자문과 내부 심사 결과는 알 수 없어요. 실제 지급액은 심사에 따라 달라질 수 있어요."


@lru_cache(maxsize=1)
def documents() -> dict[str, SourceDoc]:
    return {d["doc_id"]: SourceDoc.model_validate(d) for d in json.loads(DOCUMENTS.read_text(encoding="utf-8"))}


@lru_cache(maxsize=1)
def versions() -> list[PolicyVersion]:
    return [PolicyVersion.model_validate(v) for v in json.loads(VERSIONS.read_text(encoding="utf-8"))]


@lru_cache(maxsize=1)
def rules():
    return load_rule_table(RULES)


@lru_cache(maxsize=1)
def chunks() -> list[Chunk]:
    return read_jsonl(CHUNKS, Chunk)


def chunks_for(doc_id: str, page_pdf: int, page_pdf_end: int | None = None) -> list[Chunk]:
    """근거 쪽과 겹치는 조각. 화면의 '원문 보기'에 쓴다."""
    lo, hi = page_pdf, page_pdf_end or page_pdf
    return [c for c in chunks() if c.doc_id == doc_id and c.page_pdf <= hi and (c.page_pdf_end or c.page_pdf) >= lo]


def pick_version_temp(cert: Certificate | None) -> VersionPick:
    """임시 판 고르기(CONTRACT.md 5장의 최소판). select_version()이 올라오면 그걸 쓴다."""
    if cert is None or (not cert.product_name and cert.contract_date is None):
        return VersionPick(status="ask", ask_back=["ASK_CERTIFICATE"])
    if cert.insurer.replace(" ", "") != KB:
        return VersionPick(status="not_found", reason="OOS_INSURER")
    m = LABEL_RE.search(cert.product_name or "")
    if m:
        v = next((v for v in versions() if v.version_label == m.group(1)), None)
        if v is None or not v.supported:
            return VersionPick(status="unsupported", reason="OOS_VERSION", doc_id=v.doc_id if v else None)
        return VersionPick(status="ok", doc_id=v.doc_id, matched_by="label")
    d = cert.rejoin_date or cert.contract_date
    if d is None:
        return VersionPick(status="ask", ask_back=["ASK_VERSION_LABEL"])
    v = next((v for v in versions() if v.sale_from and v.sale_to and v.sale_from <= d <= v.sale_to), None)
    if v is not None:
        if not v.supported:
            return VersionPick(status="unsupported", reason="OOS_VERSION", doc_id=v.doc_id)
        return VersionPick(status="ok", doc_id=v.doc_id, matched_by="sale_period")
    if d < GEN4_START:
        return VersionPick(status="unsupported", reason="OOS_GENERATION")
    return VersionPick(status="ask", ask_back=["ASK_VERSION_LABEL"])


def _citations(evidence, want_policy: bool) -> list[Citation]:
    docs, out, seen = documents(), [], set()
    for e in evidence:
        layer = docs[e.doc_id].layer if e.doc_id in docs else "notice"
        key = (e.doc_id, e.page_pdf, e.page_pdf_end, e.article)
        if (layer == "policy") == want_policy and key not in seen:  # 같은 쪽·조항은 한 번만 보여 준다
            seen.add(key)
            out.append(Citation(layer=layer, **e.model_dump()))
    return out


def _amount_text(r: CalcResult) -> str:
    if r.amount_status == "computed":
        lines = [f"약관상 예상 금액은 {r.amount_krw:,}원이에요."]
        if r.formula:
            lines.append(f"계산: {r.formula}")
        for c in r.counters:
            if c.count_limit is not None:
                lines.append(f"한도 현황: 이번 치료 전 {c.used_count}회 사용 / 연 {c.count_limit}회")
        return "\n".join(lines)
    if r.reason:
        return REASON_INFO[r.reason][1]
    if r.amount_status == "needs_input":
        return "금액을 계산하려면 정보가 더 필요해요."
    return "금액을 계산하지 않았어요."


def _layers_from_calc(r: CalcResult) -> list[AnswerLayer]:
    policy_warn = [WARNING_INFO[w][1] for w in r.warnings if WARNING_INFO[w][0] == "policy"]
    public_warn = [WARNING_INFO[w][1] for w in r.warnings if WARNING_INFO[w][0] != "policy"]
    layers = [AnswerLayer(layer="policy_amount", text="\n".join([_amount_text(r)] + policy_warn),
                          citations=_citations(r.evidence, want_policy=True))]
    if public_warn:
        layers.append(AnswerLayer(layer="public_caution", text="\n".join(public_warn),
                                  citations=_citations(r.evidence, want_policy=False)))
    layers.append(AnswerLayer(layer="unknown", text=UNKNOWN_TEXT))
    return layers


def _answer(ui: UserInput, doc_id, layers, status, amount=None, calc=None, ask=()) -> Answer:
    return Answer(question=ui.question, config_id=CONFIG_ID, doc_id=doc_id, layers=layers, shown_status=status,
                  shown_amount_krw=amount, calc=calc, ask_back=list(ask), ask_back_text=ask_back_text(ask),
                  created_at=datetime.now(timezone.utc))


def answer_demo(ui: UserInput) -> Answer:
    if not ui.pii_masked:
        raise ValueError("질문의 개인정보를 가린 뒤(pii_masked=True)에만 답해요")

    pick = pick_version_temp(ui.certificate)
    if pick.status != "ok":
        if pick.status == "ask":
            return _answer(ui, None, [AnswerLayer(layer="unknown", text="어느 약관인지 정하려면 증권 정보가 더 필요해요.")],
                           "needs_input", ask=pick.ask_back)
        text = REASON_INFO[pick.reason][1] + " 실손Check는 KB손해보험 4세대(24.01·26.02판)·5세대(26.07판) 실손만 지원해요."
        return _answer(ui, pick.doc_id, [AnswerLayer(layer="policy_amount", text=text)], "out_of_scope")

    v = next(v for v in versions() if v.doc_id == pick.doc_id)
    cert = ui.certificate
    ci = CalcInput(doc_id=v.doc_id, generation=v.generation, contract_date=cert.contract_date, rejoin_date=cert.rejoin_date,
                   coverages=cert.coverages, visit=ui.visit, history=ui.history)
    try:
        r = calculate(ci, rules())
    except CalcNotSupported as e:
        text = f"이 경우는 아직 금액을 계산하지 않아요. ({e})"
        return _answer(ui, v.doc_id, [AnswerLayer(layer="policy_amount", text=text),
                                      AnswerLayer(layer="unknown", text=UNKNOWN_TEXT)], "not_calculated")
    except RuleTableError as e:
        return _answer(ui, v.doc_id, [AnswerLayer(layer="unknown", text=f"규칙표 오류로 계산을 멈췄어요. ({e})")], "withheld")

    return _answer(ui, v.doc_id, _layers_from_calc(r), r.amount_status, r.amount_krw, calc=r, ask=r.ask_back)
