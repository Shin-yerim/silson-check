"""약관 자동 수집 에이전트 흐름 (화면·연결 담당, CONTRACT.md 3장 끝·4.12).

    run_agent(certificate, pdf=None) → AgentRun

판 고르기가 OOS_VERSION(목록에 없는 판)일 때 화면이 부른다. 순서:
  fetching        약관 PDF 가져오기: 올린 PDF가 있으면 accept_uploaded_pdf, 없으면 fetch_policy_pdf (agent/fetch.py)
  registering     읽기·등록: register_policy(fetched) → 새 문서 id (data/register.py, 데이터 담당)
  checking_rules  규칙 자동 확인: draft_rules(doc_id) → 걸린 rule_id 목록 (rules/draft.py, 규칙 담당)
  → ready(모두 통과, 금액까지) / amount_on_hold(걸린 줄 있음, 근거·주의점만) / failed(어느 단계에서 멈춤)

등록·규칙 함수는 담당자가 만들기 전까지 없을 수 있다. 그때는 그 단계에서 failed로 끝나고 '준비 중'이라고 알린다.
시험·화면 미리보기용으로 register·check_rules를 바꿔 끼울 수 있다(가짜 함수).
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import AgentRun, Certificate  # noqa: E402
from data.versions import version_label as label_of  # noqa: E402
from agent.fetch import FetchError, accept_uploaded_pdf, fetch_policy_pdf  # noqa: E402

STEP_NAMES = {"fetching": "약관 가져오기", "registering": "약관 등록", "checking_rules": "계산 규칙 확인"}


# 등록 함수(data/register.py)가 읽는 칸. 그 밖의 칸(insurer·pages·fetched_at)을 넘기면 '모르는 칸'으로 멈춘다.
REGISTER_FIELDS = ("product_name", "version_label", "product_code", "sale_from", "sale_to", "source_url", "source")


def _default_register(fetched):
    try:
        from data.register import RegisterError, register_policy  # 데이터 담당
    except ImportError as e:
        raise NotImplementedError("약관 등록 기능(data/register.py)이 아직 준비 중이에요") from e
    meta = {k: getattr(fetched, k) for k in REGISTER_FIELDS}
    meta["file"] = str((ROOT / fetched.file).resolve())  # 저장소 기준 경로를 절대 경로로(실행 위치와 무관하게)
    try:
        return register_policy(meta)
    except RegisterError as e:  # 이유 목록을 화면에 그대로 보인다
        raise RuntimeError("; ".join(getattr(e, "problems", None) or [str(e)])) from e


def _default_check(doc_id):
    try:
        from rules.draft import draft_rules  # 규칙 담당
    except ImportError as e:
        raise NotImplementedError("계산 규칙 확인 기능(rules/draft.py)이 아직 준비 중이에요") from e
    return draft_rules(doc_id)


def _failed_rules(result) -> list[str]:
    """규칙 확인 결과 → 걸린 rule_id 목록. rules/draft.py의 DraftCheck(passed·flagged)와 단순 목록을 모두 받는다."""
    if result is None:
        return []
    if hasattr(result, "passed"):
        if result.passed:
            return []
        ids = [getattr(f, "rule_id", None) or getattr(f, "source_id", None) for f in getattr(result, "flagged", [])]
        ids = [i for i in ids if i] or [str(f.reason).upper() for f in getattr(result, "version_flags", [])]  # 판 확인(조항 추가 등)
        return ids or ["VERSION_CHECK"]
    return list(result)


def run_agent(certificate: Certificate, pdf=None, *, register: Callable | None = None, check_rules: Callable | None = None,
              fetch: Callable | None = None, on_update: Callable[[AgentRun], None] | None = None) -> AgentRun:
    """증권의 판 약관을 가져와 등록하고 규칙을 자동 확인한다. 단계마다 on_update(AgentRun)를 부른다(화면 진행 표시)."""
    fetch = fetch or fetch_policy_pdf  # 시험에서는 네트워크 없이 가짜로 바꿔 끼운다
    register = register or _default_register
    check_rules = check_rules or _default_check
    label = label_of(certificate.product_name) if certificate and certificate.product_name else None
    if not label:
        return AgentRun(version_label="00.00", stage="failed", updated_at=datetime.now(),
                        message="증권 상품명에 판 표시(예: (25.10))가 없어 어떤 약관을 가져올지 정할 수 없어요.")
    state = {"version_label": label}

    def update(stage: str, **fields) -> AgentRun:
        state.update(fields)
        run = AgentRun(stage=stage, updated_at=datetime.now(), **state)
        if on_update:
            on_update(run)
        return run

    stage = "fetching"
    try:
        update(stage)
        fetched = accept_uploaded_pdf(pdf, certificate) if pdf is not None else fetch(certificate.product_name, label)
        stage = "registering"
        update(stage, fetched=fetched)
        doc_id = register(fetched)
        stage = "checking_rules"
        update(stage, doc_id=doc_id)
        failed = _failed_rules(check_rules(doc_id))
    except (FetchError, NotImplementedError) as e:
        return update("failed", message=str(e))
    except Exception as e:  # noqa: BLE001  화면이 멈추지 않게 어느 단계에서 멈췄는지 남긴다
        return update("failed", message=f"{STEP_NAMES[stage]} 중 오류가 났어요({type(e).__name__}: {e})")
    if failed:
        return update("amount_on_hold", failed_rules=failed,
                      message=f"새 약관의 계산 규칙 {len(failed)}줄이 기존 판과 달라 금액은 확인 뒤에 계산해요. 약관 근거와 주의점은 답해요.")
    return update("ready", message="새로 들여온 약관이에요. 계산 규칙은 자동 확인만 된 상태예요.")
