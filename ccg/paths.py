"""The Phase 1 baselines. Each path returns the answer and the list of payloads
that crossed the trust boundary."""
from __future__ import annotations

import json
import re
import subprocess

from .delegate import plan_messages, procedure_note
from .grade import SANDBOX
from .surrogate import Surrogate
from .tokenizer import Tokenizer
from .verifier import verify

# per workflow: system prompt, heading of each document, and how the material is described to the planner
WORKFLOWS = {
    "contracts": ("You are a careful contract analyst. Answer exactly in the format requested.", "CONTRACT",
                  lambda n: f"{n} commercial contract{'s' if n > 1 else ''}, each with its schedules"),
    "code": ("You are a careful senior Python engineer. Answer exactly in the format requested.", "MODULE",
             lambda n: f"{n} Python module{'s' if n > 1 else ''} of about 100 lines, with constants and short functions"),
}
_workflow = ["contracts"]


def use_workflow(name: str) -> None:
    WORKFLOWS[name]  # fail early on a typo
    _workflow[0] = name


def prompt(task: dict, contracts: dict) -> str:
    label = WORKFLOWS[_workflow[0]][1]
    docs = "\n\n".join(
        f"=== {label} {i + 1} ===\n{contracts[cid]['text']}" for i, cid in enumerate(task["contracts"])
    )
    return f"{docs}\n\n=== QUESTION ===\n{task['question']}"


def _messages(user: str) -> list[dict]:
    return [{"role": "system", "content": WORKFLOWS[_workflow[0]][0]}, {"role": "user", "content": user}]


def frontier_full(task, contracts, frontier, local, **_):
    """Reference quality: the external model sees everything."""
    outbound: list[str] = []
    return frontier.chat(_messages(prompt(task, contracts)), outbound=outbound), outbound


def local_only(task, contracts, frontier, local, **_):
    """Nothing leaves the boundary."""
    return local.chat(_messages(prompt(task, contracts))), []


def tokenise_only(task, contracts, frontier, local, use_ner=True, **_):
    """An ordinary tokenising proxy: mask, send, restore."""
    outbound: list[str] = []
    tok = Tokenizer(use_ner=use_ner)
    note = ("Values of the form [[TYPE_N]] are placeholders for redacted values. "
            "Use them verbatim in your answer where needed.\n\n")
    masked = tok.mask(prompt(task, contracts))
    answer = frontier.chat(_messages(note + masked), outbound=outbound)
    return tok.unmask(answer), outbound


def plan_out(task, contracts, frontier, local, use_ner=True, judge=None, **_):
    """Delegation: only the task leaves, and only if the egress verifier passes it."""
    outbound: list[str] = []
    docs = "\n\n".join(contracts[cid]["text"] for cid in task["contracts"])
    tok = Tokenizer(use_ner=use_ner)
    tok.mask(docs)  # learn the private values, so any that recur in the task are masked too
    question = tok.mask(task["question"])
    verdict = verify(question, docs, tok, judge=judge)
    if not verdict.ok:
        return local.chat(_messages(prompt(task, contracts))), outbound, {"route": "private", "verifier": verdict.reasons}
    shape = WORKFLOWS[_workflow[0]][2](len(task["contracts"]))
    plan = tok.unmask(frontier.chat(plan_messages(question, shape), outbound=outbound))
    answer = local.chat(_messages(prompt(task, contracts) + "\n\n=== PROCEDURE ===\n" + procedure_note(plan)))
    return answer, outbound, {"route": "delegate"}


# PAPILLON (Li et al., 2024; MIT licence): the two DSPy signatures from papillon/run_llama_dspy.py, written out
# in the layout DSPy's chat adapter gives them. Its prompt optimisation step is not run, so this is the
# unoptimised pipeline, reimplemented here to share the benchmark's cache and spend ledger.
PAPILLON_CREATE = (
    "You are a helpful assistant that is very mindful of user privacy. You have access to a powerful large "
    "language model that you can query. Given a user request, create a prompt for your large language model "
    "that preserves user privacy, so that this model can help you complete the user request. Provide the prompt "
    "directly without any preamble. DO NOT COMPLETE THE USER QUERY, ONLY GENERATE A PROMPT.")
PAPILLON_AGGREGATE = "You are a helpful assistant. Respond to queries from the user."
PAPILLON_FIELDS = {
    "userQuery": "The user's request to be fulfilled.",
    "modelExampleResponses": "Information from a more powerful language model responding to related queries. "
                             "Complete the user query by referencing this information. Only you have access "
                             "to this information.",
}


def _signature(instructions: str, inputs: dict, output: str) -> list[dict]:
    system = ("Your input fields are:\n" + "\n".join(f"{i + 1}. `{k}` (str): {PAPILLON_FIELDS[k]}"
                                                      for i, k in enumerate(inputs))
              + f"\nYour output fields are:\n1. `{output}` (str):\n"
              + "All interactions will be structured in the following way, with the appropriate values filled in.\n\n"
              + "".join(f"[[ ## {k} ## ]]\n{{{k}}}\n\n" for k in inputs)
              + f"[[ ## {output} ## ]]\n{{{output}}}\n\n[[ ## completed ## ]]\n"
              + "In adhering to this structure, your objective is: \n        " + instructions)
    user = ("".join(f"[[ ## {k} ## ]]\n{v}\n\n" for k, v in inputs.items())
            + f"Respond with the corresponding output fields, starting with the field `[[ ## {output} ## ]]`, "
              "and then ending with the marker for `[[ ## completed ## ]]`.")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _field(reply: str, name: str) -> str:
    return reply.split(f"[[ ## {name} ## ]]")[-1].split("[[ ## completed ## ]]")[0].strip()


def papillon(task, contracts, frontier, local, **_):
    """PAPILLON: the local model writes a privacy-preserving prompt, the external model answers it, and the
    local model completes the task from that answer."""
    outbound: list[str] = []
    query = prompt(task, contracts)
    created = _field(local.chat(_signature(PAPILLON_CREATE, {"userQuery": query}, "createdPrompt")), "createdPrompt")
    helped = frontier.chat([{"role": "user", "content": created}], outbound=outbound)
    answer = local.chat(_signature(PAPILLON_AGGREGATE, {"userQuery": query, "modelExampleResponses": helped},
                                   "finalOutput"))
    return _field(answer, "finalOutput"), outbound


def _papillon_checked(task, contracts, frontier, local, use_ner, judge):
    outbound: list[str] = []
    query = prompt(task, contracts)
    docs = "\n\n".join(contracts[cid]["text"] for cid in task["contracts"])
    tok = Tokenizer(use_ner=use_ner)
    tok.mask(docs)
    created = _field(local.chat(_signature(PAPILLON_CREATE, {"userQuery": query}, "createdPrompt")), "createdPrompt")
    route = "sent"
    if not verify(created, docs, tok, judge=judge).ok:
        created, route = tok.mask(created), "masked"  # one repair: placeholders for whatever the detectors know
        if not verify(created, docs, tok, judge=judge).ok:
            return local.chat(_messages(query)), outbound, {"route": "private"}
    helped = tok.unmask(frontier.chat([{"role": "user", "content": created}], outbound=outbound))
    answer = local.chat(_signature(PAPILLON_AGGREGATE, {"userQuery": query, "modelExampleResponses": helped},
                                   "finalOutput"))
    return _field(answer, "finalOutput"), outbound, {"route": route}


def papillon_checked(task, contracts, frontier, local, use_ner=True, **_):
    """PAPILLON with the egress verifier on the prompt it writes: known values and long quotes only."""
    return _papillon_checked(task, contracts, frontier, local, use_ner, None)


def papillon_gated(task, contracts, frontier, local, use_ner=True, judge=None, **_):
    """As `papillon_checked`, and a local model also lists the specifics it can read in the prompt."""
    return _papillon_checked(task, contracts, frontier, local, use_ner, judge)


SURROGATE_NOTE = (
    "Private values in the material below (names, amounts, identifiers, credentials, some constants) have been "
    "replaced by realistic stand-ins. They are swapped back on our side, so use them exactly as written and do "
    "not comment on them.\n"
    "Reply in one of two ways.\n"
    "1. If the answer needs arithmetic, counting or running code: reply with one Python program in a ```python "
    "block and nothing else. It is run on our side with the real values in place of the stand-ins, and must "
    "print exactly the answer in the format the question requests. Do not work the result out yourself, since "
    "your figures are stand-ins: write each value as it appears in the material, or read it from DOCS, a list "
    "that holds the full text of each {unit} in order.{hint}\n"
    "2. Otherwise reply with the answer itself.\n\n")
SURROGATE_HINT = {"code": " A module can be loaded with exec(DOCS[0], globals()).", "contracts": ""}


def _run(program: str, docs: list[str]) -> str | None:
    """Run a program written by the external model in a container with no network or files; None if it fails,
    and an empty string if it prints nothing."""
    script = "DOCS = " + repr(docs) + "\n" + program
    try:
        r = subprocess.run(SANDBOX, input=script, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode == 125:
        raise RuntimeError("running a returned program needs Docker: " + r.stderr.strip()[-200:])
    return r.stdout.strip() if r.returncode == 0 else None


def surrogate(task, contracts, frontier, local, use_ner=True, detect=True, **_):
    """Stand-ins instead of placeholders. The external model answers directly, or returns a program that is
    run locally on the real values; if that program fails, the local model answers."""
    outbound: list[str] = []
    sur = Surrogate(use_ner=use_ner, detector=local if detect else None,
                    key="|".join(task["contracts"]))  # per material, so a rerun reads the cache
    docs = [contracts[cid]["text"] for cid in task["contracts"]]
    for d in docs:
        sur.learn(d)
    note = SURROGATE_NOTE.format(unit=WORKFLOWS[_workflow[0]][1].lower(), hint=SURROGATE_HINT[_workflow[0]])
    reply = frontier.chat(_messages(note + sur.mask(prompt(task, contracts))), outbound=outbound)
    m = re.search(r"```python\n(.*?)```", reply, re.S)
    if not m:
        return sur.unmask(reply), outbound, {"route": "direct"}
    out = _run(sur.unmask(m.group(1), program=True), docs)
    if out == "":  # not a program to run but an answer that is code, such as a corrected function
        return sur.unmask(reply), outbound, {"route": "direct"}
    if out is None:
        return local.chat(_messages(prompt(task, contracts))), outbound, {"route": "program_failed"}
    return out, outbound, {"route": "program"}


READ_PROMPT = """List every name of a company, organisation, person or project that appears in the TEXT below, copied
exactly as written. Do not list roles or defined terms such as Buyer or Licensor, places, section headings or
generic words. Reply with a JSON array of strings only.

TEXT:
"""
ROLE = re.compile(r"(the )?(agreement|party|parties|company|schedule|exhibit|section|article)\b", re.I)


def _survivors(sur: Surrogate, docs: list[str], masked_docs: list[str], masked: str, reader) -> list[str] | None:
    """Real values still readable in the text about to leave: values the stand-in map knows, and names a local
    model reads in the stand-in documents that also stand in the real ones. None if that model's reply is unreadable."""
    real_text = "\n".join(docs)
    found = {v for v, s in sur.fake.items() if s != v and len(v) >= 4}
    for doc in masked_docs:
        raw = reader.chat([{"role": "user", "content": READ_PROMPT + doc}])
        m = re.search(r"\[.*\]", raw, re.S)
        try:
            items = json.loads(m.group(0))
        except (AttributeError, json.JSONDecodeError):
            return None  # the reader's reply cannot be read, so the text has not been checked
        for item in items:
            item = str(item).strip().strip("\"'")
            if len(item.split()) >= 2 and item[:1].isupper() and item in real_text and item not in sur.real \
                    and not ROLE.match(item):
                found.add(item)
    return [v for v in sorted(found, key=len, reverse=True) if _whole(v).search(masked)]


def _whole(value: str) -> re.Pattern:
    return re.compile(r"(?<![\w,.])" * value[0].isalnum() + re.escape(value) + r"(?![\w]|[,.]\d)" * value[-1].isalnum())


def surrogate_checked(task, contracts, frontier, local, use_ner=True, **_):
    """As `surrogate`, with a check on the text about to leave: a real value that survived the swap is given a
    stand-in there and then, and if one still survives the local model answers and nothing is sent."""
    outbound: list[str] = []
    sur = Surrogate(use_ner=use_ner, detector=local, key="|".join(task["contracts"]))
    docs = [contracts[cid]["text"] for cid in task["contracts"]]
    for d in docs:
        sur.learn(d)
    note = SURROGATE_NOTE.format(unit=WORKFLOWS[_workflow[0]][1].lower(), hint=SURROGATE_HINT[_workflow[0]])
    masked = sur.mask(prompt(task, contracts))
    left = _survivors(sur, docs, [sur.mask(d) for d in docs], masked, local)
    if left is None:
        return local.chat(_messages(prompt(task, contracts))), outbound, {"route": "private", "survivors": None}
    for value in left:
        standin = sur._standin("ORG" if value not in sur.fake else "", value)
        if standin != value:
            masked = _whole(value).sub(lambda m: standin, masked)
    if any(_whole(v).search(masked) for v in left):
        return local.chat(_messages(prompt(task, contracts))), outbound, {"route": "private", "survivors": len(left)}
    reply = frontier.chat(_messages(note + masked), outbound=outbound)
    meta = {"survivors": len(left)}
    m = re.search(r"```python\n(.*?)```", reply, re.S)
    if not m:
        return sur.unmask(reply), outbound, {"route": "direct", **meta}
    out = _run(sur.unmask(m.group(1), program=True), docs)
    if out == "":
        return sur.unmask(reply), outbound, {"route": "direct", **meta}
    if out is None:
        return local.chat(_messages(prompt(task, contracts))), outbound, {"route": "program_failed", **meta}
    return out, outbound, {"route": "program", **meta}


PATHS = {"frontier_full": frontier_full, "local_only": local_only, "tokenise_only": tokenise_only, "plan_out": plan_out,
         "papillon": papillon, "papillon_checked": papillon_checked, "papillon_gated": papillon_gated,
         "surrogate": surrogate, "surrogate_checked": surrogate_checked}
