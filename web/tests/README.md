# 되묻기 입력란 이동 검증

`web/`에서 실행합니다. Node.js 22 이상과 Chrome이 필요합니다.

```powershell
npm run build
node tests/ask-focus.mjs
# FastAPI·uvicorn·프로젝트 의존성이 설치된 Python 경로를 지정합니다.
$env:PYTHON = 'C:/Users/Admin/Desktop/LG-CNS-KG-Project-2/.venv/Scripts/python.exe'
node tests/ask-focus.mjs --live-api
```

- 기본 실행: 합성 응답으로 17개 ASK 이동 경로, 입력값 보존, 재요청을 검증합니다.
- `--live-api`: 이 worktree의 실제 FastAPI를 임시 포트에 실행합니다. 브라우저가 실제 `/api/examples`의 Q05를 선택하고 `/api/answer` 응답의 `ASK_DISEASE` 문장·버튼을 마우스/터치로 누릅니다. 예시 결과와 직접 입력 결과를 모두 검증합니다.
- 실제 API 테스트는 `use_llm=false`를 강제 확인하며 API 프로세스의 OpenAI 키를 비웁니다. 기존 API·Vite 서버를 사용하거나 종료하지 않습니다.
- 두 실행 모두 데스크톱 1440×1000, 모바일 에뮬레이션 390×844를 검증합니다. 실제 모바일 기기의 소프트 키보드 검증은 포함하지 않습니다.
- 실제 API 응답, 클릭 전후 캡처, 포커스·이동 상태 및 재요청 payload는 `dist/ask-focus-e2e/`에 저장합니다. `dist/`는 Git에서 제외되며 다음 빌드 때 지워집니다.
- `ASK_IMPROVEMENT`는 대응 입력란이 없어 기존 결과 내 확인 방식을 유지합니다. 치료 목적 전용 ASK 코드는 없습니다.
