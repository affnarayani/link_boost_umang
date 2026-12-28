"""Gemini 3.5 flash lite text generation via the Generative Language API.

Strictly uses the ``gemini-3.5-flash-lite`` model. Replaces every previous
AI-based text generation path. Auth is ``GEMINI_API_KEY``.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Optional

from common import config

GEMINI_MODEL = "gemini-3.5-flash-lite"
_GENERATE_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_REQUEST_TIMEOUT_SECONDS = 120


def _api_key() -> str:
    key = config.GEMINI_API_KEY or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set in the environment or .env file")
    return key


def generate_text(
    prompt: str,
    temperature: float = 0.0,
    max_output_tokens: Optional[int] = None,
) -> str:
    """Call Gemini 3.5 flash lite and return the generated text."""
    api_key = _api_key()
    url = _GENERATE_ENDPOINT.format(model=GEMINI_MODEL) + "?key=" + api_key

    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    if max_output_tokens is not None:
        body["generationConfig"]["maxOutputTokens"] = max_output_tokens

    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT_SECONDS) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Gemini API HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}"
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Gemini API request failed: {exc}") from exc

    candidates = payload.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini API returned no candidates: {payload!r}")
    parts = candidates[0].get("content", {}).get("parts") or []
    if not parts:
        raise RuntimeError(f"Gemini API returned no text parts: {payload!r}")
    return "".join(part.get("text", "") for part in parts).strip()
