# -*- coding: utf-8 -*-
"""Ворота вызова инструмента: проверка аргументов, классификация действия и
защита от выдуманных действий в итоговом ответе.

Зачем это нужно. Локальная модель регулярно присылает вызов с опечаткой в имени,
аргументом не того типа или пустым обязательным полем. Каждый такой вызов раньше
доходил до инструмента, падал внутри и возвращал модели длинный текст ошибки —
раунд тратился, а модель могла «додумать» результат. Здесь вызов проверяется до
исполнения по той же JSON-схеме, которую видит модель.

Модуль сознательно не зависит от tools.py: его используют и чат, и тесты.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

READ = "read"
WRITE = "write"
EXTERNAL = "external"
CONTROL = "control"

# Инструменты, которые меняют состояние. Для них ошибка или отсутствие вызова
# означают, что утверждение «я сохранил/записал/создал» нельзя подтвердить.
WRITE_TOOLS = frozenset({
    "memory_remember", "memory_feedback", "todo_write",
    "skill_write", "skill_patch", "skill_rollback",
    "note_write", "note_append",
    "file_write", "file_patch", "file_multi_patch",
    "triplex_ingest", "triplex_assert", "triplex_supersede", "triplex_retract",
    "triplex_confirm", "triplex_link", "triplex_define_relation", "triplex_feedback",
    "triplex_task_begin", "triplex_task_end", "triplex_distill", "triplex_consolidate",
    "identity_propose", "identity_commit", "core_propose", "core_commit",
})
EXTERNAL_TOOLS = frozenset({"web_search", "web_fetch", "image_generate"})
CONTROL_TOOLS = frozenset({"subagent", "tool_result_read"})

# Инструменты, у которых обязательные поля могут быть восстановлены из состояния
# хода. Схема требует их для модели, но исполнение умеет брать прошлую мысль.
_REQUIRED_FALLBACK = frozenset({"memory_feedback"})

# Частые смысловые опечатки: имя инструмента и имя аргумента.
_NAME_ALIASES = {
    "memory_recall": "memory_search",
    "memory_search_query": "memory_search",
    "memory_store": "memory_remember",
    "memory_save": "memory_remember",
    "web.search": "web_search",
    "web_search_query": "web_search",
    "web.fetch": "web_fetch",
    "triplex_recall": "triplex_search",
    "triplex_memory": "triplex_search",
    "skill": "skill_read",
    "skills": "skill_list",
    "read_file": "file_read",
    "write_file": "file_write",
    "search_code": "code_audit",
    "generate_image": "image_generate",
}
_ARG_ALIASES = {
    ("web_search", "query"): "queries",
    ("web_search", "q"): "queries",
    ("memory_search", "q"): "query",
    ("memory_think", "q"): "query",
    ("web_fetch", "link"): "url",
    ("file_read", "file"): "path",
    ("file_write", "file"): "path",
    ("file_patch", "file"): "path",
    ("image_generate", "text"): "prompt",
}


def tool_risk(name: str) -> str:
    """Категория действия для трассы и UI: read / write / external / control."""
    if name in WRITE_TOOLS:
        return WRITE
    if name in EXTERNAL_TOOLS:
        return EXTERNAL
    if name in CONTROL_TOOLS:
        return CONTROL
    return READ


def call_signature(name: str, args: dict) -> str:
    """Стабильный ключ вызова: имя + канонический JSON аргументов."""
    try:
        body = json.dumps(args or {}, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        body = str(args or "")
    return f"{name}:{body}"


def _normalize_name(name: str) -> str:
    text = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text.startswith("functions."):
        text = text[len("functions."):]
    return text


def resolve_tool_name(name: str, known: Iterable[str]) -> str:
    """Точное имя или наиболее вероятное исправление. Пустая строка — не угадали."""
    known_list = [str(x) for x in known if x]
    known_set = set(known_list)
    raw = str(name or "").strip()
    if raw in known_set:
        return raw
    norm = _normalize_name(raw)
    if norm in known_set:
        return norm
    alias = _NAME_ALIASES.get(raw) or _NAME_ALIASES.get(norm)
    if alias in known_set:
        return alias
    # difflib — только подсказка, не автозамена: выполнять чужой инструмент опаснее.
    close = difflib.get_close_matches(norm, known_list, n=1, cutoff=0.82)
    return close[0] if close else ""


def _schema(spec: Any) -> dict:
    if not isinstance(spec, dict):
        return {}
    params = spec.get("parameters", spec)
    return params if isinstance(params, dict) else {}


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _parse_json(value: str):
    text = str(value or "").strip()
    if not text or text[0] not in "[{":
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _coerce(value: Any, schema: dict, field: str, errors: List[str]) -> Any:
    """Привести значение к типу схемы. Неоднозначные значения не угадываем."""
    typ = schema.get("type")
    if typ is None or value is None:
        return value
    if typ == "string":
        if isinstance(value, str):
            return value
        if isinstance(value, (int, float, bool)):
            return str(value)
        errors.append(f"{field}: ожидается строка")
        return value
    if typ == "integer":
        if isinstance(value, bool):
            errors.append(f"{field}: ожидается целое число")
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            errors.append(f"{field}: ожидается целое число")
            return value
    if typ == "number":
        if isinstance(value, bool):
            errors.append(f"{field}: ожидается число")
            return value
        if isinstance(value, (int, float)):
            return float(value)
        try:
            return float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            errors.append(f"{field}: ожидается число")
            return value
    if typ == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)) and value in (0, 1):
            return bool(value)
        low = str(value).strip().lower()
        if low in ("true", "1", "yes", "да"):
            return True
        if low in ("false", "0", "no", "нет"):
            return False
        errors.append(f"{field}: ожидается true/false")
        return value
    if typ == "array":
        items = schema.get("items") or {}
        if isinstance(value, list):
            return [_coerce(v, items, f"{field}[]", errors) for v in value]
        if isinstance(value, str):
            parsed = _parse_json(value)
            if isinstance(parsed, list):
                return [_coerce(v, items, f"{field}[]", errors) for v in parsed]
            # Строка для массива строк — обычный случай web_search(queries="x").
            if (items or {}).get("type") == "string":
                return [value]
        errors.append(f"{field}: ожидается массив")
        return value
    if typ == "object":
        if isinstance(value, dict):
            return value
        parsed = _parse_json(value)
        if isinstance(parsed, dict):
            return parsed
        errors.append(f"{field}: ожидается объект")
        return value
    return value


def _check_limits(value: Any, schema: dict, field: str, errors: List[str]) -> None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{field}: меньше минимума {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{field}: больше максимума {schema['maximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{field}: короче {schema['minLength']} символов")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{field}: длиннее {schema['maxLength']} символов")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{field}: нужно минимум {schema['minItems']} элемент(ов)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{field}: максимум {schema['maxItems']} элемент(ов)")


def validate_call(name: str, args: dict, spec: dict,
                  known: Optional[Iterable[str]] = None) -> Tuple[dict, List[str], List[str]]:
    """Проверить и по возможности привести аргументы к схеме.

    Возвращает (аргументы, ошибки, предупреждения). Ошибки — повод не исполнять
    вызов и вернуть модели точную подсказку. Предупреждения не блокируют вызов.
    """
    schema = _schema(spec)
    props = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    out: Dict[str, Any] = {}
    errors: List[str] = []
    warnings: List[str] = []
    source = args if isinstance(args, dict) else {}
    if not isinstance(args, dict):
        return {}, ["arguments: ожидается объект"], []

    # Смысловые синонимы: web_search(query=...) → queries и т.п.
    for key, value in source.items():
        target = key
        if props and key not in props:
            target = _ARG_ALIASES.get((name, key), key)
        if target in out and target != key:
            continue
        out[target] = value

    # Убираем поля, которых нет в схеме: MCP-серверы часто отвергают лишние.
    if props:
        for key in list(out):
            if key not in props:
                warnings.append(f"{key}: лишнее поле проигнорировано")
                out.pop(key, None)

    for key, value in list(out.items()):
        item_schema = props.get(key) or {}
        coerced = _coerce(value, item_schema, f"arguments.{key}", errors)
        out[key] = coerced
        _check_limits(coerced, item_schema, f"arguments.{key}", errors)
        enum = item_schema.get("enum")
        if enum and coerced not in enum:
            errors.append(f"arguments.{key}: допустимые значения: {', '.join(map(str, enum))}")

    if name not in _REQUIRED_FALLBACK:
        for key in required:
            if key not in out or _is_empty(out.get(key)):
                errors.append(f"arguments.{key}: обязательное поле не заполнено")

    if known is not None and name not in set(known):
        hint = resolve_tool_name(name, known)
        errors.append("инструмент недоступен" + (f"; возможно, имелся в виду {hint}" if hint else ""))

    return out, errors, warnings


def format_validation_error(name: str, errors: List[str]) -> str:
    """Короткая ошибка для модели: что исправить, без простыни схемы."""
    head = f"Вызов {name} не выполнен: аргументы не прошли проверку."
    body = "; ".join(str(e) for e in errors[:6])
    return f"{head} {body}. Исправь аргументы и повтори вызов."


def unknown_tool_message(name: str, known: Iterable[str], limit: int = 18) -> str:
    """Сообщение о неизвестном инструменте с подсказкой, а не списком всех 40 имён."""
    known_list = [str(x) for x in known if x]
    hint = resolve_tool_name(name, known_list)
    if hint and hint != name:
        tail = f" Возможно, имелся в виду {hint}. Повтори вызов с этим именем."
    else:
        tail = " Проверь имя инструмента в системной инструкции."
    shown = ", ".join(known_list[:limit])
    if len(known_list) > limit:
        shown += f" … ещё {len(known_list) - limit}"
    return f"Инструмент {name} недоступен.{tail} Доступные: {shown}."


# ---------- защита от выдуманных действий ----------

# Утверждения разделены по типу: «выполнил поиск» подтверждается любым успешным
# вызовом, а «сохранил заметку» — только вызовом записи. Иначе честный ответ после
# web_search получал бы ложное предупреждение.
_WRITE_CLAIM_RE = re.compile(
    r"(?i)\b(сохранил(?:а)?|записал(?:а)?|создал(?:а)?|обновил(?:а)?|удалил(?:а)?|"
    r"исправил(?:а)?|изменил(?:а)?|добавил(?:а)?|поставил(?:а)?)\b|"
    r"\b(сохранено|записано|создано|обновлено|удалено|исправлено|изменено|добавлено)\b",
)
_IMAGE_CLAIM_RE = re.compile(
    r"(?i)\b(сгенерировал(?:а)?|нарисовал(?:а)?)\b|\b(сгенерировано|нарисовано)\b",
)
_GENERIC_CLAIM_RE = re.compile(
    r"(?i)\b(отправил(?:а)?|загрузил(?:а)?|выполнил(?:а)?)\b|"
    r"\b(отправлено|загружено|выполнено)\b",
)
_PAST_HINT_RE = re.compile(r"(?i)\b(ранее|раньше|до этого|в прошл(?:ый|ом) раз|уже)\b")
_IMAGE_HINT_RE = re.compile(r"(?i)(картин|изображен|рисун|фото|иллюстрац)")
_ACTION_REQUEST_RE = re.compile(
    r"(?i)\b(сохран|запиш|запомн|созда|сдела|удал|исправ|измен|добав|"
    r"сгенерир|нарису|отправ|загрузи|обнови|поставь)\w*"
)


def _claim_sentence(text: str, pos: int) -> str:
    """Предложение вокруг совпадения: вопрос — не утверждение о действии."""
    start = max(text.rfind(ch, 0, pos) for ch in ".!?\n") + 1
    ends = [i for i in (text.find(ch, pos) for ch in ".!?\n") if i != -1]
    end = min(ends) + 1 if ends else len(text)
    return text[start:end]


def find_unbacked_action_claims(answer: str, executed_ok: Iterable[str]) -> List[str]:
    """Найти утверждения о действии, которого не было среди успешных вызовов.

    Это не семантическая проверка: она ловит типовой класс галлюцинаций, когда
    модель пишет «сохранил», хотя инструмент записи не вызывался или упал.
    Ссылки на прошлые ходы («ранее сохранил») и вопросы («как ты сохранил?»)
    не считаются.
    """
    text = str(answer or "")
    if not text:
        return []
    executed = {str(x) for x in executed_ok}
    writes = executed & WRITE_TOOLS
    images = "image_generate" in executed
    claims: List[str] = []

    def collect(pattern, backed: bool) -> None:
        for match in pattern.finditer(text):
            start = max(0, match.start() - 90)
            window = text[start:match.end() + 90]
            if _PAST_HINT_RE.search(window):
                continue
            if "?" in _claim_sentence(text, match.start()):
                continue
            if not backed:
                claims.append(match.group(0))

    # Картинка в окне важнее глагола: «создал изображение» — про image_generate.
    for match in _WRITE_CLAIM_RE.finditer(text):
        start = max(0, match.start() - 90)
        window = text[start:match.end() + 90]
        if _PAST_HINT_RE.search(window) or "?" in _claim_sentence(text, match.start()):
            continue
        if _IMAGE_HINT_RE.search(window):
            if not images:
                claims.append(match.group(0))
        elif not writes:
            claims.append(match.group(0))
    collect(_IMAGE_CLAIM_RE, images)
    collect(_GENERIC_CLAIM_RE, bool(executed))
    # Уникальные, сохраняя порядок.
    return list(dict.fromkeys(claims))


def looks_like_action_request(message: str) -> bool:
    """Похоже ли сообщение на просьбу что-то сделать, а не просто вопрос."""
    return bool(_ACTION_REQUEST_RE.search(str(message or "")))
