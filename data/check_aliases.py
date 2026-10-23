"""별칭 사전(data/processed/aliases.csv) 점검. LLM·임베딩을 부르지 않는다(BM25만).

    python data/check_aliases.py

1. load_aliases()로 약속 모양대로 읽히는지
2. expand_to의 약관 용어가 조각에 실제로 있는지(세대가 정해진 줄은 그 세대 약관에). 없으면 넓혀도 소용이 없다
3. 팀 정답 문항을 BM25로 검색해, 별칭을 켰을 때와 껐을 때 Hit@5(필수 근거가 상위 5개에 드는 문항 수)를 비교
   - 판은 증권으로(select_version), 진료일은 정답 입력 그대로. 화면·평가와 같은 필터(판·시행일)를 건다
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, ExperimentConfig, GoldItem, load_aliases, pages_overlap, read_jsonl  # noqa: E402
from data.versions import select_version  # noqa: E402

ALIASES = ROOT / "data/processed/aliases.csv"
CHUNKS = ROOT / "data/processed/chunks.jsonl"
GOLD = ROOT / "eval/gold/gold_team_v0.jsonl"
LAYERS = ["policy", "fss_standard", "fss_case", "notice"]


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s)


def check_terms(rows, chunks: list[Chunk]) -> list[str]:
    problems = []
    for r in rows:
        pool = [c for c in chunks if r.generation is None or c.generation == r.generation]
        for t in r.expand_to:
            if not any(compact(t) in compact(c.text) for c in pool):
                where = f"{r.generation}세대 약관" if r.generation else "조각"
                problems.append(f"'{r.term}' → '{t}': {where}에 없는 말이에요")
    return problems


def hit_at_5(aliases: bool) -> tuple[int, int, list[str]]:
    from retrieval import search as S  # 검색 담당 코드. BM25만 써서 임베딩·API 호출이 없다

    config = ExperimentConfig(config_id="alias_check", title="별칭 점검", retrieval="bm25", index_layers=LAYERS,
                              version_filter=True, date_filter=True, aliases=aliases, top_k=5, calc="none")
    hit, total, missed = 0, 0, []
    for g in read_jsonl(GOLD, GoldItem):
        required = [e for e in g.gold_evidence if e.required]
        if not required:
            continue
        pick = select_version(g.input.certificate)
        doc_id = pick.doc_id if pick.status == "ok" else None
        got = S.search(g.input.question, doc_id, g.input.visit.visit_date, config)
        total += 1
        if any(pages_overlap(e, r) for e in required for r in got):
            hit += 1
        else:
            missed.append(g.item_id)
    return hit, total, missed


def main() -> int:
    rows = load_aliases(ALIASES)
    print(f"load_aliases: {len(rows)}줄을 약속 모양대로 읽었어요")
    problems = check_terms(rows, read_jsonl(CHUNKS, Chunk))
    for p in problems:
        print("문제:", p)
    off = hit_at_5(False)
    on = hit_at_5(True)
    print(f"BM25 Hit@5 (팀 정답 필수 근거) 별칭 끔 {off[0]}/{off[1]} → 켬 {on[0]}/{on[1]}")
    print(f"  못 찾은 문항: 끔 {off[2]} / 켬 {on[2]}")
    gained, lost = sorted(set(off[2]) - set(on[2])), sorted(set(on[2]) - set(off[2]))
    print(f"  별칭으로 새로 찾음 {gained or '-'} / 별칭 때문에 놓침 {lost or '-'}")
    return 1 if problems or lost else 0


if __name__ == "__main__":
    sys.exit(main())
