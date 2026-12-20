"""Free-tier LLM providers (Gemini AI Studio primary with model auto-discovery + Groq fallback)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Awaitable, Optional

import httpx

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GROQ_BASE = "https://api.groq.com/openai/v1"
GROQ_URL = f"{GROQ_BASE}/chat/completions"

_EXCLUDED_MODEL_RE = re.compile(r"(tts|image|embedding|aqa|robotics|computer-use|audio|imagen|veo)", re.I)
_EXCLUDED_GROQ_RE = re.compile(r"(whisper|tts|guard|safeguard|orpheus|allam|playai|canopylabs)", re.I)

ToolExecutor = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
ProgressCallback = Callable[[str], None]


class ProviderUnavailableError(RuntimeError):
    """Raised when a provider is unconfigured, rate-limited, or fails."""


@dataclass(frozen=True)
class ToolSpec:
    """Provider-neutral JSON-schema tool definition."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass
class SolverResult:
    """Outcome from an LLM solving run."""

    answer: str
    reasoning: str
    provider: str
    model: str
    steps: int
    target_chat: str = "source"


def _normalize_gemini_model(name: str) -> str:
    clean = name.strip()
    return clean if clean.startswith("models/") else f"models/{clean}"


def rank_gemini_models(models_payload: list[dict[str, Any]]) -> list[str]:
    """Return eligible text/vision Gemini models ordered from strongest Flash to fallback."""
    eligible: list[str] = []
    for entry in models_payload:
        name = str(entry.get("name") or "")
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        if _EXCLUDED_MODEL_RE.search(name):
            continue
        if "gemini" in name.lower():
            eligible.append(name)

    if not eligible:
        return []

    preferences = (
        r"gemini-2\.5-flash(?!.*lite)(?!.*preview)",
        r"gemini-3.*flash",
        r"gemini-2\.5-flash",
        r"gemini-2\.5-flash-lite",
        r"gemini-2\.0-flash",
        r"flash",
        r"pro",
    )
    ranked: list[str] = []
    for pat in preferences:
        for name in eligible:
            if name not in ranked and re.search(pat, name, re.I):
                ranked.append(name)
    for name in eligible:
        if name not in ranked:
            ranked.append(name)
    return ranked


def pick_best_gemini_model(models_payload: list[dict[str, Any]]) -> Optional[str]:
    """Select the strongest available text/vision Flash model from Gemini /models output."""
    ranked = rank_gemini_models(models_payload)
    return ranked[0] if ranked else None


async def discover_gemini_models(api_key: str, client: Optional[httpx.AsyncClient] = None) -> list[str]:
    """Query Google AI Studio /v1beta/models and return ranked eligible Gemini models."""
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=20)
    try:
        res = await http.get(f"{GEMINI_BASE}/models", params={"key": api_key})
        if res.status_code >= 400:
            raise ProviderUnavailableError(f"Gemini model discovery failed: HTTP {res.status_code}")
        models = res.json().get("models") or []
        ranked = rank_gemini_models(models)
        if not ranked:
            raise ProviderUnavailableError("No eligible Gemini generateContent text model found")
        return ranked
    finally:
        if own_client:
            await http.aclose()


async def discover_gemini_model(api_key: str, client: Optional[httpx.AsyncClient] = None) -> str:
    """Query Google AI Studio /v1beta/models to find an active generateContent Gemini model."""
    return (await discover_gemini_models(api_key, client=client))[0]


def _image_part_gemini(path: Path) -> Optional[dict[str, Any]]:
    ext = path.suffix.lower()
    mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
    mime = mime_map.get(ext)
    if not mime or not path.exists() or path.stat().st_size > 8 * 1024 * 1024:
        return None
    b64 = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"inlineData": {"mimeType": mime, "data": b64}}


class GeminiToolClient:
    """Gemini AI Studio REST client supporting function calling, vision, and model auto-discovery."""

    def __init__(self, api_key: str, model: str = "") -> None:
        self.api_key = api_key
        self._model = _normalize_gemini_model(model) if model else ""

    async def _ensure_model(self, client: httpx.AsyncClient) -> str:
        if not self._model:
            self._model = await discover_gemini_model(self.api_key, client=client)
        return self._model

    async def _post_with_retry(
        self,
        client: httpx.AsyncClient,
        model: str,
        payload: dict[str, Any],
        on_progress: Optional[ProgressCallback] = None,
    ) -> httpx.Response:
        res: Optional[httpx.Response] = None
        for attempt in range(2):
            res = await client.post(
                f"{GEMINI_BASE}/{model}:generateContent",
                params={"key": self.api_key},
                json=payload,
            )
            if res.status_code not in {500, 502, 503, 504}:
                return res
            if on_progress:
                on_progress(f"[gemini] {model} returned HTTP {res.status_code} (attempt {attempt + 1}/2)")
            if attempt == 0:
                await asyncio.sleep(1.0)
        assert res is not None
        return res

    async def _run_with_model(
        self,
        *,
        client: httpx.AsyncClient,
        model: str,
        system_prompt: str,
        user_parts: list[dict[str, Any]],
        fn_decls: list[dict[str, Any]],
        execute_tool: ToolExecutor,
        max_steps: int,
        on_progress: Optional[ProgressCallback] = None,
    ) -> SolverResult:
        contents: list[dict[str, Any]] = [{"role": "user", "parts": list(user_parts)}]
        for step in range(1, max_steps + 1):
            if on_progress:
                on_progress(f"[gemini] {model} step {step}/{max_steps}...")
            payload = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": contents,
                "tools": [{"functionDeclarations": fn_decls}],
                "generationConfig": {"temperature": 0.1},
            }
            res = await self._post_with_retry(client, model, payload, on_progress=on_progress)
            if res.status_code in {404, 429, 500, 502, 503, 504}:
                raise ProviderUnavailableError(f"Gemini {model} HTTP {res.status_code}")
            if res.status_code >= 400:
                raise ProviderUnavailableError(f"Gemini HTTP {res.status_code}: {res.text[:200]}")

            data = res.json()
            candidates = data.get("candidates") or []
            if not candidates:
                raise ProviderUnavailableError("Gemini returned empty candidates")

            content = candidates[0].get("content") or {}
            parts = content.get("parts") or []
            contents.append({"role": "model", "parts": parts})

            calls = [p["functionCall"] for p in parts if "functionCall" in p]
            if not calls:
                text = "\n".join(str(p.get("text", "")) for p in parts if "text" in p).strip()
                if text:
                    return SolverResult(
                        answer=text,
                        reasoning="Direct model response",
                        provider="gemini",
                        model=model,
                        steps=step,
                    )
                raise ProviderUnavailableError("Gemini produced neither tool call nor text")

            response_parts: list[dict[str, Any]] = []
            for call in calls:
                name = str(call.get("name") or "")
                args = call.get("args") or {}
                if name == "final_answer":
                    return SolverResult(
                        answer=str(args.get("answer") or "").strip(),
                        reasoning=str(args.get("reasoning") or "").strip(),
                        provider="gemini",
                        model=model,
                        steps=step,
                        target_chat=str(args.get("target_chat") or "source").strip().lower(),
                    )
                if name == "defer_for_p2_group":
                    return SolverResult(
                        answer="__DEFER_P2__",
                        reasoning=str(args.get("reason") or "").strip(),
                        provider="gemini",
                        model=model,
                        steps=step,
                    )
                tool_out = await execute_tool(name, args)
                response_parts.append(
                    {"functionResponse": {"name": name, "response": {"result": tool_out}}}
                )
            contents.append({"role": "user", "parts": response_parts})

        raise ProviderUnavailableError(f"Gemini exceeded max_steps={max_steps} without final_answer")

    async def run_tool_loop(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tools: list[ToolSpec],
        execute_tool: ToolExecutor,
        image_paths: list[Path] = (),
        max_steps: int = 12,
        timeout_seconds: float = 180.0,
        on_progress: Optional[ProgressCallback] = None,
    ) -> SolverResult:
        if not self.api_key:
            raise ProviderUnavailableError("GEMINI_API_KEY not configured")

        fn_decls = [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in tools
        ]
        user_parts: list[dict[str, Any]] = [{"text": user_prompt}]
        for img in image_paths:
            part = _image_part_gemini(img)
            if part:
                user_parts.append(part)

        async with httpx.AsyncClient(timeout=min(30.0, max(10.0, timeout_seconds))) as client:
            if on_progress:
                on_progress("[gemini] discovering models...")
            discovered = await discover_gemini_models(self.api_key, client=client)
            candidates = ([self._model] if self._model else []) + [m for m in discovered if m != self._model]
            last_err = "no_models"
            for model in candidates[:3]:
                try:
                    result = await self._run_with_model(
                        client=client,
                        model=model,
                        system_prompt=system_prompt,
                        user_parts=user_parts,
                        fn_decls=fn_decls,
                        execute_tool=execute_tool,
                        max_steps=max_steps,
                        on_progress=on_progress,
                    )
                    self._model = model
                    return result
                except ProviderUnavailableError as exc:
                    last_err = str(exc)
                    if on_progress:
                        on_progress(f"[gemini] switching model after error: {last_err}")
                    continue
            raise ProviderUnavailableError(last_err)


def rank_groq_models(models_payload: list[dict[str, Any]]) -> list[str]:
    """Return active Groq chat models ordered by tool-use reliability."""
    eligible: list[str] = []
    for entry in models_payload:
        mid = str(entry.get("id") or "").strip()
        if not mid or _EXCLUDED_GROQ_RE.search(mid):
            continue
        if entry.get("active", True):
            eligible.append(mid)

    if not eligible:
        return []

    preferences = (
        r"^llama-3\.3-70b-versatile$",
        r"llama-3\.3.*70b",
        r"openai/gpt-oss-120b",
        r"openai/gpt-oss-20b",
        r"meta-llama/llama-4",
        r"llama-3\.1-8b-instant",
        r"qwen/qwen3-32b",
        r"70b",
        r"llama",
    )
    ranked: list[str] = []
    for pat in preferences:
        for mid in eligible:
            if mid not in ranked and re.search(pat, mid, re.I):
                ranked.append(mid)
    for mid in eligible:
        if mid not in ranked:
            ranked.append(mid)
    return ranked


async def discover_groq_models(api_key: str, client: Optional[httpx.AsyncClient] = None) -> list[str]:
    """Query Groq /openai/v1/models and return ranked eligible chat models."""
    own_client = client is None
    http = client or httpx.AsyncClient(timeout=20)
    try:
        res = await http.get(f"{GROQ_BASE}/models", headers={"Authorization": f"Bearer {api_key}"})
        if res.status_code >= 400:
            raise ProviderUnavailableError(f"Groq model discovery failed: HTTP {res.status_code}")
        models = res.json().get("data") or []
        ranked = rank_groq_models(models)
        if not ranked:
            raise ProviderUnavailableError("No eligible Groq chat model found")
        return ranked
    finally:
        if own_client:
            await http.aclose()


class GroqToolClient:
    """Groq OpenAI-compatible REST fallback client with tool calling and model auto-discovery."""

    def __init__(self, api_key: str, model: str = "llama-3.3-70b-versatile") -> None:
        self.api_key = api_key
        self.model = (model or "").strip()

    async def _run_with_model(
        self,
        *,
        client: httpx.AsyncClient,
        model: str,
        system_prompt: str,
        prompt_text: str,
        oai_tools: list[dict[str, Any]],
        execute_tool: ToolExecutor,
        max_steps: int,
        on_progress: Optional[ProgressCallback] = None,
    ) -> SolverResult:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt_text},
        ]
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        for step in range(1, max_steps + 1):
            if on_progress:
                on_progress(f"[groq] {model} step {step}/{max_steps}...")
            payload = {
                "model": model,
                "messages": messages,
                "tools": oai_tools,
                "tool_choice": "auto",
                "temperature": 0.1,
            }
            res = await client.post(GROQ_URL, headers=headers, json=payload)
            if res.status_code in {404, 429, 500, 502, 503, 504}:
                raise ProviderUnavailableError(f"Groq {model} HTTP {res.status_code}")
            if res.status_code == 400 and any(
                hint in res.text.lower()
                for hint in ("tool calling", "tool_use_failed", "model_not_found", "not supported")
            ):
                raise ProviderUnavailableError(f"Groq {model} tool/model error HTTP 400")
            if res.status_code >= 400:
                raise ProviderUnavailableError(f"Groq HTTP {res.status_code}: {res.text[:200]}")

            msg = (res.json().get("choices") or [{}])[0].get("message") or {}
            tool_calls = msg.get("tool_calls") or []
            messages.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    **({"tool_calls": tool_calls} if tool_calls else {}),
                }
            )

            if not tool_calls:
                text = str(msg.get("content") or "").strip()
                if text:
                    return SolverResult(
                        answer=text,
                        reasoning="Direct model response",
                        provider="groq",
                        model=model,
                        steps=step,
                    )
                if step < max_steps:
                    messages.append(
                        {
                            "role": "user",
                            "content": "Continue: call `final_answer` (or `defer_for_p2_group` if waiting for teammates) now.",
                        }
                    )
                    continue
                raise ProviderUnavailableError("Groq returned empty message")

            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = str(fn.get("name") or "")
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                except json.JSONDecodeError:
                    args = {}

                if name == "final_answer":
                    return SolverResult(
                        answer=str(args.get("answer") or "").strip(),
                        reasoning=str(args.get("reasoning") or "").strip(),
                        provider="groq",
                        model=model,
                        steps=step,
                        target_chat=str(args.get("target_chat") or "source").strip().lower(),
                    )
                if name == "defer_for_p2_group":
                    return SolverResult(
                        answer="__DEFER_P2__",
                        reasoning=str(args.get("reason") or "").strip(),
                        provider="groq",
                        model=model,
                        steps=step,
                    )
                tool_out = await execute_tool(name, args)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or f"call_{step}_{name}",
                        "content": json.dumps(tool_out, ensure_ascii=False),
                    }
                )

        raise ProviderUnavailableError(f"Groq exceeded max_steps={max_steps} without final_answer")

    async def run_tool_loop(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tools: list[ToolSpec],
        execute_tool: ToolExecutor,
        image_paths: list[Path] = (),
        max_steps: int = 12,
        timeout_seconds: float = 180.0,
        on_progress: Optional[ProgressCallback] = None,
    ) -> SolverResult:
        if not self.api_key:
            raise ProviderUnavailableError("GROQ_API_KEY not configured")

        oai_tools = [
            {
                "type": "function",
                "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
            }
            for t in tools
        ]

        prompt_text = user_prompt
        if image_paths:
            names = ", ".join(p.name for p in image_paths)
            prompt_text += f"\n\n[Note: image attachments saved in workspace: {names}. Inspect via python if needed.]"

        async with httpx.AsyncClient(timeout=min(30.0, max(10.0, timeout_seconds))) as client:
            discovered = await discover_groq_models(self.api_key, client=client)
            candidates = ([self.model] if self.model else []) + [m for m in discovered if m != self.model]
            last_err = "no_groq_models"
            for model in candidates[:4]:
                try:
                    result = await self._run_with_model(
                        client=client,
                        model=model,
                        system_prompt=system_prompt,
                        prompt_text=prompt_text,
                        oai_tools=oai_tools,
                        execute_tool=execute_tool,
                        max_steps=max_steps,
                        on_progress=on_progress,
                    )
                    self.model = model
                    return result
                except ProviderUnavailableError as exc:
                    last_err = str(exc)
                    if on_progress:
                        on_progress(f"[groq] switching model after error: {last_err}")
                    continue
            raise ProviderUnavailableError(last_err)


async def classify_message_with_llm(
    text: str,
    *,
    gemini_key: str = "",
    gemini_model: str = "",
    groq_key: str = "",
    groq_model: str = "llama-3.3-70b-versatile",
) -> str:
    """Read-only, tool-free contextual classifier JSON callback for `contextual_ai_classifier`."""
    prompt = (
        "Classify this Telegram message from @tdsiitmbot into one category: "
        "NEW_QUESTION, QUESTION_CONTINUATION, QUESTION_UPDATE, QUESTION_REMINDER, "
        "QUESTION_LIST, COMMAND_RESPONSE, ANSWER_RECORDED, ANSWER_ACCEPTED, "
        "ANSWER_REJECTED, ANSWER_FEEDBACK, DEADLINE_UPDATE, QUESTION_EXPIRED, "
        "QUESTION_ALREADY_ANSWERED, INFORMATIONAL_MESSAGE, ERROR_MESSAGE, UNKNOWN_MESSAGE.\n"
        'Return ONLY compact JSON: {"category":"...","recommended_action":"NO_REPLY","reason":"..."}\n\n'
        f"Message:\n{text[:3000]}"
    )
    if gemini_key:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                models = ([_normalize_gemini_model(gemini_model)] if gemini_model else []) + await discover_gemini_models(gemini_key, client)
                for model in dict.fromkeys(models[:3]):
                    res = await client.post(
                        f"{GEMINI_BASE}/{model}:generateContent",
                        params={"key": gemini_key},
                        json={
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
                        },
                    )
                    if res.status_code == 200:
                        return res.json()["candidates"][0]["content"]["parts"][0]["text"]
        except Exception:
            pass

    if groq_key:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                models = ([groq_model] if groq_model else []) + await discover_groq_models(groq_key, client)
                for model in dict.fromkeys(models[:3]):
                    res = await client.post(
                        GROQ_URL,
                        headers={"Authorization": f"Bearer {groq_key}"},
                        json={
                            "model": model,
                            "messages": [{"role": "user", "content": prompt}],
                            "temperature": 0.0,
                        },
                    )
                    if res.status_code == 200:
                        return res.json()["choices"][0]["message"]["content"]
        except Exception:
            pass

    return '{"category":"UNKNOWN_MESSAGE","recommended_action":"NO_REPLY","reason":"classifier_unavailable"}'
