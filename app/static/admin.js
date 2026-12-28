/* Админка: диалог удаления и подтверждение опасных действий. */
(function () {
  'use strict';
  function openDeleteDialog(id, name) {
    const dialog = document.getElementById('delete-dialog');
    if (!dialog) return;
    const previewBtn = document.querySelector('[data-open-preview]');
  if (previewBtn) previewBtn.addEventListener('click', () => {
    const d = document.getElementById('preview-dialog');
    if (d) d.showModal();
  });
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
        window.location.href = xhr.responseURL || window.location.href;
      } else {
        progress.hidden = true;
        window.location.reload();
      }
    };
    xhr.onerror = () => {
      progress.hidden = true;
      window.location.reload();
    };
    xhr.send(new FormData(form));
  });
  const form = document.getElementById('delete-form');
    const label = document.getElementById('delete-id-label');
    const input = document.getElementById('delete-confirm');
    if (form) form.action = '/admin/events/' + encodeURIComponent(id) + '/delete';
    if (label) label.textContent = name + ' (' + id + ')';
    if (input) { input.value = ''; input.placeholder = id; }
    dialog.showModal();
    if (input) input.focus();
  }
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-delete]');
    if (b) { e.preventDefault(); openDeleteDialog(b.dataset.delete, b.dataset.name || b.dataset.delete); }
    if (e.target.closest('[data-close]')) {
      const d = e.target.closest('dialog');
      if (d) d.close();
    }
  });
  const previewBtn = document.querySelector('[data-open-preview]');
  if (previewBtn) previewBtn.addEventListener('click', () => {
    const d = document.getElementById('preview-dialog');
    if (d) d.showModal();
  });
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
        window.location.href = xhr.responseURL || window.location.href;
      } else {
        progress.hidden = true;
        window.location.reload();
      }
    };
    xhr.onerror = () => {
      progress.hidden = true;
      window.location.reload();
    };
    xhr.send(new FormData(form));
  });
  const form = document.getElementById('delete-form');
  if (form) form.addEventListener('submit', (e) => {
    const id = form.action.split('/').slice(-2, -1)[0];
    const input = document.getElementById('delete-confirm');
    if (input && input.value !== decodeURIComponent(id)) { e.preventDefault(); input.focus(); }
  });
})();
