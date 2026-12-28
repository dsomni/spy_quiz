/* ЧГК с кротами: таймер по дедлайну сервера, 304 без перерисовки, morph без потери состояния полей,
   автоотправка ответа капитана в конце окна. */
(function () {
  'use strict';

  const app = () => document.getElementById('app');
  let offset = 0; // серверное время − локальное, секунды
  let submittedAt = 0;

  if (window.htmx) {
    htmx.config.defaultSettleDelay = 0; // morph не нуждается в задержке на CSS-переходы
  }

  // 304 Not Modified: ничего не меняем (иначе htmx подставил бы пустой ответ)
  document.body.addEventListener('htmx:beforeSwap', function (e) {
    if (e.detail.xhr && e.detail.xhr.status === 304) {
      e.detail.shouldSwap = false;
      e.detail.isError = false;
    }
  });

  // Morph: поля ввода внутри #app не трогаем — выбор в <select> и набранный текст переживают опрос.
  if (window.Idiomorph && Idiomorph.morph) {
    const origMorph = Idiomorph.morph;
    const noop = function () {};
    Idiomorph.morph = function (target, content, config) {
      // idiomorph не ищет пару за предком активного элемента: после клика по кнопке внутри
      // удаляемого блока (например «Отклонить») формы сдвигались. Фокус с кнопки снимаем.
      const active = document.activeElement;
      if (active && active.tagName === 'BUTTON' && active.closest && active.closest('#app') === target) {
        active.blur();
      }
      const user = (config && config.callbacks) || {};
      const userBefore = user.beforeNodeMorphed;
      // Не трогаем только то, что пользователь редактирует прямо сейчас (сфокусированный элемент),
      // и элементы с data-keep (выбор в <select> формы крота переживает опрос). Остальные поля и
      // списки обновляются с сервера — иначе после «Разбросать случайно» списки показывают старое.
      const keepControl = function (oldNode) {
        if (!(oldNode instanceof Element) || !oldNode.closest('#app')) return true;
        if (oldNode.hasAttribute('data-keep')) return false;
        return oldNode !== document.activeElement;
      };
      const callbacks = Object.assign(
        {
          beforeNodeAdded: noop,
          afterNodeAdded: noop,
          afterNodeMorphed: noop,
          beforeNodeRemoved: noop,
          afterNodeRemoved: noop,
          beforeAttributeUpdated: noop,
        },
        user,
        {
          beforeNodeMorphed: function (oldNode, newNode) {
            if (userBefore && userBefore(oldNode, newNode) === false) return false;
            return keepControl(oldNode);
          },
        }
      );
      return origMorph(
        target,
        content,
        Object.assign({}, config, { ignoreActiveValue: true, callbacks })
      );
    };
  }

  function readOffset() {
    const a = app();
    if (a && a.dataset.serverTime) {
      offset = parseFloat(a.dataset.serverTime) - Date.now() / 1000;
    }
    syncAnswerForm();
  }

  let lastQuestion = null;
  let lastCaptain = null;

  function syncAnswerForm() {
    const form = document.getElementById('answer-form');
    const a = app();
    if (!form || !a) return;
    const phase = a.dataset.phase;
    const captain = a.dataset.captain === '1';
    form.hidden = !(captain && (phase === 'Q_DISCUSS' || phase === 'Q_ANSWER'));
    const question = a.dataset.question || '';
    // новый вопрос или новый капитан: берём серверный черновик команды, старый текст не «едет» дальше
    if (question && (question !== lastQuestion || captain !== lastCaptain)) {
      lastQuestion = question;
      lastCaptain = captain;
      const field = form.querySelector('textarea');
      const draft = a.dataset.draft || '';
      if (field && field.value !== draft) field.value = draft;
      const st = document.getElementById('answer-status');
      if (st) st.textContent = '';
    }
  }

  function tick() {
    const now = Date.now() / 1000 + offset;
    document.querySelectorAll('.timer').forEach((el) => {
      const deadline = parseFloat(el.dataset.deadline);
      const total = parseFloat(el.dataset.total || '10');
      const paused = el.dataset.paused === '1';
      let left = paused ? parseFloat(el.dataset.left || '0') : deadline - now;
      if (Number.isNaN(left)) left = 0;
      left = Math.max(0, left);
      const secs = Math.ceil(left);
      const num = el.querySelector('.timer-num');
      const fill = el.querySelector('.timer-fill');
      if (num && num.textContent !== String(secs)) num.textContent = secs;
      if (fill) fill.style.width = Math.min(1, left / total) * 100 + '%';
      el.classList.toggle('red', left <= 10);
      if (!paused && left <= 0.3 && el.dataset.phase !== 'done') { // чуть до дедлайна, один раз
        el.dataset.phase = 'done';
        autoSubmit();
      }
    });
  }

  function autoSubmit() {
    const form = document.getElementById('answer-form');
    if (!form || form.hidden) return;
    const text = form.querySelector('textarea').value.trim();
    if (!text) return;
    const a = app();
    const phase = a && a.dataset.phase;
    if (phase !== 'Q_ANSWER' && phase !== 'Q_DISCUSS') return;
    if (Date.now() - submittedAt < 1500) return;
    submittedAt = Date.now();
    form.requestSubmit();
  }

  // Длинный вопрос на ТВ не должен обрезаться: уменьшаем шрифт текста, пока он не влезет
  // в оставшуюся высоту .qbody (картинка при этом ужата flex-ом). Минимум — 24 px.
  function fitQuestionText() {
    if (!document.body.classList.contains('tv')) return;
    const qbody = document.querySelector('.stage.question .qbody');
    const qtext = document.querySelector('.stage.question .qtext');
    if (!qbody || !qtext) return;
    qtext.style.fontSize = '';
    let size = parseFloat(getComputedStyle(qtext).fontSize);
    const min = 24;
    for (let i = 0; i < 20 && qbody.scrollHeight > qbody.clientHeight + 1 && size > min; i++) {
      size = Math.max(min, size * 0.92);
      qtext.style.fontSize = size + 'px';
    }
  }

  // Длинный вопрос и эталон на ТВ не должны обрезаться: уменьшаем шрифт текстовых блоков
  // REVIEW, пока вопрос и answer-box не влезут в свою.grid-строку.
  function fitReviewText() {
    if (!document.body.classList.contains('tv')) return;
    const stage = document.querySelector('.stage.review');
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

  // Длинный разбор на ТВ не должен обрезаться: уменьшаем шрифт текстовых блоков recap-статьи,
  // пока она не влезет в высоту под заголовком.
  function fitRecapText() {
    if (!document.body.classList.contains('tv')) return;
    const item = document.querySelector('.stage.recap .recap-item');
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

  function afterSwap(e) {
    const t = e.target;
    if (!t || t.id !== 'app') return;
    readOffset();
    tick(); // синхронно, до отрисовки кадра: цифры таймера сразу корректны
    fitQuestionText();
    fitReviewText();
    fitRecapText();
    const st = document.getElementById('answer-status');
    if (st) st.textContent = '';
  }

  document.body.addEventListener('htmx:afterSwap', afterSwap);
  document.body.addEventListener('htmx:load', afterSwap); // morph-расширение шлёт htmx:load, а не afterSwap
  document.body.addEventListener('htmx:afterRequest', function (e) {
    if (e.detail.elt && e.detail.elt.id === 'answer-form') {
      const st = document.getElementById('answer-status');
      if (st && !e.detail.successful) st.textContent = 'Не отправлено';
    }
  });

  // Экранная клавиатура на телефонах: прижимаем форму ответа к видимой нижней границе
  function keyboardOffset() {
    const vv = window.visualViewport;
    const kb = vv ? Math.max(0, window.innerHeight - vv.height - (vv.offsetTop || 0)) : 0;
    document.documentElement.style.setProperty('--keyboard', kb + 'px');
  }
  if (window.visualViewport) {
    visualViewport.addEventListener('resize', keyboardOffset);
    visualViewport.addEventListener('scroll', keyboardOffset);
  }

  // Screen Wake Lock: экран ТВ/телефона не гаснет, пока открыта страница. Отсутствие API и ошибки
  // (например, разряженная батарея) молча игнорируем; после возврата вкладки запрос повторяем.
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
  requestWakeLock();

  window.addEventListener('resize', () => { fitQuestionText(); fitReviewText(); fitRecapText(); });
  window.addEventListener('DOMContentLoaded', () => {
    readOffset();
    tick();
    fitQuestionText();
    fitReviewText();
    fitRecapText();
    setInterval(tick, 250);
  });
})();
