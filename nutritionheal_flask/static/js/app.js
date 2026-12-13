const csrf = () => document.querySelector('meta[name=csrf-token]').content;
const getAuthBase = () => {
  const cfg = document.body && document.body.dataset.authApi;
  if (cfg) return cfg;
  if (location.hostname === 'localhost' || location.hostname === '127.0.0.1') {
    return `${location.protocol}//${location.hostname}:5000/api/auth`;
  }
  return '/api/auth';
};

async function api(url, data, method) {
  const o = {method: method || (data ? 'POST' : 'GET'), headers: {'X-CSRF-Token': csrf()}};
  if (data instanceof FormData) o.body = data;
  else if (data) { o.headers['Content-Type'] = 'application/json'; o.body = JSON.stringify(data); }
  const r = await fetch(url, o); let j = {};
  try { j = await r.json(); } catch (e) {}
  if (!r.ok) throw Object.assign(new Error(j.error || j.message || 'Something went wrong'), {status: r.status, data: j});
  return j;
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
  const show = i.type === 'password';
  i.type = show ? 'text' : 'password';
  btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  btn.textContent = show ? '\u{1F648}' : '\u{1F441}';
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
  return `<span>${emoji}</span><img src="/static/img/foods/${id}.jpg" alt="" onerror="if(!this.dataset.s){this.dataset.s=1;this.src='/static/img/foods/'+encodeURIComponent('${id}')+'.svg';}else{this.remove();}">`;
}

document.addEventListener('click', e => {
  if (e.target.matches('.modal')) e.target.classList.remove('open');
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') $$('.modal.open').forEach(m => m.classList.remove('open'));
});
document.addEventListener('DOMContentLoaded', async () => {
  if (document.body.dataset.authCheck === '1') {
    try { await authApi('/me'); }
    catch (_) { location = '/logout?next=auth'; }
  }
});
