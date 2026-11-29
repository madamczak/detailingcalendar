from datetime import datetime, timezone

import pytest

from services.booking import create_appointment, change_status
from storage.repository import TableRepository


UTC = timezone.utc
NOW = datetime(2026, 1, 1, tzinfo=UTC)
FACILITY = {
    "PartitionKey": "facility",
    "RowKey": "facility-1",
    "timezone": "Europe/Warsaw",
    "slotMinutes": 30,
    "workingHours": {"0": [{"start": "09:00", "end": "17:00"}]},
    "bufferMinutes": 30,
    "bookingMode": "auto",
    "minNoticeHours": 0,
    "maxAdvanceDays": 120,
}
SERVICE = {"RowKey": "service-1", "name": "Detail", "variants": {}}
VARIANT = {"durationMinutes": 60, "price": 12000}


def make_store():
    return TableRepository()


def make_bays(count=1):
    return [
        {
            "PartitionKey": "facility-1",
            "RowKey": f"bay-{index}",
            "name": f"Bay {index}",
            "active": True,
            "sortOrder": index,
        }
        for index in range(1, count + 1)
    ]


def book(store, bays, start="2026-01-05T08:00:00+00:00", **overrides):
    values = {
        "facility": FACILITY,
        "bays": bays,
        "service": SERVICE,
        "variant": VARIANT,
        "start_utc": datetime.fromisoformat(start),
        "actor_id": "client-1",
        "client_id": "client-1",
        "vehicle": {"make": "A", "sizeCategory": "M"},
        "now": NOW,
    }
    values.update(overrides)
    return create_appointment(store, **values)


def test_auto_assignment_uses_another_bay_before_conflicting():
    store = make_store()
    bays = make_bays(2)
    first = book(store, bays)
    second = book(store, bays)

    assert first["bayId"] == "bay-1"
    assert second["bayId"] == "bay-2"
    assert first["status"] == second["status"] == "confirmed"


def test_full_facility_conflict_does_not_leave_partial_reservations():
    store = make_store()
    bays = make_bays(2)
    first = book(store, bays)
    second = book(store, bays)

    with pytest.raises(ValueError, match="slot_taken"):
        book(store, bays)

    appointments = store.list("Appointments", "facility-1")
    assert {item["RowKey"] for item in appointments} == {first["RowKey"], second["RowKey"]}
    assert len(store.list("Slots")) == 6


def test_cancel_releases_slots_and_client_lookup_status_is_updated():
    store = make_store()
    appointment = book(store, make_bays())
    change_status(store, appointment, "cancelled", "client-1")

    assert store.list("Slots") == []
    assert store.list("ClientAppointments", "client-1")[0]["status"] == "cancelled"


def test_approval_mode_holds_slots_until_decision():
    store = make_store()
    facility = {**FACILITY, "bookingMode": "approval"}
    appointment = book(store, make_bays(), facility=facility)

    assert appointment["status"] == "pending"
    assert appointment["expiresUtc"] is not None
    assert len(store.list("Slots")) == 3
