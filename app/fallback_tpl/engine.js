/* Состояние, фазы, таймеры, сохранение в localStorage и синхронизация ТВ (BroadcastChannel + storage). */
(function () {
  'use strict';
  const PUB_TEXT = document.getElementById('pub').textContent;
  const PUB = JSON.parse(PUB_TEXT);
  const SEC = JSON.parse(new TextDecoder().decode(
    Uint8Array.from(atob(document.getElementById('sec').textContent.trim()), (c) => c.charCodeAt(0))
  ));
  // ключ состояния включает хеш содержимого #pub: другой файл того же мероприятия (другие вопросы
  // или состав) не подхватит старое состояние; кнопка «Сначала» остаётся для сброса вручную
  function fnv1a(str) {
    let h = 0x811c9dc5;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h.toString(16).padStart(8, '0');
  }
  const KEY = 'spyquiz:' + PUB.event.id + ':' + fnv1a(PUB_TEXT);
  const TV = /[?&]tv(?:&|$|=)/.test(location.search);
  const ALL = [].concat.apply([], PUB.rounds);
  const ANSWER_WINDOW = 10;
  const RECAP_AUTO_MS = 5000;
  const AUTHORS = new Set(Object.values(SEC.authors));
  const normalizeLogin = (login) => String(login ?? '').trim().toLowerCase();
  const hasQuestions = (login) => AUTHORS.has(normalizeLogin(login));
  const now = () => Date.now();
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const textOf = (html) => String(html || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();

  let channel = null;
  try {
    channel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('spyquiz-' + PUB.event.id) : null;
  } catch (e) {
    channel = null;
  }

  function freshState() {
    return {
      v: 1,
      phase: 'SETUP',
      round: 0,
      pos: 0,
      teams: { 1: PUB.team_names[0], 2: PUB.team_names[1] },
      players: PUB.roster.map((p) => ({ login: normalizeLogin(p.login), team: p.team, captain: !!p.captain })),
      deadline: null,
      pausedLeft: null,
      marks: {},
      slips: {},
      recap: { step: 0 },
      autoStepAt: null,
      fired: null,
      rulesPage: 0,
      savedAt: null,
      log: [],
    };
  }

  function load() {
    try {
      const raw = localStorage.getItem(KEY);
      if (raw) {
        const s = JSON.parse(raw);
        if (s && s.v === 1 && s.phase) {
          const merged = Object.assign(freshState(), s);
          merged.players = (Array.isArray(s.players) ? s.players : []).map((p) => ({ ...p, login: normalizeLogin(p.login) }));
          return merged;
        }
      }
    } catch (e) {
      /* повреждённое состояние — начинаем заново */
    }
    return freshState();
  }

  let state = load();
  let view = null;

  function roundQuestions(s) {
    return PUB.rounds[(s || state).round - 1] || [];
  }

  // ---------- таймер ----------
  function startTimer(sec) {
    state.deadline = now() + sec * 1000;
    state.pausedLeft = null;
  }
  function pause() {
    if (state.pausedLeft == null && state.deadline != null) {
      state.pausedLeft = Math.max(0, state.deadline - now());
      state.deadline = null;
    }
  }
  function resume() {
    if (state.pausedLeft != null) {
      state.deadline = now() + state.pausedLeft;
      state.pausedLeft = null;
    }
  }
  function adjust(ms) {
    if (state.deadline != null) state.deadline = Math.max(now(), state.deadline + ms);
    else if (state.pausedLeft != null) state.pausedLeft = Math.max(0, state.pausedLeft + ms);
  }
  function leftMs() {
    if (state.pausedLeft != null) return state.pausedLeft;
    if (state.deadline == null) return 0;
    return Math.max(0, state.deadline - now());
  }
  function timerTotal() {
    if (state.phase === 'Q_DISCUSS') {
      const q = roundQuestions()[state.pos];
      return q ? q.time_sec : 60;
    }
    return ANSWER_WINDOW;
  }

  // ---------- переходы ----------
  function setPhase(phase) {
    state.phase = phase;
    state.fired = null;
    if (phase !== 'RULES') state.rulesPage = 0;
  }
  function advanceQuestion() {
    const qs = roundQuestions();
    if (state.pos < qs.length - 1) {
      state.pos += 1;
      setPhase('Q_DISCUSS');
      startTimer(qs[state.pos].time_sec);
    } else {
      setPhase('MOLE');
      state.deadline = null;
      state.pausedLeft = null;
    }
  }
  function recapTotal() {
    return 2 * ALL.length + 1;  // последний шаг — сводка обвинений отдельным экраном
  }
  function recapNext() {
    if (state.recap.step < recapTotal()) {
      state.recap.step += 1;
      state.autoStepAt = state.autoStepAt != null && state.recap.step < recapTotal() ? now() + RECAP_AUTO_MS : null;
    } else {
      setPhase('TOTALS');
      state.autoStepAt = null;
    }
  }
  function checks(s) {
    const problems = [];
    for (const t of [1, 2]) {
      const members = s.players.filter((p) => p.team === t);
      const captains = members.filter((p) => p.captain);
      if (!members.length) problems.push('В команде ' + t + ' нет игроков');
      if (captains.length !== 1) problems.push('В команде ' + t + ' капитанов: ' + captains.length + ' (нужен один)');
    }
    const seen = new Set();
    for (const p of s.players) {
      const login = p.login.trim();
      if (!login) problems.push('Пустой логин игрока');
      else if (seen.has(login)) problems.push('Логин повторяется: ' + login);
      seen.add(login);
    }
    const authorsInTeams = s.players.some((p) => (p.team === 1 || p.team === 2) && hasQuestions(p.login));
    if (!authorsInTeams) problems.push('Нет игроков с вопросами — обвинения невозможны');
    for (const t of [1, 2]) if (!String(s.teams[t] || '').trim()) problems.push('Нет названия у команды ' + t);
    return problems;
  }
  /* Предупреждения (не блокируют старт): авторы без активного игрока в команде — их вопросы играют,
     но личные очки и обвинения по ним невозможны */
  function warnings(s) {
    const inTeams = new Set(s.players.filter((p) => p.team === 1 || p.team === 2).map((p) => normalizeLogin(p.login)));
    const missing = [...AUTHORS].filter((a) => !inTeams.has(a)).sort();
    return missing.length
      ? ['Авторы не в игре: ' + missing.join(', ') + ' — их вопросы играют, но личные очки и обвинения по ним невозможны']
      : [];
  }
  function startGame(force) {
    if (!force && checks(state).length) return;
    state.round = 1;
    state.pos = 0;
    state.recap = { step: 0 };
    setPhase('ROUND');
    state.deadline = null;
    state.pausedLeft = null;
  }

  const CMDS = {
    start() { setPhase('TITLE'); },
    next(data) {
      switch (state.phase) {
        case 'TITLE': state.rulesPage = 0; setPhase('RULES'); break;
        case 'RULES': {
          const pages = ViewsTv.rulesPages(PUB.rules_html);
          if (state.rulesPage < pages.length - 1) state.rulesPage += 1;
          else setPhase('TEAMS');
          break;
        }
        case 'TEAMS': startGame(!!(data && data.force)); break;
        case 'ROUND': state.pos = 0; setPhase('Q_DISCUSS'); startTimer(roundQuestions()[0].time_sec); break;
        case 'Q_DISCUSS':
        case 'Q_ANSWER': advanceQuestion(); break;
        case 'MOLE': state.pos = 0; setPhase('REVIEW'); break;
        case 'REVIEW': if (state.pos < roundQuestions().length - 1) { state.pos += 1; } else { setPhase('SCORES'); } break;
        case 'SCORES':
          if (state.round < PUB.rounds.length) { state.round += 1; state.pos = 0; setPhase('ROUND'); }
          else setPhase('SLIPS');
          break;
        case 'SLIPS': state.recap = { step: 0 }; setPhase('RECAP'); break;
        case 'RECAP': recapNext(); break;
        default: break;
      }
    },
    back() {
      switch (state.phase) {
        case 'RULES': if (state.rulesPage > 0) state.rulesPage -= 1; else setPhase('TITLE'); break;
        case 'TEAMS': state.rulesPage = 0; setPhase('RULES'); break;
        case 'ROUND': if (state.round > 1) { state.round -= 1; state.pos = roundQuestions().length - 1; setPhase('REVIEW'); } break;
        case 'REVIEW': if (state.pos > 0) state.pos -= 1; else setPhase('MOLE'); break;
        case 'SCORES': state.pos = 0; setPhase('REVIEW'); break;
        case 'RECAP': if (state.recap.step > 0) { state.recap.step -= 1; state.autoStepAt = null; } else setPhase('SLIPS'); break;
        default: break;
      }
    },
    pause() { if (state.phase === 'Q_DISCUSS') state.pausedLeft != null ? resume() : pause(); },
    plus30() { if (state.phase === 'Q_DISCUSS') adjust(30000); },
    minus30() { if (state.phase === 'Q_DISCUSS') adjust(-30000); },
    skip() { if (state.phase === 'Q_DISCUSS' || state.phase === 'Q_ANSWER') advanceQuestion(); },
    team(d) { const p = state.players[Number(d.i)]; if (p) { p.team = Number(d.team) || null; if (!p.team) p.captain = false; } },
    captain(d) {
      const p = state.players[Number(d.i)];
      if (!p || !p.team) return;
      if (p.captain) p.captain = false;
      else { for (const o of state.players) if (o.team === p.team) o.captain = false; p.captain = true; }
    },
    teamName(d) { const name = String(d.name || '').trim(); if (name) state.teams[Number(d.idx)] = name; },
    addPlayer(d) {
      const login = String(d.login || '').trim().toLowerCase();  // авторы в #sec — в нижнем регистре
      if (!login) return;
      if (state.players.some((p) => p.login === login)) return;
      state.players.push({ login, team: null, captain: false });
    },
    removePlayer(d) { state.players.splice(Number(d.i), 1); },
    mark(d) {
      // кнопка передаёт явное значение (data-correct="1" | "0"); повторное нажатие на активную снимает
      const q = roundQuestions()[state.pos];
      if (!q || state.phase !== 'REVIEW') return;
      const key = q.key + '|' + d.team;
      const value = d.correct === '1';
      if (state.marks[key] === value) delete state.marks[key];
      else state.marks[key] = value;
    },
    slip(d) {
      const key = d.round + '|' + d.login;
      const cur = state.slips[key] || {};
      if (typeof d.checked === 'boolean') { state.slips[key] = d.checked ? { skip: true } : {}; }
      else {
        const next = Object.assign({}, cur);
        delete next.skip;
        if (d.field === 'q') d.q ? (next.q = Number(d.q)) : delete next.q;
        if (d.field === 'suspect') d.suspect ? (next.suspect = d.suspect) : delete next.suspect;
        state.slips[key] = next;
      }
      if (!Object.keys(state.slips[key]).length) delete state.slips[key];
    },
    auto() {
      if (state.phase !== 'RECAP') return;
      state.autoStepAt = state.autoStepAt == null ? now() + RECAP_AUTO_MS : null;
    },
    openTv() { window.open(location.href.split('?')[0] + '?tv', 'tv'); },
    fullscreen() { const el = document.documentElement; if (document.fullscreenElement) document.exitFullscreen(); else if (el.requestFullscreen) el.requestFullscreen(); },
    reset() {
      state = freshState();
    },
  };

  function cmd(name, data) {
    const fn = CMDS[name];
    if (!fn) return;
    notice = null;
    fn(data || {});
    save();
  }

  // ---------- публичное представление (то, что уходит на ТВ) ----------
  function publicView(s) {
    const scores = Scoring.compute(PUB, SEC, s);
    const qs = roundQuestions(s);
    const v = {
      phase: s.phase,
      round: s.round,
      roundsTotal: PUB.rounds.length,
      pos: s.pos,
      posTotal: qs.length,
      step: s.recap.step,
      eventName: PUB.event.name,
      teams: { 1: s.teams[1], 2: s.teams[2] },
      players: s.players.map((p) => ({ login: p.login, team: p.team, captain: !!p.captain })),
      rulesHtml: PUB.rules_html,
      rulesPage: s.rulesPage || 0,
      timer: null,
      question: null,
      review: null,
      mole: null,
      scores: null,
      recap: null,
      totals: null,
    };
    if (s.phase === 'Q_DISCUSS' || s.phase === 'Q_ANSWER') {
      const q = qs[s.pos];
      if (q) {
        v.question = { num: q.num, round: q.round, timeSec: q.time_sec, html: q.question_html, image: q.question_image };
        v.timer = { deadline: s.deadline, pausedLeft: s.pausedLeft, total: s.phase === 'Q_DISCUSS' ? q.time_sec : ANSWER_WINDOW };
      }
    }
    if (s.phase === 'REVIEW') {
      const q = qs[s.pos];
      if (q) {
        v.review = { num: q.num, html: q.question_html, image: q.question_image, answerHtml: q.answer_html, acceptedHtml: q.accepted_html, commentHtml: q.comment_html, answerImage: q.answer_image, marks: { 1: s.marks[q.key + '|1'], 2: s.marks[q.key + '|2'] } };
      }
    }
    if (s.phase === 'MOLE') v.mole = { questions: qs.map((q) => ({ num: q.num, title: textOf(q.question_html).slice(0, 70) })) };
    if (s.phase === 'SCORES' || s.phase === 'RECAP' || s.phase === 'TOTALS') {
      v.scores = {
        names: v.teams,
        rounds: Array.from({ length: s.round || 0 }, (_, i) => i + 1).map((r) => ({ round: r, points: { 1: (scores.teamByRound[r] || { 1: 0, 2: 0 })[1], 2: (scores.teamByRound[r] || { 1: 0, 2: 0 })[2] } })),
        total: scores.teamTotal,
      };
    }
    if (s.phase === 'RECAP') {
      const entries = [];
      ALL.forEach((q, i) => {
        const level = Math.min(2, Math.max(0, s.recap.step - 2 * i));
        if (level < 1) return;
        const author = SEC.authors[q.key];
        const authorTeam = s.players.find((p) => p.login === author)?.team;
        const other = authorTeam === 1 ? 2 : 1;
        const item = {
          num: q.num, title: textOf(q.question_html).slice(0, 70), level,
          answerHtml: q.answer_html, commentHtml: q.comment_html,
          authorTeamCorrect: !!(authorTeam && s.marks[q.key + '|' + authorTeam]),
          otherTeamCorrect: !!(authorTeam && s.marks[q.key + '|' + other]),
        };
        if (level >= 2) {
          const inTeams = authorTeam === 1 || authorTeam === 2;
          const other = inTeams ? (authorTeam === 1 ? 2 : 1) : null;
          const both = inTeams && s.marks[q.key + '|' + authorTeam] !== undefined && s.marks[q.key + '|' + other] !== undefined;
          item.author = inTeams ? { login: author, teamName: s.teams[authorTeam] } : null;
          item.authorPoints = both ? Scoring.authorPoints(!!s.marks[q.key + '|' + authorTeam], !!s.marks[q.key + '|' + other]) : 0;
          item.accusations = [];
          for (const key of Object.keys(s.slips)) {
            const sep = key.indexOf('|');
            const login = key.slice(sep + 1);
            const slip = s.slips[key];
            const teamOf = new Map(s.players.filter((p) => p.team === 1 || p.team === 2).map((p) => [p.login, p.team]));
            if (!Scoring.slipIsValid(PUB, SEC, s, Number(key.slice(0, sep)), login, slip, teamOf)) continue;
            if (slip.q !== q.num) continue;
            const correct = slip.suspect === author;
            item.accusations.push({ accuser: login, suspect: slip.suspect, correct, accuserPoints: correct ? Scoring.CORRECT_ACCUSER : Scoring.WRONG_ACCUSER, authorPoints: correct ? Scoring.CORRECT_AUTHOR : 0 });
          }
        }
        entries.push(item);
      });
      let summary = null;
      if (s.recap.step >= recapTotal()) {
        summary = s.players.filter((p) => p.team === 1 || p.team === 2).map((p) => {
          let correct = 0, wrong = 0;
          for (const key of Object.keys(s.slips)) {
            const sep = key.indexOf('|');
            if (key.slice(sep + 1) !== p.login) continue;
            const teamOf = new Map(s.players.filter((x) => x.team === 1 || x.team === 2).map((x) => [x.login, x.team]));
            const slip = s.slips[key];
            if (!Scoring.slipIsValid(PUB, SEC, s, Number(key.slice(0, sep)), p.login, slip, teamOf)) continue;
            if (SEC.authors['q' + slip.q] === slip.suspect) correct += 1; else wrong += 1;
          }
          return { login: p.login, correct, wrong, points: scores.accusation[p.login] };
        });
      }
      v.recap = { step: s.recap.step, total: recapTotal(), entries, summary, auto: s.autoStepAt != null };
    }
    if (s.phase === 'TOTALS') {
      const rows = s.players.filter((p) => p.team === 1 || p.team === 2).map((p) => ({ login: p.login, team: p.team, teamName: s.teams[p.team], teamPoints: scores.teamTotal[p.team], personal: scores.personal[p.login], accusation: scores.accusation[p.login], total: scores.total[p.login] }));
      rows.sort((a, b) => b.total - a.total || (a.login < b.login ? -1 : 1));
      v.totals = { rows, winners: scores.winners };
    }
    return v;
  }
  // ---------- загрузка состояния из приложения (events/<id>/fallback/<id>_state.json) ----------
  // Фазы приложения -> фазы kit: раунды играются заново (вопросы раунда), REVIEW сохраняет шаг,
  // RECAP идёт через ввод листков (SLIPS), TOTALS сразу показывает итоги.
  const SNAPSHOT_PHASE = {
    READY: 'ROUND', Q_DISCUSS: 'ROUND', Q_ANSWER: 'ROUND', Q_WAIT: 'ROUND',
    MOLE: 'MOLE', REVIEW: 'REVIEW', SCORES: 'SCORES', RECAP: 'SLIPS', TOTALS: 'TOTALS', SETUP: 'TEAMS',
  };
  let notice = null;  // {text, kind} — показывается на пульте до следующей команды

  function loadSnapshot(text) {
    let data;
    try {
      data = JSON.parse(text);
    } catch (e) {
      throw new Error('файл не является JSON');
    }
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('это не снимок состояния');
    if (String(data.event_id) !== String(PUB.event.id)) {
      throw new Error('снимок для мероприятия «' + data.event_id + '», а этот файл — «' + PUB.event.id + '»');
    }
    const phase = SNAPSHOT_PHASE[data.phase];
    if (!phase) throw new Error('неизвестная фаза «' + data.phase + '»');
    const teams = { 1: state.teams[1], 2: state.teams[2] };
    for (const t of [1, 2]) {
      const name = data.teams && data.teams[String(t)];
      if (typeof name === 'string' && name.trim()) teams[t] = name.trim();
    }
    let players = state.players;
    if (Array.isArray(data.players) && data.players.length) {
      players = data.players.filter((p) => p && p.login).map((p) => {
        const team = Number(p.team);
        return { login: normalizeLogin(p.login), team: team === 1 || team === 2 ? team : null, captain: !!p.captain };
      });
      if (!players.length) throw new Error('в снимке нет ни одного игрока');
    }
    const marks = {};
    for (const key of Object.keys(data.marks || {})) {
      if (/^q\d+\|[12]$/.test(key) && typeof data.marks[key] === 'boolean') marks[key] = data.marks[key];
    }
    const slips = {};
    for (const key of Object.keys(data.slips || {})) {
      const slip = data.slips[key];
      if (!/^\d+\|.+$/.test(key) || !slip || typeof slip !== 'object') continue;
      if (slip.skip === true) slips[key] = { skip: true };
      else if (Number.isInteger(slip.q) && typeof slip.suspect === 'string' && slip.suspect) {
        slips[key] = { q: slip.q, suspect: normalizeLogin(slip.suspect) };
      }
    }
    const round = Number.isInteger(data.round) && data.round >= 1 && data.round <= PUB.rounds.length ? data.round : 1;
    const next = Object.assign(freshState(), {
      phase, round, pos: 0, step: 0, teams, players, marks, slips,
      deadline: null, pausedLeft: null, autoStepAt: null, fired: null, recap: { step: 0 },
    });
    if (phase === 'REVIEW') {
      const count = (PUB.rounds[round - 1] || []).length;
      next.pos = Math.min(Math.max(Number(data.step) || 0, 0), Math.max(0, count - 1));
    }
    state = next;
    notice = { text: 'Состояние загружено (версия ' + data.version + '): ' + phase, kind: 'ok' };
    save();
  }

  // ---------- отрисовка ----------
  function renderTimers() {
    if (!view || !view.timer) return;
    const left = view.timer.pausedLeft != null ? view.timer.pausedLeft : Math.max(0, (view.timer.deadline ?? now()) - now());
    const secs = Math.ceil(left / 1000);
    const pct = Math.min(1, left / (view.timer.total * 1000)) * 100;
    document.querySelectorAll('[data-timer-num]').forEach((el) => { if (el.textContent !== String(secs)) el.textContent = secs; });
    document.querySelectorAll('[data-timer-fill]').forEach((el) => { el.style.width = pct + '%'; });
    document.querySelectorAll('.timer').forEach((el) => el.classList.toggle('red', left <= 10000));
    document.querySelectorAll('[data-timer-note]').forEach((el) => { el.textContent = view.timer.pausedLeft != null ? 'Пауза' : ''; });
  }
  // Длинный вопрос на ТВ не должен обрезаться: уменьшаем шрифт текста, пока он не влезет
  // в оставшуюся высоту .qbody. Минимум — 24 px.
  function fitQuestionText() {
    if (!TV) return;
    const qbody = document.querySelector('#tv .stage.question .qbody');
    const qtext = document.querySelector('#tv .stage.question .qtext');
    if (!qbody || !qtext) return;
    qtext.style.fontSize = '';
    let size = parseFloat(getComputedStyle(qtext).fontSize);
    const min = 24;
    for (let i = 0; i < 20 && qbody.scrollHeight > qbody.clientHeight + 1 && size > min; i++) {
      size = Math.max(min, size * 0.92);
      qtext.style.fontSize = size + 'px';
    }
  }

  // Длинный вопрос и эталон на ТВ не должны обрезаться: уменьшаем шрифт текстовых блоков
  // REVIEW, пока вопрос и answer-box не влезут в свою grid-строку.
  function fitReviewText() {
    if (!TV) return;
    const stage = document.querySelector('#tv .stage.review');
    if (!stage) return;
    const qtext = stage.querySelector('.qtext');
    const box = stage.querySelector('.answer-box');
    if (!qtext || !box) return;
    const els = Array.from(box.querySelectorAll('h2, .answer, .accepted, .comment'));
    qtext.style.fontSize = '';
    els.forEach((el) => { el.style.fontSize = ''; });
    const qtextBase = parseFloat(getComputedStyle(qtext).fontSize);
    const bases = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
    let scale = 1;
    for (let i = 0; i < 20; i++) {
      qtext.style.fontSize = qtextBase * scale + 'px';
      els.forEach((el, j) => { el.style.fontSize = bases[j] * scale + 'px'; });
      if (qtext.scrollHeight <= box.clientHeight + 1 && box.scrollHeight <= box.clientHeight + 1) break;
      if (scale <= 0.4) break;
      scale *= 0.92;
    }
  }

  // Длинный разбор на ТВ не должен обрезаться: уменьшаем шрифт текстовых блоков recap-статьи,
  // пока она не влезет в высоту под заголовком.
  function fitRecapText() {
    if (!TV) return;
    const item = document.querySelector('#tv .stage.recap .recap-item');
    if (!item) return;
    const stage = item.closest('.stage');
    const title = stage && stage.querySelector('h1');
    if (!stage || !title) return;
    const cs = getComputedStyle(stage);
    const ts = getComputedStyle(title);
    const titleOuter = title.offsetHeight + (parseFloat(ts.marginTop) || 0) + (parseFloat(ts.marginBottom) || 0);
    const avail = stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom)
      - titleOuter - (parseFloat(cs.rowGap) || 0);
    const els = Array.from(item.querySelectorAll('.qhead, .answer-box h2, .answer, .comment, .result, .reveal, .accusations, .muted'));
    els.forEach((el) => { el.style.fontSize = ''; });
    const bases = els.map((el) => parseFloat(getComputedStyle(el).fontSize));
    let scale = 1;
    for (let i = 0; i < 20; i++) {
      els.forEach((el, j) => { el.style.fontSize = bases[j] * scale + 'px'; });
      if (item.scrollHeight <= avail + 1) break;
      if (scale <= 0.35) break;
      scale *= 0.92;
    }
  }

  // Длинные правила на ТВ не должны обрезаться: уменьшаем шрифт .rules-body,
  // пока текст не влезет по высоте и ширине (в колонках контент уходит вправо).
  function fitRulesText() {
    if (!TV) return;
    const body = document.querySelector('#tv .rules-body');
    if (!body) return;
    body.style.fontSize = '';
    let size = parseFloat(getComputedStyle(body).fontSize);
    const min = 24;
    for (let i = 0; i < 20; i++) {
      if (body.scrollHeight <= body.clientHeight + 1 && body.scrollWidth <= body.clientWidth + 1) break;
      if (size <= min) break;
      size = Math.max(min, size * 0.92);
      body.style.fontSize = size + 'px';
    }
  }

  function render() {
    view = publicView(state);
    if (TV) {
      document.getElementById('tv').innerHTML = ViewsTv.render(view);
      document.body.className = 'mode-tv phase-' + state.phase.toLowerCase();
      fitQuestionText();
      fitReviewText();
      fitRecapText();
      fitRulesText();
    } else {
      let host = ViewsHost.render(state, view, checks(state), warnings(state));
      if (notice) host = host.replace('<h2>Управление</h2>', '<h2>Управление</h2><p class="checks ' + (notice.kind === 'bad' ? 'bad' : 'ok') + '">' + esc(notice.text) + '</p>');
      notice = null;
      document.getElementById('host').innerHTML = host;
      document.body.className = 'mode-host phase-' + state.phase.toLowerCase();
    }
    document.title = PUB.event.name + ' — ' + (TV ? 'ТВ' : 'пульт');
    renderTimers();
  }
  function tick() {
    if (!TV) {
      if (state.deadline != null && state.pausedLeft == null && now() >= state.deadline) {
        const key = state.phase + ':' + state.round + ':' + state.pos;
        if (state.fired !== key) {
          state.fired = key;
          if (state.phase === 'Q_DISCUSS') { setPhase('Q_ANSWER'); startTimer(ANSWER_WINDOW); }
          else if (state.phase === 'Q_ANSWER') { advanceQuestion(); }
          save();
          return;
        }
      }
      if (state.phase === 'RECAP' && state.autoStepAt != null && now() >= state.autoStepAt) { recapNext(); save(); return; }
    }
    renderTimers();
  }
  function save() {
    state.savedAt = Date.now();
    try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (e) { /*quota*/ }
    if (channel) { try { channel.postMessage({ type: 'pub', pub: publicView(state) }); } catch (e) { /* ignore */ } }
    render();
  }

  // ---------- синхронизация ----------
  if (channel) {
    channel.onmessage = (ev) => {
      const m = ev.data || {};
      if (m.type === 'hello' && !TV) { channel.postMessage({ type: 'pub', pub: publicView(state) }); return; }
      if (m.type === 'pub' && m.pub) {
        if (TV) { view = m.pub; document.getElementById('tv').innerHTML = ViewsTv.render(view); document.body.className = 'mode-tv phase-' + String(view.phase).toLowerCase(); fitQuestionText(); fitReviewText(); fitRecapText(); fitRulesText(); renderTimers(); }
        else { state = load(); render(); }
      }
    };
  }
  window.addEventListener('storage', (e) => {
    if (e.key !== KEY) return;
    const fresh = load();
    if (TV) { view = publicView(fresh); document.getElementById('tv').innerHTML = ViewsTv.render(view); document.body.className = 'mode-tv phase-' + String(view.phase).toLowerCase(); fitQuestionText(); fitReviewText(); fitRecapText(); fitRulesText(); renderTimers(); }
    else { state = fresh; render(); }
  });

  // ---------- ввод ----------
  const root = document.getElementById(TV ? 'tv' : 'host');
  root.addEventListener('click', (e) => {
    const b = e.target.closest('[data-cmd]');
    if (!b) return;
    const data = {};
    for (const a of b.attributes) if (a.name.startsWith('data-') && a.name !== 'data-cmd') data[a.name.slice(5)] = a.value;
    cmd(b.getAttribute('data-cmd'), data);
  });
  // Контракт: data-* атрибуты -> data.<имя>; для <select>/<input> ещё data.value и data[<data-field>] = value;
  // для чекбокса — data.checked (boolean). Команды читают только именованные поля.
  root.addEventListener('change', (e) => {
    const el = e.target.closest('[data-change]');
    if (!el) return;
    const data = {};
    for (const a of el.attributes) if (a.name.startsWith('data-') && a.name !== 'data-change') data[a.name.slice(5)] = a.value;
    if (el.type === 'checkbox') data.checked = el.checked;
    else {
      data.value = el.value;
      const field = el.getAttribute('data-field');
      if (field) data[field] = el.value;
    }
    cmd(el.getAttribute('data-change'), data);
  });
  root.addEventListener('submit', (e) => {
    const f = e.target.closest('form[data-form]');
    if (!f) return;
    e.preventDefault();
    const data = {};
    for (const el of f.querySelectorAll('input,select')) if (el.name) data[el.name] = el.value;
    cmd(f.getAttribute('data-form'), data);
  });
  if (!TV) {
    document.addEventListener('keydown', (e) => {
      const t = e.target;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      const k = e.key;
      if (k === ' ' || k === 'ArrowRight') { e.preventDefault(); cmd('next'); }
      else if (k === 'ArrowLeft') { e.preventDefault(); cmd('back'); }
      else if (k === 'p' || k === 'P' || k === 'з' || k === 'З') { cmd('pause'); }
      else if (k === '+' || k === '=') { cmd('plus30'); }
      else if (k === '-' || k === '_') { cmd('minus30'); }
      else if (k === 'f' || k === 'F' || k === 'а' || k === 'А') { cmd('fullscreen'); }
      else if (k === 't' || k === 'T' || k === 'е' || k === 'Е') { cmd('openTv'); }
      else if (k === '?') { const d = document.querySelector('.keys-help'); if (d) d.open = !d.open; }
      else if (state.phase === 'REVIEW' && ['1', '2', '3', '4'].includes(k)) {
        cmd('mark', { team: k <= '2' ? '1' : '2', correct: (k === '1' || k === '3') ? '1' : '0' });
      }
    });
  }
  if (channel && TV) { try { channel.postMessage({ type: 'hello' }); } catch (e) { /* ignore */ } }

  window.SpyQuiz = { PUB, SEC, KEY, TV, CMDS, cmd, publicView, checks, warnings, render, tick, now, loadSnapshot,
    get state() { return state; },
    get view() { return view; },  // последнее публичное представление (на ТВ — полученное от пульта)
    set state(s) { state = s; save(); } };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
  // Screen Wake Lock для пульта и ТВ-окна: экран не гаснет во время игры; отсутствие API и ошибки
  // молча игнорируем, после возврата вкладки запрос повторяем
  async function requestWakeLock() {
    try {
      if (!('wakeLock' in navigator)) return;
      await navigator.wakeLock.request('screen');
    } catch (e) {
      /* не критично */
    }
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') requestWakeLock();
  });
  function init() {
    render();
    tick();
    setInterval(tick, 200);
    window.addEventListener('resize', () => { fitQuestionText(); fitReviewText(); fitRecapText(); fitRulesText(); });
    requestWakeLock();
  }
})();
