"""Framework for SYNAPSE's deterministic analysis calculators.

A calculator turns validated inputs into a :class:`Calculation`: estimates with confidence
intervals, hypothesis tests, the formulas and method used, assumptions, warnings, literature
references, and code (Python and base R) that reproduces every number. No AI model is involved.

Every printed result line has one format, shared by SYNAPSE and the generated code, so the tests
can check that the preserved code really reproduces the stored results::

    Risk ratio (RR) = 3 (95% CI 1.551 to 5.803)
    Pearson chi-square test: statistic = 13.33, df = 1, p = 0.0002607
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

#: Bumped whenever a formula or default changes, so saved analyses can be re-run and compared.
METHOD_VERSION = 1
MAX_COUNT = 10**12


class AnalysisError(ValueError):
    """Invalid input for a calculator; the message is shown to the user as is."""


# ---------------------------------------------------------------------------- parameters
@dataclass(frozen=True)
class Param:
    name: str
    label: str
    kind: str  # count | integer | number | positive | fraction | confidence | choice | counts | numbers | tables | labels | flag
    default: Any = None
    required: bool = False
    choices: tuple[str, ...] = ()
    help: str = ""
    minimum: float | None = None
    maximum: float | None = None
    designs: tuple[str, ...] = ()  # only relevant to these designs (empty = always)

    def spec(self) -> dict:
        out = {"name": self.name, "label": self.label, "kind": self.kind, "required": self.required,
               "default": self.default, "help": self.help}
        for key in ("choices", "designs"):
            if getattr(self, key):
                out[key] = list(getattr(self, key))
        for key in ("minimum", "maximum"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        return out


CONFIDENCE = Param("confidence", "Confidence level", "confidence", 0.95,
                   help="Two-sided confidence level for intervals, e.g. 0.95 or 95%")

_SPLIT_ROWS = re.compile(r"[;|\n]+")
_SPLIT_CELLS = re.compile(r"[,\s]+")


def _number(value: Any, name: str, *, percent_ok: bool = False) -> float:
    if isinstance(value, bool) or value is None:
        raise AnalysisError(f"{name} must be a number")
    if isinstance(value, (int, float)):
        x = float(value)
    elif isinstance(value, str):
        text = value.strip()
        percent = percent_ok and text.endswith("%")
        if percent:
            text = text[:-1].strip()
        try:
            x = float(text) / 100 if percent else float(text)  # divide: 95 * 0.01 is 0.9500000000000001
        except ValueError:
            raise AnalysisError(f"{name} must be a number, not “{value}”") from None
    else:
        raise AnalysisError(f"{name} must be a number")
    if not math.isfinite(x):
        raise AnalysisError(f"{name} must be a finite number")
    return x


def _count(value: Any, name: str) -> int:
    x = _number(value, name)
    if x < 0 or x != int(x):
        raise AnalysisError(f"{name} must be a whole number of zero or more (got {value})")
    if x > MAX_COUNT:
        raise AnalysisError(f"{name} is implausibly large")
    return int(x)


def _items(value: Any, name: str) -> list:
    if isinstance(value, str):
        return [v for v in _SPLIT_CELLS.split(value.strip()) if v]
    if isinstance(value, (list, tuple)):
        return list(value)
    raise AnalysisError(f"{name} must be a list")


def convert(param: Param, value: Any) -> Any:
    name = param.label
    kind = param.kind
    if kind == "count":
        out = _count(value, name)
    elif kind == "integer":
        x = _number(value, name)
        if x != int(x):
            raise AnalysisError(f"{name} must be a whole number")
        out = int(x)
    elif kind in ("number", "positive"):
        out = _number(value, name)
        if kind == "positive" and out <= 0:
            raise AnalysisError(f"{name} must be greater than zero")
    elif kind == "fraction":
        out = _number(value, name, percent_ok=True)
        if not 0 <= out <= 1:
            raise AnalysisError(f"{name} must be between 0 and 1 (or 0% and 100%)")
    elif kind == "confidence":
        out = _number(value, name, percent_ok=True)
        if out > 1 and out < 100:  # "95" means 95%
            out /= 100
        if not 0.5 <= out < 1:
            raise AnalysisError(f"{name} must be between 0.5 and 1, e.g. 0.95")
    elif kind == "choice":
        key = str(value).strip().lower().replace("_", "-").replace(" ", "-")
        lookup = {c.lower(): c for c in param.choices}
        if key not in lookup:
            raise AnalysisError(f"{name} must be one of: {', '.join(param.choices)}")
        out = lookup[key]
    elif kind == "counts":
        out = [_count(v, name) for v in _items(value, name)]
    elif kind == "numbers":
        out = [_number(v, name) for v in _items(value, name)]
    elif kind == "labels":
        out = ([v.strip() for v in str(value).split(",")] if isinstance(value, str)
               else [str(v).strip() for v in _items(value, name)])
        out = [v[:60] for v in out]
    elif kind == "tables":
        rows = [r for r in _SPLIT_ROWS.split(value.strip()) if r.strip()] if isinstance(value, str) else value
        if not isinstance(rows, (list, tuple)):
            raise AnalysisError(f"{name} must be a list of 2×2 tables")
        out = []
        for row in rows:
            cells = [_count(v, name) for v in _items(row, name)]
            if len(cells) != 4:
                raise AnalysisError(f"Each stratum in {name} needs exactly four counts a, b, c, d")
            out.append(cells)
    elif kind == "flag":
        if isinstance(value, str):
            out = value.strip().lower() in ("1", "true", "yes", "on")
        else:
            out = bool(value)
    else:  # pragma: no cover - programming error
        raise AssertionError(kind)
    if isinstance(out, (int, float)) and not isinstance(out, bool):
        if param.minimum is not None and out < param.minimum:
            raise AnalysisError(f"{name} must be at least {fmt(param.minimum)}")
        if param.maximum is not None and out > param.maximum:
            raise AnalysisError(f"{name} must be at most {fmt(param.maximum)}")
    return out


# ---------------------------------------------------------------------------- results
def fmt(x: Any) -> str:
    """Four significant digits, exactly as C's ``%.4g`` (and therefore R's ``sprintf``) prints."""
    if x is None:
        return "not estimable"
    if isinstance(x, float) and math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    return format(x, ".4g")


@dataclass
class Estimate:
    key: str
    label: str
    value: float | None
    low: float | None = None
    high: float | None = None
    method: str = ""
    note: str = ""
    percent: bool = False
    integer: bool = False
    code: bool = True  # printed by the generated code

    def text(self, value: float | None) -> str:
        if self.integer and value is not None:
            return str(int(value))
        if value is None:
            return fmt(None)
        return f"{fmt(value * 100)}%" if self.percent else fmt(value)

    def line(self, confidence: float) -> str:
        if self.low is not None and self.high is not None:
            return (f"{self.label} = {self.text(self.value)} ({format(confidence * 100, 'g')}% CI "
                    f"{self.text(self.low)} to {self.text(self.high)})")
        return f"{self.label} = {self.text(self.value)}"


@dataclass
class TestResult:
    key: str
    label: str
    p: float
    statistic: float | None = None
    df: float | None = None
    method: str = ""
    code: bool = True

    def line(self) -> str:
        parts = []
        if self.statistic is not None:
            parts.append(f"statistic = {fmt(self.statistic)}")
        if self.df is not None:
            parts.append(f"df = {fmt(self.df)}")
        parts.append(f"p = {fmt(self.p)}")
        return f"{self.label}: " + ", ".join(parts)


@dataclass
class Calculation:
    calculator: str
    title: str
    inputs: dict
    confidence: float | None
    estimates: list[Estimate]
    tests: list[TestResult] = field(default_factory=list)
    formulas: list[str] = field(default_factory=list)
    method: str = ""
    assumptions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    python: str = ""
    r: str = ""
    table: dict | None = None
    series: dict | None = None
    method_version: int = METHOD_VERSION

    def lines(self) -> list[str]:
        conf = self.confidence or 0.95
        return [e.line(conf) for e in self.estimates] + [t.line() for t in self.tests]

    def code_lines(self) -> list[str]:
        conf = self.confidence or 0.95
        return [e.line(conf) for e in self.estimates if e.code] + [t.line() for t in self.tests if t.code]

    def all_notes(self) -> list[str]:
        return list(self.notes) + [f"{e.label}: {e.note}" for e in self.estimates if e.note]

    def report(self, *, table_rows: int = 60, indent: str = "  ") -> str:
        """Plain-text results: the data table, estimates and tests, then warnings and notes."""
        out = [self.title]
        if self.table and len(self.table["rows"]) <= table_rows:
            out += [indent + line for line in text_table(self.table)] + [""]
        out += [indent + line for line in self.lines()]
        if self.warnings:
            out += ["", "Warnings"] + [f"{indent}! {w}" for w in self.warnings]
        notes = self.all_notes()
        if notes:
            out += ["", "Notes"] + [f"{indent}- {n}" for n in notes]
        return "\n".join(out)

    def get(self, key: str) -> Estimate | TestResult:
        for item in [*self.estimates, *self.tests]:
            if item.key == key:
                return item
        raise KeyError(key)

    def compact_results(self) -> dict:
        """Numbers for the note's frontmatter (machine-readable, Dataview-friendly)."""
        out: dict[str, Any] = {}
        for e in self.estimates:
            if e.value is None:
                continue
            if e.low is not None and e.high is not None:
                out[e.key] = [_round(e.value), _round(e.low), _round(e.high)]
            else:
                out[e.key] = _round(e.value)
        for t in self.tests:
            out[f"{t.key}_p"] = _round(t.p)
        return out

    def to_dict(self) -> dict:
        data = asdict(self)
        data["lines"] = self.lines()
        for item in data["estimates"]:
            for key in ("value", "low", "high"):
                item[key] = _json_number(item[key])
        for item in data["tests"]:
            for key in ("p", "statistic", "df"):
                item[key] = _json_number(item[key])
        return data


def text_table(table: dict) -> list[str]:
    """A data table as aligned plain-text lines (header, rule, rows)."""
    rows = [[str(c) for c in table["columns"]]] + [[str(c) for c in row] for row in table["rows"]]
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = []
    for i, row in enumerate(rows):
        lines.append("  ".join(cell.ljust(w) for cell, w in zip(row, widths)).rstrip())
        if i == 0:
            lines.append("  ".join("-" * w for w in widths))
    return lines


def _round(x: float) -> float | str:
    if isinstance(x, float) and math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    return float(f"{x:.6g}")


def _json_number(x: Any) -> Any:
    if isinstance(x, float) and not math.isfinite(x):
        return "Inf" if x > 0 else ("-Inf" if x < 0 else None)
    return x


# ---------------------------------------------------------------------------- code templates
_SLOT = re.compile(r"<<(\w+)>>")


def fill(template: str, **values: str) -> str:
    """Replace ``<<name>>`` slots; a missing value is a programming error."""
    return _SLOT.sub(lambda m: values[m.group(1)], template)


def py_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(py_literal(v) for v in value) + "]"
    raise TypeError(type(value))


def r_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "c(" + ", ".join(r_literal(v) for v in value) + ")"
    raise TypeError(type(value))


PY_HEADER = '''\
# SYNAPSE · <<title>>
# Reproduces SYNAPSE's deterministic calculation (method version <<version>>).
# Python 3.8+ standard library<<scipy>>.
import math
from statistics import NormalDist

confidence = <<confidence>>
z = NormalDist().inv_cdf(0.5 + confidence / 2)


def num(x):
    return "Inf" if x == math.inf else "-Inf" if x == -math.inf else format(x, ".4g")


def show(label, value, low=None, high=None, percent=False):
    k, unit = (100, "%") if percent else (1, "")
    ci = "" if low is None else f" ({confidence * 100:g}% CI {num(low * k)}{unit} to {num(high * k)}{unit})"
    print(f"{label} = {num(value * k)}{unit}{ci}")


def show_test(label, p, statistic=None, df=None):
    parts = [f"statistic = {num(statistic)}"] if statistic is not None else []
    parts += [f"df = {num(df)}"] if df is not None else []
    print(f"{label}: " + ", ".join(parts + [f"p = {num(p)}"]))

'''

R_HEADER = '''\
# SYNAPSE · <<title>>
# Reproduces SYNAPSE's deterministic calculation (method version <<version>>) in base R.
confidence <- <<confidence>>
z <- qnorm(0.5 + confidence / 2)

show <- function(label, value, low = NULL, high = NULL, percent = FALSE) {
  k <- if (percent) 100 else 1
  unit <- if (percent) "%" else ""
  ci <- if (is.null(low)) "" else
    sprintf(" (%g%% CI %.4g%s to %.4g%s)", confidence * 100, low * k, unit, high * k, unit)
  cat(sprintf("%s = %.4g%s%s\\n", label, value * k, unit, ci))
}
show_test <- function(label, p, statistic = NULL, df = NULL) {
  parts <- c(if (!is.null(statistic)) sprintf("statistic = %.4g", statistic),
             if (!is.null(df)) sprintf("df = %.4g", df), sprintf("p = %.4g", p))
  cat(sprintf("%s: %s\\n", label, paste(parts, collapse = ", ")))
}

'''

SCIPY_IMPORT = '''
try:  # the exact results need SciPy: pip install scipy
    from scipy import stats
except ImportError:
    stats = None
    print("(SciPy is not installed, so the exact results are skipped)")
'''


def header(language: str, title: str, confidence: float | None, *, scipy: bool = False) -> str:
    template = PY_HEADER if language == "python" else R_HEADER
    conf = confidence if confidence is not None else 0.95
    text = fill(template, title=title, version=str(METHOD_VERSION),
                confidence=repr(conf), scipy=" (plus SciPy for the exact results)" if scipy else "")
    if language == "python" and scipy:
        text += SCIPY_IMPORT.lstrip("\n") + "\n"
    return text


# ---------------------------------------------------------------------------- registry
@dataclass(frozen=True)
class Calculator:
    key: str
    title: str
    category: str
    summary: str
    params: tuple[Param, ...]
    run: Callable[[dict], Calculation]
    designs: tuple[str, ...] = ()

    def spec(self) -> dict:
        return {"key": self.key, "title": self.title, "category": self.category, "summary": self.summary,
                "designs": list(self.designs), "params": [p.spec() for p in self.params]}

    def validate(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise AnalysisError("Inputs must be a mapping of parameter names to values")
        known = {p.name: p for p in self.params}
        unknown = sorted(set(raw) - set(known))
        if unknown:
            raise AnalysisError(f"Unknown input(s) for {self.title}: {', '.join(unknown)}. "
                                f"Expected: {', '.join(known)}")
        values: dict[str, Any] = {}
        for p in self.params:
            given = raw.get(p.name)
            if given is None or given == "":
                values[p.name] = p.default
            else:
                values[p.name] = convert(p, given)
        design = values.get("design")
        for p in self.params:
            relevant = not p.designs or design in p.designs
            if p.required and relevant and values[p.name] is None:
                where = f" for the {design} design" if p.designs else ""
                raise AnalysisError(f"{p.label} ({p.name}) is required{where}")
        return values

    def compute(self, raw: dict) -> Calculation:
        values = self.validate(raw)
        calc = self.run(values)
        calc.inputs = {k: v for k, v in values.items() if v is not None}
        return calc


def null_note(label: str, est: Estimate, null: float, confidence: float) -> str | None:
    """A factual statement about whether the interval contains the null value."""
    if est.low is None or est.high is None or est.value is None:
        return None
    pct = format(confidence * 100, "g")
    inside = est.low <= null <= est.high
    where = "includes" if inside else "excludes"
    return (f"The {pct}% confidence interval for the {label} ({est.text(est.low)} to "
            f"{est.text(est.high)}) {where} the null value {fmt(null)}.")
