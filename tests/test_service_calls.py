import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from services import llm_service, route_service
from services.llm_service import PlacesError
from services.route_service import RouteError

PLACES = [
    {"name": "Galata Kulesi", "lat": 41.0256, "lng": 28.9742},
    {"name": "Ayasofya", "lat": 41.0086, "lng": 28.9802},
]
DIRECTIONS_OK = {
    "status": "OK",
    "routes": [{
        "overview_polyline": {"points": "abc"},
        "legs": [{"distance": {"value": 2100}, "duration": {"value": 900}}],
    }],
}


class FakeOpenAI:
    """Stands in for AsyncOpenAI and records the request it receives."""

    def __init__(self, content):
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self._content = content

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        message = SimpleNamespace(content=self._content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def use_directions_transport(monkeypatch, handler):
    real_client = httpx.AsyncClient

    def make_client(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(route_service.httpx, "AsyncClient", make_client)


def test_generate_places_asks_for_json_and_returns_places(monkeypatch):
    fake = FakeOpenAI(json.dumps({"places": PLACES}))
    monkeypatch.setattr(llm_service, "get_client", lambda: fake)
    places = asyncio.run(llm_service.generate_places("İstanbul", ["tarih", "kafe"], 2))
    assert places == PLACES
    request = fake.requests[0]
    assert request["response_format"] == {"type": "json_object"}
    prompt = request["messages"][-1]["content"]
    assert "İstanbul" in prompt and "tarih, kafe" in prompt and "2 travel locations" in prompt


def test_generate_places_rejects_a_reply_that_is_not_json(monkeypatch):
    monkeypatch.setattr(llm_service, "get_client", lambda: FakeOpenAI("sorry, no"))
    with pytest.raises(PlacesError):
        asyncio.run(llm_service.generate_places("İstanbul", ["tarih"], 2))


def test_client_is_created_once(monkeypatch):
    created = []
    monkeypatch.setattr(llm_service, "_client", None)
    monkeypatch.setattr(llm_service, "AsyncOpenAI", lambda **kw: created.append(kw) or object())
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    first = llm_service.get_client()
    assert llm_service.get_client() is first
    assert len(created) == 1


def test_route_is_requested_and_summarized(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(request.url.params)
        return httpx.Response(200, json=DIRECTIONS_OK)

    use_directions_transport(monkeypatch, handler)
    result = asyncio.run(route_service.get_optimized_route(PLACES, "driving"))
    assert result == {"route": "abc", "distance_km": 2.1, "duration_min": 15.0}
    assert seen["mode"] == "driving"
    assert seen["origin"] == "41.0256,28.9742"
    assert seen["destination"] == "41.0086,28.9802"


def test_unreachable_directions_api_becomes_route_error(monkeypatch):
    def handler(request):
        raise httpx.ConnectError("no network")

    use_directions_transport(monkeypatch, handler)
    with pytest.raises(RouteError):
        asyncio.run(route_service.get_optimized_route(PLACES))


def test_non_json_directions_reply_becomes_route_error(monkeypatch):
    use_directions_transport(monkeypatch, lambda request: httpx.Response(200, text="<html>"))
    with pytest.raises(RouteError):
        asyncio.run(route_service.get_optimized_route(PLACES))
