"""실손Check API의 일(웹 프레임워크와 무관). api/main.py(FastAPI)가 이 함수들을 그대로 부른다.

FastAPI 없이도 import·테스트할 수 있게 나눠 둔다(api/test_api.py). 화면 규칙은 Streamlit 화면과 같은 app/core.py를 쓴다.
"""

from __future__ import annotations

import sys
import threading
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    AGENT_STAGE_LABELS, AMOUNT_STATUS_LABELS, ANSWER_LAYER_LABELS, BILLING_LABELS, BODY_PART_LABELS, CAUSE_LABELS,
    COVERAGE_LABELS, DISEASE_LABELS, FACILITY_LABELS, SEVERITY_LABELS, TREATMENT_LABELS, AgentRun, Certificate, GoldItem,
    UserInput, mask_pii, read_jsonl,
)
from app import core, demo_answer  # noqa: E402
from data.certificate import read_certificate  # noqa: E402
from data.versions import select_version  # noqa: E402


class ServiceError(ValueError):
    """사용자에게 그대로 보일 수 있는 한국어 이유(API는 400으로 돌려준다)."""


# ---------------------------------------------------------------- 코드표·판 목록·예시
def meta() -> dict:
    """화면 양식에 쓸 코드표(코드 → 한국어 이름). 화면이 코드 이름을 따로 적지 않게 여기서 준다."""
    return {
        "coverage": COVERAGE_LABELS, "treatment": TREATMENT_LABELS, "cause": CAUSE_LABELS, "body_part": BODY_PART_LABELS,
        "disease": DISEASE_LABELS, "severity": SEVERITY_LABELS, "facility": FACILITY_LABELS, "billing": BILLING_LABELS,
        "amount_status": AMOUNT_STATUS_LABELS, "answer_layer": ANSWER_LAYER_LABELS, "agent_stage": AGENT_STAGE_LABELS,
        "llm_available": core.real_answer is not None,
    }


def versions() -> list[dict]:
    """판 목록(상품명 고르기용). 새로 들여온 판이면 안내 한 줄도 함께."""
    return [{"doc_id": v.doc_id, "product_name": v.product_name, "version_label": v.version_label,
             "generation": v.generation, "supported": v.supported, "coverages_offered": list(v.coverages_offered),
             "sale_from": v.sale_from, "sale_to": v.sale_to, "state": core.doc_state(v.doc_id),
             "notice": core.version_notice(v.doc_id)} for v in demo_answer.versions()]


def examples() -> list[dict]:
    """팀 정답 30문항의 입력(화면의 '정답지 예시 불러오기'). 정답 값은 주지 않는다."""
    return [{"item_id": g.item_id, "question": g.input.question, "input": g.input.model_dump(mode="json")}
            for g in read_jsonl(core.GOLD, GoldItem)]


# ---------------------------------------------------------------- 증권·판
def read_certificate_pdf(data: bytes) -> dict:
    """올린 증권 PDF를 읽는다(data/certificate.py). 파일은 저장하지 않는다."""
    try:
        read = read_certificate(data)
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"증권을 읽지 못했어요({type(e).__name__}). 직접 입력해 주세요.") from e
    if not read.coverages:
        raise ServiceError("증권에서 담보를 찾지 못했어요. 보장내용(보상종목·가입금액) 쪽이 든 증권인지 확인하거나 직접 입력해 주세요.")
    cert = read.to_certificate(insurer="KB손해보험")
    return {"certificate": cert.model_dump(mode="json"), "unknown_coverages": list(read.unknown_coverages),
            "missing": read.missing()}


def version_for(cert: Certificate) -> dict:
    """증권으로 판을 고른다. 판 목록에 없는 4세대 이후 KB 실손 판이면 fetch_label(가져올 판 이름)을 준다."""
    pick = select_version(cert, demo_answer.versions())
    v = next((v for v in demo_answer.versions() if pick.status == "ok" and v.doc_id == pick.doc_id), None)
    return {"pick": pick.model_dump(mode="json"), "generation": v.generation if v else None,
            "fetch_label": core.new_version_label(cert, pick),
            "state": core.doc_state(pick.doc_id) if v else None, "notice": core.version_notice(pick.doc_id) if v else None}


def form_certificate(product_name: str | None = None, insurer: str | None = None, contract_date: date | None = None,
                     coverages: list[str] | None = None, cap_krw: int | None = None, read: Certificate | None = None) -> dict:
    """화면 양식 → Certificate + 판 고르기 결과. Streamlit 화면의 증권 칸과 같은 규칙이에요.
    - read(올린 증권에서 읽은 값)가 있으면 담보·한도는 그대로, 상품명·가입일은 비었을 때만 양식 값으로 채워요.
    - 없으면 상품명·가입일로 판을 찾고, 담보를 안 고르면(None) 그 판의 담보 전체, 한도는 기본 20만 원이에요.
    상품명도 가입일도 없으면 certificate=None(판을 아직 못 정함)."""
    insurer = (insurer or "").strip() or "KB손해보험"
    product_name = (product_name or "").strip() or None
    pick_cert = Certificate(insurer=insurer, product_name=product_name, contract_date=contract_date, source="form", masked=True)
    pick = select_version(pick_cert, demo_answer.versions()) if (product_name or contract_date) else None
    v = next((v for v in demo_answer.versions() if pick and pick.status == "ok" and v.doc_id == pick.doc_id), None)
    if read is not None:
        data = read.model_dump()
        data["product_name"] = data.get("product_name") or product_name
        data["contract_date"] = data.get("contract_date") or contract_date
        data["insurer"] = data.get("insurer") or insurer
        cert = Certificate.model_validate(data)
    elif not product_name and contract_date is None:
        return {"certificate": None, "version": None, "default_coverages": []}
    else:
        codes = list(v.coverages_offered) if (coverages is None and v) else list(coverages or [])
        cap = core.DEFAULT_CAP_KRW if cap_krw is None else cap_krw
        cert = Certificate(insurer=insurer, product_name=product_name, contract_date=contract_date,
                           coverages=core.form_coverages(codes, cap, v.generation if v else None), source="form", masked=True)
    return {"certificate": cert.model_dump(mode="json"), "version": version_for(cert),
            "default_coverages": list(v.coverages_offered) if v else []}


def hints(question: str | None = None, disease_text: str | None = None, treatment: str | None = None,
          visit_date: date | None = None) -> dict:
    """양식 도움말: 치료로 정해지는 영수증 칸(급여·비급여)과 질문 속 단순 피로 신호. 판정은 하지 않고 사용자가 확인한다."""
    billing, why = core.billing_default(treatment, visit_date)
    sig = None
    if core.fatigue_signal is not None and ((question or "").strip() or (disease_text or "").strip()):
        s = core.fatigue_signal(mask_pii(question or ""), mask_pii(disease_text) if disease_text else None)
        if s is not None:
            sig = {"kind": s[0], "disease_code": s[1], "matched": list(dict.fromkeys(s[2]))}
    return {"billing_default": billing, "billing_reason": why, "fatigue": sig}


# ---------------------------------------------------------------- 답변
def _mask(obj):
    """질문·질환명 문장의 개인정보를 가린다(AGENTS 4번: LLM에 보내기 전에). 화면이 이미 가렸어도 서버에서 한 번 더."""
    if isinstance(obj, dict):
        return {k: (mask_pii(v) if k in ("question", "disease_text") and isinstance(v, str) else _mask(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_mask(x) for x in obj]
    return obj


def masked_input(ui: UserInput) -> UserInput:
    data = _mask(ui.model_dump(mode="json"))
    data["pii_masked"] = True
    return UserInput.model_validate(data)


def fill_item_billing(ui: UserInput) -> UserInput:
    """같은 날 다른 치료 줄의 영수증 칸이 비었으면 치료로 정해지는 값(비급여 주사·체외충격파 등)으로 채운다.
    Streamlit 화면의 '같은 날 다른 치료' 표와 같은 규칙. 치료로 못 정하면 비워 둔다(계산이 되묻는다)."""
    vdate = ui.visit.visit_date
    items = [it if it.billing_category or not it.treatment else
             it.model_copy(update={"billing_category": core.billing_default(it.treatment, vdate)[0]}) for it in ui.visit.items]
    return ui.model_copy(update={"visit": ui.visit.model_copy(update={"items": items})})


def answer(ui: UserInput, use_llm: bool = True, auto_item_billing: bool = False) -> dict:
    """3층 답변(화면이 그대로 그릴 모양). 계산이 멈추면 계산만 흐름으로 답한다(app/core.py get_answer).
    auto_item_billing: 화면 양식에서 온 입력이면 True(같은 날 치료 줄의 빈 영수증 칸 채움). 정답 예시는 그대로 보낸다."""
    ui = fill_item_billing(ui) if auto_item_billing else ui
    a = core.get_answer(masked_input(ui), use_llm)
    out = core.answer_view(a)
    out["used_llm"] = bool(use_llm and core.real_answer is not None)
    out["breakdown"] = breakdown(ui, a)
    return out


def breakdown(ui: UserInput, a) -> dict | None:
    """계산서 한 장: 낸 진료비 → 공제 → (통원 한도로 줄어든 금액) → 예상 금액. 모두 계산 코드가 낸 값의 뺄셈이에요(LLM 아님).
    같은 날 여러 치료(items)는 치료마다 공제가 달라 한 줄로 못 그리니 None(식만 보여 줘요)."""
    calc = getattr(a, "calc", None)
    cost = ui.visit.cost_krw
    if calc is None or calc.amount_status != "computed" or calc.deductible_krw is None or not cost or ui.visit.items:
        return None
    cut = cost - calc.deductible_krw - calc.amount_krw
    return {"cost_krw": cost, "deductible_krw": calc.deductible_krw, "cap_cut_krw": cut if cut > 0 else 0,
            "amount_krw": calc.amount_krw, "formula": calc.formula,
            "coverage": COVERAGE_LABELS.get(calc.coverage, calc.coverage) if calc.coverage else None}


# ---------------------------------------------------------------- 새 판 약관 가져오기 (agent/)
class AgentJobs:
    """약관 가져오기를 뒤에서 돌리고, 화면은 job_id로 진행 단계를 묻는다(1~2분 걸려서).

    한 번에 하나만 돌린다: 등록·규칙 확인이 data/processed·rules 파일을 쓰기 때문이다. 메모리에만 두고 저장하지 않는다."""

    def __init__(self, run: Callable | None = None, on_done: Callable[[], None] | None = None):
        self._run = run
        self._on_done = on_done or core.reload_data
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._busy = threading.Lock()

    def start(self, cert: Certificate, pdf: bytes | None = None, wait: bool = False) -> str:
        if not self._busy.acquire(blocking=False):
            raise ServiceError("다른 약관을 가져오는 중이에요. 끝난 뒤 다시 눌러 주세요.")
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[job_id] = {"job_id": job_id, "done": False, "steps": [], "run": None, "started_at": datetime.now()}
        t = threading.Thread(target=self._work, args=(job_id, cert, pdf), daemon=True)
        t.start()
        if wait:  # 테스트용
            t.join()
        return job_id

    def _update(self, job_id: str, run: AgentRun) -> None:
        with self._lock:
            job = self._jobs[job_id]
            job["run"] = run
            if run.stage in ("fetching", "registering", "checking_rules") and run.stage not in job["steps"]:
                job["steps"].append(run.stage)

    def _work(self, job_id: str, cert: Certificate, pdf: bytes | None) -> None:
        try:
            run_agent = self._run
            if run_agent is None:
                from agent.run import run_agent
            try:
                run = run_agent(cert, pdf=pdf, on_update=lambda r: self._update(job_id, r))
            except Exception as e:  # noqa: BLE001  run_agent는 실패를 AgentRun(failed)로 돌려주지만, 혹시 몰라
                run = AgentRun(version_label=(self.get(job_id).get("run") or {}).get("version_label") or "00.00",
                               stage="failed", updated_at=datetime.now(), message=f"약관을 가져오다 오류가 났어요({type(e).__name__}: {e})")
            self._update(job_id, run)
            if run.stage in ("ready", "amount_on_hold"):
                self._on_done()  # 판 목록에 새 판이 들어왔으니 캐시를 비운다
        finally:
            with self._lock:
                self._jobs[job_id]["done"] = True
            self._busy.release()

    def get(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise KeyError(job_id)
            run = job["run"]
            return {"job_id": job_id, "done": job["done"], "steps": [{"stage": s, "label": AGENT_STAGE_LABELS[s]} for s in job["steps"]],
                    "run": run.model_dump(mode="json") if run else None,
                    "stage_label": AGENT_STAGE_LABELS[run.stage] if run else None}
