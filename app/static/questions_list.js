/* Список вопросов: удаление через <dialog> (без confirm()). */
(function () {
  'use strict';
  const dialog = document.getElementById('delete-dialog');
  const form = document.getElementById('delete-form');
  const text = document.getElementById('delete-text');
  if (!dialog || !form) return;
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-delete-question]');
    if (b) {
      const idx = b.dataset.deleteQuestion;
      form.action = '/e/' + form.dataset.event + '/questions/' + encodeURIComponent(idx) + '/delete';
      text.textContent = 'Вопрос №' + idx + ' будет удалён вместе с картинками. Действие необратимо.';
      dialog.showModal();
      return;
    }
    if (e.target.closest('[data-close]')) dialog.close();
  });
})();
