"""Immutable offline interventions. Docker receives only numeric, de-identified input."""

from hashlib import sha256

SCRIPT = r"""
import json
import sys

data = json.load(sys.stdin)

def citation(reference, rows, keyed):
    errors = 0
    for i, (region, amount) in enumerate(reference):
        candidate = next(pair for pair in rows if pair[0] == region) if keyed else rows[i]
        errors += candidate != [region, amount]
    return errors

def query(load, indexed):
    # A fixed batch of generated requests, first resolved through a dictionary,
    # then by scanning rows. Count actual key probes, independent of host timing.
    table = [(k, k * 11) for k in range(128)]
    index = dict(table)
    probes = failures = 0
    for request in range(load):
        key = (request * 29 + 17) % len(table)
        if indexed:
            probes += 1
            answer = index[key]
        else:
            for k, answer in table:
                probes += 1
                if k == key:
                    break
        failures += answer != key * 11
    return probes, failures

for n in range(3):
    values = [0] * 4
    failures = 0
    order = [0, 1, 3, 2] if n % 2 == 0 else [2, 3, 1, 0]
    for cell in order:
        if "amount_test" in data:
            from decimal import Decimal
            unit = Decimal("120.00")
            converted = unit if cell % 2 else unit/100
            values[cell] = int(sum([converted]*(1+cell//2))*100)
            control = int((Decimal(12000)/100)*100)
            payments = [("O","p1",Decimal("70.00")), ("O","p2",Decimal("50.00"))]
            paid = {(order,ref):amount for order,ref,amount in payments}
            failures += sum(paid.values()) != unit or len(paid) != 2
            checks = 6
        elif "rows" in data:
            rows = data["rows"]
            ordered = rows.copy()
            if cell >= 2:
                ordered.reverse()
            values[cell] = citation(rows, ordered, cell % 2)
            control = len(set(key for key, _ in ordered))
            checks = 4 * len(rows)
        else:
            low, high = data["loads"]
            values[cell], errors = query(low if cell < 2 else high, cell % 2 == 0)
            failures += errors
            control = query(32, True)[0]
            checks = 2 * (low + high)
    print(json.dumps(dict(round=n+1, order=order, values=values, failures=failures,
                          checks=checks, control=control)), flush=True)
    if failures:
        break
"""
SCRIPT_DIGEST = sha256(SCRIPT.encode()).hexdigest()
