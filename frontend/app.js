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
    el('shiftsTableHeader').textContent = isAdmin ? 'All Logged Shifts (Admin Master View)' : 'My Shift History';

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
        role: el('staffRole').value,
        password: el('staffPassword').value,
    };
    if (!payload.staff_id || !payload.full_name || !payload.password) {
        setStatus('staffStatus', 'Staff ID, full name and temporary password are required.', 'error');
        return;
    }

    setStatus('staffStatus', 'Registering...', 'loading');
    try {
        const result = await api('/volunteers', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('staffStatus', result.message, 'success');
        for (const id of ['staffId', 'staffName', 'staffJobTitle', 'staffPassword']) el(id).value = '';
        loadDashboardData();
    } catch (err) {
        setStatus('staffStatus', err.message, 'error');
    }
}

async function logShift() {
    const payload = {
        date: el('shiftDate').value,
        shift_type: el('shiftType').value,
        hours: Number(el('shiftHours').value),
        status: el('shiftStatusSelect').value,
    };
    if (currentUser.role === 'ADMIN') payload.staff_id = el('shiftStaffId').value.trim();

    if (!payload.date || !payload.hours || (currentUser.role === 'ADMIN' && !payload.staff_id)) {
        setStatus('shiftStatus', 'Please enter all required shift fields.', 'error');
        return;
    }

    setStatus('shiftStatus', 'Logging shift...', 'loading');
    try {
        const result = await api('/shifts/log', { method: 'POST', body: JSON.stringify(payload) });
        setStatus('shiftStatus', result.message, 'success');
        el('shiftStaffId').value = '';
        el('shiftHours').value = '';
        loadDashboardData();
    } catch (err) {
        setStatus('shiftStatus', err.message, 'error');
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

function actionButton(label, color, onClick) {
    const btn = document.createElement('button');
    btn.textContent = label;
    btn.className = 'btn-small';
    btn.style.backgroundColor = color;
    btn.addEventListener('click', onClick);
    return btn;
}

async function loadDashboardData() {
    const isAdmin = currentUser.role === 'ADMIN';

    if (isAdmin) {
        try {
            const { volunteers = [] } = await api('/volunteers');
            if (volunteers.length === 0) {
                setEmptyMessage('staffTableBody', 5, 'No staff registered.');
            } else {
                el('staffTableBody').replaceChildren(...volunteers.map(v => {
                    const active = v.is_active !== false;
                    const actions = document.createElement('div');
                    actions.className = 'actions';
                    actions.append(
                        actionButton(active ? 'Deactivate' : 'Activate', active ? '#ef4444' : '#22c55e',
                            () => toggleStaffStatus(v.staff_id, !active)),
                        actionButton('Reset password', '#555', () => resetStaffPassword(v.staff_id)),
                    );
                    return makeRow([v.staff_id, v.full_name, v.job_title, v.role, actions]);
                }));
            }
        } catch (err) {
            if (err.message !== 'Not signed in') setEmptyMessage('staffTableBody', 5, err.message, true);
        }
    }

    try {
        const { shifts = [] } = await api('/shifts');
        if (shifts.length === 0) {
            setEmptyMessage('shiftsTableBody', 7, 'No shifts found.');
        } else {
            el('shiftsTableBody').replaceChildren(...shifts.map(s =>
                makeRow([s.staff_id, s.full_name, s.job_title, s.date, s.shift_type, s.hours, s.status])
            ));
        }
    } catch (err) {
        if (err.message !== 'Not signed in') setEmptyMessage('shiftsTableBody', 7, 'Error loading shifts.', true);
    }
}
