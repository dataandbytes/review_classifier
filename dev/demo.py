"""DEMO ONLY: walk through the running demo stack with the 100 synthetic reviews.

Runs inside the stubs container. See README.md for the command.
"""

import csv
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlencode

API, STUBS = "http://api:8000", "http://stubs:9000"
SAMPLE = Path(__file__).parent.parent / "samples" / "quillmere_air_fryer_reviews.csv"


def call(method, url, token=None, body=None, **headers):
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=20) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def sign_in(name, roles):
    return call("GET", f"{STUBS}/token?{urlencode({'sub': name, 'roles': roles})}")[1]["access_token"]


def expect(name, actual, wanted):
    print(f"{'ok  ' if actual == wanted else 'FAIL'} {name}: {actual}")
    if actual != wanted:
        raise SystemExit(1)


with open(SAMPLE, encoding="utf-8-sig", newline="") as f:
    rows = list(csv.DictReader(f))
reviews = [{"id": r["review_id"], "title": r["title"], "text": r["text"],
            "rating": float(r["rating"]) if r["rating"] else None, "date": r["date"]} for r in rows]
reviews[5]["text"] += " THROTTLE_ONCE"  # the stand-in refuses this one the first time

ann, raj, eve, amy = (sign_in(*u) for u in [("ann", "submitter"), ("raj", "reviewer"), ("eve", "auditor"), ("amy", "admin")])
body = {"profile": "quillmere_air_fryer", "reviews": reviews}
key = {"Idempotency-Key": uuid.uuid4().hex}

expect("no token is refused", call("GET", f"{API}/v1/queue")[0], 401)
expect("a submitter cannot open the review queue", call("GET", f"{API}/v1/queue", ann)[0], 403)
status, job = call("POST", f"{API}/v1/jobs", ann, body, **key)
expect("job accepted", status, 202)
expect("sending it twice returns the same job", call("POST", f"{API}/v1/jobs", ann, body, **key)[1]["job_id"], job["job_id"])

url, start = f"{API}/v1/jobs/{job['job_id']}", time.time()
while (state := call("GET", url, ann)[1])["status"] != "finished" and time.time() - start < 90:
    time.sleep(1)
print("".join(f"     problem: {e}\n" for e in state["retry_errors"]), end="")
expect("job", state["status"], "finished")
expect("outcomes (one was throttled, then retried)", state["llm_status_counts"], {"ok": len(reviews)})
print(f"     took {time.time() - start:.0f}s, {state['waiting_for_review']} waiting for a person")

waiting = call("GET", f"{API}/v1/queue?limit=200", raj)[1]["items"]
item = next(i for i in waiting if i["run_id"] == job["job_id"] and i["result"]["severity"] != "Critical")
decide = f"{API}/v1/queue/{item['item_id']}/decision"
change = {"changes": {"severity": "Critical"}, "reason": "The model missed a hazard"}
expect("reviewer overrides a label", call("POST", decide, raj, change)[1]["decision"], "overridden")
expect("a second decision is refused", call("POST", decide, raj, {})[0], 409)
expect("another submitter cannot see the job", call("GET", url, sign_in("bob", "submitter"))[0], 404)
expect("admin erases a review", call("POST", f"{API}/v1/erasures", amy, {"review_id": reviews[-1]["id"]})[0], 200)
expect("its text is gone", call("GET", f"{url}/results?offset={len(reviews) - 1}", ann)[1]["results"][0]["status"], "erased")
audit = call("GET", f"{API}/v1/audit/verify", eve)[1]
expect("audit log is intact", audit["intact"], True)
print(f"     {audit['entries']} entries, latest hash {audit['latest_hash']}")
print("\nNow review the rest yourself: http://127.0.0.1:18080 (sign in as raj)")
