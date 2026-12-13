"""AWS Rescue Lambda handler.

Routes two HTTP API (payload v2.0) requests:

  POST /diagnose  -> ask Amazon Bedrock (Nova Lite) to diagnose an error log,
                     persist the result in DynamoDB, and return strict JSON.
  GET  /history   -> return the 5 most recent stored diagnoses.

The diagnose endpoint is designed to *never* fail: if Bedrock throttles,
hits a quota, or returns something unparseable, a well-structured fallback
diagnosis is returned instead (HTTP 200).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

TABLE_NAME = os.environ["TABLE_NAME"]
MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
REGION = os.environ.get("AWS_REGION", "us-east-2")

# The 5 fields every diagnosis must contain.
REQUIRED_FIELDS = (
    "categoria",
    "causa_probable",
    "solucion_pasos",
    "comando_verificacion",
    "documentacion_url",
)

# Bedrock errors that indicate the service is temporarily unavailable to us.
_THROTTLE_CODES = {
    "ThrottlingException",
    "TooManyRequestsException",
    "ServiceQuotaExceededException",
    "ServiceUnavailableException",
    "ModelTimeoutException",
    "ModelNotReadyException",
}

# boto3 clients are created once and reused across warm invocations.
_dynamodb = boto3.resource("dynamodb", region_name=REGION)
_table = _dynamodb.Table(TABLE_NAME)
_bedrock = boto3.client(
    "bedrock-runtime",
    region_name=REGION,
    config=Config(retries={"max_attempts": 2, "mode": "standard"}),
)

_SYSTEM_PROMPT = (
    "Eres un ingeniero SRE (Site Reliability Engineer) experto en AWS y sistemas "
    "distribuidos. Diagnosticas errores de produccion de forma precisa y accionable. "
    "Respondes SIEMPRE en espanol y EXCLUSIVAMENTE con un objeto JSON valido, sin "
    "texto antes ni despues, sin bloques de codigo markdown. El JSON debe tener "
    "exactamente estas 5 claves:\n"
    '  "categoria": string (ej. "Red", "Base de datos", "Permisos IAM", "Configuracion", "Recursos/Capacidad"),\n'
    '  "causa_probable": string (una frase concisa con la causa raiz mas probable),\n'
    '  "solucion_pasos": array de strings (pasos ordenados y concretos para resolverlo),\n'
    '  "comando_verificacion": string (un comando CLI/shell para verificar o confirmar el diagnostico),\n'
    '  "documentacion_url": string (una URL oficial de documentacion relevante).\n'
    "No incluyas ninguna otra clave."
)


# --------------------------------------------------------------------------- #
# Lambda entry point
# --------------------------------------------------------------------------- #
def handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    route_key = event.get("routeKey", "")
    method = (
        event.get("requestContext", {}).get("http", {}).get("method", "")
        or (route_key.split(" ")[0] if " " in route_key else "")
    )
    raw_path = event.get("rawPath", "") or (
        route_key.split(" ")[1] if " " in route_key else ""
    )

    try:
        if method == "POST" and raw_path.endswith("/diagnose"):
            return _handle_diagnose(event)
        if method == "GET" and raw_path.endswith("/history"):
            return _handle_history()
        return _response(404, {"error": "Not found", "path": raw_path, "method": method})
    except Exception as exc:  # noqa: BLE001 - last-resort safety net
        print(f"[ERROR] Unhandled exception: {exc!r}")
        return _response(500, {"error": "Internal error"})


# --------------------------------------------------------------------------- #
# POST /diagnose
# --------------------------------------------------------------------------- #
def _handle_diagnose(event: Dict[str, Any]) -> Dict[str, Any]:
    body = _parse_body(event)
    error_log = str(body.get("error_log", "")).strip()
    user_context = str(body.get("context", "")).strip()

    if not error_log:
        return _response(400, {"error": "El campo 'error_log' es obligatorio."})

    diagnosis, source = _diagnose_with_bedrock(error_log, user_context)

    item_id = str(uuid.uuid4())
    created_at = datetime.now(timezone.utc).isoformat()
    item = {
        "id": item_id,
        "created_at": created_at,
        # Epoch millis as a sort value for "latest" queries.
        "created_ms": int(time.time() * 1000),
        "source": source,  # "bedrock" or "fallback"
        "error_log": error_log[:8000],
        "context": user_context[:4000],
        "diagnostico": diagnosis,
    }

    _save_item(item)

    return _response(
        200,
        {
            "id": item_id,
            "created_at": created_at,
            "source": source,
            "diagnostico": diagnosis,
        },
    )


def _diagnose_with_bedrock(error_log: str, user_context: str):
    """Return (diagnosis_dict, source). Never raises for Bedrock issues."""
    user_message = (
        "Diagnostica el siguiente error de produccion.\n\n"
        f"=== ERROR LOG ===\n{error_log}\n\n"
        f"=== CONTEXTO ADICIONAL ===\n{user_context or 'No proporcionado'}\n\n"
        "Devuelve unicamente el JSON con las 5 claves requeridas."
    )

    try:
        response = _bedrock.converse(
            modelId=MODEL_ID,
            system=[{"text": _SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": user_message}]}],
            inferenceConfig={"maxTokens": 1024, "temperature": 0.2, "topP": 0.9},
        )
        text = response["output"]["message"]["content"][0]["text"]
        parsed = _parse_model_json(text)
        return _normalize_diagnosis(parsed), "bedrock"

    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        print(f"[WARN] Bedrock ClientError ({code}); using fallback diagnosis.")
        if code in _THROTTLE_CODES:
            return _fallback_diagnosis(error_log, reason="throttling_or_quota"), "fallback"
        return _fallback_diagnosis(error_log, reason=f"bedrock_error:{code}"), "fallback"

    except Exception as exc:  # noqa: BLE001 - parse/shape errors, etc.
        print(f"[WARN] Bedrock call failed ({exc!r}); using fallback diagnosis.")
        return _fallback_diagnosis(error_log, reason="unexpected_error"), "fallback"


def _parse_model_json(text: str) -> Dict[str, Any]:
    """Extract a JSON object from the model's text output."""
    text = text.strip()
    # Strip markdown code fences if the model added them despite instructions.
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start : end + 1])
        raise


def _normalize_diagnosis(data: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce the model output into the strict 5-field shape."""
    pasos = data.get("solucion_pasos", [])
    if isinstance(pasos, str):
        pasos = [p.strip() for p in pasos.splitlines() if p.strip()] or [pasos]
    elif not isinstance(pasos, list):
        pasos = [str(pasos)]
    pasos = [str(p) for p in pasos]

    return {
        "categoria": str(data.get("categoria", "Sin categoria")),
        "causa_probable": str(data.get("causa_probable", "No determinada")),
        "solucion_pasos": pasos,
        "comando_verificacion": str(data.get("comando_verificacion", "")),
        "documentacion_url": str(
            data.get("documentacion_url", "https://docs.aws.amazon.com/")
        ),
    }


def _fallback_diagnosis(error_log: str, reason: str) -> Dict[str, Any]:
    """Structured backup diagnosis so the endpoint never fails."""
    snippet = error_log[:200].replace("\n", " ")
    return {
        "categoria": "Indeterminada (diagnostico de respaldo)",
        "causa_probable": (
            "El servicio de diagnostico con IA no estuvo disponible temporalmente "
            f"(motivo: {reason}). Se entrega un analisis generico basado en el log. "
            f"Fragmento analizado: '{snippet}'."
        ),
        "solucion_pasos": [
            "Revisa el mensaje de error completo e identifica el servicio o componente que lo origina.",
            "Consulta las metricas y logs en CloudWatch del recurso afectado en la ventana del incidente.",
            "Verifica permisos IAM, limites de servicio (Service Quotas) y conectividad de red relacionados.",
            "Reintenta la operacion aplicando backoff exponencial si el error parece transitorio.",
            "Vuelve a ejecutar /diagnose en unos minutos para obtener el analisis asistido por IA.",
        ],
        "comando_verificacion": (
            "aws logs tail /aws/lambda/<tu-funcion> --since 15m --follow"
        ),
        "documentacion_url": "https://docs.aws.amazon.com/awssupport/latest/user/troubleshooting.html",
    }


# --------------------------------------------------------------------------- #
# GET /history
# --------------------------------------------------------------------------- #
def _handle_history() -> Dict[str, Any]:
    # Small table: scan then sort by recency, return the newest 5.
    result = _table.scan(
        ProjectionExpression="id, created_at, created_ms, #s, diagnostico",
        ExpressionAttributeNames={"#s": "source"},
    )
    items: List[Dict[str, Any]] = result.get("Items", [])
    items.sort(key=lambda i: i.get("created_ms", 0), reverse=True)
    latest = items[:5]
    return _response(200, {"count": len(latest), "items": _to_jsonable(latest)})


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _save_item(item: Dict[str, Any]) -> None:
    try:
        _table.put_item(Item=item)
    except ClientError as exc:
        # Persisting failure must not break the response to the caller.
        print(f"[WARN] Could not save diagnosis to DynamoDB: {exc!r}")


def _parse_body(event: Dict[str, Any]) -> Dict[str, Any]:
    raw = event.get("body")
    if not raw:
        return {}
    if event.get("isBase64Encoded"):
        import base64

        raw = base64.b64decode(raw).decode("utf-8")
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _to_jsonable(obj: Any) -> Any:
    """Convert DynamoDB Decimals to int/float recursively."""
    if isinstance(obj, list):
        return [_to_jsonable(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj


def _response(status: int, body: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Access-Control-Allow-Origin": "*",
        },
        "body": json.dumps(body, ensure_ascii=False),
    }
