from __future__ import annotations

import http.client
import json
import socket
from dataclasses import dataclass
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from .config import (
    MAX_UPSTREAM_BYTES,
    REQUIRED_TRIAL_UPSTREAM,
    UPSTREAM_PREFIX,
)


class UpstreamTimeout(Exception):
    pass


class UpstreamUnavailable(Exception):
    pass


class UpstreamInvalid(Exception):
    pass


@dataclass(frozen=True)
class UpstreamResponse:
    status: int
    body: bytes


class UpstreamTransport(Protocol):
    def request(
        self,
        method: str,
        path: str,
        *,
        bearer: str | None = None,
        payload: Any = None,
    ) -> UpstreamResponse: ...


class HttpUpstreamTransport:
    def __init__(
        self,
        base_url: str = REQUIRED_TRIAL_UPSTREAM,
        *,
        timeout: float = 10.0,
        connection_factory: Callable[..., http.client.HTTPConnection] | None = None,
    ) -> None:
        parts = urlsplit(base_url)
        if (
            parts.scheme != "http"
            or parts.hostname != "127.0.0.1"
            or parts.port != 18029
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError("上游地址无效")
        self._host = "127.0.0.1"
        self._port = 18029
        self._timeout = timeout
        self._connection_factory = (
            connection_factory
            if connection_factory is not None
            else http.client.HTTPConnection
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        bearer: str | None = None,
        payload: Any = None,
    ) -> UpstreamResponse:
        if (
            not path.startswith(UPSTREAM_PREFIX + "/")
            or ".." in path
            or "\r" in path
            or "\n" in path
        ):
            raise UpstreamInvalid()
        headers = {"Accept": "application/json"}
        body: bytes | None = None
        if bearer is not None:
            if "\r" in bearer or "\n" in bearer or not bearer:
                raise UpstreamInvalid()
            headers["Authorization"] = f"Bearer {bearer}"
        if payload is not None:
            body = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        connection = None
        try:
            connection = self._connection_factory(
                self._host, self._port, timeout=self._timeout
            )
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read(MAX_UPSTREAM_BYTES + 1)
            response.close()
            if len(data) > MAX_UPSTREAM_BYTES:
                raise UpstreamInvalid()
            return UpstreamResponse(status=response.status, body=data)
        except UpstreamInvalid:
            raise
        except (TimeoutError, socket.timeout) as exc:
            raise UpstreamTimeout() from exc
        except (OSError, http.client.HTTPException) as exc:
            raise UpstreamUnavailable() from exc
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
