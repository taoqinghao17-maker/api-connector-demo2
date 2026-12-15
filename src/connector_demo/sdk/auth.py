"""Shared authentication objects. Credentials may be injected into any request part."""
import base64
import math
import threading
import time
from dataclasses import dataclass

from .http import RequestSpec


class AuthProvider:
    def apply(self, request, ctx):
        raise NotImplementedError


class HeaderTokenAuth(AuthProvider):
    def __init__(self, token, *, header="Authorization", prefix=""):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Missing authentication token")
        self.token, self.header, self.prefix = token, header, prefix

    def apply(self, request, ctx):
        return request.with_headers({self.header: self.prefix + self.token})


class BearerTokenAuth(HeaderTokenAuth):
    def __init__(self, token):
        super().__init__(token, prefix="Bearer ")


class BasicAuth(HeaderTokenAuth):
    def __init__(self, username, password):
        value = base64.b64encode(f"{username}:{password}".encode()).decode()
        super().__init__(value, prefix="Basic ")


class ApiKeyAuth(AuthProvider):
    def __init__(self, name, value, *, location="header"):
        if location not in {"header", "query", "json", "form"}:
            raise ValueError("API key location must be header, query, json, or form")
        self.name, self.value, self.location = name, value, location

    def apply(self, request, ctx):
        value = {self.name: self.value}
        if self.location == "header":
            return request.with_headers(value)
        if self.location == "query":
            return request.with_params(value)
        if self.location == "json":
            return request.with_json_fields(value)
        result = request.clone()
        result.data = dict(result.data or {}, **value)
        return result


@dataclass(frozen=True)
class Token:
    value: str
    expires_in: float = 3600


class RefreshingTokenAuth(AuthProvider):
    def __init__(self, *, refresh_margin=30):
        if (type(refresh_margin) not in (int, float) or not math.isfinite(refresh_margin)
                or refresh_margin < 0):
            raise ValueError("refresh_margin must be a finite nonnegative number")
        self._lock = threading.Lock()
        self._token = None
        self._expires_at = 0
        self.refresh_margin = refresh_margin

    def fetch_token(self, ctx):
        raise NotImplementedError

    def apply_token(self, request, token):
        return request.with_headers({"Authorization": "Bearer " + token.value})

    def invalidate(self):
        with self._lock:
            self._expires_at = 0

    def apply(self, request, ctx):
        with self._lock:
            if self._token is None or time.monotonic() >= self._expires_at:
                token = self.fetch_token(ctx)
                if not isinstance(token, Token) or not isinstance(token.value, str) or not token.value.strip() or type(token.expires_in) not in (int, float) or not math.isfinite(token.expires_in) or token.expires_in <= 0:
                    raise ValueError("fetch_token() must return a valid Token")
                self._token = token
                self._expires_at = time.monotonic() + token.expires_in - min(self.refresh_margin, token.expires_in / 2)
            token = self._token
        return self.apply_token(request, token)


class OAuth2RefreshTokenAuth(RefreshingTokenAuth):
    def __init__(self, token_url, *, client_id, client_secret, refresh_token, refresh_margin=30):
        super().__init__(refresh_margin=refresh_margin)
        self.token_url = token_url
        self.form = {"grant_type": "refresh_token", "client_id": client_id,
                     "client_secret": client_secret, "refresh_token": refresh_token}

    def fetch_token(self, ctx):
        response = ctx.http.send(RequestSpec(method="POST", url=self.token_url, data=self.form, auth=None))
        data = response.json()
        if data.get("refresh_token") and data["refresh_token"] != self.form["refresh_token"]:
            raise RuntimeError("Rotating refresh tokens require secure persistent credential storage, which this demo does not implement")
        return Token(data["access_token"], float(data.get("expires_in", 3600)))
