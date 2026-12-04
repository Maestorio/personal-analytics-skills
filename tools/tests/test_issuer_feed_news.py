#!/usr/bin/env python3
"""Лента эмитента smartlab.news в общем разборщике `_shared-references/issuer_feed.py` (parse_company_news, company_url,
Fetcher для второго домена). Сети нет: страницы — синтетические фрагменты по разметке страниц
(строка `div.news__line`, дата с годом в `data-tippy-content`, тип — title у span в `news__icon`, ссылка `/read/<id>-…`).

Запуск из корня репозитория:
    python3 tools/tests/test_issuer_feed_news.py
"""
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "_shared-references"))
import issuer_feed as IF  # noqa: E402


def line(rid, tippy, title, kind=None, visible="23/11"):
    icon = (f'<span\n                title="{kind}"\n            >🔎</span>' if kind is not None else "")
    return f"""
                    <div class="news__line  ">
    <div class="news__date"
                    data-tippy-content="{tippy}"
            >
                    {visible}
            </div>
    <div class="news__icon" style="cursor:help;">
                    {icon}
                                </div>
    <div class="news__link">
        <a href="https://smartlab.news/read/{rid}-slug-{rid}"
            target="_blank"         >
                            {title}
                    </a>
    </div>
</div>"""


MORE = """
    <div class="news__line" style="margin-top: 1em; padding-left: 1em;">
        <div class="news__link">
            <a style="cursor: pointer" wire:click="$dispatch('older_company')">Загрузить еще</a>
        </div>
    </div>"""


def company(lines, name="Компания А", code="AAAA", more=True):
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta property="og:title" content="Биржевые новости,  новости фондового рынка - smartlab.news" />
<meta property="og:url" content="https://smartlab.news/company/{code}">
<title>{name}</title></head><body>
<main class="page"><div class="page__inner"><div class="news">
<div wire:snapshot="{{&quot;emitter&quot;:&quot;newer_company&quot;}}"></div>
{''.join(lines)}
{MORE if more else ''}
</div></div></main>
<footer><h1 class="footer__h1">Биржевые новости. Новости рынка акций</h1><a href="https://smartlab.news/info">i</a></footer>
</body></html>"""


NOT_FOUND = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>Биржевые новости, новости фондового рынка - smartlab.news</title></head>
<body><div class="md:flex"><div class="text-black">404</div>
<p class="text-grey-darker">Компания не найдена</p><a href="https://smartlab.news"><button>Go Home</button></a></div></body></html>"""

MAIN_PAGE = """<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<title>Биржевые новости, новости фондового рынка - smartlab.news</title></head><body>
<main class="page"><div class="news">""" + line(1, "23 ноября 2026 в 9:00 ", "Общая новость рынка") + """</div></main></body></html>"""


class CompanyNews(unittest.TestCase):
    def test_rows_dates_kinds(self):
        html = company([
            line(211919, "23 ноября 2026 в 8:14 ", "Компания А МСФО за 9М 2026 года: прибыль ₽4,5 млрд",
                 kind="Публикация отчета на сайте раскрытия (авто)"),
            line(211900, "5 ноября 2026 в 19:00 ", "Против Компании А подан иск в суд", kind=""),
            line(211800, "31 декабря 2025 в 23:59 ", "Эксперт РА подтвердил рейтинг", visible="31/12"),
        ])
        r = IF.parse_company_news(html)
        self.assertEqual(r["name"], "Компания А")
        self.assertEqual(r["lines"], 3)          # «Загрузить еще» — не запись
        self.assertEqual([e["id"] for e in r["entries"]], [211919, 211900, 211800])
        e0, e1, e2 = r["entries"]
        self.assertEqual(e0["published"], "2026-11-23T08:14:00+03:00")
        self.assertEqual(e0["kind_label"], "Публикация отчета на сайте раскрытия (авто)")
        self.assertEqual(e0["event_kind"], "report")
        self.assertEqual(e0["url"], "https://smartlab.news/read/211919-slug-211919")
        self.assertEqual(e0["title"], "Компания А МСФО за 9М 2026 года: прибыль ₽4,5 млрд")
        self.assertIsNone(e1["kind_label"])      # span с пустым title — типа нет
        self.assertEqual(e1["event_kind"], "court")
        self.assertIsNone(e2["kind_label"])      # строка без иконки типа
        self.assertEqual(e2["published"], "2025-12-31T23:59:00+03:00")   # год — из подсказки, не из «31/12»
        self.assertEqual(e2["event_kind"], "rating")

    def test_unknown_code_stub(self):
        with self.assertRaises(IF.UnknownCompany):
            IF.parse_company_news(NOT_FOUND)

    def test_main_page_instead_of_company(self):
        with self.assertRaises(IF.UnknownCompany):
            IF.parse_company_news(MAIN_PAGE)

    def test_company_without_rows(self):
        r = IF.parse_company_news(company([], name="РЖД", code="RZD", more=False))
        self.assertEqual((r["name"], r["entries"], r["lines"]), ("РЖД", [], 0))

    def test_layout_changed(self):
        broken = company([line(5, "когда-то", "Без даты")])
        with self.assertRaises(IF.LayoutChanged):
            IF.parse_company_news(broken)
        no_block = company([line(5, "1 мая 2026 в 10:00", "x")]).replace('<div class="news">', '<div class="feed">')
        with self.assertRaises(IF.LayoutChanged):
            IF.parse_company_news(no_block)
        named = NOT_FOUND.replace("Компания не найдена", "").replace(
            "Биржевые новости, новости фондового рынка - smartlab.news", "Компания Б")
        with self.assertRaises(IF.LayoutChanged):    # своя страница (имя в title), но без признаков ленты эмитента
            IF.parse_company_news(named)

    def test_partial_rows_skipped(self):
        r = IF.parse_company_news(company([line(7, "1 мая 2026 в 10:00", "Хорошая"), line(6, "кривая дата", "Плохая")]))
        self.assertEqual(([e["id"] for e in r["entries"]], r["skipped"]), ([7], 1))

    def test_company_url(self):
        self.assertEqual(IF.company_url("BBBB"), "https://smartlab.news/company/BBBB")
        for bad in ("", "../x", "a b", "BBBB/1", None, "x" * 33):
            with self.assertRaises(ValueError):
                IF.company_url(bad)


class FetcherDomains(unittest.TestCase):
    def test_news_site_page_accepted_smart_lab_unchanged(self):
        page = company([line(1, "1 мая 2026 в 10:00", "x")])
        self.assertTrue(IF.is_news_site_page(page))
        self.assertFalse(IF.is_source_page(page))      # проверка smart-lab прежняя: страница другого домена ей чужая
        calls = []

        def get(url):
            calls.append(url)
            return page
        f = IF.Fetcher(getter=get, pause=0)
        self.assertIs(f.get(IF.company_url("AAAA")), page)
        with self.assertRaises(IF.Unavailable):        # тот же HTML по адресу smart-lab — «не страница smart-lab»
            f.get(IF.news_url("AAAA"))
        stub = IF.Fetcher(getter=lambda u: "<html><body><div>проверка браузера</div></body></html>", pause=0)
        with self.assertRaises(IF.Unavailable) as cm:
            stub.get(IF.company_url("AAAA"))
        self.assertIn("smartlab.news", str(cm.exception))


if __name__ == "__main__":
    unittest.main(verbosity=1)
