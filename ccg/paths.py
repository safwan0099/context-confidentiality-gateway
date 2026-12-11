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


PATHS = {"frontier_full": frontier_full, "local_only": local_only, "tokenise_only": tokenise_only, "plan_out": plan_out,
         "papillon": papillon}
