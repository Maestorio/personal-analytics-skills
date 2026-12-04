"""Ликвидность позиции — «дни выхода» (решение владельца): мерим не сделку, а выход из всей позиции.

  дни выхода = стоимость позиции / (10 % × оборот «плохого дня»)
  «плохой день» — нижний квинтиль (20-й перцентиль, линейная интерполяция) дневного оборота в рублях за последние
  60 торговых дней; день без торгов — оборот ноль (календарь — история IMOEX, нет её — даты, где торговалась хоть одна бумага).
  до 1 дня — level none; от 1 до 5 включительно — warn (предупреждение); больше 5 — ban и вердикт `block_buy: true`:
  движки «Сейчас» (rebalance-engine.js opts.liquidity, gate_aware_sizing.py --liquidity) читают только этот флаг —
  докупка закрыта причиной liquidity_exit:<дни>, срез и продажу флаг не трогает; порог здесь, в одном месте.
  Справочно: давление на цену при продаже всей позиции за день по правилу квадратного корня —
  σ дневных доходностей × √(позиция / средний дневной оборот); это порядок величины, не прогноз.

Число сделок дня (NUMTRADES, тем же запросом) копится рядом и идёт в строку ряда остатков и журнал сигналов монитора.

Источник — ISS history (поле VALUE — оборот в рублях и у акций TQBR, и у облигаций TQOB/TQCB: проверено живым запросом;
у облигаций оборот в рублях, а не в номинале). Свой запрос истории за ~100 календарных дней на бумагу (одна страница
по 100 строк) с кэшем в DATA/liquidity.json: дальше — только дозагрузка новых дней, а за день повторных запросов нет.
Архив valuation_archive (share_day / bond_day) копится с ноября и 60 дней даст не скоро — он не используется.

Пределы: MAX_REQ запросов за проход, пауза PAUSE_SEC, бюджет времени BUDGET_SEC; не успели — бумага без числа до
следующего прохода (reason "pending"). Модель не нужна: считает код. Результат — signals.json `portfolio.liquidity`.
Нет оборота вовсе (бумаги без биржевого оборота — их в наборе проверки нет) — у бумаги записи нет, страница
пишет «оборот неизвестен». Фонд денежного рынка (сектор money_market в снапшоте — тот же признак, что «вне отбора» у
facts_pack.MONEY_MARKET) — парковка денег, а не позиция: записи в блоке нет, значит нет ни строки «выход из позиции», ни
block_buy; оборот фонда по-прежнему копится в кэше (его читает журнал сигналов monitor_factors.attach_turnover).
"""
import json
import math
import time
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ISS = "https://iss.moex.com/iss"
HIST_URL = (ISS + "/history/engines/stock/markets/{market}/securities/{secid}.json?from={frm}&till={till}&start={start}"
            "&iss.meta=off&iss.only=history&history.columns=BOARDID,TRADEDATE,CLOSE,VALUE,NUMTRADES")
CAL_URL = (ISS + "/history/engines/stock/markets/index/boards/SNDX/securities/IMOEX.json?from={frm}&till={till}&start={start}"
           "&iss.meta=off&iss.only=history&history.columns=TRADEDATE")
CACHE = "liquidity.json"
WINDOW = 60              # торговых дней
BAD_PCT = 20             # перцентиль «плохого дня»
SHARE = 0.10             # доля оборота плохого дня, которую готовы занять собой
WARN_DAYS = 1.0
BAN_DAYS = 5.0
MIN_DAYS = 20            # меньше торговых дней истории — числа нет (reason short_history)
MIN_RETURNS = 10         # меньше доходностей — давление на цену не считаем
LOAD_DAYS = 100          # календарных дней первой загрузки (≈ 68 торговых дней)
PAGE = 100
MAX_PAGES = 3
MAX_REQ = 150
PAUSE_SEC = 0.5
BUDGET_SEC = 240
CLASSES = ("stock", "bond", "fund")
MONEY_MARKET = "money_market"   # сектор фонда денежного рынка в снапшоте (как facts_pack.MONEY_MARKET): вне блока


class LimitReached(Exception):
    pass


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _day(s):
    try:
        return date.fromisoformat(str(s)[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def _block(text):
    doc = json.loads(text)
    b = doc.get("history") if isinstance(doc, dict) else None
    if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
        raise ValueError("ответ ISS без блока history (columns/data)")
    return [dict(zip(b["columns"], r)) for r in b["data"] if isinstance(r, list)]


def parse_turnover(text):
    """ISS history → ({дата: [оборот ₽, закрытие|None(, число сделок)]}, строк в ответе). Несколько досок за день: оборот
    и число сделок — суммы, закрытие — с доски с наибольшим оборотом. Третий элемент — только если ISS отдал NUMTRADES
    (старые записи кэша и ответы без столбца — два элемента). ValueError — не та форма ответа."""
    rows = _block(text)
    best, out = {}, {}
    for r in rows:
        d, v = _day(r.get("TRADEDATE")), _f(r.get("VALUE"))
        if d is None or v is None or v < 0:
            continue
        c = _f(r.get("CLOSE"))
        c = c if c and c > 0 else None
        tot = out.setdefault(d, [0.0, None])
        tot[0] += v
        nt = r.get("NUMTRADES")
        if isinstance(nt, (int, float)) and not isinstance(nt, bool) and nt >= 0:
            if len(tot) < 3:
                tot.append(0)
            tot[2] += int(nt)
        if c is not None and v >= best.get(d, -1):
            best[d], tot[1] = v, c
    return out, len(rows)


def parse_calendar(text):
    return sorted({d for d in (_day(r.get("TRADEDATE")) for r in _block(text)) if d})


def percentile(vals, q):
    """Перцентиль q (0–100) с линейной интерполяцией."""
    s = sorted(vals)
    if not s:
        return None
    k = (len(s) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def _dec(x, nd):
    return str(Decimal(repr(x)).quantize(Decimal(1).scaleb(-nd)))


def day_turnover(pts, day):
    """Ряд бумаги кэша {дата: [оборот, закрытие(, сделок)]} → (оборот ₽ целым | None, число сделок | None) за день.
    Дня в ряду нет — (None, None): торговли не было или ряд ещё не догружен; старая запись без сделок — (оборот, None)."""
    e = (pts or {}).get(day)
    if not isinstance(e, (list, tuple)) or not e:
        return None, None
    v = _f(e[0])
    n = e[2] if len(e) > 2 and isinstance(e[2], int) and not isinstance(e[2], bool) else None
    return (None if v is None else int(round(v))), n


def compute(pts, calendar, pos_rub):
    """Ряд бумаги {дата: [оборот, закрытие]}, торговые даты рынка, стоимость позиции ₽ → запись для signals.json.
    reason: no_data (в ряду нет ни одного дня) | short_history (торговых дней с листинга меньше MIN_DAYS) | None."""
    days = (calendar or [])[-WINDOW:]
    first = min(pts) if pts else None
    if first is None:
        return {"level": "unknown", "reason": "no_data"}
    days = [d for d in days if d >= first]          # до первого дня ряда бумаги ещё не было — это не «нулевой оборот»
    if len(days) < MIN_DAYS:
        return {"level": "unknown", "reason": "short_history", "n": len(days)}
    vals = [(pts.get(d) or [0.0, None])[0] for d in days]
    bad, avg = percentile(vals, BAD_PCT), sum(vals) / len(vals)
    out = {"n": len(days), "trade_days": sum(1 for v in vals if v > 0), "as_of": days[-1], "reason": None,
           "pos_rub": _dec(pos_rub, 0), "bad_rub": _dec(bad, 0), "avg_rub": _dec(avg, 0)}
    if bad <= 0:
        out.update(level="ban", days=None, zero_bad_day=True)
    else:
        dd = pos_rub / (SHARE * bad)
        out.update(days=_dec(dd, 2), level="none" if dd < WARN_DAYS else "warn" if dd <= BAN_DAYS else "ban")
    if out["level"] == "ban":
        out["block_buy"] = True          # вердикт для движков «Сейчас»: докупка закрыта (порог BAN_DAYS — только здесь)
    # давление на цену: σ доходностей между соседними торговыми днями окна × √(позиция / средний оборот)
    rets = []
    for a, b in zip(days, days[1:]):
        ca, cb = (pts.get(a) or [0, None])[1], (pts.get(b) or [0, None])[1]
        if ca and cb:
            rets.append(cb / ca - 1)
    if len(rets) >= MIN_RETURNS and avg > 0:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
        out["impact_pct"] = _dec(sd * math.sqrt(pos_rub / avg) * 100, 1)
    return out


def _load(path):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def position_rub(raw_hs, key):
    """Стоимость позиции — сумма value_rub по всем счетам бумаги."""
    t = 0.0
    for h in raw_hs or []:
        if isinstance(h, dict) and str(h.get("ticker") or "").strip() == key:
            t += _f(h.get("value_rub")) or 0.0
    return t


def is_money_market(raw_hs, key):
    """Фонд денежного рынка: у строки снапшота бумаги сектор money_market."""
    return any(isinstance(h, dict) and str(h.get("ticker") or "").strip() == key and h.get("sector") == MONEY_MARKET
               for h in raw_hs or [])


def step(data_dir, now_date, hs, raw_hs, secid_of, fetch, sleep=time.sleep, clock=time.monotonic,
         max_req=MAX_REQ, pause=PAUSE_SEC, budget_sec=BUDGET_SEC):
    """Суточный шаг монитора. hs — держимые ({key, class, isin}), secid_of(h) → SECID; fetch(url) → текст ответа ISS.
    → {"items": {ключ: запись}, "errors": [текст], "requests": n, "window": …}."""
    today = now_date.isoformat()
    path = Path(data_dir) / CACHE
    st = _load(path)
    secs = st.get("secs") if isinstance(st.get("secs"), dict) else {}
    cal = st.get("cal") if isinstance(st.get("cal"), dict) else {}
    end, n, errors = clock() + budget_sec, [0], []

    def get(url):
        if n[0] >= max_req or clock() > end:
            raise LimitReached()
        if n[0]:
            sleep(pause)
        n[0] += 1
        return fetch(url)

    def pages(url_for, parse, frm):
        got, start = None, 0
        for _ in range(MAX_PAGES):
            part, raw_n = parse(get(url_for(frm, today, start)))
            got = part if got is None else (got | part if isinstance(part, dict) else got + part)
            if raw_n < PAGE:
                break
            start += PAGE
        return got

    def parse_cal(text):
        c = parse_calendar(text)
        return c, len(_block(text))

    # календарь рынка: история IMOEX (один запрос в день)
    try:
        if cal.get("day") != today:
            frm = (now_date - timedelta(days=LOAD_DAYS)).isoformat()
            dates = pages(lambda f, t, s: CAL_URL.format(frm=f, till=t, start=s), parse_cal, frm) or []
            if dates:
                cal = {"day": today, "dates": dates}
    except LimitReached:
        errors.append("календарь торгов: предел запросов или времени прохода")
    except Exception as e:  # noqa: BLE001 — сеть, HTTP, разбор
        errors.append(f"календарь торгов: {type(e).__name__}: {e}"[:200])
    dates = list(cal.get("dates") or [])
    items = {}
    seen = {}
    for h in hs:
        if h["class"] not in CLASSES:
            continue
        pos = position_rub(raw_hs, h["key"])
        if pos <= 0:
            continue
        sid = secid_of(h)
        market = "bonds" if h["class"] == "bond" else "shares"
        ent = secs.get(sid) if isinstance(secs.get(sid), dict) and secs[sid].get("market") == market else None
        ent = ent or {"market": market, "pts": {}, "day": None}
        pts = ent["pts"]
        if ent.get("day") != today and sid not in seen:
            try:
                last = max(pts) if pts else None
                frm = (date.fromisoformat(last) + timedelta(days=1)).isoformat() if last else \
                    (now_date - timedelta(days=LOAD_DAYS)).isoformat()
                if frm <= today:
                    new = pages(lambda f, t, s, sid=sid, market=market: HIST_URL.format(market=market, secid=sid, frm=f, till=t, start=s),
                                parse_turnover, frm) or {}
                    pts.update(new)
                ent["day"] = today
                for d in sorted(pts)[:-(LOAD_DAYS + 20)]:
                    pts.pop(d, None)
            except LimitReached:
                items[h["key"]] = {"level": "unknown", "reason": "pending"}
                errors.append("оборот бумаг: предел запросов или времени прохода — остальное следующим проходом")
                secs[sid] = ent
                continue
            except Exception as e:  # noqa: BLE001
                errors.append(f"{h['key']}: {type(e).__name__}: {e}"[:200])
                if not pts:
                    items[h["key"]] = {"level": "unknown", "reason": "error"}
                    secs[sid] = ent
                    continue
        seen[sid] = True
        secs[sid] = ent
        if not dates:
            items[h["key"]] = {"level": "unknown", "reason": "no_calendar"}
            continue
        items[h["key"]] = compute({d: v for d, v in pts.items()}, dates, pos)
    for h in hs:
        if h["key"] in items:
            items[h["key"]]["name"] = h["name"]
    for h in hs:                                  # фонд денежного рынка — вне блока (оборот в кэше остаётся)
        if is_money_market(raw_hs, h["key"]):
            items.pop(h["key"], None)
    keep = {sid for sid in (secid_of(h) for h in hs if h["class"] in CLASSES)}
    _save(path, {"schema": "liquidity-cache@1", "cal": cal, "secs": {k: v for k, v in secs.items() if k in keep}})
    # повторяющаяся ошибка предела — одной строкой
    errors = list(dict.fromkeys(errors))
    return {"items": items, "errors": errors, "requests": n[0], "window": WINDOW}


def block(res, now_iso):
    """Результат шага → блок signals.json `portfolio.liquidity`."""
    return {"status": "ok" if not res["errors"] else "partial", "built_at": now_iso, "window": WINDOW, "bad_pct": BAD_PCT,
            "share_pct": int(SHARE * 100), "warn_days": WARN_DAYS, "ban_days": BAN_DAYS, "items": res["items"]}
