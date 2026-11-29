# Detailing Calendar - Design (v0.3, draft)

Audience: humans and LLM coding agents. Rules in `AGENTS.md` apply (Python backend, JavaScript frontend, no `python -c`).

## 1. Goals

- **Owners** create a facility, configure bays, services, working hours, exceptions and booking rules, manage staff, and manage appointments.
- **Staff** (e.g. reception, employees) manage appointments of their facility, including booking on behalf of customers who phone in (no account needed for those customers), and share internal notes with the owner and other staff.
- **Clients** must have an account to book online. They register their vehicles, browse facilities, see free slots, book, reschedule and cancel appointments.
- Facilities can have **several bays** (parallel work) and **several staff**.
- Jobs can be **long (multi-day)**.
- UI languages: Polish and English, switchable by the user.
- Cost target: near 0 EUR/month at low traffic.

### Non-goals for v1 (noted for the future)

Payments/deposits, notifications (e-mail first, later), service add-ons, no-show tracking, reviews/photos, facility search/map, embeddable widget, invoices, audit history, mobile apps, per-employee scheduling (staff are not scheduled resources; bays are).

## 2. Architecture

```
Browser (React/Vite static build)
   |  HTTPS  /api/*
Azure Static Web Apps (Free tier)  -- built-in auth (GitHub / Microsoft / Google)
   |  managed Azure Functions (Python v2 programming model, HTTP triggers only)
Azure Table Storage (Storage account, Standard LRS)
```

- **Hosting:** Azure Static Web Apps, Free plan. Serves the frontend and a managed `/api` Functions backend (same origin, no CORS setup). Managed functions support **HTTP triggers only** (no timers/queues); see section 7 (lazy expiry). Timers will be needed for e-mail reminders later, which means moving to a separate Function App or SWA Standard tier then.
- **Auth:** SWA built-in authentication. Functions read the user from the `x-ms-client-principal` header.
- **Roles:** per facility: `owner`, `staff`; every other logged-in user is a `client`. Anonymous users can only browse. Membership is stored in `FacilityMembers`. A user who creates a facility becomes its owner. An owner adds staff by e-mail; the membership is activated when that e-mail logs in. Account creation = SWA login provider + profile record in `Users` (name, phone, preferred language).
- **Storage:** Azure Table Storage (cents per month; supports atomic insert-if-not-exists). Cosmos DB free tier is a possible later upgrade if queries get complex.
- **Secrets/config:** environment variables (app settings); `.env.example` / `local.settings.json.example` committed, real ones never.
- **Operations (outside the app):** nightly automatic backups of the storage account are handled by the owner of the project; observability via Grafana later. The app should log structured JSON to stdout/App Insights-compatible logging so this can be wired in without code changes.

## 3. Repository layout

```
backend/            Azure Functions (Python)
  function_app.py   registers blueprints
  api/              HTTP routes (one module per resource)
  services/         booking/scheduling logic (pure, unit-testable)
  storage/          Table Storage access layer
  schemas/          Pydantic models
  tests/            pytest
  requirements.txt
frontend/           React + Vite, plain .js/.jsx
  src/pages, src/components, src/api, src/locales
  staticwebapp.config.json   routes + role rules
infra/              Bicep or az CLI scripts (optional)
.github/workflows/  SWA deploy
```

## 3b. Core concepts

- **Facility**: has a timezone, weekly working hours, booking rules and one or more **bays**.
- **Bay**: the schedulable resource (a physical place where one car is worked on at a time). A facility with 3 bays can work on 3 cars in parallel. Every appointment occupies exactly one bay.
- **Service**: what the client books (e.g. "Full interior detailing"). Duration and price depend on the **vehicle size category**.
- **Working time**: a job's duration is *working minutes*. It is laid out across the facility's open hours, so a 20 h job starting Monday 14:00 continues through Monday's remaining open hours, then Tuesday, etc., skipping closed days and exceptions.
- **Buffer**: cleanup time added after each job; it occupies the bay but is not shown to the client as part of the job.
- **Slot grid**: time is divided into `slotMinutes` (e.g. 30). Occupancy is tracked per bay per slot.

## 4. Data model (Table Storage)

All times stored in UTC ISO 8601. Working hours and exceptions are expressed in the facility's local time (IANA `timezone`); conversion happens in the service layer (DST-aware).

| Table | PartitionKey | RowKey | Main fields |
|---|---|---|---|
| Users | `user` | userId | displayName, email, phone, language (`pl`/`en`) |
| Vehicles | clientId | vehicleId | make, model, year, color, plate, sizeCategory (`S`/`M`/`L`/`XL`) |
| Facilities | `facility` | facilityId | name, address, timezone, slotMinutes, workingHours (JSON, per weekday list of open intervals), bufferMinutes, bookingMode (`auto`/`approval`), approvalTimeoutHours, cancellationCutoffHours, minNoticeHours, maxAdvanceDays |
| Bays | facilityId | bayId | name, active, sortOrder |
| FacilityMembers | facilityId | userId or `pending:<email>` | role (`owner`/`staff`), email |
| Services | facilityId | serviceId | name, description, active, variants (JSON: per sizeCategory `{durationMinutes, price}`) |
| Exceptions | facilityId | exceptionId | startDate, endDate (local dates), bayId (null = whole facility), kind (`closed`/`custom_hours`), customHours (JSON), reason |
| Slots | facilityId + `_` + bayId + `_` + date (YYYY-MM-DD, local) | start time (HHMM) | appointmentId |
| Appointments | facilityId | appointmentId | see below |
| ClientAppointments | clientId | startUtc + appointmentId | facilityId, appointmentId, status (lookup index; only appointments with a clientId) |
| Notes | facilityId | noteId | scope (`facility`/`appointment`), appointmentId (optional), authorId, authorName, text, createdUtc, pinned |

**Appointments fields:** clientId (null for phone bookings), guestName, guestPhone, createdBy, bayId, assignedStaffId (optional, informational), serviceId, serviceName + price + durationMinutes (snapshot), vehicle snapshot (make, model, plate, sizeCategory), startUtc, endUtc (job end), occupiedUntilUtc (end + buffer), status, clientComment (visible to client and staff), expiresUtc (for `pending`), proposedStartUtc / proposedBayId / proposedEndUtc / proposedOccupiedUntilUtc (pending reschedule request, otherwise null), createdUtc, updatedUtc, updatedBy.

**Statuses:** `pending` (awaiting owner approval, holds slots), `confirmed`, `rejected`, `cancelled`, `expired`, `completed`.

### Slot occupancy and double-booking prevention

- A booking occupies every slot of its bay from `startUtc` to `occupiedUntilUtc` (job + buffer, rounded up to the slot grid) that falls inside open hours. Closed periods are skipped, not occupied.
- Rows are partitioned by facility, bay and day. Table Storage transactions only work inside one partition, so:
  1. For each day, in chronological order, write the day's rows as one **entity transaction batch** of `create` operations (a conflict on any row fails the batch).
  2. If any day fails, **compensate**: delete rows already created for this appointment and return `409 slot_taken`.
  3. The appointment entity is first written with status `creating`; it becomes `pending`/`confirmed` only after all slot rows exist. Appointments stuck in `creating` (crash) are cleaned up lazily, see section 7.
- Auto bay assignment: for online bookings the service tries active bays in `sortOrder` and takes the first bay that can host the whole job. Staff may pick a bay explicitly.
- Availability for a date = start times at which at least one bay can host the whole job (considering open hours, exceptions, buffer, min notice, max advance, existing slot rows).
- Exceptions are **not** written as slot rows; they are applied when computing open hours. Creating an exception that overlaps existing appointments is allowed but the API response lists the affected appointments so staff can reschedule or cancel them.

### Rescheduling

- Request: `POST /appointments/{id}/reschedule` with `startUtc` and optional `bayId`.
- The service computes the new slot set, creates only rows in `new minus old` (rows owned by the same appointment count as free, so shifting by one slot works), and on conflict compensates and returns `409`.
- **Owner/staff** reschedule: apply immediately: after the new rows are created, delete `old minus new`, update the appointment. Status unchanged.
- **Client** reschedule, facility `auto` mode: same as above, subject to the cancellation cutoff.
- **Client** reschedule, facility `approval` mode: new rows are created and **both** slot sets are held; the new times are stored in `proposed*` fields and the appointment keeps its current confirmed times. Owner/staff `approve` swaps (releases old rows); `reject` (or expiry) releases the proposed rows and nothing changes for the client.
- Price/duration are not recalculated on reschedule (same service and vehicle).

## 5. API (all under `/api`, JSON)

| Method | Path | Role | Purpose |
|---|---|---|---|
| GET | `/me` | logged in | profile + facility memberships |
| PUT | `/me` | logged in | create/update profile |
| GET/POST/PUT/DELETE | `/me/vehicles[/{vid}]` | logged in | manage own vehicles |
| GET | `/facilities` | public | list facilities |
| GET | `/facilities/{id}` | public | details, services, rules |
| POST | `/facilities` | logged in | create facility (caller becomes owner) |
| PUT | `/facilities/{id}` | owner | update facility, hours, booking rules |
| GET/POST/PUT/DELETE | `/facilities/{id}/bays[/{bid}]` | owner (GET: owner/staff) | manage bays |
| POST/PUT/DELETE | `/facilities/{id}/services[/{sid}]` | owner | manage services |
| GET/POST/DELETE | `/facilities/{id}/members[/{uid}]` | owner | list/add/remove staff |
| GET/POST/PUT/DELETE | `/facilities/{id}/exceptions[/{eid}]` | owner | holidays, closures, custom hours, bay blocks |
| GET | `/facilities/{id}/availability?date=&serviceId=&sizeCategory=` | public | free start times |
| POST | `/appointments` | client | book online (`facilityId`, `serviceId`, `vehicleId`, `startUtc`, `clientComment`) |
| POST | `/facilities/{id}/appointments` | owner/staff | book for a phone customer (`guestName`, `guestPhone`, vehicle details, `serviceId`, `startUtc`, optional `bayId`) |
| GET | `/appointments/mine` | client | own appointments |
| GET | `/facilities/{id}/appointments?from=&to=&bayId=` | owner/staff | facility calendar |
| POST | `/appointments/{id}/approve` , `/reject` | owner/staff | decide pending booking or pending reschedule |
| POST | `/appointments/{id}/reschedule` | client (own) / owner, staff | move appointment |
| POST | `/appointments/{id}/cancel` | client (own) / owner, staff | cancel |
| POST | `/appointments/{id}/complete` | owner/staff | mark completed |
| PUT | `/appointments/{id}` | owner/staff | edit assigned staff, comment, extend job end (re-checks slots) |
| GET/POST/PUT/DELETE | `/facilities/{id}/notes[/{nid}]` | owner/staff | shared internal notes (filter by `appointmentId`) |

Errors: `400` validation, `401/403` auth, `404`, `409` conflict. Each error body has a stable `code` (`slot_taken`, `outside_hours`, `too_late_to_cancel`, `min_notice`, ...). Validate with Pydantic; always check role and ownership server-side. Internal notes are never returned to clients.

## 6. Frontend pages

- `/` facility list
- `/facilities/:id` choose service, vehicle, date; see free start times; book (shows "awaiting confirmation" in approval mode)
- `/my-appointments` list with reschedule and cancel
- `/my-vehicles` and `/profile` (details and language)
- `/manage/:facilityId` (owner/staff) calendar with a column per bay (day/week view, multi-day jobs shown as spanning blocks), pending requests inbox, approve/reject, reschedule (drag-and-drop optional later), cancel, complete, "new phone booking", notes panel per appointment and facility-wide notes
- `/manage/:facilityId/settings` (owner only) facility info, working hours, bays, services and variants, exceptions, booking rules, staff
- Login/logout via `/.auth/login/<provider>`; PL/EN switcher in the header

### Internationalization

- `react-i18next` with `src/locales/pl.json` and `src/locales/en.json`; no hard-coded UI strings.
- Language choice: `localStorage`, defaulting to browser language (fallback `en`); saved to the profile when logged in.
- Dates/times via `Intl` in the facility timezone. Currency PLN (single currency in v1).
- Owner-entered text (facility/service names, descriptions, notes) is not translated.
- API error `code`s are translated by the frontend.

## 7. Business rules

- Cannot book in the past, outside open hours, sooner than `minNoticeHours`, or later than `maxAdvanceDays`.
- Duration and price come from the service variant for the vehicle's size category.
- Multi-day jobs: duration laid out over open hours (see section 3b); start must be inside open hours.
- Buffer after each job is added to bay occupancy.
- `bookingMode = auto`: booking is `confirmed` immediately. `approval`: booking is `pending` and holds the slots until owner/staff approve, reject, or `expiresUtc` passes (`approvalTimeoutHours`, default 24).
- Client cancel and reschedule are allowed until `cancellationCutoffHours` before start (default 24); owner/staff anytime.
- Customers who cannot log in phone the facility; staff books for them (guest name + phone, no account).
- Notes: owner and staff of a facility can read, add and edit/delete (own notes; owner any). Notes never visible to clients. `clientComment` is separate and visible to the client.
- **Lazy expiry (no timers in managed Functions):** whenever availability or a booking touches slot rows, the service checks the owning appointment; if it is `pending` past `expiresUtc`, or stuck in `creating` for more than a few minutes, it marks it `expired` and releases its rows first. The calendar endpoint does the same sweep for the requested range.

## 8. Testing

pytest for the scheduling/booking service: overlaps, adjacent bookings, several bays (auto-assignment, full facility), multi-day jobs (spanning closed days, exceptions, DST changes), buffers, min notice / max advance, approval mode (hold, approve, reject, expiry), reschedule (shift by one slot, own-slot reuse, conflict compensation, client request in approval mode), cancellation frees slots, partial-failure compensation, roles (client/staff/owner), notes visibility. Storage layer tested against Azurite (local emulator).

## 9. Local dev and deployment

- Local: Azurite + Azure Functions Core Tools + `swa start` (SWA CLI); `npm run dev` for the frontend.
- Deploy: GitHub Actions to Azure Static Web Apps (build `frontend`, API from `backend`).

## 10. Decisions and open questions

Decided:
1. Staff users exist in addition to owners; staff share internal notes.
2. Clients must create an account to book online; others phone the facility and staff books for them.
3. Notifications out of scope for v1 (e-mail later); keep booking/cancel/reschedule logic in services so a hook can be added.
4. Languages: Polish and English with a switcher.
5. Free SWA tier with managed Functions for v1.
6. Multiple bays per facility are in v1; bays are the scheduled resource.
7. Multi-day jobs are in v1; exceptions (closures, custom hours, bay blocks) and buffers are in v1.
8. Vehicle details (with size category driving price/duration) and optional owner approval are in v1.
9. Rescheduling is in v1, including client requests that need approval.
10. Backups (nightly, automatic) and observability (Grafana, later) are handled outside the app.

Still open:
- Can one user own/staff several facilities? (The design supports it via `FacilityMembers`.)
- Currency assumed PLN and single country (Poland); confirm.
- Which login providers? SWA Free only has the pre-configured GitHub and Microsoft Entra ID providers (no Google, no e-mail/password; custom providers need the Standard plan). Is that acceptable for v1 clients?
- Should a client choose the bay? (Assumed no: automatic, staff can choose.)
- Should staff be limited to certain bays or have separate permissions from the owner? (Assumed no: all staff can do everything except edit settings.)
- Are GDPR basics (privacy policy page, account deletion) in v1? (Recommended.)

## 11. Implementation order

1. Backend skeleton, schemas, storage layer.
2. Scheduling service (working hours, exceptions, buffers, bays, multi-day layout) + tests.
3. Booking service (create, approval, cancel, reschedule, lazy expiry) + tests.
4. Facility/bay/service/exception/vehicle/notes endpoints, then availability and booking endpoints.
5. Frontend with i18n from the start: client flow, then owner/staff flow (calendar by bay).
6. Auth rules, deployment pipeline.
7. Later: e-mail notifications (needs timers), and the non-goals list.


