"""Bounded local HTTP transport. No proxy, redirect, credential fallback or API writes."""

import http.client
import json
import os
import re
import socket
import stat
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from aclarai_contracts import Scope, Status, to_dict

from .native import Unverified, check

MAX_REPLY = 16 * 1024 * 1024


def segment(value: str) -> str:
    check(
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_~:.-]{1,256}", value)
        and value not in (".", ".."),
        "invalid native id",
    )
    return value


def private(path: Path, *, unix=False):
    status = path.lstat()
    check(
        path.is_absolute()
        and status.st_uid == os.getuid()
        and (stat.S_ISSOCK(status.st_mode) if unix else stat.S_ISREG(status.st_mode))
        and status.st_mode & 0o077 == 0,
        "unsafe local reference",
        Status.DENIED,
    )


class LocalSocket(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        private(self.path, unix=True)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class Transport:
    def __init__(self, scope: Scope, *, base_url: str, token_file: str, timeout: float):
        check(
            scope.provider == "hindsight" and 0 < timeout <= 300,
            "invalid provider configuration",
        )
        self.scope = scope
        self.bank = segment(scope.workspace)
        self.token = Path(token_file)
        self.timeout = timeout
        self.url = urlsplit(base_url)
        if not (
            re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/?", base_url)
            and self.url.port
            or (
                self.url.scheme == "unix"
                and not self.url.netloc
                and not self.url.query
                and not self.url.fragment
                and self.url.path.startswith("/")
            )
        ):
            raise ValueError("expected a local socket or explicit IPv4 loopback port")

    def request(self, path, params=None, *, body=None, extension=False):
        if self.url.scheme == "unix":
            conn = LocalSocket(Path(self.url.path), self.timeout)
        else:
            conn = http.client.HTTPConnection(
                "127.0.0.1", self.url.port, timeout=self.timeout
            )
        try:
            private(self.token)
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(self.token, flags), "rb") as f:
                attr = os.fstat(f.fileno())
                check(
                    attr.st_uid == os.getuid()
                    and stat.S_ISREG(attr.st_mode)
                    and attr.st_mode & 0o077 == 0
                    and attr.st_size <= 8192,
                    "unsafe token file",
                    Status.DENIED,
                )
                token = f.read(8193).strip()
            check(
                re.fullmatch(rb"[!-~]{1,8192}", token),
                "invalid local credential",
                Status.DENIED,
            )
            headers = {
                "Authorization": b"Bearer " + token,
                "Accept": "application/json",
            }
            prefix = "/ext/aclarai/v1" if extension else "/v1/default"
            url = f"{prefix}/banks/{self.bank}/{path}"
            if params:
                url += "?" + urlencode(params, doseq=True)
            encoded = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                encoded = json.dumps(to_dict(body), allow_nan=False).encode()
            conn.request("GET" if encoded is None else "POST", url, encoded, headers)
            response = conn.getresponse()
            if response.status != 200:
                status = {
                    401: Status.DENIED,
                    403: Status.DENIED,
                    404: Status.UNSUPPORTED if extension else Status.INCOMPLETE,
                    409: Status.STALE,
                }.get(response.status, Status.FAILED)
                raise Unverified(
                    status,
                    "service refused request"
                    if response.status != 429
                    else "service throttled",
                )
            limit = MAX_REPLY
            if extension and path in ("screening_inventory", "screened_facts"):
                from .screening import MAX_RESPONSE

                limit = MAX_RESPONSE
            raw = response.read(limit + 1)
            check(len(raw) <= limit, "response exceeded bound")
            if response.getheader("Content-Length"):
                check(
                    len(raw) == int(response.getheader("Content-Length")),
                    "short response",
                )
            return json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError, RecursionError):
            raise Unverified(
                Status.FAILED, "invalid or unavailable local response"
            ) from None
        finally:
            conn.close()
