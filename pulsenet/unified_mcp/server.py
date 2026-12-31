# -*- coding: utf-8 -*-
"""Единый MCP-сервер (Streamable HTTP, stateless, JSON-ответы).

Инструменты (все, кроме whoami, работают в контексте токена):
  память ТРИПЛЕКСИИ : triplex_ingest, triplex_remember, triplex_search, triplex_brief,
                      triplex_evidence, triplex_read_document, triplex_query, triplex_facts,
                      triplex_associations, triplex_assert, triplex_supersede, triplex_retract,
                      triplex_confirm, triplex_link, triplex_define_relation, triplex_graph,
                      triplex_health, triplex_stats, triplex_check, triplex_consolidate,
                      triplex_distill
  фаза 4            : triplex_think (импульс/мысль), triplex_feedback (валентность),
                      triplex_thoughts, triplex_reflect, triplex_impulses (кандидаты),
                      triplex_task_begin, triplex_task_end
  S-слой (навыки)   : skill_list, skill_read, skill_detail, skill_write,
                      skill_revise, skill_rollback, skill_signal,
                      selfdev_episodes, selfdev_cycle
  служебное памяти  : activity_recent (журнал действий)
  личность          : identity_propose, identity_commit, identity_chain
  общее ядро        : core_get; core_propose / core_commit — только администратор
  интернет          : web_search, web_read, web_fetch
  изображения       : image_generate (локальный EasyDiffusion с цепочкой бэкендов)
  код               : code_glob, code_audit, code_tree, code_references, code_git —
                      только CODE_ACCESS_USERS
  служебное         : whoami, pulsenet_guide (описание для агентов), pulsenet_metrics,
                      pulsenet_record_generation (замер генерации LLM от клиента), mcp_*_token
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
try:
    from mcp.server.fastmcp.utilities.types import Image as MCPImage
except ImportError:  # pragma: no cover — совместимость со старыми версиями SDK
    MCPImage = None
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette

from ..triplex.journal import ConflictError, InvariantError, fact_to_dict
from ..memory_service import _extraction_extra_body, loaded_chat_model
from . import web
from .activity import ActivityLog
from .image import ImageConfig, ImageGenerator
from .auth import BearerAuthMiddleware, TokenStore, current_user
from .code import CodeAccess, parse_roots
from .store import IDENTITY_KINDS, IdentityStore, SharedCore, UserMemories
from ..workspace import Workspace, WorkspaceError
from ..selfdev import Episode, EpisodeStore, SkillLedger
from ..metrics import MetricsLog, collect_report

SERVER_NAME = "pulsenet-unified"
SERVER_VERSION = "2.4.0"

# Явно «не извлекать факты»: отличается от None («использовать экстрактор по умолчанию»).
_NO_EXTRACT = lambda _text: {"entities": [], "facts": []}

# Контракт агента в initialize.instructions: клиент показывает его модели сразу при
# подключении, поэтому не нужно полагаться на то, что агент сам прочитает AGENTS.md.
SERVER_INSTRUCTIONS = (
    "pulsenet-unified — личная память ТРИПЛЕКСИЯ с источниками, графом связей и S-слоем навыков. "
    "Работай по контракту: (1) перед нетривиальной задачей вызови "
    "triplex_brief(task, goal, budget_chars) или triplex_search(query, goal); brief собирает "
    "ядро, личную идентичность, факты, конфликты, пробелы, навыки и похожие эпизоды; "
    "(2) факт из памяти — опора с источником, а не доказанная истина: проверяй ключевые факты "
    "через triplex_evidence(fact_id) и triplex_read_document(doc_id, start, max_chars); "
    "I1 подтверждает только наличие цитаты в документе, не истинность; "
    "(3) внешние и свежие утверждения проверяй через web_search/web_fetch или code_audit/code_glob; "
    "(4) сохраняй только подтверждённое: triplex_remember(text, facts=[{s,r,o,quote}]) или "
    "triplex_ingest → triplex_assert(doc_id, span|quote); устаревшее — triplex_supersede/retract; "
    "(5) задачу замыкай через triplex_task_begin → работа → triplex_task_end(outcome, task_id, "
    "signal, verified); если task_id потерян, task_end закроет единственную открытую задачу "
    "(список — в triplex_brief и pulsenet://state); signal=model/self не считается внешним подтверждением; "
    "(6) не выдумывай fact_id, doc_id и URL, не говори «записано» без status=ok, не записывай "
    "секреты и догадки; "
    "(7) скорость и качество: pulsenet_metrics(window_hours) — латентность, ошибки и "
    "speed.generation; harness после ответа модели может передать замер генерации через "
    "pulsenet_record_generation(model, elapsed_ms, tokens_out, ttft_ms, estimated, source) — "
    "только числа, без промпта и ответа; полный справочник — pulsenet_guide(topic). "
    "Ресурсы pulsenet://profile, pulsenet://identity, pulsenet://skills, "
    "pulsenet://state дают состояние без вызова инструмента."
)

# Провенанс: роль документа — честная подсказка об источнике, но не оценка истинности.
_TRUST_BY_ROLE = {
    "user": ("user_reported", "сообщение пользователя"),
    "assistant": ("model_generated", "текст модели/ассистента"),
    "system": ("system_generated", "системный текст"),
    "tool": ("tool_result", "результат инструмента"),
    "tool_result": ("tool_result", "результат инструмента"),
    "document": ("external_document", "внешний документ"),
}
_TRUST_NOTE = ("I1 подтверждает наличие цитаты в документе, но не истинность утверждения; "
               "модельные и внешние источники проверяйте отдельно.")


def _trust_for_doc(doc) -> Dict[str, Any]:
    role = str(getattr(doc, "role", "") or "").strip().lower()
    tier, label = _TRUST_BY_ROLE.get(role, ("unknown", "неизвестный источник"))
    if str(getattr(doc, "session_id", "") or "").startswith("distillation:"):
        tier, label = "distilled", "дистиллированный факт из другой памяти"
    return {"tier": tier, "label": label, "role": role,
            "agent": str(getattr(doc, "agent", "") or ""), "note": _TRUST_NOTE}


def _pack_brief_sections(sections: List[Dict[str, Any]], budget_chars: int) -> Dict[str, Any]:
    """Упаковать секции brief по приоритету, не обрезая строки посередине.

    sections: [{title, lines, priority}] в порядке показа; меньше priority — важнее.
    Возвращает text <= budget_chars, список включённых секций и агрегированные пропуски.
    """
    sections = [s for s in sections if s.get("lines")]
    selected: Dict[int, List[str]] = {i: [] for i in range(len(sections))}
    dropped: Dict[str, int] = {}

    def render() -> str:
        parts = []
        for i, section in enumerate(sections):
            lines = selected[i]
            if not lines:
                continue
            title = str(section.get("title") or "").strip()
            block = "\n".join(([title] if title else []) + lines)
            parts.append(block)
        return "\n\n".join(parts)

    order = sorted(range(len(sections)),
                   key=lambda i: (int(sections[i].get("priority", 5)), i))
    for i in order:
        title = str(sections[i].get("title") or "секция")
        for line in sections[i]["lines"]:
            selected[i].append(line)
            if len(render()) > budget_chars:
                selected[i].pop()
                dropped[title] = dropped.get(title, 0) + 1
    text = render()
    total_dropped = sum(dropped.values())
    if total_dropped:
        marker = f"\n\n[…пропущено фрагментов: {total_dropped}]"
        if len(text) + len(marker) <= budget_chars:
            text += marker
    return {
        "text": text,
        "included": [str(s.get("title") or "") for i, s in enumerate(sections) if selected[i]],
        "omitted": [{"section": k, "dropped": v} for k, v in dropped.items()],
        "truncated": bool(total_dropped),
        "used": len(text),
    }

# Для triplex_task_end: обучаем память только на внешнем сигнале, не на самооценке модели.
_EXTERNAL_SIGNALS = {"user", "test", "eval", "tool_result", "document"}
_TASK_OUTCOMES = {"success", "partial", "failed"}

# ---------- Профили инструментов ----------
# all/admin — полный каталог (обратная совместимость). Остальные профили сужают tools/list
# и отклоняют вызовы чужих инструментов: агенту не нужно видеть админские и S-слойные
# команды, а ошибки «нет прав» больше не тратят контекст.
CORE_TOOLS = frozenset({
    "triplex_search", "triplex_brief", "triplex_evidence", "triplex_read_document",
    "triplex_think", "triplex_query", "triplex_facts", "triplex_associations", "triplex_graph",
    "triplex_stats", "triplex_health", "triplex_check", "triplex_thoughts",
    "triplex_reflect", "triplex_impulses",
    "skill_list", "skill_read", "skill_detail", "identity_chain",
    "web_search", "web_fetch", "web_read",
    "code_glob", "code_audit", "code_tree", "code_references", "code_git",
    "activity_recent", "pulsenet_metrics", "pulsenet_guide", "whoami",
})
AGENT_TOOLS = CORE_TOOLS | frozenset({
    "triplex_ingest", "triplex_remember", "triplex_assert", "triplex_supersede",
    "triplex_retract", "triplex_confirm", "triplex_link", "triplex_define_relation",
    "triplex_feedback", "triplex_task_begin", "triplex_task_end", "triplex_consolidate",
    "identity_propose", "identity_commit", "image_generate",
    "pulsenet_record_generation",
})
MAINTAINER_TOOLS = AGENT_TOOLS | frozenset({
    "triplex_distill", "skill_write", "skill_signal", "skill_revise", "skill_rollback",
    "selfdev_episodes", "selfdev_cycle",
})
TOOL_PROFILES: Dict[str, Optional[frozenset]] = {
    "all": None,
    "admin": None,
    "core": CORE_TOOLS,
    "agent": AGENT_TOOLS,
    "maintainer": MAINTAINER_TOOLS,
}


@dataclass
class Settings:
    data_dir: str = "data_unified"
    owner_token: str = ""
    owner_id: str = "owner"
    admins: set = field(default_factory=set)
    code_users: set = field(default_factory=set)
    code_roots: Dict[str, str] = field(default_factory=dict)
    allowed_hosts: List[str] = field(default_factory=lambda: ["127.0.0.1:*", "localhost:*"])
    allowed_origins: List[str] = field(default_factory=lambda: ["http://127.0.0.1:*", "http://localhost:*"])
    identity_min_days: int = 2
    core_min_interval_hours: float = 24.0
    memory_scope: str = "per_user"          # per_user — личная память + отдельная глобальная; shared — legacy
    tool_profile: str = "all"               # all | core | agent | maintainer | admin
    user_tool_profiles: Dict[str, str] = field(default_factory=dict)
    env: Dict[str, str] = field(default_factory=dict)   # переменные для эмбеддера и экстрактора

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        csv = lambda k: {x.strip() for x in env.get(k, "").split(",") if x.strip()}  # noqa: E731
        hosts = [h.strip() for h in env.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
        origins = [o.strip() for o in env.get("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()]
        allowed_hosts = hosts or ["127.0.0.1:*", "localhost:*", "127.0.0.1", "localhost"]
        allowed_origins = origins or [
            "http://127.0.0.1:*", "http://localhost:*",
            "http://127.0.0.1", "http://localhost",
        ]
        user_profiles: Dict[str, str] = {}
        for part in env.get("MCP_USER_TOOL_PROFILES", "").split(","):
            if "=" in part:
                uid, profile = part.split("=", 1)
                if uid.strip() and profile.strip():
                    user_profiles[uid.strip()] = profile.strip().lower()
        return cls(
            data_dir=env.get("PULSENET_DATA_DIR", "data_unified"),
            owner_token=env.get("PULSENET_MCP_TOKEN", ""),
            owner_id=env.get("MCP_OWNER_ID", "owner"),
            admins=csv("MCP_ADMIN_USERS"),
            code_users=csv("CODE_ACCESS_USERS"),
            code_roots=parse_roots(env.get("CODE_ROOTS", "")),
            allowed_hosts=allowed_hosts,
            allowed_origins=allowed_origins,
            identity_min_days=int(env.get("IDENTITY_MIN_DAYS", "2")),
            core_min_interval_hours=float(env.get("CORE_MIN_INTERVAL_HOURS", "24")),
            memory_scope=(env.get("MCP_MEMORY_SCOPE") or "per_user").strip().lower(),
            tool_profile=(env.get("MCP_TOOL_PROFILE") or "all").strip().lower() or "all",
            user_tool_profiles=user_profiles,
            env=dict(env),
        )


def _uid(ctx) -> tuple:
    """user_id из токена (ставит BearerAuthMiddleware). Возвращает (uid, error)."""
    try:
        req = ctx.request_context.request
        uid = req.state.user_id
    except Exception:  # noqa: BLE001
        uid = None
    if not uid:
        return None, "нет идентификации: нужен Authorization: Bearer <токен>"
    return uid, None


def _result_metrics(result: Any) -> tuple:
    """(ok, error, chars) для журнала метрик: без сохранения аргументов и текста ответа.

    FastMCP с convert_result=True отдаёт либо список content-блоков, либо пару
    (unstructured_content, structured_content), поэтому разбираем обёртку, не
    полагаясь только на dict.
    """
    def check(obj: Any) -> tuple:
        if isinstance(obj, dict):
            status = str(obj.get("status") or "").lower()
            if status in ("error", "failed") or obj.get("isError"):
                return False, str(obj.get("message") or obj.get("error") or status or "error")
            return True, ""
        if isinstance(obj, (list, tuple)):
            for item in obj:
                ok_item, err_item = check(item)
                if not ok_item:
                    return False, err_item
            return True, ""
        if getattr(obj, "isError", False):
            return False, "error"
        structured = getattr(obj, "structuredContent", None)
        if isinstance(structured, dict):
            return check(structured)
        text = getattr(obj, "text", None)
        if isinstance(text, str) and text.lstrip().startswith(("{", "[")):
            try:
                return check(json.loads(text))
            except ValueError:
                pass
        return True, ""

    ok, error = check(result)
    payload: Any = result
    if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
        payload = result[1]
    elif isinstance(result, list) and result and all(hasattr(x, "text") for x in result):
        payload = [getattr(x, "text", "") for x in result]
    try:
        chars = len(json.dumps(payload, ensure_ascii=False, default=str))
    except Exception:  # noqa: BLE001
        try:
            chars = len(str(payload))
        except Exception:  # noqa: BLE001
            chars = 0
    return ok, error[:200], int(chars)


def _err(msg: str, **extra) -> Dict[str, Any]:
    """Стабильная ошибка инструмента: логика не ломает транспорт, агент видит code/retryable."""
    code = extra.pop("code", "error")
    retryable = extra.pop("retryable", False)
    conflict = extra.pop("conflict", False)
    details = extra.pop("details", None)
    out = {"status": "error", "message": msg, "code": code, "retryable": bool(retryable),
           "conflict": bool(conflict)}
    if details is not None:
        out["details"] = details
    out.update(extra)
    return out


def _env_num(env: dict, key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float((env or {}).get(key, default))
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def build_mcp(cfg: Settings, memories: UserMemories, identity: IdentityStore,
              core: SharedCore, code: CodeAccess, transport_security=None,
              image_cfg: Optional[ImageConfig] = None, tokens: Optional[TokenStore] = None) -> FastMCP:
    mcp = FastMCP(SERVER_NAME, instructions=SERVER_INSTRUCTIONS,
                  stateless_http=True, json_response=True,
                  transport_security=transport_security)
    # FastMCP не принимает version: в initialize уходит версия пакета SDK (1.x).
    # Подменяем на версию сервера, чтобы serverInfo совпадал с whoami/guide.
    mcp._mcp_server.version = SERVER_VERSION
    activity = ActivityLog(cfg.data_dir)
    metrics = MetricsLog(cfg.data_dir)
    images = ImageGenerator(image_cfg or ImageConfig.from_env(cfg.env or None))
    workspace = Workspace(cfg.data_dir, skills_write=(cfg.env.get("AGENT_SKILLS_WRITE", "1") == "1"))
    skill_cfg = {
        "min_runs": int(_env_num(cfg.env, "PULSENET_SKILL_MIN_RUNS", 3, 1, 50)),
        "min_rate": _env_num(cfg.env, "PULSENET_SKILL_MIN_RATE", 0.8, 0.5, 1.0),
        "min_strong": _env_num(cfg.env, "PULSENET_SKILL_MIN_STRONG", 1.0, 0.0, 10.0),
        "min_margin": _env_num(cfg.env, "PULSENET_SKILL_MIN_MARGIN", 0.0, -1.0, 1.0),
    }
    _selfdev_cache: Dict[str, tuple] = {}
    _selfdev_lock = threading.RLock()

    def selfdev_for(uid: str):
        key = (uid or "").strip() or "shared"
        with _selfdev_lock:
            pair = _selfdev_cache.get(key)
            if pair is None:
                pair = (EpisodeStore(cfg.data_dir, key), SkillLedger(cfg.data_dir, key, workspace, skill_cfg))
                _selfdev_cache[key] = pair
            return pair

    def _source_from_signal(signal: str) -> str:
        s = (signal or "").strip().lower()
        mapping = {
            "user": "user", "tests": "tests", "test": "tests", "eval": "tests",
            "tool_result": "tools", "tools": "tools", "document": "document", "env": "env",
            "model": "model", "self": "self",
        }
        return mapping.get(s, "model")

    def _episode_outcome(outcome: str, signal: str) -> str:
        source = _source_from_signal(signal)
        valence = 0.0
        if outcome == "success":
            valence = 1.0
        elif outcome == "failed":
            valence = -1.0
        elif outcome == "partial":
            valence = 0.3
        from ..selfdev.episodes import outcome_from_credit
        if source in ("model", "self"):
            # модель не фиксирует исход как внешний успех; сохраняем как unknown/partial по смыслу
            return "partial" if outcome == "partial" else ("unknown" if outcome == "success" else "error")
        return outcome_from_credit(valence, failures=1 if outcome == "failed" else 0)

    # Аннотации — для клиентов вроде opencode/Claude: сразу видно, что читает,
    # что пишет и что ходит во внешний мир. Это снижает «на всякий случай»
    # вызовы записи и помогает строить трассу без разбора описаний.
    _WRITE_MCP = {
        "triplex_ingest", "triplex_remember", "triplex_assert", "triplex_supersede", "triplex_retract",
        "triplex_confirm", "triplex_link", "triplex_define_relation", "triplex_feedback",
        "triplex_task_begin", "triplex_task_end", "triplex_distill",
        "identity_propose", "identity_commit", "core_propose", "core_commit",
        "image_generate", "pulsenet_record_generation",
        "skill_write", "skill_signal", "skill_revise", "skill_rollback", "selfdev_cycle",
        "mcp_issue_token", "mcp_rotate_token", "mcp_revoke_token",
    }
    _DESTRUCTIVE_MCP = {
        "triplex_retract", "triplex_supersede", "triplex_confirm",
        "triplex_distill", "identity_commit", "core_commit",
        "skill_rollback", "mcp_rotate_token", "mcp_revoke_token",
    }
    _OPEN_WORLD_MCP = {"web_search", "web_fetch", "web_read", "image_generate"}

    def _offload_sync_tools() -> None:
        """Увести синхронные инструменты в рабочий поток.

        FastMCP вызывает sync-функцию прямо в event loop: экстракция, эмбеддинги
        и HTTP-запросы на десятки секунд останавливают ping и вызовы других
        клиентов. Валидация аргументов уже собрана в ``fn_metadata``, поэтому
        подменяем только ``fn`` на async-обёртку; контекст и kwargs проходят как есть.
        """
        try:
            registry = getattr(getattr(mcp, "_tool_manager"), "_tools")
        except AttributeError:          # pragma: no cover — совместимость с SDK
            return
        for tool in list(registry.values()):
            if getattr(tool, "is_async", False):
                continue
            fn = tool.fn

            @functools.wraps(fn)
            async def runner(*args, __fn=fn, **kwargs):
                return await asyncio.to_thread(__fn, *args, **kwargs)

            tool.fn = runner
            tool.is_async = True

    def _apply_tool_annotations() -> None:
        """Проставить readOnly/destructive/openWorld по имени зарегистрированного инструмента.

        Отдельно от декораторов, чтобы регистрация оставалась простым mcp.tool
        и клиенты (opencode/Claude) видели политику вызова до чтения описаний.
        """
        try:
            registry = getattr(getattr(mcp, "_tool_manager"), "_tools")
        except AttributeError:          # pragma: no cover — совместимость с SDK
            return
        for name, tool in list(registry.items()):
            if getattr(tool, "annotations", None):
                continue
            tool.annotations = ToolAnnotations(
                readOnlyHint=name not in _WRITE_MCP,
                destructiveHint=name in _DESTRUCTIVE_MCP,
                openWorldHint=name in _OPEN_WORLD_MCP,
            )

    def _apply_tool_profiles() -> None:
        """Фильтровать tools/list и вызовы по профилю пользователя (ContextVar из middleware)."""
        mgr = mcp._tool_manager
        orig_list = mgr.list_tools
        orig_call = mgr.call_tool

        def filtered_list():
            allowed = _allowed_for(current_user())
            tools = orig_list()
            if allowed is None:
                return tools
            return [t for t in tools if t.name in allowed]

        async def guarded_call(name, arguments, context=None, convert_result=False):
            uid = current_user()
            allowed = _allowed_for(uid)
            if allowed is not None and name not in allowed:
                profile = _profile_for(uid)
                if uid:
                    metrics.record(uid, name, False, 0.0, error="profile_denied")
                raise ToolError(
                    f"инструмент {name} недоступен в профиле {profile}; "
                    f"доступно {len(allowed)} инструментов. Смените профиль "
                    f"(MCP_TOOL_PROFILE / MCP_USER_TOOL_PROFILES) или используйте pulsenet_guide(topic).")
            started = time.perf_counter()
            try:
                result = await orig_call(name, arguments, context=context,
                                         convert_result=convert_result)
            except Exception as exc:
                if uid:
                    metrics.record(uid, name, False,
                                   (time.perf_counter() - started) * 1000.0,
                                   error=f"{type(exc).__name__}: {exc}")
                raise
            if uid:
                ok, error, chars = _result_metrics(result)
                metrics.record(uid, name, ok, (time.perf_counter() - started) * 1000.0,
                               chars=chars, error=error)
            return result

        mgr.list_tools = filtered_list
        mgr.call_tool = guarded_call

    def audit(tool: str, summarize=None):
        """Пишет вызов в журнал активности пользователя. Ошибка журнала инструмент не ломает."""
        def record(ctx, kwargs, result):
            try:
                uid = _uid(ctx)[0] if ctx is not None else None
                if not uid:
                    return
                text = summarize(kwargs) if summarize else ""
                ok = not (isinstance(result, dict) and result.get("status") == "error")
                activity.record(uid, tool, text, ok)
            except Exception:  # noqa: BLE001
                pass

        def deco(fn):
            if inspect.iscoroutinefunction(fn):
                @functools.wraps(fn)
                async def wrapper(*args, **kwargs):
                    result = await fn(*args, **kwargs)
                    record(kwargs.get("ctx"), kwargs, result)
                    return result
            else:
                @functools.wraps(fn)
                def wrapper(*args, **kwargs):
                    result = fn(*args, **kwargs)
                    record(kwargs.get("ctx"), kwargs, result)
                    return result
            return wrapper
        return deco

    def mem_of(ctx, memory: str = "personal"):
        uid, err = _uid(ctx)
        if err:
            return None, None, _err(err)
        if memory not in ("personal", "global"):
            return None, None, _err("memory должен быть personal или global", code="invalid_memory")
        if memory == "global":
            return uid, memories.global_memory(), None
        return uid, memories.for_user(uid), None

    def is_admin(uid: str) -> bool:
        return uid in cfg.admins

    def _profile_for(uid: Optional[str]) -> str:
        raw = (cfg.user_tool_profiles.get(uid or "") or cfg.tool_profile or "all").strip().lower()
        return raw if raw in TOOL_PROFILES else "all"

    def _allowed_for(uid: Optional[str]) -> Optional[frozenset]:
        return TOOL_PROFILES[_profile_for(uid)]

    def _extractor_for(model: str):
        if (cfg.env.get("TRIPLEX_EXTRACT") or "1") != "0":
            from ..memory_service import build_extractor
            return build_extractor(cfg.env, model=model)
        if (model or "").strip():
            return _NO_EXTRACT
        return None

    def _doc_text(mem, doc_id: str) -> Optional[str]:
        docs = getattr(getattr(mem, "docs", None), "docs", None) or {}
        doc = docs.get(doc_id) if isinstance(docs, dict) else None
        if doc is None:
            return None
        return getattr(doc, "text", "") or ""

    def _resolve_span(mem, doc_id: str, span=None, quote: str = "") -> Optional[List[int]]:
        text = _doc_text(mem, doc_id) if doc_id else None
        if text is None:                    # I1: источник — реально сохранённый документ
            return None
        if isinstance(span, (list, tuple)) and len(span) == 2:
            try:
                a, b = int(span[0]), int(span[1])
                if 0 <= a < b <= len(text):
                    return [a, b]
            except (TypeError, ValueError):
                pass
        q = quote or ""
        if q:
            idx = text.find(q)
            if idx >= 0:
                return [idx, idx + len(q)]
            try:
                m = re.search(re.escape(q), text, re.I)
            except re.error:
                m = None
            if m:
                return [m.start(), m.end()]
        return None

    def _assert_one(mem, uid: str, s: str, r: str, o: str, doc_id: str,
                    span: List[int], confidence: float = 0.8,
                    functional: bool = False) -> Dict[str, Any]:
        try:
            with mem._lock:
                out = mem.assert_triple(s, r, o, source={"doc_id": doc_id, "span": span, "agent": uid},
                                        confidence=confidence, functional=functional)
        except (InvariantError, ValueError, KeyError) as exc:
            return {"status": "error", "message": str(exc)}
        if out.get("status") != "ok":
            return out
        return {"status": "ok", "fact_id": out["fact_id"],
                "fact": fact_to_dict(mem.journal.facts[out["fact_id"]]),
                "text": out.get("text", ""), "relation": out.get("relation"),
                "relation_status": out.get("relation_status")}

    # ---------- MCP resources и prompts ----------
    # Resources дают клиенту состояние без вызова инструмента (и без траты токенов на
    # описание аргументов), prompts — готовые рабочие шаблоны для типовых циклов.

    def _resource_user() -> Optional[str]:
        return current_user()

    @mcp.resource("pulsenet://profile", name="profile",
                  description="Пользователь, профиль инструментов, права и корни кода",
                  mime_type="application/json")
    def resource_profile() -> Dict[str, Any]:
        uid = _resource_user()
        if not uid:
            return {"status": "error", "message": "нет идентификации пользователя"}
        return {"status": "ok", "server": SERVER_NAME, "version": SERVER_VERSION,
                "user": uid, "admin": is_admin(uid), "tool_profile": _profile_for(uid),
                "tools_count": len(mcp._tool_manager.list_tools()),
                "memory_scope": cfg.memory_scope, "code_access": uid in cfg.code_users,
                "code_roots": sorted(cfg.code_roots), "profiles": sorted(TOOL_PROFILES)}

    @mcp.resource("pulsenet://identity", name="identity",
                  description="Общее ядро, личная цепочка идентичности и ожидающие кандидаты",
                  mime_type="application/json")
    def resource_identity() -> Dict[str, Any]:
        uid = _resource_user()
        if not uid:
            return {"status": "error", "message": "нет идентификации пользователя"}
        try:
            chain = identity.chain(uid)
            core_state = core.get()
        except (ValueError, OSError) as exc:
            return {"status": "error", "message": str(exc)}
        return {"status": "ok", "user": uid, "core": core_state.get("current"),
                "core_pending": core_state.get("pending"),
                "chain": chain.get("chain", []), "pending": chain.get("pending", [])}

    @mcp.resource("pulsenet://skills", name="skills",
                  description="Активные навыки workspace: имя, описание, триггеры",
                  mime_type="application/json")
    def resource_skills() -> Dict[str, Any]:
        uid = _resource_user()
        if not uid:
            return {"status": "error", "message": "нет идентификации пользователя"}
        try:
            rows = workspace.skill_list()
        except Exception as exc:  # noqa: BLE001
            return {"status": "error", "message": str(exc)}
        return {"status": "ok", "user": uid, "count": len(rows), "skills": rows}

    @mcp.resource("pulsenet://state", name="state",
                  description="Счётчики памяти и последние действия пользователя",
                  mime_type="application/json")
    def resource_state() -> Dict[str, Any]:
        uid = _resource_user()
        if not uid:
            return {"status": "error", "message": "нет идентификации пользователя"}
        try:
            state = memories.for_user(uid).stats()
        except (ValueError, OSError) as exc:
            return {"status": "error", "message": str(exc)}
        open_tasks = []
        try:
            store, _ledger = selfdev_for(uid)
            open_tasks = store.open_tasks(limit=10)
        except Exception:  # noqa: BLE001
            open_tasks = []
        return {"status": "ok", "user": uid, "memory_scope": cfg.memory_scope,
                "state": state, "open_tasks": open_tasks,
                "recent_activity": activity.recent(uid, 10)}

    MCP_RESOURCE_URIS = ("pulsenet://profile", "pulsenet://identity",
                         "pulsenet://skills", "pulsenet://state")
    MCP_PROMPT_NAMES = ("pulsenet_start_task", "pulsenet_verify_claim",
                        "pulsenet_save_decision")

    @mcp.prompt(name="pulsenet_start_task",
                description="Начать задачу с контекстом памяти и замкнуть её исход")
    def prompt_start_task(task: str, goal: str = "") -> str:
        return (
            "Начни задачу через MCP pulsenet-unified. Не отвечай по памяти до сбора опор.\n"
            f"Задача: {task}\nЦель/критерий успеха: {goal or 'сформулируй и проверь'}\n\n"
            "Порядок:\n"
            "1. triplex_brief(task=..., goal=..., budget_chars=4000) — один компактный контекст.\n"
            "2. Если в brief есть факты, проверь ключевые через triplex_evidence(fact_id); "
            "при необходимости дочитай первоисточник triplex_read_document(doc_id, start, max_chars).\n"
            "3. Чего не хватает — добери web_search/web_fetch, code_audit/code_glob или вопросом пользователю.\n"
            "4. Выполни задачу и заверши triplex_task_end(task_id, outcome, signal, verified, "
            "verdicts/facts/skills_used, note); signal=model/self не является внешним подтверждением.\n"
            "5. В итоге укажи, какие fact_id/doc_id/URL реально использованы, и что осталось непроверенным."
        )

    @mcp.prompt(name="pulsenet_verify_claim",
                description="Проверить утверждение по памяти и первоисточникам")
    def prompt_verify_claim(claim: str, fact_id: str = "") -> str:
        target = f" (fact_id: {fact_id})" if fact_id else ""
        return (
            f"Проверь утверждение{target}: {claim}\n\n"
            "1. Найди опоры: triplex_search/triplex_think; если дан fact_id — triplex_evidence(fact_id).\n"
            "2. Сверь цитату с первоисточником: triplex_read_document(doc_id, start, max_chars).\n"
            "3. Если память не даёт ответа или источник модельный/устаревший — проверь внешне "
            "(web_search/web_fetch) или по коду (code_audit/code_glob).\n"
            "4. Верни: вывод (подтверждено/опровергнуто/недостаточно данных), точные цитаты и id/URL, "
            "уровень доверия к источнику, что осталось непроверенным.\n"
            "5. Не записывай вывод как факт без подтверждённого doc_id+span/quote и внешнего сигнала."
        )

    @mcp.prompt(name="pulsenet_save_decision",
                description="Сохранить подтверждённое решение с источником и сигналом")
    def prompt_save_decision(decision: str) -> str:
        return (
            "Сохрани подтверждённое решение в память ТРИПЛЕКСИЯ.\n"
            f"Решение/контекст: {decision}\n\n"
            "1. Сохрани исходный текст через triplex_remember(text=..., role='user', "
            "facts=[{s, r, o, quote}]) — quote должен дословно встречаться в тексте; "
            "если факты извлекаются отдельно, сначала triplex_ingest и получи doc_id.\n"
            "2. Проверь результат: status=ok и fact_id; при отказе прочитай reason и исправь, "
            "не повторяй вызов вслепую.\n"
            "3. Устаревшее замени через triplex_supersede, ошибочное — triplex_retract.\n"
            "4. Если решение завершает задачу — triplex_task_end(task_id, outcome='success', "
            "signal='user'|'test'|'tool_result'|'document', verified=true, facts/skills_used)."
        )

    # ---------- память ----------

    @mcp.tool()
    @audit("triplex_ingest", lambda k: k.get("text", ""))
    def triplex_ingest(text: str = Field(..., description="Текст для сохранения (сообщение, решение, заметка)"),
                       session_id: str = Field("", description="Необязательный id сессии"),
                       role: str = Field("user", description="user | assistant | system"),
                       model: str = Field("", description="Модель экстракции; пусто — уже загруженная в LM Studio "
                                                          "(иначе TRIPLEX_LLM_MODEL). Без переключения модели"),
                       recorded_at: str = Field("", description="Стабильная ISO-метка для идемпотентной "
                                                                "загрузки чата; пусто — время сервера"),
                       extract: bool = Field(True, description="Запускать LLM-экстракцию фактов; "
                                                               "false — только сохранить документ и чанки"),
                       ctx: Context = None) -> Dict[str, Any]:
        """Сохранить документ в память и извлечь из него факты. Документ сохраняется даже при сбое
        извлечения. Возвращает doc_id: его нужно указать как source при triplex_assert.

        model — модель извлечения: чат передаёт свою текущую модель; пусто — уже загруженная
        в LM Studio. Экстракция не загружает и не переключает модель.
        extract=false пропускает LLM и сразу возвращает doc_id для ручного triplex_assert."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            # Пустой model теперь не «модель из .env»: build_extractor берёт загруженную
            # в LM Studio модель на момент вызова. TRIPLEX_EXTRACT=0 сохраняет старое
            # поведение: без явной модели — no_extractor, с явной — документ без фактов.
            extractor = _extractor_for(model) if extract else None
            return mem.ingest(text, session_id=session_id, role=role, agent=uid,
                              recorded_at=(recorded_at or None), extractor=extractor,
                              extract=extract)
        except ValueError as exc:
            return _err(str(exc))

    @mcp.tool()
    @audit("triplex_remember", lambda k: (k.get("text") or "")[:120])
    def triplex_remember(text: str = Field(..., description="Текст для сохранения и запоминания"),
                         facts: Optional[List[dict]] = Field(
                             None, description="Факты для записи: [{s, r, o, quote?|span?, confidence?, functional?}]"),
                         session_id: str = Field("", description="Необязательный id сессии"),
                         role: str = Field("user", description="user | assistant | system"),
                         model: str = Field("", description="Модель экстракции; пусто — уже загруженная в LM Studio"),
                         recorded_at: str = Field("", description="Стабильная ISO-метка для идемпотентной загрузки"),
                         confidence: float = Field(0.8, ge=0, le=1, description="Уверенность фактов по умолчанию"),
                         extract: Optional[bool] = Field(
                             None, description="Запускать LLM-экстракцию: null — авто "
                                               "(не запускать, если передан facts), true — да, false — нет"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Сохранить текст и записать факты за один вызов: ingest + assert.

        Если переданы facts=[{s, r, o, quote}], LLM-экстрактор по умолчанию не запускается:
        это быстрый путь без ожидания модели. span ищется по дословной цитате из текста
        (или принимается готовый span). Инвариант I1 сохраняется: факт без найденного span
        отклоняется. extract=true позволяет дополнительно извлечь факты моделью.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            do_extract = (not facts) if extract is None else bool(extract)
            extractor = _extractor_for(model) if do_extract else None
            out = mem.ingest(text, session_id=session_id, role=role, agent=uid,
                             recorded_at=(recorded_at or None), extractor=extractor,
                             extract=do_extract)
        except ValueError as exc:
            return _err(str(exc))
        doc_id = out.get("doc_id", "")
        results: List[Dict[str, Any]] = []
        for idx, item in enumerate(facts or []):
            if not isinstance(item, dict):
                results.append({"index": idx, "status": "error", "message": "факт должен быть объектом"})
                continue
            s = str(item.get("s", "") or "").strip()
            r = str(item.get("r", "") or "").strip()
            o = str(item.get("o", "") or "").strip()
            if not (s and r and o):
                results.append({"index": idx, "status": "error", "message": "нужны s, r, o"})
                continue
            item_doc = str(item.get("doc_id", "") or doc_id)
            if not item_doc:
                results.append({"index": idx, "status": "error", "message": "нет doc_id"})
                continue
            span = _resolve_span(mem, item_doc, item.get("span"), str(item.get("quote", "") or item.get("evidence", "")))
            if span is None:
                results.append({"index": idx, "status": "rejected", "reason": "span_not_found",
                                "fact": {"s": s, "r": r, "o": o},
                                "message": "цитата не найдена в сохранённом документе; "
                                           "укажите quote дословно или span в границах текста"})
                continue
            conf = item.get("confidence", confidence)
            try:
                conf = float(conf)
            except (TypeError, ValueError):
                conf = confidence
            res = _assert_one(mem, uid, s, r, o, item_doc, span,
                              confidence=max(0.0, min(1.0, conf)),
                              functional=bool(item.get("functional", False)))
            res["index"] = idx
            res["span"] = span
            results.append(res)
        ok_count = sum(1 for r_ in results if r_.get("status") == "ok")
        failed = len(results) - ok_count
        return {
            "status": "ok" if not failed else ("partial" if ok_count else "error"),
            "doc_id": doc_id,
            "ingest_status": out.get("status"),
            "ingest_hint": out.get("hint", ""),
            "extracted": out.get("facts", []),
            "needs_confirmation": out.get("needs_confirmation", []),
            "dropped": out.get("dropped", []),
            "asserted": results,
            "asserted_ok": ok_count,
            "asserted_failed": failed,
        }

    @mcp.tool()
    @audit("triplex_search", lambda k: k.get("query", ""))
    def triplex_search(query: str = Field(..., description="Что вспомнить"),
                       k: int = Field(8, ge=1, le=50),
                       as_of: Optional[str] = Field(None, description="ISO 8601, по умолчанию сейчас"),
                       include_archived: bool = Field(False),
                       goal: str = Field("", description="Активная цель: задаёт направление импульса"),
                       activate: bool = Field(True, description="Пускать активационный поток по графу"),
                       remember_thought: bool = Field(
                           False, description="Сохранять мысль для графа и обратной связи "
                                              "(для задачи используйте triplex_task_begin)"),
                       open_questions_limit: int = Field(
                           5, ge=0, le=10, description="Сколько открытых вопросов показать"),
                       min_confidence: Optional[float] = Field(
                           None, ge=0.0, le=1.0,
                           description="Порог уверенности для открытых вопросов (по умолчанию 0.7). "
                                       "Если задан явно, поднимает и порог фактов до этого значения"),
                       min_fact_confidence: float = Field(
                           0.35, ge=0.0, le=1.0,
                           description="Факты ниже порога не попадают в recall (0 — не фильтровать)"),
                       suppress_near_duplicates: bool = Field(
                           True, description="Убирать почти-дубли и разбавлять повторы (MMR)"),
                       memory: str = Field(
                           "personal", description="personal — личная память; global — общая дистиллированная память"),
                       scope: Optional[str] = Field(None, description="scope мысли; по умолчанию mcp:<uid>"),
                       k_chunks: Optional[int] = Field(None, ge=1, le=50),
                       coarse: Optional[int] = Field(None, ge=1, le=200),
                       depth: Optional[int] = Field(None, ge=1, le=8),
                       budget_facts_chars: Optional[int] = Field(None, ge=200, le=20000),
                       budget_chunks_chars: Optional[int] = Field(None, ge=200, le=20000),
                       ctx: Context = None) -> Dict[str, Any]:
        """Гибридный поиск: активация графа + факты с источниками + фрагменты документов."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        # Явный min_confidence — это порог «установленных» фактов, а не только вопросов:
        # иначе агент, попросивший >=0.7, получал факты с 0.4. Без него факты фильтрует
        # отдельный min_fact_confidence (по умолчанию 0.35).
        fact_floor = (max(float(min_fact_confidence), float(min_confidence))
                      if min_confidence is not None else float(min_fact_confidence))
        res = mem.recall(query, as_of=as_of, k_facts=k, include_archived=include_archived,
                         activate=activate, goal=goal, scope=scope or ("mcp:" + uid),
                         remember_thought=remember_thought and memory != "global",
                         open_questions_limit=open_questions_limit,
                         min_confidence=min_confidence,
                         min_fact_confidence=fact_floor,
                         suppress_near_duplicates=suppress_near_duplicates,
                         k_chunks=k_chunks if k_chunks is not None else 4,
                         coarse=coarse if coarse is not None else 24,
                         depth=depth if depth is not None else 2,
                         budget_facts_chars=budget_facts_chars if budget_facts_chars is not None else 3200,
                         budget_chunks_chars=budget_chunks_chars if budget_chunks_chars is not None else 1600)
        # context_sections — внутренний формат для brief; в ответе поиска секции уже
        # разложены в facts/chunks/context, дублировать тот же текст не нужно.
        res.pop("context_sections", None)
        res["thresholds"] = {
            "min_confidence": 0.7 if min_confidence is None else float(min_confidence),
            "min_fact_confidence": fact_floor,
        }
        return res

    @mcp.tool()
    @audit("triplex_brief", lambda k: k.get("task", ""))
    def triplex_brief(task: str = Field(..., description="Задача/вопрос, под который собрать контекст"),
                      goal: str = Field("", description="Цель или критерий успеха"),
                      k: int = Field(8, ge=1, le=30),
                      budget_chars: int = Field(4000, ge=800, le=16000,
                                                description="Бюджет символов на итоговый brief"),
                      memory: str = Field(
                          "personal", description="personal — личная память; global — общая дистиллированная"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Компактный пакет контекста под задачу за один вызов.

        Вместо цепочки triplex_search + triplex_think + skill_match + selfdev_episodes:
        общее ядро, личная идентичность, факты с источниками, конфликты, пробелы,
        похожие прошлые задачи, подходящие навыки и следующие шаги. Секции
        упаковываются по приоритету целыми строками: факт не режется посередине,
        а `budget.sections`/`budget.omitted` показывают, что вошло и что вытеснено.
        """
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        # Recall отдаёт секции с запасом, а упаковка brief сама решает, что влезет
        # целиком: иначе recall обрезал бы факты до доли бюджета и brief недобирал бы.
        facts_budget = max(3200, budget_chars)
        chunks_budget = max(1600, budget_chars)
        res = mem.recall(task, k_facts=k, activate=True, goal=goal,
                         scope="mcp:" + uid, remember_thought=(memory != "global"),
                         open_questions_limit=5, min_confidence=0.7,
                         budget_facts_chars=facts_budget,
                         budget_chunks_chars=chunks_budget)
        thought = res.get("thought") or {}
        conflicts = thought.get("conflicts") or []
        questions = thought.get("open_questions") or []
        fact_ids = [str(x.get("fact_id")) for x in (res.get("facts") or []) if x.get("fact_id")]
        similar_episodes = []
        open_tasks = []
        try:
            store, _ledger = selfdev_for(uid)
            similar_episodes = [
                {key: ep.get(key) for key in ("episode_id", "task", "outcome", "credit", "ts")}
                for ep in store.search(f"{task}\n{goal}", limit=3)
            ]
            open_tasks = store.open_tasks(limit=5)
        except Exception:  # noqa: BLE001
            similar_episodes = []
            open_tasks = []
        skills = []
        try:
            for s in workspace.skill_match(f"{task}\n{goal}", k=3, min_score=1.5):
                skills.append({"name": s.get("name"),
                               "description": (s.get("description") or "")[:160]})
        except Exception:  # noqa: BLE001
            skills = []

        core_lines, identity_lines = [], []
        if memory == "personal":
            try:
                current = (core.get().get("current") or {})
                if current.get("content"):
                    core_lines.append(str(current["content"])[:600])
            except Exception:  # noqa: BLE001
                pass
            try:
                chain = (identity.chain(uid).get("chain") or [])[-4:]
                for link in chain:
                    content = str(link.get("content") or "").strip()
                    if content:
                        kind = str(link.get("kind") or "").strip()
                        identity_lines.append(f"- {('[' + kind + '] ') if kind else ''}{content[:300]}")
            except Exception:  # noqa: BLE001
                pass

        ctx_sections = res.get("context_sections") or {}
        fact_lines = [ln for ln in str(ctx_sections.get("facts") or "").splitlines() if ln.strip()]
        chunk_lines = [ln for ln in str(ctx_sections.get("chunks") or "").splitlines() if ln.strip()]
        if not ctx_sections and res.get("context"):
            # совместимость с памятью, которая ещё не отдаёт context_sections
            for ln in str(res["context"]).splitlines():
                if ln.startswith("- ["):
                    fact_lines.append(ln)
                elif ln.startswith("> "):
                    chunk_lines.append(ln)

        sections: List[Dict[str, Any]] = []
        if core_lines:
            sections.append({"title": "ОБЩЕЕ ЯДРО", "lines": core_lines, "priority": 2})
        if identity_lines:
            sections.append({"title": "ЛИЧНАЯ ИДЕНТИЧНОСТЬ", "lines": identity_lines, "priority": 3})
        if fact_lines:
            sections.append({"title": "КОНТЕКСТ ИЗ ПАМЯТИ", "lines": fact_lines, "priority": 1})
        if conflicts:
            sections.append({
                "title": "КОНФЛИКТЫ", "priority": 0,
                "lines": [f"- {c.get('message') or c}" if isinstance(c, dict) else f"- {c}"
                          for c in conflicts[:5]],
            })
        if questions:
            sections.append({"title": "ЧЕГО НЕ ХВАТАЕТ", "priority": 4,
                             "lines": [f"- {q}" for q in questions[:5]]})
        if skills:
            sections.append({"title": "НАВЫКИ", "priority": 5,
                             "lines": [f"- {s['name']}: {s['description']}" for s in skills]})
        if similar_episodes:
            sections.append({
                "title": "ПОХОЖИЕ ПРОШЛЫЕ ЗАДАЧИ", "priority": 6,
                "lines": [f"- [{ep.get('episode_id')}] {str(ep.get('task'))[:120]} → {ep.get('outcome')} "
                          f"(credit {ep.get('credit')}, {str(ep.get('ts'))[:10]})"
                          for ep in similar_episodes],
            })
        if chunk_lines:
            sections.append({"title": "ФРАГМЕНТЫ ДОКУМЕНТОВ", "lines": chunk_lines, "priority": 7})
        packed = _pack_brief_sections(sections, budget_chars)
        brief = packed["text"]

        next_steps = []
        if conflicts:
            next_steps.append("разрешить конфликт: проверить источники и подтвердить/заменить факт")
        if questions:
            next_steps.append("закрыть пробелы: получить недостающие данные по открытым вопросам")
        if fact_ids:
            next_steps.append("проверить ключевые факты по первоисточнику: triplex_evidence(fact_id) "
                              "и при необходимости triplex_read_document(doc_id)")
        if any(ep.get("outcome") in ("rejected", "error", "failed") for ep in similar_episodes):
            next_steps.append("учесть прошлую неудачу из похожих эпизодов, не повторять тот же путь")
        if open_tasks:
            next_steps.append("закрыть открытую задачу: triplex_task_end(task_id=..., outcome=..., "
                              "signal=..., verified=...); task_id можно не указывать, если она одна")
        if not fact_ids and not (res.get("chunks") or []):
            next_steps.append("опоры в памяти нет: добыть источник (triplex_ingest, web_search, code_audit)")
        return {
            "status": res.get("status"),
            "task": task,
            "goal": goal,
            "thought_id": thought.get("thought_id"),
            "brief": brief,
            "fact_ids": fact_ids,
            "conflicts": conflicts,
            "open_questions": questions,
            "similar_episodes": similar_episodes,
            "open_tasks": open_tasks,
            "skills": skills,
            "next_steps": next_steps,
            "budget": {"chars": budget_chars, "used": len(brief), "truncated": packed["truncated"],
                       "sections": packed["included"], "omitted": packed["omitted"]},
        }

    @mcp.tool()
    @audit("triplex_evidence", lambda k: k.get("fact_id", ""))
    def triplex_evidence(fact_id: str = Field(..., description="fact_id из triplex_search/triplex_brief/triplex_think"),
                         memory: str = Field("personal", description="personal или global"),
                         context_chars: int = Field(240, ge=0, le=2000,
                                                    description="Сколько символов вокруг цитаты показать"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Проверить факт по первоисточнику: точная цитата, документ, роль и уровень доверия.

        I1 гарантирует, что цитата есть в сохранённом документе, но не то, что документ
        говорит правду. Поле trust показывает провенанс (сообщение пользователя, модель,
        внешний документ); для внешних и модельных источников нужна отдельная проверка.
        """
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        with mem._lock:
            f = mem.journal.facts.get(fact_id)
            if f is None:
                return _err(f"факт {fact_id!r} не найден", code="fact_not_found")
            fact = fact_to_dict(f)
            fact.update({"s": mem._ename(f.s), "o": mem._ename(f.o),
                         "r": f.r, "text": mem._fact_text(f), "agent": mem.agent_of(f),
                         "active": mem.fact_is_live(f.fact_id)})
            source = f.source or {}
            doc_id = str(source.get("doc_id") or "")
            doc = mem.docs.docs.get(doc_id)
            span = source.get("span")
        if doc is None:
            return {"status": "ok", "fact": fact, "fact_id": fact_id,
                    "evidence": {"verified": False, "quote": "", "span": span,
                                 "span_valid": False, "excerpt": "",
                                 "reason": "документ-источник отсутствует в памяти"},
                    "document": None,
                    "trust": {"tier": "unknown", "label": "источник не найден",
                              "role": "", "agent": "", "note": _TRUST_NOTE}}
        span_valid = False
        quote = ""
        excerpt = ""
        excerpt_span = [0, 0]
        try:
            a, b = int(span[0]), int(span[1])
            if 0 <= a <= b <= len(doc.text):
                span_valid = True
                quote = doc.text[a:b]
                left = max(0, a - int(context_chars))
                right = min(len(doc.text), b + int(context_chars))
                excerpt_span = [left, right]
                excerpt = (("…" if left > 0 else "") + doc.text[left:right]
                           + ("…" if right < len(doc.text) else ""))
        except (TypeError, ValueError, IndexError):
            span_valid = False
        return {
            "status": "ok",
            "fact_id": fact_id,
            "fact": fact,
            "evidence": {"verified": bool(span_valid and quote),
                         "quote": quote, "span": span if isinstance(span, list) else span,
                         "span_valid": span_valid, "excerpt": excerpt,
                         "excerpt_span": excerpt_span},
            "document": {
                "doc_id": doc.doc_id, "role": doc.role, "agent": doc.agent,
                "session_id": doc.session_id, "recorded_at": doc.recorded_at,
                "chars_total": len(doc.text),
            },
            "trust": _trust_for_doc(doc),
            "next": f"triplex_read_document(doc_id={doc.doc_id!r}, start=0, max_chars=4000) "
                    "для полного контекста источника",
        }

    @mcp.tool()
    @audit("triplex_read_document", lambda k: k.get("doc_id", ""))
    def triplex_read_document(
            doc_id: str = Field(..., description="doc_id из triplex_ingest/evidence"),
            start: int = Field(0, ge=0, description="Смещение в символах"),
            max_chars: int = Field(4000, ge=100, le=40000, description="Сколько символов вернуть"),
            memory: str = Field("personal", description="personal или global"),
            ctx: Context = None) -> Dict[str, Any]:
        """Прочитать сохранённый документ по doc_id (первоисточник фактов) с пагинацией.

        Возвращает текст, границы, роль/автора документа и trust-провенанс. Нужен для
        проверки цитаты в контексте, а не только по выдержке из recall.
        """
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        with mem._lock:
            doc = mem.docs.docs.get(doc_id)
        if doc is None:
            return _err(f"документ {doc_id!r} не найден", code="doc_not_found")
        total = len(doc.text)
        if start > total:
            return _err(f"start={start} за пределами документа (всего {total} символов)",
                        code="offset_out_of_range")
        end = min(total, start + int(max_chars))
        text = doc.text[start:end]
        return {
            "status": "ok",
            "doc_id": doc_id,
            "start": start,
            "end": end,
            "chars_total": total,
            "truncated": end < total,
            "next_offset": end if end < total else None,
            "text": text,
            "document": {
                "role": doc.role, "agent": doc.agent, "session_id": doc.session_id,
                "recorded_at": doc.recorded_at, "chunks": len(doc.chunks),
            },
            "trust": _trust_for_doc(doc),
        }

    @mcp.tool()
    @audit("triplex_think", lambda k: f"{k.get('query', '')} | {k.get('goal', '')}")
    def triplex_think(query: str = Field(..., description="Вопрос или тема"),
                      goal: str = Field("", description="Зачем: цель направляет импульс"),
                      k: int = Field(8, ge=1, le=50),
                      steps: int = Field(3, ge=1, le=8),
                      as_of: Optional[str] = Field(None, description="ISO 8601, по умолчанию сейчас"),
                      parent_thought_id: Optional[str] = Field(
                          None, description="id предыдущей мысли, если это её продолжение"),
                      adaptive: bool = Field(True, description="адаптировать бюджет под цель и граф"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Фаза 4+: пустить импульс и вернуть мысль — путь, альтернативы, активацию, источники."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return mem.think(query, goal=goal, as_of=as_of, k=k, steps=steps, scope="mcp:" + uid,
                         parent_thought_id=parent_thought_id, adaptive=adaptive)

    @mcp.tool()
    @audit("triplex_feedback", lambda k: (f"{len(k.get('fact_ids') or [])} × {k.get('valence')}"
                                          if not k.get("verdicts") else
                                          f"{len(k['verdicts'])} verdict(s)"))
    def triplex_feedback(
            fact_ids: List[str] = Field(default_factory=list,
                                        description="Путь из triplex_think, по порядку (старый вызов)"),
            valence: Optional[float] = Field(None, ge=-1, le=1,
                                             description=">0 — мысль подтвердилась, <0 — ошибка"),
            thought_id: Optional[str] = Field(
                None, description="id из triplex_think; без него берётся последняя мысль"),
            verdicts: Optional[List[dict]] = Field(
                None, description="Phase4+: [{fact_id, valence, reason}] — оценка каждого звена"),
            overall_valence: Optional[float] = Field(
                None, ge=-1, le=1, description="Общая оценка мысли при verdicts"),
            outcome: str = Field("", description="accepted | rejected | partial | needs_source"),
            scope: Optional[str] = Field(None, description="scope мысли; по умолчанию mcp:<uid>"),
            ctx: Context = None) -> Dict[str, Any]:
        """Фаза 4+: обратное кредитование мысли, без изменения I10.

        Старый вызов `fact_ids + valence` работает как раньше. Новый — `verdicts`
        с причиной good/irrelevant/outdated/wrong_relation/missing_link/contradiction.
        Факты должны принадлежать одному из путей мысли; чужой id отвергается.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            out = mem.feedback(fact_ids, valence, thought_id=thought_id, scope=scope or ("mcp:" + uid),
                               verdicts=verdicts, overall_valence=overall_valence, outcome=outcome)
        except (ValueError, KeyError) as exc:
            return _err(str(exc))
        if out.get("status") == "rejected":
            return _err(out.get("message", "мысль не подтверждена"))
        return out

    @mcp.tool()
    @audit("triplex_query", lambda k: f"{k.get('s')} {k.get('r')} {k.get('o')}")
    def triplex_query(s: Optional[str] = Field(None, description="субъект: имя, алиас или entity_id"),
                      r: Optional[str] = Field(None, description="отношение или его алиас"),
                      o: Optional[str] = Field(None, description="объект: имя, алиас или entity_id"),
                      as_of: Optional[str] = Field(None),
                      memory: str = Field("personal", description="personal или global"),
                      limit: int = Field(200, ge=1, le=2000,
                                         description="максимум фактов в ответе"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Действующие факты по любой комбинации субъекта, отношения и объекта.

        s/o принимают имя сущности, алиас или id; в ответе s/o — читаемые имена,
        s_id/o_id — id узлов графа, text — готовая триада."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        with mem._lock:
            s_id = mem.resolve_entity_id(s) if s is not None else None
            r_name = mem.resolve_relation_name(r) if r is not None else None
            o_id = mem.resolve_entity_id(o) if o is not None else None
            facts = mem.journal.query(s=s_id, r=r_name, o=o_id, as_of=as_of)
            shown = facts[:limit]
            items = []
            for f in shown:
                d = fact_to_dict(f)
                d["text"] = mem._fact_text(f)
                d["s_id"] = f.s
                d["o_id"] = f.o
                d["s"] = mem._ename(f.s)
                d["o"] = mem._ename(f.o)
                items.append(d)
        return {"count": len(facts), "returned": len(shown), "truncated": len(facts) > limit,
                "facts": items}

    @mcp.tool()
    @audit("triplex_assert", lambda k: f"{k.get('s')} {k.get('r')} {k.get('o')}")
    def triplex_assert(s: str = Field(""), r: str = Field(""), o: str = Field(""),
                       doc_id: str = Field("", description="doc_id из triplex_ingest"),
                       span: Optional[List[int]] = Field(
                           None, description="[start, end] символов в документе"),
                       confidence: float = Field(0.8, ge=0, le=1),
                       functional: bool = Field(False, description="не более одного объекта на (s, r)"),
                       quote: str = Field("", description="цитата из документа: span ищется автоматически"),
                       facts: Optional[List[dict]] = Field(
                           None, description="пакет фактов: [{s, r, o, span?|quote?, doc_id?, confidence?, functional?}]"),
                       ctx: Context = None) -> Dict[str, Any]:
        """Записать факт с обязательным источником (без источника факт не записывается).
        doc_id — существующий документ из triplex_ingest; span=[start,end] должен быть
        в границах его текста. Можно передать один факт (s, r, o, doc_id, span или quote)
        или пакет facts=[{s, r, o, doc_id, span?|quote?, confidence?, functional?}]."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if facts is not None:
            if not facts:
                return _err("facts пуст: передайте хотя бы один факт")
            results: List[Dict[str, Any]] = []
            for idx, item in enumerate(facts):
                if not isinstance(item, dict):
                    results.append({"index": idx, "status": "error", "message": "факт должен быть объектом"})
                    continue
                fs = str(item.get("s", "") or "").strip()
                fr = str(item.get("r", "") or "").strip()
                fo = str(item.get("o", "") or "").strip()
                fd = str(item.get("doc_id", "") or doc_id or "").strip()
                if not (fs and fr and fo and fd):
                    results.append({"index": idx, "status": "error",
                                    "message": "нужны s, r, o и doc_id"})
                    continue
                fspan = _resolve_span(mem, fd, item.get("span"),
                                      str(item.get("quote", "") or item.get("evidence", "") or ""))
                if fspan is None:
                    results.append({"index": idx, "status": "rejected", "reason": "span_not_found",
                                    "fact": {"s": fs, "r": fr, "o": fo},
                                    "message": "нужен сохранённый doc_id и span=[start,end] в его тексте "
                                               "или дословная quote"})
                    continue
                try:
                    fconf = max(0.0, min(1.0, float(item.get("confidence", confidence))))
                except (TypeError, ValueError):
                    fconf = confidence
                res = _assert_one(mem, uid, fs, fr, fo, fd, fspan, confidence=fconf,
                                  functional=bool(item.get("functional", functional)))
                res["index"] = idx
                res["span"] = fspan
                results.append(res)
            ok_count = sum(1 for r_ in results if r_.get("status") == "ok")
            failed = len(results) - ok_count
            return {"status": "ok" if not failed else ("partial" if ok_count else "error"),
                    "results": results, "ok": ok_count, "failed": failed}
        if not (s and r and o and doc_id):
            return _err("нужны s, r, o, doc_id и span (или quote, или facts=[...])")
        resolved = _resolve_span(mem, doc_id, span, quote)
        if resolved is None:
            return _err("нужен сохранённый doc_id и span=[start, end] в его тексте или дословная quote")
        res = _assert_one(mem, uid, s, r, o, doc_id, resolved,
                          confidence=confidence, functional=functional)
        if res.get("status") != "ok":
            return res
        return {"status": "ok", "fact_id": res["fact_id"], "fact": res["fact"],
                "text": res["text"], "relation": res.get("relation"),
                "relation_status": res.get("relation_status")}

    @mcp.tool()
    @audit("triplex_supersede", lambda k: f"{k.get('s')} {k.get('r')} {k.get('o')}")
    def triplex_supersede(old_fact_id: str = Field(""), s: str = Field(""), r: str = Field(""),
                          o: str = Field(""), valid_from: str = Field("", description="ISO 8601"),
                          doc_id: str = Field(""), span: Optional[List[int]] = Field(None),
                          confidence: float = Field(0.8, ge=0, le=1),
                          functional: bool = Field(False),
                          quote: str = Field("", description="цитата из документа вместо span"),
                          facts: Optional[List[dict]] = Field(
                              None, description="пакет: [{old_fact_id, s, r, o, valid_from, doc_id, span?|quote?, ...}]"),
                          ctx: Context = None) -> Dict[str, Any]:
        """Вытеснить действующий факт новым: старый закрывается на valid_from нового.

        Один факт задаётся полями old_fact_id/s/r/o/valid_from/doc_id + span или quote;
        пакет — facts=[{...}] с теми же полями.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if facts is not None:
            if not facts:
                return _err("facts пуст: передайте хотя бы один факт")
            results: List[Dict[str, Any]] = []
            for idx, item in enumerate(facts):
                if not isinstance(item, dict):
                    results.append({"index": idx, "status": "error", "message": "факт должен быть объектом"})
                    continue
                f_old = str(item.get("old_fact_id", "") or "").strip()
                fs = str(item.get("s", "") or "").strip()
                fr = str(item.get("r", "") or "").strip()
                fo = str(item.get("o", "") or "").strip()
                fvf = str(item.get("valid_from", "") or "").strip()
                fd = str(item.get("doc_id", "") or doc_id or "").strip()
                if not (f_old and fs and fr and fo and fvf and fd):
                    results.append({"index": idx, "status": "error",
                                    "message": "нужны old_fact_id, s, r, o, valid_from, doc_id"})
                    continue
                fspan = _resolve_span(mem, fd, item.get("span"),
                                      str(item.get("quote", "") or item.get("evidence", "") or ""))
                if fspan is None:
                    results.append({"index": idx, "status": "rejected", "reason": "span_not_found",
                                    "fact": {"s": fs, "r": fr, "o": fo},
                                    "message": "нужен сохранённый doc_id и span=[start,end] в его тексте "
                                               "или дословная quote"})
                    continue
                try:
                    fconf = max(0.0, min(1.0, float(item.get("confidence", confidence))))
                except (TypeError, ValueError):
                    fconf = confidence
                try:
                    out = mem.supersede(f_old, fs, fr, fo, valid_from=fvf,
                                        source={"doc_id": fd, "span": fspan, "agent": uid},
                                        confidence=fconf,
                                        functional=bool(item.get("functional", functional)))
                    if isinstance(out, dict):
                        out = dict(out)
                        out.setdefault("status", "ok")
                    results.append({"index": idx, "span": fspan, **(out if isinstance(out, dict) else {"result": out})})
                except (InvariantError, ValueError, KeyError) as exc:
                    results.append({"index": idx, "status": "error", "message": str(exc)})
            ok_count = sum(1 for r_ in results if r_.get("status") == "ok")
            failed = len(results) - ok_count
            return {"status": "ok" if not failed else ("partial" if ok_count else "error"),
                    "results": results, "ok": ok_count, "failed": failed}
        missing = [name for name, val in (("old_fact_id", old_fact_id), ("s", s), ("r", r),
                                          ("o", o), ("valid_from", valid_from), ("doc_id", doc_id))
                   if not val]
        if missing:
            return _err("нужны поля: " + ", ".join(missing))
        resolved = _resolve_span(mem, doc_id, span, quote)
        if resolved is None:
            return _err("нужен сохранённый doc_id и span=[start, end] в его тексте или дословная quote")
        try:
            out = mem.supersede(old_fact_id, s, r, o, valid_from=valid_from,
                                source={"doc_id": doc_id, "span": resolved, "agent": uid},
                                confidence=confidence, functional=functional)
            if isinstance(out, dict):
                out = dict(out)
                out.setdefault("status", "ok")
                out.setdefault("span", resolved)
            return out
        except (InvariantError, ValueError, KeyError) as exc:
            return _err(str(exc))

    @mcp.tool()
    @audit("triplex_facts", lambda k: "")
    def triplex_facts(limit: int = Field(50, ge=1, le=500),
                      memory: str = Field("personal", description="personal или global"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Действующие факты с провенансом и автором (поле agent)."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        facts = mem.list_facts(limit)
        return {"count": len(facts), "facts": facts}

    @mcp.tool()
    @audit("triplex_associations", lambda k: f"{len(k.get('fact_ids') or [])} fact(s)")
    def triplex_associations(
            fact_ids: List[str] = Field(..., min_length=1,
                                        description="fact_id из triplex_search/triplex_think"),
            limit: int = Field(8, ge=1, le=50),
            ctx: Context = None) -> Dict[str, Any]:
        """Соседние факты сущностей фокуса: контекст для голоса, а не доказательство."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        items = mem.associations(fact_ids, limit=limit)
        return {"count": len(items), "associations": items}

    @mcp.tool()
    @audit("triplex_link", lambda k: f"{k.get('alias')} -> {k.get('entity_id')}")
    def triplex_link(entity_id: str = Field(..., description="id сущности из triplex_graph"),
                     alias: str = Field(..., description="другое написание того же объекта"),
                     ctx: Context = None) -> Dict[str, Any]:
        """Привязать написание к существующей сущности (например «Nel» → «Нел»)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            return mem.merge_alias(entity_id, alias)
        except (KeyError, ValueError) as exc:
            return _err(str(exc))

    @mcp.tool()
    @audit("triplex_retract", lambda k: k.get("fact_id", "") or ",".join(k.get("fact_ids") or []))
    def triplex_retract(fact_id: str = Field("", description="id факта"),
                        fact_ids: Optional[List[str]] = Field(None, description="пакет id фактов"),
                        ctx: Context = None) -> Dict[str, Any]:
        """Отозвать факт (или пакет fact_ids). Запись остаётся в журнале для аудита."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if fact_ids is not None:
            ids = [str(x).strip() for x in fact_ids if str(x).strip()]
            if not ids:
                return _err("fact_ids пуст: передайте хотя бы один id")
            results: List[Dict[str, Any]] = []
            for fid in ids:
                if fid not in mem.journal.facts:
                    results.append({"fact_id": fid, "status": "error",
                                    "message": f"факт {fid!r} не найден"})
                    continue
                try:
                    results.append({"fact_id": fid, "status": "ok",
                                    "fact": fact_to_dict(mem.retract(fid))})
                except (InvariantError, ValueError, KeyError) as exc:
                    results.append({"fact_id": fid, "status": "error", "message": str(exc)})
            ok_count = sum(1 for r_ in results if r_.get("status") == "ok")
            failed = len(results) - ok_count
            return {"status": "ok" if not failed else ("partial" if ok_count else "error"),
                    "results": results, "ok": ok_count, "failed": failed}
        if not fact_id:
            return _err("нужен fact_id или fact_ids")
        if fact_id not in mem.journal.facts:
            return _err(f"факт {fact_id!r} не найден")
        return {"status": "ok", "fact": fact_to_dict(mem.retract(fact_id))}

    @mcp.tool()
    @audit("triplex_confirm", lambda k: f"{k.get('fact_id')} {k.get('yes')}")
    def triplex_confirm(fact_id: str = Field(...), yes: bool = Field(...),
                        ctx: Context = None) -> Dict[str, Any]:
        """Подтвердить факт (+0.15, не выше 0.95) или опровергнуть (×0.5)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if fact_id not in mem.journal.facts:
            return _err(f"факт {fact_id!r} не найден")
        return mem.confirm(fact_id, yes)

    @mcp.tool()
    @audit("triplex_define_relation", lambda k: k.get("canonical", ""))
    def triplex_define_relation(canonical: str = Field(...),
                                aliases: List[str] = Field(default_factory=list),
                                functional: bool = Field(False),
                                tau_days: Optional[float] = Field(None, gt=0,
                                                                  description="затухание, дней; null — не затухает"),
                                ctx: Context = None) -> Dict[str, Any]:
        """Описать отношение: синонимы, functional, τ затухания."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            return {"status": "ok", "relation": mem.define_relation(
                canonical, aliases=aliases, functional=functional, tau_days=tau_days)}
        except ValueError as exc:
            return _err(str(exc))

    @mcp.tool()
    def triplex_stats(ctx: Context = None) -> Dict[str, Any]:
        """Счётчики памяти текущего пользователя."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return {"total": len(mem.journal.facts), "memory": mem.stats()}

    @mcp.tool()
    def triplex_check(ctx: Context = None) -> Dict[str, Any]:
        """Проверка инвариантов журнала. Пустой список violations — журнал корректен."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        v = mem.journal.check_invariants()
        return {"ok": not v, "violations": v}

    @mcp.tool()
    def triplex_health(limit: int = Field(10, ge=1, le=50),
                       memory: str = Field("personal", description="personal или global"),
                       ctx: Context = None) -> Dict[str, Any]:
        """Диагностика качества памяти: дубли, отношения-предложения, низкая уверенность,
        хабы, эпизоды и навыки. Ничего не меняет — только показывает, что лечить."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        out = mem.health(limit=limit)
        try:
            store, _ledger = selfdev_for(uid)
            out["episodes"] = store.stats()
        except Exception as exc:  # noqa: BLE001
            out["episodes"] = {"status": "error", "message": str(exc)}
        try:
            all_skills = workspace.skill_list(include_inactive=True)
            by_state: Dict[str, int] = {}
            for s in all_skills:
                st = str(s.get("status") or "active")
                by_state[st] = by_state.get(st, 0) + 1
            out["skills"] = {"total": len(all_skills), "by_status": by_state}
        except Exception:  # noqa: BLE001
            out["skills"] = {}
        return out

    @mcp.tool()
    @audit("triplex_consolidate", lambda k: "")
    def triplex_consolidate(memory: str = Field("personal", description="personal или global"),
                            ctx: Context = None) -> Dict[str, Any]:
        """«Сон», сухой прогон: отбор фактов для закрепления в весах. Обучение не запускается —
        оно делается командой python -m pulsenet train-sleep (нужен GPU)."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        from ..triplex import sleep          # модуль «Сна» нужен только этому инструменту
        plan = sleep.plan_consolidation(mem)
        return {"status": plan["status"], "eligible": plan["eligible"], "rehearsal": plan["rehearsal"],
                "training": "не запущено (сухой прогон); обучение: python -m pulsenet train-sleep"}

    @mcp.tool()
    @audit("triplex_distill", lambda k: f"{len(k.get('fact_ids') or [])} facts; dry_run={k.get('dry_run', True)}")
    def triplex_distill(
            fact_ids: List[str] = Field(default_factory=list,
                                        description="fact_id из triplex_facts/triplex_search; пусто — предпросмотр первых limit фактов"),
            memory: str = Field("personal", description="источник: personal или global"),
            target: str = Field("global", description="пока только global"),
            dry_run: bool = Field(True, description="true — только предпросмотр, ничего не писать"),
            reason: str = Field("", description="зачем факт должен стать глобальным"),
            limit: int = Field(20, ge=1, le=100, description="сколько фактов показать в предпросмотре"),
            ctx: Context = None) -> Dict[str, Any]:
        """Дистилляция фактов в отдельную глобальную память.

        По умолчанию dry_run=true. При dry_run=false копируются только выбранные активные факты:
        s/r/o, confidence, valid_from/functional и исходный source сохраняются; исходный документ
        не публикуется. В глобальной памяти создаётся отдельный маленький документ-источник с
        провенансом original_doc_id/original_span/original_fact_id. Нужные fact_ids выбираются
        явно; автоматической публикации личной памяти нет.
        """
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        if target != "global":
            return _err("target должен быть global", code="invalid_target")
        active = mem.journal.query()
        by_id = {f.fact_id: f for f in active}
        selected_ids = [x.strip() for x in fact_ids if x and x.strip()]
        if selected_ids:
            unknown = [x for x in selected_ids if x not in by_id]
            if unknown:
                return _err("не найдены действующие факты: " + ", ".join(unknown[:10]),
                            code="fact_not_found")
            selected = [by_id[x] for x in selected_ids]
        else:
            if not dry_run:
                return _err("для записи укажите fact_ids явно", code="fact_ids_required")
            selected = active[:limit]
        candidates = []
        for f in selected:
            s = mem._ename(f.s)
            o = mem._ename(f.o)
            original_source = dict(f.source)
            original_span = list(original_source.get("span") or [])
            candidates.append({
                "fact_id": f.fact_id, "s": s, "r": f.r, "o": o,
                "confidence": f.confidence, "valid_from": f.valid_from, "valid_to": f.valid_to,
                "functional": f.functional, "original_agent": mem.agent_of(f),
                "original_doc_id": original_source.get("doc_id"), "original_span": original_span,
                "source": original_source,
            })
        if dry_run:
            return {"status": "ok", "dry_run": True, "target": "global", "count": len(candidates),
                    "facts": candidates, "note": "ничего не записано; для публикации повторите с dry_run=false и fact_ids"}

        target_mem = memories.global_memory()
        distillation_id = uuid.uuid4().hex
        applied: List[Dict[str, Any]] = []
        for f, candidate in zip(selected, candidates):
            triple_text = f"{candidate['s']} {f.r} {candidate['o']}"
            original_source = candidate["source"]
            original_memory = "global" if memory == "global" or memories.scope == "shared" else "personal"
            doc_text = triple_text
            doc_id = ""
            source: Dict[str, Any] = {}
            out: Dict[str, Any] = {}
            try:
                # Отдельный документ в глобальной памяти нужен для I1; сырой личный документ не копируем.
                with target_mem._lock:
                    ingest_out = target_mem.ingest(
                        doc_text, session_id="distillation:" + distillation_id, role="assistant",
                        agent=uid, extractor=_NO_EXTRACT)
                    doc_id = ingest_out["doc_id"]
                    source = {
                        "doc_id": doc_id, "span": [0, len(triple_text)], "agent": uid,
                        "original_memory": original_memory, "original_agent": candidate["original_agent"],
                        "original_fact_id": f.fact_id, "original_doc_id": candidate["original_doc_id"],
                        "original_span": candidate["original_span"], "original_source": original_source,
                        "original_valid_from": f.valid_from, "original_valid_to": f.valid_to,
                        "distilled_by": uid, "distillation_id": distillation_id,
                        "distillation_reason": reason,
                    }
                    out = target_mem.assert_triple(
                        candidate["s"], f.r, candidate["o"], source=source,
                        confidence=f.confidence, functional=f.functional, valid_from=f.valid_from)
                applied.append({"fact_id": f.fact_id, "global_fact_id": out.get("fact_id"),
                                "status": out.get("status", "ok"), "source_doc_id": doc_id,
                                "original_doc_id": candidate["original_doc_id"],
                                "original_span": candidate["original_span"]})
            except (ValueError, KeyError, TypeError) as exc:
                applied.append({"fact_id": f.fact_id, "status": "error", "message": str(exc),
                                "original_doc_id": candidate["original_doc_id"]})
        failed = [x for x in applied if x["status"] not in ("ok", "corroborated")]
        return {"status": "partial" if failed else "ok", "dry_run": False, "target": "global",
                "distillation_id": distillation_id, "count": len(applied), "applied": applied,
                "failed": failed, "note": "личная память не изменена; исходные документы не опубликованы"}

    # ---------- MCP-токены ----------

    def token_target(caller: str, user_id: str) -> tuple:
        target = (user_id or caller).strip() or caller
        if target != caller and not is_admin(caller):
            return None, _err("только администратор может управлять ключом другого пользователя",
                              code="admin_required")
        return target, None

    def token_store() -> Optional[TokenStore]:
        return tokens

    @mcp.tool()
    @audit("mcp_issue_token", lambda k: k.get("user_id", ""))
    def mcp_issue_token(user_id: str = Field("", description="для администратора: user_id получателя; пусто — себя"),
                        ctx: Context = None) -> Dict[str, Any]:
        """Создать отдельный MCP-ключ. Обычный пользователь создаёт только свой; администратор — за другого.

        Ключ возвращается один раз и не логируется. Права администратора не приходят из ключа:
        они остаются в MCP_ADMIN_USERS. Ключ другого пользователя получает только администратор.
        Первый ключ обычного пользователя можно выпустить через веб-настройки, CLI или администратора.
        """
        caller, err = _uid(ctx)
        if err:
            return _err(err)
        store = token_store()
        if store is None:
            return _err("хранилище MCP-токенов недоступно", code="tokens_unavailable")
        target, denied = token_target(caller, user_id)
        if denied:
            return denied
        try:
            token = store.issue(target)
        except ValueError as exc:
            return _err(str(exc), code="invalid_user_id")
        return {"status": "ok", "user_id": target, "token": token, "admin": is_admin(target),
                "created_by": caller, "warning": "сохраните ключ сейчас; повторно он не будет показан"}

    @mcp.tool()
    @audit("mcp_rotate_token", lambda k: k.get("user_id", ""))
    def mcp_rotate_token(user_id: str = Field("", description="для администратора: user_id; пусто — себя"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Отозвать все БД-ключи пользователя и выпустить новый. Ключ владельца из env не меняется."""
        caller, err = _uid(ctx)
        if err:
            return _err(err)
        store = token_store()
        if store is None:
            return _err("хранилище MCP-токенов недоступно", code="tokens_unavailable")
        target, denied = token_target(caller, user_id)
        if denied:
            return denied
        try:
            token = store.rotate(target)
        except ValueError as exc:
            return _err(str(exc), code="owner_token" if target == cfg.owner_id else "invalid_user_id")
        return {"status": "ok", "user_id": target, "token": token, "admin": is_admin(target),
                "warning": "старые БД-ключи пользователя отозваны; ключ владельца из env не меняется"}

    @mcp.tool()
    @audit("mcp_revoke_token", lambda k: f"{k.get('user_id', '')} {k.get('token_fingerprint', '')}")
    def mcp_revoke_token(user_id: str = Field("", description="для администратора: user_id; пусто — себя"),
                         token_fingerprint: str = Field("", description="fingerprint одного ключа; пусто — все БД-ключи пользователя"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Отозвать один или все БД-ключи пользователя. Ключ владельца из env остаётся действующим."""
        caller, err = _uid(ctx)
        if err:
            return _err(err)
        store = token_store()
        if store is None:
            return _err("хранилище MCP-токенов недоступно", code="tokens_unavailable")
        target, denied = token_target(caller, user_id)
        if denied:
            return denied
        fp = (token_fingerprint or "").strip().lower()
        revoked = store.revoke_token(target, fp) if fp else store.revoke_user(target)
        return {"status": "ok", "user_id": target, "revoked": revoked,
                "note": "ключ владельца из env PULSENET_MCP_TOKEN не отзывается через MCP"}

    @mcp.tool()
    def mcp_list_tokens(user_id: str = Field("", description="для администратора: чей список; пусто — свой"),
                        ctx: Context = None) -> Dict[str, Any]:
        """Список ключей без значений. Обычный пользователь видит только свои."""
        caller, err = _uid(ctx)
        if err:
            return _err(err)
        store = token_store()
        if store is None:
            return _err("хранилище MCP-токенов недоступно", code="tokens_unavailable")
        target, denied = token_target(caller, user_id)
        if denied:
            return denied
        rows = [r for r in store.list_tokens() if r["user_id"] == target]
        return {"user": caller, "user_id": target, "count": len(rows), "tokens": rows}

    # ---------- личность ----------

    @mcp.tool()
    @audit("identity_propose", lambda k: k.get("content", ""))
    def identity_propose(content: str = Field(..., description="Самоформулировка от первого лица, 30–600 символов"),
                         kind: str = Field(..., description=" | ".join(IDENTITY_KINDS)),
                         evidence_quote: str = Field(..., description="дословная цитата из вашего документа памяти"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Предложить звено личной идентичности. Попадает в цепочку, только после подтверждения
        в разные дни (identity_commit). Факты о мире сюда не пишутся — это память."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return identity.propose(uid, content, kind, evidence_quote, mem)

    @mcp.tool()
    @audit("identity_commit", lambda k: k.get("candidate_id", ""))
    def identity_commit(candidate_id: str = Field(...), ctx: Context = None) -> Dict[str, Any]:
        """Записать подтверждённого кандидата в личную цепочку (ворота проверяются повторно)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return identity.commit(uid, candidate_id, mem)

    @mcp.tool()
    def identity_chain(ctx: Context = None) -> Dict[str, Any]:
        """Личная цепочка идентичности и ожидающие кандидаты. Видна только вам."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return {"user": uid, **identity.chain(uid)}

    @mcp.tool()
    def core_get(ctx: Context = None) -> Dict[str, Any]:
        """Общее ядро — одинаковое для всех, только чтение."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return core.get()

    @mcp.tool()
    def core_propose(content: str = Field(..., description="Формулировка общего ядра, 30–400 символов"),
                     ctx: Context = None) -> Dict[str, Any]:
        """(администратор) Предложить изменение общего ядра. Вступит в силу после core_commit."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        if not is_admin(uid):
            return _err("только администратор меняет общее ядро")
        return core.propose(content, by=uid)

    @mcp.tool()
    def core_commit(candidate_id: str = Field(...), ctx: Context = None) -> Dict[str, Any]:
        """(администратор) Применить предложение общего ядра. Не чаще CORE_MIN_INTERVAL_HOURS."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        if not is_admin(uid):
            return _err("только администратор меняет общее ядро")
        return core.commit(candidate_id, by=uid)

    # ---------- интернет ----------

    @mcp.tool()
    @audit("web_search", lambda k: "; ".join((k.get("queries") or [k.get("query") or ""])))
    async def web_search(
            query: Optional[str] = Field(None, description="Один запрос"),
            queries: Optional[List[str]] = Field(None, description="До 4 запросов параллельно"),
            max_results: int = Field(5, ge=1, le=10),
            freshness: str = Field("", description="Свежесть: day | week | month | year (пусто — любая)"),
            language: str = Field("", description="Язык ответов; пусто — SEARCH_LANGUAGE (ru)"),
            site: Optional[List[str]] = Field(None, description="Только эти домены (site:)"),
            exclude_domains: Optional[List[str]] = Field(None, description="Исключить домены (-site:)"),
            safesearch: bool = Field(True, description="Фильтр взрослого контента"),
            snippet_chars: int = Field(300, ge=60, le=2000, description="Длина выдержки на результат"),
            ctx: Context = None) -> Dict[str, Any]:
        """Поиск в интернете. Возвращает источники и выдержки для ответа.

        Каждый запрос идёт по порядку бэкендов (SEARCH_BACKENDS_ORDER), ошибки видны в errors.
        freshness/site/exclude_domains/language передаются своим бэкендам; результаты
        сгруппированы по запросам в results, общий список — sources.
        """
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        qs = queries or ([query] if query else [])
        options = {
            "freshness": freshness, "language": language, "site": site or [],
            "exclude_domains": exclude_domains or [], "safesearch": safesearch,
            "snippet_chars": snippet_chars,
        }
        return await web.search(qs, max_results=max_results, options=options)

    @mcp.tool()
    @audit("web_read", lambda k: k.get("query", ""))
    async def web_read(
            query: str = Field(..., description="Поисковый запрос"),
            max_sources: int = Field(3, ge=1, le=5, description="Сколько верхних страниц прочитать"),
            max_chars: int = Field(4000, ge=500, le=20000, description="Текст с каждой страницы"),
            freshness: str = Field("", description="Свежесть: day | week | month | year"),
            language: str = Field("", description="Язык ответов; пусто — SEARCH_LANGUAGE (ru)"),
            site: Optional[List[str]] = Field(None, description="Только эти домены (site:)"),
            exclude_domains: Optional[List[str]] = Field(None, description="Исключить домены (-site:)"),
            safesearch: bool = Field(True),
            ctx: Context = None) -> Dict[str, Any]:
        """Поиск + чтение верхних страниц за один вызов: sources, pages с текстом и ошибками."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        options = {"freshness": freshness, "language": language, "site": site or [],
                   "exclude_domains": exclude_domains or [], "safesearch": safesearch}
        return await web.read_pages(query, max_sources=max_sources, max_chars=max_chars,
                                    options=options)

    @mcp.tool()
    @audit("web_fetch", lambda k: k.get("url", ""))
    async def web_fetch(
            url: str = Field(..., description="Публичный http/https URL"),
            max_chars: int = Field(8000, ge=200, le=200000, description="Сколько символов текста вернуть"),
            start: int = Field(0, ge=0, description="Смещение в символах для чтения продолжения"),
            format: str = Field("text", description="text | markdown | links"),
            include_links: bool = Field(False, description="Приложить список ссылок страницы"),
            ctx: Context = None) -> Dict[str, Any]:
        """Прочитать публичную страницу (только http/https, без приватных адресов).

        Для HTML возвращает основной текст (main/article), title и ссылки; markdown сохраняет
        заголовки и ссылки, links — только список ссылок. next_offset/truncated позволяют
        дочитать длинный документ; редиректы проверяются на SSRF на каждом хопе.
        """
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return await web.fetch(url, max_chars=max_chars, start=start, fmt=format,
                               include_links=include_links)

    # ---------- изображения ----------

    @mcp.tool()
    @audit("image_generate", lambda k: k.get("prompt", ""))
    async def image_generate(
            prompt: str = Field(..., description="Описание изображения"),
            steps: Optional[int] = Field(None, ge=1, le=60, description="Шаги диффузии; пусто — из .env"),
            width: Optional[int] = Field(None, ge=64, le=1536, description="Ширина, округляется до кратной 8"),
            height: Optional[int] = Field(None, ge=64, le=1536, description="Высота, округляется до кратной 8"),
            cfg_scale: Optional[float] = Field(None, ge=1, le=30, description="CFG; пусто — из .env"),
            seed: Optional[int] = Field(None, description="Зерно; -1 или пусто — случайное"),
            sampler: Optional[str] = Field(None, description="Сэмплер; пусто — из .env"),
            negative_prompt: Optional[str] = Field(None, description="Что исключить; пусто — из .env"),
            backends: Optional[List[str]] = Field(None, description="Порядок бэкендов; пусто — IMAGE_BACKENDS_ORDER"),
            return_image: bool = Field(True, description="Приложить картинку к ответу (до IMAGE_INLINE_MAX_BYTES)"),
            ctx: Context = None) -> Any:
        """Сгенерировать изображение по описанию. Бэкенды перебираются по порядку, первый успешный побеждает.

        Возвращает путь к файлу и URL раздачи /images/<user>/<file>; рядом с PNG лежит .json
        с prompt, seed и параметрами для повтора. При return_image=true картинка прикладывается
        к ответу как image content block (если файл не слишком большой).
        """
        uid, err = _uid(ctx)
        if err:
            return _err(err)

        async def progress(value, total, message):
            await ctx.report_progress(value, total, message)

        result = await images.generate(
            prompt, uid=uid, steps=steps, width=width, height=height, cfg_scale=cfg_scale,
            seed=seed, sampler=sampler, negative_prompt=negative_prompt,
            backends=backends, progress=progress if ctx is not None else None)
        raw = result.pop("image_data", None)
        if raw and return_image and MCPImage is not None:
            return [MCPImage(data=raw, format="png"), result]
        return result

    # ---------- код ----------

    def _code_gate(ctx):
        uid, err = _uid(ctx)
        if err:
            return None, _err(err)
        if uid not in cfg.code_users:
            return None, _err("доступ к коду не разрешён для этого пользователя")
        return uid, None

    @mcp.tool()
    @audit("code_glob", lambda k: str(k.get("pattern", ""))[:200])
    def code_glob(
            pattern: str = Field(..., description="glob относительно CODE_ROOTS; префикс именем корня "
                                                  "сужает поиск, например 'phase3/pulsenet/**/*.py'"),
            content: bool = Field(False, description="вернуть пронумерованное содержимое файлов"),
            start: int = Field(1, ge=1, description="первая строка при content=true"),
            end: Optional[int] = Field(None, ge=1, description="последняя строка; по умолчанию 300 строк"),
            symbol: str = Field("", description="имя функции/класса: прочитать только его определение"),
            outline: bool = Field(True, description="вернуть AST-схему файла (def/class/import)"),
            context: int = Field(2, ge=0, le=5, description="строки вокруг symbol"),
            limit: int = Field(20, ge=1, le=100),
            exclude: Optional[List[str]] = Field(None, description="glob-шаблоны исключений"),
            sort: str = Field("path", description="сортировка: path | mtime | size"),
            all_matches: bool = Field(False, description="для symbol вернуть все определения, не только первое"),
            outline_depth: int = Field(0, ge=0, le=10, description="глубина qualname в outline (0 — все)"),
            ctx: Context = None) -> Dict[str, Any]:
        """Найти файлы по glob и вернуть полные пути, outline и нужный фрагмент за один вызов.

        Возвращает base/abs_path для каждого файла, SHA-256 и метаданные аудита. Абсолютный
        путь из ответа можно сразу передать обратно в `pattern`. symbol читает определение
        вместе с декораторами, без угадывания номеров строк.
        """
        uid, e = _code_gate(ctx)
        return e or code.glob_read(uid, pattern, content=content, start=start, end=end,
                                   symbol=symbol, outline=outline, context=context, limit=limit,
                                   exclude=exclude, sort=sort, all_matches=all_matches,
                                   outline_depth=outline_depth)

    @mcp.tool()
    @audit("code_audit", lambda k: str(k.get("pattern", ""))[:200])
    def code_audit(
            pattern: str = Field(..., description="текст или регулярное выражение"),
            glob: str = Field("**/*", description="фильтр файлов, тот же glob-синтаксис"),
            regex: bool = Field(False, description="трактовать pattern как regex"),
            context: int = Field(1, ge=0, le=5, description="строки до и после совпадения"),
            symbols_only: bool = Field(False, description="искать только определения def/class/const/heading"),
            limit: int = Field(50, ge=1, le=200),
            files_limit: int = Field(200, ge=1, le=2000),
            hashes: bool = Field(True, description="SHA-256 файлов с совпадениями"),
            case_sensitive: bool = Field(False, description="учитывать регистр (по умолчанию без)"),
            whole_word: bool = Field(False, description="искать только целое слово"),
            fixed_string: bool = Field(False, description="regex=true, но pattern — дословная строка"),
            max_hits_per_file: int = Field(0, ge=0, description="лимит хитов на файл; 0 — без лимита"),
            count_only: bool = Field(False, description="вернуть только counts по файлам без hits"),
            sort: str = Field("path", description="path | relevance (сначала файлы с большим числом совпадений)"),
            ctx: Context = None) -> Dict[str, Any]:
        """Проверяемый поиск по коду: полные пути, строки, контекст, счётчики и хеши.

        symbols_only ищет по именам определений из AST/regex-разметки, а не по телу файла —
        быстро находит, где именно реализован инструмент. sort=relevance ставит плотные
        по совпадениям файлы первыми. Ограничения и количество просканированных файлов
        всегда видны в блоке audit.
        """
        uid, e = _code_gate(ctx)
        return e or code.audit(uid, pattern, glob=glob, regex=regex, context=context,
                               symbols_only=symbols_only, limit=limit, files_limit=files_limit,
                               hashes=hashes, case_sensitive=case_sensitive, whole_word=whole_word,
                               fixed_string=fixed_string, max_hits_per_file=max_hits_per_file,
                               count_only=count_only, sort=sort)

    @mcp.tool()
    @audit("code_tree", lambda k: str(k.get("path", ""))[:200])
    def code_tree(path: str = Field("", description="корень или каталог внутри CODE_ROOTS"),
                  depth: int = Field(2, ge=1, le=10, description="глубина обхода"),
                  limit: int = Field(200, ge=1, le=2000, description="максимум записей"),
                  ctx: Context = None) -> Dict[str, Any]:
        """Дерево каталогов внутри CODE_ROOTS: dir/file, размер, признак текстового файла.

        Секретные и служебные каталоги (data_unified, .git, .opencode, __pycache__) скрыты;
        глубина и лимит ограничены, усечение видно в audit.
        """
        uid, e = _code_gate(ctx)
        return e or code.tree(uid, path=path, depth=depth, limit=limit)

    @mcp.tool()
    @audit("code_references", lambda k: str(k.get("symbol", ""))[:200])
    def code_references(symbol: str = Field(..., description="имя символа (целое слово)"),
                        glob: str = Field("**/*", description="фильтр файлов"),
                        context: int = Field(1, ge=0, le=5, description="строки контекста"),
                        limit: int = Field(50, ge=1, le=200),
                        files_limit: int = Field(200, ge=1, le=2000),
                        ctx: Context = None) -> Dict[str, Any]:
        """Где символ определён, упоминается или вызывается (whole-word, с учётом регистра).

        В каждом хите есть is_definition; блоки definitions/usage_count отделяют объявление
        от использований по AST/regex-outline, не выдавая это за вывод о связях."""
        uid, e = _code_gate(ctx)
        return e or code.references(uid, symbol, glob=glob, context=context, limit=limit,
                                    files_limit=files_limit)

    @mcp.tool()
    @audit("code_git", lambda k: f"{k.get('action', 'log')} {k.get('path', '')}"[:200])
    def code_git(action: str = Field("log", description="log | diff | blame | status"),
                 path: str = Field("", description="файл или каталог внутри CODE_ROOTS"),
                 limit: int = Field(20, ge=1, le=200, description="коммитов/строк"),
                 ref: str = Field("", description="ветка/коммит для log или diff (без опций)"),
                 staged: bool = Field(False, description="diff staged-изменений"),
                 start: int = Field(1, ge=1, description="первая строка для blame"),
                 end: int = Field(0, ge=0, description="последняя строка для blame; 0 — по limit"),
                 ctx: Context = None) -> Dict[str, Any]:
        """Read-only git внутри CODE_ROOTS: log (коммиты), diff (изменения), blame (строки файла),
        status (ветка и изменённые файлы, porcelain-подобно).

        Команды только читают состояние и историю, без shell, и проверяют, что корень
        репозитория внутри CODE_ROOTS; ref не может начинаться с '-' (защита от инъекции опций).
        """
        uid, e = _code_gate(ctx)
        return e or code.git(uid, action=action, path=path, limit=limit, ref=ref,
                             staged=staged, start=start, end=end)

    @mcp.tool()
    @audit("triplex_graph")
    def triplex_graph(max_edges: int = Field(200, ge=1, le=1000,
                                             description="сколько самых свежих связей вернуть"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Карта «нейронов» памяти: сущности (узлы), действующие факты (связи), рост по дням.
        Нужна, чтобы понять, что уже накоплено, и для визуализации."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return mem.graph(max_edges=max_edges, scope="mcp:" + uid)

    @mcp.tool()
    @audit("triplex_thoughts", lambda k: f"limit={k.get('limit')} goal={k.get('goal', '')}")
    def triplex_thoughts(limit: int = Field(20, ge=1, le=200),
                         goal: str = Field("", description="Фильтр по цели или подцели"),
                         ctx: Context = None) -> Dict[str, Any]:
        """История мыслей текущего пользователя: цели, пути, исходы. Мысли живут после перезапуска."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        rows = mem.thoughts.recent(limit, goal=goal, scope="mcp:" + uid)
        return {"user": uid, "count": len(rows), "thoughts": rows}

    @mcp.tool()
    @audit("triplex_task_begin", lambda k: f"{k.get('query', '')} | {k.get('goal', '')}")
    def triplex_task_begin(query: str = Field(..., description="Формулировка задачи"),
                           goal: str = Field("", description="Активная цель агента"),
                           k: int = Field(8, ge=1, le=50),
                           as_of: Optional[str] = Field(None, description="ISO 8601, по умолчанию сейчас"),
                           include_archived: bool = Field(False),
                           remember_thought: bool = Field(True),
                           compact: bool = Field(
                               True, description="не дублировать полный recall (контекст, факты и чанки уже в ответе)"),
                           ctx: Context = None) -> Dict[str, Any]:
        """Начать автономную задачу: task_id/episode_id, thought_id, контекст, открытые вопросы, подходящие навыки.

        Обёртка над triplex_search/triplex_think + S-слой: создаёт эпизод и подсказывает активные навыки.
        Завершение — triplex_task_end с внешним signal. compact=true убирает повтор полного recall,
        чтобы не платить за один и тот же контекст трижды; compact=false возвращает старый payload."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        result = mem.recall(query, as_of=as_of, k_facts=k, include_archived=include_archived,
                            activate=True, goal=goal, scope="mcp:" + uid,
                            remember_thought=remember_thought, open_questions_limit=5, min_confidence=0.7)
        thought = result.get("thought") or {}
        store, _ledger = selfdev_for(uid)
        fact_ids = [str(x.get("fact_id") or "") for x in (result.get("facts") or []) if x.get("fact_id")][:20]
        # Похожие прошлые задачи — до записи текущего эпизода, чтобы не найти себя.
        similar_episodes = []
        try:
            similar_episodes = store.search(f"{query}\n{goal}", limit=3)
        except Exception:  # noqa: BLE001
            similar_episodes = []
        ep = Episode(
            uid=uid, chat_id="mcp", task_id="",
            task=((goal or query)[:500]),
            thought_id=str(thought.get("thought_id") or ""),
            fact_ids=fact_ids,
            policy={"mode": "mcp_task", "goal": (goal or "")[:300], "query": query[:300]},
            outcome="unknown", confidence=0.5,
        )
        episode_id = store.append(ep)
        # task_id = episode_id для простого замыкания контура
        task_id = episode_id
        # подскажем релевантные активные навыки
        skills_hint = []
        try:
            for s in workspace.skill_match(f"{query}\n{goal}", k=3, min_score=1.5):
                skills_hint.append({"name": s.get("name"), "description": s.get("description", "")[:200]})
        except Exception:
            skills_hint = []
        out = {
            "status": "ok",
            "task_id": task_id,
            "episode_id": episode_id,
            "query": query,
            "goal": goal,
            "thought_id": thought.get("thought_id"),
            "context": result.get("context"),
            "facts": result.get("facts", []),
            "chunks": result.get("chunks", []),
            "open_questions": thought.get("open_questions") or [],
            "conflicts": thought.get("conflicts") or [],
            "alternatives": thought.get("alternatives") or [],
            "skills_hint": skills_hint,
            "similar_episodes": similar_episodes,
        }
        if compact:
            out["recall_summary"] = {
                "status": result.get("status"), "as_of": result.get("as_of"),
                "facts": len(result.get("facts") or []), "chunks": len(result.get("chunks") or []),
                "compact": True,
            }
        else:
            out["recall"] = result
        return out

    @mcp.tool()
    @audit("triplex_task_end", lambda k: f"{k.get('task_id', '')} {k.get('outcome', '')} {k.get('signal', '')}")
    def triplex_task_end(outcome: str = Field(..., description="success | partial | failed"),
                         task_id: str = Field("", description="task_id/episode_id из triplex_task_begin; "
                                                             "пусто — закрыть единственную открытую задачу"),
                         thought_id: Optional[str] = Field(None, description="thought_id из triplex_task_begin"),
                         signal: str = Field("tool_result",
                                             description="user | test | eval | tool_result | document | model"),
                         verified: bool = Field(False, description="есть внешняя проверка; без неё факты/навыки не пишем"),
                         facts: Optional[List[dict]] = Field(
                             None, description="[{s,r,o,doc_id,span?|quote?,confidence?,functional?}] — только с источником"),
                         doc_id: str = Field("", description="doc_id по умолчанию для facts/supersede"),
                         verdicts: Optional[List[dict]] = Field(
                             None, description="[{fact_id,valence,reason}] из thought.path"),
                         overall_valence: Optional[float] = Field(None, ge=-1, le=1),
                         supersede: Optional[List[dict]] = Field(
                             None, description="[{old_fact_id,s,r,o,valid_from,doc_id,span?|quote?,confidence?,functional?}]"),
                         retract: Optional[List[str]] = Field(None, description="fact_id для отзыва"),
                         skills_used: Optional[List[str]] = Field(
                             None, description="имена навыков, реально использованных в задаче (для S-слоя)"),
                         note: str = Field("", description="короткая заметка об исходе"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Завершить задачу: feedback по мысли + проверяемые факты + supersede/retract + triplex_check.

        task_id можно не указывать, если открытая задача одна: она будет найдена в журнале эпизодов
        (открытые задачи также возвращают triplex_brief и pulsenet://state).
        Самообучение запрещено: feedback/facts/supersede/retract выполняются только при внешнем
        signal, а facts/supersede/retract требуют verified=true. signal=model не считается подтверждением.
        Факты всё равно требуют doc_id + span (или дословную quote) из triplex_ingest (инвариант I1);
        ничего не публикуется автоматически."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if outcome not in _TASK_OUTCOMES:
            return _err("outcome должен быть success|partial|failed", code="invalid_outcome", retryable=False)
        signal = (signal or "").strip()
        if not signal:
            return _err("нужен внешний signal", code="missing_signal", retryable=False)
        task_id = str(task_id or "").strip()
        if not task_id:
            try:
                open_store, _open_ledger = selfdev_for(uid)
                open_eps = open_store.open_tasks(limit=10)
            except Exception as exc:  # noqa: BLE001
                return _err(f"не удалось прочитать открытые задачи: {exc}",
                            code="open_tasks_error", retryable=True)
            if not open_eps:
                return _err("нет открытых задач: передайте task_id из triplex_task_begin",
                            code="no_open_task", retryable=False)
            if len(open_eps) > 1:
                return _err(f"открытых задач несколько ({len(open_eps)}): укажите task_id явно",
                            code="ambiguous_open_task", retryable=False, candidates=open_eps)
            task_id = open_eps[0]["episode_id"]
        feedback_allowed = signal in _EXTERNAL_SIGNALS
        writes_allowed = bool(verified) and feedback_allowed
        warnings: List[str] = []
        if not feedback_allowed:
            warnings.append("signal=model или неизвестный signal: пропущены feedback/facts/supersede/retract")
        elif not verified:
            warnings.append("verified=false: пропущены facts/supersede/retract; feedback по пути разрешён при внешнем signal")

        mem_outcome = {"success": "accepted", "failed": "rejected", "partial": "partial"}.get(outcome, outcome)
        feedback_result: Optional[Dict[str, Any]] = None
        asserted: List[Dict[str, Any]] = []
        superseded: List[Dict[str, Any]] = []
        retracted: List[str] = []
        scope = "mcp:" + uid

        with mem._lock:
            if verdicts and feedback_allowed:
                try:
                    feedback_result = mem.feedback(None, None, thought_id=thought_id, scope=scope,
                                                   verdicts=verdicts, overall_valence=overall_valence,
                                                   outcome=mem_outcome)
                    if feedback_result.get("status") == "rejected":
                        warnings.append(feedback_result.get("message", "feedback rejected"))
                except (ValueError, KeyError) as exc:
                    warnings.append(f"feedback error: {exc}")
                    feedback_result = _err(str(exc), code="feedback_error", retryable=False)

            if writes_allowed:
                for fact in facts or []:
                    try:
                        if not isinstance(fact, dict):
                            warnings.append("fact skipped: элемент должен быть объектом")
                            continue
                        s = str(fact.get("s", "")).strip()
                        r = str(fact.get("r", "")).strip()
                        o = str(fact.get("o", "")).strip()
                        fdoc = str(fact.get("doc_id", "") or doc_id or "").strip()
                        if not s or not r or not o or not fdoc:
                            warnings.append(f"fact skipped: need s/r/o/doc_id: {fact}")
                            continue
                        fquote = str(fact.get("quote", "") or fact.get("evidence", "") or "")
                        fspan = _resolve_span(mem, fdoc, fact.get("span"), fquote)
                        if fspan is None:
                            warnings.append(f"fact skipped: нужен span=[start,end] или дословная quote: {fact}")
                            continue
                        try:
                            fconf = max(0.0, min(1.0, float(fact.get("confidence", 0.8))))
                        except (TypeError, ValueError):
                            fconf = 0.8
                        out = mem.assert_triple(s, r, o, source={"doc_id": fdoc, "span": fspan, "agent": uid},
                                                confidence=fconf,
                                                functional=bool(fact.get("functional", False)))
                        asserted.append(out)
                        if out.get("status") != "ok":
                            warnings.append(out.get("message", f"fact not written: {out.get('status')}"))
                    except (InvariantError, ValueError, KeyError, TypeError) as exc:
                        warnings.append(f"fact error: {exc}")

                for item in supersede or []:
                    try:
                        if not isinstance(item, dict):
                            warnings.append("supersede skipped: элемент должен быть объектом")
                            continue
                        old_fact_id = str(item.get("old_fact_id", "")).strip()
                        s = str(item.get("s", "")).strip()
                        r = str(item.get("r", "")).strip()
                        o = str(item.get("o", "")).strip()
                        valid_from = str(item.get("valid_from", "")).strip()
                        sdoc = str(item.get("doc_id", "") or doc_id or "").strip()
                        if not old_fact_id or not s or not r or not o or not valid_from or not sdoc:
                            warnings.append(f"supersede skipped: missing fields: {item}")
                            continue
                        squote = str(item.get("quote", "") or item.get("evidence", "") or "")
                        sspan = _resolve_span(mem, sdoc, item.get("span"), squote)
                        if sspan is None:
                            warnings.append(f"supersede skipped: нужен span=[start,end] или дословная quote: {item}")
                            continue
                        try:
                            sconf = max(0.0, min(1.0, float(item.get("confidence", 0.8))))
                        except (TypeError, ValueError):
                            sconf = 0.8
                        out = mem.supersede(old_fact_id, s, r, o, valid_from=valid_from,
                                            source={"doc_id": sdoc, "span": sspan, "agent": uid},
                                            confidence=sconf,
                                            functional=bool(item.get("functional", False)))
                        superseded.append(out)
                    except (InvariantError, ValueError, KeyError, TypeError) as exc:
                        warnings.append(f"supersede error: {exc}")

                for fact_id in retract or []:
                    try:
                        fact_id = str(fact_id)
                        if fact_id not in mem.journal.facts:
                            warnings.append(f"retract skipped: fact {fact_id!r} not found")
                            continue
                        mem.retract(fact_id)
                        retracted.append(fact_id)
                    except (KeyError, ValueError) as exc:
                        warnings.append(f"retract error: {exc}")

            violations = mem.journal.check_invariants()

        # S-слой: замкнуть контур задача -> эпизод -> сигнал -> навыки/импульсы.
        selfdev: Dict[str, Any] = {}
        try:
            store, ledger = selfdev_for(uid)
            episode_id = str(task_id)
            source = _source_from_signal(signal)
            ep_outcome = _episode_outcome(outcome, signal)
            used = [str(x).strip() for x in (skills_used or []) if str(x).strip()]
            ep = store.get(episode_id) if episode_id else None
            merged_used = list(dict.fromkeys(((ep.skills_used if ep else []) + used)))[:20]
            valence = 1.0 if outcome == "success" else (-1.0 if outcome == "failed" else 0.3)
            if ep is not None:
                store.set_outcome(episode_id, ep_outcome, stop_reason=outcome,
                                  thought_id=thought_id or ep.thought_id or "",
                                  fact_ids=[str(x.get("fact_id")) for x in asserted if isinstance(x, dict) and x.get("fact_id")],
                                  skills_used=merged_used, note=note)
                sig = store.add_signal(episode_id, source, valence, note or outcome)
                selfdev["episode"] = {"episode_id": episode_id, "outcome": ep_outcome, "signal": sig}
            else:
                selfdev["episode"] = {"episode_id": episode_id, "status": "not_found"}

            skill_results = []
            if merged_used:
                if writes_allowed:
                    partial_flag = outcome == "partial"
                    for name in merged_used:
                        try:
                            if name in used:
                                # Явный список — реальные применения; чтение уже учтено skill_read.
                                ledger.record_use(name, applied=True, count_use=False)
                            res = ledger.signal(name, outcome != "failed", source,
                                                note or outcome, episode_id=episode_id,
                                                partial=partial_flag)
                            skill_results.append({"name": name, "signal": res})
                        except Exception as exc:  # noqa: BLE001
                            skill_results.append({"name": name, "status": "error", "message": str(exc)})
                else:
                    reason = ("signal не внешний" if not feedback_allowed
                              else "verified=false")
                    for name in merged_used:
                        skill_results.append({"name": name, "signal": {
                            "status": "skipped", "name": name, "reason": reason}})
            selfdev["skills"] = skill_results

            # Виток: внешние сигналы могут продвинуть кандидата; самосигнал модели не продвигает.
            if source not in ("model", "self"):
                try:
                    impulses = mem.thoughts.impulse_candidates(
                        5, scope="mcp:" + uid, min_count=2,
                        is_live=getattr(mem, "fact_is_live", None),
                        describe=getattr(mem, "fact_text", None))
                except Exception:
                    impulses = []
                selfdev["cycle"] = ledger.cycle(impulses)
            else:
                selfdev["cycle"] = {"skipped": "self_signal"}
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"selfdev: {exc}")
            selfdev = {"status": "error", "message": str(exc)}

        # Формируем базовый ответ
        result = {
            "status": "ok" if not violations else "error",
            "task_id": task_id,
            "episode_id": task_id,
            "thought_id": thought_id,
            "outcome": outcome,
            "signal": signal,
            "verified": bool(verified),
            "feedback": feedback_result,
            "asserted": asserted,
            "superseded": superseded,
            "retracted": retracted,
            "check": {"ok": not violations, "violations": violations},
            "selfdev": selfdev,
            "warnings": warnings,
        }
        
        return result

    @mcp.tool()
    @audit("triplex_impulses", lambda k: f"limit={k.get('limit')} min_count={k.get('min_count')}")
    def triplex_impulses(limit: int = Field(5, ge=1, le=20),
                         min_count: int = Field(1, ge=1, le=10),
                         ctx: Context = None) -> Dict[str, Any]:
        """Автономные мысли: дистиллят импульсов из журнала — кандидаты в заметку или скилл.

        Только кандидаты: сервер ничего не публикует сам. Проверь путь и источник;
        для проверенного факта — triplex_ingest + triplex_assert, для исхода задачи — triplex_task_end.
        Навык создаётся/обновляется через skill_write, заметки (note_write) в этом MCP не выставлены;
        кандидат продвигается только через ворота по внешним сигналам. Отклонённые мысли не попадают.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        rows = mem.thoughts.impulse_candidates(limit, scope="mcp:" + uid, min_count=min_count,
                                               is_live=mem.fact_is_live, describe=mem.fact_text)
        return {"user": uid, "count": len(rows), "candidates": rows,
                "note": "кандидаты не являются фактами; для факта нужны triplex_ingest + triplex_assert"}

    @mcp.tool()
    @audit("triplex_reflect", lambda k: f"thought_id={k.get('thought_id')}")
    def triplex_reflect(thought_id: str = Field(..., description="id из triplex_think"),
                        ctx: Context = None) -> Dict[str, Any]:
        """Разобрать конкретную мысль: все пути, альтернативы, открытые вопросы, обратную связь."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        row = mem.thoughts.get(thought_id)
        if row is None:
            return _err("мысль с таким thought_id не найдена в журнале")
        if row.get("scope") and row["scope"] != "mcp:" + uid:
            return _err("мысль принадлежит другому scope")
        return row

    @mcp.tool()
    @audit("skill_list", lambda k: k.get("state", ""))
    def skill_list(state: str = Field("", description="active|candidate|deprecated|'' (все)"),
                   limit: int = Field(50, ge=1, le=200),
                   ctx: Context = None) -> Dict[str, Any]:
        """Список навыков: файловые навыки workspace + реестр ворот (ledger) пользователя."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        _, ledger = selfdev_for(uid)
        rows = ledger.list(state=(state or None))
        try:
            ws_rows = workspace.skill_list(include_inactive=bool(state))
        except Exception:
            ws_rows = []
        return {"user": uid, "count": len(rows), "skills": rows[:limit],
                "workspace_count": len(ws_rows), "workspace_skills": ws_rows[:limit]}

    @mcp.tool()
    @audit("skill_read", lambda k: k.get("name", ""))
    def skill_read(name: str = Field(..., description="имя навыка (slug)"),
                   task_id: str = Field("", description="episode_id/task_id из triplex_task_begin — отметить чтение/применение"),
                   applied: bool = Field(True, description="true — навык реально применяется в задаче; "
                                                           "false — только прочитан, без будущего сигнала по эпизоду"),
                   ctx: Context = None) -> Dict[str, Any]:
        """Прочитать навык. Если передан task_id, отметит использование в реестре;
        applied=false не добавляет навык в применённые эпизода (только чтение)."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        store, ledger = selfdev_for(uid)
        try:
            skill = workspace.skill_read(name)
        except WorkspaceError as exc:
            return _err(str(exc))
        usage = None
        if task_id:
            usage = ledger.record_use(name, applied=bool(applied))
            if applied:
                ep = store.get(task_id)
                if ep is not None:
                    merged = list(dict.fromkeys((ep.skills_used or []) + [name]))[:20]
                    store.set_outcome(task_id, ep.outcome, thought_id=ep.thought_id,
                                      fact_ids=ep.fact_ids, skills_used=merged)
        return {"status": "ok", "skill": skill, "usage": usage, "applied": bool(applied)}

    @mcp.tool()
    @audit("skill_detail", lambda k: k.get("name", ""))
    def skill_detail(name: str = Field(..., description="имя навыка (slug)"),
                     ctx: Context = None) -> Dict[str, Any]:
        """Подробности навыка: запись реестра, счётчики, ворота, pending-версия, сигналы и файл workspace.

        Помогает понять, почему навык не продвигается и что нужно для следующего шага."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        _, ledger = selfdev_for(uid)
        rec = ledger.detail(name)
        if rec.get("status") == "unknown":
            return _err(f"навык {name!r} не найден в реестре")
        try:
            ws = workspace.skill_read(name)
            rec["workspace"] = {"status": ws.get("status"), "updated": ws.get("updated"),
                                "triggers": ws.get("triggers", ""),
                                "summary": ws.get("description", "")}
            rec["workspace_matches_ledger"] = (
                str(ws.get("body") or "").strip() == str(rec.get("body") or "").strip())
        except WorkspaceError as exc:
            rec["workspace_error"] = str(exc)
        rec["user"] = uid
        return rec

    @mcp.tool()
    @audit("skill_write", lambda k: k.get("name", ""))
    def skill_write(name: str = Field(..., description="slug навыка"),
                    description: str = Field(..., description="когда применять навык"),
                    body: str = Field(..., description="процедура в markdown (шаги/проверки)"),
                    ctx: Context = None) -> Dict[str, Any]:
        """Создать/обновить навык в workspace. Это запись процедуры, не подтверждение качества."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        store, ledger = selfdev_for(uid)
        before = ledger.detail(name)
        was_active = before.get("status") == "ok" and before.get("state") == "active"
        changed = (before.get("body", "") != str(body).strip()
                   or before.get("description", "") != str(description).strip())
        try:
            out = workspace.skill_write(name, description, body)
        except WorkspaceError as exc:
            return _err(str(exc))
        # Зарегистрируем/обновим запись в ledger как candidate (без автопродвижения).
        obs = ledger.observe({
            "name": name,
            "title": name,
            "trigger": description,
            "body": body,
            "kind": "skill_candidate",
            "source": "mcp",
        })
        # У существующей записи observe не меняет текст — подтянем новое тело из SKILL.md,
        # иначе продвижение вернуло бы старую версию процедуры.
        sync = ledger.refresh_from_workspace(name)
        out_resp = {"status": "ok", **out, "ledger": obs, "sync": sync}
        warnings = []
        if obs.get("status") == "skipped":
            warnings.append(f"файл навыка записан, но реестр его не принял ({obs.get('reason')}); "
                            f"навык не будет продвигаться через ворота")
        if was_active and changed:
            warnings.append("активный навык обновлён напрямую; для проверяемой версии "
                            "используйте skill_revise (pending до прохождения ворот)")
        if warnings:
            out_resp["warning"] = "; ".join(warnings)
            out_resp["warnings"] = warnings
        return out_resp

    @mcp.tool()
    @audit("skill_revise", lambda k: k.get("name", ""))
    def skill_revise(name: str = Field(..., description="имя навыка"),
                     body: str = Field(..., description="новая процедура в markdown"),
                     description: str = Field("", description="новое описание (пусто — оставить)"),
                     reason: str = Field("", description="что исправлено/зачем версия"),
                     ctx: Context = None) -> Dict[str, Any]:
        """Предложить новую версию навыка: активная версия работает, пока pending не пройдёт ворота."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        _, ledger = selfdev_for(uid)
        out = ledger.revise(name, body, description=description, reason=reason)
        if out.get("status") == "rejected":
            return _err(out.get("reason", "revision rejected"))
        return out

    @mcp.tool()
    @audit("skill_rollback", lambda k: f"{k.get('name', '')} v{k.get('version', -1)}")
    def skill_rollback(name: str = Field(..., description="имя навыка"),
                       version: int = Field(-1, description="-1 — предыдущая версия, -2 — перед ней; 0 — самая старая"),
                       ctx: Context = None) -> Dict[str, Any]:
        """Откатить файл навыка к сохранённой версии из .history и синхронизировать реестр."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        _, ledger = selfdev_for(uid)
        try:
            out = workspace.skill_rollback(name, version=version)
        except WorkspaceError as exc:
            return _err(str(exc))
        sync = ledger.refresh_from_workspace(name)
        return {"status": "ok", "rollback": out, "sync": sync}

    @mcp.tool()
    @audit("skill_signal", lambda k: f"{k.get('name','')} {k.get('ok')} {k.get('source','')}")
    def skill_signal(name: str = Field(..., description="имя навыка"),
                     ok: bool = Field(..., description="применение помогло?"),
                     source: str = Field("user", description="user|test|eval|tool_result|document|env|model"),
                     note: str = Field("", description="короткая причина/контекст"),
                     episode_id: str = Field("", description="episode_id/task_id для привязки сигнала и идемпотентности"),
                     partial: bool = Field(False, description="частичный успех: вес 0.5, не strong_success"),
                     ctx: Context = None) -> Dict[str, Any]:
        """Внешний сигнал по навыку. source=model/self не продвигает навык.

        При указанном episode_id повторный сигнал тому же навыку из того же источника
        по тому же эпизоду не увеличивает счётчики (status=duplicate_signal)."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        store, ledger = selfdev_for(uid)
        src = _source_from_signal(source)
        res = ledger.signal(name, ok, src, note, episode_id=episode_id, partial=partial)
        ep_res = None
        if episode_id and res.get("status") != "duplicate_signal":
            valence = 1.0 if ok else -1.0
            try:
                ep_res = store.add_signal(episode_id, src, valence, note or name)
            except Exception as exc:  # noqa: BLE001
                ep_res = {"status": "error", "message": str(exc)}
        return {"status": "ok", "skill": res, "episode_signal": ep_res}

    @mcp.tool()
    @audit("selfdev_episodes", lambda k: f"limit={k.get('limit')}")
    def selfdev_episodes(limit: int = Field(20, ge=1, le=200),
                         ctx: Context = None) -> Dict[str, Any]:
        """Журнал эпизодов и сводка S-слоя (калибровка, self-reinforcement, исходы)."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        store, ledger = selfdev_for(uid)
        return {
            "user": uid,
            "episodes": store.stats(),
            "skills": ledger.summary(),
            "recent": [e.as_dict() for e in store.recent(limit)],
        }

    @mcp.tool()
    @audit("selfdev_cycle", lambda k: f"min_count={k.get('min_count')}")
    def selfdev_cycle(min_count: int = Field(2, ge=1, le=10),
                      limit: int = Field(5, ge=1, le=20),
                      ctx: Context = None) -> Dict[str, Any]:
        """Явный виток S-слоя: импульсы -> кандидаты/продвижение/демотирование по воротам."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        _store, ledger = selfdev_for(uid)
        try:
            impulses = mem.thoughts.impulse_candidates(
                limit, scope="mcp:" + uid, min_count=min_count,
                is_live=getattr(mem, "fact_is_live", None),
                describe=getattr(mem, "fact_text", None))
        except Exception:
            impulses = []
        report = ledger.cycle(impulses)
        return {"status": "ok", "user": uid, "impulses": len(impulses), "cycle": report, "skills": ledger.summary()}

    @mcp.tool()
    def activity_recent(limit: int = Field(30, ge=1, le=200), ctx: Context = None) -> Dict[str, Any]:
        """Последние действия сервера для вас: поиски, сохранения, ошибки (новые сверху).
        Агенту — чтобы не повторять уже сделанную работу и видеть, что не удалось."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return {"user": uid, "items": activity.recent(uid, limit)}

    @mcp.tool()
    @audit("pulsenet_metrics", lambda k: f"window_hours={k.get('window_hours', 0)}")
    def pulsenet_metrics(
            window_hours: float = Field(0, ge=0, le=8760,
                                        description="окно в часах; 0 — вся история журнала"),
            limit: int = Field(5000, ge=1, le=20000, description="сколько последних записей читать"),
            ctx: Context = None) -> Dict[str, Any]:
        """Метрики сервера: скорость (латентность p50/p95/p99, ошибки, пропускная способность,
        в т.ч. speed.generation от pulsenet_record_generation), качество памяти/мыслей/эпизодов/
        навыков и честный операционный индекс 0–100.

        Индекс собирается только из измеримых компонент; отсутствующие данные перечислены
        в intelligence.missing и не заменяются нулями. Это не IQ модели и не оценка сознания.
        Аргументы и результаты инструментов в журнал не пишутся — только имя, успех,
        длительность и размер ответа (и числа замера генерации)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        store, ledger = selfdev_for(uid)
        report = collect_report(uid, metrics, memory=mem, episodes=store, ledger=ledger,
                                window_hours=window_hours, limit=limit)
        report["status"] = "ok"
        return report

    @mcp.tool()
    @audit("pulsenet_record_generation",
           lambda k: f"model={str(k.get('model') or '')[:40]} tokens={k.get('tokens_out', 0)}")
    def pulsenet_record_generation(
            model: str = Field("", max_length=80,
                               description="id модели, например deepseek-v4.1-flash"),
            elapsed_ms: float = Field(..., gt=0, le=3_600_000,
                                      description="полное время генерации, мс"),
            tokens_out: int = Field(0, ge=0, le=1_000_000,
                                    description="выходные токены: usage провайдера или оценка"),
            reasoning_tokens: int = Field(0, ge=0, le=1_000_000,
                                          description="reasoning-токены, если провайдер отдаёт отдельно"),
            ttft_ms: float = Field(0, ge=0, le=3_600_000,
                                   description="время до первого токена, мс; 0 — не измерено"),
            chars: int = Field(0, ge=0, le=10_000_000,
                               description="символов в ответе (необязательно)"),
            estimated: bool = Field(False,
                                    description="True, если tokens_out — оценка, а не usage провайдера"),
            source: str = Field("client", max_length=24,
                                description="кто прислал замер: client | app | proxy"),
            ok: bool = Field(True, description="False — генерация завершилась ошибкой"),
            ctx: Context = None) -> Dict[str, Any]:
        """Записать замер скорости одной генерации LLM: только числа и имя модели, без
        промпта и текста ответа. Вызывается клиентом/harness после ответа модели — сам
        MCP-сервер генерацию клиента не видит. Замер попадает в speed.generation отчёта
        pulsenet_metrics: latency, tokens_per_sec, decode_tokens_per_sec, ttft_ms."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        safe_model = (re.sub(r"[^A-Za-z0-9_.:/@+-]", "_", (model or "").strip())[:80]
                      or "generation")
        safe_source = re.sub(r"[^A-Za-z0-9_.:-]", "", source or "client")[:24] or "client"
        total_tokens = int(tokens_out) + int(reasoning_tokens)
        row = metrics.record(
            uid, safe_model, bool(ok), elapsed_ms, kind="generation",
            chars=int(chars), tokens=total_tokens, ttft_ms=float(ttft_ms),
            reasoning_tokens=int(reasoning_tokens), estimated=bool(estimated),
            source=safe_source)
        return {"status": "ok", "recorded": row,
                "generation": metrics.summary(uid, kind="generation")}

    @mcp.tool()
    def pulsenet_guide(
            topic: str = Field("", description="Раздел для краткого ответа: tools | web | code | memory | "
                                              "task | workflow | state | profile | metrics (пусто — полный справочник)"),
            ctx: Context = None) -> Dict[str, Any]:
        """Описание сервера для агентов: назначение, инструменты, когда их звать, текущее состояние.

        Без topic возвращает полный справочник и каталог доступных вам инструментов (с учётом
        профиля). С topic возвращает только нужный раздел — экономит контекст.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        # Каталог строится из реального реестра инструментов: ручной список
        # однажды уже разошёлся с сигнатурами code_*.
        def brief(tool) -> str:
            doc = (tool.description or "").strip().splitlines()
            text = doc[0] if doc else tool.name
            args = [a for a in (tool.parameters or {}).get("properties", {}) if a != "ctx"]
            suffix = "; args: " + ", ".join(args[:9]) if args else ""
            return text[:180] + suffix

        tools = {t.name: brief(t) for t in mcp._tool_manager.list_tools()}
        full = {
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "user": uid,
            "purpose": ("Личная память и интернет-поиск. Память хранит факты с источниками и фрагменты "
                        "документов; ответы без источника не записываются."),
            "workflow": [
                "Перед нетривиальной задачей: triplex_brief(task, goal) — ядро, идентичность, факты, "
                "конфликты, пробелы, навыки и похожие эпизоды за один вызов; для точечного поиска — triplex_search.",
                "Проверка опоры по первоисточнику: triplex_evidence(fact_id) — точная цитата, документ, роль и trust; "
                "triplex_read_document(doc_id, start, max_chars) — полный текст/продолжение. I1 подтверждает цитату, не истинность.",
                "Замкнутый контур (S-слой): triplex_task_begin(query, goal) → task_id/episode_id/thought_id/context/skills_hint; "
                "при необходимости skill_read(name, task_id) → выполнить задачу → "
                "triplex_task_end(task_id, outcome, signal, verified, verdicts, facts, supersede, retract, skills_used, note). "
                "task_end пишет эпизод/сигнал, применяет сигнал к навыкам (partial — половинным весом, "
                "повтор с тем же episode_id не дублируется) и запускает цикл ворот (импульсы -> promote/demote). "
                "Без внешнего signal и verified=true сигналы навыкам не начисляются; считается только"
                " явное применение (skill_read applied=false не добавляет в skills_used).",
                "Навыки: skill_detail(name) — счётчики/ворота/pending/сигналы; skill_revise(name, body) — "
                "предложить новую версию активного навыка через pending до прохождения ворот; "
                "skill_rollback(name, version) — откат файла из .history с синхронизацией реестра.",
                "Факты/supersede/retract только с внешним signal и verified=true; I1 doc_id+span обязателен.",
                "Фаза 4+: triplex_think(query, goal) — пустить импульс и получить мысль: path, paths, "
                "alternatives, open_questions и thought_id;",
                "если мысль подтвердилась/опровергнулась — triplex_feedback(fact_ids из thought.path, "
                "valence, thought_id из triplex_think) или verdicts=[{fact_id, valence, reason}] "
                "с outcome; чужие id не принимаются.",
                "История мыслей живёт после перезапуска: triplex_thoughts(limit, goal), "
                "triplex_reflect(thought_id) — разбор путей и обратной связи.",
                "Автономные мысли: triplex_impulses — дистиллят принятых импульсов в кандидаты; "
                "публикует агент, а не сервер; навык пишется через skill_write, note_write не выставлен.",
                "После решения: triplex_remember (текст + факты с quote за один вызов) или "
                "triplex_ingest (получить doc_id), затем triplex_assert с doc_id и span=[start,end] / quote.",
                "Устаревший факт: triplex_supersede(old_fact_id, ..., valid_from, doc_id, span) или triplex_retract.",
                "Свежие факты, документация, сравнения: web_search с freshness/site/language, затем web_fetch "
                "(format=markdown|text|links, max_chars, start) для полного текста; web_read — поиск + чтение топ-страниц.",
                "Картинка по описанию: image_generate (локальный EasyDiffusion, fallback на Pollinations).",
                "Что уже делалось и что сорвалось: activity_recent.",
                "Скорость и качество: pulsenet_metrics(window_hours) — латентность, ошибки, "
                "task_success, Brier, self_reinforcement_ratio, навыки, качество памяти и индекс.",
                "Скорость своей генерации: harness после ответа модели вызывает "
                "pulsenet_record_generation(model, elapsed_ms, tokens_out, reasoning_tokens, "
                "ttft_ms, estimated, source) — только числа, без промпта/ответа; "
                "замер виден в pulsenet_metrics.speed.generation.",
                "Что накоплено: triplex_graph (узлы и связи) или triplex_stats.",
                "Код: whoami → code_root_paths (имена и абсолютные пути корней).",
                "Код: code_audit(pattern, glob, symbols_only=true, case_sensitive, whole_word, "
                "count_only, sort=path|relevance) — найти definition и полный путь; результат "
                "содержит счётчики и SHA-256 для проверки.",
                "Код: code_glob('phase3/**/*.py', symbol='имя') — прочитать функцию/класс вместе "
                "с декораторами и outline файла; abs_path из ответа можно передать обратно.",
                "Код: code_tree — структура каталогов; code_references — определения и места "
                "использования символа; code_git(action=log|diff|blame|status) — read-only "
                "история и состояние внутри CODE_ROOTS.",
            ],
            "code_workflow": [
                "1. whoami: code_root_paths",
                "2. code_tree(path=root): понять структуру, если путь незнаком",
                "3. code_audit(..., symbols_only=true, sort=relevance / code_references): плотные файлы первыми; "
                "code_references отделяет definitions от usage_count",
                "4. code_glob(pattern=abs_path или 'root/**/*.py', symbol=..., content=true): нужный фрагмент; "
                "audit.extensions/bytes_total показывают состав выборки",
                "5. code_glob(..., outline=true, outline_depth=N): схема файла, если нужно понять соседние функции",
                "6. code_git(action=log|diff|blame|status, path=...): история, авторство строк и рабочее дерево",
            ],
            "tools": tools,
            "tools_count": len(tools),
            "tool_policy": {
                "read": sorted(set(tools) - _WRITE_MCP - _OPEN_WORLD_MCP),
                "write": sorted(set(tools) & _WRITE_MCP),
                "external": sorted(set(tools) & _OPEN_WORLD_MCP),
            },
            "agent_loop": [
                "1. Сформулируй цель и проверь, нужны ли вообще инструменты.",
                "2. Чтения (triplex_search, web_search, code_audit, code_glob, code_tree) можно звать параллельно; "
                "запись и внешние действия — по одному и только после проверки аргументов.",
                "3. После каждого результата решай: достаточно данных, нужен ещё один вызов "
                "или пора дать итог. Не повторяй тот же вызов без нового аргумента.",
                "4. Утверждай «сохранено/записано/создано» только если инструмент вернул status=ok.",
                "5. В итог бери fact_id/doc_id/URL из результата; не выдумывай источник.",
            ],
            "memory_scope": cfg.memory_scope,
            "memory_note": ("legacy shared: все пользователи пишут в одно хранилище; автор каждого факта — поле agent"
                            if cfg.memory_scope == "shared" else
                            "личная память изолирована по user_id; общая память читается memory=global, "
                            "запись в неё только через явный triplex_distill(dry_run=false)"),
            "tool_profile": _profile_for(uid),
            "profiles": sorted(TOOL_PROFILES),
            "resources": [{"uri": uri, "description": uri} for uri in MCP_RESOURCE_URIS],
            "prompts": list(MCP_PROMPT_NAMES),
            "topics": ["tools", "web", "code", "memory", "task", "workflow", "state", "profile",
                       "context", "metrics"],
            "state": mem.stats(),
            "recent_activity": activity.recent(uid, 5),
        }
        topic = (topic or "").strip().lower()
        if topic in ("", "all", "full"):
            return full
        base = {"server": SERVER_NAME, "version": SERVER_VERSION, "user": uid, "topic": topic,
                "tool_profile": _profile_for(uid)}

        def subset(names) -> Dict[str, str]:
            return {k: v for k, v in tools.items() if k in names}

        groups = {
            "web": {"web_search", "web_fetch", "web_read"},
            "code": {"code_glob", "code_audit", "code_tree", "code_references", "code_git", "whoami"},
            "memory": {"triplex_search", "triplex_brief", "triplex_evidence", "triplex_read_document",
                       "triplex_ingest", "triplex_remember",
                       "triplex_assert", "triplex_supersede", "triplex_retract", "triplex_confirm",
                       "triplex_link", "triplex_define_relation", "triplex_facts",
                       "triplex_associations", "triplex_distill", "triplex_consolidate",
                       "triplex_stats", "triplex_check", "triplex_health", "triplex_graph",
                       "triplex_query"},
            "task": {"triplex_task_begin", "triplex_task_end", "triplex_think", "triplex_feedback",
                     "triplex_thoughts", "triplex_reflect", "triplex_impulses",
                     "triplex_query", "skill_list", "skill_read", "skill_detail",
                     "skill_signal", "skill_write", "skill_revise", "skill_rollback",
                     "identity_chain", "identity_propose",
                     "identity_commit", "selfdev_episodes", "selfdev_cycle"},
        }
        if topic == "tools":
            return {**base, "tools": tools, "tools_count": len(tools),
                    "tool_policy": full["tool_policy"]}
        if topic == "profile":
            return {**base, "profiles": sorted(TOOL_PROFILES), "tools_count": len(tools),
                    "available_tools": sorted(tools)}
        if topic == "state":
            return {**base, "state": full["state"], "recent_activity": full["recent_activity"]}
        if topic == "metrics":
            store, ledger = selfdev_for(uid)
            report = collect_report(uid, metrics, memory=mem, episodes=store, ledger=ledger)
            report["status"] = "ok"
            return {**base, "metrics": report}
        if topic == "workflow":
            return {**base, "workflow": full["workflow"], "code_workflow": full["code_workflow"],
                    "agent_loop": full["agent_loop"]}
        if topic == "context":
            return {**base, "resources": full["resources"], "prompts": full["prompts"],
                    "brief": "triplex_brief(task, goal, budget_chars) — секции по приоритету, строки не режутся; "
                             "budget.sections/omitted показывают, что вошло.",
                    "evidence": "triplex_evidence(fact_id) + triplex_read_document(doc_id, start, max_chars); "
                                "trust.tier — провенанс, не истинность.",
                    "instructions": SERVER_INSTRUCTIONS}
        if topic in groups:
            out = {**base, "tools": subset(groups[topic]), "tools_count": len(subset(groups[topic]))}
            if topic == "web":
                out["notes"] = [
                    "web_search(query|queries, freshness=day|week|month|year, language, site, exclude_domains): sources + results по запросам.",
                    "web_fetch(url, max_chars, start, format=text|markdown|links, include_links): основной текст, title, ссылки, next_offset.",
                    "web_read(query, max_sources, max_chars): поиск и чтение верхних страниц одним вызовом.",
                ]
            elif topic == "code":
                out["code_workflow"] = full["code_workflow"]
                out["code_roots"] = {k: v for k, v in sorted(cfg.code_roots.items())}
            elif topic == "memory":
                out["memory_scope"] = cfg.memory_scope
                out["memory_note"] = full["memory_note"]
                out["state"] = full["state"]
            elif topic == "task":
                out["workflow"] = [w for w in full["workflow"] if any(
                    x in w for x in ("task_", "triplex_think", "triplex_feedback", "triplex_thoughts",
                                     "triplex_reflect", "triplex_impulses", "S-слой"))]
            return out
        return {"status": "error", "message": f"неизвестный раздел {topic!r}",
                "topics": full["topics"]}

    @mcp.tool()
    @audit("whoami")
    def whoami(ctx: Context = None) -> Dict[str, Any]:
        """Кто вы для сервера и какие возможности доступны."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return {"server": SERVER_NAME, "version": SERVER_VERSION, "user": uid,
                "admin": is_admin(uid), "memory_scope": cfg.memory_scope, "code_access": uid in cfg.code_users,
                "web_backends": web.backends_order(), "searxng_configured": bool(os.getenv("SEARXNG_URL")),
                "image_backends": images.cfg.backends,
                "code_roots": sorted(cfg.code_roots),
                "code_root_paths": {k: v for k, v in sorted(cfg.code_roots.items())},
                "tool_profile": _profile_for(uid),
                "profiles": sorted(TOOL_PROFILES),
                "tools_count": len(mcp._tool_manager.list_tools())}

    _offload_sync_tools()
    _apply_tool_annotations()
    _apply_tool_profiles()
    return mcp


def create_app(cfg: Settings) -> Starlette:
    os.makedirs(cfg.data_dir, exist_ok=True)
    tokens = TokenStore(
        os.path.join(cfg.data_dir, "tokens.sqlite"), cfg.owner_token, cfg.owner_id,
        secret=cfg.env.get("MCP_TOKEN_SECRET", ""),
        key_path=cfg.env.get("MCP_TOKEN_KEY_PATH")
        or os.path.join(cfg.data_dir, "mcp_token.key"))
    from ..memory_service import build_encoder, build_extractor

    def _log(where, exc):
        logging.getLogger("pulsenet.unified").warning("%s: %s", where, exc)

    encoder_factory = lambda: build_encoder(cfg.env, cfg.data_dir, _log)[0]     # noqa: E731
    extractor_factory = lambda: build_extractor(cfg.env)                       # noqa: E731
    memories = UserMemories(cfg.data_dir, encoder_factory=encoder_factory,
                            extractor_factory=extractor_factory, scope=cfg.memory_scope)
    identity = IdentityStore(cfg.data_dir, cfg.identity_min_days)
    core = SharedCore(os.path.join(cfg.data_dir, "core.json"), cfg.core_min_interval_hours)
    code = CodeAccess(cfg.code_roots, cfg.code_users)
    image_cfg = ImageConfig.from_env(cfg.env or None)
    from mcp.server.transport_security import TransportSecuritySettings as TSS
    sec = TSS(enable_dns_rebinding_protection=True, allowed_hosts=cfg.allowed_hosts,
              allowed_origins=cfg.allowed_origins)
    mcp = build_mcp(cfg, memories, identity, core, code, transport_security=sec,
                    image_cfg=image_cfg, tokens=tokens)
    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, tokens=tokens)
    app.state.tokens = tokens

    # Сгенерированные картинки: /images/<user>/<file>.png (auth middleware трогает только /mcp).
    from starlette.staticfiles import StaticFiles
    image_dir = os.path.abspath(image_cfg.output_dir)
    os.makedirs(image_dir, exist_ok=True)
    app.mount("/images", StaticFiles(directory=image_dir), name="generated-images")
    return app
