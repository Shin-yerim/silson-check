> **개인 사본 안내 (신예림):** 이 저장소는 팀 저장소 [JJW000719/LG-CNS-KG-Project-2](https://github.com/JJW000719/LG-CNS-KG-Project-2) main의 개인 사본이에요(커밋 이력 그대로). 저는 **데이터**(약관 추출·조각, 문서·판 목록, 별칭 사전, 증권 읽기, 판 고르기, 새 판 등록)를 맡았어요. 내 작업 요약·타임라인·구조 그림은 [docs/portfolio/](docs/portfolio/README.md)에 있어요.

# LG-CNS-KG-Project-2
실손 Check 프로젝트입니다!

## 설치

```bash
pip install -r requirements.txt
cp .env.example .env   # Windows는 copy .env.example .env, 그다음 .env에 OPENAI_API_KEY를 채워요
python schemas.py      # "문제 없음"이 나오면 준비 끝
```

**화면 실행 (Svelte + FastAPI, 터미널 두 개)**

```bash
# 터미널 1: API 서버 (저장소 맨 위에서)
uvicorn api.main:app --reload --port 8000     # http://localhost:8000/docs 에서 API를 눌러 볼 수 있어요
# 터미널 2: 화면 (처음 한 번 npm install, Node.js LTS 필요)
cd web
npm install
npm run dev                                   # http://localhost:5173
```

Streamlit 화면은 비상용으로 그대로 둬요.

화면 실행(저장소 맨 위에서): `streamlit run app/app.py`. 검색·LLM 답변(`retrieval/pipeline.py`의 `answer()`)이 연결되기 전에는 규칙표 계산만으로 답하는 임시 흐름(`app/demo_answer.py`)을 써요.

## 주요 문서
- [데이터 형식 약속](CONTRACT.md): 정본은 [schemas.py](schemas.py)예요. `python schemas.py`로 자체 점검해요.
- 지금 계획·흐름·담당: [AGENTS.md](AGENTS.md)의 '지금 계획'과 '폴더와 담당'을 봐요.
- [검색·답변 모듈 안내](retrieval/README.md): `answer()`의 입력·출력, 예외, LLM 호출 수, 환경변수예요.
- [에이전트 공용 안내](AGENTS.md): Claude Code·Codex·Copilot 에이전트가 읽는 팀 규칙이에요.
- 문서 목록·판 목록: `data/processed/documents.json`·`policy_versions.json` 한 곳에만 있어요(정답지 빌드도 이 파일을 읽어요).
- [팀 정답 30문항 검수표](eval/gold/gold_team_v0_검수표.md): 정답은 [gold_team_v0.jsonl](eval/gold/gold_team_v0.jsonl)이고 `python eval/gold/build_gold_team_v0.py`로 다시 만들어요. 팀 드라이브 자료만으로 만들었어요. 개인 작업용 정답은 `eval/gold/local/`에 두고 올리지 않아요.

## 변경 이력
| 날짜 | 내용 | PR |
|---|---|---|
| 2026-10-31 | 화면(Svelte): 되묻기를 결과 화면 카드에서 바로 답하고 '다시 계산하기'로 함께 보내게(통원/입원·원인·중증·의료기관·치료·영수증 칸·진료일·진료비·부위·질환 10개, 고르기만으로는 API를 부르지 않음). 이전 치료·증권 6개는 입력 칸으로 이동(카드에 적은 값 유지), `ASK_IMPROVEMENT`는 안내만. 예시 질문은 사본으로 다시 계산하고 입력 칸으로 옮길 때 덮어쓰기 확인, 예시 증권을 올린 증권처럼 보이지 않게, `coverages` null·[] 표시, 상품명 자동 선택 없앰, 증권 칸 이동 시 Enter로 증권이 지워지지 않게(+되돌리기). 정책 단위 테스트·E2E(`web/tests/`) 교체. API 계약·백엔드·RAG·계산은 그대로 | (PR 예정) |
| 2026-10-30 | 화면(Svelte): 직접 입력·예시 질문 결과의 되묻기 문장과 '입력하러 가기'를 해당 입력 단계·입력란으로 연결(펼치기·스크롤·포커스·강조). 질환명 자유 입력란 연결과 예시 입력값 보존·재요청을 보완하고, 17개 ASK 경로 및 실제 API의 데스크톱·모바일 클릭 E2E를 추가(LLM 호출 없음). API 계약·백엔드·RAG·계산은 그대로 | (이 PR) |
| 2026-10-30 | 화면: 약관 근거 중복 표시 정리. 영수증(보험금 계산 내역)의 '① 약관 근거' 섹션(쪽·조항 목록·원문 링크) 삭제, 영수증 안내 문구 2개가 '① 약관상 예상 금액'을 가리키게. ① 본문의 단순 출처 안내 문장('이 내용은 약관 제3조(…)에서 규정하고 있습니다. [약관 인쇄 95쪽]')만 화면에서 숨김(근거 원문 박스가 같은 조항·쪽을 보여 줌, 서버 응답·인용 데이터는 그대로). `web/src` 4개 파일만 바꿈 | [#58](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/58) |
| 2026-10-30 | 데이터: 판 목록 약속 정리(10/30 팀 결정). 4·5세대 KB 판은 등록한 판만 목록에 넣고(미리 `supported=false`로 넣지 않음, '약관 가져오기' 버튼 유지), 판매가 끝난 판의 `sale_to`는 비우지 않음(CONTRACT 4.1, 10장 8·12번). 1~3세대 `supported=false`는 그대로. `data/register.py`: 판매 끝 날짜를 못 읽으면 등록은 하되 판 목록 비고·등록 결과에 알림, 끝 날짜가 시작보다 빠르면 등록하지 않음 | (이 PR) |
| 2026-10-30 | 규칙·계산: 5세대 비중증 MRI(nonsevere_mri) 공제 '1회당 5만원과 50% 중 큰 금액'·연 200만 원 규칙표 3줄(원문 대조 전 draft). 진단행위마다 공제(p.99 ③), 통원 1일당 한도 없음(p.104 제5조 ③), 연간 금액은 이력으로 셈(모르면 되묻기) | (PR 예정) |
| 2026-10-30 | 규칙·계산 정리(동작 같음): 근거 중복 제거를 한 함수로 합침(여러 묶음을 합친 결과에도 같은 규칙), 규칙 줄을 쓰기 전 되묻기도 `_result`로, 담보를 정한 뒤 되묻기·보상 안 됨 결과를 `ask`·`deny`로 묶음, 제외 줄 판정을 이름 앞부분 대신 상수(`EXCLUSION_PARAMS`)로. 정답 입력과 변형 175건에서 결과가 전과 같음 | (PR 예정, #47·#51·#52 뒤) |
| 2026-10-30 | 화면: Svelte 화면을 시안 B-5 Refined 디자인으로(왼쪽 세로 단계, 한 번에 한 단계 입력, 입력하는 동안 채워지는 진료비 영수증이 계산하면 계산 내역으로 옮겨 가고 결론 카드·근거가 열림). 답변 ①②③ 본문을 서버 줄 단위 묶음으로 표시(서버 머리말만 굵게, 문장·순서 그대로). 예시 질문 30문항 탭 유지, 개발용 설정은 `?dev`에만. API 요청은 그대로: main 화면과 같은 입력이면 같은 요청 본문(직접 입력 4개·예시 30문항 비교). `web/`만 바꿈 | [#55](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/55) |
| 2026-10-30 | 팀 정답에 허리 MRI 2문항 추가(Q31 4세대 금액 210,000원·Q32 5세대 중증 여부 되묻기, 검수 전 draft, 이윤지 10/28 '한두 문항'): 30 → 32문항. #42가 합쳐진 뒤 같은 브랜치에 올라가 main에 빠져 있던 커밋을 다시 올림. 문항 수를 30으로 적어 둔 테스트 2곳(api/test_api.py·retrieval/test_pipeline.py)은 정답 파일의 문항 수를 세게 | [#54](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/54) |
| 2026-10-30 | 규칙·계산: 진료비·가입금액·이력·가입 담보를 되묻는 결과에도 이미 정한 담보의 약관 줄(공제·한도)을 근거로 돌려줌(금액은 그대로 없음). Q16 무릎 비급여 주사는 계산 근거가 0개라 담보 쪽(4세대 p.79)이 근거 2위로 밀렸음 → 1위 | (PR 예정) |
| 2026-10-29 | 규칙·계산: 7/1 이후 비급여 도수치료(NC_PERSONAL_NONBENEFIT·DOSU_PERSONAL_NONBENEFIT)의 근거를 복지부 Q&A Q7 줄(`MOHW_DOSU_PERSONAL`)로. 관리급여 횟수·본인부담률 줄(Q9–Q11·보도자료)은 급여 칸·칸 모름에만 걸고, 본인부담률 줄도 `MOHW_DOSU` 묶음에 넣음(#50 규칙 담당께, 정답 Q14·Q15·Q23). 금액·상태는 그대로 | (PR 예정) |
| 2026-10-29 | 검색·답변: 지급 제한 문구 정리(정의 조항·개인적 필요·임상 예외), 코드 안내(같은 날 공제·관리급여 원문·조건별 계산), 결정적 근거 검증과 위험 문장 차단 | (PR 예정) |
| 2026-10-28 | 되묻기 문장 ASK_COST를 '진료비를 알려 주세요. 예상 금액도 괜찮아요.'로(치료 전 사용, 팀 상의). schemas.py ASK_TEMPLATES와 CONTRACT.md 8장 코드표(--sync-contract). 정답 다시 만들기에서 검수표 머리 버전 표시가 v0.6으로 맞춰짐(정답 내용은 그대로) | (main 직접 반영, 팀 상의) |
| 2026-10-28 | 화면(Svelte): '이전 치료' 표에 '치료 부위' 칸 추가(기본값은 이번 진료 부위, 바꿀 수 있음). 그동안 직접 입력에서는 이전 치료 부위가 비어 금감원 체외충격파 '부위당 연 6회' 주의가 나오지 않았음(예시 Q09는 정답 데이터에 부위가 있어 나왔음) | (main 직접 반영) |
| 2026-10-28 | 화면(Svelte): '진료비를 알아요' 체크박스를 없앰(칸을 비우면 모름 → 진료비 되묻기, 계산 결과는 같음). 칸 이름 '진료비(원)', 칸 안 안내 '병원에서 안내받은 예상 금액도 괜찮아요'(치료 전 사용) | (main 직접 반영) |
| 2026-10-28 | 검색·답변: 초안 문장을 하나씩 의미 검증(Fail-Closed, 기본 gpt-4o-mini, `SILSON_VERIFIER_MODEL`로 변경). 원문 구간 ID만 고르는 응답 모양, 인용 원문에 주장의 조건·치료가 있는지 Python 재확인, 개인 사실·횟수는 입력·계산과 대조(일반 기준 인용 안 함), 앞 문장이 빠진 '이는·따라서' 문장 정리. 금액·상태·검색·계산·공개 스키마는 그대로. 모듈 안내 `retrieval/README.md` | [#48](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/48) |
| 2026-10-28 | AGENTS.md를 지금 구조에 맞춤: 화면은 Svelte(web/) + FastAPI(api/), Streamlit은 비상용, 화면 규칙은 app/core.py 한 곳, 새 판 흐름(에이전트 → 등록 → 자동 확인), 발표 시연과 시연 파일 되돌리기, 담당 표에 api/·web/, 테스트 목록에 api.test_api, 화면 실행 명령, PR 대상 브랜치 확인 | [#46](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/46) |
| 2026-10-28 | 규칙: 척추 MRI 급여기준 고시를 ②층 주의로(약속 v0.7: 규칙 종류 benefit_criteria·주의 코드 HIRA_SPINE_MRI_CRITERIA, 규칙표 HIRA_MRI_SPINE_BENEFIT). 부위가 척추일 때만 붙이고 금액은 그대로(부위를 모르면 안 붙이고 되묻지도 않음). 영수증 급여 칸 MRI는 계산을 멈추지 않고 NCALC_BENEFIT_OUTPATIENT로 안내(급여라 5세대도 중증 여부를 안 물음). 테스트 rules.test_calc SpineMriCriteriaTest. #42(고시 문서) 먼저 | [#47](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/47) |
| 2026-10-28 | 화면(Svelte): 되묻기를 답변 자리에서 바로 받음. 고르기형(원인·통원/입원·영수증 칸·중증·의료기관·치료)은 버튼을 누르면 칸을 채우고 다시 계산, 쓰기형(진료일·진료비·이전 치료·질환·부위·증권)은 '입력하러 가기'로 그 칸으로 데려가고 호박색으로 표시(채우면 사라짐). 증상 개선 확인(ASK_IMPROVEMENT)은 계산에 넘길 칸이 약속에 없어 금액은 그대로 두고 예/아니요에 따라 안내만 바꿈. API 답변에 asks(되묻기 코드·문장) | (main 직접 반영) |
| 2026-10-28 | 새 판 자동 확인(규칙 담당): 조각 쪽 차이가 곳마다 달라 쪽을 못 정한 줄(쪽 불분명)은 PDF 쪽 글(data/policy_pdf.read_page)로 한 번 더 본다(`rules/draft.py` `pdf_page`·`PdfPages`, `draft_rules(read_pages=True)` 기본). PDF에서 찾은 곳이 조각에서 찾은 곳과 하나하나 맞을 때만 믿고, 옛 근거 쪽에 같은 문장이 둘이면 조항의 호 번호로 고르고, 못 고르면 그대로 건다. 26.05판 리허설에서 쪽 경계만 옮겨져 걸리던 10줄(통원 한도 2·면책 8)이 모두 통과해 버튼이 '금액까지'로 끝나고, 10줄 쪽은 PDF에서 따로 확인한 쪽과 같음. 5세대 정답 10문항 금액이 26.07판과 같음 | [#45](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/45) |
| 2026-10-28 | 화면: Svelte 화면(web/, Vite). 증권 PDF 읽기·상품명·담보, 진료 정보(영수증 칸 기본값·피로 확인·같은 날 치료·이전 치료), 새 판 약관 가져오기(진행 단계), 계산서 모양 답변(낸 진료비 → 공제 → 한도 → 예상 금액)과 3층·근거. API 추가: POST /api/certificate/form(양식 → 증권 + 판 고르기, 담보 한도 규칙은 app/core.py form_coverages로 Streamlit과 같이 씀), 답변에 breakdown(계산 코드 값의 뺄셈), auto_item_billing | [#43](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/43) |
| 2026-10-28 | 새 판 등록 register_policy()가 가져온 약관 정보 FetchedPolicy를 그대로 받음(#35·#37에서 미뤄 둔 칸 맞추기): 칸 목록을 schemas.py FetchedPolicy에서 읽고, insurer(KB손해보험만)·pages(PDF 쪽수와 같아야 함)를 점검, fetched_at은 목록 메모에, 상대 경로 file은 저장소 맨 위 기준. 테스트는 dict 대신 FetchedPolicy로 등록 | [#44](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/44) |
| 2026-10-28 | API 서버(api/, FastAPI): 판 목록·코드표·예시 30문항, 증권 PDF 읽기, 판 고르기(목록에 없는 판이면 가져올 판 이름), 양식 도움말(영수증 칸·피로 신호), 3층 답변(서버에서도 개인정보 가림, 보류 판 문구·근거 요약 포함), 새 판 약관 가져오기(뒤에서 돌리고 job_id로 진행 단계, 한 번에 하나). Streamlit 화면과 같은 규칙을 쓰도록 공용 로직을 app/core.py로 옮김(화면 동작은 그대로). 테스트 api/test_api.py | [#41](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/41) |
| 2026-10-28 | MRI 근거 추가(10/28 팀 결정 B: 근골격 MRI): 심평원 척추 MRI 급여기준 고시(제2023-293호, 2024-01-01 시행)를 data/raw/외부기준/에 txt로 옮겨 적고(원본이 글자 없는 그림 PDF라 지금 판 1~6쪽만), 문서 목록 HIRA_MRI_SPINE_2401(notice)과 조각 5개(1. 가. 급여대상·나. 급여횟수·다. 산정특례·라. 산정기준·2. 비급여, 모든 조각에 고시 제목). 뇌 MRI 고시·보도자료는 허리·무릎 질문에 엉뚱한 근거로 올라와 빼 둠(data/raw/README.txt). 테스트 data/test_mri_docs.py | [#42](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/42) |
| 2026-10-28 | 화면: 금액 보류된 새 판(rules/draft.py version_state='held')이면 금액 상태를 '금액 보류 (새 판 계산 규칙 확인 중)'으로, ①층은 LLM 문장 대신 보류 안내(근거 조항은 그대로). 보류 안내 문장을 '기존 판과 다름' 대신 '자동 확인에서 사람이 봐야 할 줄'로(26.05판은 쪽 간격만 애매해 걸림) | (main 직접 반영) |
| 2026-10-28 | AGENTS.md 자주 쓰는 명령의 테스트 목록에 rules.test_draft(새 판 규칙 자동 확인, PR #36·#38) 추가 | [#40](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/40) |
| 2026-10-27 | 화면: 사이드바의 '검색·LLM 답변 사용' 스위치를 접힌 '개발용 설정' 안으로 옮김(기본 켜짐 그대로). 끄면 사이드바에 '규칙표 계산만으로 답해요' 경고 | (main 직접 반영) |
| 2026-10-27 | 화면: 증권 판이 판 목록에 없으면(4세대 이후 KB 실손, 예: 26.05) '이 판 약관 가져오기' 버튼과 '약관 PDF 직접 올리기'. 누르면 run_agent()를 돌리며 단계(약관 찾기 → 읽고 등록 → 규칙 확인)를 보여 주고, 사용 가능·금액 보류면 판 목록·규칙표 캐시를 비우고 다시 그려 그 판으로 답함. 실패면 이유. 새로 들여온 판은 version_state()로 안내 한 줄(자동 확인만 됨 / 금액 보류, 10/27 팀 결정 2번). 3세대 이전 판·다른 상품은 버튼 없음 | (main 직접 반영) |
| 2026-10-27 | 규칙: 새 판 자동 확인(`rules/draft.py`)에 판 단위 안전장치(`version_flags`). 줄 확인(인용 조각)이 못 보는 것을 건다: 문서 전체 조항 추가·삭제, 규칙이 인용하는 특약의 조항 글 변화(조각 제목·날짜 예시 뺌, 실제 24.01→26.02의 '제8차→제9차 한국표준질병·사인분류'), PDF 표지 보종·판 이름과 판 목록 대조(`--no-cover`로 끔). 걸리면 줄이 모두 통과해도 규칙표에 넣지 않고 `rules/drafts/<doc_id>_판확인.txt`를 쓰며, accept는 사람이 그 파일을 지우기 전까지 거절. 테스트 43개(12개 추가), 안전장치를 끄면 해당 테스트 실패 확인 | [#38](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/38) (#36 위) |
| 2026-10-27 | 약관 자동 수집 에이전트 ③단계(규칙 담당): `rules/draft.py`의 `draft_rules(doc_id)`가 같은 계열·세대에서 사람이 확인한 판 중 판매 시작이 가장 가까운 판의 규칙을 새 판으로 옮기고 줄마다 자동 확인(인용 문장에서 숫자만 비운 틀이 옛 판·새 판 문서 전체에 나오는 곳을 차례대로 견줘 글·숫자·횟수·특약 이름이 같고, 근거 쪽 근처 쪽 간격이 같고, 그 줄의 조각 전체 글이 옛 판과 같고, 값이 인용 안에 있어야 통과). 모두 통과면 rule_table.csv에 verified·checked_by=자동확인으로 넣어 금액까지, 하나라도 걸리면 rules/drafts/<doc_id>.csv(BOM, 엑셀용)에 따로 두어 금액 보류(사람은 걸린 줄만 고쳐 accept). 걸린 줄 대조표·반영(자동 확인 줄에 '다름'이면 draft로), 걸린 줄 LLM 참고값(호출 수 먼저, --yes일 때만, 가입금액·면책 줄 제외), `version_state()`. `calculate()`는 이 판 또는 판에 묶이지 않은 기준 줄이 draft면 CalcNotSupported. 24.01판을 26.02판 규칙으로 다시 들여오면 21줄 통과·쪽 같음, 면책 조각의 '(흉터)' 차이로 피로 면책 3줄 걸림. 숫자 한 곳만 바뀐 표·조항 더해짐·쪽 끼움·조각 경계 바뀜·다른 특약 문장은 걸림(`rules/test_draft.py`) | [#36](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/36) |
| 2026-10-27 | **약속 v0.6** 약관 자동 수집 에이전트: 기록 FetchedPolicy·AgentRun과 단계 코드 AgentStage(CONTRACT 3장 끝·4.12), agent/fetch.py(올린 약관 PDF 표지로 판·보종 확인, 증권 판과 대조, data/raw/약관/에 저장. KB 상품공시실 자동 수집: 상품목록 검색 → 상세(판매 기간) → 보험약관 PDF, 26.02판으로 받은 파일이 팀 파일과 같음), agent/explore_kb.py(공시실 구조 기록용), agent/run.py(가져오기 → 등록 → 규칙 자동 확인, 등록·규칙 함수가 없으면 '준비 중'), 등록(data/register.py)·규칙 자동 확인(rules/draft.py, DraftCheck) 연결, 테스트 16개. AGENTS.md 담당 표에 agent/ | [#39](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/39) |
| 2026-10-27 | 약관 자동 수집 에이전트 ② 읽고 등록: data/register.py의 register_policy(가져온 약관 정보) → 새 doc_id(10/27 팀 정리). 약관 PDF를 읽어(policy_layout.py) 조각·documents.json·policy_versions.json·약관_검색범위.csv에 새 판을 넣음. supported=true(금액은 규칙 줄이 들어온 뒤에만, 규칙 없는 판은 계산이 not_calculated), 담보 목록은 같은 세대 최근 판 값, 상품명·보종·판 이름은 표지에서, 판매 기간·출처 URL은 가져온 약관 정보에서. 표지와 다르거나 이미 있는 판이거나 점검(id 규칙, 검색 쪽 빠짐, 깨진 글자, 기록 모양)에 걸리면 RegisterError(이유 목록)이고 아무 파일도 바꾸지 않음. 사용자 업로드 등 이름이 다른 PDF는 data/raw/약관/에 규칙 이름으로 복사. 명령은 기본 미리보기, --write일 때만 씀. 테스트 data/test_register.py(26.02판을 뺀 사본에 다시 등록하면 원래와 같음) | [#37](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/37) |
| 2026-10-27 | 새 판 자동 등록 '읽기' 단계: data/policy_layout.py가 약관 PDF에서 세대(실손 특별약관 제목), 쪽 차이(바닥글 쪽 번호), 검색 범위(청구서류 안내·보통약관·실손 특별약관 간지와 제목), 표지의 보종·판 이름을 읽음. 팀 약관 3개를 새 판으로 치고 읽으면 약관_검색범위.csv·판 목록과 같고, 그 정보로 만든 조각이 chunks.jsonl과 같음(테스트 data/test_policy_layout.py). 문서·판 목록 등록은 넘겨받는 메타데이터 모양을 정한 뒤 | [#35](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/35) |
| 2026-10-27 | 규칙표 원문 대조 반영: 팀원 4명(정재우·이윤지·최윤지·신예림)의 대조에서 '맞음'인 74줄과 대조표 이후 추가된 FSC_G5_MANAGED_BENEFIT, 모두 75줄(전체)을 status=verified·checked_by로. 인용이 원문과 글자가 달랐던 MOHW_DOSU_DAILY·MOHW_DOSU_COPAY와, 원문 두 줄을 이어 붙이고 '관리급여로 전환시' 조건이 빠졌던 FSC_G5_MANAGED_BENEFIT은 원문 한 문장 그대로 고침. 값은 바뀐 줄 없음 | [#33](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/33) |
| 2026-10-26 | 약관 청구서류 안내의 제목만 있는 조각 19개('■ 상해사고' 등)를 없애고, 사고 종류 제목을 뒤따르는 구비서류 표 첫 조각 앞에 붙임. 그 아래 표 조각(다음 쪽 포함) article을 사고 종류로 채움. 앞 조각 꼬리에 붙어 있던 '■ 교통사고'(세 약관)·'■ 골프사고'(5세대·26.02판)도 자기 표로 옮김. 조각 578 → 559(같은 쪽 뒤 조각 id가 하나씩 당겨짐, 규칙표·정답·테스트에서 쓰는 id는 없음). check_chunks.py에 제목만 있는 조각 점검, 테스트 data/test_policy_chunks.py | [#30](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/30) |
| 2026-10-27 | 화면: '같은 날 다른 치료'·'이전 치료' 표의 치료·영수증 칸을 한국어 이름(도수치료·비급여 주사료, 급여·비급여)으로. '치료별 금액은 모르고 총액만 알아요'를 고르면 치료별 금액을 되묻고 진료비 세부산정내역서를 안내 | (main 직접 반영) |
| 2026-10-27 | 같은 날 서로 다른 치료(예: 주사 + 도수치료, 진찰 + 체외충격파)를 계산: 치료마다 담보를 정해 따로 계산하고 합침(3대비급여는 치료마다 공제, 일반 통원끼리는 합쳐 한 번 공제, 보상 안 되는 치료는 0원, 같은 연간 묶음은 합쳐서 횟수·금액 확인). 일부가 계산 범위 밖(급여 통원 등)이면 그대로 멈춤. 화면에 '같은 날 다른 치료도 받았어요' 칸, 한도 현황에 묶음 이름 | [#34](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/34) |
| 2026-10-27 | 화면: 검색·LLM 답변에서 근거가 같은 쪽의 다른 조각으로 붙어 공제 기준이 안 보이던 것 고침. 계산 근거(CalcResult.evidence)의 인용 문장이 같은 쪽에 있으면 그 문장이 든 조각(예: 5세대 p.97 '<표1> 통원항목별 공제금액')을 보여 주고, 없으면 답변 숫자가 가장 많이 든 조각을 고름 | (main 직접 반영) |
| 2026-10-27 | 화면: '원문 전체 보기'를 누르면 답변이 사라지던 오류 고침. 받은 답변을 세션에 두고 다시 그림(다른 예시 문항으로 바꾸면 숨김, 저장하지 않음) | (main 직접 반영) |
| 2026-10-27 | 화면: 근거 요약이 공제 기준을 빠뜨리던 것 고침. 규칙표 인용 문장이 있으면 그 칸을 잘리지 않게 보여 주고(예: '5만원과 보장대상 의료비의 50% 중 큰 금액'), 없으면 답변 속 숫자(5만원·30%·50회 등)가 든 문장·표 칸을 먼저 고름 | (main 직접 반영) |
| 2026-10-27 | 화면: ③층에서 answer()가 붙인 '찾아본 범위: 문서 id…' 문장을 빼고, 답변 아래 접힌 '찾아본 자료 N개'에 문서 제목과 기준 진료일로 보여 줌(CONTRACT의 '확인 불가일 때 범위 함께' 약속은 유지) | (main 직접 반영) |
| 2026-10-26 | 화면: 근거를 짧게. 근거마다 조각 하나(검색 조각 id → 조항 이름 → 인용 문장 순으로 찾음)에서 답변과 가장 관련 있는 한두 문장(최대 220자)만 보여 주고, 조각 전체는 '원문 전체 보기'를 체크할 때만. 정답 30문항 기준 근거 한 개 평균 2,300자 → 120자 | (main 직접 반영) |
| 2026-10-26 | 답변 흐름: 세대가 정해진 공개 기준(금융위 5세대 Q&A)은 그 세대 진료에만 근거 후보·검색 범위에 넣음(CONTRACT 4.1 "5세대에만 근거로"). 세대는 규칙표에서 그 문서를 근거로 든 줄의 적용 판으로 읽음(public_doc_generations). 실제 Q08(4세대 증식치료) ②에 Q&A 2번이 인용되던 것 | [#32](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/32) |
| 2026-10-26 | 답변 흐름: 단순 피로 여부가 확인 전(질문에 피로 신호 + 질환 칸 비움)이면 ①이 금액을 조건으로 말함(질환 치료라면 N원 / 단순 피로였다면 보상하지 않음, 둘 다 calculate() 결과, 면책 조항 인용, LLM의 보장·거절 단정 문장 뺌, 프롬프트 v6). 질환 칸이 채워져 있으면 확인된 것으로 봄. 범위 밖 판정: 사고 배상·합의(합의금·위자료 등)와 계약·상품 질문(보험료·해지 환급·가입 권유)을 더하고, 청구·급여·공제처럼 어느 보험에나 쓰는 말은 실손 맥락에서 뺌 | [#31](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/31) |
| 2026-10-26 | CONTRACT 4.1 문서 표: 금융위 5세대 Q&A(FSC_GEN5_QA_2605)의 적용 시작을 발표일 2026-05-06에서 시행일 2026-07-01로 바로잡음(effective_from은 진료일 필터라 시행일. 금감원 체외충격파 보도자료와 같은 방식). 발표일은 설명에 5/6으로 남김 | [#29](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/29) |
| 2026-10-26 | 금융위 5세대 실손 출시 Q&A(FSC_GEN5_QA_2605)를 문서 목록에 더하고(notice, 적용 2026-07-01) 질문 하나에 한 조각으로 잘라 chunks.jsonl에 16조각(15문항 + 참고 상자)을 더함(562 → 578). 좌우 2쪽 PDF는 좌우를 나눠 읽음. 테스트 data/test_fsc_qa.py, 대조표 check_chunks.py --doc | [#28](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/28) |
| 2026-10-26 | 10/22 계획 페이지 docs/silson-check-workflow.html 삭제(Baseline·실험 계획, 지금 내용은 AGENTS.md·CONTRACT.md에 있음). AGENTS.md·README의 링크 정리 | (main 직접 반영) |
| 2026-10-26 | AGENTS.md를 지금 계획에 맞춤: '지금 계획'(최종 구현만, 화면→answer() 흐름, 확인 기준) 추가, 워크플로 페이지 대신 README를 읽게, 담당에 사람 이름·화면·연결, PR 확인과 main 합치기, 테스트·화면 실행 명령 | [#27](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/27) |
| 2026-10-26 | 정답 폴더의 문서·판 목록 사본(eval/gold/team_documents_v0.json·team_policy_versions_v0.json)을 지우고, 정답지 빌드가 data/processed/의 정본을 읽게 바꿈. 정답 30문항 내용은 그대로 | (main 직접 반영) |
| 2026-10-26 | 정답 빌드 스크립트·검수표의 '금융위 5세대 Q&A는 쓰지 않음' 문장을 10/23 채택(PR #25)에 맞게 고침. 정답 내용은 그대로 | (main 직접 반영) |
| 2026-10-26 | 계산: 7/1 이후 5세대 급여(관리급여) 도수치료를 금융위 5세대 Q&A 6번대로 '급여 통원'(NCALC_BENEFIT_OUTPATIENT + DOSU_MANAGED_BENEFIT, 금액은 계산 안 함)으로. 규칙표 줄 FSC_G5_MANAGED_BENEFIT(근거 Q&A PDF 4쪽)과 규칙 종류 covered_as_benefit 추가, 기준·안내 줄도 doc_ids에 판을 적으면 그 판에만 걸림. 4세대는 보험사 확인 그대로(정답 Q12). 화면에 보이는 사유·주의 문장에서 '(금융위 Q&A 2번)'·'(팀 README 주의 3)'·'(선택 확장)' 같은 근거 메모를 빼고, 5세대 급여 보상 문장에 '통원은 본인부담금의 95% 부담'을 넣음. 규칙 테스트를 정답 Q25 새 입력(치료=도수)에 맞추고 Q25를 정답 인수 테스트에 넣음 | [#25](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/25) |
| 2026-10-26 | 규칙 테스트: 정답 Q25 입력에 치료=도수가 들어가(937b7d4) main에서 실패하던 test_version_unknown_does_not_ask_what_may_not_matter를 고침. '치료 모름'은 Q25에서 치료를 지워 테스트 안에서 만들고, Q25는 그대로 계산해 진료일·이력 되묻기를 확인. Q25를 정답 인수 테스트에 넣음. 계산 코드는 그대로 | [#26](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/26) |
| 2026-10-26 | 답변 흐름 최종 점검(실제 OpenAI 30문항·Streamlit AppTest): ①은 약관 조각만, ②는 공개 기준 조각만 인용(LLM이 ①의 근거 번호에 금감원 기준·분쟁 사례를 넣어 ① 인용에 남던 것, 실제 Q11·Q16), 복지부 관리급여 횟수 현황 기간 이름을 계산이 준 날짜로(PR #23의 2026년 7/1~12/31과 맞춤) | [#24](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/24) |
| 2026-10-26 | 정답 Q25 입력에 치료=도수(문장에서 확인, filled_from_text)를 넣음(PR #23 제안). 화면 임시 흐름도 증권이 없을 때 계산이 모은 되묻기(통원/입원·치료·진료일·이력)를 함께 보여 줌 | (main 직접 반영) |
| 2026-10-26 | **약속 v0.5**: ExtractedInput에 질병 코드 disease(입력 정리가 단순 피로 등을 코드로 뽑는 칸). 주제 밖 질문은 #22의 키워드 판정(answer()가 질문 문장으로 OOS_TOPIC)을 현재 결정으로 적음(LLM 표시+사람 확인은 대안). 횟수 현황은 기간 코드로 답변 층을 나눔(약관 보험연도 ① · 금감원·복지부 ②, #19 구현에 맞춤). CONTRACT 10장 16·20번 정정(화면 치료 목적 칸 반영), 22번 추가 | [#21](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/21) |
| 2026-10-26 | 규칙·계산: 복지부 관리급여 도수 연간 횟수 현황(fiscal_year, 2026년은 7/1~12/31, 급여 도수만)을 CalcResult.counters로 냄(정답 Q24 ②층에 '이번 치료 전 15회 / 연 15회', DOSU_MANAGED_LIMIT 판정은 그대로). 증권이 없으면 판과 무관한 되묻기(입원/통원·치료·시행일 걸린 치료의 진료일·횟수 세는 치료의 이력)를 ASK_CERTIFICATE와 함께 돌려줌(정답 Q25, 정답 입력에 치료 코드 넣기는 평가 담당에 제안). 테스트 54개 | [#23](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/23) |
| 2026-10-23 | 금감원 체외충격파 기준 조각 article을 원문 이름까지 붙여(3. ㈎ 치료대상(적응증)·3. ㈏ 치료횟수·방법·3. ㈐ 치료 금지대상(금기증)) 규칙표 근거 이름과 통일. 조각 3개의 article만 바뀜 | [#20](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/20) |
| 2026-10-23 | 답변 흐름: 실손이 아닌 보험상품 질문(운전자·자동차·암·종신보험, 벌금·교통사고처리지원금·진단금 등)은 실손 맥락(실손·의료비·치료 말)이 없을 때만 판 고르기·계산·검색·LLM 없이 out_of_scope + OOS_TOPIC으로 답함(정답 Q28). Q17 테스트는 정답 파일 대신 질환 칸을 비운 합성 입력으로 확인 전/확인 후를 나눠 검증 | [#22](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/22) |
| 2026-10-23 | 화면: '치료 목적' 칸(질환·통증 치료 / 단순 피로 해소) 추가, 단순 피로는 질환 목록에서 뺌. 질문에 피로 신호가 있으면(retrieval fatigue_signal) 치료 목적을 묻고, '예'일 때만 disease=simple_fatigue와 filled_from_text=['visit.disease']를 채움 | (main 직접 반영) |
| 2026-10-23 | data/raw/외부기준/에 금융위 5세대 실손 출시 Q&A PDF(2026-05-06, 원본 그대로) 추가, data/raw/README.txt와 외부기준 메타데이터에 한 줄. CONTRACT 10장 4번 '채택 전' → 팀 채택. 문서 목록·조각은 데이터 담당 | (main 직접 반영) |
| 2026-10-23 | 팀 정답 Q17 입력에 disease="simple_fatigue"(약속 v0.4)를 넣고 다시 만듦. 화면 임시 흐름 기준 정답 일치 29/30(남은 Q28은 범위 밖 주제 판정) | (main 직접 반영) |
| 2026-10-23 | 별칭 사전 data/processed/aliases.csv(34줄: 도수→도수치료·5세대 근골격계 이학요법치료, 충격파, 증식, 주사, 초음파, 같은 날, 두 부위, 번, 피로 등)와 점검 data/check_aliases.py·테스트 data/test_aliases.py. 팀 정답 필수 근거 BM25 Hit@5 9/23 → 20/23(놓친 문항 없음) | [#16](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/16) |
| 2026-10-23 | 답변 흐름을 PR #17 계산(이력 세기·같은 날 합산·단순 피로 면책)에 연결: 횟수 현황(counters)을 층별로(약관 보험연도·남은 횟수·받은 금액·다음 개선 확인 회차는 ①, 금감원 체외충격파 1년·부위별 횟수는 ②에 '약관상 금액은 바꾸지 않음'과 함께), formula_text가 같은 날 합산·3대비급여 치료마다 공제·1회/1일/연간 금액 한도를 설명, 질문의 단순 피로 목적은 후보만 찾아 ③에 확인 안내 + ASK_DISEASE(상태는 계산 그대로), LLM 문장 점검 추가(지어낸 횟수, ①의 금감원·복지부 기준, ②의 약관 내용·금감원 기준 지급 거절 단정), txt 문서 인용을 조항마다(5552d5b 다시 반영), 프롬프트 v5 | [#19](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/19) |
| 2026-10-23 | 규칙·계산 범위 넓히기와 **약속 v0.4**: 같은 날 여러 항목(일반 통원 합산·3대비급여 치료마다), 5세대 비중증 제외, 단순 피로 면책(질병 코드 simple_fatigue·규칙 종류 excluded_simple_fatigue), 이전 치료 이력 세기(rules/counters.py: 약관·금감원·복지부 연간). 리뷰 반영: 같은 날 단순 피로와 다른 질병 항목이 섞이면 멈춤, 금감원 체외충격파는 첫 1년이 지나면 연 12회·부위당 6회를 세지 않음(CONTRACT 10장 21번), 일반 통원의 '보상 여부 모름' 횟수를 날짜 단위로, 공제가 비용보다 크면 식에 0원 하한 표시. 규칙표 74줄, 테스트 50개, 팀 정답 24문항 일치 | [#17](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/17) |
| 2026-10-23 | 화면: answer()가 계산 멈춤(CalcNotSupported·RuleTableError)을 올리면 오류 대신 임시 흐름의 '아직 계산하지 않는 경우' 안내를 보여 줌 | (main 직접 반영) |
| 2026-10-23 | 화면: 산정특례 질문을 4세대 증권이면 숨기고, 5세대(또는 판 모름)면 '아니요(비중증)'를 기본으로 채움('등록 안내를 받은 적이 없다면 아니요' 설명, 사용자가 바꿀 수 있음). 계산 코드는 그대로 | (main 직접 반영) |
| 2026-10-23 | 원문 대조(신예림) 반영: 이중 괄호 조항 제목(제27·28·29조) 인식, 용어풀이·부가설명·관련법규·유의사항·예시 상자를 '이름표 \| 용어' + 설명 줄로 나눔, 관(제7관 등) 제목 분리, 표의 합친 칸(진단금·대인·3대비급여)을 줄마다 붙임, 상자 맨 위 본문 줄을 본문으로 돌림, 특약 제목줄을 첫 조각에 붙임. 약관 조각 502 → 517 (전체 562) | [#15](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/15) |
| 2026-10-23 | 화면: 증권 PDF 올리기를 data/certificate.py(read_certificate)와 연결. 읽은 담보·가입금액·통원 한도를 표로 보여 주고 그대로 씀. 상품명·가입일은 증권에 있으면 읽고, 없으면 양식으로(읽은 담보를 모두 파는 판을 상품명 목록 맨 앞에). 못 읽으면 직접 입력으로 | (main 직접 반영) |
| 2026-10-23 | 화면: 영수증 칸을 치료로 정할 수 있으면(근골격 체외충격파·증식치료·그 밖의 근골격 이학요법·비급여 주사, 관리급여 시행일 전 도수치료) 비급여로 채우고 칸을 숨김('영수증에 다르게 찍혔어요'로 변경 가능). 시행일은 규칙표에서 읽음. 7/1 이후 도수·MRI·그 밖의 진료만 영수증 칸을 물음. 계산 코드는 그대로 | (main 직접 반영) |
| 2026-10-23 | 외부기준 5개·분쟁사례 4건을 항목·문답 단위로 잘라(data/chunk_text.py) chunks.jsonl에 45조각을 더함(약관 502 + 외부 45 = 547). 기준·안내는 effective_from을 채움. chunk_policy.py는 약관 밖 조각을 지우지 않게, check_chunks.py는 문서 목록 일치·시행일 필터까지 보게 함 | [#10](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/10) |
| 2026-10-23 | 증권 읽기 data/certificate.py(read_certificate: 담보·가입금액·통원 한도와 상품명·계약일, 못 읽은 칸은 missing)와 테스트 9개(data/test_certificate.py)를 더함. 팀 증권에서 담보 8개가 정답 Q26 증권 값과 같게 읽힘 | [#13](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/13) |
| 2026-10-23 | ②층 공개 기준 RAG 준비(PR #10 외부기준 547조각 사본으로 확인): 공개 기준만 따로 검색해 근거 칸을 남겨 둠, 기준·사례는 치료 용어가 맞을 때만 근거, 규칙표 요약은 '규칙표 요약:'으로 원문 인용과 구분, txt 문서 인용은 '문서 · 조항'으로 | [#14](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/14) |
| 2026-10-23 | 화면 통합 점검(Streamlit AppTest, 실제 OpenAI) 반영: 계산 설명을 CalcResult.formula로 코드가 만듦, 상태와 어긋난 보장 단정·직접 되묻기·내부 코드 노출 문장 빼기, 같은 쪽 인용 한 번만, 프롬프트 v4 | [#12](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/12) |
| 2026-10-23 | 최종 답변 흐름 answer(user_input, config)(retrieval/pipeline.py: 판 고르기 → 계산 입력 → calculate() → 검색 → AnswerDraft 구조화 출력 → 3층 Answer, 금액·상태는 CalcResult 그대로)과 검색 마무리(chunk_passes·chroma_where 필터, Chroma 영구 색인 chroma_db/index/, OpenAI text-embedding-3-small, page_pdf_end, 별칭 사전 연결), 근거 고르기(코드표 용어·계산 근거 조항으로 검색어 보강, 관계없는 조각은 인용하지 않음), 프롬프트 v3, 테스트 30개 | [#11](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/11) |
| 2026-10-23 | 검색 모듈(retrieval/search.py: BM25·Vector·RRF Hybrid, 판·시행일 필터, BM25 토큰·인덱스 캐시, 임베딩 선택 retrieval/embeddings.py)과 검색 없는 Baseline 0(retrieval/pipeline.py)을 더함 | [#6](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/6) |
| 2026-10-23 | 화면 임시 흐름이 판 고르기를 data/versions.py의 select_version()으로 쓰게 바꿈(임시 판 고르기 삭제). 직접 입력한 상품명도 같은 규칙으로 담보 기본값을 채움 | (main 직접 반영) |
| 2026-10-23 | PR #9(신예림)에서 판 고르기 data/versions.py(select_version)와 테스트 12개만 반영. CONTRACT.md 5장 글은 같은 내용을 더 자세히 적은 PR #8로 대신함 | [#9](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/9) |
| 2026-10-23 | 약속 문서 글 수정(칸·코드 변화 없음): 5장 판 고르기 순서와 1~3세대 임시 규칙(Q30), 4.8 표 7/1 이후 비급여(5세대 비중증, Q14)·모름(Q24) 줄, 이력 모를 때 되묻기(Q27), 10장 결정 표시. AGENTS.md 발표일 11/2 | [#8](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/8) |
| 2026-10-23 | 화면: 증권 칸은 상품명만 보이고, 보험사·가입일·담보·통원 가입금액은 '증권 내용 직접 수정(선택)'으로 접어 기본값 자동 채움 | (main 직접 반영) |
| 2026-10-23 | Streamlit 화면 뼈대(app/app.py)와 임시 답변 흐름(app/demo_answer.py: 임시 판 고르기 + calculate() + 3층 답변, 검색·LLM 없음)을 더함. answer()가 생기면 자동으로 그걸 씀 | (main 직접 반영) |
| 2026-10-23 | requirements.txt에 python-dotenv==1.2.4·streamlit==1.66.1 고정(Windows·Python 3.12.10에서 설치와 schemas.py 통과 확인) | (main 직접 반영) |
| 2026-10-23 | 규칙표 v0(`rules/rule_table.csv` 65줄: 5세대 31줄의 쪽을 26.07 원문과 대조, 3대비급여 주사료·MRI 공제 11줄 추가)과 계산 함수(`rules/calc.py`: 7/1 도수치료 분기, 입력 조건·담보 가입 확인, 되묻기, 통원·연간 한도, 미구현은 `CalcNotSupported`), 테스트 25개(`rules/test_calc.py`)를 올림 | [#7](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/7) |
| 2026-10-23 | requirements.txt(CONTRACT.md 1장 버전 + rank_bm25·pdfplumber·python-dotenv·streamlit)와 .env.example을 더하고 README에 설치 방법을 적음 | (main 직접 반영) |
| 2026-10-23 | 문서 목록·판 목록 초안(eval/gold/team_*_v0.json)을 data/processed/documents.json·policy_versions.json으로 옮기고 정본으로 정함 | (main 직접 반영) |
| 2026-10-23 | schemas.py 예시 정답(1481줄)과 CONTRACT.md doc_id 설명(139줄)에 남은 옛 문서 id FSS_ESWT_2606을 v0.3 id FSS_ESWT_2607로 고침(동작 변화 없음) | (main 직접 반영) |
| 2026-10-23 | 팀 정답 Q10 질문을 '진찰·비급여 초음파 검사'로 바꾸고 reviewed로 표시(30문항 모두 검수 완료) | (main 직접 반영) |
| 2026-10-23 | 팀 정답 30문항 검수: 근거 쪽을 팀 PDF·txt로 대조하고 금액 10문항 재계산. 29문항 reviewed(검수 이윤지), Q10은 질문 문구 결정 전이라 draft. Q17 조항 표시 정정, 검수표에 '검수 결과' 절 추가 | (main 직접 반영) |
| 2026-10-23 | 팀 데이터(rag_4팀_데이터)를 data/raw/에 올림. 증권은 개인정보 제거본이라 파일명에 "_개인정보제거"를 붙이고 README.txt를 맞춤 | (main 직접 반영) |
| 2026-10-23 | 팀 정답 30문항에 10/23 팀 결정 반영: Q02·Q05·Q18·Q30 문항 수정(Q30은 입원 → 1~3세대 거절), Q15·Q20·Q23 기대 내용 보강, Q08·Q22·Q27 초안 방침 확정 | (main 직접 반영) |
| 2026-10-22 | 약관 3개·메타데이터 CSV 3개를 data/raw/에 올리고, 약관 추출·청킹(data/chunk_policy.py)으로 chunks.jsonl 502개와 체외충격파·도수 견본 10개(sample_chunks.jsonl)를 만듦 | [#5](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/5) |
| 2026-10-22 | AGENTS.md를 약속 v0.3에 맞춤(팀 정답·입력 정리 규칙·자주 쓰는 명령·자료 범위) | [#4](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/4) |
| 2026-10-22 | 데이터 형식 약속 v0.3(세대 1~5, 입력 정리, 규칙표 54줄, 팀 파일 기준 쪽·판매 기간)과 팀 정답 30문항 v0(eval/gold/)을 올리고, .gitignore에 eval/gold/local/을 더함. 코드 이름 변경 [호환 깨짐] 2건 | [#3](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/3) |
| 2026-10-22 | 팀 에이전트 공용 안내(AGENTS.md·CLAUDE.md)를 더하고, .gitignore에 CLAUDE.local.md를 더함 | [#2](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/2) |
| 2026-10-22 | 데이터 형식 약속 v0.2와 워크플로 페이지를 올리고, .gitignore에 private/·chroma_db/를 더함 | [#1](https://github.com/JJW000719/LG-CNS-KG-Project-2/pull/1) |
