"""Signatures of the built-in functions. T stands for any type.

A function with several signatures is chosen by its first argument.
"""
from __future__ import annotations

from dataclasses import dataclass

from .graph import BOOL, INT, STR, UNIT, Ty, list_of, option_of

T = Ty("Var", name="T")


@dataclass(frozen=True)
class Sig:
    params: tuple[Ty, ...]
    ret: Ty
    effect: str = ""
    test_only: bool = False


def _s(*params: Ty, ret: Ty, effect: str = "", test_only: bool = False) -> Sig:
    return Sig(params, ret, effect, test_only)


L, LS = list_of(T), list_of(STR)

BUILTINS: dict[str, list[Sig]] = {
    "len": [_s(L, ret=INT), _s(STR, ret=INT)],
    "push": [_s(L, T, ret=L)],
    "concat": [_s(L, L, ret=L)],
    "slice": [_s(L, INT, INT, ret=L), _s(STR, INT, INT, ret=STR)],
    "contains": [_s(L, T, ret=BOOL), _s(STR, STR, ret=BOOL)],
    "sort": [_s(list_of(INT), ret=list_of(INT)), _s(LS, ret=LS)],
    "range": [_s(INT, INT, ret=list_of(INT))],
    "abs": [_s(INT, ret=INT)],
    "min": [_s(INT, INT, ret=INT)],
    "max": [_s(INT, INT, ret=INT)],
    "str": [_s(INT, ret=STR), _s(BOOL, ret=STR), _s(STR, ret=STR)],
    "parse_int": [_s(STR, ret=option_of(INT))],
    "find": [_s(STR, STR, ret=option_of(INT))],
    "split": [_s(STR, STR, ret=LS)],
    "join": [_s(LS, STR, ret=STR)],
    "trim": [_s(STR, ret=STR)],
    "upper": [_s(STR, ret=STR)],
    "lower": [_s(STR, ret=STR)],
    "print": [_s(STR, ret=UNIT, effect="Out")],
    "read_file": [_s(STR, ret=option_of(STR), effect="Fs")],
    "write_file": [_s(STR, STR, ret=UNIT, effect="Fs")],
    "now": [_s(ret=INT, effect="Clock")],
    "printed": [_s(ret=STR, effect="Out", test_only=True)],
    "set_clock": [_s(INT, ret=UNIT, effect="Clock", test_only=True)],
}
