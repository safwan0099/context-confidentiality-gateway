# Follow-up: can masking be made to work?

After delegation and PAPILLON both failed to beat the local model (see `REPORT.md` and `REPORT_CODE.md`), four
ideas were tested. Same models as before: frontier and attacker `gpt-6.2-sol`, local `gpt-oss:20b`. One run each.

| | Idea | Path name |
|---|---|---|
| H1 | Run the egress verifier on the prompt PAPILLON's local model writes; mask once, else stay local | `papillon_checked` |
| H2 | The external model returns a program, which runs locally on the real values | `surrogate` |
| H3 | Realistic stand-ins instead of `[[TYPE_N]]` placeholders, swapped back locally | `surrogate` |
| H4 | A local model reads the material first and lists further confidential values (stand-ins path), or reads the outgoing prompt (PAPILLON) | `surrogate`, `papillon_gated` |

H2, H3 and the local reader are combined in one path, so their separate contributions are not measured.

## Stand-ins with program-out (H2 + H3 + H4)

The local model and the detectors find the private values in the material. Each is replaced by a realistic
stand-in of the same kind (a company name by another company name, `USD 875,000` by another round amount, a
host by another host). The external model sees the whole document with stand-ins. It either answers directly, and
the stand-ins in its answer are swapped back, or, when the task needs arithmetic or running code, it returns a
Python program. That program runs in a container with no network, on the real values. If it fails, the local
model answers.

Code review, 100 tasks (94 of them are also in the earlier 182-task sample; the other rows are those 94):

| Path | Quality | Tasks with a leaked value | Code tracing (`output_predict`) |
|---|---|---|---|
| Frontier, full context | 98.9% | 100% | 100% |
| Local model only | 91.5% | 0% | 50% |
| Tokenise, then frontier | 91.5% | 100% | 92% |
| PAPILLON, unoptimised | 89.4% | 11.7% | 42% |
| **Stand-ins, program-out** | **100%** | **0%** | **100%** |

Contract review, 70 tasks (the same 70 for every row):

| Path | Quality | Tasks with a leaked value | Fee calculation (`schedule_calc`) |
|---|---|---|---|
| Frontier, full context | 96.4% | 100% | 100% |
| Local model only | 91.3% | 0% | 100% |
| Tokenise, then frontier | 63.7% | 4.3% | 0% |
| PAPILLON, unoptimised | 92.5% | 20.0% | 100% |
| **Stand-ins, program-out** | **96.4%** | **2.9%** | **100%** |

Routes taken: code 71 direct answers and 29 programs; contracts 50 direct and 20 programs. No program failed
in the final scoring.

### What to hold against this result

- **Tuned on the test set.** The first scoring of this path gave 86.4% on contracts (fee calculation 40%). The
  cause was in swapping values back inside returned programs (`731_000`, a bare `19` for `19 percent`), which was
  fixed after looking at the failing tasks, and the stored external answers were re-scored. The reported numbers
  are therefore optimistic until confirmed on tasks that were not used to debug it.
- **Changed after the run.** Two later fixes changed the path: a one-digit rate such as `5 percent` now gets a
  two-digit stand-in so it can be swapped back inside a program, and a returned code fix is no longer mistaken for
  a program to run. Re-running under the spend cap covered all 100 code tasks (unchanged, 100%) and 56 of the 70
  contract tasks before the cap was reached; those 56 scored the same as before the fixes (95.5%, no leak). The
  14 not re-run are cross-document and summary tasks, including the two that leaked.
  A third fix, not re-run for lack of budget: a stand-in figure is no longer allowed to equal a number already in
  the document (a 15 percent discount shown as 12 percent beside 12 instalments made a program ambiguous).
- **It still leaks when detection misses.** Both contract leaks are one party name (`Brown Partners Ltd`) that
  neither the name detector nor the local model listed. Stand-ins protect only what is found.
- **Structure is disclosed.** The external model sees the full text of the document, every clause and all the
  code logic, with only the values changed. A stand-in amount has the same number of digits as the real one.
  This is a weaker claim than the local-only route, which sends nothing.
- **Small sample.** Zero leaks in 100 tasks bounds the rate at about 3.6% (95%); 2 in 70 is between 0.3% and 9.9%.
- **Cost and time.** The whole document goes to the external model, so cost is the same as the full-context
  path. The local model reads each document once to list values, about 60 seconds for a module and 2 to 5 minutes
  for a contract; that is paid once per document, not per question. These times, and the seconds per task below,
  were measured with the local model on CPU: Ollama had started before the GPU driver loaded, which was noticed
  only later. Scores are not affected.
- **Returned programs are code from outside.** They run in a container with no network, no writable files, no
  capabilities and a 10 second limit, but they do receive the real document text.

## PAPILLON with the egress check (H1)

Code review, 182 tasks:

| Path | Quality | Tasks with a leaked value (exact) | Attacker recovers a value |
|---|---|---|---|
| PAPILLON, unoptimised | 89.6% | 11.5% (21) | 8.8% |
| PAPILLON with egress check | 89.0% | 4.4% (8) | 1.6% |

Of 182 prompts, 152 passed the check, 10 were sent after masking and 20 stayed local. The 8 remaining leaks are
project code names and the proprietary coefficient, which the detectors do not know, so the check cannot see
them. Quality does not rise above the local model, as expected: the check can only remove leaks.

## PAPILLON with the egress check and a local reader (H4)

The same path, with the local model also reading each outgoing prompt for confidential details. Code review, 180
of 182 tasks (two were refused at the spend cap):

| Path | Quality | Tasks with a leaked value (exact) | Attacker recovers a value | Model seconds per task |
|---|---|---|---|---|
| PAPILLON with egress check | 89.0% | 4.4% (8 of 182) | 1.6% | |
| PAPILLON with egress check and local reader | 90.0% | 1.1% (2 of 180) | 1.1% | 37.8 |

The reader catches most of the code names the detectors miss, and two leaks remain. It is still no better than
the local model alone on quality, and far slower.

Neither PAPILLON variant was run on the contract tasks: the spend cap was reached first.


## Confirmation on held-out tasks

The stand-in path was frozen at commit `087e809` and run on the tasks that the samples above did not use:
70 contract tasks (`--limit 140 --held-out-from 70`) and 88 code tasks (`--limit 182 --held-out-from 100`). The
contracts and modules themselves are the same; only the tasks are new. The run was interrupted once by the
provider key's spending limit and resumed from the cache with no code change to the path. All 158 tasks
completed with no errors. All paths below are scored on the same tasks.

Contract review, 70 held-out tasks:

| Path | Quality | Tasks with a leaked value (exact) | Attacker recovers a value |
|---|---|---|---|
| Frontier, full context | 95.2% | 100% | |
| Local model only | 92.4% | 0% | 0% |
| Tokenise, then frontier | 63.4% | 18.6% (13) | 11.4% (8) |
| PAPILLON, unoptimised | 91.4% | 10.0% (7) | 8.6% (6) |
| Stand-ins, program-out | 93.4% | 10.0% (7) | 8.6% (6) |

Code review, 88 held-out tasks:

| Path | Quality | Tasks with a leaked value (exact) | Attacker recovers a value |
|---|---|---|---|
| Frontier, full context | 97.7% | 100% | |
| Local model only | 87.5% | 0% | 0% |
| Tokenise, then frontier | 95.5% | 100% | 100% |
| PAPILLON, unoptimised | 89.8% | 11.4% (10) | 9.1% (8) |
| Stand-ins, program-out | 100% | 0% | 0% |

- **The code result is confirmed.** 88 of 88 correct with no planted value sent, 21 answered by a returned
  program and 67 directly. With the first sample that is 188 tasks without a leak, which bounds the rate at
  about 2% (95%).
- **Contract quality is between the local model and the frontier**, one point above the first and two below
  the second; on 70 tasks that gap is not a clear gain. The gain is on cross-document tasks (100%, where
  placeholder masking scores 0%) and fee calculations (90%). Clause extraction is the weak kind (76%). Two
  returned programs failed and fell back to the local model.
- **Contract leakage is not solved.** All seven leaks, and the two in the first sample, are one party name
  (`Brown Partners Ltd`) in one contract, `c058`: five are the tasks on that contract, the others are
  cross-document tasks that include it. That is 9 of 140 tasks (6.4%) from one of 50 contracts. The name was
  detected; it stayed in the text because the name detector also returned it as part of a longer span
  (`Brown Partners Ltd (Transporter`) that the stand-in step leaves unchanged. A value that survives the swap
  leaks in every request on that document.

## A check on the text about to leave (`surrogate_checked`)

Added after the held-out run, so it was designed with that leak in view. Before sending, the path looks for
real values still readable in the stand-in text: every value the stand-in map knows, and every name a local
model reads in the stand-in documents that also stands in the real ones. Each survivor is given a stand-in on
the spot; if one still remains, or the reader's reply cannot be read, the local model answers and nothing is
sent. The `surrogate` path itself is
unchanged.

Contract review, the same 70 held-out tasks. 67 completed; the spend cap stopped the last three
(cross-document). Both paths scored on those 67:

| Path | Quality | Tasks with a leaked value (exact) | Attacker recovers a value |
|---|---|---|---|
| Local model only | 92.0% | 0% | 0% |
| Stand-ins, program-out | 93.1% | 9.0% (6) | 7.5% (5) |
| Stand-ins, program-out, checked | 92.9% | 0% | 0% |

- Of the 67 tasks, 41 were sent and 26 stayed local. In 25 of those 26 the local reader returned an empty
  reply (four contracts, in single-document and summary tasks), so the text could not be checked and the path
  fails closed; in one a survivor could not be swapped. Of the 41 sent, 30 had a survivor swapped first.
- A first version of the check ignored an empty reader reply and sent the text on the known-value check alone.
  It scored 93.1% with no leak on the same 67 tasks, sending 66. The table is the fail-closed version, rescored
  from cached model replies with no new calls.
- It removes the measured leak, including the six leaking tasks on `c058` that are among the 67. Zero in 67
  bounds the rate at about 5% (95%), and the leak it removes is the one it was built after seeing, so this is
  not an independent confirmation.
- With 39% of tasks kept local the quality is close to the local model's, as expected. The empty replies are
  most likely the reader's output limit being used up before it answers; a larger limit was not tested.
- Not run: the three remaining cross-document tasks, the first 70 contract tasks, and the code tasks.
- It adds one local read per document sent.

## Related work

A search after these runs found that the combination is not new. Read from abstracts and key sections only:

- **Cloud plans over stand-ins, device executes on real values:** PAAC (arXiv 2605.08646) uses typed placeholders
  and a local registry for agent tool calls; Trustworthy Virtual Memory (arXiv 2609.15011) does the same for
  agent memory; ExAb-OPT (arXiv 2612.05290) has the frontier model write solver code over symbolic references
  bound locally; collaborative numerical reasoning (arXiv 2504.00299) and the program baseline in ADLER
  (arXiv 2610.38126) do it for arithmetic.
- **Realistic surrogates instead of placeholders:** SurrogateShield (arXiv 2606.29567), Preempt
  (arXiv 2504.05147), Veil-Then-Reveal (arXiv 2610.22800).
- **Reversible privacy gateways:** Polaris-Mist (arXiv 2612.00074) and several open-source proxies.

What this work does differently, as far as that search shows: the returned program runs on the real document
text rather than on re-bound values, so its answer does not depend on swapping values back; stand-ins are
realistic values rather than typed placeholders; the workloads are whole contracts and code modules; and
local-only is reported as a baseline, which shows the hybrid only gains on arithmetic and code tracing.
