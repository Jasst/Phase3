# -*- coding: utf-8 -*-
"""STT: WAV-разбор, ресемплинг и поведение без установленного движка."""
from __future__ import annotations

import io
import wave

import numpy as np
import pytest

from pulsenet.stt import LocalSTT, STTError, resample, wav_to_pcm


def _wav(samples, rate=16000, channels=1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def test_wav_roundtrip_stereo():
    tone = 0.1 * np.sin(2 * np.pi * 440 * np.arange(1600) / 16000)
    data = _wav(np.stack([tone, tone], axis=1).reshape(-1), channels=2)
    arr, rate = wav_to_pcm(data)
    assert rate == 16000 and arr.shape == (1600,)
    assert abs(arr).max() == pytest.approx(0.1, abs=1e-3)


def test_resample_changes_length():
    arr = np.zeros(8000, dtype=np.float32)
    assert resample(arr, 8000).shape == (16000,)


def test_status_without_engine(monkeypatch):
    stt = LocalSTT({"STT_ENGINE": "auto"}, ".")
    stt._has = lambda module: False
    assert stt.status()["available"] is False
    with pytest.raises(STTError):
        stt.transcribe(_wav(np.zeros(1600, dtype=np.float32)))


def test_transcribe_with_fake_engine():
    stt = LocalSTT({"STT_ENGINE": "faster-whisper"}, ".")

    class Seg:
        text = " Привет мир "

    class Model:
        def transcribe(self, pcm, **kw):
            assert kw["language"] == "ru"
            # Скорость важнее красоты: один луч, VAD и без таймстемпов.
            assert kw["beam_size"] == 1 and kw["vad_filter"] is True
            assert kw["condition_on_previous_text"] is False
            assert kw["without_timestamps"] is True and kw["temperature"] == 0.0
            return [Seg()], None

    stt._model = Model()
    stt._engine = "faster-whisper"
    out = stt.transcribe(_wav(np.zeros(1600, dtype=np.float32)))
    assert out == {"status": "ok", "text": "Привет мир",
                   "engine": "faster-whisper", "lang": "ru"}


def test_clean_settings_clamps_voice_options():
    from pulsenet.server import _clean_settings
    out = _clean_settings({"voiceVadThreshold": 9, "voicePauseMs": 50,
                           "voiceLang": "xx", "voiceSttSource": "browser",
                           "voiceBargeInMode": "finish", "voiceAutoSpeak": 1,
                           "ttsFinalOnly": 1, "unknown": "x"})
    assert out["voiceVadThreshold"] == 0.2
    assert out["voicePauseMs"] == 500
    assert "voiceLang" not in out
    assert out["voiceSttSource"] == "browser"
    assert out["voiceBargeInMode"] == "finish"
    assert _clean_settings({"voiceBargeInMode": "duck"})["voiceBargeInMode"] == "duck"
    assert out["voiceAutoSpeak"] is True
    assert out["ttsFinalOnly"] is True
    assert "unknown" not in out
    assert "voiceBargeInMode" not in _clean_settings({"voiceBargeInMode": "xx"})
