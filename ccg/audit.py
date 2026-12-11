"""Summarise the gateway audit log: python -m ccg.audit audit.jsonl"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def summarise(records: list[dict]) -> str:
    routes = Counter(r["route"] for r in records)
    # characters are counted under the route that sent them, even if the request then fell back to private
    out = [f"{len(records)} requests", "", "Route      Answered  Characters sent out"]
    for route in ("pass", "token", "delegate", "private", "block"):
        chars = sum(r.get("outbound_chars", 0) for r in records if r["decided_route"] == route)
        out.append(f"{route:<10} {routes[route]:>8}  {chars:>19}")
    moved = Counter((r["decided_route"], r["route"]) for r in records if r["decided_route"] != r["route"])
    if moved:
        out += ["", "Fell back after the decision:"] + [f"  {a} -> {b}: {n}" for (a, b), n in moved.most_common()]
    reasons = Counter(x for r in records for x in r.get("reasons", []))
    out += ["", "Why (a request can have several reasons):"] + [f"  {k}: {n}" for k, n in reasons.most_common()]
    failed = [r for r in records if r.get("verifier") and not r["verifier"]["ok"]]
    if failed:
        why = Counter(x.split(":")[0] for r in failed for x in r["verifier"]["reasons"])
        out += ["", f"Verifier stopped {len(failed)} outbound payloads:"] + [f"  {k}: {n}" for k, n in why.most_common()]
    errors = Counter(r.get("status") for r in records if r.get("status", 200) not in (200, 403))
    if errors:
        out += ["", "Upstream errors: " + ", ".join(f"{k} x{n}" for k, n in errors.items())]
    return "\n".join(out)


if __name__ == "__main__":
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "audit.jsonl")
    print(summarise([json.loads(l) for l in path.read_text().splitlines() if l.strip()]))
