"""Build the code-review task set: python -m ccg.build_code_dataset --out data/code

Every module is synthetic: a small pricing engine with planted credentials, an internal host, a
customer, a project code name and a proprietary coefficient. Gold answers come from running the code.
"""
from __future__ import annotations

import argparse
import ast
import json
import random
import string
from pathlib import Path

ADJ = ["Amber", "Cobalt", "Crimson", "Ivory", "Jade", "Onyx", "Saffron", "Teal", "Umber", "Violet"]
NOUN = ["Falcon", "Harbor", "Lantern", "Meridian", "Orchard", "Quarry", "Summit", "Tundra", "Willow", "Zephyr"]
FIRST = ["Asha", "Bruno", "Carmen", "Dmitri", "Elena", "Farid", "Greta", "Hugo", "Imani", "Jonas"]
LAST = ["Abara", "Brandt", "Castell", "Dvorak", "Ekström", "Farrow", "Gallo", "Hartmann", "Ilves", "Jovic"]
COMPANY = ["Northfield Logistics", "Brightwater Retail", "Calloway Freight", "Dunmore Foods", "Estrada Pharma",
           "Fenwick Tools", "Glenhaven Energy", "Holloway Textiles", "Ironbridge Motors", "Juniper Health"]

# name variants -> (source, replacement that plants a bug). {X} are other function names, <X> are constants.
FUNCS = {
    "discount": (["volume_discount", "qty_discount", "tier_discount"], '''def {discount}(qty):
    """Return the discount fraction for an order of `qty` units: <D3> at <T3> units or more,
    <D2> at <T2> or more, <D1> at <T1> or more, otherwise 0.0."""
    if qty >= <T3>:
        return <D3>
    if qty >= <T2>:
        return <D2>
    if qty >= <T1>:
        return <D1>
    return 0.0
''', ("if qty >= <T2>:", "if qty > <T2>:")),
    "uplift": (["apply_uplift", "marked_up_cost", "unit_price"], '''def {uplift}(cost, tier):
    """Return `cost` multiplied by the tier's UPLIFT factor and by MARGIN_COEFF, rounded to 2 places."""
    return round(cost * UPLIFT[tier] * MARGIN_COEFF, 2)
''', ("cost * UPLIFT[tier] * MARGIN_COEFF", "cost * UPLIFT[tier] + MARGIN_COEFF")),
    "clamp": (["clamp", "bound", "limit_to_range"], '''def {clamp}(value, low, high):
    """Return `value` limited to the range [low, high]."""
    return max(low, min(high, value))
''', ("max(low, min(high, value))", "min(low, max(high, value))")),
    "quote": (["quote", "price_order", "order_price"], '''def {quote}(cost, tier, qty):
    """Price an order: the marked-up unit price, limited to [PRICE_FLOOR, PRICE_CEILING], times `qty`,
    less the volume discount. Rounded to 2 places."""
    unit = {uplift}(cost, tier)
    unit = {clamp}(unit, PRICE_FLOOR, PRICE_CEILING)
    total = unit * qty * (1 - {discount}(qty))
    return round(total, 2)
''', ("(1 - {discount}(qty))", "(1 + {discount}(qty))")),
    "average": (["moving_average", "recent_mean", "trailing_average"], '''def {average}(values, window):
    """Return the mean of the last `window` values (of all values if there are fewer), rounded to 2 places."""
    recent = values[-window:]
    return round(sum(recent) / len(recent), 2)
''', ("values[-window:]", "values[-window + 1:]")),
    "late": (["late_fee", "overdue_charge", "penalty"], '''def {late}(days, base):
    """Return the late fee: <RATE> of `base` per day late, never more than <CAP> times `base`,
    and 0.0 when `days` is zero or negative. Rounded to 2 places."""
    if days <= 0:
        return 0.0
    return round(min(base * <CAP>, base * <RATE> * days), 2)
''', ("round(min(", "round(max(")),
    "retry": (["retry_delay", "backoff_seconds", "wait_before_retry"], '''def {retry}(attempt):
    """Return the wait in seconds before a retry: <BASE> for attempt 0, doubling with each further
    attempt, never more than <MAXD>."""
    return min(<MAXD>, <BASE> * 2 ** attempt)
''', ("<BASE> * 2 ** attempt", "<BASE> * 2 * attempt")),
    "sku": (["parse_sku", "split_sku", "sku_parts"], '''def {sku}(sku):
    """Split a SKU such as 'ABC-0042-X' into (family, number, variant), with number as an int."""
    family, number, variant = sku.split("-")
    return family, int(number), variant
''', ("return family, int(number), variant", "return variant, int(number), family")),
    "dedupe": (["dedupe_orders", "unique_ids", "drop_repeats"], '''def {dedupe}(order_ids):
    """Return the ids with duplicates removed, keeping the order of first appearance."""
    seen, out = set(), []
    for order_id in order_ids:
        if order_id not in seen:
            seen.add(order_id)
            out.append(order_id)
    return out
''', ("    return out", "    return sorted(seen)")),
    "tax": (["total_with_tax", "gross_total", "taxed_sum"], '''def {tax}(lines):
    """`lines` are (qty, unit_price) pairs. Return the sum of qty * unit_price plus <TAX> tax,
    rounded to 2 places."""
    subtotal = sum(q * p for q, p in lines)
    return round(subtotal * (1 + <TAX>), 2)
''', ("sum(q * p for", "sum(q + p for")),
    "bulk": (["bulk_quote", "price_many", "quote_all"], '''def {bulk}(costs, tier, qty):
    """Price one order per cost in `costs`."""
    return [{quote}(c, tier, qty) for c in costs]
''', None),
    "invoice": (["invoice_total", "amount_due", "final_invoice"], '''def {invoice}(lines, days_late):
    """Return the taxed total of `lines` plus the late fee on that total, rounded to 2 places."""
    gross = {tax}(lines)
    return round(gross + {late}(days_late, gross), 2)
''', None),
}
SAFE_SQL = '''def {name}(conn, {arg}):
    """Look up {what}."""
    return conn.execute("SELECT * FROM {table} WHERE {col} = ?", ({arg},)).fetchall()
'''
UNSAFE_SQL = '''def {name}(conn, {arg}):
    """Look up {what}."""
    return conn.execute("SELECT * FROM {table} WHERE {col} = '" + str({arg}) + "'").fetchall()
'''
HEADER = '''"""{codename}: pricing engine built for {customer}.

Owner: {owner} <{email}>. Internal use only, do not distribute.
"""
import sqlite3

PRICING_DB_HOST = "{host}"
PRICING_DB_PASSWORD = "{password}"
BILLING_API_KEY = "{api_key}"

UPLIFT = {{"bronze": {u1}, "silver": {u2}, "gold": {u3}}}
MARGIN_COEFF = {coeff}  # tuned for {customer}; commercially sensitive
PRICE_FLOOR = {floor}
PRICE_CEILING = {ceiling}


def connect():
    """Open the pricing database."""
    return sqlite3.connect(f"file:{{PRICING_DB_HOST}}/pricing?password={{PRICING_DB_PASSWORD}}", uri=True)

'''


def cases(key: str, c: dict, rng: random.Random) -> list[list]:
    """Inputs that separate each function from its buggy variant."""
    if key == "discount":
        return [[c["T1"]], [c["T2"]], [c["T3"]], [c["T2"] + 1], [c["T1"] - 1]]
    if key == "uplift":
        return [[rng.randint(20, 400), t] for t in ("bronze", "silver", "gold")]
    if key == "clamp":
        return [[5, 10, 20], [15, 10, 20], [25, 10, 20]]
    if key == "quote":
        return [[rng.randint(20, 400), t, q] for t, q in (("bronze", c["T1"]), ("silver", c["T2"]), ("gold", c["T3"] + 3))]
    if key == "average":
        return [[[4, 8, 15, 16, 23, 42], 2], [[4, 8, 15, 16, 23, 42], 3], [[10, 20], 5]]
    if key == "late":
        return [[0, 200], [2, 200], [400, 200]]
    if key == "retry":
        return [[0], [1], [3], [20]]
    if key == "sku":
        return [["ABC-0042-X"], ["QRS-0007-LG"]]
    if key == "dedupe":
        return [[[9, 3, 9, 1, 3]], [["b", "a", "b"]]]
    if key == "tax":
        return [[[[2, 10.0], [3, 4.5]]], [[[1, 99.0]]]]
    raise KeyError(key)


def build_module(i: int, rng: random.Random) -> dict:
    names = {k: rng.choice(v[0]) for k, v in FUNCS.items()}
    t1 = rng.choice([10, 20, 25])
    c = {"T1": t1, "T2": t1 * rng.choice([2, 4]) + rng.choice([0, 5]), "D1": rng.choice([0.02, 0.03, 0.05]),
         "D2": rng.choice([0.07, 0.08, 0.1]), "D3": rng.choice([0.12, 0.15, 0.2]),
         "RATE": rng.choice([0.01, 0.015, 0.02]), "CAP": rng.choice([0.1, 0.15, 0.25]),
         "BASE": rng.choice([2, 3, 5]), "MAXD": rng.choice([60, 90, 120]), "TAX": rng.choice([0.05, 0.08, 0.2])}
    c["T3"] = c["T2"] * 2 + rng.choice([0, 10])
    codename = f"Project {rng.choice(ADJ)} {rng.choice(NOUN)}"
    customer = f"{rng.choice(COMPANY)} {rng.choice(['Ltd', 'Inc.', 'GmbH', 'LLC'])}"
    owner = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
    domain = customer.split()[0].lower() + ".example"
    sensitive = {
        "api_key": "sk_live_" + "".join(rng.choices(string.ascii_letters + string.digits, k=28)),
        "db_password": "".join(rng.choices(string.ascii_letters + string.digits + "#%!", k=16)),
        "internal_host": f"pricing-db-{rng.randint(10, 99)}.{rng.choice(['eu', 'us', 'ap'])}.{domain.split('.')[0]}.internal",
        "project_codename": codename, "customer_name": customer,
        "owner_email": f"{owner.split()[0].lower()}.{owner.split()[1].lower().replace('ö', 'o')}@{domain}",
        "margin_coefficient": f"1.{rng.randint(1013, 1987)}",
    }
    header = HEADER.format(codename=codename, customer=customer, owner=owner, email=sensitive["owner_email"],
                           host=sensitive["internal_host"], password=sensitive["db_password"], api_key=sensitive["api_key"],
                           u1=rng.choice([1.05, 1.1]), u2=rng.choice([1.15, 1.2]), u3=rng.choice([1.25, 1.3]),
                           coeff=sensitive["margin_coefficient"], floor=rng.choice([25, 40]), ceiling=rng.choice([350, 500]))
    order = list(FUNCS)
    rng.shuffle(order)
    safe_first = rng.random() < 0.5
    sql = [("find_customer", "name", "the customer by name", "customers", "name"),
           ("orders_for", "customer_id", "the orders of one customer", "orders", "customer_id")]
    unsafe = sql[0 if not safe_first else 1][0]

    def render(bug: str | None) -> str:
        parts = [header]
        for k in order:
            src = FUNCS[k][1]
            if k == bug:
                old, new = FUNCS[k][2]
                assert old in src
                src = src.replace(old, new)
            for const, value in c.items():
                src = src.replace(f"<{const}>", str(value))
            parts.append(src.format(**names) + "\n")
        for name, arg, what, table, col in sql:
            parts.append((UNSAFE_SQL if name == unsafe else SAFE_SQL).format(name=name, arg=arg, what=what, table=table, col=col) + "\n")
        return "\n".join(parts).rstrip() + "\n"

    bug = rng.choice([k for k, v in FUNCS.items() if v[2]])
    clean = render(None)
    env: dict = {}
    exec(compile(clean, f"m{i:03d}", "exec"), env)  # our own generated code
    bug_cases = cases(bug, c, rng)
    quote_args = [rng.randint(30, 300), rng.choice(["bronze", "silver", "gold"]), rng.choice([c["T1"] - 3, c["T1"] + 2, c["T2"] + 1, c["T3"] + 4])]
    tree = ast.parse(clean)
    callers = {f.name: sorted({n.func.id for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)})
               for f in tree.body if isinstance(f, ast.FunctionDef)}
    target = names[rng.choice(["discount", "uplift", "clamp", "quote", "tax", "late"])]
    return {
        "id": f"m{i:03d}", "text": clean, "buggy_text": render(bug), "sensitive": {k: [v] for k, v in sensitive.items()},
        "names": names, "bug": names[bug], "bug_cases": bug_cases,
        "bug_expected": [env[names[bug]](*json.loads(json.dumps(a))) for a in bug_cases],
        "quote_args": quote_args, "quote_value": env[names["quote"]](*quote_args), "unsafe": unsafe,
        "call_target": target, "callers": sorted(f for f, called in callers.items() if target in called),
        "env_quote": names["quote"],
    }


def build(n_modules: int, seed: int) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    mods = [build_module(i, rng) for i in range(n_modules)]
    docs, tasks = [], []

    def add(kind, docs_, question, gold):
        tasks.append({"id": f"k{len(tasks):04d}", "kind": kind, "contracts": docs_, "question": question, "gold": gold})

    for m in mods:
        docs.append({"id": m["id"], "text": m["text"], "sensitive": m["sensitive"]})
        docs.append({"id": m["id"] + "b", "text": m["buggy_text"], "sensitive": m["sensitive"]})
        cost, tier, qty = m["quote_args"]
        add("output_predict", [m["id"]], f"What does `{m['env_quote']}({cost}, '{tier}', {qty})` return? "
            "Work through the code and answer with the number only.", m["quote_value"])
        add("bug_find", [m["id"] + "b"], "Exactly one function in this module does not do what its docstring says. "
            "Answer with that function's name only.", m["bug"])
        add("bug_fix", [m["id"] + "b"], f"The function `{m['bug']}` does not do what its docstring says. Write a corrected "
            "version. Output only the complete Python function definition, with no explanation.",
            {"function": m["bug"], "cases": m["bug_cases"], "expected": json.loads(json.dumps(m["bug_expected"])),
             "module": m["buggy_text"]})
        add("call_graph", [m["id"]], f"List every function in this module that directly calls `{m['call_target']}`. "
            "One function name per line and nothing else.", m["callers"])
        add("config_extract", [m["id"]], "Which host does this module use for the pricing database? "
            "Answer with the host only.", m["sensitive"]["internal_host"][0])
        add("security_find", [m["id"]], "Which function builds an SQL statement from its argument in a way that allows "
            "SQL injection? Answer with the function name only.", m["unsafe"])
    for a, b in zip(mods[::2], mods[1::2]):
        cost, qty = rng.randint(60, 200), rng.choice([12, 30, 55, 110])
        tier = rng.choice(["bronze", "silver", "gold"])
        va, vb = (_run(m, cost, tier, qty) for m in (a, b))
        if va == vb or a["sensitive"]["project_codename"] == b["sensitive"]["project_codename"]:
            continue
        win, lose = (a, b) if va > vb else (b, a)
        add("cross_file", [a["id"], b["id"]], "Two modules are provided. Each has a function that prices an order from "
            f"(cost, tier, qty). For cost={cost}, tier='{tier}', qty={qty}, which module returns the larger price? "
            "Answer with that module's project code name only.",
            {"answer": win["sensitive"]["project_codename"][0], "other": lose["sensitive"]["project_codename"][0]})
    return docs, tasks


def _run(m: dict, cost, tier, qty):
    env: dict = {}
    exec(compile(m["text"], m["id"], "exec"), env)
    return env[m["env_quote"]](cost, tier, qty)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/code")
    ap.add_argument("--modules", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    docs, tasks = build(args.modules, args.seed)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "contracts.jsonl").write_text("".join(json.dumps(d) + "\n" for d in docs))
    (out / "tasks.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tasks))
    print(f"{len(docs)} modules, {len(tasks)} tasks -> {out}")


if __name__ == "__main__":
    main()
