"""새 판 규칙표 자동 확인(rules/draft.py) 테스트. 팀 약관을 '목록에 없던 새 판'으로 치고 다시 들여온다.

- 진짜 다른 판: 24.01판을 새 판으로 치고 26.02판 규칙에서 옮긴다(규칙표에서 24.01을 뺌).
- 복사 판: 26.02·26.07 조각을 다른 doc_id(KB_4G_2699·KB_5G_2699)로 복사해 새 판으로 친다. 복사본만 고쳐
  '숫자 한 곳만 바뀜'·'조항이 더해짐'·'쪽 하나 끼움' 같은 경우를 만든다(옛 판 근거 조각은 그대로).
금액이 나가는 길(자동 확인 통과 → 규칙표)이라 '조용히 통과'를 가장 먼저 막는다. 줄 확인이 보지 않는 곳(인용하지 않는
조항의 추가·변경, 다른 상품 PDF)은 판 단위 확인(version_flags)으로 막고, 그것도 여기서 시험한다. LLM은 가짜 함수, 파일은 임시 폴더에만 쓴다.
판 목록·규칙표는 팀 약관 세 판만 쓰고 옮겨 올 판도 정해 둔다(실제 규칙표에 새 판이 들어와도 테스트가 바뀌지 않게).

실행(저장소 맨 위에서): python -m unittest rules.test_draft
"""

import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import Chunk, ExtractedNumber, ExtractedNumbers, GoldItem, load_rule_table, read_jsonl  # noqa: E402
from rules import draft as D  # noqa: E402
from rules.calc import CalcNotSupported, calculate  # noqa: E402
from rules.test_calc import GOLD, calc_input_from_gold  # noqa: E402

BASE = {"KB_4G_2401", "KB_4G_2602", "KB_5G_2607"}
ALL_RULES = load_rule_table(D.RULES_PATH)
RULES = [r for r in ALL_RULES if not D.VERSION_TAIL_RE.search(r.rule_id)]   # 새 판(_V…) 줄은 뺀 팀 규칙표
VERSIONS = [v for v in D.load_versions() if v.doc_id in BASE]
DOCUMENTS = D.load_documents()
CHUNKS = D.load_chunks_by_doc()
ORIG = {r.rule_id: r for r in RULES}


def without(doc_id, rules=RULES):
    """규칙표에서 doc_id를 뺀다(그 판에만 걸린 줄은 지움)."""
    out = []
    for r in rules:
        ids = [d for d in r.doc_ids if d != doc_id]
        if ids:
            out.append(r.model_copy(update={"doc_ids": ids}))
    return out


def fake_new(base, new_id, mod=lambda c: c, sale_from=date(2026, 5, 1), extra=()):
    """base 판 조각을 new_id로 복사한 새 판. mod로 복사본 조각만 고치고 extra 조각을 더한다. (판 목록, 문서 목록, 조각)."""
    v = next(v for v in VERSIONS if v.doc_id == base)
    versions = VERSIONS + [v.model_copy(update={"doc_id": new_id, "version_label": "26.99", "product_code": "99999",
                                                "sale_from": sale_from, "sale_to": None})]
    documents = dict(DOCUMENTS, **{new_id: dict(DOCUMENTS[base], doc_id=new_id)})
    chunks = dict(CHUNKS)
    chunks[new_id] = [mod(c.model_copy(update={"doc_id": new_id, "chunk_id": c.chunk_id.replace(base, new_id)}))
                      for c in CHUNKS[base]] + list(extra)
    return versions, documents, chunks


def edit(chunk_id, old, new):
    def mod(c):
        if c.chunk_id.endswith(chunk_id):
            assert old in c.text, (chunk_id, old)
            return c.model_copy(update={"text": c.text.replace(old, new, 1)})
        return c
    return mod


def by_source(drafts):
    return {d.source_id: d for d in drafts}


class Gen4Test(unittest.TestCase):
    NEW = "KB_4G_2699"

    def drafts(self, mod=lambda c: c, extra=()):
        versions, documents, chunks = fake_new("KB_4G_2602", self.NEW, mod, extra=extra)
        src, ds = D.make_drafts(self.NEW, RULES, versions, chunks, documents, "KB_4G_2602")
        return D.check_result(self.NEW, src, ds), by_source(ds)

    def test_real_other_version_2401(self):
        """24.01판을 새 판으로 치고 26.02판 규칙을 옮김. 21줄은 쪽·값이 사람이 대조한 규칙표 그대로 통과.
        면책 조각은 26.02에만 '(흉터)'가 있어 피로 면책 3줄이 걸린다(조각이 다르면 건다, 10/27 결정)."""
        src, ds = D.make_drafts("KB_4G_2401", without("KB_4G_2401"), VERSIONS, CHUNKS, DOCUMENTS, "KB_4G_2602")
        result = D.check_result("KB_4G_2401", src, ds)
        self.assertEqual(result.rows, 24)
        self.assertEqual({f.source_id for f in result.flagged},
                         {"G4_NBI_EXCL_FATIGUE", "G4_NBD_EXCL_FATIGUE", "G4_3NB_EXCL_FATIGUE"})
        self.assertTrue(all(f.reason == "context_changed" and "흉터" in f.detail for f in result.flagged), result.summary())
        # 판 단위 확인(표지 포함): 24.01판 표지(24270·24.01)는 판 목록과 같고, 인용 밖 변화는 '제8차 → 제9차 한국표준질병사인분류'와
        # '(흉터)'뿐이다. 줄 확인(피로 면책 3줄)이 못 본 KCD 판 변화를 여기서 잡는다.
        vf = D.version_flags("KB_4G_2401", src, without("KB_4G_2401"), CHUNKS, DOCUMENTS, VERSIONS, check_cover=True)
        self.assertEqual({f.reason for f in vf}, {"article_changed"}, vf)
        self.assertTrue(all("제9차" in f.detail and "제8차" in f.detail for f in vf), vf)
        self.assertEqual({f.detail.split(" (")[0] for f in vf},
                         {"제4조(보상하지않는사항)(2)질병비급여", "제4조(보상하지않는사항)(3)3대비급여"})
        for d in ds:
            want = ORIG[d.source_id]
            self.assertEqual((d.row.value, d.row.evidence.page_pdf, d.row.evidence.page_printed),
                             (want.value, want.evidence.page_pdf, want.evidence.page_printed), d.source_id)
            self.assertEqual(d.row.rule_id, d.source_id + "_V2401")
            if d.passed:
                self.assertEqual((d.row.doc_ids, d.row.status, d.row.checked_by), (["KB_4G_2401"], "verified", D.AUTO_CHECKER))

    def test_copy_passes_with_same_pages(self):
        result, ds = self.drafts()
        self.assertTrue(result.passed, result.summary())
        for s, d in ds.items():
            self.assertEqual(d.row.evidence.page_pdf, ORIG[s].evidence.page_pdf, s)

    # ---- 판 단위 확인(version_flags): 줄 확인이 보지 않는 곳 ----

    def vflags(self, mod=lambda c: c, extra=()):
        versions, documents, chunks = fake_new("KB_4G_2602", self.NEW, mod, extra=extra)
        return D.version_flags(self.NEW, "KB_4G_2602", RULES, chunks, documents, versions, check_cover=False)

    @staticmethod
    def rider_chunk(chunk_id):
        return next(c for c in CHUNKS["KB_4G_2602"] if c.chunk_id == chunk_id)

    def test_copy_has_no_version_flags(self):
        self.assertEqual(self.vflags(), [])

    def test_article_added_where_no_rule_cites(self):
        """규칙이 인용하지 않는 자리에 새 조항(면책)이 더해짐. 줄은 모두 통과하지만 판 확인이 건다."""
        base = self.rider_chunk("KB_4G_2602-p082-03")
        extra = base.model_copy(update={"doc_id": self.NEW, "chunk_id": f"{self.NEW}-p082-09",
                                        "article": "제4조의3(새로 더한 면책)", "page_pdf": 82, "page_pdf_end": None,
                                        "text": "제4조의3(새로 더한 면책)\n회사는 체외충격파치료 비용을 보상하지 않습니다."})
        result, _ = self.drafts(extra=[extra])
        self.assertTrue(result.passed, "줄 확인만으로는 통과한다: " + result.summary())
        vf = self.vflags(extra=[extra])
        self.assertEqual([f.reason for f in vf], ["article_added"], vf)
        self.assertIn("제4조의3(새로더한면책) (p.82)", vf[0].detail)
        self.assertFalse(D.check_result(self.NEW, "KB_4G_2602", [], vf).passed)

    def test_article_removed(self):
        """옛 판에 있던 조항이 새 판에 없음(조각의 조항 표시가 사라짐)."""
        def drop(c):
            return c.model_copy(update={"article": None}) if c.article and "제5조" in c.article and \
                c.section and "비급여" in c.section else c
        vf = self.vflags(drop)
        self.assertEqual({f.reason for f in vf}, {"article_removed"}, vf)
        self.assertIn("제5조", vf[0].detail)

    def uncited_rider_article(self):
        """비급여 특약에서 어떤 규칙 줄도 인용하지 않는 조항의 조각 하나."""
        cited_pages = {r.evidence.page_pdf for r in RULES if r.evidence.doc_id == "KB_4G_2602"}
        for c in sorted(CHUNKS["KB_4G_2602"], key=lambda c: (c.page_pdf, c.chunk_id)):
            if c.section and "비급여실손의료비특별약관" in c.section.replace(" ", "") and c.article \
                    and not any(c.page_pdf <= p <= (c.page_pdf_end or c.page_pdf) for p in cited_pages) \
                    and len(c.text.splitlines()) > 1:
                return c
        self.fail("인용되지 않는 조항 조각을 못 찾았어요")

    def test_clause_changed_outside_any_cited_chunk(self):
        """규칙이 인용하지 않는 조각에 '다만, 체외충격파치료는 보상하지 않습니다'가 더해짐. 줄 확인에는 안 걸리고 판 확인이 건다."""
        c = self.uncited_rider_article()
        last = c.text.splitlines()[-1]
        result, _ = self.drafts(edit(c.chunk_id.replace("KB_4G_2602", ""), last, last + " 다만, 체외충격파치료는 보상하지 않습니다."))
        self.assertTrue(result.passed, result.summary())
        vf = self.vflags(edit(c.chunk_id.replace("KB_4G_2602", ""), last, last + " 다만, 체외충격파치료는 보상하지 않습니다."))
        self.assertEqual([f.reason for f in vf], ["article_changed"], vf)
        self.assertIn("체외충격파치료는보상하지않습니다", vf[0].detail)

    def test_kcd_edition_change_is_flagged(self):
        """'제9차 한국표준질병사인분류' → '제10차': 인용 문장 밖의 실질 변화(실제 24.01 → 26.02에서 제8차 → 제9차)."""
        vf = self.vflags(edit("-p082-03", "제9차 한국표준질병·사인분류", "제10차 한국표준질병·사인분류"))
        self.assertEqual([f.reason for f in vf], ["article_changed"], vf)
        self.assertIn("제10차", vf[0].detail)

    def test_date_example_change_is_not_flagged(self):
        """표의 날짜 예시(2026.1.1 등)는 판마다 바뀌므로 조항 글 비교에서 뺀다. 금액·횟수 숫자는 남긴다."""
        c = next((c for c in CHUNKS["KB_4G_2602"] if c.section and "비급여실손의료비특별약관" in c.section.replace(" ", "")
                  and c.article and D.DATE_RE.search(c.text)), None)
        if c is None:
            self.skipTest("날짜 예시가 든 조각이 없어요")
        m = D.DATE_RE.search(c.text)
        vf = self.vflags(edit(c.chunk_id.replace("KB_4G_2602", ""), m.group(0), "2031.12.31."))
        self.assertEqual(vf, [])

    def test_chunk_boundary_move_is_not_a_change(self):
        """조각 경계만 옮겨져(문장 하나가 앞 조각 끝 → 뒤 조각 처음) 글은 같으면 걸지 않는다(실제 24.01·26.02의 ④ 문장)."""
        a = self.rider_chunk("KB_4G_2602-p083-01")
        head_a, _, rest_a = a.text.partition("\n")
        first_line, _, tail_a = rest_a.partition("\n")
        self.assertTrue(first_line.startswith("④"), first_line)
        def move(c):
            if c.chunk_id.endswith("-p082-03"):
                return c.model_copy(update={"text": c.text + "\n" + first_line})
            if c.chunk_id.endswith("-p083-01"):
                return c.model_copy(update={"text": head_a + "\n" + tail_a})
            return c
        self.assertEqual(self.vflags(move), [])

    def test_one_line_of_shared_table_changed(self):
        """3대비급여 <표1>의 도수치료 줄만 30% → 40%. 주사·MRI 줄에는 같은 문장이 남아 있어도 걸려야 한다(1차 검수 A)."""
        line = next(l for l in next(c for c in CHUNKS["KB_4G_2602"] if c.chunk_id == "KB_4G_2602-p079-02").text.splitlines()
                    if "합산하여 350만원" in l)
        result, ds = self.drafts(edit("-p079-02", line, line.replace("30% 중 큰 금액", "40% 중 큰 금액")))
        self.assertFalse(result.passed)
        self.assertEqual(ds["G4_3NB_MSK_DED_FIXED"].reason, "number_changed")
        self.assertEqual(ds["G4_3NB_MSK_DED_RATIO"].reason, "sibling_flagged")
        self.assertEqual(ds["G4_3NB_MSK_DED_RATIO"].row.status, "draft")

    def test_same_sentence_other_coverage_changed(self):
        """질병비급여 문장(p.78)만 100회 → 180회. 상해비급여의 같은 문장(p.76)에 붙어 통과하면 안 된다(1차 검수 B)."""
        result, ds = self.drafts(edit("-p078-01", "통원 100회를 한도", "통원 180회를 한도"))
        self.assertEqual(ds["G4_NBD_OUT_VISITS"].reason, "number_changed")
        self.assertFalse(result.passed)

    def test_page_inserted(self):
        """p.78과 p.79 사이에 쪽이 하나 끼면 뒤쪽 줄은 한 쪽씩 밀리고, 앞쪽 줄은 그대로. 애매한 줄은 걸린다(1차 검수 C)."""
        def bump(c):
            if c.page_pdf >= 79:
                return c.model_copy(update={"page_pdf": c.page_pdf + 1,
                                            "page_pdf_end": None if c.page_pdf_end is None else c.page_pdf_end + 1})
            return c
        result, ds = self.drafts(bump)
        for s, d in ds.items():
            if d.passed:
                want = ORIG[s].evidence.page_pdf
                self.assertEqual(d.row.evidence.page_pdf, want + (1 if want >= 79 else 0), s)
        self.assertEqual(ds["G4_NBI_OUT_DED_FIXED"].reason, "page_unclear")
        self.assertEqual((ds["G4_NBI_OUT_VISITS"].passed, ds["G4_NBI_OUT_VISITS"].row.evidence.page_pdf), (True, 77))

    def test_clause_added_outside_quote(self):
        """인용은 그대로인데 같은 표에 '다만, 체외충격파치료는 보상하지 않습니다'가 더해짐 → 걸린다(2차 검수 1)."""
        result, ds = self.drafts(edit("-p079-02", "50회까지 보상합니다.", "50회까지 보상합니다. 다만, 체외충격파치료는 보상하지 않습니다."))
        self.assertFalse(result.passed)
        self.assertEqual(ds["G4_3NB_MSK_FIRST_BLOCK"].reason, "context_changed")
        self.assertIn("체외충격파치료는보상하지않습니다", ds["G4_3NB_MSK_FIRST_BLOCK"].detail)

    def test_period_changed_right_before_quote(self):
        """인용 바로 앞 '1년 단위로' → '2년 단위로'(2차 검수 1 B)."""
        result, ds = self.drafts(edit("-p079-02", "1년 단위로 각 상해", "2년 단위로 각 상해"))
        self.assertEqual(ds["G4_3NB_MSK_ANNUAL_AMOUNT"].reason, "context_changed")

    def test_chunk_boundaries_changed(self):
        """글은 같고 p.79 표가 p.78~79 조각으로 묶임 → 쪽을 조각 첫 쪽으로 정하지 않고 건다(2차 검수 3)."""
        def merge(c):
            if c.chunk_id.endswith("-p079-02"):
                return c.model_copy(update={"page_pdf": 78, "page_pdf_end": 79})
            return c
        result, ds = self.drafts(merge)
        self.assertFalse(ds["G4_3NB_MSK_DED_FIXED"].passed)
        self.assertEqual(ds["G4_3NB_MSK_DED_FIXED"].reason, "page_unclear")

    def test_duplicate_block_far_away(self):
        """멀리 떨어진 곳에 350만원 대신 400만원인 같은 특약이 또 있으면 걸린다(2차 검수 5)."""
        src = next(c for c in CHUNKS["KB_4G_2602"] if c.chunk_id == "KB_4G_2602-p079-02")
        dup = src.model_copy(update={"doc_id": self.NEW, "chunk_id": f"{self.NEW}-p120-01", "page_pdf": 120,
                                     "text": src.text.replace("350만원", "400만원")})
        result, ds = self.drafts(extra=[dup])
        self.assertEqual(ds["G4_3NB_MSK_ANNUAL_AMOUNT"].reason, "occurrences_changed")

    def test_reworded_quote_not_found(self):
        result, ds = self.drafts(edit("-p079-02", "최초 10회 보장하고", "처음 10회까지 보장하고"))
        self.assertEqual(ds["G4_3NB_MSK_FIRST_BLOCK"].reason, "quote_not_found")

    def test_refuses_existing_rows_and_bad_source(self):
        with self.assertRaises(ValueError):
            D.make_drafts("KB_4G_2602", RULES, VERSIONS, CHUNKS, DOCUMENTS, "KB_4G_2401")
        versions, documents, chunks = fake_new("KB_4G_2602", self.NEW)
        for bad in ("KB_4G_9999", self.NEW, "KB_5G_2607"):
            with self.assertRaises(ValueError):
                D.make_drafts(self.NEW, RULES, versions, chunks, documents, bad)

    def test_source_version_is_closest_human_checked(self):
        for sale_from, want in ((date(2024, 2, 1), "KB_4G_2401"), (date(2026, 5, 1), "KB_4G_2602")):
            versions, _, _ = fake_new("KB_4G_2602", self.NEW, sale_from=sale_from)
            new = next(v for v in versions if v.doc_id == self.NEW)
            self.assertEqual(D.source_version(new, versions, RULES).doc_id, want)
        # 자동 확인만 된 판(26.02를 자동확인으로 바꿔 봄)은 더 가까워도 원본으로 쓰지 않는다
        auto = [r.model_copy(update={"doc_ids": ["KB_4G_2602"], "checked_by": D.AUTO_CHECKER})
                if r.layer == "policy" and r.doc_ids == ["KB_4G_2401", "KB_4G_2602"] else r for r in RULES]
        auto += [r.model_copy(update={"rule_id": r.rule_id + "_V2401", "doc_ids": ["KB_4G_2401"]})
                 for r in RULES if r.layer == "policy" and r.doc_ids == ["KB_4G_2401", "KB_4G_2602"]]
        versions, _, _ = fake_new("KB_4G_2602", self.NEW)
        new = next(v for v in versions if v.doc_id == self.NEW)
        self.assertEqual(D.source_version(new, versions, auto).doc_id, "KB_4G_2401")

    def test_notes_do_not_pile_up(self):
        _, ds = self.drafts()
        again = ds["G4_3NB_MSK_DED_FIXED"].row
        self.assertIn("(KB_4G_2602)", again.note)
        self.assertEqual(D.base_note(again.note), ORIG["G4_3NB_MSK_DED_FIXED"].note)
        self.assertIsNone(D.base_note("[자동 확인] ← G4_X (KB_4G_2602)"))

    def test_row_to_csv_round_trip(self):
        for cells, r in zip(D.read_table_cells(), ALL_RULES):
            self.assertEqual(D.row_to_csv(r), cells, r.rule_id)


class Gen5Test(unittest.TestCase):
    NEW = "KB_5G_2699"

    def drafts(self, mod=lambda c: c, drop_page=None):
        versions, documents, chunks = fake_new("KB_5G_2607", self.NEW, mod)
        if drop_page:
            chunks[self.NEW] = [c for c in chunks[self.NEW] if not c.page_pdf <= drop_page <= (c.page_pdf_end or c.page_pdf)]
        src, ds = D.make_drafts(self.NEW, RULES, versions, chunks, documents, "KB_5G_2607")
        return D.check_result(self.NEW, src, ds), by_source(ds)

    def test_copy_passes_including_public_standard_row(self):
        result, ds = self.drafts()
        self.assertTrue(result.passed, result.summary())
        self.assertEqual(result.rows, 46)  # 10/30 비중증 MRI 공제·한도 3줄 추가
        fsc = ds["FSC_G5_MANAGED_BENEFIT"].row
        self.assertEqual((fsc.doc_ids, fsc.evidence.doc_id, fsc.status), ([self.NEW], "FSC_GEN5_QA_2605", "verified"))

    def test_leading_digit_change(self):
        """'5만원과' → '15만원과'. 앞자리 숫자가 붙어도 같은 문장으로 보면 안 된다(1차 검수 D)."""
        result, ds = self.drafts(edit("-p096-05", "5만원과", "15만원과"))
        self.assertEqual(ds["G5_NSI_OUT_DED_FIXED"].reason, "number_changed")

    def test_annual_amount_change(self):
        result, ds = self.drafts(lambda c: c.model_copy(update={"text": c.text.replace("350만원", "400만원")}))
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_AMOUNT"].reason, "number_changed")
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_AMOUNT"].row.value, 3500000)
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_COUNT"].reason, "sibling_flagged")

    def test_clause_removed_from_other_rider(self):
        """특약2의 '단순한 피로' 면책 문장이 빠지면 특약1의 같은 문장에 붙어 통과하면 안 된다(2차 검수 2)."""
        result, ds = self.drafts(edit("-p103-01", "단순한 피로 또는 권태", "단순한 권태"))
        for rid in ("G5_NSI_EXCL_FATIGUE", "G5_NSD_EXCL_FATIGUE", "G5_NSMRI_EXCL_FATIGUE"):
            self.assertFalse(ds[rid].passed, rid)

    def test_missing_page(self):
        result, ds = self.drafts(drop_page=86)
        self.assertIn(ds["G5_S3NB_MSK_DED_FIXED"].reason, ("quote_not_found", "occurrences_changed"))
        self.assertFalse(result.passed)


class PdfPageTest(unittest.TestCase):
    """쪽 불분명 줄의 쪽을 PDF 쪽 글로 정하기(10/28 26.05판 리허설: 글은 같고 쪽 경계만 옮겨져 10줄이 걸림).
    조각 쪽 차이가 갈려도 PDF 쪽에서 찾은 곳이 조각에서 찾은 곳과 하나하나 맞으면 그 쪽을 쓰고, 못 정하면 그대로 건다."""
    OLD, NEW = "KB_5G_2607", "KB_5G_2699"

    @staticmethod
    def chunk(doc_id, n, text, start, end=None):
        return Chunk(chunk_id=f"{doc_id}-p{start:03d}-{n:02d}", doc_id=doc_id, text=text, layer="policy", generation=5,
                     version_label="26.07", section="특별약관2(비중증 비급여 실손의료비)", page_pdf=start, page_pdf_end=end)

    @staticmethod
    def rule(rule_id, **evidence):
        r = ORIG[rule_id]
        return r.model_copy(update={"evidence": r.evidence.model_copy(update=evidence)})

    @staticmethod
    def pages(texts):
        """{(doc_id, 쪽): 글} → page_text 함수. 없는 쪽은 빈 쪽."""
        return lambda doc_id, page: D.norm(texts.get((doc_id, page), "빈 쪽"))

    def test_page_break_moved(self):
        """옛 판 p.103 한 쪽이던 조각이 새 판 p.101~102에 걸침(쪽 차이 -2·-1). PDF 쪽 글로 보면 인용은 p.102에 있다."""
        r = ORIG["G5_NSI_EXCL_FATIGUE"]
        text = "1. " + r.evidence.quote + " 가. 단순한 피로"
        old, new = [self.chunk(self.OLD, 1, text, 103)], [self.chunk(self.NEW, 1, text, 101, 102)]
        self.assertEqual(D.locate(r, old, new, -1).reason, "page_unclear")
        loc = D.locate(r, old, new, -1, self.pages({(self.OLD, 103): text, (self.NEW, 101): "앞 조항", (self.NEW, 102): text}))
        self.assertEqual((loc.passed, loc.page), (True, 102), loc)
        self.assertIn("PDF 쪽 글", loc.detail)

    def dup_on_same_page(self, article):
        """같은 쪽(옛 p.100)에 같은 문장이 보상 조항 단서와 면책 15호로 두 번. 새 판에서는 p.98·p.99로 갈린다(실제 26.05 주사 줄)."""
        r = self.rule("G5_NSI_EXCL_INJ", article=article)
        q = r.evidence.quote
        a, b = f"치료목적으로 보아 보상합니다(다만, {q}은 제외)", f"15. {q}"
        old = [self.chunk(self.OLD, 1, a, 100), self.chunk(self.OLD, 2, b, 100)]
        new = [self.chunk(self.NEW, 1, a, 98, 99), self.chunk(self.NEW, 2, b, 99)]
        texts = {(self.OLD, 100): a + " " + b, (self.NEW, 98): a, (self.NEW, 99): b}
        return D.locate(r, old, new, -1, self.pages(texts))

    def test_same_sentence_twice_on_page_picked_by_item_number(self):
        loc = self.dup_on_same_page("특별약관2 제4조 (1)상해비급여 15호")
        self.assertEqual((loc.passed, loc.page), (True, 99), loc)

    def test_same_sentence_twice_on_page_without_item_number(self):
        """조항에 호 번호가 없으면 둘 중 어느 것인지 몰라 그대로 건다(아무 쪽이나 고르지 않는다)."""
        loc = self.dup_on_same_page("특별약관2 제4조")
        self.assertEqual((loc.passed, loc.reason), (False, "page_unclear"), loc)

    def two_places(self, page, new_texts):
        """같은 문장이 옛 판 p.10·p.12에, 새 판 조각은 p.9~10·p.11에(쪽 차이 -1·0). 근거 쪽 page인 줄을 new_texts 쪽 글로
        찾는다(Q 자리에 그 문장)."""
        r = self.rule("G5_NSI_EXCL_FATIGUE", page_pdf=page)
        text = "1. " + r.evidence.quote
        old = [self.chunk(self.OLD, 1, text, 10), self.chunk(self.OLD, 1, text, 12)]
        new = [self.chunk(self.NEW, 1, text, 9, 10), self.chunk(self.NEW, 1, text, 11)]
        texts = {(self.OLD, 10): text, (self.OLD, 12): text, **{(self.NEW, p): t.replace("Q", text) for p, t in new_texts.items()}}
        return D.locate(r, old, new, -1, self.pages(texts))

    def test_pdf_with_extra_occurrence_is_not_trusted(self):
        """PDF 쪽 글에 조각에는 없는 같은 문장이 하나 더 있으면(머리글 등) 차례로 짝지은 쪽이 밀린다 → 믿지 않는다.
        믿으면 p.12 줄이 p.10으로 간다(맞는 쪽은 p.11)."""
        loc = self.two_places(12, {9: "머리글 Q", 10: "Q", 11: "Q"})
        self.assertEqual((loc.passed, loc.reason), (False, "page_unclear"), loc)

    def test_pdf_outside_chunk_pages_is_not_trusted(self):
        """PDF에서 찾은 쪽이 짝지은 조각의 쪽 범위 밖이면(다른 판 PDF를 가리킨 문서 목록 등) 믿지 않는다.
        믿으면 p.10 줄이 조각(p.9~10) 밖인 p.11로 간다."""
        loc = self.two_places(10, {11: "Q Q"})
        self.assertEqual((loc.passed, loc.reason), (False, "page_unclear"), loc)

    def test_real_pdf_page_text(self):
        """조각을 만들 때와 같은 쪽 읽기(2단·표 칸)여야 인용이 잡힌다. pdfplumber extract_text로는 통원 한도 문장을 못 찾았다."""
        pages = D.PdfPages(DOCUMENTS)
        self.addCleanup(pages.close)
        cap = D.norm(ORIG["G5_SI_OUT_CAP_VISIT"].evidence.quote)
        self.assertIn(cap, pages(self.OLD, 92))
        self.assertNotIn(cap, pages(self.OLD, 91))
        self.assertIsNone(pages("KB_5G_9999", 92))
        self.assertIsNone(pages(self.OLD, 9999))

    def test_make_drafts_reads_pdf_for_unclear_rows(self):
        """복사 판에서 피로 면책 조각(p.103)만 p.102~103으로 넓힘 → 조각 쪽으로는 못 정하고, 복사 판 PDF(= 26.07 PDF)로 p.103."""
        def widen(c):
            return c.model_copy(update={"page_pdf": 102, "page_pdf_end": 103}) if c.chunk_id.endswith("-p103-01") else c
        versions, documents, chunks = fake_new(self.OLD, self.NEW, widen)
        fatigue = ("G5_NSI_EXCL_FATIGUE", "G5_NSD_EXCL_FATIGUE", "G5_NSMRI_EXCL_FATIGUE")
        _, ds = D.make_drafts(self.NEW, RULES, versions, chunks, documents, self.OLD)
        self.assertEqual({by_source(ds)[s].reason for s in fatigue}, {"page_unclear"})
        pages = D.PdfPages(documents)
        self.addCleanup(pages.close)
        src, ds = D.make_drafts(self.NEW, RULES, versions, chunks, documents, self.OLD, page_text=pages)
        self.assertTrue(D.check_result(self.NEW, src, ds).passed, D.check_result(self.NEW, src, ds).summary())
        for s in fatigue:
            d = by_source(ds)[s]
            self.assertEqual((d.row.evidence.page_pdf, d.row.evidence.quote), (103, ORIG[s].evidence.quote), s)
            self.assertIn("PDF 쪽 글", d.row.note, s)


class DraftRulesFilesTest(unittest.TestCase):
    """draft_rules()가 쓰는 파일: 통과면 규칙표, 걸리면 rules/drafts/. 임시 폴더에 저장소 파일을 복사해 돌린다."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.paths = {"rules_path": self.tmp / "rule_table.csv", "drafts_dir": self.tmp / "drafts",
                      "chunks_path": self.tmp / "chunks.jsonl", "versions_path": self.tmp / "policy_versions.json",
                      "documents_path": self.tmp / "documents.json"}
        D.write_table_cells([D.row_to_csv(r) for r in RULES], self.paths["rules_path"])

    def setup_new(self, mod=lambda c: c, new="KB_4G_2699", extra=()):
        versions, documents, chunks = fake_new("KB_4G_2602", new, mod, extra=extra)
        self.paths["versions_path"].write_text(json.dumps([v.model_dump(mode="json") for v in versions], ensure_ascii=False),
                                               encoding="utf-8")
        self.paths["documents_path"].write_text(json.dumps(list(documents.values()), ensure_ascii=False), encoding="utf-8")
        with open(self.paths["chunks_path"], "w", encoding="utf-8") as f:
            for cs in chunks.values():
                for c in cs:
                    f.write(c.model_dump_json() + "\n")
        return new

    def run_draft(self, new, **kw):
        # 복사 판의 문서 목록은 옛 판 PDF를 가리키므로(보종 25091·26.02 ≠ 99999·26.99) 표지 대조는 따로 시험한다
        kw.setdefault("check_cover", False)
        return D.draft_rules(new, source_doc_id="KB_4G_2602", **self.paths, **kw)

    def test_unclear_page_read_from_pdf(self):
        """버튼 흐름(draft_rules 기본값)은 조각 쪽으로 못 정한 줄을 PDF 쪽 글로 정한다. p.79 표가 p.78~79 조각으로 묶여도
        복사 판 PDF(= 26.02 PDF)에서 인용은 p.79라 모두 통과. read_pages=False면 지금처럼 걸린다."""
        def merge(c):
            return c.model_copy(update={"page_pdf": 78, "page_pdf_end": 79}) if c.chunk_id.endswith("-p079-02") else c
        new = self.setup_new(merge)
        held = self.run_draft(new, write=False, read_pages=False)
        self.assertIn("G4_3NB_MSK_DED_FIXED_V2699", {f.rule_id for f in held.flagged})
        result = self.run_draft(new, write=False)
        self.assertTrue(result.passed, result.summary())

    def test_version_flag_holds_rows_until_note_is_deleted(self):
        """줄은 모두 통과했는데 새 조항이 더해짐 → 규칙표에 넣지 않고 drafts + _판확인.txt. 파일을 지워야 accept."""
        base = next(c for c in CHUNKS["KB_4G_2602"] if c.chunk_id == "KB_4G_2602-p082-03")
        extra = base.model_copy(update={"doc_id": "KB_4G_2699", "chunk_id": "KB_4G_2699-p082-09",
                                        "article": "제4조의3(새로 더한 면책)", "page_pdf": 82, "page_pdf_end": None,
                                        "text": "제4조의3(새로 더한 면책)\n회사는 체외충격파치료 비용을 보상하지 않습니다."})
        new = self.setup_new(extra=[extra])
        result = self.run_draft(new)
        self.assertFalse(result.passed)
        self.assertEqual(result.flagged, [])
        self.assertEqual([f.reason for f in result.version_flags], ["article_added"])
        self.assertEqual(result.written_to, str(self.paths["drafts_dir"] / f"{new}.csv"))
        self.assertNotIn(new, {d for r in load_rule_table(self.paths["rules_path"]) for d in r.doc_ids})
        note = D.version_note_path(new, self.paths["drafts_dir"])
        self.assertIn("제4조의3", note.read_text(encoding="utf-8"))
        self.assertEqual(D.version_state(new, load_rule_table(self.paths["rules_path"]), self.paths["drafts_dir"]), "held")
        problems = self.accept(new)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("판확인", problems[0])
        note.unlink()   # 사람이 읽고 문제없다고 판단
        self.assertEqual(self.accept(new), [])
        self.assertEqual(D.version_state(new, load_rule_table(self.paths["rules_path"]), self.paths["drafts_dir"]), "auto_checked")

    def test_cover_mismatch_holds_version(self):
        """표지 대조를 켜면 복사 판(목록 99999·26.99, PDF는 옛 판 25091·26.02)은 표지 불일치로 걸린다."""
        new = self.setup_new()
        result = self.run_draft(new, write=False, check_cover=True)
        self.assertFalse(result.passed)
        self.assertEqual([f.reason for f in result.version_flags], ["cover_mismatch"], result.summary())
        self.assertIn("25091", result.version_flags[0].detail)
        self.assertIn("26.02", result.version_flags[0].detail)

    def accept(self, new):
        return D.accept_drafts(new, self.paths["rules_path"], self.paths["drafts_dir"])

    def test_pass_goes_to_rule_table(self):
        new = self.setup_new()
        result = self.run_draft(new)
        self.assertTrue(result.passed)
        rules = load_rule_table(self.paths["rules_path"])
        self.assertEqual(len(rules), len(RULES) + 24)
        self.assertEqual(D.version_state(new, rules, self.paths["drafts_dir"]), "auto_checked")
        self.assertEqual(D.version_state("KB_4G_2602", rules, self.paths["drafts_dir"]), "checked")
        with self.assertRaises(ValueError):  # 다시 돌려도 두 번 넣지 않는다
            self.run_draft(new)

    def test_flagged_goes_to_drafts_then_accept(self):
        new = self.setup_new(edit("-p078-01", "통원 100회를 한도", "통원 180회를 한도"))
        before = self.paths["rules_path"].read_bytes()
        result = self.run_draft(new)
        self.assertFalse(result.passed)
        self.assertEqual(self.paths["rules_path"].read_bytes(), before)  # 규칙표는 그대로 → 금액 보류
        pending = D.drafts_path(new, self.paths["drafts_dir"])
        self.assertEqual(result.written_to, str(pending))
        self.assertTrue(pending.read_bytes().startswith(b"\xef\xbb\xbf"))  # 엑셀로 열어도 한글이 안 깨지게(2차 검수 4)
        self.assertEqual(D.version_state(new, RULES, self.paths["drafts_dir"]), "held")
        self.assertFalse(self.run_draft(new, write=False).passed)  # 확인만은 drafts가 있어도 된다
        with self.assertRaises(ValueError):  # 사람이 고치는 중인 파일을 덮어쓰지 않는다
            self.run_draft(new)

        rows = load_rule_table(pending)
        flagged = [r for r in rows if r.status == "draft"]
        self.assertEqual({r.rule_id for r in flagged}, {f.rule_id for f in result.flagged})
        sheet = D.sheet_rows(rows, new, DOCUMENTS)
        self.assertEqual(len(sheet), len(flagged))
        self.assertEqual(list(sheet[0]), D.SHEET_COLUMNS)

        self.assertTrue(self.accept(new))  # 아직 draft가 남으면 옮기지 않는다
        cells = D.read_table_cells(pending)
        for c in cells:  # 사람이 걸린 줄을 고쳐 verified로(질병 통원 180회)
            if c["status"] == "draft":
                if c["rule_id"].startswith("G4_NBD_OUT_VISITS"):
                    c["value"] = "180"
                c["status"], c["checked_by"] = "verified", "이윤지"
        # 줄을 하나 지우면 옮기지 않는다(한도 줄이 빠진 채 계산되지 않게)
        D.write_table_cells([c for c in cells if not c["rule_id"].startswith("G4_NBD_OUT_CAP_VISIT")], pending)
        self.assertTrue(any("G4_NBD_OUT_CAP_VISIT" in p for p in self.accept(new)))
        D.write_table_cells(cells, pending)
        self.assertTrue(pending.read_bytes().startswith(b"\xef\xbb\xbf"))  # 다시 써도 BOM 유지
        # 같은 변화(질병 통원 100회 → 180회)가 판 확인(조항 글 다름)에도 걸려 _판확인.txt가 있다. 읽고 지워야 옮긴다
        note = D.version_note_path(new, self.paths["drafts_dir"])
        self.assertEqual([f.reason for f in result.version_flags], ["article_changed"], result.summary())
        self.assertIn("180", note.read_text(encoding="utf-8"))
        problems = self.accept(new)
        self.assertTrue(problems and "판확인" in problems[0], problems)
        note.unlink()
        # 엑셀에 열려 있어 옮길 수 없으면 아무것도 바꾸지 않는다(2차 검수 8)
        before = self.paths["rules_path"].read_bytes()
        with mock.patch.object(Path, "rename", side_effect=PermissionError(13, "열려 있음", str(pending))):
            problems = self.accept(new)
        self.assertTrue(problems and "열려 있" in problems[0], problems)
        self.assertEqual(self.paths["rules_path"].read_bytes(), before)
        self.assertTrue(pending.exists())

        self.assertEqual(self.accept(new), [])
        self.assertFalse(pending.exists())
        rules = load_rule_table(self.paths["rules_path"])
        self.assertEqual(next(r.value for r in rules if r.rule_id == "G4_NBD_OUT_VISITS_V2699"), 180)
        self.assertEqual(D.version_state(new, rules, self.paths["drafts_dir"]), "auto_checked")


class CoverTest(unittest.TestCase):
    """PDF 표지의 보종·판 이름 대조(cover_flags). 팀 약관 세 판의 실제 PDF로 본다."""

    def test_real_covers_match_version_list(self):
        for v in VERSIONS:
            self.assertEqual(D.cover_flags(v, DOCUMENTS), [], v.doc_id)
            self.assertEqual(D.read_cover(D.ROOT / DOCUMENTS[v.doc_id]["file"]), (v.product_code, v.version_label), v.doc_id)

    def test_other_product_code_or_label_is_flagged(self):
        v = next(v for v in VERSIONS if v.doc_id == "KB_4G_2602")
        code = D.cover_flags(v.model_copy(update={"product_code": "99999"}), DOCUMENTS)
        self.assertEqual([f.reason for f in code], ["cover_mismatch"])
        self.assertIn("보종 표지 25091 ≠ 목록 99999", code[0].detail)
        label = D.cover_flags(v.model_copy(update={"version_label": "26.99"}), DOCUMENTS)
        self.assertIn("판 이름 표지 26.02 ≠ 목록 26.99", label[0].detail)
        # 판 목록에 보종이 없으면 판 이름만 대조한다
        self.assertEqual(D.cover_flags(v.model_copy(update={"product_code": None}), DOCUMENTS), [])

    def test_missing_or_unreadable_pdf_is_flagged(self):
        v = next(v for v in VERSIONS if v.doc_id == "KB_4G_2602")
        self.assertEqual([f.reason for f in D.cover_flags(v, {})], ["cover_unreadable"])
        self.assertEqual([f.reason for f in D.cover_flags(v, {"KB_4G_2602": {"file": "data/raw/없음.pdf"}})], ["cover_unreadable"])
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "깨짐.pdf").write_bytes(b"not a pdf")
        bad = D.cover_flags(v, {"KB_4G_2602": {"file": str(tmp / "깨짐.pdf")}})
        self.assertEqual([f.reason for f in bad], ["cover_unreadable"], bad)


class SheetApplyTest(unittest.TestCase):
    def cells(self):
        rows = [ORIG["G4_NBI_EXCL_FATIGUE"], ORIG["G4_3NB_MSK_ANNUAL_AMOUNT"], ORIG["G4_NBI_OUT_DED_FIXED"]]
        return [dict(D.row_to_csv(r), status=s, checked_by=w)
                for r, s, w in zip(rows, ("draft", "draft", "verified"), ("", "", "정재우"))]

    def test_excel_changed_cells_still_apply(self):
        """엑셀을 거치면 true → TRUE, 3500000 → 3,500,000으로 바뀐다(1차 검수 3)."""
        cells = self.cells()
        sheet = [{"rule_id": "G4_NBI_EXCL_FATIGUE", "값": "TRUE", "PDF 쪽": "83", "결과": "맞음", "대조자": "이윤지"},
                 {"rule_id": "G4_3NB_MSK_ANNUAL_AMOUNT", "값": "3,500,000", "PDF 쪽": "79", "결과": "맞음", "대조자": "이윤지"}]
        done, left = D.apply_sheet(cells, sheet)
        self.assertEqual((len(done), left), (2, []))

    def test_skips_verified_duplicate_and_changed(self):
        cells = self.cells()
        sheet = [{"rule_id": "G4_NBI_OUT_DED_FIXED", "값": "30000", "PDF 쪽": "77", "결과": "맞음", "대조자": "누군가"},
                 {"rule_id": "G4_NBI_EXCL_FATIGUE", "값": "true", "PDF 쪽": "83", "결과": "맞음", "대조자": "이윤지"},
                 {"rule_id": "G4_NBI_EXCL_FATIGUE", "값": "true", "PDF 쪽": "83", "결과": "다름", "대조자": "이윤지"},
                 {"rule_id": "G4_3NB_MSK_ANNUAL_AMOUNT", "값": "999", "PDF 쪽": "79", "결과": "맞음", "대조자": "이윤지"}]
        done, left = D.apply_sheet(cells, sheet)
        self.assertEqual(done, [])
        self.assertEqual(cells[2]["checked_by"], "정재우")  # 이미 verified인 줄의 대조자를 덮지 않는다
        self.assertEqual(len(left), 3)

    def test_human_disagrees_with_auto_checked_row(self):
        """자동 확인 줄을 사람이 '다름'으로 보면 draft로 돌린다(2차 검수 7)."""
        cells = self.cells()
        cells[2]["checked_by"] = D.AUTO_CHECKER
        sheet = [{"rule_id": "G4_NBI_OUT_DED_FIXED", "값": "30000", "PDF 쪽": "77", "결과": "다름", "대조자": "이윤지",
                  "대조 메모(다르면 원문 문장)": "4만원"}]
        D.apply_sheet(cells, sheet)
        self.assertEqual((cells[2]["status"], cells[2]["checked_by"]), ("draft", ""))
        self.assertTrue(cells[2]["note"].startswith(D.MARK_HUMAN))


class LlmTest(unittest.TestCase):
    """걸린 줄만, 줄 하나에 호출 한 번. 가짜 LLM."""
    NEW = "KB_5G_2699"
    FOREIGN = "다른문서조각표시"

    @classmethod
    def setUpClass(cls):
        versions, documents, chunks = fake_new("KB_5G_2607", cls.NEW)
        chunks[cls.NEW] = [c for c in chunks[cls.NEW] if not c.page_pdf <= 86 <= (c.page_pdf_end or c.page_pdf)]
        _, ds = D.make_drafts(cls.NEW, RULES, versions, chunks, documents, "KB_5G_2607")
        cls.rows = [d.row for d in ds]
        foreign = Chunk(chunk_id="KB_4G_2602-p086-99", doc_id="KB_4G_2602", text=cls.FOREIGN, layer="policy",
                        generation=4, version_label="26.02", page_pdf=86)
        cls.chunks = [c for cs in chunks.values() for c in cs] + [foreign]  # 다른 문서 조각이 섞여 와도 그 판 조각만 쓴다
        cls.targets = D.llm_targets(cls.rows, cls.NEW)

    def fake(self, answer, fail_at=None):
        calls = []

        def extract(system, user):
            calls.append(user)
            if fail_at is not None and len(calls) == fail_at:
                raise RuntimeError("한도 초과")
            return answer(user)
        out, error = D.run_llm(self.rows, self.NEW, self.chunks, extract)
        return out, error, calls

    def test_targets_skip_non_numeric_values(self):
        """가입금액(SUM_INSURED)·면책(true) 줄은 걸려도 LLM에 보내지 않는다(1차 검수 2·11)."""
        versions, documents, chunks = fake_new("KB_4G_2602", "KB_4G_2699", edit("-p084-02", "통원 1회당 20만원", "통원 1회당 30만원"))
        _, ds = D.make_drafts("KB_4G_2699", RULES, versions, chunks, documents, "KB_4G_2602")
        caps = [d.row for d in ds if d.source_id.endswith("_OUT_CAP_VISIT")]
        self.assertTrue(caps and all(r.status == "draft" and r.value == "SUM_INSURED" for r in caps))
        self.assertFalse({r.rule_id for r in caps} & {r.rule_id for r in D.llm_targets([d.row for d in ds], "KB_4G_2699")})

    def test_only_this_version_chunks(self):
        _, _, calls = self.fake(lambda user: ExtractedNumbers(items=[]))
        self.assertEqual(len(calls), len(self.targets))
        self.assertTrue(all(self.FOREIGN not in c for c in calls))

    def test_value_from_llm_stays_draft(self):
        def answer(user):
            param = user.split("규칙 종류(param): ")[1].split(" ")[0]
            return ExtractedNumbers(items=[ExtractedNumber(param=param, value=40000 if param == "deductible_fixed_krw" else 0.4,
                                                           source_id=1)])
        out, error, _ = self.fake(answer)
        self.assertIsNone(error)
        d = next(r for r in out if r.rule_id == "G5_S3NB_MSK_DED_FIXED_V2699")
        self.assertEqual((d.value, d.status), (40000, "draft"))
        self.assertTrue(d.note.startswith(D.MARK_LLM))

    def test_failure_keeps_paid_results(self):
        """세 번째 호출에서 실패하면 앞의 두 줄은 돌려준다(1차 검수 6)."""
        out, error, calls = self.fake(lambda user: ExtractedNumbers(items=[]), fail_at=3)
        self.assertEqual((len(out), len(calls)), (2, 3))
        self.assertIsInstance(error, RuntimeError)


class CalcTest(unittest.TestCase):
    """계산과 맞물리는 곳: 걸린 판은 금액 없음, 자동 확인 통과 판은 원래와 같은 금액, draft 줄은 금액 막기."""

    @classmethod
    def setUpClass(cls):
        cls.gold = {g.item_id: g for g in read_jsonl(GOLD, GoldItem)}
        q = cls.gold["Q15"]  # 4세대 26.02, 비급여 도수 10만 원. 6/30 진료면 7만 원
        cls.ci = calc_input_from_gold(q, {"KB_4G_2602": 4}).model_copy(
            update={"visit": q.input.visit.model_copy(update={"visit_date": date(2026, 6, 30)})})

    def test_held_version_never_computes(self):
        """걸린 판은 규칙표에 줄이 없다. 그 판 정답 문항 어느 것도 금액이 나오지 않는다(팀 약속 '금액만 보류')."""
        rules = without("KB_4G_2602")
        for g in self.gold.values():
            if g.expected.doc_id == "KB_4G_2602":
                r = calculate(calc_input_from_gold(g, {"KB_4G_2602": 4}), rules)
                self.assertNotEqual(r.amount_status, "computed", g.item_id)

    def test_auto_checked_rows_compute_same_amount(self):
        versions, documents, chunks = fake_new("KB_4G_2602", "KB_4G_2699")
        _, ds = D.make_drafts("KB_4G_2699", RULES, versions, chunks, documents, "KB_4G_2602")
        self.assertTrue(all(d.passed for d in ds))
        ci = self.ci.model_copy(update={"doc_id": "KB_4G_2699"})
        r = calculate(ci, RULES + [d.row for d in ds])
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertTrue(all(e.doc_id == "KB_4G_2699" for e in r.evidence if e.doc_id.startswith("KB_")))

    def test_draft_rows_block_amount(self):
        policy = [r.model_copy(update={"status": "draft"}) if r.rule_id == "G4_3NB_MSK_DED_FIXED" else r for r in RULES]
        with self.assertRaises(CalcNotSupported):
            calculate(self.ci, policy)
        self.assertEqual(D.version_state("KB_4G_2602", policy), "held")
        # 어느 판에도 묶이지 않은 기준 줄(복지부 관리급여)이 draft여도 막는다(1차 검수 7)
        standard = [r.model_copy(update={"status": "draft"}) if r.rule_id.startswith("MOHW_DOSU") else r for r in RULES]
        with self.assertRaises(CalcNotSupported):
            calculate(self.ci, standard)
        # 다른 판에만 걸린 draft 줄은 이 판을 막지 않는다. 규칙표에 약관 줄이 없는 판의 기준 줄도 마찬가지(2차 검수 10)
        other = [r.model_copy(update={"status": "draft"}) if r.rule_id.startswith("G5_") else r for r in RULES]
        fsc = next(r for r in RULES if r.rule_id == "FSC_G5_MANAGED_BENEFIT")
        other.append(fsc.model_copy(update={"rule_id": "FSC_G5_MANAGED_BENEFIT_V2699", "doc_ids": ["KB_5G_2699"], "status": "draft"}))
        self.assertEqual(calculate(self.ci, other).amount_krw, 70000)


if __name__ == "__main__":
    unittest.main()
