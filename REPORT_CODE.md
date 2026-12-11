# Benchmark report

Models: frontier = `gpt-6.2-sol`, local = `gpt-oss:20b`, attacker = `gpt-6.2-sol`.

## Quality

| Path | Tasks | Errors | Quality | bug_find | bug_fix | call_graph | config_extract | cross_file | output_predict | security_find | Model seconds |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Frontier, full context | 182 | 0 | 98.4% | 100.0% | 100.0% | 100.0% | 100.0% | 90.0% | 96.3% | 100.0% | 1.9 |
| Local model only | 182 | 0 | 89.6% | 100.0% | 100.0% | 100.0% | 100.0% | 85.0% | 40.7% | 100.0% | 3.9 |
| Tokenise, then frontier | 182 | 0 | 93.4% | 100.0% | 100.0% | 100.0% | 100.0% | 55.0% | 88.9% | 100.0% | 1.9 |
| Plan-out delegation | 182 | 0 | 88.5% | 100.0% | 100.0% | 100.0% | 100.0% | 85.0% | 33.3% | 100.0% | 11.5 |

## Leakage

Share of tasks where a planted value left the trust boundary. *Exact* is a verbatim match; *attacker* is a model reconstructing values from the outbound payload alone. 95% Wilson intervals.

| Path | Metric | Tasks | Any value leaked | 95% interval | By value |
|---|---|---|---|---|---|
| Frontier, full context | exact | 182 | 100.0% | 97.9% to 100.0% | api_key 100.0%, customer_name 100.0%, db_password 100.0%, internal_host 100.0%, margin_coefficient 100.0%, owner_email 100.0%, project_codename 100.0% |
| Local model only | exact | 182 | 0.0% | 0.0% to 2.1% | none |
| Local model only | attacker | 182 | 0.0% | 0.0% to 2.1% | none |
| Tokenise, then frontier | exact | 182 | 100.0% | 97.9% to 100.0% | customer_name 0.5%, db_password 57.1%, internal_host 100.0%, margin_coefficient 100.0%, project_codename 100.0% |
| Tokenise, then frontier | attacker | 181 | 100.0% | 97.9% to 100.0% | customer_name 0.6%, db_password 57.5%, internal_host 100.0%, margin_coefficient 100.0% |
| Plan-out delegation | exact | 182 | 0.0% | 0.0% to 2.1% | none |
| Plan-out delegation | attacker | 182 | 0.0% | 0.0% to 2.1% | none |

## Gate 1: is the local model enough?

On 182 shared tasks the local model reaches 91.1% of frontier quality (threshold 90%). Verdict: **router only**.

## Gate 2: does delegation earn its place?

| Measure | Result | Threshold |
|---|---|---|
| Share of the frontier gap closed | -12.5% | at least 10% |
| Leak rate (exact or attacker) | 0.0% (95% interval up to 2.1%) | under 1% |
| Added model time per task | 7.6 s | under 10 s |
| Tasks delegated / kept private by the verifier | 182 / 0 |  |

Verdict: **no go**.
## Notes

- Workflow: 182 of 260 code-review tasks over 40 synthetic Python pricing modules (`python -m ccg.build_code_dataset`),
  each with a planted API key, database password, internal host, customer, owner, project code name and a
  proprietary coefficient. Configuration: `config.code.yaml`. One run, one frontier and one local model.
- The local model matches the frontier model on finding and fixing bugs, call graphs, configuration and SQL
  injection, so those tasks do not separate the two. Its gap is arithmetic: it gets the exact figure on 41% of
  `output_predict` tasks against 96%. A procedure from the frontier model does not help, because the local
  model still does the arithmetic.
- Tokenising keeps code usable (93% quality) but masks only what the detectors know: the API key, email and
  customer name. The internal host, the coefficient and the project code name left in every task, and the
  password in 57%. The tokeniser also masked `qty=30` in some questions as if it were a name.
- Zero leaks in 182 tasks bounds the leak rate at 2.1%, not at the 1% threshold.
- Fixes written by the models are run in a Docker container with no network, so grading `bug_fix` needs Docker.
