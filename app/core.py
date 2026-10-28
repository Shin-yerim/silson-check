"""실손Check 화면 공용 로직 (Streamlit 화면 app/app.py와 API 서버 api/main.py가 함께 쓴다). Streamlit을 import하지 않는다.

- 답변 받기: get_answer() — 검색·LLM 답변(retrieval/pipeline.py answer())이 있으면 그걸, 계산이 멈추면 계산만 흐름(app/demo_answer.py)
- 새 판: new_version_label()(가져올 판인지), doc_state()·version_notice()(자동 확인만 됨/금액 보류 안내), reload_data()(등록 뒤 캐시 비움)
- 근거 짧게: citation_view()(조각 하나에서 핵심 한두 문장)
- API용 답변 모양: answer_view()(화면이 그대로 그리면 되는 dict)
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import (  # noqa: E402
    AMOUNT_STATUS_LABELS, ANSWER_LAYER_LABELS, ASK_TEMPLATES, Certificate, CoverageItem, ExperimentConfig, UserInput,
)
from app import demo_answer  # noqa: E402
from data.versions import GEN4_START, _same_line, version_label  # noqa: E402
from rules.calc import MANAGED_DOSU_GROUP, CalcNotSupported, RuleTableError  # noqa: E402

try:  # 새 판 규칙 상태(규칙 담당). auto_checked·held를 화면 안내 한 줄로 쓴다(10/27 팀 결정 2번).
    from rules.draft import version_state  # type: ignore
except Exception:  # noqa: BLE001
    version_state = None

try:  # 진짜 입구(검색·답변 담당). 아직 없으면 임시 흐름을 쓴다.
    from retrieval.pipeline import answer as real_answer  # type: ignore
    from retrieval.pipeline import fatigue_signal  # type: ignore  질문 문장의 단순 피로 신호(판정은 안 함)
except Exception:  # noqa: BLE001
    real_answer = None
    fatigue_signal = None

GOLD = ROOT / "eval" / "gold" / "gold_team_v0.jsonl"
FINAL_CONFIG = ExperimentConfig(
    config_id="final", title="Hybrid + 판·시행일 필터 + 별칭 + 규칙표 계산", retrieval="hybrid",
    index_layers=["policy", "fss_standard", "fss_case", "notice"], version_filter=True, date_filter=True,
    aliases=True, calc="rule_table",
)

# 치료만 보고 영수증 칸을 정할 수 있는 것. 실손Check가 다루는 근골격 치료 기준이다(체외충격파가 급여인 요로결석 쇄석술 등은 범위 밖).
# 화면이 기본값으로 채우고 사용자가 확인·변경한다(AGENTS 4번: 사용자가 화면에서 확인한 값만 UserInput에). 계산 코드는 그대로다.
ALWAYS_NONBENEFIT = {
    "eswt": "근골격 체외충격파는 비급여예요",
    "prolotherapy": "증식치료는 비급여예요",
    "msk_physio_other": "FIMS·신장분사 같은 근골격계 이학요법은 비급여예요",
    "injection": "이 항목은 비급여 주사료예요",
}


def managed_dosu_start() -> date | None:
    """관리급여 도수치료 시행일. 날짜를 코드에 쓰지 않고 규칙표(복지부 줄의 visit_from)에서 읽는다."""
    days = [r.visit_from for r in demo_answer.rules() if r.counter_group == MANAGED_DOSU_GROUP and r.visit_from]
    return min(days) if days else None


def billing_default(treat: str | None, vdate: date | None) -> tuple[str | None, str]:
    """(치료로 정해지는 영수증 칸, 이유). 치료만으로 못 정하면 (None, 물어보는 이유)."""
    if treat in ALWAYS_NONBENEFIT:
        return "nonbenefit", ALWAYS_NONBENEFIT[treat]
    if treat == "manual_therapy":
        start = managed_dosu_start()
        if start and vdate and vdate < start:
            return "nonbenefit", f"{start:%Y.%m.%d.} 전 도수치료는 비급여예요"
        return None, (f"{start:%Y.%m.%d.}부터 도수치료는 관리급여(급여) 또는 비급여로 갈리고, 결과가 크게 달라요"
                      if start else "도수치료가 급여인지 비급여인지 영수증으로 확인해 주세요")
    if treat == "mri":
        return None, "MRI는 건강보험 기준에 맞으면 급여, 아니면 비급여예요"
    return None, "이 진료는 급여·비급여가 섞일 수 있어요"



DEFAULT_CAP_KRW = 200000  # 증권을 안 올렸을 때 통원 1회(5세대 비중증은 1일)당 가입금액 기본값


def form_coverages(codes: list[str], cap_krw: int | None, generation: int | None) -> list[CoverageItem]:
    """증권 없이 양식으로 고른 담보 → CoverageItem. 3대비급여·비중증 MRI는 통원 한도가 없고,
    5세대 비중증 통원(MRI 빼고)은 1일당, 나머지는 1회당 한도예요."""
    items = []
    for c in codes:
        no_cap = c in ("three_nonbenefit", "severe_three_nonbenefit", "nonsevere_mri")
        basis = "per_day" if (generation == 5 and c.startswith("nonsevere") and c != "nonsevere_mri") else "per_visit"
        items.append(CoverageItem(code=c, outpatient_cap_krw=None if no_cap else cap_krw,
                                  outpatient_cap_basis=None if no_cap else basis))
    return items


# ---------------------------------------------------------------- 새 판 (agent/)
HELD_TEXT = ("새로 들여온 {label}판 약관이에요. 계산 규칙 중 자동 확인에서 사람이 봐야 할 줄이 나와서, "
             "금액은 확인 뒤에 알려 드려요. 지금은 약관 근거와 주의점만 답해요.")
HELD_STATUS = "금액 보류 (새 판 계산 규칙 확인 중)"
HELD_LAYER_TEXT = "이 판의 계산 규칙을 확인하고 있어서 금액은 확인 뒤에 알려 드려요. 아래는 이 치료와 관련된 약관 조항이에요."
AUTO_TEXT = "새로 들여온 {label}판 약관이에요. 계산 규칙은 기존 판과 같은지 자동으로만 확인한 상태예요."


def reload_data() -> None:
    """에이전트가 새 판을 등록하면 판 목록·문서·규칙표를 다시 읽게 캐시를 비운다.
    검색 조각(retrieval/search.py)은 chunks.jsonl이 바뀌면 스스로 다시 읽고 색인도 다시 만든다."""
    import data.versions as dv
    mods = [demo_answer, dv]
    try:
        import retrieval.pipeline as rp
        mods.append(rp)
    except Exception:  # noqa: BLE001
        pass
    for m in mods:
        for f in list(vars(m).values()):
            if callable(getattr(f, "cache_clear", None)):
                f.cache_clear()


def new_version_label(cert: Certificate | None, pick) -> str | None:
    """증권 상품명의 판이 KB 실손인데 판 목록에 없으면 그 판 이름(가져올 대상). 아니면 None."""
    if cert is None or pick is None or pick.status != "unsupported" or pick.reason != "OOS_VERSION" or pick.doc_id:
        return None
    label = version_label(cert.product_name)
    same_line = any(_same_line(cert.product_name, v) for v in demo_answer.versions())  # 같은 실손 상품 계열만(간편가입 등 제외)
    if not label or not same_line or label < f"{GEN4_START:%y.%m}":  # 3세대 이전 판은 계산 범위 밖이라 가져오지 않는다
        return None
    return label


def doc_state(doc_id: str | None) -> str | None:
    """그 판의 규칙 상태(rules/draft.py version_state). 모르면 None. 안내 때문에 화면을 멈추지 않는다."""
    if not doc_id or version_state is None:
        return None
    try:
        return version_state(doc_id)
    except Exception:  # noqa: BLE001
        return None


def version_notice(doc_id: str | None) -> str | None:
    """새로 들여온 판이면 안내 한 줄(규칙 상태로 정함). 사람이 확인한 판이면 None."""
    state = doc_state(doc_id)
    if state is None:
        return None
    v = next((v for v in demo_answer.versions() if v.doc_id == doc_id), None)
    label = v.version_label if v else doc_id
    return {"held": HELD_TEXT, "auto_checked": AUTO_TEXT}.get(state, "").format(label=label) or None



# ---------------------------------------------------------------- 근거 짧게 보여 주기
SCOPE_RE = re.compile(r"\s*찾아본 범위: .*?\((?:진료일 [0-9-]+ 기준|진료일 필터 없이)\)\.")  # answer()가 ③에 붙이는 문서 id 목록
SNIPPET_MAX = 220  # 근거 한 개에 처음 보여 줄 글자 수. 나머지는 '원문 전체 보기'로


def _norm(s: str) -> str:
    return re.sub(r"[^가-힣A-Za-z0-9%]", "", s)


def _sentences(text: str) -> list[str]:
    """조각 글을 문장(또는 표 한 줄)으로 나눈다."""
    out = []
    for line in text.splitlines():
        out += [s.strip() for s in re.split(r"(?<=[다요])\.\s+|(?<=니다)\.?\s+(?=[가-힣\d①-⑳□ㅇ*-])", line) if s.strip()]
    return out


def _bigrams(s: str) -> set[str]:
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _has_quote(ch, quote: str | None) -> bool:
    q = _norm(quote or "")[:30]
    return bool(q) and q in _norm(ch.text)


def pick_chunk(c, quote: str | None, terms: list[str] = ()):
    """인용이 가리키는 조각 하나.

    1) 계산 근거 인용 문장이 든 조각 2) 검색 조각 id(그 조각에 답변 숫자가 하나도 없으면 같은 쪽에서 숫자가 가장 많이 든 조각)
    3) 조항 이름 4) 그 쪽 첫 조각. 답변 흐름은 같은 쪽 인용을 하나로 합치면서 검색 조각을 남겨서, 공제 기준 표 대신
    같은 쪽의 다른 조각이 근거로 붙을 수 있다(예: Q01 5세대 p.97)."""
    found = demo_answer.chunks_for(c.doc_id, c.page_pdf, c.page_pdf_end)
    if not found:
        return None
    hit = next((ch for ch in found if _has_quote(ch, quote)), None)
    if hit:
        return hit
    hits = lambda ch: sum(1 for x in terms if _norm(x) in _norm(ch.text))  # noqa: E731
    if c.chunk_id:
        hit = next((ch for ch in found if ch.chunk_id == c.chunk_id), None)
        if hit:
            best = max(found, key=hits)
            return hit if hits(hit) or not hits(best) else best
    if c.article:
        key = _norm(c.article)
        same = lambda a: a == key or re.match(re.escape(key) + r"(?!\d)", a) or re.match(re.escape(a) + r"(?!\d)", key)  # noqa: E731  Q1 ≠ Q10
        hit = next((ch for ch in found if ch.article and _norm(ch.article) == key), None) \
            or next((ch for ch in found if ch.article and same(_norm(ch.article))), None)
        if hit:
            return hit
    best = max(found, key=hits)
    return best if hits(best) else found[0]


def focus_terms(answer_text: str) -> list[str]:
    """답변 문장 속 숫자(금액·비율·횟수)를 원문 표기로도 찾을 수 있게 바꾼다. 예: 50,000 → 5만원, 40,000 → 4만원."""
    terms = []
    for m in re.finditer(r"(\d[\d,]*)\s*(만\s*원|원|%|회|일)?", answer_text):
        n, unit = int(m.group(1).replace(",", "")), (m.group(2) or "").replace(" ", "")
        if unit == "%" or unit in ("회", "일"):
            terms.append(f"{n}{unit}")
        elif unit == "만원":
            terms.append(f"{n}만원")
        elif n >= 10000 and n % 10000 == 0:  # 원 단위 금액(괄호 안 계산식 숫자 포함)
            terms.append(f"{n // 10000}만원")
        elif 0 < n <= 100 and not unit:  # 계산식의 30·50 같은 비율 숫자
            terms.append(f"{n}%")
    return list(dict.fromkeys(terms))


def _focus(sentence: str, terms: list[str]) -> str:
    """표 한 줄(칸을 ' | '로 나눈 줄)이면 숫자가 든 칸과 맨 앞 항목 이름만 남긴다."""
    if " | " not in sentence:
        return sentence
    cells = [c.strip() for c in sentence.split(" | ")]
    keep = [c for c in cells if any(_norm(t) in _norm(c) for t in terms)]
    if not keep:
        return sentence
    head = cells[0] if cells[0] not in keep else ""
    head = head if len(head) <= 30 else ""  # 긴 머리 칸(의료기관 정의 등)은 뺀다
    return " · ".join(([head] if head else []) + keep)


def _clip(s: str, terms: list[str]) -> str:
    """길면 첫 핵심어가 보이도록 그 앞뒤만 남긴다."""
    if len(s) <= SNIPPET_MAX:
        return s
    pos = min((p for p in (_find(s, t) for t in terms) if p >= 0), default=0)
    start = max(0, min(pos - SNIPPET_MAX // 3, len(s) - SNIPPET_MAX))
    return ("…" if start else "") + s[start:start + SNIPPET_MAX].strip() + "…"


def _find(s: str, term: str) -> int:
    m = re.search(r"\s*".join(map(re.escape, _norm(term))), s)
    return m.start() if m else -1


def key_sentences(text: str, answer_text: str, quote: str | None) -> str:
    """조각에서 핵심 한두 문장만 고른다. 원문 순서 그대로.

    1) 인용 문장(규칙표 근거)이 있으면 그 문장. 2) 없으면 답변 속 숫자(5만원·50%·10회 등)가 든 문장을 먼저,
    그다음 답변과 글자가 많이 겹치는 문장. 표 줄이면 숫자가 든 칸만 남긴다."""
    sents = _sentences(text)
    if not sents:
        return ""
    terms = focus_terms(answer_text)
    if quote:
        q = _norm(quote)[:30]
        idx = [i for i, s in enumerate(sents) if q and q in _norm(s)]
        if idx:
            return _clip(_focus(sents[idx[0]], [quote] + terms), [quote])
    ref = _bigrams(answer_text + " " + (quote or ""))

    def score(i: int) -> float:
        hits = sum(1 for t in terms if _norm(t) in _norm(sents[i]))
        return hits * 10 + len(_bigrams(sents[i]) & ref) / (len(_bigrams(sents[i])) ** 0.5 or 1)

    picked, total = [], 0
    for i in sorted(range(len(sents)), key=lambda i: -score(i))[:2]:
        piece = _focus(sents[i], terms)
        if total + len(piece) > SNIPPET_MAX and picked:
            break
        picked.append((i, piece))
        total += len(piece)
    return _clip(" ".join(p for _, p in sorted(picked)), terms)




# ---------------------------------------------------------------- 답변 받기
def get_answer(ui: UserInput, use_real: bool = True):
    """검색·LLM 답변(answer()). 끄거나 없으면, 또는 계산이 CalcNotSupported·RuleTableError로 멈추면 계산만 흐름으로 답한다.
    (answer()는 계산이 멈추면 그대로 올린다 — retrieval/pipeline.py. 화면은 멈추지 않고 '아직 계산하지 않는 경우' 안내를 보여 준다.)"""
    try:
        return real_answer(ui, FINAL_CONFIG) if (use_real and real_answer is not None) else demo_answer.answer_demo(ui)
    except (CalcNotSupported, RuleTableError):
        return demo_answer.answer_demo(ui)


def citation_quotes(a, c) -> list[str]:
    """계산 근거(CalcResult.evidence) 중 이 인용과 같은 문서·쪽의 인용 문장."""
    return [e.quote for e in (a.calc.evidence if getattr(a, "calc", None) else []) if e.quote and e.doc_id == c.doc_id
            and e.page_pdf <= (c.page_pdf_end or c.page_pdf) and (e.page_pdf_end or e.page_pdf) >= c.page_pdf]


def citation_view(c, answer_text: str, calc_quotes: list[str] = ()) -> dict:
    """근거 하나를 화면에 그릴 모양으로: 제목 한 줄(head), 핵심 한두 문장(snippet), 조각 전체(full_text).
    calc_quotes: 같은 문서·쪽의 계산 근거 인용 문장. 인용이 없는 검색 조각이어도 계산 기준 문장을 먼저 보여 주려고 넘긴다."""
    doc = demo_answer.documents().get(c.doc_id)
    title = doc.title if doc else c.doc_id
    where = f"인쇄 {c.page_printed}쪽" if c.page_printed else ("" if doc and doc.pages is None else f"PDF {c.page_pdf}쪽")
    found = demo_answer.chunks_for(c.doc_id, c.page_pdf, c.page_pdf_end)
    quote = c.quote or next((q for q in calc_quotes if any(_has_quote(ch, q) for ch in found)), None)
    ch = pick_chunk(c, quote, focus_terms(answer_text))
    out = {"doc_id": c.doc_id, "page_pdf": c.page_pdf, "page_printed": c.page_printed, "title": title,
           "head": " · ".join(x for x in (title, where, c.article or "") if x), "article": c.article,
           "chunk_article": None, "snippet": None, "quote": quote, "full_text": None}
    if ch is None:
        return out
    out["chunk_article"] = ch.article if ch.article and ch.article != c.article else None  # 같은 쪽의 다른 조각(예: 공제금액 표)
    out["snippet"] = key_sentences(ch.text, answer_text, quote if _has_quote(ch, quote) else None)
    out["full_text"] = ch.text
    return out


def answer_view(a) -> dict:
    """답변을 화면이 그대로 그리면 되는 dict로(API 응답). 보류 판 안내·금액 상태 문구·근거 요약을 여기서 정한다(Streamlit 화면과 같은 규칙)."""
    held = doc_state(a.doc_id) == "held"
    computed = a.shown_status == "computed"
    layers = []
    for layer in a.layers:
        if held and layer.layer == "policy_amount" and not computed:
            text = HELD_LAYER_TEXT  # LLM은 보류 사실을 모르고 '규칙표에 없는 항목'으로 써서, 근거만 두고 문장은 바꾼다
        else:
            text = SCOPE_RE.sub("", layer.text).strip() if layer.layer == "unknown" else layer.text
        layers.append({"layer": layer.layer, "title": ANSWER_LAYER_LABELS[layer.layer].split(":")[0][2:].strip(), "text": text,
                       "citations": [citation_view(c, layer.text, citation_quotes(a, c)) for c in layer.citations]})
    scope = getattr(a, "search_scope", None)
    docs = demo_answer.documents()
    return {
        "doc_id": a.doc_id,
        "held": held,
        "notice": version_notice(a.doc_id),
        "amount_status": a.shown_status,
        "amount_krw": a.shown_amount_krw if computed else None,
        "status_text": HELD_STATUS if held and not computed else AMOUNT_STATUS_LABELS[a.shown_status].split(" (")[0],
        "ask_back_text": a.ask_back_text,
        # 되묻기 하나하나(코드 + 묻는 문장). 화면이 코드로 입력 칸을 찾아 버튼을 보이거나 그 칸으로 데려간다.
        "asks": [{"code": c, "text": ASK_TEMPLATES.get(c, c)} for c in dict.fromkeys(getattr(a, "ask_back", None) or [])],
        "layers": layers,
        "searched": {"reference_date": scope.reference_date.isoformat() if scope and scope.reference_date else None,
                     "titles": [docs[d].title if d in docs else d for d in scope.doc_ids_searched]} if scope and scope.doc_ids_searched else None,
        "disclaimer": a.disclaimer,
    }
