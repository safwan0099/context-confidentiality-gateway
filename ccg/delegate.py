"""Plan-out, data-stays delegation.

The external model sees only the task and the shape of the private material. It returns a
procedure, and the local model carries that procedure out on the real data. The functions
here only build messages, so the benchmark and the gateway can share them.
"""
from __future__ import annotations

PLAN_SYSTEM = (
    "You are a senior analyst advising a capable junior colleague. You cannot see their documents, and they "
    "cannot share any content with you. Given their task, write the procedure they should follow: what to "
    "locate, how to reason or calculate, the common mistakes to avoid, and the exact output format the task "
    "asks for. Use at most eight numbered steps. Do not ask questions and do not invent document content. "
    "Text of the form [[TYPE_N]] is a placeholder for a withheld value; keep placeholders verbatim."
)


def plan_messages(task: str, shape: str) -> list[dict]:
    return [{"role": "system", "content": PLAN_SYSTEM},
            {"role": "user", "content": f"TASK:\n{task}\n\nMATERIAL THE JUNIOR HOLDS (not shown to you): {shape}"}]


def procedure_note(plan: str) -> str:
    return ("A senior colleague who has not seen the documents suggested this procedure. Follow it where it "
            "fits the documents, and answer in exactly the format the task requests.\n\n" + plan)
