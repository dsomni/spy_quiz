/* Пульт ведущего: шапка с фазой и прогрессом, миниатюра ТВ, действия и данные.
   Контракт для engine.js: window.ViewsHost.render(state, view, problems, warnings). */
(function () {
  'use strict';
  const SLIP_TITLE_CHARS = 24;
  function ellipsize(text, n) {
    const t = String(text || '').replace(/\s+/g, ' ').trim();
    if (t.length <= n) return t;
    let cut = t.slice(0, n);
    const sp = cut.lastIndexOf(' ');
    if (sp > n * 0.6) cut = cut.slice(0, sp);
    return cut.replace(/[,;:.]+$/, '') + '…';
  }
  const esc = window.CommonUI.esc;
  const textOf = window.CommonUI.textOf;
  const PHASE_LABEL = {
    SETUP: 'Подготовка', TITLE: 'Титул', RULES: 'Правила', TEAMS: 'Команды', ROUND: 'Раунд', Q_DISCUSS: 'Обсуждение',
    Q_ANSWER: 'Запись ответов', MOLE: 'Выбор крота', REVIEW: 'Проверка ответов', SCORES: 'Счёт', SLIPS: 'Листки',
    RECAP: 'Разбор', TOTALS: 'Итоги',
  };
  const PUB = window.SpyQuiz.PUB, SEC = window.SpyQuiz.SEC;
  const authors = new Set(Object.values(SEC.authors).map((a) => String(a).toLowerCase()));
  const ALL = [].concat.apply([], PUB.rounds);
  const openRounds = new Set();

  const btn = (label, cmd, extra, cls) => '<button class="btn ' + (cls || '') + '" data-cmd="' + cmd + '"' + (extra || '') + '>' + label + '</button>';
  const icon = (name) => {
    const paths = {
      tv: '<rect x="3" y="5" width="18" height="12" rx="2"/><path d="M8 21h8"/>',
      fullscreen: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
      pause: '<path d="M9 5v14M15 5v14"/>',
      play: '<path d="M8 5l11 7-11 7z"/>',
      plus: '<path d="M12 5v14M5 12h14"/>',
      minus: '<path d="M5 12h14"/>',
      skip: '<path d="M5 5l10 7-10 7zM19 5v14"/>',
      back: '<path d="M19 12H5M11 6l-6 6 6 6"/>',
      auto: '<path d="M4 12a8 8 0 1 0 2.3-5.7M4 4v5h5"/>',
      reset: '<path d="M4 4v6h6M20 20v-6h-6M5 19a9 9 0 0 0 14-7"/>',
      download: '<path d="M12 3v12M7 10l5 5 5-5M4 21h16"/>',
      upload: '<path d="M12 21V9M7 14l5-5 5 5M4 3h16"/>',
      check: '<path d="M4 12l5 5L20 6"/>',
      x: '<path d="M6 6l12 12M18 6L6 18"/>',
      menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
    };
    return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' + (paths[name] || '') + '</svg>';
  };

  function progress(state, view) {
    const roundsTotal = PUB.rounds.length;
    const round = state.round || 0;
    const pos = state.pos || 0;
    const posTotal = (PUB.rounds[round - 1] || []).length;
    let done = 0;
    if (state.phase === 'TOTALS' || state.phase === 'RECAP') done = ALL.length;
    else if (round) done = PUB.rounds.slice(0, round - 1).reduce((n, r) => n + r.length, 0) + Math.max(0, pos - 1);
    const pct = ALL.length ? Math.min(100, Math.round((done / ALL.length) * 100)) : 0;
    let text = 'До начала игры';
    if (round) {
      text = 'Раунд ' + round + ' из ' + roundsTotal;
      if (['Q_DISCUSS', 'Q_ANSWER', 'Q_WAIT', 'MOLE', 'REVIEW'].includes(state.phase) && posTotal) {
        text += ' · вопрос ' + Math.min(pos || 1, posTotal) + ' из ' + posTotal;
      }
    }
    if (state.phase === 'RECAP') text = 'Разбор · ' + Math.min((view.recap?.step || 0) + 1, view.recap?.total || 0) + ' из ' + (view.recap?.total || 0);
    if (state.phase === 'TOTALS') text = 'Игра завершена';
    return { text, pct };
  }

  function hostTimer(view) {
    if (!view.timer) return '';
    const left = view.timer.pausedLeft != null ? view.timer.pausedLeft : Math.max(0, (view.timer.deadline ?? Date.now()) - Date.now());
    const secs = Math.ceil(left / 1000), pct = Math.min(1, left / (view.timer.total * 1000)) * 100;
    return '<div class="host-timer timer' + (left <= 10000 ? ' red' : '') + '">' +
      '<div class="timer-num" data-timer-num>' + secs + '</div>' +
      '<div class="timer-bar"><div class="timer-fill" data-timer-fill style="width:' + pct + '%"></div></div>' +
      '<div class="timer-note" data-timer-note>' + (view.timer.pausedLeft != null ? 'Пауза' : '') + '</div></div>';
  }

  function controls(state, view, problems) {
    const phase = state.phase;
    const nextLabel = {
      TITLE: 'Дальше: правила', RULES: (state.rulesPage || 0) < window.ViewsTv.rulesPages(PUB.rules_html).length - 1 ? 'Дальше: правила' : 'Дальше: команды', TEAMS: 'Начать игру', ROUND: 'Начать раунд',
      Q_DISCUSS: 'Пропустить вопрос', Q_ANSWER: 'Дальше', MOLE: 'К проверке', REVIEW: 'Дальше',
      SCORES: state.round < view.roundsTotal ? 'Следующий раунд' : 'К листкам', SLIPS: 'К разбору', RECAP: 'Дальше',
    }[phase];
    let primary = '';
    if (phase === 'SETUP') primary = btn(icon('play') + ' Начать показ', 'start', '', 'btn-primary');
    else if (phase === 'TEAMS') {
      primary = btn('Начать игру', 'next', problems.length ? ' disabled title="' + esc(problems[0]) + '"' : '', 'btn-primary');
      if (problems.length) primary += '<button class="btn btn-danger" type="button" data-open-dialog="force-start">Начать с проблемами…</button>';
    } else if (nextLabel) primary = btn(nextLabel, 'next', '', 'btn-primary');
    let secondary = '';
    if (phase === 'Q_DISCUSS') {
      secondary += btn(state.pausedLeft != null ? icon('play') + ' Продолжить' : icon('pause') + ' Пауза', 'pause');
      secondary += btn(icon('plus') + ' 30 с', 'plus30') + btn(icon('minus') + ' 30 с', 'minus30');
    }
    if (phase === 'Q_ANSWER') secondary += btn(icon('skip') + ' Пропустить', 'skip');
    if (['RULES', 'TEAMS', 'REVIEW', 'SCORES', 'RECAP', 'ROUND'].includes(phase)) secondary += btn(icon('back') + ' Назад', 'back');
    if (phase === 'RECAP') secondary += btn(icon('auto') + ' ' + (view.recap && view.recap.auto ? 'Авто: выкл' : 'Авто'), 'auto');
    return '<div class="action-bar"><div class="action-primary">' + primary + '</div>' +
      '<div class="action-secondary">' + secondary + '</div>' +
      (phase === 'Q_DISCUSS' ? hostTimer(view) : '') + '</div>';
  }

  function checks(state, problems) {
    const inTeam = (t) => state.players.filter((p) => p.team === t);
    const captains = (t) => inTeam(t).filter((p) => p.captain).length;
    const logins = state.players.map((p) => p.login);
    const items = [
      { ok: inTeam(1).length > 0, label: 'В команде 1 есть игроки' },
      { ok: captains(1) === 1, label: 'В команде 1 один капитан' },
      { ok: inTeam(2).length > 0, label: 'В команде 2 есть игроки' },
      { ok: captains(2) === 1, label: 'В команде 2 один капитан' },
      { ok: new Set(logins).size === logins.length, label: 'Логины уникальны' },
      { ok: [...authors].every((a) => state.players.some((p) => p.team && p.login === a)), label: 'Авторы вопросов в командах' },
      { ok: [1, 2].every((t) => String(state.teams[t] || '').trim()), label: 'Названия команд заданы' },
    ];
    let html = '<div class="checks ' + (problems.length ? 'bad' : 'ok') + '">';
    html += problems.length ? '<b>Проверки: есть проблемы</b>' : '<b>Проверки: ОК</b>';
    html += '<ul class="check-list">' + items.map((i) => '<li class="' + (i.ok ? 'ok' : 'bad') + '"><span class="check-mark">' + (i.ok ? '✓' : '✗') + '</span>' + i.label + '</li>').join('') + '</ul>';
    return html + '</div>';
  }

  function warnList(warns) {
    return warns && warns.length
      ? '<div class="checks warn"><b>Предупреждения:</b><ul>' + warns.map((w) => '<li>' + esc(w) + '</li>').join('') + '</ul></div>'
      : '';
  }

  function playerRow(p, i, state) {
    const isAuthor = authors.has(p.login);
    const sel = (t) => '<option value="' + t + '"' + (p.team === t ? ' selected' : '') + '>' + esc(state.teams[t] || 'Команда ' + t) + '</option>';
    return '<div class="player-row">' +
      '<span class="player-login">' + esc(p.login) + '</span>' +
      (isAuthor ? '' : '<span class="tag">без вопросов</span>') +
      '<select data-change="team" data-field="team" data-i="' + i + '" aria-label="Команда игрока ' + esc(p.login) + '"><option value="">—</option>' + sel(1) + sel(2) + '</select>' +
      (p.team ? '<label class="captain-radio"><input type="radio" name="captain-' + p.team + '" data-change="captain" data-i="' + i + '"' + (p.captain ? ' checked' : '') + ' aria-label="Капитан ' + esc(p.login) + '"> капитан</label>' : '<span class="muted">без команды</span>') +
      '<button class="btn btn-danger btn-sm" type="button" data-open-dialog="remove-player-' + i + '">Удалить</button>' +
      '<dialog id="remove-player-' + i + '" class="host-dialog"><h2>Удалить игрока?</h2><p>Логин <b>' + esc(p.login) + '</b> будет удалён из ростера.</p><div class="dialog-actions"><button class="btn btn-secondary" type="button" data-close>Отмена</button>' + btn('Удалить', 'removePlayer', ' data-i="' + i + '"', 'btn-danger') + '</div></dialog>' +
      '</div>';
  }

  function teams(state) {
    const inTeam = (t) => state.players.map((p, i) => ({ p, i })).filter((x) => x.p.team === t);
    const unassigned = state.players.map((p, i) => ({ p, i })).filter((x) => x.p.team !== 1 && x.p.team !== 2);
    let html = '<div class="teams-editor">' + recoveryBlock() + '<p class="muted generated">Сгенерирован: ' + esc(PUB.generated_at || '—') + '</p>';
    html += '<div class="team-names">' + [1, 2].map((t) =>
      '<form class="cmd team-name-form" data-form="teamName"><input type="hidden" name="idx" value="' + t + '"><input name="name" value="' + esc(state.teams[t]) + '" aria-label="Название команды ' + t + '"><button class="btn btn-secondary btn-sm">Сохранить</button></form>').join('') + '</div>';
    html += '<div class="team-columns">' + [1, 2].map((t) => {
      const players = inTeam(t);
      return '<section class="team-card team-' + t + '"><header><h2>' + esc(state.teams[t] || 'Команда ' + t) + '</h2><span class="badge">' + players.length + ' игроков</span></header>' +
        '<div class="player-list">' + (players.length ? players.map((x) => playerRow(x.p, x.i, state)).join('') : '<p class="muted">нет игроков</p>') + '</div></section>';
    }).join('') + '</div>';
    if (unassigned.length) {
      html += '<section class="team-card unassigned"><header><h2>Без команды</h2><span class="badge">' + unassigned.length + '</span></header><div class="player-list">' + unassigned.map((x) => playerRow(x.p, x.i, state)).join('') + '</div></section>';
    }
    html += '<form class="cmd add-player" data-form="addPlayer"><input name="login" placeholder="логин нового игрока" aria-label="Новый игрок"><button class="btn btn-secondary">Добавить игрока</button></form>';
    return html + '</div>';
  }

  function review(state, view) {
    const r = view.review || {};
    const marks = r.marks || {};
    const m1 = marks[1], m2 = marks[2];
    const row = (t) => {
      const m = marks[t];
      return '<div class="mark-row"><b>' + esc(view.teams[t]) + '</b>' +
        '<div class="segmented">' +
        btn(icon('check') + ' Верно', 'mark', ' data-team="' + t + '" data-correct="1"', 'mark-yes' + (m === true ? ' on' : '')) +
        btn(icon('x') + ' Неверно', 'mark', ' data-team="' + t + '" data-correct="0"', 'mark-no' + (m === false ? ' on' : '')) +
        '</div><span class="mark-state">' + (m === undefined ? 'не отмечено' : m ? 'засчитано' : 'не засчитано') + '</span></div>';
    };
    return '<div class="marks-panel">' + row(1) + row(2) + '</div>' +
      (m1 === undefined || m2 === undefined ? '<div class="warn-banner">Очки по вопросу не засчитываются, пока не отмечены обе команды</div>' : '') +
      '<p class="muted keys-inline"><kbd>1</kbd>/<kbd>2</kbd> — команда 1 ✓/✗, <kbd>3</kbd>/<kbd>4</kbd> — команда 2 ✓/✗</p>' +
      '<div class="review-data">' +
      '<div class="review-question"><h2>Вопрос</h2><div class="qtext">' + (r.html || '') + '</div>' +
      (r.image ? '<img class="qimg" src="' + r.image + '" alt="">' : '') + '</div>' +
      '<div class="answer-box"><h2>Эталон</h2><div class="answer">' + (r.answerHtml || '') + '</div>' +
      (String(r.acceptedHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="accepted">Допустимо: ' + r.acceptedHtml + '</div>' : '') +
      (String(r.commentHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="comment">' + r.commentHtml + '</div>' : '') +
      (r.answerImage ? '<img class="qimg" src="' + r.answerImage + '" alt="">' : '') + '</div></div>';
  }

  function slipReason(r, p, slip, mates, qs) {
    if (slip.skip) return mates.length ? '' : 'нет доступных подозреваемых';
    if (!slip.q) return 'не выбран вопрос';
    if (!qs.some((q) => q.num === Number(slip.q))) return 'вопрос не из этого раунда';
    if (!slip.suspect) return 'не выбран подозреваемый';
    if (!mates.some((m) => m.login === slip.suspect)) return 'нет такого подозреваемого';
    return '';
  }

  function slips(state) {
    const rounds = PUB.rounds.length;
    const currentRound = state.round || rounds;
    const teamPlayers = state.players
      .filter((p) => p.team === 1 || p.team === 2)
      .slice()
      .sort((a, b) => (a.team - b.team) || (a.login < b.login ? -1 : 1));
    const total = rounds * teamPlayers.length;
    const filled = (r) => teamPlayers.filter((p) => {
      const s = state.slips[r + '|' + p.login] || {};
      return s.skip || (s.q && s.suspect);
    }).length;
    const filterOn = localStorage.getItem('spyquiz:slip-filter') === '1';
    let html = '<p class="muted">Строка = игрок в раунде. Пусто = пропуск. Невалидная строка подсвечена и не считается.</p>';
    if (teamPlayers.length > 10) {
      html += '<label class="slip-filter"><input type="checkbox" id="slip-filter"' + (filterOn ? ' checked' : '') + '> Только незаполненные</label>';
    }
    html += '<div class="slips' + (filterOn ? ' filter-on' : '') + '">';
    for (let r = 1; r <= rounds; r++) {
      const titleChars = PUB.rounds[r - 1].length > 12 ? 16 : SLIP_TITLE_CHARS;
      html += '<details class="slip-round" data-round="' + r + '"' + ((r === currentRound || openRounds.has(r)) ? ' open' : '') + '><summary>Раунд ' + r + ' · заполнено ' + filled(r) + ' из ' + teamPlayers.length + '</summary><div class="table-scroll"><table class="slips-table"><colgroup><col class="col-login"><col class="col-team"><col class="col-q"><col class="col-suspect"><col class="col-skip"></colgroup><thead><tr><th>Игрок</th><th>Команда</th><th>Вопрос №</th><th>Подозреваемый</th><th>Пропуск</th></tr></thead><tbody>';
      for (const p of teamPlayers) {
        const key = r + '|' + p.login, slip = state.slips[key] || {};
        const mates = teamPlayers.filter((x) => x.team === p.team && x.login !== p.login && authors.has(x.login));
        const qs = PUB.rounds[r - 1];
        const reason = slipReason(r, p, slip, mates, qs);
        const isFilled = !!(slip.skip || (slip.q && slip.suspect));
        const opts = (list, cur, name, label) => '<select data-change="slip" data-round="' + r + '" data-login="' + esc(p.login) + '" data-field="' + name + '" aria-label="' + label + ' для ' + esc(p.login) + ', раунд ' + r + '"><option value="">—</option>' +
          list.map((o) => '<option value="' + esc(o.value) + '" title="' + esc(o.title || o.label) + '"' + (String(cur) === String(o.value) ? ' selected' : '') + '>' + esc(o.label) + '</option>').join('') + '</select>';
        html += '<tr class="' + (reason ? 'invalid ' : '') + (isFilled ? 'filled' : 'empty') + '" data-filled="' + (isFilled ? '1' : '0') + '">' +
          '<td data-label="Игрок">' + esc(p.login) + '</td><td data-label="Команда">' + esc(state.teams[p.team]) + '</td>' +
          '<td data-label="Вопрос №">' + opts(qs.map((q) => ({ value: q.num, label: '№' + q.num + ' · ' + ellipsize(textOf(q.question_html), titleChars), title: '№' + q.num + '. ' + textOf(q.question_html) })), slip.q, 'q', 'Вопрос') + '</td>' +
          '<td data-label="Подозреваемый">' + opts(mates.map((m) => ({ value: m.login, label: m.login })), slip.suspect, 'suspect', 'Подозреваемый') + '</td>' +
          '<td data-label="Пропуск"><input type="checkbox" data-change="slip" data-round="' + r + '" data-login="' + esc(p.login) + '" data-field="skip"' + (slip.skip ? ' checked' : '') + ' aria-label="Пропуск ' + esc(p.login) + ', раунд ' + r + '"' + (mates.length ? '' : ' disabled') + '></td></tr>';
        if (reason) html += '<tr class="invalid-reason" data-reason="1"><td colspan="5">' + esc(reason) + '</td></tr>';
      }
      html += '</tbody></table></div></details>';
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
    const statePayload = { event: PUB.event, teams: state.teams, players: state.players, marks: state.marks, slips: state.slips, totals: t };
    if (PUB.preview) statePayload.preview = true;  // тестовый комплект помечает экспорт
    const json = JSON.stringify(statePayload, null, 1);
    return '<div class="winner-banner">' + icon('check') + ' Победитель: <b>' + t.winners.map(esc).join(', ') + '</b></div>' +
      '<div class="downloads">' +
      '<button id="csv" class="btn btn-secondary">' + icon('download') + ' Скачать итоги (CSV)</button>' +
      '<button id="json" class="btn btn-secondary">' + icon('download') + ' Скачать состояние (JSON)</button>' +
      '<span class="muted">CSV — таблица для Excel, JSON — снимок для восстановления.</span></div>' +
      '<div hidden id="csv-data">' + esc(csv) + '</div><div hidden id="json-data">' + esc(json) + '</div>';
  }

  function recoveryBlock() {
    return '<details class="recovery" open><summary>Восстановление после сбоя</summary><p class="muted">Загрузите JSON-снимок из приложения, чтобы продолжить игру.</p>' +
      '<label>Файл состояния (JSON) <input type="file" accept=".json,application/json" data-load-state></label><span class="load-status" data-load-status></span></details>';
  }

  function setup(state) {
    const saved = state.savedAt ? new Date(state.savedAt).toLocaleTimeString('ru-RU') : 'ещё не сохранено';
    return '<p class="muted generated">Сгенерирован: ' + esc(PUB.generated_at || '—') + '</p>' +
      '<p class="save-state">Состояние сохранено в браузере: <b>' + esc(saved) + '</b></p>' + recoveryBlock();
  }

  function data(state, view) {
    const phase = state.phase;
    if (phase === 'TEAMS') return teams(state);
    if (phase === 'REVIEW') return review(state, view);
    if (phase === 'SLIPS') return slips(state);
    if (phase === 'TOTALS') return totals(state, view);
    if (phase === 'RECAP') return recap(state, view);
    if (phase === 'SETUP') return setup(state);
    if (phase === 'MOLE') return '<p class="big-num">Готово: листки собраны — ' + esc(state.players.filter((p) => p.team).length) + ' игроков в командах</p>';
    return '';
  }

  function draftBadge() {
    if (PUB.preview) return '<p class="draft-badge preview-badge" role="status">ТЕСТОВЫЙ КОМПЛЕКТ: тексты искажены, не для игры</p>';
    const d = PUB.draft;
    if (!d) return '';
    const skipped = d.skipped && d.skipped.length ? ', пропущено вопросов: ' + d.skipped.length : '';
    return '<p class="draft-badge" role="status">ЧЕРНОВИК: ' + d.questions + ' вопросов от ' + d.authors +
      ' авторов, собрано ' + esc(d.generated_at) + skipped + '. После закрытия приёма пересоберите комплект</p>';
  }

  function header(state, view) {
    const prog = progress(state, view);
    return draftBadge() + '<header class="hhead"><div class="hhead-main"><h1>' + esc(view.eventName) + '</h1>' +
      '<div class="hhead-meta"><span class="phase-badge phase-' + String(state.phase).toLowerCase() + '">' + (PHASE_LABEL[state.phase] || state.phase) + '</span>' +
      '<span class="offline-badge">Офлайн-режим</span></div>' +
      '<div class="progress-line">' + prog.text + '</div><div class="progress-track"><div class="progress-fill" style="width:' + prog.pct + '%"></div></div></div>' +
      '<div class="hhead-actions">' +
      '<button class="btn btn-secondary btn-sm" data-cmd="openTv">' + icon('tv') + ' Открыть ТВ</button>' +
      '<button class="btn btn-secondary btn-sm" data-cmd="fullscreen">' + icon('fullscreen') + ' Во весь экран</button>' +
      '<details class="more-menu"><summary class="btn btn-secondary btn-sm">' + icon('menu') + ' Ещё</summary><div class="menu-pop">' +
      '<button class="btn btn-danger btn-sm" type="button" data-open-dialog="reset-dialog">' + icon('reset') + ' Сначала…</button>' +
      '</div></details></div></header>';
  }

  function keysHelp() {
    return '<details class="keys-help"><summary>Горячие клавиши</summary><div class="keys">' +
      '<span><kbd>Space</kbd>/<kbd>→</kbd> дальше</span><span><kbd>←</kbd> назад</span><span><kbd>P</kbd> пауза</span>' +
      '<span><kbd>+</kbd>/<kbd>−</kbd> ±30 с</span><span><kbd>T</kbd> ТВ</span><span><kbd>F</kbd> экран</span>' +
      '<span><kbd>?</kbd> подсказка</span><span><kbd>1</kbd>/<kbd>2</kbd> команда 1 ✓/✗</span><span><kbd>3</kbd>/<kbd>4</kbd> команда 2 ✓/✗</span>' +
      '</div></details>';
  }

  function render(state, view, problems, warns) {
    let html = header(state, view);
    html += '<div class="host-grid"><section class="panel mini"><h2>Сейчас на ТВ</h2><div class="mini-frame"><div class="mini-inner">' + window.ViewsTv.render(view) + '</div></div>' +
      '<div class="mini-hint"><button class="btn btn-secondary btn-sm" data-cmd="openTv">' + icon('tv') + ' Открыть ТВ</button><span class="muted">Если ТВ не открыто, нажмите кнопку или T.</span></div></section>';
    html += '<section class="panel control-panel"><h2>Управление</h2>' +
      (state.phase === 'TEAMS' ? checks(state, problems) + warnList(warns) : '') + keysHelp() + '</section>';
    const d = data(state, view);
    if (d) html += '<section class="panel data"><h2>Данные</h2>' + d + '</section>';
    html += '</div>';
    html += controls(state, view, problems);
    html += '<dialog id="reset-dialog" class="host-dialog"><h2>Начать игру сначала?</h2><p>Состояние будет потеряно.</p><div class="dialog-actions"><button class="btn btn-secondary" type="button" data-close>Отмена</button>' + btn('Начать сначала', 'reset', '', 'btn-danger') + '</div></dialog>';
    if (state.phase === 'TEAMS' && problems.length) {
      html += '<dialog id="force-start" class="host-dialog"><h2>Начать игру всё равно?</h2><p>Есть проблемы:</p><ul>' + problems.map((p) => '<li>' + esc(p) + '</li>').join('') + '</ul><div class="dialog-actions"><button class="btn btn-secondary" type="button" data-close>Отмена</button>' + btn('Начать всё равно', 'next', ' data-force="1"', 'btn-danger') + '</div></dialog>';
    }
    return html;
  }

  const host = document.getElementById('host');
  host.addEventListener('change', (e) => {
    if (e.target.id !== 'slip-filter') return;
    localStorage.setItem('spyquiz:slip-filter', e.target.checked ? '1' : '0');
    const slips = document.querySelector('.slips');
    if (slips) slips.classList.toggle('filter-on', e.target.checked);
  });
  let toastTimer = null;
  function toast(message, kind) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = message;
    el.className = 'toast show ' + (kind || 'ok');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'toast'; }, 3000);
  }

  host.addEventListener('click', (e) => {
    const slipSummary = e.target.closest('.slip-round > summary');
    if (slipSummary) {
      const d = slipSummary.parentElement;
      const r = Number(d.dataset.round);
      if (d.open) openRounds.delete(r); else openRounds.add(r);
    }
    const open = e.target.closest('[data-open-dialog]');
    if (open) {
      e.preventDefault();
      const d = document.getElementById(open.dataset.openDialog);
      if (d) d.showModal();
      return;
    }
    if (e.target.closest('[data-close]')) {
      const d = e.target.closest('dialog');
      if (d) d.close();
      return;
    }
    const b = e.target.closest('[data-cmd]');
    if (!b) return;
    const cmd = b.getAttribute('data-cmd');
    const messages = {
      pause: 'Пауза/продолжить', plus30: '+30 с', minus30: '−30 с', mark: 'Отметка сохранена',
      next: 'Дальше', back: 'Назад', skip: 'Вопрос пропущен', auto: 'Авто переключено',
      start: 'Показ начат', reset: 'Игра сброшена', removePlayer: 'Игрок удалён',
    };
    if (messages[cmd]) toast(messages[cmd], cmd === 'reset' ? 'warn' : 'ok');
  });
  host.addEventListener('submit', (e) => {
    if (e.target.closest('[data-form]')) toast('Сохранено');
  });
  host.addEventListener('change', (e) => {
    if (e.target.closest('[data-change]')) toast('Сохранено');
  });
  // скачивание итогов/состояния: данные лежат в скрытых блоках рядом с кнопками
  host.addEventListener('click', (e) => {
    const b = e.target.closest('#csv, #json');
    if (!b) return;
    const text = document.getElementById(b.id + '-data').textContent;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob(['\ufeff' + text], { type: 'text/' + (b.id === 'csv' ? 'csv' : 'json') + ';charset=utf-8' }));
    a.download = (PUB.event.id || 'game') + (b.id === 'csv' ? '_итоги.csv' : '_состояние.json');
    a.click();
    toast('Файл скачан');
  });
  // загрузка снимка состояния из приложения
  host.addEventListener('change', async (e) => {
    const input = e.target.closest('[data-load-state]');
    if (!input || !input.files || !input.files[0]) return;
    const status = document.querySelector('[data-load-status]');
    try {
      window.SpyQuiz.loadSnapshot(await input.files[0].text());
      toast('Состояние загружено');
    } catch (err) {
      if (status) {
        status.textContent = 'Не удалось загрузить: ' + err.message;
        status.classList.add('bad');
      }
      toast('Не удалось загрузить состояние', 'bad');
      return;
    }
    input.value = '';
  });

  host.addEventListener('toggle', (e) => {
    const d = e.target.closest('.slip-round');
    if (!d) return;
    const r = Number(d.dataset.round);
    if (d.open) openRounds.add(r); else openRounds.delete(r);
  }, true);

  window.ViewsHost = { render, ellipsize, SLIP_TITLE_CHARS };
})();
