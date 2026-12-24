"""DEMO ONLY: a stand-in sign-in provider and a stand-in for Amazon Bedrock.

GET  /token?sub=ann&roles=reviewer,auditor   a signed token, for anyone who asks
GET  /keys                                   the matching public key
POST /model/{id}/converse                    always answers "No Issue"

A review containing THROTTLE_ONCE is refused the first time, to show retries.
"""

import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "http://stubs:9000"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = uuid.uuid4().hex  # a new key needs a new ID, or the API keeps using the one it cached
JWK = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())), "kid": KID, "use": "sig", "alg": "RS256"}
throttled = set()


class Handler(BaseHTTPRequestHandler):
    def reply(self, body: dict, status: int = 200, **headers):
        data = json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(data)),
                            "x-amzn-RequestId": f"stub-{uuid.uuid4()}", **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/keys":
            self.reply({"keys": [JWK]})
        elif url.path == "/token":
            now = int(time.time())
            claims = {"iss": ISSUER, "aud": "review-api", "sub": query.get("sub", "demo"), "iat": now, "exp": now + 3600,
                      "roles": query.get("roles", "").split(",")}
            self.reply({"access_token": jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID})})
        else:
            self.reply({"error": "not found"}, 404)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = request["messages"][0]["content"][0]["text"]
        if "THROTTLE_ONCE" in prompt and prompt not in throttled:
            throttled.add(prompt)
            return self.reply({"message": "Stub throttling"}, 429, **{"x-amzn-ErrorType": "ThrottlingException"})
        tool = request["toolConfig"]["tools"][0]["toolSpec"]
        answer = {"primary_category": "Positive Experience", "issue_type": "No Issue", "component": "System/Unit",
                  "root_cause": "Unknown", "severity": "None", "sentiment": "Neutral", "has_property_damage": False,
                  "confidence": 0.0, "reasoning": "STUB: no model read this review"}
        self.reply({"output": {"message": {"role": "assistant", "content": [
                        {"toolUse": {"toolUseId": "stub", "name": tool["name"], "input": answer}}]}},
                    "stopReason": "tool_use", "usage": {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0},
                    "metrics": {"latencyMs": 1}})

    def log_message(self, *_):
        pass


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
