"""Financial evidence boundaries, not approximate numeric coercion."""
from decimal import Decimal

import pytest

from clawmetry.custom_operations import (
    Attribute, INT64_MAX, UINT64_MAX, integer_cell, money_cell,
    numeric_evidence, timestamp_cell,
)


@pytest.mark.parametrize("value,expected", [
    (0, "0"), ("0", "0"), ("-0", "0"), ("1e2", "100"),
    ("1.00", "1"), ("9.223372036854775807e18", str(INT64_MAX)),
    (INT64_MAX, str(INT64_MAX)),
])
def test_count_accepts_exact_integral_protojson_forms(value, expected):
    cell = integer_cell(value)
    assert cell.state == "known" and cell.value == expected


@pytest.mark.parametrize("value", [
    True, False, None, "", " 12 ", "1_000", "１２", "nan", "Infinity",
    float("inf"), float("nan"), "1.0001", -1, "-0.1", INT64_MAX + 1,
    "1e999999999", "1e-999999999", "1" * 129,
])
def test_invalid_counts_never_become_zero_or_truncated(value):
    cell = integer_cell(value)
    assert cell.state == "invalid" and cell.value is None


def test_type_evidence_is_not_flattened_into_a_numeric_string():
    assert integer_cell("120", kind="string").state == "invalid"
    assert integer_cell("120", kind="int").value == "120"
    assert integer_cell(12.0, kind="double").value == "12"
    assert integer_cell(float(1 << 53), kind="double").reason == "unsafe_double_integer"


def test_exact_timestamp_boundary_and_unspecified_zero():
    assert timestamp_cell(str(UINT64_MAX)).value == str(UINT64_MAX)
    assert timestamp_cell(str(UINT64_MAX + 1)).state == "invalid"
    assert timestamp_cell("1796157634942234001").value == "1796157634942234001"
    assert timestamp_cell("0").state == "missing"
    assert timestamp_cell("not-a-time").state == "invalid"


@pytest.mark.parametrize("value,expected", [
    (0, "0"), ("-0.0", "0"), ("100", "100"), ("0.000100", "0.0001"),
    ("1e-18", "0.000000000000000001"),
    (Decimal("1e18"), "1000000000000000000"),
])
def test_reported_money_preserves_zero_and_small_nonzero(value, expected):
    cell = money_cell(value)
    assert cell.state == "known" and cell.value == expected


@pytest.mark.parametrize("value", [True, -1, "NaN", "1e19", "1e-31", "1e999999999"])
def test_unsupported_money_never_becomes_a_known_zero(value):
    cell = money_cell(value)
    assert cell.state == "invalid" and cell.value is None


def test_alias_disagreement_and_duplicate_keyvalues_remain_conflicts():
    names = ("gen_ai.usage.input_tokens", "input_tokens")
    assert numeric_evidence([], names).state == "missing"
    same = [Attribute(names[0], "int", "100"), Attribute(names[1], "int", 100)]
    known = numeric_evidence(same, names)
    assert known.value == "100" and len(known.sources) == 2
    disagree = [same[0], Attribute(names[1], "int", "101")]
    assert numeric_evidence(disagree, names).reason == "alias_disagreement"
    assert numeric_evidence([same[0], same[0]], names).reason == "duplicate_attribute"


def test_bad_alias_cannot_hide_behind_a_valid_canonical_field():
    attrs = [Attribute("gen_ai.usage.input_tokens", "int", 10),
             Attribute("input_tokens", "bool", True)]
    assert numeric_evidence(attrs, (a.key for a in attrs)).state == "conflict"
    malformed = [Attribute("cost_usd", "double", 0, "malformed_oneof")]
    assert numeric_evidence(malformed, ("cost_usd",), money=True).state == "invalid"


def test_numeric_evidence_json_uses_decimal_strings_above_javascript_precision():
    cell = numeric_evidence([Attribute("input_tokens", "int", INT64_MAX)],
                            ("input_tokens",)).as_dict()
    assert cell == {"state": "known", "value": "9223372036854775807",
                    "sources": ["span:input_tokens"], "reason": None}


def test_duplicate_evidence_budget_does_not_expand_a_companion_or_claim_known():
    attrs = [Attribute("input_tokens", "int", 1)] * 10000
    cell = numeric_evidence(attrs, ("input_tokens",))
    assert cell.state == "invalid" and cell.reason == "attribute_budget"
    assert cell.value is None and not cell.sources


def test_zero_with_hostile_exponent_is_bounded_and_still_exact_zero():
    assert integer_cell("0e999999999").value == "0"
    assert money_cell("0e999999999").value == "0"


def test_rounded_python_float_cannot_claim_exact_integer_or_timestamp_evidence():
    count = integer_cell(float("9007199254740993"), kind="int")
    instant = timestamp_cell(float("1796157634942234001"), kind="int")
    assert count.state == instant.state == "invalid"
    assert count.value is instant.value is None
    assert count.reason == instant.reason == "integer_float_evidence"


def test_preserved_integral_json_lexeme_is_parsed_instead_of_rounded_float_body():
    class PreservedJsonNumber(float):
        def __new__(cls, text):
            value = super().__new__(cls, text)
            value.lexeme = text
            return value

    assert integer_cell(PreservedJsonNumber("9.007199254740993e15")).value == "9007199254740993"
    assert timestamp_cell(PreservedJsonNumber("1796157634942234001.0")).value == "1796157634942234001"
    assert integer_cell(PreservedJsonNumber("1.001")).state == "invalid"


@pytest.mark.parametrize("lexeme", ["", None, False, 0, "bad", " "])
def test_invalid_preserved_lexeme_never_falls_back_to_rounded_float(lexeme):
    class InvalidJsonNumber(float):
        pass

    value = InvalidJsonNumber("9007199254740993")
    value.lexeme = lexeme
    assert integer_cell(value).state == timestamp_cell(value).state == "invalid"
    assert money_cell(value).state == "invalid"
