import json

import pytest

from storage import repository as repository_module


def test_table_is_created_through_the_service_client(monkeypatch):
    class FakeService:
        def __init__(self):
            self.created = []

        def create_table_if_not_exists(self, name):
            self.created.append(name)
            return f"table:{name}"

    service = FakeService()
    monkeypatch.setenv("STORAGE_CONNECTION_STRING", "test-connection")
    monkeypatch.setattr(
        repository_module.TableServiceClient,
        "from_connection_string",
        staticmethod(lambda _: service),
    )
    store = repository_module.TableRepository()

    assert store._table("Facilities") == "table:Facilities"
    assert service.created == ["Facilities"]


def test_json_entity_fields_round_trip():
    entity = {
        "PartitionKey": "facility",
        "RowKey": "facility-1",
        "workingHours": {"0": [{"start": "09:00", "end": "17:00"}]},
    }

    encoded = repository_module._encoded(entity)
    decoded = repository_module._decoded(encoded)

    assert json.loads(encoded["workingHours"]) == entity["workingHours"]
    assert decoded == entity


def test_functions_host_requires_configured_storage(monkeypatch):
    monkeypatch.delenv("STORAGE_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("FUNCTIONS_WORKER_RUNTIME", "python")

    with pytest.raises(RuntimeError, match="STORAGE_CONNECTION_STRING"):
        repository_module.TableRepository()
