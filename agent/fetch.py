"""약관 자동 수집 에이전트 1단계: 약관 PDF 가져오기 (화면·연결 담당, CONTRACT.md 3장 끝·4.12).

    accept_uploaded_pdf(source, certificate)   사용자가 올린 약관 PDF → FetchedPolicy
    fetch_policy_pdf(product_name, version_label)   KB 상품공시실에서 찾아 내려받기 → FetchedPolicy
    python agent/fetch.py --list | 26.05           PC에서 판 목록 보기 / 한 판 받아 보기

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


# ---------------------------------------------------------------------------
# KB손해보험 상품공시실 (10/27 탐색: agent/explore_kb.py 기록으로 확인)
#   상품목록 검색  POST /CG802030001.ec  goodsNm=상품명(EUC-KR)  → 판마다 한 줄(판매중지여부·보험종류·상품코드·상품명)
#   상품 상세     POST /CG802030002.ec  bojongNo=상품코드, bojongSeq=1 → 판매시작일·판매종료일·보험약관/사업방법서/상품요약서 링크
#   PDF          GET  /CG802030003.ec?fileNm={상품코드}_1_1.pdf  (_1_1 보험약관, _1_2 사업방법서, _1_3 상품요약서)
#   26.02판(25091)을 이 주소로 받은 파일이 팀 드라이브 파일과 바이트까지 같았다(sha256 431fed342afbf3b6…).
# 공개 공시 페이지만 쓴다(로그인·개인정보 없음). 요청은 판 하나에 3번(검색·상세·PDF)이다.
# ---------------------------------------------------------------------------
KB_BASE = "https://www.kbinsure.co.kr"
KB_PRODUCT = "KB손보 실손의료비보장보험(무배당)"
KB_TIMEOUT = 30
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) silsoncheck-agent/0.1 (LG CNS KG education project)"  # HTTP 머리글은 영문만(latin-1)
_TR_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_LIST_LABEL_RE = re.compile(r"KB손보\s*실손의료비보장보험\s*\(무배당\)\s*\((\d{2})\.(\d{1,2})\)")  # 간편가입·노후실손은 다른 상품
_CODE_RE = re.compile(r"(?<!\d)(\d{5})(?!\d)")
_SEQ_RE = re.compile(r"['\"](\d{5})['\"]\s*,\s*['\"](\d{1,3})['\"]")


class _KB:
    """쿠키를 이어 쓰는 작은 HTTP 클라이언트(표준 라이브러리만). 공시실은 EUC-KR로 주고받는다."""

    def __init__(self, base: str = KB_BASE):
        import http.cookiejar
        import urllib.request

        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.opener.addheaders = [("User-Agent", _UA), ("Accept-Language", "ko-KR,ko;q=0.9")]
        self.started = False

    def _open(self, path: str, form: dict | None = None) -> bytes:
        import urllib.parse

        if not self.started:  # 세션 쿠키를 먼저 받는다(목록 화면 GET)
            self.started = True
            self._open("/CG802030001.ec")
        data = urllib.parse.urlencode(form, encoding="euc-kr").encode("ascii") if form is not None else None
        try:
            with self.opener.open(self.base + path, data=data, timeout=KB_TIMEOUT) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001  네트워크·차단은 화면에 '직접 올려 주세요'로 안내한다
            raise FetchError(f"KB 상품공시실에 연결하지 못했어요({type(e).__name__}). 약관 PDF를 직접 올려 주세요.") from e

    def html(self, path: str, form: dict | None = None) -> str:
        return self._open(path, form).decode("euc-kr", errors="replace")

    def pdf(self, path: str) -> bytes:
        return self._open(path)


def _text(cell_html: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", cell_html)).strip()


def parse_list(html: str) -> list[dict]:
    """상품목록 검색 결과 → [{version_label, product_code, bojong_seq, on_sale}]. 실손의료비보장보험(무배당) 줄만."""
    out = []
    for row in _TR_RE.findall(html):
        text = _text(row)
        m = _LIST_LABEL_RE.search(text)
        code = _CODE_RE.search(text)
        if not (m and code) or "판매" not in text:
            continue
        seq = next((s for c, s in _SEQ_RE.findall(row) if c == code.group(1)), "1")
        out.append({"version_label": f"{m.group(1)}.{int(m.group(2)):02d}", "product_code": code.group(1),
                    "bojong_seq": seq, "on_sale": "판매중지" not in text})
    return out


def parse_detail(html: str) -> dict:
    """상품 상세 → {sale_from, sale_to, policy_path}. 판매 기간은 표의 8자리 날짜 두 개, 약관은 '보험약관' 링크."""
    from datetime import date as _date

    i = html.find("판매시작일")
    body = html[i:] if i >= 0 else html
    dates = re.findall(r">\s*(\d{8})\s*<", body)[:2]
    link = re.search(r'href="([^"]*fileNm=[^"]*_1_1\.pdf)"', body) or re.search(r'href="([^"]*fileNm=[^"]+\.pdf)"[^>]*>\s*<img[^>]*보험약관', body)
    to_date = lambda s: _date(int(s[:4]), int(s[4:6]), int(s[6:]))  # noqa: E731
    return {"sale_from": to_date(dates[0]) if dates else None, "sale_to": to_date(dates[1]) if len(dates) > 1 else None,
            "policy_path": link.group(1) if link else None}


def list_versions(client: _KB | None = None) -> list[dict]:
    """공시실에 있는 실손의료비보장보험(무배당) 판 목록. 쪽이 나뉘어 있으면 새 줄이 없을 때까지 다음 쪽을 본다(최대 5쪽)."""
    client = client or _KB()
    form = {"devonTargetRow": "1", "devonOrderBy": "", "gubun": "k", "goodsNm": KB_PRODUCT, "onsaleYn": " ", "bojongNo": "",
            "bojongSeq": "", "search_onsale_yn": " ", "search_bojong_no": "", "search_gubun": "k", "search_goods_nm": KB_PRODUCT}
    seen: dict[str, dict] = {}
    first_html = ""
    for page in range(5):
        form["devonTargetRow"] = str(page * 10 + 1)
        html = client.html("/CG802030001.ec", form)
        first_html = first_html or html
        rows = parse_list(html)
        new = [r for r in rows if r["product_code"] not in seen]
        if not new:
            break
        seen.update({r["product_code"]: r for r in new})
    if not seen:
        try:  # 화면 모양이 바뀌었는지 볼 수 있게 받은 HTML을 커밋되지 않는 폴더에 남긴다
            dump = ROOT / "private" / "kb_explore" / "list_parse_failed.html"
            dump.parent.mkdir(parents=True, exist_ok=True)
            dump.write_text(first_html, encoding="utf-8")
        except OSError:
            pass
        raise FetchError("KB 상품공시실 상품목록에서 실손의료비보장보험을 찾지 못했어요. 약관 PDF를 직접 올려 주세요.")
    return sorted(seen.values(), key=lambda r: r["version_label"])


def fetch_policy_pdf(product_name: str, version_label: str, raw_dir: Path = RAW_DIR, client: _KB | None = None,
                     now: datetime | None = None) -> FetchedPolicy:
    """KB 상품공시실에서 그 판의 보험약관 PDF를 찾아 내려받는다. 판 목록 검색 → 상세(판매 기간) → PDF.

    받은 PDF는 표지로 판을 다시 확인한다(공시 목록과 표지가 다르면 멈춤). 저장은 accept_uploaded_pdf와 같은 규칙."""
    client = client or _KB()
    hit = next((r for r in list_versions(client) if r["version_label"] == version_label), None)
    if hit is None:
        raise FetchError(f"KB 상품공시실에 {version_label}판 실손의료비보장보험이 없어요. 증권의 상품명을 확인해 주세요.")
    detail = parse_detail(client.html("/CG802030002.ec", {
        "devonTargetRow": "1", "devonOrderBy": "", "gubun": "k", "goodsNm": "", "onsaleYn": "", "bojongNo": hit["product_code"],
        "bojongSeq": hit["bojong_seq"], "search_onsale_yn": " ", "search_bojong_no": "", "search_gubun": "k",
        "search_goods_nm": KB_PRODUCT}))
    path = detail["policy_path"] or f"/CG802030003.ec?fileNm={hit['product_code']}_1_1.pdf"
    path = path if path.startswith("/") else "/" + path
    data = client.pdf(path)
    if not data.startswith(b"%PDF"):
        raise FetchError(f"{version_label}판 약관 파일을 받지 못했어요(PDF가 아님). 약관 PDF를 직접 올려 주세요.")
    cover = read_cover(data)
    if cover["version_label"] != version_label:
        raise FetchError(f"받은 약관 표지는 {cover['version_label']}판이라 {version_label}판과 달라요. 약관 PDF를 직접 올려 주세요.")
    saved = _store(data, version_label, cover["product_code"] or hit["product_code"], raw_dir)
    return FetchedPolicy(product_name=cover["product_name"], version_label=version_label,
                         product_code=cover["product_code"] or hit["product_code"], sale_from=detail["sale_from"],
                         sale_to=detail["sale_to"], file=_relative(saved), pages=cover["pages"], source="kb_site",
                         source_url=KB_BASE + path, fetched_at=now or datetime.now())


if __name__ == "__main__":  # PC에서 확인: python agent/fetch.py --list  /  python agent/fetch.py 26.05
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        for r in list_versions():
            print(f"{r['version_label']}  {r['product_code']}  {'판매중' if r['on_sale'] else '판매중지'}")
    elif len(sys.argv) > 1:
        f = fetch_policy_pdf(f"{KB_PRODUCT}({sys.argv[1]})", sys.argv[1])
        print(f.model_dump_json(indent=2))
    else:
        print("사용법: python agent/fetch.py --list   또는   python agent/fetch.py 26.05")
