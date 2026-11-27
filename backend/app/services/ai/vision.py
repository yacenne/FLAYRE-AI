"""
Vision AI Service

Screenshot analysis using Google GenAI SDK (`google-genai`), with optional
Ollama or OpenRouter Vision LLM support.
"""

import base64
import binascii
import json
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import httpx
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from app.config import settings
from app.core.exceptions import AIServiceError
from app.core.logging import get_logger
from app.models.conversation import (
    AnalysisContext,
    Participant,
    Platform,
    ToneType,
    VisualElement,
)
from app.services.ai.prompts import ANALYSIS_PROMPT

logger = get_logger(__name__)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMINI_FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.7-flash"]
VALID_PLATFORMS = {p.value for p in Platform}


@dataclass
class GeneratedResponse:
    """AI-generated response suggestion item."""
    tone: ToneType
    content: str


@dataclass
class AnalysisResult:
    """Aggregated result from Vision AI analysis."""
    platform: str
    context: AnalysisContext
    visual_elements: List[VisualElement] = field(default_factory=list)
    participants: List[Participant] = field(default_factory=list)
    responses: List[GeneratedResponse] = field(default_factory=list)
    model_used: Optional[str] = None


def _extract_image_data(screenshot_base64: str) -> Tuple[bytes, str, str]:
    """Parse base64 string or data URI into raw bytes, MIME type, and clean base64."""
    mime_type = "image/png"
    b64_payload = screenshot_base64.strip()

    if b64_payload.startswith("data:") and "," in b64_payload:
        header, b64_payload = b64_payload.split(",", 1)
        mime_match = re.match(r"data:([^;]+);base64", header, re.IGNORECASE)
        if mime_match:
            mime_type = mime_match.group(1).lower()
    elif "," in b64_payload:
        b64_payload = b64_payload.split(",", 1)[1]

    try:
        image_bytes = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AIServiceError("Invalid screenshot image data") from exc

    return image_bytes, mime_type, b64_payload


def _build_user_prompt(platform: Optional[str], additional_context: Optional[str]) -> str:
    """Construct user prompt with optional platform and context hints."""
    hints: List[str] = []
    if platform:
        hints.append(f"Platform: {platform}.")
    if additional_context:
        hints.append(f"Additional context: {additional_context}")
    suffix = f" {' '.join(hints)}" if hints else ""
    return f"Analyze this conversation screenshot and generate response suggestions.{suffix}"


async def _analyze_with_google_genai(
    image_bytes: bytes,
    mime_type: str,
    user_prompt: str,
) -> Tuple[str, str]:
    """Run multimodal screenshot analysis via the Google GenAI SDK with model fallback."""
    api_key = settings.gemini_api_key or settings.google_api_key
    if not api_key:
        raise AIServiceError("Gemini API key is not configured")

    models_to_try: List[str] = [settings.vision_model]
    for fallback in GEMINI_FALLBACK_MODELS:
        if fallback not in models_to_try:
            models_to_try.append(fallback)

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=120_000),
    )

    last_error = "Unknown error"
    async with client.aio as aclient:
        for model in models_to_try:
            try:
                logger.info(f"Attempting Google GenAI analysis using {model}")
                response = await aclient.models.generate_content(
                    model=model,
                    contents=[
                        user_prompt,
                        types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                    ],
                    config=types.GenerateContentConfig(
                        system_instruction=ANALYSIS_PROMPT,
                        temperature=0.7,
                        max_output_tokens=2000,
                        response_mime_type="application/json",
                    ),
                )
                content = (response.text or "").strip()
                if not content:
                    last_error = "Empty response from model"
                    logger.warning(f"Google GenAI model {model} returned empty content, trying fallback...")
                    continue
                return content, model
            except genai_errors.APIError as exc:
                logger.warning(f"Google GenAI model {model} error ({exc.code}): {exc.message}")
                last_error = f"{exc.code}: {exc.message}"
            except (TimeoutError, httpx.TimeoutException):
                logger.warning(f"Google GenAI model {model} timed out, trying fallback...")
                last_error = "Timeout"
            except Exception as exc:
                logger.warning(f"Google GenAI model {model} failed: {exc}, trying fallback...")
                last_error = str(exc)

    raise AIServiceError(f"All Google GenAI models failed. Last error: {last_error}")


async def _analyze_with_openai_compatible(
    b64_payload: str,
    mime_type: str,
    user_prompt: str,
) -> Tuple[str, str]:
    """Run vision analysis via Ollama or OpenRouter OpenAI-compatible endpoint."""
    if settings.use_ollama:
        api_url = f"{settings.ollama_url}/v1/chat/completions"
        models_to_try = [settings.ollama_vision_model]
        headers = {"Content-Type": "application/json"}
        if settings.ollama_api_key:
            headers["Authorization"] = f"Bearer {settings.ollama_api_key}"
        logger.info(f"Using Ollama Vision ({settings.ollama_vision_model}) at {api_url}")
    else:
        api_url = OPENROUTER_URL
        models_to_try = [settings.vision_model]
        for fb in ["inclusionai/ling-3.2-flash:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"]:
            if fb not in models_to_try:
                models_to_try.append(fb)
        headers = {
            "Authorization": f"Bearer {settings.openrouter_api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": settings.frontend_url,
            "X-Title": "flayre.ai",
        }

    last_error = "Unknown error"
    for model in models_to_try:
        try:
            logger.info(f"Attempting Vision AI analysis using {model}")
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    api_url,
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": ANALYSIS_PROMPT},
                            {
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": user_prompt},
                                    {
                                        "type": "image_url",
                                        "image_url": {
                                            "url": f"data:{mime_type};base64,{b64_payload}"
                                        },
                                    },
                                ],
                            },
                        ],
                        "max_tokens": 2000,
                        "temperature": 0.7,
                    },
                )
            if response.status_code != 200:
                error_text = response.text[:500] if response.text else "No response body"
                logger.warning(f"Vision model {model} returned status {response.status_code}: {error_text}")
                last_error = f"{response.status_code}: {error_text}"
                continue

            data = response.json()
            choices = data.get("choices") or []
            content = choices[0].get("message", {}).get("content", "") if choices else ""
            return content, model
        except httpx.TimeoutException:
            logger.warning(f"Vision model {model} timed out, trying fallback...")
            last_error = "Timeout"
        except Exception as exc:
            logger.warning(f"Vision model {model} failed: {exc}, trying fallback...")
            last_error = str(exc)

    raise AIServiceError(f"All vision models failed. Last error: {last_error}")


async def analyze_screenshot(
    screenshot_base64: str,
    platform: Optional[str] = None,
    additional_context: Optional[str] = None
) -> AnalysisResult:
    """
    Analyze a screenshot using Vision AI.

    Args:
        screenshot_base64: Base64 encoded screenshot image (raw or data URI)
        platform: Optional platform hint (e.g. 'whatsapp', 'instagram')
        additional_context: Optional user-provided context

    Returns:
        AnalysisResult containing detected context, visual elements, participants, and responses.
    """
    image_bytes, mime_type, b64_payload = _extract_image_data(screenshot_base64)
    user_prompt = _build_user_prompt(platform, additional_context)

    try:
        if not settings.use_ollama and settings.ai_provider in ("gemini", "google_genai"):
            content, model_used = await _analyze_with_google_genai(image_bytes, mime_type, user_prompt)
        else:
            content, model_used = await _analyze_with_openai_compatible(b64_payload, mime_type, user_prompt)

        result = parse_ai_response(content, platform)
        result.model_used = model_used
        logger.info(f"Vision AI analysis successfully completed using {model_used}")
        return result

    except AIServiceError:
        raise
    except Exception as e:
        logger.error(f"Vision AI execution error: {e}", exc_info=True)
        raise AIServiceError(f"Vision AI failed: {str(e)}")


def parse_ai_response(content: str, platform_hint: Optional[str] = None) -> AnalysisResult:
    """
    Parse the AI JSON response into structured dataclass objects.
    Provides robust fallbacks if the model returns non-JSON or partial text.
    """
    detected_platform = platform_hint if platform_hint in VALID_PLATFORMS else "other"
    context = AnalysisContext(
        summary="Conversation analysis",
        tone="neutral",
        relationship_type="unknown",
        key_topics=[]
    )
    visual_elements: List[VisualElement] = []
    participants: List[Participant] = []
    responses: List[GeneratedResponse] = []

    try:
        json_match = re.search(r'\{[\s\S]*\}', content)
        if json_match:
            data = json.loads(json_match.group())

            if "platform" in data and isinstance(data["platform"], str):
                candidate_platform = data["platform"].strip().lower()
                if candidate_platform in VALID_PLATFORMS:
                    detected_platform = candidate_platform

            if "context" in data and isinstance(data["context"], dict):
                ctx = data["context"]
                context = AnalysisContext(
                    summary=ctx.get("summary", "Conversation analysis"),
                    tone=ctx.get("tone", "neutral"),
                    relationship_type=ctx.get("relationship_type", "unknown"),
                    key_topics=ctx.get("key_topics", []),
                    emotional_state=ctx.get("emotional_state"),
                    urgency_level=ctx.get("urgency_level")
                )

            if "visual_elements" in data and isinstance(data["visual_elements"], list):
                for ve in data["visual_elements"]:
                    if isinstance(ve, dict):
                        visual_elements.append(VisualElement(
                            type=ve.get("type", "unknown"),
                            description=ve.get("description", ""),
                            context=ve.get("context"),
                            sender=ve.get("sender")
                        ))

            if "participants" in data and isinstance(data["participants"], list):
                for p in data["participants"]:
                    if isinstance(p, dict):
                        participants.append(Participant(
                            name=p.get("name", "Unknown"),
                            is_user=p.get("is_user", False),
                            message_count=p.get("message_count")
                        ))

            if "responses" in data and isinstance(data["responses"], list):
                for r in data["responses"]:
                    if isinstance(r, dict):
                        tone_str = str(r.get("tone", "direct")).lower()
                        if "warm" in tone_str:
                            tone = ToneType.WARM
                        elif "playful" in tone_str or "humorous" in tone_str:
                            tone = ToneType.PLAYFUL
                        else:
                            tone = ToneType.DIRECT

                        responses.append(GeneratedResponse(
                            tone=tone,
                            content=r.get("content", "")
                        ))

    except json.JSONDecodeError:
        logger.warning("Could not parse AI response as JSON, using fallback suggestions")
        responses = [
            GeneratedResponse(
                tone=ToneType.WARM,
                content="I appreciate you reaching out. Let's talk more about this!"
            ),
            GeneratedResponse(
                tone=ToneType.DIRECT,
                content="Thanks for the update. What are the next steps?"
            ),
            GeneratedResponse(
                tone=ToneType.PLAYFUL,
                content="Sounds great! 😄 Let's make it happen!"
            )
        ]

    if len(responses) < 3:
        defaults = [
            GeneratedResponse(tone=ToneType.WARM, content="I appreciate you sharing this with me."),
            GeneratedResponse(tone=ToneType.DIRECT, content="Got it! Let me know what you think."),
            GeneratedResponse(tone=ToneType.PLAYFUL, content="That's awesome! 🎉")
        ]
        for default in defaults:
            if len(responses) >= 3:
                break
            if not any(r.tone == default.tone for r in responses):
                responses.append(default)

    return AnalysisResult(
        platform=detected_platform,
        context=context,
        visual_elements=visual_elements,
        participants=participants,
        responses=responses[:3]
    )
