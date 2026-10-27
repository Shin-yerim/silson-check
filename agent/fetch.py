"""약관 자동 수집 에이전트 1단계: 약관 PDF 가져오기 (화면·연결 담당, CONTRACT.md 3장 끝·4.12).

    accept_uploaded_pdf(source, certificate)   사용자가 올린 약관 PDF → FetchedPolicy
    fetch_policy_pdf(product_name, version_label)   KB 상품공시실에서 찾아 내려받기 → FetchedPolicy (준비 중)

- 판·상품코드는 PDF 표지에서 읽는다(표지 1쪽: '보종 25091', 'KB손보 실손의료비보장보험', '(무배당)(26.02)').
  증권이 있으면 증권 상품명의 판과 표지의 판이 같은지 확인하고, 다르면 FetchError로 멈춘다.
- 저장: data/raw/약관/. 이미 같은 파일(내용이 같은 PDF)이 있으면 새로 쓰지 않고 그 경로를 쓴다(팀 PDF로 시험할 때 중복 방지).
  새 파일 이름: KB_실손의료비보장보험_판{YYMM}_{보종}_수집.pdf (세대·판매 시작일은 이 단계에서 모름. 등록 단계가 판별)
- 개인정보: 약관은 공개 문서라 개인정보가 없다. 증권 원본은 여기 오지 않는다(증권은 상품명만 본다).
"""

from __future__ import annotations

import hashlib
import io
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Certificate, FetchedPolicy  # noqa: E402
from data.versions import version_label as label_of  # noqa: E402

RAW_DIR = ROOT / "data" / "raw" / "약관"
CODE_RE = re.compile(r"보종\s*(\d{4,6})")
NAME_RE = re.compile(r"(KB손보\s*실손의료비보장보험)\s*(\(무배당\))?\s*\((\d{2})\.(\d{1,2})\)")


class FetchError(RuntimeError):
    """가져오기를 멈춘 이유. 메시지는 화면에 그대로 보여 줄 수 있게 쓴다."""


def _read(source) -> bytes:
    """경로·bytes·Streamlit UploadedFile을 모두 bytes로."""
    if isinstance(source, (bytes, bytearray)):
        return bytes(source)
    if hasattr(source, "getvalue"):
        return source.getvalue()
    return Path(source).read_bytes()


def read_cover(data: bytes) -> dict:
    """표지(1쪽)에서 상품명·판·보종 코드, 그리고 쪽 수를 읽는다. 못 읽은 칸은 None."""
    import pdfplumber

    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = len(pdf.pages)
            cover = " ".join((pdf.pages[i].extract_text() or "") for i in range(min(2, pages)))
    except Exception as e:  # noqa: BLE001  PDF가 아니거나 깨진 파일
        raise FetchError(f"PDF를 열 수 없어요({type(e).__name__}). 약관 PDF 파일이 맞는지 확인해 주세요.") from e
    text = re.sub(r"\s+", " ", cover)
    m = NAME_RE.search(text)
    code = CODE_RE.search(text)
    label = f"{m.group(3)}.{int(m.group(4)):02d}" if m else None
    name = f"KB손보 실손의료비보장보험(무배당)({label})" if m else None
    return {"product_name": name, "version_label": label, "product_code": code.group(1) if code else None, "pages": pages}


def _store(data: bytes, label: str, code: str | None, raw_dir: Path) -> Path:
    """data/raw/약관/에 저장. 내용이 같은 파일이 이미 있으면 그 경로."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    for f in sorted(raw_dir.glob("*.pdf")):
        if hashlib.sha256(f.read_bytes()).hexdigest() == digest:
            return f
    path = raw_dir / f"KB_실손의료비보장보험_판{label.replace('.', '')}_{code or '코드모름'}_수집.pdf"
    path.write_bytes(data)
    return path


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def accept_uploaded_pdf(source, certificate: Certificate | None = None, raw_dir: Path = RAW_DIR,
                        now: datetime | None = None) -> FetchedPolicy:
    """사용자가 올린 약관 PDF를 받아 FetchedPolicy로. 표지를 못 읽거나 증권과 판이 다르면 FetchError."""
    data = _read(source)
    cover = read_cover(data)
    if not cover["version_label"]:
        raise FetchError("PDF 표지에서 'KB손보 실손의료비보장보험(무배당)(YY.MM)'을 찾지 못했어요. KB 실손 약관 PDF가 맞는지 확인해 주세요.")
    want = label_of(certificate.product_name) if certificate and certificate.product_name else None
    if want and want != cover["version_label"]:
        raise FetchError(f"올린 약관은 {cover['version_label']}판인데 증권은 {want}판이에요. 증권과 같은 판의 약관을 올려 주세요.")
    path = _store(data, cover["version_label"], cover["product_code"], raw_dir)
    return FetchedPolicy(product_name=cover["product_name"], version_label=cover["version_label"],
                         product_code=cover["product_code"], file=_relative(path), pages=cover["pages"],
                         source="upload", fetched_at=now or datetime.now())


def fetch_policy_pdf(product_name: str, version_label: str, raw_dir: Path = RAW_DIR) -> FetchedPolicy:
    """KB 상품공시실에서 그 판 약관 PDF를 찾아 내려받는다. (준비 중: 사이트 구조 확인 뒤 만든다)

    그 전까지는 FetchError를 내서, 화면이 '약관 PDF를 직접 올려 주세요'로 안내하게 한다."""
    raise FetchError(f"{version_label}판 약관 자동 수집은 아직 준비 중이에요. KB손해보험 상품공시실에서 약관 PDF를 받아 직접 올려 주세요.")
