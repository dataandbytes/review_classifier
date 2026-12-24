"""Single sign-on. Checks tokens from your OpenID Connect provider; this service holds no passwords."""

import os
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from service.settings import https_url, required

ROLES = {
    "submitter": "send reviews and read their own jobs",
    "reviewer": "read all jobs and decide on the review queue",
    "auditor": "read all jobs and check the audit log",
    "admin": "erase a review",
}


@dataclass(frozen=True)
class User:
    subject: str
    roles: frozenset[str]


class TokenVerifier:
    def __init__(self):
        self.issuer = https_url("OIDC_ISSUER")
        self.audience = required("OIDC_AUDIENCE")
        self.roles_claim = os.environ.get("OIDC_ROLES_CLAIM") or "roles"
        self.keys = jwt.PyJWKClient(https_url("OIDC_JWKS_URL"), cache_keys=True, timeout=5)

    def verify(self, token: str) -> User:
        try:
            key = self.keys.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientConnectionError as e:
            raise HTTPException(503, "The sign-in provider cannot be reached") from e
        except (jwt.PyJWKClientError, jwt.InvalidTokenError) as e:
            raise _unauthorized() from e
        try:
            # Fixed algorithms: never trust the one named in the token.
            claims = jwt.decode(token, key, algorithms=["RS256", "ES256"], audience=self.audience, issuer=self.issuer,
                                options={"require": ["exp", "iat", "iss", "aud", "sub"]}, leeway=30)
        except jwt.PyJWTError as e:
            raise _unauthorized() from e
        granted = claims.get(self.roles_claim, [])
        granted = granted.split() if isinstance(granted, str) else granted if isinstance(granted, list) else []
        return User(claims["sub"], frozenset(r for r in granted if r in ROLES))


def browser_sign_in() -> dict | None:
    """Settings for the review page, or None if it is switched off. None of these are secret."""
    if not os.environ.get("OIDC_CLIENT_ID"):
        return None
    return {"client_id": required("OIDC_CLIENT_ID"), "authorize_url": https_url("OIDC_AUTHORIZE_URL"),
            "token_url": https_url("OIDC_TOKEN_URL"), "scope": os.environ.get("OIDC_SCOPES") or "openid"}


def _unauthorized() -> HTTPException:
    return HTTPException(401, "Sign in with a valid token", {"WWW-Authenticate": "Bearer"})


bearer = HTTPBearer(auto_error=False, description="Access token from your sign-in provider")


def current_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> User:
    if not credentials:
        raise _unauthorized()
    user = request.app.state.verifier.verify(credentials.credentials)
    request.state.user = user.subject
    return user


def needs(*roles: str):
    """Allow anyone holding at least one of these roles."""
    def check(user: User = Depends(current_user)) -> User:
        if not user.roles & set(roles):
            raise HTTPException(403, f"This needs one of these roles: {', '.join(roles)}")
        return user
    return check
