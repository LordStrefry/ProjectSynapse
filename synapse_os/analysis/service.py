"""Analyses in the vault: save a calculation as an ordinary Markdown note and re-run saved ones.

An analysis note holds everything needed to trust and reproduce the result without SYNAPSE: the
inputs, the data table, results with intervals, tests, warnings, the method and formulas,
assumptions, literature references and the code (Python and R). The frontmatter also carries the
inputs and rounded results in machine-readable form, so the analysis can be re-run when a method
improves and compared with what was stored.
"""

from __future__ import annotations

import math
from typing import Any

from ..util import loads, utcnow
from ..vault.markdown import link_name, link_target
from . import CALCULATORS, METHOD_VERSION, catalog, compute, get
from .core import AnalysisError, Calculation, fmt

DOMAINS = {"sample_size": "biostatistics", "proportion": "biostatistics", "diagnostic": "biostatistics",
           "vaccine_effectiveness": "vaccines"}

# Concept notes an analysis links to when (and only when) they already exist in the vault.
CONCEPTS = {
    "two_by_two": ["Risk ratio", "Relative risk", "Odds ratio", "Risk difference", "Attributable fraction",
                   "Number needed to treat", "Fisher's exact test", "Chi-square test", "Cohort study",
                   "Case-control study", "Cross-sectional study"],
    "stratified": ["Mantel-Haenszel method", "Stratified analysis", "Confounding", "Effect modification",
                   "Odds ratio", "Risk ratio"],
    "rates": ["Incidence rate", "Rate ratio", "Person-time", "Incidence"],
    "proportion": ["Prevalence", "Attack rate", "Confidence interval"],
    "diagnostic": ["Sensitivity and specificity", "Sensitivity", "Specificity", "Positive predictive value",
                   "Negative predictive value", "Likelihood ratio", "Screening"],
    "smr": ["Standardized mortality ratio", "Standardized incidence ratio", "Indirect standardization"],
    "direct_standardization": ["Age standardization", "Direct standardization", "Age-adjusted rate"],
    "sample_size": ["Sample size", "Statistical power", "Power analysis"],
    "vaccine_effectiveness": ["Vaccine effectiveness", "Vaccine efficacy", "Test-negative design",
                              "Screening method"],
    "herd_immunity": ["Herd immunity", "Herd immunity threshold", "Basic reproduction number"],
    "growth": ["Epidemic growth rate", "Doubling time", "Generation interval", "Serial interval",
               "Basic reproduction number", "Reproduction number"],
    "compartmental": ["SIR model", "SEIR model", "Compartmental model", "Basic reproduction number",
                      "Final size", "Herd immunity threshold"],
}
LINKABLE = ("concept", "entity", "procedure", "note", "moc")


def _cell(value: Any) -> str:
    text = str(value) if value is not None else ""
    return text.replace("|", "\\|").replace("\n", " ") or " "


def md_table(columns: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(_cell(c) for c in columns) + " |", "|" + "|".join("---" for _ in columns) + "|"]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def show_input(value: Any) -> str:
    """Inputs exactly as entered (never rounded)."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, list):
        if value and isinstance(value[0], list):
            return "; ".join(" ".join(show_input(x) for x in row) for row in value)
        return ", ".join(show_input(x) for x in value)
    return str(value)


def render_sections(calc: Calculation, *, question: str | None = None,
                    links: list[str] | None = None) -> list[tuple[str, str]]:
    calculator = get(calc.calculator)
    labels = {p.name: p.label for p in calculator.params}
    pct = format((calc.confidence or 0.95) * 100, "g")
    sections: list[tuple[str, str]] = []
    if question:
        sections.append(("Question", question.strip()))
    sections.append(("Inputs", md_table(["Input", "Value"],
                                        [[labels.get(k, k), show_input(v)] for k, v in calc.inputs.items()])))
    if calc.table:
        sections.append(("Data", md_table(calc.table["columns"], calc.table["rows"])))
    has_ci = any(e.low is not None for e in calc.estimates)
    rows = []
    for e in calc.estimates:
        ci = f"{e.text(e.low)} to {e.text(e.high)}" if e.low is not None and e.high is not None else ""
        rows.append([e.label, e.text(e.value)] + ([ci] if has_ci else []) + [e.method or ""])
    results = [md_table(["Measure", "Estimate"] + ([f"{pct}% CI"] if has_ci else []) + ["Method"], rows)]
    if calc.tests:
        results += ["", md_table(["Test", "Statistic", "df", "p-value", "Method"],
                                 [[t.label, fmt(t.statistic) if t.statistic is not None else "",
                                   fmt(t.df) if t.df is not None else "", fmt(t.p), t.method] for t in calc.tests])]
    if calc.warnings:
        results += ["", "> [!warning] Check before relying on these results"]
        results += [f"> - {w}" for w in calc.warnings]
    notes = list(calc.notes) + [f"{e.label}: {e.note}" for e in calc.estimates if e.note]
    if notes:
        results += [""] + [f"- {n}" for n in notes]
    sections.append(("Results", "\n".join(results)))
    method = [calc.method] + [f"\n$$\n{f}\n$$" for f in calc.formulas]
    sections.append(("Method", "\n".join(method)))
    sections.append(("Assumptions", "\n".join(f"- {a}" for a in calc.assumptions)))
    code = ["Run either version to reproduce the results above. SYNAPSE's test suite checks the Python version "
            "against these numbers automatically; the R version mirrors the same formulas in base R.", "",
            "### Python", "", "```python", calc.python.rstrip("\n"), "```", "", "### R", "", "```r",
            calc.r.rstrip("\n"), "```"]
    sections.append(("Reproducible code", "\n".join(code)))
    if links:
        sections.append(("Concepts", " · ".join(links)))
    sections.append(("References", "\n".join(f"{i}. {ref}" for i, ref in enumerate(calc.references, 1))))
    return sections


class AnalysisService:
    def __init__(self, app):
        self.app = app

    @staticmethod
    def catalog() -> list[dict]:
        return catalog()

    @staticmethod
    def compute(calculator: str, inputs: dict) -> Calculation:
        return compute(calculator, inputs)

    def _concept_links(self, calc: Calculation) -> list[str]:
        links, seen = [], set()
        for name in CONCEPTS.get(calc.calculator, []):
            row = self.app.notes.find_by_name(name, types=LINKABLE)
            if row and row["id"] not in seen:
                seen.add(row["id"])
                links.append(f"[[{link_target(row['path'])}|{row['title']}]]")
        return links

    def save(self, calc: Calculation, *, title: str | None = None, question: str | None = None,
             project: str | None = None, privacy: str | None = None, actor: str = "user") -> dict:
        project_row = None
        if project:
            project_row = self.app.projects.resolve(project)
            if project_row is None:
                raise LookupError(f"No project called “{project}”.")
        stamp = utcnow().strftime("%Y-%m-%d %H:%M")
        title = " ".join((title or f"{calc.title} — {stamp}").split())[:150]
        frontmatter = {
            "calculator": calc.calculator, "method_version": calc.method_version, "inputs": calc.inputs,
            "results": calc.compact_results(), "status": "computed",
            "computed_by": "SYNAPSE deterministic calculator (no AI)",
            "domain": DOMAINS.get(calc.calculator, "epidemiology"), "tags": ["analysis"],
        }
        if project_row:
            frontmatter["projects"] = [f"[[{link_target(project_row['path'])}]]"]
        callout = (f"> [!info] Computed by SYNAPSE\n> Deterministic calculator `{calc.calculator}` (method version "
                   f"{calc.method_version}), {stamp} UTC. No AI model produced these numbers, and the code below "
                   "reproduces them. They are only as good as the inputs: check those first.")
        ref = self.app.notes.create(note_type="analysis", title=title, frontmatter=frontmatter, privacy=privacy,
                                    body_prefix=callout,
                                    extra_sections=render_sections(calc, question=question,
                                                                   links=self._concept_links(calc)),
                                    history=f"Computed with `{calc.calculator}` (method version {calc.method_version})")
        self.app.sentinel.audit(actor, "analysis-saved", ref.path, calc.calculator)
        return {"id": ref.id, "path": ref.path, "title": ref.title}

    def _row(self, ref: str):
        """A note by id, path, [[link]], title, alias or file name."""
        ref = str(ref).strip()
        if ref.startswith("[[") and ref.endswith("]]"):
            ref = link_name(ref[2:-2])
        try:
            return self.app.notes.get_row(ref)
        except LookupError:
            row = self.app.notes.find_by_name(ref, types=("analysis",)) or self.app.notes.find_by_name(ref)
            if row is None:
                raise LookupError(f"No saved analysis called “{ref}”.") from None
            return row

    def rerun(self, ref: str) -> dict:
        """Recompute a saved analysis from its frontmatter inputs and compare with the stored results."""
        row = self._row(ref)
        if row["type"] != "analysis":
            raise AnalysisError(f"“{row['title']}” is not a saved analysis.")
        fm = loads(row["frontmatter"], {}) or {}
        key, inputs = fm.get("calculator"), fm.get("inputs")
        if key not in CALCULATORS or not isinstance(inputs, dict):
            raise AnalysisError("This analysis note has no calculator and inputs in its frontmatter to re-run.")
        calc = compute(key, inputs)
        stored = fm.get("results") or {}
        fresh = calc.compact_results()
        differences = []
        for name in sorted(set(stored) | set(fresh)):
            if not _same(stored.get(name), fresh.get(name)):
                differences.append({"result": name, "stored": stored.get(name), "now": fresh.get(name)})
        return {"note": {"id": row["id"], "path": row["path"], "title": row["title"]},
                "stored_method_version": fm.get("method_version"), "method_version": METHOD_VERSION,
                "changed": bool(differences), "differences": differences, "calculation": calc.to_dict()}


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-12)
    return a == b
