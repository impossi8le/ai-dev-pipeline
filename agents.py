"""Узлы-агенты LangGraph.

Каждый узел — функция (AgentState) -> dict с частичным обновлением состояния.
Все вызовы LLM идут через get_llm(role), который ходит в RouterAI.
Для структурированных ответов (код, консенсус, тест-отчёты) используется
with_structured_output — надёжнее, чем парсинг markdown-фенсинга.

Тесты реально запускаются: код и тесты выкладываются во временный каталог
и выполняются `python -m pytest` в изолированном процессе.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

import config
from state import AgentState

log = logging.getLogger("pipeline.agents")


# --------------------------------------------------------------------------
# Структурированные схемы ответов LLM
# --------------------------------------------------------------------------

class ConsensusResult(BaseModel):
    reached: bool = Field(description="true, если требования, архитектура и план полностью согласованы")
    feedback: str = Field(description="Если не согласовано — конкретный список расхождений и что исправить")


class CodeBundle(BaseModel):
    files: dict[str, str] = Field(
        description="Относительный путь файла -> полное содержимое. Только безопасные пути внутри проекта."
    )


class TestBundle(BaseModel):
    test_files: dict[str, str] = Field(description="Относительный путь теста -> содержимое")
    reasoning: str = Field(description="Что покрывают тесты")


class TestAnalysis(BaseModel):
    passed: bool = Field(description="true, если все тесты зелёные")
    summary: str = Field(description="Короткое резюме результатов")
    fix_instructions: str = Field(description="Если упали — что именно чинить разработчику")


class ReviewVerdict(BaseModel):
    verdict: Literal["approved", "rejected"]
    comment: str


# --------------------------------------------------------------------------
# Утилиты
# --------------------------------------------------------------------------

def _invoke(role: str, system: str, user: str, temperature: float = 0.2):
    llm = config.get_llm(role, temperature=temperature)
    return llm.invoke([SystemMessage(content=system), HumanMessage(content=user)])


def _invoke_structured(role: str, schema, system: str, user: str, temperature: float = 0.1):
    llm = config.get_llm(role, temperature=temperature)
    return llm.with_structured_output(schema).invoke(
        [SystemMessage(content=system), HumanMessage(content=user)]
    )


def _trim(text: str | None, limit: int = 8000) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[:limit] + "\n... [усечено]"


def _msg(text: str) -> HumanMessage:
    return HumanMessage(content=text)


def _safe_relpath(path: str) -> str | None:
    """Отсекает опасные пути (path traversal), возвращает нормализованный путь или None."""
    norm = os.path.normpath(path.strip().lstrip("/\\"))
    if norm.startswith("..") or os.path.isabs(norm):
        return None
    return norm


def _run_pytest(files: dict[str, str], test_files: dict[str, str]) -> tuple[bool, str]:
    """Выкладывает код+тесты во временный каталог и запускает pytest."""
    workdir = tempfile.mkdtemp(prefix="ai_pipeline_")
    try:
        for path, content in {**files, **test_files}.items():
            rel = _safe_relpath(path)
            if rel is None:
                return False, f"Небезопасный путь в артефактах: {path}"
            dest = os.path.join(workdir, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "w", encoding="utf-8") as f:
                f.write(content)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--tb=short"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=180,
            encoding="utf-8",
            errors="replace",
        )
        output = (proc.stdout or "") + "\n" + (proc.stderr or "")
        return proc.returncode == 0, _trim(output, 6000)
    except subprocess.TimeoutExpired:
        return False, "pytest превысил таймаут 180с"
    except FileNotFoundError:
        return False, "pytest не установлен в окружении (pip install pytest)"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# Уровень 1: ИИ-Руководитель
# --------------------------------------------------------------------------

def manager_node(state: AgentState) -> dict:
    """Принимает задачу владельца, формулирует рамку для аналитика."""
    log.info("[Manager] Получена задача #%s", state.get("task_id"))
    resp = _invoke(
        "manager",
        system=(
            "Ты — ИИ-Руководитель проекта. Владелец продукта поставил бизнес-задачу. "
            "Сформулируй краткую рамку для команды: цель, границы задачи (что входит/не входит), "
            "критерии приёмки. Пиши по-русски, структурировано, до 200 слов."
        ),
        user=f"Задача владельца (Issue #{state.get('issue_number', '?')}):\n{state['business_requirements']}",
    )
    return {
        "manager_summary": resp.content,
        "messages": [_msg(f"[Manager] Рамка задачи:\n{resp.content}")],
    }


# --------------------------------------------------------------------------
# Уровень 2: Аналитик + Архитектор (замкнутый цикл с LLM-консенсусом)
# --------------------------------------------------------------------------

def analyst_node(state: AgentState) -> dict:
    """Пишет/дорабатывает ТЗ. Учитывает правки архитектора и комментарии человека."""
    loop = state.get("analysis_loop_count", 0) + 1
    log.info("[Analyst] Итерация анализа #%s", loop)

    context = f"Бизнес-задача:\n{state['business_requirements']}\n\nРамка от руководителя:\n{state.get('manager_summary', '')}"
    if state.get("architecture_doc"):
        context += f"\n\nТекущая архитектура от архитектора:\n{_trim(state['architecture_doc'])}"
    if state.get("dev_plan"):
        context += f"\n\nТекущий план:\n{_trim(state['dev_plan'])}"
    if state.get("human_comment"):
        context += f"\n\nЗАМЕЧАНИЯ ЧЕЛОВЕКА-РУКОВОДИТЕЛЯ (обязательны к учёту):\n{state['human_comment']}"

    resp = _invoke(
        "analyst",
        system=(
            "Ты — ИИ-Аналитик. Твоя задача — системное ТЗ на русском языке: "
            "user stories, функциональные и нефункциональные требования, критерии приёмки, "
            "открытые вопросы. Если в контексте есть архитектура и план — проверь, что ТЗ им "
            "соответствует, и укажи архитектору конкретные расхождения в блоке 'ОБРАТНАЯ СВЯЗЬ "
            "АРХИТЕКТОРУ'. Если расхождений нет — напиши там 'нет'."
        ),
        user=context,
    )

    # Выделяем обратную связь архитектору из ответа
    feedback = ""
    m = re.search(r"ОБРАТНАЯ СВЯЗЬ АРХИТЕКТОРУ[:\s]*(.+?)$", resp.content, re.S | re.I)
    if m and m.group(1).strip().lower() not in ("нет", "нет.", "—"):
        feedback = m.group(1).strip()[:2000]

    return {
        "analytics_doc": resp.content,
        "analyst_feedback": feedback,
        "analysis_loop_count": loop,
        "human_comment": "",  # замечания человека обработаны
        "messages": [_msg(f"[Analyst] ТЗ v{loop} готово")],
    }


def architect_node(state: AgentState) -> dict:
    """Генерирует архитектуру (Mermaid + описание) и пошаговый план для разработки."""
    log.info("[Architect] Проектирование по ТЗ")
    context = f"Системное ТЗ:\n{_trim(state['analytics_doc'])}"
    if state.get("analyst_feedback"):
        context += f"\n\nЗамечания аналитика к прошлой версии (исправь):\n{state['analyst_feedback']}"

    resp = _invoke(
        "architect",
        system=(
            "Ты — ИИ-Архитектор. По ТЗ выдай документ из трёх разделов:\n"
            "1. АРХИТЕКТУРА: компоненты, модели данных (таблицы/схемы), API-эндпоинты, "
            "обязательно Mermaid-диаграмма в ```mermaid блоке.\n"
            "2. ПЛАН РАЗРАБОТКИ: нумерованный пошаговый список атомарных задач для разработчика.\n"
            "3. РИСКИ: что может пойти не так.\n"
            "Отвечай на русском. Код писать не нужно — только дизайн и план."
        ),
        user=context,
    )

    # Разделяем архитектуру и план для state
    arch, plan = resp.content, ""
    m = re.search(r"ПЛАН РАЗРАБОТКИ[:\s]*(.+?)(?:\n\s*3\.|РИСКИ|$)", resp.content, re.S | re.I)
    if m:
        plan = m.group(1).strip()

    return {
        "architecture_doc": arch,
        "dev_plan": plan or "См. раздел плана в architecture_doc",
        "messages": [_msg("[Architect] Архитектура и план обновлены")],
    }


def analysis_review_node(state: AgentState) -> dict:
    """LLM-валидация консенсуса: требования == архитектура == план."""
    log.info("[Review] Проверка консенсуса аналитика и архитектора")
    verdict: ConsensusResult = _invoke_structured(
        "analyst",
        ConsensusResult,
        system=(
            "Ты — независимый ревьюер. Проверь три документа на полное взаимное соответствие: "
            "каждое требование ТЗ закрыто архитектурой, каждый компонент архитектуры есть в плане, "
            "в плане нет шагов вне ТЗ. Строго: если есть хоть одно расхождение — reached=false."
        ),
        user=(
            f"ТЗ:\n{_trim(state['analytics_doc'], 5000)}\n\n"
            f"АРХИТЕКТУРА:\n{_trim(state['architecture_doc'], 5000)}\n\n"
            f"ПЛАН:\n{_trim(state['dev_plan'], 3000)}"
        ),
    )
    return {
        "review_consensus": verdict.reached,
        "analyst_feedback": verdict.feedback if not verdict.reached else "",
        "messages": [_msg(f"[Review] Консенсус: {'ДА' if verdict.reached else 'НЕТ — ' + verdict.feedback[:200]}")],
    }


def prepare_approval_node(state: AgentState) -> dict:
    """Публикует пакет документов в Git Issue для аппрува человеком."""
    import git_integration as git

    body = git.format_approval_comment(state)
    issue = state.get("issue_number")
    if issue and config.GIT.configured:
        try:
            git.post_issue_comment(issue, body)
            log.info("[Approval] План опубликован в Issue #%s", issue)
        except Exception as e:  # не роняем конвейер из-за сетевой ошибки
            log.error("[Approval] Не удалось опубликовать комментарий: %s", e)
    else:
        log.info("[Approval] Git не настроен — план только в state")
    return {
        "human_approval": "pending",
        "messages": [_msg("[Approval] Пакет документов отправлен на аппрув")],
    }


def human_approval_node(state: AgentState) -> dict:
    """Вызывается ПОСЛЕ interrupt: main.py уже подложил решение человека в state.

    Если Git настроен, а решение не передали вручную — пробуем прочитать
    метки Issue (approved / rejected).
    """
    import git_integration as git

    approval = state.get("human_approval", "pending")
    comment = state.get("human_comment", "")

    if approval == "pending" and state.get("issue_number") and config.GIT.configured:
        labels = git.get_issue_labels(state["issue_number"])
        if config.GIT.approved_label in labels:
            approval = "approved"
        elif "rejected" in labels:
            approval = "rejected"
            comment = comment or git.get_last_human_comment(state["issue_number"])

    # Ревизия текста плана человеком не требуется — только решение.
    return {
        "human_approval": approval,
        "human_comment": comment,
        "messages": [_msg(f"[Human] Решение: {approval}" + (f" — {comment[:150]}" if comment else ""))],
    }


# --------------------------------------------------------------------------
# Уровень 3: Разработчик + Тестировщик (замкнутый цикл)
# --------------------------------------------------------------------------

def developer_node(state: AgentState) -> dict:
    """Пишет код по архитектуре и плану; на итерациях 2+ чинит по логам тестов."""
    loop = state.get("dev_loop_count", 0) + 1
    log.info("[Developer] Итерация разработки #%s", loop)

    context = (
        f"АРХИТЕКТУРА:\n{_trim(state['architecture_doc'], 5000)}\n\n"
        f"ПЛАН:\n{_trim(state['dev_plan'], 3000)}\n"
    )
    if state.get("code_artifacts"):
        listing = "\n".join(f"- {p} ({len(c)} символов)" for p, c in state["code_artifacts"].items())
        context += f"\nТЕКУЩИЙ КОД (файлы):\n{listing}\n"
    if state.get("dev_feedback"):
        context += (
            f"\nТЕСТЫ УПАЛИ. Лог и инструкции тестировщика — исправь код:\n"
            f"{_trim(state['dev_feedback'], 4000)}\n"
            "Верни ПОЛНОЕ содержимое всех файлов (не только изменённых)."
        )

    bundle: CodeBundle = _invoke_structured(
        "developer",
        CodeBundle,
        system=(
            "Ты — ИИ-Разработчик (Python). Пиши рабочий, минимально необходимый код строго по "
            "архитектуре и плану. Без заглушек TODO. Каждый файл — полный и самодостаточный. "
            "Пути — относительные, внутри проекта (например src/bot/subscription.py). "
            "Код должен запускаться под pytest без внешних сервисов (БД/сеть — через фейки/инъекции)."
        ),
        user=context,
        temperature=0.1,
    )

    files = {p: c for p, c in bundle.files.items() if _safe_relpath(p)}
    return {
        "code_artifacts": files,
        "dev_loop_count": loop,
        "dev_feedback": "",
        "messages": [_msg(f"[Developer] Код v{loop}: {len(files)} файлов")],
    }


def tester_node(state: AgentState) -> dict:
    """Генерирует тесты, реально запускает pytest, анализирует результат."""
    log.info("[Tester] Генерация тестов и запуск")

    listing = "\n\n".join(
        f"### {p}\n```python\n{_trim(c, 3000)}\n```" for p, c in state["code_artifacts"].items()
    )
    tests: TestBundle = _invoke_structured(
        "tester",
        TestBundle,
        system=(
            "Ты — ИИ-Тестировщик. Напиши pytest-тесты, покрывающие ключевую логику кода: "
            "позитивные сценарии, граничные случаи, ошибки. Тесты должны быть самодостаточны "
            "(без сети и БД; monkeypatch/tmp_path приветствуются). Пути тестов: tests/test_*.py. "
            "Не импортируй несуществующие модули — сверяйся с реальными путями файлов кода."
        ),
        user=f"КОД ДЛЯ ТЕСТИРОВАНИЯ:\n{listing}",
    )

    test_files = {p: c for p, c in tests.test_files.items() if _safe_relpath(p)}
    passed, logs = _run_pytest(state["code_artifacts"], test_files)

    analysis: TestAnalysis = _invoke_structured(
        "tester",
        TestAnalysis,
        system=(
            "Ты — ИИ-Тестировщик, анализируешь результат прогона pytest. "
            "Если passed=true — кратко подтверди покрытие. Если false — разбери причину "
            "и дай разработчику точные инструкции: файл, функция, ожидаемое vs фактическое."
        ),
        user=(
            f"pytest завершился со статусом: {'OK' if passed else 'FAIL'}\n"
            f"ЛОГ:\n{logs}\n\nЧТО ПОКРЫВАЛИ ТЕСТЫ: {tests.reasoning}"
        ),
    )

    # pytest — источник истины, а не мнение LLM
    final_passed = passed and analysis.passed
    return {
        "test_report": analysis.summary,
        "test_logs": logs,
        "tests_passed": final_passed,
        "dev_feedback": "" if final_passed else f"{analysis.fix_instructions}\n\nЛОГ:\n{logs[:2500]}",
        "messages": [_msg(f"[Tester] Тесты: {'PASS' if final_passed else 'FAIL'}")],
    }


# --------------------------------------------------------------------------
# Уровень 4: DevOps + финальный отчёт
# --------------------------------------------------------------------------

def devops_node(state: AgentState) -> dict:
    """Генерирует Dockerfile/CI-конфиги на основе итогового кода."""
    log.info("[DevOps] Подготовка конфигураций деплоя")
    listing = "\n".join(f"- {p}" for p in state["code_artifacts"])
    bundle: CodeBundle = _invoke_structured(
        "devops",
        CodeBundle,
        system=(
            "Ты — ИИ-DevOps. По списку файлов Python-проекта сгенерируй: "
            "Dockerfile, .dockerignore, requirements.txt (по импортам кода), "
            ".github/workflows/ci.yml (линт+pytest на push/PR). "
            "Только конфиги, код приложения не дублируй."
        ),
        user=f"ФАЙЛЫ ПРОЕКТА:\n{listing}\n\nПЛАН:\n{_trim(state['dev_plan'], 2000)}",
    )
    files = {p: c for p, c in bundle.files.items() if _safe_relpath(p)}
    return {
        "devops_artifacts": files,
        "deploy_status": f"Сконфигурировано: {len(files)} файлов (Dockerfile, CI). Деплой — после мержа PR.",
        "messages": [_msg(f"[DevOps] Конфиги готовы: {', '.join(files)}")],
    }


def final_report_node(state: AgentState) -> dict:
    """ИИ-Руководитель собирает метрики и пишет отчёт владельцу; создаётся PR."""
    import git_integration as git

    log.info("[Manager] Формирование финального отчёта")
    resp = _invoke(
        "manager",
        system=(
            "Ты — ИИ-Руководитель. Напиши владельцу продукта итоговый отчёт на русском: "
            "что сделано, архитектурное решение в 2-3 предложениях, статус тестов, "
            "сколько итераций потребовали аналитика и разработка, риски. Тон — деловой, до 250 слов."
        ),
        user=(
            f"ЗАДАЧА: {state['business_requirements'][:1000]}\n"
            f"Итераций анализа: {state.get('analysis_loop_count', 0)}\n"
            f"Итераций разработки: {state.get('dev_loop_count', 0)}\n"
            f"Тесты: {'PASS' if state.get('tests_passed') else 'FAIL/частично'}\n"
            f"Отчёт тестировщика: {_trim(state.get('test_report'), 1500)}\n"
            f"Файлы кода: {list(state.get('code_artifacts', {}))}\n"
            f"DevOps: {state.get('deploy_status', '')}"
        ),
    )

    pr_url = ""
    if state.get("issue_number") and config.GIT.configured:
        try:
            pr_url = git.open_pull_request(state, report=resp.content)
        except Exception as e:
            log.error("[Manager] Не удалось создать PR: %s", e)

    return {
        "final_report": resp.content,
        "pr_url": pr_url,
        "messages": [_msg("[Manager] Финальный отчёт готов" + (f", PR: {pr_url}" if pr_url else ""))],
    }
