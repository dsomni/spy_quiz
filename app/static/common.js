/* Общие UI-помощники приложения и резервного HTML (без внешних зависимостей). */
(function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const textOf = (html) => String(html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

  // ---------- подгонка текста: резерв под картинку + бинарный поиск шрифта ----------
  // Текстовые блоки, которые ужимаются; картинки не трогаем — их размер задаёт grid
  // (колонка 45% в широком режиме или зона --img-zone в узком).
  const TEXT_SEL = [
    '.qtext', '.answer', '.accepted', '.comment', '.team-answer', '.team-result',
    '.reveal', '.accusations', 'table.scores', '.recap-head', '.recap-title', '.muted', 'h1', 'h2'
  ].join(',');
  // блоки с фиксированными границами (grid) + текстовые блоки с overflow:hidden:
  // обрезанный текст тоже считается переполнением
  const BOX_SEL = [
    '.qbody', '.review-question', '.answer-box', '.recap-question', '.recap-side', '.recap-grid',
    '.result-teams', '.points-wrap', '.qtext', '.qtext-col', '.accepted', '.comment'
  ].join(',');
  // ступени резерва под картинку (узкий режим): % высоты контейнера (ТВ) или dvh (телефон)
  const IMG_ZONES = [40, 35, 30, 25];

  function fitStage(rootSelector, stageSelector) {
    const root = document.querySelector(rootSelector || 'body');
    if (!root) return;
    const stage = root.querySelector(stageSelector);
    if (!stage) return;
    const isTV = document.body.classList.contains('tv');
    const els = Array.from(stage.querySelectorAll(TEXT_SEL)).filter((el) => !el.closest('.qimg'));
    els.forEach((el) => {
      if (!el.dataset.fitBase) el.dataset.fitBase = getComputedStyle(el).fontSize;
      el.style.fontSize = el.dataset.fitBase;
    });
    const bases = els.map((el) => parseFloat(el.dataset.fitBase) || 16);
    const boxes = Array.from(stage.querySelectorAll(BOX_SEL));
    const hasImg = !!stage.querySelector('.qimg');
    // порог читаемости основного текста: ТВ — max(20px, 2.2% высоты сцены), телефон — 14px;
    // но не больше базового размера (в портретном режиме база уже меньше порога)
    const primaryEl = stage.querySelector('.qtext, .answer');
    const basePrimary = primaryEl ? parseFloat(primaryEl.dataset.fitBase) || 16 : Infinity;
    const minPrimary = Math.min(basePrimary, isTV ? Math.max(20, stage.clientHeight * 0.022) : 14);
    const absMin = isTV ? 10 : 11; // абсолютный минимум для предельно длинных текстов
    function overflow() {
      if (stage.scrollHeight > stage.clientHeight + 1 || stage.scrollWidth > stage.clientWidth + 1) return true;
      for (const el of boxes) {
        if (el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1) return true;
      }
      // телефон со сценой-картинкой: страница длиннее двух экранов — ужимаем текст и зону картинки
      if (!isTV && hasImg && document.documentElement.scrollHeight > window.innerHeight * 2 + 1) return true;
      return false;
    }
    const apply = (scale) => els.forEach((el, j) => { el.style.fontSize = Math.max(absMin, bases[j] * scale) + 'px'; });
    const primarySize = () => {
      const p = stage.querySelector('.qtext, .answer');
      return p ? parseFloat(getComputedStyle(p).fontSize) : Infinity;
    };
    // бинарный поиск масштаба (10 итераций): блоки должны поместиться в свои границы из grid
    function fitOnce() {
      apply(1);
      if (!overflow()) return;
      let lo = 0.04;
      let hi = 1;
      for (let i = 0; i < 10; i++) {
        const mid = (lo + hi) / 2;
        apply(mid);
        if (overflow()) hi = mid;
        else lo = mid;
      }
      apply(lo);
    }
    // портретная проверка/разбор: два блока друг над другом — картинке нужно больше половины
    // блока, чтобы её доля от экрана была заметной; ступени длиннее
    const wideStage = stage.clientWidth / Math.max(1, stage.clientHeight) >= 4 / 3;
    const stacked = isTV && !wideStage && stage.classList.contains("review");
    const zones = !hasImg ? [IMG_ZONES[0]] : stacked ? [66, 60, 55, 50, 45, 40, 35, 30, 25] : IMG_ZONES;
    for (const zone of zones) {
      stage.style.setProperty('--img-zone', String(zone));
      fitOnce();
      if (primarySize() >= minPrimary) break;
    }
  }

  function fitQuestionText(rootSelector) { fitStage(rootSelector, '.stage.question'); }
  function fitReviewText(rootSelector) { fitStage(rootSelector, '.stage.review'); }
  function fitRecapText(rootSelector) { fitStage(rootSelector, '.stage.recap'); }
  function fitAll(rootSelector) {
    fitQuestionText(rootSelector);
    fitReviewText(rootSelector);
    fitRecapText(rootSelector);
  }

  // ---------- картинка на весь экран по тапу/клику (игрок, пульт, превью; ТВ — без интерактива) ----------
  let imgDialog = null;
  function imageDialogEnabled() {
    return !(document.body.classList.contains('tv') && !document.body.classList.contains('preview-doc'));
  }
  function openImage(src, alt) {
    if (!imgDialog) {
      imgDialog = document.createElement('dialog');
      imgDialog.className = 'img-dialog';
      imgDialog.innerHTML = '<img alt=""><button type="button" class="img-close">Закрыть</button>';
      document.body.appendChild(imgDialog);
    }
    const img = imgDialog.querySelector('img');
    img.src = src;
    img.alt = alt || '';
    if (!imgDialog.open) imgDialog.showModal();
  }
  function initImageDialog() {
    if (!imageDialogEnabled() || document.body.dataset.imgDialogBound) return;
    document.body.dataset.imgDialogBound = '1';
    document.addEventListener('click', function (e) {
      if (imgDialog && imgDialog.open && (e.target === imgDialog || e.target.closest('.img-close'))) {
        imgDialog.close();
        return;
      }
      const img = e.target.closest && e.target.closest('.stage .qimg, .host-question .qimg, .review-data .qimg');
      if (img && img.src) openImage(img.currentSrc || img.src, img.alt);
    });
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

  window.CommonUI = { esc, textOf, fitStage, fitQuestionText, fitReviewText, fitRecapText, fitAll, requestWakeLock, openImage, initImageDialog };
  initImageDialog();
})();
