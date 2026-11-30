"""Minimal Zerodha Kite Connect v3 REST client (login, holdings, MF holdings, positions)."""

import hashlib
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import httpx

from backend.app.config import get_settings

KITE_API = "https://api.kite.trade"
KITE_LOGIN = "https://kite.zerodha.com/connect/login"


class ZerodhaError(Exception):
    pass


class ZerodhaNotConfigured(ZerodhaError):
    pass


class ZerodhaSessionExpired(ZerodhaError):
    """Kite access tokens expire daily (~6 AM IST); the user must log in again."""


def extract_request_token(text: str) -> str:
    """Accept a bare request_token or the full redirect URL and return the token."""
    text = text.strip()
    if "request_token=" in text:
        qs = parse_qs(urlparse(text).query)
        if qs.get("request_token"):
            return qs["request_token"][0]
        return text.split("request_token=", 1)[1].split("&", 1)[0]
    return text


class ZerodhaClient:
    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        access_token: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.zerodha_api_key).strip()
        self.api_secret = (api_secret if api_secret is not None else settings.zerodha_api_secret).strip()
        self.access_token = access_token
        self._transport = transport
        if not (self.api_key and self.api_secret):
            raise ZerodhaNotConfigured("ZERODHA_API_KEY / ZERODHA_API_SECRET are not set")

    @property
    def login_url(self) -> str:
        return f"{KITE_LOGIN}?v=3&api_key={self.api_key}"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=KITE_API, timeout=20.0, transport=self._transport,
                                 headers={"X-Kite-Version": "3"})

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {}
        if self.access_token:
            headers["Authorization"] = f"token {self.api_key}:{self.access_token}"
        async with self._client() as c:
            resp = await c.request(method, path, headers=headers, **kwargs)
        try:
            body = resp.json()
        except ValueError:
            raise ZerodhaError(f"Kite returned non-JSON response (HTTP {resp.status_code})")
        if resp.status_code != 200 or body.get("status") != "success":
            msg = body.get("message", f"HTTP {resp.status_code}")
            if body.get("error_type") == "TokenException" or resp.status_code == 403:
                raise ZerodhaSessionExpired(msg)
            raise ZerodhaError(msg)
        return body["data"]

    async def exchange_request_token(self, request_token: str) -> Dict[str, Any]:
        checksum = hashlib.sha256((self.api_key + request_token + self.api_secret).encode()).hexdigest()
        data = await self._request(
            "POST", "/session/token",
            data={"api_key": self.api_key, "request_token": request_token, "checksum": checksum},
        )
        self.access_token = data["access_token"]
        return data

    async def holdings(self) -> List[Dict[str, Any]]:
        """Demat holdings: equities AND ETFs."""
        return await self._request("GET", "/portfolio/holdings")

    async def mf_holdings(self) -> List[Dict[str, Any]]:
        return await self._request("GET", "/mf/holdings")

    async def mf_sips(self) -> List[Dict[str, Any]]:
        """Mutual fund SIPs set up on Coin (amount, day, status, next instalment)."""
        return await self._request("GET", "/mf/sips")

    async def positions(self) -> Dict[str, List[Dict[str, Any]]]:
        return await self._request("GET", "/portfolio/positions")
