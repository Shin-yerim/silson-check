from langchain_openai import ChatOpenAI
from dotenv import load_dotenv
from datetime import datetime, timezone

from schemas import UserInput, Answer,AnswerLayer, ExperimentConfig

load_dotenv()

def baseline0_llm(question: str, config: ExperimentConfig) -> str:
    """문서 검색 없이 LLM만 사용하여 답변"""

    llm = ChatOpenAI(
        model = config.model,
        temperature = config.temperature

    )

    messages = [
        (
            "system",
            "당신은 실손보험 관련 질문에 답하는 AI입니다."
            "보험약관이나 외부 문서를 검색하지 않고 답변합니다."
            "확인되지 않은 보장조건이나 보험금 액수를 확정하지 마세요"
            "정보가 부족하면 어떤 정보가 필요한지 설명하세요"
        ),
        ("human", question),
    ]
    response = llm.invoke(messages)

    return response.content

def answer_baseline0(
        user_input: UserInput,
        config:ExperimentConfig,
)->Answer:
    """검색 없이 LLM 답변을 생성하는 Baseline 0"""

    # 1. Baseline 0 설정인지 확인
    # baseline 0 인데 검색 기능이 활성화되어 있으면 오류를 발생시키기 때문에 실험 조건이 섞이지 않게 함
    if config.retrieval != "none" or config.calc != "none":
        raise ValueError("Baseline 0은 retrieval='none', calc='none'이어야 합니다.")

    # 2. 개인정보 마스킹 여부 확인
    # 개인 정보 마스킹이 확인된 질문만 llm으로 전달함
    # 실제 마스킹이 이루어졌는지는 입력하는 쪽에서 보장해야됨...
    if not user_input.pii_masked:
        raise ValueError("개인정보 마스킹 후 LLM을 호출해야 합니다.")

    # 3. 검색 없이 LLM 호출
    llm_answer = baseline0_llm(
        question = user_input.question,
        config=config,
    )

    # 4. 팀 공통 answer 형식으로 변환
    # needs_input은 우선 사용할 임시값임 이 상태는 추가 정보 필요한 경우를 뜻함
    # 현재 스키마에 '검색하지 않아 금액을 산정하지 않음'만을 나타내는 전용 상태가 없어 상태값 기준 확정해야됨
    return Answer(
        question = user_input.question,
        config_id=config.config_id,
        doc_id=None,
        layers = [
            AnswerLayer(
                layer="unknown",
                text=llm_answer,
                citations=[],
            )
        ],
        shown_status="needs_input",
        shown_amount_krw=None,
        calc=None,
        search_scope=None,
        created_at=datetime.now(timezone.utc),
    )

# =========================== 테스트 ===============================
if __name__ == "__main__":

    config = ExperimentConfig(
        config_id="baseline0_test",
        title="Baseline 0 테스트",
        retrieval="none",
        index_layers=[],
        version_filter=False,
        date_filter=False,
        aliases=False,
        top_k=5,
        calc="none",
    )

    user_input = UserInput(
    question=(
        "저는 KB손해보험 4세대 실손의료보험에 가입했습니다. "
        "2026년 8월 10일에 체외충격파 치료를 받았고, "
        "치료비는 10만 원이었습니다. "
        "실손보험으로 얼마를 보장받을 수 있나요?"
    ),
    pii_masked=True,
)

    result = answer_baseline0(user_input, config)

    print("질문:", result.question)
    print("답변:", result.layers[0].text)
    print("검색 결과:", result.search_scope)
    print("계산 결과:", result.calc)
    print("인용:", result.layers[0].citations)