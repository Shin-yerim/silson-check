"""규칙·계산 (CONTRACT.md 3장 3단계). 금액은 이 모듈과 rules/rule_table.csv에서만 나온다.

흐름에서의 자리: 판 고르기(VersionPick) → build_calc_input()이 CalcInput을 만듦 → **calculate()** → 검색·답변이 CalcResult를 답변 ①층에 옮김.
calculate() 안의 순서:
  1. 기준·안내 줄(금감원·복지부)로 주의 코드 붙이기. 진료일을 몰라 시행일 전후를 못 가르면 ASK_VISIT_DATE
  2. 7/1 이후 도수치료면 영수증 칸으로 결과 확정(CONTRACT 4.8 표)
  3. 담보 고르기 → 그 담보의 약관 줄 모으기(줄이 없으면 NCALC_OUT_OF_CALC_RANGE)
  4. 비용이 비면 ASK_COST
  5. 공제 → 통원 1회·1일 한도 → CalcResult

숫자(공제액·비율·한도·시행일)는 코드에 쓰지 않고 규칙표에서 읽는다. 아직 다루지 않는 경우는 조용히 틀리지 않도록 NotImplementedError를 낸다.
아직 안 한 것: 이전 치료 이력 세기(연간 금액·횟수, 10회 단위), 같은 날 여러 항목 합치기, 5세대 비중증 제외 항목, 급여 통원.
"""

import sys
from pathlib import Path

# 저장소 맨 위를 import 경로에 넣어, 어디서 실행해도 schemas.py를 찾게 한다.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import CalcInput, CalcResult, Evidence, RuleRow, ratio_amount  # noqa: E402

# 3대비급여 담보와 거기에 드는 치료(약관 용어 정의). 이 치료는 일반 비급여 통원이 아니라 3대비급여로 계산한다.
THREE_NONBENEFIT = {
    4: ("three_nonbenefit", {"manual_therapy", "eswt", "prolotherapy", "injection", "mri"}),
    5: ("severe_three_nonbenefit", {"manual_therapy", "prolotherapy", "msk_physio_other", "eswt", "injection", "mri"}),
}

# 5세대 비중증에서 특약2(비급여 통원)가 아니라 따로 가입하는 담보로 가는 치료. 특약2 p.96 '비급여 자기공명영상진단은 제외'.
GEN5_NONSEVERE_SEPARATE = {"mri": "nonsevere_mri"}

# 기준(금감원)·안내(복지부) 규칙 묶음 → 이번 진료에 그 기준이 걸릴 때 붙이는 주의 코드
STANDARD_WARNINGS = {"FSS_ESWT": "FSS_ESWT_APPLIES"}

# 관리급여 도수치료 묶음(복지부). 이 줄들이 걸리는 진료일(7/1 이후, 시행일은 규칙표 visit_from)이면 영수증 칸으로 나눈다(CONTRACT 4.8 표).
MANAGED_DOSU_GROUP = "MOHW_DOSU"

# (세대, 중증 여부, 원인) → 비급여 통원 담보. 5세대 비중증은 특약2. 정답 문항을 하나씩 통과시키며 칸을 늘린다.
NONBENEFIT_COVERAGE = {
    (4, None, "disease"): "disease_nonbenefit",
    (5, "non_severe", "disease"): "nonsevere_disease_nonbenefit",
    (5, "non_severe", "injury"): "nonsevere_injury_nonbenefit",
}

# 공제 규칙 종류: 'N만원(고정)과 보장대상의료비의 M%(비율) 중 큰 금액'. 둘 다 있어야 계산한다.
DEDUCTIBLE_PARAMS = ("deductible_fixed_krw", "deductible_ratio")

# 통원 한도 규칙 종류. 값이 SUM_INSURED면 증권 담보의 통원 가입금액(outpatient_cap_krw)을 쓴다.
CAP_PARAMS = ("cap_per_day_krw", "cap_per_visit_krw")

# 이전 치료 이력으로 세야 하는 한도(연간 금액·횟수, 10회 단위). 이력 세기를 만들기 전에는 이력이 없을 때만 계산한다.
COUNTER_PARAMS = ("annual_amount_krw", "annual_count", "first_block_count", "review_block_count")


def _pick_coverage(ci: CalcInput) -> str:
    """이번 진료가 어느 담보로 보상되는지 고른다. 규칙표 줄은 담보 코드로 찾기 때문에 이것이 첫 단계다."""
    v = ci.visit
    if ci.generation in THREE_NONBENEFIT and v.billing_category == "nonbenefit":
        coverage, treatments = THREE_NONBENEFIT[ci.generation]
        # 5세대 3대비급여는 특약1(산정특례 중증)에만 있다(규칙표 G5_S3NB_REQUIRES_SEVERE). 비중증이면 특약2 제외 항목이다.
        if v.treatment in treatments and (ci.generation != 5 or v.severity == "severe"):
            return coverage
        if ci.generation == 5 and v.severity == "non_severe" and v.treatment in GEN5_NONSEVERE_SEPARATE:
            return GEN5_NONSEVERE_SEPARATE[v.treatment]
    # 4세대에는 중증 구분이 없다.
    key = (ci.generation, v.severity if ci.generation == 5 else None, v.cause)
    if v.billing_category != "nonbenefit" or key not in NONBENEFIT_COVERAGE:
        raise NotImplementedError(f"아직 계산하지 않는 경우예요: 세대·중증·원인 {key}, 영수증 칸 {v.billing_category}")
    return NONBENEFIT_COVERAGE[key]


def _applies(r: RuleRow, treatment: str | None, visit_date) -> bool:
    """규칙 줄이 이 치료·진료일에 걸리는지. 빈 treatments(*)는 모든 치료, visit_from·visit_to는 시행 기간."""
    if r.treatments and treatment not in r.treatments:
        return False
    if visit_date and ((r.visit_from and visit_date < r.visit_from) or (r.visit_to and visit_date > r.visit_to)):
        return False
    return True


def _rows_for(rules: list[RuleRow], ci: CalcInput, coverage: str) -> dict[str, RuleRow]:
    """규칙표에서 이 판·담보·치료·진료일에 맞는 약관 줄만 골라 param(규칙 종류)별로 모은다. 예: {'deductible_fixed_krw': 줄, ...}"""
    v = ci.visit
    return {r.param: r for r in rules
            if ci.doc_id in r.doc_ids and r.coverage == coverage and _applies(r, v.treatment, v.visit_date)}


def _standard_rows(rules: list[RuleRow], ci: CalcInput) -> list[RuleRow]:
    """판과 상관없이 진료일·치료만으로 걸리는 기준·안내 줄(금감원 체외충격파 기준, 복지부 관리급여 도수치료 등)."""
    v = ci.visit
    return [r for r in rules if r.layer != "policy" and _applies(r, v.treatment, v.visit_date)]


def _cap_krw(row: RuleRow, ci: CalcInput, coverage: str) -> int:
    """한도 줄의 금액. SUM_INSURED면 증권에서 그 담보의 통원 가입금액을 찾는다."""
    if row.value != "SUM_INSURED":
        return row.value
    item = next((c for c in ci.coverages or [] if c.code == coverage), None)
    if item is None or item.outpatient_cap_krw is None:
        raise NotImplementedError(f"증권에 {coverage} 통원 가입금액이 없을 때의 처리 전이에요")
    return item.outpatient_cap_krw


def _managed_dosu(ci: CalcInput, standards: list[RuleRow], warnings: list[str]) -> CalcResult | None:
    """7/1 이후 도수치료면 영수증 칸으로 결과를 정한다. 관리급여 기간이 아니면 None(약관 계산으로 넘어감)."""
    managed = [r for r in standards if r.counter_group == MANAGED_DOSU_GROUP]
    if not managed:
        return None
    v = ci.visit
    if v.billing_category == "nonbenefit":
        if ci.generation == 5 and v.severity != "severe":
            raise NotImplementedError("5세대 비중증 비급여 도수치료(특약2 제외) 처리 전이에요")
        return CalcResult(amount_status="not_covered", reason="NC_PERSONAL_NONBENEFIT",
                          warnings=warnings + ["DOSU_PERSONAL_NONBENEFIT"],
                          evidence=_evidence(standards), rule_ids=[r.rule_id for r in standards])
    if v.billing_category == "benefit":
        # 팀 자료에 관리급여의 실손 처리 공식 문장이 없어 금액을 내지 않는다(팀 README 주의 3, CONTRACT 10장 4번).
        return CalcResult(amount_status="not_calculated", reason="NCALC_MANAGED_UNCONFIRMED",
                          warnings=warnings + ["MANAGED_UNCONFIRMED", "DOSU_MANAGED_LIMIT"],
                          evidence=_evidence(standards), rule_ids=[r.rule_id for r in standards])
    # 영수증 칸을 모르면 급여·비급여 어느 쪽인지 짐작하지 않고 되묻는다.
    return CalcResult(amount_status="needs_input", ask_back=["ASK_BILLING_CATEGORY"], warnings=warnings,
                      evidence=_evidence(standards), rule_ids=[r.rule_id for r in standards])


def _evidence(used: list[RuleRow]) -> list[Evidence]:
    """쓴 규칙 줄의 근거 쪽. 같은 문서·쪽은 한 번만 적는다."""
    return list({(r.evidence.doc_id, r.evidence.page_pdf): r.evidence for r in used}.values())


def calculate(calc_input: CalcInput, rules: list[RuleRow]) -> CalcResult:
    """CalcInput 한 건의 예상 보험금을 계산한다. rules는 load_rule_table()로 읽은 규칙표 전체."""
    # 기준·안내는 금액을 바꾸지 않고 주의 코드(답변 ②층)만 붙인다.
    standards = _standard_rows(rules, calc_input)
    # 시행일이 있는 기준(7/1 관리급여·금감원 체외충격파)이 걸리는 치료인데 진료일을 모르면, 전후를 짐작하지 않고 되묻는다.
    if calc_input.visit.visit_date is None and any(r.visit_from or r.visit_to for r in standards):
        return CalcResult(amount_status="needs_input", ask_back=["ASK_VISIT_DATE"])
    std_warnings = list(dict.fromkeys(STANDARD_WARNINGS[r.counter_group] for r in standards
                                      if r.counter_group in STANDARD_WARNINGS))
    items = calc_input.visit.all_items()
    parts = {p for it in items if it.treatment == calc_input.visit.treatment for p in it.body_parts or []}
    if len(parts) > 1 and any(r.param == "same_session_one_part" and r.value for r in standards):
        std_warnings.append("FSS_ESWT_SAME_SESSION")
    # 금감원 체외충격파 기준은 부위별 횟수와 적응증(질환)으로 판단하므로, 모르면 금액과 함께 되묻는다(정답 Q06·Q19).
    std_asks = []
    if "FSS_ESWT_APPLIES" in std_warnings:
        std_asks += ["ASK_BODY_PART"] if calc_input.visit.body_parts is None else []
        std_asks += ["ASK_DISEASE"] if calc_input.visit.disease is None else []

    managed = _managed_dosu(calc_input, standards, std_warnings)
    if managed is not None:
        return managed

    coverage = _pick_coverage(calc_input)
    rows = _rows_for(rules, calc_input, coverage)
    if "excluded" in rows:
        raise NotImplementedError(f"{coverage}의 제외 항목(not_covered) 처리 전이에요")
    # 공제 줄이 규칙표에 없으면 금액을 짐작하지 않는다(예: 4세대 3대비급여 주사료). 보장 여부 안내는 답변이 맡는다.
    if not all(p in rows for p in DEDUCTIBLE_PARAMS):
        return CalcResult(amount_status="not_calculated", reason="NCALC_OUT_OF_CALC_RANGE", coverage=coverage,
                          warnings=std_warnings, ask_back=std_asks,
                          evidence=_evidence(standards), rule_ids=[r.rule_id for r in standards])

    # 계산에 필요한 칸이 비면 짐작하지 않고 되묻는다(AGENTS 6번). 주의 코드는 그대로 함께 돌려준다.
    if any(it.cost_krw is None for it in items):
        return CalcResult(amount_status="needs_input", coverage=coverage, ask_back=["ASK_COST"] + std_asks, warnings=std_warnings,
                          evidence=_evidence(standards), rule_ids=[r.rule_id for r in standards])
    if len(items) > 1:
        raise NotImplementedError("같은 날 여러 항목을 합치는 계산 전이에요(visit.items)")

    if calc_input.history != [] and any(p in rows for p in COUNTER_PARAMS):
        raise NotImplementedError("이전 치료 이력을 세는 계산 전이에요(history가 None이거나 비어 있지 않음)")
    fixed, ratio = (rows[p] for p in DEDUCTIBLE_PARAMS)

    # 공제: 'N만원과 보장대상의료비의 M% 중 큰 금액'. 원 미만 버림은 ratio_amount가 맡는다(2장 11번).
    cost = calc_input.visit.cost_krw
    ratio_part = ratio_amount(cost, ratio.value)
    deductible = max(fixed.value, ratio_part)
    amount = max(cost - deductible, 0)
    formula = f"{cost:,} - max({fixed.value:,}, {ratio_part:,})"
    used = [fixed, ratio] + standards
    warnings = list(std_warnings)

    # 한도: 통원 1일당(5세대 비중증) 또는 1회당. 3대비급여에는 이 줄이 없다.
    cap_row = next((rows[p] for p in CAP_PARAMS if p in rows), None)
    if cap_row:
        cap = _cap_krw(cap_row, calc_input, coverage)
        used.append(cap_row)
        if amount > cap:
            formula = f"min({formula}, {cap:,})"
            amount = cap
            warnings.append("POLICY_VISIT_CAP")

    # 쓴 규칙 줄의 근거 쪽을 함께 돌려준다. 같은 쪽은 한 번만 적는다.
    return CalcResult(
        amount_status="computed",
        amount_krw=amount,
        formula=formula,
        warnings=warnings,
        ask_back=std_asks,
        deductible_krw=deductible,
        coverage=coverage,
        evidence=_evidence(used),
        rule_ids=[r.rule_id for r in used],
    )
