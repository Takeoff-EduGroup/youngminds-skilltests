/*
 * Exam runner.
 * The server owns every timer: it tells us how many seconds are left on the
 * current question and how long the exam has been running. We only render it.
 * When a question's timer reaches zero we submit whatever is selected (or
 * nothing) and the server moves on to the next question.
 */
(function () {
  const root = document.getElementById('exam');
  if (!root) return;

  const STATE_URL = root.dataset.stateUrl;
  const ANSWER_URL = root.dataset.answerUrl;
  const KEYS = ['A', 'B', 'C', 'D', 'E', 'F'];
  const RING_LEN = 2 * Math.PI * 52;

  const el = {
    qNumber: document.getElementById('qNumber'),
    qText: document.getElementById('qText'),
    options: document.getElementById('options'),
    next: document.getElementById('nextBtn'),
    skip: document.getElementById('skipBtn'),
    qClock: document.getElementById('qClock'),
    ring: document.getElementById('ringFg'),
    ringWrap: document.getElementById('ringTimer'),
    total: document.getElementById('totalClock'),
    progressText: document.getElementById('progressText'),
    progressBar: document.getElementById('progressBar'),
    palette: document.getElementById('palette'),
    finish: document.getElementById('finishModal'),
  };
  el.ring.style.strokeDasharray = RING_LEN;

  let state = null;          // last state from server
  let selected = null;       // currently chosen option index
  let qDeadline = 0;         // local ms timestamp when current question expires
  let examStart = 0;         // local ms timestamp equivalent of exam start
  let busy = false;
  let finished = false;

  function fmtMS(sec) {
    sec = Math.max(0, Math.floor(sec));
    return YM.pad(Math.floor(sec / 60)) + ':' + YM.pad(sec % 60);
  }

  async function api(url, body) {
    const res = await fetch(url, body ? {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      credentials: 'same-origin'
    } : { credentials: 'same-origin' });
    if (res.redirected || !res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }

  function render(s) {
    state = s;
    if (s.status === 'completed') return complete(s.redirect);

    const now = Date.now();
    qDeadline = now + s.remaining * 1000;
    examStart = now - s.elapsed * 1000;
    selected = null;

    el.qNumber.textContent = 'Question ' + (s.index + 1) + ' of ' + s.total;
    el.progressText.textContent = (s.index) + ' of ' + s.total + ' completed · ' + s.per_question + ' seconds per question';
    el.progressBar.style.width = (100 * s.index / s.total) + '%';
    el.qText.textContent = s.question.text;

    el.options.innerHTML = '';
    s.question.options.forEach((txt, i) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'option';
      b.setAttribute('role', 'radio');
      b.setAttribute('aria-checked', 'false');
      b.innerHTML = '<span class="opt-key"></span><span class="opt-text"></span>';
      b.querySelector('.opt-key').textContent = KEYS[i];
      b.querySelector('.opt-text').textContent = txt;
      b.addEventListener('click', () => choose(i));
      el.options.appendChild(b);
    });

    el.next.disabled = true;
    el.next.textContent = s.index === s.total - 1 ? 'Submit Exam ✓' : 'Save & Next →';
    el.skip.textContent = s.index === s.total - 1 ? 'Skip & Submit' : 'Skip';

    el.palette.innerHTML = '';
    s.marks.forEach((m, i) => {
      const d = document.createElement('span');
      d.className = 'pal pal-' + m;
      d.textContent = i + 1;
      el.palette.appendChild(d);
    });
    busy = false;
    tick();
  }

  function choose(i) {
    if (busy) return;
    selected = i;
    [...el.options.children].forEach((b, j) => {
      b.classList.toggle('selected', j === i);
      b.setAttribute('aria-checked', j === i ? 'true' : 'false');
    });
    el.next.disabled = false;
  }

  async function submit(choice, timedOut) {
    if (busy || finished || !state || state.status !== 'in_progress') return;
    busy = true;
    el.next.disabled = true;
    try {
      const s = await api(ANSWER_URL, { q_index: state.index, selected: choice, timed_out: !!timedOut });
      if (timedOut && s.status === 'in_progress') YM.toast('⏱ Time up! Moved to the next question.', 'warning');
      render(s);
    } catch (e) {
      busy = false;
      YM.toast('Network problem – retrying…', 'error');
      setTimeout(refresh, 1500);
    }
  }

  async function refresh() {
    try { render(await api(STATE_URL)); }
    catch (e) { setTimeout(refresh, 2000); }
  }

  function complete(url) {
    finished = true;
    window.removeEventListener('beforeunload', warn);
    el.finish.classList.remove('hidden');
    setTimeout(() => { location.href = url; }, 900);
  }

  function tick() {
    if (!state || finished) return;
    const now = Date.now();
    const left = Math.max(0, (qDeadline - now) / 1000);
    el.qClock.textContent = Math.ceil(left);
    el.ring.style.strokeDashoffset = RING_LEN * (1 - left / state.per_question);
    el.ringWrap.classList.toggle('warn', left <= 15 && left > 5);
    el.ringWrap.classList.toggle('danger', left <= 5);
    el.total.textContent = fmtMS((now - examStart) / 1000);
    if (left <= 0 && !busy) submit(selected, true);
  }
  setInterval(tick, 250);

  el.next.addEventListener('click', () => { if (selected !== null) submit(selected, false); });
  el.skip.addEventListener('click', () => {
    const last = state && state.index === state.total - 1;
    if (last && !confirm('Skip this question and submit the exam?')) return;
    submit(null, false);
  });

  document.addEventListener('keydown', e => {
    if (!state || state.status !== 'in_progress') return;
    const n = parseInt(e.key, 10);
    if (n >= 1 && n <= state.question.options.length) choose(n - 1);
    if (e.key === 'Enter' && selected !== null) submit(selected, false);
  });

  // Re-sync with server when the tab becomes visible again.
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !finished) refresh(); });

  function warn(e) { e.preventDefault(); e.returnValue = ''; }
  window.addEventListener('beforeunload', warn);

  refresh();
})();
