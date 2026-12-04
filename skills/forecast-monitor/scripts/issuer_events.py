#!/usr/bin/env python3
"""События по эмитентам из smart-lab тем же разборщиком, что у сайта (`issuer_feed.py`), — первый источник монитора.

Вход — бумаги (тикер акции или ISIN облигации) и окно дат; по каждой: записи ленты эмитента в окне (дата, заголовок,
ссылка, раскрытие эмитента или новость/пост, вид события по кодлисту event_kind) и, для акций, строки таблицы
вышедших отчётов. Выход — JSON `issuer-events@1` в stdout.

    python3 scripts/issuer_events.py --from 2026-01-01 --to 2026-01-15 AAA RU000A000000

Коды выхода и `status`:
    0  ok              — разобрано (в том числе «записей в окне нет»);
    4  layout_changed  — страница получена, но разбор не прошёл проверку: вёрстка источника изменилась
                         (`problems[]`: источник, адрес, `missing` — чего не нашлось; `owner_line` — строка владельцу);
    5  unavailable     — страница не получена: сеть закрыта, таймаут, HTTP-ошибка, ответ не страница smart-lab;
    2  ошибка вызова   — неверные аргументы или файл --html-file не сырой HTML.
Оба сбоя сразу — код 4: сигнал о вёрстке важнее.

Вежливость: один запрос на страницу за запуск (кэш), пауза между запросами, не больше MAX_PAGES страниц (остальные —
`not_requested`, не сбой), обычный User-Agent без данных владельца. `--html-file URL=ПУТЬ` — страница, полученная не
скриптом, только сырой HTML (текст или markdown инструмента чтения страниц не годится — код 2); `--no-network` —
без запросов. Отсутствие записи в ленте не доказывает, что события не было. Только stdlib.
"""
import argparse
import json
import os
import sys
from datetime import date

# Общий модуль — канон в _shared-references/; в упакованном .skill — рядом в scripts/ (pack.sh кладёт по импорту).
_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (os.path.normpath(os.path.join(_HERE, "..", "..", "..", "_shared-references")), _HERE):
    if _cand not in sys.path:
        sys.path.insert(0, _cand)
import issuer_feed as IF  # noqa: E402

EXIT = {"ok": 0, "layout_changed": 4, "unavailable": 5}
EXIT_USAGE = 2


def owner_line(problem):
    """Готовая строка владельцу для раздела проблем отчёта монитора."""
    if problem["status"] == "layout_changed":
        return (f"вёрстка источника {problem['source']} изменилась — скрипт разбора не работает; сайт этим же скриптом "
                f"проверяет условия „вышел отчёт“ — его тоже нужно править (не нашлось: {problem['missing']})")
    return f"источник {problem['source']} недоступен из среды скилла ({problem.get('error') or 'нет ответа'})"


def _usage(msg):
    print(json.dumps({"schema": "issuer-events@1", "status": "usage_error", "error": msg}, ensure_ascii=False))
    print(f"issuer_events: {msg}", file=sys.stderr)
    return EXIT_USAGE


def main(argv=None, getter=None, sleep=None):
    ap = argparse.ArgumentParser(description="События по эмитентам из smart-lab (лента эмитента + таблица отчётов)")
    ap.add_argument("keys", nargs="+", help="тикер акции или ISIN облигации")
    ap.add_argument("--from", dest="d_from", required=True, help="начало окна ГГГГ-ММ-ДД")
    ap.add_argument("--to", dest="d_to", help="конец окна ГГГГ-ММ-ДД (по умолчанию сегодня)")
    ap.add_argument("--today", help="сегодня ГГГГ-ММ-ДД (по умолчанию — дата МСК; год записей ленты считается от неё)")
    ap.add_argument("--html-file", action="append", default=[], metavar="URL=ПУТЬ",
                    help="сырой HTML страницы URL из файла (страница получена не скриптом)")
    ap.add_argument("--no-network", action="store_true", help="без запросов в сеть: только --html-file")
    ap.add_argument("--max-pages", type=int, default=IF.MAX_PAGES, help=f"предел страниц (не больше {IF.MAX_PAGES})")
    a = ap.parse_args(argv)
    try:
        today = date.fromisoformat(a.today) if a.today else IF.today_msk()
        d_from = date.fromisoformat(a.d_from).isoformat()
        d_to = date.fromisoformat(a.d_to).isoformat() if a.d_to else today.isoformat()
    except ValueError as e:
        return _usage(f"дата не ГГГГ-ММ-ДД: {e}")
    if d_from > d_to:
        return _usage(f"окно наоборот: {d_from} позже {d_to}")
    keys = []
    for k in a.keys:
        k = k.strip().upper()
        if not (IF.ISIN_RE.match(k) or IF.TICKER_RE.match(k)):
            return _usage(f"не тикер и не ISIN: {k}")
        if k not in keys:
            keys.append(k)
    files = {}
    for spec in a.html_file:
        url, sep, path = spec.partition("=")
        if not sep or not url.startswith("https://"):
            return _usage(f"--html-file ждёт URL=ПУТЬ: {spec}")
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            return _usage(f"--html-file {path}: {e}")
        if not IF.looks_like_html(text):
            return _usage(f"--html-file {path}: не сырой HTML страницы (текст или markdown не разбирается)")
        files[url] = text
    fetcher = IF.Fetcher(getter=getter, files=files, network=not a.no_network,
                         max_pages=max(0, min(a.max_pages, IF.MAX_PAGES)),
                         **({"sleep": sleep} if sleep else {}))
    doc = IF.collect(keys, d_from, d_to, today, fetcher)
    for p in doc["problems"]:
        p["owner_line"] = owner_line(p)
    print(json.dumps(doc, ensure_ascii=False, indent=1))
    return EXIT[doc["status"]]


if __name__ == "__main__":
    sys.exit(main())
