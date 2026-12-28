/* Пульт ведущего: «Сейчас на ТВ» (миниатюра публичного вида), «Управление» (кнопки фазы), «Данные». */
(function () {
  'use strict';
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const textOf = (html) => String(html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  const PHASE_LABEL = {
    SETUP: 'Подготовка', TITLE: 'Титул', RULES: 'Правила', TEAMS: 'Команды', ROUND: 'Раунд', Q_DISCUSS: 'Обсуждение',
    Q_ANSWER: 'Запись ответов', MOLE: 'Выбор крота', REVIEW: 'Проверка ответов', SCORES: 'Счёт', SLIPS: 'Листки',
    RECAP: 'Разбор', TOTALS: 'Итоги',
  };
  const PUB = window.SpyQuiz.PUB, SEC = window.SpyQuiz.SEC;
  const authors = new Set(Object.values(SEC.authors).map((a) => String(a).toLowerCase()));
  const ALL = [].concat.apply([], PUB.rounds);

  const btn = (label, cmd, extra, cls) => '<button class="' + (cls || '') + '" data-cmd="' + cmd + '"' + (extra || '') + '>' + label + '</button>';
  const key = (k, label) => '<span class="key">' + k + '</span> ' + label;

  function controls(state, view, problems) {
    const phase = state.phase;
    const nextLabel = {
      TITLE: 'Дальше: правила', RULES: (state.rulesPage || 0) < window.ViewsTv.rulesPages(PUB.rules_html).length - 1 ? 'Дальше: правила' : 'Дальше: команды', TEAMS: 'Начать игру', ROUND: 'Начать раунд',
      Q_DISCUSS: 'Пропустить вопрос', Q_ANSWER: 'Дальше', MOLE: 'К проверке', REVIEW: 'Дальше',
      SCORES: state.round < view.roundsTotal ? 'Следующий раунд' : 'К листкам', SLIPS: 'К разбору', RECAP: 'Дальше',
    }[phase];
    let html = '<div class="controls">';
    if (phase === 'SETUP') {
      html += btn('Начать показ', 'start', '', 'primary');
      html += '<span class="muted">Проверьте ТВ в отдельном окне, затем начинайте.</span>';
    } else if (phase === 'TEAMS') {
      html += btn('Начать игру', 'next', problems.length ? ' disabled title="' + esc(problems[0]) + '"' : '', 'primary');
      if (problems.length) html += btn('Начать всё равно', 'next', ' data-force="1"', 'danger');
    } else if (nextLabel) {
      html += btn(nextLabel, 'next', '', 'primary');
    }
    if (phase === 'Q_DISCUSS') {
      html += btn(state.pausedLeft != null ? 'Продолжить' : 'Пауза', 'pause');
      html += btn('+30 с', 'plus30') + btn('−30 с', 'minus30');
    }
    if (phase === 'Q_ANSWER') html += btn('Пропустить', 'skip');
    if (['RULES', 'TEAMS', 'REVIEW', 'SCORES', 'RECAP', 'ROUND'].includes(phase)) html += btn('Назад', 'back');
    if (phase === 'RECAP') html += btn(view.recap && view.recap.auto ? 'Авто: выкл' : 'Авто (шаг каждые 5 с)', 'auto');
    if (phase === 'REVIEW') {
      const q = PUB.rounds[state.round - 1][state.pos];
      const m1 = state.marks[q.key + '|1'], m2 = state.marks[q.key + '|2'];
      if (m1 === undefined || m2 === undefined) html += '<span class="warn-inline">Очки по вопросу не засчитываются, пока не отмечены обе команды</span>';
    }
    html += '</div>';
    return html;
  }

  function data(state, view) {
    const phase = state.phase;
    if (phase === 'TEAMS') return teams(state);
    if (phase === 'REVIEW') return review(state, view);
    if (phase === 'SLIPS') return slips(state);
    if (phase === 'TOTALS') return totals(state, view);
    if (phase === 'RECAP') return recap(state, view);
    if (phase === 'SETUP') return loadStateBlock();
    if (phase === 'MOLE') return '<p class="big-num">Готово: листки собраны — ' + esc(state.players.filter((p) => p.team).length) + ' игроков в командах</p>';
    return '';
  }

  function loadStateBlock() {
    return '<div class="load-state"><label>Загрузить состояние (JSON) — продолжить игру после сбоя приложения: ' +
      '<input type="file" accept=".json,application/json" data-load-state aria-label="Файл состояния JSON"></label>' +
      '<span class="load-status" data-load-status></span></div>';
  }

  function teams(state) {
    let html = '<div class="teams-editor"><p class="muted generated">Сгенерирован: ' + esc(PUB.generated_at || "—") + '</p>' +
      loadStateBlock() + '<div class="team-names">' + [1, 2].map((t) =>
      '<form class="cmd" data-form="teamName"><input type="hidden" name="idx" value="' + t + '"><input name="name" value="' + esc(state.teams[t]) + '" aria-label="Название команды ' + t + '"><button>Сохранить</button></form>').join('') + '</div>';
    html += '<table class="roster"><tr><th>Логин</th><th>Команда</th><th>Капитан</th><th></th></tr>' +
      state.players.map((p, i) => {
        const sel = (t) => '<option value="' + t + '"' + (p.team === t ? ' selected' : '') + '>' + esc(state.teams[t]) + '</option>';
        return '<tr><td>' + esc(p.login) + (authors.has(p.login) ? '' : ' <span class="tag">без вопросов</span>') + '</td>' +
          '<td><select data-change="team" data-field="team" data-i="' + i + '" aria-label="Команда игрока ' + esc(p.login) + '"><option value="">—</option>' + sel(1) + sel(2) + '</select></td>' +
          '<td><input type="checkbox" data-change="captain" data-i="' + i + '"' + (p.captain ? ' checked' : '') + (p.team ? '' : ' disabled') + ' aria-label="Капитан ' + esc(p.login) + '"></td>' +
          '<td>' + btn('Удалить', 'removePlayer', ' data-i="' + i + '"', 'danger small') + '</td></tr>';
      }).join('') + '</table>';
    html += '<form class="cmd" data-form="addPlayer"><input name="login" placeholder="логин нового игрока" aria-label="Новый игрок"><button>Добавить игрока</button></form></div>';
    return html;
  }

  function review(state, view) {
    const r = view.review || {};
    const marks = r.marks || {};
    let html = '<div class="review-data"><div class="answer-box"><h2>Эталон</h2><div class="answer">' + r.answerHtml + '</div>' +
      (String(r.acceptedHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="accepted">Допустимо: ' + r.acceptedHtml + '</div>' : '') +
      (String(r.commentHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="comment">' + r.commentHtml + '</div>' : '') + '</div>';
    html += '<div class="marks">' + [1, 2].map((t) => {
      const m = marks[t];
      return '<div class="team-mark"><b>' + esc(view.teams[t]) + '</b>' +
        btn('✓ Верно', 'mark', ' data-team="' + t + '" data-correct="1"', 'mark-btn' + (m === true ? ' on' : '')) +
        btn('✗ Неверно', 'mark', ' data-team="' + t + '" data-correct="0"', 'mark-btn' + (m === false ? ' on' : '')) +
        '<span class="muted">' + (m === undefined ? 'не отмечено' : m ? 'засчитано' : 'не засчитано') + '</span></div>';
    }).join('') + '</div></div>';
    return html;
  }

  function slips(state) {
    const rounds = PUB.rounds.length;
    const teamPlayers = state.players.filter((p) => p.team === 1 || p.team === 2);
    let html = '<p class="muted">Строка = игрок в раунде. Пусто = пропуск. Невалидная строка подсвечена и не считается.</p><div class="slips">';
    for (let r = 1; r <= rounds; r++) {
      html += '<h3>Раунд ' + r + '</h3><table class="slips-table"><tr><th>Игрок</th><th>Команда</th><th>Вопрос №</th><th>Подозреваемый</th><th>Пропуск</th></tr>';
      for (const p of teamPlayers) {
        const key = r + '|' + p.login, slip = state.slips[key] || {};
        const mates = teamPlayers.filter((x) => x.team === p.team && x.login !== p.login && authors.has(x.login));
        const qs = PUB.rounds[r - 1];
        const invalid = !slip.skip && slip.suspect && !window.Scoring.slipIsValid(PUB, SEC, state, r, p.login, slip, new Map(teamPlayers.map((x) => [x.login, x.team])));
        const opts = (list, cur, name) => '<select data-change="slip" data-round="' + r + '" data-login="' + esc(p.login) + '" data-field="' + name + '" aria-label="' + (name === 'q' ? 'Вопрос' : 'Подозреваемый') + ' для ' + esc(p.login) + ', раунд ' + r + '"><option value="">—</option>' +
          list.map((o) => '<option value="' + esc(o.value) + '"' + (String(cur) === String(o.value) ? ' selected' : '') + '>' + esc(o.label) + '</option>').join('') + '</select>';
        html += '<tr class="' + (invalid ? 'invalid' : '') + '"><td>' + esc(p.login) + '</td><td>' + esc(state.teams[p.team]) + '</td>' +
          '<td>' + opts(qs.map((q) => ({ value: q.num, label: '№' + q.num + '. ' + textOf(q.question_html).slice(0, 40) })), slip.q, 'q') + '</td>' +
          '<td>' + opts(mates.map((m) => ({ value: m.login, label: m.login })), slip.suspect, 'suspect') + '</td>' +
          '<td><input type="checkbox" data-change="slip" data-round="' + r + '" data-login="' + esc(p.login) + '" data-field="skip"' + (slip.skip ? ' checked' : '') + ' aria-label="Пропуск ' + esc(p.login) + ', раунд ' + r + '"' + (mates.length ? '' : ' disabled') + '></td></tr>';
      }
      html += '</table>';
    }
    return html + '</div>';
  }

  function recap(state, view) {
    const rc = view.recap;
    const last = rc.entries[rc.entries.length - 1];
    return '<p class="big-num">Шаг ' + Math.min(rc.step + 1, rc.total) + ' из ' + rc.total + '</p>' +
      (last && last.level >= 2 && last.author ? '<p>Шпион — <b>' + esc(last.author.login) + '</b>, личные очки за вопрос: ' + last.authorPoints + '</p>' : '') +
      (rc.summary ? '<p>Сводка обвинений показана на ТВ.</p>' : '');
  }

  function totals(state, view) {
    const t = view.totals;
    const csv = [['Игрок', 'Команда', 'Командные', 'Личные', 'Обвинения', 'Сумма']]
      .concat(t.rows.map((r) => [r.login, r.teamName, r.teamPoints, r.personal, r.accusation, r.total]))
      .map((row) => row.map((c) => '"' + String(c).replace(/"/g, '""') + '"').join(';')).join('\r\n');
    const json = JSON.stringify({ event: PUB.event, teams: state.teams, players: state.players, marks: state.marks, slips: state.slips, totals: t }, null, 1);
    return '<div class="downloads"><button id="csv" class="btn">Скачать итоги (CSV)</button><button id="json" class="btn">Скачать состояние (JSON)</button>' +
      '<span class="muted">Победитель: ' + t.winners.map(esc).join(', ') + '</span></div>' +
      '<div hidden id="csv-data">' + esc(csv) + '</div><div hidden id="json-data">' + esc(json) + '</div>';
  }

  function warnList(warns) {
    return warns && warns.length
      ? '<div class="checks warn"><b>Предупреждения:</b><ul>' + warns.map((w) => '<li>' + esc(w) + '</li>').join('') + '</ul></div>'
      : '';
  }

  function render(state, view, problems, warns) {
    let html = '<header class="hhead"><div><h1>' + esc(view.eventName) + '</h1><span class="muted">' + (PHASE_LABEL[state.phase] || state.phase) + '</span></div>' +
      '<div class="row">' + btn('Открыть ТВ (T)', 'openTv') + btn('Во весь экран (F)', 'fullscreen') + btn('Сначала', 'reset', '', 'danger') + '</div></header>';
    html += '<div class="host-grid"><section class="panel mini"><h2>Сейчас на ТВ</h2><div class="mini-frame"><div class="mini-inner">' + window.ViewsTv.render(view) + '</div></div></section>';
    html += '<section class="panel"><h2>Управление</h2>' + controls(state, view, problems) +
      '<div class="keys">' + key('Space/→', 'дальше') + key('←', 'назад') + key('P', 'пауза') + key('+/−', '±30 с') + key('T', 'ТВ') + key('F', 'экран') + '</div>' +
      (state.phase === 'TEAMS' ? checks(problems) + warnList(warns) : '') + '</section>';
    const d = data(state, view);
    if (d) html += '<section class="panel data"><h2>Данные</h2>' + d + '</section>';
    html += '</div>';
    return html;
  }
  function checks(problems) {
    return problems.length
      ? '<div class="checks bad"><b>Проверки:</b><ul>' + problems.map((p) => '<li>' + esc(p) + '</li>').join('') + '</ul></div>'
      : '<div class="checks ok"><b>Проверки: ОК</b> — в каждой команде есть игроки, по одному капитану, логины уникальны, авторы вопросов в командах.</div>';
  }

  const host = document.getElementById('host');
  // скачивание итогов/состояния: данные лежат в скрытых блоках рядом с кнопками
  host.addEventListener('click', (e) => {
    const b = e.target.closest('#csv, #json');
    if (!b) return;
    const text = document.getElementById(b.id + '-data').textContent;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(['\ufeff' + text], { type: 'text/' + (b.id === 'csv' ? 'csv' : 'json') + ';charset=utf-8' }));
    a.download = (PUB.event.id || 'game') + (b.id === 'csv' ? '_итоги.csv' : '_состояние.json');
    a.click();
  });
  // загрузка снимка состояния из приложения
  host.addEventListener('change', async (e) => {
    const input = e.target.closest('[data-load-state]');
    if (!input || !input.files || !input.files[0]) return;
    const status = document.querySelector('[data-load-status]');
    try {
      window.SpyQuiz.loadSnapshot(await input.files[0].text());
    } catch (err) {
      if (status) {
        status.textContent = 'Не удалось загрузить: ' + err.message;
        status.classList.add('bad');
      }
      return;
    }
    input.value = '';
  });

  window.ViewsHost = { render };
})();
