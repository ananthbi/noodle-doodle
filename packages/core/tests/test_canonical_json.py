from __future__ import annotations

import pytest

from onboardkit_core.canonical_json import CanonicalizationError, canonicalize


def test_keys_sorted_and_compact() -> None:
    assert canonicalize({"b": 1, "a": [True, None, "x"]}) == b'{"a":[true,null,"x"],"b":1}'


def test_utf16_key_order() -> None:
    # RFC 8785 3.2.3: sort by UTF-16 code units. U+1F600 (surrogates D83D..) sorts before U+FFFD.
    data = {"�": 1, "\U0001f600": 2}
    assert canonicalize(data) == '{"\U0001f600":2,"�":1}'.encode()


def test_numbers() -> None:
    assert canonicalize([1.0, 0.0, -0.0, 1.5, 100, 1e21]) == b"[1,0,0,1.5,100,1e+21]"


def test_string_escaping_minimal() -> None:
    assert canonicalize('a"b\\c\né/') == '"a\\"b\\\\c\\né/"'.encode()


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), b"bytes", {1: "x"}, object()])
def test_rejects_unsupported(bad: object) -> None:
    with pytest.raises(CanonicalizationError):
        canonicalize(bad)
