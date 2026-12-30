"""Per-workspace signing key. Visitors never receive a business token."""

import json
import time
from uuid import UUID

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from demo.server import MANAGE

ACTOR = "manager"
WAREHOUSES = ["A", "B"]
LIFETIME = 300


class Issuer:
    def __init__(self, business: UUID):
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._token, self._renew = "", 0.0
        self.claims = {
            "iss": f"https://{business}.workspace.invalid",
            "aud": f"workspace-{business}",
            "sub": ACTOR,
        }
        public = self._key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        grant = {"operations": MANAGE, "warehouses": WAREHOUSES}
        self.policy = json.dumps(
            {
                "issuer": self.claims["iss"],
                "audience": self.claims["aud"],
                "profile": "at+jwt",
                "keys": {"workspace": public.decode()},
                "subjects": {
                    ACTOR: {"actor": ACTOR, "businesses": {str(business): grant}}
                },
            }
        )

    def authorization(self) -> str:
        now = time.time()
        if now >= self._renew:
            issued = int(now)
            self._token = jwt.encode(
                self.claims | {"iat": issued, "nbf": issued, "exp": issued + LIFETIME},
                self._key,
                algorithm="RS256",
                headers={"typ": "at+jwt", "kid": "workspace"},
            )
            self._renew = now + LIFETIME / 2
        return "Bearer " + self._token
