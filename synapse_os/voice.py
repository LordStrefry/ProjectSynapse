"""Voice: push-to-talk transcription and spoken answers, on this computer.

Nothing listens continuously. Audio reaches SYNAPSE only while the user holds the talk button, as one upload.
It is transcribed on this computer with faster-whisper (an open-source Whisper implementation) and the
recording is deleted immediately afterwards, unless the user has turned on ``privacy.keep_audio``.

Spoken answers use Piper on this computer when it is installed, otherwise the device's own voices through the
browser. The interface only uses voices the browser marks as on-device.

Browser speech *recognition* is never chosen automatically: Chrome sends the audio to Google and Safari may
send it to Apple. It is used only if the user picks it (``voice.stt = "browser"``), and the settings screen
warns about it. The iPhone keyboard's own dictation button works in every text box regardless.
"""

from __future__ import annotations

import importlib.util
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_SPEECH_CHARS = 6000
AUDIO_TYPES = {
    "audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/aac": ".aac",
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/wave": ".wav", "audio/flac": ".flac",
}
RECORDING_NAME = re.compile(r"^\d{8}-\d{6}-[0-9a-z]{6}\.(?:webm|ogg|m4a|aac|mp3|wav|flac)$")


class VoiceUnavailable(RuntimeError):
    """Voice is turned off, or the engine needed for a request is not installed."""


def whisper_installed() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def speech_text(markdown: str, limit: int = MAX_SPEECH_CHARS) -> str:
    """Turn an answer written in Markdown into text that sounds natural when read aloud."""
    text = re.sub(r"```.*?```", " (code omitted) ", markdown, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)                       # images
    text = re.sub(r"\[([^\]]+)\]\((?:https?|mailto):[^)]*\)", r"\1", text)  # links → their text
    text = re.sub(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), text)
    text = re.sub(r"\[(?:\d+(?:[,–-]\s*\d+)*|[A-Z]\d+)\]", "", text)         # citation markers [1], [2-4], [N3]
    text = re.sub(r"https?://\S+", " (link) ", text)
    text = re.sub(r"^\s{0,3}(?:#{1,6}|>|[-*+]|\d+[.)])\s+", "", text, flags=re.M)
    text = re.sub(r"(\*\*|__|\*|_|`|~~)", "", text)
    text = re.sub(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-*:?\s*$", "", text, flags=re.M)  # table rules
    text = text.replace("|", ", ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text).strip()
    if len(text) > limit:
        cut = text[:limit]
        stop = max(cut.rfind(". "), cut.rfind("\n"))
        text = (cut[: stop + 1] if stop > limit * 0.6 else cut).rstrip() + " … The rest is on screen."
    return text


class VoiceService:
    def __init__(self, app):
        self.app = app
        self._model = None
        self._model_name = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------------------------------ status
    @property
    def cfg(self):
        return self.app.config.voice

    def stt_engine(self) -> str | None:
        """The speech recognition the interface should use by default (None: none is available)."""
        cfg = self.cfg
        if not cfg.enabled or cfg.stt == "off":
            return None
        if cfg.stt == "browser":
            return "browser"
        return "whisper" if whisper_installed() and self.model_ready() else None

    def model_ready(self) -> bool:
        """Whether the configured Whisper model is on this computer (checked without loading or downloading it)."""
        if self._model is not None and self._model_name == self.cfg.whisper_model:
            return True
        name = self.cfg.whisper_model
        if Path(name).expanduser().is_dir():
            return True
        if not whisper_installed():
            return False
        try:
            from faster_whisper.utils import download_model

            download_model(name, local_files_only=True, cache_dir=str(self.app.paths.models_dir / "whisper"))
        except Exception:  # noqa: BLE001 - not downloaded (or an unknown model name)
            return False
        return True

    def piper_status(self) -> dict:
        cfg = self.cfg
        command = shutil.which(cfg.piper_command) if cfg.piper_command else None
        voice = Path(cfg.piper_voice).expanduser() if cfg.piper_voice else None
        if not command:
            problem = f"The Piper program ('{cfg.piper_command}') was not found."
        elif not voice:
            problem = "No Piper voice is configured (voice.piper_voice should point to a .onnx voice file)."
        elif not voice.is_file():
            problem = f"The Piper voice file {voice} does not exist."
        else:
            problem = None
        return {"available": problem is None, "problem": problem, "voice": voice.name if voice else None}

    def tts_engine(self) -> str | None:
        cfg = self.cfg
        if not cfg.enabled or cfg.tts == "off":
            return None
        if cfg.tts == "piper" and self.piper_status()["available"]:
            return "piper"
        return "browser"

    def status(self) -> dict:
        cfg = self.cfg
        installed = whisper_installed()
        ready = installed and self.model_ready()
        stt = self.stt_engine()
        tts = self.tts_engine()
        piper = self.piper_status()
        if not cfg.enabled:
            stt_message = tts_message = "Voice is turned off in Settings."
        else:
            if stt == "whisper":
                stt_message = (f"Speech is transcribed on this computer by Whisper ({cfg.whisper_model} model). "
                               + ("Recordings are kept after transcription (you turned this on)." if
                                  self.app.config.privacy.keep_audio else "Recordings are deleted right after."))
            elif stt == "browser":
                stt_message = ("Your browser's speech recognition is used. Chrome sends the audio to Google and "
                               "Safari may send it to Apple.")
            elif cfg.stt == "off":
                stt_message = "Speech recognition is turned off."
            elif installed:
                stt_message = (f"Whisper is installed, but its '{cfg.whisper_model}' model is not on this computer "
                               "yet. Download it once with: synapse voice setup. Until then, the iPhone keyboard's "
                               "dictation button works in any text box.")
            else:
                stt_message = ("No speech recognition is installed on this computer. Install the free "
                               "faster-whisper package to transcribe speech locally, or choose browser "
                               "recognition in Settings. The iPhone keyboard's dictation button works in any "
                               "text box.")
            if tts == "piper":
                tts_message = f"Answers are spoken by Piper on this computer ({piper['voice']})."
            elif tts == "browser":
                tts_message = "Answers are spoken with your device's built-in voices."
                if cfg.tts == "piper":
                    tts_message = f"{piper['problem']} {tts_message}"
            else:
                tts_message = "Spoken answers are turned off."
        return {
            "enabled": cfg.enabled,
            "listening": "push-to-talk only: nothing is recorded until you press the talk button",
            "stt": {"setting": cfg.stt, "engine": stt, "on_this_computer": stt == "whisper",
                    "whisper": {"installed": installed, "model": cfg.whisper_model, "model_ready": ready,
                                "loaded": self._model is not None},
                    "message": stt_message},
            "tts": {"setting": cfg.tts, "engine": tts, "piper": piper, "message": tts_message},
            "keep_audio": self.app.config.privacy.keep_audio,
        }

    # ------------------------------------------------------------------------------------------ speech to text
    def _require_enabled(self) -> None:
        if not self.cfg.enabled:
            raise VoiceUnavailable("Voice is turned off in Settings.")

    def _load_model(self, *, download: bool = False):
        """Load the Whisper model. It is only downloaded when ``download`` is set (``synapse voice setup``)."""
        cfg = self.cfg
        if self._model is not None and self._model_name == cfg.whisper_model:
            return self._model
        if not whisper_installed():
            raise VoiceUnavailable("Local speech recognition is not installed. Install it with: "
                                   "pip install faster-whisper")
        from faster_whisper import WhisperModel

        device = cfg.whisper_device
        if device == "auto":
            try:
                import ctranslate2

                device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
            except Exception:  # noqa: BLE001 - no usable GPU runtime
                device = "cpu"
        try:
            self._model = WhisperModel(cfg.whisper_model, device=device,
                                       compute_type="int8" if device == "cpu" else "default",
                                       download_root=str(self.app.paths.models_dir / "whisper"),
                                       local_files_only=not download)
        except Exception as exc:  # noqa: BLE001 - missing files, bad path, unsupported device
            if download:
                raise VoiceUnavailable(f"The Whisper model '{cfg.whisper_model}' could not be loaded: {exc}") from exc
            raise VoiceUnavailable(f"The Whisper model '{cfg.whisper_model}' is not on this computer yet. Download "
                                   "it once with: synapse voice setup (or set voice.whisper_model to a folder "
                                   "that contains a converted model).") from exc
        self._model_name = cfg.whisper_model
        return self._model

    def setup(self) -> dict:
        """Download (if needed) and load the configured Whisper model. Model files come from Hugging Face."""
        self._require_enabled()
        with self._lock:
            started = time.monotonic()
            self._load_model(download=True)
        return {"model": self.cfg.whisper_model, "seconds": round(time.monotonic() - started, 1)}

    def transcribe(self, audio: bytes, *, content_type: str = "audio/webm", language: str | None = None) -> dict:
        self._require_enabled()
        if self.cfg.stt == "off":
            raise VoiceUnavailable("Speech recognition is turned off in Settings.")
        if not audio:
            raise ValueError("The recording is empty.")
        if len(audio) > MAX_AUDIO_BYTES:
            raise ValueError("The recording is too long. Keep voice messages under about ten minutes.")
        mime = content_type.split(";")[0].strip().lower()
        suffix = AUDIO_TYPES.get(mime)
        if suffix is None:
            raise ValueError(f"Unsupported audio type '{mime}'.")
        if language is not None and not re.fullmatch(r"[a-z]{2,3}", language):
            raise ValueError("Language must be a two- or three-letter code such as 'en'.")
        keep = bool(self.app.config.privacy.keep_audio)
        folder = self.app.paths.audio_dir
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(folder), prefix=".rec-", suffix=suffix)
        kept = None
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(audio)
            started = time.monotonic()
            with self._lock:
                model = self._load_model()
                segments, info = model.transcribe(tmp, language=language, vad_filter=True, beam_size=5)
                text = " ".join(seg.text.strip() for seg in segments).strip()
            if keep:
                kept = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}{suffix}"
                os.replace(tmp, kept)
                kept.with_suffix(kept.suffix + ".txt").write_text(text + "\n", encoding="utf-8")
        finally:
            if kept is None:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return {
            "text": text, "language": getattr(info, "language", None),
            "duration": round(float(getattr(info, "duration", 0.0) or 0.0), 1),
            "engine": "whisper", "model": self.cfg.whisper_model, "on_this_computer": True,
            "seconds": round(time.monotonic() - started, 2), "audio_kept": kept.name if kept else None,
        }

    # ------------------------------------------------------------------------------------------ text to speech
    def speak(self, text: str, *, markdown: bool = True) -> bytes:
        """Synthesise speech with Piper. Returns WAV bytes."""
        self._require_enabled()
        if self.cfg.tts == "off":
            raise VoiceUnavailable("Spoken answers are turned off in Settings.")
        if self.cfg.tts != "piper":
            raise VoiceUnavailable("Answers are read aloud by your device's built-in voices. Choose Piper in "
                                   "Settings to have this computer read them instead.")
        piper = self.piper_status()
        if not piper["available"]:
            raise VoiceUnavailable(f"{piper['problem']} Your device's built-in voices can read answers instead.")
        spoken = speech_text(text) if markdown else text[:MAX_SPEECH_CHARS]
        spoken = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", spoken).strip()
        if not spoken:
            raise ValueError("There is nothing to read aloud.")
        with tempfile.TemporaryDirectory(dir=str(self.app.paths.audio_dir), prefix=".tts-") as work:
            out = Path(work) / "speech.wav"
            # -m/-f are accepted by both the original Piper program and the newer piper-tts package.
            command = [shutil.which(self.cfg.piper_command), "-m", str(Path(self.cfg.piper_voice).expanduser()),
                       "-f", str(out)]
            try:
                proc = subprocess.run(command, input=spoken.encode("utf-8"), capture_output=True, timeout=180,
                                      check=False)
            except subprocess.TimeoutExpired as exc:
                raise VoiceUnavailable("Piper took too long to read the answer.") from exc
            if proc.returncode != 0 or not out.is_file() or out.stat().st_size < 44:
                detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
                raise VoiceUnavailable(f"Piper could not read the answer: {detail[0][:300]}")
            return out.read_bytes()

    # ------------------------------------------------------------------------------------------ kept recordings
    def recordings(self) -> list[dict]:
        folder = self.app.paths.audio_dir
        if not folder.is_dir():
            return []
        out = []
        for path in sorted(folder.iterdir(), reverse=True):
            if RECORDING_NAME.match(path.name):
                transcript = path.with_suffix(path.suffix + ".txt")
                out.append({"name": path.name, "bytes": path.stat().st_size,
                            "transcript": transcript.read_text(encoding="utf-8").strip()
                            if transcript.is_file() else None})
        return out

    def delete_recording(self, name: str) -> bool:
        if not RECORDING_NAME.match(name):
            return False
        path = self.app.paths.audio_dir / name
        existed = path.is_file()
        path.unlink(missing_ok=True)
        path.with_suffix(path.suffix + ".txt").unlink(missing_ok=True)
        return existed
