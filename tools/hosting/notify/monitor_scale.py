"""Порог существенности события монитора (решение владельца): мелкая сумма против размера компании — «мелкое».

Проход 2 давал события, мелкие для эмитента: например, контракт на 100 млн ₽ у крупной компании или иски на
1 млрд ₽ у крупного банка. Модель масштаб компании не видит (промт не зависит от эмитента, кеш промта не ломается): она
только возвращает сумму события с цитатой (промт tag-v3, правило 15) и долю акционера (правило 16); сравнивает код.

Правило (event_scale), одно для прохода 2, signals.json и страницы (страница читает готовые поля):
  * типы SCALE_TYPES (сделки, суды, прочее, кредит — кроме дефолта и реструктуризации, размещение, оферта и выкуп); у
    report, dividend, rating, sanctions, management, listing поля scale нет — кроме входа и выхода акционера из капитала
    (у события есть stake — доля акционера): доля < SCALE_STAKE_PCT % — small, от порога — ok, не названа — unknown;
  * сумма в рублях (amount_rub: модель, иностранная валюта — пересчёт кодом по курсу ЦБ дневного ряда цен) против
    выручки эмитента за последние 12 месяцев (нет LTM — последний полный год): доля < SCALE_REVENUE_SHARE — small;
    выручки нет, есть капитализация — порог SCALE_CAP_SHARE капитализации; суммы нет или размера эмитента нет —
    unknown; иначе ok. У банков вместо выручки — чистый операционный доход (так его показывает источник);
  * старые события (размечены промтом без суммы, поля amount_rub нет): сумма — регуляркой по note и заголовку
    (amount_from_text: одна сумма с рублём и «тыс./млн/млрд/трлн»; цена за акцию — не сумма); не извлеклась — поля scale
    нет, событие читается как раньше (показывается).
  В запись события: scale (small | ok | unknown), scale_basis {amount_rub, revenue_rub | cap_rub, share, threshold,
  source (model | regex), amount_source? (text — сумма из текста записи), issuer_source, period, as_of | why},
  scale_hint — готовая русская подсказка для страницы.
  Уточнение по тексту (проход 2, monitor_events.retry_due): retry_why — unknown из-за no_amount / no_stake (текст записи
  может назвать сумму или долю); issuer_known — масштаб эмитента есть (без него no_amount текстом не лечится).

Масштаб эмитента (ScaleLoader): страница годовых показателей smart-lab `/q/<тикер>/f/y/` (МСФО; выручка или чистый
операционный доход и капитализация по годам и за LTM — одна страница на эмитента). Тикер — код ленты эмитента или ключ
его акции; привилегированная без страницы — тикер без последней «P» (AAAAP → AAAA). Эмитент только с облигациями (код
ленты — ISIN) — no_shares без запроса. Кэш — DATA/monitor-issuer-scale.json (том hub-notify): удачная и «страницы нет» —
TTL_DAYS дней, сбой — RETRY_DAYS; до PAGES_MAX страниц за проход, общий затвор пауз с лентами (monitor_job.FEED_GATE).
Загрузка — только по эмитентам с событиями применимых типов (ленивая). Источник — разбор чужой вёрстки: сменится
таблица — status no_data, события получают «масштаб неизвестен» (не «мелкое»), проход не падает.

Деньги и доли — Decimal, в файлах строками; float запрещён тестом. Только stdlib.
"""
from __future__ import annotations

import html as _html
import json
import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import monitor_job as MJ

IF = MJ.IF

# ─────────────────────────── пороги и типы — единственное место ───────────────────────────
SCALE_TYPES = frozenset({"deal", "legal", "other", "credit", "issuance", "offer_buyback"})
SCALE_REVENUE_SHARE = Decimal("0.01")      # сумма меньше 1 % выручки — мелкое
SCALE_CAP_SHARE = Decimal("0.005")         # выручки нет — 0,5 % капитализации
SCALE_STAKE_PCT = Decimal("5")             # вход/выход акционера: доля меньше 5 % — мелкое
CREDIT_ALWAYS_RE = re.compile(r"дефолт|реструктуриз", re.I)   # у credit значимы всегда — масштаб не ставится
AMOUNT_TOL = Decimal("0.005")              # сумма ответа против числа цитаты — относительный допуск
REVENUE_MAX_AGE_YEARS = 2                  # выручка за год старше стольких лет назад — как нет
SCALES = ("small", "ok", "unknown")

SCHEMA = "monitor-issuer-scale@1"
CACHE = "monitor-issuer-scale.json"
TTL_DAYS = 30
RETRY_DAYS = 7
PAGES_MAX = 8
URL = IF.BASE + "/q/{ticker}/f/y/"
SOURCE = "smart-lab"
FIELDS_REVENUE = (("revenue", "выручки"), ("net_operating_income", "чистого операционного дохода"))

WHY_RU = {
    "no_amount": "суммы в новости нет",
    "amount_mismatch": "сумма не сошлась с цитатой",
    "fx_missing": "нет курса валюты",
    "no_issuer": "нет данных о размере компании",
    "no_stake": "доля не названа",
}


def rub_str(v):
    """Рубли Decimal → строка целым числом («100000000»)."""
    return format(v.quantize(Decimal(1)), "f")


def _dec(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).replace(" ", "").replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


# ─────────────────────────── суммы в тексте ───────────────────────────
_MULT = (("трлн", 12), ("триллион", 12), ("млрд", 9), ("миллиард", 9), ("млн", 6), ("миллион", 6), ("тыс", 3),
         ("тысяч", 3))
_NUM = r"(?<![\d.,])(\d{1,3}(?:[   ]\d{3})+|\d+)(?:[.,](\d+))?(?![\d])"
_AMOUNT_RE = re.compile(_NUM + r"(?:\s*(трлн|триллион\w*|млрд|миллиард\w*|млн|миллион\w*|тыс(?:яч\w*)?)\.?)?", re.I)
_PER_UNIT = re.compile(r"^\s*(?:₽|руб\w*\.?|рублей)?\s*(?:за|/|на)\s*(?:1\s*)?(?:шт|акци|бумаг|облигац|ед)", re.I)
_PRICE_BEFORE = re.compile(r"по\s+цене\s*(?:₽\s*)?$|цен\w*\s+(?:выкупа|оферты|размещения)\s*(?:₽\s*)?$", re.I)
_RUB_AFTER = re.compile(r"^\s*(?:₽|руб(?:\.|л[а-я]*)?(?![а-яё]))", re.I)
_RUB_BEFORE = re.compile(r"₽\s*$")
# показатель отчётности или рынка перед числом («выручка ₽40 млрд», «чистая прибыль … до 3 млрд руб») — не сумма события
_METRIC_BEFORE = re.compile(r"(?:выручк|прибыл|убыт|ebitda|доход|оборот|объ[её]м|продаж|капитализац|рентабельн)[^.;:]{0,80}$",
                            re.I)


def _scale_of(word):
    w = (word or "").lower()
    for k, p in _MULT:
        if w.startswith(k):
            return p
    return 0


def amounts_in(text):
    """Все числа текста с множителями «тыс./млн/млрд/трлн» → [(Decimal значение, начало, конец)]."""
    out = []
    for m in _AMOUNT_RE.finditer(str(text or "")):
        whole = re.sub(r"[   ]", "", m.group(1))
        v = _dec(whole + ("." + m.group(2) if m.group(2) else ""))
        if v is None:
            continue
        out.append((v * (Decimal(10) ** _scale_of(m.group(3))), m.start(), m.end(), bool(m.group(3))))
    return out


def number_matches(value, quote):
    """Число ответа (полное) согласуется с цитатой: в цитате есть это число с учётом множителя (допуск AMOUNT_TOL)."""
    v = _dec(value)
    if v is None or v <= 0:
        return False
    return any(abs(x - v) <= v * AMOUNT_TOL for x, *_ in amounts_in(quote))


def amount_from_text(*texts):
    """Сумма в рублях из заголовка и note старого события (дозаполнение без модели) → Decimal или None.
    Берётся число с рублём рядом («₽900 млн», «100 млн руб», «1,5 млрд рублей») и с множителем «тыс./млн/млрд/трлн»
    (или от миллиона рублей цифрами); цена за единицу («₽3500 за шт», «по цене 1000 руб») и показатель отчётности или
    рынка («выручка ₽40 млрд», «прибыль … до 3 млрд руб») — не сумма. Сумм несколько разных — неоднозначно, None."""
    found = []
    for t in texts:
        t = str(t or "")
        for v, a, b, has_mult in amounts_in(t):
            before, after = t[max(0, a - 3):a], t[b:b + 12]
            if not (_RUB_BEFORE.search(before) or _RUB_AFTER.match(after)):
                continue
            tail = t[b:b + 30]
            if _RUB_AFTER.match(after):
                tail = t[b + _RUB_AFTER.match(after).end():b + 40]
            if _PER_UNIT.match(t[b:b + 30]) or _PER_UNIT.match(tail) or _PRICE_BEFORE.search(t[max(0, a - 25):a]):
                continue
            if _METRIC_BEFORE.search(t[max(0, a - 90):a]):
                continue
            if not has_mult and v < Decimal("1000000"):
                continue
            if not any(abs(x - v) <= x * AMOUNT_TOL for x in found):
                found.append(v)
    return found[0] if len(found) == 1 else None


# ─────────────────────────── валюта ───────────────────────────
CURRENCY_ALIASES = {"RUB": "RUB", "RUR": "RUB", "₽": "RUB", "РУБ": "RUB", "USD": "USD", "$": "USD", "ДОЛЛ": "USD",
                    "EUR": "EUR", "€": "EUR", "ЕВРО": "EUR", "CNY": "CNY", "¥": "CNY", "ЮАН": "CNY", "GBP": "GBP",
                    "£": "GBP", "ФУНТ": "GBP"}


def currency_code(c):
    s = str(c or "").strip().upper()
    if not s:
        return None
    if s in CURRENCY_ALIASES:
        return CURRENCY_ALIASES[s]
    for k, v in CURRENCY_ALIASES.items():
        if len(k) > 1 and s.startswith(k):
            return v
    return s if re.fullmatch(r"[A-Z]{3}", s) else None


def fx_of(rows):
    """Курсы ЦБ последней строки дневного ряда цен с курсами → ({валюта: Decimal}, дата) или ({}, None)."""
    for r in reversed(rows or []):
        fx = r.get("fx") if isinstance(r, dict) else None
        if isinstance(fx, dict):
            out = {k: d for k, v in fx.items() if re.fullmatch(r"[A-Z]{3}", str(k)) and (d := _dec(v)) is not None and d > 0}
            if out:
                return out, str(fx.get("date") or r.get("date") or "")[:10] or None
    return {}, None


def to_rub(amount, currency, fx):
    """Сумма в валюте → (рубли Decimal | None, курс | None). RUB — как есть."""
    a, c = _dec(amount), currency_code(currency)
    if a is None or c is None:
        return None, None
    if c == "RUB":
        return a, None
    rate = (fx or {}).get(c)
    return (a * rate, rate) if rate else (None, None)


# ─────────────────────────── страница показателей smart-lab ───────────────────────────
_TABLE = re.compile(r'<table[^>]*class="[^"]*financials[^"]*"[^>]*>(.*?)</table>', re.S | re.I)
_TR = re.compile(r"<tr([^>]*)>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<td([^>]*)>(.*?)</td>", re.S | re.I)
_TH = re.compile(r"<th[^>]*>(.*?)</th>", re.S | re.I)
_FIELD = re.compile(r'field="([a-z_]+)"')
_LABEL = re.compile(r"^(\d{4}|LTM)\b")


def _txt(s):
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_fundamentals(page):
    """HTML страницы годовых показателей → {title, labels [«2021» … «LTM»], rows {field: [строка | None]}, units {field:
    подпись единиц}} или None (таблицы нет, шапка годов не нашлась, строки не той длины)."""
    m = _TABLE.search(page or "")
    if not m:
        return None
    body = m.group(1)
    labels, rows, units, title = None, {}, {}, None
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S | re.I)
    title = _txt(h1.group(1)) if h1 else None
    for attrs, inner in _TR.findall(body):
        f = _FIELD.search(attrs)
        if not f:
            if labels is None:
                cand = [_LABEL.match(_txt(c)).group(1) for _, c in _TD.findall(inner) if _LABEL.match(_txt(c))]
                if len(cand) >= 2:
                    labels = cand
            continue
        if labels is None:
            continue
        vals = [_txt(c) for a, c in _TD.findall(inner) if "chartrow" not in a and "ltm_spc" not in a]
        if len(vals) != len(labels):
            continue
        rows[f.group(1)] = [v or None for v in vals]
        ths = _TH.findall(inner)
        units[f.group(1)] = _txt(ths[0]) if ths else ""
    if not labels or not rows:
        return None
    return {"title": title, "labels": labels, "rows": rows, "units": units}


def _bln_rub(unit):
    u = (unit or "").lower()
    return "млрд" in u and "руб" in u


def pick_scale(parsed, today=None):
    """Разбор страницы → {revenue_rub, revenue_field, revenue_ru, revenue_period, revenue_as_of, cap_rub, cap_period}
    (строки; нет — None). Справа налево: LTM, затем последний год с числом > 0; выручка за год старше
    REVENUE_MAX_AGE_YEARS лет — как нет. Валюта отчёта не RUB или единицы не «млрд руб» — как нет."""
    out = {"revenue_rub": None, "revenue_field": None, "revenue_ru": None, "revenue_period": None, "revenue_as_of": None,
           "cap_rub": None, "cap_period": None}
    if not parsed:
        return out
    labels, rows, units = parsed["labels"], parsed["rows"], parsed["units"]
    cur = rows.get("currency") or []
    dates = rows.get("date") or []
    year0 = (today or date.today()).year

    def last_pos(field):
        vals = rows.get(field)
        if not vals or not _bln_rub(units.get(field)):
            return None
        for i in range(len(labels) - 1, -1, -1):
            v = _dec(vals[i])
            if v is None or v <= 0:
                continue
            if cur and i < len(cur) and cur[i] and cur[i] != "RUB":
                continue
            return i, v * Decimal(10) ** 9
        return None

    for field, ru in FIELDS_REVENUE:
        hit = last_pos(field)
        if hit is None:
            continue
        i, v = hit
        if labels[i] != "LTM" and int(labels[i]) < year0 - REVENUE_MAX_AGE_YEARS:
            continue
        d = dates[i] if i < len(dates) else None
        out.update(revenue_rub=rub_str(v), revenue_field=field, revenue_ru=ru, revenue_period=labels[i],
                   revenue_as_of=_iso_ddmmyyyy(d))
        break
    cap = last_pos("market_cap")
    if cap is not None:
        out.update(cap_rub=rub_str(cap[1]), cap_period=labels[cap[0]])
    return out


def _iso_ddmmyyyy(s):
    m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", str(s or ""))
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


# ─────────────────────────── кэш и загрузка ───────────────────────────
def tickers_for(fid, keys=()):
    """Кандидаты тикера страницы показателей: код ленты (если это тикер, не ISIN), ключи акций группы; у каждой
    привилегированной (оканчивается на P, длина ≥ 5) — ещё тикер без P. Эмитент только с облигациями — []."""
    out = []
    for k in [fid, *keys]:
        k = str(k or "")
        if not k or IF.ISIN_RE.match(k) or not IF.TICKER_RE.match(k):
            continue
        for t in (k, k[:-1] if k.endswith("P") and len(k) >= 5 else None):
            if t and t not in out:
                out.append(t)
    return out


def read_cache(data_dir):
    d = MJ._read_json(Path(data_dir) / CACHE, None)
    return d.get("by") if isinstance(d, dict) and d.get("schema") == SCHEMA and isinstance(d.get("by"), dict) else {}


def write_cache(data_dir, by):
    MJ._write_json(Path(data_dir) / CACHE, {"schema": SCHEMA, "by": by})


def _fresh(ent, today):
    try:
        d = date.fromisoformat(str(ent.get("checked") or "")[:10])
    except ValueError:
        return False
    ttl = TTL_DAYS if ent.get("status") in ("ok", "not_found", "no_data", "no_shares") else RETRY_DAYS
    return (today - d).days < ttl


class ScaleLoader:
    """Масштаб эмитентов за один проход: кэш по коду ленты, не больше max_pages загрузок, общий затвор пауз gate
    (monitor_job.FEED_GATE). getter — подмена загрузки в тестах. get(fid, keys) → запись кэша {status ok | no_shares |
    not_found | no_data | error, ticker, revenue_rub, …, checked} или None (не загружалось: предел страниц)."""

    def __init__(self, data_dir, *, getter=None, gate=None, max_pages=PAGES_MAX, pause=None, sleep=time.sleep, now=None):
        self.data_dir = Path(data_dir)
        self.by = read_cache(data_dir)
        self.fetcher = IF.Fetcher(getter=getter, max_pages=max_pages, gate=MJ.FEED_GATE if gate is None else gate,
                                  pause=MJ.FEED_PAUSE_SEC if pause is None else pause, sleep=sleep)
        self.now = now
        self.today = now.astimezone(MJ.MSK).date() if now else date.today()
        self.changed, self.stats = False, {"cache": 0, "fetched": 0, "failed": 0, "limit": 0}

    def cached(self, fid):
        ent = self.by.get(str(fid))
        return ent if isinstance(ent, dict) else None

    def get(self, fid, keys=()):
        fid = str(fid)
        ent = self.cached(fid)
        if ent and _fresh(ent, self.today):
            self.stats["cache"] += 1
            return ent
        cands = tickers_for(fid, keys)
        if not cands:
            new = {"status": "no_shares", "ticker": None, "checked": self.today.isoformat()}
            self._put(fid, new)
            return new
        new, last_err = None, None
        for t in cands:
            url = URL.format(ticker=t)
            try:
                page = self.fetcher.get(url)
            except IF.LimitReached:
                self.stats["limit"] += 1
                return ent                         # прежняя запись (пусть устаревшая) или None — повтор следующим проходом
            except Exception as exc:  # noqa: BLE001 — сбой одной страницы не роняет проход
                msg = f"{type(exc).__name__}: {exc}"[:200]
                if "404" in msg:
                    last_err = ("not_found", msg)
                    continue
                last_err = ("error", msg)
                break
            parsed = parse_fundamentals(page)
            pick = pick_scale(parsed, self.today)
            st = "ok" if (pick["revenue_rub"] or pick["cap_rub"]) else "no_data"
            new = {"status": st, "ticker": t, "url": url, "source": SOURCE, "checked": self.today.isoformat(),
                   "title": (parsed or {}).get("title"), **pick}
            self.stats["fetched"] += 1
            break
        if new is None:
            self.stats["failed"] += 1
            st, msg = last_err or ("error", "нет ответа")
            new = {"status": st, "ticker": cands[0], "checked": self.today.isoformat(), "error": msg}
            if st == "error" and ent and ent.get("status") == "ok":
                new = {**ent, "retry_error": msg, "retry_at": self.today.isoformat()}   # прежние числа лучше, чем ничего
                new["checked"] = ent.get("checked")
                self.by[fid] = new
                self.changed = True
                return new
        self._put(fid, new)
        return new

    def _put(self, fid, ent):
        self.by[fid] = ent
        self.changed = True

    def save(self):
        if self.changed:
            write_cache(self.data_dir, self.by)
            self.changed = False


# ─────────────────────────── правило ───────────────────────────
def _pct_ru(share):
    """Доля (0.0009) → «0,09» процента с разумным числом знаков."""
    p = share * 100
    q = Decimal("1") if p >= 10 else Decimal("0.1") if p >= 1 else Decimal("0.01") if p >= Decimal("0.1") else Decimal("0.001")
    s = format(p.quantize(q), "f")
    return s.replace(".", ",")


def _num_ru(v, places=2):
    s = format(v.quantize(Decimal(1) / (Decimal(10) ** places)), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def money_ru(v, currency="RUB"):
    """Decimal рублей → «100 млн ₽», «1,5 млрд ₽», «900 млн ₽»."""
    sign = {"RUB": "₽", "USD": "$", "EUR": "€", "GBP": "£", "CNY": "¥"}.get(currency, currency)
    a = abs(v)
    for p, w in ((12, "трлн"), (9, "млрд"), (6, "млн"), (3, "тыс.")):
        if a >= Decimal(10) ** p:
            return f"{_num_ru(v / Decimal(10) ** p)} {w} {sign}"
    return f"{_num_ru(v)} {sign}"


def _thr_ru(t):
    return _pct_ru(t).rstrip("0").rstrip(",") if "," in _pct_ru(t) else _pct_ru(t)


def is_stake_event(e):
    return isinstance(e.get("stake"), dict)


def applies(e):
    """Применяется ли порог к событию: вход/выход акционера (stake) — всегда; иначе типы SCALE_TYPES, кроме дефолта и
    реструктуризации (credit с этими словами — значимы всегда)."""
    if is_stake_event(e):
        return True
    if e.get("type") not in SCALE_TYPES:
        return False
    if e.get("type") == "credit":
        t = " ".join(str(e.get(k) or "") for k in ("title", "quote", "note"))
        if CREDIT_ALWAYS_RE.search(t):
            return False
    return True


def _unknown(why, basis=None, extra=None):
    hint = "масштаб неизвестен: " + (extra or WHY_RU.get(why, why))
    return {"scale": "unknown", "scale_basis": {**(basis or {}), "why": why}, "scale_hint": hint}


def event_scale(e, iss):
    """Событие + масштаб эмитента (запись кэша ScaleLoader или None) → {scale, scale_basis, scale_hint} или None
    (порог не применяется к типу; старое событие без суммы в тексте — поле не ставится)."""
    if not applies(e):
        return None
    if is_stake_event(e):
        st = e["stake"]
        pct = _dec(st.get("pct"))
        basis = {"stake_pct": str(pct) if pct is not None else None, "threshold": str(SCALE_STAKE_PCT),
                 "source": st.get("source") or "model"}
        if pct is None:
            why = st.get("why") or "no_stake"
            return _unknown(why, basis, "доля не сошлась с цитатой" if why == "amount_mismatch" else WHY_RU["no_stake"])
        small = pct < SCALE_STAKE_PCT
        return {"scale": "small" if small else "ok", "scale_basis": basis,
                "scale_hint": f"{'мелкое: ' if small else ''}доля {_num_ru(pct)} % (порог {_num_ru(SCALE_STAKE_PCT)} %)"}
    if "amount_rub" in e:                                   # размечено промтом с суммой (tag-v3 и новее)
        amt, source = _dec(e.get("amount_rub")), "model"
        if amt is None:
            why = e.get("amount_why") or "no_amount"
            extra = None
            if why == "fx_missing" and (e.get("amount") or {}).get("currency"):
                extra = f"нет курса {e['amount']['currency']} для пересчёта суммы"
            return _unknown(why, {"source": source}, extra)
    else:                                                   # старое событие: только однозначная сумма из текста
        amt, source = amount_from_text(e.get("title"), e.get("note")), "regex"
        if amt is None:
            return None
    basis = {"amount_rub": rub_str(amt), "source": source}
    if e.get("amount_source") == "text":                    # сумма — из текста записи (уточнение масштаба по тексту)
        basis["amount_source"] = "text"
    if isinstance(e.get("amount"), dict) and e["amount"].get("currency") not in (None, "RUB"):
        basis["amount"] = e["amount"]
    iss = iss if isinstance(iss, dict) and iss.get("status") == "ok" else None
    rev, cap = (_dec(iss.get("revenue_rub")), _dec(iss.get("cap_rub"))) if iss else (None, None)
    if rev and rev > 0:
        base, thr, what, kind = rev, SCALE_REVENUE_SHARE, iss.get("revenue_ru") or "выручки", "revenue_rub"
        basis.update(period=iss.get("revenue_period"), as_of=iss.get("revenue_as_of") or iss.get("checked"),
                     field=iss.get("revenue_field"))
    elif cap and cap > 0:
        base, thr, what, kind = cap, SCALE_CAP_SHARE, "капитализации", "cap_rub"
        basis.update(period=iss.get("cap_period"), as_of=iss.get("checked"))
    else:
        return _unknown("no_issuer", basis, f"{WHY_RU['no_issuer']} (сумма {money_ru(amt)})")
    share = amt / base
    basis.update({kind: rub_str(base), "share": str(share.quantize(Decimal("0.000001"))), "threshold": str(thr),
                  "issuer_source": iss.get("source") or SOURCE, "ticker": iss.get("ticker")})
    small = share < thr
    hint = (f"{'мелкое: ' if small else ''}сумма {money_ru(amt)} — {_pct_ru(share)} % {what} "
            f"(порог {_thr_ru(thr)} %)")
    return {"scale": "small" if small else "ok", "scale_basis": basis, "scale_hint": hint}


def apply(e, iss):
    """Поставить (или снять) scale у события на месте. → True, если поле изменилось."""
    before = (e.get("scale"), json.dumps(e.get("scale_basis"), sort_keys=True), e.get("scale_hint"))
    r = event_scale(e, iss)
    if r is None:
        for k in ("scale", "scale_basis", "scale_hint"):
            e.pop(k, None)
    else:
        e.update(r)
    return before != (e.get("scale"), json.dumps(e.get("scale_basis"), sort_keys=True), e.get("scale_hint"))


def needs_issuer(e):
    """Событию нужен масштаб эмитента (есть или может быть сумма)."""
    if not applies(e) or is_stake_event(e):
        return False
    if "amount_rub" in e:
        return _dec(e.get("amount_rub")) is not None
    return amount_from_text(e.get("title"), e.get("note")) is not None


def is_small(e):
    return isinstance(e, dict) and e.get("scale") == "small"


RETRY_WHY = ("no_amount", "no_stake")      # масштаб неизвестен, но текст записи может назвать сумму или долю


def retry_why(e):
    """Почему масштаб события неизвестен, если это лечится текстом записи (уточнение масштаба по тексту, проход 2):
    «no_amount» — суммы нет у события порогового типа, «no_stake» — доля акционера не названа; иначе None (порог к типу
    не применяется, сумма есть, сумма не сошлась с цитатой, нет курса валюты). Масштаб эмитента здесь не смотрится."""
    r = event_scale(e, None) if isinstance(e, dict) else None
    why = (r or {}).get("scale_basis", {}).get("why") if r and r.get("scale") == "unknown" else None
    return why if why in RETRY_WHY else None


def issuer_known(iss):
    """У эмитента есть масштаб для сравнения суммы: запись ScaleLoader со status ok и выручкой или капитализацией > 0."""
    if not isinstance(iss, dict) or iss.get("status") != "ok":
        return False
    return any((d := _dec(iss.get(k))) is not None and d > 0 for k in ("revenue_rub", "cap_rub"))
