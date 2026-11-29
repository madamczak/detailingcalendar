from __future__ import annotations

import base64
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import azure.functions as func
from pydantic import ValidationError

from schemas.models import (
    Bay,
    ExceptionRule,
    Facility,
    Note,
    BookingRequest,
    PhoneBookingRequest,
    Service,
    UserProfile,
    Vehicle,
)
from services.booking import (
    _expire_stale,
    _slot_entities,
    appointment_for,
    change_status,
    create_appointment,
)
from services.scheduling import available_starts, plan_booking
from storage.repository import repository


UTC = timezone.utc
RESOURCE_TABLES = {
    "bays": ("Bays", Bay),
    "services": ("Services", Service),
    "exceptions": ("Exceptions", ExceptionRule),
}


def _response(body: Any, status: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        json.dumps(body, default=lambda value: value.isoformat() if hasattr(value, "isoformat") else str(value)),
        status_code=status,
        mimetype="application/json",
    )


def _error(code: str, status: int) -> func.HttpResponse:
    return _response({"code": code}, status)


def _body(req: func.HttpRequest) -> dict[str, Any]:
    try:
        value = req.get_json()
    except ValueError as exc:
        raise ValueError("invalid_json") from exc
    if not isinstance(value, dict):
        raise ValueError("invalid_json")
    return value


def _validate(model: type, body: dict[str, Any]) -> dict[str, Any]:
    return model.model_validate(body).model_dump(mode="json")


def _principal(req: func.HttpRequest) -> dict[str, Any] | None:
    value = req.headers.get("x-ms-client-principal")
    if not value:
        return None
    try:
        decoded = json.loads(base64.b64decode(value, validate=True))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(decoded, dict) or not isinstance(decoded.get("claims", []), list):
        return None
    claims = {
        claim.get("typ", "").lower(): claim.get("val")
        for claim in decoded.get("claims", [])
        if isinstance(claim, dict) and isinstance(claim.get("typ", ""), str)
    }
    user_id = decoded.get("userId") or claims.get("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier")
    if not user_id:
        return None
    return {
        "id": user_id,
        "name": (
            decoded.get("userDetails")
            or claims.get("name")
            or claims.get("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name")
            or ""
        ),
        "email": claims.get("email") or claims.get("http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress") or "",
        "roles": decoded.get("userRoles", []),
    }


def _member_role(facility_id: str, principal: dict[str, Any]) -> str | None:
    member = repository.get("FacilityMembers", facility_id, principal["id"])
    if not member and principal.get("email"):
        member = repository.get(
            "FacilityMembers", facility_id, f"pending:{principal['email'].lower()}"
        )
        if member:
            repository.delete("FacilityMembers", facility_id, member["RowKey"])
            member["RowKey"] = principal["id"]
            member["email"] = principal["email"].lower()
            repository.upsert("FacilityMembers", member)
    return member.get("role") if member else None


def _require_user(principal: dict[str, Any] | None) -> func.HttpResponse | None:
    return None if principal else _error("unauthorized", 401)


def _require_role(
    facility_id: str,
    principal: dict[str, Any] | None,
    allowed: set[str] = frozenset({"owner", "staff"}),
) -> tuple[str | None, func.HttpResponse | None]:
    if principal is None:
        return None, _error("unauthorized", 401)
    role = _member_role(facility_id, principal)
    if role not in allowed:
        return role, _error("forbidden", 403)
    return role, None


def _entity(table: str, partition: str, row: str, values: dict[str, Any]) -> dict[str, Any]:
    return {"PartitionKey": partition, "RowKey": row, **values}


def _new_id() -> str:
    return uuid.uuid4().hex


def _facility(facility_id: str) -> dict[str, Any] | None:
    return repository.get("Facilities", "facility", facility_id)


def _appointment_in_facility(
    facility_id: str, appointment_id: str
) -> dict[str, Any] | None:
    return repository.get("Appointments", facility_id, appointment_id)


def _save_resource(
    table: str, model: type, facility_id: str, row_id: str | None, body: dict[str, Any]
) -> dict[str, Any]:
    values = _validate(model, body)
    if values.get("bayId") and not repository.get("Bays", facility_id, values["bayId"]):
        raise ValueError("invalid_bay")
    identifier = row_id or _new_id()
    entity = _entity(table, facility_id, identifier, values)
    repository.upsert(table, entity)
    return entity


def _manage_resource(
    req: func.HttpRequest,
    principal: dict[str, Any] | None,
    facility_id: str,
    resource: str,
    resource_id: str | None,
) -> func.HttpResponse:
    table, model = RESOURCE_TABLES[resource]
    allowed_get = {"owner", "staff"} if resource == "bays" else {"owner"}
    method = req.method
    if method == "GET":
        _, error = _require_role(facility_id, principal, allowed_get)
        if error:
            return error
        if resource_id:
            entity = repository.get(table, facility_id, resource_id)
            return _response(entity) if entity else _error("not_found", 404)
        return _response(repository.list(table, facility_id))
    _, error = _require_role(facility_id, principal, {"owner"})
    if error:
        return error
    if method == "POST" and resource_id is None:
        try:
            saved = _save_resource(table, model, facility_id, None, _body(req))
            if resource == "exceptions":
                facility = _facility(facility_id)
                affected = []
                zone = ZoneInfo(facility["timezone"])
                for appointment in repository.list("Appointments", facility_id):
                    if appointment.get("status") not in {"pending", "confirmed"}:
                        continue
                    start_day = datetime.fromisoformat(appointment["startUtc"]).astimezone(zone).date().isoformat()
                    end_day = datetime.fromisoformat(appointment["occupiedUntilUtc"]).astimezone(zone).date().isoformat()
                    if (
                        start_day <= saved["endDate"]
                        and end_day >= saved["startDate"]
                        and (saved.get("bayId") is None or saved.get("bayId") == appointment.get("bayId"))
                    ):
                        affected.append(appointment)
                return _response({**saved, "affectedAppointments": affected}, 201)
            return _response(saved, 201)
        except ValidationError:
            return _error("validation_error", 400)
    if resource_id and method == "PUT":
        if not repository.get(table, facility_id, resource_id):
            return _error("not_found", 404)
        try:
            return _response(_save_resource(table, model, facility_id, resource_id, _body(req)))
        except ValidationError:
            return _error("validation_error", 400)
    if resource_id and method == "DELETE":
        if table == "Bays" and any(
            item.get("bayId") == resource_id
            for item in repository.list("Appointments", facility_id)
        ):
            return _error("bay_has_appointments", 409)
        repository.delete(table, facility_id, resource_id)
        return _response({"ok": True})
    return _error("method_not_allowed", 405)


def _facility_create(principal: dict[str, Any], req: func.HttpRequest) -> func.HttpResponse:
    try:
        values = _validate(Facility, _body(req))
    except (ValidationError, ValueError):
        return _error("validation_error", 400)
    facility_id = _new_id()
    facility = _entity("Facilities", "facility", facility_id, values)
    repository.insert("Facilities", facility)
    repository.upsert(
        "FacilityMembers",
        _entity(
            "FacilityMembers",
            facility_id,
            principal["id"],
            {"role": "owner", "email": principal.get("email", "").lower()},
        ),
    )
    repository.upsert(
        "Bays",
        _entity("Bays", facility_id, _new_id(), {"name": "Bay 1", "active": True, "sortOrder": 0}),
    )
    return _response(facility, 201)


def _availability(facility_id: str, query: dict[str, str]) -> func.HttpResponse:
    facility = _facility(facility_id)
    if not facility:
        return _error("not_found", 404)
    try:
        selected_day = date.fromisoformat(query["date"])
        service = repository.get("Services", facility_id, query["serviceId"])
        category = query["sizeCategory"]
        variant = service["variants"][category] if service else None
        if not variant or not service.get("active", True):
            return _error("service_not_found", 404)
    except (KeyError, ValueError, TypeError):
        return _error("validation_error", 400)
    now = datetime.now(UTC)
    earliest = now + timedelta(hours=facility.get("minNoticeHours", 0))
    latest = now + timedelta(days=facility.get("maxAdvanceDays", 90))
    all_slots: dict[str, dict[str, Any]] = {}
    for bay in repository.list("Bays", facility_id):
        if not bay.get("active", True):
            continue
        def slot_set_is_free(slots):
            for slot in slots:
                partition = f"{facility_id}_{bay['RowKey']}_{slot.partition_date}"
                occupied = repository.get("Slots", partition, slot.row_key)
                if occupied and _expire_stale(repository, occupied.get("appointmentId", "")):
                    occupied = repository.get("Slots", partition, slot.row_key)
                if occupied:
                    return False
            return True

        plans = available_starts(
            day=selected_day,
            duration_minutes=variant["durationMinutes"],
            buffer_minutes=facility.get("bufferMinutes", 0),
            timezone_name=facility["timezone"],
            working_hours=facility.get("workingHours", {}),
            slot_minutes=facility.get("slotMinutes", 30),
            exceptions=repository.list("Exceptions", facility_id),
            bay_id=bay["RowKey"],
            min_start_utc=earliest,
            max_start_utc=latest,
            is_slot_free=slot_set_is_free,
        )
        for plan in plans:
            key = plan.start_utc.isoformat()
            all_slots.setdefault(
                key,
                {
                    "startUtc": key,
                    "bayIds": [],
                    "endUtc": plan.end_utc.isoformat(),
                    "occupiedUntilUtc": plan.occupied_until_utc.isoformat(),
                },
            )["bayIds"].append(bay["RowKey"])
    return _response(sorted(all_slots.values(), key=lambda item: item["startUtc"]))


def _book_online(principal: dict[str, Any], req: func.HttpRequest) -> func.HttpResponse:
    try:
        body = BookingRequest.model_validate(_body(req)).model_dump(mode="json")
        facility_id = body["facilityId"]
        facility = _facility(facility_id)
        if not facility:
            return _error("not_found", 404)
        service = repository.get("Services", facility_id, body["serviceId"])
        vehicle = repository.get("Vehicles", principal["id"], body["vehicleId"])
        if not service or not service.get("active", True) or not vehicle:
            return _error("invalid_service_or_vehicle", 400)
        variant = service["variants"][vehicle["sizeCategory"]]
        start = datetime.fromisoformat(body["startUtc"].replace("Z", "+00:00"))
        appointment = create_appointment(
            repository,
            facility=facility,
            bays=repository.list("Bays", facility_id),
            service=service,
            variant=variant,
            start_utc=start,
            actor_id=principal["id"],
            client_id=principal["id"],
            client_comment=body.get("clientComment", ""),
            vehicle={
                key: vehicle.get(key)
                for key in ("make", "model", "plate", "sizeCategory", "year", "color")
            },
        )
        return _response(appointment, 201)
    except (KeyError, ValueError, TypeError) as exc:
        code = str(exc) if str(exc) in {
            "in_the_past", "min_notice", "max_advance", "slot_taken",
            "outside_hours", "invalid_slot", "no_active_bay",
        } else "validation_error"
        return _error(code, 409 if code in {"slot_taken", "outside_hours"} else 400)


def _book_phone(
    principal: dict[str, Any], req: func.HttpRequest, facility_id: str
) -> func.HttpResponse:
    _, error = _require_role(facility_id, principal)
    if error:
        return error
    facility = _facility(facility_id)
    if not facility:
        return _error("not_found", 404)
    try:
        body = PhoneBookingRequest.model_validate(_body(req))
        service = repository.get("Services", facility_id, body.serviceId)
        if not service or not service.get("active", True):
            return _error("service_not_found", 404)
        variant = service["variants"][body.vehicle.sizeCategory]
        appointment = create_appointment(
            repository,
            facility=facility,
            bays=repository.list("Bays", facility_id),
            service=service,
            variant=variant,
            start_utc=datetime.fromisoformat(body.startUtc.replace("Z", "+00:00")),
            actor_id=principal["id"],
            client_id=None,
            client_comment=body.clientComment,
            vehicle=body.vehicle.model_dump(mode="json"),
            guest_name=body.guestName,
            guest_phone=body.guestPhone,
            requested_bay_id=body.bayId,
        )
        return _response(appointment, 201)
    except (ValidationError, KeyError, ValueError, TypeError) as exc:
        code = str(exc) if str(exc) in {"slot_taken", "outside_hours", "min_notice", "max_advance"} else "validation_error"
        return _error(code, 409 if code in {"slot_taken", "outside_hours"} else 400)


def _appointment_action(
    principal: dict[str, Any] | None,
    appointment_id: str,
    action: str,
    req: func.HttpRequest,
) -> func.HttpResponse:
    appointment = appointment_for(repository, appointment_id)
    if not appointment:
        return _error("not_found", 404)
    facility_id = appointment["PartitionKey"]
    role = _member_role(facility_id, principal) if principal else None
    client_owner = principal and appointment.get("clientId") == principal["id"]
    if not role and not client_owner:
        return _error("unauthorized" if not principal else "forbidden", 401 if not principal else 403)
    staff = role in {"owner", "staff"}
    status = appointment.get("status")
    if action in {"approve", "reject", "complete"} and not staff:
        return _error("forbidden", 403)
    if action == "approve":
        if appointment.get("proposedStartUtc"):
            return _approve_reschedule(principal, appointment)
        if status != "pending":
            return _error("invalid_status", 409)
        return _response(change_status(repository, appointment, "confirmed", principal["id"]))
    if action == "reject":
        if appointment.get("proposedStartUtc"):
            _release_proposal(appointment)
            for key in ("proposedStartUtc", "proposedBayId", "proposedEndUtc", "proposedOccupiedUntilUtc"):
                appointment[key] = None
            appointment["expiresUtc"] = None
            repository.upsert("Appointments", appointment)
            return _response(appointment)
        if status != "pending":
            return _error("invalid_status", 409)
        return _response(change_status(repository, appointment, "rejected", principal["id"]))
    if action == "complete":
        if status != "confirmed":
            return _error("invalid_status", 409)
        return _response(change_status(repository, appointment, "completed", principal["id"]))
    if action == "cancel":
        if not staff:
            facility = _facility(facility_id)
            start = datetime.fromisoformat(appointment["startUtc"])
            cutoff = timedelta(hours=facility.get("cancellationCutoffHours", 24))
            if datetime.now(UTC) > start - cutoff:
                return _error("too_late_to_cancel", 409)
        if status not in {"pending", "confirmed"}:
            return _error("invalid_status", 409)
        return _response(change_status(repository, appointment, "cancelled", principal["id"]))
    if action == "reschedule":
        return _reschedule(principal, appointment, req, staff)
    return _error("not_found", 404)


def _reschedule(
    principal: dict[str, Any], appointment: dict[str, Any], req: func.HttpRequest, staff: bool
) -> func.HttpResponse:
    if appointment.get("status") not in {"pending", "confirmed"}:
        return _error("invalid_status", 409)
    if not staff and appointment.get("status") != "confirmed":
        return _error("invalid_status", 409)
    if appointment.get("proposedStartUtc"):
        return _error("reschedule_pending", 409)
    if not staff:
        facility = _facility(appointment["PartitionKey"])
        start = datetime.fromisoformat(appointment["startUtc"])
        if datetime.now(UTC) > start - timedelta(hours=facility.get("cancellationCutoffHours", 24)):
            return _error("too_late_to_cancel", 409)
    try:
        body = _body(req)
        if set(body) - {"startUtc", "bayId"} or not isinstance(body.get("startUtc"), str):
            return _error("validation_error", 400)
        if body.get("bayId") is not None and not isinstance(body["bayId"], str):
            return _error("validation_error", 400)
        start = datetime.fromisoformat(body["startUtc"].replace("Z", "+00:00"))
        facility = _facility(appointment["PartitionKey"])
        now = datetime.now(UTC)
        if start.astimezone(UTC) <= now:
            return _error("in_the_past", 400)
        if start.astimezone(UTC) < now + timedelta(hours=facility.get("minNoticeHours", 0)):
            return _error("min_notice", 400)
        if start.astimezone(UTC) > now + timedelta(days=facility.get("maxAdvanceDays", 90)):
            return _error("max_advance", 400)
        bay = repository.get("Bays", facility["RowKey"], body.get("bayId") or appointment["bayId"])
        if not bay or not bay.get("active", True):
            return _error("no_active_bay", 400)
        plan = plan_booking(
            start_utc=start,
            duration_minutes=appointment["durationMinutes"],
            buffer_minutes=facility.get("bufferMinutes", 0),
            timezone_name=facility["timezone"],
            working_hours=facility.get("workingHours", {}),
            slot_minutes=facility.get("slotMinutes", 30),
            exceptions=repository.list("Exceptions", facility["RowKey"]),
            bay_id=bay["RowKey"],
        )
        old_entities = [
            item for item in repository.list("Slots")
            if item.get("appointmentId") == appointment["RowKey"]
            and item.get("reservationId", appointment["RowKey"]) == appointment["RowKey"]
        ]
        existing_keys = {(item["PartitionKey"], item["RowKey"]) for item in old_entities}
        target_entities = _slot_entities(
            facility["RowKey"], bay["RowKey"], plan,
            appointment["RowKey"], appointment["RowKey"],
        )
        target_keys = {(item["PartitionKey"], item["RowKey"]) for item in target_entities}
        if (
            appointment["bayId"] == bay["RowKey"]
            and appointment["startUtc"] == plan.start_utc.isoformat()
        ):
            return _response(appointment)
        new_entities = [
            item for item in _slot_entities(
                facility["RowKey"], bay["RowKey"], plan,
                appointment["RowKey"], f"proposal:{appointment['RowKey']}",
            )
            if (item["PartitionKey"], item["RowKey"]) not in existing_keys
        ]
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in new_entities:
            grouped.setdefault(item["PartitionKey"], []).append(item)
        done = []
        try:
            for partition, entities in sorted(grouped.items()):
                repository.batch_create("Slots", entities)
                done.extend(entities)
        except Exception:
            for item in done:
                repository.delete("Slots", item["PartitionKey"], item["RowKey"])
            return _error("slot_taken", 409)
        approval = not staff and facility.get("bookingMode") == "approval"
        if approval:
            appointment.update(
                {
                    "proposedStartUtc": plan.start_utc.isoformat(),
                    "proposedBayId": bay["RowKey"],
                    "proposedEndUtc": plan.end_utc.isoformat(),
                    "proposedOccupiedUntilUtc": plan.occupied_until_utc.isoformat(),
                    "expiresUtc": (
                        now + timedelta(hours=facility.get("approvalTimeoutHours", 24))
                    ).isoformat(),
                }
            )
        else:
            original_expiry = appointment.get("expiresUtc")
            for item in old_entities:
                if (item["PartitionKey"], item["RowKey"]) not in target_keys:
                    repository.delete("Slots", item["PartitionKey"], item["RowKey"])
            for item in done:
                item["reservationId"] = appointment["RowKey"]
                repository.upsert("Slots", item)
            appointment.update(
                {
                    "bayId": bay["RowKey"],
                    "startUtc": plan.start_utc.isoformat(),
                    "endUtc": plan.end_utc.isoformat(),
                    "occupiedUntilUtc": plan.occupied_until_utc.isoformat(),
                    "proposedStartUtc": None,
                    "proposedBayId": None,
                    "proposedEndUtc": None,
                    "proposedOccupiedUntilUtc": None,
                    "expiresUtc": original_expiry if appointment.get("status") == "pending" else None,
                }
            )
        appointment["updatedBy"] = principal["id"]
        appointment["updatedUtc"] = datetime.now(UTC).isoformat()
        repository.upsert("Appointments", appointment)
        if appointment.get("clientId") and not approval:
            _update_client_appointment_index(appointment)
        return _response(appointment)
    except (KeyError, ValueError, TypeError) as exc:
        code = getattr(exc, "code", "validation_error")
        return _error(code, 409 if code in {"outside_hours", "slot_taken"} else 400)


def _release_proposal(appointment: dict[str, Any]) -> None:
    reservation_id = f"proposal:{appointment['RowKey']}"
    for item in repository.list("Slots"):
        if (
            item.get("reservationId") == reservation_id
            and item.get("PartitionKey", "").startswith(f"{appointment['PartitionKey']}_")
        ):
            repository.delete("Slots", item["PartitionKey"], item["RowKey"])


def _update_client_appointment_index(appointment: dict[str, Any]) -> None:
    client_id = appointment.get("clientId")
    if not client_id:
        return
    for item in repository.list("ClientAppointments", client_id):
        if item.get("appointmentId") == appointment["RowKey"]:
            repository.delete("ClientAppointments", client_id, item["RowKey"])
    row_key = (
        datetime.fromisoformat(appointment["startUtc"])
        .astimezone(UTC)
        .strftime("%Y%m%dT%H%M%S")
        + f"Z_{appointment['RowKey']}"
    )
    repository.upsert(
        "ClientAppointments",
        {
            "PartitionKey": client_id,
            "RowKey": row_key,
            "facilityId": appointment["PartitionKey"],
            "appointmentId": appointment["RowKey"],
            "status": appointment["status"],
        },
    )


def _replace_appointment_slots(
    appointment: dict[str, Any], bay_id: str, plan
) -> bool:
    facility_id = appointment["PartitionKey"]
    appointment_id = appointment["RowKey"]
    existing = [
        item
        for item in repository.list("Slots")
        if item.get("appointmentId") == appointment_id
        and item.get("reservationId", appointment_id) == appointment_id
    ]
    current_keys = {(item["PartitionKey"], item["RowKey"]) for item in existing}
    target = _slot_entities(facility_id, bay_id, plan, appointment_id, appointment_id)
    target_keys = {(item["PartitionKey"], item["RowKey"]) for item in target}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in target:
        if (item["PartitionKey"], item["RowKey"]) not in current_keys:
            grouped.setdefault(item["PartitionKey"], []).append(item)
    completed = []
    try:
        for partition, entities in sorted(grouped.items()):
            repository.batch_create("Slots", entities)
            completed.extend(entities)
    except Exception:
        for item in completed:
            repository.delete("Slots", item["PartitionKey"], item["RowKey"])
        return False
    for item in existing:
        if (item["PartitionKey"], item["RowKey"]) not in target_keys:
            repository.delete("Slots", item["PartitionKey"], item["RowKey"])
    return True


def _approve_reschedule(
    principal: dict[str, Any], appointment: dict[str, Any]
) -> func.HttpResponse:
    facility = _facility(appointment["PartitionKey"])
    bay = repository.get("Bays", facility["RowKey"], appointment["proposedBayId"])
    plan = plan_booking(
        start_utc=datetime.fromisoformat(appointment["proposedStartUtc"]),
        duration_minutes=appointment["durationMinutes"],
        buffer_minutes=facility.get("bufferMinutes", 0),
        timezone_name=facility["timezone"],
        working_hours=facility.get("workingHours", {}),
        slot_minutes=facility.get("slotMinutes", 30),
        exceptions=repository.list("Exceptions", facility["RowKey"]),
        bay_id=bay["RowKey"],
    )
    expected = {
        (item["PartitionKey"], item["RowKey"])
        for item in _slot_entities(
            facility["RowKey"], bay["RowKey"], plan,
            appointment["RowKey"], appointment["RowKey"],
        )
    }
    held = [
        item
        for item in repository.list("Slots")
        if item.get("PartitionKey", "").startswith(f"{facility['RowKey']}_")
        and item.get("appointmentId") == appointment["RowKey"]
    ]
    held_keys = {(item["PartitionKey"], item["RowKey"]) for item in held}
    if not expected.issubset(held_keys):
        return _error("slot_taken", 409)
    for item in held:
        key = (item["PartitionKey"], item["RowKey"])
        if key in expected:
            item["reservationId"] = appointment["RowKey"]
            repository.upsert("Slots", item)
            expected.discard(key)
        else:
            repository.delete("Slots", item["PartitionKey"], item["RowKey"])
    if expected:
        return _error("slot_taken", 409)
    appointment.update(
        {
            "startUtc": appointment["proposedStartUtc"],
            "bayId": appointment["proposedBayId"],
            "endUtc": appointment["proposedEndUtc"],
            "occupiedUntilUtc": appointment["proposedOccupiedUntilUtc"],
            "proposedStartUtc": None,
            "proposedBayId": None,
            "proposedEndUtc": None,
            "proposedOccupiedUntilUtc": None,
            "expiresUtc": None,
            "updatedBy": principal["id"],
            "updatedUtc": datetime.now(UTC).isoformat(),
        }
    )
    repository.upsert("Appointments", appointment)
    _update_client_appointment_index(appointment)
    return _response(appointment)


def handle_request(req: func.HttpRequest) -> func.HttpResponse:
    path = unquote(req.route_params.get("path", "")).strip("/")
    parts = [part for part in path.split("/") if part]
    principal = _principal(req)
    method = req.method.upper()
    try:
        if parts == ["me"]:
            if not principal:
                return _error("unauthorized", 401)
            if method == "GET":
                profile = repository.get("Users", "user", principal["id"])
                if not profile:
                    email = principal.get("email", "")
                    profile = _entity(
                        "Users",
                        "user",
                        principal["id"],
                        {
                            "displayName": principal.get("name") or email.partition("@")[0],
                            "email": email,
                            "phone": "",
                            "language": "en",
                        },
                    )
                    repository.upsert("Users", profile)
                memberships = [
                    item
                    for item in repository.list("FacilityMembers")
                    if item["RowKey"] == principal["id"]
                    or item.get("email", "").lower() == principal.get("email", "").lower()
                ]
                return _response({"user": principal, "profile": profile, "memberships": memberships})
            if method == "PUT":
                values = _validate(UserProfile, _body(req))
                entity = _entity("Users", "user", principal["id"], values)
                repository.upsert("Users", entity)
                return _response(entity)
            return _error("method_not_allowed", 405)

        if len(parts) >= 2 and parts[:2] == ["me", "vehicles"]:
            error = _require_user(principal)
            if error:
                return error
            assert principal
            vehicle_id = parts[2] if len(parts) == 3 else None
            if method == "GET":
                if vehicle_id:
                    item = repository.get("Vehicles", principal["id"], vehicle_id)
                    return _response(item) if item else _error("not_found", 404)
                return _response(repository.list("Vehicles", principal["id"]))
            if method == "POST" and not vehicle_id:
                values = _validate(Vehicle, _body(req))
                entity = _entity("Vehicles", principal["id"], _new_id(), values)
                repository.insert("Vehicles", entity)
                return _response(entity, 201)
            if vehicle_id and method == "PUT":
                if not repository.get("Vehicles", principal["id"], vehicle_id):
                    return _error("not_found", 404)
                entity = _entity("Vehicles", principal["id"], vehicle_id, _validate(Vehicle, _body(req)))
                repository.upsert("Vehicles", entity)
                return _response(entity)
            if vehicle_id and method == "DELETE":
                repository.delete("Vehicles", principal["id"], vehicle_id)
                return _response({"ok": True})
            return _error("method_not_allowed", 405)

        if parts == ["facilities"]:
            if method == "GET":
                return _response(repository.list("Facilities", "facility"))
            if method == "POST":
                if not principal:
                    return _error("unauthorized", 401)
                return _facility_create(principal, req)
            return _error("method_not_allowed", 405)

        if len(parts) >= 3 and parts[0] == "facilities" and parts[2] == "notes":
            facility_id = parts[1]
            _, error = _require_role(facility_id, principal)
            if error:
                return error
            note_id = parts[3] if len(parts) > 3 else None
            if method == "GET":
                notes = repository.list("Notes", facility_id)
                appointment_id = req.params.get("appointmentId")
                if appointment_id:
                    notes = [
                        note for note in notes
                        if note.get("scope") == "facility"
                        or note.get("appointmentId") == appointment_id
                    ]
                return _response(notes)
            if method == "POST" and not note_id:
                values = _validate(Note, _body(req))
                if values["scope"] == "appointment":
                    if not values["appointmentId"]:
                        return _error("validation_error", 400)
                    appointment = _appointment_in_facility(facility_id, values["appointmentId"])
                    if not appointment:
                        return _error("not_found", 404)
                entity = _entity(
                    "Notes", facility_id, _new_id(),
                    {
                        **values,
                        "authorId": principal["id"],
                        "authorName": principal.get("name", ""),
                        "createdUtc": datetime.now(UTC).isoformat(),
                    },
                )
                repository.insert("Notes", entity)
                return _response(entity, 201)
            if note_id and method in {"PUT", "DELETE"}:
                note = repository.get("Notes", facility_id, note_id)
                if not note:
                    return _error("not_found", 404)
                if note.get("authorId") != principal["id"] and _member_role(facility_id, principal) != "owner":
                    return _error("forbidden", 403)
                if method == "DELETE":
                    repository.delete("Notes", facility_id, note_id)
                    return _response({"ok": True})
                values = _validate(Note, _body(req))
                note.update(values)
                repository.upsert("Notes", note)
                return _response(note)

        if parts and parts[0] == "facilities":
            if len(parts) == 2:
                facility = _facility(parts[1])
                if not facility:
                    return _error("not_found", 404)
                if method == "GET":
                    return _response(
                        {
                            **facility,
                            "bays": repository.list("Bays", parts[1]),
                            "services": repository.list("Services", parts[1]),
                        }
                    )
                _, error = _require_role(parts[1], principal, {"owner"})
                if error:
                    return error
                if method == "PUT":
                    values = _validate(Facility, _body(req))
                    facility.update(values)
                    repository.upsert("Facilities", facility)
                    return _response(facility)
            if len(parts) >= 3:
                facility_id, resource = parts[1], parts[2]
                if resource in RESOURCE_TABLES:
                    return _manage_resource(
                        req, principal, facility_id, resource, parts[3] if len(parts) > 3 else None
                    )
                if resource == "availability" and method == "GET":
                    return _availability(
                        facility_id,
                        {key: req.params.get(key, "") for key in ("date", "serviceId", "sizeCategory")},
                    )
                if resource == "members":
                    role, error = _require_role(facility_id, principal, {"owner"})
                    if error:
                        return error
                    if method == "GET" and len(parts) == 3:
                        return _response(repository.list("FacilityMembers", facility_id))
                    if method == "POST" and len(parts) == 3:
                        body = _body(req)
                        email = str(body.get("email", "")).strip().lower()
                        if not re.fullmatch(r"[^@\s/\\#?]+@[^@\s/\\#?]+\.[^@\s/\\#?]+", email):
                            return _error("validation_error", 400)
                        member = _entity(
                            "FacilityMembers", facility_id, f"pending:{email}",
                            {"role": "staff", "email": email},
                        )
                        repository.upsert("FacilityMembers", member)
                        return _response(member, 201)
                    if method == "DELETE" and len(parts) == 4:
                        member = repository.get("FacilityMembers", facility_id, parts[3])
                        if member and member.get("role") == "owner":
                            return _error("cannot_remove_owner", 409)
                        repository.delete("FacilityMembers", facility_id, parts[3])
                        return _response({"ok": True})
                if resource == "appointments":
                    if method == "POST" and len(parts) == 3:
                        if not principal:
                            return _error("unauthorized", 401)
                        return _book_phone(principal, req, facility_id)
                    _, error = _require_role(facility_id, principal)
                    if error:
                        return error
                    if method == "GET" and len(parts) == 3:
                        lower, upper = req.params.get("from", ""), req.params.get("to", "")
                        bay_id = req.params.get("bayId")
                        lower_dt = (
                            datetime.fromisoformat(lower.replace("Z", "+00:00")).astimezone(UTC)
                            if lower else None
                        )
                        upper_dt = (
                            datetime.fromisoformat(upper.replace("Z", "+00:00")).astimezone(UTC)
                            if upper else None
                        )
                        appointments = []
                        for item in repository.list("Appointments", facility_id):
                            occupied_until = datetime.fromisoformat(item["occupiedUntilUtc"])
                            start_at = datetime.fromisoformat(item["startUtc"])
                            if (
                                (lower_dt is None or occupied_until >= lower_dt)
                                and (upper_dt is None or start_at <= upper_dt)
                                and (not bay_id or item["bayId"] == bay_id)
                            ):
                                _expire_stale(repository, item["RowKey"])
                                appointments.append(
                                    repository.get("Appointments", facility_id, item["RowKey"])
                                )
                        return _response([
                            item for item in appointments
                            if item
                        ])
            return _error("not_found", 404)

        if parts == ["appointments"] and method == "POST":
            if not principal:
                return _error("unauthorized", 401)
            return _book_online(principal, req)
        if parts == ["appointments", "mine"] and method == "GET":
            if not principal:
                return _error("unauthorized", 401)
            rows = repository.list("ClientAppointments", principal["id"])
            result = [
                appointment_for(repository, row["appointmentId"])
                for row in rows
            ]
            return _response([item for item in result if item])
        if len(parts) == 3 and parts[0] == "appointments":
            return _appointment_action(principal, parts[1], parts[2], req)
        if len(parts) == 2 and parts[0] == "appointments" and method == "PUT":
            appointment = appointment_for(repository, parts[1])
            if not appointment:
                return _error("not_found", 404)
            _, error = _require_role(appointment["PartitionKey"], principal)
            if error:
                return error
            body = _body(req)
            if set(body) - {"assignedStaffId", "clientComment", "durationMinutes"}:
                return _error("validation_error", 400)
            for field in ("assignedStaffId", "clientComment"):
                if field in body:
                    appointment[field] = body[field]
            if not isinstance(appointment.get("clientComment"), str):
                return _error("validation_error", 400)
            if len(appointment["clientComment"]) > 2000:
                return _error("validation_error", 400)
            assigned_staff_id = appointment.get("assignedStaffId")
            if assigned_staff_id is not None and (
                not isinstance(assigned_staff_id, str)
                or not repository.get(
                    "FacilityMembers", appointment["PartitionKey"], assigned_staff_id
                )
            ):
                return _error("invalid_staff", 400)
            if "durationMinutes" in body:
                duration = body["durationMinutes"]
                if (
                    not isinstance(duration, int)
                    or isinstance(duration, bool)
                    or duration < appointment["durationMinutes"]
                    or duration > 10080
                    or appointment.get("proposedStartUtc")
                    or appointment.get("status") not in {"pending", "confirmed"}
                ):
                    return _error("validation_error", 400)
                facility = _facility(appointment["PartitionKey"])
                bay = repository.get("Bays", appointment["PartitionKey"], appointment["bayId"])
                try:
                    plan = plan_booking(
                        start_utc=datetime.fromisoformat(appointment["startUtc"]),
                        duration_minutes=duration,
                        buffer_minutes=facility.get("bufferMinutes", 0),
                        timezone_name=facility["timezone"],
                        working_hours=facility.get("workingHours", {}),
                        slot_minutes=facility.get("slotMinutes", 30),
                        exceptions=repository.list("Exceptions", appointment["PartitionKey"]),
                        bay_id=bay["RowKey"],
                    )
                except ValueError as exc:
                    return _error(getattr(exc, "code", "outside_hours"), 409)
                if not _replace_appointment_slots(appointment, bay["RowKey"], plan):
                    return _error("slot_taken", 409)
                appointment.update(
                    {
                        "durationMinutes": duration,
                        "endUtc": plan.end_utc.isoformat(),
                        "occupiedUntilUtc": plan.occupied_until_utc.isoformat(),
                    }
                )
            appointment["updatedBy"] = principal["id"]
            appointment["updatedUtc"] = datetime.now(UTC).isoformat()
            repository.upsert("Appointments", appointment)
            return _response(appointment)

        return _error("not_found", 404)
    except ValidationError:
        return _error("validation_error", 400)
    except ValueError as exc:
        return _error(str(exc) or "validation_error", 400)
    except Exception:
        logging.exception("Request failed")
        return _error("internal_error", 500)
