import base64
import json
from datetime import datetime, timedelta, timezone

import azure.functions as func
import pytest

import api.routes as routes
from storage.repository import TableRepository
from services.booking import create_appointment


@pytest.fixture
def store(monkeypatch):
    value = TableRepository()
    monkeypatch.setattr(routes, "repository", value)
    return value


def principal_header(user_id, email="client@example.com"):
    value = {
        "userId": user_id,
        "userDetails": "Test Client",
        "userRoles": ["authenticated"],
        "claims": [{"typ": "email", "val": email}],
    }
    return base64.b64encode(json.dumps(value).encode()).decode()


def request(path, method="GET", body=None, user_id=None):
    headers = {}
    if user_id:
        headers["x-ms-client-principal"] = principal_header(user_id)
    return func.HttpRequest(
        method=method,
        url=f"https://example.test/api/{path}",
        headers=headers,
        params={},
        route_params={"path": path},
        body=json.dumps(body).encode() if body is not None else None,
    )


def test_facility_list_is_public(store):
    store.insert(
        "Facilities",
        {"PartitionKey": "facility", "RowKey": "public-1", "name": "Public studio"},
    )

    response = routes.handle_request(request("facilities"))

    assert response.status_code == 200
    assert json.loads(response.get_body())[0]["name"] == "Public studio"


def test_me_creates_profile_from_swa_principal(store):
    response = routes.handle_request(request("me", user_id="client-1"))

    assert response.status_code == 200
    result = json.loads(response.get_body())
    assert result["profile"]["email"] == "client@example.com"
    assert store.get("Users", "user", "client-1") is not None


def test_internal_notes_are_not_accessible_to_clients(store):
    store.insert(
        "Notes",
        {
            "PartitionKey": "facility-1",
            "RowKey": "note-1",
            "scope": "facility",
            "text": "Private staff note",
        },
    )

    response = routes.handle_request(
        request("facilities/facility-1/notes", user_id="client-1")
    )

    assert response.status_code == 403
    assert json.loads(response.get_body()) == {"code": "forbidden"}


def test_profile_requires_authentication(store):
    response = routes.handle_request(request("me"))
    assert response.status_code == 401


def test_extending_appointment_rechecks_slots_and_preserves_old_reservation(store):
    now = datetime.now(timezone.utc)
    day = (now + timedelta(days=2)).date()
    start = datetime.combine(day, datetime.min.time(), timezone.utc).replace(hour=8)
    facility = {
        "PartitionKey": "facility",
        "RowKey": "facility-1",
        "timezone": "Europe/Warsaw",
        "slotMinutes": 30,
        "workingHours": {
            str(index): [{"start": "09:00", "end": "17:00"}]
            for index in range(7)
        },
        "bufferMinutes": 0,
        "bookingMode": "auto",
        "minNoticeHours": 0,
        "maxAdvanceDays": 90,
    }
    bay = {
        "PartitionKey": "facility-1",
        "RowKey": "bay-1",
        "name": "Bay",
        "active": True,
        "sortOrder": 0,
    }
    service = {"RowKey": "service-1", "name": "Detail"}
    store.insert("Facilities", facility)
    store.insert("Bays", bay)
    store.insert(
        "FacilityMembers",
        {"PartitionKey": "facility-1", "RowKey": "owner-1", "role": "owner"},
    )
    first = create_appointment(
        store,
        facility=facility,
        bays=[bay],
        service=service,
        variant={"durationMinutes": 60, "price": 10000},
        start_utc=start.replace(hour=8),
        actor_id="owner-1",
        client_id="client-1",
        now=now,
    )
    create_appointment(
        store,
        facility=facility,
        bays=[bay],
        service=service,
        variant={"durationMinutes": 60, "price": 10000},
        start_utc=start.replace(hour=9, minute=30),
        actor_id="owner-1",
        client_id="client-2",
        now=now,
    )

    response = routes.handle_request(
        request(
            f"appointments/{first['RowKey']}",
            method="PUT",
            body={"durationMinutes": 120},
            user_id="owner-1",
        )
    )

    assert response.status_code == 409
    assert json.loads(response.get_body()) == {"code": "slot_taken"}
    saved = store.get("Appointments", "facility-1", first["RowKey"])
    assert saved["durationMinutes"] == 60
    assert len(store.list("Slots")) == 4
