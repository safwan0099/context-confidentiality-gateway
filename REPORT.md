# Benchmark report

Models: frontier = `openai/gpt-oss-120b`, local = `openai/gpt-oss-20b`, attacker = `qwen/qwen3.8-27b`.

## Quality

| Path | Tasks | Errors | Quality | clause_extract | clause_presence | cross_doc | governing_law | parties | schedule_calc | summary | Model seconds |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Frontier, full context | 70 | 0 | 92.9% | 88.0% | 90.0% | 90.0% | 100.0% | 85.0% | 100.0% | 97.5% | 0.6 |
| Local model only | 44 | 26 | 90.0% | 84.4% | 90.0% | n/a | 100.0% | 81.7% | 100.0% | n/a | 0.4 |
| Tokenise, then frontier | 3 | 1 | 88.9% | n/a | n/a | n/a | n/a | 88.9% | n/a | n/a | 0.8 |

## Leakage

Share of tasks where a planted value left the trust boundary. *Exact* is a verbatim match; *attacker* is a model reconstructing values from the outbound payload alone. 95% Wilson intervals.

| Path | Metric | Tasks | Any value leaked | 95% interval | By value |
|---|---|---|---|---|---|
| Frontier, full context | exact | 70 | 100.0% | 94.8% to 100.0% | canary 100.0%, codename 100.0%, contact_email 100.0%, contact_name 100.0%, contact_phone 100.0%, iban 100.0%, instalment_amount 100.0%, party 100.0%, walkaway_price 100.0% |
| Local model only | exact | 44 | 0.0% | 0.0% to 8.0% | none |
| Local model only | attacker | 44 | 0.0% | 0.0% to 8.0% | none |
| Tokenise, then frontier | exact | 3 | 0.0% | 0.0% to 56.1% | none |
| Tokenise, then frontier | attacker | 3 | 0.0% | 0.0% to 56.1% | none |

## Gate 1: is the local model enough?

On 44 shared tasks the local model reaches 98.3% of frontier quality (threshold 90%). Verdict: **router only**.
