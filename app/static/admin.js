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

  const resetBtn = document.querySelector('[data-open-reset]');
  if (resetBtn) {
    resetBtn.addEventListener('click', () => document.getElementById('reset-dialog')?.showModal());
  }

  const demo = document.querySelector('form[data-confirm-demo]');
  if (demo) {
    demo.addEventListener('submit', (e) => {
      if (!window.confirm('Демо будет пересоздано, ход игры будет сброшен. Продолжить?')) {
        e.preventDefault();
      }
    });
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
