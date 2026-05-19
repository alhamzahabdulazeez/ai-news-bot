"""Gemini API logic for translation and summarization.

Handles batched translation to Iraqi Arabic and GitHub search qualifier
extraction using Google's Gemini 2.5 Flash model.
"""

import logging
import os

import google.generativeai as genai

logger = logging.getLogger(__name__)

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
MODEL_NAME = "gemini-2.5-flash"

_client_configured = False


def _ensure_configured() -> None:
    """Configure the Gemini client if not already done."""
    global _client_configured
    if not _client_configured:
        if not GEMINI_API_KEY:
            raise RuntimeError("GEMINI_API_KEY environment variable is not set")
        genai.configure(api_key=GEMINI_API_KEY)
        _client_configured = True


def _get_model() -> genai.GenerativeModel:
    """Get a configured Gemini GenerativeModel instance."""
    _ensure_configured()
    return genai.GenerativeModel(MODEL_NAME)


def translate_and_summarize_batch(items: list[dict[str, str]]) -> str:
    """Translate and summarize a batch of items to Iraqi Arabic.

    Sends 5-10 items in a single prompt to Gemini for efficient batching.

    Args:
        items: List of dicts with 'title', 'description', and 'url' keys.

    Returns:
        Formatted string with translated summaries in Iraqi Arabic.
    """
    if not items:
        return ""

    items_text = ""
    for i, item in enumerate(items, 1):
        items_text += (
            f"\n--- Item {i} ---\n"
            f"Title: {item.get('title', 'N/A')}\n"
            f"Description: {item.get('description', 'N/A')}\n"
            f"URL: {item.get('url', 'N/A')}\n"
        )

    prompt = f"""You are an expert AI news translator and summarizer.
Translate and summarize the following items to Iraqi Arabic (اللهجة العراقية).

Rules:
1. Use Iraqi Arabic dialect, not Modern Standard Arabic (MSA).
2. Keep technical terms in English (e.g., AI, Machine Learning, GitHub, API).
3. Each item summary should be 2-3 sentences maximum.
4. Format each item as:
   🔹 **[translated title]**
   [translated summary]
   🔗 [URL]
5. Separate items with a blank line.
6. Return ONLY the translated content, no preamble.

Items to translate:
{items_text}
"""

    try:
        model = _get_model()
        response = model.generate_content(prompt)
        result = response.text.strip()
        logger.info("Successfully translated batch of %d items", len(items))
        return result
    except Exception:
        logger.exception("Gemini translation failed for batch of %d items", len(items))
        return "⚠️ خطأ في الترجمة - Translation error occurred."


def extract_search_qualifiers(user_text: str) -> str:
    """Extract GitHub search keywords from a user's natural language query.

    Args:
        user_text: The user's message describing a tool they want to find.

    Returns:
        A simple English keyword string for GitHub search.
    """
    prompt = (
        "You are a keyword extractor. Translate the user's Arabic request "
        "into 2-4 English keywords for a GitHub search. RETURN ONLY THE "
        "KEYWORDS. No intro, no markdown, no punctuation. Just words "
        "separated by spaces.\n\n"
        f'User request: "{user_text}"'
    )

    try:
        model = _get_model()
        response = model.generate_content(prompt)
        raw_text = response.text.strip()
        print(f"[GEMINI] Raw output: {raw_text!r}")
        logger.info("[GEMINI] Raw output: %r", raw_text)

        # Strip any formatting artifacts Gemini might add
        query = raw_text.strip('"').strip("'").strip("`").strip()
        if query.startswith("```"):
            query = query.split("\n", 1)[-1]
        if query.endswith("```"):
            query = query.rsplit("```", 1)[0]
        query = query.strip()

        if not query:
            print(f"[GEMINI] Empty result, falling back to: {user_text}")
            return user_text

        print(f"[GEMINI] Final keywords: {query}")
        logger.info("[GEMINI] Final keywords: %s", query)
        return query
    except Exception as e:
        print(f"[GEMINI] ERROR: {e}")
        logger.exception("Gemini keyword extraction failed")
        return user_text


def translate_repo_results(repos: list[dict[str, str]]) -> str:
    """Translate GitHub repository search results to Iraqi Arabic.

    Args:
        repos: List of dicts with 'name', 'description', 'url', 'stars',
               and 'language' keys.

    Returns:
        Formatted string with translated results in Iraqi Arabic.
    """
    if not repos:
        return "ما لكيت نتائج - No results found."

    items_text = ""
    for i, repo in enumerate(repos, 1):
        items_text += (
            f"\n--- Repository {i} ---\n"
            f"Name: {repo.get('name', 'N/A')}\n"
            f"Description: {repo.get('description', 'N/A')}\n"
            f"Stars: {repo.get('stars', 0)}\n"
            f"Language: {repo.get('language', 'Unknown')}\n"
            f"URL: {repo.get('url', 'N/A')}\n"
        )

    prompt = f"""You are an expert developer and translator.
Translate these GitHub repository results to Iraqi Arabic (اللهجة العراقية).

Rules:
1. Use Iraqi Arabic dialect, not Modern Standard Arabic.
2. Keep repository names, technical terms, and language names in English.
3. Provide a brief, useful description of what each tool does.
4. Format each result as:
   🏷️ **[repo name]** ⭐ [stars]
   📝 [translated description]
   💻 Language: [language]
   🔗 [URL]
5. Separate results with a blank line.
6. Return ONLY the translated content, no preamble.

Repositories:
{items_text}
"""

    try:
        model = _get_model()
        response = model.generate_content(prompt)
        result = response.text.strip()
        logger.info("Successfully translated %d repo results", len(repos))
        return result
    except Exception:
        logger.exception("Gemini repo translation failed")
        return "⚠️ خطأ في الترجمة - Translation error occurred."
