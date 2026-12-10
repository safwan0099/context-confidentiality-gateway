"""Run the benchmark: python -m ccg.run --config config.yaml"""
from __future__ import annotations

import argparse
import json
import math
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from .grade import grade
from .leak import attacker_leaks, exact_leaks
from .llm import Model
from .paths import PATHS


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


def run_one(task, path_name, contracts, frontier, local, attacker, opts):
    t0 = time.time()
    try:
        answer, outbound = PATHS[path_name](task, contracts, frontier, local, **opts)
        error = None
    except Exception as e:  # a failed call is a failed task, not a crashed run
        answer, outbound, error = "", [], f"{type(e).__name__}: {e}"
    docs = [contracts[c] for c in task["contracts"]]
    row = {
        "task": task["id"], "kind": task["kind"], "path": path_name, "answer": answer, "error": error,
        "score": 0.0 if error else grade(task, answer),
        "seconds": round(time.time() - t0, 2),
        "outbound_chars": sum(len(o) for o in outbound),
        "exact": exact_leaks(outbound, docs),
    }
    # the attacker is pointless where everything already left verbatim
    if attacker is not None and not error and not all(row["exact"].values()):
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
            have = [r for r in rs if key in r]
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
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--paths", default="")
    ap.add_argument("--out", default="runs/latest")
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text())
    frontier = Model(external=True, **cfg["frontier"])
    local = Model(external=False, **cfg["local"])
    attacker = Model(external=False, **cfg["attacker"]) if cfg.get("attacker") else None
    contracts = {c["id"]: c for c in load(Path(cfg.get("data", "data")) / "contracts.jsonl")}
    tasks = load(Path(cfg.get("data", "data")) / "tasks.jsonl")
    if args.limit:
        step = max(1, len(tasks) // args.limit)
        tasks = tasks[::step][: args.limit]
    paths = args.paths.split(",") if args.paths else cfg.get("paths", list(PATHS))
    opts = {"use_ner": cfg.get("use_ner", True)}
    jobs = [(t, p) for p in paths for t in tasks]
    with ThreadPoolExecutor(cfg.get("workers", 2)) as ex:
        rows = list(ex.map(lambda j: run_one(j[0], j[1], contracts, frontier, local, attacker, opts), jobs))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "rows.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    summary = summarise(rows)
    summary["models"] = {k: cfg[k]["name"] for k in ("frontier", "local", "attacker") if cfg.get(k)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
