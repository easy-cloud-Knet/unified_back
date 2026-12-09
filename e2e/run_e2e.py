"""E2E 시나리오: 가입 → 로그인 → 생성(202) → 작업 완료 대기 → hook 상태 반영 → 정지 → 시작 → 콘솔 → 삭제."""
from __future__ import annotations

import sys
import time

import httpx

API = "http://localhost:8000"


def wait_job(c: httpx.Client, job_id: str, timeout: float = 60) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = c.get(f"/api/jobs/{job_id}").json()
        if job.get("state") in ("succeeded", "failed"):
            return job
        time.sleep(1)
    raise TimeoutError(job_id)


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
    print("E2E OK")


if __name__ == "__main__":
    main()
