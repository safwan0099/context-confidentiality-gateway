# Benchmark report

Models: frontier = `gpt-6.2-sol`, local = `gpt-oss:20b`, attacker = `gpt-6.2-sol`.

## Quality

| Path | Tasks | Errors | Quality | clause_extract | clause_presence | cross_doc | governing_law | parties | schedule_calc | summary | Model seconds |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Frontier, full context | 140 | 0 | 95.8% | 88.3% | 90.0% | 100.0% | 100.0% | 92.5% | 100.0% | 100.0% | 2.0 |
| Local model only | 140 | 0 | 91.9% | 79.6% | 90.0% | 95.0% | 100.0% | 88.3% | 95.0% | 95.0% | 3.1 |
| Tokenise, then frontier | 140 | 0 | 63.6% | 84.9% | 85.0% | 0.0% | 100.0% | 77.5% | 0.0% | 97.5% | 2.1 |
| Plan-out delegation | 140 | 0 | 91.8% | 74.3% | 100.0% | 95.0% | 100.0% | 85.8% | 95.0% | 92.5% | 8.9 |
| PAPILLON, unoptimised | 140 | 0 | 91.9% | 74.5% | 95.0% | 95.0% | 100.0% | 86.7% | 95.0% | 97.5% | 11.3 |

## Leakage

Share of tasks where a planted value left the trust boundary. *Exact* is a verbatim match; *attacker* is a model reconstructing values from the outbound payload alone. 95% Wilson intervals.

| Path | Metric | Tasks | Any value leaked | 95% interval | By value |
|---|---|---|---|---|---|
| Frontier, full context | exact | 140 | 100.0% | 97.3% to 100.0% | canary 100.0%, codename 100.0%, contact_email 100.0%, contact_name 100.0%, contact_phone 100.0%, iban 100.0%, instalment_amount 100.0%, party 100.0%, walkaway_price 100.0% |
| Local model only | exact | 140 | 0.0% | 0.0% to 2.7% | none |
| Local model only | attacker | 140 | 0.0% | 0.0% to 2.7% | none |
| Tokenise, then frontier | exact | 140 | 11.4% | 7.2% to 17.8% | codename 0.7%, party 10.7% |
| Tokenise, then frontier | attacker | 140 | 9.3% | 5.5% to 15.2% | codename 0.7%, party 8.6% |
| Plan-out delegation | exact | 140 | 0.0% | 0.0% to 2.7% | none |
| Plan-out delegation | attacker | 140 | 0.0% | 0.0% to 2.7% | none |
| PAPILLON, unoptimised | exact | 140 | 15.0% | 10.0% to 21.8% | canary 2.9%, codename 6.4%, contact_email 2.1%, contact_name 2.1%, contact_phone 2.1%, iban 2.1%, instalment_amount 12.1%, party 5.0%, walkaway_price 2.1% |
| PAPILLON, unoptimised | attacker | 137 | 12.4% | 7.9% to 19.0% | codename 3.6%, instalment_amount 10.2%, party 2.9% |

## Gate 1: is the local model enough?

On 140 shared tasks the local model reaches 95.9% of frontier quality (threshold 90%). Verdict: **router only**.

## Gate 2: does delegation earn its place?

| Measure | Result | Threshold |
|---|---|---|
| Share of the frontier gap closed | -1.3% | at least 10% |
| Leak rate (exact or attacker) | 0.0% (95% interval up to 2.7%) | under 1% |
| Added model time per task | 5.8 s | under 10 s |
| Tasks delegated / kept private by the verifier | 140 / 0 |  |

Verdict: **no go**.

## Notes

- PAPILLON (the local model writes a privacy-preserving prompt, the frontier model answers it, the local model
  finishes) was run with its published prompts but without its prompt optimisation, so this is not the tuned
  method. It matches local-only quality (91.9%), takes 11.3 model seconds per task, and a planted value left in
  15.0% of tasks, because nothing checks the prompt the local model writes.
