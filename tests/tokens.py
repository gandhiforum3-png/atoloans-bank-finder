"""Test tokens: a local ES256 key standing in for Hydra's, and its JWKS."""
import json
import time

import httpx
import jwt
from atoloans_auth_client import TokenVerifier
from cryptography.hazmat.primitives.asymmetric import ec

ISSUER = "http://hydra.test"
KEY = ec.generate_private_key(ec.SECP256R1())
_JWK = {**json.loads(jwt.algorithms.ECAlgorithm.to_jwk(KEY.public_key())), "kid": "test", "alg": "ES256", "use": "sig"}
DEALER = "DLR-000001"


def verifier(audience: str) -> TokenVerifier:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"keys": [_JWK]}))
    return TokenVerifier(issuer=ISSUER, audience=audience, transport=transport)


def sign(**claims) -> str:
    now = int(time.time())
    base = {"iss": ISSUER, "iat": now, "nbf": now, "exp": now + 300, "jti": f"j{now}"}
    base.update(claims)
    return jwt.encode({k: v for k, v in base.items() if v is not None}, KEY, algorithm="ES256", headers={"kid": "test"})


def service_token(client="dealer-hub", scopes=("softpull:run", "creditreports:read"), aud="atoloans-bank-finder", **kw) -> str:
    return sign(sub=client, client_id=client, scp=list(scopes), aud=[aud], **kw)


def dealer_token(dealer=DEALER, aud="atoloans-dealer-api", roles=("dealer",), **kw) -> str:
    claims = {"sub": dealer, "client_id": "dealer-web", "typ": "dealer", "dealer_id": dealer, "roles": list(roles),
              "aud": [aud], "scp": ["openid", "email"], **kw}
    return sign(**claims)


def customer_token(sub="7", aud="atoloans-api", **kw) -> str:
    return sign(sub=sub, client_id="customer-web", typ="customer", email="jane@example.com", aud=[aud], scp=["openid"], **kw)


def dealer_headers(dealer=DEALER, service=None) -> dict:
    """What dealer-hub sends when acting for a dealer."""
    return {"Authorization": f"Bearer {service or service_token()}", "X-Dealer-Access-Token": dealer_token(dealer)}
