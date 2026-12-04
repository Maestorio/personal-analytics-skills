"""Разбор страниц smart-lab о событиях эмитентов — одна реализация для сайта и скиллов (только stdlib).

Пользуются: сайт (`tools/hosting/notify/report_feed.py` — таблица отчётов для условий «вышел отчёт»; выкладка —
deploy.zsh в `notify/pdl/_shared-references/`) и скилл forecast-monitor (`scripts/issuer_events.py`; в пакет кладёт
pack.sh по импорту). Правка разбора здесь меняет поведение обоих — поэтому «вёрстка изменилась» у скилла значит, что
и сайт этим же кодом страницу не разберёт.

Страницы:
  REPORTS_URL                таблица вышедших отчётов МСФО/РСБУ акций: parse_reports(html) → строки, check_reports(rows).
  /forum/news/<ТИКЕР>/       лента новостей по акции;          parse_news(html, today) → {found, items, entries},
  /bonds/news/<slug>/        лента новостей эмитента облигаций; check_news(parsed) → текст «чего не нашлось» или None.
  /q/bonds/<ISIN>/           страница выпуска: bond_slug(html) → slug эмитента (ссылка на его форум /bonds/<slug>).
  smartlab.news/company/<код> редакционная лента эмитента (другой домен, дата с годом и временем):
                             company_url(код), parse_company_news(html) → {name, entries}; код неизвестен
                             источнику — UnknownCompany (сайт отдаёт 200 с заглушкой или общей страницей).

Даты в ленте — `дд/мм` без года, у сегодняшних — время `чч:мм`; год восстанавливается по сегодняшней дате и порядку
записей (от новых к старым): дата позже предыдущей (более новой) записи — значит, год назад. Вид события —
classify(title) по простым правилам заголовка в коды кодлиста `event_kind` (иначе `other`); раскрытие эмитента —
заголовок робота раскрытий (`📰"Эмитент" Вид сообщения`) или «существенный факт» (автора список не показывает).

Ошибки: Unavailable — страница не получена (сеть, таймаут, HTTP, ответ не страница smart-lab); LayoutChanged — получена,
но разбор не прошёл проверку (текст — чего не нашлось; тем же текстом сайт пишет находку «Таблица отчётов не разобрана»);
LimitReached — предел страниц за запуск, страница не запрашивалась (статус источника `not_requested`, общий не портит);
UnknownCompany — smartlab.news не знает код эмитента (страница получена, но она не эмитента).
Отсутствие записи в ленте не доказывает, что события не было: лента — первая страница (≈50 записей), не все события.
"""
import re
import threading
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser

BASE = "https://smart-lab.ru"
NEWS_SITE = "https://smartlab.news"
REPORTS_URL = BASE + "/q/shares_fundamental3/"
# обычный браузерный User-Agent: ни имени владельца, ни адреса кабинета
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TIMEOUT = 30
MAX_BYTES = 5 * 1024 * 1024
MIN_REPORT_ROWS = 80        # на 20.11.2026 в таблице 161 тикер; меньше — страница сменилась или обрезана
MAX_PAGES = 25              # верхний предел страниц за один запуск скрипта скилла
PAUSE_SEC = 2.0             # пауза между запросами к источнику в одном запуске
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")
TICKER_RE = re.compile(r"^[A-Z0-9]{1,8}$")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")   # имена форумов бывают с заглавными
_MSK = timezone(timedelta(hours=3))


class FeedError(Exception):
    """Страница не загрузилась или не разобралась."""


class Unavailable(FeedError):
    """Страница не получена: сеть закрыта, таймаут, HTTP-ошибка, ответ — не страница источника."""


class LayoutChanged(FeedError):
    """Страница получена, но разбор не прошёл проверку: текст — чего не нашлось."""


class LimitReached(FeedError):
    """Предел страниц за запуск исчерпан: страница не запрашивалась (не сбой источника)."""


class UnknownCompany(FeedError):
    """smartlab.news не знает код эмитента: вместо его страницы — заглушка «Компания не найдена» или общая страница."""


def today_msk():
    return datetime.now(_MSK).date()


def news_url(ticker):
    return f"{BASE}/forum/news/{ticker.upper()}/"


def bond_url(isin):
    return f"{BASE}/q/bonds/{isin.upper()}/"


def bond_news_url(slug):
    return f"{BASE}/bonds/news/{slug}/"


# ─────────────────────────── загрузка ───────────────────────────
def http_get(url, timeout=TIMEOUT):
    """GET страницы обычным браузерным User-Agent; больше MAX_BYTES — Unavailable. Сетевые ошибки — как есть."""
    rq = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html",
                                              "Accept-Language": "ru-RU,ru;q=0.9"})
    with urllib.request.urlopen(rq, timeout=timeout) as r:
        raw = r.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise Unavailable(f"страница больше {MAX_BYTES // 1048576} МБ")
        return raw.decode(r.headers.get_content_charset() or "utf-8", errors="replace")


def looks_like_html(text):
    """Сырой HTML страницы, а не текст или markdown, пересказанный инструментом."""
    t = (text or "")[:20000].lower()
    return ("<html" in t or "<!doctype html" in t) and "</" in t and ("<body" in t or "<div" in t)


def is_source_page(html):
    """Страница smart-lab, а не заглушка прокси или защиты от роботов (её разбор дал бы ложное «вёрстка изменилась»)."""
    return looks_like_html(html) and "smart-lab" in (html or "").lower()


def is_news_site_page(html):
    """Страница smartlab.news (в ней нет слова «smart-lab»): проверка того же смысла, что is_source_page."""
    return looks_like_html(html) and "smartlab.news" in (html or "").lower()


class PaceGate:
    """Общая пауза между запросами к источнику для нескольких загрузчиков одного процесса (сайт: утренний проход монитора
    и кнопка «Обновить новости» карточки). wait() перед запросом ждёт, пока с прошлого запроса любого загрузчика с этим
    затвором не пройдёт gap секунд; потокобезопасен. clock/sleep — подмены для тестов."""

    def __init__(self, gap, clock=time.monotonic, sleep=time.sleep):
        self.gap, self.clock, self.sleep = gap, clock, sleep
        self.last, self._lock = None, threading.Lock()

    def wait(self):
        with self._lock:
            if self.last is not None:
                w = self.last + self.gap - self.clock()
                if w > 0:
                    self.sleep(w)
            self.last = self.clock()


class Fetcher:
    """Загрузка страниц за один запуск: не больше одного запроса на страницу (кэш, сбой тоже кэшируется), пауза между
    запросами, не больше max_pages запросов. files — {url: html} страниц, полученных не скриптом (сырой HTML);
    network=False — без сети (страницы только из files); gate — общий PaceGate нескольких загрузчиков (нет — только
    своя пауза)."""

    def __init__(self, getter=None, files=None, network=True, max_pages=MAX_PAGES, pause=PAUSE_SEC, sleep=time.sleep,
                 gate=None):
        self.getter, self.files, self.network = getter or http_get, dict(files or {}), network
        self.max_pages, self.pause, self.sleep, self.gate = max_pages, pause, sleep, gate
        self.cache, self.requests, self.limited = {}, 0, []

    def get(self, url):
        if url in self.cache:
            v = self.cache[url]
            if isinstance(v, Exception):
                raise v
            return v
        if url in self.files:
            html = self.files[url]
        else:
            if not self.network:
                raise self._keep(url, Unavailable("выход в сеть выключен (--no-network), страницы нет в --html-file"))
            if self.requests >= self.max_pages:
                self.limited.append(url)
                raise LimitReached(f"предел {self.max_pages} страниц за запуск — страница не запрошена")
            if self.requests and self.pause:
                self.sleep(self.pause)
            if self.gate is not None:
                self.gate.wait()
            self.requests += 1
            try:
                html = self.getter(url)
            except FeedError as e:
                raise self._keep(url, Unavailable(str(e))) from None
            except Exception as e:  # noqa: BLE001 — сеть, HTTP, таймаут, кодировка: «источник недоступен»
                raise self._keep(url, Unavailable(f"{type(e).__name__}: {e}"[:300])) from None
        if url.startswith(NEWS_SITE + "/"):
            if not is_news_site_page(html):
                raise self._keep(url, Unavailable("ответ — не страница smartlab.news (заглушка прокси или защиты)"))
        elif not is_source_page(html):
            raise self._keep(url, Unavailable("ответ — не страница smart-lab (заглушка прокси или защиты)"))
        self.cache[url] = html
        return html

    def _keep(self, url, err):
        self.cache[url] = err
        return err


# ─────────────────────────── таблица отчётов ───────────────────────────
_PERIOD = re.compile(r"^(\d{4}[A-Z0-9]*)\s*-\s*([A-ZА-ЯЁ][A-ZА-ЯЁa-zа-яё ]*)$")
_DATE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")
_FORUM = re.compile(r"^/forum/([A-Za-z0-9]+)/?$")


class _Tables(HTMLParser):
    """Все таблицы страницы: [{"head": [текст th], "rows": [[{"text", "links": [(href, title)]}]]}]."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self._stack, self._cell, self._row = [], [], None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            self._stack.append({"head": [], "rows": []})
        elif not self._stack:
            return
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = {"tag": tag, "text": "", "links": []}
        elif tag == "a" and self._cell is not None:
            self._cell["links"].append((a.get("href") or "", a.get("title") or ""))
        elif tag == "br" and self._cell is not None:
            self._cell["text"] += " "

    def handle_endtag(self, tag):
        if not self._stack:
            return
        if tag in ("td", "th") and self._cell is not None:
            c, self._cell = self._cell, None
            c["text"] = re.sub(r"\s+", " ", c["text"]).strip()
            if self._row is not None:
                self._row.append(c)
        elif tag == "tr" and self._row is not None:
            row, self._row = self._row, None
            t = self._stack[-1]
            if row and all(c["tag"] == "th" for c in row):
                t["head"] = [c["text"] for c in row]
            elif row:
                t["rows"].append(row)
        elif tag == "table":
            self.tables.append(self._stack.pop())

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data


def _iso(s):
    m = _DATE.match(s or "")
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
    except ValueError:
        return None


def _std(s):
    s = (s or "").strip().upper()
    return "МСФО" if "МСФО" in s else "РСБУ" if "РСБУ" in s else s or None


def _row(cells, head):
    """Строка таблицы → запись или None (не строка отчёта). Колонки — по шаблону ячейки; «Тикер» — по шапке."""
    rec = {"ticker": None, "name": None, "period": None, "standard": None, "published": None, "doc_url": None}
    pres = None
    tcol = next((i for i, h in enumerate(head) if h.strip().lower() == "тикер"), None)
    for i, c in enumerate(cells):
        txt = c["text"]
        for href, title in c["links"]:
            m = _FORUM.match(href)
            if m and not rec["ticker"]:
                rec["ticker"], rec["name"] = m.group(1).upper(), txt or None
            elif href.startswith(("http://", "https://")):
                tl = title.lower()
                if "отчет" in tl or "отчёт" in tl:
                    rec["doc_url"] = rec["doc_url"] or href
                elif "презентац" in tl:
                    pres = pres or href
        if i == tcol and TICKER_RE.match(txt) and not rec["ticker"]:
            rec["ticker"] = txt
        m = _PERIOD.match(txt)
        if m and not rec["period"]:
            rec["period"], rec["standard"] = txt.replace(" ", ""), _std(m.group(2))
        d = _iso(txt)
        if d and not rec["published"]:
            rec["published"] = d
    rec["doc_url"] = rec["doc_url"] or pres
    return rec if rec["ticker"] and (rec["period"] or rec["published"]) else None


def parse_reports(html):
    """HTML таблицы отчётов → [{ticker, name, period, standard, published (ГГГГ-ММ-ДД), doc_url}] из всех таблиц, в шапке
    которых есть «дата публикации» (на странице их две: акции и банки); порядок строк — как на странице. Колонки — по
    шаблонам ячеек: тикер — ссылка `/forum/<ТИКЕР>` (или ячейка колонки «Тикер»), период — `2026Q3-МСФО`, дата —
    `дд.мм.гггг`, документ — ссылка «Открыть файл отчета» (нет — презентации)."""
    p = _Tables()
    p.feed(html or "")
    p.close()
    out = []
    for t in p.tables:
        if not any("дата публикации" in h.lower() for h in t["head"]):
            continue
        for cells in t["rows"]:
            r = _row(cells, t["head"])
            if r:
                out.append(r)
    return out


def check_reports(rows, min_rows=MIN_REPORT_ROWS):
    """Проверка разбора таблицы отчётов: текст «чего не нашлось» или None."""
    if not rows:
        return "таблица отчётов не найдена на странице"
    if len(rows) < min_rows:
        return f"в таблице {len(rows)} строк — меньше {min_rows}: страница сменилась или обрезана"
    if not any(r["published"] for r in rows):
        return "ни одна дата публикации не разобралась"
    return None


def share_keys(ticker):
    """Тикер акции → тикеры для таблицы отчётов: привилегированная (5 знаков на P) — ещё и обыкновенная."""
    t = ticker.upper()
    return [t, t[:-1]] if len(t) == 5 and t.endswith("P") else [t]


# ─────────────────────────── лента новостей эмитента ───────────────────────────
_DM = re.compile(r"(?<!\d)(\d{2})/(\d{2})(?!\d)")
_HM = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)")


class _Feed(HTMLParser):
    """Список `ul.temp_headers` (лента «… новости»): по записи — текст вне <b> (там счётчики) и первая ссылка."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found, self.items = False, []
        self._ul, self._li, self._b, self._a = 0, None, 0, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "ul":
            if self._ul:
                self._ul += 1
            elif "temp_headers" in (a.get("class") or "").split() and not self.found:
                self.found, self._ul = True, 1
        elif not self._ul:
            return
        elif tag == "li" and self._ul == 1:
            self._li = {"text": "", "href": None, "title": None, "atext": ""}
        elif self._li is None:
            return
        elif tag == "b":
            self._b += 1
        elif tag == "a" and self._li["href"] is None:
            self._li["href"], self._li["title"], self._a = a.get("href") or "", a.get("title"), True

    def handle_endtag(self, tag):
        if not self._ul:
            return
        if tag == "ul":
            self._ul -= 1
        elif tag == "li" and self._li is not None and self._ul == 1:
            self.items.append(self._li)
            self._li = None
        elif tag == "b" and self._b:
            self._b -= 1
        elif tag == "a":
            self._a = None

    def handle_data(self, data):
        if self._li is None:
            return
        if self._a:
            self._li["atext"] += data
        elif not self._b:
            self._li["text"] += data


def _year_back(prev, m, d):
    """Самая поздняя дата `d.m` не позже prev."""
    y = prev.year
    for _ in range(3):
        try:
            cand = date(y, m, d)
        except ValueError:      # 29.02 не високосного года или кривая дата
            y -= 1
            continue
        if cand <= prev:
            return cand
        y -= 1
    return None


_DISCLOSURE = re.compile(r"^\s*📰|существенн\w* факт", re.I)
# Простые правила вида события по заголовку → коды кодлиста event_kind. Порядок важен: мнения аналитиков — «прочее»
# (не событие эмитента), затем от редких к частым.
_KIND_RULES = (
    ("other", r"аналитик|целев\w* цен|рекомендаци|аналитическ\w* покрыти|прогнозиру"),
    ("default", r"дефолт|неисполнени\w* обязательств|невыплат"),
    ("sanction", r"санкци|\bsdn\b|ofac"),
    ("rating", r"рейтинг|эксперт ра|\bакра\b|\bнкр\b|\bнра\b"),
    ("offer", r"оферт|погашени|амортизац|выкуп облигац"),
    ("court", r"\bсуд|\bиск\b|исков|обвинени|уголовн|следстви|прокурат|\bфас\b|арест|национализац|предписани"),
    ("dividend", r"дивиденд"),
    ("report", r"мсфо|рсбу|ifrs|\bотч[её]т|отч[её]тност|финансов\w* результат"),
    ("guidance", r"ориентир|guidance|пересмотр\w* прогноз|подтвердил\w* прогноз"),
)
EVENT_KINDS = tuple(dict.fromkeys(k for k, _ in _KIND_RULES)) + ("other",)


def classify(title):
    """Заголовок → код event_kind (`other` по умолчанию)."""
    t = (title or "").lower()
    for kind, rx in _KIND_RULES:
        if re.search(rx, t):
            return kind
    return "other"


def is_disclosure(title):
    """Раскрытие эмитента: заголовок робота раскрытий (`📰"Эмитент" …`) или «существенный факт»."""
    return bool(_DISCLOSURE.search(title or ""))


def parse_news(html, today):
    """HTML ленты эмитента → {found: есть ли список, items: записей в нём, entries: [{date, time, title, url,
    disclosure, event_kind}]} — записи с разобранной датой и ссылкой, от новых к старым. today — date (МСК)."""
    p = _Feed()
    p.feed(html or "")
    p.close()
    out, prev = [], today
    for it in p.items:
        txt = re.sub(r"\s+", " ", it["text"]).strip()
        title = re.sub(r"\s+", " ", (it["title"] or it["atext"] or "")).strip()
        href = it["href"] or ""
        dm, hm, d, tm = _DM.search(txt), _HM.search(txt), None, None
        if dm:
            d = _year_back(prev, int(dm.group(2)), int(dm.group(1)))
        elif hm:
            d, tm = today, f"{int(hm.group(1)):02d}:{hm.group(2)}"
        if not d or not href or not title:
            continue
        prev = d
        url = href if href.startswith(("http://", "https://")) else BASE + (href if href.startswith("/") else "/" + href)
        out.append({"date": d.isoformat(), "time": tm, "title": title, "url": url,
                    "disclosure": is_disclosure(title), "event_kind": classify(title)})
    return {"found": p.found, "items": len(p.items), "entries": out}


def check_news(parsed):
    """Проверка разбора ленты: текст «чего не нашлось» или None."""
    if not parsed.get("found"):
        return "список записей ленты (ul.temp_headers) не найден на странице"
    if not parsed.get("items"):
        return "в ленте нет ни одной записи"
    if not parsed.get("entries"):
        return "ни у одной записи ленты не разобрались дата и ссылка"
    return None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            a = dict(attrs)
            self.links.append((a.get("href") or "", a.get("title") or ""))


def bond_slug(html):
    """Страница выпуска `/q/bonds/<ISIN>/` → slug эмитента из ссылки на его форум `/bonds/<slug>` (кнопка «Обсудить на
    форуме», иначе первая такая ссылка) или None."""
    p = _Links()
    p.feed(html or "")
    p.close()
    cands = []
    for href, title in p.links:
        m = re.match(r"^(?:https?://smart-lab\.ru)?/bonds/([^/?#]+)/?$", href)
        if m and SLUG_RE.match(m.group(1)) and m.group(1) != "news":
            cands.append((0 if "обсудить на форуме" in title.lower() else 1, m.group(1)))
    return sorted(cands, key=lambda c: c[0])[0][1] if cands else None


# ─────────────────────────── smartlab.news: лента по эмитенту ───────────────────────────
COMPANY_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_MONTHS = {m: i for i, m in enumerate(("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
                                       "сентября", "октября", "ноября", "декабря"), 1)}
_TIPPY = re.compile(r"^\s*(\d{1,2})\s+([а-яё]+)\s+(\d{4})(?:\s*(?:в\s*)?(\d{1,2}):(\d{2}))?\s*$", re.I)
_READ = re.compile(r"^(?:https?://smartlab\.news)?/read/(\d+)(?:-[^/?#]*)?/?(?:[?#].*)?$")
_COMPANY_MARK = re.compile(r"(?:older|newer)_company")


def company_url(code):
    """Код страницы эмитента → адрес ленты; код не по регулярке — ValueError (в адрес не подставляется)."""
    if not isinstance(code, str) or not COMPANY_CODE_RE.match(code):
        raise ValueError(f"код страницы эмитента {code!r}: ожидается A–Z, 0–9, «_», «-», до 32 знаков")
    return f"{NEWS_SITE}/company/{code}"


class _CompanyFeed(HTMLParser):
    """Строки `div.news__line`: дата из `news__date[data-tippy-content]`, тип — title у span в `news__icon`, ссылка и
    заголовок — первая `a` в `news__link`. Плюс <title>, og:url и наличие блока `div.news`."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.title, self.og_url, self.container = [], "", None, False
        self._depth, self._line, self._icon, self._link, self._a, self._t = 0, None, None, None, False, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._t = True
        elif tag == "meta" and a.get("property") == "og:url":
            self.og_url = a.get("content") or ""
        elif tag == "div":
            self._depth += 1
            cls = (a.get("class") or "").split()
            if "news" in cls:
                self.container = True
            if "news__line" in cls and self._line is None:
                self._line = {"depth": self._depth, "tippy": None, "kind": None, "href": None, "text": ""}
            elif self._line is not None:
                if "news__date" in cls and self._line["tippy"] is None:
                    self._line["tippy"] = a.get("data-tippy-content")
                if "news__icon" in cls:
                    self._icon = self._depth
                if "news__link" in cls:
                    self._link = self._depth
        elif self._line is None:
            return
        elif tag == "span" and self._icon is not None and not self._line["kind"]:
            self._line["kind"] = (a.get("title") or "").strip() or None
        elif tag == "a" and self._link is not None and self._line["href"] is None:
            self._line["href"], self._a = a.get("href") or "", True

    def handle_endtag(self, tag):
        if tag == "title":
            self._t = False
        elif tag == "a":
            self._a = False
        elif tag == "div":
            if self._icon == self._depth:
                self._icon = None
            if self._link == self._depth:
                self._link = None
            if self._line is not None and self._line["depth"] == self._depth:
                self.lines.append(self._line)
                self._line = None
            self._depth = max(0, self._depth - 1)

    def handle_data(self, data):
        if self._t:
            self.title += data
        elif self._a and self._line is not None:
            self._line["text"] += data


def _tippy_iso(s):
    """«23 ноября 2026 в 14:38 » → «2026-11-23T14:38:00+03:00» (МСК); без времени — полночь; не разобралось — None."""
    m = _TIPPY.match(s or "")
    if not m or m.group(2).lower() not in _MONTHS:
        return None
    try:
        d = date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
    except ValueError:
        return None
    hh, mm = (int(m.group(4)), int(m.group(5))) if m.group(4) else (0, 0)
    if hh > 23 or mm > 59:
        return None
    return f"{d.isoformat()}T{hh:02d}:{mm:02d}:00+03:00"


def _generic_title(title):
    t = (title or "").strip().lower()
    return not t or "smartlab.news" in t or t.startswith("биржевые новости")


def parse_company_news(html):
    """HTML `smartlab.news/company/<код>` → {name, entries: [{id, published, title, url, kind_label, event_kind}],
    lines, skipped} — записи от новых к старым, видимая дата `дд/мм` без года не используется.
    UnknownCompany — заглушка «Компания не найдена» или общая страница вместо страницы эмитента (сайт отвечает 200);
    LayoutChanged — страница эмитента, но лента не разобралась. Страница эмитента без записей — entries [] (не ошибка)."""
    text = html or ""
    if "компания не найдена" in text.lower():
        raise UnknownCompany("страница «Компания не найдена» — такого кода у smartlab.news нет")
    p = _CompanyFeed()
    p.feed(text)
    p.close()
    title = re.sub(r"\s+", " ", p.title).strip()
    is_company = bool(p.og_url and "/company/" in p.og_url) or bool(_COMPANY_MARK.search(text))
    if not is_company:
        if _generic_title(title):
            raise UnknownCompany("вместо страницы эмитента — общая страница smartlab.news")
        raise LayoutChanged("нет признаков страницы эмитента (og:url /company/, лента эмитента)")
    if not p.container:
        raise LayoutChanged("на странице эмитента нет блока ленты (div.news)")
    cands = [ln for ln in p.lines if _READ.match(ln["href"] or "")]
    out, seen = [], set()
    for ln in cands:
        rid = int(_READ.match(ln["href"]).group(1))
        pub = _tippy_iso(ln["tippy"])
        ttl = re.sub(r"\s+", " ", ln["text"]).strip()
        if pub is None or not ttl or rid in seen:
            continue
        seen.add(rid)
        href = ln["href"]
        url = href if href.startswith(("http://", "https://")) else NEWS_SITE + href
        out.append({"id": rid, "published": pub, "title": ttl, "url": url, "kind_label": ln["kind"],
                    "event_kind": classify(ttl)})
    if cands and not out:
        raise LayoutChanged("ни у одной записи ленты эмитента не разобрались дата (data-tippy-content) и заголовок")
    return {"name": None if _generic_title(title) else title, "entries": out, "lines": len(cands),
            "skipped": len(cands) - len(out)}


# ─────────────────────────── сбор по бумагам ───────────────────────────
def _source(name, url, err=None):
    s = {"source": name, "url": url, "status": "ok"}
    if isinstance(err, LayoutChanged):
        s.update(status="layout_changed", missing=str(err))
    elif isinstance(err, LimitReached):
        s.update(status="not_requested", error=str(err))
    elif err is not None:
        s.update(status="unavailable", error=str(err))
    return s


def _news(fetcher, url, name, today, d_from, d_to, sources):
    """Лента → (записи в окне, сведения о ленте) или исключение уже записано в sources."""
    try:
        parsed = parse_news(fetcher.get(url), today)
        err = check_news(parsed)
        if err:
            raise LayoutChanged(err)
    except FeedError as e:
        sources.append(_source(name, url, e))
        return None, {"status": sources[-1]["status"]}
    sources.append(_source(name, url))
    ents = parsed["entries"]
    oldest = ents[-1]["date"] if ents else None
    return ([e for e in ents if d_from <= e["date"] <= d_to],
            {"status": "ok", "entries_on_page": len(ents), "oldest": oldest,
             "covers_window_start": bool(oldest and oldest <= d_from)})


def collect(keys, d_from, d_to, today, fetcher):
    """Бумаги (тикер акции или ISIN облигации) × окно [d_from, d_to] (ISO) → документ `issuer-events@1`:
    по бумаге — записи ленты эмитента в окне и, для акций, строки таблицы отчётов; по источнику — статус
    ok / layout_changed (чего не нашлось) / unavailable (почему). Общий статус: layout_changed важнее unavailable."""
    sources, secs, reports = [], [], None
    tick = [k for k in keys if not ISIN_RE.match(k)]
    if tick:
        try:
            rows = parse_reports(fetcher.get(REPORTS_URL))
            err = check_reports(rows)
            if err:
                raise LayoutChanged(err)
            reports = rows
            sources.append(_source("smart-lab: таблица отчётов", REPORTS_URL))
        except FeedError as e:
            sources.append(_source("smart-lab: таблица отчётов", REPORTS_URL, e))
    for k in keys:
        if ISIN_RE.match(k):
            sec = {"key": k, "kind": "bond", "page": bond_url(k)}
            try:
                html = fetcher.get(sec["page"])
                slug = bond_slug(html)
                if not slug:
                    raise LayoutChanged("на странице выпуска нет ссылки на форум эмитента (/bonds/<slug>)")
                sources.append(_source("smart-lab: страница выпуска", sec["page"]))
            except FeedError as e:
                sources.append(_source("smart-lab: страница выпуска", sec["page"], e))
                sec.update(status=sources[-1]["status"], entries=[])
                secs.append(sec)
                continue
            sec.update(issuer_slug=slug, feed_url=bond_news_url(slug))
            name = "smart-lab: лента эмитента облигаций"
        else:
            sec = {"key": k, "kind": "share", "feed_url": news_url(k)}
            name = "smart-lab: лента акции"
            if reports is not None:
                want = share_keys(k)
                sec["reports"] = [dict(r, in_window=bool(r["published"] and d_from <= r["published"] <= d_to))
                                  for r in reports if r["ticker"] in want]
            else:
                sec["reports"] = None
                sec["reports_status"] = sources[0]["status"]
        ents, info = _news(fetcher, sec["feed_url"], name, today, d_from, d_to, sources)
        sec.update(info)
        sec["entries"] = ents or []
        secs.append(sec)
    st = [s["status"] for s in sources]
    status = "layout_changed" if "layout_changed" in st else "unavailable" if "unavailable" in st else "ok"
    seen, problems = set(), []
    for s in sources:          # одна строка на источник и причину (две бумаги одного эмитента — одна проблема)
        if s["status"] in ("layout_changed", "unavailable") and (s["source"], s["status"], s.get("missing") or s.get("error")) not in seen:
            seen.add((s["source"], s["status"], s.get("missing") or s.get("error")))
            problems.append(s)
    return {"schema": "issuer-events@1", "status": status, "today": today.isoformat(),
            "window": {"from": d_from, "to": d_to}, "securities": secs, "sources": sources, "problems": problems,
            "pages_requested": fetcher.requests, "max_pages": fetcher.max_pages, "not_requested": fetcher.limited}
