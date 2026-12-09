"""E2E용 가짜 인프라: NEW Core API + CMS + Guacamole REST 를 한 프로세스로 흉내낸다.

Core는 VM 상태가 바뀌면 libvirt hook처럼 api-internal 에 이벤트를 보낸다.
설치 마지막 단계처럼 기동 시 connect API로 백에 연결하고, 받은 Core 토큰으로 hook 을 보낸다.
/_e2e/* 는 run_e2e.py 가 Core 장애(down)·재부팅(up)·삭제 요청을 흉내내는 데 쓴다.
"""
from __future__ import annotations

import os
import threading
import time

import httpx
from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

app = FastAPI()
DOMAINS: dict[str, int] = {}
INTERNAL = os.getenv("INTERNAL_PUBLIC_URL", "http://api-internal:8001")
JOIN = {"url": f"{INTERNAL}/internal/cores/connect", "token": os.getenv("CORE_JOIN_TOKEN", ""),
        "address": os.getenv("CORE_ADDRESS", "mock-infra:9000")}
CORE = {"token": "", "core_id": "", "events_url": f"{INTERNAL}/internal/core-events", "down": False,
        "last_connect": None}
_counter = {"n": 10}


def connect_to_backend(retries: int = 120) -> dict | None:
    """kws-core-connect.sh 와 같은 요청."""
    body = {"machine_id": "e2e-machine", "address": JOIN["address"], "hostname": "mock-core"}
    for _ in range(retries):
        try:
            r = httpx.post(JOIN["url"], json=body, headers={"X-Join-Token": JOIN["token"]}, timeout=10)
            if r.status_code == 200:
                data = r.json()
                CORE.update(token=data["core_token"], core_id=data["core_id"], events_url=data["events_url"],
                            last_connect=data)
                return data
        except httpx.HTTPError:
            pass
        time.sleep(1)
    return None


@app.on_event("startup")
def _startup() -> None:
    threading.Thread(target=connect_to_backend, daemon=True).start()


@app.middleware("http")
async def _down(request: Request, call_next):
    if CORE["down"] and not request.url.path.startswith(("/_e2e", "/New", "/guacamole")):
        return JSONResponse({"message": "core down"}, status_code=503)
    return await call_next(request)


@app.post("/_e2e/down")
def e2e_down():
    CORE["down"] = True
    return {"down": True}


@app.post("/_e2e/up")
def e2e_up():
    CORE["down"] = False
    return connect_to_backend(retries=10)       # 재부팅 후 kws-core-connect.service 실행


@app.post("/_e2e/decommission")
def e2e_decommission():
    r = httpx.post(CORE["events_url"].replace("/core-events", "/cores/decommission"), json={"reason": "e2e"},
                   headers={"X-Core-Token": CORE["token"]}, timeout=10)
    return JSONResponse(r.json(), status_code=r.status_code)


def hook(uuid: str, event: str, sub: str) -> None:
    def send():
        time.sleep(0.2)
        try:
            httpx.post(CORE["events_url"], json={"uuid": uuid, "event": event, "sub": sub, "ts": int(time.time()),
                                                 "core_id": CORE["core_id"]},
                       headers={"X-Core-Token": CORE["token"]}, timeout=2)
        except httpx.HTTPError:
            pass
    threading.Thread(target=send, daemon=True).start()


def ok(op: str, information=None):
    body = {"message": f"{op} operation success"}
    if information is not None:
        body["information"] = information
    return body


def fail(status: int, etype: str, debug: str = ""):
    return JSONResponse({"message": "operation failed", "errors": {"error type": etype, "detail": {}},
                         "errorDebug": debug}, status_code=status)


async def body_of(request: Request) -> dict:
    try:
        return await request.json()
    except Exception:  # noqa: BLE001
        return {}


# ------------------------------------------------------------------ Core
@app.post("/createVM")
async def create_vm(request: Request):
    b = await body_of(request)
    uuid = b.get("uuid")
    if not uuid or "hwInfo" not in b or not b.get("users"):
        return fail(400, "Error Not Found", "decode")
    if uuid in DOMAINS:
        return fail(409, "Invalid parameter entered", "exists")
    DOMAINS[uuid] = 1
    hook(uuid, "started", "begin")
    return ok("CreateVm")


@app.post("/bootVM")
async def boot_vm(request: Request):
    uuid = (await body_of(request)).get("uuid")
    if uuid not in DOMAINS:
        return fail(500, "Domain Not Found")
    if DOMAINS[uuid] == 1:
        return fail(500, "error Generating Domain", "already running")
    DOMAINS[uuid] = 1
    hook(uuid, "started", "begin")
    return ok("BootVM")


@app.post("/forceShutDownVM")
async def force_shutdown(request: Request):
    uuid = (await body_of(request)).get("uuid")
    if uuid not in DOMAINS:
        return fail(500, "Domain Not Found")
    if DOMAINS[uuid] != 1:
        return fail(500, "failed in Deleting domain", "already off")
    DOMAINS[uuid] = 5
    hook(uuid, "stopped", "end")
    return ok("domain number of, Force Shutdown VM")


@app.post("/deleteVM")
async def delete_vm(request: Request):
    uuid = (await body_of(request)).get("uuid")
    if uuid not in DOMAINS:
        return fail(500, "Domain Not Found")
    DOMAINS.pop(uuid)
    return ok("Deleting Vm")


@app.get("/statusVM")
async def status_vm(request: Request):
    uuid = (await body_of(request)).get("uuid")
    if uuid not in DOMAINS:
        return fail(500, "Domain Not Found")
    return ok("domain Status UUID", {"currentState": DOMAINS[uuid], "uuid": uuid})


@app.get("/statusHost")
async def status_host(request: Request):
    t = (await body_of(request)).get("host_dataType", 0)
    info = {0: {"system_time": 1.0, "idle_time": 1.0, "usage_percent": 1.0,
                "vcpu_status": {"total": 32, "allocated": 0, "sleeping": 0, "idle": 32}},
            1: {"total_gb": 128, "used_gb": 1, "available_gb": 127, "used_percent": 1.0, "reservedmem": 0},
            2: {"total_gb": 1000, "used_gb": 10, "free_gb": 990, "used_percent": 1.0}}
    return ok("host status", info.get(t, {}))


@app.get("/allUUIDStatusList")
def all_status():
    return ok("all status", [{"UUID": u, "currentState": s} for u, s in DOMAINS.items()])


@app.get("/allUUIDs")
def all_uuids():
    return ok("all uuids", list(DOMAINS))


@app.get("/vmAllInfo")
def vm_all_info():
    return ok("all info", {})


@app.get("/metrics")
def metrics():
    return PlainTextResponse("# mock\n")


# ------------------------------------------------------------------ CMS
@app.post("/New/Instance")
def cms_new(body: dict = Body(...)):
    _counter["n"] += 1
    n = _counter["n"]
    return {"IP": f"{body['Subnet']}{n}", "macAddr": f"52:54:00:00:00:{n:02x}", "sdnUUID": f"sdn-{n}"}


@app.delete("/New/Instance")
def cms_delete(body: dict = Body(...)):
    return {"detail": "deleted"}


# ------------------------------------------------------------------ Guacamole
@app.post("/guacamole/api/tokens")
def guac_token():
    return {"authToken": "mock-guac-token", "username": "x", "dataSource": "mysql", "availableDataSources": []}
