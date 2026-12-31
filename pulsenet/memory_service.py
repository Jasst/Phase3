# -*- coding: utf-8 -*-
"""Сборка компонентов памяти из переменных окружения.

Один и тот же код используется и чатом (локальный режим), и MCP-сервером pulsenet-unified,
который в режиме PULSENET_MEMORY=mcp владеет журналом. Эмбеддер и экстрактор поднимаются
там, где хранится память: модель грузится один раз, а не в каждом процессе.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

from .triplex import HashEncoder, OpenAIEmbedder, make_extractor, openai_chat_caller
from .triplex.embed_server import EmbeddingServer, EmbeddingServerError
from .triplex.encoder import CachedEncoder, default_prefixes, list_model_ids, pick_embedding_model, probe_dim


def build_encoder(env, data_dir: str, log_error: Callable[[str, BaseException], None]) -> Tuple[object, Optional[EmbeddingServer], str]:
    """Эмбеддер: (encoder, embed_server, model_name).

    bge-m3 грузится один раз — отдельным процессом (TRIPLEX_EMBED_MODEL_PATH) или уже запущенным
    сервером (TRIPLEX_EMBED_URL). Иначе — офлайн-хеш. Сбой запуска не роняет сервис."""
    url = (env.get("TRIPLEX_EMBED_URL") or "").strip()
    model_path = (env.get("TRIPLEX_EMBED_MODEL_PATH") or "").strip()
    model = (env.get("TRIPLEX_EMBED_MODEL") or "").strip()          # пусто — определить автоматически
    dim_env = (env.get("TRIPLEX_EMBED_DIM") or "").strip()
    pooling = (env.get("TRIPLEX_EMBED_POOLING") or "cls").strip()
    server = None
    if model_path and env.get("TRIPLEX_EMBED_AUTOSTART", "1") != "0":
        server = EmbeddingServer(
            (env.get("TRIPLEX_EMBED_BIN") or "").strip() or (env.get("LLAMACPP_SERVER_BIN") or "llama-server").strip(),
            model_path, port=int(env.get("TRIPLEX_EMBED_PORT", "8091")), pooling=pooling,
            log_path=os.path.join(data_dir, "embed-server.log"))
        try:
            url = server.start()
        except Exception as exc:              # noqa: BLE001
            log_error("эмбеддер (запуск)", exc)
            url = ""
    if url:
        try:
            if not model:
                model = pick_embedding_model(list_model_ids(url)) or ""
                if not model:
                    raise EmbeddingServerError(f"на {url} нет модели эмбеддингов: задайте TRIPLEX_EMBED_MODEL")
            ensure_lmstudio_cpu(model, env)     # чтобы автозагрузка не заняла VRAM
            dim = probe_dim(url, model)                      # размерность — из ответа модели
            if dim_env and int(dim_env) != dim:
                log_error("эмбеддер (размерность)",
                          ValueError(f"TRIPLEX_EMBED_DIM={dim_env}, а модель {model!r} даёт {dim}: беру {dim}"))
            auto_doc, auto_query = default_prefixes(model)
            doc_prefix = env.get("TRIPLEX_EMBED_DOC_PREFIX", auto_doc)
            query_prefix = env.get("TRIPLEX_EMBED_QUERY_PREFIX", auto_query)
            inner = OpenAIEmbedder(url, model, dim, doc_prefix=doc_prefix, query_prefix=query_prefix)
            enc = CachedEncoder(inner, os.path.join(data_dir, "triplex", "embed_cache.jsonl"),
                                tag=f"{model}|{dim}|{pooling}|{doc_prefix}|{query_prefix}")
            return enc, server, model
        except Exception as exc:              # noqa: BLE001
            log_error("эмбеддер (подключение)", exc)
    return HashEncoder(512), server, ""


def _lmstudio_root(env) -> str:
    """Корень REST API LM Studio из LMSTUDIO_URL / TRIPLEX_LLM_URL."""
    url = (env.get("LMSTUDIO_URL") or env.get("TRIPLEX_LLM_URL") or "").strip().rstrip("/")
    for tail in ("/chat/completions", "/models"):
        if url.endswith(tail):
            url = url[:-len(tail)]
    if not url:
        return ""
    base = url if url.endswith("/v1") else url + "/v1"
    return base[:-3] if base.endswith("/v1") else base


def loaded_model_ids(env) -> Optional[set]:
    """id моделей, уже загруженных в LM Studio. None — сервер недоступен."""
    from .llm import http_json                  # локальный импорт: лёгкий helper без цикла

    root = _lmstudio_root(env)
    if not root:
        return None
    try:
        data = http_json(root + "/api/v0/models", timeout=3)
    except (OSError, ValueError):
        return None
    return {m["id"] for m in data.get("data", [])
            if isinstance(m, dict) and m.get("state") in ("loaded", "loading") and m.get("id")}


def _lms_command() -> str:
    """Путь к lms CLI. REST не умеет --gpu off, поэтому нужен именно CLI."""
    found = shutil.which("lms")
    if found:
        return found
    for cand in (os.path.join(os.path.expanduser("~"), ".lmstudio", "bin", "lms.exe"),
                 os.path.join(os.path.expanduser("~"), ".lmstudio", "bin", "lms")):
        if os.path.isfile(cand):
            return cand
    return "lms"


def ensure_lmstudio_cpu(model: str, env, context: int = 8192) -> bool:
    """Загрузить модель памяти на CPU, если её ещё нет в LM Studio.

    REST /chat/completions грузит модель на GPU сам и не умеет выбрать устройство,
    поэтому при TRIPLEX_LOCAL_DEVICE=cpu используем lms load --gpu off до первого запроса.
    Модель чата этой настройкой не трогается: она грузится как обычно.
    """
    if (env.get("TRIPLEX_LOCAL_DEVICE") or "").strip().lower() != "cpu" or not model:
        return False
    loaded = loaded_model_ids(env)
    if loaded is None or model in loaded:
        return False
    log = logging.getLogger("pulsenet.memory")
    try:
        proc = subprocess.run([_lms_command(), "load", model, "--gpu", "off",
                               "-c", str(context), "-y"],
                              check=False, capture_output=True, text=True, timeout=180)
    except (FileNotFoundError, OSError, subprocess.SubprocessError) as exc:
        log.warning("lms load %s --gpu off не удался: %s", model, exc)
        return False
    if proc.returncode != 0:
        log.warning("lms load %s --gpu off: rc=%s %s", model, proc.returncode,
                    ((proc.stderr or proc.stdout) or "")[-300:])
        return False
    log.info("модель памяти %s загружена на CPU", model)
    return True


def preload_memory_models(env) -> list:
    """На старте MCP-сервера поднять на CPU только эмбеддер.

    Модель экстракции намеренно НЕ загружается: она должна оставаться той, что уже
    загружена в чате. `lms load` из .env вытеснил бы чатовую модель.
    """
    if (env.get("TRIPLEX_LOCAL_DEVICE") or "").strip().lower() != "cpu":
        return []
    from .triplex.encoder import list_model_ids, pick_embedding_model

    ids = loaded_model_ids(env)
    if ids is None:
        return []
    embed_model = (env.get("TRIPLEX_EMBED_MODEL") or "").strip()
    if not embed_model and (env.get("TRIPLEX_EMBED_URL") or "").strip():
        try:
            embed_model = pick_embedding_model(
                list_model_ids((env.get("TRIPLEX_EMBED_URL") or "").strip())) or ""
        except (OSError, ValueError):
            embed_model = ""
    if not embed_model:
        return []
    try:
        ctx = int(env.get("TRIPLEX_LLM_CONTEXT", "8192"))
    except (TypeError, ValueError):
        ctx = 8192
    return [embed_model] if ensure_lmstudio_cpu(embed_model, env, context=ctx) else []


def loaded_chat_model(env) -> str:
    """Модель, реально загруженная в LM Studio (без эмбеддингов). '' — недоступно.

    Используется и чатом, и MCP-сервером памяти: если пользователь сменил модель
    в LM Studio, факты должны извлекаться ею, а не моделью из .env.
    """
    from .llm import http_json                  # локальный импорт: лёгкий helper без цикла

    root = _lmstudio_root(env)
    if not root:
        return ""
    try:
        data = http_json(root + "/api/v0/models", timeout=3)
    except (OSError, ValueError):
        return ""
    found, vlm, embeddings = [], [], set()
    for m in data.get("data", []):
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if m.get("type") == "embeddings":
            embeddings.add(m["id"])
            continue
        if m.get("state") not in ("loaded", "loading"):
            continue
        try:
            used = float(m.get("last_used") or 0)
        except (TypeError, ValueError):
            used = 0.0
        # VLM на text-only запросе часто возвращает пустой content — берём последним,
        # но всё равно только из уже загруженных: .env-модель грузить нельзя.
        (vlm if m.get("type") == "vlm" else found).append((used, m["id"]))
    ids = [mid for _, mid in sorted(found, reverse=True) if mid not in embeddings]
    if ids:
        return ids[0]
    ids = [mid for _, mid in sorted(vlm, reverse=True) if mid not in embeddings]
    return ids[0] if ids else ""


def _extraction_extra_body(env) -> Optional[dict]:
    """Доп. поля запроса для экстракции фактов.

    По умолчанию отключаем reasoning/thinking: экстракции нужен чистый JSON в content,
    а не цепочка рассуждений (она расходует max_tokens и может оставить content пустым).
    Ограничение вывода JSON добавляет build_extractor отдельным response_format: этот
    же extra_body используют голос и цепочка мысли, которым JSON-режим не нужен.
    Поведение переопределяется через TRIPLEX_LLM_EXTRA_BODY (JSON-объект).
    """
    raw = (env.get("TRIPLEX_LLM_EXTRA_BODY") or "").strip()
    if raw:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            logging.getLogger("pulsenet.memory").warning(
                "TRIPLEX_LLM_EXTRA_BODY: некорректный JSON (%s), использую умолчание", exc)
        else:
            return data if isinstance(data, dict) else None
    if (env.get("TRIPLEX_LLM_DISABLE_REASONING") or "1") == "0":
        return None
    # Широкий набор ключей для совместимости с разными OpenAI-compatible серверами:
    # LM Studio/vLLM/Qwen часто понимают chat_template_kwargs.enable_thinking,
    # некоторые серверы принимают reasoning_effort/think.
    return {
        "chat_template_kwargs": {"enable_thinking": False},
        "reasoning_effort": "none",
        "think": False,
    }


def build_extractor(env, model: str = "") -> Optional[Callable[[str], dict]]:
    """Экстрактор фактов через OpenAI-совместимый сервер (TRIPLEX_LLM_URL).

    Модель выбирается один раз и НИКОГДА не переключается:
      1) явная модель чата (chat передаёт её в triplex_ingest);
      2) модель, реально загруженная в LM Studio;
      3) TRIPLEX_LLM_MODEL — только для отдельного сервера экстракции, когда LM Studio
         не держит чатовую модель.

    `lms load` и откат на .env после отказа чатовой модели убраны: раньше пустой
    content заставлял экстракцию загрузить другую модель и вытеснить модель чата.
    Если выбранная модель не отдает JSON, документ всё равно сохраняется без фактов.
    """
    if (env.get("TRIPLEX_EXTRACT") or "1") == "0":
        return None
    url = (env.get("TRIPLEX_LLM_URL") or "").strip()
    if not url:
        return None
    chosen = ((model or "").strip() or loaded_chat_model(env)
              or (env.get("TRIPLEX_LLM_MODEL") or "").strip())
    if not chosen:
        return None
    speaker = (env.get("TRIPLEX_USER_NAME") or "").strip() or None
    extra_body = _extraction_extra_body(env)
    # response_format — отдельный параметр: при HTTP 400/422 его можно снять,
    # не отключая подавление reasoning (и наоборот).
    response_format: Optional[dict] = {"type": "json_object"}
    if isinstance(extra_body, dict):
        response_format = extra_body.pop("response_format", response_format)
    try:
        max_tokens = int((env.get("TRIPLEX_EXTRACT_MAX_TOKENS") or "2048").strip() or "2048")
    except (TypeError, ValueError):
        max_tokens = 2048
    max_tokens = max(512, min(8192, max_tokens))
    try:
        extract_timeout = float((env.get("TRIPLEX_EXTRACT_TIMEOUT") or "60").strip() or "60")
    except (TypeError, ValueError):
        extract_timeout = 60.0
    extract_timeout = max(5.0, min(600.0, extract_timeout))

    from .triplex.extract import extract_facts

    def llm(prompt: str) -> str:
        return openai_chat_caller(url, chosen, timeout=extract_timeout,
                                  extra_body=extra_body, max_tokens=max_tokens,
                                  response_format=response_format)(prompt)

    def extract(text: str) -> Dict[str, List[dict]]:
        return extract_facts(text, llm, speaker=speaker)

    return extract
