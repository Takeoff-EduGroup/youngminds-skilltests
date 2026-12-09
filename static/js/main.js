/* Shared helpers: toasts, countdowns, auto-hiding flashes. */
window.YM = (function () {
  function pad(n) { return String(n).padStart(2, '0'); }

  function fmtHMS(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return pad(h) + ':' + pad(m) + ':' + pad(s);
  }

  function toast(msg, type) {
    let wrap = document.querySelector('.toast-wrap');
    if (!wrap) { wrap = document.createElement('div'); wrap.className = 'toast-wrap'; document.body.appendChild(wrap); }
    const t = document.createElement('div');
    t.className = 'toast toast-' + (type || 'info');
    t.textContent = msg;
    wrap.appendChild(t);
    setTimeout(() => t.classList.add('out'), 4200);
    setTimeout(() => t.remove(), 4700);
  }

  // Live countdowns: <span class="countdown" data-until="<epoch seconds>">
  function tickCountdowns() {
    const now = Date.now() / 1000;
    let expired = false;
    document.querySelectorAll('.countdown[data-until]').forEach(el => {
      const left = parseFloat(el.dataset.until) - now;
      if (left <= 0 && !el.dataset.done) { el.dataset.done = '1'; expired = true; }
      el.textContent = left > 0 ? fmtHMS(left) : 'now';
    });
    if (expired && document.body.querySelector('.notice-lock')) setTimeout(() => location.reload(), 1200);
  }
  if (document.querySelector('.countdown')) { tickCountdowns(); setInterval(tickCountdowns, 1000); }

  // Mobile hamburger menu
  const toggle = document.getElementById('menuToggle'), menu = document.getElementById('mainMenu');
  if (toggle && menu) {
    toggle.addEventListener('click', () => {
      const open = menu.classList.toggle('open');
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', e => {
      if (menu.classList.contains('open') && !menu.contains(e.target) && !toggle.contains(e.target)) {
        menu.classList.remove('open'); toggle.setAttribute('aria-expanded', 'false');
      }
    });
  }

  document.querySelectorAll('.flash-success').forEach(f => setTimeout(() => f.remove(), 6000));

  return { pad, fmtHMS, toast };
})();
