from __future__ import annotations

import json
import logging
import os
from threading import RLock
from typing import Any

from azure.data.tables import TableServiceClient


TABLES = (
    "Users",
    "Vehicles",
    "Facilities",
    "Bays",
    "FacilityMembers",
    "Services",
    "Exceptions",
    "Slots",
    "Appointments",
    "ClientAppointments",
    "Notes",
)


def _encoded(entity: dict[str, Any]) -> dict[str, Any]:
    result = dict(entity)
    json_fields = []
    for key, value in tuple(result.items()):
        if isinstance(value, (dict, list, tuple)):
            result[key] = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
            json_fields.append(key)
    if json_fields:
        result["_jsonFields"] = json.dumps(json_fields)
    return result


def _decoded(entity: dict[str, Any]) -> dict[str, Any]:
    result = dict(entity)
    fields = json.loads(result.pop("_jsonFields", "[]"))
    for key in fields:
        if key in result:
            result[key] = json.loads(result[key])
    return result


class TableRepository:
    def __init__(self) -> None:
        self.connection_string = os.getenv("STORAGE_CONNECTION_STRING")
        self._service = (
            TableServiceClient.from_connection_string(self.connection_string)
            if self.connection_string
            else None
        )
        if self._service is None and os.getenv("FUNCTIONS_WORKER_RUNTIME") == "python":
            raise RuntimeError("STORAGE_CONNECTION_STRING must be configured for the Functions host")
        self._memory: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        self._lock = RLock()
        if self._service is None:
            logging.warning("STORAGE_CONNECTION_STRING is unset; using ephemeral in-memory storage")

    def _table(self, name: str):
        if self._service is None:
            return None
        return self._service.create_table_if_not_exists(name)

    def get(self, table: str, partition_key: str, row_key: str) -> dict[str, Any] | None:
        if self._service is None:
            with self._lock:
                entity = self._memory.get(table, {}).get((partition_key, row_key))
                return dict(entity) if entity else None
        try:
            return _decoded(dict(self._table(table).get_entity(partition_key, row_key)))
        except Exception as exc:
            if getattr(exc, "status_code", None) == 404:
                return None
            raise

    def list(self, table: str, partition_key: str | None = None) -> list[dict[str, Any]]:
        if self._service is None:
            with self._lock:
                entities = list(self._memory.get(table, {}).values())
            return [
                dict(entity)
                for entity in entities
                if partition_key is None or entity["PartitionKey"] == partition_key
            ]
        query = None
        if partition_key is not None:
            escaped = partition_key.replace("'", "''")
            query = f"PartitionKey eq '{escaped}'"
        return [_decoded(dict(item)) for item in self._table(table).query_entities(query_filter=query)]

    def insert(self, table: str, entity: dict[str, Any]) -> None:
        key = (entity["PartitionKey"], entity["RowKey"])
        if self._service is None:
            with self._lock:
                records = self._memory.setdefault(table, {})
                if key in records:
                    raise ValueError("entity_exists")
                records[key] = dict(entity)
            return
        self._table(table).create_entity(entity=_encoded(entity))

    def upsert(self, table: str, entity: dict[str, Any]) -> None:
        if self._service is None:
            with self._lock:
                self._memory.setdefault(table, {})[
                    (entity["PartitionKey"], entity["RowKey"])
                ] = dict(entity)
            return
        self._table(table).upsert_entity(entity=_encoded(entity), mode="replace")

    def delete(self, table: str, partition_key: str, row_key: str) -> None:
        if self._service is None:
            with self._lock:
                self._memory.get(table, {}).pop((partition_key, row_key), None)
            return
        try:
            self._table(table).delete_entity(partition_key, row_key)
        except Exception as exc:
            if getattr(exc, "status_code", None) != 404:
                raise

    def batch_create(self, table: str, entities: list[dict[str, Any]]) -> None:
        if not entities:
            return
        partition = entities[0]["PartitionKey"]
        if any(entity["PartitionKey"] != partition for entity in entities):
            raise ValueError("transaction_partition_mismatch")
        if self._service is None:
            with self._lock:
                records = self._memory.setdefault(table, {})
                keys = [(item["PartitionKey"], item["RowKey"]) for item in entities]
                if any(key in records for key in keys) or len(set(keys)) != len(keys):
                    raise ValueError("entity_exists")
                records.update({key: dict(item) for key, item in zip(keys, entities)})
            return
        self._table(table).submit_transaction(
            [("create", _encoded(entity)) for entity in entities]
        )


repository = TableRepository()
