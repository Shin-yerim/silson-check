"""규칙·계산 (CONTRACT.md 3장 3단계). 금액은 이 모듈과 rules/rule_table.csv에서만 나온다.

흐름에서의 자리: 판 고르기(VersionPick) → build_calc_input()이 CalcInput을 만듦 → **calculate()** → 검색·답변이 CalcResult를 답변 ①층에 옮김.
calculate() 안의 순서(위에서 결과가 정해지면 바로 돌려준다):
  1. 입력 조건: 입원 → OOS_INPATIENT, 판·세대 모름 → ASK_CERTIFICATE(+ 판과 무관한 입원/통원·치료·진료일·이력 되묻기),
     입원/통원 모름 → ASK_VISIT_TYPE, 치료 모름 → ASK_TREATMENT
  2. 같은 날 치료·영수증 칸·면책 여부가 다른 항목 → 항목 묶음마다 1~8을 따로 계산해 합친다(_combine)
  3. 기준·안내 줄(금감원·복지부·심평원)로 주의 코드 붙이기. 진료일을 몰라 시행일 전후를 못 가르면 ASK_VISIT_DATE
  4. 7/1 이후 도수치료면 영수증 칸으로 결과 확정(CONTRACT 4.8 표). 급여 칸 MRI는 급여 통원(NCALC_BENEFIT_OUTPATIENT)
  5. 담보 고르기(영수증 칸·중증·원인 모르면 ASK) → 약관 면책(단순 피로)이면 NC_POLICY_EXCLUSION, 약관 제외 항목이면 NC_GEN5_NONSEVERE_EXCLUDED → 가입 확인(ASK_COVERAGES / NC_NO_COVERAGE)
  6. 그 담보의 약관 줄 모으기(공제 줄이 없으면 NCALC_OUT_OF_CALC_RANGE, 통원 가입금액 빈칸이면 ASK_SUM_INSURED)
  7. 이전 치료 이력 세기(rules/counters.py): 3대비급여 이력 모름 → ASK_HISTORY, 연간 한도 소진 → NC_ANNUAL_LIMIT_REACHED,
     11회째부터 ASK_IMPROVEMENT, 금감원 연 12회·부위당 6회·주 1회 주의. 그다음 비용이 비면 ASK_COST
  8. 공제(일반 통원은 같은 날 비용을 합쳐 한 번, 3대비급여·5세대 비중증 MRI는 치료마다) → 통원 1회·1일 한도 → 연간 금액 한도 → CalcResult

숫자(공제액·비율·한도·시행일)는 코드에 쓰지 않고 규칙표에서 읽는다. 아직 다루지 않는 범위는 조용히 틀리지 않도록 CalcNotSupported를 낸다.
아직 안 한 것: 같은 날 다른 치료 중 일부만 계산 범위 밖인 경우(그때는 CalcNotSupported), 단순 피로 밖의 약관 면책, 급여 통원 금액(급여 칸 MRI·7/1 이후 급여 도수는 금액 없이 안내만).
"""

import sys
from pathlib import Path

# 저장소 맨 위를 import 경로에 넣어, 어디서 실행해도 schemas.py를 찾게 한다.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import CalcInput, CalcResult, CounterStatus, Evidence, RuleRow, ratio_amount  # noqa: E402
from rules.counters import count_fss_eswt, count_managed_dosu, count_policy  # noqa: E402


class CalcNotSupported(NotImplementedError):
    """아직 계산하지 않는 범위(같은 날 치료·영수증 칸이 다른 항목 합치기, 여러 항목 중간에 연간 횟수 한도를 넘는 진료 등).
    흐름은 이것을 잡아 '아직 계산하지 않는 경우' 안내로 바꾼다. 입력이 비어 있는 경우에는 쓰지 않는다(그때는 needs_input + ASK_*)."""


class RuleTableError(ValueError):
    """규칙표가 모호하거나 잘못됨(예: 같은 규칙 종류가 두 줄 맞음). 줄 순서로 결과가 바뀌지 않게 계산을 멈춘다."""


# 3대비급여 담보와 거기에 드는 치료(약관 용어 정의). 이 치료는 일반 비급여 통원이 아니라 3대비급여로 계산한다.
THREE_NONBENEFIT = {
    4: ("three_nonbenefit", {"manual_therapy", "eswt", "prolotherapy", "injection", "mri"}),
    5: ("severe_three_nonbenefit", {"manual_therapy", "prolotherapy", "msk_physio_other", "eswt", "injection", "mri"}),
}

# 5세대 비중증에서 특약2(비급여 통원)가 아니라 따로 가입하는 담보로 가는 치료. 특약2 p.96 '비급여 자기공명영상진단은 제외'.
GEN5_NONSEVERE_SEPARATE = {"mri": "nonsevere_mri"}

# 치료행위(진단행위)마다 공제하고 연간 금액 한도를 이력으로 세는 담보. 같은 날 비용을 합쳐 한 번 공제하는 일반 비급여 통원과 다르다.
# 3대비급여(4세대 p.80 ④ 1호, 5세대 p.86)와 5세대 비중증 MRI(특약2 제3조 (3) ③ p.99, 통원 1일당 한도 대신 연 보장한도 p.104 제5조 ③).
PER_ACT_COVERAGES = {c for c, _ in THREE_NONBENEFIT.values()} | set(GEN5_NONSEVERE_SEPARATE.values())

# 기준(금감원)·안내(복지부) 규칙 묶음 → 이번 진료에 그 기준이 걸릴 때 붙이는 주의 코드
STANDARD_WARNINGS = {"FSS_ESWT": "FSS_ESWT_APPLIES"}

# 관리급여 도수치료 묶음(복지부). 이 줄들이 걸리는 진료일(7/1 이후, 시행일은 규칙표 visit_from)이면 영수증 칸으로 나눈다(CONTRACT 4.8 표).
MANAGED_DOSU_GROUP = "MOHW_DOSU"
# 그 묶음에서 개인적 필요 도수치료의 실손 미적용 줄(복지부 Q&A Q7)의 규칙 종류. 비급여 칸 결과의 근거다.
MANAGED_PERSONAL_PARAM = "excluded"

# 관리급여 본인부담금을 실손에서 급여로 보상한다는 줄(금융위 5세대 Q&A 6번). 규칙표 doc_ids에 적은 판(5세대)에만 걸린다.
MANAGED_BENEFIT_PARAM = "covered_as_benefit"

# 급여기준 줄(규칙 종류 benefit_criteria)의 근거 문서 → (주의 코드, 그 고시가 다루는 부위). 금액은 바꾸지 않고 ②층 주의만 붙인다.
# 규칙표에 부위 칸이 없어 부위를 여기에 둔다. 심평원 척추 MRI 고시는 척추만 다뤄, 무릎 MRI에 붙으면 엉뚱한 근거가 된다(10/28).
CRITERIA_PARAM = "benefit_criteria"
CRITERIA_WARNINGS = {"HIRA_MRI_SPINE_2401": ("HIRA_SPINE_MRI_CRITERIA", "spine")}

# 영수증 급여 칸이면 멈추지 않고 급여 통원(NCALC_BENEFIT_OUTPATIENT)으로 돌려주는 치료. 금액은 계산하지 않지만 보상 대상이라
# 안내로 답하고, 그래야 답변이 검색까지 가서 ②층에 급여기준 고시가 붙는다(10/28 팀 결정). 다른 급여 치료는 아직 CalcNotSupported.
BENEFIT_OUTPATIENT_TREATMENTS = {"mri"}

# (세대, 중증 여부, 원인) → 비급여 통원 담보. 5세대 비중증은 특약2. 정답 문항을 하나씩 통과시키며 칸을 늘린다.
NONBENEFIT_COVERAGE = {
    (4, None, "disease"): "disease_nonbenefit",
    (5, "non_severe", "disease"): "nonsevere_disease_nonbenefit",
    (5, "non_severe", "injury"): "nonsevere_injury_nonbenefit",
}

# 약관 제외 줄의 규칙 종류. 관리급여 도수 묶음의 Q7 줄(MANAGED_PERSONAL_PARAM)도 같은 이름이지만 기준·안내 줄이라 여기 오지 않는다.
EXCLUDED_PARAM = "excluded"

# 규칙표의 제외 줄(param=excluded)이 걸릴 때 담보별 사유 코드. 여기에 없는 담보의 제외 줄은 사유를 정한 뒤 계산한다.
EXCLUSION_REASONS = {
    "nonsevere_injury_nonbenefit": "NC_GEN5_NONSEVERE_EXCLUDED",
    "nonsevere_disease_nonbenefit": "NC_GEN5_NONSEVERE_EXCLUDED",
}

# 약관 면책 질병 코드와 그 규칙 종류(규칙표 *_EXCL_FATIGUE 줄에 담보별 근거 쪽이 있다).
FATIGUE_DISEASES = {"simple_fatigue"}
FATIGUE_PARAM = "excluded_simple_fatigue"

# 보상하지 않는다고 판정할 때만 근거가 되는 약관 줄의 규칙 종류. 되묻기 결과의 담보 근거에서는 뺀다.
EXCLUSION_PARAMS = {EXCLUDED_PARAM, FATIGUE_PARAM}

# 공제 규칙 종류: 'N만원(고정)과 보장대상의료비의 M%(비율) 중 큰 금액'. 둘 다 있어야 계산한다.
DEDUCTIBLE_PARAMS = ("deductible_fixed_krw", "deductible_ratio")

# 통원 한도 규칙 종류. 값이 SUM_INSURED면 증권 담보의 통원 가입금액(outpatient_cap_krw)을 쓴다.
CAP_PARAMS = ("cap_per_day_krw", "cap_per_visit_krw")


def _version_free_asks(ci: CalcInput, rules: list[RuleRow]) -> list[str]:
    """판을 몰라도 정할 수 있는 되묻기. 증권이 없을 때 ASK_CERTIFICATE와 함께 돌려준다(정답 Q25, 되묻기 모으기 10/23 결정).
    판에 따라 필요 없을 수도 있는 영수증 칸·비용 등은 증권을 받은 뒤 뒤 단계가 묻는다.
    - 진료일: 시행일이 있는 줄(7/1 관리급여 도수·금감원 체외충격파)이 걸리는 치료면
    - 이력: 어느 지원 판에서든 3대비급여로 횟수를 세는 치료면(관리급여 도수·금감원 체외충격파도 여기 든다).
      일반 통원은 이력을 몰라도 계산한다(10장 19번)."""
    v = ci.visit
    treatments = {it.treatment for it in v.all_items()}
    asks = (["ASK_VISIT_TYPE"] if v.visit_type is None else []) + (["ASK_TREATMENT"] if None in treatments else [])
    known = treatments - {None}
    if v.visit_date is None and any((r.visit_from or r.visit_to) and _applies(r, t, None) for r in rules for t in known):
        asks.append("ASK_VISIT_DATE")
    if ci.history is None and known & set().union(*(t for _, t in THREE_NONBENEFIT.values())):
        asks.append("ASK_HISTORY")
    return asks


def _pick_coverage(ci: CalcInput) -> tuple[str | None, list[str]]:
    """이번 진료가 어느 담보로 보상되는지 고른다. 정할 수 없으면 (None, 되물을 코드)."""
    v = ci.visit
    if v.billing_category is None:
        return None, ["ASK_BILLING_CATEGORY"]
    if ci.generation == 5 and v.severity is None:
        # 산정특례(중증) 여부는 질환으로도 가늠할 수 있어 질환을 함께 묻는다(정답 Q26).
        return None, ["ASK_SEVERITY"] + (["ASK_DISEASE"] if v.disease is None else [])
    if ci.generation in THREE_NONBENEFIT and v.billing_category == "nonbenefit":
        coverage, treatments = THREE_NONBENEFIT[ci.generation]
        # 5세대 3대비급여는 특약1(산정특례 중증)에만 있다(규칙표 G5_S3NB_REQUIRES_SEVERE). 비중증이면 특약2 제외 항목이다.
        if v.treatment in treatments and (ci.generation != 5 or v.severity == "severe"):
            return coverage, []
        if ci.generation == 5 and v.severity == "non_severe" and v.treatment in GEN5_NONSEVERE_SEPARATE:
            return GEN5_NONSEVERE_SEPARATE[v.treatment], []
    if v.billing_category == "nonbenefit" and v.cause is None:
        return None, ["ASK_CAUSE"]
    # 4세대에는 중증 구분이 없다.
    key = (ci.generation, v.severity if ci.generation == 5 else None, v.cause)
    if v.billing_category != "nonbenefit" or key not in NONBENEFIT_COVERAGE:
        raise CalcNotSupported(f"아직 계산하지 않는 경우예요: 세대·중증·원인 {key}, 영수증 칸 {v.billing_category}")
    return NONBENEFIT_COVERAGE[key], []


def _applies(r: RuleRow, treatment: str | None, visit_date) -> bool:
    """규칙 줄이 이 치료·진료일에 걸리는지. 빈 treatments(*)는 모든 치료, visit_from·visit_to는 시행 기간."""
    if r.treatments and treatment not in r.treatments:
        return False
    if visit_date and ((r.visit_from and visit_date < r.visit_from) or (r.visit_to and visit_date > r.visit_to)):
        return False
    return True


def _rows_for(rules: list[RuleRow], ci: CalcInput, coverage: str) -> dict[str, RuleRow]:
    """규칙표에서 이 판·담보·치료·진료일에 맞는 약관 줄만 골라 param(규칙 종류)별로 모은다. 예: {'deductible_fixed_krw': 줄, ...}
    같은 규칙 종류가 두 줄 맞으면 어느 줄을 쓸지 정할 수 없으므로 RuleTableError."""
    v = ci.visit
    out: dict[str, RuleRow] = {}
    for r in rules:
        if ci.doc_id in r.doc_ids and r.coverage == coverage and _applies(r, v.treatment, v.visit_date):
            if r.param in out:
                raise RuleTableError(f"규칙표에서 {r.param}이 두 줄 맞아요: {out[r.param].rule_id}, {r.rule_id}")
            out[r.param] = r
    return out


def _criteria(r: RuleRow) -> tuple[str, str]:
    """급여기준 줄의 (주의 코드, 부위). 정하지 않은 문서면 조용히 넘기지 않고 규칙표 오류로 멈춘다."""
    if r.evidence.doc_id not in CRITERIA_WARNINGS:
        raise RuleTableError(f"{r.rule_id}: 급여기준 줄의 주의 코드·부위가 정해지지 않았어요(rules/calc.py CRITERIA_WARNINGS)")
    return CRITERIA_WARNINGS[r.evidence.doc_id]


def _standard_rows(rules: list[RuleRow], ci: CalcInput) -> list[RuleRow]:
    """진료일·치료로 걸리는 기준·안내 줄(금감원 체외충격파 기준, 복지부 관리급여 도수치료 등).
    - doc_ids에 약관 판을 적은 줄은 그 판에만 건다(금융위 5세대 Q&A는 5세대 설명 자료라 4세대에는 걸지 않음).
    - 급여 보상 줄은 영수증 급여 칸일 때만 건다. 비급여 0원 결과의 근거에 붙으면 보상된다고 읽힐 수 있다.
    - 급여기준 줄은 그 고시가 다루는 부위일 때만 건다(척추 MRI 고시는 척추). 부위를 모르면 걸지 않고 되묻지도 않는다.
    - 관리급여 도수 묶음에서 개인적 필요 줄(복지부 Q&A Q7)은 급여 칸이 아닐 때만, 나머지(횟수·본인부담률)는 비급여 칸이 아닐 때만
      건다. 비급여 도수 결과의 근거에 급여 횟수 줄(Q9–Q11)이 붙었다(10/29 PR #50 규칙 담당께, 정답 Q15·Q23)."""
    v = ci.visit
    versions = {d for r in rules if r.layer == "policy" for d in r.doc_ids}
    parts = {p for it in v.all_items() for p in it.body_parts or []}
    return [r for r in rules if r.layer != "policy" and _applies(r, v.treatment, v.visit_date)
            and (ci.doc_id in r.doc_ids or not versions & set(r.doc_ids))
            and (r.param != MANAGED_BENEFIT_PARAM or v.billing_category == "benefit")
            and (r.param != CRITERIA_PARAM or _criteria(r)[1] in parts)
            and (r.counter_group != MANAGED_DOSU_GROUP
                 or v.billing_category != ("benefit" if r.param == MANAGED_PERSONAL_PARAM else "nonbenefit"))]


def _coverage_item(ci: CalcInput, coverage: str):
    return next((c for c in ci.coverages or [] if c.code == coverage), None)


def _evidence(used: list[RuleRow], doc_id: str | None) -> list[Evidence]:
    """쓴 규칙 줄의 근거.
    - 여러 판을 묶은 약관 줄은 고른 판의 문서로 적는다. 묶은 줄은 모든 판에서 쪽이 같다는 전제다(10/23 리뷰 결정 19).
    - (문서, 쪽, 인용문)이 같으면 한 번만 적고, 같은 쪽에 인용 있는 근거가 있으면 인용 없는 것은 뺀다(리뷰 결정 5)."""
    out = []
    for r in used:
        e = r.evidence
        if r.layer == "policy" and doc_id in r.doc_ids and e.doc_id in r.doc_ids and e.doc_id != doc_id:
            e = e.model_copy(update={"doc_id": doc_id})
        out.append(e)
    return _dedupe_evidence(out)


def _dedupe_evidence(evidence: list[Evidence]) -> list[Evidence]:
    """(문서, 쪽, 인용문)이 같으면 한 번만 적고, 같은 쪽에 인용 있는 근거가 있으면 인용 없는 것은 뺀다(리뷰 결정 5).
    진료 한 건의 결과(_evidence)와 여러 묶음을 합친 결과(_combine)가 같은 규칙을 쓴다."""
    quoted = {(e.doc_id, e.page_pdf) for e in evidence if e.quote}
    seen, kept = set(), []
    for e in evidence:
        key = (e.doc_id, e.page_pdf, e.quote)
        if key in seen or (e.quote is None and (e.doc_id, e.page_pdf) in quoted):
            continue
        seen.add(key)
        kept.append(e)
    return kept


def _result(ci: CalcInput, used: list[RuleRow], **fields) -> CalcResult:
    """진료 한 건의 CalcResult를 만드는 한 곳. 쓴 규칙 줄에서 근거와 rule_ids를 채우고, 되묻기·주의 코드의 중복을 지운다.
    규칙 줄을 쓰기 전에 끝나는 결과는 used=[]로 부른다. 여러 묶음을 합치는 _combine만 합친 근거로 직접 만든다."""
    for k in ("ask_back", "warnings"):
        if k in fields:
            fields[k] = list(dict.fromkeys(fields[k]))
    return CalcResult(evidence=_evidence(used, ci.doc_id), rule_ids=[r.rule_id for r in used], **fields)


def _managed_dosu(ci: CalcInput, standards: list[RuleRow], warnings: list[str]) -> CalcResult | None:
    """7/1 이후 도수치료면 영수증 칸으로 결과를 정한다. 관리급여 기간이 아니면 None(약관 계산으로 넘어감)."""
    managed = [r for r in standards if r.counter_group == MANAGED_DOSU_GROUP]
    if not managed:
        return None
    v = ci.visit
    if v.billing_category == "nonbenefit":
        if ci.generation == 5 and v.severity is None:
            return _result(ci, standards, amount_status="needs_input", warnings=warnings,
                           ask_back=["ASK_SEVERITY"] + (["ASK_DISEASE"] if v.disease is None else []))
        if (ci.generation == 5 and v.severity != "severe") or v.disease in FATIGUE_DISEASES:
            # 약관 사유(①층: 5세대 비중증 특약2 제외, 단순 피로 면책)가 먼저라 약관 계산으로 넘기고,
            # 정부 안내는 주의로만 붙인다(4.8 표, 정답 Q14).
            warnings.append("DOSU_PERSONAL_NONBENEFIT")
            return None
        return _result(ci, standards, amount_status="not_covered", reason="NC_PERSONAL_NONBENEFIT",
                       warnings=warnings + ["DOSU_PERSONAL_NONBENEFIT"])
    if v.billing_category == "benefit":
        # 이 판에 급여 보상 줄이 있으면(5세대) 급여 통원으로 안내하고, 없으면(4세대) 약관에 관리급여의 실손 처리 문장이 없어
        # 보험사 확인을 안내한다. 어느 쪽이든 금액은 내지 않는다(CONTRACT 10장 4번).
        if any(r.param == MANAGED_BENEFIT_PARAM and r.value for r in standards):
            return _result(ci, standards, amount_status="not_calculated", reason="NCALC_BENEFIT_OUTPATIENT",
                           warnings=warnings + ["DOSU_MANAGED_BENEFIT", "DOSU_MANAGED_LIMIT"])
        return _result(ci, standards, amount_status="not_calculated", reason="NCALC_MANAGED_UNCONFIRMED",
                       warnings=warnings + ["MANAGED_UNCONFIRMED", "DOSU_MANAGED_LIMIT"])
    # 영수증 칸을 모르면 급여·비급여 어느 쪽인지 짐작하지 않고 되묻는다. 급여 이력이 복지부 연간 횟수 이상이면
    # 급여라도 병원이 청구할 수 없는 회차라 주의를 함께 붙인다(4.8 표 '7/1 이후 · 모름', 정답 Q24). 센 횟수는 ②층 현황으로 낸다.
    counter = count_managed_dosu(standards, ci, MANAGED_DOSU_GROUP)
    if counter and counter.used_count >= counter.count_limit:
        warnings = warnings + ["DOSU_MANAGED_LIMIT"]
    return _result(ci, standards, amount_status="needs_input", ask_back=["ASK_BILLING_CATEGORY"], warnings=warnings,
                   counters=[counter] if counter else [])


def _item_key(it) -> tuple:
    """같은 묶음으로 계산해도 되는 항목인지 가르는 키(치료·영수증 칸·면책 여부). 부위만 다른 항목은 한 묶음이다(정답 Q11)."""
    return (it.treatment, it.billing_category, it.disease in FATIGUE_DISEASES)


def _split_items(ci: CalcInput) -> list[CalcInput]:
    """같은 날 서로 다른 치료가 섞인 진료를 묶음별 CalcInput으로 나눈다. 진료일·원인·중증 등 나머지 칸은 그대로 쓴다.
    묶음 순서는 처음 나온 순서."""
    groups: dict[tuple, list] = {}
    for it in ci.visit.all_items():
        groups.setdefault(_item_key(it), []).append(it)
    out = []
    for its in groups.values():
        first, rest = its[0], its[1:]
        visit = ci.visit.model_copy(update={
            "treatment": first.treatment, "body_parts": first.body_parts, "disease": first.disease,
            "disease_text": first.disease_text, "cost_krw": first.cost_krw, "billing_category": first.billing_category,
            "items": list(rest)})
        out.append(ci.model_copy(update={"visit": visit}))
    return out


def _first_block(rules: list[RuleRow], doc_id: str, counter_group: str) -> int | None:
    return next((r.value for r in rules if doc_id in r.doc_ids and r.counter_group == counter_group
                 and r.param == "first_block_count"), None)


def _combine(ci: CalcInput, parts: list[tuple[CalcInput, CalcResult]], rules: list[RuleRow]) -> CalcResult:
    """묶음별 결과를 하나로 합친다.

    - 하나라도 되물을 것이 있으면 needs_input(묶음들의 되묻기를 모두).
    - 모두 계산됨·보상 안 됨이면: 하나라도 계산됐으면 computed(금액 합, 보상 안 되는 묶음은 0원), 모두 보상 안 되면 not_covered.
    - 계산하지 않는 범위(not_calculated 등)가 섞이면 일부만 계산된 금액을 보이지 않도록 CalcNotSupported.
    - 같은 약관 연간 묶음(예: 4세대 도수·체외충격파·증식치료 합산 50회·350만 원)을 여러 묶음이 함께 쓰면, 묶음마다 센 횟수·금액을
      합쳐 다시 본다. 합친 회차가 연간 횟수를 넘거나 금액이 남은 한도를 넘으면 CalcNotSupported, 합친 회차가 10회를 넘으면 개선 확인."""
    # 일반 비급여 통원(3대비급여가 아닌 담보)은 같은 날 비용을 합쳐 공제·통원 한도를 한 번만 적용한다(4세대 '통원 1회당
    # (외래 및 처방·조제비 합산)' p.77–78, 5세대 비중증 '통원 1일당' p.96–97). 같은 담보로 계산된 묶음은 다시 합쳐 한 번 계산한다.
    # 담보·공제·한도 줄은 그 담보에서 치료와 무관하므로 합친 항목의 치료 칸은 첫 묶음 치료로 맞춘다(주의 코드는 묶음별 결과에서 가져옴).
    by_cov: dict[str, list[int]] = {}
    for i, (_, r) in enumerate(parts):
        if r.amount_status == "computed" and r.coverage and r.coverage not in PER_ACT_COVERAGES:
            by_cov.setdefault(r.coverage, []).append(i)
    original = [r for _, r in parts]
    for idx in (ix for ix in by_cov.values() if len(ix) > 1):
        subs = [parts[i][0] for i in idx]
        t0 = subs[0].visit.treatment
        its = [it.model_copy(update={"treatment": t0}) for s in subs for it in s.visit.all_items()]
        first, rest = its[0], its[1:]
        merged = subs[0].model_copy(update={"visit": subs[0].visit.model_copy(update={
            "cost_krw": first.cost_krw, "body_parts": first.body_parts, "items": rest})})
        parts[idx[0]] = (merged, _calculate_one(merged, rules))
        for i in idx[1:]:
            parts[i] = None
    parts = [p for p in parts if p is not None]
    results = [r for _, r in parts]
    warnings = list(dict.fromkeys(w for r in original + results for w in r.warnings))
    evidence = _dedupe_evidence([e for r in results for e in r.evidence])
    rule_ids = list(dict.fromkeys(i for r in results for i in r.rule_ids))
    counters: list[CounterStatus] = []
    for c in (c for r in results for c in r.counters):
        if not any(o.counter_group == c.counter_group and o.period == c.period for o in counters):
            counters.append(c)
    common = dict(warnings=warnings, evidence=evidence, rule_ids=rule_ids, counters=counters)

    asks = list(dict.fromkeys(a for r in results if r.amount_status == "needs_input" for a in r.ask_back))
    if asks:
        return CalcResult(amount_status="needs_input", ask_back=asks, **common)
    statuses = {r.amount_status for r in results}
    if statuses - {"computed", "not_covered"}:
        raise CalcNotSupported("같은 날 받은 치료 중 일부가 계산하지 않는 범위라 합계를 내지 않아요(치료별로 나눠 확인)")
    if statuses == {"not_covered"}:
        return CalcResult(amount_status="not_covered", reason=results[0].reason, **common)

    # 같은 약관 연간 묶음을 함께 쓴 묶음끼리 다시 센다(묶음별 계산은 서로를 모르고 셌다).
    shared: dict[str, list[tuple[CalcInput, CalcResult, CounterStatus]]] = {}
    for sub, r in parts:
        for c in r.counters:
            if c.period == "policy_year" and r.amount_status == "computed":
                shared.setdefault(c.counter_group, []).append((sub, r, c))
    ask_back = list(dict.fromkeys(a for r in results for a in r.ask_back))
    for group, members in shared.items():
        if len(members) < 2:
            continue
        c0 = members[0][2]
        last = c0.used_count + sum(len(sub.visit.all_items()) for sub, _, _ in members)
        if c0.count_limit is not None and last > c0.count_limit:
            raise CalcNotSupported("같은 날 여러 치료를 합치면 연간 횟수 한도를 넘어요(치료별로 나눠 확인)")
        if c0.amount_limit_krw is not None:
            left = c0.amount_limit_krw - (c0.used_amount_krw or 0)
            if sum(r.amount_krw for _, r, _ in members) > left:
                raise CalcNotSupported("같은 날 여러 치료를 합치면 연간 금액 한도를 넘어요(치료별로 나눠 확인)")
        first = _first_block(rules, ci.doc_id, group)
        if first is not None and last > first and "POLICY_REVIEW_10" not in warnings:
            warnings.append("POLICY_REVIEW_10")
            ask_back = ["ASK_IMPROVEMENT"] + ask_back
    amount = sum(r.amount_krw for r in results if r.amount_status == "computed")
    formula = " + ".join(f"({r.formula})" if r.amount_status == "computed" else "0" for r in results)
    coverages = {r.coverage for r in results}
    return CalcResult(amount_status="computed", amount_krw=amount, formula=formula,
                      deductible_krw=sum(r.deductible_krw or 0 for r in results),
                      coverage=coverages.pop() if len(coverages) == 1 else None,
                      ask_back=list(dict.fromkeys(ask_back)), **common)


def calculate(calc_input: CalcInput, rules: list[RuleRow]) -> CalcResult:
    """CalcInput 한 건의 예상 보험금을 계산한다. rules는 load_rule_table()로 읽은 규칙표 전체.

    같은 날 치료·영수증 칸·면책 여부가 다른 항목이 섞이면, 묶음마다 따로 계산해(각자의 담보·공제·한도) 합친다.

    돌려주는 것: 언제나 CalcResult. 예외는 둘뿐이다.
    - CalcNotSupported: 아직 계산하지 않는 범위. 흐름이 잡아 안내 문장으로 바꾼다.
    - RuleTableError: 규칙표가 모호함. 규칙표를 고쳐야 한다.
    """
    ci, v = calc_input, calc_input.visit
    # 확인 전(draft) 줄이 하나라도 걸린 판은 금액을 내지 않는다(10/27 새 판 자동 등록 약속).
    # 자동 확인에 걸린 판의 줄은 규칙표가 아니라 rules/drafts/에 두므로(rules/draft.py) 보통은 여기까지 오지 않는다.
    # 누가 draft 줄을 규칙표에 직접 넣었을 때 조용히 금액이 나가지 않게 막는다.
    # 걸리는 줄 = 이 판에 적은 줄 + 어느 판에도 묶이지 않은 기준·안내 줄(doc_ids가 근거 문서 자신, 예: 복지부 관리급여).
    if ci.doc_id is not None:
        pending = [r.rule_id for r in rules if r.status == "draft"
                   and (ci.doc_id in r.doc_ids or (r.layer != "policy" and r.evidence.doc_id in r.doc_ids))]
        if pending:
            raise CalcNotSupported(f"{ci.doc_id} 규칙표가 원문 대조 전이라(draft {len(pending)}줄) 금액을 계산하지 않아요")
    items = v.all_items()
    mixed = len({_item_key(it) for it in items}) > 1
    # 묶음으로 나누기 전에 진료 전체에 걸리는 조건(입원·판 모름·통원 모름·치료 모름)은 한 번만 본다.
    if mixed and v.visit_type != "inpatient" and ci.doc_id is not None and ci.generation is not None \
            and v.visit_type is not None and all(it.treatment is not None for it in items):
        parts = [(sub, _calculate_one(sub, rules)) for sub in _split_items(ci)]
        return _combine(ci, parts, rules)
    return _calculate_one(ci, rules)


def _calculate_one(calc_input: CalcInput, rules: list[RuleRow]) -> CalcResult:
    """치료·영수증 칸·면책 여부가 같은 항목들만 있는 진료 한 건을 계산한다(calculate()가 나눠서 부른다)."""
    ci, v = calc_input, calc_input.visit

    # 1. 입력 조건. 입원은 어느 판이든 범위 밖이라 가장 먼저 본다. 판·세대를 모르면 어느 약관 줄도 고를 수 없다.
    items = v.all_items()
    if v.visit_type == "inpatient":
        return _result(ci, [], amount_status="out_of_scope", reason="OOS_INPATIENT")
    if ci.doc_id is None or ci.generation is None:
        return _result(ci, [], amount_status="needs_input", ask_back=["ASK_CERTIFICATE"] + _version_free_asks(ci, rules))
    if v.visit_type is None:
        return _result(ci, [], amount_status="needs_input", ask_back=["ASK_VISIT_TYPE"])
    # 치료를 모르면 담보·7/1 분기·금감원 기준을 하나도 정할 수 없다(일반 통원으로 짐작하지 않는다).
    if any(it.treatment is None for it in items):
        return _result(ci, [], amount_status="needs_input", ask_back=["ASK_TREATMENT"])

    # 2. 같은 날 치료·영수증 칸·면책 여부가 다른 항목은 calculate()가 묶음으로 나눠 이 함수를 부른다.
    #    여기 들어온 항목은 이 셋이 모두 같아 첫 항목으로 판정해도 순서와 무관하다. 부위만 다른 것(정답 Q11)은 그대로 계산한다.
    if len({_item_key(it) for it in items}) > 1:
        raise CalcNotSupported("같은 날 치료·영수증 칸·면책 여부가 다른 항목을 판정·합치는 계산 전이에요(visit.items)")

    # 3. 기준·안내는 금액을 바꾸지 않고 주의 코드(답변 ②층)만 붙인다.
    standards = _standard_rows(rules, ci)
    # 시행일이 있는 기준(7/1 관리급여·금감원 체외충격파)이 걸리는 치료인데 진료일을 모르면, 전후를 짐작하지 않고 되묻는다.
    if v.visit_date is None and any(r.visit_from or r.visit_to for r in standards):
        return _result(ci, [], amount_status="needs_input", ask_back=["ASK_VISIT_DATE"])
    std_warnings = list(dict.fromkeys([STANDARD_WARNINGS[r.counter_group] for r in standards
                                       if r.counter_group in STANDARD_WARNINGS]
                                      + [_criteria(r)[0] for r in standards if r.param == CRITERIA_PARAM and r.value]))
    parts = {p for it in items for p in it.body_parts or []}
    if len(parts) > 1 and any(r.param == "same_session_one_part" and r.value for r in standards):
        std_warnings.append("FSS_ESWT_SAME_SESSION")
    # 금감원 체외충격파 기준은 부위별 횟수와 적응증(질환)으로 판단하므로, 모르면 금액과 함께 되묻는다(정답 Q06·Q19).
    std_asks = []
    if "FSS_ESWT_APPLIES" in std_warnings:
        std_asks += ["ASK_BODY_PART"] if v.body_parts is None else []
        std_asks += ["ASK_DISEASE"] if v.disease is None else []

    # 4. 7/1 이후 도수치료.
    managed = _managed_dosu(ci, standards, std_warnings)
    if managed is not None:
        return managed
    # 영수증 급여 칸 MRI는 급여 통원이다. 금액은 계산하지 않지만 보상 대상이라 멈추지 않는다(CONTRACT 4.8 표).
    # 급여는 기본계약이라 5세대도 중증 여부를 묻지 않는다.
    if v.billing_category == "benefit" and v.treatment in BENEFIT_OUTPATIENT_TREATMENTS:
        return _result(ci, standards, amount_status="not_calculated", reason="NCALC_BENEFIT_OUTPATIENT", warnings=std_warnings)

    # 5. 담보 고르기와 가입 확인.
    coverage, asks = _pick_coverage(ci)
    if asks:
        return _result(ci, standards, amount_status="needs_input", ask_back=asks + std_asks, warnings=std_warnings)
    rows = _rows_for(rules, ci, coverage)
    # 되묻기로 끝나도 담보는 정해졌으니 그 담보의 약관 줄(공제·한도)을 근거로 함께 돌려준다. 금액은 내지 않는다.
    # 근거가 비면 답변의 근거 고르기가 검색 순위만으로 골라 담보 조항이 밀린다(10/29 Q16 무릎 비급여 주사: p.79가 2위).
    # 면책 줄은 면책으로 판정할 때만 근거다(아래 피로·제외 분기).
    terms = [r for p, r in rows.items() if p not in EXCLUSION_PARAMS]

    # 담보를 정한 뒤의 결과는 담보·기준 주의 코드를 늘 함께 싣는다. std_warnings·std_asks는 아래(7번)에서 다시 묶이므로
    # 부르는 시점의 값을 쓴다.
    def ask(codes: list[str], counters: list[CounterStatus] | None = None) -> CalcResult:
        return _result(ci, terms + standards, amount_status="needs_input", coverage=coverage,
                       ask_back=codes + std_asks, warnings=std_warnings, counters=counters or [])

    def deny(used: list[RuleRow], reason: str, counters: list[CounterStatus] | None = None) -> CalcResult:
        return _result(ci, used + standards, amount_status="not_covered", reason=reason, coverage=coverage,
                       warnings=std_warnings, counters=counters or [])

    # 약관 '보상하지 않는 사항' 1호 가목: 단순한 피로·권태로 업무·일상생활에 지장이 없으면 보상하지 않는다(v0.4, 정답 Q17).
    if v.disease in FATIGUE_DISEASES and FATIGUE_PARAM in rows:
        return deny([rows[FATIGUE_PARAM]], "NC_POLICY_EXCLUSION")
    # 약관 제외 항목은 어느 담보로도 보상되지 않으므로 가입 확인보다 먼저 확정한다(5세대 비중증 특약2, p.100–102).
    if EXCLUDED_PARAM in rows:
        if coverage not in EXCLUSION_REASONS:
            raise CalcNotSupported(f"{coverage}의 제외 항목 사유 코드가 정해지지 않았어요")
        return deny([rows[EXCLUDED_PARAM]], EXCLUSION_REASONS[coverage])
    if ci.coverages is None:
        return ask(["ASK_COVERAGES"])
    item = _coverage_item(ci, coverage)
    if item is None:
        return deny([], "NC_NO_COVERAGE")

    # 6. 그 담보의 약관 줄.
    # 공제 줄이 규칙표에 없으면 금액을 짐작하지 않는다. 보장 여부 안내는 답변이 맡는다.
    if not all(p in rows for p in DEDUCTIBLE_PARAMS):
        return _result(ci, standards, amount_status="not_calculated", reason="NCALC_OUT_OF_CALC_RANGE", coverage=coverage,
                       warnings=std_warnings, ask_back=std_asks)
    cap_row = next((rows[p] for p in CAP_PARAMS if p in rows), None)
    if cap_row and cap_row.value == "SUM_INSURED" and item.outpatient_cap_krw is None:
        return ask(["ASK_SUM_INSURED"])

    # 7. 이전 치료 이력 세기(rules/counters.py). 연간 한도를 이미 다 썼으면 비용과 상관없이 보상 안 됨이 먼저다.
    per_act = coverage in PER_ACT_COVERAGES
    three_treatments = THREE_NONBENEFIT[ci.generation][1] if ci.generation in THREE_NONBENEFIT else set()
    policy = count_policy(rows, ci, len(items), per_act, three_treatments)
    cost_ask = ["ASK_COST"] if any(it.cost_krw is None for it in items) else []
    if policy.asks:
        return ask(policy.asks + cost_ask)
    if policy.limit_row is not None:
        return deny([policy.limit_row], "NC_ANNUAL_LIMIT_REACHED", policy.counters)
    if policy.crosses_limit:
        raise CalcNotSupported("이번 진료의 여러 항목 중간에 연간 횟수 한도를 넘는 계산 전이에요")
    fss_counters, fss_warnings = count_fss_eswt(standards, ci, "FSS_ESWT")
    std_warnings = list(dict.fromkeys(std_warnings + fss_warnings))
    counters = policy.counters + fss_counters
    if policy.review_needed:
        # 3대비급여 11회째부터는 금액은 계산하고 증상 개선 확인을 되묻는다(10장 18번, 정답 Q08·Q22).
        std_asks = ["ASK_IMPROVEMENT"] + std_asks
        std_warnings.append("POLICY_REVIEW_10")

    # 계산에 필요한 칸이 비면 짐작하지 않고 되묻는다(AGENTS 6번). 주의 코드는 그대로 함께 돌려준다.
    if cost_ask:
        return ask(cost_ask, counters)

    # 8. 공제: 'N만원과 보장대상의료비의 M% 중 큰 금액'. 원 미만 버림은 ratio_amount가 맡는다(2장 11번).
    # 공제 단위(리뷰 결정 11): 3대비급여·5세대 비중증 MRI는 같은 날이라도 치료행위마다 공제(PER_ACT_COVERAGES).
    # 일반 비급여 통원은 같은 날 외래·처방을 합쳐 한 번 공제('통원 1회당(외래 및 처방·조제비 합산)' 4세대 p.77–78,
    # 5세대 비중증은 '통원 1일당' p.96–97). 규칙표 기간 칸에는 '치료마다'가 없어 여기에 둔다(팀 제안 3: per_treatment).
    fixed, ratio = (rows[p] for p in DEDUCTIBLE_PARAMS)
    groups = [[it] for it in items] if per_act else [items]
    amount = deductible = 0
    parts = []
    for group in groups:
        cost = sum(it.cost_krw for it in group)
        ratio_part = ratio_amount(cost, ratio.value)
        group_deductible = max(fixed.value, ratio_part)
        deductible += group_deductible
        amount += max(cost - group_deductible, 0)
        # 식은 '비용 - max(정액, 비율 금액)' 모양을 지킨다(합산한 묶음은 합계만). 검색 쪽 formula_text()가 이 모양을 읽는다.
        # 공제가 비용보다 커서 0원이 되면 식에도 0원 하한을 드러낸다(이때 formula_text()는 풀어 쓰지 않고 식만 보인다).
        part = f"{cost:,} - max({fixed.value:,}, {ratio_part:,})"
        parts.append(f"max({part}, 0)" if cost < group_deductible else part)
    formula = " + ".join(f"({p})" for p in parts) if len(parts) > 1 else parts[0]
    used = [fixed, ratio] + policy.used_rows + standards
    warnings = list(std_warnings)

    # 한도: 통원 1일당(5세대 비중증) 또는 1회당. 3대비급여·5세대 비중증 MRI에는 이 줄이 없다.
    if cap_row:
        cap = item.outpatient_cap_krw if cap_row.value == "SUM_INSURED" else cap_row.value
        used.append(cap_row)
        if amount > cap:
            formula = f"min({formula}, {cap:,})"
            amount = cap
            warnings.append("POLICY_VISIT_CAP")

    # 연간 금액 한도(3대비급여·5세대 비중증 MRI): 이미 받은 금액을 알면 남은 금액까지, 모르면 한도 전체까지(리뷰 결정 18, 10장 6번).
    if policy.amount_cap_krw is not None and amount > policy.amount_cap_krw:
        formula = f"min({formula}, {policy.amount_cap_krw:,})"
        amount = policy.amount_cap_krw
        warnings.append("POLICY_ANNUAL_AMOUNT")

    return _result(ci, used, amount_status="computed", amount_krw=amount, formula=formula, warnings=warnings,
                   ask_back=std_asks, deductible_krw=deductible, coverage=coverage, counters=counters)
