import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api, formattedDate } from '../api.js';

const categories = ['S', 'M', 'L', 'XL'];
const categoryKey = { S: 'sizeS', M: 'sizeM', L: 'sizeL', XL: 'sizeXL' };
const path = window.location.pathname.replace(/\/+$/, '') || '/';

function today() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
}

function ErrorNotice({ error }) {
  const { t } = useTranslation();
  return error ? <p className="notice error">{t(error, { defaultValue: t('error') })}</p> : null;
}

function Header({ user, onLanguage }) {
  const { t, i18n } = useTranslation();
  return (
    <header>
      <a href="/"><strong>{t('title')}</strong></a>
      <nav aria-label={t('home')}>
        <a href="/">{t('home')}</a>
        {user && <>
          <a href="/my-appointments">{t('myAppointments')}</a>
          <a href="/my-vehicles">{t('myVehicles')}</a>
          <a href="/profile">{t('profile')}</a>
        </>}
        <label>
          <span className="sr-only">{t('language')}</span>
          <select
            aria-label={t('language')}
            value={i18n.language}
            onChange={(event) => onLanguage(event.target.value)}
          >
            <option value="en">{t('english')}</option>
            <option value="pl">{t('polish')}</option>
          </select>
        </label>
        {user ? (
          <a className="button secondary" href="/.auth/logout">{t('logout')}</a>
        ) : (
          <span className="row">
            <a className="button secondary" href="/.auth/login/github">{t('github')}</a>
            <a className="button secondary" href="/.auth/login/aad">{t('microsoft')}</a>
          </span>
        )}
      </nav>
    </header>
  );
}

function FacilitiesPage({ user }) {
  const { t } = useTranslation();
  const [facilities, setFacilities] = useState([]);
  const [error, setError] = useState('');
  useEffect(() => {
    api('/facilities').then(setFacilities).catch(() => setError('error'));
  }, []);
  async function createFacility(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const facility = await api('/facilities', {
        method: 'POST',
        body: {
          name: form.get('name'),
          address: form.get('address'),
          timezone: form.get('timezone'),
          slotMinutes: Number(form.get('slotMinutes')),
          workingHours: JSON.parse(form.get('workingHours')),
          bufferMinutes: Number(form.get('bufferMinutes')),
          bookingMode: form.get('bookingMode'),
        },
      });
      window.location.href = `/manage/${facility.RowKey}/settings`;
    } catch (requestError) { setError(requestError.message); }
  }
  return <>
    <h1>{t('home')}</h1>
    <ErrorNotice error={error} />
    {facilities.length ? (
      <div className="grid">
        {facilities.map((facility) => (
          <article className="card stack" key={facility.RowKey}>
            <div>
              <h2>{facility.name}</h2>
              <p className="muted">{facility.address}</p>
            </div>
            <a className="button" href={`/facilities/${facility.RowKey}`}>{t('bookNow')}</a>
          </article>
        ))}
      </div>
    ) : !error && <p className="muted">{t('emptyFacilities')}</p>}
    {user && <form className="panel stack" onSubmit={createFacility}>
      <h2>{t('createFacility')}</h2>
      <div className="field-grid">
        <label>{t('facilityName')}<input name="name" required /></label>
        <label>{t('address')}<input name="address" required /></label>
        <label>{t('timezone')}<input name="timezone" defaultValue="Europe/Warsaw" required /></label>
        <label>{t('slotMinutes')}<input name="slotMinutes" type="number" defaultValue="30" min="5" max="240" /></label>
        <label>{t('bufferMinutes')}<input name="bufferMinutes" type="number" defaultValue="0" min="0" /></label>
      </div>
      <label>{t('bookingMode')}<select name="bookingMode"><option value="auto">{t('auto')}</option><option value="approval">{t('approval')}</option></select></label>
      <label>{t('workingHours')}<textarea name="workingHours" defaultValue={'{"0":[{"start":"09:00","end":"17:00"}],"1":[{"start":"09:00","end":"17:00"}],"2":[{"start":"09:00","end":"17:00"}],"3":[{"start":"09:00","end":"17:00"}],"4":[{"start":"09:00","end":"17:00"}]}'}/></label>
      <button>{t('createFacility')}</button>
    </form>}
  </>;
}

function FacilityPage({ facilityId, user }) {
  const { t, i18n } = useTranslation();
  const [facility, setFacility] = useState(null);
  const [vehicles, setVehicles] = useState([]);
  const [serviceId, setServiceId] = useState('');
  const [vehicleId, setVehicleId] = useState('');
  const [category, setCategory] = useState('M');
  const [date, setDate] = useState(today());
  const [availability, setAvailability] = useState([]);
  const [selectedTime, setSelectedTime] = useState('');
  const [clientComment, setClientComment] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    api(`/facilities/${facilityId}`).then((value) => {
      setFacility(value);
      setServiceId(value.services?.[0]?.RowKey || '');
    }).catch(() => setError('error'));
  }, [facilityId]);
  useEffect(() => {
    if (user) api('/me/vehicles').then(setVehicles).catch(() => setVehicles([]));
  }, [user]);
  useEffect(() => {
    if (user && vehicles.length && !vehicleId) {
      setVehicleId(vehicles[0].RowKey);
      setCategory(vehicles[0].sizeCategory);
    }
  }, [user, vehicles, vehicleId]);
  useEffect(() => {
    if (!facility || !serviceId || !date) return;
    setAvailability([]);
    setSelectedTime('');
    api(`/facilities/${facilityId}/availability?date=${encodeURIComponent(date)}&serviceId=${encodeURIComponent(serviceId)}&sizeCategory=${category}`)
      .then(setAvailability)
      .catch(() => setError('error'));
  }, [facility, facilityId, serviceId, category, date]);

  const service = facility?.services?.find((item) => item.RowKey === serviceId);
  const variant = service?.variants?.[category];

  async function book() {
    setError('');
    try {
      const result = await api('/appointments', {
        method: 'POST',
        body: {
          facilityId,
          serviceId,
          vehicleId,
          startUtc: selectedTime,
          clientComment,
        },
      });
      setMessage(result.status === 'pending' ? t('pending') : t('bookingSuccess'));
      setSelectedTime('');
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  if (!facility) return <p>{t('loading')}</p>;
  return <>
    <h1>{facility.name}</h1>
    <p>{facility.address}</p>
    <section className="panel stack">
      <h2>{t('bookNow')}</h2>
      <div className="field-grid">
        <label>{t('service')}
          <select value={serviceId} onChange={(event) => setServiceId(event.target.value)}>
            {facility.services?.filter((item) => item.active !== false).map((item) => (
              <option value={item.RowKey} key={item.RowKey}>{item.name}</option>
            ))}
          </select>
        </label>
        <label>{t('sizeCategory')}
          <select
            value={category}
            onChange={(event) => {
              setCategory(event.target.value);
              const match = vehicles.find((item) => item.sizeCategory === event.target.value);
              setVehicleId(match?.RowKey || '');
            }}
          >
            {categories.map((item) => <option value={item} key={item}>{t(categoryKey[item])}</option>)}
          </select>
        </label>
        {user && <label>{t('vehicle')}
          <select
            value={vehicleId}
            onChange={(event) => {
              setVehicleId(event.target.value);
              const selected = vehicles.find((item) => item.RowKey === event.target.value);
              if (selected) setCategory(selected.sizeCategory);
            }}
          >
            {vehicles.map((item) => (
              <option value={item.RowKey} key={item.RowKey}>
                {item.make} {item.model} ({t(categoryKey[item.sizeCategory])})
              </option>
            ))}
          </select>
        </label>}
        <label>{t('date')}
          <input type="date" value={date} min={today()} onChange={(event) => setDate(event.target.value)} />
        </label>
      </div>
      {variant && <p>{variant.durationMinutes} {t('minutes')} · {t('price')}: {(variant.price / 100).toLocaleString(i18n.language, { style: 'currency', currency: 'PLN' })}</p>}
      <h3>{t('availableTimes')}</h3>
      {availability.length ? (
        <div className="time-list">
          {availability.map((slot) => (
            <button
              type="button"
              className={selectedTime === slot.startUtc ? 'selected' : 'secondary'}
              key={slot.startUtc}
              onClick={() => setSelectedTime(slot.startUtc)}
            >
              {formattedDate(slot.startUtc, facility.timezone, i18n.language)}
            </button>
          ))}
        </div>
      ) : <p className="muted">{t('noTimes')}</p>}
      {user ? (
        vehicles.length ? <button disabled={!selectedTime || !vehicleId} onClick={book}>{t('book')}</button>
          : <p className="muted">{t('noVehicles')} <a href="/my-vehicles">{t('myVehicles')}</a></p>
      ) : <p className="muted">{t('signInToBook')}</p>}
      <label>{t('comment')}<textarea value={clientComment} maxLength="2000" onChange={(event) => setClientComment(event.target.value)} /></label>
      {message && <p className="notice">{message}</p>}
      <ErrorNotice error={error} />
    </section>
  </>;
}

function VehiclesPage() {
  const { t } = useTranslation();
  const [vehicles, setVehicles] = useState([]);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  async function load() {
    try { setVehicles(await api('/me/vehicles')); } catch { setError('error'); }
  }
  useEffect(() => { load(); }, []);
  async function addVehicle(event) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    try {
      await api('/me/vehicles', {
        method: 'POST',
        body: {
          make: form.get('make'),
          model: form.get('model'),
          year: form.get('year') ? Number(form.get('year')) : null,
          color: form.get('color'),
          plate: form.get('plate'),
          sizeCategory: form.get('sizeCategory'),
        },
      });
      formElement.reset();
      setMessage(t('saved'));
      load();
    } catch (requestError) { setError(requestError.message); }
  }
  return <>
    <h1>{t('myVehicles')}</h1>
    <ErrorNotice error={error} />
    <div className="grid">
      {vehicles.map((vehicle) => (
        <article className="card row between" key={vehicle.RowKey}>
          <div>
            <h2>{vehicle.make} {vehicle.model}</h2>
            <p>{vehicle.plate} · {t(categoryKey[vehicle.sizeCategory])}</p>
          </div>
          <button className="danger" onClick={async () => {
            try { await api(`/me/vehicles/${vehicle.RowKey}`, { method: 'DELETE' }); load(); }
            catch (requestError) { setError(requestError.message); }
          }}>{t('delete')}</button>
        </article>
      ))}
    </div>
    <form className="panel stack" onSubmit={addVehicle}>
      <h2>{t('addVehicle')}</h2>
      <div className="field-grid">
        <label>{t('make')}<input name="make" required /></label>
        <label>{t('model')}<input name="model" required /></label>
        <label>{t('year')}<input name="year" type="number" min="1886" max="2100" /></label>
        <label>{t('color')}<input name="color" /></label>
        <label>{t('plate')}<input name="plate" /></label>
        <label>{t('sizeCategory')}
          <select name="sizeCategory">{categories.map((item) => <option key={item} value={item}>{t(categoryKey[item])}</option>)}</select>
        </label>
      </div>
      <button>{t('save')}</button>
      {message && <p className="notice">{message}</p>}
    </form>
  </>;
}

function AppointmentsPage() {
  const { t, i18n } = useTranslation();
  const [appointments, setAppointments] = useState([]);
  const [timezones, setTimezones] = useState({});
  const [rescheduleTime, setRescheduleTime] = useState({});
  const [error, setError] = useState('');
  async function load() {
    try {
      const [items, facilities] = await Promise.all([api('/appointments/mine'), api('/facilities')]);
      setAppointments(items);
      setTimezones(Object.fromEntries(facilities.map((facility) => [facility.RowKey, facility.timezone])));
    } catch { setError('error'); }
  }
  useEffect(() => { load(); }, []);
  async function action(id, actionName, body) {
    try {
      await api(`/appointments/${id}/${actionName}`, { method: 'POST', body });
      load();
    } catch (requestError) { setError(requestError.message); }
  }
  return <>
    <h1>{t('myAppointments')}</h1>
    <ErrorNotice error={error} />
    <section className="panel">
      {appointments.map((appointment) => (
        <article className="appointment" key={appointment.RowKey}>
          <div>
            <strong>{appointment.serviceName}</strong>
            <p>{formattedDate(appointment.startUtc, timezones[appointment.PartitionKey], i18n.language)}</p>
            <span className="status">{t(appointment.status)}</span>
          </div>
          <div className="row">
            {['pending', 'confirmed'].includes(appointment.status) && <>
              <button className="danger" onClick={() => action(appointment.RowKey, 'cancel')}>{t('cancel')}</button>
              <input
                aria-label={t('reschedule')}
                type="datetime-local"
                value={rescheduleTime[appointment.RowKey] || ''}
                onChange={(event) => setRescheduleTime({ ...rescheduleTime, [appointment.RowKey]: event.target.value })}
              />
              <button className="secondary" disabled={!rescheduleTime[appointment.RowKey]} onClick={() => action(
                appointment.RowKey,
                'reschedule',
                { startUtc: new Date(rescheduleTime[appointment.RowKey]).toISOString() },
              )}>{t('reschedule')}</button>
            </>}
          </div>
        </article>
      ))}
    </section>
  </>;
}

function ProfilePage({ profile, setProfile, user }) {
  const { t, i18n } = useTranslation();
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  async function save(event) {
    event.preventDefault();
    try {
      const form = new FormData(event.currentTarget);
      const language = form.get('language');
      const result = await api('/me', {
        method: 'PUT',
        body: {
          displayName: form.get('displayName'),
          email: form.get('email'),
          phone: form.get('phone'),
          language: form.get('language'),
        },
      });
      setProfile(result);
      localStorage.setItem('language', language);
      i18n.changeLanguage(language);
      setMessage(t('saved'));
    } catch (requestError) { setError(requestError.message); }
  }
  return <>
    <h1>{t('profile')}</h1>
    <form className="panel stack" onSubmit={save}>
      <label>{t('displayName')}<input name="displayName" required defaultValue={profile?.displayName || user?.name || ''} /></label>
      <label>{t('email')}<input name="email" type="email" defaultValue={profile?.email || user?.email || ''} /></label>
      <label>{t('phone')}<input name="phone" defaultValue={profile?.phone || ''} /></label>
      <label>{t('language')}
        <select name="language" defaultValue={profile?.language || 'en'}>
          <option value="en">{t('english')}</option><option value="pl">{t('polish')}</option>
        </select>
      </label>
      <button>{t('save')}</button>
      {message && <p className="notice">{message}</p>}
      <ErrorNotice error={error} />
    </form>
  </>;
}

function ManagePage({ facilityId }) {
  const { t, i18n } = useTranslation();
  const [facility, setFacility] = useState(null);
  const [appointments, setAppointments] = useState([]);
  const [notes, setNotes] = useState([]);
  const [error, setError] = useState('');
  const [noteText, setNoteText] = useState('');
  const [noteScope, setNoteScope] = useState('facility');
  const [noteAppointmentId, setNoteAppointmentId] = useState('');
  const [durations, setDurations] = useState({});
  async function load() {
    try {
      const item = await api(`/facilities/${facilityId}`);
      setFacility(item);
      const from = new Date().toISOString();
      const to = new Date(Date.now() + 14 * 86400000).toISOString();
      setAppointments((await api(`/facilities/${facilityId}/appointments?from=${from}&to=${to}`))
        .sort((left, right) => left.startUtc.localeCompare(right.startUtc)));
      setNotes(await api(`/facilities/${facilityId}/notes`));
    } catch (requestError) { setError(requestError.message); }
  }
  useEffect(() => { load(); }, [facilityId]);
  async function action(id, actionName) {
    try { await api(`/appointments/${id}/${actionName}`, { method: 'POST' }); load(); }
    catch (requestError) { setError(requestError.message); }
  }
  async function addNote(event) {
    event.preventDefault();
    try {
      await api(`/facilities/${facilityId}/notes`, {
        method: 'POST',
        body: {
          scope: noteScope,
          appointmentId: noteScope === 'appointment' ? noteAppointmentId : null,
          text: noteText,
          pinned: false,
        },
      });
      setNoteText('');
      setNoteScope('facility');
      setNoteAppointmentId('');
      load();
    } catch (requestError) { setError(requestError.message); }
  }
  if (!facility) return <><ErrorNotice error={error} /><p>{t('loading')}</p></>;
  return <>
    <div className="row between">
      <h1>{facility.name}</h1>
      <a className="button secondary" href={`/manage/${facilityId}/settings`}>{t('settings')}</a>
    </div>
    <ErrorNotice error={error} />
    <section className="panel">
      <h2>{t('calendar')}</h2>
      <div className="calendar-grid" style={{ '--bay-count': Math.max(facility.bays?.length || 1, 1) }}>
        {facility.bays?.filter((bay) => bay.active !== false).map((bay) => (
          <section className="bay-column" key={bay.RowKey}>
            <h3>{bay.name}</h3>
            {appointments.filter((appointment) => appointment.bayId === bay.RowKey).map((appointment) => (
              <article className="card appointment-card" key={appointment.RowKey}>
                <strong>{appointment.serviceName || appointment.guestName}</strong>
                <p>{formattedDate(appointment.startUtc, facility.timezone, i18n.language)}</p>
                <p>{formattedDate(appointment.occupiedUntilUtc, facility.timezone, i18n.language)}</p>
                <p>{appointment.vehicle?.make || ''} {appointment.vehicle?.model || ''}</p>
                <span className="status">{t(appointment.status)}</span>
                {appointment.proposedStartUtc && <p>{t('reschedule')}: {formattedDate(appointment.proposedStartUtc, facility.timezone, i18n.language)}</p>}
                <div className="row">
                  {(appointment.status === 'pending' || appointment.proposedStartUtc) && <>
                    <button onClick={() => action(appointment.RowKey, 'approve')}>{t('approve')}</button>
                    <button className="danger" onClick={() => action(appointment.RowKey, 'reject')}>{t('reject')}</button>
                  </>}
                  {appointment.status === 'confirmed' && <>
                    <button className="secondary" onClick={() => action(appointment.RowKey, 'complete')}>{t('complete')}</button>
                    <button className="danger" onClick={() => action(appointment.RowKey, 'cancel')}>{t('cancel')}</button>
                    <label>{t('durationMinutes')}
                      <input
                        type="number"
                        min={appointment.durationMinutes}
                        value={durations[appointment.RowKey] ?? appointment.durationMinutes}
                        onChange={(event) => setDurations({ ...durations, [appointment.RowKey]: event.target.value })}
                      />
                    </label>
                    <button className="secondary" disabled={Number(durations[appointment.RowKey] ?? appointment.durationMinutes) <= appointment.durationMinutes} onClick={async () => {
                      try {
                        await api(`/appointments/${appointment.RowKey}`, {
                          method: 'PUT',
                          body: { durationMinutes: Number(durations[appointment.RowKey]) },
                        });
                        load();
                      } catch (requestError) { setError(requestError.message); }
                    }}>{t('extend')}</button>
                  </>}
                </div>
              </article>
            ))}
          </section>
        ))}
      </div>
    </section>
    <section className="panel stack">
      <h2>{t('newPhoneBooking')}</h2>
      <PhoneBookingForm facility={facility} onSaved={load} onError={setError} />
    </section>
    <section className="panel stack">
      <h2>{t('appointmentComment')}</h2>
      {notes.map((note) => <p key={note.RowKey}>{note.text}</p>)}
      <form className="stack" onSubmit={addNote}>
        <label>{t('noteScope')}<select value={noteScope} onChange={(event) => setNoteScope(event.target.value)}>
          <option value="facility">{t('facilityNote')}</option>
          <option value="appointment">{t('appointmentNote')}</option>
        </select></label>
        {noteScope === 'appointment' && <label>{t('appointmentNote')}<select value={noteAppointmentId} onChange={(event) => setNoteAppointmentId(event.target.value)} required>
          <option value=""></option>
          {appointments.map((appointment) => <option key={appointment.RowKey} value={appointment.RowKey}>
            {appointment.serviceName || appointment.guestName} · {formattedDate(appointment.startUtc, facility.timezone, i18n.language)}
          </option>)}
        </select></label>}
        <textarea value={noteText} onChange={(event) => setNoteText(event.target.value)} required />
        <button disabled={noteScope === 'appointment' && !noteAppointmentId}>{t('save')}</button>
      </form>
    </section>
  </>;
}

function PhoneBookingForm({ facility, onSaved, onError }) {
  const { t } = useTranslation();
  async function submit(event) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    try {
      await api(`/facilities/${facility.RowKey}/appointments`, {
        method: 'POST',
        body: {
          guestName: form.get('guestName'),
          guestPhone: form.get('guestPhone'),
          serviceId: form.get('serviceId'),
          startUtc: new Date(form.get('startUtc')).toISOString(),
          vehicle: {
            make: form.get('make'),
            model: form.get('model'),
            sizeCategory: form.get('sizeCategory'),
          },
          bayId: form.get('bayId') || null,
          clientComment: form.get('clientComment'),
        },
      });
      formElement.reset();
      onSaved();
    } catch (error) { onError(error.message); }
  }
  return <form className="stack" onSubmit={submit}>
    <div className="field-grid">
      <label>{t('guestName')}<input name="guestName" required /></label>
      <label>{t('guestPhone')}<input name="guestPhone" required /></label>
      <label>{t('service')}<select name="serviceId" required>{facility.services?.map((service) => <option key={service.RowKey} value={service.RowKey}>{service.name}</option>)}</select></label>
      <label>{t('bays')}<select name="bayId"><option value="">{t('wholeFacility')}</option>{facility.bays?.filter((bay) => bay.active !== false).map((bay) => <option key={bay.RowKey} value={bay.RowKey}>{bay.name}</option>)}</select></label>
      <label>{t('date')}<input name="startUtc" type="datetime-local" required /></label>
      <label>{t('make')}<input name="make" required /></label>
      <label>{t('model')}<input name="model" required /></label>
      <label>{t('sizeCategory')}<select name="sizeCategory">{categories.map((item) => <option key={item} value={item}>{t(categoryKey[item])}</option>)}</select></label>
    </div>
    <label>{t('comment')}<textarea name="clientComment" maxLength="2000" /></label>
    <button>{t('book')}</button>
  </form>;
}

function SettingsPage({ facilityId }) {
  const { t } = useTranslation();
  const [facility, setFacility] = useState(null);
  const [exceptions, setExceptions] = useState([]);
  const [members, setMembers] = useState([]);
  const [exceptionMessage, setExceptionMessage] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  async function load() {
    try {
      const current = await api(`/facilities/${facilityId}`);
      setFacility(current);
      setExceptions(await api(`/facilities/${facilityId}/exceptions`));
      setMembers(await api(`/facilities/${facilityId}/members`));
    } catch (requestError) { setError(requestError.message); }
  }
  useEffect(() => { load(); }, [facilityId]);
  async function save(event) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const updated = await api(`/facilities/${facilityId}`, {
        method: 'PUT',
        body: {
          name: form.get('name'),
          address: form.get('address'),
          timezone: form.get('timezone'),
          slotMinutes: Number(form.get('slotMinutes')),
          workingHours: JSON.parse(form.get('workingHours')),
          bufferMinutes: Number(form.get('bufferMinutes')),
          bookingMode: form.get('bookingMode'),
          cancellationCutoffHours: Number(form.get('cancellationCutoffHours')),
          minNoticeHours: Number(form.get('minNoticeHours')),
          maxAdvanceDays: Number(form.get('maxAdvanceDays')),
          approvalTimeoutHours: Number(form.get('approvalTimeoutHours')),
        },
      });
      setFacility(updated);
      setMessage(t('facilityUpdated'));
    } catch (requestError) { setError(requestError.message); }
  }
  if (!facility) return <><ErrorNotice error={error} /><p>{t('loading')}</p></>;
  return <>
    <h1>{t('settings')}: {facility.name}</h1>
    <form className="panel stack" onSubmit={save}>
      <label>{t('facilityName')}<input name="name" required defaultValue={facility.name} /></label>
      <label>{t('address')}<input name="address" defaultValue={facility.address} /></label>
      <label>{t('timezone')}<input name="timezone" required defaultValue={facility.timezone} /></label>
      <div className="field-grid">
        <label>{t('slotMinutes')}<input name="slotMinutes" type="number" min="5" max="240" defaultValue={facility.slotMinutes} /></label>
        <label>{t('bufferMinutes')}<input name="bufferMinutes" type="number" min="0" defaultValue={facility.bufferMinutes} /></label>
        <label>{t('cancellationCutoffHours')}<input name="cancellationCutoffHours" type="number" min="0" defaultValue={facility.cancellationCutoffHours} /></label>
        <label>{t('minNoticeHours')}<input name="minNoticeHours" type="number" min="0" defaultValue={facility.minNoticeHours} /></label>
        <label>{t('maxAdvanceDays')}<input name="maxAdvanceDays" type="number" min="1" defaultValue={facility.maxAdvanceDays} /></label>
        <label>{t('approvalTimeoutHours')}<input name="approvalTimeoutHours" type="number" min="1" defaultValue={facility.approvalTimeoutHours} /></label>
      </div>
      <label>{t('bookingMode')}
        <select name="bookingMode" defaultValue={facility.bookingMode}>
          <option value="auto">{t('auto')}</option><option value="approval">{t('approval')}</option>
        </select>
      </label>
      <label>{t('workingHours')}<textarea name="workingHours" defaultValue={JSON.stringify(facility.workingHours, null, 2)} /></label>
      <button>{t('save')}</button>
      {message && <p className="notice">{message}</p>}
      <ErrorNotice error={error} />
    </form>
    <div className="grid">
      <section className="panel stack">
        <h2>{t('bays')}</h2>
        {facility.bays?.map((bay) => <div className="row between" key={bay.RowKey}>
          <span>{bay.name}</span>
          <button className="danger" onClick={async () => {
            try { await api(`/facilities/${facilityId}/bays/${bay.RowKey}`, { method: 'DELETE' }); load(); }
            catch (requestError) { setError(requestError.message); }
          }}>{t('delete')}</button>
        </div>)}
        <form className="stack" onSubmit={async (event) => {
          event.preventDefault();
          const formElement = event.currentTarget;
          const form = new FormData(formElement);
          try {
            await api(`/facilities/${facilityId}/bays`, {
              method: 'POST',
              body: { name: form.get('name'), active: true, sortOrder: facility.bays?.length || 0 },
            });
            formElement.reset();
            load();
          } catch (requestError) { setError(requestError.message); }
        }}>
          <label>{t('bayName')}<input name="name" required /></label>
          <button>{t('addBay')}</button>
        </form>
      </section>
      <section className="panel stack">
        <h2>{t('services')}</h2>
        {facility.services?.map((service) => <div className="row between" key={service.RowKey}>
          <span>{service.name}</span>
          <button className="danger" onClick={async () => {
            try { await api(`/facilities/${facilityId}/services/${service.RowKey}`, { method: 'DELETE' }); load(); }
            catch (requestError) { setError(requestError.message); }
          }}>{t('delete')}</button>
        </div>)}
        <form className="stack" onSubmit={async (event) => {
          event.preventDefault();
          const formElement = event.currentTarget;
          const form = new FormData(formElement);
          try {
            await api(`/facilities/${facilityId}/services`, {
              method: 'POST',
              body: {
                name: form.get('name'),
                description: form.get('description'),
                active: true,
                variants: JSON.parse(form.get('variants')),
              },
            });
            formElement.reset();
            load();
          } catch (requestError) { setError(requestError.message); }
        }}>
          <label>{t('serviceName')}<input name="name" required /></label>
          <label>{t('description')}<textarea name="description" /></label>
          <label>{t('variantsJson')}<textarea name="variants" defaultValue={'{"S":{"durationMinutes":60,"price":10000},"M":{"durationMinutes":90,"price":12000},"L":{"durationMinutes":120,"price":15000},"XL":{"durationMinutes":150,"price":18000}}'} /></label>
          <button>{t('addService')}</button>
        </form>
      </section>
      <section className="panel stack">
        <h2>{t('staffEmail')}</h2>
        {members.map((member) => <div className="row between" key={member.RowKey}>
          <span>{member.email} · {member.role}</span>
          {member.role !== 'owner' && <button className="danger" onClick={async () => {
            try { await api(`/facilities/${facilityId}/members/${encodeURIComponent(member.RowKey)}`, { method: 'DELETE' }); load(); }
            catch (requestError) { setError(requestError.message); }
          }}>{t('delete')}</button>}
        </div>)}
        <form className="stack" onSubmit={async (event) => {
          event.preventDefault();
          const formElement = event.currentTarget;
          const form = new FormData(formElement);
          try {
            await api(`/facilities/${facilityId}/members`, {
              method: 'POST',
              body: { email: form.get('email') },
            });
            formElement.reset();
            load();
          } catch (requestError) { setError(requestError.message); }
        }}>
          <label>{t('staffEmail')}<input name="email" type="email" required /></label>
          <button>{t('addStaff')}</button>
        </form>
      </section>
      <section className="panel stack">
        <h2>{t('exceptions')}</h2>
        {exceptionMessage && <p className="notice">{exceptionMessage}</p>}
        {exceptions.map((rule) => <div className="row between" key={rule.RowKey}>
          <span>{rule.startDate} – {rule.endDate} · {t(rule.kind === 'custom_hours' ? 'customHours' : 'closed')}</span>
          <button className="danger" onClick={async () => {
            try { await api(`/facilities/${facilityId}/exceptions/${rule.RowKey}`, { method: 'DELETE' }); load(); }
            catch (requestError) { setError(requestError.message); }
          }}>{t('delete')}</button>
        </div>)}
        <form className="stack" onSubmit={async (event) => {
          event.preventDefault();
          const formElement = event.currentTarget;
          const form = new FormData(formElement);
          try {
            const result = await api(`/facilities/${facilityId}/exceptions`, {
              method: 'POST',
              body: {
                startDate: form.get('startDate'),
                endDate: form.get('endDate'),
                bayId: form.get('bayId') || null,
                kind: form.get('kind'),
                customHours: form.get('kind') === 'custom_hours' ? JSON.parse(form.get('hours')) : {},
                reason: form.get('reason'),
              },
            });
            setExceptionMessage(t('affectedAppointments', { count: result.affectedAppointments?.length || 0 }));
            formElement.reset();
            load();
          } catch (requestError) { setError(requestError.message); }
        }}>
          <div className="field-grid">
            <label>{t('startDate')}<input name="startDate" type="date" required /></label>
            <label>{t('endDate')}<input name="endDate" type="date" required /></label>
          </div>
          <label>{t('bays')}<select name="bayId"><option value="">{t('wholeFacility')}</option>{facility.bays?.map((bay) => <option key={bay.RowKey} value={bay.RowKey}>{bay.name}</option>)}</select></label>
          <label>{t('exceptionKind')}<select name="kind"><option value="closed">{t('closed')}</option><option value="custom_hours">{t('customHours')}</option></select></label>
          <label>{t('customHours')}<textarea name="hours" defaultValue={'{"0":[{"start":"09:00","end":"17:00"}]}'}/></label>
          <label>{t('reason')}<input name="reason" /></label>
          <button>{t('addException')}</button>
        </form>
      </section>
    </div>
  </>;
}

export default function App() {
  const { t, i18n } = useTranslation();
  const [user, setUser] = useState(null);
  const [profile, setProfile] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  useEffect(() => {
    api('/me').then((result) => {
      setUser(result.user || { id: 'authenticated' });
      setProfile(result.profile);
      if (result.profile?.language) i18n.changeLanguage(result.profile.language);
    }).catch(() => setUser(null)).finally(() => setAuthChecked(true));
  }, []);
  function changeLanguage(language) {
    localStorage.setItem('language', language);
    i18n.changeLanguage(language);
    if (user && profile) {
      api('/me', {
        method: 'PUT',
        body: {
          displayName: profile.displayName,
          email: profile.email,
          phone: profile.phone || '',
          language,
        },
      }).then(setProfile).catch(() => {});
    }
  }

  let page;
  if (path === '/') page = <FacilitiesPage user={user} />;
  else if (/^\/facilities\/[^/]+$/.test(path)) page = <FacilityPage facilityId={path.split('/')[2]} user={user} />;
  else if (path === '/my-vehicles') page = <VehiclesPage />;
  else if (path === '/my-appointments') page = <AppointmentsPage />;
  else if (path === '/profile') page = <ProfilePage profile={profile} setProfile={setProfile} user={user} />;
  else if (/^\/manage\/[^/]+\/settings$/.test(path)) page = <SettingsPage facilityId={path.split('/')[2]} />;
  else if (/^\/manage\/[^/]+$/.test(path)) page = <ManagePage facilityId={path.split('/')[2]} />;
  else page = <h1>{t('notFound')}</h1>;

  return <>
    <Header user={user} onLanguage={changeLanguage} />
    <main>
      {!authChecked && <p className="muted">{t('loading')}</p>}
      {page}
    </main>
  </>;
}
