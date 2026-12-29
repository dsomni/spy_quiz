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

  function fitStage(rootSelector, stageSelector) {
    const root = document.querySelector(rootSelector || 'body');
    if (!root) return;
    const stage = root.querySelector(stageSelector);
    if (!stage) return;
    const selectors = [
      '.qtext', '.answer', '.accepted', '.comment', '.team-answer', '.team-result',
      '.reveal', '.accusations', 'table.scores', '.recap-head', '.recap-title', '.muted'
    ].join(',');
    const els = Array.from(stage.querySelectorAll(selectors));
    els.forEach((el) => { el.style.fontSize = ''; });
    const bases = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
    const boxes = Array.from(stage.querySelectorAll(
      '.review-question, .answer-box, .recap-question, .recap-side, .recap-grid, .result-teams, .points-wrap'
    ));
    const imgs = Array.from(stage.querySelectorAll('img'));
    function overflow() {
      if (stage.scrollHeight > stage.clientHeight + 1 || stage.scrollWidth > stage.clientWidth + 1) return true;
      for (const el of boxes) {
        if (el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1) return true;
      }
      return false;
    }
    let scale = 1;
    // предельно длинный текст (до 4000 символов в вопросе) ужимается сильнее обычного
    for (let i = 0; i < 32 && overflow() && scale > 0.12; i++) {
      scale *= 0.92;
      els.forEach((el, j) => { el.style.fontSize = bases[j] * scale + 'px'; });
    }
    if (overflow()) {
      let max = 100;
      for (let i = 0; i < 8 && overflow() && max >= 20; i++) {
        max -= 10;
        imgs.forEach((img) => { img.style.maxHeight = max + '%'; });
      }
    }
    imgs.forEach((img) => {
      if (img.dataset.fitBound) return;
      img.dataset.fitBound = '1';
      img.addEventListener('load', () => fitStage(rootSelector, stageSelector), { once: true });
    });
  }

  function fitReviewText(rootSelector) { fitStage(rootSelector, '.stage.review'); }
  function fitRecapText(rootSelector) { fitStage(rootSelector, '.stage.recap'); }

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

  window.CommonUI = { esc, textOf, fitQuestionText, fitStage, fitReviewText, fitRecapText, requestWakeLock };
})();
