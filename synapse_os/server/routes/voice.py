"""Voice: status, push-to-talk transcription on this computer, spoken answers and kept recordings."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ...voice import AUDIO_TYPES, MAX_AUDIO_BYTES, RECORDING_NAME, VoiceUnavailable
from ..auth import Device
from ..deps import RateLimiter, core, require

router = APIRouter(prefix="/api/voice", tags=["voice"])
voice_limiter = RateLimiter(limit=30, window=60.0)


@router.get("/status")
def status(app=Depends(core), dev: Device = Depends(require("read"))):
    return app.voice.status()


@router.post("/transcribe")
async def transcribe(request: Request, app=Depends(core), dev: Device = Depends(require("voice")),
                     language: str | None = Query(default=None, max_length=3)):
    """Transcribe one push-to-talk recording (the raw request body, e.g. ``audio/webm`` or ``audio/mp4``)."""
    voice_limiter.check(dev.id)
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_AUDIO_BYTES:
            raise HTTPException(413, "The recording is too long. Keep voice messages under about ten minutes.")
        chunks.append(chunk)
    try:
        return await run_in_threadpool(app.voice.transcribe, b"".join(chunks),
                                       content_type=request.headers.get("content-type", ""), language=language)
    except VoiceUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class SpeakBody(BaseModel):
    text: str = Field(min_length=1, max_length=100_000)
    markdown: bool = True


@router.post("/speak")
def speak(body: SpeakBody, app=Depends(core), dev: Device = Depends(require("voice"))):
    """Read text aloud with Piper on this computer. Answers 409 when the device's own voices should be used."""
    voice_limiter.check(dev.id)
    try:
        audio = app.voice.speak(body.text, markdown=body.markdown)
    except VoiceUnavailable as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return Response(content=audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.get("/recordings")
def recordings(app=Depends(core), dev: Device = Depends(require("voice"))):
    """Recordings kept after transcription (only when you turned on privacy.keep_audio)."""
    return {"keep_audio": app.config.privacy.keep_audio, "recordings": app.voice.recordings()}


def _recording(app, name: str):
    if not RECORDING_NAME.match(name):
        raise HTTPException(404, "No such recording.")
    path = app.paths.audio_dir / name
    if not path.is_file():
        raise HTTPException(404, "No such recording.")
    return path


@router.get("/recordings/{name}")
def recording(name: str, app=Depends(core), dev: Device = Depends(require("voice"))):
    path = _recording(app, name)
    media = next((m for m, s in AUDIO_TYPES.items() if s == path.suffix), "application/octet-stream")
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-store"})


@router.delete("/recordings/{name}")
def delete_recording(name: str, app=Depends(core), dev: Device = Depends(require("voice"))):
    _recording(app, name)
    app.voice.delete_recording(name)
    app.sentinel.audit(dev.id, "recording-deleted", name, "")
    return {"deleted": name}
