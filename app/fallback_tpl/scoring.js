/* Порт app/scoring.py: чистые функции без DOM. Совместимость проверяется тестом на паритет с Python. */
(function () {
  'use strict';
  const CORRECT_ACCUSER = 3, CORRECT_AUTHOR = -2, WRONG_ACCUSER = -1;

  function authorPoints(own, other) {
    return own ? -1 : other ? 2 : 0;
  }

  function flat(pub) {
    return [].concat.apply([], pub.rounds);
  }

  /* Листок валиден по тем же правилам, что game.accuse: вопрос из раунда, подозреваемый из своей
     команды, не сам игрок, подозреваемый писал вопросы. Пропуск и пустая строка не считаются. */
  function slipIsValid(pub, secret, state, roundNo, login, slip, teamOf) {
    if (!slip || slip.skip || !slip.suspect) return false;
    const suspect = slip.suspect;
    if (!teamOf.has(login) || !teamOf.has(suspect)) return false;
    if (login === suspect || teamOf.get(login) !== teamOf.get(suspect)) return false;
    if (!Object.prototype.hasOwnProperty.call(secret.authors, 'q' + slip.q)) return false;
    const author = secret.authors['q' + slip.q];
    if (!Object.values(secret.authors).includes(suspect)) return false;
    const q = (pub.rounds[roundNo - 1] || []).find((x) => x.num === slip.q);
    if (!q || secret.authors[q.key] !== author) return false;
    return true;
  }

  /* state.marks: {"q1|1": true/false}; state.slips: {"<round>|<login>": {q, suspect} | {skip: true}} */
  function compute(pub, secret, state) {
    const players = state.players.filter((p) => p.team === 1 || p.team === 2);
    const teamOf = new Map(players.map((p) => [p.login, p.team]));
    const qs = flat(pub);
    const teams = [1, 2];
    const teamByRound = {}, teamTotal = { 1: 0, 2: 0 };
    const personal = {}, accusation = {}, total = {};
    for (const p of players) {
      personal[p.login] = 0;
      accusation[p.login] = 0;
    }
    for (const q of qs) {
      const m1 = state.marks[q.key + '|1'], m2 = state.marks[q.key + '|2'];
      if (m1 === undefined || m2 === undefined) continue;
      for (const t of teams) {
        if (state.marks[q.key + '|' + t]) {
          teamByRound[q.round] = teamByRound[q.round] || { 1: 0, 2: 0 };
          teamByRound[q.round][t] += 1;
          teamTotal[t] += 1;
        }
      }
      const author = secret.authors[q.key];
      if (author !== undefined && teamOf.has(author)) {
        const own = teamOf.get(author);
        const enemy = teams.find((t) => t !== own);
        personal[author] += authorPoints(!!state.marks[q.key + '|' + own], !!state.marks[q.key + '|' + enemy]);
      }
    }
    for (const key of Object.keys(state.slips || {})) {
      const sep = key.indexOf('|');
      const roundNo = Number(key.slice(0, sep)), login = key.slice(sep + 1);
      const slip = state.slips[key];
      if (!slipIsValid(pub, secret, state, roundNo, login, slip, teamOf)) continue;
      const author = secret.authors['q' + slip.q];
      if (author === slip.suspect) {
        accusation[login] += CORRECT_ACCUSER;
        accusation[slip.suspect] += CORRECT_AUTHOR;
      } else {
        accusation[login] += WRONG_ACCUSER;
      }
    }
    for (const p of players) total[p.login] = teamTotal[p.team] + personal[p.login] + accusation[p.login];
    let best = null;
    for (const p of players) if (best === null || total[p.login] > best) best = total[p.login];
    const winners = players.filter((p) => total[p.login] === best).map((p) => p.login);
    return { teamByRound, teamTotal, personal, accusation, total, winners };
  }

  /* Очки игроков за один вопрос: командные (+1 каждому игроку команды с true, если отмечены обе),
     личные автора (authorPoints), обвинения по валидным листкам с slip.q == q.num. */
  function questionPoints(pub, secret, state, q) {
    const players = state.players.filter((p) => p.team === 1 || p.team === 2);
    const teamOf = new Map(players.map((p) => [p.login, p.team]));
    const res = {};
    for (const p of players) res[p.login] = 0;
    const m1 = state.marks[q.key + '|1'], m2 = state.marks[q.key + '|2'];
    if (m1 !== undefined && m2 !== undefined) {
      for (const t of [1, 2]) {
        if (!state.marks[q.key + '|' + t]) continue;
        for (const p of players) if (p.team === t) res[p.login] += 1;
      }
      const author = secret.authors[q.key];
      if (author !== undefined && teamOf.has(author)) {
        const own = teamOf.get(author), enemy = own === 1 ? 2 : 1;
        res[author] += authorPoints(!!state.marks[q.key + '|' + own], !!state.marks[q.key + '|' + enemy]);
      }
    }
    for (const key of Object.keys(state.slips || {})) {
      const sep = key.indexOf('|');
      const roundNo = Number(key.slice(0, sep)), login = key.slice(sep + 1);
      const slip = state.slips[key];
      if (!slipIsValid(pub, secret, state, roundNo, login, slip, teamOf)) continue;
      if (slip.q !== q.num) continue;
      const author = secret.authors['q' + slip.q];
      if (author === slip.suspect) {
        res[login] += CORRECT_ACCUSER;
        res[slip.suspect] += CORRECT_AUTHOR;
      } else {
        res[login] += WRONG_ACCUSER;
      }
    }
    return res;
  }

  window.Scoring = { CORRECT_ACCUSER, CORRECT_AUTHOR, WRONG_ACCUSER, authorPoints, compute, questionPoints, slipIsValid };
})();
