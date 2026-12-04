"""Таблица вышедших отчётов (RPT-FEED, решение владельца): сайт без модели отмечает условия «вышел отчёт».

Раз в сутки утром, до утренних уведомлений (REPORTS_AT, по умолчанию 08:10; повтор при сбое — REPORTS_RETRY_AT 08:25,
тем же механизмом задач notifier.job_due), hub-notify загружает страницу smart-lab `q/shares_fundamental3/` (отчёты
МСФО/РСБУ акций: название, тикер, период «2026Q3-МСФО», дата публикации, ссылка на документ) и разбирает её:

  parse(html)        → issuer_feed.parse_reports — общий разборщик `_shared-references/issuer_feed.py` (им же ленты
                       эмитентов разбирает скилл forecast-monitor): [{ticker, name, period, standard, published, doc_url}]
                       по шаблонам ячеек, не по номерам колонок; таблицы с «дата публикации» в шапке (акции и банки).
  check_rows(rows)   → issuer_feed.check_reports: текст «чего не нашлось» или None (таблицы нет, строк меньше MIN_ROWS,
                       ни одной даты) — тот же текст, что `layout_changed` у скрипта скилла.
  match(...)         → для ОТКРЫТЫХ условий `report_published` (pending по модулю (а): не сработало, не снято, окно и
                       срок не прошли): ключ — тикер акции (ISIN → тикер акции по Portfolio/security-types.json;
                       привилегированная → обыкновенная того же эмитента; облигации и фонды — пропуск молча). Срабатывает,
                       если в таблице есть отчёт бумаги с датой публикации СТРОГО ПОЗЖЕ даты постановки последней версии
                       условия и не позже сегодня; текст условия (trigger.value + event_text) называет только «МСФО» —
                       строка РСБУ не считается, только «РСБУ» — не считается МСФО; оба или ни одного — любой стандарт.
                       → события event_found + fired (by: site, data {doc, period, standard, published, source: smart-lab})
                       с меткой `rf:<id>@<version>:<тикер>:<период>` — тот же путь, что находки монитора (очередь
                       cond_outbox уведомителя → внутренний маршрут hub-api, повтор гасит сервер).
  fetch_page(...)    → общая загрузка страницы источника с вежливой частотой: не чаще раза в MIN_GAP_MIN минут на
                       источник (отметка попытки — в DATA/sources.json до запроса), таймаут, обычный User-Agent без
                       данных владельца, не больше MAX_BYTES (загрузка — issuer_feed.http_get). Ленты эмитентов (EVT-PASS) разбирает
                       тот же issuer_feed (parse_news, bond_slug); сайт их пока не опрашивает.
  run(...)           → (итог для журнала, события, документ проверки `_hub/checks/reports.json`). Разбор не прошёл —
                       статус error, условия не трогаются, находка «Таблица отчётов не разобрана» (жёлтая); удачная
                       загрузка находку снимает. Кэш разбора — DATA/report-feed.json (том hub-notify, не Claude-Memory).

Отсутствие строки в таблице не значит, что отчёта нет: таблица покрывает только акции, и не все. Режим сайта «без ИИ»
задачу не останавливает — модели здесь нет. Только stdlib.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import page_checks


def _shared_dir():
    """Каталог общих модулей: в контейнере — `pdl/_shared-references/` рядом с этим файлом (deploy.zsh), в репозитории —
    `../../../_shared-references`. Разбор страниц живёт там (issuer_feed.py) — один на сайт и скилл forecast-monitor."""
    here = Path(__file__).resolve().parent
    for cand in (here / "pdl" / "_shared-references", here.parent.parent.parent / "_shared-references"):
        if (cand / "issuer_feed.py").is_file():
            return cand
    raise FileNotFoundError("report_feed: нет issuer_feed.py ни в pdl/_shared-references, ни в _shared-references/")


if str(_shared_dir()) not in sys.path:
    sys.path.insert(0, str(_shared_dir()))
import issuer_feed as IF  # noqa: E402 — разбор таблицы отчётов (parse_reports / check_reports), загрузка страницы

SOURCE = "smart-lab"
URL = os.environ.get("REPORTS_URL", IF.REPORTS_URL)
USER_AGENT = IF.USER_AGENT          # обычный браузерный User-Agent: ни имени владельца, ни адреса кабинета
TIMEOUT = IF.TIMEOUT
MAX_BYTES = IF.MAX_BYTES
MIN_GAP_MIN = 10            # не чаще раза в столько минут на источник (расписание — раз в сутки, повтор — раз)
MIN_ROWS = IF.MIN_REPORT_ROWS
CACHE = "report-feed.json"
SOURCES = "sources.json"
CHECK = "reports"           # _hub/checks/reports.json, выключатель hub_settings.CHECKS
CACHE_SCHEMA = "report-feed@1"
ISIN_RE = IF.ISIN_RE
_MSK = timezone(timedelta(hours=3))
FIX = "Ничего делать не нужно, если завтра пройдёт; повторяется — проверить страницу smart-lab.ru/q/shares_fundamental3/ " \
      "(сменилась вёрстка — разборщику _shared-references/issuer_feed.py нужна правка; им же пользуется монитор прогнозов) " \
      "или выключить задачу reports (JOBS_OFF)."
parse = IF.parse_reports            # HTML → строки таблицы (общий разборщик)
check_rows = IF.check_reports       # проверка разбора: текст «чего не нашлось» или None


FeedError = IF.FeedError            # страница не загрузилась или не разобралась: условия не трогаются


class TooSoon(FeedError):
    """Запрос к источнику чаще MIN_GAP_MIN — не делается."""


# ─────────────────────────── загрузка ───────────────────────────
_http_get = IF.http_get


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def fetch_page(name, url, now, data_dir, getter=None, min_gap_min=MIN_GAP_MIN):
    """Одна страница источника `name` с вежливой частотой: попытка отмечается в DATA/sources.json ДО запроса (сбой
    тоже считается попыткой); раньше min_gap_min минут после прошлой — TooSoon без запроса. → текст страницы."""
    p = Path(data_dir) / SOURCES
    log = _read_json(p, {})
    last = (log.get(name) or {}).get("last_try")
    if last:
        try:
            if (now - datetime.fromisoformat(last)).total_seconds() < min_gap_min * 60:
                raise TooSoon(f"{name}: прошлый запрос в {last[11:16]} — не чаще раза в {min_gap_min} мин")
        except (TypeError, ValueError):
            pass
    log[name] = {"last_try": now.astimezone(_MSK).isoformat(timespec="seconds"), "url": url}
    _write_json(p, log)
    try:
        return (getter or _http_get)(url)
    except FeedError:
        raise
    except Exception as e:  # noqa: BLE001 — сеть, HTTP, кодировка: одним видом ошибки
        raise FeedError(f"загрузка {url}: {type(e).__name__}: {e}"[:300]) from None


# ─────────────────────────── сопоставление с условиями ───────────────────────────
def load_types(root):
    """Portfolio/security-types.json → {тикер: {type, moex_type, isin}}; нет или битый — {}."""
    d = _read_json(Path(root) / "Portfolio/security-types.json", {})
    m = d.get("by_ticker") if isinstance(d, dict) else None
    return m if isinstance(m, dict) else {}


def share_tickers(key, types):
    """Ключ условия → тикеры акций для таблицы ([] — не акция: облигация, фонд, ISIN без акции). Привилегированная —
    ещё и обыкновенная того же эмитента (таблица ведёт эмитента по основному тикеру)."""
    key = str(key or "").upper()
    if ISIN_RE.match(key):
        hits = [t for t, v in types.items() if isinstance(v, dict) and v.get("isin") == key and v.get("type") == "stock"]
        if not hits:
            return []
        key = sorted(hits)[0]
    v = types.get(key) if isinstance(types.get(key), dict) else {}
    if v.get("type") and v.get("type") != "stock":
        return []
    out = [key]
    if (v.get("moex_type") == "preferred_share" or not v) and len(key) == 5 and key.endswith("P"):
        out.append(key[:-1])
    return out


def wanted_standard(text):
    """Стандарт из текста условия: «МСФО» → МСФО, «РСБУ» → РСБУ, названы оба → None (любой).
    Стандарт не назван → МСФО: отчёт РСБУ выходит раньше и обычно не тот, которого ждут, — условие лучше
    сработает позже (или по своей дате окна), чем ложно."""
    t = str(text or "").upper()
    ifrs, ras = "МСФО" in t or "IFRS" in t, "РСБУ" in t
    if ifrs and ras:
        return None
    return "РСБУ" if ras else "МСФО"


def match(rows_cm, latest, feed, today, types, ev_found="event_found", ev_fired="fired", pending="pending",
          report="report_published"):
    """Открытые условия `report_published` × таблица → (posts [(метка, тело)], обзор [строка на условие]).
    rows_cm — строки модуля (а) на today; latest — последние версии определений (created_at, event_text)."""
    by_t = {}
    for r in feed:
        by_t.setdefault(r["ticker"], []).append(r)
    posts, table = [], []
    for r in rows_cm:
        if (r.get("trigger") or {}).get("type") != report or r.get("status") != pending or not r.get("active"):
            continue
        d = latest.get(r["id"]) or {}
        text = " ".join(str(x) for x in ((r.get("trigger") or {}).get("value"), d.get("event_text")) if x)
        since = str(d.get("created_at") or "")[:10]
        row = {"id": r["id"], "version": r["version"], "key": r["key"], "text": text, "since": since,
               "window_end": r.get("window_end"), "standard": wanted_standard(text), "reports": [], "hit": None,
               "skip": None}
        table.append(row)
        tick = share_tickers(r["key"], types)
        if not tick:
            row["skip"] = "не акция"
            continue
        reps = [x for t in tick for x in by_t.get(t, [])]
        row["reports"] = [{k: x[k] for k in ("ticker", "period", "standard", "published", "doc_url")} for x in reps]
        cands = [x for x in reps if x["published"] and since and since < x["published"] <= today
                 and (not row["standard"] or x["standard"] == row["standard"])]
        if not cands:
            continue
        hit = sorted(cands, key=lambda x: (x["published"], x["period"] or ""))[-1]
        row["hit"] = hit
        data = {"doc": hit["doc_url"] or URL, "period": hit["period"], "standard": hit["standard"],
                "published": hit["published"], "source": SOURCE}
        mark = f"rf:{r['id']}@{r['version']}:{hit['ticker']}:{hit['period']}"
        for ev in (ev_found, ev_fired):
            posts.append((mark, {"condition_id": r["id"], "version": r["version"], "event": ev, "by": "site",
                                 "data": dict(data)}))
    return posts, table


# ─────────────────────────── прогон ───────────────────────────
def check_doc(today, ran_at, error=None):
    """Документ `_hub/checks/reports.json` (page-check@1): ошибка разбора — одна жёлтая находка, иначе пусто."""
    items = []
    if error:
        items.append(page_checks._item(
            "reports_unparsed", "reports", "yellow", "Таблица отчётов не разобрана — условия «вышел отчёт» сайт не проверяет",
            f"Утренняя загрузка smart-lab.ru/q/shares_fundamental3/: {error}. Пока так, условия «вышел отчёт» срабатывают "
            "только по находке монитора, кнопке «вышел» или по концу окна.", FIX))
    return page_checks._doc(CHECK, today, items, ran_at)


def run(root, data_dir, now, defs, state, merge, last_defs, getter=None, seen=None, consts=None):
    """Загрузка → разбор → сопоставление. → (итог для журнала {status, …}, posts, документ проверки).
    merge / last_defs — функции модуля (а) (conditions_merge.merge, _last_defs); consts — коды событий и статуса."""
    today = now.astimezone(_MSK).date().isoformat()
    ran_at = now.astimezone(_MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")
    cache_p = Path(data_dir) / CACHE
    try:
        html = fetch_page(SOURCE, URL, now, data_dir, getter)
        rows = parse(html)
        err = check_rows(rows)
        if err:
            raise FeedError(err)
    except FeedError as e:
        prev = _read_json(cache_p, {})
        prev.update(schema=CACHE_SCHEMA, last_try=ran_at, last_error=str(e))
        _write_json(cache_p, prev)
        return {"status": "error", "error": str(e)[:300]}, [], check_doc(today, ran_at, str(e))
    _write_json(cache_p, {"schema": CACHE_SCHEMA, "source": SOURCE, "url": URL, "fetched_at": ran_at, "last_try": ran_at,
                          "last_error": None, "count": len(rows), "rows": rows})
    summ = {"status": "ok", "rows": len(rows), "tickers": len({r["ticker"] for r in rows})}
    if defs is None:
        summ["conds"] = "не читаются"
        return summ, [], check_doc(today, ran_at)
    seen = seen or {}
    rows_cm = merge(defs, state, today)
    posts, table = match(rows_cm, last_defs(defs), rows, today, load_types(root), **(consts or {}))
    posts = [(m, b) for m, b in posts if m not in seen]
    summ.update(open=len(table), skipped=sum(1 for t in table if t["skip"]),
                fired=sorted({b["condition_id"] for _, b in posts}))
    return summ, posts, check_doc(today, ran_at)
