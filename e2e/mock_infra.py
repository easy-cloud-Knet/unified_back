"""E2E용 가짜 인프라: NEW Core API + CMS + Guacamole REST 를 한 프로세스로 흉내낸다.

Core는 VM 상태가 바뀌면 libvirt hook처럼 api-internal 에 이벤트를 보낸다.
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
EVENTS_URL = os.getenv("KWS_EVENTS_URL", "http://api-internal:8001/internal/core-events")
TOKEN = os.getenv("CORE_EVENT_TOKEN", "")
_counter = {"n": 10}


def hook(uuid: str, event: str, sub: str) -> None:
    def send():
        time.sleep(0.2)
        try:
            httpx.post(EVENTS_URL, json={"uuid": uuid, "event": event, "sub": sub, "ts": int(time.time()),
                                         "core_id": "core1"}, headers={"X-Core-Token": TOKEN}, timeout=2)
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
