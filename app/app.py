"""실손Check 화면 (Streamlit). 실행(저장소 맨 위에서): streamlit run app/app.py

증권(또는 상품명·가입일) + 질문 + 진료 정보 → UserInput → answer() → 3층 답변·근거 쪽·원문 보기.
- answer()는 retrieval/pipeline.py(검색·답변 담당)가 올라오면 그걸 쓰고, 없으면 app/demo_answer.py의 임시 흐름(검색·LLM 없이 계산만)을 쓴다.
- 질문·질환명은 mask_pii()로 가린 뒤 넘긴다. 입력과 답변은 저장하지 않는다(세션이 끝나면 사라짐).
- 증권 PDF를 올리면 data/certificate.py가 담보·가입금액·통원 한도(있으면 상품명·가입일도)를 읽는다. 못 읽은 칸만 양식으로 받는다.
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    AGENT_STAGE_LABELS, AMOUNT_STATUS_LABELS, ANSWER_LAYER_LABELS, BILLING_LABELS, BODY_PART_LABELS, CAUSE_LABELS, COVERAGE_LABELS,
    DISEASE_LABELS, FACILITY_LABELS, TREATMENT_LABELS, Certificate, CoverageItem, ExperimentConfig, GoldItem,
    HistoryItem, UserInput, VisitInfo, VisitItem, mask_pii, read_jsonl,
)
from app import demo_answer  # noqa: E402
from data.certificate import CertificateRead, read_certificate  # noqa: E402
from data.versions import GEN4_START, _same_line, select_version, version_label  # noqa: E402
from rules.calc import MANAGED_DOSU_GROUP, CalcNotSupported, RuleTableError  # noqa: E402
from agent.run import run_agent  # noqa: E402

try:  # 새 판 규칙 상태(규칙 담당). auto_checked·held를 화면 안내 한 줄로 쓴다(10/27 팀 결정 2번).
    from rules.draft import version_state  # type: ignore
except Exception:  # noqa: BLE001
    version_state = None

try:  # 진짜 입구(검색·답변 담당). 아직 없으면 임시 흐름을 쓴다.
    from retrieval.pipeline import answer as real_answer  # type: ignore
    from retrieval.pipeline import fatigue_signal  # type: ignore  질문 문장의 단순 피로 신호(판정은 안 함)
except Exception:  # noqa: BLE001
    real_answer = None
    fatigue_signal = None

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
FINAL_CONFIG = ExperimentConfig(
    config_id="final", title="Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산", retrieval="hybrid",
    index_layers=["policy", "fss_standard", "fss_case", "notice"], version_filter=True, date_filter=True,
    aliases=True, calc="rule_table",
)
UNKNOWN = "모름"
LAYER_ICON = {"policy_amount": "①", "public_caution": "②", "unknown": "③"}


# 치료만 보고 영수증 칸을 정할 수 있는 것. 실손Check가 다루는 근골격 치료 기준이다(체외충격파가 급여인 요로결석 쇄석술 등은 범위 밖).
# 화면이 기본값으로 채우고 사용자가 확인·변경한다(AGENTS 4번: 사용자가 화면에서 확인한 값만 UserInput에). 계산 코드는 그대로다.
ALWAYS_NONBENEFIT = {
    "eswt": "근골격 체외충격파는 비급여예요",
    "prolotherapy": "증식치료는 비급여예요",
    "msk_physio_other": "FIMS·신장분사 같은 근골격계 이학요법은 비급여예요",
    "injection": "이 항목은 비급여 주사료예요",
}


def managed_dosu_start() -> date | None:
    """관리급여 도수치료 시행일. 날짜를 코드에 쓰지 않고 규칙표(복지부 줄의 visit_from)에서 읽는다."""
    days = [r.visit_from for r in demo_answer.rules() if r.counter_group == MANAGED_DOSU_GROUP and r.visit_from]
    return min(days) if days else None


def billing_default(treat: str | None, vdate: date | None) -> tuple[str | None, str]:
    """(치료로 정해지는 영수증 칸, 이유). 치료만으로 못 정하면 (None, 물어보는 이유)."""
    if treat in ALWAYS_NONBENEFIT:
        return "nonbenefit", ALWAYS_NONBENEFIT[treat]
    if treat == "manual_therapy":
        start = managed_dosu_start()
        if start and vdate and vdate < start:
            return "nonbenefit", f"{start:%Y.%m.%d.} 전 도수치료는 비급여예요"
        return None, (f"{start:%Y.%m.%d.}부터 도수치료는 관리급여(급여) 또는 비급여로 갈리고, 결과가 크게 달라요"
                      if start else "도수치료가 급여인지 비급여인지 영수증으로 확인해 주세요")
    if treat == "mri":
        return None, "MRI는 건강보험 기준에 맞으면 급여, 아니면 비급여예요"
    return None, "이 진료는 급여·비급여가 섞일 수 있어요"


def opt(labels: dict[str, str], unknown: bool = True) -> list[str | None]:
    return ([None] if unknown else []) + list(labels)


def fmt(labels: dict[str, str]):
    return lambda k: UNKNOWN if k is None else labels[k]


# ---------------------------------------------------------------- 입력
def read_uploaded(up) -> CertificateRead | None:
    """올린 증권 PDF를 읽는다(data/certificate.py). 파일은 디스크에 저장하지 않고 메모리에서만 읽는다."""
    try:
        read = read_certificate(up)
    except Exception as e:  # noqa: BLE001  PDF가 아니거나 깨진 파일이어도 화면은 멈추지 않는다
        st.error(f"증권을 읽지 못했어요({type(e).__name__}). 아래에 직접 입력해 주세요.")
        return None
    if not read.coverages:
        st.warning("증권에서 담보를 찾지 못했어요. 보장내용(보상종목·가입금액) 쪽이 든 증권인지 확인하거나, 아래에 직접 입력해 주세요.")
        return None
    st.success(f"증권에서 담보 {len(read.coverages)}개를 읽었어요. 올린 파일은 저장하지 않아요.")
    st.dataframe([{"담보": COVERAGE_LABELS.get(c.code, c.code),
                   "가입금액": f"{c.annual_limit_krw:,}원" if c.annual_limit_krw else "",
                   "통원 한도": (f"{c.outpatient_cap_krw:,}원 ({'1일당' if c.outpatient_cap_basis == 'per_day' else '1회당'})"
                               if c.outpatient_cap_krw else "-")} for c in read.coverages],
                 hide_index=True, use_container_width=True)
    if read.unknown_coverages:
        st.caption("담보로 알아보지 못한 줄: " + ", ".join(read.unknown_coverages))
    return read


def certificate_form() -> Certificate | None:
    st.subheader("1. 보험증권")
    up = st.file_uploader("증권 PDF 올리기 (선택)", type=["pdf"],
                          help="보장내용 쪽이 있는 증권이면 담보·가입금액·통원 한도를 읽어요. 이름·주민번호는 읽지 않아요.")
    read = read_uploaded(up) if up is not None else None
    names = [v.product_name for v in demo_answer.versions()]
    if read:  # 증권에서 읽은 담보를 모두 파는 판을 앞에 둔다(예: 5세대 담보면 26.07판). 판은 여전히 증권 값으로만 정한다.
        codes = {c.code for c in read.coverages}
        names.sort(key=lambda n: not any(v.product_name == n and codes <= set(v.coverages_offered) for v in demo_answer.versions()))
    if read and read.product_name:
        product = read.product_name
        st.caption(f"상품명(증권에서 읽음): {product}")
    else:
        choice = st.selectbox("상품명", names + ["직접 입력"],
                              help="증권 맨 위에 적힌 상품명이에요. 끝의 (26.02) 같은 판 표시로 약관을 골라요. 몇 세대인지는 몰라도 돼요.")
        product = st.text_input("상품명 직접 입력", "") if choice == "직접 입력" else choice
    # 직접 입력한 상품명도 판 고르기와 같은 규칙(띄어쓰기 무시, (26.2) → 26.02)으로 판을 찾아 담보 기본값을 채운다.
    pick = select_version(Certificate(insurer="KB손해보험", product_name=product, source="form", masked=True), demo_answer.versions()) if product else None
    v = next((v for v in demo_answer.versions() if pick and pick.status == "ok" and v.doc_id == pick.doc_id), None)

    # 증권을 올리면 읽은 값을, 아니면 기본값을 채우고 접어 둔다.
    with st.expander("증권 내용 직접 수정 (선택)"):
        st.caption("몰라도 괜찮아요. 비워 두거나 기본값 그대로 두면 돼요. 증권 PDF를 올리면 읽은 값이 채워져요.")
        insurer = st.text_input("보험사", (read.insurer if read else None) or "KB손해보험")
        contract = st.date_input("가입일(계약일) · 모르면 비워 두세요", value=read.contract_date if read else None,
                                 min_value=date(2000, 1, 1), max_value=date(2030, 12, 31))
        if read:  # 담보·한도는 증권에서 읽은 값을 그대로 쓴다
            st.caption("담보·가입금액·통원 한도는 올린 증권에서 읽은 값을 써요.")
        else:
            covs = st.multiselect("가입한 담보 · 기본값은 이 상품의 담보 전체", list(COVERAGE_LABELS),
                                  default=v.coverages_offered if v else [], format_func=COVERAGE_LABELS.get, key=f"covs_{product}")
            cap = st.number_input("통원 1회(5세대 비중증은 1일)당 가입금액(원) · 기본 20만 원", min_value=0, value=200000, step=10000)
    if read:
        return read.to_certificate(insurer=insurer.strip() or "KB손해보험", product_name=product or None, contract_date=contract)
    if not product and contract is None:
        return None
    is_g5 = v is not None and v.generation == 5
    items = []
    for c in covs:
        three = c in ("three_nonbenefit", "severe_three_nonbenefit")
        basis = "per_day" if (is_g5 and c.startswith("nonsevere") and c != "nonsevere_mri") else "per_visit"
        items.append(CoverageItem(code=c, outpatient_cap_krw=None if three or c == "nonsevere_mri" else cap,
                                  outpatient_cap_basis=None if three or c == "nonsevere_mri" else basis))
    return Certificate(insurer=insurer.strip() or "KB손해보험", product_name=product or None, contract_date=contract,
                       coverages=items, source="form", masked=True)


# ---------------------------------------------------------------- 새 판 약관 가져오기 (agent/)
HELD_TEXT = ("새로 들여온 {label}판 약관이에요. 계산 규칙 중 자동 확인에서 사람이 봐야 할 줄이 나와서, "
             "금액은 확인 뒤에 알려 드려요. 지금은 약관 근거와 주의점만 답해요.")
HELD_STATUS = "금액 보류 (새 판 계산 규칙 확인 중)"
HELD_LAYER_TEXT = "이 판의 계산 규칙을 확인하고 있어서 금액은 확인 뒤에 알려 드려요. 아래는 이 치료와 관련된 약관 조항이에요."
AUTO_TEXT = "새로 들여온 {label}판 약관이에요. 계산 규칙은 기존 판과 같은지 자동으로만 확인한 상태예요."


def reload_data() -> None:
    """에이전트가 새 판을 등록하면 판 목록·문서·규칙표를 다시 읽게 캐시를 비운다.
    검색 조각(retrieval/search.py)은 chunks.jsonl이 바뀌면 스스로 다시 읽고 색인도 다시 만든다."""
    import data.versions as dv
    mods = [demo_answer, dv]
    try:
        import retrieval.pipeline as rp
        mods.append(rp)
    except Exception:  # noqa: BLE001
        pass
    for m in mods:
        for f in list(vars(m).values()):
            if callable(getattr(f, "cache_clear", None)):
                f.cache_clear()


def new_version_label(cert: Certificate | None, pick) -> str | None:
    """증권 상품명의 판이 KB 실손인데 판 목록에 없으면 그 판 이름(가져올 대상). 아니면 None."""
    if cert is None or pick is None or pick.status != "unsupported" or pick.reason != "OOS_VERSION" or pick.doc_id:
        return None
    label = version_label(cert.product_name)
    same_line = any(_same_line(cert.product_name, v) for v in demo_answer.versions())  # 같은 실손 상품 계열만(간편가입 등 제외)
    if not label or not same_line or label < f"{GEN4_START:%y.%m}":  # 3세대 이전 판은 계산 범위 밖이라 가져오지 않는다
        return None
    return label


def agent_panel(cert: Certificate, label: str) -> None:
    """판 목록에 없는 판이면 KB 상품공시실에서 약관을 가져와 등록·규칙 자동 확인까지 돌린다(agent/run.py)."""
    st.warning(f"{label}판 약관은 아직 실손Check에 없어요. KB손해보험 상품공시실에서 약관을 가져와 등록할 수 있어요.")
    st.caption("공개 공시 페이지만 써요(상품 검색·상세·약관 PDF 3번 요청). 증권 내용은 보내지 않고 상품명의 판 표시만 써요. "
               "약관을 읽고 규칙을 확인하는 데 1~2분 걸릴 수 있어요.")
    left, right = st.columns(2)
    go = left.button(f"{label}판 약관 가져오기", type="primary", key=f"agent_go_{label}")
    up = right.file_uploader("공시실이 안 되면: 약관 PDF 직접 올리기", type=["pdf"], key=f"agent_pdf_{label}",
                             help="KB손해보험 홈페이지 > 공시실 > 상품목록에서 받은 '보험약관' PDF예요. 표지의 판이 증권과 같아야 해요.")
    go_up = up is not None and right.button("올린 약관으로 등록", key=f"agent_up_{label}")
    if not (go or go_up):
        return
    with st.status("약관을 가져오는 중이에요", expanded=True) as box:
        def on_update(run) -> None:
            if run.stage in ("fetching", "registering", "checking_rules"):
                box.update(label=AGENT_STAGE_LABELS[run.stage])
                box.write(f"• {AGENT_STAGE_LABELS[run.stage]}")

        run = run_agent(cert, pdf=up if go_up else None, on_update=on_update)
        box.update(label=AGENT_STAGE_LABELS[run.stage], state="error" if run.stage == "failed" else "complete")
    st.session_state["agent_run"] = run
    if run.stage in ("ready", "amount_on_hold"):
        reload_data()
        st.rerun()  # 판 목록에 새 판이 들어왔으니 처음부터 다시 그려 그 판으로 답한다
    st.error(run.message or "약관을 가져오지 못했어요.")


def doc_state(doc_id: str | None) -> str | None:
    """그 판의 규칙 상태(rules/draft.py version_state). 모르면 None. 안내 때문에 화면을 멈추지 않는다."""
    if not doc_id or version_state is None:
        return None
    try:
        return version_state(doc_id)
    except Exception:  # noqa: BLE001
        return None


def version_notice(doc_id: str | None) -> str | None:
    """새로 들여온 판이면 안내 한 줄(규칙 상태로 정함). 사람이 확인한 판이면 None."""
    state = doc_state(doc_id)
    if state is None:
        return None
    v = next((v for v in demo_answer.versions() if v.doc_id == doc_id), None)
    label = v.version_label if v else doc_id
    return {"held": HELD_TEXT, "auto_checked": AUTO_TEXT}.get(state, "").format(label=label) or None


def show_agent_result(doc_id: str | None) -> None:
    """방금 가져온 판이면 결과를 한 번 보여 준다(걸린 규칙 수 등)."""
    run = st.session_state.get("agent_run")
    if not run or run.doc_id != doc_id:
        return
    if run.stage == "ready":
        st.success(f"{run.version_label}판 약관을 가져와 등록했어요. 계산 규칙도 기존 판과 같아 금액까지 답해요.")
    elif run.stage == "amount_on_hold":
        st.info(f"{run.version_label}판 약관을 가져와 등록했어요. 계산 규칙 {len(run.failed_rules)}줄을 자동으로 확정하지 못해 "
                "규칙 담당이 확인할 때까지 금액은 보류해요.")
        with st.expander("확인 중인 규칙 줄"):
            st.markdown("\n".join(f"- `{r}`" for r in run.failed_rules))


def billing_input(treat: str | None, vdate: date | None) -> str | None:
    """영수증 칸. 치료로 정해지면 칸을 숨기고 그 값을 보여 준다(바꿀 수 있음). 못 정하면 그때만 묻는다."""
    label = lambda k: {None: "모름 / 아직 병원 가기 전", "benefit": "급여", "nonbenefit": "비급여"}[k]  # noqa: E731
    auto, why = billing_default(treat, vdate)
    if auto is not None:
        st.caption(f"영수증 칸: **{label(auto)}** · {why}")
        if not st.checkbox("영수증에 다르게 찍혔어요", key=f"bill_override_{treat}"):
            return auto
    elif treat is None:
        st.caption("영수증 칸: 받은 치료를 고르면 알아서 정하거나, 필요할 때만 물어요.")
        return None
    else:
        st.caption(why)
    return st.selectbox("영수증 칸", opt(BILLING_LABELS), format_func=label, key=f"bill_{treat}",
                        help="영수증에서 이 진료비가 '급여' 칸에 찍혔는지 '비급여' 칸에 찍혔는지예요.")


def severity_input(generation: int | None) -> str | None:
    """산정특례(중증) 여부. 4세대는 중증 구분이 없어 묻지 않는다. 5세대(또는 판을 아직 모름)는 '아니요'를 기본으로 채운다.
    산정특례는 건강보험공단에 등록해야 받는 제도라, 안내받은 적이 없으면 대상이 아니다. 사용자가 보고 바꿀 수 있다."""
    if generation == 4:
        return None
    sev = st.selectbox("산정특례 대상 질환 치료인가요?" + ("" if generation == 5 else " (5세대만)"), ["non_severe", "severe"],
                       format_func=lambda k: {"severe": "예 (중증)", "non_severe": "아니요 (비중증)"}[k])
    st.caption("암·희귀질환 등으로 산정특례 등록 안내를 받은 적이 없다면 '아니요'예요.")
    return sev


FATIGUE = "simple_fatigue"  # 약속 v0.4 질병 코드: 약관 '보상하지 않는 사항'의 단순한 피로·권태
PURPOSE_LABELS = {"treatment": "질환·통증 치료", "fatigue": "단순 피로 해소 (진단받은 질환 없음)"}


def fatigue_confirm(q: str, disease_text: str) -> bool:
    """질문에 피로를 풀려는 말이 있으면 치료 목적을 묻는다. '예'일 때만 True(단순 피로로 채움).
    신호를 찾는 건 검색·답변 담당의 fatigue_signal()이고, 판정은 하지 않는다. 사용자가 고른 값만 쓴다(CONTRACT 2장 14번)."""
    if fatigue_signal is None or not (q.strip() or disease_text.strip()):
        return False
    sig = fatigue_signal(mask_pii(q), mask_pii(disease_text) if disease_text else None)
    if sig is None:
        return False
    words = ", ".join(f"'{w}'" for w in dict.fromkeys(sig.matched))
    with st.container(border=True):
        if sig.kind == "suggest":
            st.markdown(f"질문에 이런 말이 있어요: {words}. **진단받은 질환 없이 피로를 풀려는 목적**으로 받은 치료였나요?")
        else:
            st.markdown(f"질문에 피로 이야기와 다른 사정이 함께 있어요({words}). 치료 목적을 확인해 주세요.")
        st.caption("약관은 단순한 피로·권태로 업무나 일상생활에 지장이 없는 경우를 보상하지 않아요. 진단받은 질환이 있으면 '아니요'예요.")
        ans = st.radio("치료 목적 확인", ["모르겠어요", "예, 피로를 풀려고 받았어요", "아니요, 질환·통증 치료였어요"],
                       horizontal=True, label_visibility="collapsed", key="fatigue_confirm")
    return ans.startswith("예")


# 표(data_editor) 칸은 코드 대신 한국어 이름으로 보여 주고, 고른 이름을 코드로 되돌린다.
TREAT_NAME = {k: v.split(" (")[0] for k, v in TREATMENT_LABELS.items()}       # 'manual_therapy' → '도수치료'
TREAT_CODE = {v: k for k, v in TREAT_NAME.items()}
BILL_NAME = {"benefit": "급여", "nonbenefit": "비급여"}
BILL_CODE = {v: k for k, v in BILL_NAME.items()}


def same_day_items(vdate: date | None, disease: str | None) -> tuple[list[VisitItem], bool]:
    """같은 날 받은 다른 치료(주사 + 도수 등). 돌려주는 것: (추가 항목, 치료별 금액을 모름).
    계산은 치료마다 담보를 정해 따로 계산해 합친다. 3대비급여는 치료마다 공제라 총액만으로는 금액을 정할 수 없다."""
    if not st.checkbox("같은 날 다른 치료도 받았어요 (예: 주사 + 도수치료)"):
        return [], False
    total_only = st.checkbox("치료별 금액은 모르고 병원비 총액만 알아요")
    if total_only:
        st.info("도수치료·주사 같은 치료는 실손에서 치료마다 따로 공제해서, 총액만으로는 금액을 정할 수 없어요. "
                "병원에서 **진료비 세부산정내역서**를 받으면 치료별 금액이 적혀 있어요. 지금은 치료만 고르면 무엇을 확인해야 하는지 알려 드려요.")
    else:
        st.caption("치료마다 영수증 금액을 따로 적어 주세요. 영수증 칸은 비워 두면 치료로 정해지는 경우 자동으로 채워요.")
    columns = {
        "치료": st.column_config.SelectboxColumn("치료", options=list(TREAT_CODE), required=True),
        "영수증 칸": st.column_config.SelectboxColumn("영수증 칸 (비우면 자동/모름)", options=list(BILL_CODE)),
    }
    first_row = {"치료": None, "영수증 칸": None}
    if not total_only:
        columns["진료비(원)"] = st.column_config.NumberColumn("진료비(원)", min_value=0, step=1000)
        first_row = {"치료": None, "진료비(원)": None, "영수증 칸": None}
    rows = st.data_editor([first_row], num_rows="dynamic", use_container_width=True, key=f"same_day_items_{total_only}",
                          column_config=columns)
    items = []
    for r in rows:
        treat = TREAT_CODE.get(r.get("치료")) if r.get("치료") in TREAT_CODE else r.get("치료")
        if not treat:
            continue
        bill = BILL_CODE.get(r.get("영수증 칸")) or billing_default(treat, vdate)[0]
        cost = None if total_only else r.get("진료비(원)")
        items.append(VisitItem(treatment=treat, cost_krw=int(cost) if cost else None, billing_category=bill, disease=disease))
    return items, total_only


def visit_form(generation: int | None = None) -> tuple[str, VisitInfo, list[HistoryItem] | None, list[str]]:
    st.subheader("2. 질문과 진료 정보")
    st.caption("이름·주민번호·전화번호는 적지 마세요.")
    q = st.text_area("질문", placeholder="예: 9월 10일에 체외충격파 1회 받고 12만 원 냈어요. 얼마 받을 수 있어요?")
    c1, c2 = st.columns(2)
    with c1:
        vdate = st.date_input("진료일", value=None, min_value=date(2020, 1, 1), max_value=date(2030, 12, 31))
        vtype = st.selectbox("통원/입원", [None, "outpatient", "inpatient"], format_func=lambda k: {None: UNKNOWN, "outpatient": "통원", "inpatient": "입원"}[k], index=1)
        treat = st.selectbox("받은 치료", opt(TREATMENT_LABELS), format_func=fmt(TREATMENT_LABELS))
        cause = st.selectbox("원인", opt(CAUSE_LABELS), format_func=fmt(CAUSE_LABELS), index=2)
        parts = st.multiselect("치료 부위", list(BODY_PART_LABELS), format_func=BODY_PART_LABELS.get)
    with c2:
        purpose = st.selectbox("치료 목적", list(PURPOSE_LABELS), format_func=PURPOSE_LABELS.get,
                               help="암·디스크처럼 진단받은 질환이나 통증 치료면 '질환·통증 치료'예요.")
        diseases = {k: v for k, v in DISEASE_LABELS.items() if k != FATIGUE}  # 단순 피로는 '치료 목적'에서 고른다
        disease = st.selectbox("질환", opt(diseases), format_func=fmt(diseases), disabled=purpose == "fatigue")
        disease_text = st.text_input("질환명(자유롭게)", "")
        sev = severity_input(generation)
        fac = st.selectbox("의료기관", opt(FACILITY_LABELS), format_func=lambda k: UNKNOWN if k is None else FACILITY_LABELS[k].split(".")[0])
        cost_known = st.checkbox("진료비를 알아요", value=True)
        cost = st.number_input("본인이 낸 진료비(원) · 같은 날 다른 치료도 받았으면 이 치료 금액만", min_value=0, value=0, step=1000,
                               disabled=not cost_known)
        bill = billing_input(treat, vdate)

    extra_items, total_only = same_day_items(vdate, disease)
    if total_only:
        cost_known = False  # 첫 치료 금액도 모름: 계산이 치료별 금액을 되묻는다(ASK_COST)

    filled: list[str] = []
    if purpose == "fatigue":
        disease = FATIGUE
    elif fatigue_confirm(q, disease_text):  # 질문 문장에서 찾은 값이라 확인받은 뒤 filled_from_text에 남긴다
        disease = FATIGUE
        filled.append("visit.disease")

    st.markdown("**이전에 같은 치료를 받은 적**")
    hist_mode = st.radio("이전 치료", ["없음", "모름", "있음"], horizontal=True, label_visibility="collapsed")
    history: list[HistoryItem] | None = [] if hist_mode == "없음" else None
    if hist_mode == "있음":
        rows = st.data_editor(
            [{"날짜": None, "치료": TREAT_NAME[treat or "eswt"], "영수증 칸": "비급여"}], num_rows="dynamic", use_container_width=True,
            column_config={
                "날짜": st.column_config.DateColumn("날짜", required=True),
                "치료": st.column_config.SelectboxColumn("치료", options=list(TREAT_CODE), required=True),
                "영수증 칸": st.column_config.SelectboxColumn("영수증 칸", options=list(BILL_CODE)),
            },
        )
        history = [HistoryItem(date=r["날짜"], treatment=TREAT_CODE.get(r["치료"], r["치료"]),
                               billing_category=BILL_CODE.get(r.get("영수증 칸"), r.get("영수증 칸")))
                   for r in rows if r.get("날짜") and r.get("치료")]
    visit = VisitInfo(visit_date=vdate, visit_type=vtype, treatment=treat, cause=cause, body_parts=parts or None,
                      disease=disease, disease_text=mask_pii(disease_text) if disease_text else None, severity=sev,
                      facility_type=fac, cost_krw=int(cost) if cost_known and cost > 0 else None, billing_category=bill,
                      items=extra_items)
    return q, visit, history, filled


# ---------------------------------------------------------------- 근거 짧게 보여 주기
SCOPE_RE = re.compile(r"\s*찾아본 범위: .*?\((?:진료일 [0-9-]+ 기준|진료일 필터 없이)\)\.")  # answer()가 ③에 붙이는 문서 id 목록
SNIPPET_MAX = 220  # 근거 한 개에 처음 보여 줄 글자 수. 나머지는 '원문 전체 보기'로


def _norm(s: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9%]", "", s)


def _sentences(text: str) -> list[str]:
    """조각 글을 문장(또는 표 한 줄)으로 나눈다."""
    out = []
    for line in text.splitlines():
        out += [s.strip() for s in re.split(r"(?<=[다요])\.\s+|(?<=니다)\.?\s+(?=[가-힣\d①-⑳□ㅇ*-])", line) if s.strip()]
    return out


def _bigrams(s: str) -> set[str]:
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _has_quote(ch, quote: str | None) -> bool:
    q = _norm(quote or "")[:30]
    return bool(q) and q in _norm(ch.text)


def pick_chunk(c, quote: str | None, terms: list[str] = ()):
    """인용이 가리키는 조각 하나.

    1) 계산 근거 인용 문장이 든 조각 2) 검색 조각 id(그 조각에 답변 숫자가 하나도 없으면 같은 쪽에서 숫자가 가장 많이 든 조각)
    3) 조항 이름 4) 그 쪽 첫 조각. 답변 흐름은 같은 쪽 인용을 하나로 합치면서 검색 조각을 남겨서, 공제 기준 표 대신
    같은 쪽의 다른 조각이 근거로 붙을 수 있다(예: Q01 5세대 p.97)."""
    found = demo_answer.chunks_for(c.doc_id, c.page_pdf, c.page_pdf_end)
    if not found:
        return None
    hit = next((ch for ch in found if _has_quote(ch, quote)), None)
    if hit:
        return hit
    hits = lambda ch: sum(1 for x in terms if _norm(x) in _norm(ch.text))  # noqa: E731
    if c.chunk_id:
        hit = next((ch for ch in found if ch.chunk_id == c.chunk_id), None)
        if hit:
            best = max(found, key=hits)
            return hit if hits(hit) or not hits(best) else best
    if c.article:
        key = _norm(c.article)
        same = lambda a: a == key or re.match(re.escape(key) + r"(?!\d)", a) or re.match(re.escape(a) + r"(?!\d)", key)  # noqa: E731  Q1 ≠ Q10
        hit = next((ch for ch in found if ch.article and _norm(ch.article) == key), None) \
            or next((ch for ch in found if ch.article and same(_norm(ch.article))), None)
        if hit:
            return hit
    best = max(found, key=hits)
    return best if hits(best) else found[0]


def focus_terms(answer_text: str) -> list[str]:
    """답변 문장 속 숫자(금액·비율·횟수)를 원문 표기로도 찾을 수 있게 바꾼다. 예: 50,000 → 5만원, 40,000 → 4만원."""
    terms = []
    for m in re.finditer(r"(\d[\d,]*)\s*(만\s*원|원|%|회|일)?", answer_text):
        n, unit = int(m.group(1).replace(",", "")), (m.group(2) or "").replace(" ", "")
        if unit == "%" or unit in ("회", "일"):
            terms.append(f"{n}{unit}")
        elif unit == "만원":
            terms.append(f"{n}만원")
        elif n >= 10000 and n % 10000 == 0:  # 원 단위 금액(괄호 안 계산식 숫자 포함)
            terms.append(f"{n // 10000}만원")
        elif 0 < n <= 100 and not unit:  # 계산식의 30·50 같은 비율 숫자
            terms.append(f"{n}%")
    return list(dict.fromkeys(terms))


def _focus(sentence: str, terms: list[str]) -> str:
    """표 한 줄(칸을 ' | '로 나눈 줄)이면 숫자가 든 칸과 맨 앞 항목 이름만 남긴다."""
    if " | " not in sentence:
        return sentence
    cells = [c.strip() for c in sentence.split(" | ")]
    keep = [c for c in cells if any(_norm(t) in _norm(c) for t in terms)]
    if not keep:
        return sentence
    head = cells[0] if cells[0] not in keep else ""
    head = head if len(head) <= 30 else ""  # 긴 머리 칸(의료기관 정의 등)은 뺀다
    return " · ".join(([head] if head else []) + keep)


def _clip(s: str, terms: list[str]) -> str:
    """길면 첫 핵심어가 보이도록 그 앞뒤만 남긴다."""
    if len(s) <= SNIPPET_MAX:
        return s
    pos = min((p for p in (_find(s, t) for t in terms) if p >= 0), default=0)
    start = max(0, min(pos - SNIPPET_MAX // 3, len(s) - SNIPPET_MAX))
    return ("…" if start else "") + s[start:start + SNIPPET_MAX].strip() + "…"


def _find(s: str, term: str) -> int:
    m = re.search(r"\s*".join(map(re.escape, _norm(term))), s)
    return m.start() if m else -1


def key_sentences(text: str, answer_text: str, quote: str | None) -> str:
    """조각에서 핵심 한두 문장만 고른다. 원문 순서 그대로.

    1) 인용 문장(규칙표 근거)이 있으면 그 문장. 2) 없으면 답변 속 숫자(5만원·50%·10회 등)가 든 문장을 먼저,
    그다음 답변과 글자가 많이 겹치는 문장. 표 줄이면 숫자가 든 칸만 남긴다."""
    sents = _sentences(text)
    if not sents:
        return ""
    terms = focus_terms(answer_text)
    if quote:
        q = _norm(quote)[:30]
        idx = [i for i, s in enumerate(sents) if q and q in _norm(s)]
        if idx:
            return _clip(_focus(sents[idx[0]], [quote] + terms), [quote])
    ref = _bigrams(answer_text + " " + (quote or ""))

    def score(i: int) -> float:
        hits = sum(1 for t in terms if _norm(t) in _norm(sents[i]))
        return hits * 10 + len(_bigrams(sents[i]) & ref) / (len(_bigrams(sents[i])) ** 0.5 or 1)

    picked, total = [], 0
    for i in sorted(range(len(sents)), key=lambda i: -score(i))[:2]:
        piece = _focus(sents[i], terms)
        if total + len(piece) > SNIPPET_MAX and picked:
            break
        picked.append((i, piece))
        total += len(piece)
    return _clip(" ".join(p for _, p in sorted(picked)), terms)


def show_citation(c, answer_text: str, key: str, calc_quotes: list[str] = ()) -> None:
    """근거 하나: 제목 한 줄 + 핵심 한두 문장. 조각 전체는 체크했을 때만.

    calc_quotes: 계산 근거(CalcResult.evidence) 중 같은 문서·쪽의 인용 문장. 인용이 없는 검색 조각 인용이어도
    계산에 쓴 기준 문장(예: '5만원과 보장대상 의료비의 50% 중 큰 금액')을 먼저 보여 주려고 넘긴다."""
    doc = demo_answer.documents().get(c.doc_id)
    title = doc.title if doc else c.doc_id
    where = f"인쇄 {c.page_printed}쪽" if c.page_printed else ("" if doc and doc.pages is None else f"PDF {c.page_pdf}쪽")
    head = " · ".join(x for x in (title, where, c.article or "") if x)
    with st.expander(f"근거: {head}"):
        found = demo_answer.chunks_for(c.doc_id, c.page_pdf, c.page_pdf_end)
        quote = c.quote or next((q for q in calc_quotes if any(_has_quote(ch, q) for ch in found)), None)
        ch = pick_chunk(c, quote, focus_terms(answer_text))
        if ch is None:
            if quote:
                st.markdown(f"> {quote}")
            st.caption("이 문서의 원문 조각은 아직 없어요.")
            return
        if ch.article and ch.article != c.article:  # 같은 쪽의 다른 조각(예: 공제금액 표)을 보여 줄 때 어느 칸인지
            st.caption(ch.article)
        st.markdown(f"> {key_sentences(ch.text, answer_text, quote if _has_quote(ch, quote) else None)}")
        if st.checkbox("원문 전체 보기", key=f"full_{key}"):
            st.text(ch.text)


# ---------------------------------------------------------------- 답변
def show_answer(a) -> None:
    st.divider()
    st.subheader("답변")
    held = doc_state(a.doc_id) == "held"
    note = version_notice(a.doc_id)
    if note:  # 금액 보류 판은 계산 사유가 '계산 범위 밖'으로 나와서, 그 대신 이유를 먼저 말한다
        (st.warning if held else st.info)(note)
    status = AMOUNT_STATUS_LABELS[a.shown_status].split(" (")[0]
    if held and a.shown_status != "computed":  # '보상은 되지만 계산하지 않음'은 보류 판에 맞지 않는다(보상 여부도 확인 전)
        st.markdown(f"**금액 상태:** {HELD_STATUS}")
    elif a.shown_status == "computed":
        st.metric("약관상 예상 금액", f"{a.shown_amount_krw:,}원")
    else:
        st.markdown(f"**금액 상태:** {status}")
    if a.ask_back_text:
        st.warning("더 알려 주세요: " + a.ask_back_text)
    for layer in a.layers:
        with st.container(border=True):
            st.markdown(f"**{LAYER_ICON[layer.layer]} {ANSWER_LAYER_LABELS[layer.layer].split(':')[0][2:]}**")
            if held and layer.layer == "policy_amount" and a.shown_status != "computed":
                st.write(HELD_LAYER_TEXT)  # LLM은 보류 사실을 모르고 '규칙표에 없는 항목'으로 써서, 근거만 두고 문장은 바꾼다
            else:
                st.write(SCOPE_RE.sub("", layer.text).strip() if layer.layer == "unknown" else layer.text)
            for i, c in enumerate(layer.citations):
                quotes = [e.quote for e in (a.calc.evidence if a.calc else []) if e.quote and e.doc_id == c.doc_id
                          and e.page_pdf <= (c.page_pdf_end or c.page_pdf) and (e.page_pdf_end or e.page_pdf) >= c.page_pdf]
                show_citation(c, layer.text, key=f"{layer.layer}_{i}", calc_quotes=quotes)
    scope = getattr(a, "search_scope", None)
    if scope and scope.doc_ids_searched:  # CONTRACT 2.x: '확인 불가'의 범위는 남기되, 문서 id 대신 제목으로 접어 둔다
        with st.expander(f"찾아본 자료 {len(scope.doc_ids_searched)}개"):
            docs = demo_answer.documents()
            when = f"진료일 {scope.reference_date:%Y.%m.%d.} 기준으로 그날 적용되는 자료만 찾았어요." if scope.reference_date else ""
            st.caption(when)
            st.markdown("\n".join(f"- {docs[d].title if d in docs else d}" for d in scope.doc_ids_searched))
    st.caption(a.disclaimer)


# ---------------------------------------------------------------- 페이지
def main() -> None:
    st.set_page_config(page_title="실손Check", page_icon="🩺", layout="wide")
    st.title("실손Check")
    st.caption("KB손해보험 실손(4세대 24.01·26.02판, 5세대 26.07판) 통원 치료의 예상 보험금을 약관 근거와 함께 알려 드려요.")

    with st.sidebar:
        st.header("설정")
        mode = st.radio("입력 방식", ["직접 입력", "정답지 예시 불러오기"])
        use_real = real_answer is not None
        if real_answer is not None:  # 평소엔 늘 켜 둔다. 화면 테스트(비용 없이)나 발표 중 OpenAI가 안 될 때만 끈다
            with st.expander("개발용 설정"):
                use_real = st.toggle("검색·LLM 답변 사용", value=True,
                                     help="끄면 OpenAI를 부르지 않고 규칙표 계산만으로 답해요(근거 검색·문장 생성 없음).")
            if not use_real:
                st.warning("검색·LLM 답변이 꺼져 있어요. 규칙표 계산만으로 답해요.")
        if real_answer is None:
            st.info("검색·LLM 답변(answer())이 아직 연결 전이라, 규칙표 계산만으로 답해요.")

    if mode == "정답지 예시 불러오기":
        gold = {g.item_id: g for g in read_jsonl(GOLD, GoldItem)}
        gid = st.selectbox("예시 문항", list(gold), format_func=lambda k: f"{k} · {gold[k].input.question}")
        ui = gold[gid].input
        with st.expander("이 예시의 입력 보기"):
            st.json(ui.model_dump(mode="json", exclude_none=True))
        submitted = st.button("답변 받기", type="primary")
        where = f"gold:{gid}"
    else:
        where = "direct"
        cert = certificate_form()
        pick = select_version(cert, demo_answer.versions()) if cert else None
        label = new_version_label(cert, pick)
        if label:  # 판 목록에 없는 판: 약관을 가져오기 전에는 '지원하지 않는 판'으로 답한다
            agent_panel(cert, label)
        elif pick and pick.status == "ok":
            show_agent_result(pick.doc_id)
            note = version_notice(pick.doc_id)
            if note:
                st.info(note)
        generation = next((v.generation for v in demo_answer.versions() if pick and pick.status == "ok" and v.doc_id == pick.doc_id), None)
        q, visit, history, filled = visit_form(generation)
        submitted = st.button("답변 받기", type="primary")
        ui = None
        if submitted:
            if not q.strip():
                st.error("질문을 적어 주세요.")
                return
            ui = UserInput(question=mask_pii(q.strip()), certificate=cert, visit=visit, history=history, pii_masked=True,
                           filled_from_text=filled)

    if submitted and ui is not None:
        try:
            try:
                a = real_answer(ui, FINAL_CONFIG) if use_real else demo_answer.answer_demo(ui)
            except (CalcNotSupported, RuleTableError):
                # answer()는 계산이 멈추면 그대로 올린다(retrieval/pipeline.py). 화면은 멈추지 않고
                # 임시 흐름으로 '아직 계산하지 않는 경우' 안내를 보여 준다(검색·LLM 없이).
                a = demo_answer.answer_demo(ui)
        except Exception as e:  # noqa: BLE001  화면이 멈추지 않게 오류를 보여 준다
            st.session_state.pop("answer", None)
            st.error(f"답변을 만들다 오류가 났어요: {type(e).__name__}: {e}")
            return
        # '원문 전체 보기' 같은 칸을 누르면 Streamlit이 화면을 처음부터 다시 그린다. 그때 버튼은 눌리지 않은 상태라
        # 답변이 사라지지 않도록, 받은 답변을 세션에 두고 다시 그린다(세션이 끝나면 사라짐, 저장하지 않음).
        st.session_state["answer"] = (where, a)

    saved = st.session_state.get("answer")
    if saved and saved[0] == where:  # 다른 예시 문항으로 바꾸면 이전 답변은 보이지 않게
        show_answer(saved[1])


if __name__ == "__main__":  # streamlit run app/app.py
    main()
