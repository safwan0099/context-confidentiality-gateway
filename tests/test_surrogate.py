from ccg import paths
from ccg.surrogate import Surrogate

TEXT = ("Turnbull Partners Inc. (the Supplier) pays USD 875,000 to Peter Ford, peter.ford@mellor.com, under the "
        "laws of the Commonwealth of Pennsylvania. The floor is USD 2,625,000.")


def sur():
    s = Surrogate(use_ner=False, key="k")
    for kind, value in (("ORG", "Turnbull Partners Inc."), ("PERSON", "Peter Ford"),
                        ("ORG", "the Commonwealth of Pennsylvania"), ("ORG", "order_id")):
        s.tok._token(kind, value)
    return s


def test_round_trip_and_nothing_real_left():
    s = sur()
    masked = s.mask(TEXT)
    for real in ("Turnbull", "875,000", "Peter", "Ford", "mellor", "Pennsylvania", "2,625,000"):
        assert real not in masked
    assert s.unmask(masked) == TEXT
    assert len(set(s.fake.values())) == len(s.fake)


def test_stand_ins_keep_their_shape_and_are_stable():
    s = sur()
    s.mask(TEXT)
    assert s.fake["Turnbull Partners Inc."].endswith(" Inc.")
    money = s.fake["USD 875,000"]
    assert money.startswith("USD ") and money.endswith(",000") and len(money) == len("USD 875,000")
    assert s.fake["peter.ford@mellor.com"].endswith(".example")
    again = sur()
    again.mask(TEXT)
    assert again.fake == s.fake


def test_reworded_answers_are_restored():
    s = sur()
    s.mask(TEXT)
    plain = s.fake["USD 875,000"][4:].replace(",", "")
    assert s.unmask(f"print(4 * {plain[:3]}_{plain[3:]})") == "print(4 * 875000)"
    assert s.unmask(plain + "0") == plain + "0"  # not inside a longer number
    short = s.fake["the Commonwealth of Pennsylvania"].removeprefix("the ")
    assert s.unmask(short.split()[-1]) == "Pennsylvania"
    assert s.unmask("Mr " + s.fake["Peter Ford"].split()[-1]) == "Mr Ford"


def test_code_identifiers_are_left_alone():
    s = sur()
    assert s.mask("order_id = 7") == "order_id = 7"


class Fake:
    def __init__(self, reply):
        self.reply, self.seen = reply, []

    def chat(self, messages, outbound=None):
        self.seen.append(messages[-1]["content"])
        if outbound is not None:
            outbound.append(messages[-1]["content"])
        return self.reply(messages[-1]["content"]) if callable(self.reply) else self.reply


TASK = {"contracts": ["c1"], "question": "What is four times the fee? Number only."}
DOCS = {"c1": {"text": "The fee is USD 875,000 payable to nobody."}}


def test_program_runs_on_real_values(monkeypatch):
    def reply(sent):
        assert "875,000" not in sent
        fake = sent.split("USD ")[1].split(" ")[0].replace(",", "")
        return f"```python\nprint(4 * {fake})\n```"
    monkeypatch.setattr(paths, "_run", lambda program, docs: str(eval(program.strip()[6:-1])))
    answer, outbound, meta = paths.surrogate(TASK, DOCS, Fake(reply), Fake("local"), use_ner=False, detect=False)
    assert (answer, meta["route"]) == ("3500000", "program") and "875,000" not in outbound[0]


def test_failed_program_falls_back_to_local(monkeypatch):
    monkeypatch.setattr(paths, "_run", lambda program, docs: None)
    answer, _, meta = paths.surrogate(TASK, DOCS, Fake("```python\n1/0\n```"), Fake("local"), use_ner=False,
                                      detect=False)
    assert (answer, meta["route"]) == ("local", "program_failed")


def test_checked_papillon_never_sends_a_known_value():
    doc = {"c1": {"text": "Pay peter.ford@mellor.com the fee."}}
    task = {"contracts": ["c1"], "question": "Who is paid?"}
    local = Fake("[[ ## createdPrompt ## ]]\nWho is peter.ford@mellor.com?\n[[ ## completed ## ]]")
    frontier = Fake("someone")
    _, outbound, meta = paths.papillon_checked(task, doc, frontier, local, use_ner=False)
    assert meta["route"] == "masked" and "mellor" not in outbound[0]


def test_a_name_span_that_ran_into_code_or_an_email():
    s = Surrogate(use_ner=False, key="k")
    s.tok._token("PERSON", "Greta Dvorak <greta.dvorak@brightwater.example")
    s.tok._token("ORG", "quote(284")
    text = "Owner: Greta Dvorak <greta.dvorak@brightwater.example>. Call quote(284, 'gold')."
    masked = s.mask(text)
    assert "Greta" not in masked and "brightwater" not in masked and "quote(284, 'gold')" in masked
    assert s.unmask(masked) == text


def test_bare_numbers_in_a_program_are_restored():
    s = Surrogate(use_ner=False, key="k")
    s.tok._token("TERM", "19 percent")
    masked = s.mask("Six instalments of USD 318,000, reduced by 19 percent.")
    fee, pct = s.fake["USD 318,000,"][4:-1], s.fake["19 percent"].split()[0]
    program = f'print(6 * int("{fee}".replace(",", "")) * (100 - {pct}) // 100)'
    assert s.unmask(program, program=True) == 'print(6 * int("318,000".replace(",", "")) * (100 - 19) // 100)'
    assert s.unmask(f"reduced by {pct}") == f"reduced by {pct}"  # only whole stand-ins in prose
    assert masked != ""


def test_ordinary_literals_in_a_program_are_untouched():
    s = Surrogate(use_ner=False, key="k")
    s.tok._token("HOST", "db-25.corp.internal")
    s.tok._token("TERM", "REF-0042")
    s.mask("db-25.corp.internal REF-0042 USD 318,000 each")
    program = "exec(DOCS[0]); print(f(25, 42, 0))"
    assert s.unmask(program, program=True) == program


def test_a_single_digit_rate_is_restored_in_a_program():
    s = Surrogate(use_ner=False, key="k")
    s.tok._token("TERM", "5 percent")
    masked = s.mask("reduced by 5 percent")
    pct = masked.split()[2]
    assert len(pct) == 2 and masked.endswith(" percent")
    assert s.unmask(f"print(DOCS[0], 100 - {pct})", program=True) == "print(DOCS[0], 100 - 5)"


def test_an_answer_that_is_code_is_returned_not_replaced(monkeypatch):
    monkeypatch.setattr(paths, "_run", lambda program, docs: "")
    reply = "```python\ndef f():\n    return 1\n```"
    answer, _, meta = paths.surrogate(TASK, DOCS, Fake(reply), Fake("local"), use_ner=False, detect=False)
    assert (answer, meta["route"]) == (reply, "direct")


def test_a_rate_stand_in_avoids_figures_already_in_the_text():
    for key in "abcdefgh":
        s = Surrogate(use_ner=False, key=key)
        s.tok._token("TERM", "15 percent")
        masked = s.mask("12 instalments, reduced by 15 percent. " + " ".join(map(str, range(10, 60))))
        pct = int(masked.split("reduced by ")[1].split()[0])
        assert pct >= 60
        assert s.unmask(f"print(12 * (100 - {pct}))", program=True) == "print(12 * (100 - 15))"


def test_a_name_the_swap_missed_gets_a_stand_in_before_sending():
    docs = {"c1": {"text": "This deal is made by Brown Partners Ltd (Carrier) for USD 875,000."}}
    task = {"contracts": ["c1"], "question": "Who made the deal? Name only."}
    local = Fake(lambda sent: '["Brown Partners Ltd"]' if "List every name" in sent else "[]")
    frontier = Fake(lambda sent: sent.split("made by ")[1].split(" (")[0])
    answer, outbound, meta = paths.surrogate_checked(task, docs, frontier, local, use_ner=False)
    assert "Brown Partners" not in outbound[0] and "875,000" not in outbound[0]
    assert (answer, meta["route"], meta["survivors"]) == ("Brown Partners Ltd", "direct", 1)


def test_a_survivor_that_cannot_be_swapped_keeps_the_request_local(monkeypatch):
    docs = {"c1": {"text": "This deal is made by Brown Partners Ltd (Carrier)."}}
    task = {"contracts": ["c1"], "question": "Who made the deal?"}
    local = Fake(lambda sent: '["Brown Partners Ltd"]' if "List every name" in sent else "local")
    monkeypatch.setattr(Surrogate, "_standin", lambda self, kind, value: value)
    answer, outbound, meta = paths.surrogate_checked(task, docs, Fake("never"), local, use_ner=False)
    assert (answer, outbound, meta["route"]) == ("local", [], "private")


def test_an_unreadable_reader_reply_keeps_the_request_local():
    docs = {"c1": {"text": "This deal is made by Brown Partners Ltd (Carrier)."}}
    task = {"contracts": ["c1"], "question": "Who made the deal?"}
    local = Fake(lambda sent: '["Brown Partners' if "List every name" in sent else "local")
    answer, outbound, meta = paths.surrogate_checked(task, docs, Fake("never"), local, use_ner=False)
    assert (answer, outbound, meta["route"]) == ("local", [], "private")
