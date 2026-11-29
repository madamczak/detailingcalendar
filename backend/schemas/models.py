from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UserProfile(APIModel):
    displayName: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=254)
    phone: str = Field(default="", max_length=40)
    language: Literal["pl", "en"] = "en"


class Vehicle(APIModel):
    make: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=80)
    year: int | None = Field(default=None, ge=1886, le=2100)
    color: str = Field(default="", max_length=40)
    plate: str = Field(default="", max_length=20)
    sizeCategory: Literal["S", "M", "L", "XL"]


class Facility(APIModel):
    name: str = Field(min_length=1, max_length=160)
    address: str = Field(default="", max_length=300)
    timezone: str = "Europe/Warsaw"
    slotMinutes: int = Field(default=30, ge=5, le=240)
    workingHours: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    bufferMinutes: int = Field(default=0, ge=0, le=1440)
    bookingMode: Literal["auto", "approval"] = "auto"
    approvalTimeoutHours: int = Field(default=24, ge=1, le=720)
    cancellationCutoffHours: int = Field(default=24, ge=0, le=720)
    minNoticeHours: int = Field(default=0, ge=0, le=8760)
    maxAdvanceDays: int = Field(default=90, ge=1, le=730)


class Bay(APIModel):
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    sortOrder: int = 0


class ServiceVariant(APIModel):
    durationMinutes: int = Field(ge=1, le=10080)
    price: int = Field(ge=0)


class Service(APIModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    active: bool = True
    variants: dict[Literal["S", "M", "L", "XL"], ServiceVariant]


class ExceptionRule(APIModel):
    startDate: str
    endDate: str
    bayId: str | None = None
    kind: Literal["closed", "custom_hours"]
    customHours: dict[str, list[dict[str, str]]] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=300)


class BookingRequest(APIModel):
    facilityId: str
    serviceId: str
    vehicleId: str
    startUtc: str
    clientComment: str = Field(default="", max_length=2000)


class PhoneBookingRequest(APIModel):
    guestName: str = Field(min_length=1, max_length=120)
    guestPhone: str = Field(min_length=3, max_length=40)
    vehicle: Vehicle
    serviceId: str
    startUtc: str
    bayId: str | None = None
    clientComment: str = Field(default="", max_length=2000)


class Note(APIModel):
    scope: Literal["facility", "appointment"]
    appointmentId: str | None = None
    text: str = Field(min_length=1, max_length=5000)
    pinned: bool = False


def json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return value
