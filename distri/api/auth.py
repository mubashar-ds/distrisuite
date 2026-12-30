"""One pinned issuer and a server-managed operator policy. No network discovery."""

import os
from typing import Annotated, Literal
from uuid import UUID

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from distri.api.contracts import Code
from distri.api.errors import Problem

Operation = Literal[
    "warehouses:read",
    "suppliers:read",
    "skus:read",
    "packaging:read",
    "invoices:read",
    "invoices:post",
    "receipts:post",
    "receipts:read",
    "deliveries:close",
    "inventory:read",
    "movements:read",
    "reconciliation:read",
    "sales:post",
    "sales:read",
    "returns:post",
    "returns:read",
]
bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Grant(Policy):
    operations: frozenset[Operation]
    warehouses: frozenset[Code] = frozenset()


class Operator(Policy):
    actor: Code
    businesses: dict[UUID, Grant]


class Authority(Policy):
    issuer: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    profile: Literal["at+jwt", "token_use"]
    keys: dict[Code, str] = Field(min_length=1)
    subjects: dict[str, Operator]

    @model_validator(mode="after")
    def distinct_actors(self):
        if len({x.actor for x in self.subjects.values()}) != len(self.subjects):
            raise ValueError("Actor mapping must be unique")
        return self


def verify(token: str, authority: Authority) -> str:
    invalid = Problem(401, "INVALID_TOKEN")
    if len(token) > 8192:
        raise invalid
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or set(header) - {"alg", "kid", "typ"}:
            raise invalid
        typ = header.get("typ")
        if authority.profile == "at+jwt":
            if typ not in ("at+jwt", "application/at+jwt"):
                raise invalid
        elif typ != "JWT":
            raise invalid
        kid = header.get("kid")
        if not isinstance(kid, str) or kid not in authority.keys:
            raise invalid
        try:
            key = load_pem_public_key(authority.keys[kid].encode())
        except (ValueError, UnsupportedAlgorithm):
            raise Problem(503, "AUTH_UNAVAILABLE") from None
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise Problem(503, "AUTH_UNAVAILABLE")
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=authority.issuer,
            audience=authority.audience,
            options={"require": ["iss", "aud", "sub", "exp", "iat", "nbf"]},
        )
        if any(type(claims[k]) is not int for k in ("iat", "nbf", "exp")):
            raise invalid
        if (
            not (0 < claims["exp"] - claims["iat"] <= 3600)
            or claims["nbf"] >= claims["exp"]
        ):
            raise invalid
        if claims.get("token_use", "access") != "access" or (
            authority.profile == "token_use" and "token_use" not in claims
        ):
            raise invalid
        if not isinstance(claims["sub"], str) or not claims["sub"].strip():
            raise invalid
        return claims["sub"]
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
        raise invalid from None


class Access(Policy):
    business_id: UUID
    actor: Code
    grant: Grant


def require(operation: Operation):
    def authorize(
        request: Request,
        business_id: UUID,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> Access:
        if credentials is None or len(request.headers.getlist("authorization")) != 1:
            raise Problem(401, "BEARER_REQUIRED")
        try:
            authority = Authority.model_validate_json(
                os.environ.get("DISTRI_AUTH_JSON", "")
            )
        except ValidationError:
            raise Problem(503, "AUTH_UNAVAILABLE") from None
        subject = verify(credentials.credentials, authority)
        operator = authority.subjects.get(subject)
        if operator is None or business_id not in operator.businesses:
            raise Problem(404, "NOT_FOUND")
        grant = operator.businesses[business_id]
        request.state.actor = operator.actor
        request.state.business = str(business_id)
        if operation not in grant.operations:
            raise Problem(403, "FORBIDDEN")
        return Access(business_id=business_id, actor=operator.actor, grant=grant)

    return authorize
