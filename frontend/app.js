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
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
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

    fillLocationControls();
    loadDashboardData();
}

// Location pickers: the shift form, the staff form checkboxes, and the shifts filter
function fillLocationControls() {
    const locs = currentUser.locations;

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

    const filter = el('shiftsLocationFilter');
    const chosen = filter.value;
    filter.replaceChildren(new Option('All locations', ''), ...locs.map(l => new Option(l.name, l.location_id)));
    filter.value = [...filter.options].some(o => o.value === chosen) ? chosen : '';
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
        const result = await api('/locations', { method: 'POST', body: JSON.stringify({ name }) });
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
        if (locations.length === 0) return setEmptyMessage('locationsTableBody', 3, 'No locations yet.');
        el('locationsTableBody').replaceChildren(...locations.map(loc => {
            const badge = document.createElement('span');
            badge.className = `badge ${loc.is_active ? 'badge-approved' : 'badge-cancelled'}`;
            badge.textContent = loc.is_active ? 'Active' : 'Inactive';
            const actions = document.createElement('div');
            actions.className = 'actions';
            actions.append(
                actionButton('Rename', '#555', () => renameLocation(loc)),
                actionButton(loc.is_active ? 'Deactivate' : 'Activate', loc.is_active ? '#ef4444' : '#22c55e', () => toggleLocation(loc)),
            );
            return makeRow([loc.name, badge, actions]);
        }));
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('locationsTableBody', 3, err.message, true);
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
    el('shiftType').value = s.shift_type;
    el('shiftHours').value = s.hours;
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
    el('shiftHours').value = '';
    el('saveShiftBtn').textContent = 'Log shift';
    el('cancelEditBtn').classList.add('hidden');
}

async function saveShift() {
    const date = el('shiftDate').value;
    const hours = Number(el('shiftHours').value);
    const shiftType = el('shiftType').value;
    const locationId = el('shiftLocation').value;
    const staffId = el('shiftStaffId').value.trim();

    if (!date || !hours) {
        setStatus('shiftStatus', 'Please enter a date and hours.', 'error');
        return;
    }

    setStatus('shiftStatus', editingShift ? 'Saving changes...' : 'Logging shift...', 'loading');
    try {
        let result;
        if (editingShift) {
            const payload = { ...shiftRef(editingShift), new_date: date, shift_type: shiftType, hours };
            if (locationId) payload.location_id = locationId;
            result = await api('/shifts/update', { method: 'POST', body: JSON.stringify(payload) });
            cancelEdit();
        } else {
            const payload = { date, shift_type: shiftType, hours };
            if (locationId) payload.location_id = locationId;
            if (isReviewer() && staffId) payload.staff_id = staffId;
            result = await api('/shifts/log', { method: 'POST', body: JSON.stringify(payload) });
            el('shiftStaffId').value = '';
            el('shiftHours').value = '';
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
        reason = prompt(`Reason for rejecting ${s.full_name}'s ${friendlyShiftType(s.shift_type).toLowerCase()} shift on ${s.date} (they will see this):`);
        if (reason === null) return; // pressed Cancel
    }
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
    } else if (!confirm(`Cancel your ${friendlyShiftType(s.shift_type).toLowerCase()} shift on ${s.date}?`)) {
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
    const canChange = canReview(s)
        ? ['PENDING', 'APPROVED'].includes(s.status)
        : s.staff_id === currentUser.staff_id && s.status === 'PENDING';
    if (canChange) {
        actions.append(
            actionButton('Edit', '#555', () => startEdit(s)),
            actionButton('Cancel', '#ef4444', () => cancelShift(s)),
        );
    }
    return actions;
}

function renderShifts() {
    const filter = el('shiftsLocationFilter').value;
    const shifts = filter ? allShifts.filter(s => s.location_id === filter) : allShifts;
    if (shifts.length === 0) return setEmptyMessage('shiftsTableBody', 8, 'No shifts found.');
    el('shiftsTableBody').replaceChildren(...shifts.map(s =>
        makeRow([s.staff_id, s.full_name, s.date, s.location_name || '-', friendlyShiftType(s.shift_type), s.hours,
                 statusCell(s), shiftActions(s)])
    ));
}

function renderPending() {
    const pending = allShifts.filter(s => s.status === 'PENDING' && canReview(s));
    el('pendingCount').textContent = pending.length;
    if (pending.length === 0) return setEmptyMessage('pendingTableBody', 7, 'Nothing waiting for approval.');
    el('pendingTableBody').replaceChildren(...pending.map(s => {
        const actions = document.createElement('div');
        actions.className = 'actions';
        actions.append(
            actionButton('Approve', '#22c55e', () => reviewShift(s, 'APPROVE')),
            actionButton('Reject', '#ef4444', () => reviewShift(s, 'REJECT')),
        );
        return makeRow([s.staff_id, s.full_name, s.date, s.location_name || '-', friendlyShiftType(s.shift_type), s.hours, actions]);
    }));
}

async function loadRoster() {
    try {
        const { volunteers = [] } = await api('/volunteers');
        if (volunteers.length === 0) return setEmptyMessage('staffTableBody', 7, 'No staff registered.');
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
                            v.location_names.join(', ') || '-', actions]);
        }));
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('staffTableBody', 7, err.message, true);
    }
}

async function loadDashboardData() {
    if (isAdmin()) loadLocations();
    if (isReviewer()) loadRoster();

    try {
        const { shifts = [] } = await api('/shifts');
        allShifts = shifts;
        if (isReviewer()) renderPending();
        renderShifts();
    } catch (err) {
        if (err.message !== 'Not signed in') {
            setEmptyMessage('shiftsTableBody', 8, 'Error loading shifts.', true);
            if (isReviewer()) setEmptyMessage('pendingTableBody', 7, 'Error loading shifts.', true);
        }
    }
}