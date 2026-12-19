"""Offline unit tests for helium-field-voice reference sidecar."""

from __future__ import annotations

import base64
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

SIDECAR_DIR = Path(__file__).resolve().parents[1]
if str(SIDECAR_DIR) not in sys.path:
    sys.path.insert(0, str(SIDECAR_DIR))

from app import (  # noqa: E402
    SidecarConfig,
    create_app,
    model_rates_usd_per_1m,
    parse_json_object,
)


def _fake_wav() -> bytes:
    pcm = b"\x00\x00" * 1600
    return (
        b"RIFF"
        + struct.pack("<I4s4sIHHIIHH4sI", 36 + len(pcm), b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", len(pcm))
        + pcm
    )


def _fake_tts_json() -> dict:
    pcm = b"\x00\x00" * 2400
    return {
        "candidates": [{
            "content": {
                "parts": [{
                    "inlineData": {
                        "mimeType": "audio/L16;codec=pcm;rate=24000",
                        "data": base64.b64encode(pcm).decode("ascii"),
                    }
                }]
            }
        }],
        "usageMetadata": {"promptTokenCount": 14, "candidatesTokenCount": 75},
    }


class HeliumFieldVoiceSidecarTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.routes = self.root / "routes.json"
        self.routes.write_text(json.dumps({
            "default_route": "general",
            "routes": {
                "ops": "field ops, truck, invoices",
                "code": "software, builds, bugs",
                "notes": "reminders, shopping lists",
                "general": "general questions",
            },
        }), encoding="utf-8")
        self.cfg = SidecarConfig(
            gemini_api_key="unit-test-placeholder-key",
            routes_path=self.routes,
            notes_inbox_path=self.root / "notes_inbox.txt",
            cost_ledger_path=self.root / "voice_cost_ledger.jsonl",
            audio_cache_dir=self.root / "audio_cache",
            daily_soft_cap_usd=0.50,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_json_object_strips_code_fences(self) -> None:
        raw = '```json\n{"transcript":"hello","intent":"qa","route":"general","reply":"Hi."}\n```'
        parsed = parse_json_object(raw)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["transcript"], "hello")

    def test_date_aware_pricing_rates(self) -> None:
        self.assertEqual(model_rates_usd_per_1m("gemini-3.8-flash-lite-tts", "2026-12-19"), (0.50, 6.00))
        self.assertEqual(model_rates_usd_per_1m("gemini-3.8-flash-lite-tts", "2027-01-01"), (1.00, 12.00))
        self.assertEqual(model_rates_usd_per_1m("gemini-4-helium", "2026-12-19"), (1.50, 7.50))

    def test_one_hop_audio_note_saves_to_inbox_and_records_cost(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "gemini-4-helium:generateContent" in url:
                return httpx.Response(200, json={
                    "candidates": [{
                        "content": {
                            "parts": [{
                                "text": json.dumps({
                                    "transcript": "Save a note to order replacement culvert grates.",
                                    "intent": "note",
                                    "route": "ops",
                                    "note_text": "Order replacement culvert grates.",
                                    "reply": "Saved that note under ops.",
                                })
                            }]
                        }
                    }],
                    "usageMetadata": {"promptTokenCount": 320, "candidatesTokenCount": 42},
                })
            if "tts:generateContent" in url:
                return httpx.Response(200, json=_fake_tts_json())
            raise AssertionError(f"Unexpected URL: {url}")

        def fake_encode(raw_audio, mime_type, out_path, ffmpeg_bin="ffmpeg", trailing_pad_sec=1.2):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"OggS-test")
            return out_path

        with patch("app.encode_padded_audio", side_effect=fake_encode):
            app = create_app(
                config=self.cfg,
                http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
            )
            client = TestClient(app)
            resp = client.post(
                "/api/turn",
                files={"audio": ("sample.wav", _fake_wav(), "audio/wav")},
                data={"recent_context": "Walking the south drainage ditch.", "synthesize_reply": "true"},
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["intent"], "note")
        self.assertEqual(body["route"], "ops")
        self.assertIsNotNone(body["audio_url"])
        self.assertIn("Order replacement culvert grates.", self.cfg.notes_inbox_path.read_text(encoding="utf-8"))
        self.assertEqual(body["cost_ledger"]["today_calls"], 2)
        self.assertGreater(body["cost_ledger"]["today_usd"], 0.0)
        self.assertFalse(body["cost_ledger"]["over_soft_cap"])

    def test_unknown_route_falls_back_to_default_and_health_reports_ledger(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": json.dumps({
                                "transcript": "Check status.",
                                "intent": "qa",
                                "route": "nonexistent_route",
                                "note_text": "",
                                "reply": "All systems nominal.",
                            })
                        }]
                    }
                }],
                "usageMetadata": {"promptTokenCount": 180, "candidatesTokenCount": 25},
            })

        app = create_app(
            config=self.cfg,
            http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        client = TestClient(app)
        resp = client.post(
            "/api/turn",
            files={"audio": ("sample.wav", _fake_wav(), "audio/wav")},
            data={"synthesize_reply": "false"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["route"], "general")
        health = client.get("/health").json()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["cost_ledger"]["today_calls"], 1)


if __name__ == "__main__":
    unittest.main()
