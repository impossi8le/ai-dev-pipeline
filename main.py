"""Точка входа ИИ-конвейера разработки.

Режимы:
  python main.py                      # взять следующее Issue с меткой ai-task из GitHub
  python main.py --task "Сделать X"   # разовая задача без GitHub
  python main.py --resume GH-42       # продолжить после аппрува (Git прочитает метки Issue)
  python main.py --resume GH-42 --approve            # аппрув вручную из CLI
  python main.py --resume GH-42 --reject "замечание" # вернуть на доработку

После публикации пакета документов граф останавливается (interrupt) и ждёт:
  - либо `python main.py --resume <task_id>` после того, как человек поставил
    метку approved/rejected на Issue в GitHub;
  - либо явный --approve/--reject.
"""
from __future__ import annotations

import argparse
import logging
import sys

import config
from graph import build_graph_with_sqlite

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("pipeline.main")


def run_pipeline(task: dict, resume: bool = False) -> None:
    graph = build_graph_with_sqlite()
    cfg = {"configurable": {"thread_id": task["task_id"]}}
    # Рекурсионный лимит выше дефолтного: циклы анализа/разработки длинные
    cfg["recursion_limit"] = 100

    if resume:
        # Решение человека уже подложено в state через update_state (см. main)
        log.info("Продолжаем выполнение задачи %s после решения человека", task["task_id"])
        result = graph.invoke(None, cfg)
    else:
        log.info("Запуск конвейера для задачи %s", task["task_id"])
        result = graph.invoke(task, cfg)

    # Остановились на аппруве?
    state = graph.get_state(cfg)
    if state.next:
        print("\n" + "=" * 70)
        print("⏸  КОНВЕЙЕР ОСТАНОВЛЕН: ожидается решение Человека-Руководителя")
        print("=" * 70)
        print("\n--- ТЗ (ИИ-Аналитик) ---\n")
        print(state.values.get("analytics_doc", "")[:3000])
        print("\n--- Архитектура (ИИ-Архитектор) ---\n")
        print(state.values.get("architecture_doc", "")[:3000])
        print("\nДействия:")
        if state.values.get("issue_number"):
            print(f"  1. Откройте Issue #{state.values['issue_number']} в GitHub — пакет уже в комментарии")
            print(f"  2. Поставьте метку '{config.GIT.approved_label}' (или 'rejected' + комментарий)")
            print(f"  3. Выполните: python main.py --resume {task['task_id']}")
        else:
            print(f"  python main.py --resume {task['task_id']} --approve")
            print(f"  python main.py --resume {task['task_id']} --reject \"ваши замечания\"")
        return

    # Финал
    print("\n" + "=" * 70)
    print("✅ КОНВЕЙЕР ЗАВЕРШЁН")
    print("=" * 70)
    print("\n" + (result.get("final_report") or "Отчёт не сформирован"))
    if result.get("pr_url"):
        print(f"\nPull Request: {result['pr_url']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Dev Pipeline (LangGraph + RouterAI + GitHub)")
    parser.add_argument("--task", help="Текст задачи напрямую, без GitHub")
    parser.add_argument("--resume", metavar="TASK_ID", help="Продолжить задачу после аппрува")
    parser.add_argument("--approve", action="store_true", help="Одобрить план (с --resume)")
    parser.add_argument("--reject", metavar="COMMENT", help="Отклонить с замечаниями (с --resume)")
    args = parser.parse_args()

    graph = build_graph_with_sqlite()

    if args.resume:
        if not (args.approve or args.reject):
            # Решение возьмём из меток Issue внутри human_approval_node
            approval = "pending"
            comment = ""
        elif args.approve:
            approval, comment = "approved", ""
        else:
            approval, comment = "rejected", args.reject
        cfg = {"configurable": {"thread_id": args.resume}}
        graph.update_state(cfg, {"human_approval": approval, "human_comment": comment})
        run_pipeline({"task_id": args.resume}, resume=True)
        return

    # Новая задача
    if args.task:
        task = {
            "task_id": f"LOCAL-{abs(hash(args.task)) % 100000}",
            "issue_number": 0,
            "business_requirements": args.task,
        }
    else:
        if not config.GIT.configured:
            sys.exit("GitHub не настроен (.env). Либо задайте GITHUB_TOKEN/GIT_REPO, либо используйте --task.")
        import git_integration as git

        task = git.fetch_next_task()
        if not task:
            sys.exit(f"Нет открытых Issue с меткой '{config.GIT.trigger_label}'. Конвейеру нечего делать.")

    run_pipeline(task)


if __name__ == "__main__":
    main()
