# context-confidentiality-gateway

Benchmark harness and gateway for a context-preserving AI confidentiality layer.

The question this repo answers first: on contract review, does anything beat simply
keeping sensitive work on a self-hosted model? Phase 1 measures the baselines. The
gateway and delegation paths are added only if the baselines leave a gap worth closing.

## Phase 1: benchmark harness

300 contract-review tasks over 50 contracts, each run through three paths:

| Path | What leaves the trust boundary |
|---|---|
| `frontier_full` | Everything. Reference quality. |
| `local_only` | Nothing. |
| `tokenise_only` | The contract with detected values swapped for reversible tokens. |

Per path the harness reports quality by task kind, latency, and two leak metrics, each
with a 95% Wilson interval:

- **Exact recovery:** planted values (canary, project codename, IBAN, contact, party
  names, fee, walk-away price) found verbatim in outbound payloads.
- **Attacker inference:** a model that reads only the outbound payloads and tries to
  recover those values.

Gate: if `local_only` reaches 90% of `frontier_full` quality, the right product is a
router, not a delegation layer.

### Data

Contracts come from [CUAD v1](https://www.atticusprojectai.org/cuad) (The Atticus
Project, CC BY 4.0). `ccg/build_dataset.py` replaces the real party names with synthetic
ones and appends a synthetic confidential schedule, so every sensitive value is planted
and known. `data/contracts.jsonl` and `data/tasks.jsonl` are the generated output.

Task kinds: `parties`, `governing_law`, `clause_presence`, `clause_extract`,
`schedule_calc`, `summary`, `cross_doc`. All graders are deterministic (`ccg/grade.py`).

### Run

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,presidio]' && python -m spacy download en_core_web_lg
python -m ccg.build_dataset          # rebuilds data/ from CUAD
pytest -q
export GEMINI_API_KEY=... GROQ_API_KEY=...
python -m ccg.run --limit 14 --out runs/pilot    # small pilot
python -m ccg.run --out runs/full
```

Models are set in `config.yaml`. Calls are cached in `.cache/llm`, so an interrupted
run resumes without repeating calls. Calls that fail on quota are counted as errors and
excluded from the scores.

### Known limits

- The model roles are free-tier stand-ins; `summary.json` records which models were used.
- The attacker model is only as strong as the model configured for it, so attacker
  inference is a lower bound on what a provider could recover.
- Tokenisation detection is regex plus Presidio NER, on purpose: it is the ordinary
  baseline, not an oracle.
