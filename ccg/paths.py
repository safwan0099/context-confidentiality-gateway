"""The Phase 1 baselines. Each path returns the answer and the list of payloads
that crossed the trust boundary."""
from __future__ import annotations

from .delegate import plan_messages, procedure_note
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


PATHS = {"frontier_full": frontier_full, "local_only": local_only, "tokenise_only": tokenise_only, "plan_out": plan_out}
