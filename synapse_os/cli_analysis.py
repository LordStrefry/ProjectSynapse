"""Deterministic epidemiology calculators on the command line: ``synapse calc ...``."""

from __future__ import annotations

import json
import sys

from .analysis import CALCULATORS, AnalysisError, compute, get


def _print_catalog() -> None:
    category = None
    for calc in CALCULATORS.values():
        if calc.category != category:
            category = calc.category
            print(f"\n{category}")
        print(f"  {calc.key:24s} {calc.title}")
    print("\nsynapse calc show NAME lists a calculator's inputs; synapse calc NAME key=value ... runs it.")


def _print_spec(name: str) -> None:
    calc = get(name)
    print(f"{calc.title}\n{calc.summary}\n")
    for p in calc.params:
        bits = [p.kind]
        if p.required:
            bits.append("required" + (f" for {', '.join(p.designs)}" if p.designs else ""))
        elif p.designs:
            bits.append(f"for {', '.join(p.designs)}")
        if p.default is not None:
            bits.append(f"default {p.default}")
        if p.choices:
            bits.append("one of " + "|".join(p.choices))
        print(f"  {p.name:26s} {p.label} ({'; '.join(bits)})" + (f"\n  {'':26s} {p.help}" if p.help else ""))


def _inputs(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        if "=" not in pair:
            raise AnalysisError(f"Inputs are key=value pairs, e.g. a=30 (got “{pair}”).")
        key, value = pair.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def _print_calculation(calc) -> None:
    print(calc.report())
    print("\nComputed deterministically (no AI). Reproducible code: add --code python or --code r.")


def cmd_calc(args) -> int:
    action = args.action
    try:
        if action in (None, "list"):
            _print_catalog()
            return 0
        if action == "show":
            if not args.rest:
                print("Which calculator? e.g. synapse calc show two_by_two", file=sys.stderr)
                return 2
            _print_spec(args.rest[0])
            return 0
        if action == "rerun":
            if not args.rest:
                print("Which analysis note? e.g. synapse calc rerun \"Risk ratio — dengue cohort\"", file=sys.stderr)
                return 2
            from .cli_extra import _app

            out = _app(args).analysis.rerun(args.rest[0])
            if args.json:
                print(json.dumps(out, indent=2, ensure_ascii=False))
            elif out["changed"]:
                print(f"{out['note']['title']}: results differ from the stored ones")
                for d in out["differences"]:
                    print(f"  {d['result']}: stored {d['stored']}, now {d['now']}")
            else:
                print(f"{out['note']['title']}: re-run gives the stored results "
                      f"(method version {out['method_version']}).")
            return 0
        calc = compute(action, _inputs(args.rest))
    except LookupError as exc:
        print(str(exc).strip("'\""), file=sys.stderr)
        return 1
    except AnalysisError as exc:
        print(f"Cannot calculate: {exc}", file=sys.stderr)
        return 1
    if args.code:
        print(calc.python if args.code == "python" else calc.r)
        return 0
    saved = None
    if args.save:
        from .cli_extra import _app

        try:
            saved = _app(args).analysis.save(calc, title=args.title, question=args.question, project=args.project,
                                             actor="cli")
        except LookupError as exc:
            print(str(exc).strip("'\""), file=sys.stderr)
            return 1
    if args.json:
        out = calc.to_dict()
        if saved:
            out["note"] = saved
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    _print_calculation(calc)
    if saved:
        print(f"Saved to the vault: {saved['path']}")
    return 0


def register(sub) -> None:
    p = sub.add_parser("calc", aliases=["epi"], help="deterministic epidemiology and biostatistics calculators")
    p.add_argument("action", nargs="?", help="list, show, rerun, or a calculator name such as two_by_two")
    p.add_argument("rest", nargs="*", help="key=value inputs (or the calculator for show, the note for rerun)")
    p.add_argument("--save", action="store_true", help="save the analysis as a note in the vault")
    p.add_argument("--title", help="title of the saved analysis note")
    p.add_argument("--question", help="the question this analysis answers (saved with it)")
    p.add_argument("--project", help="attach the saved analysis to this project")
    p.add_argument("--code", choices=["python", "r"], help="print the reproducible code instead of the results")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_calc)
