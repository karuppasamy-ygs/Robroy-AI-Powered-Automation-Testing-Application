"""AI adapter: one interface for Claude (Anthropic's own library) and Gemini or OpenAI (LiteLLM).

Everything the platform asks of a model is "return JSON that matches this Pydantic schema".
If no model/key is configured, `LLMUnavailable` is raised and callers fall back to rule-based
behaviour, so the platform still works (with less inventive tests) without an AI key.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from .config import redact
from .settings import settings

T = TypeVar("T", bound=BaseModel)

_PROVIDER_KEYS = {
    "gemini": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}


class LLMUnavailable(Exception):
    pass


class LLMError(Exception):
    pass


_busy_until: dict[str, float] = {}  # models that were overloaded or out of quota: skipped for a while


def _model_for(tier: str) -> str:
    return {"fast": settings.model_fast, "smart": settings.model_smart, "vision": settings.model_vision}.get(tier, "")


def _provider(model: str) -> str:
    if "/" in model:
        return model.split("/", 1)[0]
    if model.startswith("gpt") or model.startswith("o"):
        return "openai"
    if model.startswith("claude"):
        return "anthropic"
    return "gemini" if model.startswith("gemini") else ""


def available(tier: str = "smart") -> bool:
    model = _model_for(tier)
    if not model:
        return False
    key = _PROVIDER_KEYS.get(_provider(model))
    return bool(key is None or os.getenv(key))


def status() -> dict:
    return {t: {"model": _model_for(t), "available": available(t)} for t in ("fast", "smart", "vision")}


def extract_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or ``` fences: pull out the first JSON object."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in model reply")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError("model reply is not a JSON object")
    return obj


def image_part(path: Path, max_width: int = 1000, max_height: int = 2400) -> dict:
    """A screenshot, shrunk to keep the request small, as an OpenAI-style image part."""
    from PIL import Image

    with Image.open(path) as img:
        img = img.convert("RGB")
        if img.height > max_height * (img.width / max_width):
            img = img.crop((0, 0, img.width, int(max_height * img.width / max_width)))
        if img.width > max_width:
            img = img.resize((max_width, int(img.height * max_width / img.width)))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
    b64 = base64.b64encode(buf.getvalue()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}


def _claude_content(content):
    """OpenAI-style parts -> the form Claude expects."""
    if isinstance(content, str):
        return content
    out = []
    for part in content:
        if part["type"] == "image_url":
            kind, data = part["image_url"]["url"].removeprefix("data:").split(";base64,", 1)
            out.append({"type": "image", "source": {"type": "base64", "media_type": kind, "data": data}})
        else:
            out.append(part)
    return out


async def _claude(model: str, messages: list[dict], effort: str) -> str:
    """No temperature and no thinking setting: Claude Opus 5.6 refuses both. `effort` says how deeply it thinks."""
    import anthropic

    async with anthropic.AsyncAnthropic(timeout=600) as client:
        async with client.beta.messages.stream(
            model=model.removeprefix("anthropic/"), max_tokens=64000,
            system=[{"type": "text", "text": messages[0]["content"], "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": m["role"], "content": _claude_content(m["content"])} for m in messages[1:]],
            output_config={"effort": effort},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",     # a declined request is answered by another Claude model
        ) as stream:
            reply = await stream.get_final_message()
    if reply.stop_reason != "end_turn":
        raise LLMError(f"Claude stopped early: {reply.stop_reason}")
    return "".join(b.text for b in reply.content if b.type == "text")


async def _complete(model: str, messages: list[dict], effort: str = "medium") -> str:
    """Single network call. Tests replace this function."""
    if _provider(model) == "anthropic":
        return await _claude(model, messages, effort)
    import litellm

    litellm.drop_params = True
    resp = await litellm.acompletion(model=model, messages=messages, temperature=0.2, timeout=120,
                                     response_format={"type": "json_object"})
    return resp.choices[0].message.content or ""


async def _complete_any(models: list[str], messages: list[dict], effort: str = "medium") -> str:
    """The first model that answers. An overloaded model, or one without quota left, is skipped for some minutes."""
    now = time.monotonic()
    ready = [m for m in models if _busy_until.get(m, 0) <= now] or models[-1:]
    error = ""
    for model in ready:
        try:
            return await (_complete(model, messages) if effort == "medium" else _complete(model, messages, effort))
        except Exception as exc:
            error = f"{model}: {str(exc)[:250]}"
            quota = "429" in error or "quota" in error.lower() or "RateLimit" in type(exc).__name__
            _busy_until[model] = time.monotonic() + (300 if quota else 60)
    raise LLMError(f"AI request failed ({error})")


async def complete_json(schema: type[T], system: str, user: str, *, tier: str = "smart",
                        images: list[Path] | None = None, retries: int = 1, effort: str = "medium", fallback: bool = True) -> T:
    """Ask the model for JSON matching `schema`. Retries once with the validation error. fallback=False: this model or none."""
    if not available(tier):
        raise LLMUnavailable(f"No AI model configured for tier '{tier}'")
    models = list(dict.fromkeys([_model_for(tier)] + [m for m in (settings.model_fallback if fallback else []) if os.getenv(_PROVIDER_KEYS.get(_provider(m), ""), "")]))
    schema_text = json.dumps(schema.model_json_schema())
    system_full = (f"{system}\n\nReply with ONE JSON object only (no prose, no code fences) that "
                   f"validates against this JSON Schema:\n{schema_text}")
    content: list[dict] | str = redact(user)
    if images:
        content = [{"type": "text", "text": redact(user)}] + [image_part(p) for p in images]
    messages = [{"role": "system", "content": system_full}, {"role": "user", "content": content}]
    last_error = ""
    for _ in range(retries + 1):
        reply = await _complete_any(models, messages, effort)
        try:
            return schema.model_validate(extract_json(reply))
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)[:800]
            messages = messages + [
                {"role": "assistant", "content": reply[:4000]},
                {"role": "user", "content": f"That reply was invalid: {last_error}\nSend the corrected JSON object only."},
            ]
    raise LLMError(f"AI reply did not match the expected format: {last_error}")
