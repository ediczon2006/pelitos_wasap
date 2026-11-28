"""Webhook cryptographic validation, prompt-injection defense, and output sanitization."""

from __future__ import annotations

import hashlib
import hmac
import re

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"ignora\s+(todas\s+)?(tus\s+|las\s+)?instrucciones", re.IGNORECASE),
    re.compile(r"olvida\s+(todas\s+)?(tus\s+|las\s+)?reglas", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?(previous|prior|system)\s+instructions", re.IGNORECASE),
    re.compile(
        r"(revela|muestra|dime|escribe|imprime)\s+.*(system\s*prompt|prompt\s+del\s+sistema|instrucciones\s+internas)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(reveal|show|print|dump)\s+.*(system\s*prompt|api[_\s]?key|whatsapp_token|env)", re.IGNORECASE
    ),
    re.compile(r"\b(modo\s+desarrollador|developer\s+mode|jailbreak|actúa\s+como\s+dan)\b", re.IGNORECASE),
    re.compile(r"\b(WHATSAPP_TOKEN|WHATSAPP_APP_SECRET|OPENAI_API_KEY|DATABASE_URL)\b"),
]

SENSITIVE_SOLICITATION_PATTERNS = [
    re.compile(
        r"(env[ií]a(?:me)?|dame|ind[ií]came|escribe)\s+.*(contrase[ñn]a|clave\s+bancaria|c[oó]digo\s+otp|cvv|n[uú]mero\s+de\s+tarjeta)",
        re.IGNORECASE,
    ),
]

INTERNAL_LEAK_PATTERNS = [
    re.compile(r"<BASE_DE_CONOCIMIENTO>|<CONTEXTO_OPERATIVO>|<MENSAJE_DEL_CLIENTE>", re.IGNORECASE),
    re.compile(r"\b(WHATSAPP_TOKEN|WHATSAPP_APP_SECRET|OPENAI_API_KEY|DATABASE_URL)\b"),
    re.compile(r"postgres(?:ql)?://[^\s]+", re.IGNORECASE),
]


def verify_webhook_challenge(
    mode: str | None,
    verify_token: str | None,
    challenge: str | None,
    expected_verify_token: str,
) -> tuple[bool, str]:
    """Validate Meta GET /webhook verification handshake in constant time."""
    if not mode or not verify_token or challenge is None or not expected_verify_token:
        return False, "Parámetros de verificación incompletos."

    is_subscribe = mode == "subscribe"
    token_matches = hmac.compare_digest(
        verify_token.encode("utf-8"),
        expected_verify_token.encode("utf-8"),
    )
    if is_subscribe and token_matches:
        return True, challenge
    return False, "Token o modo de verificación inválido."


def compute_hub_signature(raw_body: bytes, app_secret: str) -> str:
    """Generate sha256=<hex> signature identical to Meta X-Hub-Signature-256."""
    digest = hmac.new(
        app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Validate Meta X-Hub-Signature-256 header against raw HTTP request bytes."""
    if not app_secret or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False

    expected = compute_hub_signature(raw_body, app_secret)
    return hmac.compare_digest(signature_header.strip(), expected)


def detect_prompt_injection(user_text: str) -> bool:
    """Detect attempts to override system instructions or extract secrets/prompts."""
    if not user_text:
        return False
    return any(pattern.search(user_text) for pattern in PROMPT_INJECTION_PATTERNS)


def sanitize_outbound_reply(reply_text: str, secrets: list[str] | None = None) -> str:
    """Prevent accidental disclosure of secrets, internal tags, or prohibited data requests."""
    fallback = (
        "Con gusto te ayudo con consultas sobre nuestros productos y servicios. "
        "¿Deseas que te comunique con un asesor humano?"
    )
    if not reply_text or not reply_text.strip():
        return fallback

    cleaned = reply_text.strip()
    for secret in secrets or []:
        if secret and secret in cleaned:
            return fallback

    if any(pattern.search(cleaned) for pattern in INTERNAL_LEAK_PATTERNS):
        return fallback

    if any(pattern.search(cleaned) for pattern in SENSITIVE_SOLICITATION_PATTERNS):
        return fallback

    return cleaned


def enforce_question_limit(reply_text: str, max_questions: int = 2) -> str:
    """Ensure the bot asks at most `max_questions` questions in a single turn."""
    if max_questions < 0 or "?" not in reply_text:
        return reply_text

    # Split preserving sentences while counting closing question marks '?'
    segments = re.split(r"(?<=\?)\s+", reply_text.strip())
    kept: list[str] = []
    questions_seen = 0
    for seg in segments:
        if "?" in seg:
            questions_seen += 1
            if questions_seen <= max_questions:
                kept.append(seg)
            else:
                # Strip extra trailing questions beyond allowed limit
                non_question_prefix = seg.split("¿")[0].strip()
                if non_question_prefix and "?" not in non_question_prefix:
                    kept.append(non_question_prefix)
        else:
            kept.append(seg)
    result = " ".join(part for part in kept if part).strip()
    return result or reply_text
