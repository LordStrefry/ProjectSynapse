"""Voice (push-to-talk transcription, spoken answers, recordings) and questions/notes queued on a phone offline."""

import json
import sys
import time
import types
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from synapse_os import voice as voice_mod
from synapse_os.server import create_app
from synapse_os.server.auth import Device
from synapse_os.util import iso
from synapse_os.voice import VoiceUnavailable, speech_text
from tests.fake_servers import FakeOllama
from tests.test_ai import configure
from tests.test_server import BASE, CSRF, pair

WEBM = b"\x1aE\xdf\xa3" + b"\x00" * 64  # a WebM header is enough: the fake engine does not decode audio


# ------------------------------------------------------------------------------------------ fakes
class FakeWhisper:
    """Stands in for faster_whisper.WhisperModel and records how it was created and called."""

    created: list[dict] = []
    calls: list[dict] = []
    fail_without_download = False

    def __init__(self, name, **kwargs):
        if FakeWhisper.fail_without_download and kwargs.get("local_files_only"):
            raise RuntimeError("model files not found locally")
        FakeWhisper.created.append({"name": name, **kwargs})

    def transcribe(self, path, **kwargs):
        FakeWhisper.calls.append({"path": path, "exists": Path(path).is_file(), "bytes": Path(path).read_bytes(),
                                  **kwargs})
        segments = [types.SimpleNamespace(text=" Does Wolbachia block dengue"),
                    types.SimpleNamespace(text=" replication in Aedes aegypti? ")]
        return iter(segments), types.SimpleNamespace(language="en", duration=3.24)


@pytest.fixture()
def whisper(app, monkeypatch, tmp_path):
    FakeWhisper.created, FakeWhisper.calls, FakeWhisper.fail_without_download = [], [], False
    module = types.ModuleType("faster_whisper")
    module.WhisperModel = FakeWhisper
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(voice_mod, "whisper_installed", lambda: True)
    model_dir = tmp_path / "whisper-base"  # a folder holding a converted model counts as "on this computer"
    model_dir.mkdir()
    app.config.voice.whisper_model = str(model_dir)
    app.config.voice.whisper_device = "cpu"
    return FakeWhisper


@pytest.fixture()
def piper(app, tmp_path):
    """A stand-in Piper program: reads text on stdin, writes a short WAV file, remembers what it was asked."""
    script = tmp_path / "fake-piper"
    log = tmp_path / "piper-input.txt"
    script.write_text(f"""#!{sys.executable}
import sys, wave
args = sys.argv[1:]
if "--fail" in open(args[args.index("-m") + 1]).read():
    sys.stderr.write("voice model is corrupt\\n")
    sys.exit(3)
text = sys.stdin.read()
open({str(log)!r}, "w").write(text)
with wave.open(args[args.index("-f") + 1], "wb") as out:
    out.setnchannels(1); out.setsampwidth(2); out.setframerate(16000)
    out.writeframes(b"\\x00\\x00" * 1600)
""", encoding="utf-8")
    script.chmod(0o755)
    voice_file = tmp_path / "en_US-test.onnx"
    voice_file.write_text("fake voice", encoding="utf-8")
    app.config.voice.tts = "piper"
    app.config.voice.piper_command = str(script)
    app.config.voice.piper_voice = str(voice_file)
    return types.SimpleNamespace(log=log, voice=voice_file)


def device(scopes=("read", "write", "ask", "voice"), dev_id="dev_phone", name="Phone") -> Device:
    return Device(id=dev_id, name=name, kind="device", scopes=list(scopes), created=iso(), expires=None)


# ------------------------------------------------------------------------------------------ voice
def test_speech_text_reads_like_speech():
    answer = ("## Wolbachia and dengue\n\n**Wolbachia** (wMel) reduced dengue incidence by 77% [1][2-3]. "
              "See [[Aedes aegypti|the vector]] and [the trial](https://doi.org/10.1056/NEJMoa2030243).\n\n"
              "```python\nprint('x')\n```\n\n| Site | Efficacy |\n|---|---|\n| Yogyakarta | 77% |\n")
    spoken = speech_text(answer)
    assert spoken.startswith("Wolbachia and dengue")
    for absent in ("**", "##", "[1]", "[2-3]", "[[", "https://", "print("):
        assert absent not in spoken, absent
    assert "the vector" in spoken and "the trial" in spoken and "code omitted" in spoken
    long = speech_text("A sentence about dengue. " * 600)
    assert len(long) < 6100 and long.endswith("The rest is on screen.")


def test_status_is_honest_about_what_is_installed(app, monkeypatch):
    monkeypatch.setattr(voice_mod, "whisper_installed", lambda: False)
    status = app.voice.status()
    assert status["enabled"] and "push-to-talk" in status["listening"]
    assert status["stt"]["engine"] is None and "faster-whisper" in status["stt"]["message"]
    assert "dictation" in status["stt"]["message"]
    assert status["tts"]["engine"] == "browser" and status["keep_audio"] is False

    monkeypatch.setattr(voice_mod, "whisper_installed", lambda: True)
    app.config.voice.whisper_model = "base"
    monkeypatch.setattr(app.voice, "model_ready", lambda: False)
    status = app.voice.status()
    assert status["stt"]["engine"] is None, "no talk button until the model is on this computer"
    assert "synapse voice setup" in status["stt"]["message"]

    app.config.voice.stt = "browser"
    status = app.voice.status()
    assert status["stt"]["engine"] == "browser" and status["stt"]["on_this_computer"] is False
    assert "Google" in status["stt"]["message"]
    from synapse_os.settings import review_change

    assert "Google" in review_change("voice.stt", "auto", "browser"), "choosing it needs confirmation"

    app.config.voice.enabled = False
    status = app.voice.status()
    assert status["stt"]["engine"] is None and status["tts"]["engine"] is None
    with pytest.raises(VoiceUnavailable):
        app.voice.transcribe(WEBM, content_type="audio/webm")


def test_transcription_runs_locally_and_deletes_the_recording(app, whisper):
    assert app.voice.status()["stt"]["engine"] == "whisper"
    result = app.voice.transcribe(WEBM, content_type="audio/webm;codecs=opus", language="en")
    assert result["text"] == "Does Wolbachia block dengue replication in Aedes aegypti?"
    assert result["language"] == "en" and result["duration"] == 3.2 and result["on_this_computer"]
    assert result["audio_kept"] is None
    call = whisper.calls[0]
    assert call["exists"] and call["bytes"] == WEBM and call["path"].endswith(".webm")
    assert call["language"] == "en" and call["vad_filter"] is True
    assert whisper.created[0]["local_files_only"] is True, "a voice request never downloads a model"
    assert whisper.created[0]["compute_type"] == "int8"
    assert list(app.paths.audio_dir.iterdir()) == [], "the recording is deleted after transcription"

    app.voice.transcribe(WEBM, content_type="audio/webm")
    assert len(whisper.created) == 1, "the model is loaded once"

    for bad, kind in ((b"", "audio/webm"), (WEBM, "video/mp4"), (WEBM, "text/plain")):
        with pytest.raises(ValueError):
            app.voice.transcribe(bad, content_type=kind)
    with pytest.raises(ValueError):
        app.voice.transcribe(WEBM, content_type="audio/webm", language="english; rm -rf")
    app.config.voice.stt = "off"
    with pytest.raises(VoiceUnavailable):
        app.voice.transcribe(WEBM, content_type="audio/webm")


def test_missing_model_is_explained_and_setup_downloads_it(app, whisper):
    app.config.voice.whisper_model = "base"
    whisper.fail_without_download = True
    with pytest.raises(VoiceUnavailable, match="synapse voice setup"):
        app.voice.transcribe(WEBM, content_type="audio/webm")
    assert list(app.paths.audio_dir.iterdir()) == []
    app.voice.setup()
    assert whisper.created[-1]["local_files_only"] is False
    assert whisper.created[-1]["download_root"].startswith(str(app.paths.models_dir))
    assert app.voice.transcribe(WEBM, content_type="audio/webm")["text"]


def test_recordings_are_kept_only_when_allowed(app, whisper):
    app.config.privacy.keep_audio = True
    result = app.voice.transcribe(WEBM, content_type="audio/mp4")
    name = result["audio_kept"]
    assert name and name.endswith(".m4a")
    assert (app.paths.audio_dir / name).read_bytes() == WEBM
    [listed] = app.voice.recordings()
    assert listed["name"] == name and "Wolbachia" in listed["transcript"]
    assert app.voice.delete_recording("../config.json") is False
    assert app.voice.delete_recording(name) is True
    assert app.voice.recordings() == [] and list(app.paths.audio_dir.iterdir()) == []


def test_piper_reads_answers_aloud(app, piper):
    assert app.voice.status()["tts"]["engine"] == "piper"
    audio = app.voice.speak("**Severe dengue** follows heterologous reinfection [1]. See https://who.int/x")
    assert audio[:4] == b"RIFF"
    with wave.open(__import__("io").BytesIO(audio)) as wav:
        assert wav.getframerate() == 16000
    spoken = piper.log.read_text(encoding="utf-8")
    assert spoken.startswith("Severe dengue follows heterologous reinfection") and "[1]" not in spoken
    assert "**" not in spoken and "https://" not in spoken
    with pytest.raises(ValueError):
        app.voice.speak("![](figure.png)")  # nothing left to read aloud

    piper.voice.write_text("--fail", encoding="utf-8")
    with pytest.raises(VoiceUnavailable, match="voice model is corrupt"):
        app.voice.speak("Hello")
    app.config.voice.piper_voice = str(piper.voice.with_name("missing.onnx"))
    status = app.voice.status()
    assert status["tts"]["engine"] == "browser" and "does not exist" in status["tts"]["message"]
    with pytest.raises(VoiceUnavailable, match="built-in voices"):
        app.voice.speak("Hello")


@pytest.fixture()
def api(app, tmp_path):
    with TestClient(create_app(app, static_dir=tmp_path / "no-interface"), base_url=BASE) as client:
        yield client


def test_voice_api(api, app, whisper, piper, monkeypatch):
    phone = {**pair(api, scopes=["read", "write", "ask", "voice"], name="Phone"), **CSRF}
    viewer = {**pair(api, scopes=["read"], name="Tablet"), **CSRF}
    assert api.get("/api/voice/status", headers=viewer).json()["stt"]["engine"] == "whisper"
    upload = {"Content-Type": "audio/webm"}
    assert api.post("/api/voice/transcribe", content=WEBM, headers={**viewer, **upload}).status_code == 403
    r = api.post("/api/voice/transcribe", content=WEBM, headers={**phone, **upload}, params={"language": "en"})
    assert r.status_code == 200 and "Wolbachia" in r.json()["text"]
    assert api.post("/api/voice/transcribe", content=WEBM, headers={**phone, "Content-Type": "text/plain"}
                    ).status_code == 400
    from synapse_os.server.routes import voice as voice_routes

    with monkeypatch.context() as patched:
        patched.setattr(voice_routes, "MAX_AUDIO_BYTES", 16)
        assert api.post("/api/voice/transcribe", content=WEBM, headers={**phone, **upload}).status_code == 413

    spoken = api.post("/api/voice/speak", json={"text": "Dengue has **four** serotypes."}, headers=phone)
    assert spoken.status_code == 200 and spoken.headers["content-type"] == "audio/wav"
    assert spoken.content[:4] == b"RIFF"
    app.config.voice.tts = "browser"
    assert api.post("/api/voice/speak", json={"text": "Hello"}, headers=phone).status_code == 409

    app.config.privacy.keep_audio = True
    name = api.post("/api/voice/transcribe", content=WEBM, headers={**phone, **upload}).json()["audio_kept"]
    listed = api.get("/api/voice/recordings", headers=phone).json()
    assert listed["keep_audio"] and [r["name"] for r in listed["recordings"]] == [name]
    assert api.get(f"/api/voice/recordings/{name}", headers=phone).content == WEBM
    assert api.get("/api/voice/recordings/..%2Fconfig.json", headers=phone).status_code == 404
    assert api.delete(f"/api/voice/recordings/{name}", headers=viewer).status_code == 403
    assert api.delete(f"/api/voice/recordings/{name}", headers=phone).status_code == 200
    assert api.delete(f"/api/voice/recordings/{name}", headers=phone).status_code == 404


# ------------------------------------------------------------------------------------------ offline queue
def wait_for(app, dev, client_id, timeout=20.0):
    deadline = time.monotonic() + timeout
    while True:
        item = next(i for i in app.offline.list(dev) if i["id"] == client_id)
        if item["status"] not in ("queued",):
            return item
        assert time.monotonic() < deadline, item
        time.sleep(0.05)


def test_queued_question_is_answered_once_by_the_real_pipeline(app):
    answer = "Wolbachia (wMel) reduces dengue virus replication in Aedes aegypti mosquitoes."
    with FakeOllama(reply=answer, json_reply=json.dumps({"title": "Wolbachia", "summary": "x", "concepts": [],
                                                         "claims": [], "relations": [], "questions": []})) as server:
        configure(app, **{"providers.ollama.enabled": True, "providers.ollama.base_url": server.url,
                          "providers.ollama.chat_model": "qwen3:4b"})
        phone = device()
        item = {"id": "q-0001-abcdef", "kind": "question", "question": "Does Wolbachia block dengue?",
                "research": False, "captured": "2026-12-09T21:14:03Z"}
        [first] = app.offline.sync(phone, [item])
        assert first["status"] in ("queued", "answered") and first["question"] == item["question"]
        done = wait_for(app, phone, "q-0001-abcdef")
        assert done["status"] == "answered", done
        cid = done["result"]["conversation_id"]
        messages = app.assistant.conversations.messages(cid)
        assert any(m["role"] == "assistant" and "Wolbachia" in m["content"] for m in messages)
        assert done["captured"] == "2026-12-09T21:14:03Z"
        chats = len([p for p, _ in server.requests if p == "/api/chat"])

        [again] = app.offline.sync(phone, [item])  # the phone did not hear back and sends the batch again
        assert again["status"] == "answered" and again["result"]["conversation_id"] == cid
        time.sleep(0.2)
        assert len([p for p, _ in server.requests if p == "/api/chat"]) == chats, "not asked twice"


def test_offline_queue_rules(app, monkeypatch):
    asked = []

    def fake_ask(question, **options):
        asked.append((question, options))
        if "explode" in question:
            raise RuntimeError("local model stopped")
        return {"conversation": {"id": f"cnv_{len(asked)}"}, "message_id": "msg_1",
                "provider": {"provider_label": "Ollama (local)"}}

    monkeypatch.setattr(app.assistant, "ask", fake_ask)
    phone, viewer = device(), device(scopes=("read",), dev_id="dev_view", name="Tablet")

    results = app.offline.sync(phone, [
        {"id": "note-0001-aaaa", "kind": "note", "title": "Idea: map dengue by census tract",
         "body": "Join case counts to tracts.", "tags": ["#gis", "dengue"]},
        {"id": "q-private-0001", "kind": "question", "question": "My private worry about my thesis", "private": True},
        {"id": "q-level-0001", "kind": "question", "question": "Explain R0", "level": "beginner", "agent": "mentor"},
        {"id": "q-boom-00001", "kind": "question", "question": "please explode"},
        {"id": "bad id!", "kind": "note", "title": "x"},
        {"id": "unknown-kind-1", "kind": "email"},
        {"id": "q-agent-0001", "kind": "question", "question": "x", "agent": "overlord"},
        {"id": "note-tags-0001", "kind": "note", "title": "Tags", "tags": "not-a-list"},
    ])
    status = {r["id"]: r["status"] for r in results}
    assert status["note-0001-aaaa"] == "created"
    assert status["bad id!"] == "rejected" and status["unknown-kind-1"] == "rejected"
    assert status["q-agent-0001"] == "rejected" and status["note-tags-0001"] == "rejected"
    note = results[0]["result"]
    text = (Path(app.config.vault.path) / note["path"]).read_text(encoding="utf-8")
    assert "Join case counts to tracts." in text and "gis" in text and "captured_on: Phone" in text

    for cid in ("q-private-0001", "q-level-0001"):
        assert wait_for(app, phone, cid)["status"] == "answered"
    assert wait_for(app, phone, "q-boom-00001")["status"] == "failed"
    failed = next(i for i in app.offline.list(phone) if i["id"] == "q-boom-00001")
    assert "local model stopped" in failed["result"]["error"]
    options = {q: o for q, o in asked}
    assert options["Explain R0"] == {"agent": "mentor", "level": "beginner", "private": False}
    assert options["My private worry about my thesis"]["private"] is True

    # A private question's words are not stored by the queue (nor in the job record).
    private = next(i for i in app.offline.list(phone) if i["id"] == "q-private-0001")
    assert private["private"] and private["question"] is None
    stored = json.dumps([dict(r) for r in app.db.query("SELECT * FROM offline_queue")])
    stored += json.dumps([dict(r) for r in app.db.query("SELECT params, result, message FROM jobs")])
    assert "private worry" not in stored

    # Re-sending a note does not create it twice.
    again = app.offline.sync(phone, [{"id": "note-0001-aaaa", "kind": "note", "title": "Idea: map dengue by census tract"}])
    assert again[0]["result"]["note_id"] == note["note_id"]
    assert app.db.scalar("SELECT COUNT(*) FROM notes WHERE title = 'Idea: map dengue by census tract'") == 1

    # Permissions are per item; ids are per device.
    refused = app.offline.sync(viewer, [{"id": "q-view-00001", "kind": "question", "question": "hi"},
                                        {"id": "note-0001-aaaa", "kind": "note", "title": "Viewer note"}])
    assert [r["status"] for r in refused] == ["refused", "refused"]
    assert app.offline.list(viewer) == []

    monkeypatch.setattr("synapse_os.offline.MAX_QUESTIONS_PER_SYNC", 1)
    burst = app.offline.sync(phone, [{"id": f"q-burst-{n:04d}", "kind": "question", "question": f"Q{n}"}
                                     for n in range(3)])
    assert [r["status"] for r in burst][1:] == ["deferred", "deferred"]
    assert wait_for(app, phone, "q-burst-0000")["status"] == "answered"  # finish before the fake is removed


def test_offline_api(api, app, monkeypatch):
    monkeypatch.setattr(app.assistant, "ask", lambda q, **o: {"conversation": {"id": "cnv_x"}, "provider": {}})
    phone = {**pair(api, scopes=["read", "write", "ask", "voice"], name="Phone"), **CSRF}
    other = {**pair(api, scopes=["read", "write", "ask", "voice"], name="Laptop"), **CSRF}
    r = api.post("/api/offline/sync", json={"items": [
        {"id": "note-api-0001", "kind": "note", "title": "Captured on the bus"},
        {"id": "q-api-000001", "kind": "question", "question": "What is the serial interval?"}]}, headers=phone)
    assert r.status_code == 200
    assert [x["status"] for x in r.json()["results"]][0] == "created"
    deadline = time.monotonic() + 10
    while (items := api.get("/api/offline/queue", headers=phone).json()["items"]) and \
            any(i["status"] == "queued" for i in items):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert {i["id"]: i["status"] for i in items} == {"note-api-0001": "created", "q-api-000001": "answered"}
    assert api.get("/api/offline/queue", headers=other).json()["items"] == [], "each device sees its own queue"
    assert api.post("/api/offline/sync", json={"items": [{}] * 201}, headers=phone).status_code == 422


def test_jobs_of_another_live_process_are_not_interrupted(app):
    """The web server, the command line and the MCP server share one database: a new process must not declare
    another live process's running jobs interrupted, but must clean up after a process that has gone."""
    import subprocess
    import textwrap

    from synapse_os.jobs import JobManager
    from synapse_os.proclock import ProcessLock, is_alive

    run_dir = app.paths.run_dir
    holder = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
            from synapse_os.proclock import ProcessLock
            lock = ProcessLock({str(run_dir / 'jobs-otherproc.lock')!r})
            assert lock.acquire()
            print("locked", flush=True)
            time.sleep(60)
        """)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert is_alive(run_dir / "jobs-otherproc.lock")
        now = "2026-12-10T00:00:00Z"
        for job_id, owner in (("job_live", "otherproc"), ("job_gone", "deadproc"), ("job_old", None)):
            app.db.execute("INSERT INTO jobs(id, kind, status, progress, created, owner) VALUES(?,?,?,?,?,?)",
                           (job_id, "ingest", "running", 0.5, now, owner))
        stale = ProcessLock(run_dir / "jobs-deadproc.lock")
        assert stale.acquire()
        stale.release(remove=False)  # a crashed process leaves its file behind, unlocked
        JobManager(app)  # a second process starting up
        status = {r["id"]: r["status"] for r in app.db.query("SELECT id, status FROM jobs")}
        assert status == {"job_live": "running", "job_gone": "interrupted", "job_old": "interrupted"}
        assert not (run_dir / "jobs-deadproc.lock").exists()
        assert (run_dir / "jobs-otherproc.lock").exists()
    finally:
        holder.kill()
        holder.wait()
    assert not is_alive(run_dir / "jobs-otherproc.lock")  # the OS released it when the process died
    JobManager(app)
    assert app.db.scalar("SELECT status FROM jobs WHERE id = 'job_live'") == "interrupted"
