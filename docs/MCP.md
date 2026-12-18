# MCP-сервер pulsenet-unified

Единый MCP-сервер проекта: память, идентичность, общее ядро, поиск в интернете, генерация
изображений, чтение кода. Пакет `pulsenet/unified_mcp/`.

    python -m pulsenet.unified_mcp serve      # по умолчанию 127.0.0.1:8010, путь /mcp

Команду запускайте из **корня репозитория**: `python -m pulsenet.unified_mcp` и загрузка `.env` рассчитывают на текущую папку.

Транспорт: Streamable HTTP, без состояния, ответы в JSON. Протокол — официальный SDK `mcp` (версия 1.x).
Это единственный MCP-сервер проекта: чат приложения и внешние агенты работают с одним и тем же хранилищем.

### Отдельный запуск (без веб-приложения)

    run_mcp.bat                  # MCP + вспомогательные Docker (SearXNG) и EasyDiffusion
    run_mcp.bat start --no-deps  # только MCP
    run_mcp.bat status
    run_mcp.bat stop             # остановить только MCP; веб-приложение и другие процессы не трогаются

Скрипт запускает тот же сервер `python -m pulsenet.unified_mcp serve` с тем же `.env` и `PULSENET_DATA_DIR`,
поэтому каталог инструментов, хранилище `data_unified` и токены не отличаются от запуска через
`run_server.bat`. Веб-приложение для работы MCP не нужно; веб-чат, наоборот, без MCP теряет память и
MCP-инструменты. Отличия только в зависимостях: LM Studio не запускается скриптом (в MCP используется уже
загруженная модель чата; эмбеддер MCP поднимает на CPU сам), а без `--no-deps` поднимаются SearXNG и
EasyDiffusion, иначе `web_search` уходит на DuckDuckGo, а `image_generate` — на Pollinations. Без
доступного LM Studio `triplex_ingest` сохраняет документ без фактов, а поиск использует офлайн-хеш-эмбеддер.
Токен владельца `owner` — `PULSENET_MCP_TOKEN` из `.env`; ключи пользователей (`chat`, `u1`, …) читаются из
`data_unified/tokens.sqlite` и продолжают работать без запущенного веб-приложения.

## Настройка

Переменные из `.env` (значения по умолчанию в скобках):

| Переменная | Назначение |
|---|---|
| `PULSENET_UNIFIED_HOST`, `PULSENET_UNIFIED_PORT` | адрес сервера (`127.0.0.1`, `8010`) |
| `PULSENET_DATA_DIR` | папка данных; веб-сервер и MCP должны использовать одну и ту же (`data_unified`) |
| `PULSENET_MCP_TOKEN` | токен владельца |
| `MCP_OWNER_ID` | имя владельца (`owner`) |
| `MCP_ADMIN_USERS` | кто меняет общее ядро (через запятую) |
| `MCP_ALLOWED_HOSTS` | принимаемые значения заголовка Host; для домена через nginx добавьте его сюда |
| `MCP_ALLOWED_ORIGINS` | принимаемые значения заголовка Origin, если клиент его шлёт |
| `MCP_MEMORY_SCOPE` | `per_user` — личная память на каждого `user_id` + отдельная глобальная; `shared` — legacy-режим одной глобальной памяти для всех (`per_user`) |
| `MCP_TOKEN_SECRET` | секрет шифрования токенов; без него сервер создаёт `mcp_token.key` рядом с данными |
| `CODE_ACCESS_USERS` | кто читает код; пусто — никому |
| `CODE_ROOTS` | корни для чтения кода в виде `имя=путь`, несколько через `;` |
| `IDENTITY_MIN_DAYS` | сколько дней должна держаться формулировка личности (`2`) |
| `CORE_MIN_INTERVAL_HOURS` | минимальный интервал между изменениями общего ядра (`24`) |
| `SEARCH_BACKENDS_ORDER` | порядок поиска, побеждает первый с результатами (`searxng,ddg`) |
| `SEARXNG_URL` | адрес SearXNG, например `http://127.0.0.1:8080` |
| `SEARCH_TIME_BUDGET` | секунд на один поиск (`15`) |
| `WEB_CACHE_TTL` | срок кэша `web_fetch` в секундах (`600`) |
| `IMAGE_BACKENDS_ORDER` | порядок генерации изображений (`easydiffusion,pollinations`) |
| `IMAGE_OUTPUT_DIR` | папка картинок; по умолчанию **не** привязана к `PULSENET_DATA_DIR` |
| `IMAGE_INLINE_MAX_BYTES` | порог встроенной картинки в ответе (`1500000`) |
| `EASYDIFFUSION_*` | параметры локального рендера (адрес, число шагов и др.) |
| `BLOCKCOIN_PATH` | необязательно: путь к проекту, из которого подключается глубокий поиск |

Для чата в `.env` задайте `PULSENET_MEMORY=mcp`, `PULSENET_MCP_URL` (по умолчанию
`http://127.0.0.1:8010/mcp`) и `PULSENET_CHAT_MCP_TOKEN` — токен пользователя `chat`.
В мультипользовательском веб-чате ключ выбирается по web `user_id`: сохранённый ключ пользователя из
`tokens.sqlite` имеет приоритет; `PULSENET_CHAT_MCP_TOKENS=u1=...;u2=...` задаёт ключи явно;
`PULSENET_CHAT_MCP_TOKEN_AUTO=1` выдаёт отдельный ключ каждому `user_id`; `PULSENET_CHAT_MCP_TOKEN`
остаётся fallback. Ключ не передаётся модели и не публикуется.
Экстракция фактов идёт дольше обычных вызовов: для неё используется отдельный таймаут
`PULSENET_MCP_INGEST_TIMEOUT` (по умолчанию 180 с), остальные MCP-вызовы по-прежнему
ограничены 30 с.

## Токены

- **Владелец** — `PULSENET_MCP_TOKEN` из `.env`. Чтобы сменить, задайте новое значение и перезапустите
  сервер. Команда `rotate owner` не работает: токен владельца в базу не пишется.
- **Остальные пользователи** — токены в базе `tokens.sqlite`. Хеш хранится всегда; при заданном
  `MCP_TOKEN_SECRET` (иначе сгенерированный `mcp_token.key`) токен хранится зашифрованным и может
  быть показан через `active()` / Настройки.
- **Один пользователь — отдельные ключи для разных ИИ.** `user_id` определяет память, ключ — только
  аутентификацию. Обычный пользователь может создать свой ключ через `mcp_issue_token` или веб-настройки
  без администратора. Администратор (`MCP_ADMIN_USERS`) может выпустить/повернуть/отозвать ключ за другого
  пользователя и посмотреть список без значений. Новый ключ возвращается один раз. `mcp_rotate_token`
  отзывает все БД-ключи пользователя; `mcp_revoke_token(token_fingerprint=...)` отзывает один.
- **Администратор остаётся отдельным.** `PULSENET_MCP_TOKEN` — ключ владельца `MCP_OWNER_ID`;
  админские права не даются ключом и не выдаются обычному пользователю. Для администратора укажите его
  `user_id` в `MCP_ADMIN_USERS`, перезапустите сервер и выпустите ему ключ. Права на общее ядро и управление
  чужими ключами проверяются по этому списку. Ключ владельца из env нельзя отозвать через MCP; меняется
  `PULSENET_MCP_TOKEN` + рестарт.

Команды (запускаются из **корня репозитория** с тем же `PULSENET_DATA_DIR`, что у сервера):

    python -m pulsenet.unified_mcp issue-token <имя>   # выпустить; значение показывается один раз
    python -m pulsenet.unified_mcp rotate <имя>        # заменить; старый токен перестаёт работать сразу
    python -m pulsenet.unified_mcp revoke <имя>        # отозвать без замены
    python -m pulsenet.unified_mcp list-tokens         # кто, когда, активен ли; значения не видны

Без `MCP_TOKEN_SECRET` потерянный токен восстановить нельзя — выпустите новый через `rotate`.
С заданным секретом текущий токен можно получить из Настроек.

## Подключение клиентов

**OpenCode V2.** Конфиг может быть пользовательским (`~/.config/opencode/opencode.json(c)`) или
project-local (`opencode.json(c)` / `.opencode/opencode.json(c)`). В этом репозитории файла конфига
нет: это настройка клиента, а не часть проекта.

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "pulsenet-unified": {
        "type": "remote",
        "url": "http://127.0.0.1:8010/mcp",
        "oauth": false,
        "headers": {
          "Authorization": "Bearer {env:PULSENET_MCP_TOKEN}"
        }
      }
    }
  }
}
```

`{env:NAME}` требует, чтобы переменная была в окружении OpenCode; вместо неё можно использовать
`{file:path}` с файлом, содержащим только токен. Поле `enabled` в V2 не используется — для отключения
есть `disabled: true`. Не подключайте один и тот же сервер дважды под разными именами: это удваивает
каталог инструментов.

**Клиенты только с stdio** (например, Claude Desktop) подключаются через мост `mcp-remote`
(нужен Node.js). В настройках клиента укажите команду `npx mcp-remote http://127.0.0.1:8010/mcp`
и заголовок `Authorization: Bearer <токен>`.

**Через nginx.** `nginx.conf` проксирует `/mcp` и `/mcp/` на сервер 8010 с `proxy_buffering off`.
Заголовок `Authorization` не сбрасывается. Домен добавьте в `MCP_ALLOWED_HOSTS`, при необходимости
Origin — в `MCP_ALLOWED_ORIGINS`. Раздача `/images/` проксируется отдельно.

**Проверка.** Вызов `tools/list` с токеном должен вернуть 50 инструментов:

    curl -s -X POST http://127.0.0.1:8010/mcp \
      -H "Authorization: Bearer <токен>" -H "Content-Type: application/json" \
      -H "Accept: application/json, text/event-stream" \
      -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

## Инструменты (50)

У каждого инструмента есть MCP-аннотации `readOnlyHint`, `destructiveHint`, `openWorldHint`.
Клиентам стоит считать `readOnlyHint=false` действием, `destructiveHint=true` действием, которое
трудно откатить, а `openWorldHint=true` обращением во внешний мир. `pulsenet_guide` возвращает
`tool_policy` (`read` / `write` / `external`) и `agent_loop` — рекомендуемый цикл вызовов:
цель → параллельные чтения → один проверенный вызов → решение после результата → итог только
по реально полученным `fact_id`/`doc_id`/URL. Утверждайте, что действие выполнено, только если
инструмент вернул `status=ok`. Не повторяйте тот же вызов без нового аргумента. Аргументы
проверяются по схеме; клиентам PulseNet ошибка возвращается короткой подсказкой, что исправить.

**Память (`triplex_*`)**

| Инструмент | Что делает |
|---|---|
| `triplex_ingest` | сохранить текст как документ и извлечь факты; возвращает `doc_id` |
| `triplex_search` | гибридный поиск; возвращает факты, фрагменты и готовый `context`; `memory=personal|global`; `min_fact_confidence=0.35` (0 — без фильтра) и `suppress_near_duplicates=true` убирают шум и парафразы |
| `triplex_brief` | компактный пакет контекста под задачу за один вызов: факты без дублей, конфликты, пробелы, похожие прошлые эпизоды, навыки, `next_steps`; бюджет `budget_chars` (800–16000) |
| `triplex_associations` | соседние факты сущностей фокуса: `fact_ids`, `limit`; возвращает `fact_id`, `text`, `weight` — контекст для голоса, а не доказательство |
| `triplex_think` | пустить импульс по графу; возвращает `path`, `paths`, `alternatives`, `open_questions`, `streams`/`stream_steps` (диагностика потоков), `thought_id`; есть `parent_thought_id` |
| `triplex_feedback` | подкрепить/ослабить путь: `fact_ids` из `thought.path`, `valence`, `thought_id`; или `verdicts=[{fact_id, valence, reason}]` + `outcome` |
| `triplex_task_begin` | начать задачу: `query`, `goal`, `k`, `as_of`, `include_archived`, `remember_thought`; возвращает `task_id/episode_id`, `thought_id`, `context`, `facts`, `chunks`, `open_questions`, `conflicts`, `alternatives`, `skills_hint`, `similar_episodes` (похожие прошлые задачи с исходом) |
| `triplex_task_end` | завершить задачу: `task_id/episode_id`, `thought_id`, `outcome=success|partial|failed`, `signal=user|test|eval|tool_result|document|model`, `verified`, `facts`, `verdicts`, `overall_valence`, `supersede`, `retract`, `skills_used`, `note`; feedback + assert/supersede/retract + check; пишет эпизод/сигнал, применяет сигнал к навыкам и запускает цикл S-слоя; самооценка модели не продвигает навыки; I1 `doc_id+span` обязателен |
| `triplex_thoughts` | история мыслей: `limit`, фильтр `goal`; мысли переживают перезапуск |
| `triplex_reflect` | разбор мысли по `thought_id`: все пути, альтернативы, открытые вопросы, обратная связь |
| `triplex_impulses` | автономные мысли: дистиллят принятых импульсов в кандидаты `note`/`skill_candidate` с источником; сервер ничего не публикует сам; `note_write`/`skill_write` в этом MCP не выставлены |
| `triplex_speak` | голос графа: `query`, `goal`, `model`, `limit`, `include_impulses`, `min_confirmed` (сколько импульсов с ≥2 подтверждениями требовать); мысль + импульсы → `text` со ссылками на `fact_id`, структура `narrative`, `evidence`, `readiness`. Цитаты проверяются по пакету; при нехватке данных — `status=insufficient`, при отказе LLM — `template`. Ничего не публикует: показ и TTS решает клиент |
| `triplex_query` | действующие факты на момент `as_of`; `memory=personal|global` |
| `triplex_facts` | список действующих фактов с полем `agent` (кто записал); `memory=personal|global` |
| `triplex_graph` | узлы и связи памяти (карта); при живом следе мысли — `path`, `paths`, `alternatives`, `subgoals`, `open_fact_ids`, `conflicts` |
| `triplex_assert` | записать факт; нужны `doc_id` и `span=[start,end]` из `triplex_ingest` |
| `triplex_supersede` | заменить факт новым; обязательны `valid_from`, `doc_id`, `span` |
| `triplex_retract` | отозвать (запись остаётся) |
| `triplex_confirm` | подтвердить или опровергнуть уже записанный факт (`fact_id`, `yes`) |
| `triplex_link` | привязать написание к существующей сущности |
| `triplex_define_relation` | онтология: синонимы, функциональность, срок затухания |
| `triplex_stats` | счётчики |
| `triplex_health` | диагностика качества памяти: дубли, отношения-предложения, низкая уверенность, хабы, эпизоды и навыки; ничего не меняет |
| `triplex_check` | проверка инвариантов журнала |
| `triplex_consolidate` | «Сон», сухой прогон: без обучения; `memory=personal|global` |
| `triplex_distill` | явная дистилляция выбранных фактов в `memory=global`; `dry_run=true` по умолчанию; исходные документы не публикуются |

Подробности фазы 4 — в `docs/PHASE4.md`.


**S-слой (навыки/эпизоды, замкнутый контур)**

| Инструмент | Что делает |
|---|---|
| `skill_list(state, limit)` | список навыков (`active`/`candidate`/`deprecated`) |
| `skill_read(name, task_id="")` | прочитать навык; при `task_id` отмечает использование в эпизоде/реестре |
| `skill_write(name, description, body)` | создать/обновить навык в workspace (процедура), регистрирует кандидата без автопродвижения |
| `skill_signal(name, ok, source, note, episode_id="")` | внешний сигнал по навыку; `model/self` не продвигает |
| `selfdev_episodes(limit)` | последние эпизоды + статистика (Brier, self-reinforcement, исходы) + сводка навыков |
| `selfdev_cycle(min_count, limit)` | явный виток: импульсы -> observe/promote/revise/demote по воротам |

**MCP-токены**

| Инструмент | Кто может | Что делает |
|---|---|---|
| `mcp_issue_token(user_id="")` | свой ключ — любой пользователь; за другого — админ | создать отдельный ключ; значение один раз |
| `mcp_rotate_token(user_id="")` | свой — любой; чужой — админ | отозвать все БД-ключи и выпустить новый |
| `mcp_revoke_token(user_id="", token_fingerprint="")` | свой — любой; чужой — админ | отозвать один/все БД-ключи |
| `mcp_list_tokens(user_id="")` | свой — любой; чужой — админ | список без значений ключей |

**Идентичность и общее ядро**

| Инструмент | Что делает |
|---|---|
| `identity_propose` | предложить формулировку о себе; нужна цитата из памяти |
| `identity_commit` | принять предложение (после `IDENTITY_MIN_DAYS` дней) |
| `identity_chain` | история формулировок |
| `core_get` | общее ядро (читают все) |
| `core_propose`, `core_commit` | изменить ядро — только администраторы (`MCP_ADMIN_USERS`) |

**Интернет:** `web_search` (`query` **или** `queries`, до 4 запросов, `max_results` 1–10), `web_fetch`
(только публичные http(s) без редиректов; защита от SSRF). Результаты кэшируются на `WEB_CACHE_TTL` секунд.

**Изображения:** `image_generate` — параметры: `prompt`, `seed`, `steps` (1–60), `width`/`height`
(64–1536, кратно 8), `cfg_scale` (1–30), `sampler`, `negative_prompt`, `backends`, `return_image`.
Бэкенды перебираются по порядку, побеждает первый успешный. PNG сохраняется в
`IMAGE_OUTPUT_DIR/<пользователь>/`, рядом лежит `.json` с параметрами. Ответ содержит картинку и JSON
с метаданными (`status`, `backend`, `file_path`, `url`, `seed`, `attempts`). Если
`return_image: false` или файл больше `IMAGE_INLINE_MAX_BYTES` — только JSON.

**Код:** два инструмента вместо трёх старых (`code_list`, `code_read`, `code_search` удалены).

| Инструмент | Что делает |
|---|---|
| `code_glob(pattern, content, start, end, symbol, outline, context, limit)` | glob по `CODE_ROOTS`; возвращает `base`, `abs_path`, SHA-256, outline и при необходимости пронумерованный фрагмент или определение функции/класса по `symbol` (вместе с декораторами). Префикс именем корня (`phase3/...`) сужает поиск; абсолютный путь из ответа принимается обратно. По умолчанию до 20 файлов, фрагмент до 300 строк. |
| `code_audit(pattern, glob, regex, context, symbols_only, limit, files_limit, hashes)` | проверяемый поиск: полные пути, строки до/после, счётчики `files_scanned/files_truncated/hits/truncated`, SHA-256 файлов с совпадениями. `symbols_only=true` ищет по именам определений из AST/regex-разметки. |

Оба доступны только для `CODE_ACCESS_USERS`, только внутри `CODE_ROOTS`; `.env` и секреты запрещены.
`whoami` дополнительно возвращает `code_root_paths` — соответствие имени корня абсолютному пути.
`pulsenet_guide` содержит готовый `code_workflow`: `whoami → code_audit(symbols_only) → code_glob(symbol)`.

Граница чтения (v2.1.0):

- каталоги `data`, `data_unified`, `logs`, `__pycache__`, `.venv`, `.git`, `.idea`, `.opencode`,
  `.pytest_cache` закрыты по точному имени компонента пути — личные заметки и навыки из
  `data_unified/` **не** являются кодом и агентам через code-инструменты не отдаются;
- секреты маскируются по точным шаблонам (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*secret*`,
  `*passw*`, `*credential*`, `tokens.sqlite*`, `mcp_token.key`, `auth.db`). Подстрока `token`
  в обычном имени файла (`tests/test_triplex_tokens.py`) больше не блокируется;
- передаются только текстовые расширения из whitelist (включая `.conf`, `.jsonl`, `.svg`, `.pyi`,
  `.vue`, `.example`); файлы больше 200 КБ и логи не отдаются;
- `code_glob` вместе с `matched` (фактически возвращено) отдаёт `matched_total` — сколько файлов
  совпало до применения `limit`; `code_audit` ставит `truncated=true` только когда есть хиты
  сверх `limit`.

**Служебные:** `activity_recent(limit)` (журнал действий), `pulsenet_guide` (описание сервера и порядок работы;
вызывайте первым, если не уверены), `whoami`.

## Ошибки

- `401` — токен не передан, неверный или отозван.
- `403` — заголовок `Origin` не разрешён (`Invalid Origin header`).
- `421` — заголовок `Host` не разрешён: защита от DNS-rebinding в SDK MCP (`Misdirected Request`).
- `503` — `PULSENET_MCP_TOKEN` не задан, `/mcp` отключён.
- Ошибки логики (например, неизвестный `fact_id`) возвращаются как результат инструмента с `status: "error"`,
  а не как HTTP-ошибка.
- Если MCP недоступен, чат продолжает работу без памяти; индексация сообщений повторяет попытки.

## Ограничения

- SearXNG должен отдавать JSON: в `searxng/settings.yml` формат `json` уже включён.
  DuckDuckGo — запасной вариант, его разметка может меняться.
- Защита от SSRF проверяет адрес в момент запроса; подмену DNS между проверкой и загрузкой она не закрывает полностью.
- Эмбеддер по умолчанию — офлайн-хеш. Для смыслового поиска подключите модель (см. docs/MEMORY.md).
- Экстракция фактов идёт моделью, уже загруженной в чате (или переданной чатом явно). Сервер не
  вызывает `lms load` для LLM и не откатывается на `TRIPLEX_LLM_MODEL` после отказа чатовой модели:
  при пустом content документ сохраняется без фактов, а модель чата остаётся прежней.
- Первый ключ можно выпустить через веб-настройки, CLI на сервере или администратора.
- `MCP_MEMORY_SCOPE=per_user` (по умолчанию) — личная память по `user_id`; одна глобальная память отдельно в `data_unified/triplex`.
  Чтение глобальной: `memory=global`; запись: `triplex_distill(..., dry_run=false)`. `MCP_MEMORY_SCOPE=shared` — legacy-режим без личной изоляции.
- `/images/<user>/<file>.png` раздаётся без авторизации (middleware защищает только `/mcp`). Не публикуйте приватные картинки.
- `IMAGE_OUTPUT_DIR` по умолчанию не зависит от `PULSENET_DATA_DIR`; при смене каталога данных задайте его явно.
