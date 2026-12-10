"""The ``synapse`` command line.

Run ``synapse --help`` for the list of commands. Every command works without the web server.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from . import __version__


def _app(args, *, startup: bool = False):
    from .app import Synapse

    app = Synapse(args.home)
    if getattr(args, "vault", None):
        app.config.vault.path = str(Path(args.vault).expanduser().resolve())
    if startup:
        app.startup(watch=False, background=False)
    return app


def _print(data, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    elif isinstance(data, dict):
        for key, value in data.items():
            print(f"{key:>22}: {value}")
    else:
        print(data)


# ---------------------------------------------------------------------------------------------- commands
def cmd_init(args) -> int:
    from .app import Synapse

    app = Synapse(args.home)
    if args.vault:
        vault = Path(args.vault).expanduser().resolve()
        if vault.exists() and any(vault.iterdir()) and not (vault / "99 - System" / "vault.json").exists():
            if not args.existing:
                print(f"'{vault}' already contains files and is not a SYNAPSE vault.\n"
                      "SYNAPSE will not modify an existing vault without your permission. Re-run with "
                      "--existing to add the SYNAPSE folders to it (your notes are left untouched), or "
                      "choose an empty folder.")
                return 2
        app.config.vault.path = str(vault)
    app.save_config()
    created = app.init_vault()
    report = app.refresh_index()
    print(f"SYNAPSE home : {app.paths.home}")
    print(f"Vault        : {app.config.vault_path}")
    print(f"Created      : {len(created)} files/folders")
    print(f"Indexed      : {report.added} new, {report.updated} updated notes")
    print("\nNext: run `synapse start` and open the link it prints. Open the vault folder in Obsidian "
          "with 'Open folder as vault'.")
    app.shutdown()
    return 0


def cmd_status(args) -> int:
    app = _app(args)
    db = app.db
    data = {
        "version": __version__,
        "home": str(app.paths.home),
        "vault": str(app.config.vault_path),
        "vault_exists": app.config.vault_path.exists(),
        "schema_version": db.schema_version(),
        "notes": db.scalar("SELECT COUNT(*) FROM notes"),
        "relationships": db.scalar("SELECT COUNT(*) FROM links WHERE kind = 'relation'"),
        "links": db.scalar("SELECT COUNT(*) FROM links"),
        "claims": db.scalar("SELECT COUNT(*) FROM claims"),
        "sources": db.scalar("SELECT COUNT(*) FROM sources"),
        "conversations": db.scalar("SELECT COUNT(*) FROM conversations"),
        "open_review_items": db.scalar("SELECT COUNT(*) FROM review_items WHERE status = 'open'"),
        "zero_cost_mode": app.config.cost.zero_cost_mode,
    }
    _print(data, args.json)
    app.shutdown()
    return 0


def cmd_rebuild(args) -> int:
    app = _app(args)
    report = app.indexer.rebuild()
    _print(report.as_dict(), args.json)
    app.shutdown()
    return 0


def cmd_doctor(args) -> int:
    from .hardware import detect

    app = _app(args)
    ocfg = app.config.providers.ollama
    report = detect(app.paths.home, app.config.vault_path, ocfg.base_url if ocfg.enabled else None)
    report["config"] = {
        "zero_cost_mode": app.config.cost.zero_cost_mode,
        "ollama": {"enabled": ocfg.enabled, "chat_model": ocfg.chat_model or "(not set)",
                   "embed_model": ocfg.embed_model or "(not set)"},
        "claude_code": {"enabled": app.config.providers.claude_code.enabled},
        "anthropic_api": {"enabled": app.config.providers.anthropic_api.enabled},
    }
    if args.json:
        _print(report, True)
        app.shutdown()
        return 0
    cpu, mem = report["cpu"], report["memory"]
    print("SYNAPSE doctor\n==============")
    print(f"OS        : {report['os']['system']} {report['os']['release']} ({report['os']['machine']})")
    print(f"Python    : {report['python']}")
    print(f"CPU       : {cpu['name']} ({cpu['logical_cores']} logical cores)")
    print(f"Memory    : {mem['total_gb']} GB total, {mem['available_gb']} GB available")
    if report["gpus"]:
        for gpu in report["gpus"]:
            print(f"GPU       : {gpu['name']}" + (f" ({gpu['vram_gb']} GB)" if gpu.get("vram_gb") else ""))
    else:
        print("GPU       : none detected (local models will run on the CPU)")
    disk = report["disk"]["vault"] or {}
    print(f"Disk      : {disk.get('free_gb')} GB free at {disk.get('path')}")
    print("\nTools")
    for name, info in report["tools"].items():
        print(f"  [{'x' if info['found'] else ' '}] {name:<10} {info['purpose']}")
    if "ollama" in report:
        ol = report["ollama"]
        if ol["reachable"]:
            names = ", ".join(m["name"] for m in ol["models"]) or "no models pulled yet"
            print(f"\nOllama    : running (v{ol['version']}); models: {names}")
        else:
            print("\nOllama    : not reachable at " + ocfg.base_url)
    rec = report["recommendation"]
    print("\nLocal model recommendation (free, runs on this computer)")
    print(f"  Tier: {rec['tier']} - {rec['rationale']}")
    if rec["chat_model"]:
        print(f"  ollama pull {rec['chat_model']}")
        if rec["light_model"] != rec["chat_model"]:
            print(f"  ollama pull {rec['light_model']}")
        print(f"  ollama pull {rec['embed_model']}")
        print(f"  then: synapse config set providers.ollama.chat_model {rec['chat_model']}")
        print(f"        synapse config set providers.ollama.light_model {rec['light_model']}")
        print(f"        synapse config set providers.ollama.embed_model {rec['embed_model']}")
        print(f"  ({rec['verify_note']})")
    from .remote import detect as detect_remote

    remote = detect_remote(app.config.server.port)
    print(f"\nOther devices: {remote.summary()}" + ("" if remote.url else " (run `synapse remote`)"))
    print(f"\nZero-cost mode: {'ON' if app.config.cost.zero_cost_mode else 'OFF'}")
    app.shutdown()
    return 0


def _set_dotted(data: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cursor = data
    for part in parts[:-1]:
        if part not in cursor or not isinstance(cursor[part], dict):
            raise KeyError(f"Unknown setting: {dotted}")
        cursor = cursor[part]
    if parts[-1] not in cursor:
        raise KeyError(f"Unknown setting: {dotted}")
    cursor[parts[-1]] = value


def cmd_config(args) -> int:
    from .config import SynapseConfig

    app = _app(args)
    if args.action == "show":
        _print(app.config.model_dump(mode="json"), True)
    elif args.action == "path":
        print(app.paths.config_file)
    elif args.action == "set":
        if not args.key or args.value is None:
            print("usage: synapse config set <dotted.key> <value>")
            return 2
        data = app.config.model_dump(mode="json")
        try:
            value = json.loads(args.value)
        except json.JSONDecodeError:
            value = args.value
        if args.key == "cost.zero_cost_mode" and value is False and not args.yes:
            print("Turning zero-cost mode off allows metered providers you have separately enabled "
                  "(for example the Anthropic API) to incur charges within your configured budget.\n"
                  "Re-run with --yes to confirm.")
            return 2
        try:
            _set_dotted(data, args.key, value)
            app.config = SynapseConfig.model_validate(data)
        except (KeyError, ValueError) as exc:
            print(f"Could not set {args.key}: {exc}")
            return 2
        app.save_config()
        print(f"{args.key} = {json.dumps(value)}")
    app.shutdown()
    return 0


def cmd_secret(args) -> int:
    from .secrets import SecretStore

    app = _app(args)
    store = SecretStore(app.paths)
    if args.action == "set":
        value = getpass.getpass(f"Value for secret '{args.name}' (input hidden): ")
        if not value:
            print("Nothing entered; secret unchanged.")
            return 1
        backend = store.set(args.name, value)
        print(f"Saved '{args.name}' in {backend}. It is never written to your vault or config file.")
    elif args.action == "delete":
        store.delete(args.name)
        print(f"Deleted '{args.name}'.")
    elif args.action == "list":
        for name in store.names():
            print(name)
    app.shutdown()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="synapse", description="SYNAPSE - personal knowledge operating system")
    parser.add_argument("--version", action="version", version=f"synapse {__version__}")
    parser.add_argument("--home", help="SYNAPSE data folder (default: per-user app-data folder or $SYNAPSE_HOME)")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("init", help="create the configuration and the vault")
    p.add_argument("--vault", help="vault folder (default: ~/SYNAPSE Vault)")
    p.add_argument("--existing", action="store_true",
                   help="allow adding SYNAPSE folders to an existing non-empty folder (no notes are modified)")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("status", help="show knowledge base statistics")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("rebuild", help="rebuild every index and the graph from the vault files")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rebuild)

    p = sub.add_parser("doctor", help="inspect hardware/tools and recommend local AI models")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("config", help="show or change settings")
    p.add_argument("action", choices=["show", "set", "path"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--yes", action="store_true", help="confirm cost-relevant changes")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("secret", help="store API keys outside the vault (OS keyring when available)")
    p.add_argument("action", choices=["set", "delete", "list"])
    p.add_argument("name", nargs="?")
    p.set_defaults(func=cmd_secret)

    _register_extensions(sub)
    return parser


def _register_extensions(sub) -> None:
    """Commands provided by optional subsystems register themselves here."""
    from . import cli_analysis, cli_extra, cli_knowledge, cli_library, cli_projects, cli_research, cli_server

    cli_analysis.register(sub)
    cli_extra.register(sub)
    cli_knowledge.register(sub)
    cli_library.register(sub)
    cli_projects.register(sub)
    cli_research.register(sub)
    cli_server.register(sub)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
