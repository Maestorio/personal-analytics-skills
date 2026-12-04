"""Разброс по истории цен для «Разбора долей» без стресса (постановка docs/api-migration/no-stress-spread-spec.md, часть А).

Суточная задача hub-notify `spread` (после утреннего прохода монитора и разложения движения): недельные свечи ISS с
HISTORY_FROM, дивиденды smart-lab с датами отсечек, дневной ряд за DAILY_DAYS → по каждой акции окна разбор разброса за два
года, плохой исход и состояние бумаги → `Portfolio/monitor/spread.json` (monitor-spread@1) через hub-api (jobs.save)
каждым удачным проходом. Модели нет, `ai_mode` не читается: задача работает при любом режиме (материал для сверки со
стрессом копится всегда). Методику стресса и прогнозов не трогает: это отдельный справочный расчёт, его числа никуда,
кроме окна «Разбор долей», не идут. Окно не советует: центра (ожидаемой отдачи) расчёт не даёт и не пишет.

Расчёт (r — недельная лог-доходность полного ряда «цена + дивиденд»; окно — последние WINDOW_WEEKS доходностей):
  σ_hist = sd(r)·√52; σ_now = √(EWMA дневных r², λ = 0,94, старт — средний r² первых 20 дней)·√252; σ_i = max(них);
  VR — отношение дисперсий Lo–MacKinlay (q = 4, перекрывающиеся суммы, несмещённые оценки), k = √max(1, min(VR, 2));
  s2 = σ_i·√2·k; МНК r = a + β·r_рынок + e по окну, β_adj = ⅔β̂ + ⅓, σ_m = max(σ IMOEX за окно, SIGMA_M_FLOOR),
  sys2 = |β_adj|·σ_m·√2, own2 = sd(e)·√52·√2·k; s2_used = max(s2, √(sys2² + own2²));
  q05 = exp(−1,645·s2_used) − 1 (квантиль при нулевом центре в логарифме — не прогноз); worst2 — худшее изменение
  полного ряда за 104 недели скольжения по всей истории с HISTORY_FROM; l_bad = max(−q05, −worst2).
Требуемый рост к облигациям (g_req) и бюджет плохого исхода считает вьюер — здесь только числа разброса.

Ряд: свечи interval=7 (close — последняя сделка недели с вечерней сессией; у IMOEX — значение индекса), только полные
недели (последний торговый день рынка не раньше пятницы недели свечи). Сплиты — те же, что у загрузчика портфеля
(known_splits.load: встроенный набор ∪ `Portfolio/known-splits.json`, только рублёвые; цены и дивиденды до даты сплита
делятся на ratio); скачок |r| > ln 2 за неделю без записи `splits`/`dismissed` при рынке, сдвинувшемся меньше чем на 20 %
(|r_m| < ln 1,25) → closed/split_suspect; доходность через разрыв торгов (соседние свечи дальше GAP_DAYS) детектор не
проверяет. Склейка нового тикера со старым — ручной файл тома
DATA/spread-chain.json `{ключ: [{secid, board?, until, ratio}]}` (цена старой бумаги делится на ratio; until — последний
день старого тикера). Экс-дата дивиденда — торговый день перед `registryclosedate` в режиме T+1 (с 31.07.2023), раньше —
за два торговых дня (торговые дни — будни; праздники биржи не учитываются).

Состояния бумаги: not_loaded (в очереди первичной загрузки, queued_at) / ok / closed + reason (short, flat, illiquid,
no_series, split_suspect, chain_missing, load_failed). Нет данных — запрет: ноль вместо числа нигде не подставляется.

Загрузка (том hub-notify DATA/spread-series.json, запись атомарная после каждого ответа ISS): не больше MAX_REQ
запросов в утро, пауза PAUSE_SEC; каждый день — один запрос последнего торгового дня IMOEX (удачный проход: обновляется
checked_at); свечи бумаг — только по будням; порядок — IMOEX → новые бумаги (queued_at позже начала загрузки) →
кандидаты на повышение (последний подписанный разбор «кандидат на повышение» не старше CAND_DAYS, свежие первыми) →
держимые по убыванию стоимости → только из плана → пополнение загруженных (раз в REFRESH_DAYS) → повтор load_failed (раз
в RETRY_FAILED_DAYS, в конец). Отказ биржи (сеть, HTTP, не JSON, ответ без нужного блока, пустая страница посреди ряда)
останавливает проход до завтра без повторов и обходов; два утра подряд с отказом → пропуск одного утра (skip_until).
not_loaded дольше NOT_LOADED_DAYS от queued_at или начало загрузки старше BOOT_DAYS → closed/load_failed.

Дивиденды: биржа (ISS) без подписки их не отдаёт — адрес `securities/{secid}/dividends.json` возвращает карточку бумаги
без блока dividends (проверки 25.11 и 29.11.2026), поэтому к ISS запроса за дивидендами нет. Источник — страница
`https://smart-lab.ru/q/<тикер>/dividend/` (таблица «Выплаченные дивиденды»: тикер, дата T-1, дата отсечки = закрытие
реестра, период, дивиденд ₽; обыкновенная и привилегированная акции — строками одной страницы компании; у привилегированной
своей страницы нет — 404 → страница обыкновенной, тикер без последней «P»). Разово на бумагу, обновление не чаще раза в
DIV_REFRESH_DAYS, не больше SL_MAX_PAGES страниц в утро, пауза — общий затвор FEED_GATE (≥ 3 с); отказ (HTTP не 200/404,
заглушка, сеть) — стоп загрузки дивидендов до завтра без обходов. В факты идут только строки с отсечкой не позже сегодня
(выплаченные и объявленные; прогнозных строк в таблице нет). Блок есть → div.source "smart-lab" (+ url, read_at); нет
данных — по архиву оценки (`valuation.json`, дивдоходность компании > 0) "unknown" (разброс посчитан по цене и завышен —
строгая сторона), иначе "none". Только stdlib.
"""
import hashlib
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "monitor-spread@1"
CACHE_SCHEMA = "spread-series@1"
OUT = "Portfolio/monitor/spread.json"
CACHE = "spread-series.json"            # DATA: ряды, курсор загрузки, отметки
CHAIN = "spread-chain.json"             # DATA: ручная склейка нового тикера со старым (правит владелец)
FACTORS_STORE = "monitor-factors.json"  # DATA: дневные закрытия держимых (monitor_factors) — только чтение
SPLITS_REL = "Portfolio/known-splits.json"
PLAN_REL = "Portfolio/plan.json"
MEMO_INDEX_REL = "Portfolio/monitor/memo-drafts/index.json"
VALUATION_REL = "Portfolio/monitor/valuation.json"

HISTORY_FROM = "2021-01-04"             # фиксированное начало: 2022 год остаётся в ряду всегда
HORIZON_YEARS = 2
WINDOW_WEEKS = 156
MIN_WEEKS = 104                         # доходностей (цен — на одну больше)
H_WEEKS = 104
H_DAYS = 728                            # 104 недели календарно — для худшего двухлетнего
WEEKS_YEAR = 52
DAYS_YEAR = 252
EWMA_LAMBDA = 0.94                      # RiskMetrics (1996), дневные данные
EWMA_SEED = 20                          # старт EWMA — средний квадрат первых стольких дневных доходностей
EWMA_MIN = 40                           # меньше дневных доходностей — σ_now не считается
DAILY_DAYS = 180
SIGMA_M_FLOOR = 0.383                   # строгая долгая σ MCFTR 2004–2025 (class-bad-years.json)
Z05 = 1.645
VR_Q = 4
VR_CAP = 2.0
BETA_W = 2.0 / 3.0                      # β_adj = ⅔β̂ + ⅓ (Blume 1971; вес — практика, по оригиналу не сверен)
BETA_MIN_PAIRS = 52                     # пар «бумага — рынок» меньше — β не считается
SPLIT_JUMP = math.log(2)
SPLIT_MARKET_MAX = math.log(1.25)
ILLIQ_NO_TRADE = 0.10                   # порог сайта, не из литературы (идея меры — Lesmond–Ogden–Trzcinka 1999)
ILLIQ_ZERO = 0.20                       # порог сайта, не из литературы
GAP_DAYS = 21                           # соседние свечи дальше — разрыв торгов (≥ 2 недель без сделок ≈ > 10 торговых дней)
SEMIDEV_K = 1.10                        # полудисперсия больше σ/√2 более чем на 10 % — «падения крупнее ростов»
T1_FROM = date(2023, 7, 31)             # расчёты T+1 на Мосбирже
CHAIN_MIN_GAP_DAYS = 30                 # дата листинга раньше первой свечи больше чем на столько — ряд на новом тикере

MAX_REQ = 30
PAUSE_SEC = 3.0
CANDLES_PAGE = 500                      # ISS отдаёт свечи страницами до 500 строк
HIST_PAGE = 100
NOT_LOADED_DAYS = 10
BOOT_DAYS = 14
CAND_DAYS = 30
REFRESH_DAYS = 7
RETRY_FAILED_DAYS = 7
MARKET_LOOKBACK_DAYS = 14
EMPTY_PAGE_DAYS = 14                    # пустая страница при последней свече старше стольких дней до рынка — обрыв ряда
FAIL_KEEP = 5

MARKET = "IMOEX"
MARKET_BOARD = "SNDX"
STOCK_BOARD = "TQBR"
ISS = "https://iss.moex.com/iss"
CANDLES_URL = (ISS + "/engines/stock/markets/{market}/boards/{board}/securities/{secid}/candles.json?from={frm}"
               "&interval=7&start={start}&iss.meta=off&candles.columns=begin,close,volume")
HIST_URL = (ISS + "/history/engines/stock/markets/{market}/boards/{board}/securities/{secid}.json?from={frm}&till={till}"
            "&start={start}&iss.meta=off&iss.only=history&history.columns=TRADEDATE,CLOSE,LEGALCLOSEPRICE")
SL_DIV_URL = "https://smart-lab.ru/q/{ticker}/dividend/"
SL_SOURCE = "smart-lab"
DIV_REFRESH_DAYS = 45
SL_MAX_PAGES = 5                        # страниц дивидендов smart-lab за утро
RUB = ("RUB", "SUR")
ND = 4                                  # знаков у долей в файле (0.2170 = 21,70 %)

METHOD = {"basis_sigma": "цена + дивиденды smart-lab", "basis_req": "цена", "close": "свечи interval=7, последняя сделка",
          "index_close": "CLOSE", "window_weeks": WINDOW_WEEKS, "min_weeks": MIN_WEEKS, "ewma_lambda": EWMA_LAMBDA,
          "sigma_m_floor": SIGMA_M_FLOOR, "split_jump": "ln 2", "split_market_max": "ln 1.25",
          "illiquid": {"no_trade_weeks": ILLIQ_NO_TRADE, "zero_weeks": ILLIQ_ZERO}, "units": "доли (0.217 = 21,7 %)",
          "week_date": "понедельник недели свечи"}

MSK = timezone(timedelta(hours=3))


class Refused(Exception):
    """Отказ биржи: проход останавливается до завтра."""


class LimitReached(Exception):
    """Предел запросов утра исчерпан: остальное — следующим утром."""


# ─────────────────────────── мелочи ───────────────────────────
def _iso_now(now):
    return now.astimezone(MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _r(x, nd=ND):
    return None if x is None else round(float(x), nd)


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


def _root_json(root, rel, default):
    return _read_json(Path(root) / rel, default) if root is not None else default


def _mean(xs):
    return math.fsum(xs) / len(xs)


def _sd(xs):
    """Выборочное стандартное отклонение (n − 1); меньше двух точек — None."""
    n = len(xs)
    if n < 2:
        return None
    m = _mean(xs)
    return math.sqrt(math.fsum((x - m) ** 2 for x in xs) / (n - 1))


def _week_close_day(begin, last_day=None):
    """Пятница недели свечи (не позже последнего торгового дня рынка)."""
    fri = begin + timedelta(days=4)
    return min(fri, last_day) if last_day else fri


# ─────────────────────────── ответы ISS ───────────────────────────
def _block(text, name, required=True):
    try:
        d = json.loads(text)
    except (TypeError, ValueError) as e:
        raise ValueError(f"ответ ISS не JSON: {e}") from None
    b = d.get(name) if isinstance(d, dict) else None
    if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
        if required:
            raise ValueError(f"ответ ISS без блока {name}")
        return None
    return [dict(zip(b["columns"], r)) for r in b["data"] if isinstance(r, list)]


def parse_candles(text):
    """Свечи ISS → ([[дата понедельника, close, volume|None]], строк в ответе). ValueError — не та форма ответа."""
    rows = _block(text, "candles")
    out = []
    for r in rows:
        d, c = _d(r.get("begin")), _f(r.get("close"))
        if d is not None and c is not None and c > 0:
            out.append([d.isoformat(), c, _f(r.get("volume"))])
    return out, len(rows)


def parse_history(text):
    """ISS history → ([[дата, закрытие]], строк в ответе). Закрытие — LEGALCLOSEPRICE, нет — CLOSE (у индекса только CLOSE)."""
    rows = _block(text, "history")
    out = []
    for r in rows:
        d = _d(r.get("TRADEDATE"))
        v = _f(r.get("LEGALCLOSEPRICE"))
        if v is None or v <= 0:
            v = _f(r.get("CLOSE"))
        if d is not None and v is not None and v > 0:
            out.append([d.isoformat(), v])
    return out, len(rows)


def _sl_num(s):
    s = re.sub(r"<[^>]+>", "", s or "").replace("\xa0", "").replace(" ", "").replace(",", ".")
    return _f(re.sub(r"[^0-9.\-]", "", s) or None)


def parse_sl_dividends(text, secid):
    """Страница smart-lab `/q/<тикер>/dividend/` → [[дата отсечки, дивиденд ₽, "RUB"]] по строкам тикера secid (строки
    других тикеров страницы — другой класс акций — пропускаются). None — таблицы «дата отсечки» на странице нет (разметка
    сменилась или заглушка)."""
    tabs = [m for m in re.finditer(r"<table[^>]*>(.*?)</table>", text or "", re.S) if "дата отсечки" in m.group(1)]
    if not tabs:
        return None
    out = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tabs[0].group(1), re.S):
        tds = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(tds) < 5 or tds[0] != secid:
            continue
        m = re.fullmatch(r"(\d\d)\.(\d\d)\.(\d{4})", tds[2])
        v = _sl_num(tds[4])
        if m and v is not None and v > 0:
            out.append([f"{m[3]}-{m[2]}-{m[1]}", v, "RUB"])
    return sorted(out)


class Budget:
    """Запросы к ISS за утро: предел, пауза между запросами; любой сбой запроса — Refused."""

    def __init__(self, fetch, max_req=MAX_REQ, pause=PAUSE_SEC, sleep=time.sleep):
        self.fetch, self.max_req, self.pause, self.sleep = fetch, max_req, pause, sleep
        self.n = 0
        self.urls = []

    def get(self, url):
        if self.n >= self.max_req:
            raise LimitReached()
        if self.n:
            self.sleep(self.pause)
        self.n += 1
        self.urls.append(url)
        try:
            return self.fetch(url)
        except Exception as e:  # noqa: BLE001 — сеть, HTTP, таймаут: отказ биржи, без повторов
            raise Refused(f"{type(e).__name__}: {e}"[:200]) from None


def _parsed(fn, text):
    try:
        return fn(text)
    except ValueError as e:
        raise Refused(str(e)[:200]) from None


# ─────────────────────────── экс-даты, сплиты, склейка ───────────────────────────
def _prev_weekday(d, n=1):
    while n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def ex_date(registry_close):
    """Экс-дата: торговый день перед закрытием реестра (T+1, с 31.07.2023), раньше — за два торговых дня (T+2)."""
    rc = _d(registry_close)
    one = _prev_weekday(rc, 1)
    return one if one >= T1_FROM else _prev_weekday(rc, 2)


def _known_splits():
    """Реестр сплитов загрузчика портфеля (known_splits.py): в контейнере — pdl/skills/portfolio-data-loader/scripts
    (deploy.zsh), в репозитории — skills/portfolio-data-loader/scripts. Нет модуля — ImportError: молча считать по одному
    файлу нельзя (бумаги со встроенным сплитом закрылись бы как «похоже на сплит»)."""
    import importlib
    import sys
    try:
        return importlib.import_module("known_splits")
    except ImportError:
        pass
    here = Path(__file__).resolve().parent
    rel = "skills/portfolio-data-loader/scripts"
    for d in [here / "pdl" / rel] + ([here.parents[2] / rel] if len(here.parents) > 2 else []):
        if (d / "known_splits.py").is_file():
            sys.path.insert(0, str(d))
            return importlib.import_module("known_splits")
    raise ImportError("нет модуля known_splits — выполни tools/deploy.zsh")


def load_splits(root, ks=None):
    """Сплиты те же, что у загрузчика портфеля: встроенный набор known_splits.BUILTIN ∪ `Portfolio/known-splits.json`
    (known_splits.load; запись файла перебивает встроенную). Берутся только рублёвые сплиты (ряд — Мосбирж, RUB): тикер в
    другой валюте — другая бумага. ratio > 1 — прямой сплит, < 1 — обратный; цены до даты делятся на ratio (как у
    загрузчика). Невалидный файл — только встроенный набор и без отметок «не сплит»: строгая сторона, скачок закроет бумагу.
    → ({тикер: [(дата, ratio)]}, {тикер: [дата]} отметок «не сплит»)."""
    ks = ks or _known_splits()
    path = Path(root) / SPLITS_REL if root is not None else None
    try:
        reg, dismissed = ks.load(path)
    except ks.KnownSplitsError:
        reg, dismissed = ks.builtin_copy(), []
    sp, dis = {}, {}
    for tk, lst in (reg or {}).items():
        for e in lst or []:
            if ks.entry_currency(e) not in RUB:
                continue
            d, r = _d(e.get("date")), _f(e.get("ratio"))
            if tk and d and r and r > 0 and r != 1:
                sp.setdefault(str(tk).strip(), []).append((d, r))
    for e in dismissed or []:
        if not isinstance(e, dict):
            continue
        tk, d = str(e.get("ticker") or "").strip(), _d(e.get("date"))
        if tk and d:
            dis.setdefault(tk, []).append(d)
    for v in sp.values():
        v.sort()
    return sp, dis


def load_chain(data_dir):
    """DATA/spread-chain.json → {ключ: [{secid, board, until, ratio}]} (битые записи — мимо)."""
    raw = _read_json(Path(data_dir) / CHAIN, {})
    out = {}
    for k, segs in (raw if isinstance(raw, dict) else {}).items():
        good = []
        for s in segs if isinstance(segs, list) else []:
            if not isinstance(s, dict) or not s.get("secid") or not _d(s.get("until")):
                continue
            r = _f(s.get("ratio")) or 1.0
            good.append({"secid": str(s["secid"]), "board": str(s.get("board") or STOCK_BOARD),
                         "until": _d(s["until"]).isoformat(), "ratio": r if r > 0 else 1.0})
        if good:
            out[k] = sorted(good, key=lambda s: s["until"])
    return out


def _split_factor(day, splits):
    """Делитель цены даты day: произведение ratio сплитов позже day."""
    f = 1.0
    for d, r in splits:
        if day < d:
            f *= r
    return f


def adjusted_weekly(ent, splits, chain=None):
    """Недельный ряд бумаги [(понедельник date, close, volume)] с учётом склейки и сплитов. Неделя свечи считается
    после сплита, если сплит не позже её конца (понедельник + 7 > дата сплита)."""
    rows = []
    for i, seg in enumerate(chain or []):
        until = _d(seg["until"])
        for d, c, v in ((ent.get("chain") or {}).get(str(i)) or {}).get("weekly") or []:
            dd = _d(d)
            if dd <= until and (not rows or dd > rows[-1][0]):
                rows.append((dd, c / seg["ratio"], v))
    for d, c, v in ent.get("weekly") or []:
        dd = _d(d)
        if not rows or dd > rows[-1][0]:
            rows.append((dd, c, v))
    out = []
    for d, c, v in rows:
        f = _split_factor(d + timedelta(days=6), splits)
        out.append((d, c / f, v))
    return out


def adjusted_divs(divs, splits):
    """[(экс-дата, рубли на акцию после сплитов)] и признак «есть дивиденд не в рублях»."""
    out, foreign = [], False
    for rc, v, cur in divs or []:
        if str(cur).upper() not in RUB:
            foreign = True
            continue
        ex = ex_date(rc)
        out.append((ex, v / _split_factor(ex, splits)))
    return sorted(out), foreign


# ─────────────────────────── ряды доходностей ───────────────────────────
def weekly_returns(weekly, divs):
    """Полные недельные лог-доходности: [(понедельник prev, понедельник cur, r)]; дивиденд с экс-датой в (конец недели
    prev, конец недели cur] прибавляется к цене cur."""
    out = []
    for (p, cp, _), (c, cc, _) in zip(weekly, weekly[1:]):
        lo, hi = p + timedelta(days=6), c + timedelta(days=6)
        dv = math.fsum(v for ex, v in divs if lo < ex <= hi)
        out.append((p, c, math.log((cc + dv) / cp)))
    return out


def daily_returns(daily, divs):
    """[(дата, r)] полной дневной доходности; дивиденд с экс-датой в (prev, cur] прибавляется к цене cur."""
    out = []
    for (p, cp), (c, cc) in zip(daily, daily[1:]):
        dv = math.fsum(v for ex, v in divs if p < ex <= c)
        out.append((c, math.log((cc + dv) / cp)))
    return out


def ewma_sigma(rets, lam=EWMA_LAMBDA, seed=EWMA_SEED):
    """Годовая σ по EWMA дневных r² (RiskMetrics): старт — средний r² первых seed, затем σ² = λσ² + (1 − λ)r²."""
    if len(rets) < max(EWMA_MIN, seed + 1):
        return None
    var = _mean([r * r for r in rets[:seed]])
    for r in rets[seed:]:
        var = lam * var + (1 - lam) * r * r
    return math.sqrt(var * DAYS_YEAR)


def variance_ratio(r, q=VR_Q):
    """Lo–MacKinlay (1988): перекрывающиеся q-суммы, несмещённые оценки. None — мало точек или нет дисперсии."""
    n = len(r)
    if n <= q + 1:
        return None
    mu = math.fsum(r) / n
    sa = math.fsum((x - mu) ** 2 for x in r) / (n - 1)
    if sa <= 0:
        return None
    m = q * (n - q + 1) * (1 - q / n)
    sc = math.fsum((math.fsum(r[t - q + 1:t + 1]) - q * mu) ** 2 for t in range(q - 1, n)) / m
    return sc / sa


def vr_k(vr):
    return math.sqrt(max(1.0, min(vr, VR_CAP))) if vr is not None else 1.0


def ols(y, x):
    """МНК y = a + b·x → (b, sd остатка √(SSR/(n − 2))) или (None, None)."""
    n = len(y)
    if n < 3:
        return None, None
    mx, my = _mean(x), _mean(y)
    sxx = math.fsum((a - mx) ** 2 for a in x)
    if sxx <= 1e-18:
        return None, None
    b = math.fsum((a - mx) * (c - my) for a, c in zip(x, y)) / sxx
    a0 = my - b * mx
    ssr = math.fsum((c - a0 - b * a) ** 2 for a, c in zip(x, y))
    return b, math.sqrt(ssr / (n - 2))


def beta_adj(b):
    return BETA_W * b + (1 - BETA_W)


def q05_of(s2_used):
    return math.exp(-Z05 * s2_used) - 1


def bad_outcome(s2_used, worst2):
    """→ (q05, l_bad): l_bad = max(−q05, −worst2); worst2 None — только квантиль."""
    q = q05_of(s2_used)
    lb = -q if worst2 is None else max(-q, -worst2)
    return q, lb


def worst_two_years(weekly, rets):
    """Худшее изменение полного ряда за 104 недели (календарно, H_DAYS) по всей истории → (изменение, от, до) или None."""
    if not rets:
        return None
    idx = [(weekly[0][0], 0.0)]
    acc = 0.0
    for _, c, r in rets:
        acc += r
        idx.append((c, acc))
    best, j = None, 0
    for i in range(len(idx)):
        di = idx[i][0]
        lim = di - timedelta(days=H_DAYS)
        if idx[0][0] > lim:
            continue
        while j + 1 < i and idx[j + 1][0] <= lim:
            j += 1
        ch = math.exp(idx[i][1] - idx[j][1]) - 1
        if best is None or ch < best[0]:
            best = (ch, idx[j][0], di)
    return best


# ─────────────────────────── расчёт бумаги ───────────────────────────
def market_block(mkt_weekly):
    rets = [r for _, _, r in weekly_returns(mkt_weekly, [])]
    win = rets[-WINDOW_WEEKS:]
    s3 = _sd(win)
    s3 = s3 * math.sqrt(WEEKS_YEAR) if s3 is not None else None
    ok = len(rets) >= MIN_WEEKS and s3 is not None and s3 > 0
    return {"state": "ok" if ok else "closed", "weeks": len(rets), "sigma_3y": _r(s3), "sigma_long": SIGMA_M_FLOOR,
            "sigma_m": _r(max(s3, SIGMA_M_FLOOR)) if s3 is not None else SIGMA_M_FLOOR}


def _empty_rec():
    keys = ("weeks", "from", "to", "window_weeks", "sigma_hist", "sigma_now", "vr", "k", "beta_raw", "beta_adj", "sys2",
            "own2", "s2", "s2_used", "q05", "worst2", "worst2_from", "worst2_to", "l_bad", "semidev_flag", "zero_share",
            "no_trade_share")
    rec = {k: None for k in keys}
    rec.update(gaps=[], div={"source": None, "n": None, "ltm_pct": None}, splits_applied=[], split_suspect=None, notes=[])
    return rec


def compute_one(key, weekly, divs_raw, divs_status, daily, mkt_weekly, splits=(), dismissed=(), *, sigma_m=SIGMA_M_FLOOR,
                as_of=None, archive_div=False, listing_date=None, chain=None, div_prov=None):
    """Расчёт бумаги → (state, reason, rec). weekly — уже скорректированный ряд [(date, close, vol)]; divs_raw —
    [[закрытие реестра, value, cur]]; divs_status — имя источника ('smart-lab') | 'absent' (дивидендов нет или источник не
    прочитан); div_prov — {url, read_at} страницы источника; daily — [(date, close)]."""
    rec = _empty_rec()
    rec["splits_applied"] = [{"date": d.isoformat(), "ratio": r} for d, r in sorted(splits)]
    has_src = bool(divs_status) and divs_status != "absent" and bool(divs_raw)
    divs, foreign = adjusted_divs(divs_raw if has_src else [], list(splits))
    rec["div"]["source"] = divs_status if has_src else ("unknown" if archive_div else "none")
    if has_src and div_prov:
        rec["div"].update(url=div_prov.get("url"), read_at=div_prov.get("read_at"))
    if foreign:
        rec["notes"].append("div_foreign")
    if rec["div"]["source"] == "unknown":
        rec["notes"].append("div_unknown")
    if not weekly:
        return "closed", "no_series", rec
    rets = weekly_returns(weekly, divs)
    rec.update(weeks=len(rets), **{"from": weekly[0][0].isoformat(), "to": weekly[-1][0].isoformat()})
    rec["div"]["n"] = sum(1 for ex, _ in divs if weekly[0][0] <= ex) if has_src else None
    ref = as_of or _week_close_day(weekly[-1][0])
    if has_src:
        ltm = math.fsum(v for ex, v in divs if ref - timedelta(days=365) < ex <= ref)
        rec["div"]["ltm_pct"] = _r(ltm / weekly[-1][1] * 100, 2)
    for p, c, _ in rets:
        if (c - p).days >= GAP_DAYS:
            rec["gaps"].append({"from": p.isoformat(), "to": c.isoformat(), "days": (c - p).days})
    mkt = {d: c for d, c, _ in mkt_weekly}
    # сплит: скачок больше чем вдвое за неделю без записи и без такого же сдвига рынка
    marks = [d for d, _ in splits] + list(dismissed)
    for p, c, r in rets:
        if abs(r) <= SPLIT_JUMP or (c - p).days >= GAP_DAYS:
            continue                                     # через разрыв торгов — одно наблюдение, не сплит (§3.4)
        if any(p < d <= c + timedelta(days=6) for d in marks):
            continue
        rm = math.log(mkt[c] / mkt[p]) if p in mkt and c in mkt else None
        if rm is not None and abs(rm) >= SPLIT_MARKET_MAX:
            continue
        rec["split_suspect"] = {"date": c.isoformat(), "move": _r(math.exp(r) - 1)}
        return "closed", "split_suspect", rec
    if len(rets) < MIN_WEEKS:
        ld = _d(listing_date)
        if not chain and ld and (weekly[0][0] - ld).days > CHAIN_MIN_GAP_DAYS and weekly[0][0] > _d(HISTORY_FROM):
            return "closed", "chain_missing", rec
        return "closed", "short", rec
    win = rets[-WINDOW_WEEKS:]
    r = [x for _, _, x in win]
    rec["window_weeks"] = len(win)
    if len(win) < WINDOW_WEEKS:
        rec["notes"].append("window_short")
    sd = _sd(r)
    if sd is None or sd <= 1e-12:
        return "closed", "flat", rec
    rec["zero_share"] = _r(sum(1 for x in r if x == 0.0) / len(r))
    span_lo, span_hi = win[0][0], win[-1][1]
    have = {c for _, c, _ in win} | {win[0][0]}
    vols = {d: v for d, _, v in weekly}
    mweeks = [d for d in mkt if span_lo <= d <= span_hi]
    if mweeks:
        missing = sum(1 for d in mweeks if d not in have or vols.get(d) == 0)
        rec["no_trade_share"] = _r(missing / len(mweeks))
    if (rec["zero_share"] or 0) > ILLIQ_ZERO or (rec["no_trade_share"] or 0) > ILLIQ_NO_TRADE:
        return "closed", "illiquid", rec
    s_hist = sd * math.sqrt(WEEKS_YEAR)
    s_now = None
    if daily:
        lo = daily[-1][0] - timedelta(days=DAILY_DAYS)     # текущая σ — по последним дням ряда, не по as_of недель
        dd = [(d, c) for d, c in daily if lo <= d]
        s_now = ewma_sigma([x for _, x in daily_returns(dd, divs)])
    if s_now is None:
        rec["notes"].append("sigma_now_missing")
    s_i = max(s_hist, s_now or 0.0)
    vr = variance_ratio(r)
    k = vr_k(vr)
    s2 = s_i * math.sqrt(HORIZON_YEARS) * k
    pairs = [(x, math.log(mkt[c] / mkt[p])) for p, c, x in win if p in mkt and c in mkt]
    b, se = ols([a for a, _ in pairs], [m for _, m in pairs]) if len(pairs) >= BETA_MIN_PAIRS else (None, None)
    s2_used = s2
    if b is not None:
        ba = beta_adj(b)
        sys2 = abs(ba) * sigma_m * math.sqrt(HORIZON_YEARS)
        own2 = se * math.sqrt(WEEKS_YEAR) * math.sqrt(HORIZON_YEARS) * k
        s2_used = max(s2, math.hypot(sys2, own2))
        rec.update(beta_raw=_r(b), beta_adj=_r(ba), sys2=_r(sys2), own2=_r(own2))
    else:
        rec["notes"].append("beta_missing")
    w2 = worst_two_years(weekly, rets)
    q, lb = bad_outcome(s2_used, w2[0] if w2 else None)
    mu = _mean(r)
    semi = math.sqrt(math.fsum(min(x - mu, 0.0) ** 2 for x in r) / (len(r) - 1))
    rec.update(sigma_hist=_r(s_hist), sigma_now=_r(s_now), vr=_r(vr), k=_r(k), s2=_r(s2), s2_used=_r(s2_used), q05=_r(q),
               worst2=_r(w2[0]) if w2 else None, worst2_from=w2[1].isoformat() if w2 else None,
               worst2_to=w2[2].isoformat() if w2 else None, l_bad=_r(lb), semidev_flag=semi > SEMIDEV_K * sd / math.sqrt(2))
    return "ok", None, rec


# ─────────────────────────── состав: какие бумаги считать ───────────────────────────
def _snapshot_holdings(root):
    import decisions_read          # из _shared-references: notifier добавляет путь в sys.path
    snaps = decisions_read.snapshot_files(str(root))
    if not snaps:
        return []
    try:
        with open(snaps[-1][1], encoding="utf-8") as f:
            return (json.load(f) or {}).get("holdings") or []
    except (OSError, ValueError):
        return []


def candidates(memo_index, today):
    """Ключ → дата подписи последнего подписанного разбора «кандидат на повышение» не старше CAND_DAYS."""
    out = {}
    for k, lst in ((memo_index or {}).get("securities") or {}).items():
        for e in lst if isinstance(lst, list) else []:
            sig = (e or {}).get("signed") if isinstance(e, dict) else None
            if not sig:
                continue
            at = _d(sig.get("at"))
            if ((e.get("action") or {}).get("plan") == "raise_candidate" and at and (today - at).days <= CAND_DAYS):
                out[k] = str(sig.get("at"))
            break
    return out


def universe(holdings, plan, memo_index, valuation, today, quotes=None):
    """Акции окна: держимые (биржевая цена, qty > 0) и плановые (plan_pct > 0), без замороженных (cost_basis).
    → {ключ: {held, value, candidate_at, listing_date, company, secid, board}}."""
    frozen, held = set(), {}
    for h in holdings or []:
        if not isinstance(h, dict) or h.get("asset_type") != "stock" or not h.get("ticker"):
            continue
        k = str(h["ticker"]).strip()
        if h.get("current_price_source") == "cost_basis":
            frozen.add(k)
            continue
        q = _f(h.get("qty"))
        if not q or q <= 0 or h.get("is_blocked") or h.get("status") == "blocked":
            continue
        if not str(h.get("current_price_source") or "").startswith("moex"):
            continue
        e = held.setdefault(k, {"value": 0.0, "listing_date": h.get("listing_date")})
        e["value"] += _f(h.get("value_rub")) or 0.0
    stocks = (plan or {}).get("stocks") if isinstance(plan, dict) else None
    planned = {k for k, v in (stocks or {}).items() if isinstance(v, dict) and (_f(v.get("plan_pct")) or 0) > 0}
    cand = candidates(memo_index, today)
    secs = (valuation or {}).get("securities") or {}
    items = (quotes or {}).get("items") or {}
    out = {}
    for k in sorted((set(held) | planned) - frozen):
        it = items.get(k) if isinstance(items.get(k), dict) else {}
        out[k] = {"held": k in held, "value": (held.get(k) or {}).get("value", 0.0), "candidate_at": cand.get(k),
                  "listing_date": (held.get(k) or {}).get("listing_date"),
                  "company": (secs.get(k) or {}).get("company") or k, "secid": k,
                  "board": it.get("board") if it.get("board") and not it.get("index") else STOCK_BOARD}
    return out


def archive_has_div(valuation, company):
    c = ((valuation or {}).get("companies") or {}).get(company) or {}
    for x in c.get("extra") or []:
        if isinstance(x, dict) and x.get("code") == "div_yield" and (_f(x.get("value")) or 0) > 0:
            return True
    return False


# ─────────────────────────── кэш и загрузка ───────────────────────────
def blank_cache():
    return {"schema": CACHE_SCHEMA, "bootstrap": {}, "market": {}, "secs": {}, "out": {}}


def load_cache(data_dir):
    c = _read_json(Path(data_dir) / CACHE, None)
    if not isinstance(c, dict) or c.get("schema") != CACHE_SCHEMA:
        return blank_cache()
    for k in ("bootstrap", "market", "secs", "out"):
        if not isinstance(c.get(k), dict):
            c[k] = {}
    return c


def save_cache(data_dir, c):
    _write_json(Path(data_dir) / CACHE, c)


def _factor_daily(fstore, key):
    pts = (((fstore or {}).get("secs") or {}).get(key) or {}).get("pts") or {}
    out = sorted((d, _f(v)) for d, v in pts.items() if _d(d) and _f(v))
    return [[d, v] for d, v in out if v > 0]


def _complete(rows, last_day):
    """Только полные недели: последний торговый день рынка не раньше пятницы недели свечи."""
    return [r for r in rows if (last_day - _d(r[0])).days >= 4]


class Loader:
    """Части загрузки бумаги: candles (+ chain:i), divs, daily. Курсор done/next_start пишется после каждого ответа."""

    def __init__(self, cache, data_dir, b, today, last_day):
        self.c, self.data_dir, self.b, self.today, self.last_day = cache, data_dir, b, today, last_day

    def _save(self):
        save_cache(self.data_dir, self.c)

    def candles(self, ent, slot, market, board, secid, frm, till=None):
        """Свечи с frm постранично в ent[slot] (полные недели, до till). Пустая страница посреди ряда — Refused."""
        start = int(ent.get("next_start") or 0)
        if start == 0:
            ent["_new"] = []
        while True:
            text = self.b.get(CANDLES_URL.format(market=market, board=board, secid=secid, frm=frm, start=start))
            rows, raw_n = _parsed(parse_candles, text)
            if start and raw_n == 0:
                got = ent.get("_new") or []
                last = _d(got[-1][0]) if got else None
                if till is None and (last is None or (self.last_day - last).days > EMPTY_PAGE_DAYS):
                    raise Refused("пустая страница свечей посреди ряда")
            ent.setdefault("_new", []).extend(rows)
            if raw_n < CANDLES_PAGE:
                break
            start += CANDLES_PAGE
            ent["next_start"] = start
            self._save()
        new = _complete(ent.pop("_new", []), self.last_day)
        if till:
            new = [r for r in new if r[0] <= till]
        old = [r for r in ent.get(slot) or [] if r[0] < frm]
        ent[slot] = old + [r for r in new if r[0] >= frm]
        ent["next_start"] = 0
        self._save()

    def history(self, ent, market, board, secid, frm):
        start = int(ent.get("next_start") or 0)
        if start == 0:
            ent["_new"] = []
        while True:
            text = self.b.get(HIST_URL.format(market=market, board=board, secid=secid, frm=frm, till=self.today.isoformat(),
                                              start=start))
            rows, raw_n = _parsed(parse_history, text)
            ent.setdefault("_new", []).extend(rows)
            if raw_n < HIST_PAGE:
                break
            start += HIST_PAGE
            ent["next_start"] = start
            self._save()
        rows = ent.pop("_new", [])
        ent["next_start"] = 0
        self._save()
        return rows


def _parts(ent, key, chain, need_daily):
    ps = ["candles"] + [f"chain:{i}" for i in range(len(chain.get(key) or []))]
    if need_daily:
        ps.append("daily")
    return ps


def load_paper(L, key, ent, uni, chain, need_daily, refresh):
    """Догрузить недостающие части бумаги (курсор ent.done). → True, если все части готовы."""
    segs = chain.get(key) or []
    for part in _parts(ent, key, chain, need_daily):
        if part in ent.get("done", []):
            continue
        ent["part"] = part
        if part == "candles":
            last = (ent.get("weekly") or [[None]])[-1][0] if refresh else None
            frm = (_d(last) + timedelta(days=7)).isoformat() if last else HISTORY_FROM
            if (L.last_day - _d(frm)).days >= 4:          # полная новая неделя уже есть
                L.candles(ent, "weekly", "shares", uni["board"], uni["secid"], frm)
            ent["weekly_at"] = L.today.isoformat()
        elif part.startswith("chain:"):
            i = part.split(":")[1]
            seg = segs[int(i)]
            sub = ent.setdefault("chain", {}).setdefault(i, {})
            if sub.get("secid") != seg["secid"] or not sub.get("weekly"):
                sub.clear()
                sub["secid"] = seg["secid"]
                L.candles(sub, "weekly", "shares", seg["board"], seg["secid"], HISTORY_FROM, till=seg["until"])
        elif part == "daily":
            frm = (L.today - timedelta(days=DAILY_DAYS)).isoformat()
            ent["daily"] = L.history(ent, "shares", uni["board"], uni["secid"], frm)
            ent["daily_at"] = L.today.isoformat()
        ent.setdefault("done", []).append(part)
        ent.pop("part", None)
        L._save()
    return True


def _sl_default_get():
    """Страница smart-lab обычным запросом без перехода по перенаправлению → (HTTP-код, текст); сеть — исключение."""
    import valuation_archive as VA
    return VA.http_get


def _sl_default_gate():
    import monitor_job as MJ
    return MJ.FEED_GATE


def _div_due(e, today):
    """Бумаге пора читать дивиденды: загружена и страницу не читали или читали не позже DIV_REFRESH_DAYS назад."""
    if not e.get("loaded"):
        return False
    at = _d((e.get("divs_src") or {}).get("read_at"))
    return at is None or (today - at).days >= DIV_REFRESH_DAYS


def _sl_pages(secid, known):
    """Страницы по очереди: запомненная, иначе страница тикера, у привилегированной без страницы — тикер без последней P."""
    if known:
        return [known]
    return [secid] + ([secid[:-1]] if secid.endswith("P") and len(secid) > 4 else [])


def load_dividends(c, uni, get, gate, today, limit=SL_MAX_PAGES, save=None):
    """История дивидендов с smart-lab для загруженных бумаг, которым пора (_div_due): не больше limit страниц за утро, пауза —
    gate.wait() перед каждым запросом. Отказ (не 200/404, заглушка без таблицы, сеть) — стоп до завтра без повторов и
    обходов: bootstrap.sl_refused_at. → (страниц, ошибка или None)."""
    bs = c["bootstrap"]
    t_iso = today.isoformat()
    if bs.get("sl_refused_at") == t_iso:
        return 0, None
    due = [k for k in uni if _div_due(c["secs"][k], today)]
    due.sort(key=lambda k: (not uni[k].get("held"), -float(uni[k].get("value") or 0), k))
    n, pages = 0, {}
    for k in due:
        e = c["secs"][k]
        ds = e.get("divs_src") or {}
        done = None
        for tk in _sl_pages(uni[k]["secid"], ds.get("page")):
            url = SL_DIV_URL.format(ticker=tk)
            if url not in pages:                          # страница компании с обыкновенной и привилегированной — одна
                if n >= limit:
                    return n, None
                n += 1
                gate.wait()
                try:
                    pages[url] = get(url)
                except Exception as err:  # noqa: BLE001 — сеть, таймаут, размер: стоп до завтра
                    bs["sl_refused_at"] = t_iso
                    return n, f"smart-lab: {type(err).__name__}: {err}"[:200]
            code, text = pages[url]
            if code == 404:
                continue
            rows = parse_sl_dividends(text, uni[k]["secid"]) if code == 200 else None
            if rows is None:
                bs["sl_refused_at"] = t_iso
                return n, f"smart-lab: {url} — HTTP {code}, таблицы дивидендов нет"
            done = (tk, url, rows)
            break
        if done is None:
            e["divs"], e["divs_src"] = [], {"name": SL_SOURCE, "status": "not_found", "read_at": t_iso}
        else:
            tk, url, rows = done
            e["divs"] = [r for r in rows if r[0] <= t_iso]
            e["divs_src"] = {"name": SL_SOURCE, "status": "ok", "read_at": t_iso, "url": url, "page": tk}
        if save:
            save()
    return n, None


def _order(keys, secs, uni, boot_started, today):
    """Очередь загрузки: новые → кандидаты → держимые по стоимости → план → пополнение → повтор load_failed."""
    def bucket(k):
        e, u = secs[k], uni[k]
        if e.get("loaded"):
            return (5, e.get("weekly_at") or "", k)
        if e.get("failed_at"):
            return (6, e.get("failed_at"), k)
        if boot_started and (e.get("queued_at") or "") > boot_started:
            return (0, _neg(e.get("queued_at")), k)
        if u.get("candidate_at"):
            return (1, _neg(u["candidate_at"]), k)
        if u.get("held"):
            return (2, -float(u.get("value") or 0), k)
        return (3, 0, k)
    return sorted(keys, key=bucket)


def _neg(s):
    """Обратный порядок строки (свежие первыми) для сортировки по возрастанию."""
    return tuple(-ord(ch) for ch in str(s or ""))


def _needs_work(e, today):
    if not e.get("loaded"):
        last = max(e.get("failed_at") or "", e.get("retry_at") or "")
        if e.get("failed_at") and (today - _d(last)).days < RETRY_FAILED_DAYS and not e.get("done"):
            return False
        return True
    wa = _d(e.get("weekly_at"))
    return wa is None or (today - wa).days >= REFRESH_DAYS or bool(e.get("refresh"))


# ─────────────────────────── проход ───────────────────────────
def run(root, data_dir, now, *, fetch=None, save=None, sleep=time.sleep, holdings_fn=None, quotes=None, max_req=MAX_REQ,
        plan=None, memo_index=None, valuation=None, sl_get=None, sl_gate=None, sl_max=SL_MAX_PAGES):
    """Суточный проход: проверка последнего торгового дня IMOEX, загрузка и пополнение рядов в пределах утра, расчёт,
    запись spread.json (save(rel, текст) — jobs.save) при удачном проходе. → сводка для журнала задачи."""
    data_dir = Path(data_dir)
    today = now.astimezone(MSK).date()
    t_iso = today.isoformat()
    fetch_default = fetch is None
    if fetch is None:
        import monitor_job as MJ
        fetch = MJ.iss_get
    c = load_cache(data_dir)
    bs = c["bootstrap"]
    hs = holdings_fn() if holdings_fn else _snapshot_holdings(root)
    plan = plan if plan is not None else _root_json(root, PLAN_REL, {})
    memo_index = memo_index if memo_index is not None else _root_json(root, MEMO_INDEX_REL, {})
    valuation = valuation if valuation is not None else _root_json(root, VALUATION_REL, {})
    uni = universe(hs, plan, memo_index, valuation, today, quotes)
    chain = load_chain(data_dir)
    splits, dismissed = load_splits(root)
    fstore = _read_json(data_dir / FACTORS_STORE, {})
    if not bs.get("started"):
        bs.update(started=t_iso, deadline=(today + timedelta(days=BOOT_DAYS)).isoformat())
    for k, u in uni.items():
        e = c["secs"].setdefault(k, {"queued_at": t_iso, "done": []})
        e.setdefault("queued_at", t_iso)
        if e.get("secid") and (e.get("secid") != u["secid"] or e.get("board") != u["board"]):
            e.clear()
            e.update(queued_at=t_iso, done=[])
        e.update(secid=u["secid"], board=u["board"])
    summ = {"status": "ok", "requests": 0, "papers": len(uni)}
    sk = _d(bs.get("skip_until"))
    if sk and today <= sk:
        save_cache(data_dir, c)
        return {**summ, "status": "skip", "reason": f"пропуск утра после двух отказов биржи подряд (до {sk.isoformat()})"}
    b = Budget(fetch, max_req=max_req, sleep=sleep)
    m = c["market"]
    refused = None
    try:
        frm = (today - timedelta(days=MARKET_LOOKBACK_DAYS)).isoformat()
        rows, _ = _parsed(parse_history, b.get(HIST_URL.format(market="index", board=MARKET_BOARD, secid=MARKET, frm=frm,
                                                              till=t_iso, start=0)))
        if not rows:
            raise Refused("ISS не отдал последний торговый день IMOEX")
        last_day = max(_d(d) for d, _ in rows)
        m.update(last_day=last_day.isoformat(), checked_at=_iso_now(now))
    except (Refused, LimitReached) as e:
        refused = str(e) or "предел запросов"
        _refusal(c, today, refused)
        save_cache(data_dir, c)
        return {**summ, "status": "partial", "requests": b.n, "error": refused, "written": False}
    L = Loader(c, data_dir, b, today, last_day)
    limit = False
    try:
        mw = m.get("weekly") or []
        if not mw or (m.get("weekly_at") or "") < m["last_day"]:
            frm = (_d(mw[-1][0]) + timedelta(days=7)).isoformat() if mw else HISTORY_FROM
            if (last_day - _d(frm)).days >= 4:            # запрос — только когда полная новая неделя уже есть
                L.candles(m, "weekly", "index", MARKET_BOARD, MARKET, frm)
            m["weekly_at"] = m["last_day"]
            save_cache(data_dir, c)
        if today.weekday() < 5:
            for k in _order([k for k in uni if _needs_work(c["secs"][k], today)], c["secs"], uni, bs.get("started"), today):
                e = c["secs"][k]
                refresh = bool(e.get("loaded"))
                if refresh and not e.get("refresh"):
                    e.update(refresh=True, done=[])
                need_daily = len(_factor_daily(fstore, k)) < EWMA_MIN + 1
                if e.get("failed_at") and not e.get("done"):
                    e["retry_at"] = t_iso                    # повтор load_failed — раз в RETRY_FAILED_DAYS
                try:
                    load_paper(L, k, e, uni[k], chain, need_daily, refresh)
                except Refused as err:
                    e["last_error"], e["tries"] = str(err), int(e.get("tries") or 0) + 1
                    raise
                e.update(loaded=e.get("loaded") or t_iso, done=[])
                e.pop("refresh", None)
                e.pop("last_error", None)
                e.pop("failed_at", None)
                e.pop("retry_at", None)
                save_cache(data_dir, c)
    except Refused as e:
        refused = str(e)
        _refusal(c, today, refused)
    except LimitReached:
        limit = True
    # дивиденды smart-lab: без своего sl_get при подменённом fetch (тесты) страницы не читаются
    if sl_get is not None or fetch_default:
        try:
            pages, err = load_dividends(c, uni, sl_get or _sl_default_get(), sl_gate or _sl_default_gate(), today, sl_max,
                                        save=lambda: save_cache(data_dir, c))
        except Exception as e:  # noqa: BLE001 — сбой дивидендов не роняет проход: разброс считается без них
            pages, err = 0, f"{type(e).__name__}: {e}"[:200]
        summ["sl_pages"] = pages
        if err:
            summ["sl_error"] = err
    # сроки первичной загрузки
    late_boot = (today - _d(bs["started"])).days > BOOT_DAYS
    for k in uni:
        e = c["secs"][k]
        if e.get("loaded") or e.get("failed_at"):
            continue
        in_boot = (e.get("queued_at") or "") <= (bs.get("deadline") or "")
        if (late_boot and in_boot) or (today - _d(e["queued_at"])).days > NOT_LOADED_DAYS:
            e["failed_at"] = t_iso
    doc = build_doc(c, uni, splits, dismissed, chain, fstore, valuation, now)
    save_cache(data_dir, c)
    body = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    summ.update(requests=b.n, loaded=doc["bootstrap"]["loaded"], total=doc["bootstrap"]["total"],
                ok=sum(1 for v in doc["by_key"].values() if v["state"] == "ok"),
                closed=sum(1 for v in doc["by_key"].values() if v["state"] == "closed"), written=False)
    if limit:
        summ["limit"] = True
    if refused:
        summ.update(status="partial", error=refused)
    if save is not None:
        try:
            save(OUT, body)
            summ["written"] = True
        except Exception as e:  # noqa: BLE001 — сбой записи: файл допишется следующим проходом
            summ.update(status="partial", error=f"запись {OUT}: {type(e).__name__}: {e}"[:200])
    return summ


def _refusal(c, today, why):
    bs = c["bootstrap"]
    t = today.isoformat()
    fails = [d for d in bs.get("fail_dates") or [] if d != t] + [t]
    bs.update(last_error=why, error_at=t, tries=int(bs.get("tries") or 0) + 1, fail_dates=fails[-FAIL_KEEP:])
    if (today - timedelta(days=1)).isoformat() in fails:
        bs["skip_until"] = (today + timedelta(days=1)).isoformat()


def build_doc(c, uni, splits, dismissed, chain, fstore, valuation, now):
    """Кэш → monitor-spread@1. built_at меняется только при изменении чисел (рынок и бумаги), checked_at — каждым удачным
    проходом."""
    m = c["market"]
    last_day = _d(m.get("last_day"))
    mkt_w = [(_d(d), v, vol) for d, v, vol in m.get("weekly") or []]
    market = market_block(mkt_w)
    as_of = _week_close_day(mkt_w[-1][0], last_day).isoformat() if mkt_w else None
    by_key = {}
    for k, u in uni.items():
        e = c["secs"][k]
        base = {"company": u["company"], "held": u["held"], "queued_at": e.get("queued_at")}
        if not e.get("loaded"):
            rec = _empty_rec()
            st, reason = ("closed", "load_failed") if e.get("failed_at") else ("not_loaded", None)
        else:
            sp = splits.get(k) or []
            w = adjusted_weekly(e, sp, chain.get(k))
            fd = _factor_daily(fstore, k)
            daily_raw = fd if len(fd) >= EWMA_MIN + 1 else (e.get("daily") or fd)
            daily = [(_d(d), v / _split_factor(_d(d), sp)) for d, v in daily_raw if _d(d) and v]
            ds = e.get("divs_src") or {}
            ok = ds.get("status") == "ok"
            st, reason, rec = compute_one(k, w, e.get("divs") or [] if ok else [], ds.get("name") if ok else "absent",
                                          daily, mkt_w, sp,
                                          dismissed.get(k) or [], sigma_m=market["sigma_m"], as_of=_d(as_of),
                                          archive_div=archive_has_div(valuation, u["company"]),
                                          listing_date=u.get("listing_date"), chain=chain.get(k),
                                          div_prov=ds if ok else None)
        if reason:
            if e.get("reason") != reason:
                e.update(reason=reason, reason_at=now.astimezone(MSK).date().isoformat())
        else:
            e.pop("reason", None)
            e.pop("reason_at", None)
        by_key[k] = {"state": st, "reason": reason, "reason_at": e.get("reason_at") if reason else None, **base, **rec}
    bs = c["bootstrap"]
    loaded = sum(1 for k in uni if c["secs"][k].get("loaded"))
    failed = sum(1 for k in uni if not c["secs"][k].get("loaded") and c["secs"][k].get("failed_at"))
    boot = {"started": bs.get("started"), "deadline": bs.get("deadline"), "done": loaded + failed == len(uni),
            "loaded": loaded, "total": len(uni), "last_error": bs.get("last_error"), "error_at": bs.get("error_at"),
            "skip_until": bs.get("skip_until")}
    numbers = json.dumps({"market": market, "by_key": by_key, "as_of": as_of}, sort_keys=True, ensure_ascii=False)
    h = hashlib.sha256(numbers.encode("utf-8")).hexdigest()
    out = c["out"]
    if out.get("hash") != h or not out.get("built_at"):
        out.update(hash=h, built_at=_iso_now(now))
    return {"schema": SCHEMA, "built_at": out["built_at"], "checked_at": m.get("checked_at"), "as_of": as_of,
            "market_last_day": m.get("last_day"), "history_from": HISTORY_FROM, "horizon_years": HORIZON_YEARS,
            "method": METHOD, "bootstrap": boot, "market": market, "by_key": by_key}
