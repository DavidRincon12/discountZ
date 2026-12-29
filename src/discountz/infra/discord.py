"""Cliente mínimo de un webhook de Discord (ADR 0025).

La URL del webhook es la llave para publicar en el canal: nunca se registra ni aparece en `repr` o
en los errores, que solo llevan códigos cortos.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection

from pydantic import SecretStr

from discountz.domain.errors import DiscordError, DiscordOff, DiscordRejected, SourceError
from discountz.infra.http import HttpClient

MAX_CONTENT = 2000
SUPPRESS_EMBEDS = 1 << 2
SUPPRESS_NOTIFICATIONS = 1 << 12
_URL_RE = re.compile(r"https://discord\.com/api/webhooks/\d+/[\w-]+", re.ASCII)
_ROUTE_RE = re.compile(r"\s*#?(\w+)\s*[=:]?\s*(https:\S+)\s*")
_WAIT = {"wait": "true"}  # sin él, Discord no avisa si no guardó el mensaje


def parse_routes(text: str, allowed: Collection[str]) -> tuple[dict[str, SecretStr], int]:
    """Líneas `canal url` del secreto → webhook de cada canal, y cuántas no se entendieron."""
    routes: dict[str, SecretStr] = {}
    lines = [line for line in text.splitlines() if line.strip()]
    for line in lines:
        m = _ROUTE_RE.fullmatch(line)
        if m and (name := m[1].lower()) in allowed and _URL_RE.fullmatch(m[2]):
            routes[name] = SecretStr(m[2])
    return routes, len(lines) - len(routes)


class DiscordWebhook:
    def __init__(self, url: SecretStr, http: HttpClient) -> None:
        self._url = url
        self._http = http

    def send(self, content: str, png: bytes | None, *, silent: bool) -> None:
        url = self._url.get_secret_value().strip()
        if not _URL_RE.fullmatch(url):
            raise DiscordOff("bad_url")
        payload: dict[str, object] = {
            "content": content,
            "allowed_mentions": {"parse": []},
            "flags": SUPPRESS_EMBEDS | (SUPPRESS_NOTIFICATIONS if silent else 0),
        }
        try:
            if png is None:
                resp = self._http.request("POST", url, params=_WAIT, json=payload)
            else:
                resp = self._http.request(
                    "POST",
                    url,
                    params=_WAIT,
                    data={"payload_json": json.dumps(payload, ensure_ascii=False)},
                    files={"files[0]": ("oferta.png", png, "image/png")},
                )
        except SourceError as exc:
            raise DiscordError(exc.code) from None
        if resp.status in (200, 204):
            return
        code = f"http_{resp.status}"
        if resp.status in (400, 413):
            raise DiscordRejected(code)
        if resp.status in (401, 403, 404):
            raise DiscordOff(code)
        raise DiscordError(code)
