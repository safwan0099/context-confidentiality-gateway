"""The Phase 1 baselines. Each path returns the answer and the list of payloads
that crossed the trust boundary."""
from __future__ import annotations

from .tokenizer import Tokenizer

SYSTEM = "You are a careful contract analyst. Answer exactly in the format requested."


def prompt(task: dict, contracts: dict) -> str:
    docs = "\n\n".join(
        f"=== CONTRACT {i + 1} ===\n{contracts[cid]['text']}" for i, cid in enumerate(task["contracts"])
    )
    return f"{docs}\n\n=== QUESTION ===\n{task['question']}"


def _messages(user: str) -> list[dict]:
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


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


PATHS = {"frontier_full": frontier_full, "local_only": local_only, "tokenise_only": tokenise_only}
