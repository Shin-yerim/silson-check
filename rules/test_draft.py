"""새 판 규칙표 자동 확인(rules/draft.py) 테스트. 팀 약관을 '목록에 없던 새 판'으로 치고 다시 들여온다.

- 진짜 다른 판: 24.01판을 새 판으로 치고 26.02판 규칙에서 옮긴다(규칙표에서 24.01을 뺌).
- 복사 판: 26.02·26.07 조각을 다른 doc_id(KB_4G_2699·KB_5G_2699)로 복사해 새 판으로 친다. 복사본만 고쳐
  '숫자 한 곳만 바뀜'·'쪽 하나 끼움' 같은 경우를 만든다(옛 판 근거 조각은 그대로).
금액이 나가는 길(자동 확인 통과 → 규칙표)이라 '조용히 통과'를 가장 먼저 막는다. LLM은 가짜 함수, 파일은 임시 폴더에만 쓴다.
옮겨 올 판은 테스트마다 정해 둔다(실제 규칙표에 새 판이 들어와도 테스트가 바뀌지 않게).

실행(저장소 맨 위에서): python -m unittest rules.test_draft
"""

import csv
import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import ExtractedNumber, ExtractedNumbers, GoldItem, load_rule_table, read_jsonl  # noqa: E402
from rules import draft as D  # noqa: E402
from rules.calc import CalcNotSupported, calculate  # noqa: E402
from rules.test_calc import GOLD, calc_input_from_gold  # noqa: E402

RULES = load_rule_table(D.RULES_PATH)
VERSIONS = D.load_versions()
DOCUMENTS = D.load_documents()
CHUNKS = D.load_chunks_by_doc()
ORIG = {r.rule_id: r for r in RULES}


def without(doc_id):
    """규칙표에서 doc_id를 뺀다(그 판에만 걸린 줄은 지움)."""
    out = []
    for r in RULES:
        ids = [d for d in r.doc_ids if d != doc_id]
        if ids:
            out.append(r.model_copy(update={"doc_ids": ids}))
    return out


def fake_new(base, new_id, mod=lambda c: c, sale_from=date(2026, 5, 1)):
    """base 판 조각을 new_id로 복사한 새 판. mod로 복사본 조각만 고친다. (판 목록, 문서 목록, 조각)."""
    v = next(v for v in VERSIONS if v.doc_id == base)
    versions = VERSIONS + [v.model_copy(update={"doc_id": new_id, "version_label": "26.99", "product_code": "99999",
                                                "sale_from": sale_from, "sale_to": None})]
    documents = dict(DOCUMENTS, **{new_id: dict(DOCUMENTS[base], doc_id=new_id)})
    chunks = dict(CHUNKS)
    chunks[new_id] = [mod(c.model_copy(update={"doc_id": new_id, "chunk_id": c.chunk_id.replace(base, new_id)}))
                      for c in CHUNKS[base]]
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

    def drafts(self, mod=lambda c: c):
        versions, documents, chunks = fake_new("KB_4G_2602", self.NEW, mod)
        src, ds = D.make_drafts(self.NEW, RULES, versions, chunks, documents, "KB_4G_2602")
        return D.check_result(self.NEW, src, ds), by_source(ds)

    def test_real_other_version_2401_all_pass(self):
        """24.01판을 새 판으로 치고 26.02판 규칙을 옮기면 24줄 모두 통과, 쪽·값은 사람이 대조한 규칙표 그대로."""
        src, ds = D.make_drafts("KB_4G_2401", without("KB_4G_2401"), VERSIONS, CHUNKS, DOCUMENTS, "KB_4G_2602")
        result = D.check_result("KB_4G_2401", src, ds)
        self.assertTrue(result.passed, result.summary())
        self.assertEqual(result.rows, 24)
        for d in ds:
            want = ORIG[d.source_id]
            self.assertEqual((d.row.value, d.row.evidence.page_pdf, d.row.evidence.page_printed),
                             (want.value, want.evidence.page_pdf, want.evidence.page_printed), d.source_id)
            self.assertEqual((d.row.doc_ids, d.row.status, d.row.checked_by), (["KB_4G_2401"], "verified", D.AUTO_CHECKER))
            self.assertEqual(d.row.rule_id, d.source_id + "_V2401")

    def test_copy_passes_with_same_pages(self):
        result, ds = self.drafts()
        self.assertTrue(result.passed, result.summary())
        for s, d in ds.items():
            self.assertEqual(d.row.evidence.page_pdf, ORIG[s].evidence.page_pdf, s)

    def test_one_line_of_shared_table_changed(self):
        """3대비급여 <표1>의 도수치료 줄만 30% → 40%. 주사·MRI 줄에는 같은 문장이 남아 있어도 걸려야 한다(리뷰 A)."""
        line = next(l for l in next(c for c in CHUNKS["KB_4G_2602"] if c.chunk_id == "KB_4G_2602-p079-02").text.splitlines()
                    if "합산하여 350만원" in l)
        result, ds = self.drafts(edit("-p079-02", line, line.replace("30% 중 큰 금액", "40% 중 큰 금액")))
        self.assertFalse(result.passed)
        self.assertEqual(ds["G4_3NB_MSK_DED_FIXED"].reason, "number_changed")
        self.assertEqual(ds["G4_3NB_MSK_DED_RATIO"].reason, "sibling_flagged")
        self.assertEqual(ds["G4_3NB_MSK_DED_RATIO"].row.status, "draft")

    def test_same_sentence_other_coverage_changed(self):
        """질병비급여 문장(p.78)만 100회 → 180회. 상해비급여의 같은 문장(p.76)에 붙어 통과하면 안 된다(리뷰 B)."""
        result, ds = self.drafts(edit("-p078-01", "통원 100회를 한도", "통원 180회를 한도"))
        self.assertEqual(ds["G4_NBD_OUT_VISITS"].reason, "number_changed")
        self.assertFalse(result.passed)

    def test_page_inserted(self):
        """p.78과 p.79 사이에 쪽이 하나 끼면 뒤쪽 줄은 한 쪽씩 밀리고, 앞쪽 줄은 그대로. 애매한 줄은 걸린다(리뷰 C)."""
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

    def test_source_version_is_closest_by_sale_date(self):
        for sale_from, want in ((date(2024, 2, 1), "KB_4G_2401"), (date(2026, 5, 1), "KB_4G_2602")):
            versions, _, _ = fake_new("KB_4G_2602", self.NEW, sale_from=sale_from)
            new = next(v for v in versions if v.doc_id == self.NEW)
            self.assertEqual(D.source_version(new, versions, RULES).doc_id, want)

    def test_notes_do_not_pile_up(self):
        _, ds = self.drafts()
        again = ds["G4_3NB_MSK_DED_FIXED"].row
        self.assertIn("옛 메모: 24270·25091", again.note)
        self.assertEqual(D.base_note(again.note), ORIG["G4_3NB_MSK_DED_FIXED"].note)
        self.assertIsNone(D.base_note("[자동 확인] ← G4_X"))

    def test_row_to_csv_round_trip(self):
        for cells, r in zip(D.read_table_cells(), RULES):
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
        self.assertEqual(result.rows, 43)
        fsc = ds["FSC_G5_MANAGED_BENEFIT"].row
        self.assertEqual((fsc.doc_ids, fsc.evidence.doc_id, fsc.status), ([self.NEW], "FSC_GEN5_QA_2605", "verified"))

    def test_leading_digit_change(self):
        """'5만원과' → '15만원과'. 앞자리 숫자가 붙어도 같은 문장으로 보면 안 된다(리뷰 D)."""
        result, ds = self.drafts(edit("-p096-05", "5만원과", "15만원과"))
        self.assertEqual(ds["G5_NSI_OUT_DED_FIXED"].reason, "number_changed")

    def test_annual_amount_change(self):
        result, ds = self.drafts(lambda c: c.model_copy(update={"text": c.text.replace("350만원", "400만원")}))
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_AMOUNT"].reason, "number_changed")
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_AMOUNT"].row.value, 3500000)
        self.assertEqual(ds["G5_S3NB_MSK_ANNUAL_COUNT"].reason, "sibling_flagged")

    def test_missing_page(self):
        result, ds = self.drafts(drop_page=86)
        self.assertEqual(ds["G5_S3NB_MSK_DED_FIXED"].reason, "quote_not_found")
        self.assertFalse(result.passed)


class DraftRulesFilesTest(unittest.TestCase):
    """draft_rules()가 쓰는 파일: 통과면 규칙표, 걸리면 rules/drafts/. 임시 폴더에 저장소 파일을 복사해 돌린다."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.paths = {"rules_path": self.tmp / "rule_table.csv", "drafts_dir": self.tmp / "drafts",
                      "chunks_path": self.tmp / "chunks.jsonl", "versions_path": self.tmp / "policy_versions.json",
                      "documents_path": self.tmp / "documents.json"}
        shutil.copy(D.RULES_PATH, self.paths["rules_path"])
        shutil.copy(D.DOCUMENTS_PATH, self.paths["documents_path"])

    def setup_new(self, mod=lambda c: c, new="KB_4G_2699"):
        versions, documents, chunks = fake_new("KB_4G_2602", new, mod)
        self.paths["versions_path"].write_text(json.dumps([v.model_dump(mode="json") for v in versions], ensure_ascii=False),
                                               encoding="utf-8")
        self.paths["documents_path"].write_text(json.dumps(list(documents.values()), ensure_ascii=False), encoding="utf-8")
        with open(self.paths["chunks_path"], "w", encoding="utf-8") as f:
            for cs in chunks.values():
                for c in cs:
                    f.write(c.model_dump_json() + "\n")
        return new

    def test_pass_goes_to_rule_table(self):
        new = self.setup_new()
        result = D.draft_rules(new, **self.paths)
        self.assertTrue(result.passed)
        rules = load_rule_table(self.paths["rules_path"])
        self.assertEqual(len(rules), len(RULES) + 24)
        self.assertEqual(D.version_state(new, rules, self.paths["drafts_dir"]), "auto_checked")
        self.assertEqual(D.version_state("KB_4G_2602", rules, self.paths["drafts_dir"]), "checked")
        with self.assertRaises(ValueError):  # 다시 돌려도 두 번 넣지 않는다
            D.draft_rules(new, **self.paths)

    def test_flagged_goes_to_drafts_then_accept(self):
        new = self.setup_new(edit("-p078-01", "통원 100회를 한도", "통원 180회를 한도"))
        before = self.paths["rules_path"].read_bytes()
        result = D.draft_rules(new, **self.paths)
        self.assertFalse(result.passed)
        self.assertEqual(self.paths["rules_path"].read_bytes(), before)  # 규칙표는 그대로 → 금액 보류
        pending = D.drafts_path(new, self.paths["drafts_dir"])
        self.assertEqual(result.written_to, str(pending))
        self.assertEqual(D.version_state(new, RULES, self.paths["drafts_dir"]), "held")
        with self.assertRaises(ValueError):  # 사람이 고치는 중인 파일을 덮어쓰지 않는다
            D.draft_rules(new, **self.paths)

        rows = load_rule_table(pending)
        flagged = [r for r in rows if r.status == "draft"]
        self.assertEqual({r.rule_id for r in flagged}, {f.rule_id for f in result.flagged})
        sheet = D.sheet_rows(rows, new, DOCUMENTS)
        self.assertEqual(len(sheet), len(flagged))
        self.assertEqual(list(sheet[0]), D.SHEET_COLUMNS)

        # 아직 draft가 남으면 옮기지 않는다
        self.assertTrue(D.accept_drafts(new, self.paths["rules_path"], self.paths["drafts_dir"]))
        # 사람이 걸린 줄을 고쳐 verified로(질병 통원 180회로 고침)
        cells = D.read_table_cells(pending)
        for c in cells:
            if c["status"] == "draft":
                if c["rule_id"].startswith("G4_NBD_OUT_VISITS"):
                    c["value"] = "180"
                c["status"], c["checked_by"] = "verified", "이윤지"
        # 줄을 하나 지우면 옮기지 않는다(한도 줄이 빠진 채 계산되지 않게)
        D.write_table_cells([c for c in cells if not c["rule_id"].startswith("G4_NBD_OUT_CAP_VISIT")], pending)
        problems = D.accept_drafts(new, self.paths["rules_path"], self.paths["drafts_dir"])
        self.assertTrue(any("G4_NBD_OUT_CAP_VISIT" in p for p in problems), problems)
        D.write_table_cells(cells, pending)
        self.assertEqual(D.accept_drafts(new, self.paths["rules_path"], self.paths["drafts_dir"]), [])
        self.assertFalse(pending.exists())
        rules = load_rule_table(self.paths["rules_path"])
        self.assertEqual(next(r.value for r in rules if r.rule_id == "G4_NBD_OUT_VISITS_V2699"), 180)
        self.assertEqual(D.version_state(new, rules, self.paths["drafts_dir"]), "auto_checked")


class SheetApplyTest(unittest.TestCase):
    def cells(self):
        rows = [ORIG["G4_NBI_EXCL_FATIGUE"], ORIG["G4_3NB_MSK_ANNUAL_AMOUNT"], ORIG["G4_NBI_OUT_DED_FIXED"]]
        return [dict(D.row_to_csv(r), status=s, checked_by="") for r, s in zip(rows, ("draft", "draft", "verified"))]

    def test_excel_changed_cells_still_apply(self):
        """엑셀을 거치면 true → TRUE, 3500000 → 3,500,000으로 바뀐다(리뷰 3)."""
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
        self.assertEqual(cells[2]["checked_by"], "")  # 이미 verified인 줄의 대조자를 덮지 않는다
        self.assertEqual(len(left), 3)


class LlmTest(unittest.TestCase):
    """걸린 줄만, 줄 하나에 호출 한 번. 가짜 LLM."""

    @classmethod
    def setUpClass(cls):
        versions, documents, chunks = fake_new("KB_5G_2607", "KB_5G_2699")
        chunks["KB_5G_2699"] = [c for c in chunks["KB_5G_2699"] if not c.page_pdf <= 86 <= (c.page_pdf_end or c.page_pdf)]
        _, ds = D.make_drafts("KB_5G_2699", RULES, versions, chunks, documents, "KB_5G_2607")
        cls.rows = [d.row for d in ds]
        cls.chunks = [c for cs in chunks.values() for c in cs]  # 모든 문서 조각을 넘겨도 그 판 조각만 써야 한다
        cls.targets = D.llm_targets(cls.rows, "KB_5G_2699")

    def fake(self, answer, fail_at=None):
        calls = []

        def extract(system, user):
            calls.append(user)
            if fail_at is not None and len(calls) == fail_at:
                raise RuntimeError("한도 초과")
            return answer(user)
        out, error = D.run_llm(self.rows, "KB_5G_2699", self.chunks, extract)
        return out, error, calls

    def test_targets_skip_non_numeric_values(self):
        """가입금액(SUM_INSURED)·면책(true) 줄은 LLM에 보내지 않는다(리뷰 2·11)."""
        self.assertGreater(len(self.targets), 0)
        self.assertTrue(all(D.value_texts(r.value, r.unit) is not None for r in self.targets))
        flagged_cap = [r for r in self.rows if r.status == "draft" and r.value == "SUM_INSURED"]
        cap_ids = {r.rule_id for r in flagged_cap}
        self.assertFalse(cap_ids & {r.rule_id for r in self.targets})

    def test_only_this_version_chunks(self):
        _, _, calls = self.fake(lambda user: ExtractedNumbers(items=[]))
        self.assertEqual(len(calls), len(self.targets))
        self.assertTrue(all("KB_5G_2607" not in c and "FSC" not in c for c in calls))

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
        """세 번째 호출에서 실패하면 앞의 두 줄은 돌려준다(리뷰 6)."""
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
        src, ds = D.make_drafts("KB_4G_2602", without("KB_4G_2602"), VERSIONS, CHUNKS, DOCUMENTS, "KB_4G_2401")
        self.assertTrue(all(d.passed for d in ds))
        r = calculate(self.ci, without("KB_4G_2602") + [d.row for d in ds])
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertTrue(all(e.doc_id == "KB_4G_2602" for e in r.evidence if e.doc_id.startswith("KB_")))

    def test_draft_rows_block_amount(self):
        policy = [r.model_copy(update={"status": "draft"}) if r.rule_id == "G4_3NB_MSK_DED_FIXED" else r for r in RULES]
        with self.assertRaises(CalcNotSupported):
            calculate(self.ci, policy)
        # 어느 판에도 묶이지 않은 기준 줄(복지부 관리급여)이 draft여도 막는다(리뷰 7)
        standard = [r.model_copy(update={"status": "draft"}) if r.rule_id.startswith("MOHW_DOSU") else r for r in RULES]
        with self.assertRaises(CalcNotSupported):
            calculate(self.ci, standard)
        # 다른 판에만 걸린 draft 줄은 이 판을 막지 않는다
        other = [r.model_copy(update={"status": "draft"}) if r.rule_id.startswith("G5_") else r for r in RULES]
        self.assertEqual(calculate(self.ci, other).amount_krw, 70000)


if __name__ == "__main__":
    unittest.main()
