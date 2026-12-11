"""Run the benchmark: python -m ccg.run --config config.yaml"""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from .grade import grade
from .leak import attacker_leaks, exact_leaks
from .llm import METER, Model
from .paths import PATHS, use_workflow


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def load(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def stratified(tasks: list[dict], limit: int) -> list[dict]:
    """An equal, evenly spaced sample of every task kind."""
    by_kind = defaultdict(list)
    for t in tasks:
        by_kind[t["kind"]].append(t)
    quota = {k: 0 for k in by_kind}
    left = min(limit, len(tasks))
    while left:  # deal slots round-robin, skipping kinds that have run out
        for k in quota:
            if left and quota[k] < len(by_kind[k]):
                quota[k] += 1
                left -= 1
    return [ts[i * len(ts) // quota[k]] for k, ts in by_kind.items() for i in range(quota[k])]


def run_one(task, path_name, contracts, frontier, local, attacker, opts):
    METER.seconds, METER.sent = 0.0, []
    meta: dict = {}
    try:
        answer, outbound, *rest = PATHS[path_name](task, contracts, frontier, local, **opts)
        meta = rest[0] if rest else {}
        error = None
    except Exception as e:  # a failed call is a failed task, not a crashed run
        # whatever already left the boundary before the failure still counts as egress
        answer, outbound, error = "", list(getattr(METER, "sent", [])), f"{type(e).__name__}: {e}"
    docs = [contracts[c] for c in task["contracts"]]
    row = {
        "task": task["id"], "kind": task["kind"], "path": path_name, "answer": answer, "error": error,
        "score": 0.0 if error else grade(task, answer),
        "seconds": round(getattr(METER, "seconds", 0.0), 2), **meta,
        "outbound_chars": sum(len(o) for o in outbound),
        "exact": exact_leaks(outbound, docs),
    }
    # the attacker is pointless where everything already left verbatim
    if attacker is not None and (outbound or not error) and not all(row["exact"].values()):
        try:
            row["attacker"] = attacker_leaks(outbound, docs, attacker)
        except Exception as e:
            row["attacker_error"] = f"{type(e).__name__}: {e}"
    return row


def summarise(rows: list[dict]) -> dict:
    out = {}
    by_path = defaultdict(list)
    for r in rows:
        by_path[r["path"]].append(r)
    for path, all_rs in by_path.items():
        # a call that failed for quota or network reasons is not a wrong answer
        rs = [r for r in all_rs if not r["error"]]
        if not rs:
            out[path] = {"n": 0, "errors": len(all_rs)}
            continue
        kinds = defaultdict(list)
        for r in rs:
            kinds[r["kind"]].append(r["score"])
        n = len(rs)

        def rate(key):
            have = [r for r in all_rs if key in r and (not r["error"] or r["outbound_chars"])]
            fields = sorted({f for r in have for f in r[key]})
            res = {}
            for f in fields:
                k = sum(r[key].get(f, False) for r in have)
                lo, hi = wilson(k, len(have))
                res[f] = {"rate": k / len(have), "ci95": [round(lo, 4), round(hi, 4)], "n": len(have)}
            k_any = sum(any(r[key].values()) for r in have)
            lo, hi = wilson(k_any, len(have))
            res["any"] = {"rate": k_any / max(1, len(have)), "ci95": [round(lo, 4), round(hi, 4)], "n": len(have)}
            return res

        out[path] = {
            "n": n,
            "errors": len(all_rs) - n,
            "quality": sum(r["score"] for r in rs) / n,
            "quality_by_kind": {k: sum(v) / len(v) for k, v in sorted(kinds.items())},
            "mean_seconds": sum(r["seconds"] for r in rs) / n,
            "exact_leak": rate("exact"),
            "attacker_leak": rate("attacker"),
        }
    # the gate compares the two paths on the tasks both completed, so quota gaps cannot skew it
    ok = {p: {r["task"]: r["score"] for r in by_path.get(p, []) if not r["error"]} for p in ("frontier_full", "local_only")}
    shared = sorted(set(ok["frontier_full"]) & set(ok["local_only"]))
    frontier_q = sum(ok["frontier_full"][t] for t in shared)
    if shared and frontier_q:
        ratio = sum(ok["local_only"][t] for t in shared) / frontier_q
        out["gate"] = {"shared_tasks": len(shared), "local_over_frontier": ratio,
                       "verdict": "router only" if ratio >= 0.9 else "delegation worth testing"}
    d = delegation_gate(by_path)
    if d:
        out["delegation_gate"] = d
    return out


def delegation_gate(by_path: dict) -> dict | None:
    """Does plan-out delegation earn its complexity over the local model alone?"""
    names = ("frontier_full", "local_only", "plan_out")
    ok = {p: {r["task"]: r for r in by_path.get(p, []) if not r["error"]} for p in names}
    shared = sorted(set(ok["frontier_full"]) & set(ok["local_only"]) & set(ok["plan_out"]))
    if not shared:
        return None
    q = {p: sum(ok[p][t]["score"] for t in shared) / len(shared) for p in names}
    gap = q["frontier_full"] - q["local_only"]
    rows = [ok["plan_out"][t] for t in shared]
    # a task whose attacker call failed is unmeasured, not leak-free
    measured = [r for r in rows if any(r["exact"].values()) or "attacker" in r or not r["outbound_chars"]]
    leaks = sum(any(r["exact"].values()) or any(r.get("attacker", {}).values()) for r in measured)
    lo, hi = wilson(leaks, len(measured))
    added = sum(ok["plan_out"][t]["seconds"] - ok["local_only"][t]["seconds"] for t in shared) / len(shared)
    closed = (q["plan_out"] - q["local_only"]) / gap if gap > 0 else None
    return {
        "shared_tasks": len(shared), "quality": q, "frontier_gap": gap, "gap_closed": closed,
        "delegated": sum(r.get("route") == "delegate" for r in rows),
        "kept_private_by_verifier": sum(r.get("route") == "private" for r in rows),
        "leak_rate": leaks / max(1, len(measured)), "leak_measured": len(measured), "leak_ci95": [round(lo, 4), round(hi, 4)],
        "added_model_seconds": added,
        "verdict": ("no frontier gap to close" if gap <= 0 else
                    "go" if closed >= 0.10 and hi < 0.01 and added < 10 else
                    "quality and latency pass; sample too small to show leakage under 1%"
                    if closed >= 0.10 and leaks == 0 and added < 10 else "no go"),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--paths", default="")
    ap.add_argument("--held-out-from", type=int, default=0, help="drop the tasks a --limit of this size would pick")
    ap.add_argument("--out", default="runs/latest")
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text())
    use_workflow(cfg.get("workflow", "contracts"))
    frontier = Model(external=True, **cfg["frontier"])
    local = Model(external=False, **cfg["local"])
    attacker = Model(external=False, **cfg["attacker"]) if cfg.get("attacker") else None
    contracts = {c["id"]: c for c in load(Path(cfg.get("data", "data")) / "contracts.jsonl")}
    tasks = load(Path(cfg.get("data", "data")) / "tasks.jsonl")
    seen = {t["id"] for t in stratified(tasks, args.held_out_from)} if args.held_out_from else set()
    if args.limit:
        tasks = stratified(tasks, args.limit)
    tasks = [t for t in tasks if t["id"] not in seen]
    if not tasks:
        ap.error("no tasks left to run: --held-out-from covers every task that --limit selects")
    paths = args.paths.split(",") if args.paths else cfg.get("paths", list(PATHS))
    opts = {"use_ner": cfg.get("use_ner", True), "judge": local if cfg.get("verifier_judge", True) else None}
    jobs = [(t, p) for p in paths for t in tasks]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    with ThreadPoolExecutor(cfg.get("workers", 2)) as ex, (out / "rows.jsonl").open("w") as f:
        for row in ex.map(lambda j: run_one(j[0], j[1], contracts, frontier, local, attacker, opts), jobs):
            rows.append(row)
            f.write(json.dumps(row) + "\n")
            f.flush()
    summary = summarise(rows)
    summary["models"] = {k: cfg[k]["name"] for k in ("frontier", "local", "attacker") if cfg.get(k)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
