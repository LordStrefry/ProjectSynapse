"""CLI commands for the server and devices: start, pair, devices, remote, ask."""

from __future__ import annotations

import ipaddress
import json
import socket
import subprocess
import sys
import threading
import webbrowser

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _app(args):
    from .cli import _app as make

    return make(args)


def _is_loopback(host: str) -> bool:
    if host in LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def tailscale_info() -> dict:
    """Best-effort: is Tailscale installed and what is this computer's tailnet name? (read-only)"""
    from .remote import find_tailscale

    exe = find_tailscale()
    if not exe:
        return {"installed": False}
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=6,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(out.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"installed": True, "running": False}
    me = data.get("Self") or {}
    dns = (me.get("DNSName") or "").rstrip(".")
    ips = me.get("TailscaleIPs") or []
    return {"installed": True, "running": data.get("BackendState") == "Running", "dns_name": dns,
            "ipv4": next((ip for ip in ips if "." in ip), None)}


def _port_in_use(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return True
    return False


def cmd_start(args) -> int:
    from .server import serve
    from .server.auth import SCOPES, DeviceAuth

    app = _app(args)
    cfg = app.config
    host = args.host or cfg.server.host
    port = args.port or cfg.server.port
    if host == "tailscale":
        ts = tailscale_info()
        if not ts.get("ipv4"):
            print("Tailscale does not appear to be running on this computer; cannot bind to its address.")
            return 2
        host = ts["ipv4"]
    if not _is_loopback(host):
        print(f"WARNING: listening on {host} makes SYNAPSE reachable from other devices on that network. Every request "
              "still needs a paired device, but the recommended setup keeps SYNAPSE on 127.0.0.1 and uses "
              "Tailscale Serve for the phone (see `synapse remote`).")
        if host in ("0.0.0.0", "::") and not args.yes:
            print("Refusing to listen on all interfaces without --yes.")
            return 2
    if _port_in_use(host, port):
        print(f"Port {port} on {host} is already in use. Is SYNAPSE already running? Open http://127.0.0.1:{port}/ "
              "or choose another port with --port.")
        return 1
    print("Starting SYNAPSE...")
    report = app.startup(watch=cfg.vault.watch, background=True)
    scan = report["scan"]
    auth = DeviceAuth(app)
    code = auth.create_pairing_code(kind="bootstrap", scopes=list(SCOPES), label="This computer", created_by="cli")
    local = f"http://127.0.0.1:{port}"
    link = f"{local}/#pair={code['code']}"
    print(f"\n  SYNAPSE {__import__('synapse_os').__version__}")
    print(f"  Vault      : {cfg.vault_path}")
    print(f"  Notes      : {app.db.scalar('SELECT COUNT(*) FROM notes')} indexed "
          f"({scan.get('added', 0)} new, {scan.get('updated', 0)} updated since last run)")
    print(f"  Intelligence: {app.ai.best_label('standard')} (zero-cost mode {'ON' if cfg.cost.zero_cost_mode else 'OFF'})")
    print(f"\n  Open this link on THIS computer to sign in (valid 10 minutes, single use):\n\n    {link}\n")
    print(f"  Afterwards just open {local}/ - your browser stays signed in.")
    print("  Phone: run `synapse pair` (or Settings -> Devices in the interface). Stop with Ctrl+C.\n")
    sys.stdout.flush()

    def opened():
        if cfg.server.open_browser and not args.no_browser:
            threading.Timer(0.3, lambda: webbrowser.open(link)).start()

    try:
        serve(app, host=host, port=port, log_level="warning" if not args.verbose else "info", on_started=opened)
    finally:
        app.shutdown()
    return 0


def cmd_pair(args) -> int:
    from .server.auth import DEFAULT_DEVICE_SCOPES, DeviceAuth

    app = _app(args)
    auth = DeviceAuth(app)
    if args.desktop:
        info = auth.create_pairing_code(kind="bootstrap", scopes=["read", "write", "ask", "voice", "admin"],
                                        label="This computer", created_by="cli")
        print(f"Open on this computer (valid 10 minutes): http://127.0.0.1:{app.config.server.port}/#pair={info['code']}")
        app.shutdown()
        return 0
    scopes = list(DEFAULT_DEVICE_SCOPES) + (["admin"] if args.admin else [])
    info = auth.create_pairing_code(scopes=scopes, label=args.label or "Phone", created_by="cli")
    base = app.config.server.public_base_url
    print(f"Pairing code: {info['code']}   (valid 10 minutes, single use; permissions: {', '.join(info['scopes'])})")
    if base:
        print(f"On your phone open: {base.rstrip('/')}/#pair={info['code'].replace('-', '')}")
    else:
        print("Open SYNAPSE on your phone (see `synapse remote` for the private Tailscale address) and enter the code.")
    app.shutdown()
    return 0


def cmd_devices(args) -> int:
    from .server.auth import DeviceAuth

    app = _app(args)
    auth = DeviceAuth(app)
    if args.action == "list":
        devices = auth.list_devices()
        if args.json:
            print(json.dumps(devices, indent=2))
        for d in devices:
            print(f"{d['id']}  {d['name']:<22} {d['kind'] or '':<8} last seen {d['last_seen'] or '-':<22} "
                  f"scopes: {', '.join(d['scopes'])}")
        if not devices:
            print("No paired devices.")
    elif args.action == "revoke":
        if not args.device:
            print("usage: synapse devices revoke <device-id>")
            return 2
        print("Revoked." if auth.revoke(args.device, actor="cli") else "No such device.")
    elif args.action == "revoke-all":
        print(f"Signed out {auth.revoke_all(actor='cli')} device(s) and cancelled outstanding pairing codes.")
    app.shutdown()
    return 0


def cmd_remote(args) -> int:
    """Check (and, if you ask, set up) access from your phone, tablet and other computers through Tailscale."""
    from .remote import detect, enable_serve

    app = _app(args)
    port = app.config.server.port
    status = detect(port)
    if args.serve and status.running:
        if not args.yes:
            print(f"This runs `tailscale serve --bg {port}`: Tailscale will give this computer an HTTPS address that "
                  "only devices in your tailnet can open, forwarded to SYNAPSE. It does not use Funnel, so nothing "
                  "is published on the internet.")
            if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                app.shutdown()
                return 1
        ok, output = enable_serve(port)
        if output:
            print(output)
        print("Tailscale Serve is set up." if ok else "Tailscale Serve was not set up.")
        status = detect(port)
    elif args.serve:
        print("Tailscale is not connected on this computer, so Serve cannot be set up yet.")
    if args.json:
        print(json.dumps(status.as_dict(), indent=2))
        app.shutdown()
        return 0
    print("SYNAPSE stays on 127.0.0.1. Your other devices reach it through Tailscale, a private network: nothing "
          "is exposed to the public internet.\n")
    if status.installed:
        state = "connected" if status.running else (status.state or "not connected")
        print(f"Tailscale    : {state}" + (f" (version {status.version.split('-')[0]})" if status.version else ""))
    else:
        print("Tailscale    : not installed")
    if status.running:
        print(f"This computer: {status.dns_name or '(no private name: MagicDNS is off)'}")
        https = {True: "enabled", False: "off", None: "unknown"}[status.https]
        print(f"HTTPS        : {https}")
        serve = status.serve
        if serve.get("forwards_here"):
            print(f"Serve        : {serve['url']} -> SYNAPSE on port {port}")
        elif serve.get("configured"):
            print(f"Serve        : forwards to {', '.join(serve.get('targets') or [])}, not to port {port}")
        else:
            print("Serve        : not set up")
        others = [d for d in status.devices if not d.get("this")]
        if others:
            print("\nYour devices on Tailscale:")
            for d in others[:20]:
                print(f"  {'online ' if d['online'] else 'offline'}  {d['name']}" + (f" ({d['os']})" if d['os'] else ""))
    problems = status.problems()
    if problems:
        print("\nTo do:")
        for i, problem in enumerate(problems, 1):
            print(f"  {i}. {problem['text']}\n     {problem['fix']}")
    if status.url:
        print(f"\nOn each device (phone, tablet, laptop): install Tailscale, sign in to the same account, then open\n"
              f"\n    {status.url}\n\nand pair it with a code from Settings -> Devices (or `synapse pair`). On an "
              "iPhone, use Safari's Share -> Add to Home Screen before entering the code.")
        if args.apply:
            cfg = app.config
            name = status.serve.get("hosts", [status.dns_name])[0] if status.serve.get("hosts") else status.dns_name
            if name and name not in cfg.server.allowed_hosts:
                cfg.server.allowed_hosts.append(name)
            cfg.server.public_base_url = status.url
            app.save_config()
            print(f"\nSaved: pairing links always use {status.url}, even when Tailscale is not running.")
        elif not app.config.server.public_base_url:
            print("\nSYNAPSE recognises this address automatically while Tailscale runs; `synapse remote --apply` "
                  "pins it in the settings instead.")
    print("\nNever use `tailscale funnel` for SYNAPSE: that would publish it on the public internet.")
    app.shutdown()
    return 0 if status.url and not any(p["severity"] == "critical" for p in problems) else 1


def cmd_ask(args) -> int:
    app = _app(args)
    app.startup(watch=False, background=False)
    question = " ".join(args.question)

    def on_event(kind, data):
        if args.json:
            return
        if kind == "step" and data["status"] in ("done", "skipped", "failed"):
            mark = {"done": "+", "skipped": "-", "failed": "!"}[data["status"]]
            print(f"  [{mark}] {data['label']}: {data.get('detail', '')}", file=sys.stderr)
        elif kind == "cortex-step" and data["status"] != "running" and data["key"] not in ("foundations", "literature",
                                                                                           "synthesis"):
            mark = {"done": "+", "skipped": "-", "failed": "!", "warning": "?"}.get(data["status"], "+")
            print(f"  [{mark}] {data['agent_name']}: {data['label']}: {data.get('detail', '')}", file=sys.stderr)
        elif kind == "warning":
            print(f"  [warning] {data['text']}", file=sys.stderr)

    try:
        result = app.cortex.ask(question, on_event=on_event, agent=args.agent, mode=args.mode, private=args.private,
                                research=False if args.no_research else (True if args.research else None),
                                remember=not args.no_save, conversation_id=args.conversation, reasoning=args.reasoning,
                                book_id=args.book)
    except LookupError:
        if not args.book:
            raise
        print(f"The selected book is unavailable: {args.book}", file=sys.stderr)
        app.shutdown()
        return 1
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    else:
        print("\n" + result["answer"] + "\n")
        prov = result["provider"]
        print(f"-- answered by {prov['provider_label']}{' (' + prov['model'] + ')' if prov.get('model') else ''}; "
              f"conversation {result['conversation']['id']}")
        for passage in result.get("book_passages", []):
            section = f" · {passage['section']}" if passage["section"] else ""
            print(f"   [N{passage['n']}] {passage['title']} · {passage['page_name']}{section}")
        for s in result["sources"]:
            ident = s.get("doi") or s.get("pmid") or s.get("url") or ""
            print(f"   [{s['n']}] {s['title']} ({s.get('year') or 'n.d.'}) {ident}")
        if result["knowledge"].get("conversation_note"):
            print(f"-- saved to {result['knowledge']['conversation_note']['path']}")
        for f in result["follow_ups"][:5]:
            print(f"   next: {f['title']}")
        cx = result.get("cortex") or {}
        if cx.get("findings"):
            print(f"-- CORTEX appraisal ({cx['depth']}; automated, not an expert review):")
            for f in cx["findings"][:8]:
                print(f"   {f['severity']}: {f['title']}. {f['detail']}")
    app.shutdown()
    return 0


def cmd_mcp(args) -> int:
    """Run the MCP server for Claude Desktop / Claude Code, or print how to connect it."""
    import json
    import sys
    from pathlib import Path

    if args.config:
        from .app import Synapse

        app = Synapse(args.home)
        # The interpreter path as it is, not resolved: a virtual environment's python is a link to the base
        # interpreter, which does not have SYNAPSE's packages. --home is explicit because Claude Desktop starts the
        # server without this shell's environment variables.
        python = str(Path(sys.executable).absolute())
        launch = [python, "-m", "synapse_os", "--home", str(app.paths.home.absolute()), "mcp"]
        desktop = {"mcpServers": {"synapse": {"command": launch[0], "args": launch[1:]}}}
        print("SYNAPSE MCP server — use your own Claude plan with your knowledge base (no API key, no extra cost).\n")
        print("Claude Desktop: Settings → Developer → Edit Config, add this to claude_desktop_config.json, restart:\n")
        print(json.dumps(desktop, indent=2))
        print("\nClaude Code (from any folder):\n")
        quoted = " ".join(f'"{part}"' if " " in part else part for part in launch)
        print(f"  claude mcp add --scope user synapse -- {quoted}")
        allowed = ", ".join(app.config.privacy.external_ai_allowed)
        print(f"\nClaude will see notes classed: {allowed}. Others are withheld (Settings → Privacy).")
        print(f"Saving from Claude: {'on' if app.config.mcp.allow_writes else 'off'} (additive only); research: "
              f"{'on' if app.config.mcp.allow_research else 'off'}.")
        return 0
    from .mcp_server import run

    run(args.home)
    return 0


def register(sub) -> None:
    p = sub.add_parser("mcp", help="MCP server for Claude Desktop / Claude Code (--config shows how to connect)")
    p.add_argument("--config", action="store_true", help="print the configuration for Claude Desktop and Claude Code")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("start", help="start the SYNAPSE server and open the command center")
    p.add_argument("--host", help="interface to listen on (default 127.0.0.1; 'tailscale' = this computer's tailnet IP)")
    p.add_argument("--port", type=int)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--yes", action="store_true", help="confirm listening on all network interfaces")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("pair", help="create a pairing code for a phone or another browser")
    p.add_argument("--admin", action="store_true", help="also allow settings, devices, backups and permanent deletion")
    p.add_argument("--desktop", action="store_true", help="print a fresh sign-in link for this computer")
    p.add_argument("--label")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("devices", help="list or sign out paired devices")
    p.add_argument("action", choices=["list", "revoke", "revoke-all"])
    p.add_argument("device", nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("remote", help="check or set up access from your phone, tablet and other computers (Tailscale)")
    p.add_argument("--serve", action="store_true",
                   help="run `tailscale serve --bg <port>`: an HTTPS address inside your tailnet only (asks first)")
    p.add_argument("--yes", action="store_true", help="with --serve: do not ask for confirmation")
    p.add_argument("--apply", action="store_true", help="pin this computer's Tailscale address in SYNAPSE's settings")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_remote)

    p = sub.add_parser("ask", help="ask a question from the terminal (same pipeline as the interface)")
    p.add_argument("question", nargs="+")
    p.add_argument("--agent", default="core")
    p.add_argument("--mode")
    p.add_argument("--private", action="store_true")
    p.add_argument("--research", action="store_true", help="force external research")
    p.add_argument("--no-research", action="store_true")
    p.add_argument("--no-save", action="store_true", help="do not write anything to the vault")
    p.add_argument("--conversation", help="continue a conversation by id")
    p.add_argument("--book", help="use only this imported book ID, in a private local session")
    p.add_argument("--reasoning", choices=["auto", "quick", "standard", "deep"],
                   help="how much of the CORTEX investigation to run (default: the cortex.reasoning setting)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ask)
