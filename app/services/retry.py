"""HTTP retry helper with exponential backoff and jitter for transient failures."""

from __future__ import annotations

import contextlib
import logging
import random
import time
from collections.abc import Callable
from typing import Any

import requests

TRANSIENT_STATUS_CODES = {408, 429, 500, 502, 503, 504}


class ExternalServiceError(RuntimeError):
    """Raised when an external API call fails permanently or exhausts retries."""

    def __init__(self, message: str, status_code: int | None = None, response_body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body


def post_json_with_backoff(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float = 15.0,
    max_retries: int = 3,
    base_delay_seconds: float = 0.5,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    service_name: str = "external_api",
) -> dict[str, Any]:
    """
    Send a JSON POST request and retry transient network/5xx/429 errors
    with exponential backoff + full jitter.
    """
    http = session or requests.Session()
    log = logger or logging.getLogger("whatsapp_bot")

    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            response = http.post(
                url,
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
            )
            if 200 <= response.status_code < 300:
                if not response.content:
                    return {}
                return response.json()

            if response.status_code in TRANSIENT_STATUS_CODES and attempt < max_retries:
                retry_after = response.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = min(float(retry_after), 15.0)
                else:
                    exp_delay = base_delay_seconds * (2**attempt)
                    delay = exp_delay + random.uniform(0.0, exp_delay * 0.2)

                log.warning(
                    "Error transitorio HTTP; aplicando reintento con backoff exponencial.",
                    extra={
                        "event": "http_retry",
                        "context": {
                            "service": service_name,
                            "status_code": response.status_code,
                            "attempt": attempt + 1,
                            "max_retries": max_retries,
                            "delay_seconds": round(delay, 3),
                        },
                    },
                )
                sleep_fn(delay)
                continue

            raise ExternalServiceError(
                f"{service_name} respondió con estado HTTP {response.status_code}",
                status_code=response.status_code,
                response_body=response.text[:500],
            )

        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt < max_retries:
                exp_delay = base_delay_seconds * (2**attempt)
                delay = exp_delay + random.uniform(0.0, exp_delay * 0.2)
                log.warning(
                    "Fallo de red transitorio; reintentando con backoff exponencial.",
                    extra={
                        "event": "network_retry",
                        "context": {
                            "service": service_name,
                            "attempt": attempt + 1,
                            "max_retries": max_retries,
                            "delay_seconds": round(delay, 3),
                            "error_type": type(exc).__name__,
                        },
                    },
                )
                sleep_fn(delay)
                continue
            raise ExternalServiceError(
                f"{service_name} agotó los reintentos por error de red: {type(exc).__name__}"
            ) from exc

    raise ExternalServiceError(f"{service_name} falló tras {max_retries + 1} intentos.") from last_exc


def request_with_backoff(
    method: str,
    url: str,
    headers: dict[str, str],
    data: dict[str, Any] | None = None,
    files_factory: Callable[[], dict[str, Any]] | None = None,
    timeout_seconds: float = 60.0,
    max_retries: int = 3,
    base_delay_seconds: float = 0.5,
    session: requests.Session | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    logger: logging.Logger | None = None,
    service_name: str = "external_api",
) -> dict[str, Any]:
    """
    Execute multipart/form-data POST or DELETE HTTP calls with exponential backoff + jitter.
    `files_factory` re-opens file streams cleanly on each retry attempt.
    """
    http = session or requests.Session()
    log = logger or logging.getLogger("whatsapp_bot")
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        files_dict = files_factory() if files_factory else None
        try:
            if method.upper() == "DELETE":
                response = http.delete(url, headers=headers, timeout=timeout_seconds)
            else:
                response = http.post(
                    url,
                    headers=headers,
                    data=data,
                    files=files_dict,
                    timeout=timeout_seconds,
                )

            if 200 <= response.status_code < 300:
                if not response.content:
                    return {}
                return response.json()

            if response.status_code in TRANSIENT_STATUS_CODES and attempt < max_retries:
                exp_delay = base_delay_seconds * (2**attempt)
                delay = exp_delay + random.uniform(0.0, exp_delay * 0.2)
                log.warning(
                    "Error transitorio HTTP en operación multimedia; reintentando.",
                    extra={
                        "event": "http_retry",
                        "context": {
                            "service": service_name,
                            "status_code": response.status_code,
                            "attempt": attempt + 1,
                        },
                    },
                )
                sleep_fn(delay)
                continue

            raise ExternalServiceError(
                f"{service_name} respondió con estado HTTP {response.status_code}",
                status_code=response.status_code,
                response_body=response.text[:500],
            )
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_exc = exc
            if attempt < max_retries:
                exp_delay = base_delay_seconds * (2**attempt)
                delay = exp_delay + random.uniform(0.0, exp_delay * 0.2)
                sleep_fn(delay)
                continue
            raise ExternalServiceError(
                f"{service_name} agotó los reintentos por error de red: {type(exc).__name__}"
            ) from exc
        finally:
            if files_dict:
                for val in files_dict.values():
                    if isinstance(val, tuple) and len(val) >= 2 and hasattr(val[1], "close"):
                        with contextlib.suppress(Exception):
                            val[1].close()

    raise ExternalServiceError(f"{service_name} falló tras {max_retries + 1} intentos.") from last_exc
