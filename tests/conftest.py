import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Never let a test touch real network services or a real Claude login. Every outside request SYNAPSE makes
# (research sources, web pages for ingestion, DOI look-ups) goes through the research engine's client, which the
# app fixture below gives a transport that refuses to connect. Tests that need answers install a mock transport;
# only the live tests (SYNAPSE_LIVE_TESTS=1) reach the real services.
os.environ.setdefault("SYNAPSE_TESTING", "1")
for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
    os.environ.pop(var, None)
LIVE = bool(os.environ.get("SYNAPSE_LIVE_TESTS"))


def _no_network(request):
    import httpx

    raise httpx.ConnectError(f"tests may not reach {request.url.host}; install a mock transport", request=request)


@pytest.fixture()
def tmp_home(tmp_path):
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    home.mkdir()
    return home, vault


@pytest.fixture()
def app(tmp_home):
    from synapse_os.app import Synapse
    from synapse_os.config import SynapseConfig

    home, vault = tmp_home
    cfg = SynapseConfig()
    cfg.vault.path = str(vault)
    cfg.vault.watch = False
    cfg.providers.ollama.enabled = False  # tests never assume a local model is running
    cfg.backup.enabled = False
    instance = Synapse(home, cfg)
    if not LIVE:
        import httpx

        from synapse_os.research import ResearchEngine

        instance.__dict__["research"] = ResearchEngine(instance, transport=httpx.MockTransport(_no_network))
    from synapse_os.remote import RemoteMonitor, RemoteStatus

    # Tests never run the real `tailscale` program: by default this computer has no Tailscale.
    instance.__dict__["remote"] = RemoteMonitor(lambda: cfg.server.port, detector=lambda port: RemoteStatus(port=port))
    instance.startup(watch=False, background=False)
    yield instance
    instance.shutdown()


def write_note(app, rel: str, text: str) -> None:
    path = Path(app.config.vault.path) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
