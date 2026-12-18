"""AWS service gateways (S3 Presigned URL, Step Functions SendTaskSuccess, Secrets Manager, WebSockets)."""

from typing import Any
from uuid import uuid4

from fastapi import WebSocket

from app.config import get_settings


class S3PresignGateway:
    """Generates S3 presigned PUT URLs (local mock or real boto3 S3 client)."""

    def create_presigned_upload(
        self, event_id: str, filename: str, content_type: str, expires_in: int = 900
    ) -> dict[str, Any]:
        settings = get_settings()
        scan_job_id = str(uuid4())
        s3_key = f"venues/{event_id}/scans/{scan_job_id}/{filename}"

        if settings.use_aws_s3:
            import boto3

            s3_client = boto3.client("s3", region_name=settings.aws_region)
            url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params={
                    "Bucket": settings.s3_venues_bucket,
                    "Key": s3_key,
                    "ContentType": content_type,
                },
                ExpiresIn=expires_in,
            )
            return {
                "scan_job_id": scan_job_id,
                "s3_key": s3_key,
                "upload_url": url,
                "expires_in_seconds": expires_in,
            }

        return {
            "scan_job_id": scan_job_id,
            "s3_key": s3_key,
            "upload_url": f"https://{settings.s3_venues_bucket}.s3.{settings.aws_region}.amazonaws.com/{s3_key}?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Expires={expires_in}&mock=true",
            "expires_in_seconds": expires_in,
        }


class StepFunctionsGateway:
    """Resumes HITL Step Functions task tokens via SendTaskSuccess."""

    def send_task_success(self, task_token: str, output: dict[str, Any]) -> bool:
        import json

        settings = get_settings()
        if settings.use_aws_stepfunctions:
            import boto3

            sfn = boto3.client("stepfunctions", region_name=settings.aws_region)
            sfn.send_task_success(taskToken=task_token, output=json.dumps(output))
            return True
        # Local deterministic simulation when AWS Step Functions is disabled
        return bool(task_token)


class WebSocketConnectionManager:
    """Manages live WebSocket subscribers per wedding event."""

    def __init__(self) -> None:
        self._connections: dict[str, dict[str, WebSocket]] = {}

    async def connect(self, event_id: str, connection_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.setdefault(event_id, {})[connection_id] = websocket

    def disconnect(self, event_id: str, connection_id: str) -> None:
        event_conns = self._connections.get(event_id)
        if event_conns and connection_id in event_conns:
            del event_conns[connection_id]
            if not event_conns:
                del self._connections[event_id]

    async def broadcast_event(self, event_id: str, event_type: str, payload: dict[str, Any]) -> None:
        event_conns = list(self._connections.get(event_id, {}).items())
        if not event_conns:
            return
        message = {"type": event_type, "event_id": event_id, "payload": payload}
        stale_ids: list[str] = []
        for conn_id, ws in event_conns:
            try:
                await ws.send_json(message)
            except Exception:
                stale_ids.append(conn_id)
        for conn_id in stale_ids:
            self.disconnect(event_id, conn_id)


ws_manager = WebSocketConnectionManager()
