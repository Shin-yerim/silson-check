"""판 고르기: 증권(Certificate)으로 약관 판을 고른다 (CONTRACT.md 5장).

    from data.versions import select_version
    pick = select_version(cert)            # 판 목록은 data/processed/policy_versions.json에서 읽는다
    pick = select_version(cert, versions)  # 판 목록을 직접 넘겨도 된다

    python data/versions.py                팀 정답 30문항의 증권으로 고른 판을 정답과 나란히 보여 준다

사용자는 자기 세대를 몰라도 된다. 세대·판은 질문 문장이 아니라 증권(상품명·계약일)으로만 정한다.
가까운 판으로 대신 답하지 않는다: 못 고르면 되묻고, 목록에 없거나 지원하지 않는 판이면 범위 밖으로 돌려준다.
"""

import json
import re
import sys
from datetime import date
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Certificate, PolicyVersion, VersionPick  # noqa: E402

VERSIONS_PATH = ROOT / "data/processed/policy_versions.json"

# 4세대 실손 시작일. 판 목록에 1~3세대 판(판매 기간)을 아직 못 넣어서, 판 목록으로 못 고르고
# 계약일이 이보다 앞서면 1~3세대로 본다 (CONTRACT.md 5장 4번·10장 15번, 10/23 팀 결정)
GEN4_START = date(2021, 7, 1)

# 상품명 끝의 판 표시. 예: 'KB손보 실손의료비보장보험(무배당)(26.02)' → '26.02'
LABEL_RE = re.compile(r"\((\d{2})\.(\d{1,2})\)")


@lru_cache(maxsize=1)
def load_versions(path: str = str(VERSIONS_PATH)) -> tuple[PolicyVersion, ...]:
    with open(path, encoding="utf-8") as f:
        return tuple(PolicyVersion.model_validate(v) for v in json.load(f))


def _compact(s: str | None) -> str:
    """띄어쓰기를 무시하고 비교한다. 표지는 '보장보험 (무배당)', CSV·증권은 '보장보험(무배당)'처럼 달라서."""
    return re.sub(r"\s+", "", s or "")


def is_kb(insurer: str | None) -> bool:
    s = _compact(insurer).upper()
    return s.startswith("KB") or s.startswith("케이비")


def version_label(product_name: str | None) -> str | None:
    """상품명에서 판 이름(YY.MM)을 꺼낸다. 여러 개면 마지막 것. '(26.2)'처럼 달이 한 자리여도 '26.02'로 맞춘다."""
    found = LABEL_RE.findall(product_name or "")
    if not found:
        return None
    yy, mm = found[-1]
    return f"{yy}.{int(mm):02d}"


def _same_line(product_name: str | None, v: PolicyVersion) -> bool:
    """상품 계열이 같은지. 상품명이 없으면(양식에 계약일만 넣은 경우) 같다고 본다."""
    return not product_name or _compact(v.line) in _compact(product_name)


def _found(v: PolicyVersion, matched_by: str) -> VersionPick:
    if v.supported:
        return VersionPick(status="ok", doc_id=v.doc_id, matched_by=matched_by)
    reason = "OOS_GENERATION" if v.generation <= 3 else "OOS_VERSION"
    return VersionPick(status="unsupported", doc_id=v.doc_id, matched_by=matched_by, reason=reason)


def select_version(cert: Certificate | None, versions=None) -> VersionPick:
    """증권으로 판을 고른다. 순서는 CONTRACT.md 5장과 같다.

    1. 증권이 없거나 상품명·계약일이 모두 없음 → ask, ASK_CERTIFICATE
    2. KB손해보험이 아님 → not_found, OOS_INSURER
    3. 상품명에 판 이름이 있으면 그 판 (matched_by=label)
       - 목록에 없거나 지원하지 않는 판 → unsupported, OOS_VERSION (1~3세대 판이면 OOS_GENERATION)
    4. 판 이름이 없으면 계약일(재가입했으면 최근 재가입일)이 판매 기간에 드는 판 (matched_by=sale_period)
    5. 그래도 없고 그 날짜가 2021-07-01 이전 → unsupported, OOS_GENERATION
    6. 그래도 못 고르면 → ask, ASK_VERSION_LABEL (가까운 판을 짐작하지 않음)
    """
    versions = list(versions) if versions is not None else list(load_versions())

    if cert is None or (not _compact(cert.product_name) and cert.contract_date is None and cert.rejoin_date is None):
        return VersionPick(status="ask", ask_back=["ASK_CERTIFICATE"])
    if not is_kb(cert.insurer):
        return VersionPick(status="not_found", reason="OOS_INSURER")
    kb = [v for v in versions if is_kb(v.insurer) and _same_line(cert.product_name, v)]

    label = version_label(cert.product_name)
    if label:
        v = next((v for v in kb if v.version_label == label), None)
        if v is None:
            return VersionPick(status="unsupported", reason="OOS_VERSION")
        return _found(v, "label")

    d = cert.rejoin_date or cert.contract_date
    if d is not None:
        v = next((v for v in kb if v.sale_from and v.sale_to and v.sale_from <= d <= v.sale_to), None)
        if v is not None:
            return _found(v, "sale_period")
        if d < GEN4_START:
            return VersionPick(status="unsupported", reason="OOS_GENERATION")
    return VersionPick(status="ask", ask_back=["ASK_VERSION_LABEL"])


if __name__ == "__main__":
    from schemas import GoldItem, read_jsonl

    for g in read_jsonl(ROOT / "eval/gold/gold_team_v0.jsonl", GoldItem):
        pick = select_version(g.input.certificate)
        cert = g.input.certificate
        shown = pick.doc_id if pick.status == "ok" else (pick.reason or ",".join(pick.ask_back))
        want = g.expected.doc_id or g.expected.reason or ",".join(g.expected.must_ask)
        print(f"{g.item_id} {pick.status:11} {shown or '':16} 정답 {want or '':16} | "
              f"{cert.product_name if cert else '(증권 없음)'} {cert.contract_date if cert else ''}")
