"""증권 읽기: 증권 PDF에서 4항목(상품명·가입일·담보·가입금액)만 읽는다 (CONTRACT.md 4.4).

    from data.certificate import read_certificate
    read = read_certificate(uploaded_file)      # 경로·bytes·파일 객체(Streamlit UploadedFile) 모두 됨
    read.missing                                 # 증권에서 못 읽은 칸. 예: ['product_name', 'contract_date']
    cert = read.to_certificate(product_name=..., contract_date=...)   # 못 읽은 칸은 화면 양식 값으로 채움

    python data/certificate.py [증권.pdf]       읽은 값을 보여 준다(기본: 팀 증권 개인정보 제거본)

- 개인정보는 읽지 않는다. 이름·주민번호·증권번호·주소 칸은 Certificate에 아예 없고, 이 코드도 그 글자를 찾지 않는다.
- 올린 파일은 메모리에서만 읽고 저장하지 않는다. 원본 증권은 private/에만 둔다.
- 증권에 없는 값은 짐작하지 않고 비워 둔 뒤 missing에 적는다. 팀 증권은 보장내용 8쪽만 남긴 파일이라 상품명·가입일이 없다.
- 읽는 곳(팀 증권 기준): 왼쪽 '보상종목' 칸의 담보 이름, 가운데 '가입금액' 칸의 금액,
  오른쪽 '※ 가입금액 ①5천만원의 경우 : …(통원 회당 20만원)' 줄의 통원 한도.
"""

import io
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Certificate, CoverageItem  # noqa: E402

TEAM_CERT = ROOT / "data/raw/KB_실손의료비보장보험_5세대_20260701_25369_증권_개인정보제거.pdf"

NAME_X_MAX = 140      # 이 왼쪽은 '보상종목'(담보 이름) 칸
AMOUNT_X = (140, 185)  # '가입금액' 칸
TEXT_X_MIN = 185      # 이 오른쪽은 '보상하는 내용' 칸
NAME_GAP = 14         # 가입금액 줄 위아래로 이만큼 안의 담보 이름 조각을 한 이름으로 묶는다

AMOUNT_RE = re.compile(r"^(\d[\d,]*억)?(\d[\d,]*천)?(\d[\d,]*백)?(\d[\d,]*십)?(\d[\d,]*)?만?원$")

# 담보 이름(띄어쓰기 없앤 것)에 든 말 → 담보 코드. 위에서부터 먼저 맞는 것을 쓴다('비중증'이 '중증'을 품어서 순서가 중요).
COVERAGE_NAMES = [
    ("비중증자기공명", "nonsevere_mri"),
    ("비중증상해비급", "nonsevere_injury_nonbenefit"),
    ("비중증질병비급", "nonsevere_disease_nonbenefit"),
    ("중증3대비급여", "severe_three_nonbenefit"),
    ("중증상해비급여", "severe_injury_nonbenefit"),
    ("중증질병비급여", "severe_disease_nonbenefit"),
    ("3대비급여", "three_nonbenefit"),
    ("상해비급여", "injury_nonbenefit"),
    ("질병비급여", "disease_nonbenefit"),
    ("상해급여", "injury_benefit"),
    ("질병급여", "disease_benefit"),
]

PRODUCT_RE = re.compile(r"(KB손보실손의료비보장보험(?:\(무배당\))?\(\d{2}\.\d{1,2}\))")
DATE_RES = [  # 계약일: '계약일 2026.07.29', '계약일자 : 2026-07-29', '보험기간 2026년 07월 29일 ~'
    re.compile(r"(?:계약일자?|가입일자?)[:：]?(\d{4})[.\-/년](\d{1,2})[.\-/월](\d{1,2})"),
    re.compile(r"보험기간[:：]?(\d{4})[.\-/년](\d{1,2})[.\-/월](\d{1,2})일?~"),
]
REJOIN_RE = re.compile(r"재가입일자?[:：]?(\d{4})[.\-/년](\d{1,2})[.\-/월](\d{1,2})")


@dataclass
class CertificateRead:
    """증권에서 읽은 값. 못 읽은 칸은 None이고 missing에 이름이 적힌다."""

    insurer: str | None = None
    product_name: str | None = None
    contract_date: date | None = None
    rejoin_date: date | None = None
    coverages: list[CoverageItem] = field(default_factory=list)
    unknown_coverages: list[str] = field(default_factory=list)  # 담보 코드로 못 바꾼 담보 이름(증권에 찍힌 그대로)

    @property
    def missing(self) -> list[str]:
        """화면 양식으로 받아야 할 칸. 재가입일은 없는 게 보통이라 넣지 않는다."""
        names = [("insurer", self.insurer), ("product_name", self.product_name), ("contract_date", self.contract_date)]
        out = [n for n, v in names if v is None]
        if not self.coverages:
            out.append("coverages")
        return out

    def to_certificate(self, **form) -> Certificate:
        """읽은 값에 화면 양식 값(form)을 더해 Certificate를 만든다. 증권에서 읽은 값이 있으면 그 값을 쓴다.

        증권 파일에서 온 기록이라 source='upload', masked=True다(개인정보 칸을 읽지 않음).
        """
        values = {
            "insurer": self.insurer or form.get("insurer"),
            "product_name": self.product_name or form.get("product_name"),
            "contract_date": self.contract_date or form.get("contract_date"),
            "rejoin_date": self.rejoin_date or form.get("rejoin_date"),
            "coverages": self.coverages or form.get("coverages"),
        }
        if not values["insurer"]:
            raise ValueError("보험사를 증권에서 못 읽었어요. 화면 양식의 insurer 값을 넘겨 주세요")
        return Certificate(**values, source="upload", masked=True)


def korean_amount(s: str) -> int | None:
    """'5천만원'·'3백50만원'·'2백만원'·'20만원'·'1억원' → 원 단위 정수. 금액 모양이 아니면 None."""
    s = re.sub(r"\s+", "", s)
    m = AMOUNT_RE.match(s)
    if not m or not any(m.groups()):
        return None
    eok, cheon, baek, sip, rest = (int(g.rstrip("억천백십").replace(",", "")) if g else 0 for g in m.groups())
    man = cheon * 1000 + baek * 100 + sip * 10 + rest
    unit = 10_000 if "만" in s else 1
    return eok * 100_000_000 + man * unit


def coverage_code(printed: str) -> str | None:
    key = re.sub(r"[\s()（）]", "", printed)
    return next((code for word, code in COVERAGE_NAMES if word in key), None)


def _open(source):
    if isinstance(source, (str, Path)):
        return pdfplumber.open(source)
    if isinstance(source, (bytes, bytearray)):
        return pdfplumber.open(io.BytesIO(source))
    if hasattr(source, "getvalue"):  # Streamlit UploadedFile, BytesIO
        return pdfplumber.open(io.BytesIO(source.getvalue()))
    return pdfplumber.open(source)


def _date(m) -> date | None:
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _outpatient_cap(words: list[dict], amount_word: str, top: float) -> tuple[int | None, str | None]:
    """가입금액 아래 '①5천만원의 경우 : …(통원 회당 20만원)' 줄에서 통원 한도와 기준(1회당·1일당)을 읽는다."""
    want = re.sub(r"\s+", "", amount_word) + "의경우"
    for w in words:
        t = w["text"]
        if w["x0"] >= TEXT_X_MIN and w["top"] > top - 2 and want in t:
            m = re.search(r"통원(회당|일당|1회당|1일당)(\d[\d,]*만원)", t)
            if m:
                return korean_amount(m.group(2)), "per_day" if "일" in m.group(1) else "per_visit"
    return None, None


def read_header(text: str, out: CertificateRead) -> CertificateRead:
    """증권 글 전체에서 보험사·상품명·계약일·재가입일을 찾는다. 증권 글자층은 띄어쓰기가 없어 공백을 지우고 찾는다."""
    full = re.sub(r"\s+", "", text)
    if "KB손해보험" in full or "KB손보" in full:
        out.insurer = "KB손해보험"
    m = PRODUCT_RE.search(full)
    if m:
        out.product_name = m.group(1).replace("KB손보", "KB손보 ", 1)  # 판 목록 표기: 'KB손보 실손의료비보장보험(무배당)(26.07)'
    for rx in DATE_RES:
        m = rx.search(full)
        if m and _date(m):
            out.contract_date = _date(m)
            break
    m = REJOIN_RE.search(full)
    if m:
        out.rejoin_date = _date(m)
    return out


def read_certificate(source=TEAM_CERT) -> CertificateRead:
    with _open(source) as pdf:
        pages = [(p.extract_words(keep_blank_chars=False), p.extract_text() or "") for p in pdf.pages]
    out = read_header("".join(t for _, t in pages), CertificateRead())

    seen = set()
    for words, _ in pages:
        amounts = [w for w in words if AMOUNT_X[0] <= w["x0"] < AMOUNT_X[1] and korean_amount(w["text"])]
        for a in amounts:
            parts = sorted((w for w in words if w["x0"] < NAME_X_MAX and abs(w["top"] - a["top"]) <= NAME_GAP
                            and w["text"] not in ("보상종목",)), key=lambda w: (w["top"], w["x0"]))
            printed = "".join(w["text"] for w in parts)
            code = coverage_code(printed)
            if code is None:
                out.unknown_coverages.append(printed or a["text"])
                continue
            if code in seen:
                continue
            seen.add(code)
            cap, basis = _outpatient_cap(words, a["text"], a["top"])
            out.coverages.append(CoverageItem(code=code, printed_name=printed, annual_limit_krw=korean_amount(a["text"]),
                                              outpatient_cap_krw=cap, outpatient_cap_basis=basis))
    return out


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else TEAM_CERT
    r = read_certificate(path)
    print(f"보험사 {r.insurer} / 상품명 {r.product_name} / 계약일 {r.contract_date} / 재가입일 {r.rejoin_date}")
    for c in r.coverages:
        cap = f"통원 {c.outpatient_cap_krw:,}원({c.outpatient_cap_basis})" if c.outpatient_cap_krw else "통원 한도 없음"
        print(f"  {c.code:30} {c.annual_limit_krw:>12,}원  {cap:24} ← {c.printed_name}")
    if r.unknown_coverages:
        print("  담보 코드로 못 바꾼 이름:", r.unknown_coverages)
    print("못 읽은 칸(화면 양식으로 받기):", r.missing or "없음")
