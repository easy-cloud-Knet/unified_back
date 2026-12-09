"""E2E 시나리오.

1) Core 연결: 가짜 Core가 기동 시 connect API 호출 → 관리자 API에서 active 확인
2) VM: 생성(202) → 작업 완료 → hook 상태 반영 → 정지 → 시작 → 콘솔 → 삭제
3) Core 장애: Core 응답 중단 → VM disconnected, 명령 409 → Core 재부팅(connect 재호출) → reconnected, VM running
4) Core 삭제: Core가 삭제 요청 → migrate 501 → delete_vms → VM 삭제 → Core removed
"""
from __future__ import annotations

import sys
import time

import httpx

API = "http://localhost:8000"
MOCK = "http://localhost:9000"


def wait_job(c: httpx.Client, job_id: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = c.get(f"/api/jobs/{job_id}").json()
        if job.get("state") in ("succeeded", "failed"):
            return job
        time.sleep(1)
    raise TimeoutError(job_id)


def wait_for(fn, timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            value = fn()
        except (httpx.HTTPError, KeyError, IndexError):
            value = None
        if value:
            return value
        time.sleep(1)
    return None


def step(name: str, cond: bool, detail="") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")
    if not cond:
        sys.exit(1)


def main() -> None:
    c = httpx.Client(base_url=API, timeout=10)
    for _ in range(60):
        try:
            if c.get("/healthz").status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(2)
    c.post("/api/users/register", json={"username": "e2e", "email": "e2e@example.com", "password": "pw"})
    login = c.post("/api/users/login", json={"email": "e2e@example.com", "password": "pw"}).json()
    c.headers["Authorization"] = f"Bearer {login['access_token']}"
    step("login", "access_token" in login)
    step("admin (ADMIN_EMAILS)", c.get("/api/users/me").json().get("is_admin") is True)

    cores = wait_for(lambda: [x for x in c.get("/api/admin/cores").json()
                              if x["status"] == "active" and x["capacity"]["total"]["vcpu"]], 90)
    step("core connected via connect API", len(cores) == 1 and cores[0]["address"] == "mock-infra:9000", cores)
    core_id = cores[0]["core_id"]

    # beat가 core 용량을 채울 때까지 대기 (sync_core 30초 주기, 기동 직후 1회)
    for _ in range(60):
        r = c.post("/api/vm/", json={"name": "e2e-vm", "os_id": 1, "type_id": 1})
        if r.status_code != 409:
            break
        time.sleep(2)
    step("create accepted (202)", r.status_code == 202, r.text)
    vm_id, job_id = r.json()["vm_id"], r.json()["job_id"]
    job = wait_job(c, job_id)
    step("create job succeeded", job["state"] == "succeeded", job)

    time.sleep(1.5)
    detail = c.get(f"/api/vm/{vm_id}/status").json()
    step("hook status via api-internal", detail["status"] == "started begin", detail)
    step("vm state running", detail["state"] == "running")
    step("ip from CMS", (detail["network"]["ip"] or "").startswith("10.0.1."), detail["network"])

    r = c.patch(f"/api/vm/{vm_id}/state", json={"state": "stop"})
    step("stop accepted", r.status_code == 202)
    step("stop succeeded", wait_job(c, r.json()["job_id"])["state"] == "succeeded")
    r = c.patch(f"/api/vm/{vm_id}/state", json={"state": "run"})
    step("run succeeded", wait_job(c, r.json()["job_id"])["state"] == "succeeded")

    r = c.get(f"/api/vm/{vm_id}/connect")
    step("console url", r.status_code == 200 and "mock-guac-token" in r.json()["url"], r.text)

    rows = c.get("/api/vm/status").json()
    step("list contains vm", any(v["vm_id"] == vm_id for v in rows))

    r = c.delete(f"/api/vm/{vm_id}")
    step("delete accepted", r.status_code == 202)
    step("delete succeeded", wait_job(c, r.json()["job_id"])["state"] == "succeeded")
    step("vm hidden after delete", all(v["vm_id"] != vm_id for v in c.get("/api/vm/status").json()))

    # ---------------------------------------------------------- Core 장애 → 재연결
    r = c.post("/api/vm/", json={"name": "e2e-vm2", "os_id": 1, "type_id": 1})
    vm2 = r.json()["vm_id"]
    step("second vm created", wait_job(c, r.json()["job_id"])["state"] == "succeeded")
    m = httpx.Client(base_url=MOCK, timeout=30)
    m.post("/_e2e/down")
    state = wait_for(lambda: c.get(f"/api/vm/{vm2}/status").json()["state"] == "disconnected" or None, 90)
    step("core down -> vm disconnected", state is True)
    r = c.patch(f"/api/vm/{vm2}/state", json={"state": "stop"})
    step("command on disconnected vm -> 409", r.status_code == 409 and r.json()["detail"] == "core disconnected",
         r.text)
    row = [x for x in c.get("/api/admin/cores").json() if x["core_id"] == core_id][0]
    step("admin sees core disconnected", row["status"] == "disconnected", row["status"])
    up = m.post("/_e2e/up").json()
    step("core reboot -> connect reconnected", up["result"] == "reconnected" and up["core_id"] == core_id
         and up["restored"] == [vm2], up)
    step("vm restored running", c.get(f"/api/vm/{vm2}/status").json()["state"] == "running")

    # ---------------------------------------------------------- Core 삭제
    r = m.post("/_e2e/decommission")
    step("core requests decommission", r.status_code == 202 and r.json()["status"] == "decommissioning", r.text)
    r = c.post(f"/api/admin/cores/{core_id}/decommission/decision", json={"action": "migrate"})
    step("migrate not supported (501)", r.status_code == 501, r.text)
    r = c.post(f"/api/admin/cores/{core_id}/decommission/decision", json={"action": "delete_vms"})
    step("delete_vms accepted", r.status_code == 202 and r.json()["deleting"] == [vm2], r.text)
    gone = wait_for(lambda: all(v["vm_id"] != vm2 for v in c.get("/api/vm/status").json()) or None, 60)
    step("vm deleted by decommission", gone is True)
    removed = wait_for(lambda: all(x["core_id"] != core_id for x in c.get("/api/admin/cores").json()) or None, 30)
    step("core removed", removed is True)
    print("E2E OK")


if __name__ == "__main__":
    main()
