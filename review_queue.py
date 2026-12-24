#!/usr/bin/env python3
"""
Human review of classifier results.

  list     show items waiting for review
  show     show one item in full
  decide   confirm an item, or override its labels with a reason
  export   merge decisions into a results file
  stats    backlog, override rate and failure rate
  verify   check the audit log for tampering
  purge    delete review text from the queue
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from governance import DEFAULT_DB, GovernanceError, Store, now, sha256
from privacy import redact
from reviews import use_utf8_output

PRIORITY = ["classification failed", "Critical severity", "property damage", "1-star rating", "random sample"]


def cmd_list(store, args):
    items = [i for i in store.items() if args.all or not i["decision"]]
    items.sort(key=lambda i: (min(PRIORITY.index(r) for r in i["reasons"]), i["item_id"]))
    for i in items:
        r, status = i["result"], i["decision"]["decision"] if i["decision"] else "pending"
        print(f"{i['item_id']:5d}  {status:10s} {str(r['severity']):9s} {str(r['issue_type']):20s} "
              f"{i['review_id']:14s} {r['title'][:36]:36s}  {', '.join(i['reasons'])}")
    print(f"\n{len(items)} items")


def cmd_show(store, args):
    i = store.item(args.item)
    r = i["result"]
    print(f"Item {i['item_id']} · review {i['review_id']} · run {i['run_id']}")
    print(f"Why it is here: {', '.join(i['reasons'])}\n\n{r['rating'] or '?'}★  {r['title']}\n{r['text']}\n")
    for name, values in i["labels"].items():
        print(f"  {name:20s} {str(r[name]):22s} options: {', '.join(map(str, values))}")
    print(f"\nModel's reasoning: {r['reasoning']}")
    for o in r["overrides"]:
        print(f"Changed by rules: {o['field']} from {o['llm']} to {o['final']} ({o['reason']})")
    if r["error"]:
        print(f"Error: {r['error']}")
    if d := i["decision"]:
        print(f"\nDecision: {d['decision']} by {d['reviewer']} at {d['at']}. {d['reason']}")


def parse_changes(pairs: list[str]) -> dict:
    changes = {}
    for pair in pairs:
        name, found, value = pair.partition("=")
        if not found:
            raise GovernanceError(f"Write changes as field=value, not '{pair}'")
        if name == "has_property_damage":
            value = {"true": True, "yes": True, "false": False, "no": False}.get(value.lower(), value)
        changes[name.strip()] = value
    return changes


def cmd_decide(store, args):
    changes = {} if args.confirm else parse_changes(args.set)
    d = store.decide(args.item, changes, redact(args.reason)[0], args.revise)
    print(f"✓ Item {args.item} {d['decision']} by {store.actor}")


def cmd_export(store, args):
    raw = Path(args.results).read_bytes()
    data = json.loads(raw)
    store.verify()
    run_id = data.get("metadata", {}).get("run_id")
    run = next((e["details"] for e in store.events("run_finished") if e["details"]["run_id"] == run_id), None)
    if not run:
        raise GovernanceError("This results file has no matching run in the audit log")
    if run["output_sha256"] != sha256(raw):
        raise GovernanceError("This results file was changed after the run finished")

    decisions = store.decisions()
    for position, r in enumerate(data["results"]):
        d = decisions.get((run_id, position))
        if d:
            r.update({field: change["to"] for field, change in d["changes"].items()})
            r.update(review_status=d["decision"], reviewer=d["reviewer"], reviewed_at=d["at"], review_reason=d["reason"])
    counts = Counter(r["review_status"] for r in data["results"])
    data["metadata"] |= {"exported_at": now(), "review_status_counts": dict(counts)}
    body = json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")
    Path(args.output).write_bytes(body)
    store.record("results_exported", {"run_id": run_id, "output": Path(args.output).name, "output_sha256": sha256(body),
                                      "review_status_counts": dict(counts)})
    print(f"✓ Saved {args.output}: " + ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in counts.items()))
    if counts["pending"]:
        print(f"⚠️  {counts['pending']} results are still waiting for review")
        return 2


def cmd_stats(store, args):
    runs = [e["details"] for e in store.events("run_finished")]
    total = sum(r["total_reviews"] for r in runs)
    not_ok = sum(r["status_counts"]["fallback"] + r["status_counts"]["failed"] for r in runs)
    started = len(store.events("run_started"))
    items = store.items()
    pending = [i for i in items if not i["decision"]]
    print(f"Runs: {len(runs)} finished, {started - len(runs)} started but not finished")
    print(f"Reviews: {total}, of which the LLM failed on {not_ok}")
    print(f"Queue: {len(pending)} pending" + (f", oldest from {min(i['created_at'] for i in pending)}" if pending else ""))
    decided = [i for i in items if i["decision"]]
    print("Overridden by people, by reason for review:")
    for reason in PRIORITY:
        group = [i for i in decided if reason in i["reasons"]]
        if group:
            overridden = sum(i["decision"]["decision"] == "overridden" for i in group)
            print(f"   {reason:22s} {overridden} of {len(group)}")
    if not decided:
        print("   nothing decided yet")
    print("The random sample shows how often results that skip review are wrong.")


def cmd_verify(store, args):
    count, head = store.verify()
    print(f"✓ {count} audit entries, chain intact\nLatest hash: {head}")
    if args.expect:
        hashes = {r["hash"] for r in store.db.execute("SELECT hash FROM audit")}
        if args.expect not in hashes:
            raise GovernanceError("The hash you kept is not in this log. Entries were removed or rewritten")
        print("✓ The hash you kept is in this log")


def cmd_purge(store, args):
    count = store.purge(args.older_than, args.review_id)
    print(f"✓ Deleted {count} queue items. Results files and exports still contain the text: delete those separately")


def main() -> int:
    use_utf8_output()
    parser = argparse.ArgumentParser(description="Review classifier results and check the audit log",
                                     epilog="Exit codes: 0 ok, 1 error, 2 exported with reviews still pending.")
    parser.add_argument("--db", default=DEFAULT_DB, help=f"Governance database (default: {DEFAULT_DB})")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, func, text):
        sub = commands.add_parser(name, help=text, description=text)
        sub.set_defaults(func=func)
        return sub

    add("list", cmd_list, "Show items waiting for review").add_argument("--all", action="store_true", help="Include decided items")
    add("show", cmd_show, "Show one item in full").add_argument("item", type=int)
    decide = add("decide", cmd_decide, "Confirm an item or override its labels")
    decide.add_argument("item", type=int)
    choice = decide.add_mutually_exclusive_group(required=True)
    choice.add_argument("--confirm", action="store_true", help="The labels are right")
    choice.add_argument("--set", nargs="+", metavar="FIELD=VALUE", help='For example: --set severity=Critical "issue_type=Crack/Break"')
    decide.add_argument("--reason", default="", help="Required for an override")
    decide.add_argument("--revise", action="store_true", help="Replace an earlier decision. Both stay in the audit log")
    export = add("export", cmd_export, "Merge decisions into a results file")
    export.add_argument("results")
    export.add_argument("-o", "--output", required=True)
    add("stats", cmd_stats, "Show backlog, override rate and failure rate")
    add("verify", cmd_verify, "Check the audit log").add_argument("--expect", metavar="HASH", help="A hash you kept from an earlier check")
    purge = add("purge", cmd_purge, "Delete review text from the queue")
    which = purge.add_mutually_exclusive_group(required=True)
    which.add_argument("--older-than", type=int, metavar="DAYS", help="Decided items older than this")
    which.add_argument("--review-id", help="Every item for this review, for an erasure request")
    args = parser.parse_args()

    if not Path(args.db).is_file():
        print(f"❌ No governance database at {args.db}. Run classifier.py first", file=sys.stderr)
        return 1
    store = Store(args.db)
    try:
        return args.func(store, args) or 0
    except (OSError, ValueError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
