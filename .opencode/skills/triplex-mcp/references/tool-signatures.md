# pulsenet-unified: инструменты

Источник — `pulsenet/unified_mcp/server.py` и живой `tools/list`. Число инструментов не фиксируем: оно меняется. Если подпись здесь расходится с `tools/list`, доверяйте `tools/list`.

## Память (`triplex_*`)

| Инструмент | Аргументы |
|---|---|
| `triplex_ingest` | `text` (обязательно); `session_id=""`, `role="user"`, `model=""`, `recorded_at=""` |
| `triplex_search` | `query` (обязательно); `k=8` (1–50), `as_of=null`, `include_archived=false`, `goal=""`, `activate=true`, `remember_thought=true`, `open_questions_limit=5` (0–10), `min_confidence=0.7` (0–1) |
| `triplex_think` | `query` (обязательно); `goal=""`, `k=8`, `steps=3` (1–8), `as_of=null`, `parent_thought_id=null`, `adaptive=true`; возвращает `path`, `paths`, `alternatives`, `open_questions`, `thought_id` |
| `triplex_feedback` | старый вызов: `fact_ids` (fact_id из `thought.path`), `valence` (-1…1), `thought_id`; Phase4+: `verdicts=[{fact_id, valence, reason}]`, `overall_valence`, `outcome`. `reason`: good / irrelevant / outdated / wrong_relation / missing_link / contradiction |
| `triplex_task_begin` | `query`; `goal`, `k=8`, `as_of`, `include_archived=false`, `remember_thought=true`; возвращает `task_id`, `thought_id`, `context`, `facts`, `chunks`, `open_questions`, `conflicts`, `alternatives` |
| `triplex_task_end` | `task_id`, `thought_id`, `outcome=success\|partial\|failed`, `signal=user\|test\|eval\|tool_result\|document\|model`, `verified=false`, `facts`, `verdicts`, `overall_valence`, `supersede`, `retract`; факты/supersede/retract только `verified=true` + внешний `signal`; I1 `doc_id+span`; запускает `triplex_check` |
| `triplex_thoughts` | `limit=20` (1–200), `goal=""` — история мыслей текущего пользователя (переживает перезапуск) |
| `triplex_reflect` | `thought_id` — разбор мыслей: все пути, альтернативы, открытые вопросы, события обратной связи |
| `triplex_query` | `s`, `r`, `o`, `as_of` — все необязательны |
| `triplex_assert` | `s`, `r`, `o`, `doc_id`, `span=[start,end]`; `confidence=0.8`, `functional=false` |
| `triplex_supersede` | `old_fact_id`, `s`, `r`, `o`, `valid_from` (ISO 8601), `doc_id`, `span`; `confidence=0.8`, `functional=false` |
| `triplex_facts` | `limit=50` |
| `triplex_link` | `entity_id`, `alias` |
| `triplex_retract` | `fact_id`; запись остаётся в журнале для аудита |
| `triplex_confirm` | `fact_id`, `yes` (+0.15 или ×0.5 к confidence) |
| `triplex_define_relation` | `canonical`, `aliases`, `functional`, `tau_days` |
| `triplex_stats` | без аргументов |
| `triplex_check` | без аргументов |
| `triplex_consolidate` | сухой прогон отбора фактов; обучение отдельно: `python -m pulsenet train-sleep` |
| `triplex_graph` | `max_edges=200` |
| `triplex_impulses` | `limit=5` (1–20), `min_count=1` (1–10); кандидаты с `freshness` (доля живых строк), `stale_rows`, `path_texts` (текущие тексты фактов пути), `score` (затухание 7 дней), `kind` (`skill_candidate` только при `freshness == 1.0`) |
| `triplex_speak` | `query`, `goal`, `model`, `limit=5`, `include_impulses=true`, `min_confirmed=0`; голос графа: `text`, `narrative`, `evidence`, `readiness`, `fact_ids`. `status=insufficient` при нехватке данных, `template` при отказе LLM. Сервер не публикует результат — показ и TTS решает агент |
| `triplex_distill` | перенос в глобальную память; `dry_run=true` по умолчанию |

Ворота фактов: `triplex_ingest` и `triplex_assert` возвращают `rejected_gate` с `reason` (`low_confidence`, `overlong_subject`, `overlong_object`, `self_loop`, `empty_relation`, `empty_entity`) при отказе.

`span` — всегда два целых числа: позиция начала и конца подстроки в тексте, сохранённом `triplex_ingest`. Объект `{source: ...}` передавать нельзя.

## Идентичность и ядро

| Инструмент | Аргументы / правила |
|---|---|
| `identity_propose` | `content` (30–600), `kind` (одно из 5 значений из `store.py`), `evidence_quote` — цитата из памяти |
| `identity_commit` | `candidate_id`; карантин `IDENTITY_MIN_DAYS` по умолчанию 2 дня |
| `identity_chain` | без аргументов |
| `core_get` | без аргументов, читают все |
| `core_propose` | только администраторы из `MCP_ADMIN_USERS` |
| `core_commit` | только администраторы, не чаще `CORE_MIN_INTERVAL_HOURS` (24 ч) |

## Интернет

| Инструмент | Аргументы |
|---|---|
| `web_search` | `query` **или** `queries` (до 4), `max_results=5` (1–10) |
| `web_fetch` | `url`; только публичные http(s), без редиректов; кэш `WEB_CACHE_TTL` (600 с) |

## Изображения

| Инструмент | Аргументы |
|---|---|
| `image_generate` | `prompt`; `steps` 1–60, `width`/`height` 64–1536 (кратно 8), `cfg_scale` 1–30, `seed` (-1 = случайно), `sampler`, `negative_prompt`, `backends`, `return_image=true` |

Бэкенды перебираются по порядку, побеждает первый успешный. PNG и `.json` с параметрами — в `IMAGE_OUTPUT_DIR/<user>/`. Встроенная картинка не приходит, если файл больше `IMAGE_INLINE_MAX_BYTES` (1.5 МБ) или передан `return_image: false`.

## Код

| Инструмент | Аргументы |
|---|---|
| `code_glob` | `pattern` (glob: `phase3/**/*.py`, `**/*.py` или абсолютный путь из ответа); `content=false`, `start=1`, `end=null` (до 300 строк), `symbol=""`, `outline=true`, `context=2`, `limit=20`. Возвращает `root/base/path/abs_path`, `sha256`, outline, при `symbol` — определение с декораторами |
| `code_audit` | `pattern`, `glob="**/*"`, `regex=false`, `context=1`, `symbols_only=false`, `limit=50`, `files_limit=200`, `hashes=true`. Возвращает `abs_path`, строку до/после, SHA-256 и блок `audit` со счётчиками |

`whoami` возвращает `code_root_paths`: имя корня → абсолютный путь. Рабочий порядок: `code_audit(..., symbols_only=true)` найти definition, затем `code_glob(symbol=..., content=true)` прочитать его. Доступ только для пользователей из `CODE_ACCESS_USERS`. Песочница: `realpath` внутри `CODE_ROOTS`, `.env` и секреты запрещены. Чат скрывает `code_*`.

## Служебные

| Инструмент | Аргументы |
|---|---|
| `activity_recent` | `limit=30` |
| `pulsenet_guide` | без аргументов |
| `whoami` | без аргументов |

`ctx` в аргументах нет: OpenCode передаёт ID сессии в `_meta["ai.opencode/sessionID"]`.
