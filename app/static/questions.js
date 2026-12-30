/* Форма вопроса: превью 1920×1080 в iframe, масштабирование до ширины контейнера. */
(function () {
  'use strict';
  const form = document.getElementById('question-form');
  const btn = document.getElementById('preview-btn');
  const section = document.getElementById('preview-section');
  const frame = document.getElementById('preview-frame');
  const wrap = document.getElementById('tv-preview');
  const status = document.getElementById('preview-status');
  if (!form || !btn || !frame || !wrap) return;
  const MAX_IMAGE_BYTES = 5 * 1024 * 1024; // как intake.MAX_IMAGE_BYTES на сервере
  const LONG_TEXT_WITH_IMAGE = 600; // символов текста вопроса, после которого картинка усложняет чтение
  const hint = document.getElementById('long-text-hint');
  const mdField = form.querySelector('[name="question_md"]');
  const imageField = form.querySelector('[name="question_image"]');

  function updateLongTextHint() {
    if (!hint || !mdField || !imageField) return;
    const hasImage = imageField.files && imageField.files.length > 0;
    hint.hidden = !(hasImage && mdField.value.length > LONG_TEXT_WITH_IMAGE);
  }
  if (mdField) mdField.addEventListener('input', updateLongTextHint);
  if (imageField) imageField.addEventListener('change', updateLongTextHint);
  updateLongTextHint();

  function fit() {
    const scale = wrap.clientWidth / 1920;
    frame.style.transform = 'scale(' + scale + ')';
  }

  // Причина ошибки сервера: JSON {"detail": …} или HTML-фрагмент <p class="error">…</p>
  async function failureReason(resp) {
    try {
      const text = await resp.text();
      const m = text.match(/"detail"\s*:\s*"([^"]+)"/);
      const plain = (m ? m[1] : text.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
      return plain || ('HTTP ' + resp.status);
    } catch (e) {
      return 'HTTP ' + resp.status;
    }
  }

  btn.addEventListener('click', async () => {
    if (status) status.textContent = 'Готовим превью…';
    section.hidden = false;
    // Слишком большая картинка не отправляется на сервер: на телефоне такой запрос
    // обрывается без понятной причины, поэтому говорим сразу.
    for (const input of form.querySelectorAll('input[type=file]')) {
      const file = input.files && input.files[0];
      if (file && file.size > MAX_IMAGE_BYTES) {
        if (status) status.textContent = 'Превью не построено: картинка больше 5 МБ (' + file.name + ')';
        return;
      }
    }
    const body = new FormData(form);
    body.append('_csrf', form.querySelector('[name="_csrf"]').value);
    try {
      const resp = await fetch(form.dataset.previewUrl, {
        method: 'POST', body, headers: { 'X-Requested-With': 'fetch' }
      });
      if (!resp.ok) throw new Error(await failureReason(resp));
      const html = await resp.text();
      frame.srcdoc = html;
      if (status) status.textContent = '';
      fit();
    } catch (e) {
      if (status) status.textContent = 'Превью не построено: ' + (e.message || 'нет связи с сервером');
    }
  });

  document.querySelectorAll('[data-preview-view]').forEach((b) => {
    b.addEventListener('click', () => {
      const view = b.dataset.previewView;
      frame.contentWindow.postMessage({ spyquizPreview: view }, '*');
    });
  });

  window.addEventListener('resize', fit);
  fit();
})();
