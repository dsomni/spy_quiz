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

  function fit() {
    const scale = wrap.clientWidth / 1920;
    frame.style.transform = 'scale(' + scale + ')';
  }

  btn.addEventListener('click', async () => {
    if (status) status.textContent = 'Готовим превью…';
    section.hidden = false;
    const body = new FormData(form);
    body.append('_csrf', form.querySelector('[name="_csrf"]').value);
    try {
      const resp = await fetch(form.dataset.previewUrl, {
        method: 'POST', body, headers: { 'X-Requested-With': 'fetch' }
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const html = await resp.text();
      frame.srcdoc = html;
      if (status) status.textContent = '';
      fit();
    } catch (e) {
      if (status) status.textContent = 'Не удалось построить превью';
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
