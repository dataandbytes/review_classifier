"""DEMO ONLY: a stand-in sign-in provider and a stand-in for Amazon Bedrock.

GET  /authorize                              choose who to be, then return to the review page
POST /oauth/token                            swap the one-time code for a token (PKCE)
GET  /token?sub=ann&roles=reviewer,auditor   a signed token, for anyone who asks
GET  /keys                                   the matching public key
POST /model/{id}/converse                    replays a recorded answer from Gemma 4 E4B, or says "No Issue"

A review containing THROTTLE_ONCE is refused the first time, to show retries.
"""

import base64
import hashlib
import html
import json
import secrets
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "http://stubs:9000"
PAGE_ORIGINS = ("http://127.0.0.1:18080", "http://localhost:18080")
PEOPLE = {"raj": ("reviewer",), "lena": ("reviewer", "auditor"), "ann": ("submitter",)}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = uuid.uuid4().hex  # a new key needs a new ID, or the API keeps using the one it cached
JWK = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": KID, "use": "sig", "alg": "RS256"}
RECORDED = {r["text"]: json.loads(r["raw_response"]) for r in json.loads(
    Path("/evaluation/predictions_gemma-4-e4b.json").read_text(encoding="utf-8"))["results"]}
NO_ISSUE = {"primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
            "root_cause": "Unknown", "severity": "None", "sentiment": "Neutral", "has_property_damage": False,
            "confidence": 0.0, "reasoning": "[Stand-in] No model read this review."}
throttled = set()
codes = {}


def make_token(sub: str, roles) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": "review-api", "sub": sub, "iat": now, "exp": now + 3600, "roles": list(roles)}
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID})


def recorded_answer(prompt: str) -> dict:
    found = next((a for text, a in RECORDED.items() if text in prompt), None)
    return {**found, "reasoning": f"[Recorded from Gemma 4 E4B] {found['reasoning']}"} if found else NO_ISSUE


class Handler(BaseHTTPRequestHandler):
    def send(self, data: bytes, status: int = 200, **headers):
        self.send_response(status)
        origin = self.headers.get("Origin")
        if origin in PAGE_ORIGINS:
            headers["Access-Control-Allow-Origin"] = origin
        for name, value in {"Content-Length": str(len(data)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def reply(self, body: dict, status: int = 200, **headers):
        self.send(json.dumps(body).encode(), status, **{"Content-Type": "application/json",
                                                       "x-amzn-RequestId": f"stub-{uuid.uuid4()}", **headers})

    def authorize(self, query: dict):
        target = urlsplit(query.get("redirect_uri", ""))
        if f"{target.scheme}://{target.netloc}" not in PAGE_ORIGINS or query.get("code_challenge_method") != "S256":
            return self.reply({"error": "invalid_request"}, 400)
        if query.get("as") in PEOPLE:
            code = secrets.token_urlsafe(16)
            codes[code] = (query["as"], query["code_challenge"], query["redirect_uri"], time.time() + 60)
            back = urlencode({"code": code, "state": query.get("state", "")})
            return self.send(b"", 302, Location=f"{query['redirect_uri']}?{back}")
        links = "".join(f'<p><a href="?{html.escape(urlencode({**query, "as": name}))}">{name}</a> ({", ".join(roles)})</p>'
                        for name, roles in PEOPLE.items())
        page = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                "<title>Demo sign-in</title><body style='font:18px system-ui;max-width:28rem;margin:15vh auto;padding:0 1rem'>"
                f"<h1>Demo sign-in</h1><p>This stands in for your company's sign-in page. Continue as:</p>{links}")
        self.send(page.encode(), **{"Content-Type": "text/html; charset=utf-8"})

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/keys":
            self.reply({"keys": [JWK]})
        elif url.path == "/token":
            self.reply({"access_token": make_token(query.get("sub", "demo"), query.get("roles", "").split(","))})
        elif url.path == "/authorize":
            self.authorize(query)
        else:
            self.reply({"error": "not found"}, 404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == "/oauth/token":
            return self.swap_code({k: v[0] for k, v in parse_qs(body.decode()).items()})
        request = json.loads(body)
        prompt = request["messages"][0]["content"][0]["text"]
        if "THROTTLE_ONCE" in prompt and prompt not in throttled:
            throttled.add(prompt)
            return self.reply({"message": "Stub throttling"}, 429, **{"x-amzn-ErrorType": "ThrottlingException"})
        tool = request["toolConfig"]["tools"][0]["toolSpec"]
        self.reply({"output": {"message": {"role": "assistant", "content": [
                        {"toolUse": {"toolUseId": "stub", "name": tool["name"], "input": recorded_answer(prompt)}}]}},
                    "stopReason": "tool_use", "usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                    "metrics": {"latencyMs": 1}})

    def swap_code(self, form: dict):
        sub, challenge, redirect_uri, expires = codes.pop(form.get("code"), (None, None, None, 0))
        digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
        proof = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if time.time() > expires or proof != challenge or form.get("redirect_uri") != redirect_uri:
            return self.reply({"error": "invalid_grant"}, 400)
        self.reply({"access_token": make_token(sub, PEOPLE[sub]), "token_type": "Bearer", "expires_in": 3600})

    def log_message(self, *_):
        pass


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
