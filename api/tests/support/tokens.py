"""JWT factory for API tests: valid tokens and every broken variant in validation_plan.md §C2."""

from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


@dataclass
class RsaKey:
    """A locally generated RSA key pair standing in for an Entra ID signing key."""

    kid: str
    private_pem: bytes
    public_pem: bytes

    @classmethod
    def generate(cls, kid: str | None = None) -> "RsaKey":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private_pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        public_pem = key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return cls(kid=kid or uuid.uuid4().hex[:16], private_pem=private_pem, public_pem=public_pem)

    def jwk(self) -> dict[str, Any]:
        public_key = serialization.load_pem_public_key(self.public_pem)
        data = json.loads(RSAAlgorithm.to_jwk(public_key))
        data.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return data


@dataclass
class TokenFactory:
    """Signs tokens for one environment.

    local: HS256 with ``secret``; ``sub`` is the user id.
    azure: RS256 with ``rsa_key``; ``oid`` is the user id; ``tid`` must match the tenant.
    """

    audience: str
    issuer: str
    secret: str | None = None
    rsa_key: RsaKey | None = None
    tenant_id: str | None = None
    extra_claims: dict[str, Any] = field(default_factory=dict)

    # -- valid ---------------------------------------------------------------------------
    def claims(
        self,
        user_id: str = "user_a",
        *,
        roles: list[str] | None = None,
        exp_in_s: int = 3600,
        nbf_in_s: int = 0,
        aud: str | None = None,
        iss: str | None = None,
        tid: str | None = None,
    ) -> dict[str, Any]:
        now = int(time.time())
        c: dict[str, Any] = {
            "iss": iss or self.issuer,
            "aud": aud or self.audience,
            "iat": now,
            "nbf": now + nbf_in_s,
            "exp": now + exp_in_s,
            "sub": user_id,
        }
        if self.rsa_key is not None:
            c["oid"] = user_id
            c["tid"] = tid or self.tenant_id
        if roles:
            c["roles"] = roles
        c.update(self.extra_claims)
        return c

    def sign(self, claims: dict[str, Any]) -> str:
        if self.rsa_key is not None:
            return jwt.encode(claims, self.rsa_key.private_pem, algorithm="RS256", headers={"kid": self.rsa_key.kid})
        assert self.secret, "TokenFactory needs a secret (local) or rsa_key (azure)"
        return jwt.encode(claims, self.secret, algorithm="HS256")

    def valid(self, user_id: str = "user_a", **kw: Any) -> str:
        return self.sign(self.claims(user_id, **kw))

    def admin(self, user_id: str = "admin_user", **kw: Any) -> str:
        return self.valid(user_id, roles=["Admin"], **kw)

    # -- broken variants (JWT-02 .. JWT-11) ------------------------------------------------
    def expired(self, user_id: str = "user_a", seconds_ago: int = 120) -> str:
        return self.valid(user_id, exp_in_s=-seconds_ago, nbf_in_s=-3600)

    def not_yet_valid(self, user_id: str = "user_a", seconds_ahead: int = 600) -> str:
        return self.valid(user_id, nbf_in_s=seconds_ahead)

    def wrong_audience(self, user_id: str = "user_a") -> str:
        return self.valid(user_id, aud="api://some-other-api")

    def wrong_issuer(self, user_id: str = "user_a") -> str:
        return self.valid(user_id, iss="https://login.example.invalid/other-tenant/v2.0")

    def wrong_tenant(self, user_id: str = "user_a") -> str:
        return self.valid(user_id, tid="00000000-0000-0000-0000-00000000dead")

    def bad_signature(self, user_id: str = "user_a") -> str:
        token = self.valid(user_id)
        head, payload, sig = token.split(".")
        flipped = ("A" if sig[0] != "A" else "B") + sig[1:]
        return f"{head}.{payload}.{flipped}"

    def alg_none(self, user_id: str = "user_a") -> str:
        header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
        payload = _b64url(json.dumps(self.claims(user_id)).encode())
        return f"{header}.{payload}."

    def hs256_with(self, key: str | bytes, user_id: str = "user_a") -> str:
        """Algorithm confusion (JWT-10): an HS256 token signed with e.g. the RSA public key."""
        return jwt.encode(self.claims(user_id), key, algorithm="HS256")

    def unknown_kid(self, user_id: str = "user_a") -> str:
        other = RsaKey.generate(kid="unknown-kid")
        return jwt.encode(self.claims(user_id), other.private_pem, algorithm="RS256", headers={"kid": other.kid})

    @staticmethod
    def malformed() -> str:
        return "this.is-not-a-jwt"
