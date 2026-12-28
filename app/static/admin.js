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
  const form = document.getElementById('delete-form');
  if (form) form.addEventListener('submit', (e) => {
    const id = form.action.split('/').slice(-2, -1)[0];
    const input = document.getElementById('delete-confirm');
    if (input && input.value !== decodeURIComponent(id)) { e.preventDefault(); input.focus(); }
  });
})();
