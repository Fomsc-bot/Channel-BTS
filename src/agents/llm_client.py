"""
llm_client.py — 100% Free Multi-Provider LLM Client (Groq + Gemini Free Tier).

Tries Groq API first (fast, free tier with GROQ_API_KEY), then falls back to
Google Gemini API free tier (GEMINI_API_KEY). Zero paid services required.
"""

import json
import logging
import os
import re
import time
from typing import Any, Optional

import requests

logger = logging.getLogger("agents.llm_client")

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_FALLBACK_MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile"]

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_MODELS = ["gemini-2.0-flash", "gemini-1.5-flash"]


def strip_code_fences(raw: str) -> str:
    """Remove markdown code fences if a model wraps JSON output."""
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE | re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    return text.strip()


def parse_json_object(raw: str) -> Optional[dict[str, Any]]:
    """Best-effort extraction of a JSON object from LLM text output."""
    cleaned = strip_code_fences(raw)
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def has_any_llm_key() -> bool:
    """Return True if at least one free LLM API key is configured."""
    return bool(
        os.environ.get("GROQ_API_KEY", "").strip()
        or os.environ.get("GEMINI_API_KEY", "").strip()
    )


def _call_groq_json(
    system_prompt: str,
    user_prompt: str,
    json_schema: Optional[dict] = None,
    temperature: float = 0.5,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise EnvironmentError("GROQ_API_KEY is not set.")

    preferred = os.environ.get("GROQ_MODEL", DEFAULT_GROQ_MODEL).strip() or DEFAULT_GROQ_MODEL
    models = list(dict.fromkeys([preferred, *GROQ_FALLBACK_MODELS]))
    last_error: Optional[Exception] = None

    for model in models:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt.strip()},
                {"role": "user", "content": user_prompt.strip()},
            ],
            "temperature": temperature,
            "max_completion_tokens": max_tokens,
        }
        if "gpt-oss" in model:
            payload["reasoning_effort"] = "low"
            payload["include_reasoning"] = False

        if json_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": json_schema.get("name", "agent_response"),
                    "strict": True,
                    "schema": json_schema["schema"],
                },
            }
        else:
            payload["response_format"] = {"type": "json_object"}

        try:
            resp = requests.post(
                GROQ_API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
                timeout=90,
            )
            if resp.status_code == 429:
                time.sleep(3)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"].get("content", "")
            parsed = parse_json_object(content)
            if parsed is not None:
                return parsed
            raise ValueError(f"Groq model '{model}' returned non-JSON output.")
        except Exception as exc:
            last_error = exc
            logger.warning("Groq call failed on %s: %s", model, exc)

    raise RuntimeError(f"All Groq models failed: {last_error}")


def _call_gemini_json(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.5,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise EnvironmentError("GEMINI_API_KEY is not set.")

    last_error: Optional[Exception] = None
    full_prompt = (
        f"{system_prompt.strip()}\n\n"
        "Respond with valid raw JSON only (no markdown fences).\n\n"
        f"{user_prompt.strip()}"
    )

    for model in GEMINI_MODELS:
        url = f"{GEMINI_API_BASE}/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": full_prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            },
        }
        try:
            resp = requests.post(url, json=payload, timeout=60)
            if resp.status_code == 429:
                time.sleep(3)
            resp.raise_for_status()
            candidates = resp.json().get("candidates", [])
            if not candidates:
                raise ValueError(f"Gemini model '{model}' returned no candidates.")
            parts = candidates[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts)
            parsed = parse_json_object(text)
            if parsed is not None:
                return parsed
            raise ValueError(f"Gemini model '{model}' returned non-JSON output.")
        except Exception as exc:
            last_error = exc
            logger.warning("Gemini call failed on %s: %s", model, exc)

    raise RuntimeError(f"All Gemini models failed: {last_error}")


def call_free_llm_json(
    system_prompt: str,
    user_prompt: str,
    json_schema: Optional[dict] = None,
    temperature: float = 0.5,
    max_tokens: int = 2048,
) -> dict[str, Any]:
    """
    Call free-tier LLM (Groq primary -> Gemini fallback) and return parsed JSON dict.
    Raises RuntimeError if no provider succeeds.
    """
    errors: list[str] = []

    if os.environ.get("GROQ_API_KEY", "").strip():
        try:
            return _call_groq_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            errors.append(f"groq: {exc}")

    if os.environ.get("GEMINI_API_KEY", "").strip():
        try:
            return _call_gemini_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            errors.append(f"gemini: {exc}")

    if not errors:
        raise EnvironmentError("Neither GROQ_API_KEY nor GEMINI_API_KEY is configured.")
    raise RuntimeError("Free LLM providers failed: " + " | ".join(errors))
