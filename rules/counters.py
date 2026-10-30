"""이전 치료 이력 세기 (CONTRACT.md 4.8, 10장 6·7·10·18·19번). calculate()가 부르는 내부 모듈이다.

'연간'은 문서마다 다르다(10장 10번).
  - 약관 policy_year: 계약일(재가입했으면 최근 재가입일)의 매년 해당일부터 1년
  - 금감원 체외충격파 fss_eswt_year: 기준 시행일(7/1) 이후 첫 치료일부터 1년
  - 복지부 관리급여 도수 fiscal_year: 1/1~12/31 (2026년은 시행일 7/1부터)
횟수는 '보상한 횟수'로 센다. 보상 여부를 모르면(paid_krw=None) 보상한 것으로 세고 assumed_paid_count에 적는다(10장 6번).
한도 숫자(50회·350만 원·10회·100회·6회·12회·15회)는 모두 규칙 줄에서 읽는다.
"""

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from schemas import CalcInput, CounterStatus, HistoryItem, RuleRow


@dataclass
class PolicyCount:
    """약관 한도를 이력으로 센 결과. calculate()가 이것으로 상태·금액·되묻기를 정한다."""

    counters: list[CounterStatus] = field(default_factory=list)
    used_rows: list[RuleRow] = field(default_factory=list)
    asks: list[str] = field(default_factory=list)        # 셀 수 없어서 되물을 것(이력·계약일)
    review_needed: bool = False                          # 10회 단위 증상 개선 확인이 필요한 회차
    limit_row: RuleRow | None = None                     # 연간 횟수·금액·통원 한도를 이미 다 쓴 경우 그 근거 줄
    crosses_limit: bool = False                          # 이번 진료(여러 항목) 중간에 연간 횟수 한도를 넘음
    amount_cap_krw: int | None = None                    # 연간 금액 한도 중 이번에 쓸 수 있는 금액(모르면 한도 전체)


def _anniversary(base: date, year: int) -> date:
    try:
        return base.replace(year=year)
    except ValueError:  # 2/29 계약은 평년에 2/28
        return base.replace(year=year, day=28)


def policy_year(visit_date: date, base: date) -> tuple[date, date]:
    """진료일이 속한 약관 보험연도 [시작, 끝]. base = 계약일 또는 최근 재가입일."""
    start = _anniversary(base, visit_date.year)
    if start > visit_date:
        start = _anniversary(base, visit_date.year - 1)
    return start, _anniversary(base, start.year + 1) - timedelta(days=1)


def _paid(h: HistoryItem) -> bool | None:
    """보상한 회차인지. 0원이면 아님, None이면 모름."""
    return None if h.paid_krw is None else h.paid_krw > 0


def count_policy(rows: dict[str, RuleRow], ci: CalcInput, n_items: int, is_three: bool,
                 three_treatments: set[str]) -> PolicyCount:
    """이번 담보의 약관 줄로 이력을 센다.

    - 3대비급여: 같은 묶음(도수·체외충격파·증식 등) 합산 연간 횟수·금액, 10회 단위 확인
      (is_three: 치료마다 공제하고 연간 금액을 이력으로 세는 담보. 5세대 비중증 MRI도 같은 방식, calc.PER_ACT_COVERAGES)
    - 일반 비급여 통원: 연 100회(5세대 비중증 100일). 이력을 모르면 세지 않고 계산한다(10장 19번)
    """
    out = PolicyCount()
    v = ci.visit
    count_rows = [rows[p] for p in ("annual_count", "annual_amount_krw", "first_block_count", "review_block_count") if p in rows]
    visit_limit = rows.get("annual_visit_limit")
    if is_three and count_rows:
        if ci.history is None:
            out.asks.append("ASK_HISTORY")  # 3대비급여는 이력에 따라 결과가 바뀐다(정답 Q27)
            return out
    elif not (visit_limit and ci.history):
        return out
    base = ci.rejoin_date or ci.contract_date
    if ci.history:  # 이력이 '없음'([])이면 셀 것이 없어 계약일·진료일이 없어도 된다
        missing = (["ASK_CONTRACT_DATE"] if base is None else []) + (["ASK_VISIT_DATE"] if v.visit_date is None else [])
        if missing:
            out.asks += missing
            return out
    start, end = policy_year(v.visit_date, base) if base and v.visit_date else (None, None)

    def in_year(h: HistoryItem) -> bool:
        return start is not None and start <= h.date < v.visit_date and h.billing_category != "benefit" and _paid(h) is not False

    if is_three:
        anchor = count_rows[0]
        group = set(anchor.treatments) or three_treatments
        hist = [h for h in ci.history if in_year(h) and h.treatment in group]
        used, assumed = len(hist), sum(1 for h in hist if _paid(h) is None)
        used_amount = None if assumed else sum(h.paid_krw for h in hist)
        last = used + n_items  # 이번 진료의 마지막 회차
        out.used_rows += count_rows
        status = CounterStatus(counter_group=anchor.counter_group, period="policy_year", period_start=start, period_end=end,
                               used_count=used, used_amount_krw=used_amount, assumed_paid_count=assumed)
        if "annual_count" in rows:
            limit = rows["annual_count"].value
            status.count_limit = limit
            if used >= limit:
                out.limit_row = rows["annual_count"]
            elif last > limit:
                out.crosses_limit = True
        if "annual_amount_krw" in rows:
            limit = rows["annual_amount_krw"].value
            status.amount_limit_krw = limit
            if used_amount is None:
                out.amount_cap_krw = limit
            elif used_amount >= limit:
                out.limit_row = out.limit_row or rows["annual_amount_krw"]
            else:
                out.amount_cap_krw = limit - used_amount
        if "first_block_count" in rows and "review_block_count" in rows:
            first, block = rows["first_block_count"].value, rows["review_block_count"].value
            status.next_review_at = first + 1 + block * math.ceil(max(0, last - (first + 1)) / block)
            out.review_needed = last > first
        out.counters.append(status)
        return out

    # 일반 비급여 통원: 같은 날은 한 번(1일·1회 모두 날짜로 셈), 3대비급여 치료는 다른 담보라 뺀다.
    # '보상 여부를 몰라 보상한 것으로 센' 횟수도 같은 단위(날짜)로: 그날 보상받은 기록이 하나도 없고 모름만 있는 날.
    counted = [h for h in ci.history if in_year(h) and h.treatment not in three_treatments]
    days = {h.date for h in counted}
    paid_days = {h.date for h in counted if _paid(h)}
    assumed = len(days - paid_days)
    out.used_rows.append(visit_limit)
    out.counters.append(CounterStatus(counter_group=visit_limit.counter_group or visit_limit.rule_id, period="policy_year",
                                      period_start=start, period_end=end, used_count=len(days),
                                      count_limit=visit_limit.value, assumed_paid_count=assumed))
    if len(days) >= visit_limit.value:
        out.limit_row = visit_limit
    return out


def _first_on_or_after(dates: list[date], since: date) -> date | None:
    after = [d for d in dates if d >= since]
    return min(after) if after else None


def count_fss_eswt(standards: list[RuleRow], ci: CalcInput, group: str) -> tuple[list[CounterStatus], list[str]]:
    """금감원 체외충격파 기준(연 12회·부위당 6회·주 1회)을 이력으로 센다. 금액은 바꾸지 않고 주의만 돌려준다(②층)."""
    v = ci.visit
    rows = {r.param: r for r in standards if r.counter_group == group}
    if not rows or not ci.history:
        return [], []
    since = min(r.visit_from for r in rows.values() if r.visit_from)
    hist = [h for h in ci.history if h.treatment == v.treatment and since <= h.date < v.visit_date]
    start = _first_on_or_after([h.date for h in hist] + [v.visit_date], since)
    end = _anniversary(start, start.year + 1) - timedelta(days=1)
    hist = [h for h in hist if h.date >= start]
    items = v.all_items()
    counters, warnings = [], []
    # 원문은 '연간'을 첫 1년(시행 후 첫 치료일부터 1년)만 정한다(보도자료 2026-06-24). 그 뒤 기간은 짐작하지 않고
    # 연 12회·부위당 6회는 세지 않는다(CONTRACT 10장 21번). 주 1회는 '연간'과 무관해 계속 본다.
    in_first_year = v.visit_date <= end
    if "annual_count" in rows and in_first_year:
        limit = rows["annual_count"].value
        counters.append(CounterStatus(counter_group=group, period="fss_eswt_year", period_start=start, period_end=end,
                                      used_count=len(hist), count_limit=limit))
        if len(hist) + len(items) > limit:
            warnings.append("FSS_ESWT_TOTAL_LIMIT")
    if "part_annual_count" in rows and in_first_year:
        limit = rows["part_annual_count"].value
        for part in sorted({p for it in items for p in it.body_parts or []}):
            n = sum(1 for h in hist if part in (h.body_parts or []))
            counters.append(CounterStatus(counter_group=group, period="fss_eswt_year", period_start=start, period_end=end,
                                          used_count=n, count_limit=limit, body_part=part))
            if n + 1 > limit:
                warnings.append("FSS_ESWT_PART_LIMIT")
    if "weekly_count" in rows:
        week = v.visit_date.isocalendar()[:2]  # 주 = 월~일(10장 7번)
        if sum(1 for h in hist if h.date.isocalendar()[:2] == week) + 1 > rows["weekly_count"].value:
            warnings.append("FSS_ESWT_WEEKLY")
    return counters, list(dict.fromkeys(warnings))


def count_managed_dosu(standards: list[RuleRow], ci: CalcInput, group: str) -> CounterStatus | None:
    """관리급여(급여) 도수치료 이력을 복지부 연간 횟수(fiscal_year)로 센 현황(4.8 '7/1 이후 · 모름', 정답 Q24).
    이력을 모르거나 이전 치료가 없으면(None·[]) 내지 않는다(DOSU_MANAGED_LIMIT 판정과 같은 조건).
    기간은 1/1과 시행일 중 늦은 날부터 12/31까지(2026년은 7/1~12/31). 이번 진료 전의 급여 도수만 센다."""
    row = next((r for r in standards if r.counter_group == group and r.param == "annual_count"), None)
    if row is None or not ci.history:
        return None
    v = ci.visit
    start = max(date(v.visit_date.year, 1, 1), row.visit_from or date.min)
    n = sum(1 for h in ci.history
            if h.treatment == v.treatment and h.billing_category == "benefit" and start <= h.date < v.visit_date)
    return CounterStatus(counter_group=group, period="fiscal_year", period_start=start,
                         period_end=date(v.visit_date.year, 12, 31), used_count=n, count_limit=row.value)
