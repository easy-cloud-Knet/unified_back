"""2.9 Core 클라이언트 (K-01 ~ K-05) — NEW Core-Back API"""
import json

import httpx
import pytest

from app.clients.core import (
    CoreBadRequestError,
    CoreClient,
    CoreConflictError,
    CoreNotFoundError,
    CoreOperationError,
    CoreUnavailableError,
)


class Recorder:
    def __init__(self, status=200, body=None, text=None):
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.text = status, body, text

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.text is not None:
            return httpx.Response(self.status, text=self.text)
        return httpx.Response(self.status, json=self.body if self.body is not None else {"message": "ok"})

    @property
    def last(self):
        r = self.requests[-1]
        return r.method, r.url.path, (json.loads(r.content) if r.content else None)


def make(rec) -> CoreClient:
    return CoreClient("10.0.0.5:8080", transport=httpx.MockTransport(rec))


@pytest.mark.parametrize("call,expected", [
    (lambda c: c.create_vm({"uuid": "u"}), ("POST", "/createVM", {"uuid": "u"})),
    (lambda c: c.boot_vm("u"), ("POST", "/bootVM", {"uuid": "u"})),
    (lambda c: c.force_shutdown_vm("u"), ("POST", "/forceShutDownVM", {"uuid": "u"})),
    (lambda c: c.delete_vm("u"), ("POST", "/deleteVM", {"uuid": "u", "deleteType": 0})),
    (lambda c: c.delete_vm("u", 1), ("POST", "/deleteVM", {"uuid": "u", "deleteType": 1})),
    (lambda c: c.status_vm("u", 0), ("GET", "/statusVM", {"uuid": "u", "dataType": 0})),
    (lambda c: c.status_host(2), ("GET", "/statusHost", {"host_dataType": 2})),
    (lambda c: c.vm_all_info(), ("GET", "/vmAllInfo", None)),
    (lambda c: c.all_uuids(), ("GET", "/allUUIDs", None)),
    (lambda c: c.all_uuid_status_list(), ("GET", "/allUUIDStatusList", None)),
])
def test_endpoints(call, expected):
    """K-01, K-02"""
    rec = Recorder(body={"information": [], "message": "ok"})
    call(make(rec))
    assert rec.last == expected


def test_status_vm_returns_information():
    rec = Recorder(body={"information": {"currentState": 1, "uuid": "u"}, "message": "ok"})
    assert make(rec).status_vm("u", 0) == {"currentState": 1, "uuid": "u"}


def test_metrics_text():
    rec = Recorder(text="# HELP x\nx 1\n")
    assert make(rec).metrics().startswith("# HELP")


def err(status, etype, debug="dbg"):
    return Recorder(status=status, body={"message": "op failed", "errors": {"error type": etype, "detail": {}},
                                         "errorDebug": debug})


def test_error_classification():
    """K-03"""
    with pytest.raises(CoreBadRequestError):
        make(err(400, "Error Not Found")).boot_vm("u")
    with pytest.raises(CoreConflictError):
        make(err(409, "Invalid parameter entered")).create_vm({})
    with pytest.raises(CoreNotFoundError):
        make(err(500, "Domain Not Found")).delete_vm("u")
    with pytest.raises(CoreOperationError) as ei:
        make(err(500, "failed in Deleting domain", "already off")).force_shutdown_vm("u")
    assert ei.value.error_type == "failed in Deleting domain" and ei.value.debug == "already off"
    assert ei.value.status == 500


def test_unavailable():
    """K-04"""
    def boom(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(CoreUnavailableError):
        CoreClient("10.0.0.5:8080", transport=httpx.MockTransport(boom)).boot_vm("u")

    def timeout(request):
        raise httpx.ReadTimeout("slow")
    with pytest.raises(CoreUnavailableError):
        CoreClient("10.0.0.5:8080", transport=httpx.MockTransport(timeout)).create_vm({})


@pytest.mark.parametrize("information,expected", [
    ([{"UUID": "a", "currentState": 1}, {"uuid": "b", "state": 5}], {"a": 1, "b": 5}),
    ({"a": 1, "b": {"currentState": 5}}, {"a": 1, "b": 5}),
    ([{"UUID": "a", "Status": "running"}], {"a": 1}),
    (None, {}),
])
def test_status_list_parsing(information, expected):
    """K-05"""
    rec = Recorder(body={"information": information, "message": "ok"})
    assert make(rec).all_uuid_status_list() == expected
