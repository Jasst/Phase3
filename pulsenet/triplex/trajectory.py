# -*- coding: utf-8 -*-
"""Phase 6 · управление траекторией разговора.

Модуль не утверждает, что модель «сама понимает» или что получена AGI. Он делает
явной и проверяемой маленькую часть самоорганизации: выбор текущего фокуса,
маршрута и режима, сохранение версий переходов и возможность пользователя
переписать траекторию в любом сообщении.

Текущее сообщение пользователя всегда сильнее старой цели, старого плана,
памяти и предыдущих предложений ассистента. Никакие эвристики здесь не меняют
факты в долговременной памяти и не обходят проверки инструментов.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import List, Optional, Sequence

from .thoughts import split_goal

MAX_GOAL_CHARS = 300
MAX_FOCUS_CHARS = 240
MAX_ROUTE_ITEMS = 8
MAX_ALTERNATIVES = 5
MAX_ABANDONED = 8
MAX_HISTORY = 32

TRANSITIONS = ("created", "continue", "revise", "pivot", "reset", "stop")
MODES = ("explore", "focus", "execute", "verify", "explain", "revise", "pivot", "clarify", "paused")

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_LEADING_NOISE_RE = re.compile(
    r"^(?:пожалуйста[,\s]+|please[,\s]+|нет[,\s]+|no[,\s]+|стоп[,\s]+|stop[,\s]+)?",
    re.IGNORECASE,
)

# Простые, проверяемые маркеры. Окончательное решение всё равно принимает модель:
# эти эвристики лишь не дают старому контексту молча победить явную смену курса.
_RESET_RE = re.compile(
    r"(?:"
    r"\bновая\s+(?:задача|тема|траектория)\b|"
    r"\bначни\s+(?:заново|сначала)\b|"
    r"\bсброс(?:ь|ить)\s+(?:вс[её]|траекторию|план|контекст)\b|"
    r"\bзабудь\s+(?:вс[её]|вс[её]\s+выше|предыдущее|прошлое|старое)\b|"
    r"\bзабудь\b(?=\s*[,;:—-]?\s*(?:а\s+)?(?:давай\s+)?(?:новая|новый|новое))|"
    r"\bотмен[аи]\s+(?:вс[её]|план|задачу|траекторию)\b|"
    r"\bотмени\s+(?:вс[её]|план|задачу|траекторию)\b|"
    r"\bnew\s+(?:task|topic|trajectory)\b|"
    r"\bstart\s+over\b|"
    r"\breset\s+(?:everything|context|plan|trajectory)\b|"
    r"\bforget\s+(?:everything|all|that|the\s+previous)\b|"
    r"\bcancel\s+(?:everything|the\s+plan|the\s+task)\b"
    r")",
    re.IGNORECASE,
)

_PIVOT_RE = re.compile(
    r"(?:"
    r"\bпереключ(?:ись|иться|имся|и|ь)\s+на\b|"
    r"\bпереключ(?:ись|иться|имся|и|ь)\s+(?:про|о|об|к)\b|"
    r"\bпереключ(?:ись|иться|имся|и|ь)\b|"
    r"\bсмени(?:ть)?\s+(?:фокус|тему|направление|траекторию|курс|маршрут)\b|"
    r"\bизмени(?:ть)?\s+(?:фокус|направление|траекторию|курс|маршрут)\b|"
    r"\bпоменя(?:й|ть)\s+(?:фокус|направление|траекторию|курс|маршрут)\b|"
    r"\bфокус\s+на\b|"
    r"\bсосредоточ(?:ься|иться|имся|ься)\s+на\b|"
    r"\b(?:вместо\s+этого|вместо\s+этого,)\b|"
    r"\bа\s+давай\b|"
    r"\bдавай\s+лучше\b|"
    r"\bне\s+(?:о\s+том|то|так|это)\b|"
    r"\bнет[,\s]+не\s+(?:о\s+том|то|так|это)\b|"
    r"\bswitch(?:\s+to|\s+over\s+to)?\b|"
    r"\bchange\s+(?:direction|focus|course|trajectory|route)(?:\s+to)?\b|"
    r"\bpivot(?:\s+to)?\b|"
    r"\bsteer\s+(?:to|toward|towards)\b|"
    r"\bfocus\s+on\b|"
    r"\binstead\b|"
    r"\brather\s+than\b|"
    r"\bnew\s+direction\b"
    r")",
    re.IGNORECASE,
)

_CORRECTION_RE = re.compile(
    r"(?:"
    r"^\s*нет\b|"
    r"\bя\s+имел(?:а)?\s+в\s+виду\b|"
    r"\bя\s+имел(?:а)?\s+ввиду\b|"
    r"\bя\s+имел(?:а)?\s+в\s+мыслях\b|"
    r"\bя\s+имел(?:а)?\s+в\s+виду\b|"
    r"\bя\s+имел(?:а)?\s+сказать\b|"
    r"\bв\s+том\s+смысле\b|"
    r"\bисправь\s+(?:направление|фокус|цель|формулировку|меня)\b|"
    r"\bуточняю\b|\bуточнение\b|\bпоправка\b|"
    r"\bi\s+meant\b|\bi\s+mean\b|\bcorrection\b|\bclarification\b|"
    r"\bnot\s+that\b|\bno[,\s]+i\s+meant\b|\bactually\b|"
    r"\bnot\s+.+?\s+but\s+.+"
    r")",
    re.IGNORECASE,
)

_CONTINUE_RE = re.compile(
    r"^(?:"
    r"продолж(?:ай|ить|им|иться)?|дальше|далее|дальше\s+давай|продолжай\s+дальше|"
    r"иди\s+дальше|продолжи\s+пожалуйста|продолжай\s+пожалуйста|"
    r"continue|go\s+on|next|keep\s+going|carry\s+on"
    r")[\s!.?,)]*$",
    re.IGNORECASE,
)

_STOP_RE = re.compile(
    r"^(?:"
    r"стоп(?:\s+стоп)?|останови(?:сь|ть)?|пауза|стоп\s+пока|отмена\s+текущего\s+шага|"
    r"отмена|отмени(?:ть)?|stop|pause|halt|cancel(?:\s+current\s+step)?"
    r")[\s!.?,)]*$",
    re.IGNORECASE,
)

# Порядок важен: сначала более конкретные формы с явной новой целью.
_PIVOT_TARGET_PATTERNS = (
    re.compile(r"\bпереключ(?:ись|иться|имся|и|ь)\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bпереключ(?:ись|иться|имся|и|ь)\s+(?:про|о|об|к)\s+(?P<target>.+)", re.I),
    re.compile(r"\bсмени(?:ть)?\s+(?:фокус|тему|направление|траекторию|курс|маршрут)\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bсмени(?:ть)?\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bизмени(?:ть)?\s+(?:фокус|направление|траекторию|курс|маршрут)\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bпоменя(?:й|ть)\s+(?:фокус|направление|траекторию|курс|маршрут)\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bфокус\s+на\s+(?P<target>.+?)\s*[,;]?\s+не\s+(?:на\s+)?.+", re.I),
    re.compile(r"\bфокус\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bсосредоточ(?:ься|иться|имся|ься)\s+на\s+(?P<target>.+)", re.I),
    re.compile(r"\bа\s+давай\s+лучше\s+(?P<target>.+)", re.I),
    re.compile(r"\b(?:а\s+давай|давай\s+лучше)\s+(?P<target>.+)", re.I),
    re.compile(r"\bвместо\s+этого\s*[,;:—-]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bswitch(?:\s+over)?\s+to\s+(?P<target>.+)", re.I),
    re.compile(r"\bswitch\s+(?P<target>.+)", re.I),
    re.compile(r"\bchange\s+(?:direction|focus|course|trajectory|route)\s+to\s+(?P<target>.+)", re.I),
    re.compile(r"\bpivot\s+to\s+(?P<target>.+)", re.I),
    re.compile(r"\bsteer\s+(?:to|toward|towards)\s+(?P<target>.+)", re.I),
    re.compile(r"\bfocus\s+on\s+(?P<target>.+?)\s*[,;]?\s+not\s+.+", re.I),
    re.compile(r"\bfocus\s+on\s+(?P<target>.+)", re.I),
    re.compile(r"\binstead\s*[,;:—-]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bnew\s+direction\s*[:\-—]?\s*(?P<target>.+)", re.I),
)

_RESET_TARGET_PATTERNS = (
    re.compile(r"\bновая\s+(?:задача|тема|траектория)\s*[:\-—]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bnew\s+(?:task|topic|trajectory)\s*[:\-—]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bначни\s+(?:заново|сначала)\s*[:\-—]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bstart\s+over\s+with\s+(?:a\s+)?new\s+task\s*[:\-—]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bstart\s+over\s*[:\-—]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bзабудь\s+(?:вс[её]|предыдущее|прошлое|старое)\s*[,;:—-]?\s*(?P<target>.+)", re.I),
    re.compile(r"\bforget\s+(?:everything|all|that|the\s+previous)\s*[,;:—-]?\s*(?P<target>.+)", re.I),
)

_CORRECTION_TARGET_PATTERNS = (
    # Сначала более конкретные формы «X, а не Y» / «X but not Y», иначе
    # общий шаблон соберёт в цель и отвергаемый вариант, и принятый вариант.
    re.compile(r"\bя\s+имел(?:а)?\s+в\s+виду\s+(?P<target>.+?)\s*[,;]?\s+а\s+не\s+.+", re.I),
    re.compile(r"\bi\s+meant\s+(?P<target>.+?)\s+not\s+.+", re.I),
    re.compile(r"\bя\s+имел(?:а)?\s+в\s+виду\s+(?P<target>.+)", re.I),
    re.compile(r"\bя\s+имел(?:а)?\s+ввиду\s+(?P<target>.+)", re.I),
    re.compile(r"\bя\s+имел(?:а)?\s+сказать\s+(?P<target>.+)", re.I),
    re.compile(r"\bi\s+meant\s+(?P<target>.+)", re.I),
    re.compile(r"\bi\s+mean\s+(?P<target>.+)", re.I),
    re.compile(r"\bnot\s+.+?\s+but\s+(?P<target>.+)", re.I),
    re.compile(r"\bno[,\s]+i\s+meant\s+(?P<target>.+)", re.I),
    re.compile(r"\bвместо\s+.+?\s*[,;]\s*(?P<target>.+)", re.I),
    # «нет, не X, а Y»: новая траектория задаётся Y, а не отвергаемым X.
    re.compile(r"\bне\s+.+?\s*[,;]?\s+а\s+(?P<target>.+)", re.I),
    re.compile(r"\bнет[,\s]+не\s+.+?\s*[,;]?\s+а\s+(?P<target>.+)", re.I),
    re.compile(r"\bа\s+не\s+.+?\s*[,;]?\s+(?P<target>.+)", re.I),
)

_MODE_PATTERNS = (
    (re.compile(r"\b(?:проверь|проверить|протестируй|тесты|test|verify|check|audit|review)\b", re.I), "verify"),
    (re.compile(r"\b(?:исправь|исправить|реализуй|реализовать|сделай|сделать|создай|создать|"
                r"напиши|написать|добавь|добавить|измени|изменить|fix|implement|create|write|add|build)\b", re.I), "execute"),
    (re.compile(r"\b(?:объясни|объяснить|почему|как\s+работает|explain|why|how)\b", re.I), "explain"),
    (re.compile(r"\b(?:варианты|альтернативы|сравни|сравнить|alternatives|compare|explore)\b", re.I), "explore"),
)


def _clip(value: object, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "").replace("\r", " ").replace("\n", " ")).strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _clean_target(value: str) -> str:
    text = _clip(value, MAX_GOAL_CHARS + 50)
    text = text.strip(" \t\r\n.,;:!?—-\"'«»")
    # Убираем служебные предлоги, оставленные после команды смены курса.
    text = re.sub(r"^(?:на|к|про|о|об|to|on|about)\s+", "", text, flags=re.I).strip()
    text = re.sub(r"\s+instead$", "", text, flags=re.I).strip()
    text = re.sub(r"^(?:тему|тема|фокус|направление|траекторию)\s+", "", text, flags=re.I).strip()
    return _clip(text, MAX_GOAL_CHARS)


def _extract_with(patterns: Sequence[re.Pattern], message: str) -> str:
    for pattern in patterns:
        match = pattern.search(message)
        if match:
            target = _clean_target(match.group("target") or "")
            if target:
                return target
    return ""


def _extract_pivot_target(message: str) -> str:
    return _extract_with(_PIVOT_TARGET_PATTERNS, message)


def _extract_reset_target(message: str) -> str:
    target = _extract_with(_RESET_TARGET_PATTERNS, message)
    if re.fullmatch(r"with\s+(?:a\s+)?new\s+task", target, re.I):
        return ""
    if target:
        return target
    # «забудь старое; X» / «forget everything, X».
    match = re.search(r"\b(?:забудь|forget)\b.*?[,;]\s*(?P<target>.+)", message, re.I)
    if match:
        return _clean_target(match.group("target") or "")
    return ""


def _extract_correction_target(message: str) -> str:
    return _extract_with(_CORRECTION_TARGET_PATTERNS, message)


def _is_continuation(message: str) -> bool:
    return bool(_CONTINUE_RE.match((message or "").strip()))


def _is_trivial(message: str) -> bool:
    text = (message or "").strip()
    if not text:
        return True
    if len(_TOKEN_RE.findall(text)) <= 1 and len(text) <= 12:
        return True
    return text.lower() in {"ок", "окей", "да", "нет", "ага", "понятно", "хорошо", "ok", "okay", "yes", "no"}


def _route_for(goal: str, mode: str = "focus") -> List[str]:
    goal = _clip(goal, MAX_GOAL_CHARS)
    if not goal:
        return []
    subgoals = [p.strip() for p in split_goal(goal) if p.strip()]
    if len(subgoals) <= 1:
        subgoals = [goal]
    route = [_clip(item, 160) for item in subgoals[:MAX_ROUTE_ITEMS]]
    if mode == "verify" and not any(re.search(r"провер|test|verify", p, re.I) for p in route):
        route.append("Проверить результат и ограничения")
    elif mode == "execute" and not any(re.search(r"провер|test|verify", p, re.I) for p in route):
        route.append("Проверить, что результат решает задачу")
    return route[:MAX_ROUTE_ITEMS]


def _choose_mode(message: str, previous: Optional["ConversationTrajectory"], transition: str) -> str:
    if transition == "stop":
        return "paused"
    for pattern, mode in _MODE_PATTERNS:
        if pattern.search(message):
            return mode
    if transition in ("pivot", "reset"):
        return "focus" if _extract_pivot_target(message) or _extract_reset_target(message) else "clarify"
    if transition == "revise":
        return "revise"
    if _extract_pivot_target(message):
        return "pivot"
    if previous and previous.goal:
        return previous.mode if previous.mode in MODES else "focus"
    return "explore"


def _event(previous: Optional["ConversationTrajectory"], transition: str, message: str,
           from_goal: str, to_goal: str, reason: str) -> dict:
    return {
        "version": (previous.version + 1 if previous else 1),
        "event": transition,
        "from_goal": _clip(from_goal, MAX_GOAL_CHARS),
        "to_goal": _clip(to_goal, MAX_GOAL_CHARS),
        "message": _clip(message, 240),
        "reason": _clip(reason, 240),
    }


@dataclass
class ConversationTrajectory:
    """Проверяемое состояние одной беседы, а не скрытая «душа» модели."""

    conversation_id: str = ""
    version: int = 0
    transition: str = "created"
    mode: str = "explore"
    goal: str = ""
    focus: str = ""
    route: List[str] = field(default_factory=list)
    alternatives: List[str] = field(default_factory=list)
    abandoned: List[str] = field(default_factory=list)
    reason: str = ""
    history: List[dict] = field(default_factory=list)
    last_message: str = ""

    @classmethod
    def from_dict(cls, data: Optional[dict], conversation_id: str = "") -> "ConversationTrajectory":
        if not isinstance(data, dict):
            return cls(conversation_id=conversation_id)
        allowed = {f for f in cls.__dataclass_fields__}
        kwargs = {k: v for k, v in data.items() if k in allowed}
        kwargs["conversation_id"] = str(kwargs.get("conversation_id") or conversation_id)
        kwargs["version"] = max(0, int(kwargs.get("version") or 0))
        kwargs["route"] = [str(x) for x in (kwargs.get("route") or [])][:MAX_ROUTE_ITEMS]
        kwargs["alternatives"] = [str(x) for x in (kwargs.get("alternatives") or [])][:MAX_ALTERNATIVES]
        kwargs["abandoned"] = [str(x) for x in (kwargs.get("abandoned") or [])][:MAX_ABANDONED]
        kwargs["history"] = [x for x in (kwargs.get("history") or []) if isinstance(x, dict)][-MAX_HISTORY:]
        return cls(**kwargs)

    def to_dict(self) -> dict:
        return asdict(self)


def _advance_history(previous: Optional[ConversationTrajectory], transition: str, message: str,
                     from_goal: str, to_goal: str, reason: str) -> List[dict]:
    rows = list(previous.history if previous else [])
    rows.append(_event(previous, transition, message, from_goal, to_goal, reason))
    return rows[-MAX_HISTORY:]


def _advance_abandoned(previous: Optional[ConversationTrajectory], to_goal: str, transition: str) -> List[str]:
    abandoned = list(previous.abandoned if previous else [])
    if transition in ("pivot", "reset"):
        old = _clip((previous.goal if previous else "") or (previous.focus if previous else ""), MAX_GOAL_CHARS)
        if old and old != to_goal and old not in abandoned:
            abandoned.append(old)
    return abandoned[-MAX_ABANDONED:]


def advance(
    previous: Optional[ConversationTrajectory],
    message: str,
    recent_turns: Optional[Sequence[dict]] = None,
    *,
    conversation_id: str = "",
) -> ConversationTrajectory:
    """Обновить траекторию по новейшему сообщению пользователя.

    Каждое новое сообщение пересматривает маршрут. Явная правка, поворот,
    отмена или новая задача отменяют старый маршрут, а не «дописываются» к нему.
    Обычное уточнение сохраняет цель, но перестраивает следующий шаг; простое
    «продолжай» сохраняет прежнее направление.
    """
    del recent_turns                 # контекст модели отделён; переход решается по текущей реплике
    text = (message or "").strip()
    prev = previous or ConversationTrajectory(conversation_id=conversation_id)
    cid = conversation_id or prev.conversation_id
    old_goal = prev.goal
    old_focus = prev.focus
    version = prev.version + 1

    if not text:
        return ConversationTrajectory(
            conversation_id=cid, version=version, transition="continue", mode=prev.mode,
            goal=prev.goal, focus=prev.focus, route=list(prev.route), alternatives=list(prev.alternatives),
            abandoned=list(prev.abandoned), reason="пустое сообщение", history=prev.history, last_message=prev.last_message)

    reset = bool(_RESET_RE.search(text))
    pivot_marker = bool(_PIVOT_RE.search(text))
    correction = bool(_CORRECTION_RE.search(text))
    stop = bool(_STOP_RE.match(text)) and not (reset or pivot_marker or correction)

    pivot_target = _extract_pivot_target(text)
    reset_target = _extract_reset_target(text) if reset else ""
    correction_target = _extract_correction_target(text) if correction else ""

    if reset:
        transition = "reset"
    elif pivot_marker or pivot_target:
        transition = "pivot"
    elif correction:
        transition = "revise"
    elif stop:
        transition = "stop"
    elif _is_continuation(text) and (prev.goal or prev.focus or prev.route):
        transition = "continue"
    elif prev.goal or prev.focus:
        transition = "revise" if not _is_trivial(text) else "continue"
    else:
        transition = "created"

    mode = _choose_mode(text, prev, transition)
    reason = ""
    goal = prev.goal
    focus = prev.focus
    route = list(prev.route)
    alternatives = list(prev.alternatives)

    if transition == "reset":
        goal = reset_target or pivot_target or correction_target
        focus = goal
        route = _route_for(goal, mode)
        alternatives = []
        reason = "пользователь запросил новую задачу/очистку прежней траектории"
    elif transition == "pivot":
        target = pivot_target or reset_target or correction_target
        # «не то» без новой цели: честно очистить старый курс и спросить,
        # а не продолжать его или выдумывать замену.
        goal = target
        focus = target
        route = _route_for(goal, mode)
        alternatives = []
        reason = "пользователь в моменте изменил фокус/направление" if target else \
            "пользователь отменил текущий курс, но не назвал новый"
    elif transition == "revise":
        target = correction_target or pivot_target
        if target:
            focus = _clip(target, MAX_FOCUS_CHARS)
            if not goal:
                goal = target
            elif _is_trivial(prev.focus) or _is_trivial(prev.goal):
                goal = target
        elif not _is_trivial(text):
            focus = _clip(text, MAX_FOCUS_CHARS)
        if not goal:
            goal = _clip(text, MAX_GOAL_CHARS)
            focus = _clip(text, MAX_FOCUS_CHARS)
        route = _route_for(goal, mode)
        # Старый план не имеет права выиграть конфликт с текущей правкой.
        reason = "пользователь уточнил/исправил текущее направление"
    elif transition == "stop":
        route = []
        alternatives = []
        focus = prev.focus
        reason = "пользователь остановил текущий шаг; цель можно возобновить или сменить следующим сообщением"
    elif transition == "continue":
        reason = "пользователь просит продолжить; сохраняем проверенное направление" if _is_continuation(text) \
            else "продолжаем текущую беседу; новые детали не отменяют цель без явной смены курса"
        if not _is_trivial(text) and not _is_continuation(text):
            # Обычное следующее сообщение меняет локальный фокус, но не стирает общую цель.
            focus = _clip(text, MAX_FOCUS_CHARS)
        if not route and goal:
            route = _route_for(goal, mode)
    else:                             # created
        goal = _clip(text, MAX_GOAL_CHARS)
        focus = _clip(text, MAX_FOCUS_CHARS)
        route = _route_for(goal, mode)
        reason = "первое направление беседы выбрано из текущего запроса"

    if not goal and transition == "created":
        goal = _clip(text, MAX_GOAL_CHARS)
    if goal:
        goal = _clip(goal, MAX_GOAL_CHARS)
    if focus:
        focus = _clip(focus, MAX_FOCUS_CHARS)
    if mode == "clarify":
        route = []
    elif goal and not route and transition not in ("stop",):
        route = _route_for(goal, mode)
    route = [_clip(item, 160) for item in route if str(item).strip()][:MAX_ROUTE_ITEMS]
    alternatives = [_clip(item, 160) for item in alternatives if str(item).strip()][:MAX_ALTERNATIVES]
    abandoned = _advance_abandoned(prev, goal, transition)

    history = _advance_history(prev, transition, text, old_goal or old_focus, goal or focus, reason)
    return ConversationTrajectory(
        conversation_id=cid,
        version=version,
        transition=transition,
        mode=mode,
        goal=goal,
        focus=focus,
        route=route,
        alternatives=alternatives,
        abandoned=abandoned,
        reason=reason,
        history=history,
        last_message=_clip(text, 500),
    )


def memory_query(message: str, recent_turns: Sequence[dict], trajectory: ConversationTrajectory) -> str:
    """Собрать запрос памяти по разговору, не утаскивая старый фокус после поворота."""
    current = _clip(message, 1200)
    parts = [current]
    clean_transition = trajectory.transition in ("pivot", "reset")
    revise = trajectory.transition == "revise"
    if trajectory.goal and not clean_transition:
        parts.append("Текущая цель: " + trajectory.goal)
    if trajectory.focus and trajectory.focus != current and not clean_transition:
        parts.append("Текущий фокус: " + trajectory.focus)
    elif clean_transition and trajectory.goal and trajectory.goal != current:
        parts.append("Новое направление: " + trajectory.goal)
    if clean_transition or revise:
        return _clip("\n".join(dict.fromkeys(p for p in parts if p)), 1800)

    if _is_continuation(message) or _is_trivial(message):
        parts = [p for p in (trajectory.goal, trajectory.focus, current) if p]
    else:
        # Один ближайший прежний ход помогает местоимениям («а это?», «почему?»),
        # но не заливает запрос всей историей старых задач.
        recent = ""
        for turn in reversed(list(recent_turns or [])):
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role") or "")
            if role not in ("user", "assistant"):
                continue
            content = _clip(turn.get("content") or turn.get("text") or "", 500)
            if not content or content == current or _is_trivial(content):
                continue
            recent = content
            break
        if recent:
            parts.append("Ближайший контекст: " + recent)
    return _clip("\n".join(dict.fromkeys(p for p in parts if p)), 1800)


def system_block(trajectory: ConversationTrajectory) -> str:
    """Компактная инструкция для модели; показывает состояние и правила перехода."""
    route = "\n".join(f"  {i}. {_clip(item, 180)}" for i, item in enumerate(trajectory.route, 1)) or "  (маршрут ещё не выбран)"
    alternatives = "\n".join(f"  - {_clip(item, 180)}" for item in trajectory.alternatives[:MAX_ALTERNATIVES]) or "  (модель может предложить альтернативы, если они полезны)"
    abandoned = ", ".join(_clip(x, 100) for x in trajectory.abandoned[-4:]) or "—"
    return f"""[CONVERSATION_TRAJECTORY · Phase6]
version={trajectory.version} transition={trajectory.transition} mode={trajectory.mode}
goal: {_clip(trajectory.goal, MAX_GOAL_CHARS) or '—'}
focus: {_clip(trajectory.focus, MAX_FOCUS_CHARS) or '—'}
route:
{route}
alternatives:
{alternatives}
replaced_or_paused_directions: {abandoned}
why: {_clip(trajectory.reason, 240) or '—'}

Rules:
1. Новейшее сообщение пользователя в любой момент может уточнить, исправить, остановить, отменить, сменить фокус/направление или задать новую задачу. Оно сильнее старой цели, плана, памяти, ответов ассистента и предположений модели; применяй правку к тому, что затрагивает.
2. `pivot`/`reset`: сразу убрать несовместимые старые подцели, маршрут, альтернативы, `todo_write` и незавершённые действия; не делать старое «заодно». Сохранять только явно запрошенное и непротиворечивые проверенные факты.
3. `revise`: не защищать старую гипотезу; пересмотреть подцели, следующий шаг, память и инструменты по исправлению. Новые данные или ошибка меняют маршрут.
4. Самоорганизация: выбрать минимальный полезный маршрут, выделить подцели, упорядочить зависимости, параллелить независимое, проверять результат и адаптироваться. Если `todo_write` используется, заменить несовместимые пункты. Предлагать альтернативы только если полезно.
5. Держать ответ и действия на текущем разговоре, не возвращаться к заменённым темам. `mode=clarify`: один короткий вопрос о новом направлении. `mode=paused`: не начинать новую работу без просьбы. `continue` сохраняет курс; `stop` останавливает шаг.
6. Отделять выбранный маршрут от доказанного результата; не утверждать скрытых действий или настоящего AGI."""


def orchestration_hint() -> str:
    return (
        "Phase6 conversation trajectory: на каждом ходу пересматривай маршрут по новейшей реплике; "
        "явная смена фокуса, правка, отмена или новая задача отменяют несовместимые старые шаги; "
        "сохраняй текущий фокус, а не уходить в старую тему; пользователь может изменить траекторию в моменте."
    )
