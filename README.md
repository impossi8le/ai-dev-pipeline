# AI Dev Pipeline

**ИИ-конвейер разработки на LangGraph: задача → ТЗ → архитектура → код → тесты → PR, с обязательным аппрувом человека.**

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](#requirements)
[![LangGraph](https://img.shields.io/badge/LangGraph-StateGraph-1c3d5a)](https://langchain-ai.github.io/langgraph/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Пайплайн берёт задачу (текстом или GitHub Issue), прогоняет её через команду ИИ-ролей и останавливается
на утверждении человеком. Только после метки `approved` пишется код, реально запускаются тесты и
открывается Pull Request с отчётом.

---

## Зачем

Обычный «чат с моделью» выдаёт код, который никто не проверял. Здесь процесс разложен на роли и
контрольные точки:

* **документы раньше кода** — сначала ТЗ и архитектура, и только потом реализация;
* **два цикла с ограничителем** — аналитик ⇄ архитектор крутятся до консенсуса, разработчик ⇄ тестировщик —
  до зелёных тестов, но не бесконечно (`MAX_*_LOOPS`);
* **человек в контуре** — граф физически останавливается (`interrupt`) и ждёт метку в Issue;
* **тесты не на словах** — артефакты выкладываются во временный каталог и запускается `pytest`;
* **состояние переживает перезапуск** — `SqliteSaver`, продолжение по `thread_id`.

## Как это работает

```mermaid
flowchart TD
    START([Задача]) --> M[manager]
    M --> A[analyst]
    A --> AR[architect]
    AR --> RV[review]
    RV -->|нет консенсуса| A
    RV -->|консенсус / лимит| PA[prepare_approval]
    PA --> HA{{human_approval — INTERRUPT}}
    HA -->|rejected| A
    HA -->|approved| D[developer]
    D --> T[tester]
    T -->|тесты красные| D
    T -->|зелёные / лимит| O[devops]
    O --> FR[final_report]
    FR --> END([Отчёт + PR])
```

| Узел | Роль | Что делает |
|---|---|---|
| `manager` | ИИ-Руководитель | разбирает задачу, формулирует бизнес-требования |
| `analyst` | ИИ-Аналитик | пишет ТЗ, учитывает замечания человека |
| `architect` | ИИ-Архитектор | архитектура, план работ, фидбек аналитику |
| `review` | Валидатор | структурная проверка: требования == архитектура == план |
| `prepare_approval` | — | публикует пакет документов в Issue |
| `human_approval` | Человек | метка `approved` / `rejected` + комментарий |
| `developer` | ИИ-Разработчик | файлы кода в структурированном виде (Pydantic-схема) |
| `tester` | ИИ-Тестировщик | пишет тесты, они **реально исполняются** через `pytest` |
| `devops` | ИИ-DevOps | ветка, коммит, Pull Request, отчёт |

## Быстрый старт

```bash
git clone https://github.com/impossi8le/ai-dev-pipeline.git
cd ai-dev-pipeline

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env             # Windows: copy .env.example .env
# вписать ROUTERAI_API_KEY и, если нужен GitHub, GITHUB_TOKEN + GIT_REPO
```

Разовая задача без GitHub:

```bash
python main.py --task "Сделать CLI-утилиту, которая считает слова в markdown-файлах"
```

Работа через Issues (GitHub как дашборд процесса):

```bash
python main.py                    # взять самое старое открытое Issue с меткой ai-task
python main.py --resume GH-42     # продолжить после аппрува
python main.py --resume GH-42 --approve
python main.py --resume GH-42 --reject "Нужен ещё экспорт в CSV"
```

Конвейер останавливается на аппруве и печатает ТЗ с архитектурой в консоль (и в комментарий Issue).
Дальше либо метка `approved` в Issue + `--resume`, либо явные флаги `--approve` / `--reject`.

## Конфигурация

Всё через `.env` (шаблон — `.env.example`).

| Переменная | Назначение |
|---|---|
| `ROUTERAI_API_KEY`, `ROUTERAI_BASE_URL` | OpenAI-совместимый шлюз к моделям |
| `MODEL_MANAGER`, `MODEL_ANALYST`, `MODEL_ARCHITECT`, `MODEL_DEVELOPER`, `MODEL_TESTER`, `MODEL_DEVOPS` | модель на каждую роль |
| `GITHUB_TOKEN`, `GIT_REPO` | доступ к Issue и PR (формат `owner/repo`) |
| `GIT_LOCAL_PATH`, `GIT_BASE_BRANCH` | рабочая копия репозитория и базовая ветка |
| `GIT_TRIGGER_LABEL`, `GIT_APPROVED_LABEL` | метки входа в работу и аппрува |
| `MAX_ANALYSIS_LOOPS`, `MAX_DEV_LOOPS` | предохранители от бесконечных циклов |
| `GIT_POLL_INTERVAL` | период опроса Issue в ожидании решения |

Модели настраиваются по ролям: сильные — аналитику и архитектору, кодовая — разработчику,
дешёвая — тестировщику и DevOps.

## Структура

```
main.py                CLI: режимы запуска, resume, approve/reject
graph.py               сборка StateGraph, условные рёбра, лимиты циклов
agents.py              узлы-агенты, Pydantic-схемы ответов, запуск pytest
state.py               AgentState — общая «память» графа
config.py              настройки из окружения, LLM-клиент по роли
git_integration.py     Issue, комментарии, ветка, Pull Request
requirements.txt       зависимости
```

Подробности по устройству — в [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Безопасность

* **Path traversal** — `_safe_relpath()` отсекает `..` и абсолютные пути в артефактах модели;
  файлы с небезопасным путём не пишутся вообще.
* **Изоляция тестов** — код и тесты исполняются в `tempfile.mkdtemp()` с таймаутом, а не в рабочем каталоге.
* **Человек обязателен** — без аппрува код не производится.
* **Токены** — только из окружения, в репозиторий не попадают.

## Ограничения

* Качество результата ограничено моделью: конвейер дисциплинирует процесс, но не гарантирует корректность бизнес-логики.
* `pytest` запускается в песочнице без зависимостей проекта — тесты, требующие БД или сети, упадут.
* Артефакты Devops — простые (Dockerfile/CI-заготовки), без знания вашей инфраструктуры.
* Расчёт на один активный прогон на задачу: состояние привязано к `thread_id`.

## Лицензия

MIT — см. [LICENSE](LICENSE).
