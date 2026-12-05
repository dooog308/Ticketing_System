import json
import os
from functools import lru_cache
from uuid import UUID

import boto3
import jwt
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
bearer = HTTPBearer(auto_error=False)


@lru_cache
def aws(service):
    return boto3.client(service)


@lru_cache
def jwks(issuer):
    return jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json", timeout=3)


def authenticated_user(auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if auth is None:
        raise HTTPException(401, "Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    issuer = os.environ["COGNITO_ISSUER"]
    try:
        key = jwks(issuer).get_signing_key_from_jwt(auth.credentials)
        claims = jwt.decode(
            auth.credentials, key.key, algorithms=["RS256"], issuer=issuer,
            options={"verify_aud": False, "require": ["exp", "sub", "token_use", "client_id"]},
        )
        if claims["token_use"] != "access" or claims["client_id"] != os.environ["COGNITO_CLIENT_ID"]:
            raise jwt.InvalidTokenError()
    except jwt.exceptions.PyJWKClientConnectionError:
        raise HTTPException(503, "Authentication temporarily unavailable") from None
    except jwt.PyJWTError:
        raise HTTPException(401, "Invalid access token", headers={"WWW-Authenticate": "Bearer"}) from None
    return claims["sub"]


class OrderRequest(BaseModel):
    request_id: UUID
    event_id: UUID
    quantity: int = Field(strict=True, ge=1, le=10)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/orders", status_code=202)
def submit(order: OrderRequest, user_id: str = Depends(authenticated_user)):
    message = {**order.model_dump(mode="json"), "user_id": user_id}
    try:
        aws("sqs").send_message(
            QueueUrl=os.environ["ORDER_QUEUE_URL"], MessageBody=json.dumps(message),
        )
    except (BotoCoreError, ClientError):
        raise HTTPException(503, "Queue unavailable; retry with the same request ID") from None
    return {"request_id": str(order.request_id), "status": "accepted"}


@app.get("/api/orders/{request_id}")
def status(request_id: UUID, user_id: str = Depends(authenticated_user)):
    try:
        response = aws("lambda").invoke(
            FunctionName=os.environ["ORDER_FUNCTION_ARN"], InvocationType="RequestResponse",
            Payload=json.dumps({"user_id": user_id, "request_id": str(request_id)}).encode(),
        )
        with response["Payload"] as payload:
            order = json.load(payload)
        if response.get("FunctionError"):
            raise HTTPException(503, "Order status temporarily unavailable")
    except (BotoCoreError, ClientError, ValueError):
        raise HTTPException(503, "Order status temporarily unavailable") from None
    if order is None:
        raise HTTPException(404, "Order result not found yet")
    return order