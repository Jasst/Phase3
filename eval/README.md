# Измерение гейтов брифа

Здесь только инструменты. Результаты пишутся в `eval/results/` и не заменяют приёмку на ваших данных.

## G2: recall LSH-кандидатов (порог 0.90)

    python eval/eval_g2.py                                       # синтетика, офлайн
    python eval/eval_g2.py --encoder openai --url http://127.0.0.1:8091/v1 --dim 1024

## G3: F1 экстракции фактов (порог 0.80)

1. Соберите набор `eval/gold.jsonl`: 100 реплик, в каждой ожидаемые факты в формате `{"s","r","o"}`.
   Шаблон — `gold_example.jsonl`. Размечайте по тем же правилам, по которым извлекает модель:
   «я» заменяйте на имя из `TRIPLEX_USER_NAME`.
2. Запустите:

       python eval/eval_g3.py --gold eval/gold.jsonl --url http://127.0.0.1:8080/v1 --model <имя модели>

Связывание сущностей (acc ≥ 0.90) не покрыто: для него нужна отдельная разметка идентичности сущностей.

## Замороженный eval агента (метрики SELFDEV §8)

`eval/agent_tasks.jsonl` — 50 детерминированных задач без сети и LLM: 16 графовых `think`,
8 `recall`, 4 проверки `evidence`, 4 диагностики памяти и 18 задач по коду на временном
мини-репозитории. `eval/agent_eval.py` прогоняет их на локальных `TriplexMemory` + `HashEncoder`,
`ThoughtLog`, `EpisodeStore`, `SkillLedger` и `CodeAccess`, пишет вызовы в `MetricsLog` и считает:

- `task_success` — доля задач, где ответ содержит ожидаемый факт/проверку;
- `retrieval_top5_hit_rate` — насколько высоко `triplex_think`/`recall` подняли нужный факт;
- `tool_error_rate`, `time_to_answer` (среднее/p50/p95/max), `skill_reuse_rate`;
- `regression_rate` — доля упавших задач из baseline (без `--baseline` — доля провалов
  относительно замороженных ожиданий набора);
- `self_reinforcement_ratio`, `brier`, скорость (`latency_ms`, `latency_score`,
  `chars_per_sec`, `tokens_per_sec`; токены без LLM — оценка по длине ответа, что указано в отчёте);
- `intelligence` — операционный индекс 0–100 из `pulsenet.metrics.collect_report`; отсутствующие
  компоненты перечислены в `missing` и не заменяются нулями.

Запуск:

    python eval/agent_eval.py
    python eval/agent_eval.py --out eval/results/agent_base.json
    python eval/agent_eval.py --baseline eval/results/agent_base.json

Набор заморожен: при изменении кода сравнивайте `task_success` и `regression_rate` с baseline.
Это операционные метрики, а не IQ модели; `self_reinforcement_ratio > 0.5` — сигнал остановить цикл.
