# Архитектура AI Dev Pipeline

## Слои

```
CLI (main.py)
   │  аргументы, resume, approve/reject
   ▼
Граф (graph.py) ── StateGraph + SqliteSaver (checkpoint по thread_id)
   │
   ├── агенты (agents.py) ── LLM через config.get_llm(role) ── RouterAI
   │      └── with_structured_output(Pydantic-схема) — без парсинга markdown
   ├── состояние (state.py) ── AgentState (TypedDict, частичные обновления)
   └── GitHub (git_integration.py) ── Issue, комментарии, ветка, PR
```

## Почему документы раньше кода

Первый круг даёт ТЗ и архитектуру, которые человек читает **до** появления кода. Это дешевле:
ошибка в формулировке правится меткой `rejected` и повторным кругом аналитика, а не переписыванием
реализации.

## Циклы и предохранители

| Цикл | Условие выхода | Лимит |
|---|---|---|
| аналитик ⇄ архитектор | `review_consensus = true` | `MAX_ANALYSIS_LOOPS` |
| разработчик ⇄ тестировщик | `tests_passed = true` | `MAX_DEV_LOOPS` |

При достижении лимита граф **не падает**, а идёт дальше с предупреждением в логе — человек увидит
проблему в отчёте.

## Человек в контуре

1. `prepare_approval` собирает пакет документов и публикует его комментарием в Issue.
2. `human_approval` вызывает `interrupt()` — процесс можно закрыть.
3. Решение подкладывается в состояние через `graph.update_state(cfg, {...})`:
   из меток Issue (`approved` / `rejected`) или из флагов CLI.
4. `--resume <task_id>` продолжает выполнение с той же точки.

## Исполнение тестов

`_run_pytest()`:

1. проверяет каждый путь через `_safe_relpath()`;
2. пишет файлы кода и тестов в свежий `tempfile.mkdtemp()`;
3. запускает `python -m pytest -q --tb=short` с `timeout=180`;
4. возвращает `(passed, лог)`, лог уходит разработчику как инструкция по починке.

## Расширение

* **Новая роль** — функция-узел в `agents.py` + `add_node` в `graph.py` + модель в `config.MODELS`.
* **Другой трекер** — заменить `git_integration.py`, сохранив контракт функций.
* **Другая память** — заменить `SqliteSaver` на любой `BaseCheckpointSaver`.
