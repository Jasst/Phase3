# pulsenet-unified: инструменты

Источник — `pulsenet/unified_mcp/server.py` и живой `tools/list`. Число инструментов не фиксируем: оно меняется. Если подпись здесь расходится с `tools/list`, доверяйте `tools/list`.

## Память (`triplex_*`)

| Инструмент | Аргументы |
|---|---|
| `triplex_ingest` | `text` (обязательно); `session_id=""`, `role="user"`, `model=""`, `recorded_at=""`, `extract=true` (false — только документ и чанки, без LLM) |
| `triplex_remember` | `text` (обязательно); `facts=[{s, r, o, quote?\|span?, confidence?, functional?}]` — ingest + запись фактов; без quote/span факт не пишется; `session_id`, `role`, `model`, `recorded_at`, `confidence=0.8`, `extract=null` (авто: при переданных `facts` LLM-экстрактор не запускается; true/false — принудительно) |
| `triplex_search` | `query` (обязательно); `k=8` (1–50), `as_of=null`, `include_archived=false`, `goal=""`, `activate=true`, `remember_thought=false`, `open_questions_limit=5` (0–10), `min_confidence=null` (0–1; по умолчанию порог вопросов 0.7; явный поднимает и порог фактов), `min_fact_confidence=0.35`; в ответе `thresholds` |
| `triplex_brief` | `task` (обязательно), `goal=""`, `k=8`, `budget_chars=4000` (800–16000), `memory=personal\|global`; секции по приоритету целыми строками, `budget.sections`/`omitted` |
| `triplex_evidence` | `fact_id` (обязательно), `memory=personal\|global`, `context_chars=240` (0–2000); цитата, `span_valid`, документ, `trust` |
| `triplex_read_document` | `doc_id` (обязательно), `start=0`, `max_chars=4000` (100–40000), `memory=personal\|global`; текст, `next_offset`, `trust` |
| `triplex_think` | `query` (обязательно); `goal=""`, `k=8`, `steps=3` (1–8), `as_of=null`, `parent_thought_id=null`, `adaptive=true`; возвращает `path`, `paths`, `alternatives`, `open_questions`, `thought_id` |
| `triplex_feedback` | старый вызов: `fact_ids` (fact_id из `thought.path`), `valence` (-1…1), `thought_id`; Phase4+: `verdicts=[{fact_id, valence, reason}]`, `overall_valence`, `outcome`. `reason`: good / irrelevant / outdated / wrong_relation / missing_link / contradiction |
| `triplex_task_begin` | `query`; `goal`, `k=8`, `as_of`, `include_archived=false`, `remember_thought=true`, `compact=true`; возвращает `task_id`, `thought_id`, `context`, `facts`, `chunks`, `open_questions`, `conflicts`, `alternatives`, `skills_hint`, `similar_episodes`; `recall_summary` при `compact=true` или полный `recall` (с `context_sections`) при `compact=false` |
| `triplex_associations` | `fact_ids` (обязательно), `limit=8` (1–50); соседние факты сущностей фокуса (`fact_id`, `text`, `weight`) |
| `triplex_task_end` | `outcome=success\|partial\|failed` (обязательно); `task_id=""` (пусто — закрыть единственную открытую задачу; при нескольких вернёт `ambiguous_open_task` и `candidates`), `thought_id`, `signal=user\|test\|eval\|tool_result\|document\|model`, `verified=false`, `facts`, `doc_id` (по умолчанию для элементов), `verdicts`, `overall_valence`, `supersede`, `retract`, `skills_used`, `note`; `facts`/`supersede`: `span=[start,end]` или дословная `quote`; только `verified=true` + внешний `signal`; сигналы навыкам — только при внешнем `signal` и `verified=true` (`partial` — вес 0.5, повтор по `episode_id` не дублируется); I1 `doc_id+span`; запускает `triplex_check` |
| `triplex_thoughts` | `limit=20` (1–200), `goal=""` — история мыслей текущего пользователя (переживает перезапуск) |
| `triplex_reflect` | `thought_id` — разбор мыслей: все пути, альтернативы, открытые вопросы, события обратной связи |
| `triplex_query` | `s`, `r`, `o`, `as_of`, `memory=personal\|global` — необязательны; `s`/`o` принимают имя/алиас/`entity_id`; `limit=200` (1–2000); в ответе `count`, `returned`, `truncated`, `text`, читаемые `s`/`o`, `s_id`/`o_id` |
| `triplex_assert` | `s`, `r`, `o`, `doc_id` существующего документа, `span=[start,end]` в границах текста (или `quote`); `confidence=0.8`, `functional=false`; можно пакет `facts=[{...}]` |
| `triplex_supersede` | `old_fact_id`, `s`, `r`, `o`, `valid_from` (ISO 8601), `doc_id`, `span` (или `quote`); `confidence=0.8`, `functional=false`; можно пакет `facts=[...]` |
| `triplex_facts` | `limit=50` |
| `triplex_link` | `entity_id`, `alias` |
| `triplex_retract` | `fact_id` или `fact_ids=[...]`; запись остаётся в журнале для аудита |
| `triplex_confirm` | `fact_id`, `yes` (+0.15 или ×0.5 к confidence) |
| `triplex_define_relation` | `canonical`, `aliases`, `functional`, `tau_days` |
| `triplex_stats` | без аргументов |
| `triplex_check` | без аргументов |
| `triplex_consolidate` | сухой прогон отбора фактов; обучение отдельно: `python -m pulsenet train-sleep` |
| `triplex_graph` | `max_edges=200` |
| `triplex_impulses` | `limit=5` (1–20), `min_count=1` (1–10); кандидаты с `freshness` (доля живых строк), `stale_rows`, `path_texts` (текущие тексты фактов пути), `score` (затухание 7 дней), `kind` (`skill_candidate` только при `freshness == 1.0`) |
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
| `web_search` | `query` **или** `queries` (до 4), `max_results=5` (1–10); `freshness=day\|week\|month\|year`, `language=""`, `site=[]`, `exclude_domains=[]`, `safesearch=true`, `snippet_chars=300` |
| `web_read` | `query`; `max_sources=3` (1–5), `max_chars=4000` (500–20000), `freshness`, `language`, `site`, `exclude_domains`, `safesearch`; поиск + чтение топ-страниц |
| `web_fetch` | `url`; `max_chars=8000` (200–200000), `start=0`, `format=text\|markdown\|links`, `include_links=false`; только публичные http(s), редиректы проверяются по одному (до 5), кэш `WEB_CACHE_TTL` (600 с) |

## Изображения

| Инструмент | Аргументы |
|---|---|
| `image_generate` | `prompt`; `steps` 1–60, `width`/`height` 64–1536 (кратно 8), `cfg_scale` 1–30, `seed` (-1 = случайно), `sampler`, `negative_prompt`, `backends`, `return_image=true` |

Бэкенды перебираются по порядку, побеждает первый успешный. PNG и `.json` с параметрами — в `IMAGE_OUTPUT_DIR/<user>/`. Встроенная картинка не приходит, если файл больше `IMAGE_INLINE_MAX_BYTES` (1.5 МБ) или передан `return_image: false`.

## Код

| Инструмент | Аргументы |
|---|---|
| `code_glob` | `pattern` (glob: `phase3/**/*.py`, `**/*.py` или абсолютный путь из ответа); `content=false`, `start=1`, `end=null` (до 300 строк), `symbol=""`, `outline=true`, `context=2`, `limit=20`, `exclude`, `sort=path\|mtime\|size`, `all_matches=false`, `outline_depth=0`. Возвращает `root/base/path/abs_path`, `sha256`, outline, при `symbol` — определение с декораторами |
| `code_audit` | `pattern`, `glob="**/*"`, `regex=false`, `context=1`, `symbols_only=false`, `limit=50`, `files_limit=200`, `hashes=true`, `case_sensitive=false`, `whole_word=false`, `fixed_string=false`, `max_hits_per_file=0`, `count_only=false`. Возвращает `abs_path`, строку до/после, SHA-256 и блок `audit` со счётчиками |
| `code_tree` | `path=""`, `depth=2` (1–10), `limit=200` (1–2000); дерево каталогов внутри `CODE_ROOTS`, секретные каталоги скрыты |
| `code_references` | `symbol`, `glob="**/*"`, `context=1`, `limit=50`, `files_limit=200`; whole-word поиск с учётом регистра |
| `code_git` | `action=log\|diff\|blame`, `path=""`, `limit=20`, `ref=""`, `staged=false`, `start=1`, `end=0`; read-only git внутри `CODE_ROOTS`, `ref` не может начинаться с `-` |

`whoami` возвращает `code_root_paths`: имя корня → абсолютный путь. Рабочий порядок: `code_tree` / `code_audit(..., symbols_only=true)` / `code_references` найти definition или использование, затем `code_glob(symbol=..., content=true)` прочитать его; `code_git` — история и авторство строк. Доступ только для пользователей из `CODE_ACCESS_USERS`. Песочница: `realpath` внутри `CODE_ROOTS`, `.env` и секреты запрещены. Чат скрывает `code_*`.

## S-слой (навыки и эпизоды)

| Инструмент | Аргументы |
|---|---|
| `skill_list` | `state=""` (`active\|candidate\|deprecated`, пусто — все), `limit=50` (1–200) |
| `skill_read` | `name`; `task_id=""`, `applied=true` — отметить применение в эпизоде/реестре; `applied=false` — только чтение |
| `skill_detail` | `name` — счётчики, ворота, `pending`-версия, сигналы, сверка workspace с реестром |
| `skill_write` | `name`, `description` (>=10 символов), `body`; создаёт/обновляет файл навыка, запись в ledger обновляется как кандидат без автопродвижения |
| `skill_revise` | `name`, `body`, `description=""`, `reason=""`; новая версия активного навыка через `pending` до прохождения ворот |
| `skill_rollback` | `name`, `version=-1` (`-1` предыдущая, `-2` перед ней, `0` самая старая); откат файла из `.history` + синхронизация ledger |
| `skill_signal` | `name`, `ok`, `source=user\|test\|eval\|tool_result\|document\|env\|model`, `note=""`, `episode_id=""`, `partial=false`; `model`/`self` не продвигает; повтор по `episode_id` → `duplicate_signal`; `partial` — вес 0.5 без `strong_success` |
| `selfdev_episodes` | `limit=20` (1–200); эпизоды, сводка навыков, статистика |
| `selfdev_cycle` | `min_count=2` (1–10), `limit=5` (1–20); виток импульсы → observe/promote/revise/demote |

## MCP-токены

| Инструмент | Аргументы / права |
|---|---|
| `mcp_issue_token` | `user_id=""`; свой ключ — любой, за другого — администратор; значение показывается один раз |
| `mcp_rotate_token` | `user_id=""`; отзываются все БД-ключи пользователя, выпускается новый; ключ владельца из env не меняется |
| `mcp_revoke_token` | `user_id=""`, `token_fingerprint=""` (пусто — все БД-ключи пользователя) |
| `mcp_list_tokens` | `user_id=""`; список без значений, свой или (админ) другого пользователя |

## Служебные

| Инструмент | Аргументы |
|---|---|
| `activity_recent` | `limit=30` (1–200) |
| `pulsenet_metrics` | `window_hours=0` (0–8760), `limit=5000` (1–20000); скорость инструментов и `speed.generation`, качество памяти/мыслей/эпизодов/навыков, `intelligence` 0–100 и `missing` |
| `pulsenet_record_generation` | `model=""`, `elapsed_ms` (обязательно, >0), `tokens_out=0`, `reasoning_tokens=0`, `ttft_ms=0`, `chars=0`, `estimated=false`, `source="client"`, `ok=true`; только числа, без промпта/ответа; профили `agent`/`maintainer`/`all` |
| `pulsenet_guide` | `topic=""` — полный справочник или раздел `tools\|web\|code\|memory\|task\|workflow\|state\|profile\|metrics` |
| `whoami` | без аргументов; возвращает `tool_profile`, `tools_count`, `code_root_paths` |

`MCP_TOOL_PROFILE=all|core|agent|maintainer|admin` и `MCP_USER_TOOL_PROFILES=user=profile,...` сужают `tools/list` и запрещают вызовы вне профиля. `ctx` в аргументах нет: OpenCode передаёт ID сессии в `_meta["ai.opencode/sessionID"]`.
