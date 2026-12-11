"""Pick a route per task kind from measured results: python -m ccg.choose runs/code_frontier runs/code_local_only ...

For each task kind it keeps the paths whose measured leak rate is within --max-leak, and among those takes the
fastest one whose quality reaches --min-quality of the frontier's on the tasks of that kind both completed. When none reaches it, the
best-scoring safe path is taken and marked. It reads rows.jsonl, so it only knows the kinds that were benchmarked.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path

from .report import LABEL, pct, table
from .run import load, wilson

ROUTE = {"frontier_full": "pass", "tokenise_only": "token", "local_only": "private"}


def _leaked(row: dict) -> bool | None:
    """None when the task's leakage was not measured."""
    if any(row["exact"].values()):
        return True
    if "attacker" in row:
        return any(row["attacker"].values())
    # nothing sent and an answer given is a clean task; a task that failed before sending measured nothing
    return False if not row["outbound_chars"] and not row["error"] else None


def choose(rows: list[dict], min_quality: float = 0.9, max_leak: float = 0.0) -> list[dict]:
    cells = defaultdict(list)
    seen = set()
    for r in rows:
        if (r["path"], r["task"]) in seen:  # two runs of one task would make the choice depend on their order
            raise ValueError(f"task {r['task']} appears twice for path {r['path']}; pass one run per path")
        seen.add((r["path"], r["task"]))
        cells[r["kind"], r["path"]].append(r)
    out = []
    for kind in sorted({k for k, _ in cells}):
        stats = {}
        for (k, path), rs in cells.items():
            if k != kind:
                continue
            measured = [x for x in map(_leaked, rs) if x is not None]  # a failed task may still have leaked
            rs = [r for r in rs if not r["error"]]
            if not rs:
                continue
            stats[path] = {"path": path, "n": len(rs), "quality": sum(r["score"] for r in rs) / len(rs),
                           "scores": {r["task"]: r["score"] for r in rs},
                           "seconds": sum(r["seconds"] for r in rs) / len(rs),
                           "leak": sum(measured) / len(measured) if measured else None,
                           "leak_upper": wilson(sum(measured), len(measured))[1] if measured else None}
        front = stats.get("frontier_full")
        target = min_quality * front["quality"] if front else None

        def keeps_quality(s: dict) -> bool:
            """Compared with the frontier on the tasks both completed, so a path cannot pass on an easier subset."""
            if front is None:
                return True
            both = s["scores"].keys() & front["scores"].keys()
            return bool(both) and (sum(s["scores"][t] for t in both)
                                   >= min_quality * sum(front["scores"][t] for t in both))

        safe = [s for s in stats.values() if s["leak"] is not None and s["leak"] <= max_leak]
        good = [s for s in safe if keeps_quality(s)]
        pick = min(good, key=lambda s: s["seconds"]) if good else max(safe, key=lambda s: s["quality"]) if safe else None
        out.append({"kind": kind, "target": target, "pick": pick, "meets_quality": bool(good), "paths": stats})
    return out


def render(choices: list[dict]) -> str:
    rows = []
    for c in choices:
        p = c["pick"]
        if p is None:
            rows.append([c["kind"], "none", "", "", "", "", "", "no path within the leak limit"])
            continue
        name = LABEL.get(p["path"], p["path"])
        route = ROUTE.get(p["path"], "benchmark only")
        rows.append([c["kind"], name, route, pct(p["quality"]), pct(c["target"]),
                     f"{pct(p['leak'])} (up to {pct(p['leak_upper'])})", f"{p['seconds']:.1f}",
                     "" if c["meets_quality"] else "below the quality target"])
    return table(["Task kind", "Chosen path", "Gateway route", "Quality", "Target", "Leak rate (95% upper)",
                  "Model seconds", "Note"], rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--min-quality", type=float, default=0.9, help="share of frontier quality to keep")
    ap.add_argument("--max-leak", type=float, default=0.0, help="highest measured leak rate to accept")
    args = ap.parse_args()
    rows = [r for run in args.runs for r in load(Path(run) / "rows.jsonl")]
    print(render(choose(rows, args.min_quality, args.max_leak)))


if __name__ == "__main__":
    main()
