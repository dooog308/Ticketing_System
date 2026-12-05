import json
import base64
from datetime import datetime
from uuid import UUID
import logging
import os
import re

import boto3
from botocore.config import Config

s3 = boto3.client("s3")
worker = boto3.client(
    "lambda",
    config=Config(
        connect_timeout=3, read_timeout=20, retries={"total_max_attempts": 1}
    ),
)
logger = logging.getLogger(__name__)
EVENT_ID = "11111111-1111-4111-8111-111111111111"
BUCKET_NAME = os.environ["FRONTEND_BUCKET"]
INIT_FUNCTION = os.environ["INIT_FUNCTION"]
ORDERS_FUNCTION = os.environ["ORDERS_FUNCTION"]


def response(status, body, content_type="application/json; charset=utf-8"):
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": content_type,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        "body": body if isinstance(body, str) else json.dumps(body),
        "isBase64Encoded": False,
    }


def invoke_orders(payload):
    result = worker.invoke(
        FunctionName=ORDERS_FUNCTION,
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    with result["Payload"] as stream:
        data = json.load(stream)
    if result.get("FunctionError"):
        raise RuntimeError("Orders invocation failed")
    return data


def access_claims(event, client_id):
    # Only claims supplied by the API Gateway JWT authorizer are trusted.
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    if claims.get("token_use") != "access" or claims.get("client_id") != client_id:
        return None
    return claims


def is_admin(claims):
    # This lab uses exactly one group for the admin test account.
    # Fail closed on unexpected claim formats or additional groups.
    groups = claims.get("cognito:groups")
    return groups in (["Admins"], "[Admins]", '["Admins"]', "Admins")


def parse_create_event(event):
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw, validate=True).decode("utf-8")
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("Expected JSON object")
    allowed = {
        "event_id",
        "name",
        "description",
        "location",
        "event_date",
        "sale_start",
        "total_tickets",
    }
    if not set(body) <= allowed:
        raise ValueError("Unexpected fields")
    event_id = str(UUID(body["event_id"]))
    name = body["name"].strip()
    description = body.get("description", "").strip()
    location = body.get("location", "").strip()
    total = body["total_tickets"]
    date = body.get("event_date")
    if not 1 <= len(name) <= 200 or len(description) > 5000 or len(location) > 200:
        raise ValueError("Invalid event details")
    if any("\x00" in value for value in (name, description, location)):
        raise ValueError("Invalid text")
    if type(total) is not int or not 1 <= total <= 100000:
        raise ValueError("Invalid total tickets")
    if date is not None:
        if not isinstance(date, str) or len(date) > 50:
            raise ValueError("Invalid date")
        dt = datetime.fromisoformat(date)
        if dt.utcoffset() is None or not 2000 <= dt.year <= 2100:
            raise ValueError("Invalid date or timezone")
        date = dt.isoformat()
    sale_start = body.get("sale_start")
    if sale_start is not None:
        if not isinstance(sale_start, str) or len(sale_start) > 50:
            raise ValueError("Invalid sale start")
        start = datetime.fromisoformat(sale_start)
        if start.utcoffset() is None or not 2000 <= start.year <= 2100:
            raise ValueError("Invalid sale start timezone")
        if date is not None and start > datetime.fromisoformat(date):
            raise ValueError("Sale start after event date")
        sale_start = start.isoformat()
    return {
        "action": "create_event",
        "event_id": event_id,
        "name": name,
        "description": description,
        "location": location,
        "event_date": date,
        "sale_start": sale_start,
        "total_tickets": total,
    }


def lambda_handler(event, context):
    try:
        client_id = os.environ["COGNITO_CLIENT_ID"]
        if not re.fullmatch(r"[A-Za-z0-9]+", client_id):
            raise ValueError("Invalid Cognito client configuration")
        route = event.get("routeKey", "GET /" if not event else "")
        if route == "GET /":
            obj = s3.get_object(Bucket=BUCKET_NAME, Key="index.html")
            with obj["Body"] as stream:
                html = stream.read().decode("utf-8")
            html = html.replace("__COGNITO_CLIENT_ID__", client_id)
            return response(200, html, "text/html; charset=utf-8")
        if route == "GET /api/my-orders":
            claims = access_claims(event, client_id)
            if claims is None:
                return response(401, {"detail": "Access token required"})
            try:
                user_id = str(UUID(claims["sub"]))
            except (ValueError, KeyError, TypeError, AttributeError):
                return response(401, {"detail": "Invalid user identity"})
            data = invoke_orders({"action": "my_orders", "user_id": user_id})
            if not isinstance(data, dict) or not isinstance(data.get("orders"), list):
                raise RuntimeError("Invalid orders result")
            return response(200, data)
        if route in ("GET /api/events", "POST /api/admin/events"):
            claims = access_claims(event, client_id)
            if claims is None:
                return response(401, {"detail": "Access token required"})
            if route == "GET /api/events":
                data = invoke_orders({"action": "list_events"})
                if not isinstance(data, list):
                    raise RuntimeError("Invalid events result")
                return response(200, data)
            if not is_admin(claims):
                return response(403, {"detail": "Admin group required"})
            try:
                payload = parse_create_event(event)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                return response(400, {"detail": "Invalid event data"})
            data = invoke_orders(payload)
            if not isinstance(data, dict) or data.get("status") not in (
                "created",
                "already_exists",
            ):
                raise RuntimeError("Invalid create result")
            return response(201 if data["status"] == "created" else 200, data)
        if route == "GET /api/inventory":
            claims = (
                event.get("requestContext", {})
                .get("authorizer", {})
                .get("jwt", {})
                .get("claims", {})
            )
            if (
                claims.get("token_use") != "access"
                or claims.get("client_id") != client_id
            ):
                return response(401, {"detail": "Access token required"})
            result = worker.invoke(
                FunctionName=INIT_FUNCTION,
                InvocationType="RequestResponse",
                Payload=json.dumps(
                    {"action": "inventory", "event_id": EVENT_ID}
                ).encode("utf-8"),
            )
            with result["Payload"] as stream:
                data = json.load(stream)
            if result.get("FunctionError") or not isinstance(data, dict):
                raise RuntimeError("Inventory invocation failed")
            remaining = data.get("remaining")
            if type(remaining) is not int or remaining < 0:
                raise ValueError("Invalid inventory result")
            return response(200, {"remaining": remaining})
        return response(404, {"detail": "Not found"})
    except Exception:
        logger.exception("Frontend request failed")
        return response(503, {"detail": "Service temporarily unavailable"})
