"""Guard: tests must not pick a paid runtime by set iteration order.

``PAID_RUNTIMES`` is a frozenset, so ``next(iter(PAID_RUNTIMES))`` depends on
PYTHONHASHSEED. Since ``muse`` joined it (Pro-only, not granted at
cloud_starter), that pick failed on roughly one run in every handful.
Use ``min(X.PAID_RUNTIMES - X.PRO_ONLY_RUNTIMES)`` instead.
"""
import pathlib
import re

BAD = re.compile(r"next\(\s*iter\(\s*\w+\.PAID_RUNTIMES\s*\)\s*\)")


def test_no_test_picks_paid_runtime_by_set_order():
    offenders = []
    me = pathlib.Path(__file__).name
    for p in sorted(pathlib.Path(__file__).parent.glob("test_*.py")):
        if p.name == me:
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if BAD.search(line):
                offenders.append(f"{p.name}:{i}")
    assert not offenders, offenders


def test_deterministic_pick_is_grantable_on_paid_tiers():
    from clawmetry import entitlements as ent

    rt = min(ent.PAID_RUNTIMES - ent.PRO_ONLY_RUNTIMES)
    assert rt not in ent.PRO_ONLY_RUNTIMES
    assert ent.has_runtime_at(ent.TIER_CLOUD_STARTER, rt) is True
