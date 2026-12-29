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
      const userAfter = user.afterNodeMorphed;
      let selectValue = null; // выбор в <select> переживает morph: options обновляются, value возвращается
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
            if (oldNode instanceof HTMLSelectElement && oldNode.closest('#app')) {
              selectValue = oldNode.value; // список подозреваемых обновляется с сервера, выбор сохраняем
            }
            return keepControl(oldNode);
          },
          afterNodeMorphed: function (oldNode, newNode) {
            if (userAfter) userAfter(oldNode, newNode);
            if (oldNode instanceof HTMLSelectElement && selectValue !== null) {
              // сервер сам задаёт selected (ростер, команды) — его выбор важнее; возвращаем
              // сохранённое только селекторам без selected (форма крота)
              const serverChosen = oldNode.querySelector("option[selected]");
              if (!serverChosen && Array.prototype.some.call(oldNode.options, (o) => o.value === selectValue)) {
                oldNode.value = selectValue;
              }
              selectValue = null;
            }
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

  function afterSwap(e) {
    const t = e.target;
    if (!t || t.id !== 'app') return;
    readOffset();
    tick(); // синхронно, до отрисовки кадра: цифры таймера сразу корректны
    CommonUI.fitQuestionText();
    CommonUI.fitReviewText();
    CommonUI.fitRecapText();
    const st = document.getElementById('answer-status');
    if (st) st.textContent = '';
  }

  document.body.addEventListener('htmx:load', afterSwap); // morph-расширение шлёт htmx:load, а не afterSwap
  document.body.addEventListener('htmx:afterRequest', function (e) {
    if (e.detail.elt && e.detail.elt.id === 'answer-form') {
      const st = document.getElementById('answer-status');
      if (st && !e.detail.successful) st.textContent = 'Не отправлено';
    }
    handleError(e);
  });

  // Ошибки сети/сессии не должны проходить молча: баннер сверху с кнопкой «Обновить».
  let banner = null;
  function showBanner(text, reload, kind) {
    if (!banner) {
      banner = document.createElement('div');
      banner.className = 'app-banner';
      banner.setAttribute('role', 'alert');
      banner.innerHTML = '<span class="app-banner-text"></span>';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn btn-secondary';
      btn.textContent = 'Обновить';
      btn.addEventListener('click', function () { window.location.reload(); });
      banner.appendChild(btn);
      document.body.appendChild(banner);
    }
    banner.querySelector('.app-banner-text').textContent = text;
    banner.classList.toggle('warn', kind === 'warn');
    banner.classList.toggle('reload', !!reload);
    banner.hidden = false;
  }
  function hideBanner() {
    if (banner) banner.hidden = true;
  }
  function handleError(e) {
    const elt = e.detail.elt;
    const xhr = e.detail.xhr;
    if (e.detail.successful) {
      // опрос восстановился после ошибки связи — убираем баннер (кроме CSRF: нужно обновить страницу)
      if (elt && elt.id === 'app' && banner && !banner.classList.contains('reload')) hideBanner();
      return;
    }
    if (!elt || !elt.closest('#app') && elt.id !== 'app' && elt.id !== 'answer-form') return;
    const status = xhr ? xhr.status : 0;
    const body = xhr ? String(xhr.responseText || '') : '';
    const isPoll = elt.id === 'app';
    if (status === 403 && /CSRF/i.test(body)) {
      showBanner('Сессия обновилась — обновите страницу', true);
      return;
    }
    if (status === 401 || (isPoll && status === 403)) {
      showBanner('Нужно войти заново', true, 'warn');
      return;
    }
    if (status === 0 || status >= 500 || (isPoll && status === 404)) {
      showBanner('Нет связи с сервером. Проверьте соединение и обновите страницу', false, 'warn');
    }
  }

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

  // Картинка проверки/разбора/вопроса: тап открывает её на весь экран в <dialog>
  let imgDialog = null;
  function openImage(src, alt) {
    if (!imgDialog) {
      imgDialog = document.createElement('dialog');
      imgDialog.className = 'img-dialog';
      imgDialog.innerHTML = '<img alt=""><button type="button" class="img-close">Закрыть</button>';
      imgDialog.addEventListener('click', function (e) {
        if (e.target === imgDialog || e.target.closest('.img-close')) imgDialog.close();
      });
      document.body.appendChild(imgDialog);
    }
    const img = imgDialog.querySelector('img');
    img.src = src;
    img.alt = alt || '';
    if (!imgDialog.open) imgDialog.showModal();
  }
  document.body.addEventListener('click', function (e) {
    const img = e.target.closest('.stage.review .qimg, .stage.recap .qimg, .stage.question .qimg, .host-question .qimg');
    if (img && img.src) openImage(img.currentSrc || img.src, img.alt);
  });

  CommonUI.requestWakeLock();

  window.addEventListener('resize', () => { CommonUI.fitQuestionText(); CommonUI.fitReviewText(); CommonUI.fitRecapText(); });
  window.addEventListener('DOMContentLoaded', () => {
    readOffset();
    tick();
    CommonUI.fitQuestionText();
    CommonUI.fitReviewText();
    CommonUI.fitRecapText();
    setInterval(tick, 250);
  });
})();
