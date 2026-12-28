/* Общие UI-помощники приложения и резервного HTML (без внешних зависимостей). */
(function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const textOf = (html) => String(html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

  function fitQuestionText(rootSelector) {
    const root = document.querySelector(rootSelector || 'body');
    if (!root) return;
    const qbody = root.querySelector('.stage.question .qbody');
    const qtext = root.querySelector('.stage.question .qtext');
    if (!qbody || !qtext) return;
    qtext.style.fontSize = '';
    let size = parseFloat(getComputedStyle(qtext).fontSize);
    const min = 24;
    for (let i = 0; i < 20 && qbody.scrollHeight > qbody.clientHeight + 1 && size > min; i++) {
      size = Math.max(min, size * 0.92);
      qtext.style.fontSize = size + 'px';
    }
  }

  function fitReviewText(rootSelector) {
    const root = document.querySelector(rootSelector || 'body');
    if (!root) return;
    const stage = root.querySelector('.stage.review');
    if (!stage) return;
    const qtext = stage.querySelector('.qtext');
    const box = stage.querySelector('.answer-box');
    if (!qtext || !box) return;
    const els = Array.from(box.querySelectorAll('h2, .answer, .accepted, .comment'));
    qtext.style.fontSize = '';
    els.forEach((el) => { el.style.fontSize = ''; });
    const qtextBase = parseFloat(getComputedStyle(qtext).fontSize);
    const bases = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
    let scale = 1;
    for (let i = 0; i < 20; i++) {
      qtext.style.fontSize = qtextBase * scale + 'px';
      els.forEach((el, j) => { el.style.fontSize = bases[j] * scale + 'px'; });
      if (qtext.scrollHeight <= box.clientHeight + 1 && box.scrollHeight <= box.clientHeight + 1) break;
      if (scale <= 0.4) break;
      scale *= 0.92;
    }
  }

  function fitRecapText(rootSelector) {
    const root = document.querySelector(rootSelector || 'body');
    if (!root) return;
    const item = root.querySelector('.stage.recap .recap-item');
    if (!item) return;
    const stage = item.closest('.stage');
    const title = stage && stage.querySelector('h1');
    if (!stage || !title) return;
    const cs = getComputedStyle(stage);
    const ts = getComputedStyle(title);
    const titleOuter = title.offsetHeight + (parseFloat(ts.marginTop) || 0) + (parseFloat(ts.marginBottom) || 0);
    const avail = stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)
      - titleOuter - (parseFloat(cs.rowGap) || 0);
    const els = Array.from(item.querySelectorAll('.qhead, .answer-box h2, .answer, .comment, .result, .reveal, .accusations, .muted'));
    els.forEach((el) => { el.style.fontSize = ''; });
    const bases = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
    let scale = 1;
    for (let i = 0; i < 20; i++) {
      els.forEach((el, j) => { el.style.fontSize = bases[j] * scale + 'px'; });
      if (item.scrollHeight <= avail + 1) break;
      if (scale <= 0.35) break;
      scale *= 0.92;
    }
  }

  async function requestWakeLock() {
    try {
      if (!('wakeLock' in navigator)) return;
      await navigator.wakeLock.request('screen');
    } catch (e) {
      /* не критично */
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') requestWakeLock();
  });

  window.CommonUI = { esc, textOf, fitQuestionText, fitReviewText, fitRecapText, requestWakeLock };
})();
