"""Конфигурация конвейера: подключение к RouterAI и параметры Git.

RouterAI предоставляет OpenAI-совместимый API, поэтому достаточно
переопределить base_url и api_key у ChatOpenAI. Разные роли агентов
могут использовать разные модели — это задаётся переменными MODEL_*.
"""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class RouterAISettings:
    api_key: str
    base_url: str

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class GitSettings:
    token: str
    repo: str            # "owner/repository"
    local_path: str      # куда клонировать репозиторий
    base_branch: str
    approved_label: str
    trigger_label: str
    poll_interval: int

    @property
    def configured(self) -> bool:
        return bool(self.token and self.repo)


@dataclass(frozen=True)
class Limits:
    max_analysis_loops: int
    max_dev_loops: int


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


ROUTERAI = RouterAISettings(
    api_key=_get("ROUTERAI_API_KEY"),
    base_url=_get("ROUTERAI_BASE_URL", "https://routerai.ru/api/v1"),
)

GIT = GitSettings(
    token=_get("GITHUB_TOKEN"),
    repo=_get("GIT_REPO"),
    local_path=_get("GIT_LOCAL_PATH", "./workspace_repo"),
    base_branch=_get("GIT_BASE_BRANCH", "main"),
    approved_label=_get("GIT_APPROVED_LABEL", "approved"),
    trigger_label=_get("GIT_TRIGGER_LABEL", "ai-task"),
    poll_interval=int(_get("GIT_POLL_INTERVAL", "30") or 30),
)

LIMITS = Limits(
    max_analysis_loops=int(_get("MAX_ANALYSIS_LOOPS", "5") or 5),
    max_dev_loops=int(_get("MAX_DEV_LOOPS", "5") or 5),
)

# Роль -> модель в RouterAI
MODELS = {
    "manager": _get("MODEL_MANAGER", "openai/gpt-4o"),
    "analyst": _get("MODEL_ANALYST", "anthropic/claude-3.5-sonnet"),
    "architect": _get("MODEL_ARCHITECT", "anthropic/claude-3.5-sonnet"),
    "developer": _get("MODEL_DEVELOPER", "deepseek/deepseek-coder"),
    "tester": _get("MODEL_TESTER", "openai/gpt-4o-mini"),
    "devops": _get("MODEL_DEVOPS", "openai/gpt-4o-mini"),
}


def get_llm(role: str, temperature: float = 0.2):
    """LLM-клиент для роли. Требует ROUTERAI_API_KEY в окружении."""
    from langchain_openai import ChatOpenAI

    if not ROUTERAI.configured:
        raise RuntimeError(
            "ROUTERAI_API_KEY не задан. Скопируйте .env.example в .env "
            "и вставьте ключ с routerai.ru."
        )
    return ChatOpenAI(
        model=MODELS[role],
        api_key=ROUTERAI.api_key,
        base_url=ROUTERAI.base_url,
        temperature=temperature,
        timeout=120,
        max_retries=2,
    )
