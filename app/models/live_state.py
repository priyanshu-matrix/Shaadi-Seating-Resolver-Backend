"""Hot live-state repository modeling DynamoDB ShadiLiveState (Architecture.md §6.2)."""

from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

from app.config import get_settings


class ShadiLiveStateRepository:
    """
    Repository for hot wedding-day state using DynamoDB PK/SK conventions:
      - PK = EVENT#{event_id}, SK = CHECKIN#{guest_id}
      - PK = WS#{event_id},    SK = CONN#{connection_id}
      - PK = IDEMPOTENCY#{key}, SK = META
    Uses an in-memory thread-safe store locally and supports optional boto3 DynamoDB backend.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._store: dict[tuple[str, str], dict[str, Any]] = {}
        self._dynamo_table = None
        settings = get_settings()
        if settings.use_aws_dynamodb:
            try:
                import boto3

                ddb = boto3.resource("dynamodb", region_name=settings.aws_region)
                self._dynamo_table = ddb.Table(settings.dynamodb_table_name)
            except Exception:
                self._dynamo_table = None

    def clear(self) -> None:
        """Reset local state (useful for test isolation)."""
        with self._lock:
            self._store.clear()

    def check_idempotency(self, key: str) -> dict[str, Any] | None:
        """Return previously cached idempotent response if valid and not expired."""
        pk = f"IDEMPOTENCY#{key}"
        sk = "META"
        if self._dynamo_table is not None:
            resp = self._dynamo_table.get_item(Key={"PK": pk, "SK": sk})
            item = resp.get("Item")
            if item and int(item.get("expires_at", 0)) > int(datetime.now(timezone.utc).timestamp()):
                return item.get("response_payload")
            return None

        with self._lock:
            item = self._store.get((pk, sk))
            if not item:
                return None
            if item["expires_at"] <= datetime.now(timezone.utc).timestamp():
                del self._store[(pk, sk)]
                return None
            return item["response_payload"]

    def save_idempotency(
        self, key: str, response_payload: dict[str, Any], ttl_seconds: int = 86400
    ) -> None:
        """Persist idempotent response payload with TTL."""
        pk = f"IDEMPOTENCY#{key}"
        sk = "META"
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).timestamp()
        record = {
            "PK": pk,
            "SK": sk,
            "response_payload": response_payload,
            "expires_at": int(expires_at),
        }
        if self._dynamo_table is not None:
            self._dynamo_table.put_item(Item=record)
            return

        with self._lock:
            self._store[(pk, sk)] = record

    def record_checkin(
        self, event_id: str, guest_id: str, assigned_table_code: str | None
    ) -> dict[str, Any]:
        """Record fast QR check-in state for a guest."""
        pk = f"EVENT#{event_id}"
        sk = f"CHECKIN#{guest_id}"
        checked_in_at = datetime.now(timezone.utc).isoformat()
        record = {
            "PK": pk,
            "SK": sk,
            "event_id": event_id,
            "guest_id": guest_id,
            "assigned_table_code": assigned_table_code,
            "checked_in_at": checked_in_at,
        }
        if self._dynamo_table is not None:
            self._dynamo_table.put_item(Item=record)
            return record

        with self._lock:
            self._store[(pk, sk)] = record
        return record

    def get_checked_in_guest_ids(self, event_id: str) -> set[str]:
        """Return set of all guest IDs already checked in for the event."""
        pk = f"EVENT#{event_id}"
        if self._dynamo_table is not None:
            from boto3.dynamodb.conditions import Key

            resp = self._dynamo_table.query(
                KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with("CHECKIN#")
            )
            return {item["guest_id"] for item in resp.get("Items", [])}

        with self._lock:
            return {
                item["guest_id"]
                for (item_pk, item_sk), item in self._store.items()
                if item_pk == pk and item_sk.startswith("CHECKIN#")
            }

    def register_ws_connection(self, event_id: str, connection_id: str) -> None:
        """Register active WebSocket client connection for an event."""
        pk = f"WS#{event_id}"
        sk = f"CONN#{connection_id}"
        record = {
            "PK": pk,
            "SK": sk,
            "event_id": event_id,
            "connection_id": connection_id,
            "connected_at": datetime.now(timezone.utc).isoformat(),
        }
        if self._dynamo_table is not None:
            self._dynamo_table.put_item(Item=record)
            return

        with self._lock:
            self._store[(pk, sk)] = record

    def remove_ws_connection(self, event_id: str, connection_id: str) -> None:
        """Unregister WebSocket client connection."""
        pk = f"WS#{event_id}"
        sk = f"CONN#{connection_id}"
        if self._dynamo_table is not None:
            self._dynamo_table.delete_item(Key={"PK": pk, "SK": sk})
            return

        with self._lock:
            self._store.pop((pk, sk), None)

    def list_ws_connections(self, event_id: str) -> list[str]:
        """Return active WebSocket connection IDs for an event."""
        pk = f"WS#{event_id}"
        with self._lock:
            return [
                item["connection_id"]
                for (item_pk, item_sk), item in self._store.items()
                if item_pk == pk and item_sk.startswith("CONN#")
            ]


_live_state_repo = ShadiLiveStateRepository()


def get_live_state_repo() -> ShadiLiveStateRepository:
    """FastAPI dependency / singleton accessor for ShadiLiveStateRepository."""
    return _live_state_repo
