const csrf = () => {
  const m = document.querySelector('meta[name=csrf-token]');
  return m ? m.content : '';
};
function setCsrf(tok) {
  if (!tok) return;
  const m = document.querySelector('meta[name=csrf-token]');
  if (m) m.content = String(tok);
}
const getAuthBase = () => {
  const cfg = document.body && document.body.dataset.authApi;
  if (cfg) return cfg;
  return '/api/auth';
};

function getBrowserTz() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch (_) {
    return '';
  }
}

async function api(url, data, method, opts) {
  const tz = getBrowserTz();
  const headers = {'X-CSRF-Token': csrf()};
  if (tz) headers['X-User-Timezone'] = tz;
  const o = {method: method || (data ? 'POST' : 'GET'), headers};
  if (data instanceof FormData) o.body = data;
  else if (data) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(data); }
  const timeoutMs = (opts && opts.timeoutMs) || (url.indexOf('/api/scan') !== -1 ? 60000 : 0);
  const ctrl = timeoutMs && typeof AbortController !== 'undefined' ? new AbortController() : null;
  let timer = null;
  if (ctrl) {
    o.signal = ctrl.signal;
    timer = setTimeout(() => ctrl.abort(), timeoutMs);
  }
  try {
    const r = await fetch(url, o); let j = {};
    try { j = await r.json(); } catch (e) {}
    if (j && j.csrf_token) setCsrf(j.csrf_token);
    if (!r.ok) throw Object.assign(new Error(j.error || j.message || 'Something went wrong'), {status: r.status, data: j});
    return j;
  } catch (e) {
    if (e && e.name === 'AbortError') {
      throw Object.assign(new Error('Scan timed out. Please try again or search manually.'), {status: 504, code: 'timeout'});
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function authApi(path, data, method) {
  const base = getAuthBase();
  const headers = {};
  if (base.startsWith('/')) headers['X-CSRF-Token'] = csrf();
  const o = {method: method || (data ? 'POST' : 'GET'), credentials: 'include', headers};
  if (data) { headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(data); }
  const r = await fetch(base + path, o);
  let j = {};
  try { j = await r.json(); } catch (e) {}
  if (j && j.csrf_token) setCsrf(j.csrf_token);
  if (!r.ok || j.success === false) {
    throw Object.assign(new Error(j.message || j.error || 'Something went wrong'), {status: r.status, data: j});
  }
  return j;
}

function toast(msg) {
  const t = document.getElementById('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(window._tt); window._tt = setTimeout(() => t.classList.remove('show'), 3200);
}
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => [...(r || document).querySelectorAll(s)];
async function setLang(l) { try { await api('/api/lang', {lang: l}); location.reload(); } catch (e) { toast(e.message); } }

function togglePw(btn) {
  const i = btn.parentElement.querySelector('input');
  if (!i) return;
  const show = i.type === 'password';
  i.type = show ? 'text' : 'password';
  btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  btn.setAttribute('aria-pressed', show ? 'true' : 'false');
  btn.title = show ? 'Hide password' : 'Show password';
  const eyeOn = btn.querySelector('.pw-ico-eye');
  const eyeOff = btn.querySelector('.pw-ico-eye-off');
  if (eyeOn && eyeOff) {
    eyeOn.classList.toggle('hidden', show);
    eyeOff.classList.toggle('hidden', !show);
  }
}

function closeProfileMenus() {
  $$('[data-prof-wrap]').forEach(w => {
    const m = w.querySelector('.prof-menu');
    const b = w.querySelector('.prof-trigger');
    if (m) m.classList.add('hidden');
    if (b) b.setAttribute('aria-expanded', 'false');
  });
}

function toggleProfileMenu(btn) {
  const wrap = btn.closest('[data-prof-wrap]');
  if (!wrap) return;
  const menu = wrap.querySelector('.prof-menu');
  if (!menu) return;
  const opening = menu.classList.contains('hidden');
  closeProfileMenus();
  if (opening) {
    menu.classList.remove('hidden');
    btn.setAttribute('aria-expanded', 'true');
  }
}

function updateHeaderProfile(name) {
  const clean = String(name || '').trim();
  if (!clean) return;
  const parts = clean.split(/\s+/).filter(Boolean);
  const initials = parts.length >= 2
    ? (parts[0][0] + parts[parts.length - 1][0]).toUpperCase()
    : (clean.length >= 2 ? clean.slice(0, 2).toUpperCase() : clean[0].toUpperCase());
  $$('[data-prof-name]').forEach(el => { el.textContent = clean; });
  $$('[data-prof-initials]').forEach(el => { el.textContent = initials; });
}

async function busy(btn, fn, loadingText) {
  const prev = btn.innerHTML;
  btn.disabled = true;
  if (loadingText) btn.textContent = loadingText;
  try { return await fn(); } catch (e) { toast(e.message); } finally {
    btn.disabled = false;
    if (loadingText) btn.innerHTML = prev;
  }
}

function startOtpCountdown(btn, seconds = 60, defaultLabel = 'Send OTP') {
  clearInterval(btn._otpTimer);
  let left = seconds;
  btn.disabled = true;
  btn.textContent = `Resend (${left}s)`;
  btn._otpTimer = setInterval(() => {
    left -= 1;
    if (left <= 0) {
      clearInterval(btn._otpTimer);
      btn.disabled = false;
      btn.textContent = defaultLabel;
    } else {
      btn.textContent = `Resend (${left}s)`;
    }
  }, 1000);
}

async function doLogout() {
  try { await authApi('/logout', {}); } catch (_) {}
  location = '/logout?next=auth';
}

function ring(pct, label, color, size) {
  return `<div class="ring" style="--p:${pct};--c:${color || 'var(--g2)'};--s:${size || 96}px"><div>${label}</div></div>`;
}
function foodPhoto(id, emoji, imgUrl) {
  if (imgUrl) {
    return `<img src="${imgUrl}" alt="">`;
  }
  return `<span>${emoji}</span><img src="/static/img/foods/${id}.jpg" alt="" onerror="if(!this.dataset.s){this.dataset.s=1;this.src='/static/img/foods/'+encodeURIComponent('${id}')+'.svg';}else{this.src='/static/img/foods/default_dish.svg';}">`;
}

async function resizeImageToDataUrl(file, maxDim = 1024, quality = 0.85) {
  if (!file || !file.type || !file.type.startsWith('image/')) {
    throw new Error('Please choose a valid image file');
  }
  try {
    const img = await new Promise((resolve, reject) => {
      const im = new Image();
      const url = URL.createObjectURL(file);
      im.onload = () => { URL.revokeObjectURL(url); resolve(im); };
      im.onerror = () => { URL.revokeObjectURL(url); reject(new Error('decode')); };
      im.src = url;
    });
    const w = img.naturalWidth || img.width || 0;
    const h = img.naturalHeight || img.height || 0;
    if (w > 0 && h > 0) {
      const scale = Math.min(1, maxDim / Math.max(w, h));
      const cw = Math.max(1, Math.round(w * scale));
      const ch = Math.max(1, Math.round(h * scale));
      const canvas = document.createElement('canvas');
      canvas.width = cw;
      canvas.height = ch;
      canvas.getContext('2d').drawImage(img, 0, 0, cw, ch);
      const dataUrl = canvas.toDataURL('image/jpeg', quality);
      if (dataUrl && dataUrl.startsWith('data:image/')) {
        return dataUrl;
      }
    }
  } catch (_) {}
  return new Promise((resolve, reject) => {
    const rd = new FileReader();
    rd.onload = () => resolve(String(rd.result || ''));
    rd.onerror = () => reject(new Error('Could not read image file'));
    rd.readAsDataURL(file);
  });
}

document.addEventListener('click', e => {
  if (e.target.matches('.modal')) e.target.classList.remove('open');
  if (!e.target.closest('[data-prof-wrap]')) closeProfileMenus();
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') {
    $$('.modal.open').forEach(m => m.classList.remove('open'));
    closeProfileMenus();
  }
});
function toggleTheme() {
  const isDark = document.documentElement.classList.toggle('dark');
  try { localStorage.setItem('nh_theme', isDark ? 'dark' : 'light'); } catch (_) {}
  syncThemeButtons();
}

function syncThemeButtons() {
  const isDark = document.documentElement.classList.contains('dark');
  $$('[data-theme-toggle]').forEach(btn => {
    const lbl = btn.querySelector('[data-theme-lbl]');
    if (lbl) lbl.textContent = isDark ? (btn.dataset.lightLbl || 'Light Mode') : (btn.dataset.darkLbl || 'Dark Mode');
    const ico = btn.querySelector('[data-theme-ico]');
    if (ico) ico.textContent = isDark ? '☀️' : '🌙';
    btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
    btn.title = isDark ? (btn.dataset.lightLbl || 'Switch to Light Mode') : (btn.dataset.darkLbl || 'Switch to Dark Mode');
  });
}

let _lastDateCheck = 0;
async function syncTimezoneAndDate(force) {
  const tz = getBrowserTz();
  if (!tz) return;
  const now = Date.now();
  if (!force && now - _lastDateCheck < 30000) return;
  _lastDateCheck = now;
  const bodyEl = document.body;
  if (!bodyEl) return;
  const pageDate = bodyEl.dataset.localDate || '';
  const pageTz = bodyEl.dataset.tz || '';
  try {
    const r = await api('/api/timezone', {tz});
    if (r && r.local_date) {
      if (pageDate && r.local_date !== pageDate) {
        bodyEl.dataset.localDate = r.local_date;
        bodyEl.dataset.tz = r.tz || tz;
        // Local midnight rollover or timezone date change -> refresh live view automatically
        const p = location.pathname;
        if (p === '/dashboard' || p === '/my-dashboard' || p === '/goals' || p === '/history' || p.startsWith('/analysis/')) {
          location.reload();
        }
      } else if (pageTz && r.tz && r.tz !== pageTz) {
        bodyEl.dataset.tz = r.tz;
      }
    }
  } catch (_) {}
}

document.addEventListener('DOMContentLoaded', async () => {
  syncThemeButtons();
  if (document.body.dataset.authCheck === '1') {
    try { await authApi('/me'); }
    catch (_) { location = '/logout?next=auth'; return; }
  }
  const tz = getBrowserTz();
  if (tz && document.body && document.body.dataset.tz !== tz) {
    syncTimezoneAndDate(true);
  }
  // Periodic midnight rollover check every 60 seconds while site stays open
  setInterval(() => syncTimezoneAndDate(false), 60000);
});

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') syncTimezoneAndDate(true);
});
window.addEventListener('focus', () => syncTimezoneAndDate(false));


/* ============================================================================
   Standardized Reusable Food Tag List Component (NHFoodList)
   - Prioritizes main dishes ahead of minor accompaniments
   - Caps initial display to 5 tags with independent "+N more" / "Show less"
   - Collapsing never affects nutritional calculations or selections
   ============================================================================ */
window.NHFoodList = (function () {
  const MINOR_RE = /\b(chutney|pickle|achaar|lonche|thecha|papad|salad|koshimbir|raita|curd|dahi|lemon|nimbu|onion|mirchi|chilli|chili|sauce|ketchup|dip|garnish|coriander|mint|salt|water)\b/i;

  function prioritize(items) {
    const mains = [];
    const minors = [];
    (items || []).forEach(it => {
      const nm = typeof it === 'string' ? it.trim() : String((it && it.name) || '').trim();
      if (!nm) return;
      if (MINOR_RE.test(nm)) minors.push(it);
      else mains.push(it);
    });
    return mains.concat(minors);
  }

  function render(container, items, opts) {
    if (!container) return;
    const cfg = Object.assign({
      limit: 5,
      expanded: false,
      moreLabel: 'more',
      lessLabel: 'Show less',
      emptyText: 'No items',
      prioritizeMains: true,
      getLabel: it => (typeof it === 'string' ? it : String((it && it.name) || '')),
      onRemove: null,
      onToggle: null,
    }, opts || {});

    const clean = (items || []).filter(it => cfg.getLabel(it).trim().length > 0);
    const ordered = cfg.prioritizeMains ? prioritize(clean) : clean.slice();

    if (!ordered.length) {
      container.innerHTML = `<span class="mut nh-fl-empty">${esc(cfg.emptyText)}</span>`;
      return;
    }
    const showAll = cfg.expanded || ordered.length <= cfg.limit;
    const visible = showAll ? ordered : ordered.slice(0, cfg.limit);

    let html = visible.map((it, idx) => {
      const lbl = cfg.getLabel(it);
      const rmBtn = cfg.onRemove
        ? `<button type="button" class="nh-fl-rm" data-fl-rm="${idx}" aria-label="Remove ${esc(lbl)}">&times;</button>`
        : '';
      return `<span class="nh-fl-tag"><span>${esc(lbl)}</span>${rmBtn}</span>`;
    }).join('');

    if (ordered.length > cfg.limit) {
      const rem = ordered.length - cfg.limit;
      html += showAll
        ? `<button type="button" class="nh-fl-more" data-fl-toggle aria-expanded="true">${esc(cfg.lessLabel)} &#9652;</button>`
        : `<button type="button" class="nh-fl-more" data-fl-toggle aria-expanded="false">+${rem} ${esc(cfg.moreLabel)} &#9662;</button>`;
    }
    container.innerHTML = html;

    const tbtn = container.querySelector('[data-fl-toggle]');
    if (tbtn) {
      tbtn.onclick = (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const nextExp = !cfg.expanded;
        if (cfg.onToggle) cfg.onToggle(nextExp);
        render(container, items, Object.assign({}, cfg, { expanded: nextExp }));
      };
    }
    if (cfg.onRemove) {
      container.querySelectorAll('[data-fl-rm]').forEach(btn => {
        btn.onclick = (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const chosenItem = visible[Number(btn.dataset.flRm)];
          if (chosenItem !== undefined) cfg.onRemove(chosenItem);
        };
      });
    }
  }

  function hydrateElement(wrap) {
    if (!wrap || wrap.dataset.flHydrated === '1') return;
    wrap.dataset.flHydrated = '1';
    let items = [];
    try {
      items = JSON.parse(wrap.dataset.items || '[]');
    } catch (_) {
      items = [];
    }
    const limit = Math.max(1, parseInt(wrap.dataset.limit || '5', 10) || 5);
    const moreLabel = wrap.dataset.moreLbl || 'more';
    const lessLabel = wrap.dataset.lessLbl || 'Show less';
    const tagsEl = wrap.querySelector('[data-fl-tags]');
    if (tagsEl && Array.isArray(items) && items.length) {
      render(tagsEl, items, { limit, moreLabel, lessLabel, prioritizeMains: true });
    }
  }

  function initAll(root) {
    $$( '[data-food-list]', root || document ).forEach(hydrateElement);
  }

  document.addEventListener('DOMContentLoaded', () => initAll(document));
  return { prioritize, render, initAll, hydrateElement };
})();


/* ============================================================================
   Guest Mode Temporary State Mirror (sessionStorage ONLY) & Save Flow (NHGuest)
   - Never writes guest nutrition data to localStorage or persistent cookies
   - Clears guest state ONLY after server confirms successful transfer
   ============================================================================ */
window.NHGuest = (function () {
  const STATE_KEY = 'nh_guest_state_v1';
  const PENDING_KEY = 'nh_guest_save_pending_v1';
  const FLASH_KEY = 'nh_flash_ok_v1';

  function readJson(key) {
    try {
      const raw = sessionStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  function writeJson(key, val) {
    try {
      sessionStorage.setItem(key, JSON.stringify(val));
    } catch (_) {}
  }

  function clearGuestStorage() {
    try {
      sessionStorage.removeItem(STATE_KEY);
      sessionStorage.removeItem(PENDING_KEY);
    } catch (_) {}
  }

  async function syncFromServer() {
    if (!document.body || document.body.dataset.isGuest !== '1') return null;
    try {
      const r = await fetch('/api/guest/state', { credentials: 'same-origin' });
      if (!r.ok) return null;
      const d = await r.json();
      if (d && d.is_guest && d.state) {
        const snap = {
          guest_sid: d.guest_sid || '',
          expires_at: d.expires_at || null,
          state: d.state,
          synced_at: Date.now(),
        };
        writeJson(STATE_KEY, snap);
        return snap;
      }
      if (d && d.expired) clearGuestStorage();
    } catch (_) {}
    return readJson(STATE_KEY);
  }

  function makeTransferId() {
    return 'gt_' + Date.now() + '_' + Math.random().toString(36).slice(2, 10);
  }

  async function triggerSave(btn) {
    if (btn) btn.disabled = true;
    try {
      const snap = (await syncFromServer()) || readJson(STATE_KEY) || { guest_sid: '', state: {} };
      const prevPending = readJson(PENDING_KEY);
      const returnTo = (location.pathname || '/dashboard') + (location.search || '');
      const pending = {
        transfer_id: (prevPending && prevPending.transfer_id) ? prevPending.transfer_id : makeTransferId(),
        guest_sid: snap.guest_sid || '',
        guest_data: snap.state || {},
        return_to: returnTo,
        created_at: Date.now(),
      };
      writeJson(PENDING_KEY, pending);
      const qs = new URLSearchParams({ mode: 'signup', save: '1', next: returnTo });
      location.href = '/auth?' + qs.toString();
    } catch (_) {
      if (btn) btn.disabled = false;
      location.href = '/auth?mode=signup&save=1';
    }
  }

  function getPending() {
    return readJson(PENDING_KEY);
  }

  async function completePendingTransfer(isNewAccount, fallbackNext) {
    const pending = readJson(PENDING_KEY);
    if (!pending) return null;
    const payload = {
      transfer_id: pending.transfer_id || makeTransferId(),
      guest_sid: pending.guest_sid || '',
      guest_data: pending.guest_data || {},
      is_new_account: !!isNewAccount,
      return_to: pending.return_to || fallbackNext || '/dashboard',
      tz: getBrowserTz(),
    };
    const r = await api('/api/guest/transfer', payload);
    if (r && r.ok) {
      clearGuestStorage();
      if (r.message) {
        try { sessionStorage.setItem(FLASH_KEY, r.message); } catch (_) {}
      }
      return r;
    }
    return null;
  }

  function consumeFlash() {
    try {
      const msg = sessionStorage.getItem(FLASH_KEY);
      if (msg) {
        sessionStorage.removeItem(FLASH_KEY);
        toast(msg);
      }
    } catch (_) {}
  }

  document.addEventListener('DOMContentLoaded', () => {
    consumeFlash();
    if (document.body && document.body.dataset.isGuest === '1') {
      syncFromServer();
    }
  });

  function cancelSavePending() {
    try {
      sessionStorage.removeItem(PENDING_KEY);
    } catch (_) {}
  }

  return {
    syncFromServer,
    triggerSave,
    getPending,
    cancelSavePending,
    completePendingTransfer,
    clearGuestStorage,
    consumeFlash,
  };
})();

/* ============================================================================
   Account Management Modals: Reset Nutrition Data & Permanent Delete Account
   ============================================================================ */
(function () {
  let activeModal = null;
  let submitting = false;

  function getAcctI18n() {
    const def = {
      reset_title: 'Reset Nutrition Data?',
      reset_body: 'This will permanently clear your nutrition history, logged meals, NutriStreak progress and Smart Nutrition Tools data. Your account and profile preferences will remain unchanged.',
      reset_btn: 'Reset Data',
      reset_ok: 'Your nutrition data has been reset.',
      del_title: 'Permanently Delete Account?',
      del_body: 'Your account, profile, nutrition history and all associated data will be permanently deleted. This action cannot be undone.',
      del_btn: 'Delete Account',
      del_pw_lbl: 'Confirm with your password',
      del_pw_ph: 'Enter your account password',
      del_use_otp: 'Verify with email OTP instead',
      del_use_pw: 'Verify with password instead',
      del_otp_sent: 'Verification OTP sent to your registered email.',
      del_ok: 'Your account has been permanently deleted.',
      cancel_btn: 'Cancel',
    };
    try {
      const el = document.querySelector('script.nh-acct-i18n');
      if (el && el.textContent) return Object.assign(def, JSON.parse(el.textContent));
    } catch (_) {}
    return def;
  }

  function closeAcctModal() {
    if (activeModal) {
      activeModal.remove();
      activeModal = null;
    }
    submitting = false;
  }

  function clearClientNutritionCaches() {
    try {
      sessionStorage.removeItem('scanImg');
      sessionStorage.removeItem('scanImgId');
      sessionStorage.removeItem('nh_guest_state_v1');
      sessionStorage.removeItem('nh_guest_save_pending_v1');
    } catch (_) {}
  }

  function mountModal(innerHtml) {
    closeAcctModal();
    const wrap = document.createElement('div');
    wrap.className = 'modal nh-acct-modal';
    wrap.setAttribute('role', 'dialog');
    wrap.setAttribute('aria-modal', 'true');
    wrap.innerHTML = `<div class="sheet nh-acct-sheet">${innerHtml}</div>`;
    wrap.addEventListener('click', (e) => {
      if (e.target === wrap && !submitting) closeAcctModal();
    });
    document.body.appendChild(wrap);
    activeModal = wrap;
    return wrap;
  }

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && activeModal && !submitting) closeAcctModal();
  });

  window.openResetNutritionModal = function () {
    const t = getAcctI18n();
    const modal = mountModal(`
      <div class="nh-acct-head">
        <div class="nh-acct-ico is-warn" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>
        </div>
        <h3>${esc(t.reset_title)}</h3>
      </div>
      <p class="nh-acct-msg">${esc(t.reset_body)}</p>
      <div class="nh-acct-err hidden" id="nhResetErr" role="alert"></div>
      <div class="nh-acct-actions">
        <button type="button" class="btn nh-acct-cancel" id="nhResetCancel">${esc(t.cancel_btn)}</button>
        <button type="button" class="btn nh-acct-warn-btn" id="nhResetConfirm">${esc(t.reset_btn)}</button>
      </div>
    `);
    const cancelBtn = modal.querySelector('#nhResetCancel');
    const confirmBtn = modal.querySelector('#nhResetConfirm');
    const errEl = modal.querySelector('#nhResetErr');
    cancelBtn.onclick = () => { if (!submitting) closeAcctModal(); };
    confirmBtn.onclick = async () => {
      if (submitting) return;
      submitting = true;
      errEl.classList.add('hidden');
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      const origTxt = confirmBtn.textContent;
      confirmBtn.textContent = 'Resetting...';
      try {
        const res = await api('/api/account/reset-nutrition', { confirm: true });
        clearClientNutritionCaches();
        try { sessionStorage.setItem('nh_flash_msg_v1', (res && res.message) || t.reset_ok); } catch (_) {}
        closeAcctModal();
        location = (res && res.next) || '/dashboard';
      } catch (e) {
        errEl.textContent = (e && e.message) || 'Could not reset nutrition data.';
        errEl.classList.remove('hidden');
        submitting = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = origTxt;
      }
    };
  };

  window.openDeleteAccountModal = function () {
    const t = getAcctI18n();
    let useOtp = false;
    const modal = mountModal(`
      <div class="nh-acct-head">
        <div class="nh-acct-ico is-danger" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
        </div>
        <h3>${esc(t.del_title)}</h3>
      </div>
      <p class="nh-acct-msg">${esc(t.del_body)}</p>
      <div class="nh-acct-reauth" id="nhDelPwWrap">
        <label class="nh-acct-lbl" for="nhDelPw">${esc(t.del_pw_lbl)}</label>
        <div class="pw-wrap">
          <input type="password" id="nhDelPw" autocomplete="current-password" placeholder="${esc(t.del_pw_ph)}">
          <button type="button" class="eye pw-eye-btn" onclick="togglePw(this)" aria-label="Show password" aria-pressed="false">
            <svg class="pw-ico-eye" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>
            <svg class="pw-ico-eye-off hidden" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.53 13.53 0 0 0 2 12s3.6 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" y1="2" x2="22" y2="22"/></svg>
          </button>
        </div>
      </div>
      <div class="nh-acct-reauth hidden" id="nhDelOtpWrap">
        <div class="nh-acct-otp-row">
          <input type="text" id="nhDelOtp" inputmode="numeric" maxlength="6" placeholder="6-digit OTP" autocomplete="one-time-code">
          <button type="button" class="btn btn-sm nh-acct-otp-btn" id="nhDelSendOtp">Send OTP</button>
        </div>
        <div class="nh-acct-note hidden" id="nhDelOtpNote"></div>
      </div>
      <button type="button" class="nh-acct-toggle-link" id="nhDelModeToggle">${esc(t.del_use_otp)}</button>
      <div class="nh-acct-err hidden" id="nhDelErr" role="alert"></div>
      <div class="nh-acct-actions">
        <button type="button" class="btn nh-acct-cancel" id="nhDelCancel">${esc(t.cancel_btn)}</button>
        <button type="button" class="btn nh-acct-danger-btn" id="nhDelConfirm">${esc(t.del_btn)}</button>
      </div>
    `);
    const pwWrap = modal.querySelector('#nhDelPwWrap');
    const otpWrap = modal.querySelector('#nhDelOtpWrap');
    const pwInp = modal.querySelector('#nhDelPw');
    const otpInp = modal.querySelector('#nhDelOtp');
    const sendOtpBtn = modal.querySelector('#nhDelSendOtp');
    const otpNote = modal.querySelector('#nhDelOtpNote');
    const modeToggle = modal.querySelector('#nhDelModeToggle');
    const errEl = modal.querySelector('#nhDelErr');
    const cancelBtn = modal.querySelector('#nhDelCancel');
    const confirmBtn = modal.querySelector('#nhDelConfirm');

    modeToggle.onclick = () => {
      useOtp = !useOtp;
      pwWrap.classList.toggle('hidden', useOtp);
      otpWrap.classList.toggle('hidden', !useOtp);
      modeToggle.textContent = useOtp ? t.del_use_pw : t.del_use_otp;
      errEl.classList.add('hidden');
    };

    sendOtpBtn.onclick = async () => {
      errEl.classList.add('hidden');
      try {
        const r = await api('/api/account/delete/send-otp', {});
        otpNote.textContent = (r && r.message) || t.del_otp_sent;
        otpNote.classList.remove('hidden');
        startOtpCountdown(sendOtpBtn, 60, 'Send OTP');
      } catch (e) {
        errEl.textContent = (e && e.message) || 'Could not send OTP.';
        errEl.classList.remove('hidden');
      }
    };

    cancelBtn.onclick = () => { if (!submitting) closeAcctModal(); };
    confirmBtn.onclick = async () => {
      if (submitting) return;
      errEl.classList.add('hidden');
      const payload = { confirm: true };
      if (useOtp) {
        const code = (otpInp.value || '').trim();
        if (!code) {
          errEl.textContent = 'Please enter the 6-digit verification OTP.';
          errEl.classList.remove('hidden');
          return;
        }
        payload.otp = code;
      } else {
        const pw = pwInp.value || '';
        if (!pw) {
          errEl.textContent = 'Please enter your password to confirm account deletion.';
          errEl.classList.remove('hidden');
          return;
        }
        payload.password = pw;
      }
      submitting = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      const origTxt = confirmBtn.textContent;
      confirmBtn.textContent = 'Deleting...';
      try {
        const res = await api('/api/account/delete', payload);
        clearClientNutritionCaches();
        try { sessionStorage.setItem('nh_flash_msg_v1', (res && res.message) || t.del_ok); } catch (_) {}
        closeAcctModal();
        location = (res && res.next) || '/auth';
      } catch (e) {
        errEl.textContent = (e && e.message) || 'Could not delete account.';
        errEl.classList.remove('hidden');
        submitting = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        confirmBtn.textContent = origTxt;
      }
    };
  };
})();

/* ============================================================================
   Centralized Global Food Type Conflict Validation (NHDietConflict)
   Rule: Confirmation is required whenever:
     - (Vegan or Jain) is selected with (Non-Vegetarian or Eggetarian), OR
     - Jain and Vegan are both selected
   Applies regardless of selection order or whether Vegetarian is also selected.
   ============================================================================ */
window.NHDietConflict = (function () {
  const PAIRS = [
    ['Jain', 'Vegan'],
    ['Vegan', 'Non-Vegetarian'],
    ['Vegan', 'Eggetarian'],
    ['Jain', 'Non-Vegetarian'],
    ['Jain', 'Eggetarian']
  ];
  const ORDER = ['Jain', 'Vegan', 'Non-Vegetarian', 'Eggetarian'];

  function evaluate(selected) {
    const s = selected instanceof Set ? selected : new Set(selected || []);
    const pairs = PAIRS.filter(([a, b]) => s.has(a) && s.has(b));
    if (!pairs.length) {
      return { hasConflict: false, pairs: [], involved: [], key: '', message: '' };
    }
    const invSet = new Set();
    pairs.forEach(([a, b]) => { invSet.add(a); invSet.add(b); });
    const involved = ORDER.filter(d => invSet.has(d));
    const key = involved.join('|');
    let message = '';
    if (involved.length === 2) {
      message = `${involved[0]} and ${involved[1]} are both selected. Please confirm if you want to keep both.`;
    } else {
      const lead = involved.slice(0, -1).join(', ');
      message = `${lead} and ${involved[involved.length - 1]} are selected. Please confirm if you want to keep these selected.`;
    }
    return { hasConflict: true, pairs, involved, key, message };
  }

  function bind(opts) {
    const boxEl = opts.boxEl;
    const msgEl = opts.msgEl;
    const ackEl = opts.ackEl;
    const submitBtn = opts.submitBtn;
    const getSelected = opts.getSelected;
    const isStepActive = opts.isStepActive || (() => true);
    let lastKey = '';

    function updateButton(state) {
      if (!submitBtn) return;
      const blocked = Boolean(isStepActive() && state.hasConflict && !(ackEl && ackEl.checked));
      submitBtn.disabled = blocked;
    }

    function sync() {
      const state = evaluate(getSelected());
      if (boxEl) boxEl.classList.toggle('hidden', !state.hasConflict);
      if (state.hasConflict && msgEl) msgEl.textContent = state.message;
      if (state.key !== lastKey) {
        if (ackEl) ackEl.checked = false;
        lastKey = state.key;
      }
      updateButton(state);
      return state;
    }

    if (ackEl) {
      ackEl.addEventListener('change', () => {
        updateButton(evaluate(getSelected()));
      });
    }

    return {
      sync,
      evaluate: () => evaluate(getSelected()),
      isConfirmed: () => {
        const st = evaluate(getSelected());
        return Boolean(st.hasConflict && ackEl && ackEl.checked);
      },
      isBlocked: () => {
        const st = evaluate(getSelected());
        return Boolean(st.hasConflict && !(ackEl && ackEl.checked));
      }
    };
  }

  return { PAIRS, evaluate, bind };
})();
