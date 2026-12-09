import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Never let a test touch real network services or a real Claude login.
os.environ.setdefault("SYNAPSE_TESTING", "1")
for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
    os.environ.pop(var, None)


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
    instance.startup(watch=False, background=False)
    yield instance
    instance.shutdown()


def write_note(app, rel: str, text: str) -> None:
    path = Path(app.config.vault.path) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
