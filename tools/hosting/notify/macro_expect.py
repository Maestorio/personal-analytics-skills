#!/usr/bin/env python3
"""«Ожидания рынка», шаг 1: Макроэкономический опрос Банка России.

Заморозка методики (проект §8): скиллы прогнозов и стресса папку macro-snapshots/expectations/ не читают; подать блок
expectations входом в цепочку прогнозов (macro-forecast-chain, FCA, советник) до 07.04.2027 — только после
явного решения владельца и строки в журнале заморозки.

Задача macro_expect (notifier.py) раз в сутки делает ОДИН GET файла опроса `full.xlsx` (адрес постоянный, ЦБ заменяет
файл на месте) с If-Modified-Since / If-None-Match; новое содержимое (sha256 другой) — копия в том данных
DATA/expectations/raw/cbr_survey/<выпуск>-<sha8>.xlsx (последние RAW_KEEP), разбор, дописывание строк в библиотеку.
Отказ сайта (403/429/451) записывается и не обходится: следующая попытка — завтра.

Разбор xlsx — своим читателем на stdlib (zipfile + xml.etree): общие строки, листы, числа, даты (число дней Excel по
формату ячейки), пустые ячейки, «-» вместо числа. Листы и строки опознаются по ПОДПИСЯМ: заголовок листа (название
показателя с определением), строка «Прогнозный период» (выпуски — даты 1-го числа месяца; столбец подписи — целевой
год 31.12.ГГГГ), блоки «Медиана · Среднее · Макс · 90-й процентиль · 3-й квартиль · 1-й квартиль · 10-й процентиль ·
Мин · Всего ответов». Разбираются пять показателей (INDICATORS); прочие листы — пропускаются.

Файлы библиотеки (пишет hub-api: дописывание строки и перезапись с base_hash):
  macro-snapshots/expectations/releases.jsonl — строка macro-expectations@1 на (источник, выпуск, показатель, целевой
      год); без перезаписи. Тот же ключ с тем же числом — пропуск; с другим — новая строка с revision N и находка
      «источник изменил прошлый выпуск»; число пропало из прошлого выпуска — находка без строки. Первый проход —
      разовая дозагрузка всех выпусков файла (с мая 2021) с backfill: true и published: null.
  macro-snapshots/expectations/latest.json — производный срез macro-expectations-latest@1 для страницы и набора
      разбора (items, pack_block, history, errors); перезаписывается только при изменении содержимого.
Разметка изменилась (нет заголовка, блока, подписи; не число в ячейке) — ошибка источника: строки не пишутся, старые
данные не трогаются, находка «разметка файла опроса изменилась». Показатель исчез из анкеты (новый выпуск — «-») —
«нет данных», не 0.

Находки проверки «llm» (check_items): опрос не обновлялся дольше STALE_DAYS дней, разметка изменилась, источник
изменил прошлый выпуск. pack_block(root, asof=None) — блок expectations для набора разбора акции (проект §6).

Проверка на сервере без записи:  python3 macro_expect.py --root <корень> --data <данные> --dry-run   (один запрос)
                              python3 macro_expect.py --file full.xlsx --dry-run                 (без сети)
Только stdlib.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import jobs
import ru_trust

MSK = timezone(timedelta(hours=3))
SCHEMA_ROW = "macro-expectations@1"
SCHEMA_LATEST = "macro-expectations-latest@1"
SOURCE = "cbr_survey"
URL = "https://www.cbr.ru/Content/Document/File/144490/full.xlsx"
PAGE_URL = "https://www.cbr.ru/statistics/ddkp/mo_br/"
DIR = "macro-snapshots/expectations"
RELEASES = DIR + "/releases.jsonl"
LATEST = DIR + "/latest.json"
STATE = "expectations/state.json"                    # DATA: заголовки ответа, sha обработанного файла, находки
RAW_DIR = "expectations/raw/cbr_survey"              # DATA: копии каждого нового содержимого файла
RAW_KEEP = 12
VALUATION_DB = "valuation.sqlite"                    # DATA: архив оценки (valuation_archive.DB), таблица zcyc_day
STALE_DAYS = 70                                      # выпуски раз в ~6 недель; дольше — опрос не обновлялся
REVISION_SHOW_DAYS = 30                              # находка «изменил прошлый выпуск» держится столько дней
PACK_MAX_BYTES = 1536
OFZ_TERMS = (1, 2, 5)
OFZ_NOTE = "включает премию за срок, не прогноз ставки"
TIMEOUT = 60
MAX_DOWNLOAD = 20 * 1024 * 1024
MAX_UNZIPPED = 80 * 1024 * 1024                      # защита от «zip-бомбы»: настоящий файл ~4 МБ в распакованном виде
GATE_SEC = 60.0                                      # не чаще одного запроса к cbr.ru в минуту из этого модуля
REFUSED_CODES = frozenset({401, 403, 429, 451})
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
CHECK_TARGET = "/tools/hub.html#settings=api"
MONTHS_RU = ("янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")


class SourceError(Exception):
    """Ошибка источника (не данные)."""


class Refused(SourceError):
    """Сайт отказал (403/429/…): не обходится, следующая попытка — по расписанию."""


class Unavailable(SourceError):
    """Сеть, таймаут, 5xx, слишком большой ответ."""


class LayoutChanged(SourceError):
    """Файл получен, но разметка не та: текст — чего не нашлось."""


class XlsxError(LayoutChanged):
    """Не читается как xlsx."""


# ─────────────────────────── показатели ───────────────────────────
def _norm(s):
    return re.sub(r"\s+", " ", str(s).replace("ё", "е").replace("Ё", "Е")).strip()


def _low(s):
    return _norm(s).lower()


# code → подпись для страницы, единица, подпись числа в наборе (год), опознание листа по заголовку (нижний регистр)
INDICATORS = {
    "key_rate_avg": {"label": "Ключевая ставка, в среднем за год", "unit": "% годовых",
                     "pack": lambda y: f"ключевая ставка в среднем за {y} г., %",
                     "match": lambda t: t.startswith("ключевая ставка") and "в среднем за год" in t},
    "cpi_dec": {"label": "Инфляция, декабрь к декабрю", "unit": "%",
                "pack": lambda y: f"инфляция, дек. {y} к дек. {int(y) - 1}, %",
                "match": lambda t: t.startswith("ипц") and "дек. к дек" in t},
    "usd_avg": {"label": "USD/RUB, в среднем за год", "unit": "руб. за долл.",
                "pack": lambda y: f"USD/RUB в среднем за {y} г., руб.",
                "match": lambda t: "usd" in t and "в среднем за год" in t},
    "oil_tax_avg": {"label": "Цена нефти для налогообложения, в среднем за год", "unit": "долл. за барр.",
                    "pack": lambda y: f"нефть для налогообложения (Urals), в среднем за {y} г., $/барр.",
                    "match": lambda t: "нефти для налогообложения" in t},
    "gdp": {"label": "Рост ВВП", "unit": "% г/г",
            "pack": lambda y: f"рост ВВП за {y} г., % г/г",
            "match": lambda t: t.startswith("ввп") and "г/г" in t},
}
STAT_LABELS = {"медиана": "median", "median": "median", "среднее": "mean", "average": "mean", "макс": "max",
               "max": "max", "90-й процентиль": "p90", "90th percentile": "p90", "3-й квартиль": "p75",
               "3rd quartile": "p75", "1-й квартиль": "p25", "1st quartile": "p25", "10-й процентиль": "p10",
               "10th percentile": "p10", "мин": "min", "min": "min", "всего ответов": "n", "total answers": "n"}
STAT_ORDER = ("median", "mean", "p10", "p25", "p75", "p90", "min", "max", "n")
STAT_REQUIRED = ("median", "p10", "p90", "n")
STAT_RU = {"median": "Медиана", "p10": "10-й процентиль", "p90": "90-й процентиль", "n": "Всего ответов"}
HEADER_LABEL = "прогнозный период"
DASHES = {"", "-", "—", "–"}


# ─────────────────────────── читатель xlsx (stdlib) ───────────────────────────
_M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
_BUILTIN_DATE_FMTS = frozenset(range(14, 23)) | {45, 46, 47}
_CELL_RE = re.compile(r"^([A-Z]+)(\d+)$")


def excel_date(n):
    """Число дней Excel (система 1900) → date; дробная часть — datetime."""
    n = float(n)
    base = datetime(1899, 12, 30)
    if n == int(n):
        return (base + timedelta(days=int(n))).date()
    return base + timedelta(days=n)


def _col_index(letters):
    i = 0
    for ch in letters:
        i = i * 26 + (ord(ch) - 64)
    return i - 1


def _is_date_format(code):
    s = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.', "", code or "").lower()
    if "general" in s or not s:
        return False
    return bool(re.search(r"[dy]", s) or (re.search(r"m", s) and not re.search(r"[0#?]", s)))


def _xml(z, name):
    try:
        return ET.fromstring(z.read(name))
    except KeyError:
        return None
    except ET.ParseError as e:
        raise XlsxError(f"{name}: не XML ({e})") from None


def _text_of(el):
    """Текст элемента si / is: <t> напрямую и в <r>; фонетика <rPh> пропускается."""
    parts = []
    for ch in el:
        if ch.tag == _M + "t":
            parts.append(ch.text or "")
        elif ch.tag == _M + "r":
            parts.extend(t.text or "" for t in ch.iter(_M + "t"))
    return "".join(parts)


def read_xlsx(src):
    """xlsx (путь или байты) → [(имя листа, строки)]; строки — списки значений с колонки A: str, int, float, date,
    datetime, bool, None. Порядок листов — как в книге."""
    data = Path(src).read_bytes() if isinstance(src, (str, Path)) else bytes(src)
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise XlsxError("файл не zip (не xlsx)") from None
    with z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise XlsxError("распакованный файл больше предела")
        wb = _xml(z, "xl/workbook.xml")
        if wb is None:
            raise XlsxError("нет xl/workbook.xml")
        rels = _xml(z, "xl/_rels/workbook.xml.rels")
        targets = {}
        for r in (rels.iter(_PKG_REL) if rels is not None else ()):
            t = r.get("Target", "")
            targets[r.get("Id")] = t.lstrip("/") if t.startswith("/") else "xl/" + t
        sst = []
        ss = _xml(z, "xl/sharedStrings.xml")
        if ss is not None:
            sst = [_text_of(si) for si in ss.iter(_M + "si")]
        date_styles = set()
        st = _xml(z, "xl/styles.xml")
        if st is not None:
            custom = {int(f.get("numFmtId")): f.get("formatCode", "") for f in st.iter(_M + "numFmt")}
            xfs = st.find(_M + "cellXfs")
            for i, xf in enumerate(xfs if xfs is not None else ()):
                fid = int(xf.get("numFmtId", "0"))
                if fid in _BUILTIN_DATE_FMTS or (fid in custom and _is_date_format(custom[fid])):
                    date_styles.add(i)
        out = []
        for sh in wb.iter(_M + "sheet"):
            path = targets.get(sh.get(_R_ID))
            root = _xml(z, path) if path else None
            if root is None:
                raise XlsxError(f"лист «{sh.get('name')}»: нет файла листа")
            out.append((sh.get("name", ""), _sheet_rows(root, sst, date_styles)))
        return out


def _cell_value(c, sst, date_styles):
    t = c.get("t", "n")
    v = c.find(_M + "v")
    vt = v.text if v is not None else None
    if t == "inlineStr":
        i = c.find(_M + "is")
        return _text_of(i) if i is not None else None
    if vt is None:
        return None
    if t == "s":
        try:
            return sst[int(vt)]
        except (ValueError, IndexError):
            raise XlsxError(f"ячейка {c.get('r')}: нет общей строки {vt}") from None
    if t in ("str", "e"):
        return vt
    if t == "b":
        return vt.strip() == "1"
    try:
        num = int(vt) if re.fullmatch(r"-?\d+", vt.strip()) else float(vt)
    except ValueError:
        raise XlsxError(f"ячейка {c.get('r')}: не число «{vt[:20]}»") from None
    if int(c.get("s", "0") or 0) in date_styles:
        return excel_date(num)
    return num


def _sheet_rows(root, sst, date_styles):
    rows = {}
    data = root.find(_M + "sheetData")
    next_r = 1
    for row in (data if data is not None else ()):
        if row.tag != _M + "row":
            continue
        rn = int(row.get("r") or next_r)
        next_r = rn + 1
        cells, next_c = {}, 0
        for c in row.iter(_M + "c"):
            m = _CELL_RE.match(c.get("r") or "")
            ci = _col_index(m.group(1)) if m else next_c
            next_c = ci + 1
            val = _cell_value(c, sst, date_styles)
            if val is not None:
                cells[ci] = val
        if cells:
            rows[rn] = cells
    if not rows:
        return []
    out = []
    for rn in range(1, max(rows) + 1):
        cells = rows.get(rn, {})
        out.append([cells.get(i) for i in range(max(cells) + 1)] if cells else [])
    return out


# ─────────────────────────── разбор опроса ───────────────────────────
def _cell(rows, r, c):
    return rows[r][c] if r < len(rows) and c < len(rows[r]) else None


def _release_id(v):
    if isinstance(v, (date, datetime)):
        return f"{v.year:04d}-{v.month:02d}"
    return None


def _target(v):
    if isinstance(v, (date, datetime)):
        return str(v.year)
    if isinstance(v, int) and 1990 <= v <= 2100:
        return str(v)
    return None


def _num(v, where):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and _norm(v) in DASHES:
        return None
    raise LayoutChanged(f"{where}: не число «{str(v)[:20]}»")


def _title(rows, header_row):
    for r in range(min(header_row, len(rows))):
        for v in rows[r]:
            if isinstance(v, str) and _norm(v):
                t = _low(v)
                if t.startswith("агрегированные результаты") or t.startswith("aggregated survey"):
                    continue
                return _norm(v)
    return None


def _find_header(rows):
    for r in range(min(len(rows), 20)):
        for c, v in enumerate(rows[r]):
            if isinstance(v, str) and _low(v) == HEADER_LABEL:
                return r, c
    return None


def parse_sheet(name, rows):
    """Лист показателя → {"title", "definition", "releases": [id], "values": {release: {target: stat}}}.
    LayoutChanged — разметка не та. Лист без строки «Прогнозный период» — None (не лист показателя)."""
    hdr = _find_header(rows)
    if hdr is None:
        return None
    hr, tc = hdr
    title = _title(rows, hr)
    if not title:
        raise LayoutChanged(f"лист «{name}»: нет заголовка показателя над «Прогнозный период»")
    cols = []
    for c in range(tc + 1, len(rows[hr])):
        v = rows[hr][c]
        if v is None or (isinstance(v, str) and not _norm(v)):
            continue
        rid = _release_id(v)
        if rid is None:
            raise LayoutChanged(f"лист «{name}»: в строке «Прогнозный период» не дата выпуска «{str(v)[:20]}»")
        cols.append((c, rid))
    if not cols:
        raise LayoutChanged(f"лист «{name}»: нет столбцов выпусков")
    ids = [rid for _, rid in cols]
    if len(set(ids)) != len(ids):
        raise LayoutChanged(f"лист «{name}»: выпуск повторяется в строке «Прогнозный период»")
    values = {rid: {} for rid in ids}
    seen, cur = set(), None
    for r in range(hr + 1, len(rows)):
        row = rows[r]
        label = next((_low(v) for v in row[:tc] if isinstance(v, str) and _norm(v)), None)
        if label is not None:
            cur = STAT_LABELS.get(label)
            if cur:
                seen.add(cur)
        tgt = _target(_cell(rows, r, tc))
        if not cur or tgt is None:
            continue
        for c, rid in cols:
            x = _num(_cell(rows, r, c), f"лист «{name}», строка {r + 1}")
            stat = values[rid].setdefault(tgt, {})
            if cur in stat:
                raise LayoutChanged(f"лист «{name}»: целевой год {tgt} повторяется в блоке «{label}»")
            stat[cur] = x
    missing = [STAT_RU[k] for k in STAT_REQUIRED if k not in seen]
    if missing:
        raise LayoutChanged(f"лист «{name}»: нет блока «{'», «'.join(missing)}»")
    clean = {}
    for rid, by_t in values.items():
        for tgt, stat in by_t.items():
            if stat.get("median") is None:
                continue
            s = {}
            for k in STAT_ORDER:
                x = stat.get(k)
                if x is None:
                    s[k] = None
                elif k == "n":
                    s[k] = int(round(x))
                else:
                    s[k] = round(x, 6)
            clean.setdefault(rid, {})[tgt] = s
    return {"title": title, "definition": title, "releases": ids, "values": clean}


def parse_survey(src):
    """Файл опроса → {"indicators": {code: parse_sheet(...) + sheet}, "sheets": [(лист, заголовок, code|None)],
    "errors": [текст]}. Ошибки разметки собираются по всем листам (errors не пуст — данные не использовать)."""
    try:
        sheets = read_xlsx(src)
    except LayoutChanged as e:
        return {"indicators": {}, "sheets": [], "errors": [str(e)]}
    out, listing, errors = {}, [], []
    for name, rows in sheets:
        try:
            p = parse_sheet(name, rows)
        except LayoutChanged as e:
            errors.append(str(e))
            listing.append((name, None, None))
            continue
        if p is None:
            listing.append((name, None, None))
            continue
        t = p["title"].lower()
        code = next((k for k, d in INDICATORS.items() if d["match"](t)), None)
        listing.append((name, p["title"], code))
        if code is None:
            continue
        if code in out:
            errors.append(f"показатель {code}: два листа («{out[code]['sheet']}» и «{name}»)")
            continue
        p["sheet"] = name
        out[code] = p
    for code in INDICATORS:
        if code not in out and not any(f"показатель {code}" in e for e in errors):
            errors.append(f"показатель {code}: нет листа с подписью «{INDICATORS[code]['label']}»")
    return {"indicators": out, "sheets": listing, "errors": errors}


# ─────────────────────────── строки releases.jsonl ───────────────────────────
def load_rows(root):
    """Строки releases.jsonl из библиотеки (том /srv, только чтение) → [dict]. Битые строки пропускаются."""
    p = Path(root) / RELEASES
    out = []
    try:
        text = p.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return out
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("source") and d.get("release") and d.get("indicator"):
            out.append(d)
    return out


def _key(d):
    return (d.get("source"), d.get("release"), d.get("indicator"), str(d.get("target")))


def last_rows(rows):
    """Ключ → последняя строка (последняя ревизия: строки только дописываются)."""
    out = {}
    for d in rows:
        k = _key(d)
        if k not in out or int(d.get("revision") or 0) >= int(out[k].get("revision") or 0):
            out[k] = d
    return out


def _same(a, b):
    a, b = a or {}, b or {}
    for k in STAT_ORDER:
        x, y = a.get(k), b.get(k)
        if (x is None) != (y is None):
            return False
        if x is not None and abs(float(x) - float(y)) > 1e-6:
            return False
    return True


def plan(parsed, rows, *, seen_at, sha, published=None):
    """Разбор + имеющиеся строки → (новые строки, ревизии, пропавшие). Первый проход (строк источника нет) — все
    выпуски с backfill: true и published: null; дальше новый выпуск — backfill: false, published — у самого нового
    выпуска файла (дата Last-Modified или день, когда увидели), у прочих новых — null."""
    mine = [d for d in rows if d.get("source") == SOURCE]
    first = not mine
    last = last_rows(mine)
    known_rel = {d["release"] for d in mine}
    newest = max((r for p in parsed.values() for r in p["releases"]), default=None)
    new, revisions, removed = [], [], []
    for code, p in parsed.items():
        for rid in p["releases"]:
            for tgt, stat in sorted(p["values"].get(rid, {}).items()):
                k = (SOURCE, rid, code, tgt)
                old = last.get(k)
                if old is not None and _same(old.get("stat"), stat):
                    continue
                row = {"schema": SCHEMA_ROW, "source": SOURCE, "release": rid, "published": None,
                       "indicator": code, "target": tgt, "unit": INDICATORS[code]["unit"],
                       "definition": p["definition"], "stat": stat, "url": URL, "raw_sha256": sha,
                       "seen_at": seen_at, "backfill": first}
                if old is not None:
                    row["published"] = old.get("published")
                    row["backfill"] = False
                    row["revision"] = int(old.get("revision") or 0) + 1
                    revisions.append({"key": f"{rid} {code} {tgt}", "old": (old.get("stat") or {}).get("median"),
                                      "new": stat.get("median"), "kind": "changed"})
                elif not first and rid in known_rel:
                    revisions.append({"key": f"{rid} {code} {tgt}", "old": None, "new": stat.get("median"),
                                      "kind": "added"})
                elif not first and rid == newest:
                    row["published"] = published
                new.append(row)
    for k, old in last.items():
        _, rid, code, tgt = k
        p = parsed.get(code)
        if p is None:
            continue
        if tgt not in p["values"].get(rid, {}):
            revisions.append({"key": f"{rid} {code} {tgt}", "old": (old.get("stat") or {}).get("median"),
                              "new": None, "kind": "removed"})
            removed.append(k)
    return new, revisions, removed


# ─────────────────────────── ОФЗ из архива оценки ───────────────────────────
def ofz_points(data_dir, before=None):
    """КБД из архива оценки (DATA/valuation.sqlite → zcyc_day) на последнюю дату (< before) → ({"as_of", "points":
    {срок: доходность}}, None) или (None, причина)."""
    if data_dir is None:
        return None, "том данных hub-notify не указан"
    p = Path(data_dir) / VALUATION_DB
    if not p.is_file():
        return None, "архива оценки нет (DATA/valuation.sqlite)"
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
        try:
            q = "SELECT date FROM zcyc_day WHERE value IS NOT NULL" + (" AND date < ?" if before else "") + \
                " ORDER BY date DESC LIMIT 1"
            r = con.execute(q, (str(before),) if before else ()).fetchone()
            if not r:
                return None, "в архиве оценки нет кривой ОФЗ" + (f" до {before}" if before else "")
            day = r[0]
            pts = {}
            for per, val in con.execute("SELECT period, value FROM zcyc_day WHERE date=?", (day,)):
                try:
                    per, val = float(per), float(val)
                except (TypeError, ValueError):
                    continue
                for t in OFZ_TERMS:
                    if abs(per - t) < 1e-6:
                        pts[t] = round(val, 2)
        finally:
            con.close()
    except sqlite3.Error as e:
        return None, f"архив оценки не читается: {e}"[:200]
    if not pts:
        return None, f"в кривой ОФЗ на {day} нет сроков 1, 2, 5 лет"
    return {"as_of": day, "points": pts}, None


# ─────────────────────────── срез latest.json и блок набора ───────────────────────────
def _r(x, nd=1):
    if x is None:
        return None
    v = round(float(x), nd)
    return int(v) if v == int(v) else v


def _ddmm(iso):
    s = str(iso or "")
    return f"{s[8:10]}.{s[5:7]}" if len(s) >= 10 else s


def _month_ru(rid):
    return f"{MONTHS_RU[int(rid[5:7]) - 1]} {rid[:4]}"


def pack_years(d):
    """Годы набора: текущий и следующий, пока до конца года больше 2 месяцев; дальше — следующий и через год (§2)."""
    y = d.year
    return [y, y + 1] if (date(y, 12, 31) - d).days > 61 else [y + 1, y + 2]


def _index(last):
    """last_rows → (по ключу (code, release, target) → строка, отсортированные выпуски)."""
    by = {}
    for (src, rid, code, tgt), d in last.items():
        if src == SOURCE:
            by[(code, rid, tgt)] = d
    rels = sorted({rid for (_, rid, _) in by})
    return by, rels


def _release_info(by, rid):
    rows = [d for (c, r, t), d in by.items() if r == rid]
    pub = next((d.get("published") for d in rows if d.get("published")), None)
    n = max((int((d.get("stat") or {}).get("n") or 0) for d in rows), default=0) or None
    return {"id": rid, "published": pub, "n": n, "backfill": all(bool(d.get("backfill")) for d in rows)}


def _definition(by, code):
    rows = sorted(((r, d) for (c, r, t), d in by.items() if c == code), key=lambda x: x[0])
    return rows[-1][1].get("definition") if rows else None


def _block(by, rels, rid, prev, years, ofz):
    """Блок expectations для набора (проект §6): подпись определения в каждом числе; годы years."""
    info = _release_info(by, rid)
    src = f"опрос ЦБ {_month_ru(rid)} (" + (f"{_ddmm(info['published'])}, " if info["published"] else "") + \
        f"{info['n'] or '?'} эксп.)"
    items = []
    for code, ind in INDICATORS.items():
        for y in years:
            row = by.get((code, rid, str(y)))
            it = {"k": f"{code}_{y}", "label": ind["pack"](y)}
            if row is None:
                it["survey"] = None
                it["why"] = "нет данных в выпуске"
                items.append(it)
                continue
            s = row.get("stat") or {}
            it["survey"] = _r(s.get("median"))
            if s.get("p10") is not None and s.get("p90") is not None:
                it["p10_p90"] = [_r(s["p10"]), _r(s["p90"])]
            pr = by.get((code, prev, str(y))) if prev else None
            if pr is not None and (pr.get("stat") or {}).get("median") is not None:
                it["prev"] = _r(pr["stat"]["median"])
            items.append(it)
    if ofz and 1 in ofz["points"]:
        src += f"; КБД Мосбиржи {_ddmm(ofz['as_of'])}"
        items.append({"k": "ofz_1y", "label": f"доходность ОФЗ 1 год (КБД), % — {OFZ_NOTE}",
                      "v": ofz["points"][1]})
    return {"as_of": info["published"] or rid, "src": src,
            "note": "медиана мнений аналитиков, не вероятность; «в среднем за год» — не «на конец года»",
            "items": items}


FIT_SPREAD_FIRST = ("gdp_", "oil_tax_avg_", "usd_avg_")   # чей разброс уходит первым; у инфляции и ставки — последним


def pack_size(block):
    return len(json.dumps(block, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fit(block):
    """Блок не больше PACK_MAX_BYTES. Что уходит по очереди: строки «нет данных»; разброс P10–P90 у ВВП, нефти, курса;
    «к прошлому выпуску» у ВВП; строки ВВП (с последнего года); разброс у инфляции, затем у ставки. Медианы ставки,
    инфляции, курса и нефти остаются всегда."""
    def fits():
        return pack_size(block) <= PACK_MAX_BYTES

    def drop_field(pref, field):
        for i in block["items"]:
            if fits():
                return
            if i["k"].startswith(pref):
                i.pop(field, None)
    if fits():
        return block
    block["items"] = [i for i in block["items"] if i.get("survey") is not None or "v" in i]
    for pref in FIT_SPREAD_FIRST:
        drop_field(pref, "p10_p90")
    drop_field("gdp_", "prev")
    while not fits() and any(i["k"].startswith("gdp_") for i in block["items"]):
        last = [i for i in block["items"] if i["k"].startswith("gdp_")][-1]
        block["items"] = [i for i in block["items"] if i is not last]
    drop_field("cpi_dec_", "p10_p90")
    drop_field("key_rate_avg_", "p10_p90")
    return block


def _prev_of(rels, rid):
    i = rels.index(rid)
    return rels[i - 1] if i > 0 else None


def build_latest(rows, today, *, now_iso=None, ofz=None, ofz_reason=None, errors=()):
    """Строки releases.jsonl → срез latest.json (macro-expectations-latest@1)."""
    by, rels = _index(last_rows(rows))
    doc = {"schema": SCHEMA_LATEST, "generated_at": now_iso, "source": SOURCE, "url": URL, "page_url": PAGE_URL,
           "release": None, "prev_release": None, "years": [], "pack_years": pack_years(today), "items": [],
           "pack_block": None, "history": {}, "errors": list(errors)}
    if not rels:
        doc["errors"].append({"kind": "no_data", "text": "строк опроса в releases.jsonl ещё нет"})
        return doc
    rid = rels[-1]
    prev = _prev_of(rels, rid)
    doc["release"] = _release_info(by, rid)
    doc["prev_release"] = _release_info(by, prev) if prev else None
    years = [today.year, today.year + 1, today.year + 2]
    doc["years"] = years
    for code, ind in INDICATORS.items():
        dfn = _definition(by, code)
        for y in years:
            row = by.get((code, rid, str(y)))
            it = {"kind": "survey", "indicator": code, "target": str(y), "label": ind["label"], "unit": ind["unit"],
                  "definition": dfn, "release": rid}
            if row is None:
                had = any(c == code and r < rid for (c, r, t) in by)
                it.update({"status": "no_data",
                           "reason": f"нет в выпуске {_month_ru(rid)}" + (" (показатель был в прошлых выпусках)"
                                                                          if had else "")})
                doc["items"].append(it)
                continue
            s = row.get("stat") or {}
            it.update({"status": "ok", **{k: s.get(k) for k in ("median", "mean", "p10", "p90", "min", "max", "n")}})
            pr = by.get((code, prev, str(y))) if prev else None
            pm = (pr.get("stat") or {}).get("median") if pr else None
            it["prev_median"] = pm
            it["delta"] = round(s["median"] - pm, 4) if pm is not None and s.get("median") is not None else None
            doc["items"].append(it)
        doc["history"][code] = {
            str(y): [{"release": r, **{k: (by[(code, r, str(y))].get("stat") or {}).get(k)
                                       for k in ("median", "p10", "p90", "n")}}
                     for r in rels if (code, r, str(y)) in by]
            for y in years}
    if ofz:
        for t in OFZ_TERMS:
            if t in ofz["points"]:
                doc["items"].append({"kind": "market", "indicator": "ofz_yield", "target": f"{t}y",
                                     "label": f"Доходность ОФЗ на {t} " + ("год" if t == 1 else "года" if t < 5 else "лет")
                                     + " (КБД)", "unit": "%", "definition": OFZ_NOTE, "status": "ok",
                                     "value": ofz["points"][t], "as_of": ofz["as_of"],
                                     "source": "КБД Мосбиржи, архив оценки сайта"})
    else:
        doc["items"].append({"kind": "market", "indicator": "ofz_yield", "target": None, "label": "Доходность ОФЗ (КБД)",
                             "unit": "%", "definition": OFZ_NOTE, "status": "no_data",
                             "reason": ofz_reason or "нет данных"})
    doc["pack_block"] = _fit(_block(by, rels, rid, prev, pack_years(today), ofz))
    return doc


def _material(doc):
    d = {k: v for k, v in doc.items() if k != "generated_at"}
    return hashlib.sha256(json.dumps(d, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def pack_block(root, asof=None, data_dir=None):
    """Блок expectations для набора разбора акции → (block, None) или (None, причина).
    Без asof — из latest.json. С asof (дата или ГГГГ-ММ-ДД) — из releases.jsonl: последний выпуск с published < asof,
    у дозагруженных (published null) — с месяцем выпуска раньше месяца asof; ревизии, увиденные после asof, не берутся.
    data_dir — том hub-notify для доходности ОФЗ на дату (нет — блок без ОФЗ)."""
    if asof is None:
        try:
            doc = json.loads((Path(root) / LATEST).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None, "нет macro-snapshots/expectations/latest.json"
        except (OSError, ValueError) as e:
            return None, f"latest.json не читается: {e}"[:200]
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_LATEST:
            return None, "latest.json: не macro-expectations-latest@1"
        if not doc.get("pack_block"):
            return None, "в latest.json нет блока: строк опроса ещё нет"
        return doc["pack_block"], None
    d = asof if isinstance(asof, date) else date.fromisoformat(str(asof)[:10])
    iso, month = d.isoformat(), d.isoformat()[:7]
    rows = [r for r in load_rows(root) if r.get("source") == SOURCE]
    if not rows:
        return None, "нет строк опроса в releases.jsonl"

    def visible(r):
        pub = r.get("published")
        return (pub < iso) if pub else (r["release"] < month)
    by_key = {}
    for r in rows:                                    # порядок файла = порядок записи
        if not visible(r):
            continue
        k = _key(r)
        seen = str(r.get("seen_at") or "")[:10]
        if k not in by_key or (seen and seen < iso):  # ревизия, увиденная до asof, заменяет прежнюю строку
            by_key[k] = r
    by, rels = _index(by_key)
    if not rels:
        return None, f"нет выпуска опроса, опубликованного до {iso}"
    ofz, _ = ofz_points(data_dir, before=iso) if data_dir else (None, None)
    rid = rels[-1]
    return _fit(_block(by, rels, rid, _prev_of(rels, rid), pack_years(d), ofz)), None


# ─────────────────────────── загрузка ───────────────────────────
class _Gate:
    """Пауза между запросами к источнику внутри процесса (как IF.PaceGate монитора)."""

    def __init__(self, gap, clock=time.monotonic, sleep=time.sleep):
        self.gap, self.clock, self.sleep, self.last = gap, clock, sleep, None

    def wait(self):
        if self.last is not None:
            w = self.last + self.gap - self.clock()
            if w > 0:
                self.sleep(w)
        self.last = self.clock()


GATE = _Gate(GATE_SEC)


def http_get(url, headers=None, timeout=TIMEOUT):
    """GET → {"status": 200|304, "body", "last_modified", "etag"}. Refused / Unavailable — ошибки источника.
    Сертификат проверяется всегда; корень Минцифры — только узлам ru_trust.HOSTS (www.cbr.ru туда не входит: штатная
    цепочка, как у курсов ЦБ hub-api)."""
    GATE.wait()
    rq = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*",
                                              "Accept-Language": "ru-RU,ru;q=0.9", **(headers or {})})
    try:
        with ru_trust.urlopen(rq, timeout) as r:
            body = r.read(MAX_DOWNLOAD + 1)
            if len(body) > MAX_DOWNLOAD:
                raise Unavailable(f"файл больше {MAX_DOWNLOAD // 1048576} МБ")
            return {"status": r.status, "body": body, "last_modified": r.headers.get("Last-Modified"),
                    "etag": r.headers.get("ETag")}
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return {"status": 304, "body": None, "last_modified": e.headers.get("Last-Modified"),
                    "etag": e.headers.get("ETag")}
        if e.code in REFUSED_CODES:
            raise Refused(f"HTTP {e.code}") from None
        raise Unavailable(f"HTTP {e.code}") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise Unavailable(f"{type(e).__name__}: {e}"[:200]) from None


def _published_from(last_modified, today):
    try:
        d = parsedate_to_datetime(last_modified).astimezone(MSK).date()
    except (TypeError, ValueError, IndexError):
        return today.isoformat(), "seen"
    if d > today:
        return today.isoformat(), "seen"
    return d.isoformat(), "last_modified"


# ─────────────────────────── состояние (том данных) ───────────────────────────
def load_state(data_dir):
    try:
        d = json.loads((Path(data_dir) / STATE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(data_dir, st):
    p = Path(data_dir) / STATE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)


def keep_raw(data_dir, raw, release, sha):
    """Копия содержимого файла в DATA/expectations/raw/cbr_survey/<выпуск>-<sha8>.xlsx; хранится RAW_KEEP последних."""
    d = Path(data_dir) / RAW_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{release or 'unknown'}-{sha[:8]}.xlsx"
    if not p.is_file():
        p.write_bytes(raw)
    files = sorted(d.glob("*.xlsx"), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[RAW_KEEP:]:
        try:
            f.unlink()
        except OSError:
            pass
    return p.name


def _state_errors(st, today):
    out = []
    if st.get("layout"):
        out.append({"kind": "layout", "at": st["layout"].get("at"), "text": "; ".join(st["layout"].get("errors") or [])[:600]})
    if st.get("fetch_error"):
        out.append({"kind": st["fetch_error"].get("kind"), "at": st["fetch_error"].get("at"),
                    "text": st["fetch_error"].get("text")})
    recent = _recent_revisions(st, today)
    if recent:
        out.append({"kind": "revision", "at": recent[-1].get("at"),
                    "text": "источник изменил прошлый выпуск: " + ", ".join(r["key"] for r in recent[-5:])})
    return out


def _recent_revisions(st, today):
    out = []
    for r in st.get("revisions") or []:
        try:
            if (today - date.fromisoformat(str(r.get("at"))[:10])).days <= REVISION_SHOW_DAYS:
                out.append(r)
        except ValueError:
            continue
    return out


# ─────────────────────────── задача ───────────────────────────
def run(root, data_dir, now, *, fetch=None, append=None, save=None):
    """Проход задачи macro_expect → итог для журнала {status, release, new_rows, revisions, layout_errors, http, …}.
    status: ok | unchanged | refused (отказ сайта: не обходится, без повтора в тот же день) | source_error (разметка) |
    error (сеть, запись — повтор по расписанию)."""
    fetch = fetch or http_get
    append = append or jobs.append
    save = save or jobs.save
    today = now.astimezone(MSK).date()
    tiso = today.isoformat()
    seen_at = jobs.now_iso(now)
    st = load_state(data_dir)
    st.setdefault("started", tiso)
    st["checked_at"] = seen_at
    summ = {"status": "ok", "release": None, "new_rows": 0, "revisions": 0, "layout_errors": 0, "http": None}
    hdrs = {}
    if st.get("sha256"):
        if st.get("last_modified"):
            hdrs["If-Modified-Since"] = st["last_modified"]
        if st.get("etag"):
            hdrs["If-None-Match"] = st["etag"]
    try:
        resp = fetch(URL, hdrs)
    except Refused as e:
        st["fetch_error"] = {"kind": "refused", "at": tiso, "text": f"cbr.ru отказал: {e}"}
        summ.update(status="refused", error=str(e))
        resp = None
    except Unavailable as e:
        st["fetch_error"] = {"kind": "unavailable", "at": tiso, "text": f"cbr.ru недоступен: {e}"}
        save_state(data_dir, st)
        summ.update(status="error", error=str(e))
        return summ
    rows = load_rows(root)
    if resp is not None:
        st.pop("fetch_error", None)
        summ["http"] = resp["status"]
        raw = resp.get("body") if resp["status"] == 200 else None
        sha = hashlib.sha256(raw).hexdigest() if raw is not None else st.get("sha256")
        if raw is None or sha == st.get("sha256"):
            summ["status"] = "unchanged"
            summ["release"] = (st.get("last_release") or {}).get("id")
        else:
            parsed = parse_survey(raw)
            newest = max((r for p in parsed["indicators"].values() for r in p["releases"]), default=None)
            summ["release"] = newest
            summ["raw"] = keep_raw(data_dir, raw, newest, sha)
            if parsed["errors"]:
                st["layout"] = {"at": tiso, "sha8": sha[:8], "errors": parsed["errors"][:10]}
                summ.update(status="source_error", layout_errors=len(parsed["errors"]),
                            error="; ".join(parsed["errors"])[:300])
            else:
                published, basis = _published_from(resp.get("last_modified"), today)
                new, revs, removed = plan(parsed["indicators"], rows, seen_at=seen_at, sha=sha, published=published)
                gone = set(st.get("removed_keys") or [])        # пропавшее число сообщается один раз
                revs = [r for r in revs if not (r["kind"] == "removed" and r["key"] in gone)]
                st["removed_keys"] = sorted(gone | {r["key"] for r in revs if r["kind"] == "removed"})[-200:]
                if new:
                    append(RELEASES, [json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in new])
                    rows = rows + new
                if revs:
                    st["revisions"] = (st.get("revisions") or [])[-40:] + [dict(r, at=tiso) for r in revs[:20]]
                st.pop("layout", None)
                st.update(sha256=sha, last_modified=resp.get("last_modified"), etag=resp.get("etag"),
                          processed_at=seen_at)
                if newest and newest != (st.get("last_release") or {}).get("id"):
                    st["last_release"] = {"id": newest, "first_seen": tiso,
                                          "published": next((r["published"] for r in new
                                                             if r["release"] == newest and r.get("published")), None),
                                          "published_basis": basis}
                summ.update(new_rows=len(new), revisions=len(revs), removed=len(removed),
                            backfill=sum(bool(r.get("backfill")) for r in new))
    ofz, why = ofz_points(data_dir)
    doc = build_latest(rows, today, now_iso=seen_at, ofz=ofz, ofz_reason=why, errors=_state_errors(st, today))
    h = _material(doc)
    if h != st.get("latest_hash") and doc.get("release"):
        try:
            save(LATEST, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
        except Exception:
            save_state(data_dir, st)
            raise
        st["latest_hash"] = h
        summ["latest"] = "saved"
    if not summ.get("release") and doc.get("release"):
        summ["release"] = doc["release"]["id"]
    save_state(data_dir, st)
    return summ


# ─────────────────────────── проверка сайта ───────────────────────────
def _ref_date(rel):
    """Дата выхода последнего выпуска: published; нет — день, когда увидели; дозагрузка — середина месяца выпуска."""
    if not rel or not rel.get("id"):
        return None
    for k in ("published",):
        if rel.get(k):
            return date.fromisoformat(rel[k][:10])
    return date(int(rel["id"][:4]), int(rel["id"][5:7]), 15)


def check_items(root, data_dir, today):
    """Строки проверки «llm»: опрос не обновлялся дольше STALE_DAYS дней (жёлтая), разметка файла изменилась
    (красная), источник изменил прошлый выпуск за REVISION_SHOW_DAYS дней (жёлтая). Задача не запускалась — тишина."""
    import page_checks
    st = load_state(data_dir)
    if not st:
        return []
    today = date.fromisoformat(str(today)[:10])
    out = []
    rel = st.get("last_release")
    if not rel:
        by, rels = _index(last_rows([r for r in load_rows(root) if r.get("source") == SOURCE]))
        rel = _release_info(by, rels[-1]) if rels else None
    ref = _ref_date(rel)
    if ref is not None:
        n = (today - ref).days
        if n > STALE_DAYS:
            out.append(page_checks._item(
                "macro_expect_stale", "macro_expect_stale", "yellow",
                f"Опрос ЦБ не обновлялся {n} дней", f"Последний выпуск — {_month_ru(rel['id'])}"
                + (f", вышел {rel['published']}" if rel.get("published") else "")
                + f". Опрос выходит 8 раз в год, перерыв больше {STALE_DAYS} дней — сайт, адрес файла или задача.",
                f"Журнал задачи macro_expect (Claude-Memory/_jobs/); страница опроса {PAGE_URL}; JOBS_OFF.",
                CHECK_TARGET))
    else:
        try:
            started = date.fromisoformat(str(st.get("started"))[:10])
        except ValueError:
            started = None
        if started and (today - started).days > 3:
            out.append(page_checks._item(
                "macro_expect_stale", "macro_expect_stale", "yellow", "Опрос ЦБ ещё не загружен",
                f"Задача запускается с {started.isoformat()}, но строк опроса нет.",
                "Журнал задачи macro_expect (Claude-Memory/_jobs/): отказ сайта, сеть, разметка файла.", CHECK_TARGET))
    if st.get("layout"):
        out.append(page_checks._item(
            "macro_expect_layout", "macro_expect_layout", "red", "Разметка файла опроса ЦБ изменилась",
            f"С {st['layout'].get('at')}: " + "; ".join(st["layout"].get("errors") or [])[:500]
            + ". Новые строки не пишутся, старые данные не тронуты; копия файла — в томе hub-notify (expectations/raw/).",
            "Разобрать файл командой macro_expect.py --file … --dry-run и поправить опознание подписей.", CHECK_TARGET))
    recent = _recent_revisions(st, today)
    if recent:
        keys = ", ".join(f"{r['key']} ({r.get('old')} → {r.get('new')})" for r in recent[-5:])
        out.append(page_checks._item(
            "macro_expect_revision", "macro_expect_revision", "yellow",
            f"ЦБ изменил прошлый выпуск опроса: {len(recent)}",
            f"Числа прошлых выпусков в файле опроса не совпали с записанными: {keys}. Прежние строки сохранены, новые "
            "дописаны с revision.", "Сверить с копиями файла в томе hub-notify (expectations/raw/).", CHECK_TARGET))
    return out


# ─────────────────────────── командная строка ───────────────────────────
def _print_dry(raw, root, data_dir, today, last_modified=None):
    parsed = parse_survey(raw)
    print("Листы:")
    for name, title, code in parsed["sheets"]:
        print(f"  {name!r:28} {code or '—':12} {title or ''}")
    if parsed["errors"]:
        print("ОШИБКИ РАЗМЕТКИ (строки не были бы записаны):")
        for e in parsed["errors"]:
            print("  -", e)
    ind = parsed["indicators"]
    rels = sorted({r for p in ind.values() for r in p["releases"]})
    n_rows = sum(len(t) for p in ind.values() for t in p["values"].values())
    print(f"Выпусков: {len(rels)} ({rels[0] if rels else '—'} … {rels[-1] if rels else '—'}); строк значений: {n_rows}")
    for code, p in ind.items():
        have = [r for r in p["releases"] if p["values"].get(r)]
        print(f"  {code:12} лист {p['sheet']!r}: выпусков с данными {len(have)}"
              f" (с {have[0] if have else '—'}); определение: {p['definition']}")
    existing = load_rows(root) if root else []
    sha = hashlib.sha256(raw).hexdigest()
    pub, _ = _published_from(last_modified, today)
    new, revs, removed = plan(ind, existing, seen_at=jobs.now_iso(), sha=sha, published=pub)
    size = sum(len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1 for r in new)
    print(f"Против releases.jsonl ({len(existing)} строк): новых строк {len(new)} (~{size // 1024} КБ), ревизий "
          f"{sum(r['kind'] != 'removed' for r in revs)}, пропало {len(removed)}")
    for r in revs[:10]:
        print("  ревизия:", r)
    ofz, why = ofz_points(data_dir)
    doc = build_latest(existing + new, today, now_iso=jobs.now_iso(), ofz=ofz, ofz_reason=why)
    if doc.get("release"):
        print(f"Последний выпуск: {doc['release']}; прошлый: {(doc['prev_release'] or {}).get('id')}")
    for it in doc["items"]:
        if it.get("status") == "ok" and it["kind"] == "survey":
            print(f"  {it['indicator']:12} {it['target']}: медиана {it['median']} (P10–P90 {it['p10']}–{it['p90']}, "
                  f"n {it['n']}, к прошлому {it['delta']})")
        elif it["kind"] == "survey":
            print(f"  {it['indicator']:12} {it['target']}: нет данных — {it.get('reason')}")
        else:
            print(f"  {it['indicator']:12} {it.get('target')}: {it.get('value', '—')} {it.get('reason', '')}")
    pb = json.dumps(doc["pack_block"], ensure_ascii=False, separators=(",", ":")) if doc.get("pack_block") else ""
    print(f"Блок набора: {len(pb.encode('utf-8'))} байт")
    print(pb)
    return 1 if parsed["errors"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Макроэкономический опрос ЦБ: проверка разбора без записи")
    ap.add_argument("--root", help="Claude-Memory (сравнение с releases.jsonl)")
    ap.add_argument("--data", help="том данных hub-notify (доходность ОФЗ из архива оценки)")
    ap.add_argument("--file", help="локальный full.xlsx вместо загрузки")
    ap.add_argument("--dry-run", action="store_true", help="ничего не писать (обязателен)")
    a = ap.parse_args(argv)
    if not a.dry_run:
        ap.error("запись — только задачей macro_expect в hub-notify; здесь нужен --dry-run")
    today = datetime.now(MSK).date()
    lm = None
    if a.file:
        raw = Path(a.file).read_bytes()
    else:
        try:
            resp = http_get(URL)
        except SourceError as e:
            print(f"Загрузка {URL}: {type(e).__name__}: {e}")
            return 2
        raw, lm = resp["body"], resp.get("last_modified")
        print(f"GET {URL}: HTTP {resp['status']}, {len(raw)} байт, Last-Modified {lm}, ETag {resp.get('etag')}")
    return _print_dry(raw, a.root, a.data, today, lm)


if __name__ == "__main__":
    sys.exit(main())
