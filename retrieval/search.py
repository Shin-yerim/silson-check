import hashlib
from collections import OrderedDict
from datetime import date

from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi

from schemas import Chunk, RetrievedChunk, ExperimentConfig

import chromadb

from pathlib import Path
from schemas import read_jsonl

from retrieval.embeddings import DEFAULT_EMBEDDING, embed_chunks, get_embedding_model




kiwi = Kiwi() ##키위모델 정의

def tokenize(text:str) -> list[str]:
    """한국어 문장을 BM25 검색용 토큰으로 변환."""
    return [
        token.form
        for token in kiwi.tokenize(text)
        if token.tag.startswith(("N", "V", "SL", "SN"))
    ]


# ---- BM25 캐시 ----
# 토큰 캐시: 본문 해시 → 토큰. 다른 필터 결과에 같은 청크가 있어도 다시 토큰화하지 않음
# 인덱스 캐시: 청크 집합 키 → BM25Okapi
#   키는 필터를 통과한 청크의 (chunk_id, 본문 해시)를 순서대로 이은 해시라서
#   약관 판·진료일 필터가 다르면 집합이 달라 키가 달라지고, ID나 본문이 바뀌어도 키가 바뀜
#   순서도 키에 넣음 (동점일 때 순위가 청크 순서를 따르므로)
BM25_INDEX_CACHE_SIZE = 32  # 판·날짜 조합이 많아져도 메모리가 계속 늘지 않게 제한

_token_cache: dict[str, list[str]] = {}
_bm25_cache: "OrderedDict[str, BM25Okapi]" = OrderedDict()


def _text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bm25_cache_key(chunks: list[Chunk]) -> str:
    h = hashlib.sha256()
    for chunk in chunks:
        h.update(chunk.chunk_id.encode("utf-8"))
        h.update(b"\x00")
        h.update(_text_key(chunk.text).encode("ascii"))
        h.update(b"\x01")
    return h.hexdigest()


def tokenize_cached(text: str) -> list[str]:
    key = _text_key(text)
    if key not in _token_cache:
        _token_cache[key] = tokenize(text)
    return _token_cache[key]


def get_bm25_index(chunks: list[Chunk]) -> BM25Okapi:
    key = bm25_cache_key(chunks)

    if key in _bm25_cache:
        _bm25_cache.move_to_end(key)
        return _bm25_cache[key]

    bm25 = BM25Okapi([tokenize_cached(chunk.text) for chunk in chunks])
    _bm25_cache[key] = bm25
    if len(_bm25_cache) > BM25_INDEX_CACHE_SIZE:
        _bm25_cache.popitem(last=False)  # 가장 오래 안 쓴 인덱스 제거
    return bm25


def clear_bm25_cache() -> None:
    """토큰·인덱스 캐시를 비움 (시간 측정·테스트용)."""
    _token_cache.clear()
    _bm25_cache.clear()

# 검색하기 전에 유효하지 않운 문서 제외
# 주의해야할 점: 현재는 시행일이 없는 문서를 포함하도록 함. 
# 실제 프로젝트에서는 시행일이 없는 공공 기준을 무조건 유효하다고 판단하면 안되므로 
# 데이터 담당자와 누락값 처리 규칙을 확정해야됨
def filter_chunks(
        chunks: list[Chunk],
        doc_id: str,
        visit_date: date,
        version_filter: bool = True, # 선택한 보험 약관 판만 검색
        date_filter: bool = True,    # 진료일에 유효한 기준 문서만 검색
        ) -> list[Chunk]:
    """약관 판과 진료일 기준으로 검색 대상 필터링."""

    filtered = []

    for chunk in chunks:
        # 1. 보험 약관은 선택된 판만 사용
        # and를 사용해서 두 조건이 모두 참일 때만 약관 판 검색
        if version_filter and chunk.layer == "policy":
            if chunk.doc_id != doc_id:
                continue

        # 2. 시행일이 있는 문서는 진료일과 비교
        # 적용 시작일 확인
        if date_filter and chunk.effective_from is not None:
            effective_date = chunk.effective_from

            if isinstance(effective_date, str):
                effective_date = date.fromisoformat(effective_date)

            if effective_date > visit_date:
                continue

        # 3. 적용 종료일 확인
        if chunk.effective_to is not None:
            end_date = chunk.effective_to

            if isinstance(end_date, str):
                end_date = date.fromisoformat(end_date)

            if end_date < visit_date:
                continue

        filtered.append(chunk)

    return filtered



def bm25_search(
        query:str,
        chunks: list[Chunk],
        top_k:int = 5,) -> list[RetrievedChunk]:
    """BM25로 관련 청크를 최대 top_k개 반환."""

    if not chunks or not query.strip():
        return []

    # 같은 청크 집합이면 토큰화 결과와 BM25 인덱스를 재사용 (점수 계산은 기존과 같음)
    bm25 = get_bm25_index(chunks)


    ##질문과 각 청크의 관련도 점수 계산
    scores = bm25.get_scores(tokenize(query))


    ##점수가 높은 순서대로 최대 5개 선택
    ranked_indices = sorted(
        range(len(chunks)),
        key = lambda i: scores[i],
        reverse = True,
    )[:top_k]

    # 결과를 문자열이 아니라 팀의 retrievedchunk모델로 반환하기 때문에 
    # 평가 담당자가 Hit@5, MRR계산 가능

    results = []

    for rank, i in enumerate(ranked_indices, start = 1):
        chunk = chunks[i]

        result = RetrievedChunk(
            rank = rank,
            chunk_id=chunk.chunk_id,
            doc_id = chunk.doc_id,
            layer = chunk.layer,
            page_pdf=chunk.page_pdf,
            score = float(scores[i]),
        )
        results.append(result)

    return results


def build_vector_index(
    chunks: list[Chunk],
    embedding_model: str = DEFAULT_EMBEDDING,
):
    """필터를 통과한 청크로 모델 전용 Chroma 컬렉션을 만듦. 문서 벡터는 캐시에서 가져옴."""

    # 1. 테스트용 임시 ChromaDB 생성
    client = chromadb.EphemeralClient()

    # 모델마다 컬렉션 이름을 나눠 차원이 다른 벡터가 한 컬렉션에 섞이지 않게 함
    collection_name = f"insurance_{embedding_model}"

    # EphemeralClient는 한 프로세스 안에서 메모리를 같이 써서 이전 호출의 청크가 남음
    # 남은 청크가 필터를 우회하지 않도록 매번 컬렉션을 지우고 새로 만듦
    try:
        client.delete_collection(name=collection_name)
    except Exception:
        pass  # 첫 호출이라 컬렉션이 없음

    # 벡터는 직접 넣으므로 Chroma 기본 임베딩 함수를 쓰지 않음
    collection = client.create_collection(
        name=collection_name,
        embedding_function=None,
        metadata={"embedding_model": embedding_model},
    )

    # 2. 청크를 ChromaDB에 저장 (같은 청크는 캐시된 벡터를 재사용)
    collection.add(
        ids=[chunk.chunk_id for chunk in chunks],
        embeddings=embed_chunks(chunks, embedding_model),
    )

    return collection


def vector_search(
    query: str,
    chunks: list[Chunk],
    top_k: int = 5,
    embedding_model: str = DEFAULT_EMBEDDING,
) -> list[RetrievedChunk]:
    """ChromaDB를 이용한 벡터 유사도 검색."""

    if not chunks or not query.strip() or top_k <= 0:
        return []

    collection = build_vector_index(chunks, embedding_model)

    # 3. 질문과 의미적으로 가까운 청크 검색 (문서와 같은 모델로 질문 임베딩)
    query_vector = get_embedding_model(embedding_model).embed_query(query)

    results = collection.query(
        query_embeddings=[query_vector],
        n_results=min(top_k, len(chunks)),
        include=["distances"],
    )

    # 4. 검색된 ID로 원본 Chunk 찾기
    chunk_map = {
        chunk.chunk_id: chunk
        for chunk in chunks
    }

    retrieved = []

    for rank, chunk_id in enumerate(results["ids"][0], start=1):
        chunk = chunk_map[chunk_id]

        retrieved.append(
            RetrievedChunk(
                rank=rank,
                chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                layer=chunk.layer,
                page_pdf=chunk.page_pdf,
                score=float(results["distances"][0][rank - 1]),
            )
        )

    return retrieved


def hybrid_search(
        query: str, 
        chunks: list[Chunk],
        top_k:int = 5,
        embedding_model: str = DEFAULT_EMBEDDING,) -> list[RetrievedChunk]:
    """BM25 + Vector 검색 결과를 RRF로 결합."""

    if not chunks or not query.strip() or top_k <= 0:
        return []

    # 1. 각각 검색
    bm25_results = bm25_search(
        query = query,
        chunks = chunks,
        top_k=len(chunks),)

    vector_results = vector_search(
        query = query,
        chunks = chunks,
        top_k = len(chunks),
        embedding_model = embedding_model,
    )

    # 2. RRF 점수 계산
    rrf_scores = {}
    k = 60

    for results in [bm25_results, vector_results]:
        for result in results:
            chunk_id = result.chunk_id

            rrf_scores[chunk_id] = (
                rrf_scores.get(chunk_id, 0.0)
                + 1.0 / (k + result.rank)
            )
    # 3. RRF 점수 내림차순 정렬
    ranked_ids = sorted(
        rrf_scores,
        key = lambda chunk_id: rrf_scores[chunk_id],
        reverse = True,)[:top_k]

    # 4. 원본 chunk와 연결
    chunk_map = {
        chunk.chunk_id:chunk
        for chunk in chunks
    }

    # 5. retrievedchunk 형식으로 반환
    retrieved = []

    for rank, chunk_id in enumerate(ranked_ids, start = 1):
        chunk = chunk_map[chunk_id]

        retrieved.append(
            RetrievedChunk(
                rank=rank,
                chunk_id = chunk_id,
                doc_id = chunk.doc_id,
                layer = chunk.layer,
                page_pdf = chunk.page_pdf,
                score = rrf_scores[chunk_id],
            )
        )
    return retrieved


# 파일을 찾고 파일이 없으면 오류를 알려줌
# 파일이 있으면 각 줄을 Chunk 객체로 읽고 검증
def load_chunks() -> list[Chunk]:
    path = Path("data/processed/chunks.jsonl")

    if not path.exists():
        raise FileNotFoundError(
            f"청크 파일이 없습니다: {path}"
        )

    return read_jsonl(path, Chunk)


def search(
        query: str,
        doc_id: str,
        visit_date: date,
        config: ExperimentConfig,
        embedding_model: str = DEFAULT_EMBEDDING,)->list[RetrievedChunk]:
    # embedding_model: ExperimentConfig(schemas.py)에 임베딩 칸이 없어 따로 받음
    # 기본값은 기존과 같은 Chroma 기본 임베딩 → 기존 호출은 그대로 동작

    # 1. 실제 청크 데이터 불러오기
    chunks = load_chunks()

    # 추가2. 실험 설정에 포함된 문서 유형만 선택
    # 검색할 문서 유형 선택
    chunks = [
        chunk for chunk in chunks if chunk.layer in config.index_layers
    ]
    # 왜 필요할까? -> 나중에 약관만 검색한 경우와 약관+금감원 기준을 검색한 경우의 정확도를 비교 가능


    # 2. 약관 판과 진료일 기준 필터링
    filtered_chunks = filter_chunks(
        chunks = chunks,
        doc_id = doc_id,
        visit_date=visit_date,
        version_filter = config.version_filter, # 선택한 약관 판만(TRUE)/다른 약관 판도 포함 가능 (FALSE)
        date_filter = config.date_filter,       # 진료일 기준으로 유효한 문서만 (TRUE) / 날짜 조건을 적용하지 않음 (FALSE)
    )

    # 3. 검색 방식 선택
    if config.retrieval == "bm25":
        return bm25_search(query, filtered_chunks, config.top_k)

    elif config.retrieval == "vector":
        return vector_search(query, filtered_chunks, config.top_k, embedding_model)

    elif config.retrieval == "hybrid":
        return hybrid_search(query, filtered_chunks, config.top_k, embedding_model)

    return []




# =================== BM25 검색 함수 테스트 ============================

if __name__ == "__main__":
    from unittest.mock import patch

    test_chunks = [
        Chunk(
            chunk_id="KB_4G_2602-p079-01",
            doc_id="KB_4G_2602",
            text="체외충격파치료는 1회당 3만원과 의료비의 30% 중 큰 금액을 공제합니다.",
            layer="policy",
            generation=4,
            version_label="26.02",
            page_pdf=79,
            chunk_type="text",
        ),
        Chunk(
            chunk_id="FSS_ESWT_2607-p001-03",
            doc_id="FSS_ESWT_2607",
            text="체외충격파치료는 부위당 연 6회, 전체 연 12회 기준을 확인해야 합니다.",
            layer="fss_standard",
            page_pdf=1,
            effective_from="2026-07-01",
            chunk_type="text",
        ),
        Chunk(
            chunk_id="FSS_CASE_157-p001-01",
            doc_id="FSS_CASE_157",
            text="비급여 주사료 관련 실손보험금 지급 분쟁 사례입니다.",
            layer="fss_case",
            page_pdf=1,
            chunk_type="text",
        ),
        Chunk(
            chunk_id="KB_3G_2301-p050-01",
            doc_id="KB_3G_2301",
            text="3세대 실손보험 체외충격파 치료 보장 기준입니다.",
            layer="policy",
            generation=3,
            version_label="23.01",
            page_pdf=50,
            chunk_type="text",
        ),
    ]

    
    filtered_chunks = filter_chunks(
        chunks=test_chunks,
        doc_id="KB_4G_2602",
        visit_date=date(2026, 6, 15),
    )

    print("필터링 후 청크 개수:", len(filtered_chunks))

    for chunk in filtered_chunks:
        print("청크 ID:", chunk.chunk_id)

    print("vector search 시작")

    results = hybrid_search(
    query="체외충격파 치료 횟수",
    chunks=filtered_chunks,
    top_k=5,
)

    print("검색 완료")

    print("검색 결과 개수: ", len(results))

    for result in results:
        print(
    f"{result.rank}위 | "
    f"{result.doc_id} | "
    f"PDF {result.page_pdf}쪽 | "
    f"RRF 점수 {result.score:.6f}"
)

    # search() 통합 함수 테스트
    with patch("__main__.load_chunks", return_value=test_chunks):

        # patch()는 무엇일까?
        # search() 내부에는 load_chunks()가 있음
        # 그런데 실제 chunks.jsonl 파일이 아직 없다면 오류가 발생해서 테스트할 때만 바꾸는 것

        for method in ["bm25", "vector", "hybrid"]:
            config = ExperimentConfig(
                config_id=f"test_{method}",
                title=f"{method} 검색 테스트",
                retrieval=method,
                index_layers=["policy", "fss_standard", "fss_case"],
                version_filter=True,
                date_filter=True,
                aliases=False,
                top_k=5,
                calc="none",
            )

            results = search(
                query="체외충격파 치료 횟수",
                doc_id="KB_4G_2602",
                visit_date=date(2026, 6, 15),
                config=config,
            )

            print(f"\n=== {method.upper()} 검색 결과 ===")

            for result in results:
                print(result.rank, result.chunk_id, result.score)


    print("\n=== 필터 설정 테스트 ===")

    for version_on, date_on in [
        (True, True),
        (True, False),
        (False, True),
        (False, False),
    ]:
        results = filter_chunks(
            chunks=test_chunks,
            doc_id="KB_4G_2602",
            visit_date=date(2026, 6, 15),
            version_filter=version_on,
            date_filter=date_on,
        )

        print(
            f"판 필터={version_on}, "
            f"날짜 필터={date_on} "
            f"→ {len(results)}개"
        )

