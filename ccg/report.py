"""Merge run directories into one summary and a Markdown report:
python -m ccg.report runs/frontier_full runs/local_only runs/tokenise_only runs/plan_out --out REPORT.md"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .run import load, summarise

LABEL = {"frontier_full": "Frontier, full context", "local_only": "Local model only",
         "tokenise_only": "Tokenise, then frontier", "plan_out": "Plan-out delegation",
         "papillon": "PAPILLON, unoptimised", "papillon_checked": "PAPILLON with egress check",
          "papillon_gated": "PAPILLON with egress check and local reader", "surrogate": "Stand-ins, program-out"}


def pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def table(header: list[str], rows: list[list[str]]) -> str:
    return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] +
                     ["| " + " | ".join(r) + " |" for r in rows])


def render(s: dict, models: dict) -> str:
    paths = [p for p in LABEL if p in s and s[p].get("n")]
    kinds = sorted({k for p in paths for k in s[p]["quality_by_kind"]})
    out = ["# Benchmark report", "",
           "Models: " + ", ".join(f"{role} = `{name}`" for role, name in models.items()) + ".", "",
           "## Quality", "",
           table(["Path", "Tasks", "Errors", "Quality", *kinds, "Model seconds"],
                 [[LABEL[p], str(s[p]["n"]), str(s[p]["errors"]), pct(s[p]["quality"]),
                   *[pct(s[p]["quality_by_kind"].get(k)) for k in kinds], f"{s[p]['mean_seconds']:.1f}"] for p in paths]),
           "", "## Leakage", "",
           "Share of tasks where a planted value left the trust boundary. *Exact* is a verbatim match; "
           "*attacker* is a model reconstructing values from the outbound payload alone. 95% Wilson intervals.", ""]
    rows = []
    for p in paths:
        for metric in ("exact_leak", "attacker_leak"):
            m = s[p].get(metric) or {}
            if "any" not in m or not m["any"]["n"]:
                continue
            fields = [f"{f} {pct(v['rate'])}" for f, v in m.items() if f != "any" and v["rate"] > 0]
            ci = m["any"]["ci95"]
            rows.append([LABEL[p], metric.split("_")[0], str(m["any"]["n"]), pct(m["any"]["rate"]),
                         f"{pct(ci[0])} to {pct(ci[1])}", ", ".join(fields) or "none"])
    out += [table(["Path", "Metric", "Tasks", "Any value leaked", "95% interval", "By value"], rows), ""]
    if "gate" in s:
        g = s["gate"]
        out += ["## Gate 1: is the local model enough?", "",
                f"On {g['shared_tasks']} shared tasks the local model reaches {pct(g['local_over_frontier'])} "
                f"of frontier quality (threshold 90%). Verdict: **{g['verdict']}**.", ""]
    if "delegation_gate" in s:
        d = s["delegation_gate"]
        out += ["## Gate 2: does delegation earn its place?", "",
                table(["Measure", "Result", "Threshold"], [
                    ["Share of the frontier gap closed", pct(d["gap_closed"]), "at least 10%"],
                    ["Leak rate (exact or attacker)", f"{pct(d['leak_rate'])} (95% interval up to {pct(d['leak_ci95'][1])})", "under 1%"],
                    ["Added model time per task", f"{d['added_model_seconds']:.1f} s", "under 10 s"],
                    ["Tasks delegated / kept private by the verifier", f"{d['delegated']} / {d['kept_private_by_verifier']}", ""],
                ]), "", f"Verdict: **{d['verdict']}**.", ""]
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", default="REPORT.md")
    args = ap.parse_args()
    rows, models = [], {}
    for run in args.runs:
        if (Path(run) / "rows.jsonl").exists():
            rows += load(Path(run) / "rows.jsonl")
        if (Path(run) / "summary.json").exists():
            models.update(json.loads((Path(run) / "summary.json").read_text()).get("models", {}))
    summary = summarise(rows)
    Path(args.out).write_text(render(summary, models))
    Path(args.out).with_suffix(".json").write_text(json.dumps({**summary, "models": models}, indent=2))
    print(render(summary, models))


if __name__ == "__main__":
    main()
