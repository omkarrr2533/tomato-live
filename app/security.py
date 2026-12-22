import hmac
import re
import time
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


class Problem(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def require(condition, status, code, message):
    if not condition:
        raise Problem(status, code, message)


@dataclass(frozen=True)
class Actor:
    id: UUID
    role: str
    exp: int

    def check(self, role, owner=None):
        if self.role == "admin":
            return
        require(self.role == role and (owner is None or self.id == owner),
                403, "forbidden", "This action belongs to a different actor")


def issue(settings, actor_id, role):
    now = int(time.time())
    return jwt.encode(
        {"sub": str(actor_id), "role": role, "iat": now, "exp": now + 86400,
         "iss": "tomato-live", "aud": "tomato-api"},
        settings.jwt_key, algorithm="HS256",
    )


def authenticate(request: Request, credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]):
    try:
        claims = jwt.decode(
            credentials.credentials if credentials else "", request.app.state.settings.jwt_key,
            algorithms=["HS256"], audience="tomato-api", issuer="tomato-live",
            options={"require": ["sub", "role", "exp", "iat"]},
        )
        return Actor(UUID(claims["sub"]), claims["role"], claims["exp"])
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
        raise Problem(401, "unauthorized", "A valid bearer token is required") from None


User = Annotated[Actor, Depends(authenticate)]


def verify_signature(raw: bytes, header: str, secret: str):
    match = re.fullmatch(r"t=([0-9]{1,12}),\s*v1=([a-fA-F0-9]{64})", header)
    if not match or abs(time.time() - int(match[1])) > 300:
        raise Problem(401, "bad_signature", "Missing, invalid or stale signature")
    expected = hmac.digest(secret.encode(), match[1].encode() + b"." + raw, "sha256")
    require(hmac.compare_digest(expected, bytes.fromhex(match[2])),
            401, "bad_signature", "Invalid webhook signature")
