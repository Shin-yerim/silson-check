"""영구 벡터 색인 만들기 (chroma_db/index/).

    python -m retrieval.index            # 미리보기: 새로 임베딩할 청크 수·글자 수·예상 비용 (API 호출 없음)
    python -m retrieval.index --yes      # 실제로 만듦 (OpenAI 임베딩 비용이 듦. 팀 확인 뒤에만)
    python -m retrieval.index --model chroma_default --yes   # 무료 모델로 만들기

search()는 색인이 없거나 chunks.jsonl이 바뀌었으면 첫 검색 때 알아서 만든다. 이 명령은 비용을 미리 보고
발표 전에 색인을 한 번에 만들어 두는 용도다.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from retrieval import embeddings  # noqa: E402
from retrieval.search import INDEX_DIR, get_vector_index, load_chunks  # noqa: E402

# text-embedding-3-small 가격(2026-10 기준 공개 가격 $0.02 / 100만 토큰). 바뀌면 이 줄만 고친다.
PRICE_PER_MTOK_USD = {"openai_small": 0.02}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default=embeddings.SERVICE_EMBEDDING, choices=list(embeddings.EMBEDDING_MODELS))
    ap.add_argument("--yes", action="store_true", help="실제로 색인을 만든다(유료 모델이면 비용이 듦)")
    args = ap.parse_args(argv)

    chunks = load_chunks()
    todo = embeddings.uncached_chunks(chunks, args.model)
    chars = sum(len(c.text) for c in todo)
    print(f"모델: {args.model} · 전체 청크 {len(chunks)}개 · 새로 임베딩할 청크 {len(todo)}개 · {chars:,}자")
    if args.model in PRICE_PER_MTOK_USD:
        # 한국어는 글자당 토큰이 1개 안팎이라 글자 수를 토큰 수의 넉넉한 상한으로 본다
        print(f"예상 비용 상한: 약 ${chars / 1_000_000 * PRICE_PER_MTOK_USD[args.model]:.4f} (토큰 ≈ 글자 수로 계산)")
    print(f"색인 위치: {INDEX_DIR}")

    if not args.yes:
        print("미리보기만 했어요. 실제로 만들려면 --yes를 붙여요.")
        return 0
    col = get_vector_index(args.model, chunks)
    print(f"완료: 컬렉션 {col.name} · {col.count()}개 · 메타데이터 {col.metadata}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
