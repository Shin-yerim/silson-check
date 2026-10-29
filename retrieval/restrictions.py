"""검색·답변 내부의 지급 제한 보고서. 공개 Answer/계산 결과는 변경하지 않는다.

판단 가능한 범위는 계산기가 센 현황과 명시적인 '매월 N회 이내' 원문이다.
그 밖의 자연어 조건은 원문을 제공하고 needs_info로 남긴다. LLM 호출 없음.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

from schemas import (Answer, CalcResult, Chunk, Evidence, RuleRow, UserInput,
                     BODY_PART_LABELS, TREATMENT_LABELS, chunk_passes, pages_overlap)

Status = Literal["confirmed", "needs_info", "not_found", "excluded"]
DISCLAIMER = "기준 미충족과 보험사의 최종 지급 결정은 달라요. 실제 지급 여부는 보험사 심사에서 확인해야 해요."
NOT_FOUND = "찾아본 범위에서 확인된 제한은 없어요. 지급을 보장한다는 뜻은 아니에요."
_LIMIT = re.compile(r"보상하지|보장하지|제외|이내|한정|제한|초과|경우에 한|확인된 경우|적응증|금기증|객관적|개인적 필요")
_EXCEPTION = re.compile(r"예외|특수한 사정|미충족.*검토")
_BACKGROUND = re.compile(r"분쟁 개요|분쟁의 배경|민원내용|쟁점")
_ARTICLE_NO = re.compile(r"^\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
# 용어 정의 조항은 지급 제한이 아니다(10/29 Q12: 제2조 정의 표의 '…도수치료를 하는 경우에 한함'이 제한 조건이 됐다)
_DEFINITION = re.compile(r"용어의\s*정의")
# 지급 제한 문장: 보상·보장하지 않는다고 말하거나, '경우에 한'이 보상·보장·지급·인정과 한 문장에 있을 때만
_PAYMENT_LIMIT = re.compile(r"보상하지|보장하지|경우에\s*한[^.!?\n]*(보상|보장|지급|인정)"
                            r"|(보상|보장|지급|인정)[^.!?\n]*경우에\s*한")


@dataclass
class RestrictionSource:
    doc_id: str
    page_pdf: int
    page_pdf_end: int | None
    page_printed: str | None
    article: str | None
    quote: str
    layer: str
    chunk_id: str
    effective_from: str | None
    effective_to: str | None


@dataclass
class RestrictionFinding:
    status: Status
    kind: str
    explanation: str
    evidence: list[RestrictionSource]
    conditions: dict
    compared_facts: dict
    codes: list[str] = field(default_factory=list)
    rule_ids: list[str] = field(default_factory=list)
    exceptions: list[RestrictionSource] = field(default_factory=list)
    exception_status: str = "not_checked"


@dataclass
class RestrictionReport:
    status: Status = "not_found"
    findings: list[RestrictionFinding] = field(default_factory=list)
    searched_sources: list[RestrictionSource] = field(default_factory=list)
    disclaimer: str = NOT_FOUND

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RetrievalResult:
    """별도 입구의 반환값. API에 노출하려면 담당자의 명시적인 연결이 필요하다."""
    answer: Answer
    restrictions: RestrictionReport


def source(chunk: Chunk) -> RestrictionSource:
    return RestrictionSource(chunk.doc_id, chunk.page_pdf, chunk.page_pdf_end, chunk.page_printed, chunk.article,
                             chunk.text, chunk.layer, chunk.chunk_id,
                             str(chunk.effective_from) if chunk.effective_from else None,
                             str(chunk.effective_to) if chunk.effective_to else None)


def _norm(text: str) -> str:
    return re.sub(r"[\W_]", "", text)


def _contains(text: str, quote: str | None) -> bool:
    return bool(quote and _norm(quote) in _norm(text))


def _article_no(article: str | None) -> tuple | None:
    """조항 이름 맨 앞의 '제N조(의M)'. 없으면 None(조 번호를 믿고 판별할 수 없음)."""
    m = _ARTICLE_NO.match(article or "")
    return (m[1], m[2]) if m else None


def _same_clause(chunk: Chunk, anchor: Chunk) -> bool:
    """예외 원문을 이 근거에 연결해도 되는지. 공개 문서는 같은 문서·구역이면 된다.

    약관은 같은 구역 안의 같은 조(제N조)여야 한다. 구역만 같으면 다른 조가 붙었다
    (10/28 Q14: 특약2 제4조 보상 제외에 제6조(보험료의 계산)의 '예외로 합니다'). 조 번호가 없으면 잇지 않는다.
    """
    if chunk.doc_id != anchor.doc_id or chunk.section != anchor.section:
        return False
    if chunk.layer != "policy" and anchor.layer != "policy":
        return True
    number = _article_no(chunk.article)
    return number is not None and number == _article_no(anchor.article)


def _at(chunk: Chunk, evidence: Evidence) -> bool:
    return (chunk.doc_id == evidence.doc_id and pages_overlap(chunk, evidence)
            and _contains(chunk.text, evidence.quote))


def search_restrictions(chunks: list[Chunk], ui: UserInput, doc_id: str | None,
                        terms: list[str], *, allowed_layers: list[str], limit: int = 8) -> list[Chunk]:
    """기존 BM25 재사용. 공통 면책·공식 판단·연결 예외를 로컬에서 검색한다.

    임베딩을 추가하지 않는다. 날짜/판은 실험 설정에 관계없이 다시 검증한다.
    예외는 같은 문서·약관 구역 또는 같은 치료의 공개 안내에서 찾는다.
    검색되지 않았다는 사실이 예외 없음의 증명은 아니다.
    """
    from retrieval.search import bm25_search

    active = [c for c in chunks if chunk_passes(c, doc_id, ui.visit.visit_date, allowed_layers)
              and (c.layer != "policy" or (doc_id is not None and c.doc_id == doc_id))
              and (ui.visit.visit_date is not None or not (c.effective_from or c.effective_to))]
    compact_terms = [_norm(t) for t in terms if t]
    related = [c for c in active if not _BACKGROUND.search(c.article or "")
               and not re.search(r"보험회사 주장|금융소비자 주장|신청인 주장", c.text)
               and _LIMIT.search(c.text)
               and any(t in _norm(c.text) for t in compact_terms)]
    if not related:
        return []
    query = " ".join(terms) + " 보상하지 않는 사항 지급 제한 치료 목적 적응증 예외 조건"
    ranked = bm25_search(query, related, top_k=len(related))
    by_id = {c.chunk_id: c for c in related}
    # 임상 판단 본문을 단순 제도 소개보다 먼저. 숫자·질환명·문항 ID는 쓰지 않는다.
    chosen = sorted((by_id[r.chunk_id] for r in ranked),
                    key=lambda c: not bool(re.search(r"심의 결과|적응증|금기증|치료횟수|보상하지", c.article or "")))[:limit]
    linked = [c for c in active if _EXCEPTION.search(c.text)
              and (any(_same_clause(c, a) for a in chosen)
                   or (c.layer != "policy" and _LIMIT.search(c.text)
                       and any(t in _norm(c.text) for t in compact_terms)))
              and not _BACKGROUND.search(c.article or "")]
    return list({c.chunk_id: c for c in chosen + linked}.values())


def judge_restrictions(ui: UserInput, calc: CalcResult | None, chunks: list[Chunk],
                       rules: list[RuleRow], doc_id: str | None, generation: int | None) -> RestrictionReport:
    """문서가 뒷받침하는 계산 결과만 재사용. 호출자는 세대별 공개 문서도 거른다."""
    report = RestrictionReport(searched_sources=[source(c) for c in chunks])
    if calc is None:
        return report
    v = ui.visit
    # 직접 호출해도 다른 판/미래 문서가 판정 근거가 되지 않는다.
    chunks = [c for c in chunks if chunk_passes(c, doc_id, v.visit_date, [c.layer])
              and (c.layer != "policy" or (c.doc_id == doc_id and c.generation == generation))
              and (v.visit_date is not None or not (c.effective_from or c.effective_to))
              and not _BACKGROUND.search(c.article or "")
              and not re.search(r"(?:보험회사|금융소비자|신청인)\s*주장", c.text)]
    report.searched_sources = [source(c) for c in chunks]
    base = {"policy_doc_id": doc_id, "generation": generation,
            "visit_date": str(v.visit_date) if v.visit_date else None}
    used = [r for r in rules if r.rule_id in calc.rule_ids and r.status == "verified"
            and (not r.treatments or all(it.treatment in r.treatments for it in v.all_items()))
            and (r.layer != "policy" or (doc_id in r.doc_ids and r.coverage == calc.coverage))
            and (v.visit_date is not None or not (r.visit_from or r.visit_to))
            and not (v.visit_date and ((r.visit_from and v.visit_date < r.visit_from)
                                      or (r.visit_to and v.visit_date > r.visit_to)))]

    def row_at(ch, row):
        # 같은 규칙을 공유하는 판도 원문은 선택된 판에서 확인한다.
        evidence = row.evidence.model_copy(update={"doc_id": doc_id}) if row.layer == "policy" else row.evidence
        return _at(ch, evidence)

    def add(status, kind, text, evidence, facts, rows=(), codes=()):
        ev = list({c.chunk_id: c for c in evidence}.values())
        if not ev:
            return
        # 정부 안내의 개인적 필요 분류(비급여)에는 급여 인정 횟수의 예외(수술·골절 시 연 24회)가 적용되지 않는다
        # (10/28 Q15·Q23: 근거 원문 속 횟수 예외가 그대로 붙음). 치료 목적 확인은 이 판단의 질문이 맡는다.
        # 금감원 '특수한 사정'은 판단기준 일부를 미충족했을 때의 예외라, 충족 여부를 정하지 않은 임상 조건에는 붙이지 않는다
        # (10/29 실제 30문항: 기준 초과가 없는 체외충격파 답 6건에 '위 예외 조건에 해당한다고 확인받았나요?'가 붙었다)
        exceptions = [] if kind in ("treatment_purpose", "clinical_condition") else [
            c for c in chunks if _EXCEPTION.search(c.text)
            and any(_same_clause(c, a) or (a.layer == c.layer == "notice") for a in ev)]
        conditions = dict(base, coverage=calc.coverage,
                          rule_conditions=[{"param": r.param, "value": r.value, "period": r.period,
                                            "treatments": r.treatments,
                                            "visit_from": str(r.visit_from) if r.visit_from else None,
                                            "visit_to": str(r.visit_to) if r.visit_to else None} for r in rows])
        report.findings.append(RestrictionFinding(status, kind, text, [source(c) for c in ev], conditions,
                                                 facts, list(codes), [r.rule_id for r in rows],
                                                 [source(c) for c in exceptions],
                                                 "needs_info" if exceptions else "not_checked"))

    for c in calc.counters:
        if c.count_limit is None or not v.visit_date or not c.period_start or not c.period_end:
            continue
        if not c.period_start <= v.visit_date <= c.period_end:
            continue
        param = "part_annual_count" if c.body_part else "annual_count"
        rows = [r for r in used if r.counter_group == c.counter_group and r.period == c.period
                and r.param in (param, "annual_visit_limit") and r.value == c.count_limit]
        ev = [ch for ch in chunks if any(row_at(ch, r) for r in rows)]
        if not ev:
            continue
        items = v.all_items()
        if c.body_part:
            if any(it.body_parts is None for it in items):
                continue
            increment = int(any(c.body_part in it.body_parts for it in items))
        else:
            increment = 1 if c.period == "fiscal_year" else len(items)
        if not increment or c.used_count + increment <= c.count_limit:
            continue
        label = BODY_PART_LABELS[c.body_part].split(" (")[0] if c.body_part else "전체"
        status = "needs_info" if c.period == "fiscal_year" or c.assumed_paid_count or ui.history is None else "confirmed"
        text = (f"입력한 이력에서 {label} 이번 치료를 포함한 횟수는 {c.used_count + increment}회로, "
                f"해당 기간의 {c.count_limit}회 기준을 초과해요.")
        if status == "needs_info":
            text += " 적용 구분·예외 또는 이력의 보상 여부 확인이 필요해요. 기준 미충족으로 확정하지 않았어요."
        add(status, "policy_limit" if c.period == "policy_year" else "public_limit", text, ev,
            dict(used_count=c.used_count, current_count=increment, total_count=c.used_count + increment,
                 count_limit=c.count_limit, body_part=c.body_part, period=c.period,
                 period_start=str(c.period_start), period_end=str(c.period_end),
                 assumed_paid_count=c.assumed_paid_count), rows, calc.warnings)

    # 계산기의 약관 제외는 공개 기준 초과와 별도 상태로 보존한다.
    policy_excluded = calc.amount_status == "not_covered" and calc.reason != "NC_PERSONAL_NONBENEFIT"
    if policy_excluded:
        ev = [ch for ch in chunks if ch.layer == "policy" and any(_at(ch, e) for e in calc.evidence)]
        add("excluded", "policy_exclusion", "계산 결과에서 이 약관의 보상 제외 또는 한도 소진이 확인됐어요.",
            ev, {"reason": calc.reason, "disease": v.disease},
            [r for r in used if any(row_at(ch, r) for ch in ev)], [calc.reason] if calc.reason else [])

    if "ASK_IMPROVEMENT" in calc.ask_back:
        rows = [r for r in used if r.param == "review_block_count"]
        ev = [ch for ch in chunks if any(row_at(ch, r) for r in rows)]
        text = "증상 개선 확인이 필요한 회차예요. 확인 여부가 입력되지 않아 기준 미충족으로 판단하지 않았어요."
        # 규칙 원문과, 계산이 확인된 경우로 금액을 냈다는 점을 밝힌다(10/29 Q08·Q22: '확인이 없으면 보상 안 됨'이 빠졌다)
        quoted = next((r for r in rows if r.evidence.quote and any(row_at(ch, r) for ch in ev)), None)
        if quoted is not None and calc.amount_status == "computed":
            text += (f" 약관은 '{quoted.evidence.quote}'라고 정해요. 위 예상 금액은 증상 개선이 확인된 경우의 금액이고, "
                     f"확인되지 않으면 이번 회차는 약관상 보상되지 않아요.")
        add("needs_info", "improvement", text,
            ev, {"ask_back": "ASK_IMPROVEMENT", "improvement_confirmed": None}, rows, ["POLICY_REVIEW_10"])

    # 계산기가 감지한 같은 회차 다수 부위 제한. '적용' 경고만으로는 확정하지 않는다.
    parts = {p for it in v.all_items() for p in it.body_parts or []}
    if len(parts) > 1:
        rows = [r for r in used if r.param == "same_session_one_part" and r.value]
        ev = [ch for ch in chunks if any(row_at(ch, r) for r in rows)]
        if "FSS_ESWT_SAME_SESSION" in calc.warnings:
            text = "이번 회차에 여러 부위가 입력됐어요. 공식 기준은 같은 회차에 한 부위 의료비만 인정해요."
            # 부위별 횟수 규칙의 원문이 근거 조각에 있으면 함께 밝힌다. 어느 부위로 인정하는지는 원문에 없어 단정하지 않는다(10/29 Q11)
            part = next((r for r in used if r.param == "part_annual_count" and r.evidence.quote
                         and any(row_at(ch, r) for ch in chunks)), None)
            if part is not None and ev:  # 같은 회차 규칙 자체의 원문이 없으면 부위 원문만으로 판정을 만들지 않는다
                text += (f" 부위별 횟수는 원문의 '{part.evidence.quote}' 기준이라 부위마다 따로 세요. 원문은 1개 부위 의료비만 "
                         f"인정한다고만 적고 있어, 어느 부위의 의료비로 인정할지는 이 서비스가 확인할 수 없어요.")
                rows = rows + [part]
                ev = ev + [ch for ch in chunks if row_at(ch, part)]
            add("confirmed", "public_session_limit", text,
                ev, {"body_parts": sorted(parts), "session": str(v.visit_date)}, rows, ["FSS_ESWT_SAME_SESSION"])

    if "FSS_ESWT_WEEKLY" in calc.warnings and v.visit_date and ui.history is not None:
        for row in (r for r in used if r.param == "weekly_count"):
            ev = [ch for ch in chunks if ch.doc_id == row.evidence.doc_id and pages_overlap(ch, row.evidence)
                  and re.search(r"주\s*" + re.escape(str(row.value)) + r"\s*회", ch.text)]
            count = sum(h.treatment == v.treatment and h.date < v.visit_date
                        and (row.visit_from is None or h.date >= row.visit_from)
                        and h.date.isocalendar()[:2] == v.visit_date.isocalendar()[:2] for h in ui.history) + 1
            if count > row.value:
                add("confirmed", "public_weekly_limit", f"계산에서 이번 주 치료가 {count}회로 확인되어 원문의 주 {row.value}회 기준을 초과해요. 주 구분은 기존 계산의 월요일~일요일 가정을 사용했어요.",
                    ev, {"weekly_count": count, "weekly_limit": row.value,
                         "week_definition": "기존 계산의 ISO 주 가정"}, [row], ["FSS_ESWT_WEEKLY"])

    if calc.reason == "NC_PERSONAL_NONBENEFIT":
        ev = [ch for ch in chunks if ch.layer == "notice" and "개인적 필요" in ch.text
              and "실손보험" in ch.text]
        add("needs_info", "treatment_purpose", "현재 계산은 정부 안내에 따른 비급여 분류를 적용했어요. 약관 자체의 면책과는 구분해요. 치료 목적과 청구 구분은 병원에서 확인해야 해요.",
            ev, {"billing_category": v.billing_category, "disease": v.disease,
                 "reason": calc.reason}, codes=[calc.reason])

    # 규칙표 밖의 조건: 좁고 명시적인 달력 월 한도 문법만 결정적으로 비교한다.
    # 복합 조건·예외·인용된 타인 주장은 추론하지 않고 확인 필요로 남긴다.
    monthly = re.compile(r"(?P<name>[가-힣A-Za-z· ]+?)(?:는|은)\s*매월\s*(?P<n>\d+)회\s*이내(?:에서|로)?(?:만)?\s*(?:보상|시행|인정)")
    for ch in chunks:
        if ch.layer == "fss_case" or _BACKGROUND.search(ch.article or "") or re.search(r"(?:보험회사|금융소비자|신청인)\s*주장", ch.text):
            continue
        for m in monthly.finditer(ch.text):
            treatment = v.treatment
            label = TREATMENT_LABELS.get(treatment, "").split(" (")[0]
            if not label or _norm(m["name"]) != _norm(label):
                continue
            limit = int(m["n"])
            simple = re.fullmatch(monthly.pattern + r"(?:합니다|한다|해요|됩니다|된다)[.!]?\s*", ch.text.strip())
            sufficient = (simple is not None and v.visit_date is not None and ui.history is not None
                          and all(it.treatment == treatment for it in v.all_items())
                          and (ch.effective_from is None or ch.effective_from <= v.visit_date.replace(day=1))
                          and not any(h.treatment == treatment and h.date == v.visit_date for h in ui.history)
                          and not re.search(r"경우|부위|질환|예외|다만|특약|중증|입원", ch.text + (ch.article or "")))
            n = None if not sufficient else sum(h.treatment == treatment and
                  h.date.year == v.visit_date.year and h.date.month == v.visit_date.month and
                  h.date < v.visit_date for h in ui.history) + len(v.all_items())
            if n is not None and n <= limit:
                continue
            add("confirmed" if n is not None else "needs_info", "document_monthly_limit",
                f"원문의 매월 {limit}회 기준" + (f"을 입력 이력의 이번 치료 포함 {n}회가 초과해요." if n is not None
                else "과 비교하려면 적용 조건·치료 이력을 확인해야 해요."), [ch],
                {"treatment": treatment, "monthly_count": n, "count_limit": limit})

    # 의학적 조건은 존재를 안내할 수 있지만 미입력 검사/진단을 '없음'으로 바꾸지 않는다.
    # 약관상 보상 제외가 확정됐으면 공개 기준의 임상 조건은 그 결론을 바꾸지 못해 묻지 않는다(10/28 Q14).
    # 정부 안내의 개인적 필요 분류(실손 미적용)도 같다. 치료 목적은 treatment_purpose 질문이 묻는다(10/29 Q15·Q23).
    personal_need = calc.reason == "NC_PERSONAL_NONBENEFIT"
    for ch in chunks:
        if ch.layer == "fss_case" or _BACKGROUND.search(ch.article or ""):
            continue
        if (policy_excluded or personal_need) and ch.layer != "policy":
            continue
        if ch.layer != "policy" and re.search(r"객관적.*검사|치료대상\(적응증\)|치료 금지대상\(금기증\)", ch.text):
            add("needs_info", "clinical_condition", "공식 문서의 의학적 적용 조건은 아래 원문과 같아요. 현재 입력만으로 충족 여부를 확정하지 않았어요.",
                [ch], {"disease": v.disease, "body_parts": v.body_parts,
                       "clinical_assessment": "not_available"})
        # 계산이 이미 보상 안 됨(not_covered)으로 정했으면 '지급 제외를 확정하지 않았어요'는 그 결론과 모순된다
        # (10/28 Q15·Q23: '실손이 적용되지 않아요' 바로 아래에 붙음). 다른 계산 상태에서는 그대로 묻는다.
        elif (calc.amount_status != "not_covered"
              and not _DEFINITION.search(ch.article or "")
              and any(_norm(TREATMENT_LABELS.get(it.treatment, "").split(" (")[0]) in _norm(sentence)
                  for it in v.all_items() if it.treatment
                  for sentence in re.split(r"[.!?\n]", ch.text)
                  if _PAYMENT_LIMIT.search(sentence))
              and not any(ch.chunk_id == e.chunk_id for f in report.findings for e in f.evidence)
              and not any(row_at(ch, r) for r in used)):
            add("needs_info", "document_condition", "검색한 제한 조건의 적용 여부는 추가 확인이 필요해요. 원문만으로 지급 제외를 확정하지 않았어요.",
                [ch], {"treatment": v.treatment, "disease": v.disease})
    statuses = {f.status for f in report.findings}
    report.status = next((s for s in ("excluded", "confirmed", "needs_info") if s in statuses), "not_found")
    report.disclaimer = DISCLAIMER if statuses else NOT_FOUND
    return report
