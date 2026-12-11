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
| Tokenise, then frontier | attacker | 182 | 99.5% | 97.0% to 99.9% | customer_name 0.5%, db_password 57.1%, internal_host 99.5%, margin_coefficient 96.2% |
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
