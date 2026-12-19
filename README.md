# field-voice-chassis

Minimal, MIT-licensed reference chassis for building a low-latency, hands-free wearable voice front door using **one-hop raw-audio JSON routing** and **SSE-streaming TTS**.

*Independent open-source project. Not affiliated with, endorsed by, or sponsored by Google. Built with Google Gemini as the default example backend; the pattern and Kotlin capture core are model-agnostic and work with any audio-capable multimodal model.*

No bidirectional streaming session is required. Passive capture stays on-device until a wake trigger fires; active turns hit the configured audio model on demand in a single round trip (~1.3 to 2.2 seconds end-to-end with `gemini-4-helium` + `gemini-3.8-flash-lite-tts`).

## What Is Included

```text
field-voice-chassis/
├── sidecar/
│   ├── app.py              FastAPI one-hop audio router, note sink, streaming TTS, cost ledger
│   ├── requirements.txt
│   └── tests/              Offline unittest suite (zero API keys needed)
├── android-capture/
│   ├── src/main/kotlin/    Drop-in BLE cadence stitching, rolling context buffer, noise/dismiss gates
│   └── src/test/kotlin/    JUnit 4 test suite
├── routes.example.json     Pluggable route descriptions (edit for your own domains)
├── .env.example            Config template
└── LICENSE                 MIT
```

## Quickstart (Sidecar)

```bash
cd sidecar
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env
# Add your GEMINI_API_KEY to ../.env
set -a && source ../.env && set +a
uvicorn app:create_app --factory --host 127.0.0.1 --port 8425
```

Requires `ffmpeg` on `PATH` for Opus `.ogg` / CBR `128k` `.mp3` encoding with `1.2s` trailing silence padding (prevents Bluetooth A2DP end-of-word clipping).

### Test Offline (No API Key)

```bash
cd sidecar
python3 -m unittest discover -s tests -v
```

### Send a Turn

```bash
curl -X POST http://127.0.0.1:8425/api/turn \
  -F "audio=@sample.wav" \
  -F "recent_context=Walking the south pasture drainage ditch." \
  -F "synthesize_reply=true"
```

Returns JSON with `transcript`, `intent` (`note|delegate|qa|checkin|noise`), `route`, `reply`, `note_path`, `audio_url`, `elapsed_ms`, and `cost_ledger`.

## Radio Prowords (`android-capture`)

- **`"over"`**: Optional `0 ms` end-of-turn flush (strips trailing `"over"`; guards against `"come over"`, `"start over"`, `"over and out"`). Normal questions and pauses still dispatch without it.
- **`"out"` / `"over and out"`**: Clean conversational dismiss (guards against `"figure that out"`, `"check it out"`).

## Field Notes

- **Put your wake word first in STT `custom_vocabulary`:** Short single-syllable wake words are otherwise misheard as common words (silently dropping triggers). Also pass known proper nouns carefully, because aggressive vocabulary bias can echo over background noise.
- **Bluetooth in-ear caveat on Android:** Standard A2DP keeps earbuds connected while resting out of ear without exposing passive wearing state to third-party apps. A `MediaSession` pauses active playback when a bud is removed mid-clip, while fresh replies still route to idle earbuds unless muted.

## Published Token Pricing Estimate

Rates verified from Google AI Studio list pricing (`ai.google.dev/gemini-api/docs/pricing`):

| Model | Input / 1M tokens | Output / 1M tokens |
|---|---:|---:|
| `gemini-4-helium` | `$1.50` | `$7.50` |
| `gemini-3.8-flash-lite-tts` (through Dec 31, 2026) | `$0.50` | `$6.00` |
| `gemini-3.8-flash-lite-tts` (starting Jan 1, 2027) | `$1.00` | `$12.00` |

A typical active 5-second turn costs roughly **`$0.0009` to `$0.0017`**, tracked live in `voice_cost_ledger.jsonl` and exposed on `GET /health`.

## License

MIT.
