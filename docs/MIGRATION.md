# Миграция на дизайн v2.1

Источник истины — `chgk_moles_design_v2_1.pdf`. Этот файл описывает, что происходит с кодом,
написанным по предыдущему ТЗ и дополнениям.

## Остаётся как есть

| Файл | Почему |
|------|--------|
| `app/sanitize.py` | Готовый санитайзер (раздел 5 старого ТЗ), не меняется |
| `app/loader.py` | Проверка `questions.json`, `min_per_author` уже параметр |
| `app/scoring.py` | Чистые функции; меняется только константа `CORRECT_ACCUSATION_ACCUSER = 3` |
| `template.pptx`, `scripts/make_template.py`, `docs/TEMPLATE.md` | Шаблон для авторов |
| `app/mock.py` (с правками) | Мок: 4 игрока, 4 автора по 2 вопроса |
| `scripts/dev.*`, `scripts/docker-*.sh`, `Dockerfile`, `docker-compose.yml` | Запуск |

## Удаляется

| Файл / модуль | Причина |
|---------------|---------|
| `app/ws.py`, `app/views.py`, `app/state.py` | WebSocket, хаб и слепки по ролям заменены опросом HTML-фрагментов и серверным рендером |
| `tests/test_ws.py`, `tests/test_views.py`, `tests/test_state.py`, `tests/test_service.py` | Заменены на `test_game.py`, `test_render.py`, `test_flow.py` |
| cookie-сессии ведущего, токены игроков, `claims` второго устройства | Роль определяется путём; claim убран (раздел 11) |
| Таблицы `questions`, `mole_done`, `claims`, `game_state`, столбцы `host_token` | Вопросы читаются из JSON, готовность считается из `accusations` и `skips` |
| `uvicorn[standard]` | WebSocket-зависимости больше не нужны |

## Переписывается

| Модуль | Что теперь |
|--------|------------|
| `app/db.py` | Схема раздела 4.2: `events(host_slug, seed, min_per_author)`, `players`, `teams`, `game`, `answers`, `marks`, `accusations`, `skips` |
| `app/game.py` (новый) | Фазы SETUP…TOTALS, глобальный `threading.Lock`, ленивый `tick()` без фоновых задач, команды ведущего и игроков |
| `app/render.py` + `app/templates/` (новые) | Jinja2-фрагменты для ТВ, игрока, пульта, админки; запрещённые данные в шаблон не передаются |
| `app/main.py` | Пути `/admin/{HOST_KEY}`, `/e/{id}/h/{slug}`, `/e/{id}/tv`, `/e/{id}/join`, `/e/{id}/p/{login}`, `.../frag?v=`, POST-команды, QR (segno) |
| `app/fallback_xlsx.py`, `app/fallback_pptx.py` (новые) | Резервный комплект |
| `README.md` | Полностью по v2.1 |

## Порядок работы

Шаг 0 — этот файл; 1 — очки и правила; 2 — база; 3 — `game.py`; 4 — транспорт; 5 — рендер;
6 — мок и резервный комплект; 7 — тесты и README. После каждого шага — ruff, pytest, коммит.
