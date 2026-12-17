"""Voice Studio: free voice-to-text (speech recognition) + text-to-speech.

English & Malayalam, male or female voices.
Speech recognition runs in the browser (Web Speech API, free).
Text-to-speech uses edge-tts (free Microsoft neural voices, no API key).
"""

import asyncio
import base64
import os
import re
from pathlib import Path

import edge_tts
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

app = FastAPI(title="Voice Studio")

# language -> gender -> edge-tts voice
VOICES = {
    "en": {
        "female": "en-IN-NeerjaNeural",
        "male": "en-IN-PrabhatNeural",
    },
    "ml": {
        "female": "ml-IN-SobhanaNeural",
        "male": "ml-IN-MidhunNeural",
    },
}

# Every voice a user can pick by name. "lang" is the script it reads ("en" | "ml").
VOICE_CATALOG = [
    {"id": "en-IN-NeerjaNeural", "name": "Ananya", "lang": "en", "gender": "female", "accent": "Indian English", "style": "Warm and friendly"},
    {"id": "en-IN-PrabhatNeural", "name": "Arjun", "lang": "en", "gender": "male", "accent": "Indian English", "style": "Calm and confident"},
    {"id": "en-US-AriaNeural", "name": "Olivia", "lang": "en", "gender": "female", "accent": "American English", "style": "Bright and expressive"},
    {"id": "en-US-JennyNeural", "name": "Harper", "lang": "en", "gender": "female", "accent": "American English", "style": "Conversational"},
    {"id": "en-US-GuyNeural", "name": "Mason", "lang": "en", "gender": "male", "accent": "American English", "style": "Deep and steady"},
    {"id": "en-US-AndrewNeural", "name": "Ethan", "lang": "en", "gender": "male", "accent": "American English", "style": "Natural and relaxed"},
    {"id": "en-GB-SoniaNeural", "name": "Charlotte", "lang": "en", "gender": "female", "accent": "British English", "style": "Polished and clear"},
    {"id": "en-GB-RyanNeural", "name": "Oliver", "lang": "en", "gender": "male", "accent": "British English", "style": "Crisp and articulate"},
    {"id": "en-AU-NatashaNeural", "name": "Matilda", "lang": "en", "gender": "female", "accent": "Australian English", "style": "Upbeat and warm"},
    {"id": "en-AU-WilliamNeural", "name": "Jack", "lang": "en", "gender": "male", "accent": "Australian English", "style": "Easygoing"},
    {"id": "ml-IN-SobhanaNeural", "name": "Meera", "lang": "ml", "gender": "female", "accent": "Malayalam", "style": "Soft and warm"},
    {"id": "ml-IN-MidhunNeural", "name": "Anand", "lang": "ml", "gender": "male", "accent": "Malayalam", "style": "Clear and steady"},
]
CATALOG_BY_ID = {v["id"]: v for v in VOICE_CATALOG}

# Vercel's free plan has short function timeouts and a ~4.5 MB response cap,
# so the limit is lower there. Override anywhere with the MAX_CHARS env var.
ON_VERCEL = bool(os.environ.get("VERCEL"))
MAX_CHARS = int(os.environ.get("MAX_CHARS", 2_500 if ON_VERCEL else 10_000))
CHUNK_CHARS = 1_000  # smaller pieces run in parallel, which keeps long texts fast
MAX_PARALLEL = 6
MAX_PAUSE_SECONDS = 10

# edge-tts returns 24 kHz / 48 kbps mono CBR MP3: 144-byte frames of 24 ms each,
# i.e. exactly 6 bytes per millisecond.
BYTES_PER_MS = 6
FRAME_MS = 24
# One silent MPEG-2 Layer III frame (24 kHz, 48 kbps, mono): header + all-zero side info/data.
SILENT_FRAME = bytes([0xFF, 0xF3, 0x64, 0xC0]) + bytes(140)

PAUSE_RE = re.compile(r"\[pause(?:\s+(\d+(?:\.\d+)?))?\]", re.IGNORECASE)
SENTENCE_END_RE = re.compile(r"(?<=[.!?।])\s+|\n+")


class SpeakRequest(BaseModel):
    text: str
    language: str = "en"  # "en" | "ml" | "auto" (picks the voice per script)
    gender: str = "female"
    voice: str | None = None  # a VOICE_CATALOG id; used for text in that voice's language
    rate: str = "+0%"  # "-50%" .. "+100%"
    pitch: str = "+0Hz"  # "-50Hz" .. "+50Hz"
    volume: str = "+0%"  # "-50%" .. "+50%"

    @field_validator("rate", "volume")
    @classmethod
    def _percent(cls, v: str) -> str:
        if not re.fullmatch(r"[+-]\d{1,3}%", v):
            raise ValueError("must look like +10% or -20%")
        return v

    @field_validator("pitch")
    @classmethod
    def _hz(cls, v: str) -> str:
        if not re.fullmatch(r"[+-]\d{1,2}Hz", v):
            raise ValueError("must look like +5Hz or -10Hz")
        return v


def silence(seconds: float) -> bytes:
    frames = max(1, round(seconds * 1000 / FRAME_MS))
    return SILENT_FRAME * frames


def split_chunks(text: str) -> list[str]:
    """Split text into pieces of at most CHUNK_CHARS, preferring sentence ends."""
    chunks, current = [], ""
    for sentence in (s.strip() for s in SENTENCE_END_RE.split(text)):
        if not sentence:
            continue
        while len(sentence) > CHUNK_CHARS:  # one very long sentence: cut at a space
            cut = sentence.rfind(" ", 0, CHUNK_CHARS)
            cut = cut if cut > 0 else CHUNK_CHARS
            if current:
                chunks.append(current)
                current = ""
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > CHUNK_CHARS:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


ML_CHAR_RE = re.compile(r"[\u0D00-\u0D7F]")
LATIN_CHAR_RE = re.compile(r"[A-Za-z]")


def split_by_script(text: str) -> list[tuple[str, str]]:
    """Split mixed text into [(lang, run)] where lang is "ml" or "en".

    Digits, spaces and punctuation stick to whatever script run they are in, so a
    sentence like "Hello നമസ്കാരം, how are you?" becomes three runs.
    """
    runs: list[list[str]] = []  # [lang, text]
    lead = ""  # neutral characters seen before any letter
    for ch in text:
        lang = "ml" if ML_CHAR_RE.match(ch) else "en" if LATIN_CHAR_RE.match(ch) else None
        if lang is None:
            if runs:
                runs[-1][1] += ch
            else:
                lead += ch
        elif runs and runs[-1][0] == lang:
            runs[-1][1] += ch
        else:
            runs.append([lang, lead + ch])
            lead = ""
    if not runs and lead.strip():
        runs.append(["en", lead])
    return [(lang, t) for lang, t in runs if t.strip()]


def speech_pieces(text: str, language: str) -> list[tuple[str, str]]:
    """[(lang, chunk)] for a stretch of text without pause markers."""
    if language == "auto":
        return [(lang, c) for lang, run in split_by_script(text) for c in split_chunks(run)]
    return [(language, c) for c in split_chunks(text)]


def plan_segments(text: str, language: str = "en") -> list[tuple[str, object, str]]:
    """Turn text with [pause N] markers into [("speech", chunk, lang) | ("pause", seconds, "")]."""
    segments: list[tuple[str, object, str]] = []
    pos = 0
    for m in PAUSE_RE.finditer(text):
        segments += [("speech", c, lang) for lang, c in speech_pieces(text[pos:m.start()], language)]
        seconds = float(m.group(1)) if m.group(1) else 1.0
        segments.append(("pause", min(seconds, MAX_PAUSE_SECONDS), ""))
        pos = m.end()
    segments += [("speech", c, lang) for lang, c in speech_pieces(text[pos:], language)]
    return segments


def check(req: SpeakRequest) -> str:
    text = req.text.strip()
    if not PAUSE_RE.sub("", text).strip():
        raise HTTPException(400, "Text is empty.")
    if len(text) > MAX_CHARS:
        raise HTTPException(400, f"Text is too long ({len(text)} chars, max {MAX_CHARS}).")
    if req.language != "auto" and not VOICES.get(req.language, {}).get(req.gender):
        raise HTTPException(400, f"No voice for language={req.language!r} gender={req.gender!r}.")
    if req.gender not in ("female", "male"):
        raise HTTPException(400, f"Unknown gender {req.gender!r}.")
    if req.voice is not None and req.voice not in CATALOG_BY_ID:
        raise HTTPException(400, f"Unknown voice {req.voice!r}.")
    return text


def pick_voice(req: SpeakRequest, lang: str) -> str:
    """The chosen voice if it reads this language, else the default for the gender."""
    chosen = CATALOG_BY_ID.get(req.voice or "")
    if chosen and chosen["lang"] == lang:
        return chosen["id"]
    return VOICES[lang][req.gender]


async def synth_chunk(req: SpeakRequest, text: str, lang: str, with_marks: bool, gate: asyncio.Semaphore):
    """Synthesize one piece. Returns (mp3 bytes, [(text, start_ms, end_ms)] relative to this piece)."""
    audio = bytearray()
    marks: list[tuple[str, float, float]] = []
    communicate = edge_tts.Communicate(
        text, pick_voice(req, lang), rate=req.rate, pitch=req.pitch, volume=req.volume,
        boundary="WordBoundary" if with_marks else "SentenceBoundary",
    )
    async with gate:
        try:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio += chunk["data"]
                elif with_marks and chunk["type"] == "WordBoundary":
                    start = chunk["offset"] / 10_000  # 100-ns ticks -> ms
                    marks.append((chunk["text"], start, start + chunk["duration"] / 10_000))
        except Exception as exc:  # network / service error
            raise HTTPException(502, f"Speech service failed: {exc}") from exc
    return bytes(audio), marks


async def synthesize(req: SpeakRequest, with_marks: bool) -> tuple[bytes, list[dict]]:
    text = check(req)
    segments = plan_segments(text, req.language)
    # Pieces are independent, so synthesize them in parallel (a few at a time) to stay
    # inside serverless time limits, then stitch the results back together in order.
    gate = asyncio.Semaphore(MAX_PARALLEL)
    tasks = {
        i: asyncio.create_task(synth_chunk(req, value, lang, with_marks, gate))
        for i, (kind, value, lang) in enumerate(segments) if kind == "speech"
    }
    try:
        results = {i: await t for i, t in tasks.items()}
    except BaseException:
        for t in tasks.values():
            t.cancel()
        raise
    audio = bytearray()
    words: list[dict] = []
    for i, (kind, value, _lang) in enumerate(segments):
        if kind == "pause":
            audio += silence(value)
            continue
        data, marks = results[i]
        base_ms = len(audio) / BYTES_PER_MS
        words += [{"text": w, "start": round(base_ms + st), "end": round(base_ms + en)} for w, st, en in marks]
        audio += data
    if not audio:
        raise HTTPException(502, "Speech service returned no audio.")
    return bytes(audio), words


@app.get("/api/limits")
def limits():
    return {"max_chars": MAX_CHARS}


@app.get("/api/voices")
def voices():
    return {"defaults": VOICES, "catalog": VOICE_CATALOG}


@app.post("/api/speak")
async def speak(req: SpeakRequest):
    audio, _ = await synthesize(req, with_marks=False)
    return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/speak-marks")
async def speak_marks(req: SpeakRequest):
    """Same audio as /api/speak (base64) plus per-word timings in ms for read-along."""
    audio, words = await synthesize(req, with_marks=True)
    return {"audio": base64.b64encode(audio).decode("ascii"), "words": words}


# Locally, serve the web app from public/ (last, so /api routes win).
# On Vercel the files in public/ are served by the CDN, so no mount is needed.
PUBLIC = Path(__file__).parent / "public"
if not ON_VERCEL and PUBLIC.is_dir():
    app.mount("/", StaticFiles(directory=PUBLIC, html=True), name="public")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
