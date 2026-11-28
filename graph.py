"""Сборка графа LangGraph.

Логика переходов:

  manager -> analyst -> architect -> review --+
      ^                                       | консенсус=нет и итераций < MAX -> analyst (цикл 1)
      |                                       v
      |                             prepare_approval -> [INTERRUPT: ждём человека]
      |                                       v
      |                             human_approval --+--> rejected -> analyst (второй круг)
      |                                              +--> approved  -> developer
      v
  developer -> tester --+--> тесты упали и итераций < MAX -> developer (цикл 2)
                        +--> тесты зелёные (или лимит)     -> devops -> final_report -> END

Состояние персистится через SqliteSaver: после interrupt процесс можно
завершить и продолжить позже по тому же thread_id.
"""
from __future__ import annotations

import logging
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

import agents
import config
from state import AgentState

log = logging.getLogger("pipeline.graph")

# Маркер остановки: main.py передаёт решение человека при возобновлении
# через graph.update_state(cfg, {"human_approval": ..., "human_comment": ...}).
APPROVAL_INTERRUPT = "wait_for_human_approval"


# --------------------------------------------------------------------------
# Условные рёбра
# --------------------------------------------------------------------------

def route_after_review(state: AgentState) -> str:
    """Цикл 1: крутим Аналитик⇄Архитектор до консенсуса или лимита итераций."""
    if state.get("review_consensus"):
        return "prepare_approval"
    if state.get("analysis_loop_count", 0) >= config.LIMITS.max_analysis_loops:
        log.warning("Лимит цикла анализа (%s) — отправляем человеку как есть",
                    config.LIMITS.max_analysis_loops)
        return "prepare_approval"
    return "analyst"


def route_after_human(state: AgentState) -> str:
    """Решение Человека-Руководителя: в разработку или на доработку."""
    if state.get("human_approval") == "approved":
        return "developer"
    return "analyst"  # rejected -> второй круг с учётом human_comment


def route_after_tests(state: AgentState) -> str:
    """Цикл 2: Разработчик⇄Тестировщик до зелёных тестов или лимита."""
    if state.get("tests_passed"):
        return "devops"
    if state.get("dev_loop_count", 0) >= config.LIMITS.max_dev_loops:
        log.warning("Лимит цикла разработки (%s) — передаём дальше с незелёными тестами",
                    config.LIMITS.max_dev_loops)
        return "devops"
    return "developer"


# --------------------------------------------------------------------------
# Сборка
# --------------------------------------------------------------------------

def build_graph(checkpointer=None):
    builder = StateGraph(AgentState)

    # Узлы
    builder.add_node("manager", agents.manager_node)
    builder.add_node("analyst", agents.analyst_node)
    builder.add_node("architect", agents.architect_node)
    builder.add_node("review", agents.analysis_review_node)
    builder.add_node("prepare_approval", agents.prepare_approval_node)
    builder.add_node("human_approval", agents.human_approval_node)
    builder.add_node("developer", agents.developer_node)
    builder.add_node("tester", agents.tester_node)
    builder.add_node("devops", agents.devops_node)
    builder.add_node("final_report", agents.final_report_node)

    # Линейная часть уровня аналитики
    builder.add_edge(START, "manager")
    builder.add_edge("manager", "analyst")
    builder.add_edge("analyst", "architect")
    builder.add_edge("architect", "review")

    # Цикл 1: консенсус или повторная итерация
    builder.add_conditional_edges(
        "review",
        route_after_review,
        {"prepare_approval": "prepare_approval", "analyst": "analyst"},
    )

    # Остановка для человека: interrupt ПОСЛЕ публикации пакета документов
    builder.add_edge("prepare_approval", "human_approval")
    builder.add_conditional_edges(
        "human_approval",
        route_after_human,
        {"developer": "developer", "analyst": "analyst"},
    )

    # Цикл 2: разработка ⇄ тесты
    builder.add_edge("developer", "tester")
    builder.add_conditional_edges(
        "tester",
        route_after_tests,
        {"devops": "devops", "developer": "developer"},
    )

    # Финал
    builder.add_edge("devops", "final_report")
    builder.add_edge("final_report", END)

    return builder.compile(
        checkpointer=checkpointer,
        interrupt_before=["human_approval"],
    )


def build_graph_with_sqlite(db_path: str = "pipeline_checkpoints.db"):
    """Граф с персистентным состоянием (переживает перезапуск процесса).

    SqliteSaver.from_conn_string — это контекстный менеджер, поэтому
    держим соединение открытым на уровне модуля (живёт всё время процесса).
    """
    conn = sqlite3.connect(db_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    return build_graph(checkpointer=saver)
