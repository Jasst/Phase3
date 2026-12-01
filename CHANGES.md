## Раунд самоулучшения: ворота фактов, актуальность импульсов, пересмотр навыков

Коротко: факты, импульсы и навыки теперь проверяются перед записью и продвижением; навыки получают уроки и пересматриваются через новые применения; виток цикла запускается в окне импульсов.

- **Ворота фактов** (`triplex/noise.py` → `fact_gate_reason`, подключено в `memory.ingest` и `memory.assert_triple`): отказ с `rejected_gate` и причиной — `low_confidence` (<0.35), `overlong_subject` (>60), `overlong_object` (>100), `self_loop`, `empty_relation`, `empty_entity`. Раньше факт с уверенностью 0.2 или субъектом-предложением записывался в журнал.
- **Импульсы** (`triplex/thoughts.py` → `impulse_candidates`): путь с отозванным или закрытым фактом не даёт подтверждений (`freshness`, `stale_rows`) — это и была протечка; вес подтверждения затухает вдвое каждые 7 дней; `path_texts` отдают текущий текст фактов, а не снимок id; скилл-кандидат требует `freshness == 1.0`. Подключено в `unified_mcp/server.py`, `tools.py`, `app.py`.
- **Жизненность фактов** (`triplex/memory.py`): `fact_is_live(fid)` и `fact_text(fid)`.
- **Навыки** (`selfdev/skills.py`): неудачи с причиной сохраняются в `lessons`; `revise()` создаёт `pending`-версию, которая проверяется только на применениях после пересмотра (`promote_pending`); `discard_pending()`; `cycle()` — импульсы → кандидаты → ворота → пересмотры → откат при двух провалах подряд. Сводка показывает `pending_revision` и `lessons`.
- **Виток** (`app.py`): `ledger.cycle([])` вызывается в окне импульсов (раз в 120 с), продвижение только через ворота.
- **Скилл triplex-mcp** (`.opencode/skills/triplex-mcp/`): описаны коды отказов ворот, чтение импульсов (`freshness`, `path_texts`) и поток уроков/пересмотра; убраны устаревшие числа инструментов.
- **Тесты**: `tests/test_self_improvement.py` (15 тестов). Всего 495 проходят; 3 падения `test_tts_xtts` — отсутствует необязательная библиотека `transformers`, не связано с правками.

Известные ограничения: ворота не понимают смысл и не отсекут связное, но бессмысленное утверждение с короткими сущностями; пересмотр навыка не выставлен как MCP-инструмент.

# Изменения

## Автономность агента и MCP

- `pulsenet-unified` version `1.0.0` → `2.1.0`, синхронно с `code.TOOL_VERSION`.
- Добавлены `triplex_task_begin` / `triplex_task_end`: `task_id`, `thought_id`, `context`, `open_questions`,
  `conflicts`, `alternatives`; завершение с `outcome`, `signal`, `verified`, `verdicts`, `facts`, `supersede`,
  `retract`, `triplex_check`. Самообучение только по внешнему `signal`; facts/supersede/retract требуют
  `verified=true`; I1 `doc_id+span` сохранён; `signal=model` не публикует.
- `_err` теперь возвращает `code`, `retryable`, `conflict`, `details`.
- `@audit` добавлен к `triplex_define_relation` и `triplex_consolidate`.
- `triplex_impulses` больше не ссылается на `note_write`/`skill_write`, которых нет в `pulsenet-unified`.
- `ActivityLog` редактирует секреты (`Bearer`, `sk-`, `password`, `token`, `api_key`, `secret`, `mcp_token.key`).
- Индексация чата: один ingest на чат/роль вместо одного ingest на сообщение; границы реплик сохраняются
  разделителем `---`; исправлен `test_stability::test_messages_are_batched_into_one_ingest_per_chat`.
- docs/MCP.md и `.opencode/skills/triplex-mcp/references/tool-signatures.md` синхронизированы: 35 инструментов.

## Инструменты чтения кода MCP

- Вместо `code_list`, `code_read`, `code_search` осталось два инструмента: `code_glob` и `code_audit`.
  Меньше вызовов: glob сразу отдаёт полные пути, outline и нужную функцию по `symbol`.
- `code_audit` добавил проверяемость: `abs_path`, контекст до/после, `files_scanned/files_truncated/hits/truncated`
  и SHA-256 файлов с совпадениями; `symbols_only` ищет определения по AST/regex-разметке.
- `whoami` теперь возвращает `code_root_paths` (имена корней → абсолютные пути), а `pulsenet_guide` — `code_workflow`.
- Абсолютный путь из ответа `code_glob` принимается обратно в `pattern` — агент не угадывает `root/subdir`.

### v2.1.0 — граница чтения и честные счётчики

- `DENY_NAME` больше не содержит generic `token`: `tests/test_triplex_tokens.py` теперь виден
  (79 проектных `.py` вместо 78). Секреты маскируются точными шаблонами.
- Добавлен `DENY_DIRS`: `data`, `data_unified`, `logs`, `__pycache__` и служебные каталоги
  закрыты по точному имени компонента. Личные заметки и навыки из `data_unified/` больше не
  попадают в «чтение кода» (было 19 `.md` из `data_unified`).
- Расширен whitelist текстовых форматов: `.conf`, `.jsonl`, `.svg`, `.pyi`, `.vue`, `.example`.
  Логи и бинарные данные по-прежнему не отдаются.
- `code_glob` отдаёт `matched_total` — число совпадений до `limit`; `matched` остался числом
  возвращённых файлов. `code_audit.truncated` теперь истинен только при реальном хвосте хитов.
- `docs/MCP.md`: 34 → 33 инструмента (совпадает с живым каталогом), описана граница чтения.
- Новый `tests/test_tool_manifest.py` сверяет число инструментов в docs с `@mcp.tool()` в коде.

## Исправления памяти

- **Прямая запись не минует ядро.** `triplex_assert` теперь идёт через `TriplexMemory.assert_triple`:
  связывание сущностей, нормализация отношения, конфликты functional, индекс поиска и блокировка.
  Раньше факт не находился поиском до перезапуска и сохранял субъект как сырую строку.
- **Дубликаты.** Повторное утверждение `(s, r, o)` подтверждает существующий факт
  (источник в `corroborations`, уверенность +0.05, не выше 0.95), а не создаёт копию. Инвариант I7
  теперь выполняется и для разных документов.
- **Индекс.** `VectorIndex` растёт буфером с удвоением ёмкости. 8 000 векторов: было 10.8 с, стало 0.08 с.
- **Чтение.** Карта чанков и граф смежности кэшируются и пересобираются только при изменении состава
  фактов. Обращения (`access`) пишутся без fsync: поиск больше не блокирует диск.
- **«Сон».** Гейт проверяется на отложенной выборке старых фактов, не участвующих в обучении.
  Принятые консолидации записываются в `sleep_log.jsonl`; повторно факты в обучение не попадают.
  Отклонённый адаптер ничего не меняет.
- **Токены.** Предупреждение, если шифровальный ключ лежит рядом с `tokens.sqlite`.

### Фильтрация `open_questions` (2026-11-29)

- `pulsenet/triplex/activation.py`: открытый вопрос теперь требует источник с `doc_id` и
  уверенность ≥ `min_confidence` (по умолчанию 0.7); отсечённые бюджетом звенья сверх того
  должны набрать ≥ 0.45 от лучшей активации. Раньше в вопросы попадал любой шум из шареной памяти.
- `pulsenet/triplex/memory.py`: вопросы из мысли дедуплицируются, проходят фильтр пересечения
  с `query`/`goal` и ограничиваются `open_questions_limit=5`. `triplex_search` получил параметры
  `open_questions_limit` (0–10) и `min_confidence` (0–1), по умолчанию 5 и 0.7.
- `pulsenet/triplex/thoughts.py`: след мысли тоже хранит не более 5 вопросов.
- Новые тесты в `tests/test_phase4_v2.py` и `tests/test_tool_manifest.py`; сигнатура обновлена
  в `.opencode/skills/triplex-mcp/references/tool-signatures.md`.

## Тесты

Добавлен `tests/test_memory_fixes.py` (18 тестов). Полный набор: 330 пройдено, 3 падают
из-за отсутствующего `transformers` для XTTS в окружении (то же было и до изменений).
