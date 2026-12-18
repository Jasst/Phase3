# -*- coding: utf-8 -*-
"""Единый MCP-сервер (Streamable HTTP, stateless, JSON-ответы).

Инструменты (все, кроме whoami, работают в контексте токена):
  память ТРИПЛЕКСИИ : triplex_ingest, triplex_search, triplex_brief, triplex_query, triplex_assert,
                      triplex_supersede, triplex_retract, triplex_confirm,
                      triplex_define_relation, triplex_stats, triplex_health, triplex_check
  фаза 4            : triplex_think (импульс/мысль), triplex_feedback (валентность), triplex_thoughts, triplex_reflect,
                      triplex_impulses (кандидаты), triplex_speak (голос графа)
  память (сервис)   : triplex_graph (карта нейронов), activity_recent (журнал действий)
  личность          : identity_propose, identity_commit, identity_chain
  общее ядро        : core_get; core_propose / core_commit — только администратор
  интернет          : web_search, web_fetch
  изображения       : image_generate (локальный EasyDiffusion с цепочкой бэкендов)
  код               : code_glob, code_audit — только CODE_ACCESS_USERS
  служебное         : whoami, pulsenet_guide (описание для агентов)
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context, FastMCP
try:
    from mcp.server.fastmcp.utilities.types import Image as MCPImage
except ImportError:  # pragma: no cover — совместимость со старыми версиями SDK
    MCPImage = None
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette

from ..triplex.journal import ConflictError, InvariantError, fact_to_dict
from ..triplex import voice as graph_voice
from ..memory_service import _extraction_extra_body, loaded_chat_model
from . import web
from .activity import ActivityLog
from .image import ImageConfig, ImageGenerator
from .auth import BearerAuthMiddleware, TokenStore
from .code import CodeAccess, parse_roots
from .store import IDENTITY_KINDS, IdentityStore, SharedCore, UserMemories
from ..workspace import Workspace, WorkspaceError
from ..selfdev import Episode, EpisodeStore, SkillLedger

SERVER_NAME = "pulsenet-unified"
SERVER_VERSION = "2.2.0"

# Явно «не извлекать факты»: отличается от None («использовать экстрактор по умолчанию»).
_NO_EXTRACT = lambda _text: {"entities": [], "facts": []}

# Для triplex_task_end: обучаем память только на внешнем сигнале, не на самооценке модели.
_EXTERNAL_SIGNALS = {"user", "test", "eval", "tool_result", "document"}
_TASK_OUTCOMES = {"success", "partial", "failed"}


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
    mcp = FastMCP(SERVER_NAME, stateless_http=True, json_response=True,
                  transport_security=transport_security)
    activity = ActivityLog(cfg.data_dir)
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
        "triplex_ingest", "triplex_assert", "triplex_supersede", "triplex_retract",
        "triplex_confirm", "triplex_link", "triplex_define_relation", "triplex_feedback",
        "triplex_task_begin", "triplex_task_end", "triplex_distill",
        "identity_propose", "identity_commit", "core_propose", "core_commit",
        "image_generate",
        "skill_write", "skill_signal", "selfdev_cycle",
    }
    _DESTRUCTIVE_MCP = {
        "triplex_retract", "triplex_supersede", "triplex_confirm",
        "triplex_distill", "identity_commit", "core_commit",
    }
    _OPEN_WORLD_MCP = {"web_search", "web_fetch", "image_generate"}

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
                       ctx: Context = None) -> Dict[str, Any]:
        """Сохранить документ в память и извлечь из него факты. Документ сохраняется даже при сбое
        извлечения. Возвращает doc_id: его нужно указать как source при triplex_assert.

        model — модель извлечения: чат передаёт свою текущую модель; пусто — уже загруженная
        в LM Studio. Экстракция не загружает и не переключает модель."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            # Пустой model теперь не «модель из .env»: build_extractor берёт загруженную
            # в LM Studio модель на момент вызова. TRIPLEX_EXTRACT=0 сохраняет старое
            # поведение: без явной модели — no_extractor, с явной — документ без фактов.
            extractor = None
            if (cfg.env.get("TRIPLEX_EXTRACT") or "1") != "0":
                from ..memory_service import build_extractor
                extractor = build_extractor(cfg.env, model=model)
            elif (model or "").strip():
                extractor = _NO_EXTRACT
            return mem.ingest(text, session_id=session_id, role=role, agent=uid,
                              recorded_at=(recorded_at or None), extractor=extractor)
        except ValueError as exc:
            return _err(str(exc))

    @mcp.tool()
    @audit("triplex_search", lambda k: k.get("query", ""))
    def triplex_search(query: str = Field(..., description="Что вспомнить"),
                       k: int = Field(8, ge=1, le=50),
                       as_of: Optional[str] = Field(None, description="ISO 8601, по умолчанию сейчас"),
                       include_archived: bool = Field(False),
                       goal: str = Field("", description="Активная цель: задаёт направление импульса"),
                       activate: bool = Field(True, description="Пускать активационный поток по графу"),
                       remember_thought: bool = Field(
                           True, description="Сохранять мысль для графа и обратной связи"),
                       open_questions_limit: int = Field(
                           5, ge=0, le=10, description="Сколько открытых вопросов показать"),
                       min_confidence: float = Field(
                           0.7, ge=0.0, le=1.0,
                           description="Минимальная уверенность факта для открытого вопроса"),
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
        return mem.recall(query, as_of=as_of, k_facts=k, include_archived=include_archived,
                          activate=activate, goal=goal, scope=scope or ("mcp:" + uid),
                          remember_thought=remember_thought and memory != "global",
                          open_questions_limit=open_questions_limit,
                          min_confidence=min_confidence,
                          min_fact_confidence=min_fact_confidence,
                          suppress_near_duplicates=suppress_near_duplicates,
                          k_chunks=k_chunks if k_chunks is not None else 4,
                          coarse=coarse if coarse is not None else 24,
                          depth=depth if depth is not None else 2,
                          budget_facts_chars=budget_facts_chars if budget_facts_chars is not None else 3200,
                          budget_chunks_chars=budget_chunks_chars if budget_chunks_chars is not None else 1600)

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
        факты без шума и парафраз, конфликты, пробелы, похожие прошлые задачи,
        подходящие навыки и детерминированные следующие шаги. Возвращает готовый
        текст `brief` и только id/метаданные — без дублирования текста фактов.
        """
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        facts_budget = max(400, int(budget_chars * 0.6))
        chunks_budget = max(200, int(budget_chars * 0.25))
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
        try:
            store, _ledger = selfdev_for(uid)
            similar_episodes = [
                {key: ep.get(key) for key in ("episode_id", "task", "outcome", "credit", "ts")}
                for ep in store.search(f"{task}\n{goal}", limit=3)
            ]
        except Exception:  # noqa: BLE001
            similar_episodes = []
        skills = []
        try:
            for s in workspace.skill_match(f"{task}\n{goal}", k=3, min_score=1.5):
                skills.append({"name": s.get("name"),
                               "description": (s.get("description") or "")[:160]})
        except Exception:  # noqa: BLE001
            skills = []
        sections = []
        if res.get("context"):
            sections.append(str(res["context"]))
        if conflicts:
            sections.append("КОНФЛИКТЫ:\n" + "\n".join(
                f"- {c.get('message') or c}" if isinstance(c, dict) else f"- {c}"
                for c in conflicts[:5]))
        if questions:
            sections.append("ЧЕГО НЕ ХВАТАЕТ:\n" + "\n".join(f"- {q}" for q in questions[:5]))
        if similar_episodes:
            sections.append("ПОХОЖИЕ ПРОШЛЫЕ ЗАДАЧИ:\n" + "\n".join(
                f"- [{ep.get('episode_id')}] {str(ep.get('task'))[:120]} → {ep.get('outcome')} "
                f"(credit {ep.get('credit')}, {str(ep.get('ts'))[:10]})"
                for ep in similar_episodes))
        if skills:
            sections.append("НАВЫКИ:\n" + "\n".join(
                f"- {s['name']}: {s['description']}" for s in skills))
        next_steps = []
        if conflicts:
            next_steps.append("разрешить конфликт: проверить источники и подтвердить/заменить факт")
        if questions:
            next_steps.append("закрыть пробелы: получить недостающие данные по открытым вопросам")
        if any(ep.get("outcome") in ("rejected", "error", "failed") for ep in similar_episodes):
            next_steps.append("учесть прошлую неудачу из похожих эпизодов, не повторять тот же путь")
        if not fact_ids and not (res.get("chunks") or []):
            next_steps.append("опоры в памяти нет: добыть источник (triplex_ingest, web_search, code_audit)")
        brief = "\n\n".join(sections)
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
            "skills": skills,
            "next_steps": next_steps,
            "budget": {"chars": budget_chars, "used": len(brief)},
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
    def triplex_query(s: Optional[str] = Field(None), r: Optional[str] = Field(None),
                      o: Optional[str] = Field(None), as_of: Optional[str] = Field(None),
                      memory: str = Field("personal", description="personal или global"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Действующие факты по любой комбинации субъекта, отношения и объекта."""
        uid, mem, e = mem_of(ctx, memory)
        if e:
            return e
        facts = mem.journal.query(s=s, r=r, o=o, as_of=as_of)
        return {"count": len(facts), "facts": [fact_to_dict(f) for f in facts]}

    @mcp.tool()
    @audit("triplex_assert", lambda k: f"{k.get('s')} {k.get('r')} {k.get('o')}")
    def triplex_assert(s: str = Field(...), r: str = Field(...), o: str = Field(...),
                       doc_id: str = Field(..., description="doc_id из triplex_ingest"),
                       span: List[int] = Field(..., min_length=2, max_length=2,
                                               description="[start, end] символов в документе"),
                       confidence: float = Field(0.8, ge=0, le=1),
                       functional: bool = Field(False, description="не более одного объекта на (s, r)"),
                       ctx: Context = None) -> Dict[str, Any]:
        """Записать факт с обязательным источником (без источника факт не записывается)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            # тот же путь, что у ingest: сущности, отношения, конфликты, индекс поиска, дедупликация
            with mem._lock:
                out = mem.assert_triple(s, r, o, source={"doc_id": doc_id, "span": span, "agent": uid},
                                        confidence=confidence, functional=functional)
        except (InvariantError, ValueError, KeyError) as exc:
            return _err(str(exc))
        if out["status"] != "ok":
            return out
        return {"status": "ok", "fact": fact_to_dict(mem.journal.facts[out["fact_id"]]),
                "text": out["text"], "relation": out["relation"], "relation_status": out["relation_status"]}

    @mcp.tool()
    @audit("triplex_supersede", lambda k: f"{k.get('s')} {k.get('r')} {k.get('o')}")
    def triplex_supersede(old_fact_id: str = Field(...), s: str = Field(...), r: str = Field(...),
                          o: str = Field(...), valid_from: str = Field(..., description="ISO 8601"),
                          doc_id: str = Field(...), span: List[int] = Field(..., min_length=2, max_length=2),
                          confidence: float = Field(0.8, ge=0, le=1),
                          functional: bool = Field(False), ctx: Context = None) -> Dict[str, Any]:
        """Вытеснить действующий факт новым: старый закрывается на valid_from нового."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        try:
            return mem.supersede(old_fact_id, s, r, o, valid_from=valid_from,
                                 source={"doc_id": doc_id, "span": span, "agent": uid},
                                 confidence=confidence, functional=functional)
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
    @audit("triplex_retract", lambda k: k.get("fact_id", ""))
    def triplex_retract(fact_id: str = Field(...), ctx: Context = None) -> Dict[str, Any]:
        """Отозвать факт. Запись остаётся в журнале для аудита."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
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
    async def web_search(query: Optional[str] = Field(None, description="Один запрос"),
                         queries: Optional[List[str]] = Field(None, description="До 4 запросов параллельно"),
                         max_results: int = Field(5, ge=1, le=10),
                         ctx: Context = None) -> Dict[str, Any]:
        """Поиск в интернете. Возвращает источники и выдержки для ответа."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        qs = queries or ([query] if query else [])
        return await web.search(qs, max_results=max_results)

    @mcp.tool()
    @audit("web_fetch", lambda k: k.get("url", ""))
    async def web_fetch(url: str = Field(...), ctx: Context = None) -> Dict[str, Any]:
        """Прочитать публичную страницу (только http/https, без приватных адресов)."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        return await web.fetch(url)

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
    def code_glob(
            pattern: str = Field(..., description="glob относительно CODE_ROOTS; префикс именем корня "
                                                  "сужает поиск, например 'phase3/pulsenet/**/*.py'"),
            content: bool = Field(False, description="вернуть пронумерованное содержимое файлов"),
            start: int = Field(1, ge=1, description="первая строка при content=true"),
            end: Optional[int] = Field(None, ge=1, description="последняя строка; по умолчанию 300 строк"),
            symbol: str = Field("", description="имя функции/класса: прочитать только его определение"),
            outline: bool = Field(True, description="вернуть AST-схему файла (def/class/import)"),
            context: int = Field(2, ge=0, le=5, description="строки вокруг symbol"),
            limit: int = Field(20, ge=1, le=100), ctx: Context = None) -> Dict[str, Any]:
        """Найти файлы по glob и вернуть полные пути, outline и нужный фрагмент за один вызов.

        Возвращает base/abs_path для каждого файла, SHA-256 и метаданные аудита. Абсолютный
        путь из ответа можно сразу передать обратно в `pattern`. symbol читает определение
        вместе с декораторами, без угадывания номеров строк.
        """
        uid, e = _code_gate(ctx)
        return e or code.glob_read(uid, pattern, content=content, start=start, end=end,
                                   symbol=symbol, outline=outline, context=context, limit=limit)

    @mcp.tool()
    def code_audit(
            pattern: str = Field(..., description="текст или регулярное выражение"),
            glob: str = Field("**/*", description="фильтр файлов, тот же glob-синтаксис"),
            regex: bool = Field(False, description="трактовать pattern как regex"),
            context: int = Field(1, ge=0, le=5, description="строки до и после совпадения"),
            symbols_only: bool = Field(False, description="искать только определения def/class/const/heading"),
            limit: int = Field(50, ge=1, le=200),
            files_limit: int = Field(200, ge=1, le=2000),
            hashes: bool = Field(True, description="SHA-256 файлов с совпадениями"),
            ctx: Context = None) -> Dict[str, Any]:
        """Проверяемый поиск по коду: полные пути, строки, контекст, счётчики и хеши.

        symbols_only ищет по именам определений из AST/regex-разметки, а не по телу файла —
        быстро находит, где именно реализован инструмент. Ограничения и количество
        просканированных файлов всегда видны в блоке audit.
        """
        uid, e = _code_gate(ctx)
        return e or code.audit(uid, pattern, glob=glob, regex=regex, context=context,
                               symbols_only=symbols_only, limit=limit, files_limit=files_limit,
                               hashes=hashes)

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
                           ctx: Context = None) -> Dict[str, Any]:
        """Начать автономную задачу: task_id/episode_id, thought_id, контекст, открытые вопросы, подходящие навыки.

        Обёртка над triplex_search/triplex_think + S-слой: создаёт эпизод и подсказывает активные навыки.
        Завершение — triplex_task_end с внешним signal."""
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
        return {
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
            "recall": result,
        }

    @mcp.tool()
    @audit("triplex_task_end", lambda k: f"{k.get('task_id', '')} {k.get('outcome', '')} {k.get('signal', '')}")
    def triplex_task_end(task_id: str = Field(..., description="task_id/episode_id из triplex_task_begin"),
                         thought_id: Optional[str] = Field(None, description="thought_id из triplex_task_begin"),
                         outcome: str = Field(..., description="success | partial | failed"),
                         signal: str = Field("tool_result",
                                             description="user | test | eval | tool_result | document | model"),
                         verified: bool = Field(False, description="есть внешняя проверка; без неё факты/навыки не пишем"),
                         facts: Optional[List[dict]] = Field(
                             None, description="[{s,r,o,doc_id,span,confidence?,functional?}] — только с источником"),
                         verdicts: Optional[List[dict]] = Field(
                             None, description="[{fact_id,valence,reason}] из thought.path"),
                         overall_valence: Optional[float] = Field(None, ge=-1, le=1),
                         supersede: Optional[List[dict]] = Field(
                             None, description="[{old_fact_id,s,r,o,valid_from,doc_id,span,confidence?,functional?}]"),
                         retract: Optional[List[str]] = Field(None, description="fact_id для отзыва"),
                         skills_used: Optional[List[str]] = Field(
                             None, description="имена навыков, реально использованных в задаче (для S-слоя)"),
                         note: str = Field("", description="короткая заметка об исходе"),
                         ctx: Context = None) -> Dict[str, Any]:
        """Завершить задачу: feedback по мысли + проверяемые факты + supersede/retract + triplex_check.

        Самообучение запрещено: feedback/facts/supersede/retract выполняются только при внешнем
        signal, а facts/supersede/retract требуют verified=true. signal=model не считается подтверждением.
        Факты всё равно требуют doc_id + span из triplex_ingest (инвариант I1); ничего не публикуется автоматически."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        if outcome not in _TASK_OUTCOMES:
            return _err("outcome должен быть success|partial|failed", code="invalid_outcome", retryable=False)
        signal = (signal or "").strip()
        if not signal:
            return _err("нужен внешний signal", code="missing_signal", retryable=False)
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
                        s = str(fact.get("s", "")).strip()
                        r = str(fact.get("r", "")).strip()
                        o = str(fact.get("o", "")).strip()
                        doc_id = str(fact.get("doc_id", "")).strip()
                        span = fact.get("span")
                        if not s or not r or not o or not doc_id:
                            warnings.append(f"fact skipped: need s/r/o/doc_id: {fact}")
                            continue
                        if (not isinstance(span, list) or len(span) != 2
                                or not all(isinstance(x, int) for x in span)):
                            warnings.append(f"fact skipped: span must be [start,end] ints: {fact}")
                            continue
                        out = mem.assert_triple(s, r, o, source={"doc_id": doc_id, "span": span, "agent": uid},
                                                confidence=float(fact.get("confidence", 0.8)),
                                                functional=bool(fact.get("functional", False)))
                        asserted.append(out)
                        if out.get("status") != "ok":
                            warnings.append(out.get("message", f"fact not written: {out.get('status')}"))
                    except (InvariantError, ValueError, KeyError, TypeError) as exc:
                        warnings.append(f"fact error: {exc}")

                for item in supersede or []:
                    try:
                        old_fact_id = str(item.get("old_fact_id", "")).strip()
                        s = str(item.get("s", "")).strip()
                        r = str(item.get("r", "")).strip()
                        o = str(item.get("o", "")).strip()
                        valid_from = str(item.get("valid_from", "")).strip()
                        doc_id = str(item.get("doc_id", "")).strip()
                        span = item.get("span")
                        if not old_fact_id or not s or not r or not o or not valid_from or not doc_id:
                            warnings.append(f"supersede skipped: missing fields: {item}")
                            continue
                        if (not isinstance(span, list) or len(span) != 2
                                or not all(isinstance(x, int) for x in span)):
                            warnings.append(f"supersede skipped: span must be [start,end] ints: {item}")
                            continue
                        out = mem.supersede(old_fact_id, s, r, o, valid_from=valid_from,
                                            source={"doc_id": doc_id, "span": span, "agent": uid},
                                            confidence=float(item.get("confidence", 0.8)),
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
                for name in merged_used:
                    try:
                        ledger.record_use(name)
                        skill_results.append({"name": name, "signal": ledger.signal(name, outcome != "failed", source, note or outcome)})
                    except Exception as exc:  # noqa: BLE001
                        skill_results.append({"name": name, "status": "error", "message": str(exc)})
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

        return {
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

    @mcp.tool()
    @audit("triplex_impulses", lambda k: f"limit={k.get('limit')} min_count={k.get('min_count')}")
    def triplex_impulses(limit: int = Field(5, ge=1, le=20),
                         min_count: int = Field(1, ge=1, le=10),
                         ctx: Context = None) -> Dict[str, Any]:
        """Автономные мысли: дистиллят импульсов из журнала — кандидаты в заметку или скилл.

        Только кандидаты: сервер ничего не публикует сам. Проверь путь и источник;
        для проверенного факта — triplex_ingest + triplex_assert, для исхода задачи — triplex_task_end.
        note_write(kind=self)/skill_write в этом MCP-сервере не выставлены; запись навыков/заметок —
        в чат-агенте или отдельном workspace. Отклонённые мысли не попадают.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        rows = mem.thoughts.impulse_candidates(limit, scope="mcp:" + uid, min_count=min_count,
                                               is_live=mem.fact_is_live, describe=mem.fact_text)
        return {"user": uid, "count": len(rows), "candidates": rows,
                "note": "кандидаты не являются фактами; для факта нужны triplex_ingest + triplex_assert"}

    @mcp.tool()
    @audit("triplex_speak", lambda k: f"{k.get('query', '')} | {k.get('goal', '')}")
    def triplex_speak(query: str = Field(..., description="Вопрос или тема для голоса графа"),
                      goal: str = Field("", description="Цель: направление мысли"),
                      model: str = Field("", description="Модель вербализации; пусто — уже загруженная"),
                      limit: int = Field(5, ge=1, le=20),
                      include_impulses: bool = Field(True),
                      min_confirmed: int = Field(0, ge=0, le=10,
                                                 description="Минимум импульсов с ≥2 подтверждениями; 0 — гейт не требует"),
                      ctx: Context = None) -> Dict[str, Any]:
        """Голос графа: мысль + импульсы → текст со ссылками на fact_id.

        Каждая цитата проверяется по пакету доказательств; при нехватке данных
        или сбое LLM возвращается status=insufficient/template. Ничего не
        публикует: показывать и озвучивать результат решает вызывающий агент.
        """
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        text = (query or "").strip()
        if not text:
            return _err("пустой запрос")
        try:
            thought = mem.think(text, goal=(goal or "").strip(), k=8, steps=3, scope="mcp:" + uid)
        except Exception as exc:                      # noqa: BLE001
            return _err(f"не удалось пустить мысль: {str(exc)[:160]}")
        impulses: List[dict] = []
        if include_impulses:
            try:
                impulses = list(mem.thoughts.impulse_candidates(
                    limit, scope="mcp:" + uid, min_count=1,
                    is_live=mem.fact_is_live, describe=mem.fact_text) or [])
            except Exception as exc:                  # noqa: BLE001 — импульсы необязательны
                logging.getLogger("pulsenet.unified").warning("импульсы для голоса: %s", exc)
        llm_call = None
        url = (cfg.env.get("TRIPLEX_LLM_URL") or "").strip()
        chosen = ((model or "").strip() or loaded_chat_model(cfg.env)
                  or (cfg.env.get("TRIPLEX_LLM_MODEL") or "").strip())
        if url and chosen and (cfg.env.get("TRIPLEX_VOICE_LLM") or "1") != "0":
            try:
                from ..triplex import openai_chat_caller
                llm_call = openai_chat_caller(url, chosen, max_tokens=700,
                                              extra_body=_extraction_extra_body(cfg.env))
            except Exception as exc:                  # noqa: BLE001 — откат на шаблон
                logging.getLogger("pulsenet.unified").warning("голос графа: LLM: %s", exc)
        return graph_voice.speak(thought, impulses=impulses, llm_call=llm_call,
                                 query=text, goal=goal or "", is_live=mem.fact_is_live,
                                 min_confirmed=min_confirmed)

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
                   task_id: str = Field("", description="episode_id/task_id из triplex_task_begin — отметить использование"),
                   ctx: Context = None) -> Dict[str, Any]:
        """Прочитать навык. Если передан task_id, отметит использование в эпизоде/реестре."""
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
            usage = ledger.record_use(name)
            ep = store.get(task_id)
            if ep is not None:
                merged = list(dict.fromkeys((ep.skills_used or []) + [name]))[:20]
                store.set_outcome(task_id, ep.outcome, thought_id=ep.thought_id,
                                  fact_ids=ep.fact_ids, skills_used=merged)
        return {"status": "ok", "skill": skill, "usage": usage}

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
        try:
            out = workspace.skill_write(name, description, body)
        except WorkspaceError as exc:
            return _err(str(exc))
        # Зарегистрируем/обновим запись в ledger как candidate (без автопродвижения).
        ledger.observe({
            "name": name,
            "title": name,
            "trigger": description,
            "body": body,
            "kind": "skill_candidate",
            "source": "mcp",
        })
        return {"status": "ok", **out}

    @mcp.tool()
    @audit("skill_signal", lambda k: f"{k.get('name','')} {k.get('ok')} {k.get('source','')}")
    def skill_signal(name: str = Field(..., description="имя навыка"),
                     ok: bool = Field(..., description="применение помогло?"),
                     source: str = Field("user", description="user|test|eval|tool_result|document|env|model"),
                     note: str = Field("", description="короткая причина/контекст"),
                     episode_id: str = Field("", description="episode_id/task_id для привязки сигнала"),
                     ctx: Context = None) -> Dict[str, Any]:
        """Внешний сигнал по навыку. source=model/self не продвигает навык."""
        uid, err = _uid(ctx)
        if err:
            return _err(err)
        store, ledger = selfdev_for(uid)
        src = _source_from_signal(source)
        res = ledger.signal(name, ok, src, note)
        ep_res = None
        if episode_id:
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
    def pulsenet_guide(ctx: Context = None) -> Dict[str, Any]:
        """Описание сервера для агентов: назначение, инструменты, когда их звать, текущее состояние."""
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
        return {
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "user": uid,
            "purpose": ("Личная память и интернет-поиск. Память хранит факты с источниками и фрагменты "
                        "документов; ответы без источника не записываются."),
            "workflow": [
                "Перед нетривиальной задачей: triplex_search с формулировкой задачи.",
                "Замкнутый контур (S-слой): triplex_task_begin(query, goal) → task_id/episode_id/thought_id/context/skills_hint; "
                "при необходимости skill_read(name, task_id) → выполнить задачу → "
                "triplex_task_end(task_id, outcome, signal, verified, verdicts, facts, supersede, retract, skills_used, note). "
                "task_end пишет эпизод/сигнал, применяет сигнал к навыкам и запускает цикл ворот (импульсы -> promote/demote). "
                "Факты/supersede/retract только с внешним signal и verified=true; I1 doc_id+span обязателен.",
                "Фаза 4+: triplex_think(query, goal) — пустить импульс и получить мысль: path, paths, "
                "alternatives, open_questions и thought_id;",
                "если мысль подтвердилась/опровергнулась — triplex_feedback(fact_ids из thought.path, "
                "valence, thought_id из triplex_think) или verdicts=[{fact_id, valence, reason}] "
                "с outcome; чужие id не принимаются.",
                "История мыслей живёт после перезапуска: triplex_thoughts(limit, goal), "
                "triplex_reflect(thought_id) — разбор путей и обратной связи.",
                "Автономные мысли: triplex_impulses — дистиллят принятых импульсов в кандидаты; "
                "публикует агент, а не сервер; note_write/skill_write в этом MCP не выставлены.",
                "После решения: triplex_ingest (получить doc_id), затем triplex_assert с doc_id и span=[start,end].",
                "Устаревший факт: triplex_supersede(old_fact_id, ..., valid_from, doc_id, span) или triplex_retract.",
                "Свежие факты, документация, сравнения: web_search, затем web_fetch для полного текста.",
                "Картинка по описанию: image_generate (локальный EasyDiffusion, fallback на Pollinations).",
                "Что уже делалось и что сорвалось: activity_recent.",
                "Что накоплено: triplex_graph (узлы и связи) или triplex_stats.",
                "Код: whoami → code_root_paths (имена и абсолютные пути корней).",
                "Код: code_audit(pattern, glob, symbols_only=true) — найти definition и полный путь; "
                "результат содержит счётчики и SHA-256 для проверки.",
                "Код: code_glob('phase3/**/*.py', symbol='имя') — прочитать функцию/класс вместе "
                "с декораторами и outline файла; abs_path из ответа можно передать обратно.",
            ],
            "code_workflow": [
                "1. whoami: code_root_paths",
                "2. code_audit(..., symbols_only=true): где именно определено, полный путь, хеш",
                "3. code_glob(pattern=abs_path или 'root/**/*.py', symbol=..., content=true): нужный фрагмент",
                "4. code_glob(..., outline=true): схема файла, если нужно понять соседние функции",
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
                "2. Чтения (triplex_search, web_search, code_audit) можно звать параллельно; "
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
            "state": mem.stats(),
            "recent_activity": activity.recent(uid, 5),
        }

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
                 "code_root_paths": {k: v for k, v in sorted(cfg.code_roots.items())}}

    _offload_sync_tools()
    _apply_tool_annotations()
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
