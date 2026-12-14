# -*- coding: utf-8 -*-
"""Инструменты чата: локальные (память, интернет) и MCP-инструменты pulsenet-unified
(triplex_*, web_*, image_generate, activity_recent).

Каждый инструмент описан JSON-схемой. Модель вызывает их текстовым протоколом
(см. toolcalls.py); результат для модели — короткий читаемый текст с номерами источников,
а для интерфейса — подпись, источники и (для image_generate) вложение с картинкой.

Раньше здесь было только 4 захардкоженных имени — из-за этого модель не знала про
image_generate и отвечала «я текстовая нейросеть». Теперь каталог собирается динамически:
локальные инструменты + инструменты, обнаруженные через MCP list_tools().
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import threading

from .toolcalls import COMMANDS, agent_limits
from .toolguard import (call_signature, format_validation_error, tool_risk,
                        unknown_tool_message, validate_call)
from .workspace import Workspace, WorkspaceError
from .filetools import FileSandbox, FileError, MAX_HITS, MAX_LIST_FILES
from .user_files import UserFilesError
from .shelltool import ShellRunner, ShellError

MEMORY_TOOLS = ("memory_search", "memory_remember")
MEMORY_THINK_TOOLS = ("memory_think", "memory_feedback", "memory_impulses")
WEB_TOOLS = ("web_search", "web_fetch")
IMAGE_TOOL = "image_generate"
SKILL_TOOLS = ("skill_list", "skill_search", "skill_read", "skill_write", "skill_patch",
               "skill_rollback")
NOTE_TOOLS = ("note_write", "note_append", "note_read", "note_list")
FILE_TOOLS = ("file_list", "file_read", "file_grep", "file_outline", "file_symbol",
              "file_write", "file_patch", "file_multi_patch")
ATTACH_TOOLS = ("attach_list", "attach_read", "attach_search")
PLAN_TOOL = "todo_write"
WORKSPACE_TOOLS = SKILL_TOOLS + NOTE_TOOLS + (PLAN_TOOL,)
TODO_STATUS = ("pending", "in_progress", "done", "blocked")
SUBAGENT_TOOL = "subagent"
# Голосовой ход не должен уходить в долгий обход файлов и кода: там важна
# задержка ответа, а не полнота инструментов. Список расширяется VOICE_TOOL_ALLOW.
VOICE_TOOLS = (
    "memory_search", "memory_remember", "memory_think", "memory_feedback",
    "web_search", "web_fetch",
    "triplex_search", "triplex_think", "triplex_feedback",
    "image_generate", "note_write", "todo_write", "tool_result_read",
)


def voice_tool_allowlist(env: Optional[dict] = None) -> Optional[set]:
    """Инструменты голосового хода. None — не ограничивать (VOICE_TOOL_ALLOW=all)."""
    env = env or {}
    raw = str(env.get("VOICE_TOOL_ALLOW", "") or "").strip()
    if raw.lower() in ("all", "*"):
        return None
    if raw:
        return {x.strip() for x in raw.split(",") if x.strip()}
    return set(VOICE_TOOLS)

# Полные результаты инструментов хода: модель видит компактную версию, а архив
# позволяет дочитать середину без повторного и дорогого вызова инструмента.
RESULT_TOOL = "tool_result_read"
SHELL_TOOL = "shell_run"
# Инструменты, которые меняют общее состояние: в одном шаге они идут строго по очереди.
_MEMORY_WRITES = frozenset({
    "memory_remember", "memory_feedback",
    "triplex_ingest", "triplex_assert", "triplex_supersede", "triplex_retract",
    "triplex_confirm", "triplex_feedback", "triplex_task_begin", "triplex_task_end",
    "triplex_link", "triplex_define_relation", "triplex_distill", "triplex_consolidate",
    "memory_impulses", "triplex_impulses",
})
SEQUENTIAL_TOOLS = frozenset({PLAN_TOOL, "skill_write", "skill_patch", "skill_rollback",
                              "note_write", "note_append",
                               "file_write", "file_patch", "file_multi_patch",
                              SHELL_TOOL,
                              "memory_remember", "memory_feedback", "memory_think", "memory_search",
                              "memory_context", *_MEMORY_WRITES})
# Субагенту не даём: рекурсия, план и любые записи — их делает основной агент.
SUBAGENT_DENY = frozenset({SUBAGENT_TOOL, PLAN_TOOL, "skill_write", "skill_patch", "skill_rollback",
                           "note_write", "note_append", "file_write", "file_patch",
                           "file_multi_patch", "memory_remember", "memory_feedback",
                           *_MEMORY_WRITES})

SPECS: Dict[str, dict] = {
    "memory_search": {
        "description": "Поиск по памяти пользователя: факты с fact_id, фрагменты документов и путь мысли. "
                       "fact_id и thought_id из ответа нужны для memory_feedback.",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string"},
                                      "k": {"type": "integer", "minimum": 1, "maximum": 20}},
                       "required": ["query"]},
    },
    "memory_remember": {
        "description": "Сохранить в память важный факт или заметку. Факты извлекаются в фоне.",
        "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                       "required": ["text"]},
    },
    "memory_think": {
        "description": "Пустить активационный импульс по графу памяти: вернуть пути мысли, альтернативы, "
                       "открытые вопросы, конфликты и thought_id. Используй, когда нужно проверить гипотезу "
                       "или понять, чего не хватает в памяти.",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string"},
                                      "goal": {"type": "string"},
                                      "k": {"type": "integer", "minimum": 1, "maximum": 20},
                                      "steps": {"type": "integer", "minimum": 1, "maximum": 8}},
                       "required": ["query"]},
    },
    "memory_feedback": {
        "description": "Оценить мысль из memory_think/memory_search: укрепить полезные факты или ослабить "
                       "ошибочные. thought_id и fact_ids бери из ответа памяти; если они не переданы, "
                       "берутся из последней мысли этого хода. valence от -1 до 1. "
                       "Используй только при явном подтверждении или опровержении.",
        "parameters": {"type": "object",
                       "properties": {"thought_id": {"type": "string"},
                                      "fact_ids": {"type": "array", "items": {"type": "string"}},
                                      "valence": {"type": "number", "minimum": -1, "maximum": 1},
                                      "outcome": {"type": "string"}},
                       "required": ["thought_id", "fact_ids", "valence"]},
    },
    "memory_impulses": {
        "description": "Автономные мысли: дистиллят принятых импульсов в кандидаты на заметку или скилл. "
                       "Возвращает цель, путь, открытые вопросы и thought_ids. Ничего не публикует сам: "
                       "реши, что записать через note_write или skill_write.",
        "parameters": {"type": "object",
                       "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 20},
                                      "min_count": {"type": "integer", "minimum": 1, "maximum": 10}}},
    },
    "web_search": {
        "description": "Поиск в интернете до 3 запросов сразу. Возвращает пронумерованные источники "
                       "с выдержками; в ответе ссылайся на них как [1], [2].",
        "parameters": {"type": "object",
                       "properties": {"queries": {"type": "array", "items": {"type": "string"},
                                                  "minItems": 1, "maxItems": 3}},
                       "required": ["queries"]},
    },
    "web_fetch": {
        "description": "Прочитать публичную веб-страницу по адресу http(s).",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                       "required": ["url"]},
    },
    "skill_list": {
        "description": "Список твоих навыков (name — описание). Загрузи нужный через skill_read.",
        "parameters": {"type": "object", "properties": {}},
    },
    "skill_search": {
        "description": "Поиск по именам, триггерам и тексту навыков. Возвращает релевантные "
                       "навыки с фрагментом совпадения; полный текст загружай через skill_read.",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string"},
                                      "k": {"type": "integer", "minimum": 1, "maximum": 10}},
                       "required": ["query"]},
    },
    "skill_read": {
        "description": "Полная инструкция навыка по имени. Читай перед задачей, похожей на навык.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                       "required": ["name"]},
    },
    "skill_write": {
        "description": "Создать или заменить навык: как делать повторяемую задачу. Прежняя версия "
                       "сохраняется. Пиши короткие пошаговые инструкции, без личных данных и секретов.",
        "parameters": {"type": "object",
                       "properties": {
                           "name": {"type": "string", "description": "slug: a-z, 0-9, дефис"},
                           "description": {"type": "string",
                                           "description": "когда применять навык (одна строка)"},
                           "body": {"type": "string", "description": "инструкция в markdown"}},
                       "required": ["name", "description", "body"]},
    },
    "skill_patch": {
        "description": "Точечно поправить навык: заменить фрагмент old на new (old встречается ровно раз).",
        "parameters": {"type": "object",
                       "properties": {"name": {"type": "string"}, "old": {"type": "string"},
                                      "new": {"type": "string"}},
                       "required": ["name", "old", "new"]},
    },
    "skill_rollback": {
        "description": "Вернуть прежнюю версию навыка (version=-1 — предыдущая).",
        "parameters": {"type": "object",
                       "properties": {"name": {"type": "string"},
                                      "version": {"type": "integer"}},
                       "required": ["name"]},
    },
    "note_write": {
        "description": "Записать заметку (markdown). image_url — картинка из image_generate, "
                       "вставляется в заметку. kind=self — самонаблюдение о себе и о работе, "
                       "оно попадёт в твой контекст в следующих сессиях.",
        "parameters": {"type": "object",
                       "properties": {"title": {"type": "string"}, "body": {"type": "string"},
                                      "tags": {"type": "array", "items": {"type": "string"}},
                                      "kind": {"type": "string", "enum": ["note", "self"]},
                                      "image_url": {"type": "string"}},
                       "required": ["title", "body"]},
    },
    "note_append": {
        "description": "Дописать в существующую заметку (и при необходимости добавить картинку).",
        "parameters": {"type": "object",
                       "properties": {"title": {"type": "string"}, "text": {"type": "string"},
                                      "image_url": {"type": "string"}},
                       "required": ["title"]},
    },
    "note_read": {
        "description": "Прочитать заметку по заголовку.",
        "parameters": {"type": "object", "properties": {"title": {"type": "string"}},
                       "required": ["title"]},
    },
    "note_list": {
        "description": "Список заметок (заголовок, тип, теги, дата).",
        "parameters": {"type": "object",
                       "properties": {"kind": {"type": "string", "enum": ["note", "self"]}}},
    },
    "file_list": {
        "description": "Найти текстовые файлы по glob в разрешённых корнях (workspace и корни кода).",
        "parameters": {"type": "object",
                       "properties": {"pattern": {"type": "string"},
                                      "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                       "required": ["pattern"]},
    },
    "file_read": {
        "description": "Прочитать текстовый файл с номерами строк (до 300 строк за вызов).",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"},
                                      "start": {"type": "integer", "minimum": 1},
                                      "end": {"type": "integer", "minimum": 1}},
                       "required": ["path"]},
    },
    "file_grep": {
        "description": "Найти текст или regex по файлам с контекстом и полными путями.",
        "parameters": {"type": "object",
                       "properties": {"pattern": {"type": "string"},
                                      "glob": {"type": "string"},
                                      "regex": {"type": "boolean"},
                                      "context": {"type": "integer", "minimum": 0, "maximum": 3},
                                      "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                       "required": ["pattern"]},
    },
    "file_outline": {
        "description": "Карта файла: классы, функции, заголовки с номерами строк. Сначала outline, "
                       "потом file_symbol для нужного фрагмента — это дешевле полного чтения.",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"},
                                      "limit": {"type": "integer", "minimum": 1, "maximum": 200}},
                       "required": ["path"]},
    },
    "file_symbol": {
        "description": "Показать фрагмент файла по имени символа из file_outline (с контекстом).",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"},
                                      "symbol": {"type": "string"},
                                      "context": {"type": "integer", "minimum": 0, "maximum": 10}},
                       "required": ["path", "symbol"]},
    },
    "file_write": {
        "description": "Создать или заменить текстовый файл в workspace. Прежняя версия сохраняется в .file_history.",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                       "required": ["path", "content"]},
    },
    "file_patch": {
        "description": "Точечно заменить фрагмент файла: old должен встречаться ровно один раз.",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}, "old": {"type": "string"},
                                      "new": {"type": "string"}},
                       "required": ["path", "old", "new"]},
    },
    "file_multi_patch": {
        "description": "Несколько точечных замен за один вызов и одну атомарную запись. "
                       "Каждый old обязан встречаться ровно один раз; при ошибке файл не меняется.",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"},
                                      "edits": {"type": "array", "minItems": 1, "items": {
                                          "type": "object",
                                          "properties": {"old": {"type": "string"},
                                                         "new": {"type": "string"}},
                                          "required": ["old", "new"]}}},
                       "required": ["path", "edits"]},
    },
    "attach_list": {
        "description": "Список файлов, которые пользователь прикреплял к чату: id, имя, размер, тип. "
                       "Используй, если нужно вспомнить id вложения из прошлых сообщений.",
        "parameters": {"type": "object", "properties": {}},
    },
    "attach_read": {
        "description": "Прочитать текст или код прикреплённого файла по id (до 8000 символов за вызов, "
                       "offset — продолжение). Для изображения вернёт метаданные. "
                       "Если в сообщении один файл, file_id можно не указывать.",
        "parameters": {"type": "object",
                       "properties": {"file_id": {"type": "string"},
                                      "offset": {"type": "integer", "minimum": 0},
                                      "limit": {"type": "integer", "minimum": 200, "maximum": 8000}},
                       "required": []},
    },
    "attach_search": {
        "description": "Найти текст или regex в прикреплённом файле с контекстом строк. "
                       "Если в сообщении один файл, file_id можно не указывать.",
        "parameters": {"type": "object",
                       "properties": {"file_id": {"type": "string"},
                                      "pattern": {"type": "string"},
                                      "regex": {"type": "boolean"},
                                      "context": {"type": "integer", "minimum": 0, "maximum": 3},
                                      "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
                       "required": ["pattern"]},
    },
    SHELL_TOOL: {
        "description": "Выполнить shell-команду PowerShell в разрешённой рабочей директории. "
                       "Доступно только если SHELL_ENABLED=1 и пользователь указан в SHELL_ACCESS_USERS. "
                       "Используй для диагностики, git, сборки, тестов; опасные/разрушающие команды не запускай без явного запроса. "
                       "Возвращает exit_code, stdout, stderr, cwd, duration_ms.",
        "parameters": {"type": "object",
                       "properties": {"command": {"type": "string", "description": "Команда PowerShell"},
                                      "cwd": {"type": "string", "description": "Рабочая директория внутри разрешённых корней (необязательно)"},
                                      "timeout_sec": {"type": "integer", "minimum": 5, "maximum": 180}},
                       "required": ["command"]},
    },
    RESULT_TOOL: {
        "description": "Дочитать полный результат инструмента из архива хода. В компактном "
                       "результате есть id (r1, r2, …); offset/limit выбирают фрагмент. "
                       "Используй, если в результате была пометка об обрезке.",
        "parameters": {"type": "object",
                       "properties": {"id": {"type": "string"},
                                      "offset": {"type": "integer", "minimum": 0},
                                      "limit": {"type": "integer", "minimum": 200, "maximum": 8000}},
                       "required": ["id"]},
    },
    SUBAGENT_TOOL: {
        "description": "Делегировать самостоятельную подзадачу субагенту. Профиль выбери сам: "
                       "explore — код и файлы, researcher — интернет/память/документация, "
                       "coder — подготовить точный патч по коду, reviewer — проверить решение или код; "
                       "general/auto — универсальный. Субагент работает сам, его вызовы видны в трассе, "
                       "а в ответ приходит итог. Несколько subagent в одном шаге выполняются параллельно. "
                       "Субагент не пишет в навыки, заметки, план и файлы.",
        "parameters": {"type": "object",
                       "properties": {"task": {"type": "string", "description": "что сделать и что вернуть"},
                                      "context": {"type": "string",
                                                  "description": "необязательно: нужный кусок вопроса пользователя"},
                                      "agent": {"type": "string",
                                                "enum": ["auto", "general", "explore", "researcher",
                                                         "coder", "reviewer"],
                                                "description": "профиль субагента; auto — выбрать по задаче"},
                                      "tools": {"type": "array", "items": {"type": "string"},
                                                "description": "необязательно: какие инструменты дать"}},
                       "required": ["task"]},
    },
    "todo_write": {
        "description": "План на текущую задачу: полностью заменяет список. Используй для задач из "
                       "нескольких шагов; отмечай in_progress и done по ходу работы.",
        "parameters": {"type": "object",
                       "properties": {"items": {"type": "array", "items": {
                           "type": "object",
                           "properties": {"text": {"type": "string"},
                                          "status": {"type": "string", "enum": list(TODO_STATUS)}},
                           "required": ["text"]}}},
                       "required": ["items"]},
    },
    IMAGE_TOOL: {
        "description": "Создать изображение по текстовому описанию. Локальный EasyDiffusion, "
                       "при недоступности — онлайн-бэкенд. Картинка сразу приходит в чат вложением; "
                       "промпт формулируй сам(а), улучшаторы не нужны.",
        "parameters": {"type": "object",
                       "properties": {
                           "prompt": {"type": "string", "description": "Описание изображения"},
                           "width": {"type": "integer", "minimum": 64, "maximum": 1536},
                           "height": {"type": "integer", "minimum": 64, "maximum": 1536},
                           "steps": {"type": "integer", "minimum": 1, "maximum": 60},
                           "seed": {"type": "integer"},
                           "negative_prompt": {"type": "string"},
                       },
                       "required": ["prompt"]},
    },
}


# Потолки времени для веб-инструментов: зависший сетевой запрос раньше держал весь ход.
WEB_SEARCH_TIMEOUT = 60.0
WEB_FETCH_TIMEOUT = 45.0
# Архив результата ограничен, чтобы один гигантский ответ не съел память процесса.
ARCHIVE_RESULT_CHARS = 200_000


def _run_async(coro, timeout: float):
    """Корутина веб-модуля из рабочего потока чата: свой цикл событий и потолок времени."""
    return asyncio.run(asyncio.wait_for(coro, timeout))


@dataclass
class Outcome:
    ok: bool
    text: str                      # то, что увидит модель
    label: str                     # короткая подпись для интерфейса
    detail: str = ""
    sources: List[dict] = field(default_factory=list)
    image: Optional[dict] = None   # вложение для SSE-события image (только image_generate)


def _clip(value: Any, n: int) -> str:
    s = str(value or "").replace("\r", " ").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def _str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def _thought_brief(thought: Any, limit: int = 6) -> List[str]:
    """Компактный путь мысли для модели: не весь JSON, а направление и источники."""
    if not isinstance(thought, dict) or thought.get("status") not in ("ok", "conflict"):
        return []
    goal = _str(thought.get("goal"))
    head = "Путь мысли" + (f" к цели «{_clip(goal, 60)}»" if goal else "") + ":"
    lines = [head]
    path = thought.get("path") or []
    for i, item in enumerate(path[:limit], 1):
        text = _clip(item.get("text") or item.get("fact_id") or "?", 130)
        bits = []
        fid = _str(item.get("fact_id"))
        if fid:
            bits.append(fid)
        rel = _str(item.get("relation"))
        if rel:
            bits.append(rel)
        try:
            bits.append(f"активация {float(item.get('activation')):.2f}")
        except (TypeError, ValueError):
            pass
        src = item.get("source") or {}
        if isinstance(src, dict) and src.get("doc_id"):
            bits.append(_clip(src["doc_id"], 24))
        lines.append(f"{i}. {text}" + (" [" + ", ".join(bits) + "]" if bits else ""))
    if len(path) > limit:
        lines.append(f"… ещё {len(path) - limit} звеньев")
    if thought.get("status") == "conflict":
        lines.append("Внимание: в памяти есть конфликтующие факты по этой теме.")
    return lines


def _web_module():
    """Модуль веб-поиска. Импорт ленивый: без httpx чат работает, просто без интернета."""
    try:
        from .unified_mcp import web          # noqa: WPS433 (импорт внутри функции намеренно)
        return web
    except ImportError:
        return None


# Профили субагентов: основной агент выбирает их сам по формулировке подзадачи.
# tools — предпочтительный набор; запись и рекурсия остаются запрещены для всех.
SUBAGENT_PROFILES: Dict[str, dict] = {
    "general": {
        "description": "универсальный исполнитель: соберёт данные доступными чтениями и вернёт итог",
        "keywords": (),
        "tools": (),
        "persona": "",
    },
    "explore": {
        "description": "изучить код или файлы: структура, символы, места вызовов, связи модулей",
        "keywords": ("код", "файл", "функци", "класс", "метод", "модул", "символ", "вызов",
                     "репозитор", "структур", "исходник", "изучи", "исследуй", "проект",
                     "архитектур", "зависимост", "code", "repo", "source", "explore"),
        "tools": ("file_list", "file_read", "file_grep", "file_outline", "file_symbol",
                  "skill_list", "skill_read", "skill_search",
                  "memory_search", "memory_think", "triplex_search", "triplex_think"),
        "persona": "Ты — субагент-исследователь кода. Сначала file_list/file_grep, затем "
                   "file_outline и file_symbol. Возвращай точные пути и номера строк.",
    },
    "researcher": {
        "description": "найти внешние факты, документацию, новости и источники; проверить память",
        "keywords": ("найди", "поиск", "интернет", "новост", "документац", "стать", "сравни",
                     "источник", "курс", "погод", "цен", "web", "search", "research", "docs"),
        "tools": ("web_search", "web_fetch", "memory_search", "memory_think", "memory_feedback",
                  "triplex_search", "triplex_think", "triplex_feedback",
                  "skill_list", "skill_read", "skill_search"),
        "persona": "Ты — субагент-исследователь. Ищи в интернете и памяти, опирайся на источники "
                   "и возвращай выдержки с ссылками; не выдумывай факты.",
    },
    "coder": {
        "description": "подготовить правку кода: найти символы, прочитать реализацию, предложить патч",
        "keywords": ("исправ", "патч", "рефактор", "баг", "ошибк", "тест", "добав", "измени",
                     "реализ", "patch", "fix", "bug", "refactor", "code", "test"),
        "tools": ("file_list", "file_read", "file_grep", "file_outline", "file_symbol",
                  "skill_list", "skill_read", "skill_search",
                  "memory_search", "memory_think", "triplex_search", "triplex_think"),
        "persona": "Ты — субагент-кодер. Файлы не записывай: верни точные фрагменты old/new "
                   "для file_patch/file_multi_patch, список затронутых файлов и проверки.",
    },
    "reviewer": {
        "description": "проверить решение или код: риски, несостыковки, пропущенные тесты",
        "keywords": ("провер", "ревью", "оцен", "риск", "коррект", "review", "verify",
                     "audit", "check", "тест"),
        "tools": ("file_list", "file_read", "file_grep", "file_outline", "file_symbol",
                  "memory_search", "memory_think", "triplex_search", "triplex_think",
                  "web_search", "web_fetch"),
        "persona": "Ты — субагент-ревьюер. Ищи конкретные проблемы и места в коде, "
                   "не пересказывай задачу; верни список рисков с путями и строками.",
    },
}
SUBAGENT_PROFILE_NAMES = tuple(SUBAGENT_PROFILES)


def select_agent_profile(task: str, available: Optional[List[str]] = None) -> str:
    """Автономный выбор профиля по тексту подзадачи; general — если признаков нет.

    Это не классификатор, а дешёвая эвристика: явный профиль из вызова всегда
    сильнее. Профиль, у которого нет ни одного доступного инструмента, пропускается.
    """
    text = str(task or "").lower()
    best, best_score = "general", 0
    for name, profile in SUBAGENT_PROFILES.items():
        if name == "general":
            continue
        allowed_tools = profile.get("tools") or ()
        if available is not None and allowed_tools and not any(t in available for t in allowed_tools):
            continue
        score = sum(1 for kw in profile.get("keywords") or () if kw in text)
        if score > best_score:
            best, best_score = name, score
    return best


def profile_tools(name: str, available: List[str]) -> List[str]:
    """Инструменты профиля, пересечённые с реально доступными в этом ходе."""
    profile = SUBAGENT_PROFILES.get(name) or SUBAGENT_PROFILES["general"]
    preferred = [t for t in (profile.get("tools") or ()) if t in available]
    if not preferred:
        preferred = [t for t in available if t not in SUBAGENT_DENY]
    # Архив результатов — сквозной инструмент хода: нужен любому профилю,
    # иначе обрезанный результат нельзя дочитать.
    if RESULT_TOOL in available and RESULT_TOOL not in preferred:
        preferred.append(RESULT_TOOL)
    return preferred


def subagent_catalog() -> str:
    """Короткое описание профилей для системного промпта."""
    lines = [f"- {name}: {profile['description']}"
             for name, profile in SUBAGENT_PROFILES.items()]
    return ("Профили субагентов (выбирай сам по задаче, поле agent; auto — по тексту):\n"
            + "\n".join(lines))


class ChatTools:
    """Набор инструментов на один ход чата. Нумерация источников сквозная внутри хода."""

    def __init__(self, recall: Callable[[str, int], dict], remember: Callable[[str], dict],
                 web: Any = None, mcp_call: Optional[Callable] = None,
                 mcp_specs: Optional[Dict[str, dict]] = None,
                 workspace: Optional[Workspace] = None,
                 files: Optional[FileSandbox] = None,
                 on_event: Optional[Callable[[str, Any], None]] = None,
                 subagent: Optional[Callable[[str, List[str], str], "Outcome"]] = None,
                 memory: Any = None,
                 plan_load: Optional[Callable[[], List[dict]]] = None,
                 plan_save: Optional[Callable[[List[dict]], None]] = None,
                 attach_store: Any = None, attach_uid: str = "",
                 attach_files: Optional[List[dict]] = None,
                 shell: Optional[ShellRunner] = None):
        self._recall = recall
        self._remember = remember
        self.memory = memory
        self.shell = shell
        # workspace — навыки/заметки под data_unified; on_event(kind, payload) — события интерфейса
        # (план todo_write). Без них инструменты рабочего пространства не предлагаются.
        self.workspace = workspace
        self.files = files
        # Вложения чата: хранилище пользователя и метаданные файлов текущего хода.
        self.attach_store = attach_store
        self.attach_uid = str(attach_uid or "")
        self.attach_files = [dict(f) for f in (attach_files or []) if isinstance(f, dict)]
        self._on_event = on_event
        # subagent(task, requested_tools, profile) -> Outcome; подключается приложением (set_subagent)
        self._subagent = subagent
        # веб-инструменты трогают общий счётчик источников: при параллельном запуске — по очереди
        self._web_lock = threading.Lock()
        self.last_image: Optional[str] = None      # URL последней картинки хода — для note_write
        self._plan_save = plan_save
        self.todos: List[dict] = []
        if plan_load is not None:                  # durable-план прошлого хода/процесса
            try:
                self.todos = [dict(i) for i in (plan_load() or []) if isinstance(i, dict)]
            except Exception:                      # noqa: BLE001 — план не обязателен
                self.todos = []
        self.thought_id: str = ""                  # последняя мысль memory_search/think этого хода
        self.thought_path: List[str] = []
        self.gaps: List[dict] = []                 # сигналы нехватки знаний
        self.skills_used: List[str] = []           # какие навыки подгружены в этом ходе (для S-слоя)
        self.feedback_sent = False                 # авто-feedback за ход отправляется один раз
        # Архив полных результатов хода: модель видит компактную версию, а
        # tool_result_read дочитывает середину, не повторяя дорогой инструмент.
        self._archive: Dict[str, dict] = {}
        self._archive_lock = threading.Lock()
        self._archive_n = 0
        # web: None — взять модуль веб-поиска автоматически; False — веб выключен (тесты, без сети)
        self._web = _web_module() if web is None else (web or None)
        self._src_n = 0
        # mcp_call(name, args, timeout) — мост к pulsenet-unified. mcp_specs — имена и схемы,
        # полученные через list_tools(); если их нет, всё равно предлагаем image_generate.
        self._mcp_call = mcp_call
        self._mcp_specs: Dict[str, dict] = dict(mcp_specs or {})
        # image_generate — ядро: предлагаем его даже если discovery не вернул схемы.
        if mcp_call is not None and IMAGE_TOOL not in self._mcp_specs:
            self._mcp_specs[IMAGE_TOOL] = {"mcp_name": IMAGE_TOOL,
                                            "description": SPECS[IMAGE_TOOL]["description"],
                                            "parameters": SPECS[IMAGE_TOOL]["parameters"],
                                            "timeout": agent_limits()["image_timeout"]}

    # ---------- каталог ----------

    def set_subagent(self, fn: Callable[[str, List[str], str], "Outcome"]) -> None:
        self._subagent = fn

    def available(self, web: bool, memory: bool) -> List[str]:
        names: List[str] = list(MEMORY_TOOLS) if memory else []
        if memory:
            think = self.memory or getattr(self._recall, "__self__", None)
            if think is not None and hasattr(think, "think") and hasattr(think, "feedback"):
                names += list(MEMORY_THINK_TOOLS)
        # MCP-память идёт сразу за локальной: triplex_* отдают fact_id и thought_id,
        # без которых обратная связь по конкретному факту невозможна (PHASE4).
        if self._mcp_call is not None:
            names += [n for n in self._mcp_specs
                      if n.startswith("triplex_") and n not in names]
        if self._subagent is not None:
            names.append(SUBAGENT_TOOL)
        if web and self._web is not None:
            names += list(WEB_TOOLS)
        if self.workspace is not None:
            ws_names = [n for n in WORKSPACE_TOOLS
                        if self.workspace.skills_write or n not in ("skill_write", "skill_patch")]
            if self._on_event is None:
                ws_names = [n for n in ws_names if n != PLAN_TOOL]
            names += ws_names
        if self.files is not None:
            names += list(FILE_TOOLS)
        if self.attach_store is not None:
            names += list(ATTACH_TOOLS)
        if self.shell is not None and self.shell.allowed_for(self.attach_uid):
            names.append(SHELL_TOOL)
        # Архив полного результата нужен там, где результат может быть обрезан:
        # навыки, файлы, субагенты и уже сохранённые ответы. В минимальном ChatTools
        # без рабочего пространства не расширяем каталог — старые интеграции ждут
        # прежний список.
        if (self.workspace is not None or self.files is not None
                or self._subagent is not None or self._archive_n):
            names.append(RESULT_TOOL)
        if self._mcp_call is not None:
            names += [n for n in self._mcp_specs if n not in names]
        return names

    def specs(self, names: List[str]) -> Dict[str, dict]:
        """Схемы для выбранных имён: локальные из SPECS, MCP-инструменты — из list_tools()."""
        out = {}
        for n in names:
            spec = self._mcp_specs.get(n)
            if spec is not None:
                out[n] = {"description": spec.get("description", ""),
                          "parameters": spec.get("parameters") or {"type": "object", "properties": {}}}
            elif n in SPECS:
                out[n] = {"description": SPECS[n]["description"], "parameters": SPECS[n]["parameters"]}
        return out

    # ---------- архив результатов ----------

    def archive_result(self, name: str, text: str) -> str:
        """Сохранить полный результат хода и вернуть короткий id (r1, r2, …)."""
        body = str(text or "")
        if len(body) > ARCHIVE_RESULT_CHARS:
            body = body[:ARCHIVE_RESULT_CHARS] + "\n…(архив тоже ограничен)"
        with self._archive_lock:
            self._archive_n += 1
            rid = f"r{self._archive_n}"
            self._archive[rid] = {"id": rid, "name": name, "text": body}
        return rid

    def _result_read(self, args: dict) -> Outcome:
        rid = _str(args.get("id"))
        if not rid:
            return Outcome(False, "Укажи id сохранённого результата (r1, r2, …).", label="Архив")
        with self._archive_lock:
            item = self._archive.get(rid)
        if item is None:
            ids = ", ".join(sorted(self._archive, key=lambda x: (len(x), x))[:12]) or "нет"
            return Outcome(False, f"Результат «{rid}» не найден. В архиве: {ids}.", label="Архив")
        text = item["text"]
        offset = _int(args.get("offset"), 0, 0, len(text))
        limit = _int(args.get("limit"), 4000, 200, 8000)
        chunk = text[offset:offset + limit]
        end = offset + len(chunk)
        head = (f"Архив {rid} · {item['name']} · символы {offset}–{end} из {len(text)}\n")
        if end < len(text):
            chunk += f"\n…(продолжение: tool_result_read id={rid} offset={end})"
        return Outcome(True, head + chunk, label=f"Архив: {rid}",
                       detail=f"{item['name']}, символов: {len(text)}")

    def describe(self, name: str, args: dict) -> str:
        """Подпись до выполнения — показывается в интерфейсе, пока инструмент работает."""
        if name == IMAGE_TOOL:
            return f"Рисую: «{_clip(args.get('prompt'), 50)}»"
        if name == "memory_search":
            return f"Память: «{_clip(args.get('query'), 50)}»"
        if name == "memory_remember":
            return "Запоминаю"
        if name == "memory_think":
            return f"Думаю по памяти: «{_clip(args.get('query'), 50)}»"
        if name == "memory_feedback":
            return "Обратная связь по мысли"
        if name == RESULT_TOOL:
            return f"Архив результата: {_clip(args.get('id'), 20)}"
        if name in SKILL_TOOLS or name in NOTE_TOOLS:
            target = args.get("name") or args.get("title") or args.get("query") or ""
            verb = {"skill_list": "Навыки", "skill_search": "Ищу навык",
                    "skill_read": "Читаю навык", "skill_write": "Пишу навык",
                    "skill_patch": "Правлю навык", "skill_rollback": "Откатываю навык",
                    "note_write": "Пишу заметку",
                    "note_append": "Дополняю заметку", "note_read": "Читаю заметку",
                    "note_list": "Заметки"}[name]
            return f"{verb}: «{_clip(target, 50)}»" if target else verb
        if name in FILE_TOOLS:
            target = args.get("path") or args.get("pattern") or args.get("symbol") or ""
            verb = {"file_list": "Файлы", "file_read": "Читаю файл", "file_grep": "Ищу в файлах",
                    "file_outline": "Карта файла", "file_symbol": "Читаю символ",
                    "file_write": "Пишу файл", "file_patch": "Правлю файл",
                    "file_multi_patch": "Правлю файл"}[name]
            return f"{verb}: «{_clip(target, 60)}»" if target else verb
        if name in ATTACH_TOOLS:
            verb = {"attach_list": "Вложения", "attach_read": "Читаю вложение",
                    "attach_search": "Ищу во вложении"}[name]
            target = args.get("file_id") or args.get("pattern") or ""
            return f"{verb}: «{_clip(target, 50)}»" if target else verb
        if name == SHELL_TOOL:
            cmd = _clip(args.get("command"), 70)
            return f"Shell: «{cmd}»" if cmd else "Shell"
        if name == PLAN_TOOL:
            return f"План: {len(args.get('items') or [])} шагов"
        if name == SUBAGENT_TOOL:
            return f"Субагент: «{_clip(args.get('task'), 60)}»"
        if name == "web_search":
            qs = args.get("queries") or [args.get("query", "")]
            first = qs[0] if isinstance(qs, list) and qs else qs
            return f"Веб-поиск: «{_clip(first, 50)}»"
        if name == "web_fetch":
            return f"Открываю: {_clip(urlparse(_str(args.get('url'))).netloc or args.get('url'), 60)}"
        if name in self._mcp_specs:
            return f"{name}: {_clip(json.dumps(args, ensure_ascii=False), 60)}"
        return name

    # ---------- исполнение ----------

    def run(self, name: str, args: dict) -> Outcome:
        """Никогда не бросает исключения: ошибка инструмента становится результатом для модели."""
        args = args if isinstance(args, dict) else {}
        known = set(SPECS) | set(self._mcp_specs)
        if name not in known:
            # Опечатку в имени лечим подсказкой, а не исполнением «похожего» инструмента.
            return Outcome(False, unknown_tool_message(name, known), label="Нет инструмента",
                           detail=name)
        spec = self.specs([name]).get(name)
        if spec:
            args, errors, warnings = validate_call(name, args, spec)
            if errors:
                # Вызов с пустым обязательным полем не должен доходить до MCP/файлов:
                # это самый частый источник «действие выполнено» без действия.
                return Outcome(False, format_validation_error(name, errors),
                               label="Проверка аргументов",
                               detail="; ".join(str(e) for e in errors[:3]))
        try:
            if name == SUBAGENT_TOOL:
                if self._subagent is None:
                    return Outcome(False, "Субагенты недоступны в этом ходе.", label="Субагент")
                task = _str(args.get("task"))
                if not task:
                    return Outcome(False, "Пустая задача для субагента.", label="Субагент")
                context = _str(args.get("context"))
                if context:
                    task = f"{task}\nКонтекст: {context}"
                requested = args.get("tools")
                requested = [_str(x) for x in requested] if isinstance(requested, list) else []
                profile = _str(args.get("agent")) or "auto"
                return self._subagent(task, requested, profile)
            if name == RESULT_TOOL:
                return self._result_read(args)
            if name == SHELL_TOOL:
                if self.shell is None:
                    return Outcome(False, "Shell недоступен.", label="Shell")
                try:
                    res = self.shell.run(_str(args.get("command")), self.attach_uid,
                                         cwd=_str(args.get("cwd")),
                                         timeout_sec=args.get("timeout_sec"))
                except ShellError as exc:
                    return Outcome(False, str(exc), label="Shell: ошибка", detail=_clip(str(exc), 120))
                out = []
                if res.get("stdout"):
                    out.append(res["stdout"])
                if res.get("stderr"):
                    out.append(("STDERR:\n" if out else "") + res["stderr"])
                if not out:
                    out.append("(нет вывода)")
                if res.get("timeout"):
                    out.append(str(res.get("error") or "таймаут"))
                text = "\n".join(out)
                label = f"Shell: код {res.get('exit_code')}"
                if res.get("timeout"):
                    label = "Shell: таймаут"
                detail = f"cwd={_clip(res.get('cwd'), 60)} · {res.get('duration_ms', 0)} мс"
                return Outcome(bool(res.get("ok")), text, label=label, detail=detail)
            if name in WEB_TOOLS:
                with self._web_lock:
                    return self._run_web(name, args)
            if name == "memory_search":
                return self._memory_search(args)
            if name == "memory_remember":
                return self._memory_remember(args)
            if name == "memory_think":
                return self._memory_think(args)
            if name == "memory_feedback":
                return self._memory_feedback(args)
            if name == "memory_impulses":
                return self._memory_impulses(args)
            if name in WORKSPACE_TOOLS and self.workspace is not None:
                return self._workspace_tool(name, args)
            if name in ATTACH_TOOLS and self.attach_store is not None:
                return self._attach_tool(name, args)
            if name in FILE_TOOLS and self.files is not None:
                return self._file_tool(name, args)
            if name in self._mcp_specs and self._mcp_call is not None:
                return self._run_mcp(name, args)
            return Outcome(False, f"Неизвестный инструмент: {name}", label="Инструмент", detail=name)
        except TimeoutError:
            return Outcome(False, f"Инструмент {name} не ответил вовремя. Попробуй другой запрос или инструмент.",
                           label="Таймаут инструмента", detail="таймаут")
        except Exception as exc:                         # noqa: BLE001
            # У части исключений текст пустой (TimeoutError и др.): тогда показываем тип.
            text = str(exc) or type(exc).__name__
            return Outcome(False, f"Ошибка инструмента {name}: {text}", label="Ошибка инструмента",
                           detail=_clip(text, 120))

    # ---------- навыки, заметки, план ----------

    def _workspace_tool(self, name: str, args: dict) -> Outcome:
        ws = self.workspace
        label = {"skill_list": "Навыки", "skill_search": "Поиск навыков", "skill_read": "Навык",
                 "skill_write": "Навык", "skill_patch": "Навык", "note_write": "Заметка",
                 "note_append": "Заметка", "note_read": "Заметка", "note_list": "Заметки"}.get(name, "План")
        try:
            if name == PLAN_TOOL:
                return self._todo(args)
            if name == "skill_list":
                items = ws.skill_list()
                if not items:
                    return Outcome(True, "Навыков пока нет. Создай через skill_write.", label=label)
                text = "\n".join(f"{i['name']}: {i['description']}" for i in items)
                return Outcome(True, text, label=f"Навыки: {len(items)}")
            if name == "skill_search":
                query = _str(args.get("query"))
                if not query:
                    return Outcome(False, "Пустой запрос поиска навыков.", label=label)
                hits = ws.skill_search(query, _int(args.get("k"), 5, 1, 10))
                if not hits:
                    return Outcome(True, "Подходящих навыков не найдено.", label=label)
                lines = [f"- {h['name']} (релевантность {h['score']}): {h['description']}\n"
                         f"  {h['snippet']}" for h in hits]
                return Outcome(True, "\n".join(lines), label=f"Навыки: {len(hits)}",
                               detail=f"запрос: {_clip(query, 60)}")
            if name == "skill_read":
                skill = ws.skill_read(_str(args.get("name")))
                if skill["name"] not in self.skills_used:
                    self.skills_used.append(skill["name"])
                return Outcome(True, f"# {skill['name']}\n{skill['description']}\n\n{skill['body']}",
                               label=f"Навык: {skill['name']}", detail=_clip(skill["description"], 120))
            if name == "skill_write":
                res = ws.skill_write(_str(args.get("name")), _str(args.get("description")),
                                     _str(args.get("body")))
                return Outcome(True, f"Навык «{res['name']}» {('создан' if res['status'] == 'created' else 'обновлён')}.",
                               label=f"Навык сохранён: {res['name']}", detail=res["status"])
            if name == "skill_patch":
                res = ws.skill_patch(_str(args.get("name")), _str(args.get("old")), _str(args.get("new")))
                return Outcome(True, f"Навык «{res['name']}» исправлен.", label=f"Навык исправлен: {res['name']}")
            if name == "skill_rollback":
                version = _int(args.get("version"), -1, -10, 0)
                res = ws.skill_rollback(_str(args.get("name")), version)
                return Outcome(True, f"Навык «{res['name']}» откатан к версии {res['version']}.",
                               label=f"Навык откатан: {res['name']}")
            if name == "note_write":
                image = args.get("image_url")
                if image == "last":
                    image = self.last_image
                tags = args.get("tags") or []
                res = ws.note_write(_str(args.get("title")), _str(args.get("body")),
                                    tags=[_str(t) for t in tags] if isinstance(tags, list) else [],
                                    kind=_str(args.get("kind")) or "note",
                                    image_url=_str(image) or None)
                return Outcome(True, f"Заметка сохранена: {res['slug']} ({res['kind']}).",
                               label=f"Заметка: {_clip(args.get('title'), 40)}",
                               detail=res["kind"])
            if name == "note_append":
                image = args.get("image_url")
                if image == "last":
                    image = self.last_image
                res = ws.note_append(_str(args.get("title")), _str(args.get("text")),
                                     image_url=_str(image) or None)
                return Outcome(True, f"Заметка дополнена: {res['slug']}.",
                               label=f"Заметка дополнена: {_clip(args.get('title'), 40)}")
            if name == "note_read":
                note = ws.note_read(_str(args.get("title")))
                return Outcome(True, f"# {note['title']}\n{note['body']}",
                               label=f"Заметка: {_clip(note['title'], 40)}")
            if name == "note_list":
                items = ws.note_list(kind=_str(args.get("kind")) or None)
                if not items:
                    return Outcome(True, "Заметок пока нет.", label="Заметки")
                text = "\n".join(f"{i['title']} [{i['kind']}] {i['tags']}".rstrip() for i in items)
                return Outcome(True, text, label=f"Заметки: {len(items)}")
        except WorkspaceError as exc:
            return Outcome(False, str(exc), label=f"{label}: ошибка", detail=_clip(exc, 120))
        return Outcome(False, f"Неизвестный инструмент: {name}", label="Инструмент", detail=name)

    def _file_tool(self, name: str, args: dict) -> Outcome:
        """Файловые инструменты: песочница и лимиты живут в FileSandbox."""
        fs = self.files
        try:
            if name == "file_list":
                res = fs.list(_str(args.get("pattern")) or "**/*",
                              _int(args.get("limit"), 20, 1, MAX_LIST_FILES))
                lines = [f"{f['root']}/{f['path']} ({f['bytes']} б)" for f in res["files"]]
                text = "\n".join(lines) if lines else "Файлов не найдено."
                if res["truncated"]:
                    text += f"\n… показано {len(res['files'])} из {res['matched']}"
                return Outcome(True, text, label=f"Файлы: {res['matched']}")
            if name == "file_read":
                end = _int(args.get("end"), 0, 0, 10 ** 7) or None
                res = fs.read(_str(args.get("path")), _int(args.get("start"), 1, 1, 10 ** 7), end)
                return Outcome(True, f"{res['path']} (строки {res['from']}–{res['to']} из {res['lines_total']})\n"
                                      f"{res['text']}", label=f"Файл: {_clip(res['path'], 50)}")
            if name == "file_grep":
                res = fs.grep(_str(args.get("pattern")), _str(args.get("glob")) or "**/*",
                              regex=bool(args.get("regex")),
                              context=_int(args.get("context"), 1, 0, 3),
                              limit=_int(args.get("limit"), MAX_HITS, 1, MAX_HITS))
                if not res["hits"]:
                    return Outcome(True, "Совпадений не найдено.", label="Поиск по файлам")
                rows = []
                for h in res["hits"]:
                    rows.append(f"{h['root']}/{h['path']}:{h['line']}: {h['match']}")
                text = "\n".join(rows)
                if res["truncated"]:
                    text += "\n… есть ещё совпадения"
                return Outcome(True, text, label=f"Поиск: {len(res['hits'])} совпадений")
            if name == "file_outline":
                res = fs.outline(_str(args.get("path")),
                                 _int(args.get("limit"), 120, 1, 200))
                rows = []
                for s in res["symbols"]:
                    sig = str(s.get("signature") or "")
                    end = s.get("end")
                    span = f"{s.get('line')}-{end}" if end and end != s.get("line") else str(s.get("line"))
                    rows.append(f"L{span} {s.get('kind')} {s.get('qualname')}{sig}")
                text = "\n".join(rows) if rows else "Определений не найдено."
                if res["truncated"]:
                    text += f"\n… показано {len(res['symbols'])} из {res['matched']}"
                return Outcome(True, f"{res['path']} ({res['lines_total']} строк)\n{text}",
                               label=f"Карта: {_clip(res['path'], 50)}",
                               detail=f"символов: {len(res['symbols'])}")
            if name == "file_symbol":
                res = fs.symbol(_str(args.get("path")), _str(args.get("symbol")),
                                _int(args.get("context"), 2, 0, 10))
                sym = res["symbol"]
                return Outcome(True, f"{res['path']}: {sym.get('kind')} {sym.get('qualname')} "
                                      f"(строки {res['from']}–{res['to']} из {res['lines_total']})\n"
                                      f"{res['text']}",
                               label=f"Символ: {_clip(sym.get('name'), 40)}",
                               detail=f"{res['path']}")
            if name == "file_write":
                res = fs.write(_str(args.get("path")), _str(args.get("content")))
                return Outcome(True, f"Записано: {res['path']} ({res['bytes']} байт)"
                                      + (f", прежняя версия: {res['backup']}" if res["backup"] else "."),
                               label=f"Файл записан: {_clip(res['path'], 40)}")
            if name == "file_patch":
                res = fs.write(_str(args.get("path")), "", patch=True,
                               old=_str(args.get("old")), new=_str(args.get("new")))
                return Outcome(True, f"Исправлено: {res['path']} ({res['bytes']} байт)"
                                      + (f", прежняя версия: {res['backup']}" if res["backup"] else "."),
                               label=f"Файл исправлен: {_clip(res['path'], 40)}")
            if name == "file_multi_patch":
                res = fs.multi_patch(_str(args.get("path")), args.get("edits") or [])
                return Outcome(True, f"Исправлено: {res['path']} "
                                      f"({res['edits']} замен, {res['bytes']} байт)"
                                      + (f", прежняя версия: {res['backup']}" if res["backup"] else "."),
                               label=f"Файл исправлен: {_clip(res['path'], 40)}",
                               detail=f"замен: {res['edits']}")
        except FileError as exc:
            return Outcome(False, str(exc), label="Файлы: ошибка", detail=_clip(str(exc), 120))
        return Outcome(False, f"Неизвестный инструмент: {name}", label="Инструмент", detail=name)

    def _attach_meta(self, args: dict) -> dict:
        """Найти вложение по id; если файл один — разрешаем не указывать id."""
        fid = _str(args.get("file_id") or args.get("id"))
        if fid:
            for f in self.attach_files:
                if str(f.get("id") or "") == fid:
                    return dict(f)
            meta = self.attach_store.get(self.attach_uid, fid)
            if meta is not None:
                return meta
            raise UserFilesError(f"Вложение {fid} не найдено. Список — attach_list.")
        if len(self.attach_files) == 1:
            return dict(self.attach_files[0])
        if not self.attach_files:
            raise UserFilesError("В этом сообщении нет вложений. Список файлов — attach_list.")
        ids = ", ".join(f"{f.get('name')} (id={f.get('id')})" for f in self.attach_files[:8])
        raise UserFilesError(f"Укажи file_id: вложений несколько — {ids}")

    def _attach_tool(self, name: str, args: dict) -> Outcome:
        """Чтение и поиск по файлам пользователя. Пути на диске модель не видит."""
        store = self.attach_store

        def fmt_size(n: int) -> str:
            n = int(n or 0)
            return f"{n} Б" if n < 1024 else (f"{n / 1024:.1f} КБ" if n < 1024 * 1024
                                             else f"{n / (1024 * 1024):.1f} МБ")

        try:
            if name == "attach_list":
                items = store.list(self.attach_uid)
                if not items:
                    return Outcome(True, "Файлов пока нет.", label="Вложения")
                rows = [f"{i + 1}. {m['name']} · id={m['id']} · {fmt_size(m['size'])} · {m['kind']}"
                        for i, m in enumerate(items)]
                return Outcome(True, "\n".join(rows), label=f"Вложения: {len(items)}")
            meta = self._attach_meta(args)
            if name == "attach_read":
                if meta.get("kind") != "text":
                    return Outcome(
                        True,
                        f"{meta['name']} · id={meta['id']} · {meta['kind']} · "
                        f"{fmt_size(meta['size'])}. Содержимое не текст: доступны только "
                        f"метаданные. Изображение vision-модель видит, только если оно "
                        f"приложено к сообщению.",
                        label=f"Вложение: {_clip(meta['name'], 40)}")
                offset = _int(args.get("offset"), 0, 0, 10 ** 9)
                limit = _int(args.get("limit"), 4000, 200, 8000)
                res = store.read_text(self.attach_uid, meta["id"], offset, limit)
                end = res["offset"] + len(res["text"])
                head = (f"{res['name']} · id={res['id']} · символы {res['offset']}–{end} "
                        f"из {res['total_chars']} · строк {res['total_lines']}")
                body = res["text"]
                if res.get("next_offset") is not None:
                    body += (f"\n… (продолжение: attach_read file_id={res['id']} "
                             f"offset={res['next_offset']})")
                return Outcome(True, head + "\n" + body,
                               label=f"Вложение: {_clip(res['name'], 40)}",
                               detail=f"символов: {len(res['text'])}")
            if name == "attach_search":
                if meta.get("kind") != "text":
                    return Outcome(False, f"«{meta['name']}» — не текст: поиск недоступен.",
                                   label="Вложение: поиск")
                res = store.search_text(
                    self.attach_uid, meta["id"], _str(args.get("pattern")),
                    context=_int(args.get("context"), 1, 0, 3),
                    max_matches=_int(args.get("limit"), 20, 1, 50),
                    regex=bool(args.get("regex", True)))
                if not res["matches"]:
                    return Outcome(True, "Совпадений не найдено.", label="Поиск во вложении")
                rows = []
                for m in res["matches"]:
                    rows.append(f"{m['line']}: {m['text']}")
                    rows.extend("  " + line for line in m.get("context") or [])
                text = "\n".join(rows)
                if res.get("truncated"):
                    text += "\n… есть ещё совпадения"
                return Outcome(True, text,
                               label=f"Поиск: {len(res['matches'])} совпадений",
                               detail=f"файл: {_clip(res['name'], 40)}")
        except UserFilesError as exc:
            return Outcome(False, str(exc), label="Вложение: ошибка", detail=_clip(str(exc), 120))
        return Outcome(False, f"Неизвестный инструмент: {name}", label="Инструмент", detail=name)

    def _todo(self, args: dict) -> Outcome:
        raw = args.get("items")
        if not isinstance(raw, list) or not raw:
            return Outcome(False, "items: нужен непустой список шагов.", label="План: ошибка")
        items = []
        for it in raw[:20]:
            if not isinstance(it, dict):
                continue
            text = _clip(it.get("text"), 160).strip()
            status = it.get("status") if it.get("status") in TODO_STATUS else "pending"
            if text:
                items.append({"text": text, "status": status})
        self.todos = items
        if self._plan_save is not None:
            try:
                self._plan_save(items)
            except Exception:                      # noqa: BLE001 — план уже обновлён в памяти хода
                pass
        if self._on_event is not None:
            self._on_event("todo", items)
        done = sum(1 for i in items if i["status"] == "done")
        return Outcome(True, f"План обновлён: {done}/{len(items)} выполнено.",
                       label=f"План: {done}/{len(items)}")

    def _run_web(self, name: str, args: dict) -> Outcome:
        if name == "web_search":
            return self._web_search(args)
        return self._web_fetch(args)

    # ---------- MCP-инструменты ----------

    def _run_mcp(self, name: str, args: dict) -> Outcome:
        spec = self._mcp_specs[name]
        mcp_name = spec.get("mcp_name") or name
        timeout = spec.get("timeout")
        if name == IMAGE_TOOL and timeout is None:
            timeout = agent_limits()["image_timeout"]
        if name == IMAGE_TOOL:
            prompt = _str(args.get("prompt"))
            if not prompt:
                return Outcome(False, "Пустой prompt.", label="Изображение", detail="пустой prompt")
            call_args = {k: v for k, v in args.items() if k in SPECS[IMAGE_TOOL]["parameters"]["properties"]}
            call_args["prompt"] = prompt
            # Картинку доставляем отдельным SSE-событием: двойная отправка (image block + JSON)
            # и 500 КБ base64 в контексте модели ни к чему.
            call_args["return_image"] = False
            data = self._mcp_call(mcp_name, call_args, timeout)
            if not isinstance(data, dict) or data.get("status") != "ok":
                msg = (data or {}).get("message", "неизвестная ошибка") if isinstance(data, dict) else str(data)
                return Outcome(False, f"Не удалось создать изображение: {_clip(msg, 300)}",
                               label="Изображение", detail=_clip(msg, 120))
            image = {
                "url": _str(data.get("url")),
                "mime": "image/png",
                "seed": data.get("seed"),
                "backend": _str(data.get("backend")),
                "width": data.get("width"), "height": data.get("height"),
                "prompt": _str(data.get("prompt")), "bytes": data.get("bytes"),
            }
            self.last_image = image["url"] or self.last_image
            # Модели отдаём короткий факт, а не URL: иначе она выведет ссылку текстом,
            # и картинка нарисуется дважды.
            text = (f"Изображение создано и уже показано пользователю выше. "
                    f"Размер {image['width']}×{image['height']}, backend {image['backend']}, "
                    f"seed {image['seed']}. Кратко опиши результат; не выводи URL и не советуй "
                    f"другие сервисы генерации.")
            return Outcome(True, text, label=f"Изображение: «{_clip(prompt, 40)}»",
                           detail=f"{image['backend']}, {image['bytes']} байт", image=image)
        data = self._mcp_call(mcp_name, args, timeout)
        text = json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data
        # MCP error inside a normal JSON payload is still an error for the model/harness.
        if isinstance(data, dict):
            status = str(data.get("status") or "").lower()
            ok_value = data.get("ok", True)
            if ok_value is False or status in {"error", "rejected", "rejected_noise", "conflict",
                                               "insufficient", "disabled", "failed", "needs_source"}:
                msg = data.get("message") or data.get("error") or status or "mcp error"
                return Outcome(False, text, label=name, detail=_clip(str(msg), 120))
            # `warnings`/`partial` не делаем silently ok, но текст сохраняем для модели.
            if status in {"partial", "template", "skipped"}:
                return Outcome(True, text, label=name, detail=_clip(status, 120))
        return Outcome(True, text, label=name, detail=_clip(text, 120))

    def _capture_thought(self, thought: Any) -> None:
        if not isinstance(thought, dict):
            return
        tid = _str(thought.get("thought_id"))
        path = [p.get("fact_id") for p in (thought.get("path") or []) if isinstance(p, dict) and p.get("fact_id")]
        if tid:
            self.thought_id = tid
        if path:
            self.thought_path = path
        gaps = self._thought_gaps(thought)
        if gaps:
            self.gaps.extend(gaps)

    def _thought_gaps(self, thought: Any) -> List[dict]:
        if not isinstance(thought, dict):
            return []
        gaps = []
        status = _str(thought.get("status"))
        path = thought.get("path") or []
        open_questions = thought.get("open_questions") or []
        conflicts = thought.get("conflicts") or []
        if status and status not in ("ok", "empty") or open_questions or conflicts or not path:
            gaps.append({"kind": status or "gap", "thought_id": _str(thought.get("thought_id")),
                         "open_questions": list(open_questions)[:3],
                         "conflicts": len(conflicts), "path_len": len(path)})
        return gaps

    def _memory_search(self, args: dict) -> Outcome:
        query = _str(args.get("query"))
        if not query:
            return Outcome(False, "Пустой запрос.", label="Память", detail="пустой запрос")
        k = _int(args.get("k"), 8, 1, 20)
        r = self._recall(query, k)
        # fact_id нужен модели, чтобы осознанно вызвать memory_feedback по конкретному
        # факту. Без него обратная связь остаётся только эвристикой (см. PHASE4).
        facts = []
        for f in r.get("facts", []):
            fid = _str(f.get("fact_id"))
            meta = (f"id {fid}, уверенность {f.get('confidence', '?')}" if fid
                    else f"уверенность {f.get('confidence', '?')}")
            facts.append(f"- {f.get('text', '')} ({meta})")
        chunks = [f"> {_clip(c.get('text', ''), 400)}" for c in r.get("chunks", [])]
        thought = r.get("thought")
        self._capture_thought(thought)
        thought_lines = _thought_brief(thought)
        if not facts and not chunks and not thought_lines:
            text = "В памяти ничего не найдено."
            self.gaps.append({"kind": "no_memory", "query": query})
        else:
            parts = []
            if facts:
                parts += ["Факты:"] + facts
            if chunks:
                parts += ["Фрагменты документов:"] + chunks
            if thought_lines:
                parts += [""] + thought_lines
                tid = _str((thought or {}).get("thought_id"))
                if tid:
                    parts.append(f"thought_id: {tid}")
            open_q = (thought or {}).get("open_questions") or []
            conflicts = (thought or {}).get("conflicts") or []
            if open_q:
                parts += ["Открытые вопросы:"] + [f"- {_clip(q, 180)}" for q in open_q[:3]]
            if conflicts:
                parts.append(f"Конфликты в памяти: {len(conflicts)}. Проверь источники перед выводом.")
            text = "\n".join(parts)
        return Outcome(True, text, label=f"Память: «{_clip(query, 50)}»",
                       detail=f"фактов: {len(facts)}, фрагментов: {len(chunks)},"
                              f" путь: {len(thought_lines) - 1 if thought_lines else 0}")

    def _memory_remember(self, args: dict) -> Outcome:
        text = _str(args.get("text"))
        if not text:
            return Outcome(False, "Пустой текст.", label="Запомнить", detail="пустой текст")
        r = self._remember(text)
        if r.get("status") == "queued":
            msg = "Принято: факты будут извлечены в фоне."
        else:
            msg = "Память выключена, сохранить нельзя."
        return Outcome(r.get("status") == "queued", msg, label="Запомнить", detail=_clip(text, 60))

    def _memory_obj(self):
        return self.memory or getattr(self._recall, "__self__", None)

    def _memory_think(self, args: dict) -> Outcome:
        mem = self._memory_obj()
        if mem is None or not hasattr(mem, "think"):
            return Outcome(False, "Инструмент мышления по памяти недоступен.", label="Мысль")
        query = _str(args.get("query"))
        if not query:
            return Outcome(False, "Пустой запрос.", label="Мысль", detail="пустой запрос")
        goal = _str(args.get("goal"))
        k = _int(args.get("k"), 8, 1, 20)
        steps = _int(args.get("steps"), 3, 1, 8)
        thought = mem.think(query, goal=goal, k=k, steps=steps)
        self._capture_thought(thought)
        lines = _thought_brief(thought)
        if not lines:
            self.gaps.append({"kind": "no_thought", "query": query})
            return Outcome(True, "Мысль не сформировалась: подходящих фактов не активировано.", label="Мысль")
        open_q = thought.get("open_questions") or []
        conflicts = thought.get("conflicts") or []
        if open_q:
            lines += ["Открытые вопросы:"] + [f"- {_clip(q, 180)}" for q in open_q[:3]]
        if conflicts:
            lines.append(f"Конфликты: {len(conflicts)}")
        lines.append(f"thought_id: {_str(thought.get('thought_id'))}")
        return Outcome(True, "\n".join(lines), label=f"Мысль: «{_clip(query, 50)}»",
                       detail=f"путь: {len(thought.get('path') or [])}, альтернатив: {len(thought.get('alternatives') or [])}")

    def _memory_feedback(self, args: dict) -> Outcome:
        mem = self._memory_obj()
        if mem is None or not hasattr(mem, "feedback"):
            return Outcome(False, "Инструмент обратной связи недоступен.", label="Обратная связь")
        # Модель может не продублировать id — берём последнюю мысль этого хода.
        thought_id = _str(args.get("thought_id")) or _str(self.thought_id)
        fact_ids = args.get("fact_ids") or []
        if not isinstance(fact_ids, list):
            fact_ids = []
        fact_ids = [_str(x) for x in fact_ids if _str(x)]
        if not fact_ids:
            fact_ids = [_str(x) for x in (self.thought_path or []) if _str(x)]
        try:
            valence = float(args.get("valence"))
        except (TypeError, ValueError):
            return Outcome(False, "valence должен быть числом от -1 до 1.", label="Обратная связь")
        outcome = _str(args.get("outcome")) or "ok"
        if not thought_id or not fact_ids:
            return Outcome(False, "Нужны thought_id и fact_ids из пути мысли.", label="Обратная связь")
        out = mem.feedback(fact_ids=fact_ids, valence=valence, thought_id=thought_id, outcome=outcome)
        if not isinstance(out, dict) or out.get("status") not in ("ok", "accepted"):
            msg = out.get("message", "обратная связь отклонена") if isinstance(out, dict) else "ошибка"
            return Outcome(False, f"Обратная связь не принята: {_clip(msg, 200)}", label="Обратная связь")
        self.feedback_sent = True
        return Outcome(True, f"Обратная связь записана для мысли {thought_id}.", label="Обратная связь",
                       detail=f"фактов: {len(fact_ids)}, valence: {valence:.2f}")

    def _memory_impulses(self, args: dict) -> Outcome:
        mem = self._memory_obj()
        if mem is None:
            return Outcome(False, "Журнал мыслей недоступен.", label="Автономные мысли")
        limit = _int(args.get("limit"), 5, 1, 20)
        min_count = _int(args.get("min_count"), 1, 1, 10)
        try:
            if hasattr(mem, "impulses"):          # PULSENET_MEMORY=mcp: журнал живёт на сервере
                result = mem.impulses(limit=limit, min_count=min_count) or {}
                if isinstance(result, dict) and result.get("status") == "error":
                    return Outcome(False, _clip(str(result.get("message")), 180), label="Автономные мысли")
                rows = result.get("candidates", []) if isinstance(result, dict) else result
            elif hasattr(mem, "thoughts"):        # локальный режим: тот же дистиллят из журнала
                rows = mem.thoughts.impulse_candidates(limit, min_count=min_count,
                                                   is_live=getattr(mem, "fact_is_live", None),
                                                   describe=getattr(mem, "fact_text", None))
            else:
                return Outcome(False, "Журнал мыслей недоступен.", label="Автономные мысли")
        except Exception as exc:                  # noqa: BLE001 — ошибка памяти не роняет ход
            return Outcome(False, f"Автономные мысли недоступны: {_clip(str(exc), 160)}",
                           label="Автономные мысли")
        rows = rows or []
        if not rows:
            return Outcome(True, "Подтверждённых импульсов пока нет: пусти мысль через memory_think "
                           "и оцени её через memory_feedback.", label="Автономные мысли")
        lines = []
        for row in rows:
            lines.append(f"- [{row['kind']}] {row['title']} (подтверждений: {row['count']})")
            if row.get("open_questions"):
                lines.append(f"  открытый вопрос: {_clip(row['open_questions'][0], 160)}")
            lines.append(f"  источник: {', '.join(row.get('thought_ids') or [])[:160]}")
        return Outcome(True, "\n".join(lines), label="Автономные мысли",
                       detail=f"кандидатов: {len(rows)}; публикует агент")

    def _web_search(self, args: dict) -> Outcome:
        if self._web is None:
            return Outcome(False, "Веб-поиск недоступен на сервере.", label="Веб-поиск",
                           detail="нет модуля web")
        queries = args.get("queries")
        if isinstance(queries, str):
            queries = [queries]
        if not queries and args.get("query"):
            queries = [args.get("query")]
        queries = [_str(q) for q in (queries or []) if _str(q)][:3]
        if not queries:
            return Outcome(False, "Пустой запрос.", label="Веб-поиск", detail="пустой запрос")
        res = _run_async(self._web.search(queries, max_results=5), WEB_SEARCH_TIMEOUT) or {}
        sources: List[dict] = []
        for s in (res.get("sources") or [])[:6]:
            url = _str(s.get("url"))
            if not url:
                continue
            self._src_n += 1
            sources.append({"n": self._src_n, "title": _clip(s.get("title") or url, 140),
                            "url": url, "snippet": _clip(s.get("snippet"), 300)})
        if not sources:
            return Outcome(True, "Источников не найдено.", label=f"Веб-поиск: «{_clip(queries[0], 50)}»",
                           detail="0 источников")
        lines = [f"[{s['n']}] {s['title']}\n{s['url']}\n{s['snippet']}".rstrip() for s in sources]
        return Outcome(True, "\n\n".join(lines), label=f"Веб-поиск: «{_clip(queries[0], 50)}»",
                       detail=f"источников: {len(sources)}", sources=sources)

    def _web_fetch(self, args: dict) -> Outcome:
        if self._web is None:
            return Outcome(False, "Чтение страниц недоступно на сервере.", label="Страница", detail="нет модуля web")
        url = _str(args.get("url"))
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return Outcome(False, "Адрес должен начинаться с http:// или https:// и содержать домен.",
                           label="Страница", detail="неверный адрес")
        host = parsed.netloc
        res = _run_async(self._web.fetch(url, max_chars=5000), WEB_FETCH_TIMEOUT) or {}
        if res.get("status") != "ok":
            return Outcome(False, f"Не удалось открыть страницу: {res.get('message', 'ошибка')}",
                           label=f"Страница: {_clip(host, 40)}", detail=_clip(res.get("message"), 120))
        self._src_n += 1
        n = self._src_n
        source = {"n": n, "title": _clip(host, 140), "url": url, "snippet": _clip(res.get("text"), 200)}
        return Outcome(True, f"[{n}] {url}\n{res.get('text', '')}", label=f"Страница: {_clip(host, 40)}",
                       detail=f"символов: {len(res.get('text', ''))}", sources=[source])


def instructions(names: List[str], specs: Optional[Dict[str, dict]] = None,
                 native: bool = False) -> str:
    """Системная инструкция по протоколу вызова. Пустая строка, если инструментов нет."""
    if not names:
        return ""
    specs = specs or SPECS
    if native:
        # При TOOL_NATIVE=1 схемы уже лежат в tools. Старый текст тянул модель
        # обратно на <tool_call> и создавал смешанные вызовы.
        lines = [
            "Инструменты переданы как функции OpenAI (tool_calls). Вызывай их через tool_calls: "
            "не печатай <tool_call>, <tool_result>, <|tool_call> и call:имя(...) в тексте ответа. "
            "Система сама выполнит вызов и вернёт результат; используй его для следующего шага. "
            "Вызывай инструмент, только если без него нельзя ответить точно или пользователь просит "
            "поиск, страницу, память, изображение, запись навыка/заметки. Результаты не выдумывай. "
            "Отвечая по источникам, ставь их номера [n] из результата. "
            "Если инструмент вернул ошибку — измени аргументы или выбери другой инструмент.",
            "Доступно:",
        ]
    else:
        lines = [
            "Инструменты. Чтобы вызвать инструмент, напиши ровно один блок вида:",
            '<tool_call>{"name": "имя", "arguments": {...}}</tool_call>',
            "и сразу остановись. Не используй служебные токены <|tool_call> и записи вида call:имя(...): "
            "они не выполняются. Система сама выполнит вызов и сама вернёт результат в <tool_result>. "
            "Никогда не пиши <tool_result> и не имитируй результат инструмента текстом — это считается ошибкой. "
            "Вызывай инструмент, только если без него нельзя ответить точно или пользователь просит "
            "поиск, страницу, память, изображение, запись навыка/заметки. Результаты инструментов не выдумывай. "
            "Отвечая по источникам, ставь их номера [n] из результата. "
            "Если инструмент вернул ошибку — измени аргументы или выбери другой инструмент, а не выдумывай ответ.",
            "Доступно:",
        ]
    for n in names:
        spec = specs.get(n) or SPECS.get(n)
        if not spec:
            continue
        props = ", ".join((spec.get("parameters") or {}).get("properties", {}).keys())
        # В системный промпт идёт краткая подсказка, а полное описание с ограничениями
        # лежит в схеме инструмента. Иначе 40+ описаний вытесняют результаты и навыки.
        desc = " ".join(str(spec.get("description", "")).split())
        if len(desc) > 110:
            desc = desc[:109].rstrip(" .,;:—-") + "…"
        lines.append(f"- {n}({props}) — {desc}")
    return "\n".join(lines)


CORE_TOOLS = (
    "memory_search", "memory_remember", "memory_think", "memory_feedback",
    "todo_write", "skill_list", "skill_search", "skill_read", "note_write",
    "file_outline", "file_symbol", RESULT_TOOL,
    "web_search", "web_fetch", "subagent", "image_generate",
    "triplex_search", "triplex_think", "triplex_feedback",
)

# Стемы возможностей: дешёвая подсказка для выбора схем под задачу. Это не
# классификатор, а ускоритель: точный лексический оверлап ниже всё равно работает.
_TOOL_STEMS = {
    "image_generate": ("картин", "изображ", "нарису", "рисун", "иллюстрац", "фото", "image", "draw"),
    "web_search": ("найди", "поиск", "новост", "интернет", "погод", "курс", "свеж", "search"),
    "web_fetch": ("страниц", "ссылк", "сайт", "url", "fetch", "прочит"),
    "triplex_search": ("памят", "вспомн", "факт", "знани", "граф", "memory"),
    "triplex_think": ("мысл", "гипотез", "связ", "рассужд", "проверь", "think"),
    "triplex_feedback": ("подтверд", "опроверг", "оцен", "feedback"),
    "triplex_ingest": ("запомн", "сохран", "запиши", "ingest"),
    "code_audit": ("код", "функци", "класс", "файл", "баг", "ошибк", "code"),
    "code_glob": ("файл", "папк", "структур", "glob"),
    "activity_recent": ("активност", "делал", "истори", "activity"),
    "whoami": ("кто я", "профил", "пользовател", "whoami"),
    "note_write": ("заметк", "запиши", "note"),
    "skill_read": ("навык", "skill"),
    "skill_search": ("навык", "skill", "инструкц", "поиск"),
    "file_outline": ("функци", "класс", "метод", "символ", "структур", "карт", "outline"),
    "file_symbol": ("функци", "класс", "метод", "символ", "определен", "symbol"),
    "file_multi_patch": ("патч", "исправ", "измени", "рефактор", "patch", "fix"),
    "tool_result_read": ("результат", "архив", "обрезан", "полный", "result"),
}


def select_tools(message: str, names: List[str], specs: Optional[Dict[str, dict]] = None,
                 limit: int = 24, usage: Optional[Dict[str, int]] = None) -> List[str]:
    """Выбрать релевантные схемы инструментов под задачу.

    Раньше native-режим либо отправлял все 40+ схем, либо брал первые N по
    алфавиту. Здесь ядро агентности остаётся всегда, а остальные места занимают
    инструменты с совпадением по возможностям/описанию и прошлым успешным вызовам.
    Порядок исходного каталога сохраняется, чтобы промпт был детерминирован.
    """
    ordered = list(dict.fromkeys(names or []))
    if limit <= 0 or len(ordered) <= limit:
        return ordered
    text = (message or "").lower()
    tokens = set(re.findall(r"\w+", text, re.UNICODE))
    core = set(CORE_TOOLS) & set(ordered)
    scored = []
    for idx, name in enumerate(ordered):
        spec = (specs or {}).get(name) or {}
        desc = (name + " " + str(spec.get("description") or "")).lower()
        dtokens = set(re.findall(r"\w+", desc, re.UNICODE))
        lex = len(tokens & dtokens) / max(1, len(tokens))
        stems = _TOOL_STEMS.get(name, ())
        hint = 1.0 if any(s in text for s in stems) else 0.0
        score = (3.0 if name in core else 0.0) + 2.0 * hint + lex
        if usage:
            score += min(0.6, 0.08 * max(0, int(usage.get(name, 0))))
        scored.append((score, -idx, name))
    scored.sort(reverse=True)
    keep = {name for _, _, name in scored[:max(1, int(limit))]} | core
    return [name for name in ordered if name in keep]


def catalog() -> dict:
    """Каталог для интерфейса и других клиентов: инструменты и команды."""
    return {
        "tools": [{"name": n, "description": s["description"], "parameters": s["parameters"],
                   "requires_web": n in WEB_TOOLS} for n, s in SPECS.items()],
        "subagent_profiles": [{"name": n, "description": p["description"],
                               "tools": list(p.get("tools") or ())}
                              for n, p in SUBAGENT_PROFILES.items()],
        "commands": [{"name": n, **{k: v for k, v in c.items()}} for n, c in COMMANDS.items()],
    }
