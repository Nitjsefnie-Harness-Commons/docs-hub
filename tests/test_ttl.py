import pytest

from backend.ttl import MAX_TTL_SECONDS, parse_ttl


@pytest.mark.parametrize("text,seconds", [
    ("30", 30), ("45s", 45), ("2m", 120), ("1h", 3600), ("3d", 259200),
    ("1w", 604800), (" 10M ", 600), ("1H", 3600),
    ("3650d", MAX_TTL_SECONDS),
])
def test_parse_ttl_accepts_each_unit(text, seconds):
    assert parse_ttl(text) == seconds


@pytest.mark.parametrize("text", [
    "", "  ", "0", "0h", "-1", "1x", "h", "1.5h", "1h30m", "abc", "1 h 2",
    "3651d", "99999999999w",
    # Arabic-Indic three: `\d` matches it under Unicode semantics and int() reads it as 3.
    "\u0663h",
])
def test_parse_ttl_rejects_bad_input(text):
    with pytest.raises(ValueError, match="invalid ttl"):
        parse_ttl(text)


def test_parse_ttl_rejects_a_long_trailing_space_run_without_backtracking():
    # Backtracks quadratically in a regex with two ambiguous whitespace runs; the value
    # comes straight from a publish form field, so the length guard must reject it first.
    with pytest.raises(ValueError, match="^invalid ttl"):
        parse_ttl("9" + " " * 20000)


def test_parse_ttl_rejects_an_absurdly_long_digit_string():
    # Past CPython's 4300-digit int() limit, the length guard still gives the ttl message.
    with pytest.raises(ValueError, match="^invalid ttl"):
        parse_ttl("9" * 5000)
