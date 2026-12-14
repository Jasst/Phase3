# -*- coding: utf-8 -*-
"""Экстракция фактов (M2 брифа) без GBNF: промпт + строгая валидация ответа.

Ожидаемый JSON:
  {"entities": [{"name": str, "type": str}],
   "facts": [{"s": str, "r": str, "o": str, "evidence": str, "conf": number}]}

Факт принимается только если его evidence удаётся привязать к исходному тексту.
Сначала ищется дословное совпадение; затем допускается мягкое выравнивание по
пробелам/кавычкам/регистру, но span всегда указывает на исходный текст (I1).
Невалидные факты отбрасываются с причиной, остальные сохраняются.
Если JSON не разбирается — ExtractionError, и вызывающий код сохраняет только документ (I8).
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from .noise import noise_reason

ENTITY_TYPES = ("person", "animal", "object", "place", "organization", "concept", "other")

PROMPT = """Извлеки устойчивые факты из текста. Верни ТОЛЬКО JSON без пояснений и без markdown.
Схема:
{"entities": [{"name": "строка", "type": one of ["person","animal","object","place","organization","concept","other"]}],
 "facts": [{"s": "субъект", "r": "отношение (короткая связка/глагол, можно snake_case)", "o": "объект", "evidence": "точная цитата из текста", "conf": число от 0 до 1}]}
Правила:
- evidence должна быть короткой точной подстрокой исходного текста (лучше 3-20 слов).
- Не выдумывай факты. Не записывай приветствия, намерения, вопросы, служебные слова, догадки.
- Один факт = одно устойчивое утверждение. Не дублируй одно и то же разными словами.
- Местоимения («он», «она», «оно», «они», «это») раскрывай по ближайшему названному
  объекту в тексте; в s и o — только имена/названия, не местоимения.
- r — короткое отношение в snake_case без пробелов: «работает_в», «лежит_на», «любит».
  Не пиши в r целое предложение и не добавляй отрицание, которого нет в evidence.
- Если фактов нет, верни {"entities": [], "facts": []}.

Текст:
"""


class ExtractionError(RuntimeError):
    pass


def _json_from_reasoning(raw: str) -> Optional[str]:
    """Достать сбалансированный JSON-объект из текста reasoning_content.

    Некоторые reasoning-модели кладут ответ в рассуждение, даже когда thinking
    формально выключен. Возвращаем первый объект с полем facts (или любой первый
    объект), чтобы не терять документ только из-за расположения JSON.
    """
    best = None
    for start, ch in enumerate(raw):
        if ch != "{":
            continue
        depth = 0
        in_string = False
        escaped = False
        for pos in range(start, len(raw)):
            c = raw[pos]
            if in_string:
                if escaped:
                    escaped = False
                elif c == "\\":
                    escaped = True
                elif c == '"':
                    in_string = False
                continue
            if c == '"':
                in_string = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    candidate = raw[start:pos + 1]
                    try:
                        obj = json.loads(candidate)
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        if "facts" in obj:
                            return candidate
                        if best is None:
                            best = candidate
                    break
    return best


def build_prompt(text: str, speaker: Optional[str] = None) -> str:
    head = PROMPT
    if speaker:
        head = (f"Говорящий в тексте — {speaker}. Слова «я», «меня», «мне», «мой» означают {speaker}: "
                f"в поле s и o используй имя «{speaker}», а не местоимение.\n") + head
    return head + text


def _strip_fences(raw: str) -> str:
    raw = (raw or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    return m.group(1).strip() if m else raw


def _norm_evidence(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = (text.replace("\u00a0", " ").replace("ё", "е").replace("Ё", "Е")
            .replace("“", '"').replace("”", '"').replace("„", '"').replace("«", '"').replace("»", '"')
            .replace("’", "'").replace("‘", "'").replace("—", "-").replace("–", "-"))
    text = re.sub(r"\s+", " ", text).strip().lower()
    return text


def locate_evidence(text: str, evidence: str) -> Optional[Tuple[int, int, str, str]]:
    """Найти evidence в исходном тексте и вернуть (start, end, matched_text, mode).

    span всегда указывает на исходный text. Мягкое сравнение разрешено только для
    пробелов/кавычек/регистра/типографики; при неуверенности возвращается None.
    """
    if not isinstance(evidence, str):
        return None
    ev = evidence.strip()
    if not ev or not text:
        return None
    pos = text.find(ev)
    if pos >= 0:
        return pos, pos + len(ev), ev, "exact"

    norm_text = _norm_evidence(text)
    norm_ev = _norm_evidence(ev)
    if not norm_ev:
        return None
    pos_norm = norm_text.find(norm_ev)
    if pos_norm < 0:
        compact_text = norm_text.replace(" ", "")
        compact_ev = norm_ev.replace(" ", "")
        if len(compact_ev) < 12:
            return None
        pos_compact = compact_text.find(compact_ev)
        if pos_compact < 0:
            return None
        # восстановим приблизительный span через окно в исходном тексте
        approx = max(0, pos_compact - 8)
        window = text[approx: approx + max(len(ev) * 3, 64)]
        wnorm = _norm_evidence(window)
        wpos = wnorm.find(norm_ev)
        if wpos < 0:
            return None
        # грубое отображение: взять исходный срез с тем же числом символов вокруг найденного окна
        start = approx
        end = min(len(text), approx + len(ev))
        matched = text[start:end]
        if _norm_evidence(matched) != norm_ev:
            # fallback: скан по окнам
            for i in range(max(0, approx - 20), min(len(text), approx + 20)):
                cand = text[i:i + len(ev)]
                if _norm_evidence(cand) == norm_ev:
                    return i, i + len(ev), cand, "normalized_compact"
            return None
        return start, end, matched, "normalized_compact"

    # Отобразить позицию из нормализованного текста обратно в исходный.
    # Строим карту нормализованных индексов к исходным.
    norm_chars = []
    orig_idx = []
    last_space = False
    for i, ch in enumerate(unicodedata.normalize("NFKC", text)):
        ch = (ch.replace("\u00a0", " ").replace("ё", "е").replace("Ё", "Е")
              .replace("“", '"').replace("”", '"').replace("„", '"').replace("«", '"').replace("»", '"')
              .replace("’", "'").replace("‘", "'").replace("—", "-").replace("–", "-"))
        for c in ch:
            if c.isspace():
                if not last_space:
                    norm_chars.append(" ")
                    orig_idx.append(i)
                    last_space = True
            else:
                norm_chars.append(c.lower())
                orig_idx.append(i)
                last_space = False
    norm_built = "".join(norm_chars).strip()
    # при strip могли уйти крайние пробелы - найти с учётом этого
    lead = len("".join(norm_chars)) - len("".join(norm_chars).lstrip())
    pos_norm2 = norm_built.find(norm_ev)
    if pos_norm2 < 0 or not orig_idx:
        return None
    left_n = lead + pos_norm2
    right_n = left_n + len(norm_ev) - 1
    if left_n >= len(orig_idx) or right_n >= len(orig_idx):
        return None
    start = orig_idx[left_n]
    end = orig_idx[right_n] + 1
    matched = text[start:end]
    if not matched.strip():
        return None
    # защищаемся от слишком далёкого совпадения
    if abs(len(matched) - len(ev)) > max(8, len(ev) // 2):
        # попробуем точнее расширить/сузить вокруг start
        window = text[max(0, start - 4): min(len(text), start + len(ev) + 8)]
        wnorm = _norm_evidence(window)
        if norm_ev in wnorm:
            base = max(0, start - 4)
            for delta in range(0, 9):
                for s in range(max(0, start - delta), min(len(text), start + delta + 1)):
                    cand = text[s:s + len(ev)]
                    if _norm_evidence(cand) == norm_ev:
                        return s, s + len(ev), cand, "normalized"
    return start, end, matched, "normalized"


def _clean_relation(raw: str) -> str:
    """Привести отношение к snake_case: «лежит на» → «лежит_на», убрать пунктуацию."""
    r = (raw or "").strip().lower()
    r = re.sub(r"[\s\-–—]+", "_", r)
    r = re.sub(r"[^\w]+", "_", r, flags=re.UNICODE)
    return re.sub(r"_+", "_", r).strip("_")


def parse_extraction(raw: str, text: str) -> Dict[str, List[dict]]:
    """Разобрать и провалидировать ответ модели относительно исходного текста."""
    try:
        data = json.loads(_strip_fences(raw))
    except ValueError as exc:
        raise ExtractionError(f"ответ не является JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ExtractionError("корень ответа должен быть объектом")

    entities = []
    for e in data.get("entities") or []:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not e["name"].strip():
            continue
        if noise_reason(e["name"]):                 # шум не становится даже кандидатом в узел
            continue
        etype = e.get("type") if e.get("type") in ENTITY_TYPES else "other"
        entities.append({"name": e["name"].strip(), "type": etype})

    facts = []
    dropped = []
    seen = set()
    for f in data.get("facts") or []:
        if not isinstance(f, dict):
            dropped.append({"reason": "invalid_item"})
            continue
        s, r, o, ev = (f.get(k) for k in ("s", "r", "o", "evidence"))
        if not all(isinstance(x, str) and x.strip() for x in (s, r, o, ev)):
            dropped.append({"reason": "missing_fields", "fact": {"s": s, "r": r, "o": o}})
            continue
        s, r, o, ev = s.strip(), _clean_relation(r), o.strip(), ev.strip()
        if not r or len(r) > 64 or len(r.split("_")) > 8:
            dropped.append({"reason": "bad_relation", "fact": {"s": s, "r": r, "o": o}})
            continue
        reason = noise_reason(s) or noise_reason(o)
        if reason:
            dropped.append({"reason": "noise", "noise_reason": reason, "fact": {"s": s, "r": r, "o": o}})
            continue
        loc = locate_evidence(text, ev)
        if loc is None:
            dropped.append({"reason": "evidence_not_found", "fact": {"s": s, "r": r, "o": o, "evidence": ev}})
            continue
        start, end, matched, mode = loc
        conf = f.get("conf", 0.5)
        if not isinstance(conf, (int, float)) or isinstance(conf, bool):
            conf = 0.5
        conf = min(1.0, max(0.0, float(conf)))
        key = (_norm_evidence(s), _norm_evidence(r), _norm_evidence(o), start, end)
        if key in seen:
            dropped.append({"reason": "duplicate", "fact": {"s": s, "r": r, "o": o}})
            continue
        seen.add(key)
        facts.append({"s": s, "r": r, "o": o, "evidence": matched, "evidence_mode": mode,
                      "span": [start, end], "conf": conf})
    return {"entities": entities, "facts": facts, "dropped": dropped}


def make_extractor(llm_call: Callable[[str], str], speaker: Optional[str] = None
                   ) -> Callable[[str], Dict[str, List[dict]]]:
    """Собрать экстрактор: промпт → вызов модели → валидация. Одна повторная попытка при ошибке формата.

    speaker — имя пользователя: без него «я» в тексте превращается в субъект «я», и факт не находится по имени.
    """
    def extract(text: str) -> Dict[str, List[dict]]:
        last_err = None
        for attempt in range(2):
            prompt = build_prompt(text, speaker)
            if attempt and last_err:
                prompt += ("\n\nПредыдущий ответ был некорректным: " + str(last_err) +
                          "\nНе используй рассуждения (thinking/reasoning): верни только валидный "
                          "JSON по схеме в content.")
            raw = llm_call(prompt)
            try:
                return parse_extraction(raw, text)
            except ExtractionError as exc:
                last_err = exc
        raise ExtractionError(str(last_err))
    return extract


def _chunk_text(text: str, max_chars: int = 1800, overlap: int = 120) -> List[Tuple[int, str]]:
    if len(text) <= max_chars:
        return [(0, text)]
    chunks = []
    start = 0
    n = len(text)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            nl = text.rfind("\n", start + max_chars // 2, end)
            dot = text.rfind(". ", start + max_chars // 2, end)
            cut = max(nl, dot)
            if cut > start:
                end = cut + 1
        chunk = text[start:end]
        if chunk.strip():
            chunks.append((start, chunk))
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks or [(0, text)]


def extract_facts(text: str, llm_call: Callable[[str], str], speaker: Optional[str] = None,
                  chunk_chars: int = 1800) -> Dict[str, List[dict]]:
    """Экстракция с чанкингом для длинных текстов и дедупликацией фактов.

    Возвращает entities/facts/dropped/chunks. Span фактов — глобальные координаты в исходном тексте.
    """
    if not text or not text.strip():
        return {"entities": [], "facts": [], "dropped": [], "chunks": 0}
    chunks = _chunk_text(text, max_chars=chunk_chars) if len(text) > chunk_chars else [(0, text)]
    extractor = make_extractor(llm_call, speaker=speaker)
    entities: List[dict] = []
    facts: List[dict] = []
    dropped: List[dict] = []
    seen_entities = set()
    seen_facts = set()
    for offset, chunk in chunks:
        try:
            out = extractor(chunk)
        except ExtractionError as exc:
            dropped.append({"reason": "chunk_extraction_failed", "offset": offset, "error": str(exc)})
            continue
        for e in out.get("entities") or []:
            key = (_norm_evidence(e.get("name", "")), e.get("type", "other"))
            if key in seen_entities or not key[0]:
                continue
            seen_entities.add(key)
            entities.append(e)
        for f in out.get("facts") or []:
            span = f.get("span") or [0, 0]
            gstart = int(span[0]) + offset
            gend = int(span[1]) + offset
            gstart = max(0, min(len(text), gstart))
            gend = max(0, min(len(text), gend))
            evidence = text[gstart:gend] if gend > gstart else f.get("evidence", "")
            key = (_norm_evidence(f.get("s", "")), _norm_evidence(f.get("r", "")),
                   _norm_evidence(f.get("o", "")), gstart, gend)
            if key in seen_facts:
                dropped.append({"reason": "duplicate_global", "fact": {"s": f.get("s"), "r": f.get("r"), "o": f.get("o")}})
                continue
            seen_facts.add(key)
            nf = dict(f)
            nf["evidence"] = evidence
            nf["span"] = [gstart, gend]
            facts.append(nf)
        for d in out.get("dropped") or []:
            item = dict(d)
            item["offset"] = offset
            dropped.append(item)
    return {"entities": entities, "facts": facts, "dropped": dropped, "chunks": len(chunks)}


def openai_chat_caller(base_url: str, model: str, timeout: float = 120.0,
                       temperature: float = 0.0, max_tokens: int = 1024,
                       extra_body: Optional[Dict[str, object]] = None,
                       response_format: Optional[Dict[str, object]] = None
                       ) -> Callable[[str], str]:
    """Вызов /chat/completions без стрима. temperature=0 — детерминированная экстракция.

    extra_body — дополнительные поля запроса (например, отключение reasoning/thinking
    для экстракции); response_format — ограничение вывода JSON (json_object/json_schema).
    При HTTP 400/422 поля откатываются по одному: сначала response_format, затем extra_body,
    чтобы не терять и то, и другое из-за одного неизвестного серверу параметра.
    """
    url = base_url.rstrip("/") + "/chat/completions"

    def call(prompt: str) -> str:
        payload: Dict[str, object] = {
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if extra_body:
            payload.update(extra_body)
        if response_format:
            payload["response_format"] = response_format

        def _post(pl: Dict[str, object]) -> dict:
            body = json.dumps(pl).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"},
                                         method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))

        # Варианты по убыванию ограничений; одинаковые тела не повторяем.
        variants: List[Dict[str, object]] = []

        def _add(pl: Dict[str, object]) -> None:
            if pl not in variants:
                variants.append(pl)

        _add(payload)
        if response_format:
            _add({k: v for k, v in payload.items() if k != "response_format"})
        if extra_body:
            _add({k: v for k, v in payload.items()
                  if k != "response_format" and k not in extra_body})
        data = None
        last_exc: Optional[urllib.error.HTTPError] = None
        for index, pl in enumerate(variants):
            try:
                data = _post(pl)
                if index:
                    dropped_extra = bool(extra_body and any(k not in pl for k in extra_body))
                    if dropped_extra:
                        logging.getLogger("pulsenet.extract").warning(
                            "сервер отклонил extra_body для модели %s (HTTP %s): "
                            "повторяем без подавления reasoning",
                            model, last_exc.code if last_exc is not None else "?")
                    else:
                        logging.getLogger("pulsenet.extract").warning(
                            "сервер отклонил response_format для модели %s: повторяем без него",
                            model)
                break
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code not in (400, 422):
                    raise
                continue
        if data is None:
            if last_exc is not None:
                raise last_exc
            raise ExtractionError("не удалось отправить запрос экстракции")
        message = data["choices"][0]["message"]
        content = (message.get("content") or "").strip()
        reasoning = (message.get("reasoning_content") or message.get("reasoning")
                     or message.get("thinking") or "").strip()
        if reasoning and not content:
            recovered = _json_from_reasoning(reasoning)
            if recovered:
                logging.getLogger("pulsenet.extract").warning(
                    "модель %s вернула пустой content: JSON извлечён из reasoning_content (%d симв.)",
                    model, len(reasoning))
                content = recovered
        elif reasoning:
            logging.getLogger("pulsenet.extract").debug(
                "модель %s вернула reasoning_content (%d симв.) вместе с JSON", model, len(reasoning))
        if not content:
            hint = f"; reasoning_content: {len(reasoning)} симв." if reasoning else ""
            raise ExtractionError(
                f"модель {model!r} вернула пустой ответ{hint}: загрузите текстовую LLM в чате "
                f"(TRIPLEX_LLM_MODEL — только для отдельного сервера экстракции)")
        return content
    return call
