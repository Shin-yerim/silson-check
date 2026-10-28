"""실손Check API 서버 (FastAPI). 실행(저장소 맨 위에서):

    uvicorn api.main:app --reload --port 8000
    → http://localhost:8000/docs 에서 모든 API를 눌러 볼 수 있어요.

화면(web/, Svelte)이 이 API를 불러요. 일은 api/service.py가 하고, 이 파일은 주소만 이어요.
검색·LLM 답변은 .env의 OPENAI_API_KEY가 필요해요(Streamlit 화면과 같음). 입력과 답변은 저장하지 않아요.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, File, Form, HTTPException, UploadFile  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from pydantic import BaseModel, ValidationError  # noqa: E402

from schemas import Certificate, UserInput  # noqa: E402
from api import service  # noqa: E402

app = FastAPI(title="실손Check API", version="0.1",
              description="KB손해보험 실손 통원 치료의 예상 보험금을 약관 근거와 함께 알려 주는 RAG 서비스의 API")

# 화면 개발 서버(Svelte/Vite 기본 5173)에서 부를 수 있게. 다른 주소는 SILSON_WEB_ORIGINS에 쉼표로.
ORIGINS = os.environ.get("SILSON_WEB_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in ORIGINS if o.strip()],
                   allow_methods=["*"], allow_headers=["*"])

jobs = service.AgentJobs()


def _bad(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


class AnswerRequest(BaseModel):
    input: UserInput
    use_llm: bool = True
    auto_item_billing: bool = False  # 화면 양식이면 True(같은 날 치료 줄의 빈 영수증 칸을 치료로 채움)


class CertificateForm(BaseModel):
    product_name: str | None = None
    insurer: str | None = None
    contract_date: date | None = None
    coverages: list[str] | None = None  # None = 그 판의 담보 전체
    cap_krw: int | None = None          # None = 기본 20만 원
    read: Certificate | None = None     # 올린 증권에서 읽은 값(POST /api/certificate 결과)


class HintRequest(BaseModel):
    question: str | None = None
    disease_text: str | None = None
    treatment: str | None = None
    visit_date: date | None = None


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "llm_available": service.core.real_answer is not None}


@app.get("/api/meta")
def meta() -> dict:
    """양식 코드표(코드 → 한국어 이름)."""
    return service.meta()


@app.get("/api/versions")
def versions() -> list[dict]:
    """판 목록(상품명 고르기용)."""
    return service.versions()


@app.get("/api/examples")
def examples() -> list[dict]:
    """팀 정답 30문항의 입력(예시 불러오기)."""
    return service.examples()


@app.post("/api/certificate")
async def certificate(file: UploadFile = File(...)) -> dict:
    """증권 PDF → 담보·가입금액·통원 한도(읽은 것만). 파일은 저장하지 않아요."""
    try:
        return service.read_certificate_pdf(await file.read())
    except service.ServiceError as e:
        raise _bad(e) from e


@app.post("/api/certificate/form")
def certificate_form(form: CertificateForm) -> dict:
    """화면 양식(상품명·가입일·담보·한도, 또는 올린 증권 값) → Certificate + 판 고르기 결과."""
    try:
        return service.form_certificate(form.product_name, form.insurer, form.contract_date, form.coverages, form.cap_krw, form.read)
    except (ValueError, ValidationError) as e:
        raise _bad(e) from e


@app.post("/api/version")
def version(cert: Certificate) -> dict:
    """증권으로 판 고르기. 목록에 없는 판이면 fetch_label에 가져올 판 이름."""
    return service.version_for(cert)


@app.post("/api/hints")
def hints(req: HintRequest) -> dict:
    """양식 도움말: 치료로 정해지는 영수증 칸, 질문 속 단순 피로 신호."""
    return service.hints(req.question, req.disease_text, req.treatment, req.visit_date)


@app.post("/api/answer")
def answer(req: AnswerRequest) -> dict:
    """3층 답변. 질문·질환명은 서버에서도 개인정보를 가린 뒤 넘겨요."""
    try:
        return service.answer(req.input, req.use_llm, req.auto_item_billing)
    except Exception as e:  # noqa: BLE001  화면이 멈추지 않게 이유를 돌려준다
        raise HTTPException(status_code=500, detail=f"답변을 만들다 오류가 났어요: {type(e).__name__}: {e}") from e


@app.post("/api/agent")
async def agent_start(certificate: str = Form(..., description="Certificate JSON"),
                      file: UploadFile | None = File(None, description="공시실이 안 될 때 직접 올리는 약관 PDF")) -> dict:
    """새 판 약관 가져오기를 시작해요(1~2분). 진행은 GET /api/agent/{job_id}로 물어요."""
    try:
        cert = Certificate.model_validate(json.loads(certificate))
    except (ValueError, ValidationError) as e:
        raise HTTPException(status_code=422, detail=f"증권 값이 올바르지 않아요: {e}") from e
    pdf = await file.read() if file is not None else None
    try:
        return {"job_id": jobs.start(cert, pdf)}
    except service.ServiceError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


@app.get("/api/agent/{job_id}")
def agent_status(job_id: str) -> dict:
    try:
        return jobs.get(job_id)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="그런 작업이 없어요. 서버를 다시 켰다면 처음부터 다시 눌러 주세요.") from e
