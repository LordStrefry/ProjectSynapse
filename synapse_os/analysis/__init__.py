"""Deterministic analysis calculators (epidemiology and biostatistics).

Results come only from documented formulas, never from an AI model, and every calculation carries
the code that reproduces it (Python standard library + SciPy for exact results, and base R).
"""

from __future__ import annotations

from .core import METHOD_VERSION, AnalysisError, Calculation, Calculator
from .dynamics import CALCULATORS as _DYNAMICS
from .measures import CALCULATORS as _MEASURES

CALCULATORS: dict[str, Calculator] = {c.key: c for c in [*_MEASURES, *_DYNAMICS]}


def get(key: str) -> Calculator:
    calculator = CALCULATORS.get(str(key).strip().lower().replace("-", "_"))
    if calculator is None:
        raise LookupError(f"No calculator called “{key}”. Available: {', '.join(CALCULATORS)}")
    return calculator


def catalog() -> list[dict]:
    return [c.spec() for c in CALCULATORS.values()]


def compute(key: str, inputs: dict) -> Calculation:
    return get(key).compute(inputs)


__all__ = ["CALCULATORS", "METHOD_VERSION", "AnalysisError", "Calculation", "Calculator", "catalog", "compute", "get"]
