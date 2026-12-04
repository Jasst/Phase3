# -*- coding: utf-8 -*-
"""Интерактивная цепочка мысли: шаг → уточнение → следующий шаг.

Отличается от ``voice.speak``: там мысль разворачивается одним плоским списком
тезисов, здесь граф проходится по шагам. На каждом шаге:

* кандидаты — живые факты с источником, уже активированные ``think``;
* LLM (или детерминированный откат) выбирает одно следующее звено и формулирует
  переход («из этого следует», «однако», «поэтому»);
* если не хватает данных, цепочка задаёт пользователю один уточняющий вопрос и
  ждёт ответа; после ответа ``think`` пускается заново с обновлённым вопросом.

Аффект не меняет факты: он только задаёт манеру шага и решение спросить.
Ничего не публикуется self — вызывающий решает, показывать и озвучивать шаг.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Callable, Dict, List, Optional

from . import voice

_SAFE_UID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
DEFAULT_MAX_STEPS = 5
_LINKS = ("из этого следует", "поэтому", "вместе с тем", "однако", "далее", "итак")


def _clip(text: object, limit: int) -> str:
    return voice._clip(text, limit)


def _clean(text: object, allowed=()) -> str:
    return voice._scrub(text, allowed)


@dataclass
class ChainState:
    """Диалог по одному вопросу. Сериализуется в ``chains/<uid>.json``."""

    query: str
    goal: str = ""
    uid: str = "shared"
    status: str = "open"          # open | awaiting | done | stuck
    steps: List[dict] = field(default_factory=list)
    visited: List[str] = field(default_factory=list)
    frontier: List[str] = field(default_factory=list)
    asked: str = ""               # последний уточняющий вопрос
    reply: str = ""               # последний ответ пользователя
    turn: int = 0
    thought_id: str = ""
    updated: float = 0.0

    def clone(self) -> "ChainState":
        return ChainState(**asdict(self))

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ChainState":
        if not isinstance(data, dict):
            raise ValueError("неверное состояние цепочки")
        base = cls(query=str(data.get("query") or ""))
        for key in ("goal", "uid", "status", "asked", "reply", "thought_id"):
            if key in data:
                setattr(base, key, str(data[key]))
        for key in ("steps", "visited", "frontier"):
            value = data.get(key)
            if isinstance(value, list):
                setattr(base, key, value)
        for key in ("turn", "updated"):
            try:
                setattr(base, key, float(data[key]))
            except (TypeError, ValueError, KeyError):
                pass
        base.turn = int(base.turn)
        return base


class ChainStore:
    """Состояния диалогов по пользователям: ``<root>/chains/<uid>.json``."""

    def __init__(self, root: str, clock=time.time):
        self.root = os.path.abspath(root)
        self._clock = clock
        self._cache: Dict[str, ChainState] = {}
        self._lock = threading.RLock()

    def _path(self, uid: str) -> str:
        key = (uid or "").strip() or "shared"
        if not _SAFE_UID.match(key):
            raise ValueError("некорректный uid для цепочки")
        return os.path.join(self.root, "chains", f"{key}.json")

    def for_uid(self, uid: Optional[str]) -> ChainState:
        key = (uid or "").strip() or "shared"
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            path = self._path(key)
            state = None
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as fh:
                        state = ChainState.from_dict(json.load(fh))
                except (OSError, ValueError, TypeError):
                    state = None
            self._cache[key] = state or ChainState(query="", uid=key, updated=self._clock())
            return self._cache[key]

    def put(self, state: ChainState) -> None:
        with self._lock:
            self._cache[state.uid or "shared"] = state

    def save(self, uid: Optional[str]) -> None:
        key = (uid or "").strip() or "shared"
        state = self.for_uid(key)
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state.to_dict(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def candidates(thought: dict, visited: List[str], limit: int = 5) -> List[dict]:
    """Следующие звенья: живые факты с источником из активированного подграфа.

    Берём не ``associations`` (его может не быть у удалённой памяти), а сам
    ``thought``: ``gather_evidence`` уже проверил провенанс и отсеял мёртвые.
    """
    evidence, _ = voice.gather_evidence(thought, limit=25)
    seen = set(visited or [])
    out: List[dict] = []
    for row in evidence:
        if row["fact_id"] in seen:
            continue
        out.append(row)
        if len(out) >= max(1, int(limit)):
            break
    return out


def build_prompt(state: ChainState, rows: List[dict], tone: Optional[dict] = None) -> str:
    """Промпт на один шаг: выбрать звено, связать его с прошлым или спросить."""
    lines = []
    for i, row in enumerate(rows, 1):
        lines.append(f"{i}. [{row['fact_id']}] {_clip(row['text'], 240)} "
                     f"(уверенность {row['confidence']})")
    history = []
    for step in state.steps[-4:]:
        history.append(f"{step.get('no')}. {_clip(step.get('text'), 220)}")
    question = state.query + (f" | уточнение: {state.reply}" if state.reply else "")
    style = ""
    if tone and tone.get("style"):
        style = f"Манера речи: {tone['style']}. " + (
            "Оговаривай неопределённость. " if tone.get("hedge") else "")
    return "\n\n".join([
        "Ты ведёшь цепочку мысли по графу памяти. Один ответ — один шаг, не весь ответ сразу.",
        f"Вопрос: {_clip(question, 400)}\nЦель: {_clip(state.goal, 300)}",
        f"{style}Пройденные шаги:\n" + ("\n".join(history) or "пока нет"),
        "Кандидаты (только из этого списка можно выбрать звено):\n" + ("\n".join(lines) or "нет"),
        ("Правила: выбери ОДНО звено, которое продолжает цепочку; сформулируй короткий шаг "
         "с связкой (из этого следует / поэтому / вместе с тем / однако / далее); опирайся "
         "только на выбранный факт, не изобретай сущности и числа. Если данных недостаточно "
         "или есть развилка — задай ОДИН уточняющий вопрос пользователю. Если цепочка "
         "завершена — поставь done=true."),
        'Ответь ТОЛЬКО JSON: {"fact_id":"f:...","link":"...","step":"...",'
         '"question":"...","done":false}. Без выбранного факта fact_id="" — тогда шаг не пиши, '
         'нужен только вопрос.',
    ])


def parse_decision(raw: object, rows: List[dict]) -> dict:
    """Разбор ответа модели с жёсткой проверкой выбранного звена."""
    data = voice._loads_loose(raw) or {}
    ids = {row["fact_id"] for row in rows}
    fid = str(data.get("fact_id") or "").strip()
    if fid not in ids:
        fid = ""
    link = _clean(data.get("link"), ())[:40] or "далее"
    question = _clean(data.get("question"), ())[:240]
    step = _clean(data.get("step"), {fid} if fid else ())[:300]
    if fid:
        known = next((row["text"] for row in rows if row["fact_id"] == fid), "")
        ground, got = voice._tokens(known), voice._tokens(step)
        if not step or (ground and got and len(ground & got) / len(got) < 0.4):
            step = ""            # смысл шага не совпал с фактом — берём шаблон
    return {"fact_id": fid, "link": link, "step": step, "question": question,
            "done": bool(data.get("done"))}


def template_step(row: dict, state: ChainState, link: str = "") -> str:
    """Детерминированный шаг: связка + проверенный факт + ссылка."""
    lead = link or (_LINKS[0] if state.steps else "итак")
    return f"{lead.capitalize()}: {_clip(row['text'], 260)} [{row['fact_id']}]"


def advance(state: ChainState, thought: dict, llm_call: Optional[Callable[[str], str]] = None,
            *, max_steps: int = DEFAULT_MAX_STEPS,
            tone: Optional[dict] = None) -> dict:
    """Один шаг цепочки. Возвращает то, что можно показать и озвучить."""
    if state.status == "done":
        return {"status": "done", "text": "Цепочка уже завершена.", "speech": "",
                "question": "", "steps": state.steps, "fact_ids": []}
    rows = candidates(thought, state.visited)
    if not rows:
        state.status = "stuck"
        state.asked = ""
        return {"status": "stuck", "text": "Цепочка обрывается: новых проверяемых звеньев нет.",
                "speech": "", "question": "", "steps": state.steps, "fact_ids": []}

    decision = None
    if llm_call is not None:
        try:
            decision = parse_decision(llm_call(build_prompt(state, rows, tone)), rows)
        except Exception:  # noqa: BLE001 — LLM не должен ломать цепочку
            decision = None
    if decision is None:
        decision = {"fact_id": rows[0]["fact_id"], "link": "", "step": "",
                    "question": "", "done": False}

    if not decision["fact_id"] and not decision["question"]:
        decision["fact_id"] = rows[0]["fact_id"]     # модель не выбрала звено — берём первое
    row = next((r for r in rows if r["fact_id"] == decision["fact_id"]), None)
    step_text = ""
    fact_ids: List[str] = []
    if row is not None:
        step_text = decision["step"] or template_step(row, state, decision["link"])
        if f"[{row['fact_id']}]" not in step_text:
            step_text = f"{step_text} [{row['fact_id']}]"
        step_text = _clip(step_text, 320)
        fact_ids = [row["fact_id"]]

    state.turn = int(state.turn) + 1
    state.reply = ""
    state.frontier = fact_ids
    if row is not None:
        state.visited.append(row["fact_id"])
        state.steps.append({
            "no": len(state.steps) + 1,
            "text": step_text,
            "speech": _clean(step_text, ()),
            "fact_id": row["fact_id"],
            "link": decision["link"],
            "question": decision["question"],
            "done": bool(decision["done"]),
        })
    state.asked = decision["question"]
    if state.asked:
        state.status = "awaiting"
    elif decision["done"] or len(state.steps) >= max_steps:
        state.status = "done"
    else:
        state.status = "open"

    last = state.steps[-1] if state.steps else {}
    return {
        "status": state.status,
        "text": last.get("text", ""),
        "speech": last.get("speech", ""),
        "question": state.asked,
        "steps": state.steps,
        "fact_ids": fact_ids,
        "turn": state.turn,
    }
