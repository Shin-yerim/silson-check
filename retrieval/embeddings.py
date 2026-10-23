"""벡터 검색용 임베딩 모델 모음.

- "chroma_default": ChromaDB 기본 임베딩(all-MiniLM-L6-v2, ONNX). 기존 Baseline 비교용.
- "e5_small": intfloat/multilingual-e5-small (ONNX). 다국어(한국어 포함) 모델.
  문서는 "passage: " + 본문, 질문은 "query: " + 질문으로 넣음 (e5 사용법).
- "openai_small": OpenAI text-embedding-3-small. 최종 서비스 검색(search())의 기본값. 호출마다 비용이 든다.

e5는 torch·sentence-transformers 없이 onnxruntime + tokenizers(chromadb가 이미 쓰는 것)만 씀.
문서 임베딩은 모델별 폴더에 캐시해서 같은 청크를 다시 임베딩하지 않음(OpenAI도 같은 청크는 다시 부르지 않음).
"""

import hashlib
import json
from pathlib import Path

import numpy as np

from schemas import Chunk

ROOT = Path(__file__).resolve().parents[1]

# 기본값: 청크 목록을 직접 넘기는 vector_search()·hybrid_search()는 기존과 같은 Chroma 기본 임베딩
DEFAULT_EMBEDDING = "chroma_default"
# 최종 서비스: search()·answer()가 쓰는 모델
SERVICE_EMBEDDING = "openai_small"

# 캐시 위치: chroma_db/는 .gitignore에 있어 커밋되지 않음. 실행 위치와 상관없게 저장소 기준 경로로 둠
CACHE_ROOT = ROOT / "chroma_db" / "embedding_cache"

# e5 모델 파일은 리비전을 고정해 팀원마다 같은 가중치를 쓰게 함
E5_REPO = "intfloat/multilingual-e5-small"
E5_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"


class ChromaDefaultEmbedding:
    """ChromaDB 기본 임베딩. 컬렉션에 documents=로 넣을 때와 같은 벡터를 만듦."""

    key = "chroma_default"
    model_name = "all-MiniLM-L6-v2 (chromadb default)"

    def __init__(self):
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

        self._fn = DefaultEmbeddingFunction()

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return np.asarray(self._fn(texts), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return np.asarray(self._fn([text])[0], dtype=np.float32)


class E5SmallEmbedding:
    """intfloat/multilingual-e5-small. 평균 풀링 후 L2 정규화 (모델 카드 방식)."""

    key = "e5_small"
    model_name = E5_REPO
    max_length = 512
    batch_size = 16

    def __init__(self):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        model_path = hf_hub_download(E5_REPO, "onnx/model.onnx", revision=E5_REVISION)
        tokenizer_path = hf_hub_download(E5_REPO, "onnx/tokenizer.json", revision=E5_REVISION)

        self._tokenizer = Tokenizer.from_file(tokenizer_path)
        self._tokenizer.enable_truncation(max_length=self.max_length)
        self._tokenizer.enable_padding(pad_id=1, pad_token="<pad>")  # XLM-R의 <pad> = 1

        self._session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
        self._input_names = {i.name for i in self._session.get_inputs()}

    def _embed(self, texts: list[str]) -> np.ndarray:
        outputs = []

        for start in range(0, len(texts), self.batch_size):
            encoded = self._tokenizer.encode_batch(texts[start:start + self.batch_size])
            input_ids = np.array([e.ids for e in encoded], dtype=np.int64)
            attention_mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)

            feeds = {"input_ids": input_ids, "attention_mask": attention_mask}
            if "token_type_ids" in self._input_names:
                feeds["token_type_ids"] = np.zeros_like(input_ids)

            last_hidden = self._session.run(None, feeds)[0]  # (batch, seq, dim)

            # 패딩 토큰을 뺀 평균 풀링
            mask = attention_mask[..., None].astype(np.float32)
            pooled = (last_hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
            pooled /= np.linalg.norm(pooled, axis=1, keepdims=True)
            outputs.append(pooled.astype(np.float32))

        return np.vstack(outputs)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._embed(["passage: " + t for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed(["query: " + text])[0]


class OpenAISmallEmbedding:
    """OpenAI text-embedding-3-small. 벡터는 길이 1로 정규화되어 나온다(OpenAI 문서).

    API 키는 저장소 맨 위 .env의 OPENAI_API_KEY에서 읽는다. 문서·질문에 같은 모델을 쓴다.
    """

    key = "openai_small"
    model_name = "text-embedding-3-small"
    batch_size = 100

    def __init__(self):
        from dotenv import load_dotenv
        from openai import OpenAI

        load_dotenv(ROOT / ".env")
        self._client = OpenAI()
        self._query_cache: dict[str, np.ndarray] = {}  # 한 답변에서 같은 질문으로 두 번 검색해도 한 번만 부른다

    def _embed(self, texts: list[str]) -> np.ndarray:
        out = []
        for start in range(0, len(texts), self.batch_size):
            resp = self._client.embeddings.create(model=self.model_name, input=texts[start:start + self.batch_size])
            out += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
        return np.asarray(out, dtype=np.float32)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return self._embed(texts)

    def embed_query(self, text: str) -> np.ndarray:
        if text not in self._query_cache:
            if len(self._query_cache) >= 256:
                self._query_cache.clear()
            self._query_cache[text] = self._embed([text])[0]
        return self._query_cache[text]


EMBEDDING_MODELS = {
    ChromaDefaultEmbedding.key: ChromaDefaultEmbedding,
    E5SmallEmbedding.key: E5SmallEmbedding,
    OpenAISmallEmbedding.key: OpenAISmallEmbedding,
}

_loaded = {}  # 모델은 한 프로세스에서 한 번만 불러옴


def get_embedding_model(key: str = DEFAULT_EMBEDDING):
    if key not in EMBEDDING_MODELS:
        raise ValueError(f"지원하지 않는 임베딩 모델: {key} (가능: {list(EMBEDDING_MODELS)})")

    if key not in _loaded:
        _loaded[key] = EMBEDDING_MODELS[key]()

    return _loaded[key]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class EmbeddingCache:
    """모델별 문서 임베딩 캐시. 키는 chunk_id + 본문 해시라서 본문이 바뀌면 다시 임베딩함."""

    def __init__(self, model_key: str, root: Path | None = CACHE_ROOT):
        # root=None이면 메모리에만 둠 (시간 측정용)
        self.dir = root / model_key if root else Path(f"<memory>/{model_key}")
        self.persist = root is not None
        self.vec_path = self.dir / "vectors.npy"
        self.key_path = self.dir / "keys.json"
        self._index = {}
        self._vectors = None
        self._load()

    def _load(self):
        if self.persist and self.vec_path.exists() and self.key_path.exists():
            keys = json.loads(self.key_path.read_text(encoding="utf-8"))
            self._vectors = np.load(self.vec_path)
            self._index = {k: i for i, k in enumerate(keys)}

    def _save(self):
        if not self.persist:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        keys = sorted(self._index, key=self._index.get)
        np.save(self.vec_path, self._vectors)
        self.key_path.write_text(json.dumps(keys), encoding="utf-8")

    def get_or_embed(self, chunks: list[Chunk], model) -> tuple[np.ndarray, int]:
        """청크 벡터를 돌려줌. 두 번째 값은 이번에 새로 임베딩한 개수."""

        keys = [f"{c.chunk_id}:{_text_hash(c.text)}" for c in chunks]
        missing = [i for i, k in enumerate(keys) if k not in self._index]

        if missing:
            new_vectors = model.embed_documents([chunks[i].text for i in missing])

            # 차원이 다른 벡터가 섞이지 않게 확인
            if self._vectors is not None and self._vectors.shape[1] != new_vectors.shape[1]:
                raise ValueError(
                    f"{self.dir} 캐시 차원({self._vectors.shape[1]})과 "
                    f"모델 차원({new_vectors.shape[1]})이 다릅니다. 캐시 폴더를 지우고 다시 실행하세요."
                )

            start = 0 if self._vectors is None else len(self._vectors)
            self._vectors = new_vectors if self._vectors is None else np.vstack([self._vectors, new_vectors])
            for offset, i in enumerate(missing):
                self._index[keys[i]] = start + offset
            self._save()

        return self._vectors[[self._index[k] for k in keys]], len(missing)


_caches = {}


def embed_chunks(chunks: list[Chunk], model_key: str = DEFAULT_EMBEDDING) -> np.ndarray:
    """청크 목록의 문서 임베딩 (캐시 사용)."""

    if model_key not in _caches:
        _caches[model_key] = EmbeddingCache(model_key)

    vectors, _ = _caches[model_key].get_or_embed(chunks, get_embedding_model(model_key))
    return vectors


def uncached_chunks(chunks: list[Chunk], model_key: str) -> list[Chunk]:
    """캐시에 없어 새로 임베딩해야 하는 청크. 유료 모델을 부르기 전에 개수를 세는 데 쓴다."""

    cache = _caches.get(model_key) or EmbeddingCache(model_key)
    return [c for c in chunks if f"{c.chunk_id}:{_text_hash(c.text)}" not in cache._index]
