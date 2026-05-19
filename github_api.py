"""GitHub REST API interactions for repository discovery.

Handles searching for AI-related repositories and fetching repository details.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

GITHUB_API_BASE = "https://api.github.com"
GITHUB_SEARCH_URL = f"{GITHUB_API_BASE}/search/repositories"
REQUEST_TIMEOUT = 30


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
    """Build request headers for GitHub API."""
    return {
        "Accept": "application/vnd.github.v3+json",
        "User-Agent": "Mozilla/5.0",
    }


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

        repos: list[Repository] = []
        for item in data.get("items", []):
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

        logger.info("Found %d recent AI repos on GitHub", len(repos))
        return repos

    except requests.exceptions.RequestException:
        logger.exception("GitHub API request failed for recent AI repos")
        return []


def search_repos_by_query(query: str, max_results: int = 3) -> list[Repository]:
    """Search GitHub repositories using a custom query string.

    Args:
        query: GitHub search query (e.g., "text-to-speech topic:ai").
        max_results: Maximum number of repositories to return.

    Returns:
        A list of Repository objects.
    """
    if not query or not query.strip():
        logger.warning("Empty search query provided")
        return []

    encoded_query = quote(query)
    url = f"{GITHUB_SEARCH_URL}?q={encoded_query}&sort=stars&order=desc&per_page={min(max_results, 100)}"

    try:
        print(f"[GITHUB] Request URL: {url}")
        logger.info("[GITHUB] Request URL: %s", url)
        response = requests.get(
            url,
            headers=_build_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        print(f"[GITHUB] Status: {response.status_code}, Body: {response.text[:300]}")
        logger.info(
            "[GITHUB] Status: %d, Body preview: %s",
            response.status_code,
            response.text[:300],
        )

        if response.status_code == 403:
            logger.error("[GITHUB] Rate limit hit: %s", response.text[:500])
            return []

        if response.status_code == 422:
            logger.error(
                "[GITHUB] Validation error for query '%s': %s",
                query,
                response.text[:500],
            )
            return []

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

        logger.info("Found %d repos for query: %s", len(repos), query)
        return repos

    except requests.exceptions.RequestException:
        logger.exception("GitHub API request failed for query: %s", query)
        return []
