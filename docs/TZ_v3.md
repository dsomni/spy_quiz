# ТЗ v3: починка приложения и резервного комплекта

Правила работы: отдельная ветка `fix/tz-v3`, один коммит на пункт, перед каждым коммитом `uv run ruff check . && uv run ruff format --check . && uv run pytest`. Приёмка — в конце файла.

## P0. Диагностика (подтверждена по коду)

1. **QR не появляются.** `app/main.py`: `segno...svg_inline()` отдаёт `<svg>` без `xmlns`; как `<img src=*.svg>` браузер такой SVG не рисует.
2. **Страницы мигают.** `_app_tv.html`: `hx-swap="outerHTML"` пересоздаёт весь `#app`, включая `<img>` QR и таймер. В `.timer-num` стоит `--`, а `tick()` вызывается раз в 250 мс и не вызывается в `htmx:afterSwap`, поэтому после каждой замены виден `--`.
3. **Excel: «половина не работает».** `fallback_xlsx.py`: списки валидации заданы как `"0;1"`, `"А;Б"`, `"да;нет"`, `"1;2;3;4;5;6"`. В OOXML разделитель в инлайн-списке — запятая, поэтому это один элемент `0;1`, а `showErrorMessage=True` запрещает ввод 1/0/А/Б/да. Плюс файл сохранён openpyxl без кэшированных значений: в Protected View и на телефоне формулы пустые.
4. **pptx: утечка авторов.** python-pptx пишет имя файла в `descr` (alt-текст) картинки; в моке видно `u1-1-q.png`, `u3-2-q.png` — логины авторов.
5. **pptx: таймеры.** GIF рисуется `ImageDraw.text` без шрифта (маленький bitmap-шрифт), воспроизводится не везде (PowerPoint Online, Keynote, превью).
6. **pptx: лишние поля.** Слайд «Команды» с `____`, строки `Команда 1: ____` на слайдах ответов, «логин» на слайде крота.

## P0-1. QR (app/main.py)

```python
import io

def _qr_svg(url: str) -> Response:
    buf = io.BytesIO()
    segno.make(url, error="m").save(buf, kind="svg", scale=10, border=2,
                                    dark="#121826", light="#ffffff")
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=300"})
```

Использовать в `qr_join` и `qr_host`. Тест: ответ содержит `xmlns="http://www.w3.org/2000/svg"`.

## P0-2. Мерцание

1. `app/static/app.js`: в `htmx:afterSwap` вызывать `readOffset(); tick();` синхронно.
2. `render.build_view`: считать начальное значение таймера на сервере и выводить в `_timer.html` (`<div class="timer-num">{{ v.timer_left }}</div>`, `style="width:{{ v.timer_pct }}%"`):

```python
if v["deadline_ts"] or v["paused"]:
    left = v["paused_left"] if v["paused"] else max(0.0, v["deadline_ts"] - now)
    total = v.get("timer_total") or 10
    v["timer_left"] = int(left + 0.999)
    v["timer_pct"] = round(min(1.0, left / total) * 100)
```

3. Обернуть блок QR в `<div id="qr-grid" hx-preserve>` (картинки не пересоздаются).
4. Вендорить idiomorph (`app/static/idiomorph-ext.min.js`), в `_app_*.html` поставить `hx-ext="morph" hx-swap="morph:outerHTML"`; в `base.html` подключить расширение. Альтернатива без morph: `htmx.config.defaultSwapDelay = 0; htmx.config.defaultSettleDelay = 0` и CSS без transition на `.stage`.
5. Проверить, что при неизменной версии сервер отдаёт 304 (тест `test_flow`: два запроса с `v=<текущая>` → 304).
6. Playwright-тест (dev-зависимость): открыть `/e/mock/tv`, 10 с считать события `htmx:afterSwap` при неизменной фазе — 0 замен; QR `img.naturalWidth > 0`.

## P1-1. Excel (app/fallback_xlsx.py)

```python
_list_validation(ctrl, '"0,1"', "B5", ...)
_list_validation(teams_ws, '"А,Б"', ...)
_list_validation(teams_ws, '"да,нет"', ...)
_list_validation(ws, '"0,1"', f"C3:D{2 + len(qs)}", ...)
_list_validation(acc, '"1,2,3,4,5,6"', f"A3:A{last}")
```

Листы `Р1…` в формулах всегда в кавычках: `'Р{r}'!$C$3`. Для списков по диапазону проверить, что `formula1` без ведущего `=` корректно открывается в Excel и LibreOffice (иначе `quote_sheetname`).

**Кэшированные значения.** `wb.calculation.fullCalcOnLoad = True`, затем после сборки прогнать через LibreOffice:

```bash
soffice --headless --convert-to xlsx:"Calc MS Excel 2007 XML" --outdir out/ in.xlsx
```

Проверить, что после этого сохранились защита листов, валидации, условное форматирование, скрытые/very hidden листы и диаграмма. Если нет — перейти на XlsxWriter (`write_formula(cell, formula, fmt, value)`) со значением, посчитанным `scoring.compute_scores`.

**Дружелюбность.** Названия команд — одна точка правды: `Управление!B2:B3`; в `Команды` выпадающий список `=Управление!$B$2:$B$3`; в формулах сравнивать с этими ячейками вместо литералов «А»/«Б». Условное форматирование `Управление!B13`: зелёный для `OK`, красный для `ПРОВЕРЬТЕ`. Легенда: жёлтая ячейка — ввод.

**Мок.** `make_fallback --demo`: заполнить `Команды` (u1,u3 → команда 1; u2,u4 → команда 2; капитаны u1,u2), отметки 1/0 и обвинения из сценария `app/mock.py`, чтобы все листы показывали числа. Тест: значения после пересчёта LibreOffice совпадают с `compute_scores`.

## P1-2. Презентация (app/fallback_pptx.py)

**Утечка авторов.** После каждого `add_picture`:

```python
def _anon(pic, name="Рисунок"):
    c = pic._element.nvPicPr.cNvPr
    c.set("descr", ""); c.set("name", name)
```

Тест: распаковать pptx и xlsx, `grep -r` по логинам авторов и именам `u\d+-\d+` во всех XML и именах частей — ноль совпадений.

**Таймеры.** Основной способ — нативная анимация (работает в PowerPoint и Impress, не зависит от GIF): прямоугольник-полоса с анимацией выхода Wipe длительностью `time_sec`, старт автоматически «после предыдущего». Порядок дочерних элементов `p:sld`: `cSld`, `clrMapOvr`, `p:transition`, `p:timing`. Скелет (сверить с эталоном, сохранённым в PowerPoint: `unzip` слайда с анимацией и скопировать `p:timing`):

```python
TIMING = '''<p:timing xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:tnLst><p:par>
<p:cTn id="1" dur="indefinite" restart="never" nodeType="tmRoot"><p:childTnLst>
<p:seq concurrent="1" nextAc="seek"><p:cTn id="2" dur="indefinite" nodeType="mainSeq"><p:childTnLst>
<p:par><p:cTn id="3" fill="hold"><p:stCondLst><p:cond delay="indefinite"/>
<p:cond evt="onBegin" delay="0"><p:tn val="2"/></p:cond></p:stCondLst><p:childTnLst>
<p:par><p:cTn id="4" fill="hold"><p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst>
<p:par><p:cTn id="5" presetID="22" presetClass="exit" presetSubtype="2" fill="hold" nodeType="afterEffect">
<p:stCondLst><p:cond delay="0"/></p:stCondLst><p:childTnLst>
<p:animEffect transition="out" filter="wipe(right)"><p:cBhvr><p:cTn id="6" dur="{ms}"/>
<p:tgtEl><p:spTgt spid="{spid}"/></p:tgtEl></p:cBhvr></p:animEffect>
<p:set><p:cBhvr><p:cTn id="7" dur="1" fill="hold"><p:stCondLst><p:cond delay="{ms_1}"/></p:stCondLst></p:cTn>
<p:tgtEl><p:spTgt spid="{spid}"/></p:tgtEl><p:attrNameLst><p:attrName>style.visibility</p:attrName></p:attrNameLst></p:cBhvr>
<p:to><p:strVal val="hidden"/></p:to></p:set>
</p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par></p:childTnLst></p:cTn></p:par>
</p:childTnLst></p:cTn><p:prevCondLst><p:cond evt="onPrev" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:prevCondLst>
<p:nextCondLst><p:cond evt="onNext" delay="0"><p:tgtEl><p:sldTgt/></p:tgtEl></p:cond></p:nextCondLst></p:seq>
</p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>'''
```

Цифры: крупная надпись «60 с» (статично) либо, по желанию, N текстовых блоков с `p:set visibility` на каждую секунду. Автопереход `p:transition advTm` оставить. GIF — только запасной вариант: шрифт `ImageFont.load_default(size=96)` (Pillow ≥ 10.1), последний кадр «0» без цикла.

**Лишние поля.** Убрать все `____` и «Команда k: ____» со слайдов ответов. Слайд «Команды»: если ростер известен (`--roster` или мок) — два столбца с логинами и названиями команд, иначе только крупные названия команд. Слайд крота: список логинов своей команды вместо слов «логин участника». Правила разбить на 2 слайда, шрифт ≥ 20 pt. Слайды «Счёт раунда»: крупная таблица, пустые ячейки «—», подпись «Заполняет ведущий по листу «Очки команд»».

## P2. Дизайн слайдов

Тёмный фон 1F2A44, белый текст, акцент C93B3B, шрифт Arial, вопрос ≥ 32 pt, номер вопроса и раунд в шапке, таймер справа внизу; один макет на тип слайда. Рендер в PNG через `soffice --convert-to pdf` + `pdftoppm` для визуальной проверки (артефакты не коммитить).

## Приёмка

- `/e/mock/tv`: QR видны, `htmx:afterSwap` без смены фазы = 0.
- Excel открывается в Excel и LibreOffice, 1/0/А/Б/да/нет вводятся, мок показывает числа, без `ПРОВЕРЬТЕ`.
- pptx: в слайд-шоу полоса таймера идёт, слайд переключается сам, логинов авторов нет нигде в архиве.
- ruff и pytest зелёные; README обновлён.
