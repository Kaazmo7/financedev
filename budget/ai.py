"""
Optional local-LLM assist via Ollama (https://ollama.com), running entirely on your own
machine — no transaction data or budget numbers ever leaves it. Everything here degrades
gracefully: if Ollama isn't installed, isn't running, or the request fails for any reason,
callers get None back and fall back to the deterministic (non-AI) behavior. Nothing in this
app depends on Ollama being available.

To enable: run `ollama pull llama3.2` (or another model) and `ollama serve` locally, then set
OLLAMA_ENABLED = True (or the DJANGO_OLLAMA_ENABLED env var) — see settings.py.
"""
import json

import requests
from django.conf import settings

DEFAULT_TIMEOUT_SECONDS = 8


def _ollama_host() -> str:
    return getattr(settings, "OLLAMA_HOST", "http://localhost:11434")


def _ollama_model() -> str:
    return getattr(settings, "OLLAMA_MODEL", "llama3.2")


def is_enabled() -> bool:
    return bool(getattr(settings, "OLLAMA_ENABLED", False))


def categorize_with_ollama(description: str, category_names: list[str]) -> str | None:
    """
    Ask a local Ollama model to pick the best-fit category for a transaction description that
    none of the keyword rules matched. Returns a category name (expected to be one of
    category_names) or None on any failure/ambiguity — callers should treat None exactly like
    "no match" from the keyword rules.
    """
    if not is_enabled() or not category_names:
        return None

    prompt = (
        "You categorize personal finance transactions. Given a bank transaction description "
        "and a list of allowed categories, respond with ONLY the single best-matching category "
        "name from the list, exactly as written, and nothing else. If none fit reasonably, "
        "respond with exactly: NONE\n\n"
        f"Categories: {', '.join(category_names)}\n"
        f"Transaction description: {description}\n"
        "Category:"
    )

    try:
        response = requests.post(
            f"{_ollama_host()}/api/generate",
            json={"model": _ollama_model(), "prompt": prompt, "stream": False},
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        text = response.json().get("response", "").strip()
    except (requests.RequestException, ValueError, json.JSONDecodeError):
        return None

    for name in category_names:
        if name.strip().lower() == text.strip().lower():
            return name
    return None


def generate_summary_with_ollama(prompt: str) -> str | None:
    """Free-form generation for the monthly summary. Returns None on any failure."""
    if not is_enabled():
        return None
    try:
        response = requests.post(
            f"{_ollama_host()}/api/generate",
            json={"model": _ollama_model(), "prompt": prompt, "stream": False},
            timeout=DEFAULT_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        text = response.json().get("response", "").strip()
        return text or None
    except (requests.RequestException, ValueError, json.JSONDecodeError):
        return None
