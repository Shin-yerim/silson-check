"""KB손해보험 상품공시실 탐색 (자동 수집을 만들기 전에 사이트 구조를 기록한다). 화면·연결 담당 PC에서 한 번 돌린다.

    pip install playwright
    playwright install chromium
    python agent/explore_kb.py            # 1·2단계 자동 기록 후, 3단계에서 브라우저를 직접 눌러 보며 기록
    python agent/explore_kb.py --auto     # 1·2단계만(직접 누르기 없이)

무엇을 하나요
  1단계  실손 상품 안내 페이지(CG302090001.ec)를 열고, '약관' 버튼(goPolView)이 무엇을 여는지 기록해요.
  2단계  보험상품공시 페이지(CG802010001.ec)를 열고, 검색 칸·선택 칸·버튼과 그 함수 코드를 기록해요.
  3단계  브라우저가 멈춘 상태로 열려요. 직접 '상품목록(약관)'에서 실손의료비보장보험을 찾아
         예전 판(예: 26.02, 25.10) 약관을 하나 열거나 내려받아 보세요. 그동안 오간 주소가 모두 기록돼요.
         끝나면 Playwright Inspector 창의 ▶(Resume)를 누르거나 브라우저를 닫아요.

결과: private/kb_explore/ (커밋되지 않는 폴더)
  network.json   오간 요청(주소·방식·보낸 값·응답 종류). 자동 수집 코드는 이걸 보고 만들어요
  *.png *.html   단계별 화면과 HTML
  functions.json 페이지의 검색·약관 보기 함수 코드
  downloads/     내려받은 PDF
이 폴더를 압축해서 보내 주세요. 로그인·개인정보는 다루지 않아요(공개 공시 페이지만 열어요).
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "private" / "kb_explore"
BASE = "https://www.kbinsure.co.kr"
PRODUCT_PAGE = f"{BASE}/CG302090001.ec"      # KB 손보 실손의료비보장보험(상품안내). 약관 버튼: goPolView('보종')
DISCLOSURE_PAGE = f"{BASE}/CG802010001.ec"   # 공시실 > 보험상품공시
KEYWORDS = ("약관", "pdf", "PDF", "Pol", "pol", "file", "File", "down", "Down", "srch", "search", "Search", "list", "List")

FORMS_JS = """
() => {
  const pick = el => ({tag: el.tagName, id: el.id || null, name: el.getAttribute('name'), type: el.getAttribute('type'),
                       placeholder: el.getAttribute('placeholder'), value: (el.value || '').slice(0, 80),
                       options: el.tagName === 'SELECT' ? [...el.options].slice(0, 80).map(o => [o.value, o.text.trim()]) : null});
  const clicks = [...document.querySelectorAll('[onclick], a[href^="javascript"]')].map(el => ({
      text: (el.innerText || el.title || '').trim().slice(0, 60),
      onclick: el.getAttribute('onclick'), href: el.getAttribute('href')}));
  const links = [...document.querySelectorAll('a[href]')].map(a => a.href).filter(h => /pdf|down|file|pol/i.test(h));
  const frames = [...document.querySelectorAll('iframe, embed, object')].map(f => f.src || f.data || null);
  return {url: location.href, title: document.title,
          inputs: [...document.querySelectorAll('input, select, textarea, button')].map(pick),
          clicks, links, frames};
}
"""


def function_sources(page) -> dict:
    """onclick·href에 나온 함수 이름을 모아 그 함수 코드를 가져온다(검색·약관 보기 흐름을 읽으려고)."""
    names = page.evaluate(r"""
      () => {
        const txt = [...document.querySelectorAll('[onclick], a[href^="javascript"]')]
          .map(el => (el.getAttribute('onclick') || '') + ' ' + (el.getAttribute('href') || '')).join(' ');
        return [...new Set([...txt.matchAll(/([A-Za-z_$][\w$]*)\s*\(/g)].map(m => m[1]))];
      }""")
    out = {}
    for n in names:
        if n in ("javascript", "return", "function", "if"):
            continue
        src = page.evaluate(f"() => (typeof window['{n}'] === 'function') ? window['{n}'].toString() : null")
        if src and any(k in n or k in src for k in KEYWORDS):
            out[n] = src[:6000]
    return out


def snapshot(page, name: str, record: dict) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:  # noqa: BLE001  공시 페이지는 광고·추적 요청이 계속 있을 수 있다
        pass
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    (OUT / f"{name}.html").write_text(page.content(), encoding="utf-8")
    try:
        record[name] = {"forms": page.evaluate(FORMS_JS), "functions": function_sources(page)}
    except Exception as e:  # noqa: BLE001
        record[name] = {"error": f"{type(e).__name__}: {e}"}
    print(f"  기록: {name} ({page.url})")


def main(argv: list[str]) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("playwright가 없어요. 먼저: pip install playwright  그다음: playwright install chromium")
        return 1
    auto = "--auto" in argv
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "downloads").mkdir(exist_ok=True)
    network: list[dict] = []
    record: dict = {}

    def on_response(resp):
        req = resp.request
        ctype = resp.headers.get("content-type", "")
        if req.resource_type in ("xhr", "fetch", "document") or "pdf" in ctype or resp.url.lower().endswith(".pdf"):
            network.append({"time": datetime.now().isoformat(timespec="seconds"), "type": req.resource_type,
                            "method": req.method, "url": resp.url, "status": resp.status, "content_type": ctype,
                            "post_data": (req.post_data or "")[:2000] or None, "frame": req.frame.url if req.frame else None})

    def on_download(dl):
        path = OUT / "downloads" / dl.suggested_filename
        dl.save_as(str(path))
        network.append({"time": datetime.now().isoformat(timespec="seconds"), "type": "download", "url": dl.url,
                        "file": path.name})
        print(f"  내려받음: {path.name}  ←  {dl.url}")

    def watch(page):
        page.on("download", on_download)
        page.on("popup", lambda p: (watch(p), print(f"  새 창: {p.url}")))

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        ctx = browser.new_context(accept_downloads=True, locale="ko-KR", viewport={"width": 1400, "height": 1000})
        ctx.on("response", on_response)
        page = ctx.new_page()
        watch(page)
        try:
            print("1단계: 실손 상품 안내 페이지")
            page.goto(PRODUCT_PAGE, wait_until="domcontentloaded", timeout=60000)
            snapshot(page, "1_product", record)
            btn = page.locator("a[href*='goPolView'], [onclick*='goPolView']").first
            if btn.count():
                print("  '약관' 버튼을 눌러 봐요")
                try:
                    with ctx.expect_page(timeout=15000) as pop:
                        btn.click()
                    pol = pop.value
                    watch(pol)
                    snapshot(pol, "1b_policy_popup", record)
                except Exception as e:  # noqa: BLE001  새 창이 아니라 같은 창·다운로드일 수 있다
                    print(f"  새 창이 안 열렸어요({type(e).__name__}). 같은 창이나 다운로드로 열렸는지 network.json을 봐요")
                    page.wait_for_timeout(5000)
                    snapshot(page, "1b_after_click", record)
            else:
                print("  '약관' 버튼(goPolView)을 못 찾았어요")

            print("2단계: 보험상품공시 페이지")
            page.goto(DISCLOSURE_PAGE, wait_until="domcontentloaded", timeout=60000)
            snapshot(page, "2_disclosure", record)

            if not auto:
                print("\n3단계: 브라우저에서 직접 눌러 보세요.")
                print("  공시실 > 보험상품공시 > 상품목록(약관) → 실손의료비보장보험 → 예전 판 약관 하나 열기·내려받기")
                print("  끝나면 Playwright Inspector 창의 ▶(Resume)를 누르세요.\n")
                page.pause()
                for i, pg in enumerate(ctx.pages):
                    snapshot(pg, f"3_manual_{i}", record)
        finally:
            (OUT / "network.json").write_text(json.dumps(network, ensure_ascii=False, indent=2), encoding="utf-8")
            (OUT / "functions.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            browser.close()
    print(f"\n끝났어요. {OUT} 폴더를 압축해서 보내 주세요. (요청 {len(network)}건 기록)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
