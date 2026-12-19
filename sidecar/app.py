"""field-voice-chassis reference sidecar (MIT License).

Model-agnostic one-hop raw-audio routing (defaults to Gemini 4 Helium with
thinkingBudget=0; swap any audio-capable model via VOICE_ROUTER_MODEL), instant
local note capture, SSE-streaming TTS with 1.2s trailing silence padding
(prevents Bluetooth A2DP end-of-word clipping), and a date-aware JSONL API cost
ledger. No bidirectional streaming session required.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse

logger = logging.getLogger("helium_field_voice")

MIME_BY_SUFFIX = {
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mp3",
    ".webm": "audio/webm",
    ".m4a": "audio/mp4",
}


@dataclass(frozen=True)
class SidecarConfig:
    gemini_api_key: str
    helium_model: str = "gemini-4-helium"
    tts_model: str = "gemini-3.8-flash-lite-tts"
    tts_voice: str = "Sulafat"
    routes_path: Path = Path("routes.example.json")
    notes_inbox_path: Path = Path("notes_inbox.txt")
    cost_ledger_path: Path = Path("voice_cost_ledger.jsonl")
    audio_cache_dir: Path = Path("audio_cache")
    daily_soft_cap_usd: float = 0.50
    trailing_pad_sec: float = 1.2
    ffmpeg_bin: str = "ffmpeg"


def load_config() -> SidecarConfig:
    return SidecarConfig(
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        helium_model=(
            os.environ.get("VOICE_ROUTER_MODEL", "").strip()
            or os.environ.get("HELIUM_MODEL", "gemini-4-helium").strip()
            or "gemini-4-helium"
        ),
        tts_model=os.environ.get("TTS_MODEL", "gemini-3.8-flash-lite-tts").strip() or "gemini-3.8-flash-lite-tts",
        tts_voice=os.environ.get("TTS_VOICE", "Sulafat").strip() or "Sulafat",
        routes_path=Path(os.environ.get("ROUTES_PATH", "routes.example.json")),
        notes_inbox_path=Path(os.environ.get("NOTES_INBOX_PATH", "notes_inbox.txt")),
        cost_ledger_path=Path(os.environ.get("COST_LEDGER_PATH", "voice_cost_ledger.jsonl")),
        audio_cache_dir=Path(os.environ.get("AUDIO_CACHE_DIR", "audio_cache")),
        daily_soft_cap_usd=float(os.environ.get("DAILY_SOFT_CAP_USD", "0.50")),
        ffmpeg_bin=os.environ.get("FFMPEG_BIN", "ffmpeg"),
    )


def load_routes(routes_path: Path) -> tuple[str, dict[str, str]]:
    if not routes_path.is_file():
        return "general", {"general": "general questions, notes, check-ins"}
    data = json.loads(routes_path.read_text(encoding="utf-8"))
    default_route = str(data.get("default_route") or "general").strip()
    routes = {str(k).strip(): str(v).strip() for k, v in (data.get("routes") or {}).items()}
    if not routes:
        routes = {default_route: "general requests"}
    return default_route, routes


def parse_json_object(raw_text: str) -> Optional[dict[str, Any]]:
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt).strip()
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else None
    except Exception:
        match = re.search(r"\{.*\}", txt, flags=re.DOTALL)
        if not match:
            return None
        try:
            obj = json.loads(match.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None


def model_rates_usd_per_1m(model: str, day_iso: Optional[str] = None) -> tuple[float, float]:
    """Published Google AI Studio list rates (USD per 1M input / output tokens)."""
    day = day_iso or time.strftime("%Y-%m-%d")
    low = (model or "").lower()
    if "flash-lite-tts" in low:
        return (0.50, 6.00) if day <= "2026-12-31" else (1.00, 12.00)
    if "flash-tts" in low:
        return (0.50, 9.00) if day <= "2026-12-31" else (1.00, 18.00)
    return (1.50, 7.50)


def record_cost(ledger_path: Path, model: str, kind: str, usage: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not isinstance(usage, dict):
        return None
    in_tok = int(usage.get("promptTokenCount") or 0)
    out_tok = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
    if in_tok <= 0 and out_tok <= 0:
        return None
    day = time.strftime("%Y-%m-%d")
    in_rate, out_rate = model_rates_usd_per_1m(model, day)
    usd = ((in_tok * in_rate) + (out_tok * out_rate)) / 1_000_000.0
    entry = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "day": day,
        "month": day[:7],
        "kind": kind,
        "model": model,
        "in_tokens": in_tok,
        "out_tokens": out_tok,
        "usd": round(usd, 7),
    }
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")
    return entry


def summarize_cost(ledger_path: Path, daily_soft_cap_usd: float) -> dict[str, Any]:
    day = time.strftime("%Y-%m-%d")
    month = day[:7]
    today_usd = 0.0
    month_usd = 0.0
    today_calls = 0
    today_tokens = 0
    if ledger_path.is_file():
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("month") == month:
                month_usd += float(row.get("usd") or 0.0)
            if row.get("day") == day:
                today_usd += float(row.get("usd") or 0.0)
                today_calls += 1
                today_tokens += int(row.get("in_tokens") or 0) + int(row.get("out_tokens") or 0)
    return {
        "day": day,
        "today_usd": round(today_usd, 5),
        "month_usd": round(month_usd, 5),
        "today_calls": today_calls,
        "today_tokens": today_tokens,
        "daily_soft_cap_usd": round(daily_soft_cap_usd, 2),
        "over_soft_cap": today_usd >= daily_soft_cap_usd,
    }


def append_note(inbox_path: Path, route: str, note_text: str) -> Optional[str]:
    clean = re.sub(r"[\r\n\t]+", " ", (note_text or "")).strip()
    if len(clean) < 3:
        return None
    inbox_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M")
    with inbox_path.open("a", encoding="utf-8") as fh:
        fh.write(f"[{stamp}] [{route}] {clean}\n")
    return str(inbox_path)


def encode_padded_audio(
    raw_audio: bytes,
    mime_type: str,
    out_path: Path,
    ffmpeg_bin: str = "ffmpeg",
    trailing_pad_sec: float = 1.2,
) -> Path:
    """Transcode raw PCM/WAV to Opus OGG or CBR 128k MP3 with trailing silence padding."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    is_wav = len(raw_audio) >= 12 and raw_audio[:4] == b"RIFF" and raw_audio[8:12] == b"WAVE"
    with tempfile.NamedTemporaryFile(suffix=".wav" if is_wav else ".pcm", delete=False) as tmp:
        tmp.write(raw_audio)
        in_path = Path(tmp.name)
    try:
        cmd = [ffmpeg_bin, "-v", "error", "-y"]
        if not is_wav:
            rate_match = re.search(r"rate=(\d+)", mime_type or "")
            sample_rate = rate_match.group(1) if rate_match else "24000"
            cmd += ["-f", "s16le", "-ar", sample_rate, "-ac", "1"]
        cmd += ["-i", str(in_path), "-af", f"apad=pad_dur={trailing_pad_sec:.2f}"]
        if out_path.suffix.lower() == ".mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", "128k", "-ar", "24000", "-ac", "1"]
        else:
            cmd += ["-c:a", "libopus", "-b:a", "48k", "-ar", "24000", "-ac", "1"]
        cmd.append(str(out_path))
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {proc.stderr.decode('utf-8', errors='replace')[:240]}")
        return out_path
    finally:
        in_path.unlink(missing_ok=True)


def create_app(
    config: Optional[SidecarConfig] = None,
    http_client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
) -> FastAPI:
    cfg = config or load_config()
    default_route, routes = load_routes(cfg.routes_path)
    app = FastAPI(title="field-voice-chassis", version="1.0.0")
    keepalive: dict[str, Optional[httpx.AsyncClient]] = {"client": None}

    def _client() -> tuple[httpx.AsyncClient, bool]:
        if http_client_factory is not None:
            return http_client_factory(), True
        c = keepalive["client"]
        if c is None or c.is_closed:
            c = httpx.AsyncClient(
                timeout=20.0,
                limits=httpx.Limits(max_keepalive_connections=8, keepalive_expiry=90.0),
            )
            keepalive["client"] = c
        return c, False

    async def _helium_route_audio(raw_audio: bytes, filename: str, recent_context: str) -> dict[str, Any]:
        if not cfg.gemini_api_key:
            raise HTTPException(status_code=500, detail="GEMINI_API_KEY is not configured")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.helium_model}:generateContent"
        suffix = Path(filename or "clip.wav").suffix.lower()
        mime_type = MIME_BY_SUFFIX.get(suffix, "audio/wav")
        route_lines = "; ".join(f"{name}: {desc}" for name, desc in routes.items())
        ctx = f"\nRecent context: {recent_context.strip()[:1600]}" if recent_context.strip() else ""
        prompt = (
            "Listen directly to the audio and return ONLY raw JSON with keys: "
            "transcript (verbatim speech), "
            "intent (note|delegate|qa|checkin|noise), "
            f"route (one of: {', '.join(routes.keys())}; default {default_route}), "
            "note_text (concise note if intent=note, else empty string), "
            "reply (one crisp spoken sentence under 24 words; plain text only; "
            "do not end replies with 'over' by default, use 'over' sparingly only during multi-turn handoffs). "
            f"Route guide: {route_lines}.{ctx}"
        )
        body = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": mime_type, "data": base64.b64encode(raw_audio).decode("ascii")}},
                ],
            }],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 180,
                "thinkingConfig": {"thinkingBudget": 0},
            },
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": cfg.gemini_api_key}
        client, owned = _client()
        try:
            resp = await asyncio.wait_for(client.post(url, json=body, headers=headers), timeout=10.0)
        finally:
            if owned:
                await client.aclose()
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Helium HTTP {resp.status_code}")
        data = resp.json()
        record_cost(cfg.cost_ledger_path, cfg.helium_model, "helium_audio", data.get("usageMetadata"))
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
        text = " ".join(str(p.get("text") or "").strip() for p in parts if isinstance(p, dict)).strip()
        parsed = parse_json_object(text)
        if not parsed:
            raise HTTPException(status_code=502, detail="Helium returned malformed JSON")
        return parsed

    async def _stream_tts(text: str, ext: str = ".ogg") -> Optional[str]:
        if not cfg.gemini_api_key or not text.strip():
            return None
        base_url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.tts_model}"
        body = {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": cfg.tts_voice}}},
            },
        }
        headers = {"Content-Type": "application/json", "x-goog-api-key": cfg.gemini_api_key}
        pcm_parts: list[bytes] = []
        mime_type = "audio/L16;codec=pcm;rate=24000"
        usage: Optional[dict[str, Any]] = None
        client, owned = _client()
        try:
            if http_client_factory is None:
                async with client.stream("POST", f"{base_url}:streamGenerateContent?alt=sse", json=body, headers=headers) as resp:
                    if resp.status_code == 200:
                        async for line in resp.aiter_lines():
                            if not line.startswith("data: "):
                                continue
                            raw = line[6:].strip()
                            if not raw or raw == "[DONE]":
                                continue
                            chunk = json.loads(raw)
                            if isinstance(chunk.get("usageMetadata"), dict):
                                usage = chunk["usageMetadata"]
                            parts = (((chunk.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                            for part in parts:
                                inline = part.get("inlineData") or part.get("inline_data")
                                if isinstance(inline, dict) and inline.get("data"):
                                    pcm_parts.append(base64.b64decode(str(inline["data"])))
                                    mime_type = str(inline.get("mimeType") or inline.get("mime_type") or mime_type)
            if not pcm_parts:
                resp = await client.post(f"{base_url}:generateContent", json=body, headers=headers)
                if resp.status_code != 200:
                    return None
                data = resp.json()
                usage = data.get("usageMetadata")
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                inline = next((p.get("inlineData") or p.get("inline_data") for p in parts if isinstance(p, dict) and ("inlineData" in p or "inline_data" in p)), None)
                if not inline or not inline.get("data"):
                    return None
                pcm_parts.append(base64.b64decode(str(inline["data"])))
                mime_type = str(inline.get("mimeType") or inline.get("mime_type") or mime_type)
        finally:
            if owned:
                await client.aclose()
        record_cost(cfg.cost_ledger_path, cfg.tts_model, "tts", usage)
        token = f"reply_{int(time.time() * 1000)}{ext}"
        out_path = cfg.audio_cache_dir / token
        encode_padded_audio(b"".join(pcm_parts), mime_type, out_path, cfg.ffmpeg_bin, cfg.trailing_pad_sec)
        return token

    @app.get("/health")
    async def health() -> JSONResponse:
        return JSONResponse({
            "status": "ok",
            "helium_model": cfg.helium_model,
            "tts_model": cfg.tts_model,
            "routes": list(routes.keys()),
            "cost_ledger": summarize_cost(cfg.cost_ledger_path, cfg.daily_soft_cap_usd),
        })

    @app.post("/api/turn")
    async def audio_turn(
        audio: UploadFile = File(...),
        recent_context: str = Form(default=""),
        synthesize_reply: bool = Form(default=True),
    ) -> JSONResponse:
        t0 = time.perf_counter()
        raw_audio = await audio.read()
        if not raw_audio:
            raise HTTPException(status_code=400, detail="Empty audio upload")
        result = await _helium_route_audio(raw_audio, audio.filename or "clip.wav", recent_context)
        intent = str(result.get("intent") or "qa").lower().strip()
        route = str(result.get("route") or default_route).strip()
        if route not in routes:
            route = default_route
        transcript = str(result.get("transcript") or "").strip()
        reply = str(result.get("reply") or "").strip()
        note_path = None
        if intent == "note" and transcript:
            note_path = append_note(cfg.notes_inbox_path, route, str(result.get("note_text") or transcript))
        audio_token = await _stream_tts(reply, ".ogg") if (synthesize_reply and reply and intent != "noise") else None
        return JSONResponse({
            "transcript": transcript,
            "intent": intent,
            "route": route,
            "reply": reply,
            "note_path": note_path,
            "audio_url": f"/api/audio/{audio_token}" if audio_token else None,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "cost_ledger": summarize_cost(cfg.cost_ledger_path, cfg.daily_soft_cap_usd),
        })

    @app.get("/api/audio/{token}")
    async def get_audio(token: str) -> FileResponse:
        safe = Path(token).name
        target = cfg.audio_cache_dir / safe
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Audio clip not found")
        media = "audio/mpeg" if target.suffix.lower() == ".mp3" else "audio/ogg"
        return FileResponse(target, media_type=media)

    return app
