"""Озвучка текста в MP3: Google Gemini TTS или ElevenLabs. Ничего не проигрывает.

  python voice_tool.py --file text.txt --out voice.mp3 [--preset gemini | elevenlabs]

Ключ: «Хаб агентов» → «Ключи» (для кого — tts, провайдер google или elevenlabs) либо переменная GEMINI_API_KEY / ELEVENLABS_API_KEY.
Настройки в bridge_local.json (необязательно): VOICE_ENGINE, VOICE_GEMINI, VOICE_GEMINI_MODEL, VOICE_STYLE, VOICE_ELEVENLABS,
VOICE_ELEVENLABS_MODEL, VOICE_LANGUAGE. Подробнее — docs/media.md.
"""
from __future__ import annotations

import argparse
import base64
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge_config as cfg  # noqa: E402
from local_secrets import get_secret  # noqa: E402

ENGINES = ("gemini", "elevenlabs")


def _json(r):
    if not r.ok:
        raise SystemExit(f"Сервис озвучки ответил {r.status_code}: {r.text[:300]}")
    return r


def gemini(text: str) -> bytes:
    """WAV целиком (24 кГц, моно)."""
    import requests
    part = {"type": "text", "text": text}
    if style := str(cfg.setting("VOICE_STYLE", "")):
        part["annotations"] = [{"type": "speech_metadata", "style": style}]
    r = _json(requests.post(
        "https://generativelanguage.googleapis.com/v1beta/interactions", timeout=180,
        headers={"x-goog-api-key": get_secret("google", "tts", env="GEMINI_API_KEY")},
        json={"model": cfg.setting("VOICE_GEMINI_MODEL", "gemini-3.8-flash-tts"), "input": [{"type": "user_input", "content": [part]}],
              "response_format": {"type": "audio"},
              "generation_config": {"speech_config": [{"voice": cfg.setting("VOICE_GEMINI", "Kore")}]}}))
    audio = [c for st in r.json().get("steps", []) for c in st.get("content", []) if c.get("type") == "audio"]
    if not audio:
        raise SystemExit(f"В ответе Gemini нет звука: {r.text[:300]}")
    return base64.b64decode(audio[-1]["data"])


def elevenlabs(text: str) -> bytes:
    import requests
    body = {"text": text, "model_id": cfg.setting("VOICE_ELEVENLABS_MODEL", "eleven_v4"), "voice_settings": {"stability": 0.5}}
    if lang := cfg.setting("VOICE_LANGUAGE", ""):
        body["language_code"] = lang
    voice = cfg.setting("VOICE_ELEVENLABS", "JBFqnCBsd6RMkjVDRZzb")     # George, встроенный голос
    return _json(requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_128", json=body, timeout=180,
                               headers={"xi-api-key": get_secret("elevenlabs", "tts", env="ELEVENLABS_API_KEY")})).content


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Озвучка текста в MP3")
    ap.add_argument("--file", type=Path, required=True, help="текст в UTF-8")
    ap.add_argument("--out", type=Path, required=True, help="куда положить .mp3")
    ap.add_argument("--preset", default=str(cfg.setting("VOICE_ENGINE", "gemini")), choices=ENGINES)
    a = ap.parse_args(argv)
    if a.out.exists():
        raise SystemExit(f"Уже есть, не перезаписываю: {a.out}")
    text = a.file.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise SystemExit("Пустой текст")
    if a.preset == "gemini":
        try:                                   # до запроса: иначе заплатим за звук, который нечем сохранить в MP3
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True)
        except (OSError, subprocess.CalledProcessError):
            raise SystemExit("Не найден ffmpeg: winget install --id Gyan.FFmpeg -e, затем перезапустите мост.")
    try:
        data = gemini(text) if a.preset == "gemini" else elevenlabs(text)
    except RuntimeError as e:                  # нет ключа
        raise SystemExit(str(e))
    if a.preset == "gemini":
        data = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-ar", "44100", "-ac", "1", "-b:a", "192k", "-f", "mp3", "-"],
                              input=data, capture_output=True, check=True).stdout
    tmp = a.out.with_name(a.out.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, a.out)
    print(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
