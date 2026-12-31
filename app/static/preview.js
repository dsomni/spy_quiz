/* Безопасное превью: шаги игры по ←/→/PageUp/PageDown/пробелу, панель (H), ?step=N.
   Фрагмент шага морфится в #stage (idiomorph), затем fitStage и syncAnswerForm (через htmx:load). */
(function () {
  'use strict';
  const body = document.body;
  const app = document.getElementById('app');
  const stage = document.getElementById('stage');
  if (!body || !app || !stage || !body.classList.contains('preview-page')) return;
  const eventId = body.dataset.event;
  const role = body.dataset.role;
  let steps = [];
  try { steps = JSON.parse(body.dataset.steps || '[]'); } catch (e) { steps = []; }
  const total = steps.length;
  const counter = document.getElementById('preview-counter');
  const label = document.getElementById('preview-label');
  const jump = document.getElementById('preview-jump');
  const panel = document.getElementById('preview-panel');
  const errBox = document.getElementById('preview-error');
  let current = 0;
  let loading = false;

  function params() {
    const p = new URLSearchParams();
    if (role === 'player') {
      p.set('captain', document.querySelector('input[name=preview-role]:checked')?.value === 'captain' ? '1' : '0');
      p.set('team', document.getElementById('preview-team')?.value || '1');
    }
    return p;
  }

  function syncAppData(step, html) {
    app.dataset.phase = step ? step.phase : '';
    const captain = params().get('captain') === '1';
    app.dataset.captain = captain ? '1' : '0';
    const q = /data-question="(\d*)"/.exec(html);
    app.dataset.question = q ? q[1] : '';
    app.dataset.draft = '';
  }

  async function show(n) {
    if (loading || !total) return;
    n = Math.max(0, Math.min(total - 1, n));
    if (n === current && stage.dataset.loaded === '1') return;
    loading = true;
    errBox.hidden = true;
    try {
      const resp = await fetch(`/admin/events/${eventId}/preview/${role}/frag?step=${n}&${params()}`, {
        headers: { 'X-Requested-With': 'fetch' }
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const html = await resp.text();
      const wrapper = document.createElement('div');
      wrapper.innerHTML = `<div id="stage">${html}</div>`;
      const next = wrapper.firstElementChild;
      if (window.Idiomorph && Idiomorph.morph) Idiomorph.morph(stage, next);
      else stage.innerHTML = html;
      stage.dataset.loaded = '1';
      current = n;
      syncAppData(steps[n], html);
      if (counter) counter.textContent = `шаг ${n + 1} из ${total}`;
      if (label) label.textContent = steps[n] ? `${steps[n].group} · ${steps[n].label}` : '';
      if (jump) jump.value = String(n);
      const url = new URL(location.href);
      url.searchParams.set('step', String(n));
      history.replaceState(null, '', url);
      if (window.htmx) htmx.trigger(app, 'htmx:load'); // app.js: readOffset + syncAnswerForm
      if (window.CommonUI) CommonUI.fitAll();
    } catch (e) {
      errBox.textContent = 'Не удалось загрузить шаг превью: ' + (e.message || e);
      errBox.hidden = false;
    } finally {
      loading = false;
    }
  }

  function togglePanel() {
    panel.classList.toggle('hidden');
  }
  let hideTimer = null;
  function scheduleHide() {
    if (role !== 'tv') return;
    panel.classList.remove('hidden');
    clearTimeout(hideTimer);
    hideTimer = setTimeout(() => panel.classList.add('hidden'), 3000);
  }

  document.addEventListener('click', (e) => {
    if (e.target.closest('[data-step-prev]')) show(current - 1);
    else if (e.target.closest('[data-step-next]')) show(current + 1);
    else if (e.target.closest('[data-panel-toggle]')) togglePanel();
    scheduleHide();
  });
  jump?.addEventListener('change', () => show(Number(jump.value)));
  document.querySelectorAll('input[name=preview-role], #preview-team').forEach((el) => {
    el.addEventListener('change', () => { stage.dataset.loaded = '0'; show(current); });
  });
  document.addEventListener('keydown', (e) => {
    if (e.target.closest('input, select, textarea')) return;
    if (e.key === 'ArrowRight' || e.key === 'PageDown' || (e.key === ' ' && !e.shiftKey)) { e.preventDefault(); show(current + 1); }
    else if (e.key === 'ArrowLeft' || e.key === 'PageUp' || (e.key === ' ' && e.shiftKey)) { e.preventDefault(); show(current - 1); }
    else if (e.key === 'h' || e.key === 'H' || e.key === 'р' || e.key === 'Р') togglePanel();
    else return;
    scheduleHide();
  });
  document.addEventListener('mousemove', scheduleHide);
  // превью ничего не отправляет на сервер
  document.addEventListener('submit', (e) => {
    if (e.target.closest('.preview-page')) e.preventDefault();
  }, true);
  document.addEventListener('click', (e) => {
    const b = e.target.closest('button[type=submit], .mole-form button');
    if (b && b.closest('.preview-page')) e.preventDefault();
  }, true);

  const initial = Number(new URLSearchParams(location.search).get('step'));
  stage.dataset.loaded = '1';
  if (Number.isFinite(initial) && initial > 0 && initial < total) show(initial);
  else if (total) {
    if (counter) counter.textContent = `шаг 1 из ${total}`;
    if (label) label.textContent = `${steps[0].group} · ${steps[0].label}`;
    syncAppData(steps[0], stage.innerHTML);
  }
  if (window.CommonUI) CommonUI.fitAll();
  scheduleHide();
})();
