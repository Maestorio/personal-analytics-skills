"""Кредитные рейтинги облигаций кодом, без модели — шаг утреннего прохода монитора (решение владельца).

Рейтинг эмитента и рейтинг выпуска хранятся и сравниваются РАЗДЕЛЬНО: бывает, что рейтинг эмитента
отозван, а рейтинг выпуска (например, ruA+) действует — смотреть только на
эмитента значило бы ложную тревогу.

Источники (по одной странице на выпуск, обычный HTML):
  moex        основной — страница выпуска на сайте биржи `www.moex.com/ru/bonds/<isin>` (корень Минцифры, ru_trust):
              блоки «Кредитный рейтинг выпуска облигаций» и «Кредитный рейтинг эмитента», ячейки data-testid
              `credit-rating__cell-{agency,rating,forecast,release}-N` (под ними — мобильная копия тех же строк, она не
              читается); отзыв — «Отозван» вместо рейтинга, с датой;
  investmint  сверочный — `investmint.ru/<isin>/`: раздел «Кредитный рейтинг», подзаголовки «Рейтинг эмитента» /
              «Рейтинг выпуска», под каждым таблица «Агентство · Рейтинг · Прогноз · Дата». Живая разметка не проверена
              (с одной из машин — 403), разбор по выдержке поисковой выдачи: незнакомая форма — ошибка источника, не данные.
Нет блока на странице — «нет данных» (None), не ошибка; страница не того сайта или блок без нужных ячеек — ошибка
источника по этой бумаге (LayoutChanged). Строка: {level issue|issuer, agency (АКРА, Эксперт РА, НКР, НРА — к одному
написанию), rating (как написано; у отзыва None), scale (AAA…D без ru, (RU), .ru, |ru|), outlook, date, withdrawn, url,
source}.

Страницы выпуска нет (у выпуска биржа отвечает 500 постоянно, в браузере — «страница устарела, удалена или
перенесена»): GONE_AFTER (3) ответа 404/500 подряд в разные дни по одному выпуску — состояние «страницы нет» (поле записи
выпуска no_page {сайт: {n, first, last, code, gone: true}}); дальше попытка раз в GONE_RETRY_DAYS (30) дней, вне очереди
не проверяется, в ошибки источника не идёт; страница ответила — состояние снимается. 502, таймаут и прочее — разовый сбой
(как раньше) и прерывают счёт «подряд».

Обход: только корпоративные облигации (государственные — GOV_ISSUER_TYPES — мимо). Бумага на каждом сайте — раз в
monitor.ratings_days дней (7), неудачная попытка — повтор на следующий день; за утренний проход не больше MAX_PER_SITE
страниц на сайт, очередь — по давности проверки (ни разу — первыми); вне очереди — бумага с сигналом цены или с событием
типа rating прохода 2 (DATA/monitor-events/<код ленты>.json) после последней проверки. Пауза ≥ PAUSE_SEC между
запросами к одному сайту — свой затвор на сайт (PaceGate), сайты чередуются; общий бюджет BUDGET_SEC, сверх — «отложено».

Изменения ищутся по основному источнику (биржа): уровень по сравнимой шкале (повышение / понижение), отзыв, прогноз,
новый рейтинг, строка пропала со страницы. Первая проверка бумаги — только запоминается, КРОМЕ «рейтинга нет»: выпуск
без действующего рейтинга и рейтинг эмитента отозван всеми агентствами. Каждое изменение — запись журнала бумаги (до
JOURNAL_KEEP) и повод вида rating в signals.json, пока запись моложе WINDOW_DAYS дней (окно новостей — 7 дней, как у
поводов без цены). Push (вид rating_change): понижение или отзыв рейтинга выпуска; понижение или отзыв рейтинга эмитента
при отсутствии действующего рейтинга выпуска — одно уведомление на бумагу на событие (ключ из изменений).

Сверка — находки, не поводы (блок rating_checks signals.json): биржа и Инвестминт расходятся по действующему рейтингу
выпуска; рейтинг снапшота портфеля (credit_rating_file — одна буква без агентства) вне промежутка от лучшего до худшего
действующего рейтинга (выпуска, без него — эмитента).

Файлы: Portfolio/monitor/ratings.json (monitor-ratings@1; через hub-api с base_hash, только при изменении) и
рабочая копия DATA/monitor-ratings.json (даты проверок, текущие рейтинги, журнал, хэш последней записи в библиотеку).
Модели нет, уведомитель не импортируется. Платные запросы ISS о рейтингах не используются. Только stdlib.
"""
from __future__ import annotations

import hashlib
import html as _html
import json
import re
import time
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import jobs
import monitor_job as MJ
import ru_trust

IF = MJ.IF

SCHEMA = "monitor-ratings@1"
OUT = "Portfolio/monitor/ratings.json"
COPY = "monitor-ratings.json"                 # DATA: рабочая копия (состояние шага)
EVENTS_CACHE = "monitor-events"               # ⚠ SYNC: monitor_events.EVENTS_CACHE / EVENTS_SCHEMA (импорт — нет: модель)
EVENTS_SCHEMA = "monitor-events@1"
SOURCES = ("moex", "investmint")
PRIMARY = "moex"
SOURCE_NAMES = {"moex": "moex.com: кредитные рейтинги", "investmint": "investmint.ru: кредитные рейтинги"}
URLS = {"moex": "https://www.moex.com/ru/bonds/{isin}", "investmint": "https://investmint.ru/{isin}/"}
MAX_PER_SITE = 8
PAUSE_SEC = 3.0
BUDGET_SEC = 240                              # 16 страниц × (пауза 3 с + ответ до ~10 с) с запасом
RETRY_DAYS = 1
GONE_CODES = frozenset({404, 500})            # ответ «страницы нет»: у такого выпуска биржа отвечает 500 постоянно
GONE_AFTER = 3                                # столько ответов GONE_CODES подряд в разные дни — «страницы выпуска нет»
GONE_RETRY_DAYS = 30                          # страницы нет — повторная попытка раз в столько дней, в ошибки источника не идёт
JOURNAL_KEEP = 50
WINDOW_DAYS = MJ.WINDOW_DAYS                  # повод из журнала держится столько дней (окно новостей без цены)
TIMEOUT = 30
KIND = "rating_change"
VIEWER = "/tools/portfolio-integrated-viewer.html"
GATES = {s: IF.PaceGate(PAUSE_SEC) for s in SOURCES}   # свой затвор пауз на сайт (утренний проход — один на процесс)

# сравнимая шкала: лучший — первым
SCALE = ("AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-", "B+", "B", "B-",
         "CCC+", "CCC", "CCC-", "CC", "C", "RD", "SD", "D")
RANK = {s: i for i, s in enumerate(SCALE)}
_CYR = str.maketrans("АВСЕНКМОРТХ", "ABCEHKMOPTX")
AGENCIES = {"акра": "АКРА", "acra": "АКРА", "аналитическое кредитное рейтинговое агентство": "АКРА",
            "эксперт ра": "Эксперт РА", "expert ra": "Эксперт РА", "raex": "Эксперт РА", "раэкс": "Эксперт РА",
            "рейтинговое агентство эксперт ра": "Эксперт РА",
            "нкр": "НКР", "ncr": "НКР", "национальные кредитные рейтинги": "НКР",
            "нра": "НРА", "nra": "НРА", "национальное рейтинговое агентство": "НРА"}
LEVEL_RU = {"issue": "выпуска", "issuer": "эмитента"}
WITHDRAWN = "отозван"
_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8, "сентябр": 9,
           "октябр": 10, "ноябр": 11, "декабр": 12}
_DASHES = {"", "-", "—", "–", "нет", "n/a"}


class LayoutChanged(IF.LayoutChanged):
    """Страница получена, но это не страница выпуска источника или блок рейтинга без нужных ячеек."""


# ─────────────────────────── нормализация ───────────────────────────
def scale(raw):
    """Рейтинг как написан → ступень сравнимой шкалы (ruA+ → A+, AA-(RU) → AA-, A+.ru → A+, BBB-|ru| → BBB-) или None."""
    if not isinstance(raw, str):
        return None
    s = re.sub(r"\s+", "", raw)
    s = re.sub(r"(?i)(\(ru\)|\.ru|\|ru\||\(rus\))$", "", s)
    s = re.sub(r"^(?:ru|RU)(?=[A-DRSa-dАВСаbвс])", "", s)
    s = s.upper().translate(_CYR)
    return s if s in RANK else None


def compare(old, new):
    """Две ступени шкалы → 'up' (новая лучше) | 'down' | 'same' | None (одна не на шкале)."""
    if old not in RANK or new not in RANK:
        return None
    return "same" if old == new else "up" if RANK[new] < RANK[old] else "down"


def agency(raw):
    """Название агентства → одно написание (АКРА, Эксперт РА, НКР, НРА); незнакомое — как написано, без лишних пробелов."""
    s = re.sub(r"\s+", " ", str(raw or "")).strip()
    k = re.sub(r"[«»\"']", "", s).lower().strip()
    k = re.sub(r"^(ооо|ао|пао)\s+", "", k)
    return AGENCIES.get(k) or s


def _day(text):
    """«15.01.2025» или «15 января 2025» → ISO-дата; иначе None."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", t)
    try:
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        m = re.fullmatch(r"(\d{1,2}) ([а-яё]+) (\d{4})( г\.?)?", t)
        if m:
            mon = next((v for k, v in sorted(_MONTHS.items(), key=lambda x: -len(x[0])) if m.group(2).startswith(k)), None)
            if mon:
                return date(int(m.group(3)), mon, int(m.group(1))).isoformat()
    except ValueError:
        return None
    return None


def _text(fragment):
    s = re.sub(r"<[^>]*>", " ", fragment or "")
    return re.sub(r"\s+", " ", _html.unescape(s)).strip()


def _pieces(fragment):
    """Текстовые куски между тегами: «<div>ruA+</div><div>15.01.2025</div>» → ['ruA+', '15.01.2025']."""
    return [p for p in (re.sub(r"\s+", " ", _html.unescape(x)).strip() for x in re.split(r"<[^>]*>", fragment or "")) if p]


def _href(fragment):
    m = re.search(r'href="(https?://[^"]+)"', fragment or "")
    return _html.unescape(m.group(1)) if m else None


def make_row(level, agency_raw, rating_raw, outlook_raw, date_iso, url, source):
    """Одна строка рейтинга в общей форме."""
    r = re.sub(r"\s+", " ", str(rating_raw or "")).strip()
    wd = r.lower().startswith(WITHDRAWN)
    o = re.sub(r"\s+", " ", str(outlook_raw or "")).strip()
    o = None if o.lower() in _DASHES or o.lower().startswith(WITHDRAWN) else o
    return {"level": level, "agency": agency(agency_raw), "rating": None if wd else r, "scale": None if wd else scale(r),
            "outlook": None if wd else o, "date": date_iso, "withdrawn": wd, "url": url, "source": source}


# ─────────────────────────── разбор: биржа ───────────────────────────
_HEAD_RE = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.S | re.I)
_CELL_RE = re.compile(r'<(\w+)\b[^>]*data-testid="credit-rating__cell-(agency|rating|forecast|release)-(\d+)"[^>]*>')


def _moex_rows(sec, level):
    cells = list(_CELL_RE.finditer(sec))
    by = {}
    for i, m in enumerate(cells):
        end = cells[i + 1].start() if i + 1 < len(cells) else len(sec)
        by.setdefault(int(m.group(3)), {})[m.group(2)] = sec[m.end():end]
    out = []
    for n in sorted(by):
        c = by[n]
        ag = _text(c.get("agency"))
        pcs = _pieces(c.get("rating"))
        if not ag or not pcs:
            raise LayoutChanged(f"блок рейтинга {LEVEL_RU[level]}: строка {n} без агентства или рейтинга")
        dates = [p for p in pcs[1:] if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", p)]
        d = _day(dates[0]) if dates else None
        if dates and d is None:
            raise LayoutChanged(f"блок рейтинга {LEVEL_RU[level]}: дата «{dates[0]}» не разобралась")
        out.append(make_row(level, ag, pcs[0], _text(c.get("forecast")), d, _href(c.get("release")), "moex"))
    return out


def parse_moex(text, isin):
    """Страница выпуска биржи → {issue: [строки] | None, issuer: [строки] | None} (None — блока нет: «нет данных»)."""
    if not IF.looks_like_html(text) or 'data-testid="bond-card' not in text or isin.upper() not in text.upper():
        raise LayoutChanged("не страница выпуска биржи (нет карточки облигации с этим ISIN)")
    heads = list(_HEAD_RE.finditer(text))
    out = {"issue": None, "issuer": None}
    for i, m in enumerate(heads):
        t = _text(m.group(2)).lower()
        lvl = "issue" if t.startswith("кредитный рейтинг выпуска") else "issuer" if t.startswith("кредитный рейтинг эмитента") else None
        if not lvl:
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        sec = text[m.end():end]
        mob = sec.find('data-testid="credit-rating__mobile')
        sec = sec[:mob] if mob >= 0 else sec
        out[lvl] = (out[lvl] or []) + _moex_rows(sec, lvl)
    return out


# ─────────────────────────── разбор: Инвестминт ───────────────────────────
_COLS = (("агентств", "agency"), ("рейтинг", "rating"), ("прогноз", "outlook"), ("дата", "date"))


def _cells(row_html, tag):
    return [x for x in re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", row_html, re.S | re.I)]


def parse_investmint(text, isin):
    """Страница бумаги Инвестминта → {issue, issuer} как у parse_moex. Раздела «Кредитный рейтинг» нет — оба None."""
    if not IF.looks_like_html(text) or isin.upper() not in text.upper() or "investmint" not in text.lower():
        raise LayoutChanged("не страница бумаги Инвестминта (нет ISIN или признаков сайта)")
    heads = list(_HEAD_RE.finditer(text))
    top = next((i for i, m in enumerate(heads) if _text(m.group(2)).lower().startswith("кредитный рейтинг")), None)
    out = {"issue": None, "issuer": None}
    if top is None:
        return out
    lvl_top = int(heads[top].group(1))
    end = next((m.start() for m in heads[top + 1:] if int(m.group(1)) <= lvl_top), len(text))
    sec = text[heads[top].end():end]
    for t in re.finditer(r"<table\b.*?</table>", sec, re.S | re.I):
        before = _text(sec[:t.start()]).lower()
        pi, pe = before.rfind("рейтинг выпуска"), before.rfind("рейтинг эмитента")
        if pi < 0 and pe < 0:
            raise LayoutChanged("таблица рейтинга без подписи «Рейтинг выпуска» / «Рейтинг эмитента»")
        level = "issue" if pi > pe else "issuer"
        rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", t.group(0), re.S | re.I)
        head = next((_cells(r, "th") for r in rows if _cells(r, "th")), None)
        if not head:
            raise LayoutChanged("таблица рейтинга без строки заголовка")
        cols = {}
        for i, h in enumerate(head):
            ht = _text(h).lower()
            for pref, name in _COLS:
                if ht.startswith(pref) and name not in cols:
                    cols[name] = i
                    break
        if "agency" not in cols or "rating" not in cols:
            raise LayoutChanged("таблица рейтинга без столбцов «Агентство» и «Рейтинг»")
        got = []
        for r in rows:
            tds = _cells(r, "td")
            if not tds:
                continue

            def cell(name):
                i = cols.get(name)
                return tds[i] if i is not None and i < len(tds) else ""
            ag, rt = _text(cell("agency")), _text(cell("rating"))
            if not ag or not rt:
                raise LayoutChanged(f"таблица рейтинга {LEVEL_RU[level]}: строка без агентства или рейтинга")
            dt = _text(cell("date"))
            d = _day(dt) if dt else None
            if dt and d is None and dt.lower() not in _DASHES:
                raise LayoutChanged(f"таблица рейтинга {LEVEL_RU[level]}: дата «{dt}» не разобралась")
            got.append(make_row(level, ag, rt, _text(cell("outlook")), d, _href(cell("agency")), "investmint"))
        out[level] = (out[level] or []) + got
    return out


PARSERS = {"moex": parse_moex, "investmint": parse_investmint}


# ─────────────────────────── загрузка ───────────────────────────
def http_get(url, timeout=TIMEOUT):
    """GET страницы браузерным User-Agent; корень Минцифры — только узлам ru_trust.HOSTS (www.moex.com)."""
    rq = urllib.request.Request(url, headers={"User-Agent": IF.USER_AGENT, "Accept": "text/html",
                                              "Accept-Language": "ru-RU,ru;q=0.9"})
    with ru_trust.urlopen(rq, timeout) as r:
        raw = r.read(IF.MAX_BYTES + 1)
        if len(raw) > IF.MAX_BYTES:
            raise IF.Unavailable(f"страница больше {IF.MAX_BYTES // 1048576} МБ")
        return raw.decode(r.headers.get_content_charset() or "utf-8", errors="replace")


# ─────────────────────────── изменения и тексты ───────────────────────────
def active(rows):
    return [r for r in rows or [] if not r.get("withdrawn")]


def _shown(r):
    if r is None:
        return None
    if r.get("withdrawn"):
        return WITHDRAWN
    return r.get("scale") or r.get("rating")


def changes(old, new, level):
    """Строки одного уровня прошлой и этой проверки (списки или None) → [изменение {level, agency, kind, was, now,
    was_outlook, now_outlook, date, rating}]. kind: up | down | withdrawn | restored | assigned | outlook | gone.
    Подтверждение того же рейтинга с новой датой — не изменение."""
    om = {r["agency"]: r for r in old or []}
    nm = {r["agency"]: r for r in new or []}
    out = []
    for ag in sorted(set(om) | set(nm)):
        o, n = om.get(ag), nm.get(ag)
        base = {"level": level, "agency": ag, "was": _shown(o), "now": _shown(n),
                "was_outlook": (o or {}).get("outlook"), "now_outlook": (n or {}).get("outlook"),
                "date": (n or o or {}).get("date"), "rating": (n or {}).get("rating")}
        if o is None:
            kind = "assigned" if not n["withdrawn"] else None
        elif n is None:
            kind = "gone" if not o["withdrawn"] else None
        elif not o["withdrawn"] and n["withdrawn"]:
            kind = "withdrawn"
        elif o["withdrawn"] and not n["withdrawn"]:
            kind = "restored"
        elif n["withdrawn"]:
            kind = None
        else:
            d = compare(o.get("scale"), n.get("scale"))
            if d in ("up", "down"):
                kind = d
            elif d is None and (o.get("rating") or "") != (n.get("rating") or ""):
                kind = "assigned"          # рейтинг не на шкале сменился — как новый
            elif (o.get("outlook") or None) != (n.get("outlook") or None):
                kind = "outlook"
            else:
                kind = None
        if kind:
            out.append(dict(base, kind=kind))
    return out


def no_rating(cur):
    """«Рейтинга нет»: у выпуска нет действующего рейтинга, а рейтинг эмитента отозван всеми агентствами."""
    iss = (cur or {}).get("issuer") or []
    return not active((cur or {}).get("issue")) and bool(iss) and all(r.get("withdrawn") for r in iss)


def _dm(iso):
    return MJ._dm(iso) if iso else "?"


def issue_tail(cur):
    act = active((cur or {}).get("issue"))
    if act:
        return "рейтинг выпуска действует: " + ", ".join(r.get("rating") or r.get("scale") or "?" for r in act)
    return "действующего рейтинга выпуска нет"


def change_text(c, cur):
    lv = LEVEL_RU[c["level"]]
    who = f"({c['agency']}, {_dm(c.get('date'))})"
    k = c["kind"]
    if k in ("up", "down"):
        t = f"рейтинг {lv}: {c['was']} → {c['now']} {who}"
    elif k == "withdrawn":
        t = f"рейтинг {lv} отозван {who}"
    elif k == "restored":
        t = f"рейтинг {lv} снова действует: {c['now']} {who}"
    elif k == "assigned":
        t = f"рейтинг {lv} присвоен: {c.get('rating') or c['now']} {who}" if not c.get("was") else \
            f"рейтинг {lv}: {c['was']} → {c.get('rating') or c['now']} {who}"
    elif k == "outlook":
        t = f"прогноз рейтинга {lv}: {c.get('was_outlook') or 'без прогноза'} → {c.get('now_outlook') or 'без прогноза'} {who}"
    elif k == "gone":
        t = f"рейтинг {lv} {c['agency']} пропал со страницы биржи (был {c['was']})"
    else:
        t = f"рейтинг {lv}: {k}"
    if c["level"] == "issuer":
        t += " · " + issue_tail(cur)
    return t


def no_rating_text(cur):
    parts = ", ".join(f"{r['agency']} {_dm(r.get('date'))}" for r in (cur or {}).get("issuer") or [])
    return f"рейтинга нет: у выпуска действующего рейтинга нет, рейтинг эмитента отозван всеми агентствами ({parts})"


def wants_push(c, cur):
    """Push: понижение или отзыв рейтинга выпуска; понижение или отзыв рейтинга эмитента без действующего рейтинга выпуска."""
    if c.get("kind") not in ("down", "withdrawn"):
        return False
    return c["level"] == "issue" or not active((cur or {}).get("issue"))


def _entry(c, cur, today, source):
    e = {"id": f"{c['level']}:{c['agency']}:{c['kind']}:{c.get('date') or today}", "found_at": today, **c,
         "source": source, "text": change_text(c, cur)}
    e["push"] = wants_push(c, cur)
    return e


# ─────────────────────────── очередь ───────────────────────────
def _days_since(iso, today):
    try:
        return (today - date.fromisoformat(str(iso)[:10])).days
    except (TypeError, ValueError):
        return None


def http_code(e):
    """Код ответа HTTP из исключения загрузки (urllib HTTPError.code или «HTTP Error 500» в тексте) → int | None."""
    c = getattr(e, "code", None)
    if isinstance(c, int):
        return c
    m = re.search(r"HTTP Error (\d{3})", str(e))
    return int(m.group(1)) if m else None


def page_gone(rec, src):
    """Состояние «страницы выпуска на сайте src нет» (запись no_page[src] с gone: true) → dict | None."""
    v = ((rec or {}).get("no_page") or {}).get(src)
    return v if isinstance(v, dict) and v.get("gone") else None


def due(rec, src, today, days):
    """Пора ли проверять бумагу на сайте src: ни разу — да; страницы нет — через GONE_RETRY_DAYS; неудача — через
    RETRY_DAYS; иначе — через days дней."""
    tried = ((rec or {}).get("tried") or {}).get(src) or {}
    n = _days_since(tried.get("at"), today)
    if n is None:
        return True
    if page_gone(rec, src):
        return n >= GONE_RETRY_DAYS
    return n >= (RETRY_DAYS if tried.get("error") else days)


def rating_events(data_dir, fid, since):
    """События типа rating прохода 2 по ленте fid, размеченные позже since (время последней проверки, ISO) — повод
    проверить вне очереди."""
    if not fid:
        return []
    d = MJ._read_json(Path(data_dir) / EVENTS_CACHE / f"{fid}.json", None)
    if not isinstance(d, dict) or d.get("schema") != EVENTS_SCHEMA:
        return []
    return [e for e in d.get("events") or [] if isinstance(e, dict) and e.get("type") == "rating"
            and str(e.get("tagged_at") or e.get("date") or "") > (since or "")]


def queue(bonds, secs, today, days, extra, src, limit=MAX_PER_SITE):
    """→ (ключи к проверке на сайте src, сколько отложено). bonds — держимые корпоративные; extra — ключи вне очереди
    (ещё не пробовали сегодня). Порядок: вне очереди, ни разу не проверенные, самые давние, по ключу."""
    cand = []
    for b in bonds:
        rec = secs.get(b["key"]) or {}
        tried = ((rec.get("tried") or {}).get(src) or {}).get("at")
        out_of_turn = b["key"] in extra and tried != today.isoformat() and not page_gone(rec, src)
        if not (out_of_turn or due(rec, src, today, days)):
            continue
        last = ((rec.get("checked") or {}).get(src)) or ""
        cand.append((0 if out_of_turn else 1, 0 if not last else 1, last, b["key"]))
    cand.sort()
    keys = [c[-1] for c in cand]
    return keys[:limit], max(0, len(keys) - limit)


# ─────────────────────────── сверка ───────────────────────────
def check_sources(key, name, cur_m, cur_i):
    """Биржа и Инвестминт по действующему рейтингу выпуска (по агентствам, сравнимой шкалой) → находка или None."""
    if not cur_m or not cur_i or cur_m.get("issue") is None or cur_i.get("issue") is None:
        return None
    am = {r["agency"]: r for r in active(cur_m["issue"])}
    ai = {r["agency"]: r for r in active(cur_i["issue"])}
    diff = []
    for ag in sorted(set(am) | set(ai)):
        a, b = am.get(ag), ai.get(ag)
        va, vb = (a or {}).get("scale") or (a or {}).get("rating"), (b or {}).get("scale") or (b or {}).get("rating")
        if va != vb:
            diff.append(f"{ag}: биржа {va or 'нет'}, Инвестминт {vb or 'нет'}")
    if not diff:
        return None
    return {"key": key, "name": name, "kind": "sources_differ", "level": "issue",
            "text": "рейтинг выпуска расходится у источников — " + "; ".join(diff)}


def check_snapshot(key, name, snap_raw, cur):
    """Рейтинг снапшота (одна буква без агентства) против действующих рейтингов (выпуска, без них — эмитента): вне
    промежутка от лучшего до худшего — находка."""
    s = scale(snap_raw) if snap_raw else None
    if not snap_raw or cur is None:
        return None
    act = active(cur.get("issue")) or active(cur.get("issuer"))
    lv = "issue" if active(cur.get("issue")) else "issuer"
    steps = sorted({r["scale"] for r in act if r.get("scale")}, key=lambda x: RANK[x])
    base = {"key": key, "name": name, "kind": "snapshot_differs", "level": lv, "snapshot": snap_raw}
    if not steps:
        return dict(base, text=f"в снапшоте рейтинг {snap_raw}, действующего рейтинга не найдено")
    if s is None:
        return dict(base, text=f"в снапшоте рейтинг «{snap_raw}» не на шкале AAA…D")
    best, worst = steps[0], steps[-1]
    if RANK[best] <= RANK[s] <= RANK[worst]:
        return None
    found = best if best == worst else f"{best}…{worst}"
    return dict(base, best=best, worst=worst,
                text=f"в снапшоте рейтинг {snap_raw}, действующий рейтинг {LEVEL_RU[lv]} — {found}")


# ─────────────────────────── файл ───────────────────────────
def _material(doc):
    d = {k: v for k, v in doc.items() if k not in ("built_at", "saved_hash")}
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def load(data_dir):
    d = MJ._read_json(Path(data_dir) / COPY, None)
    if isinstance(d, dict) and d.get("schema") == SCHEMA and isinstance(d.get("securities"), dict):
        return d
    return {"schema": SCHEMA, "securities": {}}


def store(data_dir, doc, save):
    """Библиотека — только если содержимое (без built_at) изменилось с последней удачной записи; копия DATA — всегда.
    → True, если записан файл библиотеки. Ошибка записи — наружу (копия DATA уже записана, повтор — следующий проход)."""
    h = _material(doc)
    wrote = False
    try:
        if doc.get("saved_hash") != h:
            out = {k: v for k, v in doc.items() if k != "saved_hash"}
            save(OUT, json.dumps(out, ensure_ascii=False, indent=1) + "\n")
            doc["saved_hash"] = h
            wrote = True
    finally:
        MJ._write_json(Path(data_dir) / COPY, doc)
    return wrote


# ─────────────────────────── шаг ───────────────────────────
def corp_bonds(hs, ofz):
    """Держимые корпоративные облигации: класс bond, годный ISIN, не государственная (GOV_ISSUER_TYPES)."""
    return [h for h in hs if h.get("class") == "bond" and h.get("isin") and IF.ISIN_RE.match(h["isin"])
            and h["isin"] not in ofz]


def push_events(pushes):
    """Изменения с push по бумагам → события уведомителя: одно на бумагу, ключ — из изменений (повтор не уходит)."""
    out = []
    for key, name, es in pushes:
        title = f"{(name or key)[:24]}: кредитный рейтинг"
        out.append({"key": f"{KIND}:{key}:" + "|".join(sorted(e["id"] for e in es)), "kind": KIND, "title": title,
                    "body": "; ".join(e["text"] for e in es)[:300], "url": f"{VIEWER}#tab=today&card={key}&sub=news",
                    "line": f"{(name or key)[:24]}: " + es[0]["text"][:60]})
    return out


def step(data_dir, now, hs, ofz, cfg, *, fetch=None, gates=None, sleep=time.sleep, clock=time.monotonic, save=None,
         price_keys=(), fids=None, snap=None):
    """Шаг рейтингов утреннего прохода → {signals {ключ: [повод]}, pushes [события], checks [находки], coverage,
    sources [(имя, [ошибки])], wrote}. hs — держимые (monitor_job.held), ofz — ISIN государственных, cfg — секция
    monitor; fetch(url) — страница (None — http_get), gates — {сайт: PaceGate}, price_keys — бумаги с сигналом цены,
    fids — {ключ: код ленты} (события rating прохода 2), snap — {ключ: credit_rating_file снапшота}."""
    data_dir = Path(data_dir)
    fetch = fetch or http_get
    gates = gates or GATES
    save = save or jobs.save
    today = now.astimezone(MJ.MSK).date()
    t_iso = today.isoformat()
    days = cfg.get("ratings_days", 7)
    started = clock()
    doc = load(data_dir)
    secs = doc["securities"]
    bonds = corp_bonds(hs, ofz)
    held_keys = {b["key"] for b in bonds}
    for k in list(secs):
        if k not in held_keys:
            secs.pop(k)
    extra, pk = set(), set(price_keys)
    for b in bonds:
        rec = secs.get(b["key"]) or {}
        since = (((rec.get("current") or {}).get(PRIMARY)) or {}).get("at") or ""
        if b["key"] in pk or (since and rating_events(data_dir, (fids or {}).get(b["key"]), since)):
            extra.add(b["key"])
    plan, deferred = {}, {}
    for s in SOURCES:
        plan[s], deferred[s] = queue(bonds, secs, today, days, extra, s)
        # сверочный источник выключен по умолчанию (monitor.ratings_verify): investmint.ru ответил 403 на прямые
        # запросы разведки — пока доступ не подтверждён, сайт не опрашивается вовсе (ни запросов, ни ошибок источника)
        if s != PRIMARY and cfg.get("ratings_verify") is not True:
            plan[s], deferred[s] = [], type(deferred[s])()
    by = {b["key"]: b for b in bonds}
    errs = {s: [] for s in SOURCES}
    done = {s: 0 for s in SOURCES}
    new_entries, pushes = {}, []
    order = []
    for i in range(max((len(v) for v in plan.values()), default=0)):
        for s in SOURCES:
            if i < len(plan[s]):
                order.append((s, plan[s][i]))
    for s, k in order:
        b = by[k]
        rec = secs.setdefault(k, {"key": k, "isin": b["isin"], "name": b.get("name") or k, "checked": {}, "tried": {},
                                  "current": {}, "journal": []})
        rec.update(isin=b["isin"], name=b.get("name") or k)
        if clock() - started > BUDGET_SEC:
            deferred[s] += 1
            continue
        url = URLS[s].format(isin=b["isin"].lower())
        try:
            gates[s].wait()
            cur = PARSERS[s](fetch(url), b["isin"])
        except Exception as e:  # noqa: BLE001 — сеть, HTTP, разбор: ошибка источника по этой бумаге
            msg = f"{type(e).__name__}: {e}"[:200]
            code = http_code(e)
            np_ = rec.setdefault("no_page", {})
            if code in GONE_CODES:
                # «страницы нет»: ответы 404/500 подряд в разные дни; с GONE_AFTER-го — состояние gone, не ошибка источника
                g = np_.get(s) if isinstance(np_.get(s), dict) else {}
                if g.get("last") != t_iso:
                    g = {**g, "n": int(g.get("n") or 0) + 1, "last": t_iso, "code": code, "first": g.get("first") or t_iso}
                if g["n"] >= GONE_AFTER:
                    g["gone"] = True
                np_[s] = g
            else:
                np_.pop(s, None)                     # 502, таймаут, разбор — разовый сбой, счёт «подряд» прерван
            if not np_:
                rec.pop("no_page", None)
            if page_gone(rec, s):
                rec.setdefault("tried", {})[s] = {"at": t_iso, "error": None, "gone": True}
                (rec.get("errors") or {}).pop(s, None)
                if not rec.get("errors"):
                    rec.pop("errors", None)
                continue
            rec.setdefault("tried", {})[s] = {"at": t_iso, "error": msg}
            rec.setdefault("errors", {})[s] = msg
            errs[s].append(f"{k}: {msg}")
            continue
        (rec.get("no_page") or {}).pop(s, None)      # страница снова отвечает — состояние «страницы нет» снято
        if "no_page" in rec and not rec["no_page"]:
            rec.pop("no_page", None)
        done[s] += 1
        cur["at"] = jobs.now_iso(now)
        rec.setdefault("tried", {})[s] = {"at": t_iso, "error": None}
        (rec.get("errors") or {}).pop(s, None)
        if not rec.get("errors"):
            rec.pop("errors", None)
        prev = (rec.get("current") or {}).get(s) or {}
        first = not (rec.get("checked") or {}).get(s)
        rec.setdefault("checked", {})[s] = t_iso
        rec.setdefault("current", {})[s] = cur
        if s != PRIMARY:
            continue
        es = []
        if first:
            if no_rating(cur):
                es.append({"id": f"none:{t_iso}", "found_at": t_iso, "level": "issue", "agency": None,
                           "kind": "no_rating", "source": s, "text": no_rating_text(cur), "push": False})
        else:
            for lvl in ("issue", "issuer"):
                if prev.get(lvl) is None and cur.get(lvl) is None:
                    continue
                for c in changes(prev.get(lvl), cur.get(lvl), lvl):
                    es.append(_entry(c, cur, t_iso, s))
        if es:
            rec["journal"] = (es + list(rec.get("journal") or []))[:JOURNAL_KEEP]
            new_entries[k] = es
            if cfg.get("push_rating", True) is not False and any(e["push"] for e in es):
                pushes.append((k, rec["name"], [e for e in es if e["push"]]))

    # поводы — записи журнала моложе WINDOW_DAYS дней
    since = (today - timedelta(days=WINDOW_DAYS)).isoformat()
    signals = {}
    for k, rec in secs.items():
        for e in rec.get("journal") or []:
            if str(e.get("found_at") or "") >= since:
                signals.setdefault(k, []).append({"kind": "rating", "text": e["text"], "date": e["found_at"],
                                                  "level": e.get("level"), "change": e.get("kind"),
                                                  "agency": e.get("agency"), "source": e.get("source")})
    # сверка — находки
    checks = []
    for b in bonds:
        rec = secs.get(b["key"]) or {}
        cur = rec.get("current") or {}
        f = check_sources(b["key"], rec.get("name") or b["key"], cur.get("moex"), cur.get("investmint"))
        if f:
            checks.append(f)
        found = cur.get("moex") or cur.get("investmint")
        f = check_snapshot(b["key"], rec.get("name") or b["key"], (snap or {}).get(b["key"]), found)
        if f:
            checks.append(f)
    cov = {"bonds": len(bonds), "days": days, "max_per_site": MAX_PER_SITE,
           **{f"checked_{s}": done[s] for s in SOURCES}, **{f"deferred_{s}": deferred[s] for s in SOURCES},
           **{f"errors_{s}": len(errs[s]) for s in SOURCES}, "out_of_turn": sorted(extra),
           **{f"no_page_{s}": sum(1 for r in secs.values() if page_gone(r, s)) for s in SOURCES}}
    doc.update(schema=SCHEMA, built_at=jobs.now_iso(now), days=days, sources={s: {"name": SOURCE_NAMES[s], "url": URLS[s]}
                                                                                  for s in SOURCES},
               primary=PRIMARY, checks=checks)
    store_err = None
    wrote = False
    try:
        wrote = store(data_dir, doc, save)
    except Exception as e:  # noqa: BLE001 — запись через hub-api: повтор следующим проходом, поводы не теряются
        store_err = f"{type(e).__name__}: {e}"[:200]
    srcs = [(SOURCE_NAMES[s], errs[s]) for s in SOURCES if plan[s] or errs[s]]
    if store_err:
        srcs.append((f"{OUT}: запись", [store_err]))
    return {"signals": signals, "pushes": push_events(pushes), "checks": checks, "coverage": cov, "sources": srcs,
            "wrote": wrote, "new": {k: [e["id"] for e in v] for k, v in new_entries.items()}}
