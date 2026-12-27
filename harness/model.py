"""What the harness needs from a model, independent of any provider.

A conversation is a list of plain dictionaries:
  {"role": "user", "text": ...}
  {"role": "assistant", ...a Reply as a dictionary}
  {"role": "tools", "results": [{"id", "name", "output"}, ...]}
An adapter turns these into a provider's format, and the provider's answer into a Reply.
"""
from __future__ import annotations

import importlib
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol


class ModelError(Exception):
    """The provider failed, even after the adapter's own retries. The run does not count."""


@dataclass
class Usage:
    input: int = 0        # not cached
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0

    def add(self, other: "Usage") -> None:
        for k, v in asdict(other).items():
            setattr(self, k, getattr(self, k) + v)

    def cost(self, prices: dict[str, float]) -> float:
        """In the currency of `prices`, which are per million tokens of each kind."""
        return sum(v * prices[k] for k, v in asdict(self).items()) / 1e6


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict            # or the text itself, if it was not a valid JSON object


@dataclass
class Reply:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stop: str = "end"     # end, tools, length (cut off) or refused
    raw: Any = None       # provider data that must be sent back unchanged; must be JSON

    def to_json(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_json(j: dict) -> "Reply":
        return Reply(j["text"], [ToolCall(**c) for c in j["calls"]], Usage(**j["usage"]), j["stop"], j["raw"])


class Model(Protocol):
    name: str

    def complete(self, system: str, tools: list[dict], messages: list[dict]) -> Reply: ...


def make_model(spec: str, settings: dict, task, interface: str, seed: int) -> Model:
    """Create a model from "module:function", called as function(task, interface, seed, **settings).
    Real models must ignore the task; only the fake ones in `fake.py` look at it."""
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)(task, interface, seed, **settings)
