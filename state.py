"""Состояние графа — единая «память» конвейера, передаваемая между узлами.

LangGraph мержит частичные обновления: каждый узел возвращает dict только
с теми ключами, которые он изменил.
"""
from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    # Идентификация задачи
    task_id: str
    issue_number: int
    business_requirements: str
    manager_summary: str

    # Документы уровня аналитики/архитектуры
    analytics_doc: str
    architecture_doc: str
    dev_plan: str
    analyst_feedback: str       # правки аналитика для архитектора в цикле
    review_consensus: bool      # LLM-валидация: требования == архитектура == план
    analysis_loop_count: int

    # Human-in-the-loop
    human_approval: Literal["pending", "approved", "rejected"]
    human_comment: str

    # Производство
    code_artifacts: dict[str, str]  # путь -> содержимое файла
    test_report: str                # отчёт ИИ-Тестировщика
    test_logs: str
    tests_passed: bool
    dev_feedback: str               # лог ошибок для разработчика
    dev_loop_count: int

    # Деплой и финал
    devops_artifacts: dict[str, str]
    deploy_status: str
    final_report: str
    pr_url: str

    # История сообщений (накопительная, для отладки/отчётов)
    messages: Annotated[list, add_messages]
