"""GitHub REST API interactions for repository discovery.

Handles searching for AI-related repositories and fetching repository details.
"""

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
GITHUB_SEARCH_URL = f"{GITHUB_API_BASE}/search/repositories"
REQUEST_TIMEOUT = 30
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")


@dataclass
class Repository:
    """Represents a GitHub repository."""

    repo_id: int
    name: str
    full_name: str
    description: str
    html_url: str
    stars: int
    language: str
    created_at: str
    topics: list[str]


def _build_headers() -> dict[str, str]:
    """Build request headers for GitHub API.

    Includes authentication token when available to increase rate limits
    from 10 req/min (unauthenticated) to 30 req/min.
    """
    headers = {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "TelegramAINewsBot/1.0",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"token {GITHUB_TOKEN}"
    return headers


def _parse_repos(items: list[dict], max_results: int) -> list[Repository]:
    """Parse GitHub API response items into Repository objects.

    Args:
        items: List of repository dicts from the GitHub API.
        max_results: Maximum number of repos to return.

    Returns:
        List of Repository dataclass instances.
    """
    repos: list[Repository] = []
    for item in items[:max_results]:
        repos.append(
            Repository(
                repo_id=item["id"],
                name=item["name"],
                full_name=item["full_name"],
                description=item.get("description") or "No description",
                html_url=item["html_url"],
                stars=item.get("stargazers_count", 0),
                language=item.get("language") or "Unknown",
                created_at=item.get("created_at", ""),
                topics=item.get("topics", []),
            )
        )
    return repos


def search_recent_ai_repos(max_results: int = 30) -> list[Repository]:
    """Search GitHub for AI repositories created in the last 24 hours.

    Args:
        max_results: Maximum number of repositories to return.

    Returns:
        A list of Repository objects sorted by stars.
    """
    since = (datetime.now(tz=timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d")
    query = f"topic:ai created:>{since}"

    params = {
        "q": query,
        "sort": "stars",
        "order": "desc",
        "per_page": min(max_results, 100),
    }

    try:
        response = requests.get(
            GITHUB_SEARCH_URL,
            params=params,
            headers=_build_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json()

        repos = _parse_repos(data.get("items", []), max_results)
        logger.info("Found %d recent AI repos on GitHub", len(repos))
        return repos

    except requests.exceptions.RequestException:
        logger.exception("GitHub API request failed for recent AI repos")
        return []


class GitHubSearchError(Exception):
    """Raised when GitHub search API returns an error status."""


def search_repos_by_query(query: str, max_results: int = 3) -> list[Repository]:
    """Search GitHub repositories using a custom query string.

    Args:
        query: GitHub search query (e.g., "text-to-speech AI tool").
        max_results: Maximum number of repositories to return.

    Returns:
        A list of Repository objects.

    Raises:
        GitHubSearchError: If the GitHub API returns a 403 (rate limit)
            or 422 (validation error) status, so the caller can display
            a specific error message.
        requests.exceptions.RequestException: For network-level failures.
    """
    if not query or not query.strip():
        logger.warning("Empty search query provided")
        return []

    encoded_query = quote(query)
    url = (
        f"{GITHUB_SEARCH_URL}?q={encoded_query}"
        f"&sort=stars&order=desc&per_page={min(max_results, 100)}"
    )

    print(f"[GITHUB] Request URL: {url}")
    logger.info("[GITHUB] Request URL: %s", url)

    response = requests.get(
        url,
        headers=_build_headers(),
        timeout=REQUEST_TIMEOUT,
    )

    status = response.status_code
    body_preview = response.text[:300]
    print(f"[GITHUB] Status: {status}, Body: {body_preview}")
    logger.info("[GITHUB] Status: %d, Body preview: %s", status, body_preview)

    if status == 403:
        msg = "GitHub API rate limit exceeded. Try again in a minute."
        logger.error("[GITHUB] 403 — rate limited")
        raise GitHubSearchError(msg)

    if status == 422:
        msg = f"GitHub rejected the query '{query}'. Try different keywords."
        logger.error("[GITHUB] 422 — validation error")
        raise GitHubSearchError(msg)

    response.raise_for_status()
    data = response.json()

    total_count = data.get("total_count", 0)
    items = data.get("items", [])
    print(f"[GITHUB] total_count={total_count}, items_returned={len(items)}")
    logger.info(
        "[GITHUB] total_count=%d, items_returned=%d",
        total_count,
        len(items),
    )

    return _parse_repos(items, max_results)
