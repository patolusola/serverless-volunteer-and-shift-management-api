// Settings (API URL, Cognito domain, client ID) come from config.js, which the
// GitHub Actions pipeline generates from Terraform outputs on every deploy.
const { API_URL, COGNITO_DOMAIN, COGNITO_CLIENT_ID, REDIRECT_URI } = window.APP_CONFIG;

// ------------------------------------------------------------------ helpers
function el(id) {
    return document.getElementById(id);
}

function setStatus(elementId, message, type) {
    const node = el(elementId);
    node.className = `status ${type}`;
    node.textContent = message;
}

// Build a table row safely: textContent never runs HTML, so a staff name
// like "<img onerror=...>" is shown as plain text instead of executing.
function makeRow(values) {
    const tr = document.createElement('tr');
    for (const value of values) {
        const td = document.createElement('td');
        if (value instanceof Node) td.appendChild(value);
        else td.textContent = value ?? '';
        tr.appendChild(td);
    }
    return tr;
}

function setEmptyMessage(tbodyId, colspan, message, isError = false) {
    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = colspan;
    td.className = 'empty-msg';
    if (isError) td.style.color = '#f87171';
    td.textContent = message;
    tr.appendChild(td);
    el(tbodyId).replaceChildren(tr);
}

// ------------------------------------------------------------------ sign-in (Cognito hosted page + PKCE)
function base64UrlEncode(bytes) {
    return btoa(String.fromCharCode(...new Uint8Array(bytes)))
        .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function randomString() {
    return base64UrlEncode(crypto.getRandomValues(new Uint8Array(32)));
}

async function login() {
    const verifier = randomString();
    const state = randomString();
    sessionStorage.setItem('pkce_verifier', verifier);
    sessionStorage.setItem('oauth_state', state);

    const challenge = base64UrlEncode(
        await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
    );
    const params = new URLSearchParams({
        response_type: 'code',
        client_id: COGNITO_CLIENT_ID,
        redirect_uri: REDIRECT_URI,
        scope: 'openid profile',
        state,
        code_challenge: challenge,
        code_challenge_method: 'S256',
    });
    window.location.assign(`${COGNITO_DOMAIN}/oauth2/authorize?${params}`);
}

async function handleRedirectFromCognito() {
    const params = new URLSearchParams(window.location.search);
    const code = params.get('code');
    if (!code) return false;

    // Remove ?code=... from the address bar
    window.history.replaceState({}, document.title, window.location.pathname);

    const verifier = sessionStorage.getItem('pkce_verifier');
    const expectedState = sessionStorage.getItem('oauth_state');
    sessionStorage.removeItem('pkce_verifier');
    sessionStorage.removeItem('oauth_state');
    if (!verifier || params.get('state') !== expectedState) {
        setStatus('loginStatus', 'Sign-in could not be verified. Please try again.', 'error');
        return false;
    }

    const res = await fetch(`${COGNITO_DOMAIN}/oauth2/token`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({
            grant_type: 'authorization_code',
            client_id: COGNITO_CLIENT_ID,
            code,
            redirect_uri: REDIRECT_URI,
            code_verifier: verifier,
        }),
    });
    if (!res.ok) {
        setStatus('loginStatus', 'Sign-in failed. Please try again.', 'error');
        return false;
    }
    const tokens = await res.json();
    sessionStorage.setItem('id_token', tokens.id_token);
    return true;
}

function logout() {
    sessionStorage.clear();
    const params = new URLSearchParams({ client_id: COGNITO_CLIENT_ID, logout_uri: REDIRECT_URI });
    window.location.assign(`${COGNITO_DOMAIN}/logout?${params}`);
}

// ------------------------------------------------------------------ API calls
async function api(path, options = {}) {
    const token = sessionStorage.getItem('id_token');
    const res = await fetch(`${API_URL}${path}`, {
        ...options,
        headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${token}`,
            ...(options.headers || {}),
        },
    });

    if (res.status === 401) {
        // Token missing or expired: back to the sign-in screen
        sessionStorage.removeItem('id_token');
        showLoginView('Your session has expired. Please sign in again.');
        throw new Error('Not signed in');
    }

    let data = {};
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) {
        const err = new Error(data.error || `Request failed (${res.status})`);
        err.status = res.status;
        err.data = data;
        throw err;
    }
    return data;
}

// ------------------------------------------------------------------ views
let currentUser = null;   // from GET /me: staff_id, full_name, role, locations
let allShifts = [];       // last loaded shifts (the location filter works on these)

const isAdmin = () => currentUser.role === 'ADMIN';
const isReviewer = () => ['ADMIN', 'MANAGER'].includes(currentUser.role);

function showLoginView(message) {
    el('dashboardView').classList.add('hidden');
    el('loginView').classList.remove('hidden');
    if (message) setStatus('loginStatus', message, 'error');
}

function showDashboard(user) {
    currentUser = user;
    el('loginView').classList.add('hidden');
    el('dashboardView').classList.remove('hidden');

    const where = user.role === 'ADMIN' ? ' | All locations'
        : user.locations.length ? ` | ${user.locations.map(l => l.name).join(', ')}` : '';
    el('welcomeTitle').textContent = `Welcome, ${user.full_name}`;
    el('userRoleBadge').textContent = `Role: ${user.role} | Staff ID: ${user.staff_id}${where}`;

    // Hiding these is only for a tidy UI. The API enforces the real rules.
    el('pendingCard').classList.toggle('hidden', !isReviewer());
    el('locationsCard').classList.toggle('hidden', !isAdmin());
    el('staffFormCard').classList.toggle('hidden', !isReviewer());
    el('rosterCard').classList.toggle('hidden', !isReviewer());
    el('shiftStaffIdWrap').classList.toggle('hidden', !isReviewer());
    el('shiftsFilterWrap').classList.toggle('hidden', !isReviewer());

    // Managers can only add regular staff
    for (const opt of el('staffRole').options) opt.hidden = !isAdmin() && opt.value !== 'STAFF';
    el('staffRole').value = 'STAFF';

    el('shiftHint').textContent = {
        ADMIN: 'Shifts you add are approved straight away.',
        MANAGER: 'Shifts you add for your staff are approved straight away. Your own shifts go to an admin or another manager for approval.',
        STAFF: 'Shifts you log are sent to your manager for approval.',
    }[user.role];
    el('shiftsTableHeader').textContent = {
        ADMIN: 'All Shifts (Admin Master View)',
        MANAGER: 'Shifts at Your Locations',
        STAFF: 'My Shifts',
    }[user.role];
    el('rosterTitle').textContent = isAdmin() ? 'Registered Staff Roster' : 'Staff at Your Locations';
    el('timesheetsTitle').textContent = isReviewer() ? 'Timesheets' : 'My Timesheet';
    el('leaveStaffIdWrap').classList.toggle('hidden', !isReviewer());
    el('openPostWrap').classList.toggle('hidden', !isReviewer());
    el('openHint').textContent = isReviewer() ? 'Open shifts at your locations, with who has claimed them.' : 'Shifts at your locations that need someone. Claim one to put yourself forward.';
    el('leaveListTitle').textContent = isReviewer() ? 'Team leave (last 30 days and coming year)' : 'My leave';
    renderBalance();
    el('tsLocationWrap').classList.toggle('hidden', !isReviewer());
    setDefaultTimesheetRange();
    setupRota();

    fillLocationControls();
    loadDashboardData();
}

// Location pickers: the shift form, the staff form checkboxes, and the shifts filter
function fillLocationControls() {
    const locs = currentUser.locations;
    if (!el('newLocationTz').options.length) el('newLocationTz').append(...tzOptions('Europe/London'));

    const shiftSelect = el('shiftLocation');
    const previous = shiftSelect.value;
    shiftSelect.replaceChildren(...(locs.length ? locs : [{ location_id: '', name: '(no location assigned)' }])
        .map(l => new Option(l.name, l.location_id)));
    if ([...shiftSelect.options].some(o => o.value === previous)) shiftSelect.value = previous;

    el('staffLocations').replaceChildren(...(locs.length ? locs.map(l => {
        const label = document.createElement('label');
        label.className = 'checkbox';
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = l.location_id;
        label.append(box, ` ${l.name}`);
        return label;
    }) : [Object.assign(document.createElement('p'), {
        className: 'hint',
        textContent: isAdmin() ? 'No locations yet - add one in the Locations panel.' : 'You have no locations.',
    })]));

    updateShiftLength();
    // Rota location: managers/staff pick one of theirs; admins can also see all
    const rotaSel = el('rotaLocation');
    const rotaChosen = rotaSel.value;
    rotaSel.replaceChildren(...(isAdmin() ? [new Option('All locations', '')] : []), ...locs.map(l => new Option(l.name, l.location_id)));
    if ([...rotaSel.options].some(o => o.value === rotaChosen)) rotaSel.value = rotaChosen;
    el('openLocation').replaceChildren(...locs.filter(l => l.is_active !== false).map(l => new Option(l.name, l.location_id)));
    for (const id of ['shiftsLocationFilter', 'tsLocation']) {
        const filter = el(id);
        const chosen = filter.value;
        filter.replaceChildren(new Option('All locations', ''), ...locs.map(l => new Option(l.name, l.location_id)));
        filter.value = [...filter.options].some(o => o.value === chosen) ? chosen : '';
    }
}

async function refreshMe() {
    currentUser = await api('/me');
    fillLocationControls();
}

window.addEventListener('DOMContentLoaded', async () => {
    try {
        await handleRedirectFromCognito();
        if (!sessionStorage.getItem('id_token')) return showLoginView();
        showDashboard(await api('/me'));
    } catch (err) {
        if (err.message !== 'Not signed in') showLoginView(err.message);
    }
});

// ------------------------------------------------------------------ locations (admin)
async function addLocation() {
    const name = el('newLocationName').value.trim();
    if (!name) return setStatus('locationsStatus', 'Enter a location name.', 'error');
    try {
        const result = await api('/locations', { method: 'POST', body: JSON.stringify({ name, timezone: el('newLocationTz').value }) });
        el('newLocationName').value = '';
        setStatus('locationsStatus', result.message, 'success');
        await refreshMe();
        loadDashboardData();
    } catch (err) {
        setStatus('locationsStatus', err.message, 'error');
    }
}

async function updateLocation(loc, changes) {
    try {
        const result = await api('/locations/update', {
            method: 'POST',
            body: JSON.stringify({ location_id: loc.location_id, ...changes }),
        });
        setStatus('locationsStatus', result.message, 'success');
        await refreshMe();
        loadDashboardData();
    } catch (err) {
        setStatus('locationsStatus', err.message, 'error');
    }
}

function renameLocation(loc) {
    const name = prompt(`New name for ${loc.name}:`, loc.name);
    if (name && name.trim() && name.trim() !== loc.name) updateLocation(loc, { name: name.trim() });
}

function toggleLocation(loc) {
    if (loc.is_active && !confirm(`Deactivate ${loc.name}? No new shifts can be added there, but its history is kept.`)) return;
    updateLocation(loc, { is_active: !loc.is_active });
}

async function loadLocations() {
    try {
        const { locations = [] } = await api('/locations');
        if (locations.length === 0) return setEmptyMessage('locationsTableBody', 5, 'No locations yet.');
        el('locationsTableBody').replaceChildren(...locations.map(loc => {
            const badge = document.createElement('span');
            badge.className = `badge ${loc.is_active ? 'badge-approved' : 'badge-cancelled'}`;
            badge.textContent = loc.is_active ? 'Active' : 'Inactive';
            const actions = document.createElement('div');
            actions.className = 'actions';
            actions.append(
                actionButton('Rename', '#555', () => renameLocation(loc)),
                actionButton(loc.geofence ? 'Edit geofence' : 'Set geofence', '#555', () => openGeofence(loc)),
                actionButton(loc.is_active ? 'Deactivate' : 'Activate', loc.is_active ? '#ef4444' : '#22c55e', () => toggleLocation(loc)),
            );
            const fence = loc.geofence ? `Within ${loc.geofence.radius_m} m` : 'Off';
            const tz = document.createElement('select');
            tz.className = 'tz-select';
            tz.append(...tzOptions(loc.timezone));
            tz.addEventListener('change', () => updateLocation(loc, { timezone: tz.value }));
            return makeRow([loc.name, badge, tz, fence, actions]);
        }));
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('locationsTableBody', 5, err.message, true);
    }
}

// ------------------------------------------------------------------ staff: add / edit
let editingStaff = null; // the staff member being edited, or null when adding

function checkedLocations() {
    return [...el('staffLocations').querySelectorAll('input:checked')].map(b => b.value);
}

function startStaffEdit(v) {
    editingStaff = v;
    el('staffFormTitle').textContent = `Edit ${v.full_name} (${v.staff_id})`;
    el('staffId').value = v.staff_id;
    el('staffId').disabled = true;
    el('staffName').value = v.full_name;
    el('staffJobTitle').value = v.job_title;
    el('staffRole').value = v.role;
    el('staffRole').disabled = v.staff_id === currentUser.staff_id; // can't change own role
    el('staffCreateOnly').classList.add('hidden');
    el('staffEditOnly').classList.remove('hidden');
    el('staffAllowance').value = v.holiday ? v.holiday.allowance : 28;
    for (const box of el('staffLocations').querySelectorAll('input')) box.checked = v.location_ids.includes(box.value);
    el('saveStaffBtn').textContent = 'Save changes';
    el('cancelStaffEditBtn').classList.remove('hidden');
    setStatus('staffStatus', '', '');
    el('staffFormCard').scrollIntoView({ behavior: 'smooth' });
}

function cancelStaffEdit() {
    editingStaff = null;
    el('staffFormTitle').textContent = 'Add New Staff Member';
    el('staffId').disabled = false;
    el('staffRole').disabled = false;
    el('staffRole').value = 'STAFF';
    el('staffCreateOnly').classList.remove('hidden');
    el('staffEditOnly').classList.add('hidden');
    for (const id of ['staffId', 'staffName', 'staffJobTitle', 'staffEmail', 'staffPassword']) el(id).value = '';
    for (const box of el('staffLocations').querySelectorAll('input')) box.checked = false;
    el('saveStaffBtn').textContent = 'Register Staff';
    el('cancelStaffEditBtn').classList.add('hidden');
}

async function saveStaff() {
    const common = {
        full_name: el('staffName').value.trim(),
        job_title: el('staffJobTitle').value.trim(),
        role: el('staffRole').value,
        location_ids: checkedLocations(),
    };
    try {
        let result;
        if (editingStaff) {
            const payload = { staff_id: editingStaff.staff_id, ...common };
            // Keep inactive locations the person already has (they aren't shown as checkboxes)
            const shown = new Set(currentUser.locations.map(l => l.location_id));
            payload.location_ids.push(...editingStaff.location_ids.filter(id => !shown.has(id)));
            if (editingStaff.staff_id === currentUser.staff_id) delete payload.role;
            if (el('staffAllowance').value !== '') payload.holiday_allowance_days = Number(el('staffAllowance').value);
            setStatus('staffStatus', 'Saving...', 'loading');
            result = await api('/volunteers/update', { method: 'POST', body: JSON.stringify(payload) });
            cancelStaffEdit();
        } else {
            const payload = {
                staff_id: el('staffId').value.trim(),
                email: el('staffEmail').value.trim(),
                password: el('staffPassword').value,
                ...common,
            };
            if (!payload.staff_id || !payload.full_name || !payload.email || !payload.password) {
                return setStatus('staffStatus', 'Staff ID, full name, email and temporary password are required.', 'error');
            }
            setStatus('staffStatus', 'Registering...', 'loading');
            result = await api('/volunteers', { method: 'POST', body: JSON.stringify(payload) });
            cancelStaffEdit();
        }
        setStatus('staffStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        setStatus('staffStatus', err.message, 'error');
    }
}

async function toggleStaffStatus(staffId, makeActive) {
    try {
        const result = await api('/volunteers/status', {
            method: 'POST',
            body: JSON.stringify({ staff_id: staffId, is_active: makeActive }),
        });
        setStatus('staffStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        alert(err.message);
    }
}

async function resetStaffPassword(staffId) {
    const newPassword = prompt(
        `Temporary password for ${staffId} (min 10 characters, with upper case, lower case and a number). ` +
        'They will choose their own password at next sign-in.'
    );
    if (!newPassword) return;
    try {
        const result = await api('/volunteers/password', {
            method: 'POST',
            body: JSON.stringify({ staff_id: staffId, password: newPassword }),
        });
        alert(result.message);
    } catch (err) {
        alert(err.message);
    }
}

async function setStaffEmail(staffId, currentEmail) {
    const email = prompt(`Email address for ${staffId} (used for shift notifications):`, currentEmail || '');
    if (email === null || email.trim() === '' || email.trim() === currentEmail) return;
    try {
        const result = await api('/volunteers/email', {
            method: 'POST',
            body: JSON.stringify({ staff_id: staffId, email: email.trim() }),
        });
        setStatus('staffStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        alert(err.message);
    }
}

// ------------------------------------------------------------------ shifts: log / edit
let editingShift = null; // the shift being edited, or null when logging a new one

function friendlyShiftType(type) {
    return { MORNING_SHIFT: 'Morning', AFTERNOON_SHIFT: 'Afternoon', NIGHT_SHIFT: 'Night' }[type] || type;
}

// ---- times & timezones
// The 13 timezones offered in the pickers (the API accepts any IANA name).
const TIMEZONES = [
    'Europe/London', 'Europe/Dublin', 'Europe/Amsterdam',
    'America/New_York', 'America/Chicago', 'America/Denver', 'America/Los_Angeles',
    'Australia/Sydney', 'Australia/Melbourne', 'Australia/Brisbane', 'Australia/Perth',
    'Africa/Lagos', 'UTC',
];
const BROWSER_TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;

function tzOptions(selected) {
    const names = TIMEZONES.includes(selected) || !selected ? TIMEZONES : [selected, ...TIMEZONES];
    return names.map(tz => {
        const o = new Option(tz.replace('_', ' '), tz);
        o.selected = tz === selected;
        return o;
    });
}

function tzCity(tz) {
    return (tz || '').split('/').pop().replace(/_/g, ' ');
}

// "07:00–15:00", or "22:00–06:00 (overnight)"
function shiftTimes(s) {
    return `${s.start_time}–${s.end_time}${s.end_time <= s.start_time ? ' (overnight)' : ''}`;
}

// A time in the shift's own timezone (not the viewer's)
function timeOf(iso, tz) {
    if (!iso) return '';
    return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: tz || undefined });
}

// Date + time parts of an instant in a timezone, for <input type="datetime-local"> and CSV
function partsIn(iso, tz) {
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
        timeZone: tz || undefined, year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    }).formatToParts(new Date(iso)).map(p => [p.type, p.value]));
    return { date: `${parts.year}-${parts.month}-${parts.day}`, time: `${parts.hour}:${parts.minute}` };
}

function todayIn(tz) {
    return partsIn(new Date().toISOString(), tz).date;
}

function selectedShiftTimezone() {
    const loc = currentUser.locations.find(l => l.location_id === el('shiftLocation').value);
    return editingShift ? editingShift.timezone : (loc ? loc.timezone : null);
}

function updateShiftLength() {
    const a = el('shiftStart').value, b = el('shiftEnd').value;
    if (!a || !b || a === b) return (el('shiftLength').textContent = '');
    const mins = ((Number(b.slice(0, 2)) * 60 + Number(b.slice(3))) - (Number(a.slice(0, 2)) * 60 + Number(a.slice(3))) + 1440) % 1440;
    el('shiftLength').textContent = `${Math.round(mins / 6) / 10}h${b <= a ? ', ends next day' : ''}`;
    const tz = selectedShiftTimezone();
    el('shiftTzHint').textContent = tz ? `Times are ${tzCity(tz)} time (${tz}).` : '';
}

function shiftRef(s) {
    return { staff_id: s.staff_id, date: s.date, shift_id: s.shift_id };
}

function startEdit(s) {
    editingShift = s;
    el('shiftFormTitle').textContent = `Edit shift: ${s.full_name}, ${s.date}`;
    el('shiftStaffId').value = s.staff_id;
    el('shiftStaffId').disabled = true;
    if (s.location_id && [...el('shiftLocation').options].some(o => o.value === s.location_id)) {
        el('shiftLocation').value = s.location_id;
    }
    el('shiftDate').value = s.date;
    el('shiftStart').value = s.start_time;
    el('shiftEnd').value = s.end_time;
    updateShiftLength();
    el('saveShiftBtn').textContent = 'Save changes';
    el('cancelEditBtn').classList.remove('hidden');
    setStatus('shiftStatus', '', '');
    el('shiftFormCard').scrollIntoView({ behavior: 'smooth' });
}

function cancelEdit() {
    editingShift = null;
    el('shiftFormTitle').textContent = 'Log Shift';
    el('shiftStaffId').disabled = false;
    el('shiftStaffId').value = '';
    el('saveShiftBtn').textContent = 'Log shift';
    el('cancelEditBtn').classList.add('hidden');
}

async function saveShift() {
    const date = el('shiftDate').value;
    const start_time = el('shiftStart').value;
    const end_time = el('shiftEnd').value;
    const locationId = el('shiftLocation').value;
    const staffId = el('shiftStaffId').value.trim();

    if (!date || !start_time || !end_time) {
        setStatus('shiftStatus', 'Please enter a date, start time and end time.', 'error');
        return;
    }
    if (start_time === end_time) {
        setStatus('shiftStatus', 'The end time must be different from the start time.', 'error');
        return;
    }

    setStatus('shiftStatus', editingShift ? 'Saving changes...' : 'Logging shift...', 'loading');
    try {
        let result;
        if (editingShift) {
            const payload = { ...shiftRef(editingShift), new_date: date, start_time, end_time };
            if (locationId) payload.location_id = locationId;
            result = await api('/shifts/update', { method: 'POST', body: JSON.stringify(payload) });
            cancelEdit();
        } else {
            const payload = { date, start_time, end_time };
            if (locationId) payload.location_id = locationId;
            if (isReviewer() && staffId) payload.staff_id = staffId;
            try {
                result = await api('/shifts/log', { method: 'POST', body: JSON.stringify(payload) });
            } catch (err) {
                if (!(err.status === 409 && err.data && err.data.unavailable && confirm(err.message))) throw err;
                result = await api('/shifts/log', { method: 'POST', body: JSON.stringify({ ...payload, ignore_availability: true }) });
            }
            el('shiftStaffId').value = '';
        }
        setStatus('shiftStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        setStatus('shiftStatus', err.message, 'error');
    }
}

// ------------------------------------------------------------------ shifts: review / cancel
async function reviewShift(s, decision) {
    let reason = '';
    if (decision === 'REJECT') {
        reason = prompt(`Reason for rejecting ${s.full_name}'s shift on ${s.date}, ${shiftTimes(s)} (they will see this):`);
        if (reason === null) return; // pressed Cancel
    }
    setStatus('pendingStatus', decision === 'APPROVE' ? 'Approving...' : 'Rejecting...', 'loading');
    try {
        const result = await api('/shifts/review', {
            method: 'POST',
            body: JSON.stringify({ ...shiftRef(s), decision, reason }),
        });
        setStatus('pendingStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        setStatus('pendingStatus', err.message, 'error');
    }
}

async function cancelShift(s) {
    let reason = '';
    if (isReviewer() && s.staff_id !== currentUser.staff_id) {
        reason = prompt(`Cancel ${s.full_name}'s shift on ${s.date}? Optional reason (they will see this):`);
        if (reason === null) return;
    } else if (!confirm(`Cancel your shift on ${s.date}, ${shiftTimes(s)}?`)) {
        return;
    }
    try {
        const result = await api('/shifts/cancel', {
            method: 'POST',
            body: JSON.stringify({ ...shiftRef(s), reason }),
        });
        setStatus('shiftsStatus', result.message, 'success');
        if (editingShift && editingShift.shift_id === s.shift_id) cancelEdit();
        loadDashboardData();
    } catch (err) {
        setStatus('shiftsStatus', err.message, 'error');
    }
}

// ------------------------------------------------------------------ rendering
function actionButton(label, color, onClick) {
    const btn = document.createElement('button');
    btn.textContent = label;
    btn.className = 'btn-small';
    btn.style.backgroundColor = color;
    btn.addEventListener('click', onClick);
    return btn;
}

function statusCell(s) {
    const wrap = document.createElement('div');
    const badge = document.createElement('span');
    badge.className = `badge badge-${s.status.toLowerCase()}`;
    badge.textContent = s.status.charAt(0) + s.status.slice(1).toLowerCase();
    wrap.appendChild(badge);
    if (s.draft) {
        const d = document.createElement('span');
        d.className = 'badge badge-draft';
        d.textContent = 'Draft';
        wrap.appendChild(d);
    }
    if (s.reason && (s.status === 'REJECTED' || s.status === 'CANCELLED')) {
        const note = document.createElement('div');
        note.className = 'reason';
        note.textContent = s.reason;
        wrap.appendChild(note);
    }
    return wrap;
}

// Mirrors the API's rules, so people only see buttons they can actually use
function canReview(s) {
    if (isAdmin()) return true;
    return currentUser.role === 'MANAGER' && s.staff_id !== currentUser.staff_id
        && currentUser.locations.some(l => l.location_id === s.location_id);
}

function shiftActions(s) {
    const actions = document.createElement('div');
    actions.className = 'actions';
    const canChange = !s.clock_in && (canReview(s)   // started shifts are corrected via the timesheet
        ? ['PENDING', 'APPROVED'].includes(s.status)
        : s.staff_id === currentUser.staff_id && s.status === 'PENDING');
    if (canChange) {
        actions.append(
            actionButton('Edit', '#555', () => startEdit(s)),
            actionButton('Cancel', '#ef4444', () => cancelShift(s)),
        );
    }
    if (canSwap(s)) actions.append(actionButton('Swap', '#8b5cf6', () => openSwapPanel(s)));
    return actions;
}

function renderShifts() {
    const filter = el('shiftsLocationFilter').value;
    const shifts = filter ? allShifts.filter(s => s.location_id === filter) : allShifts;
    if (shifts.length === 0) return setEmptyMessage('shiftsTableBody', 8, 'No shifts found.');
    el('shiftsTableBody').replaceChildren(...shifts.map(s =>
        makeRow([s.staff_id, s.full_name, s.date, s.location_name || '-', withSub(shiftTimes(s), friendlyShiftType(s.shift_type)), s.hours,
                 statusCell(s), shiftActions(s)])
    ));
}

function renderPending() {
    const pending = allShifts.filter(s => s.status === 'PENDING' && canReview(s));
    el('pendingCount').textContent = pending.length;
    updatePendingTotal();
    if (pending.length === 0) return setEmptyMessage('pendingTableBody', 7, 'Nothing waiting for approval.');
    el('pendingTableBody').replaceChildren(...pending.map(s => {
        const actions = document.createElement('div');
        actions.className = 'actions';
        actions.append(
            actionButton('Approve', '#22c55e', () => reviewShift(s, 'APPROVE')),
            actionButton('Reject', '#ef4444', () => reviewShift(s, 'REJECT')),
        );
        return makeRow([s.staff_id, s.full_name, s.date, s.location_name || '-', withSub(shiftTimes(s), friendlyShiftType(s.shift_type)), s.hours, actions]);
    }));
}

async function loadRoster() {
    try {
        const { volunteers = [] } = await api('/volunteers');
        rosterRows = volunteers;
        renderRota();
        if (volunteers.length === 0) return setEmptyMessage('staffTableBody', 8, 'No staff registered.');
        el('staffTableBody').replaceChildren(...volunteers.map(v => {
            const isMe = v.staff_id === currentUser.staff_id;
            const active = v.is_active !== false;
            const actions = document.createElement('div');
            actions.className = 'actions';
            if (isAdmin()) actions.append(actionButton('Edit', '#555', () => startStaffEdit(v)));
            if (!isMe) {
                actions.append(
                    actionButton(active ? 'Deactivate' : 'Activate', active ? '#ef4444' : '#22c55e',
                        () => toggleStaffStatus(v.staff_id, !active)),
                    actionButton('Reset password', '#555', () => resetStaffPassword(v.staff_id)),
                );
            }
            actions.append(actionButton(v.email ? 'Change email' : 'Add email', '#555', () => setStaffEmail(v.staff_id, v.email)));
            const name = active ? v.full_name : `${v.full_name} (inactive)`;
            return makeRow([v.staff_id, name, v.job_title, v.email || '(none)', v.role,
                            v.location_names.join(', ') || '-',
                            v.holiday ? withSub(`${fmtDays(v.holiday.remaining)} left`, `of ${fmtDays(v.holiday.allowance)}`) : '', actions]);
        }));
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('staffTableBody', 8, err.message, true);
    }
}

async function loadDashboardData() {
    if (isAdmin()) loadLocations();
    if (isReviewer()) loadRoster();
    if (isReviewer()) loadPendingTimesheets();
    loadTimesheets();
    loadLeave();
    loadAvailability();
    loadOpenShifts();
    loadSwaps();

    try {
        const { shifts = [] } = await api('/shifts');
        allShifts = shifts;
        renderClockCard();
        loadRotaLeave();
        if (isReviewer()) renderPending();
        renderShifts();
    } catch (err) {
        if (err.message !== 'Not signed in') {
            setEmptyMessage('shiftsTableBody', 8, 'Error loading shifts.', true);
            if (isReviewer()) setEmptyMessage('pendingTableBody', 7, 'Error loading shifts.', true);
        }
    }
}

// ------------------------------------------------------------------ clock in / out
function localDateString(d = new Date()) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}



const CLOCK_IN_EARLY_MINUTES = 30; // must match the API

function dayLabel(s) {
    const today = todayIn(s.timezone);
    const d = new Date(`${today}T12:00:00Z`);
    const shift = (n) => new Date(d.getTime() + n * 86400000).toISOString().slice(0, 10);
    return { [today]: 'Today', [shift(1)]: 'Tomorrow', [shift(-1)]: 'Yesterday' }[s.date] || s.date;
}

function renderClockCard() {
    // My approved shifts that start within 12 hours, are in progress, or ended in the last 6 hours
    const now = Date.now(), H = 3600000;
    const mine = allShifts
        .filter(s => s.staff_id === currentUser.staff_id && s.status === 'APPROVED')
        .filter(s => s.timesheet_status === 'IN_PROGRESS' ||
                     (Date.parse(s.start_at) - 12 * H <= now && now <= Date.parse(s.end_at) + 6 * H))
        .sort((a, b) => a.start_at.localeCompare(b.start_at));

    if (mine.length === 0) {
        const p = document.createElement('p');
        p.className = 'hint';
        p.textContent = 'No approved shifts in the next 12 hours.';
        return el('clockList').replaceChildren(p);
    }

    el('clockList').replaceChildren(...mine.map(s => {
        const item = document.createElement('div');
        item.className = 'clock-item';
        const info = document.createElement('div');
        const what = document.createElement('div');
        what.className = 'what';
        const zoneNote = s.timezone && s.timezone !== BROWSER_TZ ? ` (${tzCity(s.timezone)} time)` : '';
        what.textContent = `${dayLabel(s)} ${shiftTimes(s)}${zoneNote}${s.location_name ? ` at ${s.location_name}` : ''}`;
        const state = document.createElement('div');
        state.className = 'state';
        const actions = document.createElement('div');
        actions.className = 'actions';
        const t = (iso) => timeOf(iso, s.timezone);

        switch (s.timesheet_status) {
            case 'NOT_STARTED': {
                const opens = Date.parse(s.start_at) - CLOCK_IN_EARLY_MINUTES * 60000;
                if (now < opens) {
                    state.textContent = `Clock-in opens at ${t(new Date(opens).toISOString())}`;
                } else if (now >= Date.parse(s.end_at)) {
                    state.textContent = 'This shift has ended without a clock-in. Ask your manager to add your times.';
                } else {
                    const site = currentUser.locations.find(l => l.location_id === s.location_id);
                    const late = now > Date.parse(s.start_at) ? ` · Started at ${s.start_time}` : '';
                    state.textContent = 'Not clocked in yet' + late +
                        (site && site.geofence ? ` · You need to be within ${site.geofence.radius_m} m of the site` : '');
                    actions.append(actionButton('Clock in', '#22c55e', () => clockAction(s, 'IN')));
                }
                break;
            }
            case 'IN_PROGRESS':
                if (s.on_break_since) {
                    state.textContent = `Clocked in at ${t(s.clock_in)} · On break since ${t(s.on_break_since)}`;
                    actions.append(actionButton('End break', '#3b82f6', () => clockAction(s, 'BREAK_END')));
                } else {
                    state.textContent = `Clocked in at ${t(s.clock_in)}` + (s.late_minutes ? ` (${s.late_minutes} min late)` : '') +
                        (Number(s.break_minutes) ? ` · Breaks so far: ${s.break_minutes} min` : '');
                    actions.append(actionButton('Start break', '#555', () => clockAction(s, 'BREAK_START')));
                }
                actions.append(actionButton('Clock out', '#ef4444', () => clockAction(s, 'OUT')));
                break;
            default:
                state.textContent = `Done: ${t(s.clock_in)}–${t(s.clock_out)}, worked ${s.worked_hours}h` +
                    (s.timesheet_status === 'APPROVED' ? ' (approved)' : ' (awaiting approval)');
        }
        info.append(what, state);
        item.append(info, actions);
        return item;
    }));
}

// Keep the clock card current (e.g. the Clock in button appears when clock-in opens)
setInterval(() => { if (currentUser && allShifts.length) renderClockCard(); }, 60000);

async function clockAction(s, action) {
    // Show feedback straight away (and replace any earlier message)
    setStatus('clockStatus', { IN: 'Clocking in...', OUT: 'Clocking out...', BREAK_START: 'Starting break...', BREAK_END: 'Ending break...' }[action], 'loading');
    try {
        const payload = { date: s.date, shift_id: s.shift_id, action };
        // At a geofenced site, clock-in (and clock-out, for the record) includes where you are
        const site = currentUser.locations.find(l => l.location_id === s.location_id);
        if (site && site.geofence && (action === 'IN' || action === 'OUT')) {
            setStatus('clockStatus', 'Checking your location...', 'loading');
            try {
                payload.position = await getPosition();
            } catch (geoErr) {
                if (action === 'IN') return setStatus('clockStatus', geoErr.message, 'error');
                // clock-out still goes ahead without a position
            }
        }
        const result = await api('/shifts/clock', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('clockStatus', action === 'IN' ? `Clocked in at ${timeOf(result.clock_in, s.timezone)}.` : result.message, 'success');
        loadDashboardData();
    } catch (err) {
        setStatus('clockStatus', err.message, 'error');
    }
}

// ------------------------------------------------------------------ timesheets
let timesheetRows = [];
let timesheetLeave = []; // approved leave in the timesheet period
let adjusting = null; // the timesheet row being corrected

function setDefaultTimesheetRange() {
    // This week, Monday to Sunday
    const now = new Date();
    const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - ((now.getDay() + 6) % 7));
    const sunday = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 6);
    el('tsFrom').value = localDateString(monday);
    el('tsTo').value = localDateString(sunday);
}

function hoursText(n) {
    return n === null || n === undefined ? '' : `${Math.round(Number(n) * 100) / 100}h`;
}

function diffCell(scheduled, worked) {
    const span = document.createElement('span');
    if (worked === null || worked === undefined) return span;
    const diff = Math.round((Number(worked) - Number(scheduled)) * 100) / 100;
    span.textContent = diff === 0 ? '0' : `${diff > 0 ? '+' : ''}${diff}h`;
    if (diff > 0) span.className = 'diff-over';
    if (diff < 0) span.className = 'diff-under';
    return span;
}

function timesheetBadge(status) {
    const badge = document.createElement('span');
    badge.className = `badge badge-${status.toLowerCase()}`;
    badge.textContent = { NOT_STARTED: 'Not started', IN_PROGRESS: 'In progress', SUBMITTED: 'Awaiting approval', APPROVED: 'Approved' }[status] || status;
    return badge;
}

function canReviewTimesheet(r) {
    return isAdmin() || canReview(r);
}

function renderTimesheetLeave() {
    el('tsLeaveWrap').classList.toggle('hidden', timesheetLeave.length === 0);
    el('tsLeaveBody').replaceChildren(...timesheetLeave.map(l =>
        makeRow([withSub(l.full_name, l.staff_id), l.leave_type_name, leaveDates(l), fmtDays(l.days)])));
}

async function loadTimesheets() {
    const from = el('tsFrom').value;
    const to = el('tsTo').value;
    if (!from || !to) return setStatus('timesheetStatus', 'Choose a date range.', 'error');
    const params = new URLSearchParams({ from, to });
    if (isReviewer() && el('tsLocation').value) params.set('location_id', el('tsLocation').value);
    try {
        const { timesheets = [], leave = [] } = await api(`/timesheets?${params}`);
        timesheetRows = timesheets;
        timesheetLeave = leave;
        renderTimesheets();
        renderTimesheetLeave();
    } catch (err) {
        if (err.message !== 'Not signed in') setStatus('timesheetStatus', err.message, 'error');
    }
}

function renderTimesheets() {
    if (timesheetRows.length === 0) {
        setEmptyMessage('timesheetsTableBody', 8, 'No approved shifts in this period.');
        el('tsTotalsWrap').classList.add('hidden');
        return;
    }
    el('timesheetsTableBody').replaceChildren(...timesheetRows.map(r => {
        const status = document.createElement('div');
        status.className = 'status-cell';
        status.append(timesheetBadge(r.timesheet_status));
        if (r.adjusted_by) {
            const note = document.createElement('div');
            note.className = 'reason';
            note.textContent = `Corrected by ${r.adjusted_by}: ${r.adjust_note}`;
            status.append(note);
        }
        const actions = timesheetActions(r);
        if (actions.childElementCount) status.append(actions);

        const out = r.clock_out ? timeOf(r.clock_out, r.timezone) : (r.on_break_since ? 'on break' : '');
        return makeRow([
            withSub(r.full_name, r.staff_id),
            r.date,
            withSub(shiftTimes(r), [r.location_name, hoursText(r.hours)].filter(Boolean).join(' · ')),
            timeWithDistance(timeOf(r.clock_in, r.clock_in && r.timezone), r.clock_in_distance_m, r.late_minutes ? `${r.late_minutes} min late` : ''),
            timeWithDistance(out, r.clock_out_distance_m, r.left_early_minutes ? `left ${r.left_early_minutes} min early` : ''),
            r.clock_in ? `${r.break_minutes}m` : '',
            workedCell(r),
            status,
        ]);
    }));

    // Totals per person (only useful when there's more than one person)
    const totals = new Map();
    for (const r of timesheetRows) {
        const t = totals.get(r.staff_id) || { name: `${r.full_name} (${r.staff_id})`, shifts: 0, scheduled: 0, worked: 0, pending: 0 };
        t.shifts += 1;
        t.scheduled += Number(r.hours);
        t.worked += Number(r.worked_hours || 0);
        if (r.timesheet_status === 'SUBMITTED') t.pending += 1;
        totals.set(r.staff_id, t);
    }
    el('tsTotalsWrap').classList.toggle('hidden', !isReviewer());
    el('tsTotalsBody').replaceChildren(...[...totals.values()].sort((a, b) => a.name.localeCompare(b.name)).map(t =>
        makeRow([t.name, t.shifts, hoursText(t.scheduled), hoursText(t.worked), diffCell(t.scheduled, t.worked), t.pending || ''])
    ));
}

function withSub(main, sub) {
    const wrap = document.createElement('div');
    wrap.append(main ?? '');
    if (sub) {
        const s = document.createElement('div');
        s.className = 'cell-sub';
        s.textContent = sub;
        wrap.append(s);
    }
    return wrap;
}

function workedCell(r) {
    const wrap = document.createElement('div');
    wrap.append(hoursText(r.worked_hours));
    if (r.worked_hours !== null && r.worked_hours !== undefined) {
        const d = diffCell(r.hours, r.worked_hours);
        d.classList.add('cell-sub');
        d.style.display = 'block';
        wrap.append(d);
    }
    return wrap;
}

function timesheetActions(r) {
    const actions = document.createElement('div');
    actions.className = 'actions';
    if (canReviewTimesheet(r)) {
        if (r.timesheet_status === 'SUBMITTED') actions.append(actionButton('Approve', '#22c55e', () => approveTimesheet(r)));
        actions.append(actionButton('Correct', '#555', () => openAdjust(r)));
    }
    return actions;
}

// Timesheets waiting for approval (last 31 days), shown in the Pending Approvals panel
let pendingTimesheets = [];
async function loadPendingTimesheets() {
    const to = new Date();
    to.setDate(to.getDate() + 1);
    const from = new Date();
    from.setDate(from.getDate() - 31);
    try {
        const { timesheets = [] } = await api(`/timesheets?${new URLSearchParams({ from: localDateString(from), to: localDateString(to) })}`);
        pendingTimesheets = timesheets.filter(r => r.timesheet_status === 'SUBMITTED' && canReviewTimesheet(r) &&
            !(currentUser.role === 'MANAGER' && r.staff_id === currentUser.staff_id));
        el('tsPendingCount').textContent = pendingTimesheets.length;
        updatePendingTotal();
        if (pendingTimesheets.length === 0) return setEmptyMessage('tsPendingBody', 6, 'No timesheets waiting for approval.');
        el('tsPendingBody').replaceChildren(...pendingTimesheets.map(r => makeRow([
            withSub(r.full_name, r.staff_id),
            r.date,
            withSub(friendlyShiftType(r.shift_type), r.location_name),
            withSub(`${timeOf(r.clock_in, r.timezone)} – ${timeOf(r.clock_out, r.timezone)}`, `scheduled ${shiftTimes(r)}`),
            workedCell(r),
            timesheetActions(r),
        ])));
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('tsPendingBody', 6, err.message, true);
    }
}

function updatePendingTotal() {
    el('pendingTotal').textContent = Number(el('pendingCount').textContent || 0) + pendingTimesheets.length + pendingLeave.length + pendingClaims.length + pendingSwaps.length;
}

async function approveTimesheet(r) {
    setStatus('timesheetStatus', 'Approving...', 'loading');
    setStatus('pendingStatus', 'Approving...', 'loading');
    try {
        const result = await api('/timesheets/approve', { method: 'POST', body: JSON.stringify(shiftRef(r)) });
        setStatus('timesheetStatus', result.message, 'success');
        setStatus('pendingStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        setStatus('timesheetStatus', err.message, 'error');
        setStatus('pendingStatus', err.message, 'error');
    }
}

// <input type="datetime-local"> works in local time without a timezone
// <input type="datetime-local"> value for an instant, in the shift's timezone
function toLocalInput(iso, tz) {
    if (!iso) return '';
    const p = partsIn(iso, tz);
    return `${p.date}T${p.time}`;
}

function openAdjust(r) {
    adjusting = r;
    el('adjustTitle').textContent = `Correct timesheet: ${r.full_name}, ${r.date}`;
    // Pre-fill with the clock times, or the scheduled times if they never clocked in
    el('adjustIn').value = toLocalInput(r.clock_in || r.start_at, r.timezone);
    el('adjustOut').value = toLocalInput(r.clock_out || (r.clock_in ? '' : r.end_at), r.timezone);
    el('adjustTzHint').textContent = `Scheduled ${shiftTimes(r)}. Enter times in ${tzCity(r.timezone)} time (${r.timezone}).`;
    el('adjustBreak').value = r.break_minutes || 0;
    el('adjustNote').value = '';
    el('adjustPanel').classList.remove('hidden');
    el('adjustPanel').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function closeAdjust() {
    adjusting = null;
    el('adjustPanel').classList.add('hidden');
}

async function saveAdjustment() {
    if (!el('adjustIn').value) return setStatus('timesheetStatus', 'Enter the clock-in time.', 'error');
    const payload = {
        ...shiftRef(adjusting),
        clock_in: el('adjustIn').value,   // site-local time; the API applies the location's timezone
        break_minutes: Number(el('adjustBreak').value || 0),
        note: el('adjustNote').value.trim(),
    };
    if (el('adjustOut').value) payload.clock_out = el('adjustOut').value;
    try {
        const result = await api('/timesheets/adjust', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('timesheetStatus', result.message, 'success');
        closeAdjust();
        loadDashboardData();
    } catch (err) {
        setStatus('timesheetStatus', err.message, 'error');
    }
}

// ------------------------------------------------------------------ CSV export (built in the browser)
function csvCell(value) {
    if (typeof value === 'number') return String(value); // numbers (incl. negative) stay numbers
    let text = value === null || value === undefined ? '' : String(value);
    // Stop spreadsheet apps treating typed-in text as a formula (CSV injection)
    if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
    return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

function localDateTime(iso, tz) {
    return iso ? toLocalInput(iso, tz).replace('T', ' ') : '';
}

function exportTimesheetsCsv() {
    if (timesheetRows.length === 0 && timesheetLeave.length === 0) return setStatus('timesheetStatus', 'Nothing to export for this period.', 'error');
    const header = ['Staff ID', 'Name', 'Job title', 'Date', 'Location', 'Shift', 'Scheduled start', 'Scheduled end', 'Scheduled hours',
                    'Clock in', 'Clock out', 'Break minutes', 'Worked hours', 'Difference', 'Timesheet status', 'Approved by',
                    'Corrected by', 'Correction note', 'Timezone', 'Minutes late', 'Minutes left early',
                    'Clock-in distance from site (m)', 'Clock-out distance from site (m)'];
    const lines = timesheetRows.map(r => [
        r.staff_id, r.full_name, r.job_title, r.date, r.location_name, friendlyShiftType(r.shift_type), r.start_time, r.end_time, r.hours,
        localDateTime(r.clock_in, r.timezone), localDateTime(r.clock_out, r.timezone), r.clock_in ? Number(r.break_minutes) : '',
        r.worked_hours === null || r.worked_hours === undefined ? '' : Number(r.worked_hours),
        r.worked_hours === null || r.worked_hours === undefined ? '' : Math.round((r.worked_hours - r.hours) * 100) / 100,
        r.timesheet_status, r.timesheet_approved_by || '', r.adjusted_by || '', r.adjust_note || '', r.timezone,
        r.late_minutes ?? '', r.left_early_minutes ?? '',
        r.clock_in_distance_m === null || r.clock_in_distance_m === undefined ? '' : Number(r.clock_in_distance_m),
        r.clock_out_distance_m === null || r.clock_out_distance_m === undefined ? '' : Number(r.clock_out_distance_m),
    ]);
    // One row per day of approved leave inside the period (half days count 0.5)
    const from = el('tsFrom').value, to = el('tsTo').value;
    for (const l of timesheetLeave) {
        for (let d = new Date(`${l.start_date}T12:00:00Z`); d <= new Date(`${l.end_date}T12:00:00Z`); d.setUTCDate(d.getUTCDate() + 1)) {
            const day = d.toISOString().slice(0, 10);
            if (day < from || day > to) continue;
            const row = new Array(header.length).fill('');
            row[0] = l.staff_id; row[1] = l.full_name; row[3] = day;
            row[5] = `Leave: ${l.leave_type_name}${l.half_day ? ' (half day)' : ''}`;
            row[header.indexOf('Timesheet status')] = 'LEAVE APPROVED';
            lines.push(row);
        }
    }
    const csv = [header, ...lines].map(row => row.map(csvCell).join(',')).join('\r\n');
    const blob = new Blob(['﻿' + csv], { type: 'text/csv;charset=utf-8' }); // BOM so Excel reads UTF-8
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `timesheets_${el('tsFrom').value}_to_${el('tsTo').value}.csv`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    setStatus('timesheetStatus', `Exported ${lines.length} rows.`, 'success');
}

// ------------------------------------------------------------------ geofencing
// Browser location. Only the distance from the site is stored, never these coordinates.
function getPosition() {
    return new Promise((resolve, reject) => {
        if (!navigator.geolocation) {
            return reject(new Error("This browser can't share your location, so you can't clock in at this site. Try a different browser or ask your manager."));
        }
        navigator.geolocation.getCurrentPosition(
            p => resolve({ latitude: p.coords.latitude, longitude: p.coords.longitude, accuracy: p.coords.accuracy }),
            err => reject(new Error({
                1: 'Location access is blocked. Allow location for this site in your browser settings, then try again.',
                2: "Your location couldn't be found. Check that location services are on, then try again.",
                3: 'Getting your location took too long. Move nearer a window or outside, and try again.',
            }[err.code] || "Your location couldn't be read. Please try again.")),
            { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 },
        );
    });
}

// A clock time with small notes under it: lateness (red) and distance from the site
function timeWithDistance(text, distance, lateNote = '') {
    const hasDistance = distance !== null && distance !== undefined;
    if (!text || (!hasDistance && !lateNote)) return text;
    const wrap = document.createElement('div');
    wrap.append(text);
    if (lateNote) {
        const late = document.createElement('div');
        late.className = 'note-late';
        late.textContent = lateNote;
        wrap.append(late);
    }
    if (hasDistance) {
        const note = document.createElement('div');
        note.className = 'geo-note';
        note.textContent = `${Math.round(distance)} m from site`;
        wrap.append(note);
    }
    return wrap;
}

let geofenceLocation = null;

function updateMapLink() {
    const lat = el('geoLat').value, lng = el('geoLng').value;
    const link = el('geoMapLink');
    link.classList.toggle('hidden', !(lat && lng));
    if (lat && lng) link.href = `https://www.google.com/maps?q=${encodeURIComponent(lat)},${encodeURIComponent(lng)}`;
}

function openGeofence(loc) {
    geofenceLocation = loc;
    el('geofenceTitle').textContent = `Geofence: ${loc.name}`;
    el('geoLat').value = loc.geofence ? loc.geofence.latitude : '';
    el('geoLng').value = loc.geofence ? loc.geofence.longitude : '';
    el('geoRadius').value = loc.geofence ? loc.geofence.radius_m : 200;
    el('geoOffBtn').classList.toggle('hidden', !loc.geofence);
    updateMapLink();
    el('geofencePanel').classList.remove('hidden');
    el('geofencePanel').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function closeGeofence() {
    geofenceLocation = null;
    el('geofencePanel').classList.add('hidden');
}

async function useMyLocationForGeofence() {
    setStatus('locationsStatus', 'Getting your location...', 'loading');
    try {
        const p = await getPosition();
        el('geoLat').value = p.latitude.toFixed(6);
        el('geoLng').value = p.longitude.toFixed(6);
        updateMapLink();
        setStatus('locationsStatus', `Location found (accurate to about ${Math.round(p.accuracy)} m). Check it on the map, then save.`, 'success');
    } catch (err) {
        setStatus('locationsStatus', err.message, 'error');
    }
}

async function saveGeofence() {
    const latitude = parseFloat(el('geoLat').value), longitude = parseFloat(el('geoLng').value);
    const radius_m = parseInt(el('geoRadius').value, 10);
    if (Number.isNaN(latitude) || Number.isNaN(longitude)) {
        return setStatus('locationsStatus', 'Enter a latitude and longitude, or use your current location.', 'error');
    }
    await updateLocation(geofenceLocation, { geofence: { latitude, longitude, radius_m } });
    if (el('locationsStatus').classList.contains('success')) closeGeofence();
}

async function turnOffGeofence() {
    if (!confirm(`Turn off the geofence for ${geofenceLocation.name}? Staff will be able to clock in from anywhere.`)) return;
    await updateLocation(geofenceLocation, { geofence: null });
    if (el('locationsStatus').classList.contains('success')) closeGeofence();
}

document.addEventListener('input', e => {
    if (e.target && (e.target.id === 'geoLat' || e.target.id === 'geoLng')) updateMapLink();
});

document.addEventListener('input', e => {
    if (e.target && ['shiftStart', 'shiftEnd'].includes(e.target.id)) updateShiftLength();
});
document.addEventListener('change', e => {
    if (e.target && e.target.id === 'shiftLocation') updateShiftLength();
});

// ------------------------------------------------------------------ leave
let leaveRows = [];
let pendingLeave = [];

function fmtDays(n) {
    const x = Number(n);
    return x === 0.5 ? '½ day' : `${Math.round(x * 10) / 10} day${x === 1 ? '' : 's'}`;
}

function fmtDate(iso, withYear = true) {
    return new Date(`${iso}T12:00:00Z`).toLocaleDateString(undefined, {
        weekday: 'short', day: 'numeric', month: 'short', year: withYear ? 'numeric' : undefined, timeZone: 'UTC',
    });
}

function leaveDates(l) {
    if (l.start_date === l.end_date) return fmtDate(l.start_date) + (l.half_day ? ' (half day)' : '');
    return `${fmtDate(l.start_date, l.start_date.slice(0, 4) !== l.end_date.slice(0, 4))} – ${fmtDate(l.end_date)}`;
}

function leaveRef(l) {
    return { staff_id: l.staff_id, start_date: l.start_date, leave_id: l.leave_id };
}

function renderBalance() {
    const years = [currentUser.holiday, currentUser.holiday_next_year].filter(Boolean);
    el('holidayBalance').replaceChildren(...years.map(h => {
        const line = document.createElement('div');
        const strong = document.createElement('strong');
        strong.textContent = `${fmtDays(h.remaining)} left`;
        line.append(strong,
            ` of holiday in ${h.year} · allowance ${fmtDays(h.allowance)} · ${fmtDays(h.taken)} taken` +
            (Number(h.pending) ? ` · ${fmtDays(h.pending)} waiting for approval` : ''));
        return line;
    }));
}

function updateLeaveLength() {
    const a = el('leaveStart').value, b = el('leaveEnd').value || a;
    el('leaveHalf').disabled = !(a && a === b);
    if (el('leaveHalf').disabled) el('leaveHalf').checked = false;
    if (!a || b < a) return (el('leaveLength').textContent = '');
    const days = el('leaveHalf').checked ? 0.5 : Math.round((Date.parse(b) - Date.parse(a)) / 86400000) + 1;
    el('leaveLength').textContent = fmtDays(days);
}

function leaveStatusCell(l) {
    const wrap = document.createElement('div');
    const badge = document.createElement('span');
    badge.className = `badge badge-${l.status.toLowerCase()}`;
    badge.textContent = l.status.charAt(0) + l.status.slice(1).toLowerCase();
    wrap.append(badge);
    if (l.reason && ['REJECTED', 'CANCELLED'].includes(l.status)) {
        const note = document.createElement('div');
        note.className = 'reason';
        note.textContent = l.reason;
        wrap.append(note);
    }
    return wrap;
}

function canCancelLeave(l) {
    if (!['PENDING', 'APPROVED'].includes(l.status)) return false;
    if (isAdmin() || (currentUser.role === 'MANAGER' && l.staff_id !== currentUser.staff_id)) return true;
    return l.staff_id === currentUser.staff_id && (l.status === 'PENDING' || l.start_date > localDateString());
}

async function loadLeave() {
    const from = new Date(); from.setDate(from.getDate() - 30);
    const to = new Date(); to.setDate(to.getDate() + 365);
    try {
        const { leave = [] } = await api(`/leave?${new URLSearchParams({ from: localDateString(from), to: localDateString(to) })}`);
        leaveRows = leave;
        if (leaveRows.length === 0) {
            setEmptyMessage('leaveTableBody', 6, 'No leave in this period.');
        } else {
            el('leaveTableBody').replaceChildren(...leaveRows.map(l => {
                const actions = document.createElement('div');
                actions.className = 'actions';
                if (canCancelLeave(l)) actions.append(actionButton('Cancel', '#ef4444', () => cancelLeave(l)));
                return makeRow([withSub(l.full_name, l.staff_id), withSub(l.leave_type_name, l.note),
                                leaveDates(l), fmtDays(l.days), leaveStatusCell(l), actions]);
            }));
        }
        if (isReviewer()) {
            pendingLeave = leaveRows.filter(l => l.status === 'PENDING' && l.staff_id !== currentUser.staff_id);
            el('leavePendingCount').textContent = pendingLeave.length;
            updatePendingTotal();
            if (pendingLeave.length === 0) {
                setEmptyMessage('leavePendingBody', 6, 'No leave waiting for approval.');
            } else {
                el('leavePendingBody').replaceChildren(...pendingLeave.map(l => {
                    const actions = document.createElement('div');
                    actions.className = 'actions';
                    actions.append(
                        actionButton('Approve', '#22c55e', () => reviewLeave(l, 'APPROVE')),
                        actionButton('Reject', '#ef4444', () => reviewLeave(l, 'REJECT')),
                    );
                    return makeRow([withSub(l.full_name, l.staff_id), l.leave_type_name, leaveDates(l),
                                    fmtDays(l.days), l.note || '', actions]);
                }));
            }
        }
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('leaveTableBody', 6, err.message, true);
    }
}

async function requestLeave() {
    const payload = {
        leave_type: el('leaveType').value,
        start_date: el('leaveStart').value,
        end_date: el('leaveEnd').value || el('leaveStart').value,
        half_day: el('leaveHalf').checked,
        note: el('leaveNote').value.trim(),
    };
    if (isReviewer() && el('leaveStaffId').value.trim()) payload.staff_id = el('leaveStaffId').value.trim();
    if (!payload.start_date) return setStatus('leaveStatus', 'Choose the first day of leave.', 'error');
    setStatus('leaveStatus', 'Sending...', 'loading');
    try {
        const result = await api('/leave', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('leaveStatus', result.message, 'success');
        for (const id of ['leaveStaffId', 'leaveStart', 'leaveEnd', 'leaveNote']) el(id).value = '';
        updateLeaveLength();
        await refreshMe();
        renderBalance();
        loadDashboardData();
    } catch (err) {
        setStatus('leaveStatus', err.message, 'error');
    }
}

async function reviewLeave(l, decision, cancelShifts = false) {
    let reason = '';
    if (decision === 'REJECT') {
        reason = prompt(`Reason for rejecting ${l.full_name}'s ${l.leave_type_name.toLowerCase()} (${leaveDates(l)}) - they will see this:`);
        if (reason === null) return;
    }
    setStatus('pendingStatus', decision === 'APPROVE' ? 'Approving...' : 'Rejecting...', 'loading');
    try {
        const body = { ...leaveRef(l), decision, reason };
        if (cancelShifts) body.cancel_conflicting_shifts = true;
        const result = await api('/leave/review', { method: 'POST', body: JSON.stringify(body) });
        setStatus('pendingStatus', result.message, 'success');
        loadDashboardData();
    } catch (err) {
        // The leave clashes with shifts: ask before cancelling them
        if (err.status === 409 && err.data && err.data.conflicting_shifts) {
            setStatus('pendingStatus', '', '');
            if (confirm(err.message)) return reviewLeave(l, decision, true);
            return;
        }
        setStatus('pendingStatus', err.message, 'error');
    }
}

async function cancelLeave(l) {
    let reason = '';
    if (l.staff_id !== currentUser.staff_id) {
        reason = prompt(`Cancel ${l.full_name}'s ${l.leave_type_name.toLowerCase()} (${leaveDates(l)})? Optional reason (they will see this):`);
        if (reason === null) return;
    } else if (!confirm(`Cancel your ${l.leave_type_name.toLowerCase()} (${leaveDates(l)})?`)) {
        return;
    }
    try {
        const result = await api('/leave/cancel', { method: 'POST', body: JSON.stringify({ ...leaveRef(l), reason }) });
        setStatus('leaveStatus', result.message, 'success');
        await refreshMe();
        renderBalance();
        loadDashboardData();
    } catch (err) {
        setStatus('leaveStatus', err.message, 'error');
    }
}

document.addEventListener('input', e => {
    if (e.target && ['leaveStart', 'leaveEnd'].includes(e.target.id)) updateLeaveLength();
});
document.addEventListener('change', e => {
    if (e.target && ['leaveStart', 'leaveEnd', 'leaveHalf'].includes(e.target.id)) updateLeaveLength();
});

// ------------------------------------------------------------------ weekly rota
let rotaWeekStart = null;   // Monday of the week shown (local date)
let rosterRows = [];        // staff list (admins/managers)
let rotaLeave = [];         // leave overlapping the week shown
let rotaAvailability = {};  // staff_id -> { weekly, dates } for the week shown

function mondayOf(d) {
    return new Date(d.getFullYear(), d.getMonth(), d.getDate() - ((d.getDay() + 6) % 7));
}

function rotaDays() {
    return [...Array(7)].map((_, i) => {
        const d = new Date(rotaWeekStart.getFullYear(), rotaWeekStart.getMonth(), rotaWeekStart.getDate() + i);
        return localDateString(d);
    });
}

function setupRota() {
    rotaWeekStart = rotaWeekStart || mondayOf(new Date());
    el('rotaTitle').textContent = isReviewer() ? 'Weekly Rota' : 'My Week';
    el('rotaCopyBtn').classList.toggle('hidden', !isReviewer());
    el('rotaDraftWrap').classList.toggle('hidden', !isReviewer());
    el('rotaLocationWrap').classList.toggle('hidden', !isReviewer() && currentUser.locations.length < 2);
    el('rotaHint').textContent = isReviewer()
        ? 'Click an empty cell to add a shift, click a shift to change it. Drag a shift to move it to another day or person (hold Ctrl or ⌥ while dropping to copy it).'
        : 'Your shifts and leave this week.';
}

function moveRotaWeek(step) {
    rotaWeekStart = step === 0 ? mondayOf(new Date())
        : new Date(rotaWeekStart.getFullYear(), rotaWeekStart.getMonth(), rotaWeekStart.getDate() + 7 * step);
    closeRotaPanel();
    loadRotaLeave();
}

async function loadRotaLeave() {
    const days = rotaDays();
    try {
        const { leave = [] } = await api(`/leave?${new URLSearchParams({ from: days[0], to: days[6] })}`);
        rotaLeave = leave.filter(l => ['APPROVED', 'PENDING'].includes(l.status));
    } catch (err) {
        rotaLeave = [];
    }
    try {
        if (isReviewer()) {
            rotaAvailability = (await api(`/availability/team?${new URLSearchParams({ from: days[0], to: days[6] })}`)).availability;
        } else {
            rotaAvailability = { [currentUser.staff_id]: await api(`/availability?${new URLSearchParams({ from: days[0], to: days[6] })}`) };
        }
    } catch (err) {
        rotaAvailability = {};
    }
    renderRota();
}

function rotaPeople(locationId, weekShifts) {
    // Staff (not admins without a location) at the chosen location, plus anyone with a shift there this week
    if (!isReviewer()) return [{ staff_id: currentUser.staff_id, full_name: currentUser.full_name, job_title: '' }];
    const withShift = new Set(weekShifts.map(s => s.staff_id));
    const people = rosterRows.filter(v =>
        (v.is_active !== false && (locationId ? v.location_ids.includes(locationId) : v.location_ids.length > 0)) ||
        withShift.has(v.staff_id));
    return people.sort((a, b) => a.full_name.localeCompare(b.full_name));
}

function canDragShift(s) {
    return canReview(s) && !s.clock_in && ['APPROVED', 'PENDING'].includes(s.status);
}

function renderRota() {
    if (!currentUser || !rotaWeekStart) return;
    const days = rotaDays();
    const locationId = el('rotaLocation').value;
    const today = localDateString();
    const first = new Date(`${days[0]}T12:00:00Z`), last = new Date(`${days[6]}T12:00:00Z`);
    el('rotaWeekLabel').textContent = `${first.toLocaleDateString(undefined, { day: 'numeric', month: 'short', timeZone: 'UTC' })} – ` +
        last.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });

    const weekShifts = allShifts.filter(s => days.includes(s.date) && ['APPROVED', 'PENDING'].includes(s.status) &&
        (!locationId || s.location_id === locationId) && (isReviewer() || s.staff_id === currentUser.staff_id));
    const people = rotaPeople(locationId, weekShifts);
    const grid = el('rotaGrid');
    const cells = [];
    const div = (cls, text) => { const d = document.createElement('div'); d.className = cls; if (text !== undefined) d.textContent = text; return d; };

    cells.push(div('rota-head', 'Staff'));
    for (const day of days) {
        const d = new Date(`${day}T12:00:00Z`);
        cells.push(div(`rota-head${day === today ? ' today' : ''}`, d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' })));
    }

    const dayTotals = days.map(() => 0);
    // Open shifts (managers/admins): a row of unfilled shifts
    const openThisWeek = isReviewer() ? openRows.filter(o => o.status === 'OPEN' && days.includes(o.date) && (!locationId || o.location_id === locationId)) : [];
    if (openThisWeek.length) {
        const name = div('rota-name open-row');
        name.append(withSub('Open shifts', `${openThisWeek.reduce((t, o) => t + o.slots - o.filled, 0)} place(s) to fill`));
        cells.push(name);
        for (const day of days) {
            const c = div(`rota-cell${day === today ? ' today' : ''}`);
            for (const o of openThisWeek.filter(o => o.date === day)) {
                const chip = div('chip chip-open');
                chip.append(`${o.start_time}–${o.end_time}`);
                chip.append(Object.assign(document.createElement('small'), { textContent: `${o.filled}/${o.slots} filled${!locationId ? ` · ${o.location_name}` : ''}` }));
                chip.title = 'Open shift - see the Open Shifts card';
                chip.addEventListener('click', () => el('openCard').scrollIntoView({ behavior: 'smooth' }));
                c.append(chip);
            }
            cells.push(c);
        }
    }
    if (people.length === 0) {
        const empty = div('rota-name', isAdmin() ? 'No staff at this location yet.' : 'No staff to show.');
        empty.style.gridColumn = '1 / -1';
        cells.push(empty);
    }
    for (const person of people) {
        const mine = weekShifts.filter(s => s.staff_id === person.staff_id);
        const hours = mine.reduce((t, s) => t + Number(s.hours), 0);
        const name = div('rota-name');
        name.append(withSub(person.full_name, `${person.staff_id} · ${Math.round(hours * 10) / 10}h`));
        cells.push(name);

        days.forEach((day, i) => {
            const cell = div(`rota-cell${day === today ? ' today' : ''}`);
            cell.dataset.staffId = person.staff_id;
            cell.dataset.date = day;
            const avail = availabilityOn(person.staff_id, day);
            if (avail.status !== 'AVAILABLE') {
                const label = div(`avail-label${avail.status === 'PARTIAL' ? ' partial' : ''}`,
                    avail.status === 'PARTIAL' ? `Avail. ${avail.from}–${avail.to}` : 'Unavailable');
                if (avail.note) label.title = avail.note;
                if (avail.status === 'UNAVAILABLE') cell.classList.add('unavailable');
                cell.append(label);
            }
            for (const l of rotaLeave.filter(l => l.staff_id === person.staff_id && l.start_date <= day && day <= l.end_date)) {
                const chip = div(`chip chip-leave${l.status === 'PENDING' ? ' pending' : ''}`);
                chip.append(l.leave_type_name + (l.half_day ? ' (½)' : ''));
                if (l.status === 'PENDING') chip.append(Object.assign(document.createElement('small'), { textContent: 'requested' }));
                cell.append(chip);
            }
            for (const s of mine.filter(s => s.date === day).sort((a, b) => a.start_at.localeCompare(b.start_at))) {
                dayTotals[i] += Number(s.hours);
                const chip = div(`chip chip-${s.status.toLowerCase()}${s.draft ? ' chip-draft' : ''}`);
                chip.dataset.shiftId = s.shift_id;
                chip.append(shiftTimes(s).replace(' (overnight)', ' ↷'));
                const sub = [!locationId && s.location_name, s.draft && 'draft', s.status === 'PENDING' && 'pending',
                             s.timesheet_status === 'IN_PROGRESS' && 'clocked in',
                             ['SUBMITTED', 'APPROVED'].includes(s.timesheet_status) && 'worked'].filter(Boolean).join(' · ');
                if (sub) chip.append(Object.assign(document.createElement('small'), { textContent: sub }));
                chip.title = `${s.full_name}: ${shiftTimes(s)}${s.location_name ? ` at ${s.location_name}` : ''} (${s.status.toLowerCase()})`;
                if (canDragShift(s)) {
                    chip.draggable = true;
                    chip.addEventListener('dragstart', e => {
                        e.dataTransfer.setData('text/plain', s.shift_id);
                        e.dataTransfer.effectAllowed = 'copyMove';
                    });
                }
                chip.addEventListener('click', e => { e.stopPropagation(); openRotaShift(s); });
                cell.append(chip);
            }
            if (isReviewer()) {
                cell.classList.add('can-add');
                cell.addEventListener('click', () => openRotaAdd(person, day));
                cell.addEventListener('dragover', e => { e.preventDefault(); cell.classList.add('drop-target'); });
                cell.addEventListener('dragleave', () => cell.classList.remove('drop-target'));
                cell.addEventListener('drop', e => {
                    e.preventDefault();
                    cell.classList.remove('drop-target');
                    const s = allShifts.find(x => x.shift_id === e.dataTransfer.getData('text/plain'));
                    if (s) dropShift(s, person, day, e.ctrlKey || e.altKey || e.metaKey);
                });
            }
            cells.push(cell);
        });
    }

    // Publish button: how many drafts this week (at this location)
    const drafts = weekShifts.filter(s => s.draft && canReview(s)).length;
    el('rotaPublishBtn').classList.toggle('hidden', !isReviewer() || drafts === 0);
    el('rotaPublishBtn').textContent = `Publish week (${drafts} draft${drafts === 1 ? '' : 's'})`;

    cells.push(div('rota-foot', 'Total hours'));
    for (const t of dayTotals) cells.push(div('rota-foot', t ? `${Math.round(t * 10) / 10}h` : ''));
    grid.replaceChildren(...cells);
}

async function rotaCall(path, body, okMessage) {
    setStatus('rotaStatus', 'Saving...', 'loading');
    try {
        const result = await api(path, { method: 'POST', body: JSON.stringify(body) });
        setStatus('rotaStatus', okMessage || result.message, 'success');
        closeRotaPanel();
        loadDashboardData();
        return true;
    } catch (err) {
        // Outside the person's availability: ask, then send again if confirmed
        if (err.status === 409 && err.data && err.data.unavailable && !body.ignore_availability) {
            setStatus('rotaStatus', '', '');
            if (confirm(err.message)) return rotaCall(path, { ...body, ignore_availability: true }, okMessage);
            return false;
        }
        setStatus('rotaStatus', err.message, 'error');
        return false;
    }
}

function dropShift(s, person, day, copy) {
    if (!copy && s.staff_id === person.staff_id && s.date === day) return;
    if (copy) {
        return rotaCall('/shifts/log', { staff_id: person.staff_id, date: day, start_time: s.start_time, end_time: s.end_time, location_id: s.location_id, draft: draftMode() },
            `Copied ${shiftTimes(s)} to ${person.full_name} on ${day}.`);
    }
    const body = { ...shiftRef(s), new_date: day };
    if (person.staff_id !== s.staff_id) body.new_staff_id = person.staff_id;
    return rotaCall('/shifts/update', body,
        person.staff_id !== s.staff_id ? `Moved ${shiftTimes(s)} to ${person.full_name} on ${day}.` : `Moved ${shiftTimes(s)} to ${day}.`);
}

function closeRotaPanel() {
    el('rotaPanel').classList.add('hidden');
    el('rotaPanel').replaceChildren();
    document.querySelectorAll('.chip.selected').forEach(c => c.classList.remove('selected'));
}

function panelHeading(text) {
    const h = document.createElement('h3');
    h.textContent = text;
    return h;
}

function timeInputs(start, end) {
    const row = document.createElement('div');
    row.className = 'filter-row';
    const mk = (label, id, value) => {
        const l = document.createElement('label');
        const i = document.createElement('input');
        i.type = 'time'; i.id = id; i.value = value;
        l.append(label, i);
        return l;
    };
    row.append(mk('Start', 'rotaStart', start), mk('End', 'rotaEnd', end));
    return row;
}

function openRotaAdd(person, day) {
    closeRotaPanel();
    const panel = el('rotaPanel');
    const dayText = new Date(`${day}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC' });
    panel.append(panelHeading(`${draftMode() ? 'Add draft shift' : 'Add shift'}: ${person.full_name}, ${dayText}`));
    const row = timeInputs('09:00', '17:00');
    // Location: the rota's location, or (on "All locations") one of the person's
    const chosen = el('rotaLocation').value;
    const options = chosen ? currentUser.locations.filter(l => l.location_id === chosen)
        : currentUser.locations.filter(l => (person.location_ids || []).includes(l.location_id));
    const locLabel = document.createElement('label');
    const locSel = document.createElement('select');
    locSel.id = 'rotaAddLocation';
    locSel.append(...options.map(l => new Option(l.name, l.location_id)));
    locLabel.append('Location', locSel);
    row.append(locLabel);
    panel.append(row);

    // Repeat weekly (not for a manager's own shifts - those are requests)
    const canRepeat = isAdmin() || person.staff_id !== currentUser.staff_id;
    const repeatWrap = document.createElement('div');
    repeatWrap.className = 'rota-panel-repeat';
    if (canRepeat) {
        const toggle = document.createElement('label');
        toggle.className = 'checkbox';
        const box = Object.assign(document.createElement('input'), { type: 'checkbox', id: 'rotaRepeat' });
        toggle.append(box, ' Repeat weekly');
        const opts = document.createElement('div');
        opts.className = 'repeat-opts hidden';
        const clicked = (new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7;   // 0 = Monday
        ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].forEach((name, i) => {
            const l = document.createElement('label');
            l.className = 'checkbox';
            const c = Object.assign(document.createElement('input'), { type: 'checkbox', value: String(i), checked: i === clicked });
            c.className = 'rota-weekday';
            l.append(c, ` ${name}`);
            opts.append(l);
        });
        const weeks = document.createElement('label');
        weeks.className = 'checkbox';
        weeks.append('for', Object.assign(document.createElement('input'), { type: 'number', id: 'rotaWeeks', min: 1, max: 12, value: 4 }), 'weeks');
        opts.append(weeks);
        box.addEventListener('change', () => opts.classList.toggle('hidden', !box.checked));
        repeatWrap.append(toggle, opts);
        panel.append(repeatWrap);
    }

    const actions = document.createElement('div');
    actions.className = 'rota-panel-actions';
    actions.append(
        actionButton('Add shift', '#22c55e', () => {
            const base = { staff_id: person.staff_id, start_time: el('rotaStart').value, end_time: el('rotaEnd').value,
                           location_id: locSel.value || undefined, draft: draftMode() };
            if (canRepeat && el('rotaRepeat').checked) {
                const weekdays = [...document.querySelectorAll('.rota-weekday:checked')].map(c => Number(c.value));
                if (!weekdays.length) return setStatus('rotaStatus', 'Tick at least one weekday to repeat on.', 'error');
                return rotaCall('/shifts/repeat', { ...base, start_date: day, weekdays, weeks: Number(el('rotaWeeks').value) });
            }
            return rotaCall('/shifts/log', { ...base, date: day });
        }),
        actionButton('Close', '#555', closeRotaPanel),
    );
    panel.append(actions);
    panel.classList.remove('hidden');
    el('rotaStart').focus();
}

function openRotaShift(s) {
    closeRotaPanel();
    document.querySelector(`.chip[data-shift-id="${s.shift_id}"]`)?.classList.add('selected');
    const panel = el('rotaPanel');
    const dayText = new Date(`${s.date}T12:00:00Z`).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC' });
    panel.append(panelHeading(`${s.full_name}, ${dayText}${s.location_name ? ` · ${s.location_name}` : ''}`));
    const info = document.createElement('p');
    info.className = 'hint';
    info.textContent = `${shiftTimes(s)} (${s.hours}h) · ${s.status.toLowerCase()}` +
        (s.clock_in ? ` · clocked in ${timeOf(s.clock_in, s.timezone)}${s.clock_out ? `, out ${timeOf(s.clock_out, s.timezone)}` : ''}` : '');
    panel.append(info);
    const actions = document.createElement('div');
    actions.className = 'rota-panel-actions';
    if (canDragShift(s)) {
        panel.append(timeInputs(s.start_time, s.end_time));
        actions.append(actionButton('Save times', '#3b82f6', () => rotaCall('/shifts/update',
            { ...shiftRef(s), start_time: el('rotaStart').value, end_time: el('rotaEnd').value })));
        if (s.status === 'PENDING') {
            actions.append(
                actionButton('Approve', '#22c55e', () => rotaCall('/shifts/review', { ...shiftRef(s), decision: 'APPROVE' })),
                actionButton('Reject', '#ef4444', () => {
                    const reason = prompt(`Reason for rejecting ${s.full_name}'s shift (they will see this):`);
                    if (reason !== null) rotaCall('/shifts/review', { ...shiftRef(s), decision: 'REJECT', reason });
                }),
            );
        }
        actions.append(actionButton('Cancel shift', '#ef4444', () => {
            const reason = prompt(`Cancel ${s.full_name}'s shift on ${s.date}, ${shiftTimes(s)}? Optional reason (they will see this):`);
            if (reason !== null) rotaCall('/shifts/cancel', { ...shiftRef(s), reason });
        }));
    } else if (canSwap(s)) {
        actions.append(actionButton('Swap / give away', '#8b5cf6', () => { closeRotaPanel(); openSwapPanel(s); }));
    } else if (s.clock_in && canReview(s)) {
        info.textContent += ' · already started: use Correct on the timesheet to change times';
    }
    actions.append(actionButton('Close', '#555', closeRotaPanel));
    panel.append(actions);
    panel.classList.remove('hidden');
}

async function copyPreviousWeek() {
    const days = rotaDays();
    const prev = new Date(rotaWeekStart.getFullYear(), rotaWeekStart.getMonth(), rotaWeekStart.getDate() - 7);
    const locSel = el('rotaLocation');
    const where = locSel.value ? ` at ${locSel.options[locSel.selectedIndex].text}` : '';
    if (!confirm(`Copy the approved shifts from the week of ${localDateString(prev)}${where} into this week (${days[0]} to ${days[6]})${draftMode() ? ' as drafts' : ''}? ` +
                 'Shifts that clash with leave or other shifts are skipped.')) return;
    await rotaCall('/shifts/copy-week', { from_week: localDateString(prev), to_week: days[0], location_id: locSel.value || undefined, draft: draftMode() });
}

function draftMode() {
    return isReviewer() && el('rotaDraftMode').checked;
}

async function publishRotaWeek() {
    const days = rotaDays();
    const locSel = el('rotaLocation');
    const where = locSel.value ? ` at ${locSel.options[locSel.selectedIndex].text}` : '';
    if (!confirm(`Publish the draft shifts for ${days[0]} to ${days[6]}${where}? Staff will see them and each person gets one email with their shifts.`)) return;
    await rotaCall('/shifts/publish', { week: days[0], location_id: locSel.value || undefined });
}

// ------------------------------------------------------------------ availability
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

function availabilityOn(staffId, day) {
    const a = rotaAvailability[staffId];
    if (!a) return { status: 'AVAILABLE' };
    const one = (a.dates || []).find(d => d.date === day);
    if (one) return one;
    return a.weekly[String((new Date(`${day}T12:00:00Z`).getUTCDay() + 6) % 7)] || { status: 'AVAILABLE' };
}

function availText(a) {
    return a.status === 'UNAVAILABLE' ? 'Unavailable' : a.status === 'PARTIAL' ? `Available ${a.from}–${a.to}` : 'Available';
}

function statusSelect(id, value) {
    const sel = document.createElement('select');
    sel.id = id;
    for (const [v, t] of [['AVAILABLE', 'Available'], ['UNAVAILABLE', 'Unavailable'], ['PARTIAL', 'Available between']]) sel.append(new Option(t, v));
    sel.value = value;
    return sel;
}

async function loadAvailability() {
    try {
        const a = await api('/availability');
        const wrap = el('availWeekly');
        wrap.replaceChildren();
        WEEKDAYS.forEach((name, i) => {
            const entry = a.weekly[String(i)] || { status: 'AVAILABLE' };
            const day = Object.assign(document.createElement('div'), { className: 'day', textContent: name });
            const sel = statusSelect(`availDay${i}`, entry.status);
            const times = document.createElement('span');
            times.className = `avail-times${entry.status === 'PARTIAL' ? '' : ' hidden'}`;
            times.append(Object.assign(document.createElement('input'), { type: 'time', id: `availFrom${i}`, value: entry.from || '09:00' }), '–',
                         Object.assign(document.createElement('input'), { type: 'time', id: `availTo${i}`, value: entry.to || '17:00' }));
            sel.addEventListener('change', () => times.classList.toggle('hidden', sel.value !== 'PARTIAL'));
            const note = Object.assign(document.createElement('input'), { type: 'text', id: `availNote${i}`, value: entry.note || '', placeholder: 'Note (optional)' });
            wrap.append(day, sel, times, note);
        });
        if (!a.dates.length) return setEmptyMessage('availDatesBody', 4, 'No specific dates.');
        el('availDatesBody').replaceChildren(...a.dates.map(d => {
            const actions = document.createElement('div');
            actions.className = 'actions';
            actions.append(actionButton('Remove', '#ef4444', () => removeDateAvailability(d.date)));
            return makeRow([fmtDate(d.date), availText(d), d.note || '', actions]);
        }));
    } catch (err) {
        if (err.message !== 'Not signed in') setStatus('availStatus', err.message, 'error');
    }
}

async function saveWeeklyAvailability() {
    const days = {};
    WEEKDAYS.forEach((_, i) => {
        const status = el(`availDay${i}`).value;
        days[String(i)] = { status, note: el(`availNote${i}`).value.trim() };
        if (status === 'PARTIAL') Object.assign(days[String(i)], { from: el(`availFrom${i}`).value, to: el(`availTo${i}`).value });
    });
    setStatus('availStatus', 'Saving...', 'loading');
    try {
        const result = await api('/availability/weekly', { method: 'POST', body: JSON.stringify({ days }) });
        setStatus('availStatus', result.message, 'success');
        loadAvailability();
        loadRotaLeave();
    } catch (err) {
        setStatus('availStatus', err.message, 'error');
    }
}

async function addDateAvailability() {
    const body = { date: el('availDate').value, status: el('availDateStatus').value, note: el('availDateNote').value.trim() };
    if (!body.date) return setStatus('availStatus', 'Choose a date.', 'error');
    if (body.status === 'PARTIAL') Object.assign(body, { from: el('availDateFrom').value, to: el('availDateTo').value });
    try {
        const result = await api('/availability/date', { method: 'POST', body: JSON.stringify(body) });
        setStatus('availStatus', result.message, 'success');
        el('availDate').value = ''; el('availDateNote').value = '';
        loadAvailability();
        loadRotaLeave();
    } catch (err) {
        setStatus('availStatus', err.message, 'error');
    }
}

async function removeDateAvailability(day) {
    try {
        const result = await api('/availability/date/delete', { method: 'POST', body: JSON.stringify({ date: day }) });
        setStatus('availStatus', result.message, 'success');
        loadAvailability();
        loadRotaLeave();
    } catch (err) {
        setStatus('availStatus', err.message, 'error');
    }
}

document.addEventListener('change', e => {
    if (e.target && e.target.id === 'availDateStatus') el('availDateTimes').classList.toggle('hidden', e.target.value !== 'PARTIAL');
});

// ------------------------------------------------------------------ open shifts
let openRows = [];
let pendingClaims = [];

function openWhen(o) {
    return withSub(fmtDate(o.date), `${o.start_time}–${o.end_time} (${o.hours}h)`);
}

async function loadOpenShifts() {
    try {
        const { open_shifts = [] } = await api('/open-shifts');
        openRows = open_shifts;
        renderOpenShifts();
        renderRota();
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('openBody', 6, err.message, true);
    }
}

function renderOpenShifts() {
    if (!openRows.length) {
        setEmptyMessage('openBody', 6, isReviewer() ? 'No open shifts posted.' : 'No open shifts at your locations right now.');
    } else {
        el('openBody').replaceChildren(...openRows.map(o => {
            const actions = document.createElement('div');
            actions.className = 'actions';
            const status = document.createElement('div');
            const badge = document.createElement('span');
            const shown = o.my_claim || o.status;
            badge.className = `badge badge-${{ OPEN: 'pending', FILLED: 'approved', CANCELLED: 'cancelled', PENDING: 'pending', APPROVED: 'approved', REJECTED: 'rejected', WITHDRAWN: 'cancelled' }[shown] || 'pending'}`;
            badge.textContent = o.my_claim ? { PENDING: 'Claim pending', APPROVED: "It's yours", REJECTED: 'Not this time', WITHDRAWN: 'Withdrawn' }[o.my_claim] : shown.charAt(0) + shown.slice(1).toLowerCase();
            status.append(badge);
            if (o.note) status.append(Object.assign(document.createElement('div'), { className: 'reason', textContent: o.note }));
            if (isReviewer()) {
                const claims = (o.claims || []).filter(c => c.status !== 'WITHDRAWN');
                if (claims.length) status.append(Object.assign(document.createElement('div'), {
                    className: 'claim-list', textContent: claims.map(c => `${c.full_name}: ${c.status.toLowerCase()}`).join(', ') }));
                if (o.status === 'OPEN') actions.append(actionButton('Cancel', '#ef4444', () => cancelOpen(o)));
            } else if (o.status === 'OPEN' && !['PENDING', 'APPROVED'].includes(o.my_claim)) {
                actions.append(actionButton('Claim', '#22c55e', () => claimOpen(o)));
            } else if (o.my_claim === 'PENDING') {
                actions.append(actionButton('Withdraw', '#555', () => withdrawOpen(o)));
            }
            return makeRow([openWhen(o), o.location_name, `${o.filled}/${o.slots} filled`,
                            o.auto_approve ? 'First come, first served' : 'Manager chooses', status, actions]);
        }));
    }
    if (isReviewer()) {
        pendingClaims = openRows.filter(o => o.status === 'OPEN').flatMap(o => (o.claims || []).filter(c => c.status === 'PENDING').map(c => ({ o, c })));
        el('claimPendingCount').textContent = pendingClaims.length;
        updatePendingTotal();
        if (!pendingClaims.length) return setEmptyMessage('claimPendingBody', 5, 'No claims waiting.');
        el('claimPendingBody').replaceChildren(...pendingClaims.map(({ o, c }) => {
            const actions = document.createElement('div');
            actions.className = 'actions';
            actions.append(
                actionButton('Approve', '#22c55e', () => decideClaim(o, c, 'APPROVE')),
                actionButton('Reject', '#ef4444', () => decideClaim(o, c, 'REJECT')),
            );
            return makeRow([withSub(c.full_name, c.staff_id), openWhen(o), o.location_name, `${o.filled}/${o.slots} filled`, actions]);
        }));
    }
}

async function openCall(path, body, statusId = 'openStatus') {
    setStatus(statusId, 'Saving...', 'loading');
    try {
        const result = await api(path, { method: 'POST', body: JSON.stringify(body) });
        setStatus(statusId, result.message, 'success');
        loadDashboardData();
        return true;
    } catch (err) {
        setStatus(statusId, err.message, 'error');
        return false;
    }
}

function openRef(o) { return { date: o.date, open_id: o.open_id }; }

async function postOpenShift() {
    const body = {
        location_id: el('openLocation').value, date: el('openDate').value,
        start_time: el('openStart').value, end_time: el('openEnd').value,
        slots: Number(el('openSlots').value || 1), auto_approve: el('openAuto').checked, note: el('openNote').value.trim(),
    };
    if (!body.date) return setStatus('openStatus', 'Choose a date.', 'error');
    if (await openCall('/open-shifts', body)) { el('openDate').value = ''; el('openNote').value = ''; }
}

function claimOpen(o) { return openCall('/open-shifts/claim', openRef(o)); }
function withdrawOpen(o) { return openCall('/open-shifts/withdraw', openRef(o)); }

function decideClaim(o, c, decision) {
    let reason = '';
    if (decision === 'REJECT') {
        reason = prompt(`Reason for turning down ${c.full_name} (they will see this):`);
        if (reason === null) return;
    }
    return openCall('/open-shifts/decide', { ...openRef(o), staff_id: c.staff_id, decision, reason }, 'pendingStatus');
}

function cancelOpen(o) {
    if (!confirm(`Cancel the open shift on ${o.date}, ${o.start_time}–${o.end_time}? Anyone waiting on a claim is told.`)) return;
    return openCall('/open-shifts/cancel', openRef(o));
}

// ------------------------------------------------------------------ shift swaps
let swapRows = [];
let pendingSwaps = [];
let swapShift = null;        // my shift being offered
let swapColleagues = [];

function canSwap(s) {
    return s.staff_id === currentUser.staff_id && s.status === 'APPROVED' && !s.draft && !s.clock_in &&
        Date.parse(s.start_at) > Date.now() &&
        !swapRows.some(w => ['PENDING_COLLEAGUE', 'PENDING_MANAGER'].includes(w.status) &&
                            [w.from_shift.shift_id, w.to_shift && w.to_shift.shift_id].includes(s.shift_id));
}

function refText(r) {
    return `${fmtDate(r.date, false)} ${r.start_time}–${r.end_time}${r.location_name ? ` at ${r.location_name}` : ''}`;
}

function swapSummary(w) {
    return w.kind === 'GIVE'
        ? withSub(`${w.from_name} → ${w.to_name}`, 'give away')
        : withSub(`${w.from_name} ⇄ ${w.to_name}`, 'swap');
}

function swapShifts(w) {
    const wrap = document.createElement('div');
    wrap.append(`${w.from_name}'s ${refText(w.from_shift)}`);
    if (w.to_shift) wrap.append(Object.assign(document.createElement('div'), { className: 'cell-sub', textContent: `for ${w.to_name}'s ${refText(w.to_shift)}` }));
    if (w.note) wrap.append(Object.assign(document.createElement('div'), { className: 'reason', textContent: w.note }));
    return wrap;
}

function swapStatusBadge(w) {
    const labels = { PENDING_COLLEAGUE: `Waiting for ${w.to_name}`, PENDING_MANAGER: 'Waiting for a manager', APPROVED: 'Approved',
                     DECLINED: 'Declined', REJECTED: 'Not approved', CANCELLED: 'Cancelled' };
    const cls = { PENDING_COLLEAGUE: 'pending', PENDING_MANAGER: 'pending', APPROVED: 'approved', DECLINED: 'rejected', REJECTED: 'rejected', CANCELLED: 'cancelled' };
    const wrap = document.createElement('div');
    wrap.append(Object.assign(document.createElement('span'), { className: `badge badge-${cls[w.status]}`, textContent: labels[w.status] }));
    if (w.reason && w.reason !== 'Declined' && ['DECLINED', 'REJECTED'].includes(w.status)) wrap.append(Object.assign(document.createElement('div'), { className: 'reason', textContent: w.reason }));
    return wrap;
}

async function loadSwaps() {
    try {
        swapRows = (await api('/swaps')).swaps || [];
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('swapBody', 4, err.message, true);
        return;
    }
    const mine = swapRows.filter(w => [w.from_staff_id, w.to_staff_id].includes(currentUser.staff_id));
    if (!mine.length) setEmptyMessage('swapBody', 4, 'No swap requests.');
    else el('swapBody').replaceChildren(...mine.map(w => {
        const actions = document.createElement('div');
        actions.className = 'actions';
        if (w.status === 'PENDING_COLLEAGUE' && w.to_staff_id === currentUser.staff_id) {
            actions.append(actionButton('Accept', '#22c55e', () => swapCall('/swaps/respond', { swap_id: w.swap_id, decision: 'ACCEPT' })),
                           actionButton('Decline', '#ef4444', () => swapCall('/swaps/respond', { swap_id: w.swap_id, decision: 'DECLINE' })));
        }
        if (['PENDING_COLLEAGUE', 'PENDING_MANAGER'].includes(w.status) && w.from_staff_id === currentUser.staff_id) {
            actions.append(actionButton('Cancel', '#555', () => swapCall('/swaps/cancel', { swap_id: w.swap_id })));
        }
        return makeRow([swapSummary(w), swapShifts(w), swapStatusBadge(w), actions]);
    }));
    if (isReviewer()) {
        pendingSwaps = swapRows.filter(w => w.can_approve);
        el('swapPendingCount').textContent = pendingSwaps.length;
        updatePendingTotal();
        if (!pendingSwaps.length) setEmptyMessage('swapPendingBody', 3, 'No swaps waiting.');
        else el('swapPendingBody').replaceChildren(...pendingSwaps.map(w => {
            const actions = document.createElement('div');
            actions.className = 'actions';
            actions.append(actionButton('Approve', '#22c55e', () => swapCall('/swaps/decide', { swap_id: w.swap_id, decision: 'APPROVE' }, 'pendingStatus')),
                           actionButton('Reject', '#ef4444', () => {
                               const reason = prompt(`Reason for not approving this swap (${w.from_name} and ${w.to_name} will see it):`);
                               if (reason !== null) swapCall('/swaps/decide', { swap_id: w.swap_id, decision: 'REJECT', reason }, 'pendingStatus');
                           }));
            return makeRow([swapSummary(w), swapShifts(w), actions]);
        }));
    }
    renderShifts();
}

async function swapCall(path, body, statusId = 'swapStatus') {
    setStatus(statusId, 'Saving...', 'loading');
    try {
        const result = await api(path, { method: 'POST', body: JSON.stringify(body) });
        setStatus(statusId, result.message, 'success');
        loadDashboardData();
        return true;
    } catch (err) {
        setStatus(statusId, err.message, 'error');
        return false;
    }
}

async function openSwapPanel(s) {
    swapShift = s;
    el('swapTitle').textContent = `Swap or give away: ${fmtDate(s.date)}, ${shiftTimes(s)}${s.location_name ? ` at ${s.location_name}` : ''}`;
    el('swapPanel').classList.remove('hidden');
    el('swapCard').scrollIntoView({ behavior: 'smooth' });
    setStatus('swapStatus', 'Finding colleagues...', 'loading');
    try {
        swapColleagues = (await api(`/swaps/colleagues?${new URLSearchParams({ date: s.date, shift_id: s.shift_id })}`)).colleagues;
        setStatus('swapStatus', swapColleagues.length ? '' : 'Nobody else works at this location.', swapColleagues.length ? '' : 'error');
    } catch (err) {
        swapColleagues = [];
        setStatus('swapStatus', err.message, 'error');
    }
    el('swapColleague').replaceChildren(...swapColleagues.map(c => new Option(c.full_name, c.staff_id)));
    renderSwapPanel();
}

function renderSwapPanel() {
    const swap = el('swapKind').value === 'SWAP';
    el('swapTheirWrap').classList.toggle('hidden', !swap);
    const c = swapColleagues.find(x => x.staff_id === el('swapColleague').value);
    const shifts = c ? c.shifts : [];
    el('swapTheirShift').replaceChildren(...(shifts.length ? shifts.map(r => new Option(refText(r), `${r.date}|${r.shift_id}`))
                                                            : [new Option('(no upcoming shifts you could take)', '')]));
}

function closeSwapPanel() {
    swapShift = null;
    el('swapPanel').classList.add('hidden');
}

async function sendSwap() {
    const body = { kind: el('swapKind').value, date: swapShift.date, shift_id: swapShift.shift_id,
                   to_staff_id: el('swapColleague').value, note: el('swapNote').value.trim() };
    if (!body.to_staff_id) return setStatus('swapStatus', 'Choose a colleague.', 'error');
    if (body.kind === 'SWAP') {
        const [d, id] = el('swapTheirShift').value.split('|');
        if (!id) return setStatus('swapStatus', 'Choose which of their shifts you would take.', 'error');
        Object.assign(body, { their_date: d, their_shift_id: id });
    }
    if (await swapCall('/swaps', body)) { el('swapNote').value = ''; closeSwapPanel(); }
}
