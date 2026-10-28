"""검색 (검색·답변 담당). 입구는 search(query, doc_id, visit_date, config) (CONTRACT.md 3장 4단계).

- 필터: 약관은 판(doc_id)으로, 기준·안내는 시행일로 거른다. 파이썬 쪽은 schemas.chunk_passes(),
  Chroma 쪽은 schemas.chroma_where()를 쓰고, 벡터 결과가 파이썬 필터 밖이면 오류를 낸다.
- BM25(Kiwi) + 벡터(Chroma 영구 색인) + RRF Hybrid. BM25 토큰·인덱스 캐시는 그대로 쓴다.
- 벡터 색인은 chroma_db/index/에 모델별 컬렉션으로 저장하고, chunks.jsonl이 바뀌면 다시 만든다.
"""

import hashlib
import json
import re
from collections import OrderedDict
from datetime import date
from pathlib import Path

from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi

from schemas import (
    AliasRow, Chunk, ExperimentConfig, RetrievedChunk, chroma_where, chunk_passes, load_aliases, read_jsonl,
)

import chromadb

from retrieval.embeddings import DEFAULT_EMBEDDING, SERVICE_EMBEDDING, embed_chunks, get_embedding_model

ROOT = Path(__file__).resolve().parents[1]
CHUNKS_PATH = ROOT / "data" / "processed" / "chunks.jsonl"
ALIASES_PATH = ROOT / "data" / "processed" / "aliases.csv"
INDEX_DIR = ROOT / "chroma_db" / "index"  # .gitignore의 chroma_db/ 아래라 커밋되지 않음
SUPPORTED_RETRIEVAL = ("bm25", "vector", "hybrid")

# Hybrid에서 점수를 낮출 조각: 조항 이름이 소개·배경·당사자 주장인 것(분쟁 개요, 민원내용·쟁점, '~란?' 등).
# 10/28 골드 23문항 실험: 감점 0.5·0.7·맨 뒤 모두 같은 결과(Hit@5 20→22, 세대 필터와 함께 23)
BACKGROUND_ARTICLE_RE = re.compile(r"분쟁 개요|분쟁의 배경|민원내용|쟁점|란\?|개요 및 추진배경|향후 계획")
BACKGROUND_WEIGHT = 0.5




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

# 검색하기 전에 판·시행일 필터를 통과하지 못한 문서를 뺀다.
# 규칙은 schemas.chunk_passes() 하나만 쓴다(CONTRACT.md 6장): 약관은 판으로만, 기준·안내는 진료일이
# effective_from~effective_to 안일 때만, 사례는 날짜로 거르지 않는다. 시행일이 비어 있으면 통과한다.
def filter_chunks(
        chunks: list[Chunk],
        doc_id: str | None,
        visit_date: date | None,
        version_filter: bool = True, # 선택한 보험 약관 판만 검색
        date_filter: bool = True,    # 진료일에 유효한 기준 문서만 검색
        layers: list[str] | None = None,  # None이면 문서 층으로는 거르지 않음
        ) -> list[Chunk]:
    """약관 판과 진료일 기준으로 검색 대상 필터링 (schemas.chunk_passes)."""

    f_doc = doc_id if version_filter else None
    f_date = visit_date if date_filter else None
    return [
        chunk for chunk in chunks
        if chunk_passes(chunk, f_doc, f_date, layers if layers is not None else [chunk.layer])
    ]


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
            page_pdf_end=chunk.page_pdf_end,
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


# ---- 영구 벡터 색인 (chroma_db/index/) ----
# 모델마다 컬렉션을 따로 둬서 차원이 다른 벡터가 섞이지 않게 한다.
# 컬렉션 메타데이터에 청크 지문(chunk_id·본문·메타데이터의 해시)을 적어 두고, chunks.jsonl이 바뀌면 다시 만든다.
# 다시 만들 때도 문서 벡터는 임베딩 캐시(embeddings.EmbeddingCache)에서 가져와 바뀐 청크만 새로 임베딩한다.
_index_cache: dict[tuple, tuple[str, object]] = {}


def chunks_fingerprint(chunks: list[Chunk]) -> str:
    h = hashlib.sha256()
    for chunk in chunks:
        h.update(chunk.chunk_id.encode("utf-8"))
        h.update(_text_key(chunk.text).encode("ascii"))
        h.update(json.dumps(chunk.to_chroma_metadata(), sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return h.hexdigest()


def index_collection_name(embedding_model: str) -> str:
    return f"silson_{embedding_model}"


def get_vector_index(embedding_model: str = SERVICE_EMBEDDING, chunks: list[Chunk] | None = None):
    """전체 청크의 영구 Chroma 컬렉션. 지문이 같으면 다시 쓰고, 다르면 다시 만든다."""

    chunks = load_chunks() if chunks is None else chunks
    fingerprint = chunks_fingerprint(chunks)
    cache_key = (str(INDEX_DIR), embedding_model)
    cached = _index_cache.get(cache_key)
    if cached and cached[0] == fingerprint:
        return cached[1]

    client = chromadb.PersistentClient(path=str(INDEX_DIR))
    name = index_collection_name(embedding_model)
    try:
        collection = client.get_collection(name)
    except Exception:
        collection = None  # 처음 만드는 색인

    meta = (collection.metadata or {}) if collection is not None else {}
    if collection is None or meta.get("chunks_sha") != fingerprint or collection.count() != len(chunks):
        if collection is not None:
            client.delete_collection(name)
        vectors = embed_chunks(chunks, embedding_model)
        collection = client.create_collection(
            name=name,
            embedding_function=None,
            configuration={"hnsw": {"space": "cosine"}},
            metadata={"embedding_model": embedding_model, "chunks_sha": fingerprint,
                      "dim": int(vectors.shape[1]), "n_chunks": len(chunks)},
        )
        for start in range(0, len(chunks), 500):
            batch = chunks[start:start + 500]
            collection.add(
                ids=[chunk.chunk_id for chunk in batch],
                embeddings=vectors[start:start + 500],
                metadatas=[chunk.to_chroma_metadata() for chunk in batch],
            )

    _index_cache[cache_key] = (fingerprint, collection)
    return collection


def vector_search(
    query: str,
    chunks: list[Chunk],
    top_k: int = 5,
    embedding_model: str = DEFAULT_EMBEDDING,
    where: dict | None = None,
) -> list[RetrievedChunk]:
    """ChromaDB를 이용한 벡터 유사도 검색.

    - where를 주면(search()가 그렇게 부름) 영구 색인에서 chroma_where() 조건으로 찾는다.
      chunks는 같은 조건을 chunk_passes()로 거른 목록이어야 하고, 결과가 그 밖이면 오류를 낸다.
      점수는 코사인 유사도(클수록 가까움)다.
    - where가 없으면 넘겨받은 chunks만으로 임시 컬렉션을 만들어 찾는다(기존 방식, 점수는 거리).
    """

    if not chunks or not query.strip() or top_k <= 0:
        return []

    persistent = where is not None
    collection = get_vector_index(embedding_model) if persistent else build_vector_index(chunks, embedding_model)

    # 3. 질문과 의미적으로 가까운 청크 검색 (문서와 같은 모델로 질문 임베딩)
    query_vector = get_embedding_model(embedding_model).embed_query(query)

    results = collection.query(
        query_embeddings=[query_vector],
        n_results=min(top_k, len(chunks)),
        include=["distances"],
        **({"where": where} if persistent else {}),
    )

    # 4. 검색된 ID로 원본 Chunk 찾기
    chunk_map = {
        chunk.chunk_id: chunk
        for chunk in chunks
    }

    retrieved = []

    for rank, chunk_id in enumerate(results["ids"][0], start=1):
        if chunk_id not in chunk_map:
            # chroma_where와 chunk_passes가 다르게 걸렀다는 뜻이라 조용히 넘기지 않는다
            raise RuntimeError(f"Chroma 필터와 파이썬 필터 결과가 달라요: {chunk_id}")
        chunk = chunk_map[chunk_id]
        distance = float(results["distances"][0][rank - 1])

        retrieved.append(
            RetrievedChunk(
                rank=rank,
                chunk_id=chunk.chunk_id,
                doc_id=chunk.doc_id,
                layer=chunk.layer,
                page_pdf=chunk.page_pdf,
                page_pdf_end=chunk.page_pdf_end,
                score=1.0 - distance if persistent else distance,
            )
        )

    return retrieved


def hybrid_search(
        query: str, 
        chunks: list[Chunk],
        top_k:int = 5,
        embedding_model: str = DEFAULT_EMBEDDING,
        where: dict | None = None,) -> list[RetrievedChunk]:
    """BM25 + Vector 검색 결과를 RRF로 결합. where는 vector_search로 넘긴다."""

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
        where = where,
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
    # 3. 소개·배경·당사자 주장 조각은 지우지 않고 점수만 낮춘다(기준·판단 조각이 앞에 오게)
    for chunk in chunks:
        if chunk.chunk_id in rrf_scores and BACKGROUND_ARTICLE_RE.search(chunk.article or ""):
            rrf_scores[chunk.chunk_id] *= BACKGROUND_WEIGHT

    # 4. RRF 점수 내림차순 정렬
    ranked_ids = sorted(
        rrf_scores,
        key = lambda chunk_id: rrf_scores[chunk_id],
        reverse = True,)[:top_k]

    # 5. 원본 chunk와 연결
    chunk_map = {
        chunk.chunk_id:chunk
        for chunk in chunks
    }

    # 6. retrievedchunk 형식으로 반환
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
                page_pdf_end = chunk.page_pdf_end,
                score = rrf_scores[chunk_id],
            )
        )
    return retrieved


# 파일을 찾고 파일이 없으면 오류를 알려줌
# 파일이 있으면 각 줄을 Chunk 객체로 읽고 검증. 파일이 바뀌지 않았으면 다시 읽지 않음
_chunks_cache: dict[tuple, list[Chunk]] = {}


def load_chunks() -> list[Chunk]:
    path = CHUNKS_PATH

    if not path.exists():
        raise FileNotFoundError(
            f"청크 파일이 없습니다: {path}"
        )

    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _chunks_cache:
        _chunks_cache.clear()
        _chunks_cache[key] = read_jsonl(path, Chunk)
    return _chunks_cache[key]


# ---- 별칭 사전 (data/processed/aliases.csv, 데이터 담당) ----
# 파일이 아직 없으면 빈 목록이라 검색어를 넓히지 않는다. 파일이 생기면 config.aliases=True일 때 바로 쓴다.
_aliases_cache: dict[tuple, list[AliasRow]] = {}


def load_alias_rows() -> list[AliasRow]:
    if not ALIASES_PATH.exists():
        return []
    stat = ALIASES_PATH.stat()
    key = (stat.st_mtime_ns, stat.st_size)
    if key not in _aliases_cache:
        _aliases_cache.clear()
        _aliases_cache[key] = load_aliases(ALIASES_PATH)
    return _aliases_cache[key]


def expand_query(query: str, generation: int | None = None, aliases: list[AliasRow] | None = None) -> str:
    """질문에 별칭(term)이 있으면 약관 용어(expand_to)를 뒤에 붙인다. 세대가 정해진 별칭은 그 세대에서만."""

    rows = load_alias_rows() if aliases is None else aliases
    extra: list[str] = []
    for row in rows:
        if row.term in query and (row.generation is None or row.generation == generation):
            extra += [t for t in row.expand_to if t not in query and t not in extra]
    return query if not extra else f"{query} {' '.join(extra)}"


def generation_of(doc_id: str | None) -> int | None:
    """약관 판의 세대 (청크의 generation). 판을 모르면 None."""
    if doc_id is None:
        return None
    return next((c.generation for c in load_chunks() if c.doc_id == doc_id and c.generation), None)


def filter_args(doc_id: str | None, visit_date: date | None, config: ExperimentConfig) -> tuple:
    """설정에 따라 실제로 쓸 (판, 진료일, 문서 층). chunk_passes와 chroma_where에 같은 값을 넣는다.

    판 필터를 켰는데 판을 모르면(doc_id=None) 약관 층은 뺀다. 모든 판의 약관이 섞여 다른 판 조항을 인용하지 않게.
    """
    f_doc = doc_id if config.version_filter else None
    f_date = visit_date if config.date_filter else None
    layers = list(config.index_layers)
    if config.version_filter and doc_id is None:
        layers = [layer for layer in layers if layer != "policy"]
    return f_doc, f_date, layers


def searchable_chunks(doc_id: str | None, visit_date: date | None, config: ExperimentConfig) -> list[Chunk]:
    """search()가 실제로 검색하는 조각 (판·시행일·문서 층 필터를 통과한 것).

    판 필터를 켜면 세대가 정해진 공개 문서(금융위 5세대 Q&A)도 그 세대 판에서만 검색한다(CONTRACT 10장 4번).
    약관은 이미 판으로 걸렀고, 세대가 없는 금감원·복지부 문서는 모든 세대에서 남는다. 검색 전에 거르므로
    top_k는 남은 조각으로 채운다(10/28 실험: 4세대 질문 top 5에 5세대 Q&A가 8칸).
    """
    f_doc, f_date, layers = filter_args(doc_id, visit_date, config)
    if not layers:
        return []
    chunks = [chunk for chunk in load_chunks() if chunk_passes(chunk, f_doc, f_date, layers)]
    if config.version_filter:
        from retrieval.pipeline import fits_generation  # pipeline이 이 모듈을 import해서 함수 안에서 부른다
        generation = generation_of(doc_id)
        chunks = [c for c in chunks if c.layer == "policy" or fits_generation(c.doc_id, generation)]
    return chunks


def searched_doc_ids(doc_id: str | None, visit_date: date | None, config: ExperimentConfig) -> list[str]:
    """필터를 통과해 실제로 검색 대상이었던 문서 (SearchScope.doc_ids_searched)."""
    return sorted({chunk.doc_id for chunk in searchable_chunks(doc_id, visit_date, config)})


def search(
        query: str,
        doc_id: str | None,
        visit_date: date | None,
        config: ExperimentConfig,
        embedding_model: str = SERVICE_EMBEDDING,)->list[RetrievedChunk]:
    """판·시행일 필터를 통과한 조각 중 질문과 가까운 것을 최대 config.top_k개 돌려준다.

    embedding_model: ExperimentConfig(schemas.py)에 임베딩 칸이 없어 따로 받음. 서비스 기본값은 OpenAI text-embedding-3-small.
    """

    if config.retrieval == "none":
        return []
    if config.retrieval not in SUPPORTED_RETRIEVAL:
        raise NotImplementedError(f"retrieval={config.retrieval!r}는 아직 지원하지 않아요 (지원: {SUPPORTED_RETRIEVAL})")

    # 1~2. 실제 청크를 읽고 판·시행일·문서 층 필터 (chunk_passes)
    f_doc, f_date, layers = filter_args(doc_id, visit_date, config)
    filtered_chunks = searchable_chunks(doc_id, visit_date, config)
    if not filtered_chunks or not query.strip():
        return []

    # 별칭 사전으로 검색어 넓히기 (파일이 없으면 그대로)
    if config.aliases:
        query = expand_query(query, generation_of(doc_id))

    # 같은 조건의 Chroma where 절 (chroma_where). 세대 필터로 뺀 문서는 Chroma에서도 뺀다
    where = chroma_where(f_doc, f_date, layers)
    kept = {c.doc_id for c in filtered_chunks}
    dropped = sorted({c.doc_id for c in load_chunks() if chunk_passes(c, f_doc, f_date, layers)} - kept)
    if dropped:
        where = {"$and": [where, {"doc_id": {"$nin": dropped}}]}

    # 3. 검색 방식 선택
    if config.retrieval == "bm25":
        return bm25_search(query, filtered_chunks, config.top_k)

    elif config.retrieval == "vector":
        return vector_search(query, filtered_chunks, config.top_k, embedding_model, where=where)

    return hybrid_search(query, filtered_chunks, config.top_k, embedding_model, where=where)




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
    import tempfile
    # 자체 테스트는 무료 모델(Chroma 기본 임베딩)과 임시 색인 폴더만 쓴다(OpenAI 호출 없음)
    with patch("__main__.load_chunks", return_value=test_chunks), \
            patch("__main__.INDEX_DIR", Path(tempfile.mkdtemp())):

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
                embedding_model=DEFAULT_EMBEDDING,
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

