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
let currentUser = null;

function showLoginView(message) {
    el('dashboardView').classList.add('hidden');
    el('loginView').classList.remove('hidden');
    if (message) setStatus('loginStatus', message, 'error');
}

function showDashboard(user) {
    currentUser = user;
    el('loginView').classList.add('hidden');
    el('dashboardView').classList.remove('hidden');

    el('welcomeTitle').textContent = `Welcome, ${user.full_name}`;
    el('userRoleBadge').textContent = `Role: ${user.role} | Staff ID: ${user.staff_id}`;

    // Hiding these is only for a tidy UI. The API enforces the real rules.
    const isAdmin = user.role === 'ADMIN';
    el('adminSection').classList.toggle('hidden', !isAdmin);
    el('rosterCard').classList.toggle('hidden', !isAdmin);
    el('shiftStaffIdWrap').classList.toggle('hidden', !isAdmin);
    el('pendingCard').classList.toggle('hidden', !isAdmin);
    el('shiftHint').textContent = isAdmin
        ? 'Shifts you add are approved straight away.'
        : 'Shifts you log are sent to an admin for approval.';
    el('shiftsTableHeader').textContent = isAdmin ? 'All Shifts (Admin Master View)' : 'My Shifts';

    loadDashboardData();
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

// ------------------------------------------------------------------ actions
async function addStaff() {
    const payload = {
        staff_id: el('staffId').value.trim(),
        full_name: el('staffName').value.trim(),
        job_title: el('staffJobTitle').value.trim(),
        email: el('staffEmail').value.trim(),
        role: el('staffRole').value,
        password: el('staffPassword').value,
    };
    if (!payload.staff_id || !payload.full_name || !payload.email || !payload.password) {
        setStatus('staffStatus', 'Staff ID, full name, email and temporary password are required.', 'error');
        return;
    }

    setStatus('staffStatus', 'Registering...', 'loading');
    try {
        const result = await api('/volunteers', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('staffStatus', result.message, 'success');
        for (const id of ['staffId', 'staffName', 'staffJobTitle', 'staffEmail', 'staffPassword']) el(id).value = '';
        loadDashboardData();
    } catch (err) {
        setStatus('staffStatus', err.message, 'error');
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
    const isAdmin = currentUser.role === 'ADMIN';
    const staffId = el('shiftStaffId').value.trim();

    if (!date || !hours || (isAdmin && !editingShift && !staffId)) {
        setStatus('shiftStatus', 'Please enter all required shift fields.', 'error');
        return;
    }

    setStatus('shiftStatus', editingShift ? 'Saving changes...' : 'Logging shift...', 'loading');
    try {
        let result;
        if (editingShift) {
            result = await api('/shifts/update', {
                method: 'POST',
                body: JSON.stringify({ ...shiftRef(editingShift), new_date: date, shift_type: shiftType, hours }),
            });
            cancelEdit();
        } else {
            const payload = { date, shift_type: shiftType, hours };
            if (isAdmin) payload.staff_id = staffId;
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
        if (reason === null) return; // admin pressed Cancel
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
    const isAdmin = currentUser.role === 'ADMIN';
    let reason = '';
    if (isAdmin && s.staff_id !== currentUser.staff_id) {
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

async function toggleStaffStatus(staffId, makeActive) {
    try {
        const result = await api('/volunteers/status', {
            method: 'POST',
            body: JSON.stringify({ staff_id: staffId, is_active: makeActive }),
        });
        alert(result.message);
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

function shiftActions(s, isAdmin) {
    const actions = document.createElement('div');
    actions.className = 'actions';
    const canChange = isAdmin ? ['PENDING', 'APPROVED'].includes(s.status) : s.status === 'PENDING';
    if (canChange) {
        actions.append(
            actionButton('Edit', '#555', () => startEdit(s)),
            actionButton('Cancel', '#ef4444', () => cancelShift(s)),
        );
    }
    return actions;
}

async function loadDashboardData() {
    const isAdmin = currentUser.role === 'ADMIN';

    if (isAdmin) {
        try {
            const { volunteers = [] } = await api('/volunteers');
            if (volunteers.length === 0) {
                setEmptyMessage('staffTableBody', 6, 'No staff registered.');
            } else {
                el('staffTableBody').replaceChildren(...volunteers.map(v => {
                    const active = v.is_active !== false;
                    const actions = document.createElement('div');
                    actions.className = 'actions';
                    actions.append(
                        actionButton(active ? 'Deactivate' : 'Activate', active ? '#ef4444' : '#22c55e',
                            () => toggleStaffStatus(v.staff_id, !active)),
                        actionButton('Reset password', '#555', () => resetStaffPassword(v.staff_id)),
                        actionButton(v.email ? 'Change email' : 'Add email', '#555', () => setStaffEmail(v.staff_id, v.email)),
                    );
                    return makeRow([v.staff_id, v.full_name, v.job_title, v.email || '(none)', v.role, actions]);
                }));
            }
        } catch (err) {
            if (err.message !== 'Not signed in') setEmptyMessage('staffTableBody', 6, err.message, true);
        }
    }

    try {
        const { shifts = [] } = await api('/shifts');

        // Pending approvals panel (admins only)
        if (isAdmin) {
            const pending = shifts.filter(s => s.status === 'PENDING');
            el('pendingCount').textContent = pending.length;
            if (pending.length === 0) {
                setEmptyMessage('pendingTableBody', 6, 'Nothing waiting for approval.');
            } else {
                el('pendingTableBody').replaceChildren(...pending.map(s => {
                    const actions = document.createElement('div');
                    actions.className = 'actions';
                    actions.append(
                        actionButton('Approve', '#22c55e', () => reviewShift(s, 'APPROVE')),
                        actionButton('Reject', '#ef4444', () => reviewShift(s, 'REJECT')),
                    );
                    return makeRow([s.staff_id, s.full_name, s.date, friendlyShiftType(s.shift_type), s.hours, actions]);
                }));
            }
        }

        if (shifts.length === 0) {
            setEmptyMessage('shiftsTableBody', 7, 'No shifts found.');
        } else {
            el('shiftsTableBody').replaceChildren(...shifts.map(s =>
                makeRow([s.staff_id, s.full_name, s.date, friendlyShiftType(s.shift_type), s.hours,
                         statusCell(s), shiftActions(s, isAdmin)])
            ));
        }
    } catch (err) {
        if (err.message !== 'Not signed in') {
            setEmptyMessage('shiftsTableBody', 7, 'Error loading shifts.', true);
            if (isAdmin) setEmptyMessage('pendingTableBody', 6, 'Error loading shifts.', true);
        }
    }
}