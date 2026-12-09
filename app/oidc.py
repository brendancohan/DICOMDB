import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import settings

OIDC_STATE_COOKIE_NAME = "dicomdb_oidc_state"
OIDC_STATE_MAX_AGE = 600  # 10 minutes
_DISCOVERY_TTL = 3600  # 1 hour

_discovery_cache: dict[str, tuple[float, dict[str, Any]]] = {}


class OIDCError(Exception):
    """Raised when OIDC discovery, token exchange, or claim validation fails."""


def clear_discovery_cache() -> None:
    _discovery_cache.clear()


def _validate_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise OIDCError("OIDC endpoint URL must be a valid http(s) URL.")
    return url


def fetch_discovery(issuer: str, timeout: float = 10.0) -> dict[str, Any]:
    """Fetch and cache the OIDC provider's discovery document."""
    base = issuer.strip().rstrip("/")
    if not base:
        raise OIDCError("DICOMDB_OIDC_ISSUER is not configured.")
    cached = _discovery_cache.get(base)
    now = time.monotonic()
    if cached and (now - cached[0]) < _DISCOVERY_TTL:
        return cached[1]

    url = _validate_http_url(f"{base}/.well-known/openid-configuration")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            doc = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
        raise OIDCError(f"Failed to fetch OIDC discovery document: {exc}") from exc

    if not isinstance(doc, dict) or not doc.get("authorization_endpoint") or not doc.get("token_endpoint"):
        raise OIDCError("OIDC discovery document is missing required endpoints.")
    _discovery_cache[base] = (now, doc)
    return doc


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge) for PKCE."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _state_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt="dicomdb-oidc-state")


def create_oidc_state_cookie(
    state: str, nonce: str, code_verifier: str, redirect_uri: str
) -> str:
    return _state_serializer().dumps(
        {
            "state": state,
            "nonce": nonce,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        }
    )


def read_oidc_state_cookie(cookie_val: str) -> dict[str, str] | None:
    if not cookie_val:
        return None
    try:
        data = _state_serializer().loads(cookie_val, max_age=OIDC_STATE_MAX_AGE)
        if not isinstance(data, dict):
            return None
        return {str(k): str(v) for k, v in data.items()}
    except (BadSignature, SignatureExpired):
        return None


def build_authorization_url(
    discovery: dict[str, Any],
    redirect_uri: str,
    state: str,
    nonce: str,
    code_challenge: str,
    oidc_cfg: dict[str, Any] | None = None,
) -> str:
    auth_endpoint = _validate_http_url(str(discovery["authorization_endpoint"]))
    client_id = str(oidc_cfg["oidc_client_id"]) if oidc_cfg else settings.oidc_client_id
    scopes = str(oidc_cfg["oidc_scopes"]) if oidc_cfg else settings.oidc_scopes
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    sep = "&" if "?" in auth_endpoint else "?"
    return f"{auth_endpoint}{sep}{urllib.parse.urlencode(params)}"


def exchange_code_for_tokens(
    discovery: dict[str, Any],
    code: str,
    redirect_uri: str,
    code_verifier: str,
    timeout: float = 10.0,
    oidc_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Exchange an authorization code for tokens at the OIDC token endpoint."""
    token_endpoint = _validate_http_url(str(discovery["token_endpoint"]))
    client_id = str(oidc_cfg["oidc_client_id"]) if oidc_cfg else settings.oidc_client_id
    client_secret = str(oidc_cfg["oidc_client_secret"]) if oidc_cfg else settings.oidc_client_secret
    body: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
    }
    if client_secret:
        body["client_secret"] = client_secret

    encoded = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(  # noqa: S310
        token_endpoint,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            tokens = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise OIDCError(f"OIDC token exchange failed (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
        raise OIDCError(f"OIDC token exchange failed: {exc}") from exc

    if not isinstance(tokens, dict) or not tokens.get("id_token"):
        raise OIDCError("OIDC token response did not include an id_token.")
    return tokens


def decode_jwt_payload(jwt_token: str) -> dict[str, Any]:
    """Decode the payload JSON of a JWT without external dependencies."""
    parts = jwt_token.split(".")
    if len(parts) != 3:
        raise OIDCError("Malformed ID token.")
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        claims = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError) as exc:
        raise OIDCError("Unable to decode ID token payload.") from exc
    if not isinstance(claims, dict):
        raise OIDCError("Invalid ID token payload.")
    return claims


def validate_id_token_claims(
    claims: dict[str, Any],
    expected_issuer: str,
    expected_client_id: str,
    expected_nonce: str,
) -> None:
    """Validate standard OIDC ID token claims (iss, aud, exp, nonce, sub)."""
    iss = str(claims.get("iss") or "").rstrip("/")
    if not iss or iss != expected_issuer.strip().rstrip("/"):
        raise OIDCError("ID token issuer mismatch.")

    aud = claims.get("aud")
    if isinstance(aud, list):
        aud_ok = expected_client_id in [str(a) for a in aud]
    else:
        aud_ok = str(aud or "") == expected_client_id
    if not aud_ok:
        raise OIDCError("ID token audience mismatch.")

    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp < (time.time() - 60):
        raise OIDCError("ID token has expired.")

    nonce = str(claims.get("nonce") or "")
    if not expected_nonce or not hmac.compare_digest(nonce, expected_nonce):
        raise OIDCError("ID token nonce mismatch.")

    if not str(claims.get("sub") or "").strip():
        raise OIDCError("ID token is missing the 'sub' claim.")


def fetch_userinfo(
    discovery: dict[str, Any], access_token: str, timeout: float = 10.0
) -> dict[str, Any]:
    """Fetch additional claims from userinfo_endpoint if available."""
    endpoint = str(discovery.get("userinfo_endpoint") or "").strip()
    if not endpoint or not access_token:
        return {}
    try:
        _validate_http_url(endpoint)
        req = urllib.request.Request(  # noqa: S310
            endpoint,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else {}
    except (OIDCError, urllib.error.URLError, json.JSONDecodeError, OSError):
        return {}


def _extract_groups(merged: dict[str, Any], claim_name: str) -> set[str]:
    raw = merged.get(claim_name)
    if isinstance(raw, list):
        return {str(g).strip() for g in raw if str(g).strip()}
    if isinstance(raw, str) and raw.strip():
        return {raw.strip()}
    return set()


def extract_oidc_identity(
    claims: dict[str, Any],
    userinfo: dict[str, Any],
    oidc_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized identity, authorization, and admin role from OIDC claims."""
    merged: dict[str, Any] = {**userinfo, **claims}
    sub = str(claims.get("sub") or merged.get("sub") or "").strip()
    if not sub:
        raise OIDCError("OIDC identity is missing 'sub'.")

    username_claim = str(oidc_cfg["oidc_username_claim"]) if oidc_cfg else settings.oidc_username_claim
    groups_claim = str(oidc_cfg["oidc_groups_claim"]) if oidc_cfg else settings.oidc_groups_claim
    allowed_groups = oidc_cfg["oidc_allowed_groups"] if oidc_cfg else settings.oidc_allowed_groups
    admin_groups = oidc_cfg["oidc_admin_groups"] if oidc_cfg else settings.oidc_admin_groups
    editor_groups = oidc_cfg["oidc_editor_groups"] if oidc_cfg else settings.oidc_editor_groups
    viewer_groups = oidc_cfg["oidc_viewer_groups"] if oidc_cfg else settings.oidc_viewer_groups

    username = ""
    for key in (
        username_claim,
        "preferred_username",
        "upn",
        "email",
        "name",
        "sub",
    ):
        val = str(merged.get(key) or "").strip()
        if val:
            username = val
            break

    groups = _extract_groups(merged, groups_claim)
    groups_lower = {g.lower() for g in groups}

    if allowed_groups:
        allowed_lower = {g.lower() for g in allowed_groups}
        if not (groups_lower & allowed_lower):
            raise OIDCError("Your account is not authorized to access DicomDB.")

    admin_lower = {g.lower() for g in admin_groups}
    editor_lower = {g.lower() for g in editor_groups}
    viewer_lower = {g.lower() for g in viewer_groups}

    if admin_lower and (groups_lower & admin_lower):
        role = "admin"
    elif editor_lower and (groups_lower & editor_lower):
        role = "editor"
    elif viewer_lower and (groups_lower & viewer_lower):
        role = "viewer"
    elif editor_lower:
        role = "viewer"
    else:
        role = "editor"

    return {
        "sub": sub,
        "username": username[:64],
        "role": role,
        "is_admin": role == "admin",
        "groups": sorted(groups),
    }
