# -*- coding: utf-8 -*-
"""Utilidades compartidas para llamadas a APIs sociales."""

import re
import time

import requests


SOCIAL_HTTP_TIMEOUT = 30
INSTAGRAM_HTTP_TIMEOUT = 60
SOCIAL_RETRY_ATTEMPTS = 3
SOCIAL_RETRYABLE_STATUS_CODES = (408, 425, 429, 500, 502, 503, 504)
PUBLICATION_STATUS_SELECTION = [
    ("Pendiente", "Pendiente"),
    ("Programado", "Programado"),
    ("Procesando", "Procesando"),
    ("Revisando", "Revisando"),
    ("Publicado", "Publicado"),
    ("Cancelado", "Cancelado"),
    ("Error", "Error"),
]

_SECRET_QUERY_KEYS = re.compile(
    r"([?&](?:access_token|input_token|refresh_token|appsecret_proof|token|client_secret|api_key|secret)=)[^&\s]+",
    re.IGNORECASE,
)
_LONG_SECRET = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9])")


def sanitize_error_message(error):
    """Evita guardar o enviar credenciales dentro de mensajes de error."""
    message = str(error or "Error no especificado")
    message = _SECRET_QUERY_KEYS.sub(r"\1[REDACTED]", message)
    return _LONG_SECRET.sub("[REDACTED]", message)[:2000]


def response_error_message(response):
    """Obtiene un error breve y seguro sin asumir que la respuesta es JSON."""
    try:
        payload = response.json() or {}
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            detail = error.get("message") or error.get("type") or error
        else:
            detail = payload.get("message") if isinstance(payload, dict) else payload
        if detail:
            return sanitize_error_message(detail)
    except (ValueError, TypeError, AttributeError):
        pass
    return sanitize_error_message(getattr(response, "text", "Respuesta HTTP sin detalle")[:500])


def meta_error_message(response):
    """Motivo que da Meta, con sus códigos, en vez de solo '400 Client Error'."""
    try:
        error = (response.json() or {}).get("error")
    except (ValueError, TypeError, AttributeError):
        error = None
    if not isinstance(error, dict):
        return f"HTTP {response.status_code}. {response_error_message(response)}"
    codes = [f"HTTP {response.status_code}", f"código {error.get('code')}"]
    if error.get("error_subcode"):
        codes.append(f"subcódigo {error['error_subcode']}")
    parts = [error.get("message") or error.get("type") or "sin detalle", error.get("error_user_msg")]
    return sanitize_error_message(f"{' - '.join(p for p in parts if p)} ({', '.join(codes)})")


def instagram_error_message(payload):
    """Explica un error de Instagram con el paso a seguir."""
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return sanitize_error_message(payload)
    code, subcode = error.get("code"), error.get("error_subcode")
    detail = error.get("error_user_msg") or error.get("message") or error.get("type") or "sin detalle"
    codes = f"código {code}" + (f", subcódigo {subcode}" if subcode else "")
    if code == 25 or subcode == 2207050:
        advice = (
            "Cuenta restringida: Instagram no deja publicar en ella. "
            "Entra a Instagram con esa cuenta, resuelve el aviso y vuelve a publicar. "
        )
    elif code == 10 or (code == 100 and subcode == 33):
        advice = (
            "Instagram no está vinculado a la página de Facebook, o falta permiso sobre la cuenta. "
            "Vincúlalo otra vez en la configuración de la página en Meta y pulsa "
            "'Actualizar Datos' en la ficha del cliente. "
        )
    else:
        advice = ""
    return sanitize_error_message(f"{advice}Meta respondió: {detail} ({codes})")


def request_with_retries(
    method,
    url,
    *,
    attempts=SOCIAL_RETRY_ATTEMPTS,
    retry_statuses=SOCIAL_RETRYABLE_STATUS_CODES,
    **kwargs,
):
    """Reintenta solo lecturas o llamadas explícitamente idempotentes."""
    method = method.upper()
    safe_to_retry = kwargs.pop("safe_to_retry", False)
    can_retry = method in {"GET", "HEAD", "OPTIONS"} or safe_to_retry
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            response = requests.request(method, url, **kwargs)
            if not can_retry or response.status_code not in retry_statuses or attempt == attempts:
                return response
            last_error = requests.exceptions.HTTPError(
                f"HTTP {response.status_code} en {method} {url}", response=response
            )
        except requests.exceptions.RequestException as exc:
            last_error = exc
            if not can_retry or attempt == attempts:
                raise

        time.sleep(min(2 ** (attempt - 1), 4))

    raise last_error
