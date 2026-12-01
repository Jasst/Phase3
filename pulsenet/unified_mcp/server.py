# -*- coding: utf-8 -*-
"""Единый MCP-сервер (Streamable HTTP, stateless, JSON-ответы).

Инструменты (все, кроме whoami, работают в контексте токена):
  память ТРИПЛЕКСИИ : triplex_ingest, triplex_search, triplex_query, triplex_assert,
                      triplex_supersede, triplex_retract, triplex_confirm,
                      triplex_define_relation, triplex_stats, triplex_check
  фаза 4            : triplex_think (импульс/мысль), triplex_feedback (валентность), triplex_thoughts, triplex_reflect
  память (сервис)   : triplex_graph (карта нейронов), activity_recent (журнал действий)
  личность          : identity_propose, identity_commit, identity_chain
  общее ядро        : core_get; core_propose / core_commit — только администратор
  интернет          : web_search, web_fetch
  изображения       : image_generate (локальный EasyDiffusion с цепочкой бэкендов)
  код               : code_glob, code_audit — только CODE_ACCESS_USERS
  служебное         : whoami, pulsenet_guide (описание для агентов)
"""
from __future__ import annotations

import functools
import inspect
import logging
import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context, FastMCP
try:
    from mcp.server.fastmcp.utilities.types import Image as MCPImage
except ImportError:  # pragma: no cover — совместимость со старыми версиями SDK
    MCPImage = None
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.applications import Starlette

from ..triplex.journal import ConflictError, InvariantError, fact_to_dict
from . import web
from .activity import ActivityLog
from .image import ImageConfig, ImageGenerator
from .auth import BearerAuthMiddleware, TokenStore
from .code import CodeAccess, parse_roots
from .store import IDENTITY_KINDS, IdentityStore, SharedCore, UserMemories

SERVER_NAME = "pulsenet-unified"
SERVER_VERSION = "2.1.0"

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
    memory_scope: str = "shared"            # shared — память всех токенов сервера; per_user — изоляция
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
            memory_scope=(env.get("MCP_MEMORY_SCOPE") or "shared").strip().lower(),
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


def build_mcp(cfg: Settings, memories: UserMemories, identity: IdentityStore,
              core: SharedCore, code: CodeAccess, transport_security=None,
              image_cfg: Optional[ImageConfig] = None) -> FastMCP:
    mcp = FastMCP(SERVER_NAME, stateless_http=True, json_response=True,
                  transport_security=transport_security)
    activity = ActivityLog(cfg.data_dir)
    images = ImageGenerator(image_cfg or ImageConfig.from_env(cfg.env or None))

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

    def mem_of(ctx):
        uid, err = _uid(ctx)
        if err:
            return None, None, _err(err)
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
                       ctx: Context = None) -> Dict[str, Any]:
        """Гибридный поиск: активация графа + факты с источниками + фрагменты документов."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        return mem.recall(query, as_of=as_of, k_facts=k, include_archived=include_archived,
                          activate=activate, goal=goal, scope="mcp:" + uid,
                          remember_thought=remember_thought,
                          open_questions_limit=open_questions_limit,
                          min_confidence=min_confidence)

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
            out = mem.feedback(fact_ids, valence, thought_id=thought_id, scope="mcp:" + uid,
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
                      ctx: Context = None) -> Dict[str, Any]:
        """Действующие факты по любой комбинации субъекта, отношения и объекта."""
        uid, mem, e = mem_of(ctx)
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
    def triplex_facts(limit: int = Field(50, ge=1, le=500), ctx: Context = None) -> Dict[str, Any]:
        """Действующие факты с провенансом и автором (поле agent)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        facts = mem.list_facts(limit)
        return {"count": len(facts), "facts": facts}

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
    @audit("triplex_consolidate", lambda k: "")
    def triplex_consolidate(ctx: Context = None) -> Dict[str, Any]:
        """«Сон», сухой прогон: отбор фактов для закрепления в весах. Обучение не запускается —
        оно делается командой python -m pulsenet train-sleep (нужен GPU)."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        from ..triplex import sleep          # модуль «Сна» нужен только этому инструменту
        plan = sleep.plan_consolidation(mem)
        return {"status": plan["status"], "eligible": plan["eligible"], "rehearsal": plan["rehearsal"],
                "training": "не запущено (сухой прогон); обучение: python -m pulsenet train-sleep"}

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
        """Начать автономную задачу: получить task_id, thought_id, контекст, открытые вопросы и конфликты.

        Обёртка над triplex_search/triplex_think. Ничего не публикует и не подтверждает факты;
        завершение — triplex_task_end с внешним signal."""
        uid, mem, e = mem_of(ctx)
        if e:
            return e
        result = mem.recall(query, as_of=as_of, k_facts=k, include_archived=include_archived,
                            activate=True, goal=goal, scope="mcp:" + uid,
                            remember_thought=remember_thought, open_questions_limit=5, min_confidence=0.7)
        thought = result.get("thought") or {}
        task_id = "task:" + uuid.uuid4().hex[:16]
        return {
            "status": "ok",
            "task_id": task_id,
            "query": query,
            "goal": goal,
            "thought_id": thought.get("thought_id"),
            "context": result.get("context"),
            "facts": result.get("facts", []),
            "chunks": result.get("chunks", []),
            "open_questions": thought.get("open_questions") or [],
            "conflicts": thought.get("conflicts") or [],
            "alternatives": thought.get("alternatives") or [],
            "recall": result,
        }

    @mcp.tool()
    @audit("triplex_task_end", lambda k: f"{k.get('task_id', '')} {k.get('outcome', '')} {k.get('signal', '')}")
    def triplex_task_end(task_id: str = Field(..., description="task_id из triplex_task_begin"),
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

        return {
            "status": "ok" if not violations else "error",
            "task_id": task_id,
            "thought_id": thought_id,
            "outcome": outcome,
            "signal": signal,
            "verified": bool(verified),
            "feedback": feedback_result,
            "asserted": asserted,
            "superseded": superseded,
            "retracted": retracted,
            "check": {"ok": not violations, "violations": violations},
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
        rows = mem.thoughts.impulse_candidates(limit, scope="mcp:" + uid, min_count=min_count)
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
                "Автономная задача: triplex_task_begin(query, goal) → task_id/thought_id/context; "
                "triplex_task_end(task_id, outcome, signal, verified, verdicts, facts, supersede, retract). "
                "Факты/supersede/retract только с внешним signal и verified=true; I1 doc_id+span обязательны.",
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
            "memory_scope": cfg.memory_scope,
            "memory_note": ("общая память: все пользователи/токены сервера пишут в одно хранилище; "
                            "автор каждого факта — поле agent"
                            if cfg.memory_scope == "shared" else "память у каждого пользователя своя"),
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
                "admin": is_admin(uid), "code_access": uid in cfg.code_users,
                "web_backends": web.backends_order(), "searxng_configured": bool(os.getenv("SEARXNG_URL")),
                "image_backends": images.cfg.backends,
                "code_roots": sorted(cfg.code_roots),
                 "code_root_paths": {k: v for k, v in sorted(cfg.code_roots.items())}}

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
                    image_cfg=image_cfg)
    app = mcp.streamable_http_app()
    app.add_middleware(BearerAuthMiddleware, tokens=tokens)
    app.state.tokens = tokens

    # Сгенерированные картинки: /images/<user>/<file>.png (auth middleware трогает только /mcp).
    from starlette.staticfiles import StaticFiles
    image_dir = os.path.abspath(image_cfg.output_dir)
    os.makedirs(image_dir, exist_ok=True)
    app.mount("/images", StaticFiles(directory=image_dir), name="generated-images")
    return app
