from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from services.scheduling import BookingPlan, Slot, plan_booking
from storage.repository import TableRepository


UTC = timezone.utc


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _slot_partition(facility_id: str, bay_id: str, slot: Slot) -> str:
    return f"{facility_id}_{bay_id}_{slot.partition_date}"


def _slot_entities(
    facility_id: str, bay_id: str, plan: BookingPlan, appointment_id: str, reservation_id: str
) -> list[dict[str, Any]]:
    return [
        {
            "PartitionKey": _slot_partition(facility_id, bay_id, slot),
            "RowKey": slot.row_key,
            "appointmentId": appointment_id,
            "reservationId": reservation_id,
        }
        for slot in plan.slots
    ]


def _release_reservation(
    store: TableRepository, facility_id: str, reservation_id: str
) -> None:
    for entity in store.list("Slots"):
        if (
            entity["PartitionKey"].startswith(f"{facility_id}_")
            and entity.get("reservationId", entity.get("appointmentId")) == reservation_id
        ):
            store.delete("Slots", entity["PartitionKey"], entity["RowKey"])


def _update_client_status(store: TableRepository, entity: dict[str, Any]) -> None:
    client_id = entity.get("clientId")
    if not client_id:
        return
    for index in store.list("ClientAppointments", client_id):
        if index.get("appointmentId") == entity["RowKey"]:
            index["status"] = entity["status"]
            store.upsert("ClientAppointments", index)


def _expire_stale(store: TableRepository, appointment_id: str) -> bool:
    for entity in store.list("Appointments"):
        if entity["RowKey"] != appointment_id:
            continue
        now = datetime.now(UTC)
        expired = (
            entity.get("status") == "pending"
            and entity.get("expiresUtc")
            and entity["expiresUtc"] < _iso(now)
        )
        expired_proposal = (
            entity.get("proposedStartUtc")
            and entity.get("expiresUtc")
            and entity["expiresUtc"] < _iso(now)
        )
        stuck = entity.get("status") == "creating" and entity.get("createdUtc", "") < _iso(
            now - timedelta(minutes=5)
        )
        if expired_proposal and not expired:
            _release_reservation(
                store, entity["PartitionKey"], f"proposal:{appointment_id}"
            )
            for key in (
                "proposedStartUtc",
                "proposedBayId",
                "proposedEndUtc",
                "proposedOccupiedUntilUtc",
            ):
                entity[key] = None
            entity["expiresUtc"] = None
            entity["updatedUtc"] = _iso(now)
            store.upsert("Appointments", entity)
            return True
        if expired or stuck:
            _release_reservation(store, entity["PartitionKey"], appointment_id)
            _release_reservation(store, entity["PartitionKey"], f"proposal:{appointment_id}")
            entity["status"] = "expired"
            for key in (
                "proposedStartUtc",
                "proposedBayId",
                "proposedEndUtc",
                "proposedOccupiedUntilUtc",
            ):
                entity[key] = None
            entity["expiresUtc"] = None
            entity["updatedUtc"] = _iso(now)
            store.upsert("Appointments", entity)
            _update_client_status(store, entity)
            return True
        return False
    return False


def _try_reserve(
    store: TableRepository,
    facility_id: str,
    bay_id: str,
    plan: BookingPlan,
    appointment_id: str,
    reservation_id: str,
) -> bool:
    groups: dict[str, list[dict[str, Any]]] = {}
    for entity in _slot_entities(facility_id, bay_id, plan, appointment_id, reservation_id):
        groups.setdefault(entity["PartitionKey"], []).append(entity)
    completed: list[dict[str, Any]] = []
    try:
        for partition, entities in sorted(groups.items()):
            try:
                store.batch_create("Slots", entities)
                completed.extend(entities)
            except Exception:
                # Expired reservations are lazily released before retrying the same partition.
                for existing in store.list("Slots", partition):
                    _expire_stale(store, existing.get("appointmentId", ""))
                store.batch_create("Slots", entities)
                completed.extend(entities)
        return True
    except Exception:
        for entity in completed:
            store.delete("Slots", entity["PartitionKey"], entity["RowKey"])
        return False


def create_appointment(
    store: TableRepository,
    *,
    facility: dict[str, Any],
    bays: list[dict[str, Any]],
    service: dict[str, Any],
    variant: dict[str, Any],
    start_utc: datetime,
    actor_id: str,
    client_id: str | None,
    client_comment: str = "",
    vehicle: dict[str, Any] | None = None,
    guest_name: str | None = None,
    guest_phone: str | None = None,
    requested_bay_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    if start_utc.tzinfo is None or start_utc.astimezone(UTC) <= now:
        raise ValueError("in_the_past")
    earliest = now + timedelta(hours=facility.get("minNoticeHours", 0))
    latest = now + timedelta(days=facility.get("maxAdvanceDays", 90))
    if start_utc.astimezone(UTC) < earliest:
        raise ValueError("min_notice")
    if start_utc.astimezone(UTC) > latest:
        raise ValueError("max_advance")

    active_bays = [bay for bay in bays if bay.get("active", True)]
    active_bays.sort(key=lambda bay: bay.get("sortOrder", 0))
    if requested_bay_id:
        active_bays = [bay for bay in active_bays if bay["RowKey"] == requested_bay_id]
    if not active_bays:
        raise ValueError("no_active_bay")

    last_error = "slot_taken"
    for bay in active_bays:
        try:
            plan = plan_booking(
                start_utc=start_utc,
                duration_minutes=variant["durationMinutes"],
                buffer_minutes=facility.get("bufferMinutes", 0),
                timezone_name=facility["timezone"],
                working_hours=facility.get("workingHours", {}),
                slot_minutes=facility.get("slotMinutes", 30),
                exceptions=store.list("Exceptions", facility["RowKey"]),
                bay_id=bay["RowKey"],
            )
        except ValueError as exc:
            last_error = getattr(exc, "code", "outside_hours")
            if requested_bay_id:
                raise ValueError(last_error) from exc
            continue
        appointment_id = uuid.uuid4().hex
        created = _iso(now)
        appointment = {
            "PartitionKey": facility["RowKey"],
            "RowKey": appointment_id,
            "clientId": client_id,
            "guestName": guest_name,
            "guestPhone": guest_phone,
            "createdBy": actor_id,
            "bayId": bay["RowKey"],
            "assignedStaffId": None,
            "serviceId": service["RowKey"],
            "serviceName": service["name"],
            "price": variant["price"],
            "durationMinutes": variant["durationMinutes"],
            "vehicle": vehicle or {},
            "startUtc": _iso(plan.start_utc),
            "endUtc": _iso(plan.end_utc),
            "occupiedUntilUtc": _iso(plan.occupied_until_utc),
            "status": "creating",
            "clientComment": client_comment,
            "expiresUtc": None,
            "proposedStartUtc": None,
            "proposedBayId": None,
            "proposedEndUtc": None,
            "proposedOccupiedUntilUtc": None,
            "createdUtc": created,
            "updatedUtc": created,
            "updatedBy": actor_id,
        }
        store.insert("Appointments", appointment)
        if not _try_reserve(store, facility["RowKey"], bay["RowKey"], plan, appointment_id, appointment_id):
            store.delete("Appointments", facility["RowKey"], appointment_id)
            last_error = "slot_taken"
            continue
        status = "pending" if facility.get("bookingMode") == "approval" else "confirmed"
        appointment["status"] = status
        appointment["expiresUtc"] = (
            _iso(now + timedelta(hours=facility.get("approvalTimeoutHours", 24)))
            if status == "pending"
            else None
        )
        store.upsert("Appointments", appointment)
        if client_id:
            store.upsert(
                "ClientAppointments",
                {
                    "PartitionKey": client_id,
                    "RowKey": f"{plan.start_utc.strftime('%Y%m%dT%H%M%S')}Z_{appointment_id}",
                    "facilityId": facility["RowKey"],
                    "appointmentId": appointment_id,
                    "status": status,
                },
            )
        return appointment
    raise ValueError(last_error)


def release_appointment(store: TableRepository, appointment: dict[str, Any]) -> None:
    _release_reservation(store, appointment["PartitionKey"], appointment["RowKey"])


def change_status(
    store: TableRepository,
    appointment: dict[str, Any],
    status: str,
    actor_id: str,
) -> dict[str, Any]:
    appointment["status"] = status
    appointment["updatedBy"] = actor_id
    appointment["updatedUtc"] = _iso(datetime.now(UTC))
    if status != "pending":
        appointment["expiresUtc"] = None
    if status in {"rejected", "cancelled", "expired"}:
        release_appointment(store, appointment)
        _release_reservation(store, appointment["PartitionKey"], f"proposal:{appointment['RowKey']}")
        for key in (
            "proposedStartUtc",
            "proposedBayId",
            "proposedEndUtc",
            "proposedOccupiedUntilUtc",
        ):
            appointment[key] = None
        appointment["expiresUtc"] = None
    store.upsert("Appointments", appointment)
    if appointment.get("clientId"):
        for entity in store.list("ClientAppointments", appointment["clientId"]):
            if entity.get("appointmentId") == appointment["RowKey"]:
                entity["status"] = status
                store.upsert("ClientAppointments", entity)
    return appointment


def appointment_for(
    store: TableRepository, appointment_id: str
) -> dict[str, Any] | None:
    for entity in store.list("Appointments"):
        if entity["RowKey"] == appointment_id:
            _expire_stale(store, appointment_id)
            return store.get("Appointments", entity["PartitionKey"], appointment_id)
    return None


def decode_snapshot(value: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, str):
        return json.loads(value)
    return value
