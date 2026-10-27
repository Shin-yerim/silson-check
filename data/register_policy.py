"""새 약관 판 PDF를 조각·문서 목록·판 목록에 등록한다 (새 판 자동 등록의 '등록' 단계).

    python data/register_policy.py data/raw/약관/<새 PDF>                    미리보기: 읽은 값·등록할 줄·점검 결과 (파일은 그대로)
    python data/register_policy.py data/raw/약관/<새 PDF> --write            실제로 등록
    python data/register_policy.py <PDF> --sale-from 2025-10-01 --sale-to 2025-12-31 --source-url https://... --write

- 읽기는 policy_layout.py(세대·쪽 차이·검색 범위·표지), 조각은 chunk_policy.chunk_doc()를 그대로 쓴다.
- 새 판은 supported=false로 넣는다. 규칙표 원문 대조가 끝나기 전에는 금액을 계산하지 않는다(10/27 회의).
  coverages_offered는 같은 세대 기존 판 중 가장 최근 판의 값을 쓴다.
- 판매 기간·출처 URL은 PDF에 없어 메타데이터(수집 단계)에서 받는다. 없으면 비워 둔다.
  메타데이터 모양은 아직 정하지 않았다. 지금은 product_name·version_label·product_code·sale_from·sale_to·source_url
  을 받고, 표지에서 읽은 값과 다르면 등록하지 않는다(제안).
- data/raw/약관_검색범위.csv에는 검색 포함 구간만 덧붙인다. chunk_policy.py를 다시 돌려도 같은 조각이 나오게.
- 등록 전에 점검한다(조각 id 규칙, 검색 쪽 빠짐, 깨진 글자, 기록 모양). 문제가 하나라도 있으면 아무 파일도 바꾸지 않는다.
"""

import argparse
import csv
import io
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

import pdfplumber  # noqa: E402

from chunk_policy import OUT_PATH, RANGES_CSV, chunk_doc, doc_id_from_filename  # noqa: E402
from policy_layout import PolicyLayout, read_layout  # noqa: E402
from policy_pdf import BROKEN_PARA_MARK  # noqa: E402
from schemas import Chunk, PolicyVersion, SourceDoc, read_jsonl, write_jsonl  # noqa: E402

DOCUMENTS = ROOT / "data/processed/documents.json"
VERSIONS = ROOT / "data/processed/policy_versions.json"
META_FIELDS = ("product_name", "version_label", "product_code", "sale_from", "sale_to", "source_url")
ID_RE = re.compile(r"^(?P<doc>[A-Z0-9_]+)-p(?P<page>\d{3})-(?P<seq>\d{2})$")
DOUBLED = re.compile(r"([가-힣])\1\1")  # 겹쳐 찍힌 굵은 글자가 합쳐지지 않은 것(예: 세세세)


@dataclass
class Paths:
    """등록이 읽고 쓰는 파일. 테스트는 임시 폴더의 사본을 넘긴다."""
    chunks: Path = OUT_PATH
    documents: Path = DOCUMENTS
    versions: Path = VERSIONS
    ranges_csv: Path = RANGES_CSV
    root: Path = ROOT


@dataclass
class Registration:
    layout: PolicyLayout
    doc: SourceDoc | None = None
    version: PolicyVersion | None = None
    chunks: list[Chunk] = field(default_factory=list)
    csv_rows: list[list[str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    written: bool = False


def _read_json(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, rows: list[dict]):
    """원래 파일의 줄 끝(CRLF/LF)과 마지막 줄바꿈을 그대로 따른다. 바뀐 줄만 diff에 나오게."""
    old = path.read_bytes() if path.exists() else b""
    text = json.dumps(rows, ensure_ascii=False, indent=2)
    if old.endswith(b"\n"):
        text += "\n"
    if b"\r\n" in old:
        text = text.replace("\n", "\r\n")
    path.write_bytes(text.encode("utf-8"))


def _replace(rows: list[dict], new: dict, after_layer: str | None = None) -> list[dict]:
    """같은 doc_id 줄은 그 자리에서 바꾸고, 없으면 같은 층의 마지막 줄 뒤에 넣는다."""
    out = [r for r in rows]
    for i, r in enumerate(out):
        if r["doc_id"] == new["doc_id"]:
            out[i] = new
            return out
    last = max((i for i, r in enumerate(out) if after_layer is None or r.get("layer") == after_layer), default=len(out) - 1)
    return out[:last + 1] + [new] + out[last + 1:]


def check_chunks(doc_id: str, chunks: list[Chunk], ranges: list[tuple[int, int, str]]) -> list[str]:
    """새 판 조각 점검: id 규칙, 검색 쪽 빠짐·범위 밖 쪽, 남은 깨진 항 번호, 합쳐지지 않은 겹친 글자."""
    problems = []
    if not chunks:
        return [f"{doc_id}: 조각이 하나도 없어요"]
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        problems.append("조각 id가 겹쳐요")
    for c in chunks:
        m = ID_RE.match(c.chunk_id)
        if not m or m["doc"] != doc_id or int(m["page"]) != c.page_pdf:
            problems.append(f"{c.chunk_id}: id가 {{doc_id}}-p{{쪽}}-{{순번}} 규칙과 달라요")
        if BROKEN_PARA_MARK in c.text:
            problems.append(f"{c.chunk_id}: 깨진 항 번호(U+F000)가 남아 있어요")
        if DOUBLED.search(c.text):
            problems.append(f"{c.chunk_id}: 같은 글자가 세 번 겹쳐요({DOUBLED.search(c.text).group(0)})")
    covered = {p for c in chunks for p in range(c.page_pdf, (c.page_pdf_end or c.page_pdf) + 1)}
    want = {p for s, e, _ in ranges for p in range(s, e + 1)}
    if want - covered:
        problems.append(f"조각이 없는 검색 대상 쪽 {sorted(want - covered)}")
    if covered - want:
        problems.append(f"검색 범위 밖 쪽의 조각 {sorted(covered - want)}")
    return problems


def _latest_same_generation(versions: list[dict], generation: int, doc_id: str) -> dict | None:
    same = [v for v in versions if v["generation"] == generation and v["doc_id"] != doc_id]
    return max(same, key=lambda v: v["version_label"], default=None)


def plan(pdf: Path, meta: dict | None = None, paths: Paths = Paths(), layout: PolicyLayout | None = None,
         replace: bool = False) -> Registration:
    """파일을 바꾸지 않고 등록할 내용과 점검 결과를 만든다."""
    pdf = Path(pdf).resolve()
    meta = {k: v for k, v in (meta or {}).items() if v not in (None, "")}
    unknown = set(meta) - set(META_FIELDS)
    lay = layout or read_layout(pdf)
    reg = Registration(lay)
    if unknown:
        reg.problems.append(f"모르는 메타데이터 칸 {sorted(unknown)}")
    reg.problems += lay.problems
    if reg.problems:
        return reg
    try:
        rel = pdf.relative_to(paths.root.resolve()).as_posix()
    except ValueError:
        rel = None
    if rel is None or not rel.startswith("data/raw/"):
        reg.problems.append(f"약관 PDF는 data/raw/ 안에 둬요(AGENTS 3번): {pdf}")
        return reg
    # chunk_policy.py는 파일 이름에서 doc_id를 만든다. 다시 돌려도 같은 판이 되게 이름 규칙을 지킨다
    try:
        name_id = doc_id_from_filename(pdf.name)[0]
    except ValueError:
        name_id = None
    if name_id != lay.doc_id:
        reg.problems.append(f"파일 이름이 규칙(KB_실손의료비보장보험_{lay.generation}세대_YYYYMMDD_보종_….pdf)과 달라요"
                            f"(이름으로는 {name_id}, 표지로는 {lay.doc_id})")
    for k, got in (("product_code", lay.product_code), ("version_label", lay.version_label), ("product_name", lay.product_name)):
        if k in meta and str(meta[k]) != got:
            reg.problems.append(f"메타데이터 {k}={meta[k]!r}가 표지의 {got!r}와 달라요")

    docs, versions = _read_json(paths.documents), _read_json(paths.versions)
    if not replace and any(d["doc_id"] == lay.doc_id for d in docs + versions):
        reg.problems.append(f"{lay.doc_id}는 이미 목록에 있어요(다시 등록하려면 --replace)")
    base = _latest_same_generation(versions, lay.generation, lay.doc_id)
    if base is None:
        reg.problems.append(f"{lay.generation}세대 기존 판이 없어 coverages_offered를 정할 수 없어요")
    if reg.problems:
        return reg

    with pdfplumber.open(pdf) as f:
        n_pages = len(f.pages)
    today = date.today().isoformat()
    try:
        reg.doc = SourceDoc(doc_id=lay.doc_id, title=f"{lay.product_name} 약관", layer="policy", issuer="KB손해보험",
                            file=rel, source_url=meta.get("source_url"), pages=n_pages, page_offset=lay.page_offset,
                            note=f"{today} 자동 등록(register_policy.py). 원문 대조 전")
        merged: list[list[int]] = []
        for s, e, _ in lay.ranges:
            if merged and s == merged[-1][1] + 1:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        reg.version = PolicyVersion(
            doc_id=lay.doc_id, product_name=lay.product_name, version_label=lay.version_label, generation=lay.generation,
            product_code=lay.product_code, sale_from=meta.get("sale_from"), sale_to=meta.get("sale_to"), supported=False,
            search_pages=[{"start": s, "end": e} for s, e in merged], coverages_offered=base["coverages_offered"],
            note=f"{today} 자동 등록. 규칙표 원문 대조 전이라 지원하지 않는 판(담보 목록은 {base['doc_id']} 값)")
    except ValueError as e:
        reg.problems.append(f"기록 모양이 약속과 달라요: {e}")
        return reg

    reg.chunks = chunk_doc(lay.policy_doc())
    reg.problems += check_chunks(lay.doc_id, reg.chunks, lay.ranges)
    reg.csv_rows = [[pdf.name, str(lay.generation), str(lay.page_offset), name, str(s - lay.page_offset),
                     str(e - lay.page_offset), str(s), str(e), "포함", f"{today} 자동 등록(policy_layout.py)"]
                    for s, e, name in lay.ranges]
    return reg


def write(reg: Registration, paths: Paths = Paths()):
    """점검을 통과한 등록 내용을 네 파일에 쓴다. 같은 doc_id가 있으면 바꾼다."""
    if reg.problems or not reg.doc:
        raise ValueError("점검에 문제가 있어 등록하지 않아요: " + "; ".join(reg.problems))
    doc_id = reg.doc.doc_id
    old = read_jsonl(paths.chunks, Chunk) if paths.chunks.exists() else []
    kept = [c for c in old if c.doc_id != doc_id]
    last = max((i for i, c in enumerate(kept) if c.layer == "policy"), default=-1)
    write_jsonl(paths.chunks, kept[:last + 1] + reg.chunks + kept[last + 1:])
    _write_json(paths.documents, _replace(_read_json(paths.documents), reg.doc.model_dump(mode="json", exclude_none=True), "policy"))
    _write_json(paths.versions, _replace(_read_json(paths.versions), reg.version.model_dump(mode="json", exclude_none=True)))

    raw = paths.ranges_csv.read_bytes()
    nl = "\r\n" if b"\r\n" in raw else "\n"
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    pdf_name = reg.layout.pdf.name
    rows = [rows[0]] + [r for r in rows[1:] if r and r[0].strip() != pdf_name] + reg.csv_rows
    buf = io.StringIO()
    csv.writer(buf, lineterminator=nl).writerows(rows)
    paths.ranges_csv.write_bytes(buf.getvalue().encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"))
    reg.written = True


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("pdf")
    for k in META_FIELDS:
        ap.add_argument("--" + k.replace("_", "-"), dest=k)
    ap.add_argument("--write", action="store_true", help="실제로 등록(없으면 미리보기)")
    ap.add_argument("--replace", action="store_true", help="이미 있는 판을 다시 등록")
    args = ap.parse_args(argv)
    meta = {k: getattr(args, k) for k in META_FIELDS}
    reg = plan(Path(args.pdf), meta, replace=args.replace)
    lay = reg.layout
    print(f"{Path(args.pdf).name}\n  {lay.doc_id} · {lay.generation}세대 · 판 {lay.version_label} · 보종 {lay.product_code}"
          f" · 쪽 차이 {lay.page_offset:+d} · 상품명 {lay.product_name}")
    for s, e, name in lay.ranges:
        print(f"  검색 PDF {s}~{e}  {name}")
    if reg.version:
        print(f"  조각 {len(reg.chunks)}개 (표 {sum(c.chunk_type == 'table' for c in reg.chunks)}개) · supported=false"
              f" · 담보 {len(reg.version.coverages_offered)}개 · 판매 {reg.version.sale_from}~{reg.version.sale_to}")
    for p in reg.problems:
        print("  문제:", p)
    if reg.problems:
        print("문제가 있어 등록하지 않았어요.")
        return 1
    if not args.write:
        print("미리보기만 했어요. 실제로 등록하려면 --write를 붙여요.")
        return 0
    write(reg)
    print(f"등록했어요: {OUT_PATH.name}·{DOCUMENTS.name}·{VERSIONS.name}·{RANGES_CSV.name}."
          " 다음: python data/check_chunks.py, python schemas.py")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
