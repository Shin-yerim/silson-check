"""새 판 규칙표 초안(rules/rule_draft.py) 테스트. 팀 약관을 '새로 들어온 판'으로 치고 다시 들여온다.

- 4세대: 24.01판·26.02판 중 하나를 판 목록에서 supported=false로, 규칙표에서 그 판을 뺀 뒤 다른 판에서 옮긴다.
- 5세대: 판이 26.07 하나뿐이라, 같은 조각을 가진 가짜 지원 판(KB_5G_2601)을 두고 26.07을 새 판으로 친다.
옮긴 줄의 쪽이 지금 규칙표(사람이 대조한 쪽)와 같은지, 숫자가 바뀐 판·조각이 빠진 판을 표시하는지 본다.
LLM은 가짜 함수로 부른다. 파일은 임시 폴더에만 쓴다.

실행(저장소 맨 위에서): python -m unittest rules.test_rule_draft
"""

import csv
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import ExtractedNumber, ExtractedNumbers, GoldItem, load_rule_table, read_jsonl  # noqa: E402
from rules import rule_draft as D  # noqa: E402
from rules.calc import CalcNotSupported, calculate  # noqa: E402
from rules.test_calc import GOLD, calc_input_from_gold  # noqa: E402


def pretend_new(rules, versions, new_id):
    """new_id를 아직 지원하지 않는 새 판으로 친다: 판 목록 supported=false, 규칙표 doc_ids에서 뺌(그 판에만 걸린 줄은 지움)."""
    vs = [v.model_copy(update={"supported": False}) if v.doc_id == new_id else v for v in versions]
    rs = []
    for r in rules:
        ids = [d for d in r.doc_ids if d != new_id]
        if ids:
            rs.append(r.model_copy(update={"doc_ids": ids}))
    return rs, vs


class Gen4ReimportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rules = load_rule_table(D.RULES_PATH)
        cls.versions = D.load_versions()
        cls.documents = D.load_documents()
        cls.rules_wo, cls.versions_wo = pretend_new(cls.rules, cls.versions, "KB_4G_2602")
        cls.chunks = D.load_chunks("KB_4G_2602")
        cls.drafts = D.make_drafts("KB_4G_2602", cls.rules_wo, cls.versions_wo, cls.chunks, cls.documents)
        cls.orig = {r.rule_id: r for r in cls.rules}

    def test_source_is_other_gen4_version(self):
        sources = {d.source_id for d in self.drafts}
        self.assertEqual(sources, {r.rule_id for r in self.rules if "KB_4G_2401" in r.doc_ids})

    def test_rows_are_draft_for_new_version_only(self):
        for d in self.drafts:
            self.assertEqual((d.row.doc_ids, d.row.status, d.row.checked_by), (["KB_4G_2602"], "draft", None))
            self.assertEqual(d.row.rule_id, d.source_id + "_V2602")
            self.assertEqual(d.row.evidence.doc_id, "KB_4G_2602")

    def test_values_unchanged_and_all_found(self):
        self.assertEqual([d.rule_id for d in self.drafts if d.how in ("number", "not_found")], [])
        for d in self.drafts:
            self.assertEqual(d.row.value, self.orig[d.source_id].value)

    def test_pages_match_checked_table(self):
        """사람이 대조한 쪽과 같아야 한다. 같은 문장이 여러 쪽에 있어 고른 줄은 [여러 쪽]으로 표시돼 사람이 본다."""
        for d in self.drafts:
            want = self.orig[d.source_id].evidence
            if D.MARK_MULTI in (d.row.note or ""):
                continue
            self.assertEqual((d.row.evidence.page_pdf, d.row.evidence.page_printed), (want.page_pdf, want.page_printed), d.source_id)

    def test_quote_without_quote_follows_sibling(self):
        d = next(d for d in self.drafts if d.source_id == "G4_3NB_MSK_DED_RATIO")
        self.assertEqual((d.how, d.row.evidence.page_pdf, d.row.evidence.quote), ("sibling", 79, None))

    def test_rejects_supported_or_existing(self):
        with self.assertRaises(ValueError):
            D.make_drafts("KB_4G_2602", self.rules, self.versions, self.chunks, self.documents)

    def test_written_table_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rule_table.csv"
            D.write_table_cells([D.row_to_csv(r) for r in self.rules_wo + [d.row for d in self.drafts]], path)
            self.assertEqual(len(load_rule_table(path)), len(self.rules_wo) + len(self.drafts))

    def test_row_to_csv_round_trip(self):
        """지금 규칙표의 모든 줄이 글자 그대로 다시 써진다(고치지 않은 줄은 바뀌지 않음)."""
        for cells, r in zip(D.read_table_cells(), self.rules):
            self.assertEqual(D.row_to_csv(r), cells, r.rule_id)


class Gen5ReimportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rules = load_rule_table(D.RULES_PATH)
        versions = D.load_versions()
        v = next(v for v in versions if v.doc_id == "KB_5G_2607")
        fake = v.model_copy(update={"doc_id": "KB_5G_2601", "version_label": "26.01", "sale_from": date(2026, 1, 1),
                                    "sale_to": date(2026, 1, 31)})
        cls.versions = [x.model_copy(update={"supported": False}) if x.doc_id == "KB_5G_2607" else x for x in versions] + [fake]
        cls.rules = [r.model_copy(update={"doc_ids": ["KB_5G_2601" if d == "KB_5G_2607" else d for d in r.doc_ids]})
                     for r in rules]
        cls.orig = {r.rule_id: r for r in rules}
        cls.chunks = D.load_chunks("KB_5G_2607")
        cls.documents = D.load_documents()
        cls.drafts = D.make_drafts("KB_5G_2607", cls.rules, cls.versions, cls.chunks, cls.documents)

    def test_pages_match_checked_table(self):
        for d in self.drafts:
            if d.how == "standard" or D.MARK_MULTI in (d.row.note or ""):
                continue
            self.assertEqual(d.row.evidence.page_pdf, self.orig[d.source_id].evidence.page_pdf, d.source_id)

    def test_public_standard_row_copied_for_human_check(self):
        d = next(d for d in self.drafts if d.source_id == "FSC_G5_MANAGED_BENEFIT")
        self.assertEqual((d.how, d.row.doc_ids, d.row.evidence.doc_id), ("standard", ["KB_5G_2607"], "FSC_GEN5_QA_2605"))
        self.assertTrue(d.row.note.startswith(D.MARK_STANDARD))

    def test_changed_number_is_flagged(self):
        """새 판에서 연간 한도가 350만원 → 400만원으로 바뀌었다고 치면, 값은 그대로 두고 [숫자 다름]으로 LLM 대상이 된다."""
        changed = [c.model_copy(update={"text": c.text.replace("350만원", "400만원")}) for c in self.chunks]
        drafts = D.make_drafts("KB_5G_2607", self.rules, self.versions, changed, self.documents)
        d = next(d for d in drafts if d.source_id == "G5_S3NB_MSK_ANNUAL_AMOUNT")
        self.assertEqual((d.how, d.row.value, d.row.evidence.page_pdf), ("number", 3500000, 86))
        self.assertIn("400만원", d.row.note)
        targets = D.llm_targets([x.row for x in drafts], "KB_5G_2607")
        self.assertIn(d.row.rule_id, [r.rule_id for r in targets])
        # 인용이 빈 형제 줄(연간 횟수)도 같은 표라 함께 본다
        sib = next(x for x in drafts if x.source_id == "G5_S3NB_MSK_ANNUAL_COUNT")
        self.assertEqual(sib.how, "number")

    def test_missing_page_is_not_found(self):
        cut = [c for c in self.chunks if not c.page_pdf <= 86 <= (c.page_pdf_end or c.page_pdf)]
        drafts = D.make_drafts("KB_5G_2607", self.rules, self.versions, cut, self.documents)
        d = next(d for d in drafts if d.source_id == "G5_S3NB_MSK_DED_FIXED")
        self.assertEqual((d.how, d.row.evidence.page_pdf), ("not_found", 86))
        self.assertTrue(d.row.note.startswith(D.MARK_NOT_FOUND))


class LlmTest(unittest.TestCase):
    """못 찾은 줄만, 줄 하나에 호출 한 번. 가짜 LLM."""

    @classmethod
    def setUpClass(cls):
        Gen5ReimportTest.setUpClass.__func__(cls)
        cut = [c for c in cls.chunks if not c.page_pdf <= 86 <= (c.page_pdf_end or c.page_pdf)]
        cls.rows = [d.row for d in D.make_drafts("KB_5G_2607", cls.rules, cls.versions, cut, cls.documents)]
        cls.targets = D.llm_targets(cls.rows, "KB_5G_2607")

    def run_fake(self, answer):
        calls = []

        def fake(system, user):
            calls.append(user)
            return answer(user)
        return D.run_llm(self.rows, "KB_5G_2607", self.chunks, fake), calls

    def test_calls_once_per_target(self):
        out, calls = self.run_fake(lambda user: ExtractedNumbers(items=[]))
        self.assertGreater(len(self.targets), 0)
        self.assertEqual(len(calls), len(self.targets))
        self.assertTrue(all(r.note.startswith(D.MARK_LLM_FAILED) for r in out))
        self.assertTrue(all(r.status == "draft" for r in out))

    def test_value_from_llm(self):
        def answer(user):
            param = user.split("규칙 종류(param): ")[1].split(" ")[0]
            return ExtractedNumbers(items=[ExtractedNumber(param=param, value=40000 if param == "deductible_fixed_krw" else 0.4,
                                                           source_id=1)])
        out, _ = self.run_fake(answer)
        d = next(r for r in out if r.rule_id == "G5_S3NB_MSK_DED_FIXED_V2607")
        self.assertEqual((d.value, d.status), (40000, "draft"))
        self.assertTrue(d.note.startswith(D.MARK_LLM))
        ratio = next(r for r in out if r.rule_id == "G5_S3NB_MSK_DED_RATIO_V2607")
        self.assertEqual(ratio.value, 0.4)

    def test_conflicting_values_kept_old(self):
        def answer(user):
            param = user.split("규칙 종류(param): ")[1].split(" ")[0]
            return ExtractedNumbers(items=[ExtractedNumber(param=param, value=1, source_id=1),
                                           ExtractedNumber(param=param, value=2, source_id=1)])
        out, _ = self.run_fake(answer)
        old = {r.rule_id: r.value for r in self.targets}
        for r in out:
            self.assertEqual(r.value, old[r.rule_id])
            self.assertTrue(r.note.startswith(D.MARK_LLM_FAILED))


class VerifyFlowTest(unittest.TestCase):
    """초안 → 계산 막힘 → 대조표 '맞음' → verified → 판 supported=true → 계산."""

    @classmethod
    def setUpClass(cls):
        Gen4ReimportTest.setUpClass.__func__(cls)
        cls.gold = {g.item_id: g for g in read_jsonl(GOLD, GoldItem)}

    def test_draft_rows_block_amount_then_verified_computes(self):
        q = self.gold["Q15"]  # 4세대 26.02, 비급여 도수 10만 원 → 7만 원
        self.assertEqual(q.expected.doc_id, "KB_4G_2602")
        ci = calc_input_from_gold(q, {"KB_4G_2602": 4}).model_copy(
            update={"visit": q.input.visit.model_copy(update={"visit_date": date(2026, 6, 30)})})
        drafted = self.rules_wo + [d.row for d in self.drafts]
        with self.assertRaises(CalcNotSupported):
            calculate(ci, drafted)
        verified = self.rules_wo + [d.row.model_copy(update={"status": "verified", "checked_by": "테스트"}) for d in self.drafts]
        r = calculate(ci, verified)
        self.assertEqual((r.amount_status, r.amount_krw), ("computed", 70000))
        self.assertTrue(all(e.doc_id == "KB_4G_2602" for e in r.evidence if e.doc_id.startswith("KB_")))

    def test_sheet_apply_promote(self):
        rows = [d.row for d in self.drafts]
        cells = [D.row_to_csv(r) for r in rows]
        sheet = D.sheet_rows(rows, "KB_4G_2602", self.documents)
        self.assertEqual(list(sheet[0]), D.SHEET_COLUMNS)
        self.assertEqual(sheet[0]["원문 파일"], self.documents["KB_4G_2602"]["file"])
        for s in sheet[:-1]:
            s.update({"결과": "맞음", "대조자": "이윤지"})
        sheet[-1].update({"결과": "다름", "대조자": "이윤지"})
        done, left = D.apply_sheet(cells, sheet)
        self.assertEqual((len(done), len(left)), (len(rows) - 1, 1))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rule_table.csv"
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=D.RULE_TABLE_COLUMNS, lineterminator="\n")
                w.writeheader()
                w.writerows(cells)
            after = load_rule_table(path)
        raw = [v.model_dump(mode="json") for v in self.versions_wo]
        self.assertEqual(len(D.promote(after, raw, "KB_4G_2602")), 1)
        self.assertFalse(next(v for v in raw if v["doc_id"] == "KB_4G_2602")["supported"])

        cells[-1]["status"], cells[-1]["checked_by"] = "verified", "이윤지"
        sheet_changed = [dict(sheet[0], 값="999")]
        _, left = D.apply_sheet([dict(c) for c in cells], sheet_changed)
        self.assertIn("바뀌었어요", left[0])
        all_verified = [r.model_copy(update={"status": "verified"}) for r in rows]
        self.assertEqual(D.promote(all_verified, raw, "KB_4G_2602"), [])
        self.assertTrue(next(v for v in raw if v["doc_id"] == "KB_4G_2602")["supported"])
        with self.assertRaises(ValueError):  # 이미 지원하는 판은 건드리지 않는다
            D.promote(all_verified, raw, "KB_4G_2602")


if __name__ == "__main__":
    unittest.main()
