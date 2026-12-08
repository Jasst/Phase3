# -*- coding: utf-8 -*-
"""Озвучка ответов: Silero TTS, полностью локально (CPU или GPU).

Что здесь:
  clean_for_speech   — убирает то, что нельзя читать вслух: код, таблицы, ссылки, разметку.
  split_segments     — режет текст на фразы: каждая озвучивается отдельно, пока генерация продолжается.
  pcm_to_wav         — упаковывает звук в WAV (браузер проигрывает напрямую).
  SileroTTS          — ленивая загрузка модели из файла SILERO_MODEL_PATH и синтез.

Модель: русский чекпойнт v4_ru (файл .pt). Скачать вручную с models.silero.ai или включить
SILERO_AUTODOWNLOAD=1 — тогда файл возьмётся один раз при первом обращении.
"""
from __future__ import annotations

import io
import inspect
import os
import re
import threading
import urllib.request
import wave
from collections import OrderedDict
from typing import List, Optional

import numpy as np

SAMPLE_RATE = 48000
SPEAKERS_RU = ("aidar", "baya", "kseniya", "xenia", "eugene")
DEFAULT_SPEAKER = "xenia"
# Silero v5 звучит заметно живее v4 (ударения в омографах, больше данных),
# поэтому при пустом SILERO_MODEL_PATH сначала ищем v5, затем v4.
SILERO_MODEL_NAMES = ("v5_ru.pt", "v4_ru.pt")
# Подписи и короткие фразы для прослушивания в выпадающем списке голосов.
VOICE_INFO = {
    "aidar": {"label": "Айдар", "description": "низкий мужской",
              "preview": "Привет! Это Айдар. Мой голос низкий и спокойный."},
    "baya": {"label": "Бая", "description": "мягкий женский",
             "preview": "Привет! Это Бая. Мой голос мягкий и тёплый."},
    "kseniya": {"label": "Ксения", "description": "ровный женский",
                "preview": "Привет! Это Ксения. Мой голос ясный и ровный."},
    "xenia": {"label": "Ксения 2", "description": "живой женский",
              "preview": "Привет! Это Ксения. Мой голос звонкий и выразительный."},
    "eugene": {"label": "Евгений", "description": "мужской",
               "preview": "Привет! Это Евгений. Мой голос уверенный и глубокий."},
}
MODEL_URL = "https://models.silero.ai/models/tts/ru/v4_ru.pt"
MAX_SEGMENT = 240          # символов на одну фразу: короче — быстрее первая озвучка
MAX_TEXT = 6000            # потолок на весь ответ


class TTSError(RuntimeError):
    """Озвучка недоступна: выключена, модель не найдена или не загрузилась."""


def voice_list() -> List[dict]:
    """Голоса для интерфейса: id, подпись, описание и фраза-пример."""
    return [{"id": v, **VOICE_INFO.get(v, {"label": v, "description": "", "preview": ""})}
            for v in SPEAKERS_RU]


def detect_language(text: str, default: str = "ru") -> str:
    """Грубая проверка: если латинских букв заметно больше кириллических — en, иначе default."""
    cyr = sum(1 for ch in text if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    lat = sum(1 for ch in text if "a" <= ch.lower() <= "z")
    return "en" if lat > 2 * cyr and lat >= 10 else default


def make_tts(env: dict, data_dir: str):
    """Движок озвучки по TTS_ENGINE: piper (по умолчанию), silero или xtts.

    piper работает без torch; silero и xtts используют установленный torch (CPU достаточно).
    Пакеты и настройки описаны в docs/TTS.md.
    """
    engine = str(env.get("TTS_ENGINE") or "piper").strip().lower()
    if engine == "piper":
        from .tts_piper import PiperTTS
        return PiperTTS(env, data_dir)
    if engine == "silero":
        return SileroTTS(env, data_dir)
    if engine in ("xtts", "coqui", "coqui-xtts"):
        from .tts_xtts import XTTSTTS
        return XTTSTTS(env, data_dir)
    raise ValueError(f"неизвестный TTS_ENGINE={engine!r}: используйте piper, silero или xtts")


def normalize_speaker(value=None, default=None) -> str:
    """Проверить голос из запроса. Пустое значение = голос по умолчанию."""
    raw = str(value or "").strip().lower()
    if not raw:
        return default or DEFAULT_SPEAKER
    if raw not in SPEAKERS_RU:
        raise ValueError(f"неизвестный голос {raw!r}. Доступны: {', '.join(SPEAKERS_RU)}")
    return raw


# ---------- текст для речи ----------

_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_TABLE_LINE = re.compile(r"^\s*\|.*\|\s*$", re.M)
_HEADER_MARK = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_MARKS = re.compile(r"[*_~>|]+")
_TOOL_NOTE = re.compile(r"\[инструменты:[^\]]*\]\s*\(\w+\)")
_TOOL_BLOCK = re.compile(r"<(tool_call|tool_result)\b[^>]*>.*?</\1>", re.S | re.I)
_TOOL_TAG = re.compile(r"</?(?:tool_call|tool_result|tool|function_call)\b[^>]*>", re.I)
_OPEN_FENCE = re.compile(r"```.*$", re.S)
_SOURCE_REF = re.compile(r"\[\d+\]")
# Silero молча пропускает цифры. Нормализуем их в слова до отправки в модель.
_NUMBER_RE = re.compile(
    r"(?<![\d_])(?<![\d_][.,])[-+]?[0-9]+(?:[.,][0-9]+)?(?![\d_])(?!\.[0-9])"
)
_VERSION_RE = re.compile(r"(?<![\d_])[0-9]+(?:\.[0-9]+){2,}(?![\d_])")
_TIME_RE = re.compile(r"(?<!\d)([0-9]{1,2}):([0-9]{2})(?!\d)")
_DIGIT_WORDS_RU = ("ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять")
# Знаки, которые Silero не произнесёт как слова.
_SYMBOLS = (("%", " процентов"), ("₽", " рублей"), ("&", " и "), ("№", "номер "))
# Пиктограммы и служебные стрелки вслух не нужны: они только сбивают интонацию.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF"
    "\u2190-\u21FF\u2B00-\u2BFF\uFE0F\u200D]+"
)
_BULLET = re.compile(r"^\s*[•·▪◦‣∙]\s*", re.M)
# Частые сокращения: живая речь произносит их словами, а не буквами.
_SPEECH_FIXES = (
    (re.compile(r"\bт\.\s*д\.", re.I), "так далее"),
    (re.compile(r"\bт\.\s*п\.", re.I), "тому подобное"),
    (re.compile(r"\bт\.\s*е\.", re.I), "то есть"),
    (re.compile(r"\bт\.\s*к\.", re.I), "так как"),
    (re.compile(r"\bдр\.", re.I), "другие"),
    (re.compile(r"\bим\.", re.I), "имени"),
    (re.compile(r"\bул\.", re.I), "улица"),
    (re.compile(r"\bруб\.", re.I), "рублей"),
    (re.compile(r"\bкоп\.", re.I), "копеек"),
    (re.compile(r"\bмлн\b", re.I), "миллионов"),
    (re.compile(r"\bмлрд\b", re.I), "миллиардов"),
    (re.compile(r"\bтыс\.", re.I), "тысяч"),
    (re.compile(r"(\d{4})\s*г\.", re.I), r"\1 года"),
    (re.compile(r"\bг\.\s*([А-ЯЁA-Z])"), r"город \1"),
)
# Паузы для естественной интонации: тире, двоеточие и точка с запятой
# превращаются в запятые, а не читаются как знаки. Двоеточие между цифрами
# (12:30) не трогаем — это время, а не пауза.
_PAUSE_MARKS = re.compile(
    r"\s*[—–]\s*|(?<=[^\s])\s*;\s*|(?<!\d)(?<!\d\s)\s*:\s*(?!\d)(?!\s*\d)")


def _pause_repl(m) -> str:
    """Тире и точка с запятой — пауза; двоеточие перед заглавной — конец фразы."""
    if ":" in m.group(0):
        tail = m.string[m.end():].lstrip()
        if tail[:1].isupper():
            return ". "
    return ", "


def _fallback_digit_words(text: str) -> str:
    """Минимальный fallback без num2words: по крайней мере не теряем цифры."""
    prefix = ""
    if text[:1] in ("-", "+"):
        prefix = "минус " if text[0] == "-" else "плюс "
        text = text[1:]
    return prefix + " ".join(_DIGIT_WORDS_RU[int(ch)] for ch in text if ch in "0123456789")


def _number_to_words(raw: str) -> str:
    """Число → русские слова; лидирующие нули читаем по цифрам (коды, номера)."""
    prefix = ""
    number = raw
    if number[:1] in ("-", "+"):
        prefix = "минус " if number[0] == "-" else "плюс "
        number = number[1:]
    if not number:
        return raw

    try:
        from num2words import num2words
    except ImportError:
        return _fallback_digit_words(raw)

    # 007, 0123 как номер/код: «ноль ноль семь», а не «семь».
    # Обычные лидирующие нули целого числа не меняют его значение, но для произношения
    # лучше сохранить написанные цифры. num2words применяем к обычным числам.
    if number.startswith("0") and len(number) > 1 and number.isdigit():
        return prefix + " ".join(_DIGIT_WORDS_RU[int(ch)] for ch in number)

    try:
        if "," in number or "." in number:
            # num2words принимает Decimal, не теряем лишние знаки через float.
            from decimal import Decimal
            value = Decimal(number.replace(",", "."))
            spoken = num2words(value, lang="ru")
        else:
            spoken = num2words(int(number), lang="ru")
    except (ValueError, ArithmeticError):
        return _fallback_digit_words(raw)
    return prefix + str(spoken)


def _version_to_words(m) -> str:
    return " точка ".join(_number_to_words(part) for part in m.group(0).split("."))


def _time_to_words(m) -> str:
    hour = _number_to_words(str(int(m.group(1))))
    minute = _number_to_words(m.group(2))
    return hour + " " + minute


def _expand_numbers(text: str) -> str:
    """Разворачивает цифры в слова; цифры внутри уже удалённого кода/ссылок сюда не попадают."""
    text = _TIME_RE.sub(_time_to_words, text)
    text = _VERSION_RE.sub(_version_to_words, text)
    return _NUMBER_RE.sub(lambda m: _number_to_words(m.group(0)), text)


def clean_for_speech(text: str) -> str:
    """Оставляет только текст, который осмысленно читать вслух.

    Кроме разметки приводит текст к «речевой» форме: сокращения раскрываются,
    тире и двоеточия становятся паузами, эмодзи убираются. Так синтезатор
    читает фразу слитнее и с естественной интонацией.
    """
    t = str(text or "")[:MAX_TEXT * 2]
    t = _CODE_BLOCK.sub(" ", t)
    # Оборванный стримом код и служебные теги инструментов вслух не читаются.
    t = _TOOL_BLOCK.sub(" ", t)
    t = _OPEN_FENCE.sub(" ", t)
    t = _IMAGE.sub(" ", t)
    t = _INLINE_CODE.sub(r"\1", t)
    t = _LINK.sub(r"\1", t)
    t = _URL.sub(" ", t)
    t = _TABLE_LINE.sub(" ", t)
    t = _HEADER_MARK.sub("", t)
    t = _TOOL_NOTE.sub(" ", t)
    t = _TOOL_TAG.sub(" ", t)
    t = _SOURCE_REF.sub("", t)          # [1], [2] — номера источников
    t = _EMOJI.sub(" ", t)
    t = _BULLET.sub("", t)
    for pattern, spoken in _SPEECH_FIXES:
        t = pattern.sub(spoken, t)
    t = _MARKS.sub(" ", t)
    # Время «9 : 00» и «12:30» читается слитно, без паузы посреди чисел.
    t = re.sub(r"(?<=\d)\s*:\s*(?=\d)", ":", t)
    t = _PAUSE_MARKS.sub(_pause_repl, t)
    for sym, spoken in _SYMBOLS:
        t = t.replace(sym, spoken)
    # «...» синтезатор иногда читает как отдельные точки — используем многоточие.
    t = t.replace("...", "…")
    t = re.sub(r"\s+", " ", t)
    # Пробелы перед знаками и двойные запятые после замены тире/двоеточий.
    t = re.sub(r"\s+([,!.?…])", r"\1", t)
    t = re.sub(r",\s*,+", ",", t)
    t = re.sub(r"([,!.?…])(?=[А-Яа-яЁёA-Za-z])", r"\1 ", t)
    t = t.strip(" ,")
    # Завершённая интонация: синтезатор не «обрывает» последнюю фразу.
    if t and t[-1] not in ".!?…":
        t += "."
    return t[:MAX_TEXT]


_SENT_END = re.compile(r"(?<=[.!?…])\s+")


def split_segments(text: str, max_len: int = MAX_SEGMENT) -> List[str]:
    """Фразы для поочерёдной озвучки. Короткие склеиваются, длинные режутся по запятым и пробелам."""
    clean = clean_for_speech(text)
    if not clean:
        return []
    pieces: List[str] = []
    for sent in _SENT_END.split(clean):
        sent = sent.strip()
        if not sent:
            continue
        while len(sent) > max_len:
            cut = max(sent.rfind(", ", 0, max_len), sent.rfind(" ", 0, max_len))
            if cut < max_len // 3:
                cut = max_len
            pieces.append(sent[:cut].strip(" ,"))
            sent = sent[cut:].strip(" ,")
        if sent:
            pieces.append(sent)
    # склейка слишком коротких фраз (например «Да.»), чтобы не плодить запросов
    merged: List[str] = []
    for p in pieces:
        if merged and len(merged[-1]) < 40 and len(merged[-1]) + len(p) + 1 <= max_len:
            merged[-1] = merged[-1] + " " + p
        else:
            merged.append(p)
    return merged


# ---------- WAV ----------

def pcm_to_wav(samples, rate: int = SAMPLE_RATE) -> bytes:
    """Float-сэмплы в диапазоне [-1, 1] → 16-бит mono WAV.

    Пики выше 1 сначала нормируются: жёсткий клип даёт хрип, а не громкость.
    """
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 0.95:
        arr = arr * (0.95 / peak)
    arr = np.clip(arr, -1.0, 1.0)
    pcm = (arr * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def default_model_path(data_dir: str) -> str:
    """Лучшая доступная модель Silero в каталоге данных.

    v5_ru.pt звучит живее и умеет ударения в омографах; если её нет,
    остаётся v4_ru.pt — прежнее поведение.
    """
    tts_dir = os.path.join(data_dir, "tts")
    for name in SILERO_MODEL_NAMES:
        path = os.path.join(tts_dir, name)
        if os.path.isfile(path):
            return path
    return os.path.join(tts_dir, SILERO_MODEL_NAMES[-1])


# ---------- кэш готовых фраз ----------

class TTSCache:
    """Небольшой LRU-кэш WAV для повторяющихся фраз.

    В голосовом режиме часто звучат «Да.», «Готово.», «Слушаю.» и другие
    короткие реплики. Синтез на CPU занимает заметное время, поэтому готовый
    звук выгодно держать в памяти. Ограничение по размеру защищает от роста
    памяти на длинных ответах.
    """

    def __init__(self, max_items: int = 64, max_bytes: int = 24 * 1024 * 1024):
        self.max_items = max(1, int(max_items))
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self._items: "OrderedDict[tuple, bytes]" = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Optional[bytes]:
        with self._lock:
            data = self._items.get(key)
            if data is None:
                return None
            self._items.move_to_end(key)
            return data

    def put(self, key: tuple, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old)
            self._items[key] = data
            self._bytes += len(data)
            while len(self._items) > self.max_items or self._bytes > self.max_bytes:
                _, removed = self._items.popitem(last=False)
                self._bytes -= len(removed)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0


# ---------- Silero ----------

class SileroTTS:
    """Одна модель на процесс. Загрузка ленивая и под замком: первый запрос грузит, остальные ждут."""

    def __init__(self, env: dict, data_dir: str):
        self.enabled = str(env.get("SILERO_ENABLED", "0")).strip() == "1"
        try:
            self.speaker = normalize_speaker(env.get("SILERO_SPEAKER"), DEFAULT_SPEAKER)
        except ValueError:
            self.speaker = DEFAULT_SPEAKER
        self.device = str(env.get("SILERO_DEVICE", "cpu")).strip() or "cpu"
        self.autodownload = str(env.get("SILERO_AUTODOWNLOAD", "0")).strip() == "1"
        self.model_path = (env.get("SILERO_MODEL_PATH") or "").strip() or \
            default_model_path(data_dir)
        self._model = None
        self._homograph_support = None
        self._lock = threading.Lock()
        self.error = ""

    # ----- состояние -----

    engine = "silero"

    def normalize_speaker(self, value=None) -> str:
        return normalize_speaker(value, self.speaker)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def reset_error(self) -> None:
        """Сбросить старую ошибку: зависимость или модель могли починить без перезапуска сервера."""
        self.error = ""

    def warmup(self) -> bool:
        """Загрузить модель заранее, чтобы первая фраза не ждала веса.

        Возвращает True, если загрузка запущена или модель уже готова.
        """
        if self.ready:
            return True
        if not self.enabled:
            return False
        if not (os.path.isfile(self.model_path) or self.autodownload):
            return False
        if getattr(self, "_warm_thread", None) and self._warm_thread.is_alive():
            return True

        def run() -> None:
            try:
                self.load()
            except TTSError:
                pass                       # причина уже в self.error
            except Exception as exc:       # прогревание не должно ронять поток
                self.error = "не удалось загрузить Silero: " + str(exc)

        self._warm_thread = threading.Thread(target=run, name="tts-warmup", daemon=True)
        self._warm_thread.start()
        return True

    def status(self) -> dict:
        model_exists = os.path.isfile(self.model_path)
        return {"enabled": self.enabled, "ready": self.ready, "speaker": self.speaker,
                "engine": self.engine, "device": self.device, "model_path": self.model_path,
                "model_exists": model_exists, "autodownload": self.autodownload,
                "voices": voice_list(),
                # ready=false до первого синтеза (модель грузится лениво) — это не отказ сервера
                "available": self.enabled and not self.error and (model_exists or self.autodownload),
                "error": self.error}

    # ----- загрузка -----

    def _fetch_model(self) -> None:
        os.makedirs(os.path.dirname(self.model_path) or ".", exist_ok=True)
        tmp = self.model_path + ".part"
        with urllib.request.urlopen(MODEL_URL, timeout=120) as resp, open(tmp, "wb") as out:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(tmp, self.model_path)

    def load(self):
        """Возвращает модель или бросает TTSError. Повторная попытка возможна после ошибки."""
        if not self.enabled:
            raise TTSError("озвучка выключена (SILERO_ENABLED=1 включает её)")
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                if not os.path.isfile(self.model_path):
                    if not self.autodownload:
                        raise TTSError(f"файл модели не найден: {self.model_path}. "
                                       f"Скачайте {MODEL_URL} или включите SILERO_AUTODOWNLOAD=1")
                    self._fetch_model()
                import torch  # импорт тяжёлый, поэтому только при первом запросе
                importer = torch.package.PackageImporter(self.model_path)
                model = importer.load_pickle("tts_models", "model")
                model.to(torch.device(self.device))
                self._model = model
                self.error = ""
                return model
            except TTSError as exc:
                self.error = str(exc)
                raise
            except Exception as exc:              # noqa: BLE001 — любая ошибка загрузки → статус, не падение
                self.error = f"не удалось загрузить Silero: {exc}"
                raise TTSError(self.error) from exc

    # ----- синтез -----

    @staticmethod
    def _supports_homographs(model) -> bool:
        """v5 принимает флаги омографов, v4 — нет. Смотрим сигнатуру, а не имя файла."""
        try:
            params = inspect.signature(model.apply_tts).parameters
        except (TypeError, ValueError):
            return False
        return "put_stress_homo" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    def synth(self, text: str, speaker: str | None = None) -> bytes:
        """WAV для одной фразы. Голос можно передать в запросе — он не меняет общий self.speaker."""
        clean = _expand_numbers(clean_for_speech(text))
        if not clean:
            raise TTSError("нечего озвучивать")
        voice = normalize_speaker(speaker, self.speaker)  # неизвестный голос → ValueError → 400
        model = self.load()
        with self._lock:
            try:
                if self._homograph_support is None:
                    self._homograph_support = self._supports_homographs(model)
                extra = ({"put_stress_homo": True, "put_yo_homo": True}
                         if self._homograph_support else {})
                # put_accent — расстановка ударений, put_yo — восстановление «ё» (параметры apply_tts
                # Silero). В v5 добавляются флаги омографов; v4 их не принимает.
                audio = model.apply_tts(text=clean[:MAX_SEGMENT * 2], speaker=voice,
                                        sample_rate=SAMPLE_RATE, put_accent=True, put_yo=True,
                                        **extra)
            except Exception as exc:              # noqa: BLE001 — ошибка синтеза → 503, а не 500
                self.error = f"не удалось синтезировать речь: {exc}"
                raise TTSError(self.error) from exc
        if hasattr(audio, "detach"):              # torch.Tensor
            audio = audio.detach().cpu().numpy()
        return pcm_to_wav(audio, SAMPLE_RATE)
