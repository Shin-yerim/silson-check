"""새 약관 판 PDF를 조각·문서 목록·판 목록에 등록한다 (약관 자동 수집 에이전트의 ② 읽고 등록).

    python data/register.py <PDF>                    미리보기: 읽은 값·등록할 줄·점검 결과 (파일은 그대로)
    python data/register.py <PDF> --write            실제로 등록
    python data/register.py <PDF> --sale-from 2025-10-01 --sale-to 2025-12-31 --source-url https://... --write

에이전트 총괄 함수(agent/run.py)는 register_policy(가져온 약관 정보 FetchedPolicy)를 부르고 새 doc_id를 돌려받는다.
등록할 수 없으면 RegisterError를 내고(이유는 .problems), 그때는 아무 파일도 바꾸지 않는다.
- FetchedPolicy를 그대로 받는다(dict·dataclass도 됨). 칸 목록은 schemas.py의 FetchedPolicy에서 읽는다.
  file은 저장소 기준 경로(data/raw/약관/…)면 저장소 맨 위에서 찾는다. insurer는 KB손해보험이어야 하고,
  pages는 PDF 쪽수와 같아야 한다. fetched_at은 목록 메모에 남긴다.

- 읽기는 policy_layout.py(세대·쪽 차이·검색 범위·표지), 조각은 chunk_policy.chunk_doc()를 그대로 쓴다.
- 새 판은 supported=true로 넣는다(10/27 팀 정리 ③). 규칙표 줄은 규칙 담당의 자동 확인을 통과한 판만 들어오고,
  규칙 줄이 없는 판은 계산이 '계산하지 않음 + 근거·주의점'으로 답한다.
  coverages_offered는 같은 세대 기존 판 중 가장 최근 판의 값을 쓴다.
- 판매 기간·출처 URL은 PDF에 없어 가져온 약관 정보에서 받는다. 없으면 비워 둔다.
  상품명·판 이름·상품코드는 표지에서 읽고, 가져온 약관 정보와 다르면 등록하지 않는다.
- PDF는 data/raw/약관/에 이름 규칙(KB_실손의료비보장보험_{세대}세대_{YYYYMMDD}_{보종}_….pdf)으로 둔다.
  chunk_policy.py가 파일 이름에서 판을 읽기 때문이다. 이름이 다르거나 다른 곳에 있으면(사용자 업로드 등) 규칙 이름으로 복사한다.
- data/raw/약관_검색범위.csv에는 검색 포함 구간만 덧붙인다. chunk_policy.py를 다시 돌려도 같은 조각이 나오게.
- 등록 전에 점검한다(조각 id 규칙, 검색 쪽 빠짐, 깨진 글자, 기록 모양). 문제가 하나라도 있으면 아무 파일도 바꾸지 않는다.
"""

import argparse
import csv
import io
import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "data"))

import pdfplumber  # noqa: E402

from chunk_policy import OUT_PATH, POLICY_DIR, RANGES_CSV, chunk_doc, doc_id_from_filename  # noqa: E402
from policy_layout import PolicyLayout, read_layout  # noqa: E402
from policy_pdf import BROKEN_PARA_MARK  # noqa: E402
from schemas import Chunk, FetchedPolicy, PolicyVersion, SourceDoc, read_jsonl, write_jsonl  # noqa: E402

DOCUMENTS = ROOT / "data/processed/documents.json"
VERSIONS = ROOT / "data/processed/policy_versions.json"
# 가져온 약관 정보(schemas.py FetchedPolicy)의 칸. file(저장 위치)은 따로 꺼내 쓴다. 이 밖의 칸은 '모르는 칸'으로 멈춘다
META_FIELDS = tuple(k for k in FetchedPolicy.model_fields if k != "file")
INSURER = "KB손해보험"
ID_RE = re.compile(r"^(?P<doc>[A-Z0-9_]+)-p(?P<page>\d{3})-(?P<seq>\d{2})$")
DOUBLED = re.compile(r"([가-힣])\1\1")  # 겹쳐 찍힌 굵은 글자가 합쳐지지 않은 것(예: 세세세)


class RegisterError(Exception):
    """등록할 수 없음. problems에 이유가 하나씩 들어 있다(화면의 '실패(등록 단계)'에 그대로 쓴다)."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Paths:
    """등록이 읽고 쓰는 파일. 테스트는 임시 폴더의 사본을 넘긴다."""
    chunks: Path = OUT_PATH
    documents: Path = DOCUMENTS
    versions: Path = VERSIONS
    ranges_csv: Path = RANGES_CSV
    policy_dir: Path = POLICY_DIR
    root: Path = ROOT


@dataclass
class Registration:
    layout: PolicyLayout
    source_pdf: Path | None = None   # 가져온 PDF
    target_pdf: Path | None = None   # data/raw/약관/의 규칙 이름. 같으면 복사하지 않는다
    doc: SourceDoc | None = None
    version: PolicyVersion | None = None
    chunks: list[Chunk] = field(default_factory=list)
    csv_rows: list[list[str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)  # 등록은 하지만 알려야 할 것(예: 판매 끝 날짜 없음)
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


def target_name(source: Path, lay: PolicyLayout) -> str:
    """data/raw/약관/에 둘 파일 이름. 이미 규칙에 맞고 판이 같으면 그대로, 아니면 판 이름으로 지은 규칙 이름."""
    try:
        if doc_id_from_filename(source.name)[0] == lay.doc_id:
            return source.name
    except ValueError:
        pass
    yy, mm = lay.version_label.split(".")
    return f"KB_실손의료비보장보험_{lay.generation}세대_20{yy}{mm}01_{lay.product_code or '00000'}_자동등록.pdf"


def _same_file(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve() or (b.exists() and a.read_bytes() == b.read_bytes())


def plan(pdf: Path, meta: dict | None = None, paths: Paths = Paths(), layout: PolicyLayout | None = None,
         replace: bool = False) -> Registration:
    """파일을 바꾸지 않고 등록할 내용과 점검 결과를 만든다."""
    pdf = Path(pdf).resolve()
    meta = {k: v for k, v in (meta or {}).items() if v not in (None, "")}
    unknown = set(meta) - set(META_FIELDS)
    lay = layout or read_layout(pdf)
    reg = Registration(lay, source_pdf=pdf)
    if unknown:
        reg.problems.append(f"모르는 메타데이터 칸 {sorted(unknown)}")
    reg.problems += lay.problems
    if reg.problems:
        return reg
    if meta.get("insurer", INSURER) != INSURER:
        reg.problems.append(f"가져온 약관 정보의 보험사 {meta['insurer']!r}는 지원하지 않아요({INSURER}만)")
    for k, got in (("product_code", lay.product_code), ("version_label", lay.version_label), ("product_name", lay.product_name)):
        if k in meta and str(meta[k]) != got:
            reg.problems.append(f"가져온 약관 정보의 {k}={meta[k]!r}가 표지의 {got!r}와 달라요")
    # 판매 기간(CONTRACT 4.1): 끝 날짜가 비면 판매 기간으로 고르지 않고 판 이름으로만 골라요(data/versions.py).
    if meta.get("sale_from") and meta.get("sale_to") and str(meta["sale_to"]) < str(meta["sale_from"]):
        reg.problems.append(f"판매 끝 날짜 {meta['sale_to']}가 시작 날짜 {meta['sale_from']}보다 빨라요")
    elif not meta.get("sale_to"):
        reg.warnings.append("판매 끝 날짜(sale_to)를 못 읽었어요. 이 판은 판 이름으로만 고르고, 계약일만 있는 증권은 되물어요")

    reg.target_pdf = paths.policy_dir / target_name(pdf, lay)
    if reg.target_pdf.exists() and not _same_file(pdf, reg.target_pdf):
        reg.problems.append(f"{reg.target_pdf.name}이 이미 있는데 내용이 달라요(덮어쓰지 않아요)")
    try:
        rel = reg.target_pdf.resolve().relative_to(paths.root.resolve()).as_posix()
    except ValueError:
        rel = None
    if rel is None or not rel.startswith("data/raw/"):
        reg.problems.append(f"약관 PDF는 data/raw/ 안에 둬요(AGENTS 3번): {reg.target_pdf}")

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
    if "pages" in meta and int(meta["pages"]) != n_pages:
        reg.problems.append(f"가져온 약관 정보의 쪽수 {meta['pages']}가 PDF 쪽수 {n_pages}와 달라요(다른 파일이 저장됐을 수 있어요)")
        return reg
    today = date.today().isoformat()
    how = {"upload": "사용자 업로드", "auto": "자동 수집"}.get(str(meta.get("source", "")), meta.get("source"))
    origin = f", 출처: {how}" if how else ""
    if meta.get("fetched_at"):
        origin += f", 가져온 때 {str(meta['fetched_at'])[:16].replace('T', ' ')}"
    try:
        reg.doc = SourceDoc(doc_id=lay.doc_id, title=f"{lay.product_name} 약관", layer="policy", issuer="KB손해보험",
                            file=rel, source_url=meta.get("source_url"), pages=n_pages, page_offset=lay.page_offset,
                            note=f"{today} 자동 등록(data/register.py{origin}). 원문 대조 전")
        merged: list[list[int]] = []
        for s, e, _ in lay.ranges:
            if merged and s == merged[-1][1] + 1:
                merged[-1][1] = e
            else:
                merged.append([s, e])
        reg.version = PolicyVersion(
            doc_id=lay.doc_id, product_name=lay.product_name, version_label=lay.version_label, generation=lay.generation,
            product_code=lay.product_code, sale_from=meta.get("sale_from"), sale_to=meta.get("sale_to"), supported=True,
            search_pages=[{"start": s, "end": e} for s, e in merged], coverages_offered=base["coverages_offered"],
            note=f"{today} 자동 등록{origin}. 금액은 규칙표 자동 확인을 통과한 줄이 들어온 뒤에만 계산"
                 f"(담보 목록은 {base['doc_id']} 값)" + "".join(f". {w}" for w in reg.warnings))
    except ValueError as e:
        reg.problems.append(f"기록 모양이 약속과 달라요: {e}")
        return reg

    reg.chunks = chunk_doc(lay.policy_doc())
    reg.problems += check_chunks(lay.doc_id, reg.chunks, lay.ranges)
    reg.csv_rows = [[reg.target_pdf.name, str(lay.generation), str(lay.page_offset), name, str(s - lay.page_offset),
                     str(e - lay.page_offset), str(s), str(e), "포함", f"{today} 자동 등록(policy_layout.py)"]
                    for s, e, name in lay.ranges]
    return reg


def write(reg: Registration, paths: Paths = Paths()):
    """점검을 통과한 등록 내용을 쓴다: PDF(규칙 이름으로 복사) → 조각 → 문서 목록 → 판 목록 → 검색범위 csv."""
    if reg.problems or not reg.doc:
        raise RegisterError(reg.problems or ["등록할 내용이 없어요"])
    if not _same_file(reg.source_pdf, reg.target_pdf):
        reg.target_pdf.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(reg.source_pdf, reg.target_pdf)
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
    rows = [rows[0]] + [r for r in rows[1:] if r and r[0].strip() != reg.target_pdf.name] + reg.csv_rows
    buf = io.StringIO()
    csv.writer(buf, lineterminator=nl).writerows(rows)
    paths.ranges_csv.write_bytes(buf.getvalue().encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"))
    reg.written = True


def _as_dict(fetched) -> dict:
    """가져온 약관 정보를 dict로. pydantic 모델(FetchedPolicy)·dataclass·dict를 모두 받는다."""
    if isinstance(fetched, dict):
        return dict(fetched)
    if hasattr(fetched, "model_dump"):
        return fetched.model_dump(mode="json")
    return {k: v for k, v in vars(fetched).items() if not k.startswith("_")}


def register_policy(fetched, paths: Paths = Paths(), replace: bool = False, layout: PolicyLayout | None = None) -> str:
    """에이전트가 부르는 입구. 가져온 약관 정보(FetchedPolicy: 저장 위치 file + META_FIELDS)를 받아 등록하고 새 doc_id를 돌려준다.

    등록할 수 없으면 RegisterError(이유 목록). 그때는 아무 파일도 바꾸지 않는다.
    file이 상대 경로면 저장소 맨 위(paths.root) 기준이다(FetchedPolicy.file = 'data/raw/약관/…').
    layout은 이미 읽은 결과를 다시 쓸 때(테스트).
    """
    meta = _as_dict(fetched)
    file = meta.pop("file", None)
    if not file:
        raise RegisterError(["가져온 약관 정보에 저장 위치(file)가 없어요"])
    pdf = Path(file) if Path(file).is_absolute() else paths.root / file
    reg = plan(pdf, meta, paths, layout=layout, replace=replace)
    if reg.problems:
        raise RegisterError(reg.problems)
    write(reg, paths)
    return reg.doc.doc_id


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
    if reg.target_pdf and reg.source_pdf and reg.target_pdf.resolve() != reg.source_pdf:
        print(f"  저장: data/raw/약관/{reg.target_pdf.name} (규칙 이름으로 복사)")
    if reg.version:
        print(f"  조각 {len(reg.chunks)}개 (표 {sum(c.chunk_type == 'table' for c in reg.chunks)}개) · supported=true"
              f" · 담보 {len(reg.version.coverages_offered)}개 · 판매 {reg.version.sale_from}~{reg.version.sale_to}")
    for w in reg.warnings:
        print("  알림:", w)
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
