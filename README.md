# Voice Studio

Free voice-to-text and text-to-speech web app for **English** and **Malayalam**, with **male and female** voices.

## Features

- **Voice → Text**: speech recognition in the browser (Chrome/Edge, Web Speech API, supports `en-IN` and `ml-IN`), with a live mic waveform.
- **Text → Voice**: free Microsoft neural voices via `edge-tts`, no API key:
  - English: Neerja (female) / Prabhat (male), Indian English
  - Malayalam: Sobhana (female) / Midhun (male)
- Speed (0.5x-2x), pitch and volume sliders, MP3 download.
- Up to 10,000 characters per request; `[pause]` / `[pause 2]` adds silence (max 10 s).
- Read-along: words highlight while playing, click a word to jump to it.
- Dictation voice commands ("comma", "full stop", "new line", Malayalam equivalents), auto-capitalization, keeps listening through pauses, autosaved editable transcript, `.txt` export.
- Open or drop a `.txt` file, Malayalam/English auto-detect, recent history.

## Run

```powershell
pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 in Chrome or Edge.

## API

- `GET /api/voices` -> available voices per language/gender
- `POST /api/speak` `{"text": "...", "language": "en|ml", "gender": "female|male", "rate": "+0%", "pitch": "+0Hz", "volume": "+0%"}` -> MP3 audio
- `POST /api/speak-marks` same body -> `{"audio": "<base64 mp3>", "words": [{"text", "start", "end"}]}` (ms)

## Requirements

- Python 3.9+
- Internet connection (the speech service and browser recognition are online)
- A microphone for voice input

## Deploy free on Vercel

The web files live in `public/` (served by Vercel's CDN) and `app.py` is the FastAPI backend.

1. Push this folder to a GitHub repository.
2. On vercel.com, sign in with GitHub, choose **Add New → Project**, import the repository, and press **Deploy**. No settings are needed.
   - Or from a terminal: `npm i -g vercel`, then `vercel` in this folder.
3. Open the `*.vercel.app` link.

Notes for the free (Hobby) plan:
- Text length is limited to 2,500 characters there (10,000 locally). Change it with a `MAX_CHARS` environment variable in the Vercel project settings.
- Function time is set to 60 s in `vercel.json`. Very long or mixed English/Malayalam text may still time out; split it into parts.
- Voices come from an unofficial Microsoft service used by `edge-tts`. If Vercel's servers get blocked, you will see "Speech service failed". Render (`uvicorn app:app --host 0.0.0.0 --port $PORT`) is an alternative.
- Dictation needs Chrome or Edge and HTTPS (Vercel provides it).
