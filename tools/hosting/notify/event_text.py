"""Основной текст страницы записи ленты эмитента (smartlab.news, пост форума smart-lab) — разбор HTML и загрузка.

Вынесено из monitor_events без изменения поведения: монитор (проход 2, раскрытия без сути — monitor_events.TextLoader)
и набор для разбора акции (memo_pack, полный текст отчётных записей) берут текст одним кодом. Модуль не тянет клиента
модели: memo_pack импортирует его, не подключая вызов модели.

  TEXT_URL_RE   — единственные адреса, которые сайт открывает за текстом записи (smartlab.news/read, блог smart-lab);
  main_text     — HTML → основной текст (до limit знаков), служебная часть раскрытия пропущена;
  fetcher       — загрузчик issuer_feed.Fetcher с общим затвором пауз к smart-lab (monitor_job.FEED_GATE, ≥ 3 с между
                  запросами всех загрузчиков процесса) и той же паузой FEED_PAUSE_SEC; сертификат проверяет urllib
                  (контекст по умолчанию);
  page_text     — одна страница: (текст | None, откуда: fetched | bad_url | limit | error: …).
Только stdlib.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

TEXT_MAX = 1500
TEXT_URL_RE = re.compile(r"^https://(?:smartlab\.news/read/\d+[-\w%]*/?|smart-lab\.ru/blog/(?:[\w-]+/)?\d+\.php)$")
# служебная часть раскрытия «Решения СД»: кворум и итоги голосования — до содержания решений; модель её не видит
_CONTENT_MARK = re.compile(r"(?:\d\.\d+\.?\s*)?(?:формулировк\w+\s+решени|содержание\s+(?:отдельных\s+)?решени)", re.I)
_MESSAGE_MARK = re.compile(r"(?:^|\n)\s*2\.?\s*содержание\s+сообщения\s*:?\s*(?:\n|$)", re.I)
_VOTE_LINE = re.compile(r"^\s*(?:\d+\.\s*$|число\s+голосов|голосовали\b|[«\"](?:за|против|воздержал\w*)[»\"]|"
                        r"(?:итоги|результаты)\s+голосования\s*(?::\s*(?:[«\"]?за|$)|$|по\s+вопрос[^«\"]*$)|.*\bкворум)", re.I)


class _MainText(HTMLParser):
    """Основной текст страницы записи: smartlab.news — <div class="article__text">, пост форума smart-lab — первый
    <div class="content"> после заголовка <h1 class="title">. Теги-переносы (br, p, li, div) — перевод строки."""
    BREAK = {"br", "p", "li", "div", "tr", "h2", "h3"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.depth, self.done, self.seen_h1, self.parts = 0, False, False, []

    def handle_starttag(self, tag, attrs):
        cls = dict(attrs).get("class") or ""
        if self.done:
            return
        if self.depth:
            if tag == "div":
                self.depth += 1
            if tag in self.BREAK:
                self.parts.append("\n")
            return
        if tag == "h1":
            self.seen_h1 = True
        if tag == "div" and ("article__text" in cls.split() or (self.seen_h1 and cls.strip() == "content")):
            self.depth = 1

    def handle_startendtag(self, tag, attrs):
        if self.depth and not self.done and tag in self.BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.depth and not self.done and tag == "div":
            self.depth -= 1
            if not self.depth:
                self.done = True

    def handle_data(self, data):
        if self.depth and not self.done:
            self.parts.append(data)


def main_text(html, limit=TEXT_MAX):
    """HTML страницы записи → начало основного текста (до limit знаков) или "" — текста не нашлось. Служебная часть
    раскрытия (номер раздела «2. Содержание сообщения», кворум и итоги голосования) пропускается: начинается с
    содержания решений, если оно есть; ссылка «Источник: …» в конце отбрасывается."""
    p = _MainText()
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # noqa: BLE001 — битая вёрстка: текста нет
        return ""
    lines = [re.sub(r"[ \t ]+", " ", x).strip() for x in "".join(p.parts).split("\n")]
    t = "\n".join(x for x in lines if x)
    t = re.split(r"\n?Источник:\s*https?://", t, maxsplit=1)[0]
    m0 = _MESSAGE_MARK.search(t)                       # «1. Общие сведения» (наименование, ОГРН, ИНН) — до содержания
    if m0:
        t = t[m0.end():]
    m = _CONTENT_MARK.search(t)
    if m and re.search(r"кворум|голосовани", t[:m.start()], re.I):
        t = t[m.start():]
    t = "\n".join(x for x in t.split("\n") if not _VOTE_LINE.match(x)).strip()   # итоги голосования по вопросам
    return t[:limit]


def fetcher(*, getter=None, max_pages, sleep=None, gate=None):
    """Загрузчик страниц тем же способом, что TextLoader монитора: issuer_feed.Fetcher, пауза monitor_job.FEED_PAUSE_SEC,
    общий затвор monitor_job.FEED_GATE (gate — подмена в тестах). monitor_job импортируется только здесь: без загрузки
    модуль не тянет ни сеть, ни задачи сайта."""
    import time

    import monitor_job as MJ
    return MJ.IF.Fetcher(getter=getter, max_pages=max_pages, gate=MJ.FEED_GATE if gate is None else gate,
                         pause=MJ.FEED_PAUSE_SEC, sleep=sleep or time.sleep)


def page_text(f, url, limit):
    """Одна страница записи через загрузчик f → (текст | None, откуда): fetched, bad_url (адрес вне TEXT_URL_RE),
    limit (предел страниц за запуск), error: … (сбой загрузки или текста на странице нет)."""
    url = str(url or "")
    if not TEXT_URL_RE.match(url):
        return None, "bad_url"
    import monitor_job as MJ
    try:
        html = f.get(url)
    except MJ.IF.LimitReached:
        return None, "limit"
    except Exception as exc:  # noqa: BLE001 — сбой одной страницы не роняет сборку
        return None, f"error: {type(exc).__name__}: {exc}"[:160]
    t = main_text(html, limit)
    return (t, "fetched") if t else (None, "error: текста на странице не нашлось")
