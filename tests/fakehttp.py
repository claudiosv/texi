"""Serve tlpdb downloads from urllib-style fakes through ``httpx2.MockTransport``.

A fake is called as ``fake(req, timeout)`` with ``req.full_url`` and
``req.get_header(name)``. It returns a response-like object (``getvalue()`` or
``read()``, ``headers``, optionally ``geturl()``) or raises
``urllib.error.HTTPError`` (answered with that status) or another ``OSError``
(a connection failure). A ``geturl()`` other than the requested URL is served
as a redirect to it, so the client sees the final URL as httpx would.
"""

from __future__ import annotations

import urllib.error
from typing import TYPE_CHECKING, Any

import httpx2

from texi import tlpdb as tl

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest


class Req:
    def __init__(self, request: httpx2.Request) -> None:
        self.full_url = str(request.url)
        self._headers = request.headers

    def get_header(self, name: str) -> str | None:
        return self._headers.get(name)


def _body(resp: Any) -> bytes:
    return resp.getvalue() if hasattr(resp, "getvalue") else resp.read()


def handler(fake: Callable[..., Any]) -> Callable[[httpx2.Request], httpx2.Response]:
    pending: dict[str, Any] = {}

    def handle(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url in pending:
            resp = pending.pop(url)
            return httpx2.Response(200, headers=dict(resp.headers), content=_body(resp))
        try:
            resp = fake(Req(request), tl.TIMEOUT)
        except urllib.error.HTTPError as e:
            return httpx2.Response(e.code)
        except OSError as e:
            raise httpx2.ConnectError(str(e), request=request) from e
        final = resp.geturl() if hasattr(resp, "geturl") else url
        if final != url:
            pending[final] = resp
            return httpx2.Response(302, headers={"Location": final})
        return httpx2.Response(200, headers=dict(resp.headers), content=_body(resp))

    return handle


def serve(monkeypatch: pytest.MonkeyPatch, fake: Callable[..., Any]) -> None:
    """Answer every index download of ``texi.tlpdb`` with ``fake``."""
    transport = httpx2.MockTransport(handler(fake))
    monkeypatch.setattr(tl, "_transport", lambda: transport)
