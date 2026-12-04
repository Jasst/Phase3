# -*- coding: utf-8 -*-
"""Голос графа: проверенная вербализация мысли.

Слой между ``Thought``/импульсами и TTS. Не публикует и не записывает ничего
сам: возвращает структуру с ссылками на fact_id, по которым агент может
проверить каждое утверждение. LLM вызывается только после гейта готовности;
любая ссылка не из evidence-pack отбрасывается, а при сбое LLM используется
детерминированный шаблон из того же пакета.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Dict, Iterable, List, Optional

MAX_CLAIMS = 4
MAX_CHARS = 900
_CITE = re.compile(r"\[(f:[0-9a-fA-F]+)\]")
_MD = re.compile(r"[`*_#>]+|```+")
_WORD = re.compile(r"[a-zа-яё0-9]+")
_STOP = {"это", "что", "чтобы", "как", "так", "есть", "был", "была", "были", "для", "при",
         "или", "также", "без", "над", "под", "между", "через", "она", "они", "оно", "его",
         "ее", "их", "не", "бы", "же", "все", "еще", "уже", "очень", "быть", "может"}


def _tokens(text: object) -> set:
    """Содержательные слова для грубой проверки: не «цитата есть», а смысл совпадает."""
    return {w for w in _WORD.findall(str(text or "").lower()) if len(w) > 2 and w not in _STOP}


def _clip(text: object, limit: int) -> str:
    s = str(text or "").strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def _loads_loose(raw: object) -> Optional[dict]:
    """Модели любят обёртки ```json и пояснения вокруг объекта."""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text, flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _scrub(text: object, allowed: Iterable[str]) -> str:
    """Убрать markdown и ссылки на факты, которых нет в пакете доказательств."""
    known = set(allowed)
    s = str(text or "")
    s = _CITE.sub(lambda m: m.group(0) if m.group(1) in known else "", s)
    return re.sub(r"\s{2,}", " ", _MD.sub("", s)).strip()


def gather_evidence(thought: dict, is_live: Optional[Callable[[str], bool]] = None,
                    limit: int = 8) -> tuple:
    """Собрать проверяемый пакет: только живые факты с источником (I1).

    ``path`` даёт основной порядок; ``facts`` (активные, но вне пути) добавляются
    только если пути мало. Возвращает (evidence, dropped).
    """
    rows = thought.get("path") or []
    extra = thought.get("facts") or []
    evidence: List[dict] = []
    dropped = {"dead": 0, "no_source": 0, "duplicate": 0, "weak": 0}
    seen = set()

    def add(item: object, in_path: bool) -> None:
        if not isinstance(item, dict):
            return
        fid = str(item.get("fact_id") or "").strip()
        if not fid or fid in seen or len(evidence) >= max(1, int(limit)):
            if fid in seen:
                dropped["duplicate"] += 1
            return
        if is_live is not None and not is_live(fid):
            dropped["dead"] += 1
            return
        conf = item.get("confidence")
        try:
            conf = float(conf) if conf is not None else 0.8
        except (TypeError, ValueError):
            conf = 0.8
        if conf < 0.35:
            dropped["weak"] += 1
            return
        src = item.get("source") or {}
        doc_id = str(src.get("doc_id") or "")
        span = src.get("span")
        if not doc_id or not (isinstance(span, (list, tuple)) and len(span) == 2):
            dropped["no_source"] += 1
            return
        seen.add(fid)
        evidence.append({
            "fact_id": fid,
            "text": _clip(item.get("text") or fid, 300),
            "relation": str(item.get("relation") or ""),
            "activation": round(float(item.get("activation") or 0.0), 4),
            "confidence": round(conf, 2),
            "doc_id": doc_id,
            "span": [int(span[0]), int(span[1])],
            "in_path": in_path,
        })

    for item in rows:
        add(item, True)
    if len(evidence) < 2:
        for item in extra:
            add(item, False)
    return evidence, dropped


def readiness(thought: dict, evidence: List[dict], impulses: Optional[List[dict]] = None,
              *, min_evidence: int = 2, min_sources: int = 1, min_paths: int = 1,
              min_confirmed: int = 0) -> dict:
    """Гейт «достаточно ли мыслей, чтобы говорить»."""
    paths = [p for p in (thought.get("paths") or thought.get("alternatives") or [])
             if isinstance(p, dict) and p.get("ids")]
    if not paths and thought.get("path"):
        paths = [{"ids": [x.get("fact_id") for x in thought["path"] if isinstance(x, dict)]}]
    sources = {e["doc_id"] for e in evidence if e.get("doc_id")}
    confirmed = [i for i in (impulses or [])
                 if int(i.get("count") or 0) >= 2
                 and float(i.get("freshness") or 0.0) >= 0.9]
    reasons: List[str] = []
    if len(evidence) < min_evidence:
        reasons.append("мало проверяемых звеньев")
    if len(sources) < min_sources:
        reasons.append("нет фактов с источником")
    if len(paths) < min_paths:
        reasons.append("путь мысли не сформировался")
    if len(confirmed) < min_confirmed:
        reasons.append("нет подтверждённых импульсов")
    confs = [float(e.get("confidence") or 0.0) for e in evidence]
    return {
        "ready": not reasons,
        "reason": "; ".join(reasons),
        "evidence_count": len(evidence),
        "sources_count": len(sources),
        "paths_count": len(paths),
        "confirmed_impulses": len(confirmed),
        "conflicted": bool(thought.get("conflicts")),
        "confidence": round(sum(confs) / len(confs), 3) if confs else 0.0,
    }


def template_narrative(thought: dict, evidence: List[dict],
                       impulses: Optional[List[dict]] = None,
                       tone: Optional[dict] = None) -> dict:
    """Детерминированный «голос» — используется без LLM и как откат.

    ``tone`` (из лимбического слоя) меняет только подачу: приветливость вступления,
    краткость и оговорки. Факты и ссылки остаются теми же.
    """
    query = _clip(thought.get("query") or "", 160)
    tone = tone or {}
    warmth = tone.get("warmth")
    try:
        warmth = float(warmth)
    except (TypeError, ValueError):
        warmth = 0.55
    if query:
        if warmth >= 0.65:
            lead = f"По данным памяти по вопросу «{query}» можно сказать следующее."
        elif warmth <= 0.35:
            lead = f"В памяти по вопросу «{query}» зафиксировано {len(evidence)} проверяемых звеньев."
        else:
            lead = f"По данным памяти по вопросу «{query}» собрано {len(evidence)} проверяемых звеньев."
    else:
        lead = f"В памяти собрано {len(evidence)} проверяемых звеньев."
    limit = 2 if tone.get("brevity") == "кратко" else MAX_CLAIMS
    claims = []
    for e in evidence[:limit]:
        sentence = e["text"].strip()
        if not sentence.endswith((".", "!", "?", "…", ";", ":")):
            sentence += "."
        claims.append({"text": f"{sentence} [{e['fact_id']}]", "fact_ids": [e["fact_id"]]})
    caveats: List[str] = []
    conflicts = thought.get("conflicts") or []
    if conflicts:
        caveats.append("В памяти есть противоречие, поэтому вывод неоднозначен.")
    if tone.get("hedge"):
        caveats.append("Вывод предварительный: доверие к путям снижено.")
    confirmed = sum(1 for i in (impulses or []) if int(i.get("count") or 0) >= 2)
    if not confirmed:
        caveats.append("Путь ещё не подтверждён пользователем.")
    questions = thought.get("open_questions") or []
    return {
        "lead": lead,
        "claims": claims,
        "caveats": caveats[:2],
        "open_question": _clip(questions[0] if questions else "", 200),
        "confidence": round(sum(float(e.get("confidence") or 0) for e in evidence) / len(evidence), 3)
        if evidence else 0.0,
        "mode": "template",
    }


def build_prompt(query: str, goal: str, thought: dict, evidence: List[dict],
                 impulses: Optional[List[dict]] = None, tone: Optional[dict] = None,
                 associations: Optional[List[dict]] = None) -> str:
    """Промпт с жёстким контрактом: только факты пакета, только JSON."""
    lines = []
    for i, e in enumerate(evidence[:8], 1):
        line = (f"{i}. [{e['fact_id']}] {e['text']}"
                + (f" (связь: {e['relation']})" if e["relation"] else "")
                + f" — уверенность {e['confidence']}, источник {e['doc_id']}:{e['span']}")
        lines.append(_clip(line, 380))
    imp = []
    for row in (impulses or [])[:3]:
        imp.append(_clip(f"{row.get('title') or row.get('trigger') or ''} "
                         f"(подтверждений: {row.get('count')}, freshness: {row.get('freshness')})", 180))
    conflicts = [_clip(c, 200) if isinstance(c, str) else _clip(json.dumps(c, ensure_ascii=False), 200)
                 for c in (thought.get("conflicts") or [])[:2]]
    questions = [_clip(q, 200) for q in (thought.get("open_questions") or [])[:2]]
    style = ""
    if tone:
        try:
            warmth = float(tone.get("warmth", 0.55))
        except (TypeError, ValueError):
            warmth = 0.55
        if warmth >= 0.65:
            warmth_hint = "дружелюбно, без сухости"
        elif warmth <= 0.35:
            warmth_hint = "суховато, без лишней эмоциональности"
        else:
            warmth_hint = "ровно"
        style = ("Манера речи (только подача, факты не меняются): стиль {style}; {warmth}; "
                 "{hedge}; {question}; {brevity}.").format(
            style=tone.get("style", "спокойно"),
            warmth=f"интонация {warmth_hint}",
            hedge=("оговаривай неопределённость" if tone.get("hedge") else "без лишних оговорок"),
            question=("в конце можно задать один уточняющий вопрос" if tone.get("ask_question")
                      else "вопрос не обязателен"),
            brevity=("кратко" if tone.get("brevity") == "кратко" else "обычная длина"))
    assoc = [_clip(f"{a.get('text')} [{a.get('fact_id')}]", 200) for a in (associations or [])[:5]]
    return "\n\n".join([
        ("Ты — «голос графа памяти». Твоя задача — связно проговорить мысль, "
         "опираясь ТОЛЬКО на перечисленные факты. Это не свободное рассуждение."),
        ("Правила:\n"
         "1. Каждое утверждение обязательно заканчивай ссылкой [fact_id] из списка." +
         "\n2. Не изобретай fact_id, сущности, числа и события. Нет факта — не говори." +
         "\n3. Если есть конфликт — скажи явно «в памяти есть противоречие» и не выбирай сторону." +
         "\n4. Открытый вопрос задай вопросом, а не утверждением." +
         "\n5. Всего 3–5 предложений. Без markdown и списков вне JSON." +
         "\n6. Ответь ТОЛЬКО JSON: {\"lead\":\"...\",\"claims\":[{\"text\":\"...\",\"fact_ids\":[\"f:...\"]}]," +
         "\"caveats\":[\"...\"],\"open_question\":\"...\",\"confidence\":0.0}"),
        "Вопрос: " + _clip(query, 300) + "\nЦель: " + _clip(goal, 300),
        "Факты (единственный разрешённый материал):\n" + "\n".join(lines),
        "Подтверждённые импульсы (контекст, не доказательство):\n" + ("\n".join(imp) or "нет"),
        ("Соседние связи в графе (контекст; использовать только с их fact_id):\n" + "\n".join(assoc))
        if assoc else "",
        style,
        "Конфликты: " + ("; ".join(conflicts) or "нет") + "\nОткрытые вопросы: " + ("; ".join(questions) or "нет"),
    ])


def verify(draft: object, evidence: List[dict]) -> Optional[dict]:
    """Принять JSON модели, только если каждое утверждение опирается на пакет."""
    data = _loads_loose(draft)
    if not data:
        return None
    allowed = {e["fact_id"] for e in evidence}
    texts = {e["fact_id"]: e["text"] for e in evidence}
    lead = _scrub(data.get("lead"), allowed)[:240]
    claims: List[dict] = []
    for item in (data.get("claims") or [])[:MAX_CLAIMS]:
        if not isinstance(item, dict):
            continue
        ids = [str(x) for x in (item.get("fact_ids") or []) if str(x) in allowed]
        if not ids:
            continue
        text = _scrub(item.get("text"), allowed)
        if len(text) < 8:
            continue
        # Правильная ссылка ещё не доказывает, что смысл утверждения из факта.
        ground: set = set()
        for fid in ids:
            ground |= _tokens(texts.get(fid, ""))
        claim_tokens = _tokens(text)
        if ground and claim_tokens and len(claim_tokens & ground) / len(claim_tokens) < 0.5:
            continue
        if not any(c in text for c in "?!.,;:"):
            text += "."
        claims.append({"text": _clip(f"{text} [{' '.join(ids)}]", 320), "fact_ids": ids})
    if not claims or not lead:
        return None
    caveats = [_scrub(x, allowed)[:160] for x in (data.get("caveats") or [])[:2]]
    caveats = [c for c in caveats if c]
    question = _scrub(data.get("open_question"), allowed)[:200]
    try:
        conf = round(min(1.0, max(0.0, float(data.get("confidence")))), 3)
    except (TypeError, ValueError):
        conf = round(sum(float(e.get("confidence") or 0) for e in evidence) / len(evidence), 3)
    total = lead + " " + " ".join(c["text"] for c in claims)
    if len(total) > MAX_CHARS:
        claims = claims[:2]
    return {"lead": lead, "claims": claims, "caveats": caveats,
            "open_question": question, "confidence": conf, "mode": "llm"}


def to_speech_text(narrative: dict) -> str:
    """Текст для TTS: без `[fact_id]` и разметки."""
    if not narrative:
        return ""
    parts = [narrative.get("lead")]
    parts += [c.get("text") for c in (narrative.get("claims") or [])]
    parts += narrative.get("caveats") or []
    if narrative.get("open_question"):
        q = str(narrative["open_question"]).rstrip("?")
        parts.append(q + "?")
    # В речь уходят только слова: все ссылки остаются в структуре для проверки агентом.
    text = " ".join(_scrub(p, ()) for p in parts if p)
    return _clip(text, MAX_CHARS)


def _anchored(query: str, goal: str, evidence: List[dict]) -> bool:
    """Гейт связи: хотя бы одно содержательное слово вопроса есть в доказательствах.

    Мысль из графа активирует что-то почти всегда; без этой проверки голос уверенно
    пересказывает факты, которые к вопросу не относятся. Совпадение по префиксу
    (первые 5 букв) — чтобы падежи «Алиса»/«Алисы» не ломали связь.
    """
    q = _tokens(query) | _tokens(goal)
    if not q:
        return True
    ev: set = set()
    for e in evidence:
        ev |= _tokens(e.get("text"))
    if not ev:
        return False

    def hit(word: str) -> bool:
        if len(word) < 4:
            return word in ev
        stem = word[:5]
        return any(x[:5] == stem for x in ev)

    return any(hit(w) for w in q)


def speak(thought: dict, impulses: Optional[List[dict]] = None,
          llm_call: Optional[Callable[[str], str]] = None,
          *, query: str = "", goal: str = "",
          is_live: Optional[Callable[[str], bool]] = None,
          tone: Optional[dict] = None, associations: Optional[List[dict]] = None,
          **gates) -> dict:
    """Главная точка: от мысли к тексту и структуре с цитатами.

    ``llm_call`` — вызываемый ``prompt -> str``. Без него (или при ошибке)
    работает детерминированный шаблон.
    """
    thought = thought if isinstance(thought, dict) else {}
    impulses = impulses or []
    evidence, dropped = gather_evidence(thought, is_live=is_live)
    check = readiness(thought, evidence, impulses, **gates)
    if check["ready"] and not _anchored(query or thought.get("query") or "",
                                        goal or thought.get("goal") or "", evidence):
        check = dict(check, ready=False, reason="нет связи с вопросом")
    base = {"thought_id": str(thought.get("thought_id") or ""),
            "query": _clip(query or thought.get("query") or "", 300),
            "goal": _clip(goal or thought.get("goal") or "", 300),
            "ready": check["ready"], "reason": check["reason"],
            "readiness": check, "evidence": evidence, "dropped": dropped,
            "impulses_used": len(impulses),
            "tone": dict(tone or {}), "associations": list(associations or [])[:8]}
    if not check["ready"]:
        return dict(base, status="insufficient", mode="", narrative=None,
                    text="", fact_ids=[])

    template = template_narrative(thought, evidence, impulses, tone=tone)
    narrative, status, error = template, "template", ""
    if llm_call is not None:
        try:
            draft = llm_call(build_prompt(base["query"], base["goal"], thought, evidence, impulses,
                                          tone=tone, associations=associations))
            verified = verify(draft, evidence)
            if verified is not None:
                narrative, status = verified, "llm"
            else:
                error = "invalid_json_or_citations"
        except Exception as exc:  # noqa: BLE001 — LLM не должен ломать ответ
            error = f"llm_error: {_clip(exc, 120)}"
    if error:
        base["warning"] = error
    text = to_speech_text(narrative)
    fact_ids = list(dict.fromkeys(
        fid for c in (narrative.get("claims") or []) for fid in (c.get("fact_ids") or [])))
    return dict(base, status=status, mode=narrative["mode"], narrative=narrative,
                text=text, fact_ids=fact_ids)
