"""API 시험. 실제 OpenAI·KB 공시실은 부르지 않는다(계산만 흐름, 가짜 에이전트).

    python -m unittest api.test_api

FastAPI가 설치돼 있으면 주소까지(TestClient), 없으면 api/service.py만 시험한다.
"""

from __future__ import annotations

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from schemas import AgentRun, Certificate, GoldItem, read_jsonl  # noqa: E402
from api import service  # noqa: E402
from app import core  # noqa: E402

GOLD = {g.item_id: g for g in read_jsonl(core.GOLD, GoldItem)}
NEW = "KB손보 실손의료비보장보험(무배당)(29.01)"  # 어느 PC의 판 목록에도 없을 판(시연 PC는 26.05판을 등록해 둠)
NEW_LABEL = "29.01"


def cert(name: str) -> Certificate:
    return Certificate(insurer="KB손해보험", product_name=name, source="form", masked=True)


def fake_agent(final: str, **fields):
    def run(c, pdf=None, on_update=None):
        for s in ("fetching", "registering", "checking_rules"):
            on_update(AgentRun(version_label="26.05", stage=s, updated_at=datetime.now()))
        r = AgentRun(version_label="26.05", stage=final, updated_at=datetime.now(), **fields)
        on_update(r)
        return r
    return run


class ServiceTest(unittest.TestCase):
    def test_versions_and_meta(self):
        vs = service.versions()
        self.assertEqual({v["doc_id"] for v in vs} >= {"KB_4G_2401", "KB_4G_2602", "KB_5G_2607"}, True)
        self.assertIn("manual_therapy", service.meta()["treatment"])
        self.assertEqual(len(service.examples()), len(GOLD))  # 정답 문항 수(10/28 MRI 2문항 추가로 32)

    def test_version_for(self):
        ok = service.version_for(cert("KB손보 실손의료비보장보험(무배당)(26.02)"))
        self.assertEqual((ok["pick"]["status"], ok["pick"]["doc_id"], ok["generation"], ok["fetch_label"]), ("ok", "KB_4G_2602", 4, None))
        new = service.version_for(cert(NEW))
        self.assertEqual((new["pick"]["status"], new["fetch_label"]), ("unsupported", NEW_LABEL))
        self.assertIsNone(service.version_for(cert("KB손보 실손의료비보장보험(무배당)(20.01)"))["fetch_label"])  # 3세대 이전

    def test_answer_matches_gold_calc_only(self):
        """계산만 흐름으로 정답 금액 문항이 정답 금액과 같다(화면과 같은 app/core.py)."""
        for gid in ("Q01", "Q02", "Q06", "Q07", "Q10"):
            out = service.answer(GOLD[gid].input, use_llm=False)
            self.assertEqual(out["amount_krw"], GOLD[gid].expected.amount_krw, gid)
            self.assertFalse(out["used_llm"])
            self.assertEqual(out["layers"][0]["layer"], "policy_amount")
        b = service.answer(GOLD["Q03"].input, use_llm=False)["breakdown"]  # 60만 - 공제 30만 → 한도 20만
        self.assertEqual((b["cost_krw"], b["deductible_krw"], b["cap_cut_krw"], b["amount_krw"]), (600000, 300000, 100000, 200000))
        self.assertIsNone(service.answer(GOLD["Q04"].input, use_llm=False)["breakdown"])  # 같은 날 여러 치료
        first = service.answer(GOLD["Q02"].input, use_llm=False)["layers"][0]["citations"][0]
        self.assertIn("5만원", first["snippet"])  # 근거 요약이 공제 기준 문장

    def test_pii_masked_before_answer(self):
        seen = {}
        orig = core.get_answer
        core.get_answer = lambda ui, use: seen.setdefault("ui", ui) and orig(ui, False)
        try:
            ui = GOLD["Q07"].input.model_copy(update={"question": "제 번호 010-1234-5678인데 " + GOLD["Q07"].input.question})
            service.answer(ui, use_llm=False)
        finally:
            core.get_answer = orig
        self.assertNotIn("010-1234-5678", seen["ui"].question)
        self.assertTrue(seen["ui"].pii_masked)

    def test_held_view(self):
        orig = core.version_state
        core.version_state = lambda d: "held"
        try:
            out = service.answer(GOLD["Q02"].input, use_llm=False)
            blocked = service.answer(GOLD["Q02"].input.model_copy(update={"certificate": cert("KB손보 실손의료비보장보험(무배당)(26.07)")}), use_llm=False)
        finally:
            core.version_state = orig
        self.assertTrue(out["held"])
        self.assertTrue(out["notice"])
        self.assertEqual(out["amount_krw"], 150000)  # 이미 계산된 답은 그대로(보류는 계산이 막힌 경우에만 문구를 바꿈)
        self.assertTrue(blocked["held"])

    def test_form_certificate(self):
        g5 = service.form_certificate("KB손보 실손의료비보장보험(무배당)(26.07)")
        caps = {c["code"]: (c["outpatient_cap_krw"], c["outpatient_cap_basis"]) for c in g5["certificate"]["coverages"]}
        self.assertEqual(g5["version"]["pick"]["doc_id"], "KB_5G_2607")
        self.assertEqual(set(caps), set(g5["default_coverages"]))
        self.assertEqual(caps["nonsevere_disease_nonbenefit"], (200000, "per_day"))
        g4 = service.form_certificate("KB손보 실손의료비보장보험(무배당)(26.02)", coverages=["three_nonbenefit"], cap_krw=300000)
        self.assertEqual([(c["code"], c["outpatient_cap_krw"]) for c in g4["certificate"]["coverages"]], [("three_nonbenefit", None)])
        self.assertIsNone(service.form_certificate()["certificate"])
        new = service.form_certificate(NEW)
        self.assertEqual(new["version"]["fetch_label"], NEW_LABEL)
        read = Certificate(insurer="KB손해보험", product_name=None, source="upload", masked=True)
        merged = service.form_certificate("KB손보 실손의료비보장보험(무배당)(26.02)", read=read)
        self.assertEqual(merged["version"]["pick"]["doc_id"], "KB_4G_2602")

    def test_item_billing_filled_only_when_asked(self):
        from schemas import VisitItem
        ui = GOLD["Q07"].input
        ui = ui.model_copy(update={"visit": ui.visit.model_copy(update={"items": [VisitItem(treatment="injection", cost_krw=30000)]})})
        self.assertEqual(service.fill_item_billing(ui).visit.items[0].billing_category, "nonbenefit")
        self.assertIsNone(ui.visit.items[0].billing_category)

    def test_asks(self):
        """되묻기는 코드와 문장으로 함께 온다(화면이 코드로 입력 칸을 찾는다)."""
        ui = GOLD["Q02"].input
        ui = ui.model_copy(update={"visit": ui.visit.model_copy(update={"cause": None, "cost_krw": None})})
        asks = service.answer(ui, use_llm=False)["asks"]
        codes = [a["code"] for a in asks]
        self.assertTrue({"ASK_CAUSE", "ASK_COST"} & set(codes), codes)
        self.assertTrue(all(a["text"] and a["text"] != a["code"] for a in asks))
        self.assertEqual(service.answer(GOLD["Q02"].input, use_llm=False)["asks"], [])

    def test_hints(self):
        h = service.hints(treatment="eswt", visit_date=date(2026, 9, 1))
        self.assertEqual(h["billing_default"], "nonbenefit")
        self.assertIsNone(service.hints(treatment="mri")["billing_default"])


class AgentJobsTest(unittest.TestCase):
    def test_ready_reloads(self):
        reloaded = []
        jobs = service.AgentJobs(run=fake_agent("ready", doc_id="KB_5G_2605"), on_done=lambda: reloaded.append(1))
        job = jobs.get(jobs.start(cert(NEW), wait=True))
        self.assertTrue(job["done"])
        self.assertEqual([s["stage"] for s in job["steps"]], ["fetching", "registering", "checking_rules"])
        self.assertEqual(job["run"]["stage"], "ready")
        self.assertEqual(reloaded, [1])

    def test_failed_does_not_reload(self):
        reloaded = []
        jobs = service.AgentJobs(run=fake_agent("failed", message="공시실에서 찾지 못했어요"), on_done=lambda: reloaded.append(1))
        job = jobs.get(jobs.start(cert(NEW), wait=True))
        self.assertEqual((job["run"]["stage"], job["run"]["message"]), ("failed", "공시실에서 찾지 못했어요"))
        self.assertEqual(reloaded, [])

    def test_crash_becomes_failed_and_unlocks(self):
        def boom(c, pdf=None, on_update=None):
            raise RuntimeError("네트워크")
        jobs = service.AgentJobs(run=boom, on_done=lambda: None)
        job = jobs.get(jobs.start(cert(NEW), wait=True))
        self.assertEqual(job["run"]["stage"], "failed")
        jobs.start(cert(NEW), wait=True)  # 잠금이 풀려 다시 시작할 수 있다

    def test_one_at_a_time(self):
        import threading
        gate = threading.Event()

        def slow(c, pdf=None, on_update=None):
            gate.wait(5)
            return AgentRun(version_label="26.05", stage="failed", updated_at=datetime.now(), message="끝")
        jobs = service.AgentJobs(run=slow, on_done=lambda: None)
        jobs.start(cert(NEW))
        with self.assertRaises(service.ServiceError):
            jobs.start(cert(NEW))
        gate.set()


try:
    from fastapi.testclient import TestClient
except Exception:  # noqa: BLE001  FastAPI가 없으면 주소 시험은 건너뛴다
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi가 없어 주소 시험은 건너뜀(pip install -r requirements.txt)")
class RoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from api import main
        cls.main = main
        cls.c = TestClient(main.app)

    def test_get_routes(self):
        self.assertTrue(self.c.get("/api/health").json()["ok"])
        self.assertEqual(len(self.c.get("/api/examples").json()), len(GOLD))
        self.assertTrue(self.c.get("/api/versions").json())

    def test_answer_route(self):
        body = {"input": GOLD["Q02"].input.model_dump(mode="json"), "use_llm": False}
        r = self.c.post("/api/answer", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["amount_krw"], 150000)

    def test_version_route(self):
        r = self.c.post("/api/version", json=cert(NEW).model_dump(mode="json"))
        self.assertEqual(r.json()["fetch_label"], NEW_LABEL)

    def test_agent_routes(self):
        self.main.jobs = service.AgentJobs(run=fake_agent("ready", doc_id="KB_5G_2605"), on_done=lambda: None)
        r = self.c.post("/api/agent", data={"certificate": cert(NEW).model_dump_json()})
        self.assertEqual(r.status_code, 200, r.text)
        job_id = r.json()["job_id"]
        for _ in range(50):
            job = self.c.get(f"/api/agent/{job_id}").json()
            if job["done"]:
                break
            import time
            time.sleep(0.05)
        self.assertEqual(job["run"]["stage"], "ready")
        self.assertEqual(self.c.get("/api/agent/nope").status_code, 404)


if __name__ == "__main__":
    unittest.main()
