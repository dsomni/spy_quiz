/* Таймер по data-deadline со смещением часов сервера; автоотправка ответа капитана; поле не перерисовывается. */
(function () {
  let offset = 0;
  let app = null;

  function readOffset() {
    app = document.getElementById('app');
    if (app && app.dataset.serverTime) offset = parseFloat(app.dataset.serverTime) - Date.now() / 1000;
    syncAnswerForm();
  }

  function syncAnswerForm() {
    const form = document.getElementById('answer-form');
    if (!form || !app) return;
    const phase = app.dataset.phase;
    form.hidden = !(app.dataset.captain === '1' && (phase === 'Q_DISCUSS' || phase === 'Q_ANSWER'));
  }

  function tick() {
    const now = Date.now() / 1000 + offset;
    document.querySelectorAll('.timer').forEach((el) => {
      const deadline = parseFloat(el.dataset.deadline);
      const total = parseFloat(el.dataset.total || '10');
      const paused = el.dataset.paused === '1';
      let left = paused ? parseFloat(el.dataset.left || '0') : deadline - now;
      left = Math.max(0, left);
      const secs = Math.ceil(left);
      el.querySelector('.timer-num').textContent = secs;
      el.querySelector('.timer-fill').style.width = (Math.min(1, left / total) * 100) + '%';
      el.classList.toggle('red', left <= 10);
      if (!paused && left <= 0 && el.dataset.phase !== 'done') {
        el.dataset.phase = 'done';
        autoSubmit();
      }
    });
  }

  let submittedAt = 0;
  function autoSubmit() {
    const form = document.getElementById('answer-form');
    if (!form || form.hidden) return;
    const text = form.querySelector('textarea').value.trim();
    if (!text) return;
    const phase = app && app.dataset.phase;
    if (phase !== 'Q_ANSWER' && phase !== 'Q_DISCUSS') return;
    if (Date.now() - submittedAt < 1500) return;
    submittedAt = Date.now();
    form.requestSubmit();
  }

  document.body.addEventListener('htmx:afterSwap', function (e) {
    if (e.target && e.target.id === 'app') {
      readOffset();
      tick(); // сразу, до отрисовки: иначе на кадр виден «--» и таймер «мигает»
      const st = document.getElementById('answer-status');
      if (st) st.textContent = '';
    }
  });
  document.body.addEventListener('htmx:afterRequest', function (e) {
    if (e.detail.elt.id === 'answer-form') {
      const st = document.getElementById('answer-status');
      if (st) st.textContent = e.detail.successful ? 'Сохранено' : 'Не отправлено';
    }
  });
  window.addEventListener('DOMContentLoaded', () => { readOffset(); tick(); setInterval(tick, 250); });
})();
