/* Админка: диалоги, загрузка с прогрессом и подтверждение опасных действий. */
(function () {
  'use strict';
  // Смещение часового пояса браузера для полей срока (минуты назад относительно UTC).
  const tz = document.querySelector('input[name="tz_offset_min"]');
  if (tz) tz.value = new Date().getTimezoneOffset();

  function openDeleteDialog(id, name) {
    const dialog = document.getElementById('delete-dialog');
    if (!dialog) return;
    const form = document.getElementById('delete-form');
    const label = document.getElementById('delete-id-label');
    const input = document.getElementById('delete-confirm');
    if (form) form.action = '/admin/events/' + encodeURIComponent(id) + '/delete';
    if (label) label.textContent = name + ' (' + id + ')';
    if (input) {
      input.value = '';
      input.placeholder = id;
    }
    dialog.showModal();
    if (input) input.focus();
  }

  const previewBtn = document.querySelector('[data-open-preview]');
  if (previewBtn) {
    previewBtn.addEventListener('click', () => {
      const d = document.getElementById('preview-dialog');
      if (d) d.showModal();
    });
  }

  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-delete]');
    if (b) {
      e.preventDefault();
      openDeleteDialog(b.dataset.delete, b.dataset.name || b.dataset.delete);
      return;
    }
    if (e.target.closest('[data-close]')) {
      const d = e.target.closest('dialog');
      if (d) d.close();
    }
  });

  // Загрузка файлов: XHR даёт прогресс, а ответ 303 подставляется в текущий
  // документ, чтобы flash-сообщение из сессии не терялось при отдельном переходе.
  document.addEventListener('submit', (e) => {
    const form = e.target.closest('form[data-upload]');
    if (!form) return;
    e.preventDefault();
    const progress = form.querySelector('.upload-progress');
    const xhr = new XMLHttpRequest();
    xhr.open(form.method || 'post', form.action);
    xhr.upload.onprogress = (ev) => {
      if (progress && ev.lengthComputable) {
        progress.hidden = false;
        progress.value = Math.round((ev.loaded / ev.total) * 100);
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 400) {
        const html = xhr.responseText;
        history.replaceState(null, '', xhr.responseURL || window.location.href);
        document.open();
        document.write(html);
        document.close();
      } else {
        if (progress) progress.hidden = true;
        window.location.reload();
      }
    };
    xhr.onerror = () => {
      if (progress) progress.hidden = true;
      window.location.reload();
    };
    xhr.send(new FormData(form));
  });

  const deleteForm = document.getElementById('delete-form');
  if (deleteForm) {
    deleteForm.addEventListener('submit', (e) => {
      const id = deleteForm.action.split('/').slice(-2, -1)[0];
      const input = document.getElementById('delete-confirm');
      if (input && input.value !== decodeURIComponent(id)) {
        e.preventDefault();
        input.focus();
      }
    });
  }
})();
