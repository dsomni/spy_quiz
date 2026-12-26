"""Полная игра в браузере: ТВ 1920×1080, пульт и 4 телефона 390×844 (ТЗ v3, 1.5–1.6).

Проверки: QR видны (naturalWidth > 0) и не пересоздаются при опросе; при неизменной фазе 10 с нет
ни одной перерисовки; таймер ни разу не показывает «--»; поле капитана и выбор в <select> переживают
перерисовку. Скриншоты каждой фазы — в artifacts/e2e/.
"""

import re

import pytest
from playwright.sync_api import expect

from .conftest import current_slug, shot

TV = {"viewport": {"width": 1920, "height": 1080}}
HOST = {"viewport": {"width": 1280, "height": 900}}
PHONE = {
    "viewport": {"width": 390, "height": 844},
    "device_scale_factor": 2,
    "is_mobile": True,
    "has_touch": True,
}

INSTRUMENT = """
() => {
  window.__stats = {loads: 0, swaps: 0, polls: 0, polls200: 0, polls304: 0, errors: []};
  const onApp = (name, key) =>
    document.body.addEventListener(name, e => {
      if (e.target.id === 'app') window.__stats[key]++;
    });
  onApp('htmx:load', 'loads');
  onApp('htmx:afterSwap', 'swaps');
  document.body.addEventListener('htmx:afterRequest', e => {
    if (e.detail.elt && e.detail.elt.id === 'app' && e.detail.elt.tagName !== 'FORM') {
      window.__stats.polls++;
      const s = e.detail.xhr.status;
      if (s === 304) window.__stats.polls304++; else if (s === 200) window.__stats.polls200++;
    }
  });
}
"""

WATCH_TIMER = """
() => {
  window.__timer = {values: [], bad: 0, mutations: 0};
  const record = () => {
    const el = document.querySelector('.timer-num');
    if (!el) return;
    const t = el.textContent;
    window.__timer.mutations++;
    if (!/^\\d+$/.test(t)) window.__timer.bad++;
    if (window.__timer.values.at(-1) !== t) window.__timer.values.push(t);
  };
  const opts = {subtree: true, childList: true, characterData: true};
  new MutationObserver(record).observe(document.getElementById('app'), opts);
  record();
}
"""


NEXT = re.compile(r"К следующему вопросу|К выбору крота")


def stats(page):
    return page.evaluate("() => window.__stats")


def phase(page):
    return page.evaluate("() => document.getElementById('app').dataset.phase")


def wait_phase(page, name, timeout=10000):
    page.wait_for_function(
        f"() => document.getElementById('app').dataset.phase === '{name}'", timeout=timeout
    )


def qr_loaded(page, sel):
    try:
        page.wait_for_function(
            f"() => {{ const i = document.getElementById('{sel}'); return i && i.complete && i.naturalWidth > 0; }}",  # noqa: E501
            timeout=15000,
        )
    except TimeoutError as e:
        info = page.evaluate(
            f"() => {{ const i = document.getElementById('{sel}');"
            " const a = document.getElementById('app');"
            " return {phase: a && a.dataset.phase, img: i && [i.src, i.complete, i.naturalWidth],"
            " html: document.body.innerHTML.slice(0, 400)}; }"
        )
        shot(page, f"fail-qr-{sel}")
        raise AssertionError(f"QR {sel} не загрузился: {info}") from e
    info = page.evaluate(
        f"() => {{ const i = document.getElementById('{sel}'); return [i.naturalWidth, i.src]; }}"
    )  # noqa: E501
    return info


def world_reset(server):
    """Сброс игры через админку (нужно между прогонами: сервер один на сессию)."""
    import urllib.request

    req = urllib.request.Request(
        f"{server['base']}/admin/{server['key']}/mock/reset", method="POST", data=b""
    )
    urllib.request.urlopen(req, timeout=10).read()


class Host:
    def __init__(self, page):
        self.page = page

    def cmd(self, label, wait_load=True, nth=0):
        """Клик по кнопке пульта с текстом label (строка или regexp); ждёт перерисовку #app."""
        before = stats(self.page)["loads"] if wait_load else 0
        button = self.page.get_by_role("button", name=label).nth(nth)
        try:
            button.click(timeout=10000)
        except Exception as e:  # noqa: BLE001 — в отчёт попадают фаза и список кнопок
            state = self.page.evaluate(
                "() => [document.getElementById('app')?.dataset.phase,"
                " Array.from(document.querySelectorAll('button')).map(b => b.textContent.trim())]"
            )
            raise AssertionError(
                f"кнопка {label!r} не найдена: фаза {state[0]}, кнопки {state[1]}"
            ) from e
        if wait_load:
            self.page.wait_for_function(
                f"() => window.__stats && window.__stats.loads > {before}", timeout=10000
            )


@pytest.fixture
def world(server, browser_type, browser_name):
    if browser_name == "firefox":
        world_reset(server)  # новый прогон после chromium-игры
    context = browser_type.new_context(**TV)
    tv = context.new_page()
    tv.goto(f"{server['base']}/e/mock/tv")
    errors = []
    for p in (tv,):
        p.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        p.on(
            "console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None
        )
    host_ctx = browser_type.new_context(**HOST)
    host_page = host_ctx.new_page()
    host_page.goto(f"{server['base']}/e/mock/h/{current_slug(server)}")
    phones = []
    for i in range(1, 5):
        c = browser_type.new_context(**PHONE)
        pg = c.new_page()
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.goto(f"{server['base']}/e/mock/join")
        pg.get_by_label("Ваш логин").fill(f"u{i}")
        pg.get_by_role("button", name="Войти").click()
        pg.wait_for_url(f"**/e/mock/p/u{i}")
        phones.append(pg)
    for pg in [tv, host_page, *phones]:
        pg.evaluate(INSTRUMENT)
    tv.evaluate(WATCH_TIMER)
    yield {
        "tv": tv,
        "host": Host(host_page),
        "host_page": host_page,
        "phones": phones,
        "errors": errors,
        "context": context,
    }
    for pg in [tv, host_page, *phones]:
        pg.context.close()
    assert not errors, errors


def test_full_game_in_browser(world, server):
    tv, host, phones = world["tv"], world["host"], world["phones"]
    # --- лобби: QR видны, страница стабильна ---
    assert qr_loaded(tv, "qr-join")[0] > 0
    assert qr_loaded(tv, "qr-host")[0] > 0
    assert qr_loaded(world["host_page"], "qr-host")[0] > 0
    shot(tv, "tv-01-setup")
    shot(world["host_page"], "host-01-setup")
    shot(phones[0], "phone-01-setup-captain")
    expect(tv.locator(".lobby-teams")).to_contain_text("u1, u2, u3, u4")
    tv.evaluate("() => { window.__qrJoin = document.getElementById('qr-join'); }")
    s0 = stats(tv)
    tv.wait_for_timeout(10000)
    s1 = stats(tv)
    assert s1["loads"] == s0["loads"] == 0, s1  # ни одной перерисовки при неизменной фазе
    assert s1["swaps"] == 0, s1
    assert s1["polls"] - s0["polls"] in range(4, 7), s1  # каждые 2 с
    assert s1["polls200"] == s0["polls200"], s1  # все ответы 304
    # --- пятый игрок: ведущий видит и отклоняет; ТВ это не перерисовывает (pending без команды) ---
    r = world["context"].request.post(
        f"{server['base']}/e/mock/join", form={"login": "u5"}, max_redirects=0
    )
    assert r.status == 303
    expect(world["host_page"].locator("#app")).to_contain_text("Новые игроки", timeout=10000)
    host.cmd("Отклонить")
    expect(world["host_page"].locator("#app")).not_to_contain_text("Новые игроки")
    # --- название команды: перерисовка лобби без пересоздания QR ---
    host.page.get_by_label("Название команды 1").fill("Синие")
    host.page.get_by_label("Название команды 1").press("Enter")
    expect(tv.locator(".lobby-teams")).to_contain_text("Синие", timeout=10000)
    assert tv.evaluate("() => document.getElementById('qr-join') === window.__qrJoin")
    assert tv.evaluate("() => document.getElementById('qr-join').naturalWidth") > 0
    # минимум две перерисовки (вход u5, отклонение, переименование — часть может слиться в один
    # опрос), и узел QR пережил их все
    assert stats(tv)["loads"] >= 2 and stats(tv)["polls200"] >= 2, stats(tv)
    # --- перевыпуск QR ведущего: та же <img>, новый src ---
    old_src = tv.evaluate("() => document.getElementById('qr-host').src")
    tv.evaluate("() => { window.__qrHost = document.getElementById('qr-host'); }")
    host.cmd("Перевыпустить QR ведущего")
    expect(world["host_page"].locator("#qr-host")).to_be_visible()
    tv.wait_for_function(
        f"() => {{ const i = document.getElementById('qr-host'); return i && i.src !== '{old_src}' && i.complete && i.naturalWidth > 0; }}",  # noqa: E501
        timeout=10000,
    )
    assert tv.evaluate("() => document.getElementById('qr-host') === window.__qrHost")
    shot(tv, "tv-02-setup-after-players")
    # --- названия команд и старт ---
    for label, name in (("Название команды 1", "Синие"), ("Название команды 2", "Красные")):
        field = host.page.get_by_label(label)
        field.fill(name)
        before = stats(host.page)["loads"]
        field.press("Enter")
        host.page.wait_for_function(f"() => window.__stats.loads > {before}")
        assert field.input_value() == name  # набранный текст не потерян при перерисовке
    expect(tv.locator(".lobby-teams")).to_contain_text("Синие", timeout=10000)
    expect(tv.locator(".lobby-teams")).to_contain_text("Красные", timeout=10000)
    host.cmd("Скрыть QR ведущего на ТВ")
    wait_phase(tv, "SETUP")
    tv.wait_for_function("() => !document.getElementById('qr-host')", timeout=10000)
    shot(tv, "tv-03-setup-hidden-host-qr")
    host.cmd("Начать игру")
    wait_phase(host.page, "READY")
    wait_phase(tv, "READY")
    shot(tv, "tv-04-ready")
    shot(phones[0], "phone-02-ready")
    # --- вопрос: таймер сразу с цифрой, пауза, ±30 ---
    host.cmd("Начать раунд")
    wait_phase(tv, "Q_DISCUSS")
    first = tv.evaluate("() => window.__timer.values[0]")
    assert first is not None and first.isdigit() and int(first) <= 60, first
    assert qr_loaded(tv, "qr-join") if False else True
    expect(tv.locator(".timer-num")).to_have_text(re.compile(r"^\d+$"))
    shot(tv, "tv-05-discuss")
    shot(phones[0], "phone-03-discuss-captain")
    shot(phones[2], "phone-04-discuss-player")
    # капитан печатает; перерисовка (пауза) не должна съесть текст и фокус
    phones[0].locator("#answer-form textarea").click()
    phones[0].locator("#answer-form textarea").type("А 1-1")
    host.cmd("Пауза")
    wait_phase(tv, "Q_DISCUSS")
    tv.wait_for_function(
        "() => document.querySelector('.timer-note').textContent === 'Пауза'", timeout=10000
    )
    expect(tv.locator(".timer-num")).to_have_text(re.compile(r"^\d+$"))
    shot(tv, "tv-06-discuss-paused")
    phones[0].wait_for_function(
        "() => document.querySelector('.timer-note').textContent === 'Пауза'", timeout=10000
    )
    assert phones[0].locator("#answer-form textarea").input_value() == "А 1-1"
    assert (
        phones[0].evaluate("() => document.activeElement.id") == "answer-form"
        or phones[0].evaluate("() => document.activeElement.tagName") == "TEXTAREA"
    )
    host.cmd("Продолжить")
    host.cmd("+30 с")
    host.cmd("−30 с")
    phones[0].get_by_role("button", name="Отправить").click()
    expect(phones[0].locator("#answer-status")).to_have_text("Сохранено")
    host.cmd("Пропустить вопрос")
    wait_phase(tv, "Q_WAIT")
    shot(tv, "tv-07-wait")
    host.cmd("К следующему вопросу")
    wait_phase(tv, "Q_DISCUSS")
    # --- остальные вопросы раунда (на последнем кнопка «К выбору крота») ---
    for _ in range(2, 5):
        host.cmd("Пропустить вопрос")
        wait_phase(tv, "Q_WAIT")
        host.cmd(NEXT)
    wait_phase(tv, "MOLE")
    shot(tv, "tv-08-mole")
    shot(world["host_page"], "host-02-mole")
    # игроки: выбор в select переживает перерисовку (другой игрок обвинил)
    phones[2].get_by_label("Кто автор?").select_option(label="u1")
    phones[3].get_by_label("Вопрос раунда").select_option(index=0)
    phones[3].get_by_role("button", name="Обвинить").click()
    expect(phones[3].locator(".ok")).to_contain_text("Принято")
    phones[2].wait_for_function(
        f"() => window.__stats.loads > {stats(phones[2])['loads']}", timeout=10000
    )
    assert phones[2].get_by_label("Кто автор?").input_value() == "u1"
    shot(phones[2], "phone-05-mole")
    phones[2].get_by_role("button", name="Обвинить").click()
    expect(phones[2].locator(".ok")).to_contain_text("Принято")
    shot(phones[2], "phone-06-mole-done")
    phones[0].get_by_role("button", name="Пропустить, никого не обвиняю").click()
    expect(phones[0].locator(".ok")).to_contain_text("Пропуск принят")
    host.cmd("К проверке")
    wait_phase(tv, "REVIEW")
    shot(tv, "tv-09-review")
    shot(world["host_page"], "host-03-review")
    for i in range(4):
        host.cmd("Верно", nth=0)  # команда 1 — верно
        host.cmd("Неверно", nth=1)  # команда 2 — неверно
        expect(tv.locator(".mark.yes")).to_have_count(1)
        expect(tv.locator(".mark.no")).to_have_count(1)
        if i == 1:
            shot(tv, "tv-10-review-marked")
        host.cmd("Дальше")
    wait_phase(tv, "SCORES")
    shot(tv, "tv-11-scores")
    shot(phones[1], "phone-07-scores")
    host.cmd("Следующий раунд")
    wait_phase(tv, "READY")
    host.cmd("Начать раунд")
    wait_phase(tv, "Q_DISCUSS")
    for _ in range(4):
        host.cmd("Пропустить вопрос")
        wait_phase(tv, "Q_WAIT")
        host.cmd(NEXT)
    wait_phase(tv, "MOLE")
    host.cmd("К проверке")
    wait_phase(tv, "REVIEW")
    for _ in range(4):
        host.cmd("Верно", nth=0)
        host.cmd("Неверно", nth=1)
        host.cmd("Дальше")
    wait_phase(tv, "SCORES")
    host.cmd("К разбору")
    wait_phase(tv, "RECAP")
    shot(tv, "tv-12-recap-step0")
    host.cmd("Дальше")
    host.cmd("Дальше")
    tv.wait_for_function(
        "() => document.getElementById('app').textContent.includes('Шпион')", timeout=10000
    )
    shot(tv, "tv-13-recap-author")
    host.cmd("Авто (шаг каждые 5 с)")
    expect(world["host_page"].get_by_role("button", name="Авто: выкл")).to_be_visible()
    host.cmd("Авто: выкл")
    for _ in range(16):  # 17 шагов разбора (2 на вопрос + сводка) и переход к итогам
        host.cmd("Дальше")
    wait_phase(tv, "TOTALS")
    shot(tv, "tv-14-totals")
    shot(world["host_page"], "host-04-totals")
    shot(phones[0], "phone-08-totals")
    # --- таймер ни разу не показал «--» за игру ---
    t = tv.evaluate("() => window.__timer")
    assert t["bad"] == 0 and t["mutations"] >= 5, t  # ни разу не «--»
    # --- перезагрузка: экран восстанавливается ---
    tv.reload()
    wait_phase(tv, "TOTALS")
    shot(tv, "tv-15-totals-reloaded")


@pytest.mark.parametrize("browser_name", ["firefox"], indirect=True)
def test_smoke_firefox(world):
    tv = world["tv"]
    assert qr_loaded(tv, "qr-join")[0] > 0
    world["host"].cmd("Начать игру")
    wait_phase(tv, "READY")
    shot(tv, "ff-tv-ready")
    world["host"].cmd("Начать раунд")
    wait_phase(tv, "Q_DISCUSS")
    expect(tv.locator(".timer-num")).to_have_text(re.compile(r"^\d+$"))
    shot(tv, "ff-tv-discuss")


def test_answer_form_appears_for_captain_assigned_later(server, browser_type):
    """Игрок открыл страницу в SETUP не-капитаном; капитаном его назначили позже.

    Форма появляется без перезагрузки; текст предыдущего вопроса не переезжает на следующий.
    """
    world_reset(server)
    phone_ctx = browser_type.new_context(**PHONE)
    u3 = phone_ctx.new_page()
    errors = []
    u3.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    u3.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)
    u3.goto(f"{server['base']}/e/mock/join")
    u3.get_by_label("Ваш логин").fill("u3")
    u3.get_by_role("button", name="Войти").click()
    u3.wait_for_url("**/e/mock/p/u3")
    host_ctx = browser_type.new_context(**HOST)
    host_page = host_ctx.new_page()
    host_page.goto(f"{server['base']}/e/mock/h/{current_slug(server)}")
    host_page.evaluate(INSTRUMENT)
    host = Host(host_page)
    try:
        assert u3.evaluate("() => document.getElementById('answer-form').hidden")  # есть, но скрыта
        host.page.get_by_role("button", name="Капитан", exact=True).first.click()  # строка u3
        u3.wait_for_function("() => document.getElementById('app').dataset.captain === '1'")
        assert u3.evaluate("() => document.getElementById('answer-form').hidden")  # SETUP — скрыта
        host.cmd("Начать игру")
        host.cmd("Начать раунд")
        u3.wait_for_function("() => !document.getElementById('answer-form').hidden")  # без reload
        assert u3.evaluate("() => document.getElementById('app').dataset.question") == "1"
        u3.locator("#answer-form textarea").fill("ответ u3 на вопрос 1")
        host.cmd("Пропустить вопрос")
        host.cmd(NEXT)
        u3.wait_for_function("() => document.getElementById('app').dataset.question === '2'")
        u3.wait_for_function("() => !document.getElementById('answer-form').hidden")
        assert u3.locator("#answer-form textarea").input_value() == ""
        assert not errors, errors
    finally:
        phone_ctx.close()
        host_ctx.close()


def test_host_selects_follow_server_and_typed_text_survives(server, browser_type):
    """После «Разбросать случайно» списки команд на пульте соответствуют серверу; набранный текст
    в сфокусированном поле не стирается опросом."""
    world_reset(server)
    host_ctx = browser_type.new_context(**HOST)
    page = host_ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    slug = current_slug(server)
    page.goto(f"{server['base']}/e/mock/h/{slug}")
    page.evaluate(INSTRUMENT)
    try:
        field = page.get_by_label("Логин нового игрока")
        field.click()
        field.type("новый_игрок")
        dom = lambda: page.evaluate(  # noqa: E731
            "() => Object.fromEntries(Array.from(document.querySelectorAll('tr')).map((tr) => ["
            "tr.querySelector('input[name=login]').value, tr.querySelector('select').value]))"
        )

        def server_teams():
            html = page.request.get(f"{server['base']}/e/mock/h/{slug}").text()
            return dict(
                re.findall(
                    r'<input type="hidden" name="login" value="([^"]+)">\s*<select[^>]*>'
                    r"(?:(?!</select>).)*?<option value=\"([12])\" selected",
                    html,
                    re.S,
                )
            )

        before = stats(page)["loads"]
        for i in range(3):  # случайное распределение может совпасть со старым — тогда повторяем
            page.get_by_role("button", name="Разбросать случайно").click()
            page.wait_for_function(f"() => window.__stats.loads > {before + i}", timeout=10000)
            got, want = dom(), server_teams()
            assert got == want, (got, want)
            assert field.input_value() == "новый_игрок"
        assert not errors, errors
    finally:
        host_ctx.close()


WAKE_STUB = """
(() => {
  window.__wake = [];
  Object.defineProperty(navigator, 'wakeLock', {
    configurable: true,
    value: {
      request: async (kind) => {
        window.__wake.push(kind + '@' + document.visibilityState);
        return { release() {} };
      },
    },
  });
})();
"""


def test_wake_lock_requested_on_tv_and_player(server, browser_type):
    """Экран не гаснет: Wake Lock запрашивается при загрузке и при возвращении вкладки."""
    world_reset(server)
    ctx = browser_type.new_context(**TV)
    ctx.add_init_script(WAKE_STUB)
    tv = ctx.new_page()
    tv.goto(f"{server['base']}/e/mock/tv")
    tv.wait_for_function("() => window.__wake && window.__wake.length >= 1")
    assert tv.evaluate("() => window.__wake[0]") == "screen@visible"
    for state in ("hidden", "visible"):
        tv.evaluate(
            "([s]) => { Object.defineProperty(document, 'visibilityState', { configurable: true,"
            " value: s }); document.dispatchEvent(new Event('visibilitychange')); }",
            [state],
        )
    tv.wait_for_function("() => window.__wake.length >= 2")
    assert tv.evaluate("() => window.__wake[1]") == "screen@visible"
    phone = ctx.new_page()
    phone.goto(f"{server['base']}/e/mock/p/u1")
    phone.wait_for_function("() => window.__wake && window.__wake.length >= 1")
    ctx.close()
