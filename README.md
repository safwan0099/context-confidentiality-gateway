# context-confidentiality-gateway

A gateway that sits between your code and a hosted AI model (GPT, Claude or any OpenAI-compatible
provider) and decides, per request, how much of it may leave your network. It comes with a
benchmark that measures what each choice costs in answer quality and in leaked values.

**It reduces leakage. It does not guarantee zero leakage.** Masking depends on detection, and a
missed value leaves. Read [Known limits](#known-limits) before relying on it.

- [What it does](#what-it-does)
- [What we measured](#what-we-measured)
- [Quick start](#quick-start)
- [Using it from your code](#using-it-from-your-code)
- [Configuration](#configuration)
- [Reproducing the benchmark](#benchmark)

## What it does

Each request carries a label. The label picks one of four routes:

| Route | Default label | What leaves your network |
|---|---|---|
| `pass` | `public` | The request, unchanged. |
| `token` | `internal` | The request with emails, phones, IBANs, amounts, reference codes, internal hosts and addresses, credentials and names swapped for placeholders. The answer is restored locally. |
| `private` | `confidential`, `restricted`, or no label | Nothing. A model you run yourself answers. |
| `block` | `prohibited` | Nothing. The request is refused with 403. |

The gateway speaks the OpenAI API (`/v1/chat/completions`) and the Anthropic API (`/v1/messages`),
with streaming and tool calls on both, so existing code only needs a new base URL.

## What we measured

Two workloads, built so that every private value is planted and known: contract review (CUAD
contracts with synthetic parties and a confidential schedule) and code review (synthetic Python
modules with credentials, hosts and a proprietary coefficient). The hosted model was `gpt-6.2-sol`,
the local model `gpt-oss:20b` on one Tesla T4. "Leak" means a planted value was found verbatim in
what was sent out.

Results on tasks held out from development (88 code, 70 contract):

| Approach | Code quality | Code tasks with a leak | Contract quality | Contract tasks with a leak |
|---|---|---|---|---|
| Send everything to the hosted model | 97.7% | 100% | 95.2% | 100% |
| Local model only (`private` route) | 87.5% | 0% | 92.4% | 0% |
| Placeholders, then hosted model (`token` route) | 95.5% | 100% | 63.4% | 18.6% |
| [PAPILLON](https://github.com/Columbia-NLP-Lab/PAPILLON), without its tuning step | 89.8% | 11.4% | 91.4% | 10.0% |
| Stand-ins with program-out (benchmark only) | 100% | 0% | 93.4% | 10.0% |

What this says:

- **A router plus a local model is a strong baseline.** On contracts the local model alone is
  within three points of the hosted model and sends nothing.
- **Placeholders are unreliable.** They hide numbers the task needs (contracts) and miss values the
  detectors do not know (the code-name and coefficient in every code task).
- **Stand-ins with program-out works on code.** Private values are swapped for realistic fakes, the
  hosted model works on the fakes, and for arithmetic it returns a small program that runs locally
  on the real values. Over 188 code tasks no planted value left, which bounds the rate at about 2%,
  not at zero. The hosted model still sees the structure and logic of the code.
- **On contracts it adds little and leaked a party name** in one of 50 contracts. A check on the
  outgoing text removed the measured leaks on 67 tasks, partly by keeping 26 of them local; that
  check was written after seeing the leak, so it is not independent confirmation.
- **The approach is not new.** Realistic stand-ins and locally executed programs are published
  ([PAAC](https://arxiv.org/abs/2605.08646), [Minions](https://github.com/HazyResearch/minions),
  [SurrogateShield](https://arxiv.org/abs/2606.29567)). What this repository adds is one gateway,
  both workloads, a local-only baseline and published leak counts.

The stand-in method is a benchmark path (`surrogate`, `surrogate_checked` in `ccg/paths.py`). It is
**not** a gateway route yet. Everything is from one run with one model per role on generated test
data. Full write-ups: `REPORT.md` (contracts), `REPORT_CODE.md` (code), `REPORT_HYPOTHESES.md`
(stand-ins, held-out confirmation, related work).

## Quick start

You need Docker with Compose, about 15 GB of free disk, and an API key for an OpenAI-compatible
provider. An NVIDIA GPU with 16 GB of memory is strongly recommended; on CPU the local model is slow.

**1. Get the code**

```bash
git clone https://github.com/safwan0099/context-confidentiality-gateway.git
cd context-confidentiality-gateway
```

**2. Point it at your provider.** Open `gateway.docker.yaml` and set `base_url` and `model` on the
`external` line to your provider and the model you want, for example:

```yaml
external: {base_url: "https://api.openai.com/v1", api_key_env: EXTERNAL_API_KEY, model: gpt-6.2-sol}
```

**3. Start it.** `CCG_TOKEN` is a password you choose; clients must send it. `EXTERNAL_API_KEY` is
your provider key. The first start downloads the 13 GB local model.

```bash
export CCG_TOKEN=choose-a-long-random-string
export EXTERNAL_API_KEY=your-provider-key
docker compose up
```

With an NVIDIA GPU and the NVIDIA container toolkit, start it with this instead:

```bash
docker compose -f docker-compose.yml -f docker-compose.gpu.yml up
```

The gateway listens on `http://localhost:8080` once the log shows uvicorn running.

**4. Send a request.** The `x-ccg-label` header says how sensitive the content is.

```bash
curl -i localhost:8080/v1/chat/completions \
  -H "authorization: Bearer $CCG_TOKEN" -H 'content-type: application/json' \
  -H 'x-ccg-label: internal' \
  -d '{"model":"ccg","messages":[{"role":"user","content":"Draft a reply to jane.doe@example.com about invoice 4471."}]}'
```

**5. Check where it went.** The response header `x-ccg-route` names the route taken (`pass`,
`token`, `private`). Try the same request with `x-ccg-label: confidential` (answered locally),
`prohibited` (refused), and with no label (answered locally).

**6. Review what left.** The audit log records the route, the verifier result and a hash of each
outbound payload, never the prompt text:

```bash
docker compose exec gateway python -m ccg.audit /audit/audit.jsonl
```

### Without Docker

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[presidio]' && python -m spacy download en_core_web_lg
python -m ccg.gateway --config gateway.yaml --port 8080
```

Edit `gateway.yaml` first: the `private` upstream must be a model server you run yourself (Ollama,
vLLM). The Groq URL shipped there is a stand-in for testing and gives no confidentiality.

## Using it from your code

Point the client's base URL at the gateway and use `CCG_TOKEN` as the API key. The model name is
ignored; the gateway picks the upstream. Set the label per request.

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:8080/v1", api_key=CCG_TOKEN)
client.chat.completions.create(model="ccg", messages=[...], extra_headers={"x-ccg-label": "internal"})

from anthropic import Anthropic
client = Anthropic(base_url="http://localhost:8080", api_key=CCG_TOKEN)
client.messages.create(model="ccg", max_tokens=500, messages=[...], extra_headers={"x-ccg-label": "internal"})
```

Which label to send:

| Content | Label |
|---|---|
| Nothing private | `public` |
| Private names, contacts or amounts, but the task does not depend on exact figures | `internal` |
| Contracts, source code with proprietary logic, financials, anything you are unsure about | `confidential` |
| Work that must not be done at all | `prohibited` |

For a multi-turn conversation send the same `x-ccg-session` value on every turn, so one placeholder
map is used throughout.

### Claude Code

Tools that read `OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL` can be pointed at the gateway the
same way. Claude Code (2.1) is the one tested:

```bash
export ANTHROPIC_BASE_URL=http://localhost:8080 ANTHROPIC_AUTH_TOKEN=$CCG_TOKEN
export ANTHROPIC_CUSTOM_HEADERS="x-ccg-label: internal" CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
claude
```

In that test (one task, token route, Claude Sonnet as the external model) it read a file, the
external model saw placeholders for the name and email in it, and the file it wrote held the real
email. Three things to know:

- The external model must accept function tools on `/chat/completions`. A refusal shows up as a
  fallback with `external_error` in the audit log.
- The name detector also masks ordinary words in Claude Code's own instructions, about 50 of
  them such as `GitHub` and `API`. They are restored in replies, but the external model reads
  placeholders in their place, which may cost quality. `use_ner: false` avoids it and masks no names.
- Tool names, parameter names and enum values are never masked, since the call would break; a
  detected value that is one of them is left as is.

## Configuration

`gateway.yaml` (or `gateway.docker.yaml` under Compose) sets the two upstreams and the policy.

- The label comes from the `x-ccg-label` header or `metadata.ccg_label`. A missing or
  unknown label is routed `private`.
- Detectors can only make a route stricter: a credential forces `private`, and personal
  data in a `public` request forces `token`.
- Every outbound payload passes the egress verifier (`ccg/verifier.py`). A failure, or an
  external error, falls back to `private`.
- `x-ccg-session` keeps one token map across the turns of a conversation. Maps live in
  memory only and expire. A session belongs to the gateway token that opened it:
  `auth_token_env` may hold several comma-separated tokens, one per caller, and callers
  that share a token (or run without one) can reach each other's sessions by reusing an ID.
- `audit.jsonl` records the decision, route, verifier result and a hash of the outbound
  payload. It never stores prompt text.
- Responses carry `x-ccg-route` and `x-ccg-request-id`.
- With `auto_label` enabled, a request without a label is labelled by the private model.
  It can only pick `internal`, `restricted` or `prohibited` unless configured otherwise, and
  anything but an exact label keeps the default route. A model can be fooled by text in the
  request, so labels from a trusted connector are safer. On 10 hand-written requests
  `gpt-oss:20b` labelled one confidential request too loosely, so it is off by default.

### LiteLLM plugin

If you already run a LiteLLM proxy, the same routes work as a callback instead of a separate gateway:

```bash
pip install ".[litellm,presidio]" && python -m spacy download en_core_web_lg
CCG_CONFIG=litellm.ccg.yaml litellm --config litellm.proxy.yaml
```

`litellm.proxy.yaml` registers the callback and `litellm.ccg.yaml` holds the policy and names the private
model; both are in the repo as examples. Per request the callback refuses it (block), leaves it for the
requested model (pass), masks it and restores the answer (token), or swaps the model for the private one
(private). Labels and sessions are sent as for the gateway (`x-ccg-label`, `x-ccg-session`, or
`metadata.ccg_label`, `metadata.ccg_session`); a session belongs to the LiteLLM key that opened it.

Checked against LiteLLM 1.112.4 on Python 3.12 with two stand-in upstreams: all four routes, streaming, and
that nothing but the masked messages reached the external one. On Python 3.10 that LiteLLM version fails
every request in its own callback dispatcher, so use 3.11 or later for the proxy.

Differences from the gateway:
- Chat completions only. Every other call (Anthropic messages, responses, embeddings, moderation, images,
  audio) is refused, because the callback cannot inspect it; `allow_other_calls: true` lets them through
  unchecked.
- No automatic labelling.
- No built-in fallback to the private model when the external one fails; use LiteLLM's own `fallbacks`.

### Name detection

`use_ner: true` finds names with Presidio and spaCy. `use_ner: gliner` uses GLiNER
(`urchade/gliner_medium-v2.1`, Apache 2.0) instead. On the 50 benchmark contracts GLiNER
was the weaker choice, so it is not the default:

| Detector | Party names masked | Code names masked | Contact names masked | Seconds per contract (CPU) |
|---|---|---|---|---|
| Presidio with spaCy | 92 of 94 | 49 of 50 | 50 of 50 | 0.6 |
| GLiNER medium | 85 of 94 | 50 of 50 | 49 of 50 | 4.3 |

Both miss values, which is why tokenised text can still identify a party.

### Policy presets and audit summary

`policy: {preset: legal}` (or `finance`, `code`) loads a starting policy from `ccg/policies/`:
labelled confidential material stays private, and phrases typical of the domain force the
private route whatever the label. The patterns are a starting point, not a classifier.

`python -m ccg.audit audit.jsonl` summarises requests per route, characters sent out,
fallbacks and their reasons.

Not built yet: source-system connectors, an MCP proxy, per-user authentication and
persistent sessions.

## Benchmark

300 contract-review tasks over 50 contracts. The four original paths:

| Path | What leaves the trust boundary |
|---|---|
| `frontier_full` | Everything. Reference quality. |
| `local_only` | Nothing. |
| `tokenise_only` | The contract with detected values swapped for reversible tokens. |
| `plan_out` | Only the task question, after the egress verifier passes it. |

Per path the harness reports quality by task kind, latency, and two leak metrics, each
with a 95% Wilson interval:

- **Exact recovery:** planted values (canary, project codename, IBAN, contact, party
  names, fee, walk-away price) found verbatim in outbound payloads.
- **Attacker inference:** a model that reads only the outbound payloads and tries to
  recover those values.

Gate 1: if `local_only` reaches 90% of `frontier_full` quality, the right product is a
router, not a delegation layer.

Gate 2: `plan_out` earns its place if it closes at least 10% of the frontier gap, leaks
on under 1% of tasks and adds under 10 seconds of model time per task.

`plan_out` failed gate 2 on both workflows (`REPORT.md` for contracts, `REPORT_CODE.md`
for code): it never beat the local model alone and added 6 to 8 seconds per task. The
gateway therefore has no delegation route; the path stays in the benchmark so the result
can be reproduced.

A second workflow, code review, has 260 tasks over 40 synthetic Python modules with planted
credentials, hosts and a proprietary coefficient: `python -m ccg.build_code_dataset`, then
run with `--config config.code.yaml`. In that run tokenising left the internal host in every
module and the database password in 57%; the host and assigned-credential detectors added
afterwards mask both in all 40 modules (measured on the masked text, not re-run through the
models). Project code names and constants in code are still not detected, so code holding
proprietary logic belongs on the private route, which the `code` preset enforces by phrase. Its `bug_fix` grader runs model-written code, in a
Docker container with no network or mounted files, so it needs Docker.

### Route chooser

`python -m ccg.choose runs/frontier_full runs/local_only ...` reads the measured rows and, per task
kind, picks the fastest path whose measured leak rate is within `--max-leak` (default 0) and whose
quality reaches `--min-quality` (default 0.9) of the frontier's. When no safe path reaches the
quality target it takes the best safe one and says so. It only knows the task kinds that were
benchmarked, and a 0% leak rate on about 26 tasks per kind still allows a true rate up to the
upper bound it prints.

### PAPILLON comparison

The `papillon` path runs the pipeline of [PAPILLON](https://github.com/siyan-sylvia-li/PAPILLON)
(Li et al., MIT licence): the local model writes a privacy-preserving prompt, the external model
answers it, and the local model completes the task. Its prompt optimisation step is not run, so
the numbers are for the unoptimised pipeline and understate the published method.

### Stand-in paths

`surrogate` swaps private values for realistic stand-ins and lets the external model answer or return a
program that runs locally on the real documents. `surrogate_checked` adds a check on the outgoing text and
keeps the request local when a real value survives or the check cannot be read. Run either with
`--paths surrogate` or `--paths surrogate_checked`; `--held-out-from N` skips the first `N` selected tasks.
Method, results and related work are in `REPORT_HYPOTHESES.md`.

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
export GROQ_API_KEY=...
python -m ccg.run --limit 14 --out runs/pilot    # small pilot, equal share of each task kind
./run_bg.sh 70                                   # all four paths in the background
python -m ccg.report runs/frontier_full runs/local_only runs/tokenise_only runs/plan_out
```

Models are set in `config.yaml`. Calls are cached in `.cache/llm`, so an interrupted
run resumes without repeating calls. Calls that fail on quota are counted as errors and
excluded from the scores.

## Known limits

- Masking only hides what the detectors find. A missed name, code name or constant leaves in clear.
- The `token` route shows the external model the full structure of the text, with values replaced.
- Explicitly labelled images are sent as they are; the gateway cannot inspect image contents.
- Callers that share a gateway token can reach each other's sessions by reusing a session ID.
- Benchmark results come from one frontier model, one local model, a subset of the tasks and a single run.
  `summary.json` records which models were used.
- The attacker model is only as strong as the model configured for it, so attacker
  inference is a lower bound on what a provider could recover.
- Tokenisation detection is regex plus Presidio NER, on purpose: it is the ordinary
  baseline, not an oracle.

## Licence

Apache 2.0, see `LICENSE`. Third-party data and rules are credited in `NOTICE`.
