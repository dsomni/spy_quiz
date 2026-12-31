/* Экран ТВ: только публичное представление (publicView). Авторов и листков здесь нет до RECAP. */
(function () {
  'use strict';
  const esc = window.CommonUI.esc;
  const textOf = window.CommonUI.textOf;
  const PUB = window.SpyQuiz.PUB;
  const RECAP_SHOWN = 1; // ТВ показывает текущий шаг разбора (последний) — без скролла
  const MAX_RULES_BLOCKS = 10; // абзацев/списков на страницу правил
  const MAX_RULES_CHARS = 1200; // ориентир по высоте: длинные страницы режем раньше

  // Длинные правила разбиваем на страницы-слайды: на ТВ нет скролла, листает ведущий.
  function rulesPages(html, maxBlocks = MAX_RULES_BLOCKS) {
    const src = String(html || '');
    if (!src.trim()) return [''];
    const tokens = src.split(/(?=<h[23][\s>]|<p[\s>]|<ul[\s>]|<ol[\s>])/i).filter((t) => t.trim());
    const textLen = src.replace(/<[^>]+>/g, '').length;
    if (tokens.length <= maxBlocks && textLen <= MAX_RULES_CHARS) return [src];
    const pages = [];
    let page = [];
    let heading = '';
    let chars = 0;
    const flush = () => {
      if (!page.length) return;
      pages.push(page.join(''));
      page = [];
      chars = 0;
    };
    for (const token of tokens) {
      const tokenLen = token.replace(/<[^>]+>/g, '').length;
      if (/^<h[23][\s>]/i.test(token)) {
        flush();
        heading = token;
        page = [token];
        chars = tokenLen;
      } else {
        if (page.length && (page.length >= maxBlocks || chars + tokenLen > MAX_RULES_CHARS)) {
          flush();
          page = heading ? [heading] : []; // продолжение раздела — с тем же заголовком
          chars = heading ? heading.replace(/<[^>]+>/g, '').length : 0;
        }
        page.push(token);
        chars += tokenLen;
      }
    }
    flush();
    return pages.length ? pages : [src];
  }

  function timer(v) {
    if (!v.timer) return '';
    const left = v.timer.pausedLeft != null ? v.timer.pausedLeft : Math.max(0, (v.timer.deadline ?? Date.now()) - Date.now());
    const secs = Math.ceil(left / 1000), pct = Math.min(1, left / (v.timer.total * 1000)) * 100;
    const red = left <= 10000 ? ' red' : '';
    return '<div class="timer' + red + '"><div class="timer-num" data-timer-num>' + secs + '</div>' +
      '<div class="timer-bar"><div class="timer-fill" data-timer-fill style="width:' + pct + '%"></div></div>' +
      '<div class="timer-note" data-timer-note>' + (v.timer.pausedLeft != null ? 'Пауза' : '') + '</div></div>';
  }
  function qhead(v, label) {
    return '<div class="qhead"><span class="qnum">' + esc(label) + '</span><span class="muted">раунд ' + v.round + ' из ' + v.roundsTotal + '</span></div>';
  }
  // черновик комплекта: заметная плашка на титульном экране и в лобби
  function previewBadge() {
    if (!PUB.preview) return '';
    return '<p class="draft-badge preview-badge" role="status">ТЕСТОВЫЙ КОМПЛЕКТ: тексты искажены, не для игры</p>';
  }
  function draftBadge(v) {
    if (PUB.preview) return previewBadge();
    const d = PUB.draft;
    if (!d) return '';
    const skipped = d.skipped && d.skipped.length ? ', пропущено вопросов: ' + d.skipped.length : '';
    return '<p class="draft-badge" role="status">ЧЕРНОВИК: ' + d.questions + ' вопросов от ' + d.authors +
      ' авторов, собрано ' + esc(d.generated_at) + skipped + '. После закрытия приёма пересоберите комплект</p>';
  }
  function teamsBlock(v) {
    return '<div class="teams-grid">' + [1, 2].map((t) => {
      const members = v.players.filter((p) => p.team === t);
      return '<div class="team-card"><h2>' + esc(v.teams[t] || 'Команда ' + t) + '</h2>' +
        (members.length ? '<ul>' + members.map((p) => '<li>' + esc(p.login) + (p.captain ? ' <span class="tag">★ капитан</span>' : '') + '</li>').join('') + '</ul>' : '<p class="muted">нет игроков</p>') + '</div>';
    }).join('') + '</div>';
  }
  function scoresTable(v) {
    const s = v.scores;
    return '<table class="scores"><tr><th>Раунд</th><th>' + esc(s.names[1]) + '</th><th>' + esc(s.names[2]) + '</th></tr>' +
      s.rounds.map((r) => '<tr><td>' + r.round + '</td><td>' + r.points[1] + '</td><td>' + r.points[2] + '</td></tr>').join('') +
      '<tr class="total"><td>Итого</td><td>' + s.total[1] + '</td><td>' + s.total[2] + '</td></tr></table>';
  }

  function render(v) {
    switch (v.phase) {
      case 'SETUP':
        return '<section class="stage center lobby"><h1 class="event">' + esc(v.eventName) + '</h1><p class="muted">ЧГК с кротами · ожидаем начала</p>' + draftBadge(v) + teamsBlock(v) + '</section>';
      case 'TITLE':
        return '<section class="stage center title"><h1 class="event">' + esc(v.eventName) + '</h1><p class="muted big">ЧГК с кротами</p>' + draftBadge(v) + teamsBlock(v) + '</section>';
      case 'RULES': {
        const pages = rulesPages(v.rulesHtml);
        const page = Math.min(Math.max(0, v.rulesPage || 0), pages.length - 1);
        return '<section class="stage rules"><h1 class="huge">Правила</h1>' +
          (pages.length > 1 ? '<p class="muted rules-page">Страница ' + (page + 1) + ' из ' + pages.length + '</p>' : '') +
          '<div class="rules-body">' + pages[page] + '</div></section>';
      }
      case 'TEAMS':
        return '<section class="stage center"><h1 class="huge">Команды</h1>' + teamsBlock(v) + '</section>';
      case 'ROUND':
        return '<section class="stage center"><h1 class="huge">Раунд ' + v.round + '</h1><p class="muted big">из ' + v.roundsTotal + '</p></section>';
      case 'Q_DISCUSS':
      case 'Q_ANSWER': {
        const q = v.question || { num: '?', html: '', image: '' };
        const answering = v.phase === 'Q_ANSWER';
        const tag = answering ? '<span class="tag">Запись ответа — 10 с</span>' : '';
        // текст и картинка вопроса — только во время обсуждения: при записи ответа их нет
        const body = answering
          ? '<div class="qbody"><p class="big muted">Капитаны записывают ответ на листок</p></div>'
          : '<div class="qbody"><div class="qtext">' + q.html + '</div>' + (q.image ? '<img class="qimg" src="' + q.image + '" alt="">' : '') + '</div>';
        return '<section class="stage question">' + qhead(v, 'Вопрос №' + q.num) + tag + timer(v) + body + '</section>';
      }
      case 'MOLE':
        return '<section class="stage center mole"><h1 class="huge">Выбор крота</h1>' +
          '<p class="big">На листке: номер вопроса раунда и логин участника своей команды, которого считаете автором — либо «пропускаю».</p>' +
          '<p class="muted">Вопросы раунда: ' + (v.mole ? v.mole.questions.map((q) => '№' + q.num).join(', ') : '') + '</p>' +
          '<p class="muted">Один жетон на раунд. Листки сдаются ведущему и вскрываются в конце игры.</p></section>';
      case 'REVIEW': {
        const r = v.review || {};
        const marks = r.marks || {};
        return '<section class="stage review">' + qhead(v, 'Ответ на №' + r.num) +
          '<div class="review-question"><div class="qtext">' + (r.html || '') + '</div>' +
          (r.image ? '<img class="qimg" src="' + r.image + '" alt="">' : '') + '</div>' +
          '<div class="answer-box"><div class="qtext-col"><h2>Эталон</h2><div class="answer">' + (r.answerHtml || '') + '</div>' +
          (String(r.acceptedHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="accepted">Допустимо: ' + r.acceptedHtml + '</div>' : '') +
          (String(r.commentHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="comment">' + r.commentHtml + '</div>' : '') +
          '</div>' + (r.answerImage ? '<img class="qimg" src="' + r.answerImage + '" alt="">' : '') + '</div>' +
          '<div class="teams-answers">' + [1, 2].map((t) => '<div class="team-answer"><b>' + esc(v.teams[t]) + '</b><span class="mark ' + (marks[t] === true ? 'yes' : marks[t] === false ? 'no' : '') + '">' + (marks[t] === true ? '✓' : marks[t] === false ? '✗' : '') + '</span></div>').join('') + '</div></section>';
      }
      case 'SCORES':
        return '<section class="stage center scores"><h1 class="huge">Счёт</h1>' + scoresTable(v) + '</section>';
      case 'SLIPS':
        return '<section class="stage center"><h1 class="huge">Листки крота</h1><p class="big">Ведущий вскрывает листки. Разбор вопросов — сейчас.</p></section>';
      case 'RECAP': {
        const rc = v.recap;
        if (rc.summary) {
          return '<section class="stage recap"><h1 class="huge recap-title">Сводка обвинений</h1>' +
            '<table class="scores summary"><tr><th>Игрок</th><th>Верные</th><th>Неверные</th><th>Очки</th></tr>' +
            rc.summary.map((r) => '<tr><td>' + esc(r.login) + '</td><td class="yes">' + r.correct + '</td><td class="no">' + r.wrong + '</td><td class="' + (r.points > 0 ? 'plus' : r.points < 0 ? 'minus' : '') + '">' + (r.points > 0 ? '+' : '') + r.points + '</td></tr>').join('') + '</table></section>';
        }
        const shown = RECAP_SHOWN;
        const entries = rc.entries.slice(-shown);
        let html = '<section class="stage recap">';
        if (!entries.length) {
          // шаг 0: вступительный экран (тот же текст и классы, что в приложении)
          html += '<div class="recap-intro"><h1 class="huge">А сейчас — разбор!</h1>' +
            '<p class="recap-intro-sub">Откроем вопросы по одному: ответы команд, кто был шпионом и кто кого обвинил.</p>' +
            '<p class="muted recap-intro-count">Вопросов: ' + Math.max(0, Math.round((rc.total - 1) / 2)) + '</p></div>';
        }
        for (const it of entries) {
          html += '<div class="qhead recap-head"><span class="qnum">Разбор · №' + it.num + '</span><span class="muted">шаг ' + rc.step + ' из ' + rc.total + '</span></div>';
          html += '<article class="recap-grid recap-item"><div class="recap-question"><div class="qtext">' + it.html + '</div>' +
            (it.image ? '<img class="qimg" src="' + it.image + '" alt="">' : '') + '</div>';
          html += '<div class="recap-side"><div class="answer-box"><div class="qtext-col"><h2>Эталон</h2><div class="answer">' + it.answerHtml + '</div>' +
            (String(it.commentHtml || '').replace(/<[^>]+>/g, '').trim() ? '<div class="comment">' + it.commentHtml + '</div>' : '') +
            '</div>' + (it.answerImage ? '<img class="qimg" src="' + it.answerImage + '" alt="">' : '') + '</div>';
          html += '<div class="result-teams">' + it.teamResults.map((r) =>
            '<div class="team-result ' + (r.correct === true ? 'yes' : r.correct === false ? 'no' : 'none') + '"><b>' + esc(r.name) + '</b><span>' +
            (r.correct === true ? 'ответила' : r.correct === false ? 'не ответила' : 'не отмечено') + '</span></div>').join('') + '</div>';
          if (it.level >= 2) {
            if (it.author) html += '<div class="reveal">Шпион — <b>' + esc(it.author.login) + '</b> (' + esc(it.author.teamName) + ') · личные очки: ' + it.authorPoints + '</div>';
            html += it.accusations.length
              ? '<ul class="accusations">' + it.accusations.map((a) =>
                  '<li class="' + (a.correct ? 'ok' : 'bad') + '">' + esc(a.accuser) + ' → ' + esc(a.suspect) + ' — ' +
                  (a.correct ? 'верно' : 'неверно') + ' · обвинителю <span class="' + (a.accuserPoints > 0 ? 'plus' : a.accuserPoints < 0 ? 'minus' : '') + '">' + (a.accuserPoints > 0 ? '+' : '') + a.accuserPoints +
                  '</span> · автору <span class="' + (a.authorPoints > 0 ? 'plus' : a.authorPoints < 0 ? 'minus' : '') + '">' + (a.authorPoints > 0 ? '+' : '') + a.authorPoints + '</span></li>').join('') + '</ul>'
              : '<p class="muted">Обвинений не было</p>';
            if (it.points && it.points.length) {
              const rows = it.points;
              const half = Math.ceil(rows.length / 2);
              const table = (list) => '<table class="scores points"><tr><th>Игрок</th><th>Очки</th></tr>' +
                list.map((r) => '<tr><td>' + esc(r.login) + '<span class="sub">' + esc(r.teamName || '') + '</span></td><td class="' + (r.points > 0 ? 'plus' : 'minus') + '">' + (r.points > 0 ? '+' : '') + r.points + '</td></tr>').join('') + '</table>';
              html += '<div class="points-wrap">' + (rows.length > 8 ? table(rows.slice(0, half)) + table(rows.slice(half)) : table(rows)) + '</div>';
            }
          }
          html += '</div></article>';
        }
        return html + '</section>';
      }
      case 'TOTALS': {
        // Игроки — столбцы, показатели — строки: с ростом числа игроков таблица растёт вправо
        // медленнее, а шрифт уменьшается (--cols), чтобы всё влезало на ТВ без скролла.
        const t = v.totals;
        const winners = new Set(t.winners);
        const cell = (r, key) => '<td' + (winners.has(r.login) ? ' class="win"' : '') + '>' + r[key] + '</td>';
        const header = '<tr><th>Игрок</th>' + t.rows.map((r) => '<th>' + esc(r.login) + '<span class="sub">' + esc(r.teamName) + '</span></th>').join('') + '</tr>';
        return '<section class="stage center totals"><h1 class="huge">Итоги</h1>' +
          '<table class="scores totals" style="--cols:' + (t.rows.length + 1) + '">' + header +
          '<tr><th>Командные</th>' + t.rows.map((r) => cell(r, 'teamPoints')).join('') + '</tr>' +
          '<tr><th>Личные</th>' + t.rows.map((r) => cell(r, 'personal')).join('') + '</tr>' +
          '<tr><th>Обвинения</th>' + t.rows.map((r) => cell(r, 'accusation')).join('') + '</tr>' +
          '<tr class="total"><th>Сумма</th>' + t.rows.map((r) => '<td' + (winners.has(r.login) ? ' class="win"' : '') + '><b>' + r.total + '</b></td>').join('') + '</tr></table>' +
          '<h2 class="winner">Победитель: ' + t.winners.map(esc).join(', ') + '</h2></section>';
      }
      default:
        return '<section class="stage center"><h1 class="huge">' + esc(v.eventName) + '</h1></section>';
    }
  }
  window.ViewsTv = { render, rulesPages };
})();
