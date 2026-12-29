"""In-memory test issuer. Signing keys never leave the test process."""

import json
import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


class Identities:
    def __init__(self, a, b):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = (
            self.key.public_key()
            .public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode()
        )
        grant = {
            "operations": [
                "warehouses:read",
                "suppliers:read",
                "skus:read",
                "packaging:read",
                "invoices:read",
                "invoices:post",
            ],
            "warehouses": ["A"],
        }
        self.policy = {
            "issuer": "https://issuer.invalid",
            "audience": "purchasing",
            "keys": {"one": public},
            "profile": "at+jwt",
            "subjects": {
                "buyer": {"actor": "buyer-1", "businesses": {str(a): grant}},
                "other": {"actor": "buyer-2", "businesses": {str(b): grant}},
                "peer": {"actor": "buyer-3", "businesses": {str(a): grant}},
                "viewer": {
                    "actor": "reader",
                    "businesses": {
                        str(a): {"operations": ["warehouses:read"], "warehouses": ["A"]}
                    },
                },
            },
        }

    @property
    def environment(self):
        return {"DISTRI_AUTH_JSON": json.dumps(self.policy)}

    def headers(self, sub="buyer", *, headers=None, omit=(), signing_key=None, **extra):
        now = int(time.time())
        claims = {
            "iss": self.policy["issuer"],
            "aud": "purchasing",
            "sub": sub,
            "iat": now,
            "nbf": now,
            "exp": now + 300,
            **extra,
        }
        for name in omit:
            claims.pop(name)
        token = jwt.encode(
            claims,
            signing_key or self.key,
            algorithm="RS256",
            headers={"typ": "at+jwt", "kid": "one", **(headers or {})},
        )
        return {"Authorization": "Bearer " + token}
