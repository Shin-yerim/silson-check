# 결과 화면 되묻기 검증

`web/`에서 실행합니다. Node.js 22 이상과 Chrome이 필요합니다. 모두 LLM을 부르지 않습니다.

```powershell
node --test tests/askPatch.test.mjs   # 되묻기 정책·입력 덮어쓰기 규칙(askPatch.js) 단위 테스트, 브라우저 없음
npm run build
node tests/ask-inline.mjs   # 합성 응답 E2E
# 실제 API: FastAPI·uvicorn이 설치된 Python의 절대 경로를 지정합니다(API는 저장소 맨 위에서 실행돼요).
$env:PYTHON = 'C:/…/insurance-new/.venv/Scripts/python.exe'
node tests/ask-inline.mjs --live-api
```

- 되묻기 정책(`src/lib/askPatch.js`)
  - 결과 카드에서 바로 입력(10): `ASK_VISIT_TYPE` `ASK_CAUSE` `ASK_SEVERITY` `ASK_FACILITY_TYPE` `ASK_TREATMENT` `ASK_BILLING_CATEGORY` `ASK_VISIT_DATE` `ASK_COST` `ASK_BODY_PART` `ASK_DISEASE`. 고르기만으로는 API를 부르지 않고 '다시 계산하기'로 함께 보냅니다.
  - 입력 단계로 이동(6): `ASK_HISTORY` `ASK_CERTIFICATE` `ASK_VERSION_LABEL` `ASK_CONTRACT_DATE` `ASK_COVERAGES` `ASK_SUM_INSURED`. 카드에 적어 둔 값은 입력 칸에 남깁니다.
  - 안내만(1): `ASK_IMPROVEMENT`. 금액은 다시 계산하지 않습니다.
  - `ASK_REJOIN_DATE`는 서버가 만들지 않아 화면 처리가 없습니다(10/31 확인).
- 합성 E2E(`ask-inline.mjs`)는 데스크톱 1440×1000, 모바일 에뮬레이션 390×844에서 확인합니다.
  - 카드 구성, 고르기만으로는 요청 없음, `ASK_IMPROVEMENT` 안내, 라디오 방향키·Enter 제출
  - 입력 검증 실패(결과 유지·오류 칸 포커스), 여러 되묻기 한 번에 제출, 계산 중 표시, 같은 자리에서 갱신, 재계산 실패와 '다시 시도'
  - 입력 단계 이동 후 값 유지와 결과로 돌아오기, `coverages` null·[], 증권 요약 포커스에서 Enter로 지워지지 않음과 되돌리기, 상품명 자동 선택 없음
  - 예시 질문 사본 재계산(직접 입력 칸 그대로), 입력 칸으로 옮기기 전 덮어쓰기 확인·취소, 예시 증권 표시, Q30(상품명 없음·담보 null)
- `--live-api`: 이 저장소의 FastAPI를 임시 포트에 띄워 예시 Q05의 `ASK_DISEASE` 카드에 질환명을 적고 다시 계산합니다. `use_llm=false`만 허용하고 API 프로세스의 OpenAI 키를 비웁니다. 기존 API·Vite 서버는 쓰지 않습니다.
- 캡처와 요청·응답은 `dist/ask-inline-e2e/`에 저장합니다. `dist/`는 Git에서 제외되며 다음 빌드 때 지워집니다. `E2E_VERBOSE=1`이면 단계 이름을 출력합니다.
- 실제 모바일 기기의 소프트 키보드는 검증 범위 밖입니다.
