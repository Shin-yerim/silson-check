"""검색 테스트 (저장소 맨 위에서: python -m unittest retrieval.test_search).

유료 API는 부르지 않는다. 벡터는 가짜 임베딩(글자 2-gram 해시), 색인은 임시 폴더에 만든다.
"""

import os
import tempfile
import unittest
import zlib
from datetime import date
from pathlib import Path
from unittest.mock import patch

import numpy as np
from rank_bm25 import BM25Okapi

from retrieval import embeddings, search as S
from schemas import ALIAS_EXAMPLE_CSV, Chunk, ExperimentConfig, chroma_where, chunk_passes, load_aliases

FAKE = "fake_hash"
ALL_LAYERS = ["policy", "fss_standard", "fss_case", "notice"]


class FakeEmbedding:
    """글자 2-gram을 256차원에 해시해 정규화한 벡터. 무료·결정적이라 테스트용."""

    key = FAKE
    model_name = "fake-hash-2gram"
    calls = 0

    def _vec(self, text):
        v = np.zeros(256, dtype=np.float32)
        t = text.replace(" ", "")
        for i in range(len(t) - 1):
            v[zlib.crc32(t[i:i + 2].encode("utf-8")) % 256] += 1
        n = np.linalg.norm(v)
        return v / n if n else v

    def embed_documents(self, texts):
        FakeEmbedding.calls += len(texts)
        return np.vstack([self._vec(t) for t in texts])

    def embed_query(self, text):
        return self._vec(text)


class NoPaidAPI:
    def __init__(self):
        raise AssertionError("테스트에서 유료 임베딩 API(openai_small)를 부르면 안 돼요")


def use_fake_embedding(test: unittest.TestCase) -> Path:
    """가짜 임베딩 등록 + 임시 색인 폴더 + 유료 모델 차단. 끝나면 되돌린다."""
    index_dir = Path(tempfile.mkdtemp(prefix="silson_index_"))
    patches = [
        patch.dict(embeddings.EMBEDDING_MODELS, {FAKE: FakeEmbedding, "openai_small": NoPaidAPI}),
        patch.dict(embeddings._caches, {FAKE: embeddings.EmbeddingCache(FAKE, root=None)}),
        patch.dict(embeddings._loaded, {}, clear=False),
        patch.object(S, "INDEX_DIR", index_dir),
        patch.dict(S._index_cache, {}, clear=True),
        patch.dict(os.environ, {"OPENAI_API_KEY": "sk-invalid-for-tests"}),
    ]
    for p in patches:
        p.start()
        test.addCleanup(p.stop)
    embeddings._loaded.pop(FAKE, None)
    embeddings._loaded.pop("openai_small", None)
    return index_dir


def synthetic_external_chunks() -> list[Chunk]:
    """외부기준·안내·사례를 흉내 낸 합성 조각(시행일 경계 시험용). id는 실제 조각(PR #10)과 겹치지 않게 -p001-9x."""
    return [
        Chunk(chunk_id="FSS_ESWT_2607-p001-91", doc_id="FSS_ESWT_2607", layer="fss_standard", page_pdf=1,
              effective_from=date(2026, 7, 1), article="3. ㈏ 치료횟수·방법",
              text="체외충격파 분쟁조정기준: 치료대상 7개 부위별로 각 6회, 연간 12회 이내, 주 1회"),
        Chunk(chunk_id="MOHW_MANUAL_QA_2607-p001-91", doc_id="MOHW_MANUAL_QA_2607", layer="notice", page_pdf=1,
              effective_from=date(2026, 7, 1), article="Q7",
              text="7월 1일 이후 비급여 도수치료는 개인적 필요에 따른 것으로 분류되어 실손보험이 적용되지 않습니다"),
        Chunk(chunk_id="FSS_OLD_2601-p001-01", doc_id="FSS_OLD_2601", layer="fss_standard", page_pdf=1,
              effective_from=date(2026, 1, 16), effective_to=date(2026, 6, 30),
              text="2026년 6월 30일까지 적용되던 옛 기준 (합성)"),
        Chunk(chunk_id="FSS_CASE_157-p001-91", doc_id="FSS_CASE_157", layer="fss_case", page_pdf=1,
              text="관절강 내 무릎 주사 비급여 주사료 분쟁 사례 (합성)"),
    ]


def cfg(retrieval="hybrid", layers=None, version_filter=True, date_filter=True, aliases=False, top_k=5):
    return ExperimentConfig(config_id="test", title="test", retrieval=retrieval, index_layers=layers or ["policy"],
                            version_filter=version_filter, date_filter=date_filter, aliases=aliases, top_k=top_k,
                            calc="none")


class SearchTest(unittest.TestCase):

    def setUp(self):
        self.index_dir = use_fake_embedding(self)
        self.real = list(S.load_chunks())
        self.chunks = self.real + synthetic_external_chunks()
        p = patch.object(S, "load_chunks", return_value=self.chunks)
        p.start()
        self.addCleanup(p.stop)

    def test_synthetic_chunk_ids_do_not_collide(self):
        synthetic_ids = [c.chunk_id for c in synthetic_external_chunks()]
        self.assertEqual(len(synthetic_ids), len(set(synthetic_ids)))
        self.assertFalse(set(synthetic_ids) & {c.chunk_id for c in self.real})

    def test_chroma_where_matches_chunk_passes(self):
        """영구 색인의 chroma_where 결과 = chunk_passes 결과 (판·진료일·층 36가지)."""
        col = S.get_vector_index(FAKE)
        self.assertEqual(col.count(), len(self.chunks))
        cases = 0
        for doc_id in ["KB_4G_2602", "KB_5G_2607", None]:
            for visit in [None, date(2026, 6, 30), date(2026, 7, 1)]:
                for layers in [["policy"], ALL_LAYERS, ["fss_standard", "notice"], ["fss_case"]]:
                    want = {c.chunk_id for c in self.chunks if chunk_passes(c, doc_id, visit, layers)}
                    got = set(col.get(where=chroma_where(doc_id, visit, layers))["ids"])
                    self.assertEqual(got, want, (doc_id, visit, layers))
                    cases += 1
        self.assertEqual(cases, 36)

    def test_date_boundary_0701(self):
        """금감원 체외충격파 기준(2026-07-01 시행)은 6/30 진료에는 빠지고 7/1 진료에는 들어간다."""
        c = cfg(layers=ALL_LAYERS)
        before = S.searched_doc_ids("KB_4G_2602", date(2026, 6, 30), c)
        after = S.searched_doc_ids("KB_4G_2602", date(2026, 7, 1), c)
        self.assertNotIn("FSS_ESWT_2607", before)
        self.assertIn("FSS_OLD_2601", before)
        self.assertIn("FSS_ESWT_2607", after)
        self.assertNotIn("FSS_OLD_2601", after)
        self.assertNotIn("KB_5G_2607", after)  # 판 필터: 다른 판 약관은 없음

        res = S.search("체외충격파 분쟁조정기준 부위별 6회", "KB_4G_2602", date(2026, 7, 1), c, embedding_model=FAKE)
        self.assertIn("FSS_ESWT_2607", {r.doc_id for r in res})
        res = S.search("체외충격파 분쟁조정기준 부위별 6회", "KB_4G_2602", date(2026, 6, 30), c, embedding_model=FAKE)
        self.assertNotIn("FSS_ESWT_2607", {r.doc_id for r in res})

    def test_results_carry_page_pdf_end(self):
        """세 방식 모두 RetrievedChunk에 page_pdf_end를 원본 조각 그대로 채운다."""
        by_id = {c.chunk_id: c for c in self.chunks}
        q = "근골격계 이학요법치료 치료행위에 수반된 일체의 의료비 체외충격파 보상하지 않습니다"
        seen_end = False
        for method in ["bm25", "vector", "hybrid"]:
            res = S.search(q, "KB_5G_2607", date(2026, 9, 10), cfg(method, top_k=10), embedding_model=FAKE)
            self.assertTrue(res)
            for r in res:
                self.assertEqual(r.page_pdf_end, by_id[r.chunk_id].page_pdf_end)
                self.assertEqual(r.doc_id, "KB_5G_2607")
                seen_end |= r.page_pdf_end is not None
        self.assertTrue(seen_end, "쪽이 두 쪽에 걸친 조각(page_pdf_end 있음)이 결과에 한 번은 나와야 시험이 돼요")

    def test_no_policy_when_version_unknown(self):
        """판 필터를 켰는데 판을 모르면 약관은 검색하지 않는다(다른 판 조항 인용 방지)."""
        c = cfg(layers=ALL_LAYERS)
        res = S.search("도수치료 실손", None, date(2026, 9, 10), c, embedding_model=FAKE)
        self.assertTrue(all(r.layer != "policy" for r in res))
        self.assertFalse([d for d in S.searched_doc_ids(None, date(2026, 9, 10), c) if d.startswith("KB_")])

    def test_index_reused_and_rebuilt_on_change(self):
        FakeEmbedding.calls = 0
        col1 = S.get_vector_index(FAKE)
        first = FakeEmbedding.calls
        self.assertEqual(first, len(self.chunks))

        S._index_cache.clear()  # 새 프로세스처럼: 디스크의 영구 컬렉션을 다시 연다
        col2 = S.get_vector_index(FAKE)
        self.assertEqual(FakeEmbedding.calls, first, "같은 청크면 다시 임베딩하지 않아요")
        self.assertEqual(col1.id, col2.id, "같은 청크면 컬렉션을 다시 만들지 않아요")

        changed = list(self.chunks)
        changed[0] = changed[0].model_copy(update={"text": changed[0].text + " (수정)"})
        S._index_cache.clear()
        col3 = S.get_vector_index(FAKE, chunks=changed)
        self.assertNotEqual(col3.id, col2.id, "청크가 바뀌면 색인을 다시 만들어요")
        self.assertEqual(FakeEmbedding.calls, first + 1, "바뀐 청크 1개만 새로 임베딩해요")
        self.assertEqual(col3.count(), len(changed))

        # 재청킹으로 ID가 바뀌고 다른 조각이 삭제돼도 이전 ID가 색인에 남지 않아야 한다.
        rechunked = changed[:-1]
        old_id = rechunked[0].chunk_id
        rechunked[0] = rechunked[0].model_copy(update={"chunk_id": old_id + "-rechunked"})
        S._index_cache.clear()
        col4 = S.get_vector_index(FAKE, chunks=rechunked)
        self.assertEqual(set(col4.get()["ids"]), {c.chunk_id for c in rechunked})
        self.assertNotIn(old_id, col4.get()["ids"])

    def test_bm25_scores_unchanged(self):
        """BM25 캐시를 거쳐도 점수·순위는 BM25Okapi를 직접 돌린 것과 같다."""
        pool = S.filter_chunks(self.real, "KB_4G_2602", date(2026, 8, 10), layers=["policy"])
        q = "체외충격파 치료는 연간 몇 회까지 보장되나요?"
        direct = BM25Okapi([S.tokenize(c.text) for c in pool]).get_scores(S.tokenize(q))
        expected = [pool[i].chunk_id for i in sorted(range(len(pool)), key=lambda i: direct[i], reverse=True)[:5]]
        got = S.bm25_search(q, pool, 5)
        self.assertEqual([r.chunk_id for r in got], expected)
        self.assertEqual([round(r.score, 6) for r in got], sorted([round(float(x), 6) for x in direct], reverse=True)[:5])

    def test_alias_expansion(self):
        path = Path(tempfile.mkdtemp()) / "aliases.csv"
        path.write_text(ALIAS_EXAMPLE_CSV, encoding="utf-8")
        rows = load_aliases(path)
        self.assertIn("근골격계 이학요법치료", S.expand_query("어깨 도수 받았어요", 5, rows))
        self.assertNotIn("중증", S.expand_query("산정특례 대상인가요", 4, rows))  # 5세대 전용 별칭
        self.assertIn("중증", S.expand_query("산정특례 대상인가요", 5, rows))
        self.assertEqual(S.expand_query("체외충격파", 4, []), "체외충격파")

        with patch.object(S, "ALIASES_PATH", path), patch.dict(S._aliases_cache, {}, clear=True):
            seen = []
            real_bm25 = S.bm25_search
            with patch.object(S, "bm25_search", side_effect=lambda q, *a, **k: seen.append(q) or real_bm25(q, *a, **k)):
                S.search("어깨 도수 받았어요", "KB_5G_2607", date(2026, 9, 10), cfg("bm25", aliases=True), embedding_model=FAKE)
                S.search("어깨 도수 받았어요", "KB_5G_2607", date(2026, 9, 10), cfg("bm25", aliases=False), embedding_model=FAKE)
        self.assertIn("근골격계 이학요법치료", seen[0])
        self.assertEqual(seen[1], "어깨 도수 받았어요")

    def test_missing_alias_file_is_noop(self):
        with patch.object(S, "ALIASES_PATH", Path(tempfile.mkdtemp()) / "none.csv"):
            self.assertEqual(S.load_alias_rows(), [])

    def test_generation_filter_only_drops_generation_specific_docs(self):
        """판 필터: 5세대 전용 금융위 Q&A는 4세대·판 모름에서 빠지고 5세대에서 남는다. 공통 기준·안내는 세대와 무관하게 남는다."""
        c = cfg(layers=ALL_LAYERS)
        day = date(2026, 9, 10)
        public = {ch.doc_id for ch in self.chunks if ch.layer != "policy" and chunk_passes(ch, None, day, ALL_LAYERS)}
        self.assertIn("FSC_GEN5_QA_2605", public)
        for doc_id in ["KB_4G_2602", "KB_4G_2401", None]:
            searched = set(S.searched_doc_ids(doc_id, day, c))
            self.assertEqual(public - searched, {"FSC_GEN5_QA_2605"}, doc_id)
        self.assertTrue(public <= set(S.searched_doc_ids("KB_5G_2607", day, c)))
        # 판 필터를 끈 실험 설정은 그대로 둔다
        self.assertIn("FSC_GEN5_QA_2605", S.searched_doc_ids("KB_4G_2602", day, cfg(layers=ALL_LAYERS, version_filter=False)))

        q = "5세대 실손 비중증 특약 근골격계 이학요법치료 보장 제외 Q&A"
        res4 = S.search(q, "KB_4G_2602", day, cfg(layers=ALL_LAYERS, top_k=20), embedding_model=FAKE)
        res5 = S.search(q, "KB_5G_2607", day, cfg(layers=ALL_LAYERS, top_k=20), embedding_model=FAKE)
        self.assertNotIn("FSC_GEN5_QA_2605", {r.doc_id for r in res4})
        self.assertIn("FSC_GEN5_QA_2605", {r.doc_id for r in res5})

    def test_top_k_filled_after_generation_filter(self):
        """세대 필터는 검색 전에 걸려서 top_k를 남은 조각으로 채우고, 후보가 모자라면 남은 만큼 돌려준다."""
        day = date(2026, 9, 10)
        pool = S.searchable_chunks("KB_4G_2602", day, cfg(layers=ALL_LAYERS))
        q = "5세대 실손 비중증 근골격계 이학요법치료"
        for method in ["bm25", "vector", "hybrid"]:
            five = S.search(q, "KB_4G_2602", day, cfg(method, layers=ALL_LAYERS, top_k=5), embedding_model=FAKE)
            self.assertEqual(len(five), 5, method)
            every = S.search(q, "KB_4G_2602", day, cfg(method, layers=ALL_LAYERS, top_k=len(pool) + 10),
                             embedding_model=FAKE)
            self.assertEqual({r.chunk_id for r in every}, {ch.chunk_id for ch in pool}, method)

    def test_background_chunks_demoted_not_removed(self):
        """Hybrid: 조항 이름이 배경·민원인 조각은 지우지 않고 RRF 점수만 BACKGROUND_WEIGHT배로 낮춘다."""
        q = "체외충격파 치료횟수 기준"
        chunks = [
            Chunk(chunk_id="FSS_ESWT_2607-p001-92", doc_id="FSS_ESWT_2607", layer="fss_standard", page_pdf=1,
                  article="분쟁 개요", text="체외충격파 치료횟수 기준 분쟁 개요 체외충격파 치료횟수 기준 (합성)"),
            Chunk(chunk_id="FSS_ESWT_2607-p001-93", doc_id="FSS_ESWT_2607", layer="fss_standard", page_pdf=1,
                  article="3. ㈏ 치료횟수·방법", text="체외충격파 치료횟수 기준은 연간 12회 이내 (합성)"),
            Chunk(chunk_id="FSS_CASE_157-p001-92", doc_id="FSS_CASE_157", layer="fss_case", page_pdf=1,
                  article="민원내용·쟁점", text="무릎 주사 비급여 주사료 (합성)"),
        ]
        with patch.object(S, "BACKGROUND_WEIGHT", 1.0):
            plain = S.hybrid_search(q, chunks, top_k=5, embedding_model=FAKE)
        demoted = S.hybrid_search(q, chunks, top_k=5, embedding_model=FAKE)
        self.assertEqual([r.chunk_id for r in plain][0], "FSS_ESWT_2607-p001-92")  # 감점 전에는 배경 조각이 1위
        self.assertEqual([r.chunk_id for r in demoted][0], "FSS_ESWT_2607-p001-93")
        self.assertEqual({r.chunk_id for r in demoted}, {c.chunk_id for c in chunks})  # 삭제되지 않음
        before = {r.chunk_id: r.score for r in plain}
        for r in demoted:
            factor = S.BACKGROUND_WEIGHT if r.chunk_id != "FSS_ESWT_2607-p001-93" else 1.0
            self.assertAlmostEqual(r.score, before[r.chunk_id] * factor)

    def test_retrieval_modes(self):
        self.assertEqual(S.search("q", "KB_4G_2602", date(2026, 8, 10), cfg("none")), [])
        with self.assertRaises(NotImplementedError):
            S.search("q", "KB_4G_2602", date(2026, 8, 10), cfg("full_context"))

    def test_service_default_is_openai_but_blocked_in_tests(self):
        self.assertEqual(embeddings.SERVICE_EMBEDDING, "openai_small")
        with self.assertRaises(AssertionError):
            S.search("체외충격파", "KB_4G_2602", date(2026, 8, 10), cfg("vector"))


if __name__ == "__main__":
    unittest.main()
