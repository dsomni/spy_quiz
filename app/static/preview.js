/* Безопасное превью: панель шагов — оверлей поверх экрана, раскладку сцены не меняет.
   Шаг = весь #app (тот же шаблон, что в реальной игре), морфится через Idiomorph. */
(function () {
  'use strict';
  const overlay = document.getElementById('preview-overlay');
  if (!overlay) return;
  const body = document.body;
  const eventId = overlay.dataset.event;
  const role = overlay.dataset.role;
  const isTV = role === 'tv';
  let steps = [];
  try { steps = JSON.parse(overlay.dataset.steps || '[]'); } catch (e) { steps = []; }
  const total = steps.length;
  const panel = document.getElementById('preview-panel');
  const counter = document.getElementById('preview-counter');
  const sheet = document.getElementById('preview-sheet');
  const backdrop = document.getElementById('preview-backdrop');
  const sheetOpenBtn = panel.querySelector('[data-sheet-open]');
  const stepButtons = [...sheet.querySelectorAll('.preview-step')];
  let current = 0;
  let loading = false;
  let idleTimer = null;
  let off = false; // полностью скрыта (H / «Скрыть панель»)

  const app = () => document.getElementById('app');

  function params() {
    const p = new URLSearchParams();
    if (role === 'player') {
      p.set('captain', document.querySelector('input[name=preview-role]:checked')?.value === 'captain' ? '1' : '0');
      p.set('team', document.getElementById('preview-team')?.value || '1');
      p.set('login', overlay.dataset.login || '');
    }
    return p;
  }

  // панель не должна перекрывать форму ответа капитана: её высота — в CSS-переменной
  function updateFormOffset() {
    const f = document.getElementById('answer-form');
    const h = f && !f.hidden ? Math.ceil(f.getBoundingClientRect().height) : 0;
    overlay.style.setProperty('--answer-h', h + 'px');
  }

  function setCurrent(n) {
    current = n;
    if (counter) counter.textContent = `шаг ${n + 1} из ${total}`;
    stepButtons.forEach((b) => b.classList.toggle('active', Number(b.dataset.step) === n));
    const url = new URL(location.href);
    url.searchParams.set('step', String(n));
    history.replaceState(null, '', url);
  }

  async function show(n, force = false) {
    if (loading || !total) return;
    n = Math.max(0, Math.min(total - 1, n));
    if (!force && n === current && app()?.dataset.previewLoaded === '1') return;
    loading = true;
    try {
      const resp = await fetch(`/admin/events/${eventId}/preview/${role}/frag?step=${n}&${params()}`, {
        headers: { 'X-Requested-With': 'fetch' }
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const html = await resp.text();
      const wrapper = document.createElement('div');
      wrapper.innerHTML = html.trim();
      const next = wrapper.firstElementChild;
      const target = app();
      if (!next || !target) throw new Error('пустой шаг');
      if (window.Idiomorph && Idiomorph.morph) Idiomorph.morph(target, next);
      else target.replaceWith(next);
      app().dataset.previewLoaded = '1';
      setCurrent(n);
      if (window.htmx) htmx.trigger(app(), 'htmx:load'); // app.js: readOffset + syncAnswerForm + fitAll
      if (window.CommonUI) CommonUI.fitAll();
      updateFormOffset();
    } catch (e) {
      console.error('превью: шаг не загружен', e);
    } finally {
      loading = false;
    }
  }

  // ---------- видимость панели: 3 с бездействия → почти прозрачная (ТВ: скрыта), H — полностью ----------
  function wake() {
    if (off) return;
    panel.classList.remove('dim', 'hidden');
    schedule();
  }
  function schedule() {
    clearTimeout(idleTimer);
    if (off) return;
    idleTimer = setTimeout(() => panel.classList.add(isTV ? 'hidden' : 'dim'), 3000);
  }
  function toggleOff() {
    off = !off;
    panel.classList.toggle('off', off);
    if (off) closeSheet(); else wake();
  }

  // ---------- лист «⋯» ----------
  function openSheet() {
    sheet.hidden = false;
    backdrop.hidden = false;
    sheetOpenBtn.setAttribute('aria-expanded', 'true');
  }
  function closeSheet() {
    sheet.hidden = true;
    backdrop.hidden = true;
    sheetOpenBtn.setAttribute('aria-expanded', 'false');
  }

  document.addEventListener('click', (e) => {
    const t = e.target;
    if (t.closest('[data-step-prev]')) show(current - 1);
    else if (t.closest('[data-step-next]')) show(current + 1);
    else if (t.closest('[data-sheet-open]')) { openSheet(); clearTimeout(idleTimer); panel.classList.remove('dim', 'hidden'); return; }
    else if (t.closest('[data-sheet-close]') || t === backdrop) closeSheet();
    else if (t.closest('[data-panel-hide]')) { closeSheet(); toggleOff(); return; }
    else if (t.closest('.preview-step')) { closeSheet(); show(Number(t.closest('.preview-step').dataset.step)); }
    else if (t.closest('#preview-panel') || t.closest('#preview-sheet')) return;
    else if (t.closest('#app') && off && !t.closest('a, button, input, select, textarea')) toggleOff(); // тап по сцене возвращает скрытую панель
    wake();
  });
  document.querySelectorAll('input[name=preview-role], #preview-team').forEach((el) => {
    el.addEventListener('change', () => show(current, true)); // та же сцена, другой игрок/команда
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !sheet.hidden) { closeSheet(); return; }
    if (e.target.closest('input, select, textarea') || e.target.closest('#preview-sheet')) return;
    if (e.key === 'ArrowRight' || e.key === 'PageDown' || (e.key === ' ' && !e.shiftKey)) { e.preventDefault(); show(current + 1); }
    else if (e.key === 'ArrowLeft' || e.key === 'PageUp' || (e.key === ' ' && e.shiftKey)) { e.preventDefault(); show(current - 1); }
    else if (e.key === 'h' || e.key === 'H' || e.key === 'р' || e.key === 'Р') { toggleOff(); return; }
    else return;
    wake();
  });
  document.addEventListener('mousemove', wake);
  document.addEventListener('touchstart', wake, { passive: true });

  // свайп по сцене листает шаги; вертикальная прокрутка не трогается
  let touch = null;
  document.addEventListener('touchstart', (e) => {
    const t = e.changedTouches[0];
    touch = { x: t.clientX, y: t.clientY, at: Date.now(), onUI: !!(e.target.closest('#preview-panel, #preview-sheet') || e.target.closest('input, select, textarea')) };
  }, { passive: true });
  document.addEventListener('touchend', (e) => {
    if (!touch || touch.onUI) { touch = null; return; }
    const t = e.changedTouches[0];
    const dx = t.clientX - touch.x;
    const dy = t.clientY - touch.y;
    const dt = Date.now() - touch.at;
    touch = null;
    if (Math.abs(dx) >= 60 && Math.abs(dy) <= 50 && dt < 700 && e.target.closest('#app')) show(current + (dx < 0 ? 1 : -1));
  }, { passive: true });

  // превью ничего не отправляет: форма ответа и формы сцены перехватываем, «Выйти» в шапке — настоящий
  document.addEventListener('submit', (e) => {
    const f = e.target;
    if (f.id === 'answer-form' || f.closest('#app .stage')) e.preventDefault();
  }, true);

  window.addEventListener('resize', updateFormOffset);
  window.visualViewport?.addEventListener('resize', updateFormOffset);

  const query = new URLSearchParams(location.search);
  // ?captain=1&team=2 — начальное состояние переключателей (игрок)
  if (query.get('captain') === '1') {
    const r = document.querySelector('input[name=preview-role][value=captain]');
    if (r) r.checked = true;
  }
  if (query.get('team') && document.getElementById('preview-team')) {
    document.getElementById('preview-team').value = query.get('team');
  }
  if (query.get('login')) overlay.dataset.login = query.get('login');
  const initial = Number(query.get('step'));
  const a = app();
  if (a) a.dataset.previewLoaded = '1';
  if (Number.isFinite(initial) && initial > 0 && initial < total) show(initial);
  else setCurrent(0);
  if (window.CommonUI) CommonUI.fitAll();
  updateFormOffset();
  wake();
})();
