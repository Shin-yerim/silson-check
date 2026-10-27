"""약관 PDF 한 벌에서 세대·쪽 차이·검색 범위를 읽는다 (새 판 자동 등록의 '읽기' 단계).

    python data/policy_layout.py data/raw/약관/KB_실손의료비보장보험_5세대_20260701_25369_메인.pdf
    python data/policy_layout.py --check        팀 약관 3개를 읽어 data/raw/약관_검색범위.csv(손으로 만든 정답)와 비교

- 세대: 본문의 실손 특별약관 제목줄로 가른다. '특별약관1(중증 비급여 실손의료비)【갱신계약】'이 있으면 5세대,
  '비급여 실손의료비【갱신계약】'만 있으면 4세대, 둘 다 없으면 None(1~3세대 등 범위 밖).
- 쪽 차이: 쪽마다 바닥글의 인쇄 쪽 번호와 PDF 쪽 번호의 차이 중 가장 많이 나온 값(PDF - 인쇄).
- 검색 범위: 약관_검색범위.csv의 '포함' 구간과 같은 세 구간을 간지·제목으로 찾는다.
  - 보험금 지급절차·청구서류 안내: '보험금 지급절차 안내'가 있는 쪽부터 '개인신용정보'가 처음 나오는 쪽 앞까지
  - 보통약관: '보통약관' 간지 다음 쪽부터 빈 쪽·다음 간지 앞까지
  - 실손 특별약관: '제1장 비급여 실손의료비 특별약관' 간지 다음 쪽부터 빈 쪽·'제2장 제도성 특별약관' 간지 앞까지.
    5세대는 '특별약관2(비중증 비급여 실손의료비)【갱신계약】' 제목이 있는 쪽에서 특별약관1·2를 나눈다.
- 표지에서 보종(상품코드)·판 이름·상품명을 읽는다(예: 보종 25369, (26.07), KB손보 실손의료비보장보험(무배당)(26.07)).
  메타데이터와 맞는지 대조하고, 문서·판 목록 칸을 채울 때 쓴다(data/register_policy.py).
"""

import argparse
import csv
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

from chunk_policy import POLICY_DIR, RANGES_CSV, PolicyDoc, doc_id_from_filename  # noqa: E402
from policy_pdf import FOOTER_TOP  # noqa: E402

SEPARATOR_CHARS = 30  # 이보다 글이 짧은 쪽은 간지(제목면)나 빈 쪽이다
G5_SPECIAL1 = re.compile(r"특별약관1\(중증 비급여 실손의료비\)\s*【갱신계약】")
G5_SPECIAL2 = re.compile(r"특별약관2\(비중증 비급여 실손의료비\)\s*【갱신계약】")
G4_SPECIAL = re.compile(r"(?<!중증 )비급여 실손의료비\s*【갱신계약】")
CLAIM_START = "보험금 지급절차 안내"
CLAIM_END = "개인신용정보"
MAIN_SEPARATOR = re.compile(r"^보통약관$")
SPECIAL_SEPARATOR = re.compile(r"제1장 비급여 실손의료비 특별약관$")
COVER_CODE = re.compile(r"보종\s*(\d{5})")
COVER_LABEL = re.compile(r"\(무배당\)\s*\((\d{2}\.\d{2})\)")
COVER_NAME = re.compile(r"^(KB손보\s*\S+)\s*\n\s*(\(무배당\)\s*\(\d{2}\.\d{2}\))", re.M)  # 'KB손보 실손의료비보장보험' / '(무배당)(26.07)'


@dataclass
class PolicyLayout:
    pdf: Path
    generation: int | None             # 4·5, 범위 밖이면 None
    page_offset: int                   # PDF 쪽 - 인쇄 쪽
    product_code: str | None           # 표지의 보종
    version_label: str | None          # 표지의 판 이름(26.07)
    product_name: str | None = None    # 표지의 상품명: KB손보 실손의료비보장보험(무배당)(26.07)
    ranges: list[tuple[int, int, str]] = field(default_factory=list)  # (PDF 시작, 끝, 구간 이름), 검색 포함 구간만
    problems: list[str] = field(default_factory=list)

    @property
    def doc_id(self) -> str | None:
        if not (self.generation and self.version_label):
            return None
        return f"KB_{self.generation}G_{self.version_label.replace('.', '')}"

    def policy_doc(self) -> PolicyDoc:
        """chunk_policy.chunk_doc()에 그대로 넣을 수 있는 문서 정보. 읽기에 문제가 있으면 멈춘다."""
        if self.problems or not self.doc_id:
            raise ValueError(f"{self.pdf.name}: 등록할 수 없어요 - {'; '.join(self.problems) or '세대·판 이름 모름'}")
        return PolicyDoc(self.doc_id, self.generation, self.version_label, self.pdf, list(self.ranges))


def _read_pages(pdf) -> tuple[list[str], list[int | None]]:
    """쪽마다 (글, 바닥글의 인쇄 쪽 번호). 표지·목차·간지는 바닥글 번호가 없다."""
    texts, printed = [], []
    for pg in pdf.pages:
        texts.append(pg.extract_text() or "")
        foot = [w["text"] for w in pg.extract_words() if w["top"] >= FOOTER_TOP]
        num = next((t for t in foot if re.fullmatch(r"\d{1,3}", t)), None)
        printed.append(int(num) if num else None)
    return texts, printed


def detect_generation(texts: list[str]) -> int | None:
    body = "\n".join(texts)
    if G5_SPECIAL1.search(body) and G5_SPECIAL2.search(body):
        return 5
    if G4_SPECIAL.search(body):
        return 4
    return None


def page_offset(printed: list[int | None]) -> tuple[int, float]:
    """(가장 많이 나온 PDF-인쇄 차이, 그 차이를 보인 쪽의 비율). 바닥글에 쪽 번호가 없는 쪽(표지·간지)은 뺀다."""
    diffs = Counter(no - num for no, num in enumerate(printed, 1) if num is not None)
    if not diffs:
        return 0, 0.0
    best, n = diffs.most_common(1)[0]
    return best, n / sum(diffs.values())


def _is_separator(text: str) -> bool:
    return len(text.strip()) < SEPARATOR_CHARS


def _block_end(texts: list[str], start: int) -> int:
    """start쪽(1부터)부터 이어지는 본문의 마지막 쪽: 빈 쪽·간지 바로 앞."""
    p = start
    while p < len(texts) and not _is_separator(texts[p]):  # texts[p]는 p+1쪽
        p += 1
    return p


def find_ranges(texts: list[str], printed: list[int | None], generation: int) -> tuple[list[tuple[int, int, str]], list[str]]:
    problems: list[str] = []
    ranges: list[tuple[int, int, str]] = []
    pages = list(enumerate(texts, 1))

    # 목차(2~3쪽)와 '보험약관 이해하기'(∙보험금 지급절차 안내) 쪽에도 같은 말이 줄 가운데에 있어서,
    # 바닥글에 쪽 번호가 있는 본문 쪽 중 그 말로 시작하는 줄이 있는 쪽을 찾는다
    claim = next((no for no, t in pages if printed[no - 1] is not None
                  and any(ln.strip().startswith(CLAIM_START) for ln in t.splitlines())), None)
    if claim is None:
        problems.append(f"'{CLAIM_START}' 쪽을 못 찾았어요")
    else:
        end = next((no - 1 for no, t in pages if no > claim and CLAIM_END in t), None)
        if end is None:
            problems.append(f"청구서류 안내 끝('{CLAIM_END}' 앞 쪽)을 못 찾았어요")
        else:
            ranges.append((claim, end, "보험금 지급절차·청구서류 안내"))

    def after_separator(pat: re.Pattern, what: str) -> int | None:
        seps = [no for no, t in pages if _is_separator(t) and pat.search(t.strip().splitlines()[-1] if t.strip() else "")]
        if len(seps) != 1:
            problems.append(f"{what} 간지가 {len(seps)}개예요(1개여야 함)")
            return None
        return seps[0] + 1

    main = after_separator(MAIN_SEPARATOR, "'보통약관'")
    if main:
        ranges.append((main, _block_end(texts, main), "보통약관 (급여 실손의료비)"))

    special = after_separator(SPECIAL_SEPARATOR, "'제1장 비급여 실손의료비 특별약관'")
    if special:
        end = _block_end(texts, special)
        if generation == 5:
            sp2 = next((no for no in range(special, end + 1) if G5_SPECIAL2.search(texts[no - 1])), None)
            if sp2 is None:
                problems.append("5세대인데 특별약관2 제목 쪽을 못 찾았어요")
            else:
                ranges += [(special, sp2 - 1, "특별약관1 (중증 비급여 실손의료비)"),
                           (sp2, end, "특별약관2 (비중증 비급여 실손의료비)")]
        else:
            ranges.append((special, end, "특별약관: 비급여 실손의료비 (3대비급여 포함)"))
    return ranges, problems


def read_layout(pdf_path: Path) -> PolicyLayout:
    pdf_path = Path(pdf_path)
    with pdfplumber.open(pdf_path) as pdf:
        texts, printed = _read_pages(pdf)
    offset, share = page_offset(printed)
    cover = texts[0] if texts else ""
    code, label = COVER_CODE.search(cover), COVER_LABEL.search(cover)
    name = COVER_NAME.search(cover)
    layout = PolicyLayout(pdf_path, detect_generation(texts), offset,
                          code.group(1) if code else None, label.group(1) if label else None,
                          name.group(1) + name.group(2).replace(" ", "") if name else None)
    if layout.generation is None:
        layout.problems.append("4·5세대 실손 특별약관 제목이 없어요(1~3세대 등 범위 밖)")
        return layout
    if share < 0.9:
        layout.problems.append(f"쪽 차이 {offset}이 바닥글 쪽 번호의 {share:.0%}에서만 맞아요")
    layout.ranges, problems = find_ranges(texts, printed, layout.generation)
    layout.problems += problems
    return layout


def csv_answer(pdf_name: str) -> tuple[int, int, list[tuple[int, int]]]:
    """약관_검색범위.csv에서 그 PDF의 (세대, 쪽 차이, 포함 구간 [(시작, 끝)])."""
    with open(RANGES_CSV, encoding="utf-8-sig", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["약관 파일"].strip() == pdf_name]
    inc = sorted((int(r["PDF 시작쪽"]), int(r["PDF 끝쪽"])) for r in rows if r["검색 포함"].strip() == "포함")
    return int(rows[0]["세대"]), int(rows[0]["쪽 차이(PDF-인쇄)"]), inc


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf", nargs="*", help="읽을 약관 PDF")
    ap.add_argument("--check", action="store_true", help="팀 약관 3개를 읽어 약관_검색범위.csv와 비교")
    args = ap.parse_args(argv)
    paths = [Path(p) for p in args.pdf] or (sorted(POLICY_DIR.glob("*.pdf")) if args.check else [])
    if not paths:
        ap.error("PDF 경로를 주거나 --check를 붙여요")
    bad = 0
    for p in paths:
        lay = read_layout(p)
        print(f"{p.name}\n  doc_id {lay.doc_id} · {lay.generation}세대 · 판 {lay.version_label} · 보종 {lay.product_code}"
              f" · 쪽 차이 {lay.page_offset:+d}\n  상품명 {lay.product_name}")
        for s, e, name in lay.ranges:
            print(f"  PDF {s:3d}~{e:3d} (인쇄 {s - lay.page_offset}~{e - lay.page_offset})  {name}")
        for prob in lay.problems:
            print("  문제:", prob)
        bad += bool(lay.problems)
        if args.check:
            gen, off, inc = csv_answer(p.name)
            got = sorted((s, e) for s, e, _ in lay.ranges)
            same = (lay.generation, lay.page_offset, got) == (gen, off, inc)
            if doc_id_from_filename(p.name)[0] != lay.doc_id:
                same = False
            print("  약관_검색범위.csv와", "같음" if same else f"다름 (csv: {gen}세대, 쪽 차이 {off:+d}, {inc})")
            bad += not same
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
