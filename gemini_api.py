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
    """Extract GitHub search qualifiers from a user's natural language query.

    Args:
        user_text: The user's message describing a tool they want to find.

    Returns:
        A GitHub search query string with appropriate qualifiers.
    """
    prompt = f"""You are a GitHub search expert. Convert the following user
description into a simple English GitHub search query.

Rules:
1. Return ONLY the search query string on a single line, nothing else.
2. Use simple English keywords that GitHub can match (e.g., "text to speech AI").
3. You may add topic qualifiers like topic:ai or language:python if relevant.
4. Keep it to 2-5 keywords maximum. Do NOT over-specify.
5. Do NOT wrap in quotes, backticks, or code blocks.
6. Do NOT include any explanation.

User's description:
"{user_text}"

Search query:"""

    try:
        model = _get_model()
        response = model.generate_content(prompt)

        # Safely extract text from response
        if not response.candidates:
            logger.warning("Gemini returned no candidates for qualifier extraction")
            return user_text

        raw_text = response.text.strip()
        logger.info("Gemini raw qualifier output: %r", raw_text)

        # Clean up common Gemini formatting artifacts
        query = raw_text.strip('"').strip("'").strip("`")
        # Remove markdown code block wrappers
        if query.startswith("```"):
            query = query.split("\n", 1)[-1]
        if query.endswith("```"):
            query = query.rsplit("```", 1)[0]
        query = query.strip()

        if not query:
            logger.warning("Gemini returned empty query, using original text")
            return user_text

        logger.info("Extracted search qualifiers: %s", query)
        return query
    except Exception:
        logger.exception("Gemini qualifier extraction failed")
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
