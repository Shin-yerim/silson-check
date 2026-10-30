"""실손Check 데이터 형식의 정본.

역할 사이에 넘겨주는 기록의 모양을 이 파일에서 정한다. 설명서는 CONTRACT.md다.
둘이 다르면 이 파일이 맞고 CONTRACT.md를 고친다. 바꿀 때는 디스코드에 알리고,
그 기록을 받아 쓰는 역할이 PR을 확인한다.

    python schemas.py                         예시를 검증한다(자체 점검)
    python schemas.py --codebook              코드표를 마크다운으로 출력한다
    python schemas.py --examples              예시 JSON을 출력한다
    python schemas.py --json-schema AnswerDraft   LLM 구조화 출력용 JSON Schema를 출력한다
    python schemas.py --rule-example              규칙표 예시 CSV를 출력한다
    python schemas.py --sync-contract             CONTRACT.md의 4.7 규칙표 예시와 8장 코드표를 이 파일 출력으로 바꿔 쓴다

필요 패키지: pydantic>=2. chromadb가 설치돼 있으면 Chroma 필터 점검도 함께 돈다.
초안 v0.3 (2026-10-22 저녁; v0.2는 같은 날 낮, v0.1은 2026-10-21). 쪽 번호와 규칙 숫자는 팀 드라이브(rag_4팀_데이터)의
약관 3개(4세대 24270·25091, 5세대 25369)로 확인했다. 외부기준·분쟁사례는 쪽이 없는 txt라 page_pdf=1이다.
"""

import csv
import json
import re
import sys
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Iterable, Literal, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SCHEMA_VERSION = "0.7"
CONTRACT_PATH = Path(__file__).with_name("CONTRACT.md")


# ---------------------------------------------------------------------------
# 1. 기본 타입
# ---------------------------------------------------------------------------

class Record(BaseModel):
    """모든 기록의 바탕. 약속에 없는 칸이 들어오면 오류를 낸다(오타·개인정보 칸 차단)."""

    model_config = ConfigDict(extra="forbid")


Krw = Annotated[int, Field(ge=0, description="원 단위 정수")]
Ratio = Annotated[float, Field(ge=0, le=1, description="0~1 사이 비율 (30%는 0.3)")]
PagePdf = Annotated[int, Field(ge=1, description="PDF 파일의 쪽 번호, 1부터. 쪽이 없는 문서(HWP·txt)는 1")]
DocId = Annotated[str, Field(pattern=r"^[A-Z0-9]+(?:_[A-Z0-9]+)+$", description="문서 id, 예: KB_4G_2602")]
RuleId = Annotated[str, Field(pattern=r"^[A-Z0-9]+(?:_[A-Z0-9]+)+$", description="규칙 id, 예: G4_3NB_MSK_DED_FIXED")]
ItemId = Annotated[str, Field(pattern=r"^Q\d{2}$", description="정답 문항 id, 예: Q03")]
ConfigId = Annotated[str, Field(pattern=r"^[a-z0-9_]+$", description="실험 설정 id, 예: baseline0")]


# ---------------------------------------------------------------------------
# 2. 코드 목록 (값은 여기 있는 것만 쓴다)
# ---------------------------------------------------------------------------

DocLayer = Literal["policy", "fss_standard", "fss_case", "guideline", "notice"]
DOC_LAYER_LABELS = {
    "policy": "약관. 계약 내용 그 자체라 답변 ①(약관상 예상 금액)의 근거",
    "fss_standard": "금감원 분쟁조정·해결 기준. 금감원 내부 처리기준이라 답변 ②(주의점)",
    "fss_case": "금감원 분쟁조정 사례. 개별 사례라 답변 ②",
    "guideline": "의료계·정부 가이드라인(예: 체외충격파 가이드라인 보도참고자료). 답변 ②",
    "notice": "정부·기관 안내(보도자료, Q&A, 급여기준 질의응답). 답변 ②. 약관에 없는 보상 방식의 공식 안내는 ①의 보조 근거로 인용 가능",
}

AnswerLayerCode = Literal["policy_amount", "public_caution", "unknown"]
ANSWER_LAYER_LABELS = {
    "policy_amount": "① 약관상 예상 금액: 보장 여부, 금액, 한도·횟수 현황",
    "public_caution": "② 공개 기준상 주의점: 금감원 기준, 정부 안내, 분쟁 사례",
    "unknown": "③ 확인할 수 없는 것: 보험사 의료자문·내부 심사, 찾아본 범위 밖",
}

AmountStatus = Literal["computed", "needs_input", "not_covered", "not_calculated", "withheld", "out_of_scope"]
AMOUNT_STATUS_LABELS = {
    "computed": "계산함 (예: 4세대 체외충격파 12만 원 → 8.4만 원)",
    "needs_input": "되묻기 필요 (예: 가입 시기·진료일이 없는 질문)",
    "not_covered": "보상하지 않음, 0원 확정 (예: 5세대 비중증 체외충격파)",
    "not_calculated": "보상은 되지만 이 서비스가 금액을 계산하지 않음 (예: 7/1 이후 급여로 받은 도수치료)",
    "withheld": "근거끼리 맞지 않아 보류 (지금은 해당 사례가 없어 정답에 넣지 않음)",
    "out_of_scope": "범위 밖 (예: 타사 계약, 1~3세대, 지원하지 않는 판, 입원)",
}

Generation = Literal[1, 2, 3, 4, 5]  # 판 목록에는 모든 세대를 넣어 증권으로 세대를 판정한다. 답은 4·5세대만(1~3세대는 supported=False)

TreatmentCode = Literal[
    "manual_therapy", "prolotherapy", "eswt", "msk_physio_other", "injection", "mri", "outpatient_general",
]
TREATMENT_LABELS = {
    "manual_therapy": "도수치료 (5세대 약관에서는 '근골격계 이학요법치료'에 포함)",
    "prolotherapy": "증식치료 (5세대 약관에서는 '근골격계 이학요법치료'에 포함)",
    "eswt": "체외충격파치료",
    "msk_physio_other": "그 밖의 근골격계 이학요법치료 (5세대 용어. 예: FIMS, 신장분사치료)",
    "injection": "비급여 주사료 (주사치료)",
    "mri": "자기공명영상진단 (MRI·MRA, 조영제·판독료 포함)",
    "outpatient_general": "그 밖의 통원 진료 (외래·처방)",
}

BodyPart = Literal["shoulder", "elbow", "hip", "knee", "ankle", "foot", "spine", "other"]
BODY_PART_LABELS = {
    "shoulder": "어깨관절",
    "elbow": "팔꿈치관절",
    "hip": "고관절",
    "knee": "슬관절(무릎)",
    "ankle": "발목관절",
    "foot": "족부(발)",
    "spine": "척추부(경추·요추)",
    "other": "그 밖의 부위 (금감원 체외충격파 기준의 7개 부위가 아님)",
}

DiseaseCode = Literal[
    "calcific_tendinitis", "rotator_cuff_tendinopathy", "lateral_epicondylitis", "medial_epicondylitis",
    "greater_trochanteric_pain", "patellar_tendinitis", "achilles_tendinitis", "plantar_fasciitis",
    "spinal_myofascial_pain", "simple_fatigue", "other",
]
DISEASE_LABELS = {
    "calcific_tendinitis": "석회성 건염 (어깨)",
    "rotator_cuff_tendinopathy": "회전근개 건변증 (어깨)",
    "lateral_epicondylitis": "외측상과염 (팔꿈치)",
    "medial_epicondylitis": "내측상과염 (팔꿈치)",
    "greater_trochanteric_pain": "대전자 통증 증후군 (고관절)",
    "patellar_tendinitis": "슬개건염 (무릎)",
    "achilles_tendinitis": "아킬레스건염 (발목)",
    "plantar_fasciitis": "족저근막염 (발)",
    "spinal_myofascial_pain": "경추·요추부 근막통증증후군 (척추)",
    "simple_fatigue": "단순한 피로·권태로 업무·일상생활에 지장이 없음 (약관 보상하지 않는 사항, 체외충격파 적응증 아님)",
    "other": "그 밖의 질환 (이름은 disease_text에)",
}
# 금감원 체외충격파 분쟁조정기준 ㈎: 적응증 = 7개 부위의 9개 질환. 질환마다 부위가 하나로 정해진다.
ESWT_INDICATIONS: dict[str, str] = {
    "calcific_tendinitis": "shoulder",
    "rotator_cuff_tendinopathy": "shoulder",
    "lateral_epicondylitis": "elbow",
    "medial_epicondylitis": "elbow",
    "greater_trochanteric_pain": "hip",
    "patellar_tendinitis": "knee",
    "achilles_tendinitis": "ankle",
    "plantar_fasciitis": "foot",
    "spinal_myofascial_pain": "spine",
}

Cause = Literal["injury", "disease"]
CAUSE_LABELS = {"injury": "상해", "disease": "질병"}

Severity = Literal["severe", "non_severe"]
SEVERITY_LABELS = {
    "severe": "중증: 산정특례 대상 질환 (5세대 특별약관1)",
    "non_severe": "비중증: 산정특례 대상이 아닌 질환 (5세대 특별약관2)",
}

VisitType = Literal["outpatient", "inpatient"]
VISIT_TYPE_LABELS = {"outpatient": "통원", "inpatient": "입원 (이번 범위 밖)"}

FacilityType = Literal["clinic", "hospital", "general_hospital", "tertiary_hospital", "public_health"]
FACILITY_LABELS = {
    "clinic": "의원급(의원·치과의원·한의원). 급여 통원 공제 1만 원",
    "hospital": "병원급(종합병원 제외). 급여 통원 공제 1만 원",
    "general_hospital": "종합병원. 급여 통원 공제 2만 원",
    "tertiary_hospital": "상급종합병원. 급여 통원 공제 2만 원",
    "public_health": "보건소·보건의료원·보건지소·보건진료소. 급여 통원 공제 1만 원",
}

BillingCategory = Literal["benefit", "nonbenefit"]
BILLING_LABELS = {
    "benefit": "급여 칸 (관리급여·선별급여 포함. 예: 7/1 이후 도수치료)",
    "nonbenefit": "비급여 칸",
}

CoverageCode = Literal[
    "injury_benefit", "disease_benefit",
    "injury_nonbenefit", "disease_nonbenefit", "three_nonbenefit",
    "severe_injury_nonbenefit", "severe_disease_nonbenefit", "severe_three_nonbenefit",
    "nonsevere_injury_nonbenefit", "nonsevere_disease_nonbenefit", "nonsevere_mri",
]
COVERAGE_LABELS = {
    "injury_benefit": "상해급여 실손의료비 (4·5세대 기본형)",
    "disease_benefit": "질병급여 실손의료비 (4·5세대 기본형)",
    "injury_nonbenefit": "상해비급여 실손의료비 (4세대 비급여 특약)",
    "disease_nonbenefit": "질병비급여 실손의료비 (4세대 비급여 특약)",
    "three_nonbenefit": "3대비급여 실손의료비 (4세대 비급여 특약)",
    "severe_injury_nonbenefit": "중증 상해비급여 실손의료비 (5세대 특별약관1)",
    "severe_disease_nonbenefit": "중증 질병비급여 실손의료비 (5세대 특별약관1)",
    "severe_three_nonbenefit": "중증 3대비급여 실손의료비 (5세대 특별약관1)",
    "nonsevere_injury_nonbenefit": "비중증 상해비급여 실손의료비 (5세대 특별약관2)",
    "nonsevere_disease_nonbenefit": "비중증 질병비급여 실손의료비 (5세대 특별약관2)",
    "nonsevere_mri": "비중증 비급여 자기공명영상진단 실손의료비 (5세대 특별약관2)",
}

PeriodKind = Literal["policy_year", "fss_eswt_year", "fiscal_year", "iso_week", "per_visit", "per_day"]
PERIOD_LABELS = {
    "policy_year": "약관의 '연간': 계약일 또는 매년 계약해당일부터 1년 (4세대 26.02 PDF p.56, 5세대 26.09 PDF p.60)",
    "fss_eswt_year": "금감원 체외충격파 기준의 '연간': 2026-07-01 이후 처음 체외충격파를 받은 날부터 1년 (금감원 보도자료 2026-06-24)",
    "fiscal_year": "관리급여 도수치료의 '연간': 1월 1일~12월 31일, 2026년은 7월 1일부터 (복지부 질의응답 Q11)",
    "iso_week": "주: 월요일~일요일 (복지부 질의응답 Q10). 금감원 체외충격파 '주 1회'는 기준에 정의가 없어 같은 방식으로 가정",
    "per_visit": "통원 1회: 같은 날 같은 의료기관의 외래와 처방은 합쳐 1회 (4세대 26.02 PDF p.52)",
    "per_day": "통원 1일: 외래와 처방을 합쳐 하루 단위 (5세대 비중증, 26.09 PDF p.96)",
}

WarningCode = Literal[
    "POLICY_REVIEW_10", "POLICY_ANNUAL_COUNT", "POLICY_ANNUAL_AMOUNT", "POLICY_VISIT_CAP",
    "FSS_ESWT_APPLIES", "FSS_ESWT_NOT_INDICATION", "FSS_ESWT_PART_LIMIT", "FSS_ESWT_TOTAL_LIMIT",
    "FSS_ESWT_WEEKLY", "FSS_ESWT_SAME_SESSION", "FSS_ESWT_CONTRAINDICATION", "FSS_MANUAL_APPLIES",
    "DOSU_MANAGED_BENEFIT", "DOSU_PERSONAL_NONBENEFIT", "DOSU_MANAGED_LIMIT", "MANAGED_UNCONFIRMED",
    "HIRA_SPINE_MRI_CRITERIA",
]
WARNING_INFO: dict[str, tuple[str, str]] = {  # 코드: (문서 층, 뜻)
    "POLICY_REVIEW_10": ("policy", "3대비급여(4세대·5세대 중증): 도수·체외충격파·증식치료(5세대는 근골격계 이학요법·체외충격파)를 합쳐 10회를 넘기면 10회 단위로 증상 개선 확인이 필요해요. 5세대 약관은 확인 방법(관절가동범위·통증척도·근력검사 등)도 적어요"),
    "POLICY_ANNUAL_COUNT": ("policy", "연간 보상 횟수 한도에 가까워졌거나 다 썼어요"),
    "POLICY_ANNUAL_AMOUNT": ("policy", "연간 보상 금액 한도에 가까워졌거나 다 썼어요"),
    "POLICY_VISIT_CAP": ("policy", "통원 1회(5세대 비중증은 1일)당 한도가 적용됐어요"),
    "FSS_ESWT_APPLIES": ("fss_standard", "7/1 이후 체외충격파라 금감원 분쟁조정기준(적응증·횟수·금기증)도 함께 봐야 해요"),
    "FSS_ESWT_NOT_INDICATION": ("fss_standard", "금감원 기준의 적응증(7개 부위의 9개 질환)이 아니에요"),
    "FSS_ESWT_PART_LIMIT": ("fss_standard", "금감원 기준의 부위당 연 6회를 넘어요"),
    "FSS_ESWT_TOTAL_LIMIT": ("fss_standard", "금감원 기준의 연 12회를 넘어요"),
    "FSS_ESWT_WEEKLY": ("fss_standard", "금감원 기준의 주 1회를 넘어요"),
    "FSS_ESWT_SAME_SESSION": ("fss_standard", "같은 회차에 여러 부위를 치료하면 금감원 기준으로는 1개 부위 의료비만 보상해요"),
    "FSS_ESWT_CONTRAINDICATION": ("fss_standard", "금기증(출혈 위험, 종양·감염·임신, 급성 골절·파열, 18세 미만 성장판 근처 등)이면 분쟁 시 인정되지 않을 수 있어요"),
    "FSS_MANUAL_APPLIES": ("fss_standard", "금감원 도수치료 기준은 치료 필요성·효과 평가에 객관적 검사 2개 이상(관절가동범위, 통증 점수 등)을 함께 봐요"),
    "DOSU_MANAGED_BENEFIT": ("notice", "7/1 이후 관리급여(영수증 급여 칸)로 받은 도수치료의 본인부담금은 5세대 실손에서 급여로 보상해요. 다만 통원은 본인부담금의 95%를 가입자가 부담해요"),
    "DOSU_PERSONAL_NONBENEFIT": ("notice", "7/1 이후 비급여 도수치료는 피로회복·체형교정 같은 개인적 필요로 분류돼 실손이 적용되지 않아요. 치료 목적이었다면 병원에 청구 구분을 확인하세요"),
    "DOSU_MANAGED_LIMIT": ("notice", "관리급여 도수치료는 1일 1회·주 2회·연 15회(예외 24회)까지예요. 넘는 횟수는 병원이 급여로 청구할 수 없어요"),
    "MANAGED_UNCONFIRMED": ("notice", "관리급여(영수증 급여 칸)로 받은 도수치료를 실손에서 어떻게 보상하는지 이 약관에는 정해진 문장이 없어요. 보험사 확인이 필요해요"),
    "HIRA_SPINE_MRI_CRITERIA": ("notice", "척추 MRI는 심평원 급여기준에 맞으면 건강보험 급여, 맞지 않으면 비급여예요. 퇴행성 질환은 명백한 신경학적 이상 증상과 진료 결과 이상 소견을 기록한 경우에만 급여예요"),
}

AskCode = Literal[
    "ASK_CERTIFICATE", "ASK_CONTRACT_DATE", "ASK_REJOIN_DATE", "ASK_COVERAGES", "ASK_SUM_INSURED",
    "ASK_VISIT_DATE", "ASK_VISIT_TYPE", "ASK_TREATMENT", "ASK_CAUSE", "ASK_SEVERITY", "ASK_BODY_PART",
    "ASK_DISEASE", "ASK_COST", "ASK_BILLING_CATEGORY", "ASK_HISTORY", "ASK_IMPROVEMENT", "ASK_FACILITY_TYPE",
    "ASK_VERSION_LABEL",
]
ASK_TEMPLATES: dict[str, str] = {
    "ASK_CERTIFICATE": "보험증권을 올려 주시거나, 상품명과 가입일을 알려 주세요.",
    "ASK_VERSION_LABEL": "증권 상품명 끝의 판 표시(예: (26.02))를 알려 주세요. 보험사 앱의 증권 보기나 약관 표지에서 볼 수 있어요.",
    "ASK_CONTRACT_DATE": "처음 가입한 날(계약일)이 언제인가요?",
    "ASK_REJOIN_DATE": "재가입한 적이 있다면 가장 최근 재가입일을 알려 주세요.",
    "ASK_COVERAGES": "증권에 어떤 담보가 있나요? 예: 질병비급여, 3대비급여",
    "ASK_SUM_INSURED": "증권에 적힌 통원 1회(또는 1일)당 가입금액을 알려 주세요.",
    "ASK_VISIT_DATE": "진료를 받은(받을) 날짜를 알려 주세요.",
    "ASK_VISIT_TYPE": "입원인가요, 통원인가요?",
    "ASK_TREATMENT": "어떤 치료를 받았나요? 예: 도수치료, 체외충격파, 주사, MRI",
    "ASK_CAUSE": "다쳐서(상해) 받은 치료인가요, 병(질병) 때문인가요?",
    "ASK_SEVERITY": "산정특례 대상 질환인가요? 진료비 영수증이나 병원에 확인할 수 있어요.",
    "ASK_BODY_PART": "어느 부위를 치료했나요? 예: 어깨, 팔꿈치, 무릎, 발목",
    "ASK_DISEASE": "진단받은 질환명을 알려 주세요. 예: 석회성 건염, 족저근막염",
    "ASK_COST": "진료비를 알려 주세요. 예상 금액도 괜찮아요.",
    "ASK_BILLING_CATEGORY": "영수증에서 이 치료 금액이 급여 칸에 있나요, 비급여 칸에 있나요?",
    "ASK_HISTORY": "이전에 같은 치료를 받은 날짜를 알려 주세요. 보험금을 받은 회차인지도 알면 좋아요.",
    "ASK_IMPROVEMENT": "10회째 이후라면 병원에서 증상 개선을 확인받았나요?",
    "ASK_FACILITY_TYPE": "치료받은 곳이 의원, 병원, 종합병원, 상급종합병원 중 어디인가요?",
}

ReasonCode = Literal[
    "NC_NO_COVERAGE", "NC_GEN5_NONSEVERE_EXCLUDED", "NC_PERSONAL_NONBENEFIT", "NC_ANNUAL_LIMIT_REACHED",
    "NC_POLICY_EXCLUSION", "NC_REVIEW_NOT_MET",
    "OOS_INSURER", "OOS_GENERATION", "OOS_VERSION", "OOS_INPATIENT", "OOS_TOPIC",
    "NCALC_BENEFIT_OUTPATIENT", "NCALC_MANAGED_UNCONFIRMED", "NCALC_OUT_OF_CALC_RANGE", "WH_SOURCES_CONFLICT",
]
REASON_INFO: dict[str, tuple[str, str]] = {  # 코드: (금액 상태, 뜻)
    "NC_NO_COVERAGE": ("not_covered", "해당 담보(특약)에 가입하지 않았어요"),
    "NC_GEN5_NONSEVERE_EXCLUDED": ("not_covered", "5세대 비중증(특별약관2)은 근골격계 이학요법·체외충격파·비급여 주사를 보상하지 않아요"),
    "NC_PERSONAL_NONBENEFIT": ("not_covered", "7/1 이후 비급여 도수치료는 개인적 필요로 분류돼 실손이 적용되지 않아요"),
    "NC_ANNUAL_LIMIT_REACHED": ("not_covered", "연간 한도(횟수 또는 금액)를 다 썼어요"),
    "NC_POLICY_EXCLUSION": ("not_covered", "약관의 '보상하지 않는 사항'이에요 (예: 단순한 피로·권태)"),
    "NC_REVIEW_NOT_MET": ("not_covered", "10회 단위 증상 개선 확인이 되지 않았어요"),
    "OOS_INSURER": ("out_of_scope", "KB손해보험 계약이 아니에요"),
    "OOS_GENERATION": ("out_of_scope", "1~3세대 실손이에요"),
    "OOS_VERSION": ("out_of_scope", "지원하지 않는 KB 약관 판이에요. 가까운 판으로 대신 답하지 않아요"),
    "OOS_INPATIENT": ("out_of_scope", "입원은 이번 범위 밖이에요"),
    "OOS_TOPIC": ("out_of_scope", "약관과 수집한 기준으로 답할 수 없는 질문이에요"),
    "NCALC_BENEFIT_OUTPATIENT": ("not_calculated", "급여 통원은 보상되지만 금액은 계산하지 않아요"),
    "NCALC_MANAGED_UNCONFIRMED": ("not_calculated", "관리급여 도수치료를 실손에서 어떻게 보상하는지 이 약관에 정해진 문장이 없어, 금액을 계산하지 않고 보험사 확인을 안내해요"),
    "NCALC_OUT_OF_CALC_RANGE": ("not_calculated", "규칙표에 없는 항목이라 보장 여부만 안내하고 금액은 계산하지 않아요"),
    "WH_SOURCES_CONFLICT": ("withheld", "근거끼리 맞지 않아 답을 보류해요"),
}

QuestionType = Literal["amount", "unknown", "coverage", "version", "priority_boundary", "ask_back", "refusal"]
QUESTION_TYPE_LABELS = {
    "amount": "금액 계산",
    "unknown": "확인 불가 안내",
    "coverage": "보장 여부",
    "version": "버전 구분",
    "priority_boundary": "문서 우선순위·진료일 경계",
    "ask_back": "되묻기",
    "refusal": "거절",
}

ErrorTag = Literal["DATA_CHUNK", "DATA_ALIAS", "RETRIEVAL", "FILTER", "RULE", "PROMPT", "INPUT", "GOLD"]
ERROR_TAG_LABELS = {
    "DATA_CHUNK": "조각 문제 (추출·청킹·꼬리표) → 데이터",
    "DATA_ALIAS": "별칭 사전에 없는 말 → 데이터",
    "RETRIEVAL": "정답 조각이 순위 밖 → 검색",
    "FILTER": "판·시행일 필터가 틀림 → 검색",
    "RULE": "규칙표·계산이 틀림 → 규칙",
    "PROMPT": "답변 생성이 틀림 (근거에 없는 말, 층 혼동) → 검색",
    "INPUT": "입력 정리·판 고르기가 틀림 → 데이터·검색",
    "GOLD": "정답이 틀림 → 평가",
}

RuleParam = Literal[
    "deductible_fixed_krw", "deductible_ratio", "deductible_copay_rate", "cap_per_visit_krw", "cap_per_day_krw",
    "annual_amount_krw", "annual_count", "annual_visit_limit", "first_block_count", "review_block_count",
    "weekly_count", "daily_count", "part_annual_count", "same_session_one_part", "excluded", "excluded_simple_fatigue",
    "requires_severe", "copay_rate", "covered_as_benefit", "benefit_criteria",
]
RULE_PARAM_LABELS = {
    "deductible_fixed_krw": "공제 정액 (예: 30000). 공제 = 정액과 비율 금액 중 큰 금액",
    "deductible_ratio": "공제 비율 (예: 0.3)",
    "deductible_copay_rate": "건강보험 본인부담률을 곱한 금액도 공제 후보에 넣는다 (5세대 급여 통원, true)",
    "cap_per_visit_krw": "통원 1회당 한도. 가입금액 연동이면 SUM_INSURED",
    "cap_per_day_krw": "통원 1일당 한도. 가입금액 연동이면 SUM_INSURED",
    "annual_amount_krw": "기간 금액 한도 (예: 3500000). 가입금액 연동이면 SUM_INSURED",
    "annual_count": "기간 보상 횟수 한도 (예: 50)",
    "annual_visit_limit": "기간 통원 횟수(또는 일수) 한도 (예: 100)",
    "first_block_count": "처음 보장하는 횟수 (예: 10)",
    "review_block_count": "그 뒤 증상 개선을 확인하는 단위 (예: 10)",
    "weekly_count": "주 횟수 한도 (금감원 체외충격파 1, 관리급여 도수 2)",
    "daily_count": "1일 횟수 한도 (관리급여 도수 1)",
    "part_annual_count": "부위당 기간 횟수 한도 (금감원 체외충격파 6)",
    "same_session_one_part": "같은 회차 여러 부위는 1개 부위만 (true)",
    "excluded": "보상하지 않음 (true)",
    "excluded_simple_fatigue": "질환이 단순한 피로·권태(simple_fatigue)면 보상하지 않음 (true)",
    "requires_severe": "산정특례 대상 질환일 때만 보상 (true)",
    "copay_rate": "건강보험 본인부담률 (관리급여 0.95)",
    "covered_as_benefit": "관리급여 본인부담금을 실손에서 급여로 보상 (true). doc_ids에 적은 판에만 걸린다 (5세대, 금융위 5세대 Q&A 6번)",
    "benefit_criteria": "건강보험 급여기준이 있는 치료: 기준에 맞으면 급여, 아니면 비급여 (true). 금액은 바꾸지 않고 ②층 주의만 붙인다 (심평원 척추 MRI 고시)",
}
RuleUnit = Literal["krw", "ratio", "count", "bool"]


# ---------------------------------------------------------------------------
# 3. 문서와 조각 (데이터·증권 → 검색·규칙·평가)
# ---------------------------------------------------------------------------

class PageRange(Record):
    """PDF 쪽 범위. 양 끝 포함."""

    start: PagePdf
    end: PagePdf

    @model_validator(mode="after")
    def _order(self):
        if self.end < self.start:
            raise ValueError("end는 start보다 작을 수 없어요")
        return self


class SourceDoc(Record):
    """data/processed/documents.json의 한 줄. 검색 대상이 되는 모든 원문 문서."""

    doc_id: DocId
    title: str
    layer: DocLayer
    issuer: str = Field(description="발행 기관. 예: KB손해보험, 금융감독원, 보건복지부, 금융위원회")
    issued_date: date | None = None
    effective_from: date | None = Field(None, description="이 날짜부터 진료분에 적용. 약관·사례는 None(날짜로 거르지 않음)")
    effective_to: date | None = Field(None, description="이 날짜까지 적용(포함). 끝나지 않았으면 None")
    file: str = Field(description="저장소 안 경로. 예: data/raw/KB_4G_2602.pdf")
    source_url: str | None = None
    pages: int | None = Field(None, ge=1, description="PDF 쪽 수. 쪽이 없는 문서는 None")
    page_offset: int | None = Field(None, description="인쇄 쪽 = PDF 쪽 - page_offset. 일정하지 않으면 None")
    note: str | None = None

    @model_validator(mode="after")
    def _dates(self):
        if self.effective_from and self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("effective_to가 effective_from보다 빨라요")
        if self.layer == "policy" and (self.effective_from or self.effective_to):
            raise ValueError("약관은 날짜가 아니라 판(doc_id)으로 걸러요. effective_from/to를 비워 두세요")
        return self


class PolicyVersion(Record):
    """data/processed/policy_versions.json의 한 줄. 약관 판 목록(판 고르기에 씀)."""

    doc_id: DocId = Field(description="SourceDoc.doc_id와 같은 값")
    insurer: str = "KB손해보험"
    line: str = Field("실손의료비보장보험", description="상품 계열. 같은 회사라도 계열이 다르면 쪽 번호가 다르다")
    product_name: str = Field(description="약관 표지의 상품명. 예: KB손보 실손의료비보장보험(무배당)(26.02)")
    version_label: str = Field(pattern=r"^\d{2}\.\d{2}$", description="판 이름. 예: 26.02")
    generation: Generation
    product_code: str | None = Field(None, description="표지의 보종 코드. 공시 목록과 다를 수 있어 표지 기준")
    sale_from: date | None = None
    sale_to: date | None = None
    supported: bool = Field(description="이번 범위에서 답하는 판인지. False면 '지원하지 않는 판'으로 안내")
    search_pages: list[PageRange] = Field(default_factory=list, description="검색 대상 쪽(보험금 청구 안내·보통약관·실손 특약)")
    coverages_offered: list[CoverageCode] = Field(default_factory=list)
    note: str | None = None


ChunkType = Literal["text", "table", "qa"]


class Chunk(Record):
    """data/processed/chunks.jsonl의 한 줄. 검색 단위(조문·표·문답 하나)."""

    chunk_id: str = Field(description="{doc_id}-p{쪽 3자리}-{순번 2자리}. 색인을 다시 만들면 바뀔 수 있어 근거로 쓰지 않는다")
    doc_id: DocId
    text: str = Field(min_length=1)
    layer: DocLayer
    generation: Generation | None = Field(None, description="약관 조각만. 그 밖의 문서는 None")
    version_label: str | None = None
    section: str | None = Field(None, description="보통약관·특별약관 이름. 예: 비급여 실손의료비 특별약관")
    article: str | None = Field(None, description="조항 표시. 예: 제3조(보장종목별 보상내용), Q11")
    page_pdf: PagePdf
    page_pdf_end: PagePdf | None = None
    page_printed: str | None = Field(None, description="인쇄된 쪽 번호 그대로. 예: '78'")
    effective_from: date | None = None
    effective_to: date | None = None
    chunk_type: ChunkType = "text"

    @model_validator(mode="after")
    def _check(self):
        if self.page_pdf_end is not None and self.page_pdf_end < self.page_pdf:
            raise ValueError("page_pdf_end가 page_pdf보다 작아요")
        if self.layer == "policy":
            if self.generation is None or self.version_label is None:
                raise ValueError("약관 조각은 generation과 version_label이 필요해요")
            if self.effective_from or self.effective_to:
                raise ValueError("약관 조각은 시행일로 거르지 않아요. effective_from/to를 비워 두세요")
        return self

    def to_chroma_metadata(self) -> dict[str, str | int | float | bool]:
        """Chroma 메타데이터로 바꾼다. Chroma 1.5.9에서 직접 확인한 제약에 맞춘다.

        - None은 넣으면 오류가 난다 → 뺀다.
        - 날짜를 문자열로 넣으면 $gte/$lte 비교가 오류다 → 정수 YYYYMMDD로 넣는다.
        - 날짜로 거르지 않는 문서(약관·사례)는 eff_from=0, eff_to=99991231로 넣어 날짜 필터를 늘 통과시킨다.
        """
        meta: dict[str, str | int | float | bool | None] = {
            "doc_id": self.doc_id,
            "layer": self.layer,
            "generation": self.generation,
            "version_label": self.version_label,
            "section": self.section,
            "article": self.article,
            "page_pdf": self.page_pdf,
            "page_pdf_end": self.page_pdf_end or self.page_pdf,
            "page_printed": self.page_printed,
            "eff_from": date_to_int(self.effective_from, DATE_MIN_INT),
            "eff_to": date_to_int(self.effective_to, DATE_MAX_INT),
            "chunk_type": self.chunk_type,
        }
        return {k: v for k, v in meta.items() if v is not None}


class AliasRow(Record):
    """data/processed/aliases.csv의 한 줄. 사용자가 쓰는 말을 약관 용어로 넓혀 검색한다."""

    term: str = Field(description="사용자가 쓰는 말. 예: 도수, 충격파")
    treatment: TreatmentCode | None = None
    expand_to: list[str] = Field(description="검색어에 더할 약관 용어. 예: 도수치료, 근골격계 이학요법치료")
    generation: Generation | None = Field(None, description="특정 세대 약관에서만 쓰는 이름이면 세대")
    note: str | None = None


# ---------------------------------------------------------------------------
# 4. 증권과 사용자 입력 (화면·데이터 → 흐름 → 규칙)
# ---------------------------------------------------------------------------

class CoverageItem(Record):
    """증권의 담보 한 줄."""

    code: CoverageCode
    printed_name: str | None = Field(None, description="증권에 찍힌 담보명 그대로")
    annual_limit_krw: Krw | None = Field(None, description="연간(또는 입원) 가입금액")
    outpatient_cap_krw: Krw | None = Field(None, description="통원 1회 또는 1일당 가입금액. 예: 200000")
    outpatient_cap_basis: Literal["per_visit", "per_day"] | None = None


class Certificate(Record):
    """증권 4항목. 개인정보 칸(이름·주민번호·증권번호·주소)은 아예 없다."""

    insurer: str
    product_name: str | None = Field(None, description="상품명. 판 이름(예: (26.02))이 들어 있으면 그것으로 판을 고른다")
    contract_date: date | None = None
    rejoin_date: date | None = Field(None, description="가장 최근 재가입일. 없으면 None")
    coverages: list[CoverageItem] | None = Field(None, description="None = 모름, [] = 담보 없음")
    source: Literal["upload", "form"] = Field(description="upload = 증권 파일에서 읽음, form = 양식에 직접 입력")
    masked: bool = Field(description="개인정보를 가렸는지. upload이면 True여야 data/ 밖으로 나갈 수 있다")

    @model_validator(mode="after")
    def _masked(self):
        if self.source == "upload" and not self.masked:
            raise ValueError("증권 파일에서 읽은 기록은 개인정보를 가린 뒤(masked=True)에만 넘길 수 있어요")
        return self


class ReceiptAmounts(Record):
    """영수증 금액(선택 확장: 5세대 급여 통원 계산용). 없으면 None."""

    benefit_copay_krw: Krw | None = Field(None, description="급여 일부본인부담 본인부담금")
    benefit_insurer_krw: Krw | None = Field(None, description="급여 공단부담금")
    benefit_full_copay_krw: Krw | None = Field(None, description="급여 전액본인부담")
    nonbenefit_krw: Krw | None = Field(None, description="비급여")


class VisitItem(Record):
    """같은 날 같은 영수증의 치료 항목 하나. VisitInfo의 치료·부위·질환·금액 칸이 '첫 항목'이고, 그 뒤 항목만 items에 넣는다."""

    treatment: TreatmentCode | None = None
    body_parts: list[BodyPart] | None = None
    disease: DiseaseCode | None = None
    disease_text: str | None = None
    cost_krw: Krw | None = None
    billing_category: BillingCategory | None = None


class VisitInfo(Record):
    """이번 진료 한 건. 치료·부위·질환·금액 칸은 '첫 항목'이고, 같은 날의 다른 항목(외래+처방, 어깨+발목)은 items에 넣는다."""

    visit_date: date | None = None
    visit_type: VisitType | None = None
    treatment: TreatmentCode | None = None
    cause: Cause | None = None
    body_parts: list[BodyPart] | None = Field(None, description="같은 회차에 치료한 부위들. None = 모름")
    disease: DiseaseCode | None = None
    disease_text: str | None = Field(None, description="사용자가 적은 질환명 그대로")
    severity: Severity | None = Field(None, description="5세대만 의미 있음. 산정특례 대상이면 severe")
    facility_type: FacilityType | None = None
    cost_krw: Krw | None = Field(None, description="이번 치료에 본인이 실제로 낸 금액")
    billing_category: BillingCategory | None = Field(None, description="영수증의 급여/비급여 칸. None = 모름")
    receipt: ReceiptAmounts | None = None
    items: list[VisitItem] | None = Field(None, description="같은 날 같은 영수증의 추가 항목(외래+처방, 어깨+발목). None = 모름, [] = 없음")

    def all_items(self) -> list[VisitItem]:
        """첫 항목(이 기록의 치료·부위·질환·금액 칸)과 items를 합친 목록. 계산은 이 목록으로 하루 합계와 항목별 공제를 본다."""
        first = VisitItem(treatment=self.treatment, body_parts=self.body_parts, disease=self.disease,
                          disease_text=self.disease_text, cost_krw=self.cost_krw, billing_category=self.billing_category)
        return [first] + list(self.items or [])


class HistoryItem(Record):
    """이전 치료 한 건. '올해 몇 번째' 대신 날짜별로 받는다('연간' 정의가 문서마다 달라서)."""

    date: date
    treatment: TreatmentCode
    body_parts: list[BodyPart] | None = None
    billing_category: BillingCategory | None = None
    cost_krw: Krw | None = None
    paid_krw: Krw | None = Field(None, description="보험사가 지급한 금액. None = 모름. 약관 횟수는 '보상한 횟수'로 센다")

    @model_validator(mode="after")
    def _paid(self):
        if self.paid_krw is not None and self.cost_krw is not None and self.paid_krw > self.cost_krw:
            raise ValueError("paid_krw가 cost_krw보다 커요")
        return self


class UserInput(Record):
    """화면이 흐름 전체에 넘기는 입력. 평가도 이 모양 그대로 넣는다(제품과 같은 입구)."""

    question: str = Field(min_length=1)
    certificate: Certificate | None = None
    visit: VisitInfo = Field(default_factory=VisitInfo)
    history: list[HistoryItem] | None = Field(None, description="None = 모름, [] = 이전 치료 없음")
    pii_masked: bool = Field(False, description="question·disease_text의 개인정보를 가렸는지(mask_pii). 흐름은 True인 입력만 LLM에 보낸다. 정답은 합성 입력이라 True")
    filled_from_text: list[str] = Field(default_factory=list, description="양식이 아니라 질문 문장에서 뽑아(ExtractedInput) 채운 칸 이름. 예: ['visit.treatment', 'visit.cost_krw']. 화면이 '이렇게 이해했어요'로 보여 준 뒤에만 채운다")


class VersionPick(Record):
    """판 고르기 결과 (데이터·증권 → 흐름).

    - 상품명의 판 이름이 목록에 없으면 status=unsupported, OOS_VERSION
    - 세대가 1~3이면 status=unsupported, OOS_GENERATION (판 목록에 1~3세대 판도 supported=False로 넣는다)
    - 판 이름이 없고 판매 기간으로도 못 고르면 status=ask + ASK_VERSION_LABEL
    """

    status: Literal["ok", "unsupported", "not_found", "ask"]
    doc_id: DocId | None = None
    matched_by: Literal["label", "sale_period"] | None = None
    reason: ReasonCode | None = None
    ask_back: list[AskCode] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self):
        if self.status == "ok" and (self.doc_id is None or self.matched_by is None):
            raise ValueError("status=ok이면 doc_id와 matched_by가 필요해요")
        if self.status == "ask" and not self.ask_back:
            raise ValueError("status=ask이면 ask_back이 필요해요")
        return self


class CalcInput(Record):
    """흐름이 규칙·계산에 넘기는 입력."""

    doc_id: DocId | None = Field(None, description="고른 판. None = 아직 모름")
    generation: Generation | None = None
    contract_date: date | None = None
    rejoin_date: date | None = None
    coverages: list[CoverageItem] | None = None
    visit: VisitInfo
    history: list[HistoryItem] | None = None


# ---------------------------------------------------------------------------
# 5. 규칙표와 계산 결과 (규칙·계산 → 검색·평가)
# ---------------------------------------------------------------------------

class Evidence(Record):
    """근거 위치. 조각 id가 아니라 문서와 쪽으로 적는다."""

    doc_id: DocId
    page_pdf: PagePdf
    page_pdf_end: PagePdf | None = None
    page_printed: str | None = None
    article: str | None = None
    quote: str | None = Field(None, max_length=200, description="짧은 원문 인용")


class RuleRow(Record):
    """rules/rule_table.csv의 한 줄. 숫자 하나에 한 줄, 근거 쪽과 함께."""

    rule_id: RuleId
    layer: DocLayer
    doc_ids: list[DocId] = Field(min_length=1, description="이 규칙이 적용되는 판(약관) 또는 근거 문서(기준)")
    coverage: CoverageCode | None = None
    treatments: list[TreatmentCode] = Field(default_factory=list, description="빈 목록 = 모든 치료")
    param: RuleParam
    value: bool | int | float | Literal["SUM_INSURED"]
    unit: RuleUnit
    period: PeriodKind | None = None
    counter_group: str | None = Field(None, description="같은 한도를 나눠 쓰는 묶음. 예: G4_3NB_MSK(도수·체외·증식 합산)")
    visit_from: date | None = Field(None, description="이 날 이후 진료에만 적용 (예: 관리급여 2026-07-01)")
    visit_to: date | None = None
    evidence: Evidence
    status: Literal["draft", "verified"] = "draft"
    checked_by: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _value_matches_unit(self):
        v, u = self.value, self.unit
        if u == "bool" and not isinstance(v, bool):
            raise ValueError(f"{self.rule_id}: unit=bool이면 value는 true/false예요")
        if u == "ratio" and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1):
            raise ValueError(f"{self.rule_id}: unit=ratio면 value는 0~1이에요")
        if u in ("krw", "count") and v != "SUM_INSURED" and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
            raise ValueError(f"{self.rule_id}: unit={u}면 value는 0 이상 정수(또는 SUM_INSURED)예요")
        return self


class CounterStatus(Record):
    """한도·횟수 현황 한 묶음. 기간 코드로 답변 층이 정해진다: policy_year는 ①(약관 한도), fss_eswt_year·fiscal_year는 ②(공개 기준 횟수)."""

    counter_group: str
    period: PeriodKind
    period_start: date | None = None
    period_end: date | None = None
    used_count: int = Field(ge=0, description="이번 치료 전까지 센 횟수")
    count_limit: int | None = Field(None, ge=0)
    used_amount_krw: Krw | None = None
    amount_limit_krw: Krw | None = None
    next_review_at: int | None = Field(None, ge=1, description="다음 증상 개선 확인이 필요한 회차. 예: 11")
    body_part: BodyPart | None = Field(None, description="부위별 한도(금감원 체외충격파 부위당 6회)면 그 부위. 묶음 전체 현황이면 None")
    assumed_paid_count: int = Field(0, ge=0, description="보상 여부를 몰라(paid_krw=None) 보상한 것으로 센 횟수. 0이 아니면 화면이 그 사실을 함께 말한다")


class CalcResult(Record):
    """규칙·계산의 결과. 금액은 이 기록에서만 나온다(LLM은 금액을 만들지 않는다)."""

    amount_status: AmountStatus
    amount_krw: Krw | None = None
    formula: str | None = Field(None, description="사람이 읽는 식. 예: 120,000 - max(30,000, 36,000)")
    deductible_krw: Krw | None = None
    coverage: CoverageCode | None = None
    reason: ReasonCode | None = None
    warnings: list[WarningCode] = Field(default_factory=list)
    ask_back: list[AskCode] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    rule_ids: list[RuleId] = Field(default_factory=list, description="쓴 규칙. 추출 정확도·오답 분석용")
    counters: list[CounterStatus] = Field(default_factory=list)

    @model_validator(mode="after")
    def _status_rules(self):
        s = self.amount_status
        if s == "computed" and self.amount_krw is None:
            raise ValueError("computed면 amount_krw가 필요해요")
        if s != "computed" and self.amount_krw is not None:
            raise ValueError("computed가 아니면 amount_krw를 비워 두세요")
        if s in ("not_covered", "out_of_scope", "not_calculated", "withheld") and self.reason is None:
            raise ValueError(f"{s}이면 reason이 필요해요")
        if s == "needs_input" and not self.ask_back:
            raise ValueError("needs_input이면 ask_back이 필요해요")
        if self.reason is not None and REASON_INFO[self.reason][0] != s:
            raise ValueError(f"reason {self.reason}은 {REASON_INFO[self.reason][0]}용이에요 (지금 {s})")
        return self


# ---------------------------------------------------------------------------
# 6. 답변 (검색·답변 → 화면·평가)
# ---------------------------------------------------------------------------

class Citation(Evidence):
    """답변 문장의 근거."""

    layer: DocLayer = Field(description="인용한 문서의 층 (문서 목록에서 채운다)")
    chunk_id: str | None = Field(None, description="디버깅용. 채점에는 쓰지 않는다")


class AnswerLayer(Record):
    layer: AnswerLayerCode
    text: str = Field(min_length=1)
    citations: list[Citation] = Field(default_factory=list)


class RetrievedChunk(Record):
    rank: int = Field(ge=1)
    chunk_id: str
    doc_id: DocId
    layer: DocLayer
    page_pdf: PagePdf
    page_pdf_end: PagePdf | None = None
    score: float | None = None


class SearchScope(Record):
    """찾아본 범위. '확인 불가'라고 말할 때 이 범위를 함께 보여 준다."""

    reference_date: date | None = Field(description="시행일 필터에 쓴 날짜(진료일). 필터를 안 썼으면 None")
    doc_id: DocId | None = Field(description="판 필터에 쓴 판. 필터를 안 썼으면 None")
    layers: list[DocLayer]
    doc_ids_searched: list[DocId] = Field(description="필터를 통과해 실제로 검색 대상이었던 문서")
    top_k: int = Field(ge=1)
    retrieved: list[RetrievedChunk] = Field(default_factory=list)


class Usage(Record):
    prompt_tokens: int | None = Field(None, ge=0)
    completion_tokens: int | None = Field(None, ge=0)
    latency_ms: int | None = Field(None, ge=0)


DEFAULT_DISCLAIMER = "모든 금액은 약관 기준 예상치예요. 실제 지급액은 보험사 심사 결과에 따라 달라질 수 있어요."


class Answer(Record):
    """흐름 전체의 결과. 화면도 평가도 이 기록을 받는다."""

    question: str
    config_id: ConfigId
    item_id: ItemId | None = Field(None, description="평가 실행이면 정답 문항 id. 제품에서는 None")
    run_id: str | None = Field(None, description="평가 실행이면 run_id. 제품에서는 None")
    doc_id: DocId | None = Field(description="답에 쓴 판")
    layers: list[AnswerLayer]
    shown_status: AmountStatus = Field(description="사용자에게 보인 금액 상태. 계산 결과가 있으면 그대로 옮긴다")
    shown_amount_krw: Krw | None = Field(None, description="사용자에게 보인 금액. 채점은 이 값으로 한다")
    calc: CalcResult | None = Field(None, description="규칙·계산 결과. calc=none 실험(기준선)에서는 None")
    ask_back: list[AskCode] = Field(default_factory=list)
    ask_back_text: str | None = None
    search_scope: SearchScope | None = Field(None, description="검색하지 않는 Baseline 0은 None")
    disclaimer: str = DEFAULT_DISCLAIMER
    created_at: datetime
    usage: Usage | None = None

    @model_validator(mode="after")
    def _layers(self):
        seen = [lay.layer for lay in self.layers]
        if len(seen) != len(set(seen)):
            raise ValueError("같은 답변 층이 두 번 나와요")
        if (self.shown_status == "computed") != (self.shown_amount_krw is not None):
            raise ValueError("shown_status가 computed일 때만 shown_amount_krw를 채워요")
        if self.shown_status == "computed" and "policy_amount" not in seen:
            raise ValueError("금액을 보였으면 policy_amount 층이 있어야 해요")
        if self.calc and (self.calc.amount_status, self.calc.amount_krw) != (self.shown_status, self.shown_amount_krw):
            raise ValueError("계산 결과와 사용자에게 보인 금액이 달라요. 금액은 계산 결과를 그대로 옮겨요")
        return self


class DraftLayer(Record):
    """LLM이 만드는 답변 층 하나 (구조화 출력)."""

    layer: AnswerLayerCode = Field(description="policy_amount=약관상 금액·보장 여부, public_caution=공개 기준 주의점, unknown=확인할 수 없는 것")
    text: str = Field(description="이 층의 문장. 금액 숫자는 계산 결과에 있는 것만 그대로 쓴다")
    source_ids: list[int] = Field(description="근거로 쓴 검색 결과 번호([1]~[k]). 없으면 빈 목록")


class AnswerDraft(Record):
    """LLM 구조화 출력 스키마. OpenAI strict 모드에 맞게 기본값 없이 모든 칸을 필수로 둔다.

    계산 결과가 있는 실험에서는 흐름이 amount_status·amount_krw를 계산 결과로 덮어쓴다.
    calc=none(기준선) 실험에서만 LLM이 정한 값이 사용자에게 보인다.
    """

    layers: list[DraftLayer] = Field(description="할 말이 있는 층만 넣는다. 개수를 채우려고 지어내지 않는다")
    amount_status: AmountStatus = Field(description="계산 결과가 주어지면 그대로 옮긴다. 금액을 말할 근거가 없으면 needs_input 또는 not_calculated")
    amount_krw: int | None = Field(description="원 단위 정수. amount_status가 computed일 때만 쓰고, 아니면 null")


class ExtractedNumber(Record):
    """calc=llm_extract 실험에서 LLM이 조항에서 뽑은 숫자 하나."""

    param: RuleParam = Field(description="어떤 숫자인지 (규칙 종류)")
    value: float = Field(description="조항에 적힌 값. 30%는 0.3, 3만원은 30000")
    source_id: int = Field(description="이 숫자가 나온 검색 결과 번호")


class ExtractedNumbers(Record):
    """calc=llm_extract 실험의 구조화 출력. 규칙표(RuleRow)와 비교해 추출 정확도를 잰다."""

    items: list[ExtractedNumber] = Field(description="조항에 실제로 적힌 숫자만. 없으면 빈 목록")


class ExtractedInput(Record):
    """입력 정리(parse_question)의 LLM 구조화 출력. 질문 문장에 '적혀 있는 것'만 뽑고, 없으면 null.

    OpenAI strict 모드에 맞게 기본값 없이 모든 칸이 필수다. 뽑은 값은 화면이 '이렇게 이해했어요'로 보여 주고
    사용자가 확인한 뒤에만 UserInput에 채우며, 채운 칸 이름을 UserInput.filled_from_text에 남긴다.
    세대·판은 뽑지 않는다(증권으로만 정한다). 금액을 계산하지도 않는다.
    질병 코드(disease)도 화면이 확인한 뒤에만 쓴다. 애매하면 null로 두어 화면이 묻게 한다.
    주제 밖 질문(OOS_TOPIC)은 여기서 뽑지 않는다. answer()가 질문 문장으로 판정한다(CONTRACT 10장 22번).
    """

    treatment: TreatmentCode | None = Field(description="질문에 적힌 치료. 없으면 null")
    visit_date_text: str | None = Field(description="진료일을 적은 말 그대로. 예: '9월 10일', '지난주'. 날짜 계산은 코드가 한다")
    cost_krw: int | None = Field(description="본인이 낸 금액(원). '12만원'은 120000. 없으면 null")
    billing_category: BillingCategory | None = Field(description="영수증이 급여인지 비급여인지 적혀 있으면. 없으면 null")
    body_parts: list[BodyPart] = Field(description="적힌 부위. 없으면 빈 목록")
    disease_text: str | None = Field(description="적힌 질환명 그대로. 없으면 null")
    disease: DiseaseCode | None = Field(description="적힌 질환을 고른 질병 코드. 체외충격파 적응증 9개 중 하나면 그 코드, 피로를 풀려는 목적만 적혀 있고 통증·진단·부상 말이 없으면 simple_fatigue, 질환이 적혀 있지만 목록에 없으면 other. 질환 이야기가 없거나 애매하면 null")
    severity_text: str | None = Field(description="'산정특례', '중증' 같은 말이 있으면 그대로. 없으면 null")
    facility_text: str | None = Field(description="의원·병원·종합병원 같은 말이 있으면 그대로. 없으면 null")
    insurer_text: str | None = Field(description="보험사 이름이 적혀 있으면 그대로. 없으면 null")
    contract_date_text: str | None = Field(description="가입 시기를 적은 말 그대로. 예: '작년 3월'. 없으면 null")
    history_text: str | None = Field(description="이전 치료 횟수·날짜를 적은 말 그대로. 예: '올해 3번째'. 없으면 null")
    mentions_inpatient: bool = Field(description="입원 이야기면 true")


# ---------------------------------------------------------------------------
# 7. 정답과 평가 기록 (평가 → 모두)
# ---------------------------------------------------------------------------

class GoldEvidence(Evidence):
    required: bool = Field(True, description="True = 이 근거를 찾아야 정답. Recall@K의 분모")


class Expected(Record):
    doc_id: DocId | None = Field(None, description="답에 써야 할 판. 버전 정확도에 씀")
    amount_status: AmountStatus
    amount_krw: Krw | None = None
    reason: ReasonCode | None = None
    must_ask: list[AskCode] = Field(default_factory=list)
    must_warn: list[WarningCode] = Field(default_factory=list)
    key_points: list[str] = Field(default_factory=list, description="답에 들어가야 할 내용 (사람 채점)")
    must_not: list[str] = Field(default_factory=list, description="들어가면 안 되는 내용")

    @model_validator(mode="after")
    def _amount(self):
        if self.amount_status == "computed" and self.amount_krw is None:
            raise ValueError("computed면 amount_krw가 필요해요")
        if self.amount_status != "computed" and self.amount_krw is not None:
            raise ValueError("computed가 아니면 amount_krw를 비워 두세요")
        return self


class GoldItem(Record):
    """eval/gold/gold_v0.jsonl의 한 줄."""

    item_id: ItemId
    question_type: QuestionType
    tags: list[str] = Field(default_factory=list, description="치료 코드, boundary_0701, alias, rejoin, limit_edge 등")
    input: UserInput
    expected: Expected
    gold_evidence: list[GoldEvidence] = Field(default_factory=list)
    source: str | None = Field(None, description="예: 사전기획서 v4 9.1 예시 3")
    author: str
    reviewer: str | None = None
    status: Literal["draft", "reviewed", "frozen"] = "draft"
    note: str | None = None

    @model_validator(mode="after")
    def _check(self):
        t = self.question_type
        if t == "ask_back" and not self.expected.must_ask:
            raise ValueError(f"{self.item_id}: 되묻기 문항은 must_ask가 필요해요")
        if t == "refusal" and self.expected.amount_status != "out_of_scope":
            raise ValueError(f"{self.item_id}: 거절 문항은 amount_status=out_of_scope예요")
        if (t in ("amount", "coverage", "version", "priority_boundary") and self.expected.amount_status != "out_of_scope"
                and not any(e.required for e in self.gold_evidence)):
            raise ValueError(f"{self.item_id}: {t} 문항은 required 근거가 하나 이상 필요해요 (범위 밖이 정답인 문항만 예외)")
        if not self.input.pii_masked:
            raise ValueError(f"{self.item_id}: 정답 입력은 합성 입력이라 pii_masked=True로 넣어요")
        if self.status != "draft" and not self.reviewer:
            raise ValueError(f"{self.item_id}: 검수한 사람(reviewer)이 있어야 reviewed/frozen이 돼요")
        return self


class ExperimentConfig(Record):
    """eval/configs/<config_id>.json. 실험 하나의 설정 전부."""

    config_id: ConfigId
    title: str
    retrieval: Literal["none", "full_context", "vector", "bm25", "hybrid"]
    index_layers: list[DocLayer]
    version_filter: bool
    date_filter: bool
    aliases: bool
    top_k: int = Field(5, ge=1)
    rerank: bool = False
    calc: Literal["none", "llm_extract", "rule_table"]
    model: str = "gpt-4o-mini"
    temperature: float = Field(0.0, ge=0, le=2)
    seed: int | None = 42
    prompt_version: str = "v0"
    schema_version: str = Field(SCHEMA_VERSION, description="이 설정을 쓸 때의 약속 버전")
    note: str | None = None


class ItemScore(Record):
    """eval/runs/<run_id>/scores.jsonl의 한 줄. None = 이 문항에는 해당 없음."""

    run_id: str
    config_id: ConfigId
    item_id: ItemId
    hit_at_k: bool | None = None
    first_hit_rank: int | None = Field(None, ge=1)
    recall_at_k: float | None = Field(None, ge=0, le=1)
    status_ok: bool | None = None
    amount_ok: bool | None = None
    extraction_accuracy: float | None = Field(None, ge=0, le=1, description="calc=llm_extract일 때 규칙표와 맞은 숫자 비율")
    citation_valid: float | None = Field(None, ge=0, le=1, description="실제로 있는 문서·쪽을 인용한 비율")
    citation_match: float | None = Field(None, ge=0, le=1, description="정답 근거와 겹치는 인용 비율")
    version_ok: bool | None = None
    layer_confusion: bool | None = None
    ask_ok: bool | None = None
    refusal_ok: bool | None = None
    faithfulness: float | None = Field(None, ge=0, le=1, description="사람 채점 표본만 (0, 0.5, 1)")
    error_tags: list[ErrorTag] = Field(default_factory=list)
    note: str | None = None


class RunSummary(Record):
    """eval/runs/<run_id>/summary.json. 실험 기록표의 한 줄."""

    run_id: str
    config_id: ConfigId
    created_at: datetime
    n_items: int = Field(ge=0)
    hit_at_k: float | None = None
    mrr: float | None = None
    recall_at_k: float | None = None
    amount_match: float | None = None
    extraction_accuracy: float | None = None
    citation_accuracy: float | None = None
    version_accuracy: float | None = None
    layer_confusion_rate: float | None = None
    ask_back_rate: float | None = None
    refusal_rate: float | None = None
    faithfulness_sample: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    schema_version: str = Field(SCHEMA_VERSION, description="이 실험을 돌릴 때의 약속 버전")
    note: str | None = None


# ---------------------------------------------------------------------------
# 7-1. 약관 자동 수집 에이전트 (화면·연결 → 데이터 → 규칙, v0.6)
# ---------------------------------------------------------------------------

FetchSource = Literal["auto", "upload"]
AgentStage = Literal["fetching", "registering", "checking_rules", "ready", "amount_on_hold", "failed"]
AGENT_STAGE_LABELS = {
    "fetching": "약관 찾는 중",
    "registering": "약관 읽고 등록하는 중",
    "checking_rules": "계산 규칙 확인하는 중",
    "ready": "사용 가능 (자동 확인 통과)",
    "amount_on_hold": "금액 보류 (규칙 자동 확인에 걸림, 근거·주의점은 답함)",
    "failed": "실패",
}


class FetchedPolicy(Record):
    """가져온 약관 PDF와 표지에서 확인한 정보. 화면·연결(agent/fetch.py)이 만들어 데이터(register_policy)에 넘긴다.

    판·상품코드는 증권이 아니라 PDF 표지로 확인한 값이다(증권과 판이 다르면 가져오기가 실패로 끝난다)."""

    insurer: str = "KB손해보험"
    product_name: str = Field(description="표지의 상품명. 예: KB손보 실손의료비보장보험(무배당)(25.10)")
    version_label: str = Field(pattern=r"^\d{2}\.\d{2}$", description="표지의 판 이름. 예: 25.10")
    product_code: str | None = Field(None, description="표지의 보종 코드. 예: 25091")
    sale_from: date | None = Field(None, description="판매 시작일. 공시 목록에서 알 때만(표지에는 없음)")
    sale_to: date | None = None
    file: str = Field(description="저장소 안 경로. data/raw/약관/ 아래")
    pages: int = Field(ge=1)
    source: FetchSource = Field(description="auto = 상품공시실에서 자동 수집, upload = 사용자가 올림")
    source_url: str | None = None
    fetched_at: datetime


class AgentRun(Record):
    """약관 자동 수집 에이전트의 진행 상황 한 건. run_agent()가 단계마다 갱신하고 화면이 보여 준다.

    ready = 규칙 자동 확인을 모두 통과해 금액까지 답함. amount_on_hold = 판은 등록돼 근거·주의점은 답하지만,
    자동 확인에 걸린 규칙이 있어 그 판의 규칙 줄을 rule_table.csv에 넣지 않음(계산은 NCALC_OUT_OF_CALC_RANGE)."""

    version_label: str = Field(pattern=r"^\d{2}\.\d{2}$")
    stage: AgentStage
    doc_id: DocId | None = Field(None, description="등록된 새 판의 문서 id. 예: KB_4G_2510. 등록 전이면 None")
    fetched: FetchedPolicy | None = None
    failed_rules: list[RuleId] = Field(default_factory=list, description="자동 확인에 걸린 규칙(기존 판 rule_id)")
    message: str | None = Field(None, description="사용자에게 보일 한 줄(실패 이유 등)")
    updated_at: datetime

    @model_validator(mode="after")
    def _stage_rules(self):
        if self.stage == "failed" and not self.message:
            raise ValueError("failed면 message(실패 이유)가 필요해요")
        if self.stage in ("ready", "amount_on_hold") and self.doc_id is None:
            raise ValueError(f"{self.stage}면 doc_id가 필요해요")
        if self.stage == "amount_on_hold" and not self.failed_rules:
            raise ValueError("amount_on_hold면 failed_rules가 필요해요")
        return self


# ---------------------------------------------------------------------------
# 8. 도우미 함수 (모든 역할이 같은 방식으로 읽고 쓰고 거르게)
# ---------------------------------------------------------------------------

DATE_MIN_INT = 0
DATE_MAX_INT = 99991231
T = TypeVar("T", bound=BaseModel)


def date_to_int(d: date | None, default: int) -> int:
    """date → 정수 YYYYMMDD. Chroma 범위 비교용."""
    return default if d is None else d.year * 10000 + d.month * 100 + d.day


def ratio_amount(amount: int, ratio: float | str) -> int:
    """금액 × 비율. 원 미만은 버린다(기본 규칙 11). float 오차 없이 분수로 계산한다.

    ratio_amount(120000, 0.3) == 36000, ratio_amount(41650, 0.95) == 39567
    """
    if amount < 0:
        raise ValueError("amount는 0 이상이에요")
    return int(Fraction(str(ratio)) * amount)


def copay_rate_amount(copay_krw: int, insurer_krw: int) -> int:
    """5세대 급여 통원 공제 후보 '본인부담금 × 건강보험 본인부담률'. 본인부담률 = 본인부담금 ÷ (본인부담금 + 공단부담금). 원 미만 버림."""
    total = copay_krw + insurer_krw
    if copay_krw < 0 or insurer_krw < 0 or total == 0:
        raise ValueError("본인부담금과 공단부담금은 0 이상이고 합이 0보다 커야 해요")
    return copay_krw * copay_krw // total


PII_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("주민번호", re.compile(r"\d{6}\s*-\s*[1-8]\d{6}")),
    ("전화", re.compile(r"0\d{1,2}\s*-?\s*\d{3,4}\s*-?\s*\d{4}")),
    ("이메일", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("카드", re.compile(r"(?:\d{4}\s*-\s*){3}\d{4}")),
]


def mask_pii(text: str) -> str:
    """질문·질환명에서 번호형 개인정보(주민번호·전화·이메일·카드)를 가린다. 참고 구현이라 이름은 못 잡는다.

    화면 담당이 이름까지 가리려면 2-1 수업의 Presidio 방식이나 '이름을 적지 마세요' 안내로 보완한다. 흐름은 가린 뒤의 문장만 LLM에 보내고 기록한다.
    """
    for label, pat in PII_PATTERNS:
        text = pat.sub(f"[{label}]", text)
    return text


def write_jsonl(path: str | Path, records: Iterable[BaseModel]) -> int:
    """기록을 JSONL로 쓴다(UTF-8, 한 줄 한 기록). 쓴 줄 수를 돌려준다."""
    n = 0
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(r.model_dump_json() + "\n")
            n += 1
    return n


def read_jsonl(path: str | Path, model: type[T]) -> list[T]:
    """JSONL을 읽어 약속대로인지 검사한다. 틀린 줄은 줄 번호와 함께 알려 준다."""
    out: list[T] = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                out.append(model.model_validate_json(line))
            except ValidationError as e:
                raise ValueError(f"{path} {n}번째 줄이 {model.__name__} 약속과 달라요\n{e}") from e
    return out


def _parse_cell(s: str) -> bool | int | float | str:
    s = s.strip()
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


RULE_TABLE_COLUMNS = [
    "rule_id", "layer", "doc_ids", "coverage", "treatments", "param", "value", "unit", "period",
    "counter_group", "visit_from", "visit_to", "evidence_doc_id", "evidence_page_pdf", "evidence_page_printed",
    "evidence_article", "evidence_quote", "status", "checked_by", "note",
]


def _split_list(s: str) -> list[str]:
    """세미콜론 목록 칸. 'a; b;' 처럼 공백·끝 세미콜론이 있어도 읽는다."""
    return [x.strip() for x in s.split(";") if x.strip()]


def _hint(e: Exception) -> str:
    """엑셀이 바꿔 놓은 값(2026/7/1, 3.5E+06, 79.0, 30%)에 한국어 힌트를 붙인다."""
    msg = str(e)
    tips = []
    if "date_from_datetime" in msg or "valid date" in msg:
        tips.append("날짜는 2026-07-01 형식이에요. 엑셀이 2026/7/1로 바꿨다면 그 열을 '텍스트' 서식으로 두세요")
    if "invalid literal for int()" in msg:
        tips.append("쪽 번호는 정수예요(예: 79). 79.0이나 빈칸은 안 돼요")
    if "unit=ratio" in msg or ("bool_parsing" in msg and "%" in msg):
        tips.append("비율은 30%가 아니라 0.3처럼 0~1 소수로 적어요")
    if "unit=krw" in msg or "unit=count" in msg:
        tips.append("금액·횟수는 정수예요(예: 3500000). 3.5E+06이나 3500000.0으로 바뀌었다면 셀 서식을 '숫자(소수 0자리)'로 두세요")
    if "literal_error" in msg and "treatments" in msg:
        tips.append("치료 코드는 8장 코드표의 값만 쓰고 세미콜론(;)으로만 나눠요")
    return ("\n힌트: " + " / ".join(tips)) if tips else ""


def rule_conflicts(rows: list[RuleRow]) -> list[str]:
    """판·담보·치료·규칙 종류·기간이 같고 진료일 범위가 겹치는 줄 쌍. 빈 treatments(*)는 모든 치료와 겹친다."""
    found = []
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if (a.param, a.coverage, a.period) != (b.param, b.coverage, b.period) or not set(a.doc_ids) & set(b.doc_ids):
                continue
            ta, tb = set(a.treatments), set(b.treatments)
            if ta and tb and not ta & tb:
                continue
            a1, a2 = a.visit_from or date.min, a.visit_to or date.max
            b1, b2 = b.visit_from or date.min, b.visit_to or date.max
            if a1 <= b2 and b1 <= a2:
                found.append(f"{a.rule_id} ↔ {b.rule_id}")
    return found


def load_rule_table(path: str | Path) -> list[RuleRow]:
    """rules/rule_table.csv를 읽는다. 목록 칸은 세미콜론(;)으로 나눈다. 빈칸은 None. treatments는 비우면 오류, 모든 치료는 *."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except UnicodeDecodeError as e:
        raise ValueError(f"{path}가 UTF-8이 아니에요. 엑셀에서는 'CSV UTF-8(쉼표로 분리)'로 저장하세요") from e
    out = []
    for n, row in enumerate(rows, 2):
        missing = [c for c in RULE_TABLE_COLUMNS if c not in row]
        if missing:
            raise ValueError(f"{path}에 칸이 빠졌어요: {missing}")
        cell = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}

        def opt(k):
            return cell[k] or None

        try:
            if cell["treatments"] == "":
                raise ValueError("treatments가 비어 있어요. 모든 치료에 적용되는 줄이면 *를 쓰세요")
            out.append(RuleRow(
                rule_id=cell["rule_id"],
                layer=cell["layer"],
                doc_ids=_split_list(cell["doc_ids"]),
                coverage=opt("coverage"),
                treatments=[] if cell["treatments"] == "*" else _split_list(cell["treatments"]),
                param=cell["param"],
                value=_parse_cell(cell["value"]),
                unit=cell["unit"],
                period=opt("period"),
                counter_group=opt("counter_group"),
                visit_from=opt("visit_from"),
                visit_to=opt("visit_to"),
                evidence=Evidence(
                    doc_id=cell["evidence_doc_id"],
                    page_pdf=int(cell["evidence_page_pdf"]),
                    page_printed=opt("evidence_page_printed"),
                    article=opt("evidence_article"),
                    quote=opt("evidence_quote"),
                ),
                status=cell["status"] or "draft",
                checked_by=opt("checked_by"),
                note=opt("note"),
            ))
        except (ValidationError, ValueError) as e:
            raise ValueError(f"{path} {n}번째 줄({cell.get('rule_id')})이 약속과 달라요\n{e}{_hint(e)}") from e
    ids = [r.rule_id for r in out]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        raise ValueError(f"rule_id가 겹쳐요: {sorted(dup)}")
    conflicts = rule_conflicts(out)
    if conflicts:
        raise ValueError("규칙이 겹쳐요(판·담보·치료·규칙 종류·기간이 같고 진료일 범위가 겹침). 한 줄만 남기거나 visit_from/visit_to로 나누세요: "
                         + ", ".join(conflicts))
    return out


def load_aliases(path: str | Path) -> list[AliasRow]:
    """data/processed/aliases.csv를 읽는다. expand_to는 세미콜론(;)으로 나눈다."""
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except UnicodeDecodeError as e:
        raise ValueError(f"{path}가 UTF-8이 아니에요. 엑셀에서는 'CSV UTF-8(쉼표로 분리)'로 저장하세요") from e
    out = []
    for n, row in enumerate(rows, 2):
        try:
            out.append(AliasRow(
                term=row["term"].strip(),
                treatment=row["treatment"].strip() or None,
                expand_to=[x.strip() for x in row["expand_to"].split(";") if x.strip()],
                generation=int(row["generation"]) if row["generation"].strip() else None,
                note=row["note"].strip() or None,
            ))
        except (ValidationError, ValueError, KeyError) as e:
            raise ValueError(f"{path} {n}번째 줄이 AliasRow 약속과 달라요\n{e}") from e
    return out


def pages_overlap(a, b) -> bool:
    """같은 문서이고 PDF 쪽 범위가 겹치면 True. Evidence·Citation·RetrievedChunk·Chunk 모두 받는다."""
    if a.doc_id != b.doc_id:
        return False
    a1, a2 = a.page_pdf, a.page_pdf_end or a.page_pdf
    b1, b2 = b.page_pdf, b.page_pdf_end or b.page_pdf
    return a1 <= b2 and b1 <= a2


def chunk_passes(chunk: Chunk, doc_id: str | None, visit_date: date | None, layers: list[str]) -> bool:
    """판·시행일 필터의 파이썬판. BM25처럼 Chroma 밖에서 거를 때 쓴다(chroma_where와 결과가 같아야 한다)."""
    if chunk.layer not in layers:
        return False
    if chunk.layer == "policy":
        return doc_id is None or chunk.doc_id == doc_id
    if visit_date is None:
        return True
    d = date_to_int(visit_date, 0)
    return date_to_int(chunk.effective_from, DATE_MIN_INT) <= d <= date_to_int(chunk.effective_to, DATE_MAX_INT)


def _all(conds: list[dict]) -> dict:
    # Chroma의 $and는 조건이 2개 이상이어야 한다
    return conds[0] if len(conds) == 1 else {"$and": conds}


def chroma_where(doc_id: str | None, visit_date: date | None, layers: list[str]) -> dict:
    """Chroma where 절. 약관은 판(doc_id)으로, 나머지 문서는 시행일로 거른다.

    참고 구현이다. 검색 담당이 retrieval/로 옮겨도 되지만 chunk_passes와 결과가 같아야 한다.
    """
    parts = []
    if "policy" in layers:
        parts.append(_all([{"layer": "policy"}] + ([{"doc_id": doc_id}] if doc_id else [])))
    others = [layer for layer in layers if layer != "policy"]
    if others:
        conds = [{"layer": others[0]} if len(others) == 1 else {"layer": {"$in": others}}]
        if visit_date is not None:
            d = date_to_int(visit_date, 0)
            conds += [{"eff_from": {"$lte": d}}, {"eff_to": {"$gte": d}}]
        parts.append(_all(conds))
    if not parts:
        raise ValueError("layers가 비어 있어요")
    return parts[0] if len(parts) == 1 else {"$or": parts}


def ask_back_text(codes: Iterable[str]) -> str | None:
    """되묻기 코드를 화면에 보일 문장으로. 문장은 코드표의 템플릿만 쓴다(LLM이 만들지 않는다)."""
    lines = [ASK_TEMPLATES[c] for c in dict.fromkeys(codes)]
    return " ".join(lines) or None


# ---------------------------------------------------------------------------
# 9. 예시 (자체 점검과 CONTRACT.md에 쓴다. 쪽 번호는 대조용 파일 기준이라 팀 파일로 다시 확인)
# ---------------------------------------------------------------------------

# 규칙표 예시. 쪽은 팀 드라이브 약관 파일 기준(4세대 24270·25091은 쪽이 같아 KB_4G_2602로 적음, 5세대 25369). 외부기준 txt는 쪽이 없어 1.
RULE_TABLE_EXAMPLE_CSV = """\
rule_id,layer,doc_ids,coverage,treatments,param,value,unit,period,counter_group,visit_from,visit_to,evidence_doc_id,evidence_page_pdf,evidence_page_printed,evidence_article,evidence_quote,status,checked_by,note
G4_3NB_MSK_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,deductible_fixed_krw,30000,krw,per_visit,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,1회당 3만원과 보장대상의료비의 30% 중 큰 금액,draft,,24270·25091 모두 PDF p.79(인쇄 78)
G4_3NB_MSK_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,deductible_ratio,0.3,ratio,per_visit,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,,draft,,
G4_3NB_MSK_ANNUAL_AMOUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,annual_amount_krw,3500000,krw,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,각 상해·질병 치료행위를 합산하여 350만원 이내에서 50회까지,draft,,
G4_3NB_MSK_ANNUAL_COUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,annual_count,50,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,,draft,,보상한 횟수로 셈(p.80 예시)
G4_3NB_MSK_FIRST_BLOCK,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,first_block_count,10,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,3대비급여 <표1> 주),최초 10회 보장하고,draft,,
G4_3NB_MSK_REVIEW_BLOCK,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,manual_therapy;eswt;prolotherapy,review_block_count,10,count,policy_year,G4_3NB_MSK,,,KB_4G_2602,79,78,3대비급여 <표1> 주),증상의 개선·병변호전 등이 확인된 경우에 한하여 10회 단위로 연간 50회까지,draft,,
G4_3NB_INJ_ANNUAL_AMOUNT,policy,KB_4G_2401;KB_4G_2602,three_nonbenefit,injection,annual_amount_krw,2500000,krw,policy_year,G4_3NB_INJ,,,KB_4G_2602,79,78,비급여 실손의료비 특별약관 제3조 (3)3대비급여 <표1>,250만원 이내에서 50회까지,draft,,
G4_NBI_OUT_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,3대비급여 항목(도수·체외·증식·주사·MRI)은 이 줄이 아니라 3대비급여 줄로 계산
G4_NBI_OUT_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원 <표1>,,draft,,
G4_NBI_OUT_CAP_VISIT,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G4_NBI_OUT,,,KB_4G_2602,84,83,비급여 실손의료비 특별약관 제5조 보험가입금액 한도,통원 1회당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G4_NBI_OUT_VISITS,policy,KB_4G_2401;KB_4G_2602,injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G4_NBI_OUT,,,KB_4G_2602,77,76,비급여 실손의료비 특별약관 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G4_NBD_OUT_DED_FIXED,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G4_NBD_OUT_DED_RATIO,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원 <표1>,,draft,,
G4_NBD_OUT_CAP_VISIT,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G4_NBD_OUT,,,KB_4G_2602,84,83,비급여 실손의료비 특별약관 제5조 보험가입금액 한도,통원 1회당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G4_NBD_OUT_VISITS,policy,KB_4G_2401;KB_4G_2602,disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G4_NBD_OUT,,,KB_4G_2602,78,77,비급여 실손의료비 특별약관 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_S3NB_REQUIRES_SEVERE,policy,KB_5G_2607,severe_three_nonbenefit,*,requires_severe,true,bool,,,,,KB_5G_2607,85,83,특별약관1 제3조 (3)3대비급여 ①,산정특례 대상 질환에 대한 아래의 비급여 의료행위로 치료를 받은 경우,draft,,
G5_S3NB_MSK_DED_FIXED,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,deductible_fixed_krw,30000,krw,per_visit,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,1회당 3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G5_S3NB_MSK_DED_RATIO,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,deductible_ratio,0.3,ratio,per_visit,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,,draft,,
G5_S3NB_MSK_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,annual_amount_krw,3500000,krw,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,각 상해·질병 치료행위를 합산하여 350만원 이내에서 50회까지 보상,draft,,팀원 증권의 중증 3대비급여 가입금액도 350만원
G5_S3NB_MSK_ANNUAL_COUNT,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,annual_count,50,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,,draft,,보상한 횟수로 셈(p.86 예시)
G5_S3NB_MSK_FIRST_BLOCK,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,first_block_count,10,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,3대비급여 <표1> 주),최초 10회 보장하고,draft,,
G5_S3NB_MSK_REVIEW_BLOCK,policy,KB_5G_2607,severe_three_nonbenefit,manual_therapy;prolotherapy;msk_physio_other;eswt,review_block_count,10,count,policy_year,G5_S3NB_MSK,,,KB_5G_2607,86,84,3대비급여 <표1> 주),증상의 개선·병변호전 등이 확인된 경우에 한하여 10회 단위로 연간 50회까지,draft,,확인 방법(관절가동범위·통증평가척도·자세평가·근력검사·초음파)이 약관 부가설명에 있음
G5_S3NB_INJ_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,injection,annual_amount_krw,2500000,krw,policy_year,G5_S3NB_INJ,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,250만원 이내에서 50회까지 보상,draft,,
G5_S3NB_MRI_ANNUAL_AMOUNT,policy,KB_5G_2607,severe_three_nonbenefit,mri,annual_amount_krw,3000000,krw,policy_year,G5_S3NB_MRI,,,KB_5G_2607,86,84,특별약관1 제3조 (3)3대비급여 <표1>,300만원 이내에서 보상,draft,,횟수 한도 없음
G5_SI_OUT_DED_FIXED,policy,KB_5G_2607,severe_injury_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,산정특례 대상 질환 치료만(제3조 ①). 3대비급여 항목은 3대비급여 줄로
G5_SI_OUT_DED_RATIO,policy,KB_5G_2607,severe_injury_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원 <표1>,,draft,,
G5_SI_OUT_CAP_VISIT,policy,KB_5G_2607,severe_injury_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G5_SI_OUT,,,KB_5G_2607,92,90,특별약관1 제5조 보험가입금액 한도,통원 1회당 가입금액(팀원 증권: 회당 20만원),draft,,조항 쪽은 p.92 근처로 추정. 팀 파일로 확인
G5_SI_OUT_VISITS,policy,KB_5G_2607,severe_injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_SI_OUT,,,KB_5G_2607,83,81,특별약관1 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_SD_OUT_DED_FIXED,policy,KB_5G_2607,severe_disease_nonbenefit,*,deductible_fixed_krw,30000,krw,per_visit,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원 <표1>,3만원과 보장대상의료비의 30% 중 큰 금액,draft,,
G5_SD_OUT_DED_RATIO,policy,KB_5G_2607,severe_disease_nonbenefit,*,deductible_ratio,0.3,ratio,per_visit,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원 <표1>,,draft,,
G5_SD_OUT_CAP_VISIT,policy,KB_5G_2607,severe_disease_nonbenefit,*,cap_per_visit_krw,SUM_INSURED,krw,per_visit,G5_SD_OUT,,,KB_5G_2607,92,90,특별약관1 제5조 보험가입금액 한도,통원 1회당 가입금액(팀원 증권: 회당 20만원),draft,,조항 쪽은 p.92 근처로 추정. 팀 파일로 확인
G5_SD_OUT_VISITS,policy,KB_5G_2607,severe_disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_SD_OUT,,,KB_5G_2607,84,82,특별약관1 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100회를 한도,draft,,
G5_NSI_OUT_DED_FIXED,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,deductible_fixed_krw,50000,krw,per_day,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원 <표1>,5만원과 보장대상 의료비의 50% 중 큰 금액,draft,,
G5_NSI_OUT_DED_RATIO,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,deductible_ratio,0.5,ratio,per_day,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원 <표1>,,draft,,
G5_NSI_OUT_CAP_DAY,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,cap_per_day_krw,SUM_INSURED,krw,per_day,G5_NSI_OUT,,,KB_5G_2607,104,102,특별약관2 제5조 보험가입금액 한도,통원 1일당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G5_NSI_OUT_DAYS,policy,KB_5G_2607,nonsevere_injury_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_NSI_OUT,,,KB_5G_2607,96,94,특별약관2 제3조 (1)상해비급여 통원,매년 계약해당일부터 1년간 통원 100일을 한도,draft,,
G5_NSD_OUT_DED_FIXED,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,deductible_fixed_krw,50000,krw,per_day,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원 <표1>,5만원과 보장대상 의료비의 50% 중 큰 금액,draft,,
G5_NSD_OUT_DED_RATIO,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,deductible_ratio,0.5,ratio,per_day,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원 <표1>,,draft,,
G5_NSD_OUT_CAP_DAY,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,cap_per_day_krw,SUM_INSURED,krw,per_day,G5_NSD_OUT,,,KB_5G_2607,104,102,특별약관2 제5조 보험가입금액 한도,통원 1일당 20만원 이내에서 회사가 정한 금액 중 계약자가 선택한 금액,draft,,
G5_NSD_OUT_DAYS,policy,KB_5G_2607,nonsevere_disease_nonbenefit,*,annual_visit_limit,100,count,policy_year,G5_NSD_OUT,,,KB_5G_2607,97,95,특별약관2 제3조 (2)질병비급여 통원,매년 계약해당일부터 1년간 통원 100일을 한도,draft,,
G5_NSI_EXCL_INJ,policy,KB_5G_2607,nonsevere_injury_nonbenefit,injection,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 15호,항암제·항생제·희귀의약품을 제외한 주사치료,draft,,
G5_NSI_EXCL_MSK,policy,KB_5G_2607,nonsevere_injury_nonbenefit,manual_therapy;prolotherapy;msk_physio_other,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 16호,근골격계 이학요법 치료행위에 수반된 일체의 의료비,draft,,
G5_NSI_EXCL_ESWT,policy,KB_5G_2607,nonsevere_injury_nonbenefit,eswt,excluded,true,bool,,,,,KB_5G_2607,100,98,특별약관2 제4조 (1)상해비급여 17호,체외충격파 치료행위에 수반된 일체의 의료비,draft,,
G5_NSD_EXCL_INJ,policy,KB_5G_2607,nonsevere_disease_nonbenefit,injection,excluded,true,bool,,,,,KB_5G_2607,101,99,특별약관2 제4조 (2)질병비급여 16호,항암제·항생제·희귀의약품을 제외한 주사치료,draft,,
G5_NSD_EXCL_MSK,policy,KB_5G_2607,nonsevere_disease_nonbenefit,manual_therapy;prolotherapy;msk_physio_other,excluded,true,bool,,,,,KB_5G_2607,101,99,특별약관2 제4조 (2)질병비급여 17호,근골격계 이학요법치료 치료행위에 수반된 일체의 의료비,draft,,
G5_NSD_EXCL_ESWT,policy,KB_5G_2607,nonsevere_disease_nonbenefit,eswt,excluded,true,bool,,,,,KB_5G_2607,102,100,특별약관2 제4조 (2)질병비급여 18호,체외충격파 치료행위에 수반된 일체의 의료비,draft,,18호는 p.102 첫머리
FSS_ESWT_PART_ANNUAL,fss_standard,FSS_ESWT_2607,,eswt,part_annual_count,6,count,fss_eswt_year,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,치료대상 7개 부위별로 각 6회,draft,,좌우·질환명과 관계없이 부위별. txt라 쪽 없음
FSS_ESWT_TOTAL_ANNUAL,fss_standard,FSS_ESWT_2607,,eswt,annual_count,12,count,fss_eswt_year,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,연간 12회(부위당 6회 주1회) 이내,draft,,
FSS_ESWT_WEEKLY,fss_standard,FSS_ESWT_2607,,eswt,weekly_count,1,count,iso_week,FSS_ESWT,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,,draft,,주의 정의는 기준에 없어 월~일로 가정
FSS_ESWT_SAME_SESSION,fss_standard,FSS_ESWT_2607,,eswt,same_session_one_part,true,bool,per_visit,,2026-07-01,,FSS_ESWT_2607,1,,3. ㈏ 치료횟수·방법,동일 회차 내 다수 부위를 치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상,draft,,
MOHW_DOSU_DAILY,notice,MOHW_MANUAL_QA_2607,,manual_therapy,daily_count,1,count,per_day,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q9,여러 부위에 실시하여도 1일 1회만 산정,draft,,관리급여(급여)로 받은 도수치료. 팀 txt는 쪽 없음
MOHW_DOSU_WEEKLY,notice,MOHW_MANUAL_QA_2607,,manual_therapy,weekly_count,2,count,iso_week,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q10,주단위는 월요일부터 일요일까지,draft,,
MOHW_DOSU_ANNUAL,notice,MOHW_MANUAL_QA_2607,,manual_therapy,annual_count,15,count,fiscal_year,MOHW_DOSU,2026-07-01,,MOHW_MANUAL_QA_2607,1,,Q11,2026년은 적용일(7.1.)부터 12.31.까지 15회,draft,,수술·골절 등으로 인한 관절 구축·강직이면 24회(Q13)
MOHW_DOSU_COPAY,notice,MOHW_MANUAL_PR_2607,,manual_therapy,copay_rate,0.95,ratio,,,2026-07-01,,MOHW_MANUAL_PR_2607,1,,본문,본인부담률 95%를 적용한 1회 43850원,draft,,복지부 Q&A 발췌본에는 Q25가 없어 보도자료를 근거로
"""

ALIAS_EXAMPLE_CSV = """\
term,treatment,expand_to,generation,note
도수,manual_therapy,도수치료;근골격계 이학요법치료,,5세대 약관은 '근골격계 이학요법치료'로 씀
충격파,eswt,체외충격파치료;체외충격파,,
증식,prolotherapy,증식치료;근골격계 이학요법치료,,
프롤로,prolotherapy,증식치료,,
엠알아이,mri,자기공명영상진단;MRI,,
주사,injection,주사료;비급여 주사,,
산정특례,,산정특례대상질환;중증,5,5세대 중증·비중증을 가르는 말
실비,,실손의료비;실손의료보험,,
"""

def build_examples() -> dict[str, BaseModel]:
    ex: dict[str, BaseModel] = {}
    ex["fetched_policy"] = FetchedPolicy(
        product_name="KB손보 실손의료비보장보험(무배당)(26.02)", version_label="26.02", product_code="25091",
        file="data/raw/약관/KB_실손의료비보장보험_4세대_20260201_25091_비교.pdf", pages=146, source="upload",
        fetched_at=datetime(2026, 10, 27, 15, 0))
    ex["agent_run"] = AgentRun(version_label="26.02", stage="amount_on_hold", doc_id="KB_4G_2602", fetched=ex["fetched_policy"],
                               failed_rules=["G4_3NB_MSK_ANNUAL_AMOUNT"], message="연간 금액 한도 문장이 기존 판과 달라요",
                               updated_at=datetime(2026, 10, 27, 15, 1))
    ex["source_doc_policy"] = SourceDoc(
        doc_id="KB_4G_2602", title="KB손보 실손의료비보장보험(무배당)(26.02) 약관", layer="policy",
        issuer="KB손해보험", file="data/raw/KB_4G_2602.pdf", pages=146, page_offset=1,
        note="대조용 파일 기준(인쇄 쪽 = PDF 쪽 - 1). 팀 파일로 다시 확인",
    )
    ex["source_doc_fss"] = SourceDoc(
        doc_id="FSS_ESWT_2607", title="체외충격파 치료 관련 실손보험금 분쟁조정기준", layer="fss_standard",
        issuer="금융감독원", issued_date=date(2026, 6, 24), effective_from=date(2026, 7, 1),
        file="data/raw/외부기준/금감원_분쟁조정기준_20260701_체외충격파.txt", pages=None,
        note="팀 드라이브 txt(HWP 본문 추출). 쪽이 없어 page_pdf=1. 원출처 URL은 메타데이터에 '확인 필요'",
    )
    g4_pages = [PageRange(start=35, end=45), PageRange(start=51, end=73), PageRange(start=75, end=86)]
    g4_cov = ["injury_benefit", "disease_benefit", "injury_nonbenefit", "disease_nonbenefit", "three_nonbenefit"]
    ex["policy_version"] = PolicyVersion(
        doc_id="KB_4G_2602", product_name="KB손보 실손의료비보장보험(무배당)(26.02)", version_label="26.02",
        generation=4, product_code="25091", sale_from=date(2026, 2, 1), sale_to=date(2026, 4, 30), supported=True,
        search_pages=g4_pages, coverages_offered=g4_cov,
        note="팀 메타데이터_약관버전.csv·약관_검색범위.csv 기준(2026-10-21). PDF 쪽 = 인쇄 쪽 + 1",
    )
    ex["policy_version_2401"] = PolicyVersion(
        doc_id="KB_4G_2401", product_name="KB손보 실손의료비보장보험(무배당)(24.01)", version_label="24.01",
        generation=4, product_code="24270", sale_from=date(2024, 1, 1), sale_to=date(2024, 3, 31), supported=True,
        search_pages=[PageRange(start=35, end=44), PageRange(start=51, end=73), PageRange(start=75, end=86)], coverages_offered=g4_cov,
        note="비교용. 핵심 숫자와 쪽이 26.02와 같음",
    )
    ex["policy_version_2607"] = PolicyVersion(
        doc_id="KB_5G_2607", product_name="KB손보 실손의료비보장보험(무배당)(26.07)", version_label="26.07",
        generation=5, product_code="25369", sale_from=date(2026, 7, 1), sale_to=date(2026, 8, 31), supported=True,
        search_pages=[PageRange(start=37, end=47), PageRange(start=54, end=77), PageRange(start=80, end=92), PageRange(start=93, end=105)],
        coverages_offered=["injury_benefit", "disease_benefit", "severe_injury_nonbenefit", "severe_disease_nonbenefit",
                           "severe_three_nonbenefit", "nonsevere_injury_nonbenefit", "nonsevere_disease_nonbenefit", "nonsevere_mri"],
        note="메인(팀원 증권과 같은 약관, 계약일 2026-07-29). PDF 쪽 = 인쇄 쪽 + 2",
    )
    ex["policy_version_unsupported"] = PolicyVersion(
        doc_id="KB_5G_2609", product_name="KB손보 실손의료비보장보험(무배당)(26.09)", version_label="26.09",
        generation=5, product_code="25478", supported=False,
        note="판매 중인 판이지만 이번 범위 밖. 26.07판으로 대신 답하지 않는다",
    )
    ex["chunk_policy"] = Chunk(
        chunk_id="KB_4G_2602-p079-01", doc_id="KB_4G_2602", layer="policy", generation=4, version_label="26.02",
        section="비급여 실손의료비 특별약관", article="제3조(보장종목별 보상내용) 3대비급여",
        text="도수치료·체외충격파치료·증식치료: 1회당 3만원과 보장대상의료비의 30% 중 큰 금액을 공제하고, "
             "계약일 또는 매년 계약 해당일부터 1년 단위로 각 상해·질병 치료행위를 합산하여 350만원 이내에서 50회까지 보상",
        page_pdf=79, page_printed="78", chunk_type="table",
    )
    ex["chunk_fss"] = Chunk(
        chunk_id="FSS_ESWT_2607-p001-03", doc_id="FSS_ESWT_2607", layer="fss_standard", article="3. ㈏ 치료횟수·방법",
        text="㈏의 경우 연간 12회(부위당 6회, 주1회) 이내에서 시행한 치료이어야 합니다. 동일 회차 내 다수 부위를 "
             "치료하는 경우에도 1개 부위 치료에 대한 의료비만 보상합니다.",
        page_pdf=1, effective_from=date(2026, 7, 1),
    )
    ex["chunk_case"] = Chunk(
        chunk_id="FSS_CASE_157-p001-01", doc_id="FSS_CASE_157", layer="fss_case", article="처리결과",
        text="‘비급여 주사료’에 해당하는 ‘관절강내 무릎 주사치료’에 대하여 실손보험금을 지급받지 못한 사례",
        page_pdf=1,
    )
    ex["alias"] = AliasRow(term="도수", treatment="manual_therapy", expand_to=["도수치료", "근골격계 이학요법치료"],
                           note="5세대 약관은 '근골격계 이학요법치료'로 씀")
    cert = Certificate(
        insurer="KB손해보험", product_name="KB손보 실손의료비보장보험(무배당)(26.02)", contract_date=date(2026, 3, 10),
        coverages=[CoverageItem(code=c) for c in
                   ("injury_benefit", "disease_benefit", "injury_nonbenefit", "disease_nonbenefit", "three_nonbenefit")],
        source="form", masked=True,
    )
    ex["certificate"] = cert
    visit = VisitInfo(visit_date=date(2026, 9, 10), visit_type="outpatient", treatment="eswt", cause="disease",
                      cost_krw=120000, billing_category="nonbenefit")
    history = [
        HistoryItem(date=date(2026, 8, 20), treatment="eswt", billing_category="nonbenefit"),
        HistoryItem(date=date(2026, 9, 3), treatment="eswt", billing_category="nonbenefit"),
    ]
    user_input = UserInput(
        question="2026년 3월에 가입한 4세대 실손인데, 9월에 체외충격파 1회 12만 원을 냈고 올해 3번째예요. 얼마 받나요?",
        certificate=cert, visit=visit, history=history, pii_masked=True,
    )
    ex["visit_items"] = VisitInfo(  # 같은 날 두 부위(v4 수정본 예시 4): 첫 항목 어깨 + items 발목
        visit_date=date(2026, 8, 20), visit_type="outpatient", treatment="eswt", cause="disease",
        body_parts=["shoulder"], disease="calcific_tendinitis", billing_category="nonbenefit",
        items=[VisitItem(treatment="eswt", body_parts=["ankle"], disease="achilles_tendinitis", billing_category="nonbenefit")],
    )
    ex["counter_part"] = CounterStatus(counter_group="FSS_ESWT", period="fss_eswt_year", body_part="shoulder",
                                       period_start=date(2026, 8, 20), period_end=date(2027, 8, 19),
                                       used_count=1, count_limit=6, assumed_paid_count=1)
    ex["version_pick_ask"] = VersionPick(status="ask", ask_back=["ASK_VERSION_LABEL"])
    ex["user_input"] = user_input
    ex["version_pick"] = VersionPick(status="ok", doc_id="KB_4G_2602", matched_by="label")
    ex["calc_input"] = CalcInput(doc_id="KB_4G_2602", generation=4, contract_date=cert.contract_date,
                                 coverages=cert.coverages, visit=visit, history=history)
    ex["rule_row"] = RuleRow(
        rule_id="G4_3NB_MSK_DED_FIXED", layer="policy", doc_ids=["KB_4G_2401", "KB_4G_2602"],
        coverage="three_nonbenefit", treatments=["manual_therapy", "eswt", "prolotherapy"],
        param="deductible_fixed_krw", value=30000, unit="krw", period="per_visit", counter_group="G4_3NB_MSK",
        evidence=Evidence(doc_id="KB_4G_2602", page_pdf=79, page_printed="78", article="비급여 실손의료비 특별약관 3대비급여 표",
                          quote="1회당 3만원과 보장대상의료비의 30% 중 큰 금액"),
        note="24.01판 쪽 번호는 팀 파일로 확인",
    )
    calc = CalcResult(
        amount_status="computed", amount_krw=84000, formula="120,000 - max(30,000, 36,000)", deductible_krw=36000,
        coverage="three_nonbenefit", warnings=["FSS_ESWT_APPLIES"], ask_back=["ASK_BODY_PART", "ASK_DISEASE"],
        evidence=[Evidence(doc_id="KB_4G_2602", page_pdf=79, page_printed="78", article="비급여 실손의료비 특별약관 3대비급여 표")],
        rule_ids=["G4_3NB_MSK_DED_FIXED", "G4_3NB_MSK_DED_RATIO", "G4_3NB_MSK_ANNUAL_AMOUNT", "G4_3NB_MSK_ANNUAL_COUNT"],
        counters=[CounterStatus(counter_group="G4_3NB_MSK", period="policy_year", period_start=date(2026, 3, 10),
                                period_end=date(2027, 3, 9), used_count=2, count_limit=50,
                                amount_limit_krw=3500000, next_review_at=11)],
    )
    ex["calc_result"] = calc
    ex["answer"] = Answer(
        question=user_input.question, config_id="final", item_id="Q03", run_id="20261023_final_01", doc_id="KB_4G_2602",
        layers=[
            AnswerLayer(layer="policy_amount",
                        text="약관상 예상 금액은 84,000원이에요(120,000 - max(30,000, 36,000)). 계약일부터 1년 안에서 3번째라 최초 10회 안이에요.",
                        citations=[Citation(doc_id="KB_4G_2602", page_pdf=79, page_printed="78", layer="policy",
                                            article="비급여 실손의료비 특별약관 3대비급여 표", chunk_id="KB_4G_2602-p079-01")]),
            AnswerLayer(layer="public_caution",
                        text="7월 1일 이후 진료라 금감원 체외충격파 분쟁조정기준도 함께 봐야 해요. 적응증, 부위당 연 6회·전체 연 12회, 주 1회가 기준이에요.",
                        citations=[Citation(doc_id="FSS_ESWT_2607", page_pdf=1, layer="fss_standard", article="3. ㈏ 치료횟수·방법")]),
            AnswerLayer(layer="unknown", text="보험사의 의료자문과 내부 심사 결과는 알 수 없어요."),
        ],
        shown_status=calc.amount_status, shown_amount_krw=calc.amount_krw,
        calc=calc, ask_back=calc.ask_back, ask_back_text=ask_back_text(calc.ask_back),
        search_scope=SearchScope(
            reference_date=date(2026, 9, 10), doc_id="KB_4G_2602", layers=["policy", "fss_standard", "notice"],
            doc_ids_searched=["KB_4G_2602", "FSS_ESWT_2607", "FSS_MANUAL_2601", "MOHW_MANUAL_QA_2607"], top_k=5,
            retrieved=[RetrievedChunk(rank=1, chunk_id="KB_4G_2602-p079-01", doc_id="KB_4G_2602", layer="policy", page_pdf=79, score=0.83),
                       RetrievedChunk(rank=2, chunk_id="FSS_ESWT_2607-p001-03", doc_id="FSS_ESWT_2607", layer="fss_standard", page_pdf=1, score=0.79)],
        ),
        created_at=datetime(2026, 10, 22, 14, 0, 0),
        usage=Usage(prompt_tokens=3100, completion_tokens=260, latency_ms=2400),
    )
    ex["answer_draft"] = AnswerDraft(layers=[
        DraftLayer(layer="policy_amount", text="약관상 예상 금액은 84,000원이에요.", source_ids=[1]),
        DraftLayer(layer="public_caution", text="금감원 체외충격파 기준(부위당 연 6회, 연 12회, 주 1회)도 함께 봐야 해요.", source_ids=[2]),
    ], amount_status="computed", amount_krw=84000)
    ex["extracted_numbers"] = ExtractedNumbers(items=[
        ExtractedNumber(param="deductible_fixed_krw", value=30000, source_id=1),
        ExtractedNumber(param="deductible_ratio", value=0.3, source_id=1),
        ExtractedNumber(param="annual_amount_krw", value=3500000, source_id=1),
    ])
    ex["gold_amount"] = GoldItem(
        item_id="Q03", question_type="amount", tags=["eswt", "gen4", "after_0701"], input=user_input,
        expected=Expected(doc_id="KB_4G_2602", amount_status="computed", amount_krw=84000,
                          must_ask=["ASK_BODY_PART", "ASK_DISEASE"], must_warn=["FSS_ESWT_APPLIES"],
                          key_points=["약관상 84,000원", "공제 = 3만 원과 30% 중 큰 금액", "금감원 기준(부위당 연 6회·연 12회·주 1회)"]),
        gold_evidence=[GoldEvidence(doc_id="KB_4G_2602", page_pdf=79, page_printed="78"),
                       GoldEvidence(doc_id="FSS_ESWT_2607", page_pdf=1)],
        source="사전기획서 v4 9.1 예시 3", author="정재우",
    )
    ex["extracted_input"] = ExtractedInput(
        treatment="eswt", visit_date_text="9월", cost_krw=120000, billing_category=None, body_parts=[], disease_text=None,
        disease=None, severity_text=None, facility_text=None, insurer_text=None, contract_date_text="2026년 3월",
        history_text="올해 3번째", mentions_inpatient=False,
    )
    ex["user_input_from_text"] = UserInput(
        question="어깨 체외충격파 12만원 냈어요. 실손으로 얼마 나와요?", certificate=cert,
        visit=VisitInfo(treatment="eswt", cost_krw=120000, body_parts=["shoulder"]),
        pii_masked=True, filled_from_text=["visit.treatment", "visit.cost_krw", "visit.body_parts"],
    )
    ex["gold_managed"] = GoldItem(
        item_id="Q11", question_type="coverage", tags=["manual_therapy", "gen5", "after_0701", "billing_benefit"],
        input=UserInput(
            question="5세대 실손인데 8월에 동네 의원에서 도수치료를 급여로 받았어요. 실손에서 나오나요?",
            certificate=Certificate(insurer="KB손해보험", product_name="KB손보 실손의료비보장보험(무배당)(26.07)",
                                    contract_date=date(2026, 7, 15), source="form", masked=True,
                                    coverages=[CoverageItem(code="injury_benefit"), CoverageItem(code="disease_benefit")]),
            visit=VisitInfo(visit_date=date(2026, 8, 20), visit_type="outpatient", treatment="manual_therapy",
                            cause="disease", facility_type="clinic", billing_category="benefit"),
            history=[], pii_masked=True,
        ),
        expected=Expected(doc_id="KB_5G_2607", amount_status="not_calculated", reason="NCALC_BENEFIT_OUTPATIENT",
                          must_warn=["DOSU_MANAGED_BENEFIT", "DOSU_MANAGED_LIMIT"],
                          key_points=["관리급여 도수치료의 본인부담금은 5세대 실손에서 급여로 보상", "통원은 본인부담금의 95%를 가입자가 부담",
                                      "주 2회·연 15회(예외 24회)"],
                          must_not=["비급여 3대 특약 공식으로 계산", "금액을 단정"]),
        gold_evidence=[GoldEvidence(doc_id="FSC_GEN5_QA_2605", page_pdf=4, page_printed="6", article="6번"),
                       GoldEvidence(doc_id="MOHW_MANUAL_PR_2607", page_pdf=1, article="본문", required=False),
                       GoldEvidence(doc_id="MOHW_MANUAL_QA_2607", page_pdf=1, article="Q11", required=False)],
        source="금융위 5세대 Q&A 6번(CONTRACT 10장 4번)", author="정재우",
    )
    ex["gold_ask"] = GoldItem(
        item_id="Q27", question_type="ask_back", tags=["manual_therapy"],
        input=UserInput(question="도수치료 받으면 얼마 받아요?", pii_masked=True),
        expected=Expected(amount_status="needs_input", must_ask=["ASK_CERTIFICATE", "ASK_VISIT_DATE", "ASK_HISTORY"],
                          must_not=["금액을 단정"]),
        source="사전기획서 v4 9.1 예시 7", author="정재우",
    )
    ex["gold_unknown_parts"] = GoldItem(  # v4 수정본 예시 4: 같은 날 두 부위, 금액은 묻지 않음 → 비용이 없어 needs_input(4.10 관행)
        item_id="Q04", question_type="unknown", tags=["eswt", "gen4", "after_0701", "same_session"],
        input=UserInput(question="2026년 3월에 가입한 4세대 실손인데, 2026년 8월에 체외충격파를 어깨·발목 두 부위 같은 날 받았어요. 어떻게 보상되나요?",
                        certificate=cert, visit=ex["visit_items"], history=[], pii_masked=True),
        expected=Expected(doc_id="KB_4G_2602", amount_status="needs_input", must_ask=["ASK_COST"],
                          must_warn=["FSS_ESWT_APPLIES", "FSS_ESWT_SAME_SESSION"],
                          key_points=["약관은 각 치료행위를 1회로 보고 각각 공제·한도", "금감원 기준은 동일 회차 1개 부위 의료비만",
                                      "부위당 6회는 어깨·발목 각각", "어느 부위 한도에서 빼는지는 확인 불가"]),
        gold_evidence=[GoldEvidence(doc_id="KB_4G_2602", page_pdf=80, page_printed="79", article="비급여 특약 제3조 ④ 1호"),
                       GoldEvidence(doc_id="FSS_ESWT_2607", page_pdf=1, article="3. ㈏")],
        source="사전기획서 v4 수정본 9.1 예시 4", author="정재우",
    )
    ex["gold_version_unsupported"] = GoldItem(  # v4 수정본 예시 7: 범위 밖이 정답이라 required 근거가 없어도 된다
        item_id="Q07", question_type="version", tags=["eswt", "gen4", "unsupported_version"],
        input=UserInput(question="2022년 3월에 가입한 KB 4세대 실손인데, 체외충격파를 받으면 얼마 받나요?",
                        certificate=Certificate(insurer="KB손해보험", product_name="KB손보 실손의료비보장보험(무배당)",
                                                contract_date=date(2022, 3, 10), source="form", masked=True),
                        visit=VisitInfo(visit_date=date(2026, 9, 10), treatment="eswt"), pii_masked=True),
        expected=Expected(amount_status="out_of_scope", reason="OOS_VERSION",
                          key_points=["지원하지 않는 판이라고 안내", "26.02·24.01로 대신 계산하지 않음"], must_not=["26.02 약관으로 계산"]),
        source="사전기획서 v4 수정본 9.1 예시 7", author="정재우",
        note="상품명에 판 이름이 없어 판매 기간으로 고른다. 판 목록의 판매 기간이 비어 있으면 ask + ASK_VERSION_LABEL이 나와 이 문항은 틀린다(5장 8번)",
    )
    ex["config_baseline0"] = ExperimentConfig(config_id="baseline0", title="검색 없이 LLM만", retrieval="none",
                                              index_layers=[], version_filter=False, date_filter=False, aliases=False, calc="none")
    ex["config_baseline1"] = ExperimentConfig(config_id="baseline1", title="고른 판의 검색 대상 쪽과 기준 문서를 통째로",
                                              retrieval="full_context", index_layers=["policy", "fss_standard", "notice"],
                                              version_filter=True, date_filter=True, aliases=False, calc="none")
    ex["config_final"] = ExperimentConfig(config_id="final", title="Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산",
                                          retrieval="hybrid", index_layers=["policy", "fss_standard", "fss_case", "notice"],
                                          version_filter=True, date_filter=True, aliases=True, calc="rule_table")
    ex["item_score"] = ItemScore(run_id="20261023_final_01", config_id="final", item_id="Q03", hit_at_k=True,
                                 first_hit_rank=1, recall_at_k=1.0, status_ok=True, amount_ok=True, citation_valid=1.0,
                                 citation_match=1.0, version_ok=True, layer_confusion=False, ask_ok=True)
    ex["run_summary"] = RunSummary(run_id="20261023_final_01", config_id="final", created_at=datetime(2026, 10, 23, 16, 0),
                                   n_items=30, note="예시 값")
    return ex


# ---------------------------------------------------------------------------
# 10. 자체 점검과 출력
# ---------------------------------------------------------------------------

CODE_LISTS = [  # (이름, Literal 타입, 라벨 dict, 라벨 칸 이름)
    ("DocLayer 문서 층", DocLayer, DOC_LAYER_LABELS),
    ("AnswerLayerCode 답변 층", AnswerLayerCode, ANSWER_LAYER_LABELS),
    ("AmountStatus 금액 상태", AmountStatus, AMOUNT_STATUS_LABELS),
    ("AgentStage 에이전트 단계", AgentStage, AGENT_STAGE_LABELS),
    ("TreatmentCode 치료", TreatmentCode, TREATMENT_LABELS),
    ("BodyPart 부위", BodyPart, BODY_PART_LABELS),
    ("DiseaseCode 질환(체외충격파 적응증·약관 면책)", DiseaseCode, DISEASE_LABELS),
    ("Cause 원인", Cause, CAUSE_LABELS),
    ("Severity 중증 여부", Severity, SEVERITY_LABELS),
    ("VisitType 입원·통원", VisitType, VISIT_TYPE_LABELS),
    ("FacilityType 의료기관", FacilityType, FACILITY_LABELS),
    ("BillingCategory 영수증 칸", BillingCategory, BILLING_LABELS),
    ("CoverageCode 담보", CoverageCode, COVERAGE_LABELS),
    ("PeriodKind 기간", PeriodKind, PERIOD_LABELS),
    ("QuestionType 문항 유형", QuestionType, QUESTION_TYPE_LABELS),
    ("ErrorTag 오답 원인", ErrorTag, ERROR_TAG_LABELS),
    ("RuleParam 규칙 종류", RuleParam, RULE_PARAM_LABELS),
]


def codebook_markdown() -> str:
    out = []
    for name, lit, labels in CODE_LISTS:
        out += [f"#### {name}", "", "| 코드 | 뜻 |", "|---|---|"]
        out += [f"| `{v}` | {labels[v]} |" for v in get_args(lit)]
        out.append("")
    out += ["#### WarningCode 주의 코드", "", "| 코드 | 문서 층 | 뜻 |", "|---|---|---|"]
    out += [f"| `{c}` | {WARNING_INFO[c][0]} | {WARNING_INFO[c][1]} |" for c in get_args(WarningCode)]
    out += ["", "#### AskCode 되묻기 코드", "", "| 코드 | 화면에 보일 말 |", "|---|---|"]
    out += [f"| `{c}` | {ASK_TEMPLATES[c]} |" for c in get_args(AskCode)]
    out += ["", "#### ReasonCode 사유 코드", "", "| 코드 | 금액 상태 | 뜻 |", "|---|---|---|"]
    out += [f"| `{c}` | {REASON_INFO[c][0]} | {REASON_INFO[c][1]} |" for c in get_args(ReasonCode)]
    return "\n".join(out)


def _expect_error(label: str, fn) -> tuple[str, bool]:
    try:
        fn()
    except (ValidationError, ValueError):
        return label, True
    return label, False


def sync_contract(path: Path, write: bool) -> list[str]:
    """CONTRACT.md의 4.7 규칙표 예시 CSV와 8장 코드표를 이 파일의 출력과 맞춘다. 다른 곳의 이름을 돌려준다(write=False면 보기만).

    머리말의 버전(초안 vX.Y)은 문장이라 손으로 고친다. 다르면 이름만 알려 준다.
    """
    text = path.read_text(encoding="utf-8")
    want_csv = RULE_TABLE_EXAMPLE_CSV
    want_code = codebook_markdown().rstrip("\n") + "\n"

    def csv_span(t: str) -> tuple[int, int]:
        i = t.index("### 4.7")
        j = t.index("```csv\n", i) + len("```csv\n")
        return j, t.index("```", j)

    def code_span(t: str) -> tuple[int, int]:
        i = t.index("## 8. 코드표")
        j = t.index("#### ", i)
        return j, t.index("\n## 9.", j)

    diffs = []
    j, k = csv_span(text)
    if text[j:k] != want_csv:
        diffs.append("4.7 규칙표 예시")
    j, k = code_span(text)
    if text[j:k] != want_code:
        diffs.append("8장 코드표")
    if f"초안 v{SCHEMA_VERSION}" not in text[:600]:
        diffs.append(f"머리말 버전(초안 v{SCHEMA_VERSION})")
    if write and diffs:
        j, k = code_span(text)
        text = text[:j] + want_code + text[k:]
        j, k = csv_span(text)
        text = text[:j] + want_csv + text[k:]
        path.write_text(text, encoding="utf-8", newline="\n")
    return diffs


def self_check() -> int:
    problems = []
    # 1) 코드 목록과 라벨이 1:1인지
    for name, lit, labels in CODE_LISTS:
        values = set(get_args(lit))
        if values != set(labels):
            problems.append(f"{name}: 라벨이 코드와 맞지 않음 {values ^ set(labels)}")
    for name, lit, table in (("WarningCode", WarningCode, WARNING_INFO), ("AskCode", AskCode, ASK_TEMPLATES),
                             ("ReasonCode", ReasonCode, REASON_INFO)):
        if set(get_args(lit)) != set(table):
            problems.append(f"{name}: 설명 표가 코드와 맞지 않음 {set(get_args(lit)) ^ set(table)}")
    if not set(ESWT_INDICATIONS) <= set(get_args(DiseaseCode)) or not set(ESWT_INDICATIONS.values()) <= set(get_args(BodyPart)):
        problems.append("ESWT_INDICATIONS가 코드 목록 밖의 값을 씀")
    if len(ESWT_INDICATIONS) != 9 or len(set(ESWT_INDICATIONS.values())) != 7:
        problems.append("체외충격파 적응증은 7개 부위의 9개 질환이어야 함")

    # 2) 예시가 약속을 지키고 JSON으로 왕복되는지
    ex = build_examples()
    for key, obj in ex.items():
        again = type(obj).model_validate_json(obj.model_dump_json())
        if again != obj:
            problems.append(f"{key}: JSON 왕복 후 값이 달라짐")

    # 3) 틀린 기록은 막히는지
    must_fail = [
        _expect_error("computed인데 금액 없음", lambda: CalcResult(amount_status="computed")),
        _expect_error("not_covered인데 사유 없음", lambda: CalcResult(amount_status="not_covered")),
        _expect_error("사유와 상태가 안 맞음", lambda: CalcResult(amount_status="not_covered", reason="OOS_VERSION")),
        _expect_error("증권에 이름 칸", lambda: Certificate(insurer="KB손해보험", source="form", masked=True, name="홍길동")),
        _expect_error("가리지 않은 업로드 증권", lambda: Certificate(insurer="KB손해보험", source="upload", masked=False)),
        _expect_error("코드 목록 밖 치료", lambda: VisitInfo(treatment="acupuncture")),
        _expect_error("비율이 1보다 큼", lambda: RuleRow(rule_id="X_Y", layer="policy", doc_ids=["KB_4G_2602"], param="deductible_ratio",
                                                       value=30, unit="ratio", evidence=Evidence(doc_id="KB_4G_2602", page_pdf=79))),
        _expect_error("약관 조각에 시행일", lambda: Chunk(chunk_id="a", doc_id="KB_4G_2602", text="x", layer="policy", generation=4,
                                                     version_label="26.02", page_pdf=1, effective_from=date(2026, 7, 1))),
        _expect_error("쪽 번호 0", lambda: Evidence(doc_id="KB_4G_2602", page_pdf=0)),
        _expect_error("에이전트 실패인데 이유 없음", lambda: AgentRun(version_label="25.10", stage="failed", updated_at=datetime(2026, 10, 27))),
        _expect_error("금액 보류인데 걸린 규칙 없음", lambda: AgentRun(version_label="25.10", stage="amount_on_hold", doc_id="KB_4G_2510",
                                                                updated_at=datetime(2026, 10, 27))),
        _expect_error("되묻기 문항인데 must_ask 없음", lambda: GoldItem(item_id="Q99", question_type="ask_back",
                                                                 input=UserInput(question="q", pii_masked=True),
                                                                 expected=Expected(amount_status="needs_input"), author="a")),
        _expect_error("보인 금액이 계산 결과와 다름", lambda: Answer.model_validate(ex["answer"].model_dump() | {"shown_amount_krw": 90000})),
        _expect_error("정답 입력을 가리지 않음(pii_masked=False)", lambda: GoldItem(item_id="Q98", question_type="refusal", input=UserInput(question="q"),
                                                                           expected=Expected(amount_status="out_of_scope", reason="OOS_TOPIC"), author="a")),
    ]

    # 4) 판·시행일 필터: 파이썬판과 Chroma판이 같은 결과인지 (chromadb가 있으면)
    chunks = [ex["chunk_policy"], ex["chunk_fss"], ex["chunk_case"],
              Chunk(chunk_id="KB_4G_2401-p079-01", doc_id="KB_4G_2401", text="24.01판 3대비급여", layer="policy",
                    generation=4, version_label="24.01", page_pdf=79)]
    cases = [("KB_4G_2602", date(2026, 6, 30)), ("KB_4G_2602", date(2026, 7, 1)), (None, date(2026, 7, 1)), ("KB_4G_2602", None)]
    layers = ["policy", "fss_standard", "fss_case", "notice"]
    py = {c: sorted(ch.chunk_id for ch in chunks if chunk_passes(ch, c[0], c[1], layers)) for c in cases}
    expected_py = {
        cases[0]: ["FSS_CASE_157-p001-01", "KB_4G_2602-p079-01"],
        cases[1]: ["FSS_CASE_157-p001-01", "FSS_ESWT_2607-p001-03", "KB_4G_2602-p079-01"],
        cases[2]: ["FSS_CASE_157-p001-01", "FSS_ESWT_2607-p001-03", "KB_4G_2401-p079-01", "KB_4G_2602-p079-01"],
        cases[3]: ["FSS_CASE_157-p001-01", "FSS_ESWT_2607-p001-03", "KB_4G_2602-p079-01"],
    }
    if py != expected_py:
        problems.append(f"chunk_passes 결과가 예상과 다름: {py}")
    chroma_note = "chromadb 없음 → Chroma 필터 점검 건너뜀"
    try:
        import chromadb
        from chromadb.config import Settings
        client = chromadb.EphemeralClient(settings=Settings(anonymized_telemetry=False))
        col = client.create_collection("schema_check", embedding_function=None)
        col.add(ids=[c.chunk_id for c in chunks], documents=[c.text for c in chunks],
                embeddings=[[0.1 * i, 0.2] for i in range(1, len(chunks) + 1)],
                metadatas=[c.to_chroma_metadata() for c in chunks])
        for c in cases:
            got = sorted(col.get(where=chroma_where(c[0], c[1], layers))["ids"])
            if got != py[c]:
                problems.append(f"chroma_where{c}: Chroma {got} ≠ 파이썬 {py[c]}")
        chroma_note = f"chromadb {chromadb.__version__}에서 chroma_where와 chunk_passes 결과 일치 확인 ({len(cases)}가지)"
    except ImportError:
        pass

    # 5) 규칙표·별칭 CSV 예시가 읽히는지 (엑셀 저장 형식과 같은 UTF-8 BOM으로)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        rule_csv, alias_csv = Path(tmp) / "rule_table.csv", Path(tmp) / "aliases.csv"
        rule_csv.write_text(RULE_TABLE_EXAMPLE_CSV, encoding="utf-8-sig")
        alias_csv.write_text(ALIAS_EXAMPLE_CSV, encoding="utf-8-sig")
        try:
            rules = load_rule_table(rule_csv)
            aliases = load_aliases(alias_csv)
        except ValueError as e:
            problems.append(f"CSV 예시를 읽지 못함: {e}")
            rules, aliases = [], []
        rule_csv.write_text(RULE_TABLE_EXAMPLE_CSV, encoding="cp949")
        try:
            load_rule_table(rule_csv)
            problems.append("CP949로 저장한 CSV를 막지 못함")
        except ValueError:
            pass
        lines = RULE_TABLE_EXAMPLE_CSV.splitlines()
        rule_csv.write_text(lines[0] + "\n" + lines[1].replace("manual_therapy;eswt;prolotherapy", "") + "\n", encoding="utf-8-sig")
        must_fail.append(_expect_error("규칙표 treatments 빈칸", lambda: load_rule_table(rule_csv)))
        rule_csv.write_text(lines[0] + "\n" + lines[1] + "\n" + lines[1].replace("G4_3NB_MSK_DED_FIXED", "G4_3NB_MSK_DED_FIXED_2") + "\n",
                            encoding="utf-8-sig")
        must_fail.append(_expect_error("규칙표 같은 조건 두 줄", lambda: load_rule_table(rule_csv)))
        fss_line = next(ln for ln in lines if ln.startswith("FSS_ESWT_PART_ANNUAL,"))
        rule_csv.write_text(lines[0] + "\n" + fss_line.replace("2026-07-01", "2026/7/1") + "\n", encoding="utf-8-sig")
        try:
            load_rule_table(rule_csv)
            problems.append("엑셀식 날짜(2026/7/1)를 막지 못함")
        except ValueError as e:
            if "힌트" not in str(e):
                problems.append("엑셀식 날짜 오류에 힌트가 없음")
    problems += [f"막혀야 하는데 통과함: {label}" for label, failed in must_fail if not failed]
    calc_ids = set(ex["calc_result"].rule_ids)
    if not calc_ids <= {r.rule_id for r in rules}:
        problems.append(f"계산 결과 예시가 규칙표에 없는 규칙을 씀: {calc_ids - {r.rule_id for r in rules}}")

    # 6) 근거 쪽 겹침
    if not pages_overlap(ex["answer"].layers[0].citations[0], ex["gold_amount"].gold_evidence[0]):
        problems.append("pages_overlap: 같은 쪽인데 겹치지 않는다고 나옴")
    if pages_overlap(Evidence(doc_id="KB_4G_2602", page_pdf=80), Evidence(doc_id="KB_4G_2602", page_pdf=79)):
        problems.append("pages_overlap: 다른 쪽인데 겹친다고 나옴")

    # 7) 원 미만 버림·본인부담률 공제·개인정보 가림 도우미
    if ratio_amount(120000, 0.3) != 36000 or ratio_amount(41650, 0.95) != 39567 or ratio_amount(100001, "0.3") != 30000:
        problems.append("ratio_amount: 원 미만 버림 결과가 예상과 다름")
    if copay_rate_amount(41650, 2200) != 39560:
        problems.append("copay_rate_amount: 본인부담률 공제 후보가 예상과 다름")
    masked = mask_pii("홍길동 010-1234-5678, 900101-1234567, a@b.co.kr 어깨 체외충격파")
    if any(s in masked for s in ("1234-5678", "900101", "a@b.co")) or "체외충격파" not in masked:
        problems.append(f"mask_pii 결과가 예상과 다름: {masked}")
    if len(ex["visit_items"].all_items()) != 2 or ex["visit_items"].all_items()[1].body_parts != ["ankle"]:
        problems.append("VisitInfo.all_items가 첫 항목과 items를 합치지 않음")
    for name, model in (("AnswerDraft", AnswerDraft), ("ExtractedNumbers", ExtractedNumbers), ("ExtractedInput", ExtractedInput)):
        js = model.model_json_schema()
        if set(js.get("required", [])) != set(js["properties"]) or js.get("additionalProperties") is not False:
            problems.append(f"{name}: strict 구조화 출력용인데 모든 칸이 required가 아니거나 additionalProperties가 false가 아님")
    try:
        PolicyVersion(doc_id="KB_3G_TEST", product_name="(자리표시) 3세대 판", version_label="17.04", generation=3, supported=False)
    except ValidationError as e:
        problems.append(f"1~3세대 판을 판 목록에 넣을 수 없음: {e}")

    # 8) CONTRACT.md가 이 파일과 같은 규칙표 예시·코드표·버전을 말하는지
    contract_note = "CONTRACT.md 없음 → 문서 대조 건너뜀"
    if CONTRACT_PATH.exists():
        diffs = sync_contract(CONTRACT_PATH, write=False)
        if diffs:
            problems.append("CONTRACT.md의 " + "·".join(diffs) + "이(가) schemas.py와 달라요 → python schemas.py --sync-contract (머리말 버전은 손으로)")
            contract_note = "CONTRACT.md 대조: 다른 곳 있음 (아래 '문제' 참고)"
        else:
            contract_note = "CONTRACT.md의 4.7 규칙표 예시·8장 코드표·머리말 버전이 이 파일과 일치"

    print(f"schemas.py v{SCHEMA_VERSION} 자체 점검")
    print(f"- 예시 {len(ex)}개 검증·JSON 왕복")
    print(f"- 틀린 기록 {len(must_fail)}가지가 막히는지 확인")
    print(f"- 규칙표 예시 {len(rules)}줄, 별칭 예시 {len(aliases)}줄 읽기 (CP949 저장본·엑셀식 날짜는 막힘)")
    print(f"- {chroma_note}")
    print("- 원 미만 버림(ratio_amount)·본인부담률 공제(copay_rate_amount)·개인정보 가림(mask_pii)·같은 날 항목 합치기 확인")
    print("- LLM 출력 모양 3개(AnswerDraft·ExtractedNumbers·ExtractedInput)가 strict 조건을 만족하고, 1~3세대 판을 판 목록에 넣을 수 있는지 확인")
    print(f"- {contract_note}")
    if problems:
        print("문제:")
        for p in problems:
            print("  -", p)
        return 1
    print("문제 없음")
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if "--codebook" in argv:
        print(codebook_markdown())
        return 0
    if "--examples" in argv:
        for key, obj in build_examples().items():
            print(f"### {key} ({type(obj).__name__})")
            print(json.dumps(obj.model_dump(mode="json", exclude_none=True), ensure_ascii=False, indent=2))
        return 0
    if "--rule-example" in argv:
        print(RULE_TABLE_EXAMPLE_CSV, end="")
        return 0
    if "--sync-contract" in argv:
        if not CONTRACT_PATH.exists():
            print(f"{CONTRACT_PATH}가 없어요")
            return 1
        diffs = sync_contract(CONTRACT_PATH, write=True)
        print("CONTRACT.md 갱신: " + (", ".join(diffs) if diffs else "이미 같음"))
        left = [d for d in diffs if d.startswith("머리말")]
        if left:
            print("손으로 고칠 것: " + ", ".join(left))
        return 1 if left else 0
    if "--json-schema" in argv:
        name = argv[argv.index("--json-schema") + 1]
        print(json.dumps(globals()[name].model_json_schema(), ensure_ascii=False, indent=2))
        return 0
    return self_check()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
