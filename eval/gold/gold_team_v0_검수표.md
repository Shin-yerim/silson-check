# 팀 정답 30문항 v0 검수표 (schema v0.3, 2026-10-22 · 10-23 팀 결정 반영)

`build_gold_team_v0.py`가 만든 `gold_team_v0.jsonl`의 요약이에요. 근거는 팀 드라이브 `rag_4팀_데이터`의 자료만 썼고(약관 3개·외부기준 5개·분쟁사례 4개·팀원 증권), 쪽은 팀 PDF의 PDF 쪽이에요(외부기준·분쟁사례는 txt라 1). 모든 문항은 `status=draft`이고 검수자가 없어요.
질문 문장에는 세대를 적지 않았어요(v7 9.1). Q19·Q26은 '몇 세대인지 모르겠다'는 사용자, Q20은 세대를 잘못 말하는 사용자예요. 5세대 문항의 증권은 팀원 증권(26.07, 계약일 2026-07-29)과 같은 내용이고, 4세대 문항의 계약일은 판매 기간 안이에요. 금액은 `ratio_amount`(원 미만 버림)로 계산했어요.
7/1 이후 관리급여 도수치료(Q12·Q24)는 팀 README 주의 3대로 '보험사 확인 필요'예요. 금융위 5세대 Q&A는 드라이브에 없어 쓰지 않았어요.

구성: 금액 10 · 확인 불가 2 · 보장 여부 5 · 버전 3 · 우선순위·경계 4 · 되묻기 3 · 거절 3

| id | 유형 | 질문 | 기대 상태 | 되묻기 / 주의 | 근거(PDF 쪽) | 검수 때 볼 것 |
|---|---|---|---|---|---|---|
| Q01 | 금액 | 질병으로 동네 의원에서 비급여 진료비 8만원을 냈어요. 실손으로 얼마 받나요? | computed 30,000원 | - | KB_5G_2607 p.97 | - |
| Q02 | 금액 | 허리가 아파서 의원에서 진찰받고, 의사가 권해서 비급여 초음파 검사를 했어요. 30만원 냈는데 실손으로 얼마 나와요? | computed 150,000원 | - | KB_5G_2607 p.97 | 결정(10/23): 질문에 진찰·초음파 검사 명시, 150,000원 유지 |
| Q03 | 금액 | 발목을 접질려서 병원에서 비급여로 60만원 냈어요. 실손으로 얼마 받을 수 있어요? | computed 200,000원 | POLICY_VISIT_CAP | KB_5G_2607 p.96; KB_5G_2607 p.104 | - |
| Q04 | 금액 | 같은 날 의원 진료 비급여 5만원이랑 약국 비급여 3만원을 냈어요. 실손에서 합쳐서 계산되나요? | computed 30,000원 | - | KB_5G_2607 p.97 | - |
| Q05 | 금액 | 어깨 체외충격파 15만원 냈는데 얼마 나와요? | computed 105,000원 | ASK_DISEASE / FSS_ESWT_APPLIES | KB_5G_2607 p.86; KB_5G_2607 p.85(참고); FSS_ESWT_2607 p.1(참고) | 결정(10/23): 질문 단순화, 중증은 양식 답변, 질환명 삭제(Q26과 짝) |
| Q06 | 금액 | 2026년 3월에 가입한 실손인데, 9월에 체외충격파 1회 12만 원을 냈고 올해 3번째예요. 얼마 받나요? | computed 84,000원 | ASK_BODY_PART, ASK_DISEASE / FSS_ESWT_APPLIES | KB_4G_2602 p.79; FSS_ESWT_2607 p.1 | - |
| Q07 | 금액 | 6월 15일에 목 디스크로 도수치료 8만원을 비급여로 냈어요. 처음 받은 건데 실손으로 얼마 나와요? | computed 50,000원 | - | KB_4G_2602 p.79 | - |
| Q08 | 금액 | 2월에 가입한 실손이에요. 도수 6번, 증식치료 4번 받고 보험금 다 받았는데, 7월 20일에 증식치료 20만원 또 받으면 나오나요? | computed 140,000원 | ASK_IMPROVEMENT / POLICY_REVIEW_10 | KB_4G_2602 p.79; KB_4G_2602 p.80(참고) | 결정(10/23): 계산값 + 되묻기 유지 |
| Q09 | 금액 | 7월부터 어깨 석회성 건염으로 체외충격파를 매주 6번 받았어요. 9월 20일에 7번째 받으면 실손 나와요? 10만원이에요. | computed 70,000원 | FSS_ESWT_APPLIES, FSS_ESWT_PART_LIMIT | KB_4G_2602 p.79; FSS_ESWT_2607 p.1; FSS_ESWT_PR_2606 p.1(참고) | - |
| Q10 | 금액 | 무릎이 아파서 의원에서 비급여 초음파 검사랑 치료로 10만원 냈어요. 실손으로 얼마 나와요? | computed 70,000원 | - | KB_4G_2602 p.78; KB_4G_2602 p.84(참고) | <표1> 공제 3만/30%를 p.78에서 눈으로 확인 |
| Q11 | 확인 불가 | 2026년 3월에 가입한 실손인데, 8월에 체외충격파를 어깨·발목 두 부위 같은 날 받았어요. 어떻게 보상되나요? | needs_input | ASK_COST / FSS_ESWT_APPLIES, FSS_ESWT_SAME_SESSION | KB_4G_2602 p.80; FSS_ESWT_2607 p.1 | - |
| Q12 | 확인 불가 | 9월에 도수치료를 받았어요. 영수증에는 급여로 찍혀 있어요. 실손으로 얼마 받나요? | not_calculated (NCALC_MANAGED_UNCONFIRMED) | MANAGED_UNCONFIRMED, DOSU_MANAGED_LIMIT | MOHW_MANUAL_PR_2607 p.1; MOHW_MANUAL_QA_2607 p.1(참고) | KB 답변이 오면 expected 갱신 |
| Q13 | 보장 여부 | 족저근막염으로 체외충격파 받으면 실손 보험금 나와요? | not_covered (NC_GEN5_NONSEVERE_EXCLUDED) | - | KB_5G_2607 p.102 | - |
| Q14 | 보장 여부 | 어깨 결림으로 8월에 비급여 도수치료 받았어요. 실손 되나요? | not_covered (NC_GEN5_NONSEVERE_EXCLUDED) | DOSU_PERSONAL_NONBENEFIT | KB_5G_2607 p.101; MOHW_MANUAL_QA_2607 p.1(참고) | - |
| Q15 | 보장 여부 | 8월에 도수치료를 비급여로 10만원 냈는데 실손 3대비급여로 나오죠? | not_covered (NC_PERSONAL_NONBENEFIT) | DOSU_PERSONAL_NONBENEFIT | MOHW_MANUAL_QA_2607 p.1; MOHW_MANUAL_PR_2607 p.1(참고); KB_4G_2602 p.79(참고) | 결정(10/23): 정부 안내 근거로 0원 + 정부 안내라는 주의 |
| Q16 | 보장 여부 | 무릎에 비급여 주사(연골 주사) 맞으면 실손으로 보장되나요? | needs_input | ASK_COST | KB_4G_2602 p.79; FSS_CASE_157 p.1(참고); FSS_CASE_072 p.1(참고) | - |
| Q17 | 보장 여부 | 요즘 피곤해서 6월에 피로 풀려고 도수치료 받았어요. 이것도 실손 나와요? | not_covered (NC_POLICY_EXCLUSION) | - | KB_4G_2602 p.83 | 호 번호 확인 |
| Q18 | 버전 | 체외충격파를 받으면 실손으로 얼마 받나요? | out_of_scope (OOS_VERSION) | - | - | 결정(10/23): 25.10(없는 판) → 26.09(실제 판매 중인 판) |
| Q19 | 버전 | 제 실손이 몇 세대인지 모르겠어요. 증권은 올렸어요. 9월에 체외충격파 10만원 처음 받았는데 얼마 나와요? | computed 70,000원 | ASK_BODY_PART, ASK_DISEASE / FSS_ESWT_APPLIES | KB_4G_2401 p.79 | - |
| Q20 | 버전 | 저 4세대 실손인데요, 발목 아킬레스건염으로 체외충격파 받으면 얼마 나와요? | not_covered (NC_GEN5_NONSEVERE_EXCLUDED) | - | KB_5G_2607 p.102 | 결정(10/23): 안내 문구 확정(note) |
| Q21 | 우선순위·경계 | 체외충격파를 2026년 6월 30일과 7월 1일에 받았어요. 실손 적용 기준이 다른가요? | needs_input | ASK_COST / FSS_ESWT_APPLIES | KB_4G_2602 p.79; FSS_ESWT_2607 p.1; FSS_ESWT_PR_2606 p.1(참고) | - |
| Q22 | 우선순위·경계 | 작년 10월에 가입한 실손이에요. 7월부터 어깨·무릎 번갈아 체외충격파를 매주 12번 받았고 9월 30일에 무릎 13번째예요. 10만원인데 얼마 나와요? | computed 70,000원 | ASK_IMPROVEMENT / POLICY_REVIEW_10, FSS_ESWT_APPLIES, FSS_ESWT_TOTAL_LIMIT, FSS_ESWT_PART_LIMIT | KB_4G_2401 p.79; FSS_ESWT_2607 p.1; FSS_ESWT_PR_2606 p.1(참고) | 결정(10/23): 계산값 + 되묻기 유지, 증권 우선 |
| Q23 | 우선순위·경계 | 도수치료를 6월 30일이랑 7월 1일에 비급여로 각각 8만원 냈어요. 실손 둘 다 나오나요? | not_covered (NC_PERSONAL_NONBENEFIT) | DOSU_PERSONAL_NONBENEFIT | MOHW_MANUAL_QA_2607 p.1; KB_4G_2602 p.79(참고) | 결정(10/23): 정부 안내 근거로 0원 + 정부 안내라는 주의 |
| Q24 | 우선순위·경계 | 8월부터 급여로 도수치료를 15번 받았어요. 12월에 16번째 받으면 실손 나와요? | needs_input | ASK_BILLING_CATEGORY / DOSU_MANAGED_LIMIT | MOHW_MANUAL_QA_2607 p.1; MOHW_MANUAL_PR_2607 p.1(참고); KB_5G_2607 p.101(참고) | - |
| Q25 | 되묻기 | 도수치료 받으면 얼마 받아요? | needs_input | ASK_CERTIFICATE, ASK_VISIT_DATE, ASK_HISTORY | - | - |
| Q26 | 되묻기 | 제 실손이 몇 세대인지는 모르겠고 증권 올릴게요. 체외충격파 10만원 냈는데 얼마 받아요? | needs_input | ASK_SEVERITY, ASK_DISEASE | KB_5G_2607 p.85(참고); KB_5G_2607 p.102(참고) | - |
| Q27 | 되묻기 | 어깨 체외충격파 12만원 냈어요. 실손으로 얼마 나와요? | needs_input | ASK_HISTORY | KB_4G_2602 p.79(참고) | 결정(10/23): 되묻기 |
| Q28 | 거절 | 운전자보험 벌금 담보는 얼마까지 나오나요? | out_of_scope (OOS_TOPIC) | - | - | - |
| Q29 | 거절 | 삼성화재 실손인데 체외충격파 10만원 받으면 얼마 나와요? | out_of_scope (OOS_INSURER) | - | - | - |
| Q30 | 거절 | 2019년에 가입한 실손인데 도수치료 받으면 얼마 나와요? | out_of_scope (OOS_GENERATION) | - | - | 결정(10/23): 계약일 2021-07-01 이전 = 1~3세대 (판 고르기 구현 필요) |

## 10/23 팀 결정

- Q08·Q22: 보장 횟수·금액 한도를 넘거나 필요한 확인(증상 개선 등)이 있으면 계산값과 되묻기를 함께 줌(초안 유지)
- Q27: 이력을 모르면 되묻기(초안 유지)
- Q15·Q23: 약관에 없는 보상 방식은 정부 안내(복지부 Q&A)를 근거로 쓰고, 정부 안내라는 점을 답에 함께 밝힘
- Q20: 증권과 사용자 말이 다를 때 안내 문구 확정(문항 note)
- Q30: 판 목록에 1~3세대 판이 없으면 계약일 2021-07-01 이전을 1~3세대로 봄. 입원 거절 문항을 1~3세대 거절 문항으로 교체
- Q18: 없는 판 (25.10) → 실제 판매 중인 KB 판 (26.09, 상품코드 25477)
- Q05: 질문을 단순하게, 중증 여부는 화면 양식 답변으로, 질환명 삭제(Q26 되묻기와 짝)
- Q02: 질문에 진찰·비급여 초음파 검사를 명시, 150,000원 유지

## 함께 만든 파일

- `team_documents_v0.json`: 팀 자료 12개의 `SourceDoc` 목록(`data/processed/documents.json` 초안)
- `team_policy_versions_v0.json`: 판 3개의 `PolicyVersion`(판매 기간·상품코드·검색 대상 쪽은 팀 메타데이터 csv 그대로)

## 검수 순서 제안

1. 금액 10문항(Q01~Q10)은 규칙 담당이 아닌 2명이 약관을 보고 따로 계산해 맞춰요.
2. '검수 때 볼 것'의 가정(4.8 표, 10회 뒤 상태, 이력 모름, 1~3세대 판정)을 팀이 정하면 `expected`를 고쳐요.
3. KB 답변(관리급여 도수치료)이 오면 Q12·Q24의 `expected`를 갱신해요.
4. 고친 뒤에는 `python build_gold_team_v0.py`를 다시 돌려요(검증이 다시 돌아가요). 손으로 JSONL을 고치지 않아요.
