"""Offline stand-in for a paginated REST endpoint (no network, no key).
Provided verbatim. Its behaviour depends only on its own call counter, so every run is identical."""
import json

import requests


class FakeResponse:
    """The small part of requests.Response that the capstone uses."""

    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.ok = 200 <= status_code < 300

    def json(self):
        return self._payload


class MockTicketAPI:
    TOKEN = "demo-key"

    def __init__(self, path="data/ticket_store.json"):
        with open(path, encoding="utf-8") as f:
            self.store = json.load(f)
        self.calls = 0

    def get(self, page=1, per_page=50, headers=None):
        self.calls += 1
        if (headers or {}).get("Authorization") != "Bearer " + self.TOKEN:
            return FakeResponse(401, {"error": "unauthorized"})
        if per_page > 100 or page < 1:
            return FakeResponse(400, {"error": "bad request"})
        if self.calls % 9 == 0:                                   # every 9th call is rate limited
            return FakeResponse(429, {"error": "too many requests"}, {"Retry-After": "2"})
        if self.calls == 14:                                      # one read timeout, on call 14 only
            raise requests.exceptions.Timeout("simulated read timeout")
        start = (page - 1) * per_page
        if page >= 8:                  # records were inserted while paging: page 8 starts 12 rows early
            start -= 12
        return FakeResponse(200, self.store[start:start + per_page])
