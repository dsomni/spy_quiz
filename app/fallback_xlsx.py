"""Резервная таблица events/<id>/fallback/<id>_scores.xlsx (раздел 10.2).

Ведущий вводит данные только в подсвеченные ячейки; всё остальное считается формулами,
совместимыми с Excel и LibreOffice (INDEX/MATCH, SUMIFS, COUNTIFS, IF, IFERROR, RANK).
"""

from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill, Protection
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .service import EventData

INPUT_FILL = PatternFill("solid", fgColor="FFF3B0")
HEAD_FILL = PatternFill("solid", fgColor="D9E2F3")
HEAD_FONT = Font(bold=True)
ACC_MAX = 200  # строк обвинений
ROSTER_MAX = 40  # строк игроков
RECAP_SLOTS = 6  # обвинителей на вопрос в разборе
TEAMS = ("А", "Б")


def _sheet(wb: Workbook, title: str, protected=True, state="visible"):
    ws = wb.create_sheet(title)
    ws.sheet_state = state
    if protected:
        ws.protection.sheet = True
    return ws


def _head(ws, row: int, titles: list[str]) -> None:
    for col, t in enumerate(titles, start=1):
        c = ws.cell(row=row, column=col, value=t)
        c.font = HEAD_FONT
        c.fill = HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical="top")


def _input(ws, ref: str, value=None, number_format=None):
    c = ws[ref]
    if value is not None:
        c.value = value
    c.protection = Protection(locked=False)
    c.fill = INPUT_FILL
    if number_format:
        c.number_format = number_format
    return c


def _list_validation(ws, formula: str, cells: str, prompt: str = "") -> None:
    # В OOXML разделитель инлайн-списка — запятая («"0,1"»), не «;».
    dv = DataValidation(type="list", formula1=formula, allow_blank=True, showErrorMessage=True)
    if prompt:
        dv.promptTitle, dv.prompt, dv.showInputMessage = "Ввод", prompt, True
    ws.add_data_validation(dv)
    dv.add(cells)


def build(
    path: Path, event: dict, data: EventData, logins: list[str], team_names: dict, rules: str
) -> Path:
    wb = Workbook()
    wb.remove(wb.active)
    wb.calculation.fullCalcOnLoad = True  # пересчёт формул при открытии
    eid = event["id"]
    rounds = data.rounds
    n = len(data.questions)
    q = f"'{eid}'"  # не используется в формулах, но пригождается в именах
    del q

    # ---------- Управление ----------
    ctrl = _sheet(wb, "Управление")
    ctrl["A1"] = "Управление игрой"
    ctrl["A1"].font = Font(bold=True, size=14)
    ctrl["A2"], ctrl["A3"] = "Название команды А", "Название команды Б"
    _input(ctrl, "B2", team_names.get(1) or "Команда А")
    _input(ctrl, "B3", team_names.get(2) or "Команда Б")
    ctrl["A5"] = "Раскрыть личные очки (0 = скрыты, 1 = показать)"
    _input(ctrl, "B5", 0)
    _list_validation(ctrl, '"0,1"', "B5", "0 — до финала, 1 — на разборе")
    last_roster = ROSTER_MAX + 2
    ctrl["A8"], ctrl["B8"] = "Игроков в команде А", f'=COUNTIF(Команды!$B$3:$B${last_roster},"А")'
    ctrl["A9"], ctrl["B9"] = "Игроков в команде Б", f'=COUNTIF(Команды!$B$3:$B${last_roster},"Б")'
    ctrl["A10"] = "Капитанов в команде А"
    ctrl["B10"] = f'=COUNTIFS(Команды!$B$3:$B${last_roster},"А",Команды!$C$3:$C${last_roster},"да")'
    ctrl["A11"] = "Капитанов в команде Б"
    ctrl["B11"] = f'=COUNTIFS(Команды!$B$3:$B${last_roster},"Б",Команды!$C$3:$C${last_roster},"да")'
    ctrl["A12"], ctrl["B12"] = (
        "Ошибок в обвинениях",
        f'=COUNTIF(Обвинения!$E$3:$E${ACC_MAX + 2},"ОШИБКА")',
    )

    ctrl["A13"] = "Итог проверок"
    ctrl["B13"] = '=IF(AND(B8>0,B9>0,B10=1,B11=1,B12=0),"OK","ПРОВЕРЬТЕ")'
    ctrl.conditional_formatting.add(
        "B13",
        CellIsRule(
            operator="equal", formula=['"OK"'], fill=PatternFill("solid", fgColor="C6EFCE")
        ),
    )
    ctrl.conditional_formatting.add(
        "B13",
        CellIsRule(
            operator="equal",
            formula=['"ПРОВЕРЬТЕ"'],
            fill=PatternFill("solid", fgColor="F8CBAD"),
        ),
    )
    ctrl["A15"] = "Порядок работы (жёлтые ячейки — для ввода)"
    for i, line in enumerate(
        [
            "1. Лист «Команды»: расставьте игроков по командам А/Б, отметьте капитанов (по одному).",  # noqa: E501
            "2. Во время игры на листах РР1… отмечайте верные ответы команд (1/0) после проверки.",
            "3. Лист «Обвинения»: вводите раунд, обвинителя, вопрос № и подозреваемого построчно.",
            "4. Лист «Очки команд» — для показа после раундов.",
            "5. На разборе поставьте «Раскрыть личные очки» = 1 и лист «Разбор» — «Показать до вопроса №».",  # noqa: E501
        ],
        start=16,
    ):
        ctrl.cell(row=i, column=1, value=line)
    ctrl.column_dimensions["A"].width = 44
    ctrl.column_dimensions["B"].width = 40

    # ---------- Команды ----------
    teams_ws = _sheet(wb, "Команды")
    _head(teams_ws, 2, ["Логин", "Команда (А/Б)", "Капитан (да/нет)", "Без вопросов"])
    roster = logins[:ROSTER_MAX] + [""] * max(0, ROSTER_MAX - len(logins))
    for i, login in enumerate(roster, start=3):
        _input(teams_ws, f"A{i}", login or None)
        _input(teams_ws, f"B{i}")
        _input(teams_ws, f"C{i}")
        teams_ws.cell(
            row=i,
            column=4,
            value=f'=IF(A{i}="","",IF(COUNTIF(_Авторы!$B$2:$B${n + 1},A{i})=0,"да","—"))',
        )
    _list_validation(teams_ws, '"А,Б"', f"B3:B{ROSTER_MAX + 2}")
    _list_validation(teams_ws, '"да,нет"', f"C3:C{ROSTER_MAX + 2}")
    teams_ws.column_dimensions["A"].width = 20
    for col in "BCD":
        teams_ws.column_dimensions[col].width = 18

    # ---------- Скрытые листы ----------
    authors = _sheet(wb, "_Авторы", protected=False, state="veryHidden")
    _head(authors, 1, ["№", "Id", "Автор", "Раунд"])
    for i, question in enumerate(data.questions, start=2):
        authors.cell(row=i, column=1, value=question.num)
        authors.cell(row=i, column=2, value=question.id)
        authors.cell(row=i, column=3, value=question.author)
        authors.cell(row=i, column=4, value=question.round)
    calc = _sheet(wb, "_Расчёт", protected=False, state="hidden")
    _head(
        calc,
        1,
        [
            "№",
            "Раунд",
            "Автор",
            "Команда автора",
            "А верно",
            "Б верно",
            "Своя команда верно",
            "Другая команда верно",
            "Личные очки автора",
        ],
    )
    for i, question in enumerate(data.questions, start=2):
        r = question.round
        last = 2 + len(rounds[r - 1])
        calc.cell(row=i, column=1, value=question.num)
        calc.cell(row=i, column=2, value=r)
        calc.cell(row=i, column=3, value=f"=_Авторы!C{i}")
        calc.cell(
            row=i,
            column=4,
            value=f'=IFERROR(INDEX(Команды!$B$3:$B${ROSTER_MAX + 2},MATCH(C{i},Команды!$A$3:$A${ROSTER_MAX + 2},0)),"")',  # noqa: E501
        )
        calc.cell(
            row=i,
            column=5,
            value=f'=IFERROR(INDEX(Р{r}!$C$3:$C${last},MATCH(A{i},Р{r}!$A$3:$A${last},0)),"")',
        )
        calc.cell(
            row=i,
            column=6,
            value=f'=IFERROR(INDEX(Р{r}!$D$3:$D${last},MATCH(A{i},Р{r}!$A$3:$A${last},0)),"")',
        )
        calc.cell(row=i, column=7, value=f'=IF(D{i}="А",E{i},F{i})')
        calc.cell(row=i, column=8, value=f'=IF(D{i}="А",F{i},E{i})')
        calc.cell(
            row=i, column=9, value=f'=IF(OR(G{i}="",H{i}=""),"",IF(G{i}=1,-1,IF(H{i}=1,2,0)))'
        )

    # ---------- Листы раундов ----------
    for r, qs in enumerate(rounds, start=1):
        ws = _sheet(wb, f"Р{r}")
        _head(
            ws,
            2,
            [
                "№",
                "Вопрос",
                "Команда А верно? (1/0)",
                "Команда Б верно? (1/0)",
                "Очки команды А",
                "Очки команды Б",
                "Личные очки автора",
            ],
        )
        ws["A1"] = f"Раунд {r}"
        ws["A1"].font = Font(bold=True, size=14)
        for i, question in enumerate(qs, start=3):
            ws.cell(row=i, column=1, value=question.num)
            ws.cell(row=i, column=2, value=_title(question)).alignment = Alignment(wrap_text=True)
            _input(ws, f"C{i}")
            _input(ws, f"D{i}")
            ws.cell(row=i, column=5, value=f"=IF(C{i}=1,1,0)")
            ws.cell(row=i, column=6, value=f"=IF(D{i}=1,1,0)")
            ws.cell(
                row=i,
                column=7,
                value=f'=IF(OR(C{i}="",D{i}=""),"",INDEX(_Расчёт!$I$2:$I${n + 1},MATCH(A{i},_Расчёт!$A$2:$A${n + 1},0)))',  # noqa: E501
            )
        _list_validation(ws, '"0,1"', f"C3:D{2 + len(qs)}", "1 — верно, 0 — неверно")
        ws.column_dimensions["B"].width = 60
        for col in "ACDEFG":
            ws.column_dimensions[col].width = 12
        ws.conditional_formatting.add(
            f"C3:D{2 + len(qs)}",
            CellIsRule(
                operator="equal", formula=['"ОШИБКА"'], fill=PatternFill("solid", fgColor="F8CBAD")
            ),
        )

    # ---------- Обвинения ----------
    acc = _sheet(wb, "Обвинения")
    _head(
        acc,
        2,
        [
            "Раунд",
            "Обвинитель (логин)",
            "Вопрос №",
            "Подозреваемый (логин)",
            "Допустимость",
            "Верно/неверно",
            "Очки обвинителю",
            "Очки автору",
            "№ по вопросу",
        ],
    )
    acc["A1"] = "Обвинения: по одной строке на обвинение. Пропуск — отсутствие строки."
    acc["A1"].font = Font(bold=True, size=12)
    last = ACC_MAX + 2
    roster_ref = f"Команды!$A$3:$A${ROSTER_MAX + 2}"
    team_ref = f"Команды!$B$3:$B${ROSTER_MAX + 2}"
    for i in range(3, last + 1):
        for col in "ABCD":
            _input(acc, f"{col}{i}")
        acc.cell(
            row=i,
            column=5,
            value=(
                f'=IF(COUNTA(A{i}:D{i})=0,"",IF(OR(A{i}="",B{i}="",C{i}="",D{i}=""),"ОШИБКА",'
                f'IF(COUNTIFS($A$3:$A${last},A{i},$B$3:$B${last},B{i})>1,"ОШИБКА",'
                f'IF(B{i}=D{i},"ОШИБКА",'
                f'IF(IFERROR(INDEX({team_ref},MATCH(B{i},{roster_ref},0)),"")<>IFERROR(INDEX({team_ref},MATCH(D{i},{roster_ref},0)),"!"),"ОШИБКА",'  # noqa: E501
                f'IF(IFERROR(INDEX(_Расчёт!$B$2:$B${n + 1},MATCH(C{i},_Расчёт!$A$2:$A${n + 1},0)),"")<>A{i},"ОШИБКА",'  # noqa: E501
                f'IF(COUNTIF(_Авторы!$C$2:$C${n + 1},D{i})=0,"ОШИБКА","OK")))))))'
            ),
        )
        acc.cell(
            row=i,
            column=6,
            value=f'=IF(E{i}<>"OK","",IF(IFERROR(INDEX(_Авторы!$C$2:$C${n + 1},MATCH(C{i},_Авторы!$A$2:$A${n + 1},0)),"")=D{i},"верно","неверно"))',  # noqa: E501
        )
        acc.cell(row=i, column=7, value=f'=IF(E{i}<>"OK",0,IF(F{i}="верно",3,-1))')
        acc.cell(row=i, column=8, value=f'=IF(E{i}<>"OK",0,IF(F{i}="верно",-2,0))')
        acc.cell(row=i, column=9, value=f'=IF(C{i}="","",COUNTIFS($C$3:C{i},C{i}))')
    acc.column_dimensions["I"].hidden = True
    _list_validation(acc, '"1,2,3,4,5,6"', f"A3:A{last}")
    _list_validation(acc, f"={roster_ref}", f"B3:B{last}")
    _list_validation(acc, f"=_Авторы!$A$2:$A${n + 1}", f"C3:C{last}")
    _list_validation(acc, f"={roster_ref}", f"D3:D{last}")
    acc.conditional_formatting.add(
        f"E3:E{last}",
        CellIsRule(
            operator="equal", formula=['"ОШИБКА"'], fill=PatternFill("solid", fgColor="F8CBAD")
        ),
    )
    for col, w in zip("ABCDEFGH", (8, 20, 10, 20, 14, 14, 14, 12), strict=True):
        acc.column_dimensions[col].width = w

    # ---------- Очки команд ----------
    sc = _sheet(wb, "Очки команд")
    sc["A1"] = "Командные очки по раундам"
    sc["A1"].font = Font(bold=True, size=14)
    _head(sc, 3, ["Раунд", "=Управление!B2", "=Управление!B3"])
    sc["B3"], sc["C3"] = "=Управление!B2", "=Управление!B3"
    for cell in ("B3", "C3"):
        sc[cell].font = HEAD_FONT
        sc[cell].fill = HEAD_FILL
    for r, qs in enumerate(rounds, start=1):
        row = 3 + r
        last_r = 2 + len(qs)
        sc.cell(row=row, column=1, value=r)
        sc.cell(row=row, column=2, value=f"=SUM(Р{r}!E3:E{last_r})")
        sc.cell(row=row, column=3, value=f"=SUM(Р{r}!F3:F{last_r})")
    total_row = 4 + len(rounds)
    sc.cell(row=total_row, column=1, value="Итого").font = HEAD_FONT
    for col in "BC":
        c = sc[f"{col}{total_row}"]
        c.value = f"=SUM({col}4:{col}{total_row - 1})"
        c.font = HEAD_FONT
    chart = BarChart()
    chart.title = "Очки команд по раундам"
    chart.add_data(
        Reference(sc, min_col=2, max_col=3, min_row=3, max_row=total_row - 1), titles_from_data=True
    )
    chart.set_categories(Reference(sc, min_col=1, min_row=4, max_row=total_row - 1))
    chart.height, chart.width = 8, 16
    sc.add_chart(chart, "E3")
    sc.column_dimensions["A"].width = 12
    sc.column_dimensions["B"].width = 24
    sc.column_dimensions["C"].width = 24

    # ---------- Личные ----------
    pers = _sheet(wb, "Личные")
    _head(
        pers,
        2,
        [
            "Игрок",
            "Команда",
            "Командные очки",
            "Личные очки за вопросы",
            "Очки за обвинения",
            "Сумма",
            "Место",
        ],
    )
    reveal = "Управление!$B$5"
    for i in range(3, ROSTER_MAX + 3):
        pers.cell(row=i, column=1, value=f'=IF(Команды!A{i}="","",Команды!A{i})')
        pers.cell(row=i, column=2, value=f'=IF(A{i}="","",Команды!B{i})')
        pers.cell(
            row=i,
            column=3,
            value=f'=IF(A{i}="","",IF(B{i}="А",\'Очки команд\'!$B${total_row},\'Очки команд\'!$C${total_row}))',  # noqa: E501
        )
        pers.cell(
            row=i,
            column=4,
            value=f'=IF(A{i}="","",IF({reveal}=1,SUMIFS(_Расчёт!$I$2:$I${n + 1},_Расчёт!$C$2:$C${n + 1},A{i}),"—"))',  # noqa: E501
        )
        pers.cell(
            row=i,
            column=5,
            value=f'=IF(A{i}="","",IF({reveal}=1,SUMIFS(Обвинения!$G$3:$G${last},Обвинения!$B$3:$B${last},A{i})+SUMIFS(Обвинения!$H$3:$H${last},Обвинения!$D$3:$D${last},A{i}),"—"))',  # noqa: E501
        )
        pers.cell(row=i, column=6, value=f'=IF(A{i}="","",IF({reveal}=1,C{i}+D{i}+E{i},"—"))')
        pers.cell(
            row=i,
            column=7,
            value=f'=IF(OR(F{i}="—",F{i}=""),"—",RANK(F{i},$F$3:$F${ROSTER_MAX + 2}))',
        )
    pers.column_dimensions["A"].width = 20
    for col in "BCDEFG":
        pers.column_dimensions[col].width = 16

    # ---------- Разбор ----------
    rec = _sheet(wb, "Разбор")
    rec["A1"] = "Разбор вопросов"
    rec["A1"].font = Font(bold=True, size=14)
    rec["A2"] = "Показать до вопроса №"
    _input(rec, "B2", 0)
    _list_validation(rec, f"=_Авторы!$A$2:$A${n + 1}", "B2")
    headers = ["№", "Автор (шпион)", "Своя команда", "Другая команда", "Личные очки автора"]
    for j in range(1, RECAP_SLOTS + 1):
        headers += [f"Обвинитель {j}", f"Верно? {j}", f"Очки {j}"]
    _head(rec, 4, headers)
    acc_last = last
    for i in range(n):
        row = 5 + i
        num = i + 1
        rec.cell(row=row, column=1, value=f'=IF(OR({reveal}<>1,$B$2<{num}),"",{num})')
        rec.cell(row=row, column=2, value=f'=IF(A{row}="","",_Авторы!C{num + 1})')
        rec.cell(
            row=row,
            column=3,
            value=f'=IF(A{row}="","",IF(_Расчёт!G{num + 1}=1,"ответила","не ответила"))',
        )
        rec.cell(
            row=row,
            column=4,
            value=f'=IF(A{row}="","",IF(_Расчёт!H{num + 1}=1,"ответила","не ответила"))',
        )
        rec.cell(row=row, column=5, value=f'=IF(A{row}="","",_Расчёт!I{num + 1})')
        for j in range(1, RECAP_SLOTS + 1):
            col = 5 + (j - 1) * 3
            match = f"MATCH(1,INDEX((Обвинения!$C$3:$C${acc_last}=$A{row})*(Обвинения!$I$3:$I${acc_last}={j}),0),0)"  # noqa: E501
            rec.cell(
                row=row,
                column=col + 1,
                value=f'=IF($A{row}="","",IFERROR(INDEX(Обвинения!$B$3:$B${acc_last},{match}),""))',
            )
            rec.cell(
                row=row,
                column=col + 2,
                value=f'=IF({get_column_letter(col + 1)}{row}="","",INDEX(Обвинения!$F$3:$F${acc_last},{match}))',  # noqa: E501
            )
            rec.cell(
                row=row,
                column=col + 3,
                value=f'=IF({get_column_letter(col + 1)}{row}="","",INDEX(Обвинения!$G$3:$G${acc_last},{match}))',  # noqa: E501
            )
    rec.column_dimensions["A"].width = 6
    rec.column_dimensions["B"].width = 20
    for col in "CDE":
        rec.column_dimensions[col].width = 18

    # ---------- Правила ----------
    rules_ws = _sheet(wb, "Правила")
    for i, line in enumerate(rules.splitlines(), start=1):
        c = rules_ws.cell(row=i, column=1, value=line.lstrip("# ").strip() or None)
        if line.startswith("#"):
            c.font = Font(bold=True, size=14)
    rules_ws.column_dimensions["A"].width = 110

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def _title(question) -> str:
    from .sanitize import text_of

    title = text_of(question.question_html) or f"Вопрос {question.num}"
    return title if len(title) <= 90 else title[:90].rstrip() + "…"
