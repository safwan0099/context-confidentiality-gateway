#!/bin/sh
# Runs the benchmark paths in the background, one lane per model budget. Resumable: answers are cached.
# usage: ./run_bg.sh [limit]
n=${1:-70}
lane() {
  for p in "$@"; do
    .venv/bin/python -m ccg.run --paths "$p" --limit "$n" --out "runs/$p" > "runs/$p.log" 2>&1
  done
}
mkdir -p runs
(lane frontier_full tokenise_only) < /dev/null > /dev/null 2>&1 &
(lane local_only plan_out) < /dev/null > /dev/null 2>&1 &
