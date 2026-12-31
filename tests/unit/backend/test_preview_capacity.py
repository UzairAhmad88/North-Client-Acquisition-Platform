"""The preview caps requests awaiting a response; finished work and liveness do not count."""
import asyncio

from app.core import preview
from app.core.config import settings

KEY = "k" * 43


def _scope(path):
    return {"type": "http", "method": "GET", "path": path, "headers": [(b"x-north-preview", KEY.encode())]}


async def _call(gate, path="/api/v1/x"):
    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    await gate(_scope(path), receive, send)
    return sent[0]


def _run(monkeypatch, scenario):
    monkeypatch.setattr(settings, "north_proxy_key", KEY)
    monkeypatch.setattr(preview, "MAX_IN_FLIGHT", 2)

    async def main():
        answer, finish = asyncio.Event(), asyncio.Event()

        async def app(scope, receive, send):
            if scope["path"] == "/api/v1/slow":
                await answer.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            if scope["path"] == "/api/v1/lingers":
                await finish.wait()  # work that continues after the response, as middleware logging does

        gate = preview.PreviewGate(app)
        try:
            return await scenario(gate, answer)
        finally:
            answer.set()
            finish.set()
            await asyncio.sleep(0)

    return asyncio.run(main())


def test_refuses_above_the_cap_but_not_liveness(monkeypatch):
    async def scenario(gate, answer):
        waiting = [asyncio.create_task(_call(gate, "/api/v1/slow")) for _ in range(2)]
        await asyncio.sleep(0)
        refused = await _call(gate)
        live = await _call(gate, "/health/live")
        answer.set()
        await asyncio.gather(*waiting)
        return refused, live, await _call(gate)

    refused, live, after = _run(monkeypatch, scenario)
    assert refused["status"] == 503
    assert (b"retry-after", b"1") in refused["headers"]
    assert live["status"] == 200
    assert after["status"] == 200


def test_work_after_the_response_does_not_hold_a_slot(monkeypatch):
    async def scenario(gate, answer):
        lingering = [asyncio.create_task(_call(gate, "/api/v1/lingers")) for _ in range(2)]
        await asyncio.sleep(0)
        third = await _call(gate)
        for task in lingering:
            task.cancel()
        return third

    assert _run(monkeypatch, scenario)["status"] == 200
