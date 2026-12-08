# -*- coding: utf-8 -*-
"""Распознавание речи для голосового режима: локально, по движкам.

Движок выбирается STT_ENGINE: auto (первый установленный), faster-whisper, vosk, whisper.
Модель грузится лениво и один раз на процесс, как озвучка. Вход — WAV PCM
(mono 16-бит), его отправляет браузер после MediaRecorder; здесь он приводится
к float32 и 16 кГц.

Если ни один движок не установлен, transcribe возвращает STTError с инструкцией,
а голосовой режим интерфейса переходит на браузерное распознавание.
"""
from __future__ import annotations

import io
import os
import threading
import wave
from typing import Tuple

import numpy as np

TARGET_RATE = 16000
MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_SECONDS = 120


class STTError(RuntimeError):
    """Распознавание недоступно: нет движка, модели или битый звук."""


def _pcm16_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0


def wav_to_pcm(wav_bytes: bytes) -> Tuple[np.ndarray, int]:
    """WAV → (float32 mono, частота). Понимает 16-бит PCM, mono/stereo."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            channels = w.getnchannels()
            width = w.getsampwidth()
            rate = w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise STTError(f"не WAV-файл: {exc}") from None
    if width != 2:
        raise STTError("поддерживается только 16-бит PCM WAV")
    arr = _pcm16_to_float(frames)
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr.astype(np.float32), rate


def resample(arr: np.ndarray, rate: int, target: int = TARGET_RATE) -> np.ndarray:
    """Простой линейный ресемплинг: для речи 16 кГц достаточно, без scipy."""
    if rate == target or arr.size == 0:
        return arr
    n = max(1, int(round(arr.size * target / rate)))
    x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n, endpoint=False)
    return np.interp(x_new, x_old, arr).astype(np.float32)


class LocalSTT:
    """Один движок на процесс: загрузка под замком, ошибка не ломает сервер."""

    def __init__(self, env: dict, data_dir: str):
        self.env = dict(env or {})
        self.data_dir = data_dir
        self.requested = str(self.env.get("STT_ENGINE") or "auto").strip().lower()
        self.model_name = str(self.env.get("STT_MODEL") or "small").strip()
        self.device = str(self.env.get("STT_DEVICE") or "cpu").strip() or "cpu"
        self.compute_type = str(self.env.get("STT_COMPUTE_TYPE") or "int8").strip() or "int8"
        self.lang = str(self.env.get("STT_LANG") or "ru").strip() or "ru"
        self.vosk_model = str(self.env.get("STT_VOSK_MODEL") or "").strip()
        self._engine = None
        self._model = None
        self._lock = threading.Lock()
        self.error = ""

    # ---------- состояние ----------

    @property
    def engine(self) -> str:
        return self._engine or self.requested

    @property
    def ready(self) -> bool:
        return self._model is not None

    def reset_error(self) -> None:
        self.error = ""

    def warmup(self) -> bool:
        """Заранее загрузить модель в фоне, чтобы первая фраза не ждала веса.

        Вызывается, когда интерфейс включает голосовой режим. Возвращает True,
        если загрузка действительно запущена (или модель уже готова). Ошибки
        остаются в status(), но не ломают запрос.
        """
        if self.ready:
            return True
        if not self._can_attempt():
            return False
        if getattr(self, "_warm_thread", None) and self._warm_thread.is_alive():
            return True

        def run() -> None:
            try:
                self._load()
            except STTError:
                pass                       # причина уже в self.error
            except Exception as exc:       # прогревание не должно ронять поток
                self.error = "STT не загрузился: " + str(exc)

        self._warm_thread = threading.Thread(target=run, name="stt-warmup", daemon=True)
        self._warm_thread.start()
        return True

    _MODULES = {"faster-whisper": "faster_whisper", "vosk": "vosk", "whisper": "whisper"}

    def _can_attempt(self) -> bool:
        """Движок установлен и запускаем (для Vosk нужна папка модели).

        available не ждёт первой загрузки модели: иначе интерфейс до первого
        распознавания считает серверный STT недоступным и уходит в браузерный.
        """
        engine = self._pick()
        if not engine:
            return False
        if engine == "vosk":
            return bool(self.vosk_model) and os.path.isdir(self.vosk_model)
        return self._has(self._MODULES.get(engine, engine.replace("-", "_")))

    def status(self) -> dict:
        available = self.ready or self._can_attempt()
        return {"engine": self.engine, "ready": self.ready, "available": available,
                "model": self.model_name if self.engine != "vosk" else self.vosk_model,
                "lang": self.lang, "error": self.error,
                "hint": "" if available else
                ("Установите движок: pip install -r requirements-stt.txt "
                 "(или укажите STT_VOSK_MODEL) и перезапустите сервер.")}

    # ---------- движки ----------

    @staticmethod
    def _has(module: str) -> bool:
        import importlib.util
        return importlib.util.find_spec(module) is not None

    def _pick(self) -> str:
        if self.requested not in ("auto", ""):
            return self.requested
        for name, module in (("faster-whisper", "faster_whisper"), ("vosk", "vosk"),
                             ("whisper", "whisper")):
            if self._has(module):
                return name
        return ""

    def _load(self) -> None:
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            engine = self._pick()
            if not engine:
                self.error = ("Распознавание речи не установлено: pip install -r requirements-stt.txt "
                              "или задайте STT_VOSK_MODEL")
                raise STTError(self.error)
            try:
                if engine == "faster-whisper":
                    from faster_whisper import WhisperModel
                    # Модель качаем в каталог проекта: пользовательский кэш HF
                    # может быть недоступен на запись.
                    download_root = os.path.join(self.data_dir, "stt")
                    os.makedirs(download_root, exist_ok=True)
                    self._model = WhisperModel(self.model_name, device=self.device,
                                               compute_type=self.compute_type,
                                               download_root=download_root)
                elif engine == "vosk":
                    import vosk
                    if not self.vosk_model or not os.path.isdir(self.vosk_model):
                        self.error = "STT_VOSK_MODEL: укажите каталог скачанной модели Vosk"
                        raise STTError(self.error)
                    self._model = vosk.Model(self.vosk_model)
                elif engine == "whisper":
                    import whisper
                    self._model = whisper.load_model(self.model_name, device=self.device)
                else:
                    self.error = f"неизвестный STT_ENGINE={engine!r}: auto, faster-whisper, vosk или whisper"
                    raise STTError(self.error)
            except STTError:
                raise
            except Exception as exc:                      # noqa: BLE001 — нет модели/пакета/памяти
                self.error = f"{engine}: {exc}"
                raise STTError(self.error) from exc
            self._engine = engine
            self.error = ""

    # ---------- распознавание ----------

    def transcribe(self, wav_bytes: bytes, lang: str = "") -> dict:
        if not wav_bytes:
            raise STTError("пустой звук")
        if len(wav_bytes) > MAX_AUDIO_BYTES:
            raise STTError(f"звук больше {MAX_AUDIO_BYTES} байт")
        arr, rate = wav_to_pcm(wav_bytes)
        if arr.size == 0:
            raise STTError("пустой звук")
        if arr.size / max(1, rate) > MAX_SECONDS:
            raise STTError(f"слишком длинная запись: больше {MAX_SECONDS} секунд")
        pcm = resample(arr, rate)
        self._load()
        language = (lang or self.lang).strip() or "ru"
        try:
            if self.engine == "faster-whisper":
                segments, info = self._model.transcribe(
                    pcm, language=language, vad_filter=True, beam_size=1,
                    condition_on_previous_text=False, without_timestamps=True,
                    temperature=0.0)
                text = " ".join(s.text.strip() for s in segments if s.text.strip())
            elif self.engine == "vosk":
                import json
                import vosk
                rec = vosk.KaldiRecognizer(self._model, TARGET_RATE)
                # Vosk ждёт 16-бит PCM, у нас float32 в [-1, 1].
                rec.AcceptWaveform((np.clip(pcm, -1, 1) * 32767).astype("<i2").tobytes())
                text = str(json.loads(rec.FinalResult()).get("text") or "")
            else:
                out = self._model.transcribe(pcm, language=language)
                text = str(out.get("text") or "")
        except Exception as exc:                          # noqa: BLE001 — сбой движка = ошибка инструмента
            self.error = f"{self.engine}: {exc}"
            raise STTError(self.error) from exc
        text = " ".join(text.split())
        if not text:
            return {"status": "empty", "text": "", "engine": self.engine, "lang": language}
        self.error = ""
        return {"status": "ok", "text": text, "engine": self.engine, "lang": language}


def make_stt(env: dict, data_dir: str) -> LocalSTT:
    return LocalSTT(env, data_dir)
