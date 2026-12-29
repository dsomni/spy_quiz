/* Админка: диалоги, загрузка с прогрессом и подтверждение опасных действий. */
(function () {
  'use strict';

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

  const confirmDialog = document.getElementById('confirm-dialog');
  const confirmForm = document.getElementById('confirm-form');
  const confirmText = document.getElementById('confirm-text');
  const confirmId = document.getElementById('confirm-id');
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-confirm]');
    if (!b) return;
    e.preventDefault();
    if (confirmForm) confirmForm.action = b.dataset.action;
    if (confirmText) confirmText.textContent = b.dataset.confirm;
    if (confirmId) confirmId.value = b.dataset.id || '';
    confirmDialog?.showModal();
  });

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
