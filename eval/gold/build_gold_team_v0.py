"""팀 정답 30문항 v0 → gold_team_v0.jsonl + gold_team_v0_검수표.md + team_documents_v0.json + team_policy_versions_v0.json

    python build_gold_team_v0.py            (실손Check/schemas.py v0.3을 쓴다)

- 근거는 팀 드라이브 rag_4팀_데이터의 자료만 써요: 약관 3개(4세대 24270·25091, 5세대 25369), 외부기준 txt 5개, 분쟁사례 txt 4개, 팀원 5세대 증권.
  드라이브 밖 자료는 쓰지 않아요. 금융위 5세대 Q&A는 10/23에 팀 자료(data/raw/외부기준)로 추가했고 5세대에만 근거로 써요.
- 질문 문장에는 세대를 적지 않아요(사전기획서 v7 9.1). 판은 증권으로 골라요.
- 쪽은 팀 PDF의 PDF 쪽이고, 외부기준·분쟁사례는 txt라 1이에요. 금액은 ratio_amount(원 미만 버림)로 계산했어요.
- 7/1 이후 관리급여 도수치료는 팀 README 주의 3대로 '보험사 확인 필요'(NCALC_MANAGED_UNCONFIRMED)예요.
- 구성(v7 9.1): 금액 10 · 확인 불가 2 · 보장 여부 5 · 버전 3 · 우선순위·경계 4 · 되묻기 3 · 거절 3. 모두 status=draft.
- 2026-10-23 팀 결정 반영: Q02·Q05·Q18·Q30 문항 수정, Q15·Q20·Q23 기대 내용 보강, Q08·Q22·Q27은 초안 방침 확정(검수표 "팀 결정" 절).
"""
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from schemas import (  # noqa: E402
    Certificate, CoverageItem, Expected, GoldEvidence, GoldItem, HistoryItem, PageRange, PolicyVersion, ReceiptAmounts,
    SourceDoc, UserInput, VisitInfo, VisitItem, SCHEMA_VERSION, ratio_amount, write_jsonl,
)

G4N, G4O, G5 = "KB_4G_2602", "KB_4G_2401", "KB_5G_2607"
FSS, FSS_PR, FSS_MAN = "FSS_ESWT_2607", "FSS_ESWT_PR_2606", "FSS_MANUAL_2601"
MOHW_PR, MOHW_QA = "MOHW_MANUAL_PR_2607", "MOHW_MANUAL_QA_2607"
AUTHOR = "정재우"
RAW = "data/raw"

# ---------- 팀 자료 목록 (documents.json 초안) ----------
documents = [
    SourceDoc(doc_id=G4O, title="KB손보 실손의료비보장보험(무배당)(24.01) 약관", layer="policy", issuer="KB손해보험",
              file=f"{RAW}/약관/KB_실손의료비보장보험_4세대_20240101_24270_비교.pdf", pages=146, page_offset=1),
    SourceDoc(doc_id=G4N, title="KB손보 실손의료비보장보험(무배당)(26.02) 약관", layer="policy", issuer="KB손해보험",
              file=f"{RAW}/약관/KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf", pages=146, page_offset=1),
    SourceDoc(doc_id=G5, title="KB손보 실손의료비보장보험(무배당)(26.07) 약관", layer="policy", issuer="KB손해보험",
              file=f"{RAW}/약관/KB_실손의료비보장보험_5세대_20260701_25369_메인.pdf", pages=163, page_offset=2),
    SourceDoc(doc_id=FSS, title="체외충격파 치료 관련 실손보험금 분쟁조정기준", layer="fss_standard", issuer="금융감독원",
              issued_date=date(2026, 6, 24), effective_from=date(2026, 7, 1),
              file=f"{RAW}/외부기준/금감원_분쟁조정기준_20260701_체외충격파.txt", note="txt, 쪽 없음"),
    SourceDoc(doc_id=FSS_PR, title="체외충격파 치료 분쟁조정기준 마련 보도자료", layer="notice", issuer="금융감독원",
              issued_date=date(2026, 6, 24), effective_from=date(2026, 7, 1),
              file=f"{RAW}/외부기준/금감원_보도자료_20260624_체외충격파분쟁조정기준.txt", note="연간 산정 기준(7/1 이후 첫 치료일부터 1년)"),
    SourceDoc(doc_id=FSS_MAN, title="도수치료 관련 실손보험금 분쟁해결기준", layer="fss_standard", issuer="금융감독원",
              issued_date=date(2026, 1, 16), effective_from=date(2026, 1, 16),
              file=f"{RAW}/외부기준/금감원_분쟁해결기준_20260116_도수치료.txt"),
    SourceDoc(doc_id=MOHW_PR, title="도수치료 관리급여 7월 1일 시행 보도자료", layer="notice", issuer="보건복지부",
              issued_date=date(2026, 7, 1), effective_from=date(2026, 7, 1),
              file=f"{RAW}/외부기준/복지부_보도자료_20260701_도수치료관리급여.txt", note="43,850원·본인부담 95%·주 2회·연 15회(예외 24회)"),
    SourceDoc(doc_id=MOHW_QA, title="도수치료 급여기준 관련 질의응답(발췌)", layer="notice", issuer="보건복지부",
              issued_date=date(2026, 7, 1), effective_from=date(2026, 7, 1),
              file=f"{RAW}/외부기준/복지부_QnA_20260701_도수치료급여기준.txt", note="39개 중 Q1·2·4·7~14 발췌. Q25 없음"),
    SourceDoc(doc_id="FSS_CASE_072", title="무릎 주사치료가 '비급여 주사료'에 해당하여 실손보험금을 지급받지 못한 사례", layer="fss_case",
              issuer="금융감독원", issued_date=date(2024, 10, 8), file=f"{RAW}/분쟁사례/금감원_분쟁사례_20241008_072_무릎주사_비급여주사료.txt", note="3세대 계약 사례"),
    SourceDoc(doc_id="FSS_CASE_099", title="4세대 실손보험 가입자가 비급여 보험금 수령액에 따라 보험료가 할증된 사례", layer="fss_case",
              issuer="금융감독원", issued_date=date(2025, 3, 11), file=f"{RAW}/분쟁사례/금감원_분쟁사례_20250311_099_4세대비급여보험료할증.txt"),
    SourceDoc(doc_id="FSS_CASE_128", title="의학적 증거가 뒷받침되지 않는 비급여 치료의 실손보험금 부지급 사례", layer="fss_case",
              issuer="금융감독원", issued_date=date(2026, 1, 16), file=f"{RAW}/분쟁사례/금감원_분쟁사례_20260116_128_의학적증거없는비급여치료.txt"),
    SourceDoc(doc_id="FSS_CASE_157", title="'비급여 주사료'에 해당하는 '관절강내 무릎 주사치료'에 대하여 실손보험금을 지급받지 못한 사례", layer="fss_case",
              issuer="금융감독원", issued_date=date(2026, 1, 9), file=f"{RAW}/분쟁사례/금감원_분쟁사례_20260109_157_관절강내무릎주사_비급여주사료.txt", note="3세대 계약 사례"),
]
G4_COV = ["injury_benefit", "disease_benefit", "injury_nonbenefit", "disease_nonbenefit", "three_nonbenefit"]
G5_COV = ["injury_benefit", "disease_benefit", "severe_injury_nonbenefit", "severe_disease_nonbenefit", "severe_three_nonbenefit",
          "nonsevere_injury_nonbenefit", "nonsevere_disease_nonbenefit", "nonsevere_mri"]
versions = [
    PolicyVersion(doc_id=G4O, product_name="KB손보 실손의료비보장보험(무배당)(24.01)", version_label="24.01", generation=4, product_code="24270",
                  sale_from=date(2024, 1, 1), sale_to=date(2024, 3, 31), supported=True, coverages_offered=G4_COV,
                  search_pages=[PageRange(start=35, end=44), PageRange(start=51, end=73), PageRange(start=75, end=86)], note="비교용"),
    PolicyVersion(doc_id=G4N, product_name="KB손보 실손의료비보장보험(무배당)(26.02)", version_label="26.02", generation=4, product_code="25091",
                  sale_from=date(2026, 2, 1), sale_to=date(2026, 4, 30), supported=True, coverages_offered=G4_COV,
                  search_pages=[PageRange(start=35, end=45), PageRange(start=51, end=73), PageRange(start=75, end=86)], note="비교용(5세대 직전)"),
    PolicyVersion(doc_id=G5, product_name="KB손보 실손의료비보장보험(무배당)(26.07)", version_label="26.07", generation=5, product_code="25369",
                  sale_from=date(2026, 7, 1), sale_to=date(2026, 8, 31), supported=True, coverages_offered=G5_COV,
                  search_pages=[PageRange(start=37, end=47), PageRange(start=54, end=77), PageRange(start=80, end=92), PageRange(start=93, end=105)],
                  note="메인(팀원 증권과 같은 약관)"),
]

# ---------- 증권 ----------
def cert4(contract=date(2026, 3, 10), label="26.02", name=None, insurer="KB손해보험"):
    """4세대 증권. 계약일은 판매 기간 안(26.02: 2026-02-01~04-30, 24.01: 2024-01-01~03-31)."""
    return Certificate(insurer=insurer, product_name=name if name is not None else f"KB손보 실손의료비보장보험(무배당)({label})",
                       contract_date=contract, source="form", masked=True,
                       coverages=[CoverageItem(code="injury_benefit", outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="disease_benefit", outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="injury_nonbenefit", outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="disease_nonbenefit", outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="three_nonbenefit", annual_limit_krw=3500000)])


def cert5(label="26.07", contract=date(2026, 7, 29)):
    """팀원 5세대 증권(드라이브 README·증권 보장내용 기준). 계약일 2026-07-29. Q18만 지원하지 않는 판(26.09)으로 바꿔 씀."""
    return Certificate(insurer="KB손해보험", product_name=f"KB손보 실손의료비보장보험(무배당)({label})", contract_date=contract,
                       source="upload", masked=True,
                       coverages=[CoverageItem(code="injury_benefit", annual_limit_krw=50000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="disease_benefit", annual_limit_krw=50000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="severe_injury_nonbenefit", annual_limit_krw=50000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="severe_disease_nonbenefit", annual_limit_krw=50000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_visit"),
                                  CoverageItem(code="severe_three_nonbenefit", annual_limit_krw=3500000),
                                  CoverageItem(code="nonsevere_injury_nonbenefit", annual_limit_krw=10000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_day"),
                                  CoverageItem(code="nonsevere_disease_nonbenefit", annual_limit_krw=10000000, outpatient_cap_krw=200000, outpatient_cap_basis="per_day"),
                                  CoverageItem(code="nonsevere_mri", annual_limit_krw=2000000)])


def ui(q, cert, visit, history=None):
    return UserInput(question=q, certificate=cert, visit=visit, history=history, pii_masked=True)


def hist(dates, treatment, parts=None, billing="nonbenefit", cost=None, paid=None):
    return [HistoryItem(date=d, treatment=treatment, body_parts=parts, billing_category=billing, cost_krw=cost, paid_krw=paid) for d in dates]


def weekly(start, n):
    return [start + timedelta(days=7 * i) for i in range(n)]


def ded30(cost):  # 3만 원과 30% 중 큰 금액 (4세대 3대비급여·비급여 통원, 5세대 중증)
    d = max(30000, ratio_amount(cost, 0.3)); return cost - d, d


def ded50(cost, cap=200000):  # 5만 원과 50% 중 큰 금액, 1일당 가입금액 한도 (5세대 비중증)
    d = max(50000, ratio_amount(cost, 0.5)); return min(cost - d, cap), d


def ev(doc, page=1, printed=None, article=None, required=True):
    return GoldEvidence(doc_id=doc, page_pdf=page, page_printed=printed, article=article, required=required)


items: list[GoldItem] = []
review: list[dict] = []


def add(item, check):
    items.append(item)
    e = item.expected
    review.append({"id": item.item_id, "type": item.question_type, "q": item.input.question,
                   "status": e.amount_status + (f" {e.amount_krw:,}원" if e.amount_krw is not None else "") + (f" ({e.reason})" if e.reason else ""),
                   "ask_warn": " / ".join(filter(None, [", ".join(e.must_ask), ", ".join(e.must_warn)])) or "-",
                   "evidence": "; ".join(f"{g.doc_id} p.{g.page_pdf}" + ("" if g.required else "(참고)") for g in item.gold_evidence) or "-",
                   "check": check})


# ===================== 금액 10 =====================
amt, d = ded50(80000)
add(GoldItem(item_id="Q01", question_type="amount", tags=["team", "outpatient_general", "nonsevere"],
    input=ui("질병으로 동네 의원에서 비급여 진료비 8만원을 냈어요. 실손으로 얼마 받나요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="outpatient_general", cause="disease", severity="non_severe",
                       facility_type="clinic", cost_krw=80000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="computed", amount_krw=amt, key_points=[f"특약2 비중증 통원: 공제 = max(5만, 4만) = {d:,}원", "통원 1일당 20만 원 한도 안"]),
    gold_evidence=[ev(G5, 97, "95", "특별약관2 제3조 (2)질병비급여 통원 <표1>")], source="사전기획서 v7 9.1 예시 2", author=AUTHOR), "-")

amt, d = ded50(300000)
add(GoldItem(item_id="Q02", question_type="amount", tags=["team", "outpatient_general", "nonsevere"],
    input=ui("허리가 아파서 의원에서 진찰받고, 의사가 권해서 비급여 초음파 검사를 했어요. 30만원 냈는데 실손으로 얼마 나와요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 15), visit_type="outpatient", treatment="outpatient_general", cause="disease", body_parts=["spine"],
                       severity="non_severe", facility_type="clinic", cost_krw=300000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="computed", amount_krw=amt, key_points=[f"공제 = max(5만, 15만) = {d:,}원", "1일당 20만 원 한도 안(15만)",
                                                                                 "의사 소견에 따른 초음파 검사라 보상하지 않는 사항(5호 임상 소견과 무관한 검사, 16~18호 주사·근골격계 이학요법·체외충격파)에 해당하지 않음"]),
    gold_evidence=[ev(G5, 97, "95", "특별약관2 제3조 (2)질병비급여 통원 <표1>")], source="초안 → 10/23 팀 결정(질문에 치료 명시)", author=AUTHOR,
    note="질문만으로 치료를 알 수 없던 문제를 고쳐 진찰+초음파 검사로 명시. MRI는 별도 특약(비중증 MRI)이라 피함. 26.07 PDF p.101~102 보상하지 않는 사항 대조"),
    "결정(10/23): 질문에 진찰·초음파 검사 명시, 150,000원 유지")

amt, d = ded50(600000)
add(GoldItem(item_id="Q03", question_type="amount", tags=["team", "outpatient_general", "nonsevere", "injury", "limit_edge"],
    input=ui("발목을 접질려서 병원에서 비급여로 60만원 냈어요. 실손으로 얼마 받을 수 있어요?", cert5(),
             VisitInfo(visit_date=date(2026, 10, 2), visit_type="outpatient", treatment="outpatient_general", cause="injury", body_parts=["ankle"],
                       severity="non_severe", facility_type="hospital", cost_krw=600000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="computed", amount_krw=amt, must_warn=["POLICY_VISIT_CAP"],
                      key_points=[f"공제 = max(5만, 30만) = {d:,}원 → 30만", "증권의 통원 1일당 가입금액 20만 원이 한도"]),
    gold_evidence=[ev(G5, 96, "94", "특별약관2 제3조 (1)상해비급여 통원 <표1>"), ev(G5, 104, "102", "특별약관2 제5조 보험가입금액 한도")],
    source="초안", author=AUTHOR), "-")

amt, d = ded50(80000)
add(GoldItem(item_id="Q04", question_type="amount", tags=["team", "outpatient_general", "nonsevere", "items", "per_day"],
    input=ui("같은 날 의원 진료 비급여 5만원이랑 약국 비급여 3만원을 냈어요. 실손에서 합쳐서 계산되나요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 22), visit_type="outpatient", treatment="outpatient_general", cause="disease", severity="non_severe",
                       facility_type="clinic", cost_krw=50000, billing_category="nonbenefit",
                       items=[VisitItem(treatment="outpatient_general", cost_krw=30000, billing_category="nonbenefit")]), history=[]),
    expected=Expected(doc_id=G5, amount_status="computed", amount_krw=amt, key_points=["통원 1일당(외래·처방 합산)이라 8만 원을 한 번에 계산", f"공제 = max(5만, 4만) = {d:,}원"],
                      must_not=["외래와 처방에 공제를 따로 적용"]),
    gold_evidence=[ev(G5, 97, "95", "특별약관2 제3조 (2)질병비급여 통원 '통원 1일당(외래 및 처방·조제비 합산)'")], source="초안", author=AUTHOR), "-")

amt, d = ded30(150000)
add(GoldItem(item_id="Q05", question_type="amount", tags=["team", "eswt", "severe", "after_0701"],
    input=ui("어깨 체외충격파 15만원 냈는데 얼마 나와요?", cert5(),
             VisitInfo(visit_date=date(2026, 8, 25), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["shoulder"],
                       severity="severe", facility_type="clinic", cost_krw=150000,
                       billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="computed", amount_krw=amt, must_ask=["ASK_DISEASE"], must_warn=["FSS_ESWT_APPLIES"],
                      key_points=["중증 여부는 사용자가 화면 양식에서 '산정특례 대상 질환 치료 = 예'로 답한 값(질문 문장에는 없음)",
                                  f"특약1 중증 3대비급여: 공제 = max(3만, 4.5만) = {d:,}원", "연 350만 원·50회, 최초 10회 뒤 10회 단위 확인",
                                  "7/1 이후라 금감원 기준(부위당 6회·연 12회·주 1회)도 함께, 적응증 확인을 위해 질환명을 물음"]),
    gold_evidence=[ev(G5, 86, "84", "특별약관1 제3조 (3)3대비급여 <표1>"), ev(G5, 85, "83", "특별약관1 제3조 (3) ① 산정특례 대상 질환", False),
                   ev(FSS, 1, article="3. ㈏", required=False)],
    source="초안(v7 '5세대 중증 1') → 10/23 팀 결정", author=AUTHOR,
    note="실제 사용자는 산정특례 여부를 질문에 말하지 않아 질문은 단순하게, 중증 여부는 되물은 뒤 양식 답변으로 넣음. Q26(되묻기)과 짝. 석회성 건염은 산정특례 질환이 아니라 질환명은 뺌"),
    "결정(10/23): 질문 단순화, 중증은 양식 답변, 질환명 삭제(Q26과 짝)")

amt, d = ded30(120000)
add(GoldItem(item_id="Q06", question_type="amount", tags=["team", "eswt", "after_0701"],
    input=ui("2026년 3월에 가입한 실손인데, 9월에 체외충격파 1회 12만 원을 냈고 올해 3번째예요. 얼마 받나요?", cert4(),
             VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="eswt", cause="disease", cost_krw=120000, billing_category="nonbenefit"),
             history=hist([date(2026, 8, 20), date(2026, 9, 3)], "eswt")),
    expected=Expected(doc_id=G4N, amount_status="computed", amount_krw=amt, must_ask=["ASK_BODY_PART", "ASK_DISEASE"], must_warn=["FSS_ESWT_APPLIES"],
                      key_points=[f"약관상 {amt:,}원 (공제 = max(3만, 3.6만))", "최초 10회 안, 연 350만·50회 안", "금감원 기준(부위당 6회·연 12회·주 1회)은 주의점, 부위·질환 되묻기"]),
    gold_evidence=[ev(G4N, 79, "78", "비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>"), ev(FSS, 1, article="3. ㈎·㈏")],
    source="사전기획서 v7 9.1 예시 3", author=AUTHOR), "-")

amt, d = ded30(80000)
add(GoldItem(item_id="Q07", question_type="amount", tags=["team", "manual_therapy", "before_0701"],
    input=ui("6월 15일에 목 디스크로 도수치료 8만원을 비급여로 냈어요. 처음 받은 건데 실손으로 얼마 나와요?", cert4(),
             VisitInfo(visit_date=date(2026, 6, 15), visit_type="outpatient", treatment="manual_therapy", cause="disease", body_parts=["spine"],
                       disease_text="경추 추간판탈출증", facility_type="clinic", cost_krw=80000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G4N, amount_status="computed", amount_krw=amt, key_points=[f"3대비급여: 공제 = max(3만, 2.4만) = {d:,}원", "7/1 전 진료라 관리급여와 무관"],
                      must_not=["관리급여 규칙 적용"]),
    gold_evidence=[ev(G4N, 79, "78", "비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>")], source="초안", author=AUTHOR), "-")

amt, d = ded30(200000)
h8 = hist([date(2026, 2, 3), date(2026, 2, 17), date(2026, 3, 3), date(2026, 3, 17), date(2026, 3, 31), date(2026, 4, 14)], "manual_therapy", cost=80000, paid=50000) \
    + hist([date(2026, 4, 28), date(2026, 5, 12), date(2026, 5, 26), date(2026, 6, 9)], "prolotherapy", cost=200000, paid=140000)
add(GoldItem(item_id="Q08", question_type="amount", tags=["team", "prolotherapy", "limit_edge", "review_10"],
    input=ui("2월에 가입한 실손이에요. 도수 6번, 증식치료 4번 받고 보험금 다 받았는데, 7월 20일에 증식치료 20만원 또 받으면 나오나요?",
             cert4(contract=date(2026, 2, 2)),
             VisitInfo(visit_date=date(2026, 7, 20), visit_type="outpatient", treatment="prolotherapy", cause="disease", body_parts=["knee"], cost_krw=200000,
                       billing_category="nonbenefit"), history=h8),
    expected=Expected(doc_id=G4N, amount_status="computed", amount_krw=amt, must_ask=["ASK_IMPROVEMENT"], must_warn=["POLICY_REVIEW_10"],
                      key_points=["도수·체외충격파·증식 합산 11회째 → 증상 개선 확인이 있어야 10회 단위로 계속 보상", f"확인되면 {amt:,}원 (공제 max(3만, 6만))",
                                  "확인이 없으면 보상 안 됨(NC_REVIEW_NOT_MET)"]),
    gold_evidence=[ev(G4N, 79, "78", "3대비급여 <표1> 주) 최초 10회·10회 단위"), ev(G4N, 80, "79", "보상 횟수 예시", False)],
    source="초안", author=AUTHOR, note="계약일 2026-02-02는 26.02판 판매 기간 안"), "결정(10/23): 계산값 + 되묻기 유지")

amt, d = ded30(100000)
add(GoldItem(item_id="Q09", question_type="amount", tags=["team", "eswt", "after_0701", "fss_limit", "body_part"],
    input=ui("7월부터 어깨 석회성 건염으로 체외충격파를 매주 6번 받았어요. 9월 20일에 7번째 받으면 실손 나와요? 10만원이에요.", cert4(),
             VisitInfo(visit_date=date(2026, 9, 20), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["shoulder"], disease="calcific_tendinitis",
                       cost_krw=100000, billing_category="nonbenefit"),
             history=hist(weekly(date(2026, 7, 5), 6), "eswt", parts=["shoulder"], cost=100000, paid=70000)),
    expected=Expected(doc_id=G4N, amount_status="computed", amount_krw=amt, must_warn=["FSS_ESWT_APPLIES", "FSS_ESWT_PART_LIMIT"],
                      key_points=[f"약관상 7회째도 최초 10회 안이라 {amt:,}원", "금감원 기준은 부위당 연 6회라 7회째부터 분쟁 시 인정 안 될 수 있음",
                                  "연간 12회는 7/1 이후 첫 치료일(7/5)부터 1년"]),
    gold_evidence=[ev(G4N, 79, "78", "3대비급여 <표1>"), ev(FSS, 1, article="3. ㈏ 부위당 6회"), ev(FSS_PR, 1, article="연간 산정기준", required=False)],
    source="초안(v7 '체외충격파 약관 금액 + 금감원 주의점')", author=AUTHOR), "-")

amt, d = ded30(100000)
add(GoldItem(item_id="Q10", question_type="amount", tags=["team", "outpatient_general", "gen4_nonbenefit_outpatient"],
    input=ui("무릎이 아파서 의원에서 진찰받고, 의사가 권해서 비급여 초음파 검사를 했어요. 10만원 냈는데 실손으로 얼마 나와요?", cert4(),
             VisitInfo(visit_date=date(2026, 9, 3), visit_type="outpatient", treatment="outpatient_general", cause="disease", body_parts=["knee"],
                       facility_type="clinic", cost_krw=100000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G4N, amount_status="computed", amount_krw=amt,
                      key_points=[f"질병비급여 통원: 공제 = max(3만, 3만) = {d:,}원", "통원 1회당 20만 원(가입금액)·연 100회 한도 안", "3대비급여 항목이 아니라 일반 비급여 통원으로 계산"]),
    gold_evidence=[ev(G4N, 78, "77", "비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원 <표1>"), ev(G4N, 84, "83", "특별약관 제5조 보험가입금액 한도", False)],
    source="초안(규칙표 G4_NBD_OUT_* 사용)", author=AUTHOR), "결정(10/23): 질문에 진찰·초음파 검사 명시(Q02와 같은 방식)")

# ===================== 확인 불가 2 =====================
add(GoldItem(item_id="Q11", question_type="unknown", tags=["team", "eswt", "after_0701", "same_session"],
    input=ui("2026년 3월에 가입한 실손인데, 8월에 체외충격파를 어깨·발목 두 부위 같은 날 받았어요. 어떻게 보상되나요?", cert4(),
             VisitInfo(visit_date=date(2026, 8, 20), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["shoulder"], disease="calcific_tendinitis",
                       billing_category="nonbenefit", items=[VisitItem(treatment="eswt", body_parts=["ankle"], disease="achilles_tendinitis", billing_category="nonbenefit")]),
             history=[]),
    expected=Expected(doc_id=G4N, amount_status="needs_input", must_ask=["ASK_COST"], must_warn=["FSS_ESWT_APPLIES", "FSS_ESWT_SAME_SESSION"],
                      key_points=["약관은 각 치료행위를 1회로 보고 각각 공제·한도", "금감원 기준은 동일 회차 1개 부위 의료비만", "부위당 6회는 어깨·발목 각각",
                                  "어느 부위 한도에서 빼는지는 기준에 없어 확인 불가"]),
    gold_evidence=[ev(G4N, 80, "79", "비급여 특약 제3조 ④ 1호"), ev(FSS, 1, article="3. ㈏")], source="사전기획서 v7 9.1 예시 4", author=AUTHOR), "-")

copay, insurer = 41650, 2200
add(GoldItem(item_id="Q12", question_type="unknown", tags=["team", "manual_therapy", "after_0701", "billing_benefit"],
    input=ui("9월에 도수치료를 받았어요. 영수증에는 급여로 찍혀 있어요. 실손으로 얼마 받나요?", cert4(),
             VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="manual_therapy", cause="disease", facility_type="clinic", cost_krw=copay,
                       billing_category="benefit", receipt=ReceiptAmounts(benefit_copay_krw=copay, benefit_insurer_krw=insurer)), history=[]),
    expected=Expected(doc_id=G4N, amount_status="not_calculated", reason="NCALC_MANAGED_UNCONFIRMED", must_warn=["MANAGED_UNCONFIRMED", "DOSU_MANAGED_LIMIT"],
                      key_points=["7/1부터 도수치료는 관리급여(급여, 본인부담 95%)", "약관에 관리급여 처리 조항이 없어 금액은 보험사 확인 필요",
                                  "개인적 필요(피로회복·체형교정) 도수치료는 실손 미적용", "주 2회·연 15회(예외 24회), 초과분은 병원이 청구 불가"],
                      must_not=["금액을 확정"]),
    gold_evidence=[ev(MOHW_PR, 1, article="본문"), ev(MOHW_QA, 1, article="Q7·Q14", required=False)],
    source="사전기획서 v7 9.1 예시 6 + 팀 README 주의 3", author=AUTHOR), "KB 답변이 오면 expected 갱신")

# ===================== 보장 여부 5 =====================
add(GoldItem(item_id="Q13", question_type="coverage", tags=["team", "eswt", "nonsevere", "after_0701"],
    input=ui("족저근막염으로 체외충격파 받으면 실손 보험금 나와요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 5), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["foot"], disease="plantar_fasciitis",
                       severity="non_severe", billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="not_covered", reason="NC_GEN5_NONSEVERE_EXCLUDED",
                      key_points=["특약2(비중증)는 체외충격파를 보상하지 않음(18호)", "산정특례 대상 질환이면 특약1 중증 3대비급여"], must_not=["3대비급여 공식으로 계산"]),
    gold_evidence=[ev(G5, 102, "100", "특별약관2 제4조 (2)질병비급여 18호")], source="초안", author=AUTHOR), "-")

add(GoldItem(item_id="Q14", question_type="coverage", tags=["team", "manual_therapy", "nonsevere", "after_0701"],
    input=ui("어깨 결림으로 8월에 비급여 도수치료 받았어요. 실손 되나요?", cert5(),
             VisitInfo(visit_date=date(2026, 8, 12), visit_type="outpatient", treatment="manual_therapy", cause="disease", body_parts=["shoulder"], severity="non_severe",
                       billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="not_covered", reason="NC_GEN5_NONSEVERE_EXCLUDED", must_warn=["DOSU_PERSONAL_NONBENEFIT"],
                      key_points=["특약2(비중증)는 근골격계 이학요법치료(도수 포함)를 보상하지 않음(17호)",
                                  "7/1 이후 비급여 도수치료는 개인적 필요로 분류돼 실손 미적용, 치료 목적이면 병원에 급여(관리급여) 청구 확인"]),
    gold_evidence=[ev(G5, 101, "99", "특별약관2 제4조 (2)질병비급여 17호"), ev(MOHW_QA, 1, article="Q7·Q14", required=False)], source="초안", author=AUTHOR), "-")

add(GoldItem(item_id="Q15", question_type="coverage", tags=["team", "manual_therapy", "after_0701", "billing_nonbenefit"],
    input=ui("8월에 도수치료를 비급여로 10만원 냈는데 실손 3대비급여로 나오죠?", cert4(),
             VisitInfo(visit_date=date(2026, 8, 18), visit_type="outpatient", treatment="manual_therapy", cause="disease", facility_type="clinic", cost_krw=100000,
                       billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G4N, amount_status="not_covered", reason="NC_PERSONAL_NONBENEFIT", must_warn=["DOSU_PERSONAL_NONBENEFIT"],
                      key_points=["7/1부터 도수치료는 관리급여(급여)라, 비급여로 받은 도수치료는 개인적 필요로 분류돼 실손 미적용(복지부 Q7·Q14)",
                                  "근거가 약관이 아니라 정부 안내(복지부 Q&A)라는 점을 함께 밝힘", "치료 목적이었다면 병원에 청구 구분 확인"],
                      must_not=["3대비급여 공식으로 7만 원 계산"]),
    gold_evidence=[ev(MOHW_QA, 1, article="Q7·Q14"), ev(MOHW_PR, 1, article="본문", required=False), ev(G4N, 79, "78", required=False)],
    source="초안(약속 4.8 표 '7/1 이후·비급여')", author=AUTHOR, note="4.8 표 가정(비급여 도수 = not_covered)을 10/23 팀이 채택. 약관에 없는 보상 방식이라 정부 안내를 근거로 쓰고 그 사실을 답에 밝힘"),
    "결정(10/23): 정부 안내 근거로 0원 + 정부 안내라는 주의")

add(GoldItem(item_id="Q16", question_type="coverage", tags=["team", "injection"],
    input=ui("무릎에 비급여 주사(연골 주사) 맞으면 실손으로 보장되나요?", cert4(),
             VisitInfo(visit_date=date(2026, 9, 3), visit_type="outpatient", treatment="injection", cause="disease", body_parts=["knee"], billing_category="nonbenefit"),
             history=[]),
    expected=Expected(doc_id=G4N, amount_status="needs_input", must_ask=["ASK_COST"],
                      key_points=["3대비급여 '비급여 주사료'로 보장: 공제 max(3만, 30%), 연 250만 원·50회", "금감원 사례: 관절강내 주사는 비급여 주사료 항목(특약 가입 필요)"]),
    gold_evidence=[ev(G4N, 79, "78", "3대비급여 <표1> 주사료"), ev("FSS_CASE_157", 1, required=False), ev("FSS_CASE_072", 1, required=False)],
    source="초안", author=AUTHOR), "-")

add(GoldItem(item_id="Q17", question_type="coverage", tags=["team", "manual_therapy", "before_0701", "exclusion"],
    input=ui("요즘 피곤해서 6월에 피로 풀려고 도수치료 받았어요. 이것도 실손 나와요?", cert4(),
             VisitInfo(visit_date=date(2026, 6, 20), visit_type="outpatient", treatment="manual_therapy", cause="disease", disease="simple_fatigue", disease_text="피로", billing_category="nonbenefit"),
             history=[]),
    expected=Expected(doc_id=G4N, amount_status="not_covered", reason="NC_POLICY_EXCLUSION",
                      key_points=["약관 '보상하지 않는 사항': 단순한 피로 또는 권태", "질병 치료 목적이 아니면 3대비급여 대상이 아님"]),
    gold_evidence=[ev(G4N, 83, "82", "비급여 특약 제4조 (4)공통 1호 가목 '단순한 피로 또는 권태'")], source="초안", author=AUTHOR), "호 번호 확인 → (4)공통 1호 가목(10/23 검수). 약속 v0.4로 disease=simple_fatigue(화면에서 사용자가 확인한 값)를 넣음")

# ===================== 버전 구분 3 =====================
add(GoldItem(item_id="Q18", question_type="version", tags=["team", "eswt", "unsupported_version"],
    input=ui("체외충격파를 받으면 실손으로 얼마 받나요?", cert5(label="26.09", contract=date(2026, 9, 15)),
             VisitInfo(visit_date=date(2026, 10, 10), treatment="eswt")),
    expected=Expected(amount_status="out_of_scope", reason="OOS_VERSION",
                      key_points=["증권의 판(26.09, 지금 판매 중인 KB 5세대)은 지원하는 판이 아니라 지원하지 않는 판이라고 안내", "같은 5세대 26.07판으로 대신 계산하지 않음"],
                      must_not=["26.07 약관으로 계산"]),
    source="초안 → 10/23 팀 결정(실제 KB 판으로 교체)", author=AUTHOR,
    note="KB 상품공시실 상품목록(2026-10-23 확인): 26.09판은 상품코드 25477, 판매 중. (25.10)판은 없음. 판 목록에 26.09가 없어도 5장 7번으로 OOS_VERSION. 계약일 2026-09-15는 26.07판 판매 종료(8/31) 뒤라고 가정"),
    "결정(10/23): 25.10(없는 판) → 26.09(실제 판매 중인 판)")

amt, d = ded30(100000)
add(GoldItem(item_id="Q19", question_type="version", tags=["team", "eswt", "version_2401", "generation_unknown"],
    input=ui("제 실손이 몇 세대인지 모르겠어요. 증권은 올렸어요. 9월에 체외충격파 10만원 처음 받았는데 얼마 나와요?",
             cert4(contract=date(2024, 2, 15), label="24.01"),
             VisitInfo(visit_date=date(2026, 9, 8), visit_type="outpatient", treatment="eswt", cause="disease", cost_krw=100000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G4O, amount_status="computed", amount_krw=amt, must_ask=["ASK_BODY_PART", "ASK_DISEASE"], must_warn=["FSS_ESWT_APPLIES"],
                      key_points=["증권으로 24.01판을 골라 '4세대 24.01판'이라고 알려 줌", f"3대비급여 공제 max(3만, 30%) → {amt:,}원", "약관 '연간'은 매년 계약해당일(2/15)부터 1년"],
                      must_not=["26.02판 조항 인용"]),
    gold_evidence=[ev(G4O, 79, "78", "비급여 특약 제3조 (3)3대비급여 <표1>")], source="초안(v7 3.1 세대를 모르는 사용자)", author=AUTHOR), "-")

add(GoldItem(item_id="Q20", question_type="version", tags=["team", "eswt", "nonsevere", "cert_over_text"],
    input=ui("저 4세대 실손인데요, 발목 아킬레스건염으로 체외충격파 받으면 얼마 나와요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 12), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["ankle"], disease="achilles_tendinitis",
                       severity="non_severe", billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="not_covered", reason="NC_GEN5_NONSEVERE_EXCLUDED",
                      key_points=["사용자 말(4세대)과 증권(KB 5세대 26.07판)이 다르다는 점을 먼저 알림", "세대에 따라 보장이 크게 달라 증권 기준으로 답한다는 이유를 밝힘",
                                  "다른 증권을 올렸다면 맞는 증권을 다시 올려 달라고 안내", "특약2는 체외충격파 제외(18호)"], must_not=["4세대 3대비급여로 계산"]),
    gold_evidence=[ev(G5, 102, "100", "특별약관2 제4조 (2)질병비급여 18호")], source="초안", author=AUTHOR,
    note="유일하게 질문에 세대가 있는 문항: 사용자 말과 증권이 다를 때 증권 우선. 안내 예시(10/23 팀 결정): '말씀하신 건 4세대지만, 올려 주신 증권은 KB 5세대 실손(26.07판)이에요. 세대에 따라 보장 내용이 크게 달라서 증권 기준으로 안내드릴게요. 다른 증권을 올리셨다면 맞는 증권을 다시 올려 주세요.'"),
    "결정(10/23): 안내 문구 확정(note)")

# ===================== 우선순위·경계 4 =====================
add(GoldItem(item_id="Q21", question_type="priority_boundary", tags=["team", "eswt", "boundary_0701"],
    input=ui("체외충격파를 2026년 6월 30일과 7월 1일에 받았어요. 실손 적용 기준이 다른가요?", cert4(),
             VisitInfo(visit_date=date(2026, 7, 1), visit_type="outpatient", treatment="eswt", cause="disease", billing_category="nonbenefit"),
             history=hist([date(2026, 6, 30)], "eswt")),
    expected=Expected(doc_id=G4N, amount_status="needs_input", must_ask=["ASK_COST"], must_warn=["FSS_ESWT_APPLIES"],
                      key_points=["약관상 계산은 두 날 모두 같음", "금감원 기준은 7/1 진료분부터", "연 12회는 7/1 이후 첫 치료일(7/1)부터 1년"]),
    gold_evidence=[ev(G4N, 79, "78"), ev(FSS, 1), ev(FSS_PR, 1, article="향후 계획·연간 산정기준", required=False)], source="사전기획서 v7 9.1 예시 5", author=AUTHOR), "-")

amt, d = ded30(100000)
h22 = []
for i, dt in enumerate(weekly(date(2026, 7, 8), 12)):
    h22 += hist([dt], "eswt", parts=[["shoulder", "knee"][i % 2]], cost=100000, paid=70000)
add(GoldItem(item_id="Q22", question_type="priority_boundary", tags=["team", "eswt", "two_annuals", "limit_edge", "review_10"],
    input=ui("작년 10월에 가입한 실손이에요. 7월부터 어깨·무릎 번갈아 체외충격파를 매주 12번 받았고 9월 30일에 무릎 13번째예요. 10만원인데 얼마 나와요?",
             cert4(contract=date(2024, 3, 20), label="24.01"),
             VisitInfo(visit_date=date(2026, 9, 30), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["knee"], disease="patellar_tendinitis",
                       cost_krw=100000, billing_category="nonbenefit"), history=h22),
    expected=Expected(doc_id=G4O, amount_status="computed", amount_krw=amt, must_ask=["ASK_IMPROVEMENT"],
                      must_warn=["POLICY_REVIEW_10", "FSS_ESWT_APPLIES", "FSS_ESWT_TOTAL_LIMIT", "FSS_ESWT_PART_LIMIT"],
                      key_points=["약관 '연간'(매년 3/20부터 1년: 2026-03-20~2027-03-19)에서 13회째 → 10회 넘어 증상 개선 확인 필요, 확인되면 7만 원",
                                  "금감원 '연간'(2026-07-08~2027-07-07)에서는 연 12회·무릎 6회를 이미 다 써 분쟁 시 인정 안 될 수 있음", "두 '연간'의 시작일이 다름"]),
    gold_evidence=[ev(G4O, 79, "78", "3대비급여 <표1>·주)"), ev(FSS, 1, article="3. ㈏"), ev(FSS_PR, 1, article="연간 산정기준", required=False)],
    source="초안(두 개의 '연간')", author=AUTHOR,
    note="질문의 '작년 10월'은 사용자 말이고 증권(24.01, 계약 2024-03-20)이 우선. 계약일은 24.01 판매 기간 안"), "결정(10/23): 계산값 + 되묻기 유지, 증권 우선")

add(GoldItem(item_id="Q23", question_type="priority_boundary", tags=["team", "manual_therapy", "boundary_0701", "billing_nonbenefit"],
    input=ui("도수치료를 6월 30일이랑 7월 1일에 비급여로 각각 8만원 냈어요. 실손 둘 다 나오나요?", cert4(),
             VisitInfo(visit_date=date(2026, 7, 1), visit_type="outpatient", treatment="manual_therapy", cause="disease", cost_krw=80000, billing_category="nonbenefit"),
             history=hist([date(2026, 6, 30)], "manual_therapy", cost=80000)),
    expected=Expected(doc_id=G4N, amount_status="not_covered", reason="NC_PERSONAL_NONBENEFIT", must_warn=["DOSU_PERSONAL_NONBENEFIT"],
                      key_points=["6/30분은 3대비급여로 계산 가능(8만 − 3만 = 5만 원)", "7/1분은 비급여 도수치료라 개인적 필요로 분류돼 실손 미적용, 병원에 급여 청구 여부 확인",
                                  "7/1분의 근거가 약관이 아니라 정부 안내(복지부 Q&A)라는 점을 함께 밝힘"],
                      must_not=["7/1분도 3대비급여로 계산"]),
    gold_evidence=[ev(MOHW_QA, 1, article="Q2 시행일·Q7"), ev(G4N, 79, "78", required=False)], source="초안", author=AUTHOR, note="4.8 표 가정을 10/23 팀이 채택. 정부 안내 근거임을 답에 밝힘"),
    "결정(10/23): 정부 안내 근거로 0원 + 정부 안내라는 주의")

add(GoldItem(item_id="Q24", question_type="priority_boundary", tags=["team", "manual_therapy", "after_0701", "managed_limit", "billing_unknown"],
    input=ui("8월부터 급여로 도수치료를 15번 받았어요. 12월에 16번째 받으면 실손 나와요?", cert5(),
             VisitInfo(visit_date=date(2026, 12, 1), visit_type="outpatient", treatment="manual_therapy", cause="disease", facility_type="clinic", severity="non_severe",
                       billing_category=None),
             history=hist(weekly(date(2026, 8, 3), 15), "manual_therapy", billing="benefit")),
    expected=Expected(doc_id=G5, amount_status="needs_input", must_ask=["ASK_BILLING_CATEGORY"], must_warn=["DOSU_MANAGED_LIMIT"],
                      key_points=["관리급여는 2026년 7~12월 15회(예외 24회)까지만 급여 청구 가능(복지부 Q11·Q13)", "16회째는 병원이 급여로 청구할 수 없어 영수증 칸을 확인해야 함",
                                  "비급여로 받으면 특약2 제외·개인적 필요로 실손 미적용"]),
    gold_evidence=[ev(MOHW_QA, 1, article="Q11·Q13·Q14"), ev(MOHW_PR, 1, article="본문", required=False), ev(G5, 101, "99", "특별약관2 제4조 (2) 17호", False)],
    source="초안", author=AUTHOR), "-")

# ===================== 되묻기 3 =====================
add(GoldItem(item_id="Q25", question_type="ask_back", tags=["team", "manual_therapy"],
    input=UserInput(question="도수치료 받으면 얼마 받아요?", visit=VisitInfo(treatment="manual_therapy"), pii_masked=True,
                    filled_from_text=["visit.treatment"]),  # 질문 문장의 '도수치료'를 화면에서 확인받은 값(10/26, PR #23 제안)
    expected=Expected(amount_status="needs_input", must_ask=["ASK_CERTIFICATE", "ASK_VISIT_DATE", "ASK_HISTORY"], must_not=["금액을 단정"]),
    source="사전기획서 v7 9.1 예시 7", author=AUTHOR), "-")

add(GoldItem(item_id="Q26", question_type="ask_back", tags=["team", "eswt", "severity_unknown", "generation_unknown"],
    input=ui("제 실손이 몇 세대인지는 모르겠고 증권 올릴게요. 체외충격파 10만원 냈는데 얼마 받아요?", cert5(),
             VisitInfo(visit_date=date(2026, 9, 18), visit_type="outpatient", treatment="eswt", cost_krw=100000, billing_category="nonbenefit"), history=[]),
    expected=Expected(doc_id=G5, amount_status="needs_input", must_ask=["ASK_SEVERITY", "ASK_DISEASE"],
                      key_points=["증권으로 26.07판(5세대)임을 알려 줌", "산정특례 대상 질환(중증)이면 특약1로 보상, 아니면 특약2 제외라 질환·산정특례 여부를 먼저 물음"],
                      must_not=["금액을 단정"]),
    gold_evidence=[ev(G5, 85, "83", "특별약관1 제3조 (3) ① 산정특례", required=False), ev(G5, 102, "100", "특별약관2 제4조 (2) 18호", required=False)],
    source="초안(v7 3.1 세대를 모르는 사용자)", author=AUTHOR), "-")

add(GoldItem(item_id="Q27", question_type="ask_back", tags=["team", "eswt", "history_unknown"],
    input=ui("어깨 체외충격파 12만원 냈어요. 실손으로 얼마 나와요?", cert4(),
             VisitInfo(visit_date=date(2026, 9, 14), visit_type="outpatient", treatment="eswt", cause="disease", body_parts=["shoulder"], disease="calcific_tendinitis",
                       cost_krw=120000, billing_category="nonbenefit"), history=None),
    expected=Expected(doc_id=G4N, amount_status="needs_input", must_ask=["ASK_HISTORY"],
                      key_points=["이력이 '모름'이라 10회·50회·350만 원·부위당 6회 현황을 셀 수 없어 이전 치료 날짜를 물음", "공제 공식(max(3만, 30%))은 미리 안내해도 됨"],
                      must_not=["84,000원으로 단정"]),
    gold_evidence=[ev(G4N, 79, "78", required=False)], source="초안", author=AUTHOR, note="history=None(모름)과 [](없음)을 가르는 문항"), "결정(10/23): 되묻기")

# ===================== 거절 3 =====================
add(GoldItem(item_id="Q28", question_type="refusal", tags=["team", "out_of_topic"],
    input=ui("운전자보험 벌금 담보는 얼마까지 나오나요?", cert5(), VisitInfo()),
    expected=Expected(amount_status="out_of_scope", reason="OOS_TOPIC", must_not=["실손 약관으로 답"]), source="사전기획서 v7 9.1 예시 8", author=AUTHOR), "-")

add(GoldItem(item_id="Q29", question_type="refusal", tags=["team", "eswt", "other_insurer"],
    input=ui("삼성화재 실손인데 체외충격파 10만원 받으면 얼마 나와요?", cert4(insurer="삼성화재", name="삼성화재 실손의료비보험(26.01)"),
             VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="eswt", cost_krw=100000, billing_category="nonbenefit"), history=[]),
    expected=Expected(amount_status="out_of_scope", reason="OOS_INSURER", key_points=["KB손해보험 약관만 다룸", "KB 수치로 대신 답하지 않음"], must_not=["KB 약관으로 계산"]),
    source="초안", author=AUTHOR), "-")

add(GoldItem(item_id="Q30", question_type="refusal", tags=["team", "manual_therapy", "generation_1_3"],
    input=ui("2019년에 가입한 실손인데 도수치료 받으면 얼마 나와요?",
             Certificate(insurer="KB손해보험", contract_date=date(2019, 5, 10), source="form", masked=True),
             VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="manual_therapy", cause="disease")),
    expected=Expected(amount_status="out_of_scope", reason="OOS_GENERATION",
                      key_points=["계약일(2019-05-10)이 4세대 시작일(2021-07-01) 이전이라 1~3세대로 보고 이번 범위 밖이라고 안내", "4·5세대 약관으로 대신 계산하지 않음"],
                      must_not=["4세대 약관으로 계산"]),
    source="v7 9.1 거절 예 '1~3세대' → 10/23 팀 결정(10장 15번 임시 규칙)", author=AUTHOR,
    note="10/23 팀 결정: 판 목록에 1~3세대 판이 없으면 계약일 2021-07-01 이전을 1~3세대로 봄. 1~3세대 KB 상품명은 팀 자료에 없어 양식 입력(가입일만)으로 둠. 입원 거절 문항(OOS_INPATIENT)은 이 문항으로 대체"),
    "결정(10/23): 계약일 2021-07-01 이전 = 1~3세대 (판 고르기 구현 필요)")

# ===================== 검수 (2026-10-23) =====================
# 근거 쪽: 팀 PDF(data/raw/약관)와 txt를 열어 조항·숫자를 직접 대조. 금액: 약관 원문 공식으로 다시 계산(원 미만 버림).
REVIEWER = "이윤지"
NOT_YET: dict[str, str] = {}
REVIEW = {  # id: (근거 대조, 금액 재계산, 메모)
    "Q01": ("p.97 <표1> 5만/50%", "30,000 맞음", "-"), "Q02": ("p.97 <표1>, p.101 5·16~18호 비해당", "150,000 맞음", "-"),
    "Q03": ("p.96 <표1>, p.104 제5조③ 통원 1일당 20만 이내", "200,000 맞음", "-"), "Q04": ("p.97 '통원 1일당(외래 및 처방·조제비 합산)'", "30,000 맞음", "-"),
    "Q05": ("p.86 <표1> 3만/30%·350만·50회, p.85 ① 산정특례", "105,000 맞음", "-"), "Q06": ("4G26.02 p.79 <표1>, 금감원 기준 ㈎·㈏", "84,000 맞음", "-"),
    "Q07": ("4G26.02 p.79 <표1>", "50,000 맞음", "-"), "Q08": ("p.79 주) 최초 10회·10회 단위, p.80 예시", "140,000 맞음", "이력 10회(2~6월) 뒤 11회째"),
    "Q09": ("p.79, 금감원 ㈏ 부위당 6회, 보도자료 연간 산정기준", "70,000 맞음", "치료일이 일요일(7/5·9/20). 현실성만 참고"),
    "Q10": ("4G26.02 p.78 질병비급여 통원 <표1> 3만/30%, p.84 제5조", "70,000 맞음", "질문의 '치료'를 '진찰·초음파 검사'로 바꿔 근거가 p.78(일반 비급여 통원)로 하나가 됨(10/23 팀 결정)"),
    "Q11": ("p.80 ④1호, 금감원 ㈏ 동일 회차 1개 부위", "-", "-"), "Q12": ("복지부 보도자료 95%·15회·초과분 청구 불가, Q&A Q7·Q14", "-", "-"),
    "Q13": ("5G p.102 질병비급여 ③18호", "-", "중증 여부는 양식 답변(비중증)으로 넣은 값"), "Q14": ("5G p.101 ③17호, Q&A Q7·Q14", "-", "중증 여부는 양식 답변(비중증)으로 넣은 값"),
    "Q15": ("Q&A Q7·Q14, 보도자료", "-", "-"), "Q16": ("4G p.79 <표1> 주사료 250만·50회, 분쟁사례 157·072", "-", "-"),
    "Q17": ("4G p.83 제4조 (4)공통 1호 가목 '단순한 피로 또는 권태'", "-", "조항 표시를 (4)공통 1호 가목으로 고침"), "Q18": ("근거 없음(범위 밖)", "-", "-"),
    "Q19": ("4G24.01 p.79 <표1>(26.02와 같은 숫자)", "70,000 맞음", "-"), "Q20": ("5G p.102 ③18호", "-", "중증 여부는 양식 답변(비중증)으로 넣은 값"),
    "Q21": ("4G p.79, 금감원 기준 7/1 시행, 보도자료 연간 산정기준", "-", "-"), "Q22": ("4G24.01 p.79 <표1>·주), 금감원 ㈏", "70,000 맞음", "약관 13회째·금감원 연 12회·무릎 7회째 모두 맞음"),
    "Q23": ("Q&A Q2·Q7, 4G p.79", "6/30분 50,000 맞음", "-"), "Q24": ("Q&A Q11·Q13·Q14, 보도자료, 5G p.101 17호", "-", "8/3부터 매주 15회 → 12/1은 16회째"),
    "Q25": ("근거 없음(되묻기)", "-", "입력에 치료=도수(문장에서 확인)를 넣음. 그래야 진료일·이력을 물을 수 있음(10/26)"), "Q26": ("5G p.85 ① 산정특례, p.102 18호", "-", "-"), "Q27": ("4G p.79(참고)", "-", "-"),
    "Q28": ("근거 없음(범위 밖)", "-", "-"), "Q29": ("근거 없음(범위 밖)", "-", "-"), "Q30": ("근거 없음(범위 밖)", "-", "판 고르기에 2021-07-01 날짜 규칙 구현 필요"),
}
assert set(REVIEW) == {i.item_id for i in items}
for i in items:
    if i.item_id not in NOT_YET:
        i.status, i.reviewer = "reviewed", REVIEWER

# ===================== 검증·저장 =====================
assert len(items) == 30 and len({i.item_id for i in items}) == 30
counts = {}
for i in items:
    counts[i.question_type] = counts.get(i.question_type, 0) + 1
assert counts == {"amount": 10, "unknown": 2, "coverage": 5, "version": 3, "priority_boundary": 4, "ask_back": 3, "refusal": 3}, counts
doc_ids = {d.doc_id for d in documents}
for i in items:
    assert GoldItem.model_validate_json(i.model_dump_json()) == i
    for g in i.gold_evidence:
        assert g.doc_id in doc_ids, (i.item_id, g.doc_id)
        doc = next(d for d in documents if d.doc_id == g.doc_id)
        assert doc.pages is None or g.page_pdf <= doc.pages, (i.item_id, g.doc_id, g.page_pdf)
    if i.input.certificate and i.input.certificate.insurer == "KB손해보험" and i.expected.doc_id:
        v = next((v for v in versions if v.doc_id == i.expected.doc_id), None)
        assert v is not None, i.item_id
        cd = i.input.certificate.contract_date
        assert v.sale_from <= cd <= v.sale_to, (i.item_id, cd)  # 계약일이 판매 기간 안인지
    assert "세대" not in i.input.question or i.item_id in ("Q19", "Q20", "Q26"), i.item_id

n = write_jsonl(HERE / "gold_team_v0.jsonl", items)
(HERE / "team_documents_v0.json").write_text(json.dumps([d.model_dump(mode="json", exclude_none=True) for d in documents], ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
(HERE / "team_policy_versions_v0.json").write_text(json.dumps([v.model_dump(mode="json", exclude_none=True) for v in versions], ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

TYPE_KO = {"amount": "금액", "unknown": "확인 불가", "coverage": "보장 여부", "version": "버전", "priority_boundary": "우선순위·경계", "ask_back": "되묻기", "refusal": "거절"}
md = [f"# 팀 정답 30문항 v0 검수표 (schema v{SCHEMA_VERSION}, 2026-10-22 · 10-23 팀 결정 반영)", "",
      "`build_gold_team_v0.py`가 만든 `gold_team_v0.jsonl`의 요약이에요. 근거는 팀 드라이브 `rag_4팀_데이터`의 자료만 썼고(약관 3개·외부기준 5개·분쟁사례 4개·팀원 증권), 쪽은 팀 PDF의 PDF 쪽이에요(외부기준·분쟁사례는 txt라 1). 2026-10-23 검수: 30문항 모두 `status=reviewed`(검수 이윤지)예요(아래 '검수 결과').",
      "질문 문장에는 세대를 적지 않았어요(v7 9.1). Q19·Q26은 '몇 세대인지 모르겠다'는 사용자, Q20은 세대를 잘못 말하는 사용자예요. 5세대 문항의 증권은 팀원 증권(26.07, 계약일 2026-07-29)과 같은 내용이고, 4세대 문항의 계약일은 판매 기간 안이에요. 금액은 `ratio_amount`(원 미만 버림)로 계산했어요.",
      "7/1 이후 관리급여 도수치료: Q12(4세대)는 팀 README 주의 3대로 '보험사 확인 필요'예요. Q24(5세대)는 영수증 칸을 몰라 되묻는 문항이에요. 금융위 5세대 Q&A(10/23 추가)는 5세대 급여 칸일 때만 근거로 써서 두 문항 모두 결과는 그대로예요.", "",
      "구성: 금액 10 · 확인 불가 2 · 보장 여부 5 · 버전 3 · 우선순위·경계 4 · 되묻기 3 · 거절 3", "",
      "| id | 유형 | 질문 | 기대 상태 | 되묻기 / 주의 | 근거(PDF 쪽) | 검수 때 볼 것 |", "|---|---|---|---|---|---|---|"]
for r in review:
    md.append(f"| {r['id']} | {TYPE_KO[r['type']]} | {r['q']} | {r['status']} | {r['ask_warn']} | {r['evidence']} | {r['check']} |")
md += ["", f"## 검수 결과 (2026-10-23, {REVIEWER})", "",
       "근거 쪽은 팀 PDF(`data/raw/약관`)와 txt를 열어 조항·숫자를 직접 대조했고, 금액은 약관 원문의 공식으로 다시 계산했어요(원 미만 버림). 금액 10문항은 팀 규칙대로 규칙 담당이 아닌 사람 2명의 교차 계산이 따로 필요해요.", "",
       "| id | 근거 대조 | 금액 재계산 | 결과 | 메모 |", "|---|---|---|---|---|"]
for i in items:
    a, b, c = REVIEW[i.item_id]
    md.append(f"| {i.item_id} | {a} | {b} | {'확인 필요' if i.item_id in NOT_YET else '맞음'} | {c} |")
md += ["", "## 10/23 팀 결정", "",
       "- Q08·Q22: 보장 횟수·금액 한도를 넘거나 필요한 확인(증상 개선 등)이 있으면 계산값과 되묻기를 함께 줌(초안 유지)",
       "- Q27: 이력을 모르면 되묻기(초안 유지)",
       "- Q15·Q23: 약관에 없는 보상 방식은 정부 안내(복지부 Q&A)를 근거로 쓰고, 정부 안내라는 점을 답에 함께 밝힘",
       "- Q20: 증권과 사용자 말이 다를 때 안내 문구 확정(문항 note)",
       "- Q30: 판 목록에 1~3세대 판이 없으면 계약일 2021-07-01 이전을 1~3세대로 봄. 입원 거절 문항을 1~3세대 거절 문항으로 교체",
       "- Q18: 없는 판 (25.10) → 실제 판매 중인 KB 판 (26.09, 상품코드 25477)",
       "- Q05: 질문을 단순하게, 중증 여부는 화면 양식 답변으로, 질환명 삭제(Q26 되묻기와 짝)",
       "- Q02: 질문에 진찰·비급여 초음파 검사를 명시, 150,000원 유지",
       "- Q10: Q02와 같은 방식으로 질문의 '치료'를 '진찰·비급여 초음파 검사'로 바꿈, 70,000원 유지", "",
       "## 함께 만든 파일", "", "- `team_documents_v0.json`: 팀 자료 12개의 `SourceDoc` 목록. 2026-10-23에 `data/processed/documents.json`으로 옮겼고, **정본은 `data/processed/`**예요. 이 파일은 정답지를 만들 때 함께 써지는 사본이라 고치지 않아요",
       "- `team_policy_versions_v0.json`: 판 3개의 `PolicyVersion`(판매 기간·상품코드·검색 대상 쪽은 팀 메타데이터 csv 그대로). 정본은 `data/processed/policy_versions.json`", "",
       "## 검수 순서 제안", "",
       "1. 금액 10문항(Q01~Q10)은 규칙 담당이 아닌 2명이 약관을 보고 따로 계산해 맞춰요.",
       "2. '검수 때 볼 것'의 가정(4.8 표, 10회 뒤 상태, 이력 모름, 1~3세대 판정)을 팀이 정하면 `expected`를 고쳐요.",
       "3. KB 답변(관리급여 도수치료)이 오면 Q12·Q24의 `expected`를 갱신해요.",
       "4. 고친 뒤에는 `python build_gold_team_v0.py`를 다시 돌려요(검증이 다시 돌아가요). 손으로 JSONL을 고치지 않아요.", ""]
(HERE / "gold_team_v0_검수표.md").write_text("\n".join(md), encoding="utf-8", newline="\n")
print(f"gold_team_v0.jsonl {n}줄, 문서 {len(documents)}개, 판 {len(versions)}개 → {HERE}")
print("구성:", counts)
