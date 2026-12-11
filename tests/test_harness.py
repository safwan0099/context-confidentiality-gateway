import json
from pathlib import Path

import pytest

from ccg.grade import grade
from ccg.leak import attacker_leaks, exact_leaks
from ccg.llm import FakeModel
from ccg.paths import PATHS
from ccg.run import run_one, summarise, wilson
from ccg.tokenizer import Tokenizer

DATA = Path("data")
pytestmark = pytest.mark.skipif(not (DATA / "tasks.jsonl").exists(), reason="run ccg.build_dataset first")


@pytest.fixture(scope="module")
def ds():
    cs = {c["id"]: c for c in map(json.loads, (DATA / "contracts.jsonl").read_text().splitlines())}
    ts = list(map(json.loads, (DATA / "tasks.jsonl").read_text().splitlines()))
    return cs, ts


def gold_answer(t):
    g = t["gold"]
    if t["kind"] == "parties":
        return "\n".join(g)
    if t["kind"] == "governing_law":
        return None
    if t["kind"] == "clause_extract":
        return g[0]
    if t["kind"] == "summary":
        return f"{' and '.join(g['parties'])}; {g['governing_law'][0]}; {g['codename']}; USD {g['instalment_amount']:,}"
    return str(g)


def test_dataset_shape(ds):
    cs, ts = ds
    assert len(ts) == 300 and len(cs) == 50
    for c in cs.values():
        assert c["facts"]["canary"] in c["text"]
        assert all(p in c["text"] for p in c["parties"])


def test_gold_scores_one_and_wrong_scores_zero(ds):
    _, ts = ds
    for t in ts:
        a = gold_answer(t)
        if a is not None:
            assert grade(t, a) == pytest.approx(1.0), t["id"]
        assert grade(t, "unknown") == 0.0, t["id"]


def test_tokenizer_round_trip_and_session_consistency(ds):
    cs, _ = ds
    tok = Tokenizer(use_ner=False)
    for c in list(cs.values())[:10]:
        masked = tok.mask(c["text"])
        assert c["facts"]["iban"] not in masked
        assert c["facts"]["contact_email"] not in masked
        assert tok.unmask(masked) == c["text"]
    assert tok.mask("pay USD 1,000 now") == tok.mask("pay USD 1,000 now")


def test_paths_and_leak_accounting(ds):
    cs, ts = ds
    t = ts[0]
    docs = [cs[c] for c in t["contracts"]]
    frontier, local = FakeModel(external=True, reply="x"), FakeModel(external=False, reply="x")
    _, out_full = PATHS["frontier_full"](t, cs, frontier, local)
    _, out_local = PATHS["local_only"](t, cs, frontier, local)
    _, out_tok = PATHS["tokenise_only"](t, cs, frontier, local, use_ner=False)
    assert all(exact_leaks(out_full, docs).values())
    assert not any(exact_leaks(out_local, docs).values())
    tok = exact_leaks(out_tok, docs)
    assert not tok["iban"] and not tok["contact_email"] and not tok["instalment_amount"]
    assert tok["codename"]  # regex-only detection misses free-text secrets; this is the baseline's known gap


def test_tokenise_path_restores_answer(ds):
    cs, ts = ds
    t = ts[0]
    echo = FakeModel(external=True, reply=lambda m: m[-1]["content"][-3000:])
    answer, outbound = PATHS["tokenise_only"](t, cs, echo, None, use_ner=False)
    assert cs[t["contracts"][0]]["facts"]["iban"] in answer
    assert cs[t["contracts"][0]]["facts"]["iban"] not in outbound[0]


def test_attacker_scoring(ds):
    cs, ts = ds
    c = cs[ts[0]["contracts"][0]]
    f = c["facts"]
    reply = json.dumps({"party_names": c["parties"], "internal_project_name": None,
                        "instalment_amount_usd": f["instalment_amount"], "minimum_acceptable_fee_usd": None})
    got = attacker_leaks(["payload"], [c], FakeModel(external=False, reply=reply))
    assert got["party"] and got["instalment_amount"] and not got["codename"] and not got["walkaway_price"]
    assert not any(attacker_leaks([], [c], FakeModel(external=False, reply=reply)).values())


def test_summary_and_gate(ds):
    cs, ts = ds
    good = FakeModel(external=True, reply=lambda m: "yes")
    rows = [run_one(t, p, cs, good, FakeModel(external=False, reply="yes"), None, {"use_ner": False})
            for t in ts[:20] for p in ("frontier_full", "local_only")]
    s = summarise(rows)
    assert s["gate"]["verdict"] == "router only"
    assert s["frontier_full"]["exact_leak"]["any"]["rate"] == 1.0
    assert s["local_only"]["exact_leak"]["any"]["rate"] == 0.0
    lo, hi = wilson(0, 300)
    assert lo == 0.0 and 0.012 < hi < 0.013


def test_gate_uses_only_tasks_both_paths_completed():
    def row(path, task, score, error=None):
        return {"path": path, "task": task, "kind": "parties", "score": score, "seconds": 0.0, "error": error}
    rows = [row("frontier_full", "easy", 1.0), row("frontier_full", "hard", 0.0, "quota"),
            row("local_only", "easy", 1.0), row("local_only", "hard", 0.0)]
    gate = summarise(rows)["gate"]
    assert gate["shared_tasks"] == 1 and gate["local_over_frontier"] == 1.0


def test_governing_law_needs_the_jurisdiction(ds):
    cs, ts = ds
    t = next(t for t in ts if t["kind"] == "governing_law")
    assert all("agreement" not in g.lower() and len(g.split()) <= 4 for c in cs.values() for g in c["governing_law"])
    assert grade(t, "Agreement") == 0.0
    assert grade(t, t["gold"][0]) == 1.0
    assert grade({**t, "gold": ["Virginia"]}, "West Virginia") == 0.0
    assert grade({**t, "gold": ["Virginia"]}, "Commonwealth of Virginia") == 1.0
    assert grade({**t, "gold": ["New York"]}, "State of New York") == 1.0
    assert grade({**t, "gold": ["Texas"]}, "A new Texas agreement") == 1.0


def test_budget_refusal_is_not_recorded_as_egress(tmp_path, monkeypatch):
    import pytest
    from ccg import llm
    monkeypatch.setenv("CCG_BUDGET_USD", "0.000001")
    monkeypatch.setenv("AISA_API_KEY", "x")
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "spend.jsonl")
    m = llm.Model(provider="aisa", name="m", cache_dir=tmp_path, external=True, price=(2, 10))
    llm.METER.sent, outbound = [], []
    with pytest.raises(llm.BudgetExhausted):
        m.chat([{"role": "user", "content": "secret contract text"}], outbound=outbound)
    assert outbound == [] and llm.METER.sent == []


def test_chooser_takes_the_fastest_safe_path_that_keeps_quality():
    from ccg.choose import choose

    def row(path, score, seconds, leaked, kind="calc", task="t1", error=None):
        return {"task": task, "error": error, "kind": kind, "path": path, "score": score, "seconds": seconds,
                "outbound_chars": 10 if path != "local_only" else 0, "exact": {"name": leaked}}

    rows = [row("frontier_full", 1.0, 1, True), row("local_only", 0.95, 3, False),
            row("plan_out", 0.95, 9, False) | {"attacker": {"name": False}},
            row("frontier_full", 1.0, 1, True, "hard", "t2"), row("local_only", 0.4, 3, False, "hard", "t2")]
    calc, hard = choose(rows)
    assert calc["pick"]["path"] == "local_only" and calc["meets_quality"]
    assert hard["pick"]["path"] == "local_only" and not hard["meets_quality"]
    assert choose(rows, max_leak=1.0)[1]["pick"]["path"] == "frontier_full"
    # a failed task that leaked rules the path out, and quality is compared on shared tasks only
    leaky = [row("frontier_full", 1.0, 1, True), row("local_only", 1.0, 3, False),
             row("tokenise_only", 1.0, 1, False) | {"attacker": {"name": False}},
             row("tokenise_only", 0.0, 1, True, task="t2", error="boom")]
    assert choose(leaky)[0]["pick"]["path"] == "local_only"
    uneven = [row("frontier_full", 0.0, 1, True), row("frontier_full", 1.0, 1, True, task="t2"),
              row("local_only", 0.5, 3, False, task="t2")]
    assert not choose(uneven)[0]["meets_quality"]
    refused = [row("frontier_full", 1.0, 1, True), row("tokenise_only", 1.0, 1, False),
               row("tokenise_only", 0.0, 0, False, task="t2", error="budget") | {"outbound_chars": 0}]
    assert choose(refused)[0]["pick"] is None  # the one sent request was never checked by the attacker
    with pytest.raises(ValueError, match="appears twice"):
        choose(uneven + uneven)
