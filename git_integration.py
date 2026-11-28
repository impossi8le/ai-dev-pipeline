"""Интеграция с GitHub как «дашбордом» процесса.

Поток:
  Issue (label=ai-task) -> конвейер подхватывает задачу
  -> комментарий с пакетом документов -> человек ставит label `approved`
  -> после успешных тестов создаётся ветка + Pull Request с финальным отчётом.

Локальная работа с репозиторием — через GitPython, API — через PyGithub.
"""
from __future__ import annotations

import logging
import os
import re

import config

log = logging.getLogger("pipeline.git")


# --------------------------------------------------------------------------
# GitHub API
# --------------------------------------------------------------------------

def _gh():
    from github import Github

    return Github(config.GIT.token)


def _repo():
    return _gh().get_repo(config.GIT.repo)


def fetch_next_task() -> dict | None:
    """Берёт самое старое открытое Issue с триггер-меткой и без метки approved."""
    repo = _repo()
    issues = repo.get_issues(
        state="open",
        labels=[repo.get_label(config.GIT.trigger_label)],
        sort="created",
        direction="asc",
    )
    for issue in issues:
        if issue.pull_request is not None:
            continue
        return {
            "task_id": f"GH-{issue.number}",
            "issue_number": issue.number,
            "business_requirements": f"{issue.title}\n\n{issue.body or ''}",
        }
    return None


def post_issue_comment(issue_number: int, body: str) -> None:
    _repo().get_issue(issue_number).create_comment(body)


def get_issue_labels(issue_number: int) -> set[str]:
    return {lbl.name for lbl in _repo().get_issue(issue_number).labels}


def get_last_human_comment(issue_number: int) -> str:
    """Последний комментарий не от бота конвейера — считаем его замечаниями человека."""
    issue = _repo().get_issue(issue_number)
    comments = list(issue.get_comments())
    for c in reversed(comments):
        if not c.body.startswith("🤖"):
            return c.body
    return ""


def format_approval_comment(state) -> str:
    """Пакет документов для аппрува Человеком-Руководителем."""
    return (
        "🤖 **ИИ-Конвейер: пакет на утверждение**\n\n"
        "Проверьте документы. Для запуска разработки поставьте на Issue метку "
        f"`{config.GIT.approved_label}`. Для доработки — метку `rejected` и комментарий с замечаниями.\n\n"
        "---\n\n"
        f"## 📋 ТЗ (ИИ-Аналитик)\n\n{state.get('analytics_doc', '')}\n\n"
        "---\n\n"
        f"## 🏛 Архитектура и план (ИИ-Архитектор)\n\n{state.get('architecture_doc', '')}\n"
    )


# --------------------------------------------------------------------------
# Локальный репозиторий и Pull Request
# --------------------------------------------------------------------------

def _local_repo():
    """Клонирует (или открывает) локальную копию репозитория."""
    import git

    path = config.GIT.local_path
    if os.path.isdir(os.path.join(path, ".git")):
        repo = git.Repo(path)
        repo.remotes.origin.fetch()
        return repo
    os.makedirs(path, exist_ok=True)
    clone_url = f"https://x-access-token:{config.GIT.token}@github.com/{config.GIT.repo}.git"
    return git.Repo.clone_from(clone_url, path)


def _slug(text: str, limit: int = 30) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:limit] or "task"


def open_pull_request(state, report: str) -> str:
    """Заливает артефакты в ветку и открывает PR с отчётом ИИ-Руководителя."""
    import git

    issue = state["issue_number"]
    branch = f"ai/{issue}-{_slug(state['business_requirements'].splitlines()[0])}"

    repo = _local_repo()
    base = config.GIT.base_branch
    repo.git.checkout(base)
    repo.git.pull("origin", base)
    repo.git.checkout("-B", branch)

    # Код + DevOps-конфиги
    artifacts = {**state.get("code_artifacts", {}), **state.get("devops_artifacts", {})}
    for rel_path, content in artifacts.items():
        dest = os.path.join(config.GIT.local_path, rel_path)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(content)

    # Документация процесса — для прозрачности ревью
    docs_dir = os.path.join(config.GIT.local_path, "docs", "ai-pipeline")
    os.makedirs(docs_dir, exist_ok=True)
    docs = {
        "requirements.md": state.get("analytics_doc", ""),
        "architecture.md": state.get("architecture_doc", ""),
        "test-report.md": f"# Отчёт тестирования\n\n{state.get('test_report', '')}\n\n```\n{state.get('test_logs', '')}\n```",
    }
    for name, content in docs.items():
        with open(os.path.join(docs_dir, name), "w", encoding="utf-8") as f:
            f.write(content)

    repo.git.add(A=True)
    if not repo.index.diff("HEAD") and not repo.untracked_files:
        log.info("[Git] Нет изменений для коммита")
        return ""
    repo.index.commit(f"feat: AI pipeline implementation for #{issue}")
    repo.git.push("-u", "origin", branch, force_with_lease=True)

    gh_repo = _repo()
    pr = gh_repo.create_pull(
        title=f"AI Pipeline: {state['business_requirements'].splitlines()[0][:60]} (Issue #{issue})",
        body=(
            f"🤖 **Финальный отчёт ИИ-Руководителя**\n\n{report}\n\n"
            f"---\nCloses #{issue}\n"
            f"- Итераций анализа: {state.get('analysis_loop_count', 0)}\n"
            f"- Итераций разработки: {state.get('dev_loop_count', 0)}\n"
            f"- Тесты: {'✅ PASS' if state.get('tests_passed') else '⚠️ требуют внимания'}\n"
        ),
        head=branch,
        base=base,
    )
    log.info("[Git] PR создан: %s", pr.html_url)
    return pr.html_url
