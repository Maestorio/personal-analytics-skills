"""Архив оценки «на дату» — нулевая версия (решение владельца по `docs/api-migration/valuation-model-research.md`).

Только сбор и хранение: мультипликаторов, перцентилей, флагов, показа и push здесь нет. Смысл — с первого дня копить свой
ряд «что было известно на дату» (значение, основание, дата публикации отчёта, когда увидели сами): прошлые снимки
источника не скачать, упущенное накопление не вернуть (исследование §1 п. 6, §5.1, §5.4).

База — SQLite `DATA/valuation.sqlite` (том hub-notify; в зеркало хранилища не синхронизируется; в Claude-Memory не пишется).
Схема с версией в таблице meta и миграциями только вперёд (MIGRATIONS); база новее кода — проход не пишет. Таблицы:
  fin_values     показатели страницы бумаги smart-lab «как опубликовано»: тикер, страница (y — годовые, q — квартальные),
                 стандарт (МСФО/РСБУ по заголовку страницы), поле (имя строки field="…"), подпись и единица, период
                 (2025 / 2026Q3 / LTM), дата отчёта (строка «Дата отчета» этого столбца), значение строкой (нормализовано)
                 и как на странице, вид (report — отчётность, market — от цены, только столбец LTM), адрес, seen_at /
                 last_seen_at. Повтор с тем же значением и датой отчёта строку не плодит (обновляется last_seen_at),
                 изменившееся — новая строка: история правок источника сохраняется. Строки IR-рейтинга сайта не пишутся.
  fin_pages      очередь страниц: (тикер, страница) → статус ok | no_data | not_found | refused | error | new, когда
                 проверяли, когда удачно, следующий срок, триггер «вышел отчёт», признак портфеля, признак outside
                 (страница заведена кнопкой «Загрузить данные» бумаги вне портфеля — в суточную очередь не входит, пока
                 компания не попала в рынок архива, портфель или план).
  source_state   отказы источника: с какого дня отказывает, сколько дней подряд, не раньше какого времени повтор.
  share_day      дневной срез акций ISS (доска TQBR): дата торгов, SECID, вид (SECTYPE: 1 — обыкновенная, 2 —
                 привилегированная, D — расписка), ISIN, рег. номер, уровень листинга, LEGALCLOSEPRICE, ISSUESIZE (на день
                 прохода), капитализация класса = цена × число (Decimal строкой), оборот, сделок.
  share_pairs    привилегированная → обыкновенная одного эмитента: тикер «обыкновенная + P» на той же доске и тот же код
                 эмитента в рег. номере; иначе пары нет (common NULL) — находка; ручная поправка — DATA/valuation-pairs.json
                 {"TRNFP": null} («обыкновенной на бирже нет» — принято) или {"XXXXP": "XXXX"}.
  bond_day       дневной срез облигаций ISS (TQCB, TQOB): дата (последняя сделка среза), SECID, цена, эффективная
                 доходность, дюрация (дни), G-спред и Z-спред (б.п.), к чему доходность (MATDATE / OFFER / …), оборот, сделок.
  bond_ref       справочник выпуска (тип, подтип, тип купона, валюта номинала, купон, листинг, погашение, оферта): новая
                 строка только при изменении.
  zcyc_day       кривая бескупонной доходности ОФЗ (КБД) на дату: 11 сроков 0,25–30 лет.
  iss_days       какие даты ISS уже сняты (shares / zcyc): done | closed (торгов не было) — повторно не запрашиваются.
  report_feed    таблица вышедших отчётов smart-lab (shares_fundamental3) — из кэша задачи reports (DATA/report-feed.json,
                 report_feed.py), своего запроса нет; новая строка с датой публикации не раньше прошлой удачной загрузки
                 страницы бумаги ставит её в очередь вне круга.
  runs           журнал проходов: запросы к источникам, новые строки, ошибки, итог.
  splits_auto    сплиты, найденные по дневной истории ISS (схема 2), и отметки «проверено, не найден».
  bond_rating_checks, bond_ratings, bond_rating_runs — кредитные рейтинги выпусков рынка со страниц биржи (схема 3):
                 очередь проверок по ISIN, строки рейтингов «как опубликовано» (повтор — last_seen_at, правка — новая
                 строка), журнал шагов. Пишет задача bond_ratings (valuation_ratings.py), читает valuation_bonds.

Нагрузка. smart-lab: пауза не меньше SL_PAUSE_SEC между своими запросами плюс общий затвор пауз сайта (monitor_job.FEED_GATE),
не больше SL_PAGES_PER_DAY страниц за сутки (считается по журналу проходов); пока в очереди есть страницы первичной
загрузки (status new) — SL_PAGES_PER_DAY_INITIAL и бюджет прохода BUDGET_SEC_INITIAL, сводка — initial_fill и pages_left.
Порядок очереди: вышел отчёт → бумаги портфеля
(ключи — тем же способом, что у факторной модели: prices_job.holdings + monitor_job.held) → первичная загрузка всего рынка
по алфавиту (обыкновенные TQBR и привилегированные без пары, страницы y и q) → контрольное перечитывание раз в
SL_RECHECK_DAYS дней. Отказ (401/402/403/429/451, перенаправление — на вход или платную выгрузку, заглушка вместо
страницы) не обходится: записывается, страницы источника в этом проходе больше не запрашиваются, повтор — не раньше
чем через SL_REFUSED_RETRY_H часов; отказ REFUSAL_FINDING_DAYS дней подряд — находка проверки. 404 — not_found, повтор
через SL_RECHECK_DAYS дней. ISS: массовые запросы (доска целиком; история по прошедшей дате страницами по 100 —
сегодняшняя неполна и снимается следующим проходом; срез облигаций — на день последней сделки), пауза ISS_PAUSE_SEC,
не больше ISS_MAX_REQ запросов за проход и ISS_MAX_DATES дат истории; недобранное — следующим проходом. Последним —
дозагрузка цен импульса 12-1 (backfill_prices): две даты (день отсчёта − 365 и − 30) из истории TQBR на дату, сдвиг назад до
торгового дня (не больше BACKFILL_STEPS), имеющаяся в share_day дата не запрашивается; строки — без числа акций и
капитализации (на ту дату неизвестны). Сплиты не корректируются — пометку «возможен сплит» ставит valuation_view.

Расписание — задача `valuation` notifier.jobs_tick (раз в сутки после закрытия, VALUATION_AT, повтор VALUATION_RETRY_AT)
под общим выключателем монитора («Настройки → Монитор» и JOBS_OFF=monitor, своя JOBS_OFF=valuation), под замком задач
сайта; сбой прохода пишется в журнал и не роняет остальные задачи.

Резервная копия: раз в BACKUP_EVERY_DAYS дней — `VACUUM INTO DATA/backup/valuation-ГГГГ-ММ-ДД.sqlite`, хранятся
BACKUP_KEEP последних; выгрузка всей базы в сжатый JSON-lines — export_jsonl (и `python3 valuation_archive.py export`).
Папка DATA/backup в конфигурации контейнеров — внешний том резервных копий (рядом с месячными архивами):
копии лежат вне тома контейнера.

Чтение для будущих заходов: value_as_of — последнее значение показателя, известное на дату D (дата отчёта и дата, когда
увидели сами, не позже D − lag_days; защита от заглядывания в будущее, исследование §5.4); company_cap — капитализация
эмитента на дату по всем классам.

Числа данных — строки и Decimal (JSON ISS читается с parse_float=Decimal); float в модуле запрещён (сторож — тест).
Только stdlib.
"""
from __future__ import annotations

import gzip
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import unescape
from pathlib import Path

import ru_trust


def _shared_dir():
    """Общие модули: в контейнере — `pdl/_shared-references/` (deploy.zsh), в репозитории — `../../../_shared-references`."""
    here = Path(__file__).resolve().parent
    for cand in (here / "pdl" / "_shared-references", here.parent.parent.parent / "_shared-references"):
        if (cand / "issuer_feed.py").is_file():
            return cand
    raise FileNotFoundError("valuation_archive: нет issuer_feed.py ни в pdl/_shared-references, ни в _shared-references/")


if str(_shared_dir()) not in sys.path:
    sys.path.insert(0, str(_shared_dir()))
import issuer_feed as IF  # noqa: E402 — User-Agent, «страница источника, а не заглушка», предел размера

MSK = timezone(timedelta(hours=3))
SCHEMA_VERSION = 4
DB = "valuation.sqlite"
PAIRS_FILE = "valuation-pairs.json"
REPORT_FEED_CACHE = "report-feed.json"          # кэш задачи reports (report_feed.CACHE)
BACKUP_DIR = "backup"
BACKUP_KEEP = 4
BACKUP_EVERY_DAYS = 7
EXPORT_SCHEMA = "valuation-export@1"

SOURCE_SL = "smart-lab"
SL_URL = IF.BASE + "/q/{ticker}/f/{page}/"
SL_PAGES = ("y", "q")
SL_PAUSE_SEC = 4
PROGRESS_EVERY = 50          # строка хода в журнал контейнера раз в столько страниц
SL_PAGES_PER_DAY = 30
# первичная загрузка рынка (решение владельца): пока в очереди есть страницы со статусом new — предел суток выше;
# не осталось — сам возвращается к SL_PAGES_PER_DAY (ручного переключателя нет). Пауза и общий затвор — те же.
SL_PAGES_PER_DAY_INITIAL = 120
SL_RECHECK_DAYS = 30            # контрольное перечитывание удачной страницы и повтор «страницы нет»
SL_ERROR_RETRY_DAYS = 1         # сеть, 5xx
SL_NO_DATA_RETRY_DAYS = 7       # страница пришла, таблица не разобралась
SL_REFUSED_RETRY_H = 24         # отказ источника — не раньше чем через сутки
REFUSED_CODES = frozenset({401, 402, 403, 429, 451})
REFUSAL_FINDING_DAYS = 3
REPORT_WAIT_DAYS = 7            # вышел отчёт, страница его не показывает — перечитывать ежедневно столько дней
ERRORS_STOP = 3                 # сетевых сбоев подряд — страницы в этом проходе больше не запрашиваются

ISS = "https://iss.moex.com/iss"
ISS_PAUSE_SEC = 1
ISS_MAX_REQ = 40
ISS_MAX_DATES = 5               # дат истории акций за проход
ISS_BACKFILL_DAYS = 3           # первый проход: столько календарных дней назад
ISS_CATCHUP_DAYS = 14           # пропуск проходов: догоняются даты не старше стольких дней
ISS_TIMEOUT = 60
ISS_PAGE = 100
SPLITS_REGISTRY = "Portfolio/known-splits.json"   # реестр сплитов владельца (known-splits@1): архив только читает
SPLIT_RATIO = Decimal(5)        # цена за год изменилась больше чем в 5 раз — возможен сплит
SPLIT_JUMP = Decimal(3)         # скачок закрытия к предыдущему торговому дню больше чем в 3 раза — день сплита
# Отношение цен близко к целому в пределах ±6 %: в день сплита цена, кроме дробления, движется как в обычный день — на
# проценты. Допуск шире бессмыслен: при скачке больше трёх раз любое отношение лежит не дальше 17 % от ближайшего целого,
# и проверка ничего не отсекает (25.11.2026). С ±6 % отношение 6,5 или 3,3 — «не найден», 9,8 — сплит 1:10.
SPLIT_INT_TOL = Decimal("0.06")
SPLIT_MAX_SECS = 3              # бумаг на автоопределение за проход
SPLIT_RECHECK_DAYS = 30         # повтор «проверено, не найден» — не чаще
SPLIT_DEDUP_DAYS = 5            # запись реестра на близкую дату (±5 дней) главнее автоматической
MOM_FROM_DAYS, MOM_TO_DAYS, MOM_TOL_DAYS = 365, 30, 7   # окна импульса (valuation_view берёт их отсюда)
BUDGET_SEC = 900
BUDGET_SEC_INITIAL = 1500       # первичная загрузка: 120 страниц × пауза 4 с ≈ 8–12 мин + ISS — в 900 с не укладывается
# цены для импульса 12-1 (решение владельца): архив копит share_day с 24.11.2026 — недостающие дни берутся из
# истории TQBR на дату. Цели — (день отсчёта − 365) и (день отсчёта − 30), где день отсчёта — последняя дата share_day
# (тот же, от которого считает импульс valuation_view); дата сдвигается назад до торгового дня, не больше BACKFILL_STEPS.
BACKFILL_BACK_DAYS = (365, 30)
BACKFILL_STEPS = 7
SHARE_TYPES = ("1", "2", "D")
BOND_BOARDS = ("TQCB", "TQOB")
URL_SHARES_REF = (ISS + "/engines/stock/markets/shares/boards/TQBR/securities.json?iss.meta=off&iss.only=securities"
                  "&securities.columns=SECID,BOARDID,SHORTNAME,ISIN,REGNUMBER,SECTYPE,LISTLEVEL,ISSUESIZE,CURRENCYID,STATUS")
URL_SHARES_HIST = (ISS + "/history/engines/stock/markets/shares/boards/TQBR/securities.json?iss.meta=off&date={day}"
                   "&start={start}&iss.only=history,history.cursor"
                   "&history.columns=TRADEDATE,SECID,LEGALCLOSEPRICE,VALUE,NUMTRADES")
URL_SECID_HIST = (ISS + "/history/engines/stock/markets/shares/boards/TQBR/securities/{secid}.json?iss.meta=off"
                  "&from={d_from}&till={d_to}&start={start}&iss.only=history,history.cursor"
                  "&history.columns=TRADEDATE,SECID,LEGALCLOSEPRICE,VALUE,NUMTRADES")
URL_BONDS = (ISS + "/engines/stock/markets/bonds/boards/{board}/securities.json?iss.meta=off"
             "&iss.only=securities,marketdata,marketdata_yields"
             "&securities.columns=SECID,ISIN,SHORTNAME,BONDTYPE,BONDSUBTYPE,COUPON_DETAILS,FACEUNIT,COUPONPERCENT,"
             "LISTLEVEL,MATDATE,OFFERDATE"
             "&marketdata.columns=SECID,VALTODAY,NUMTRADES,SYSTIME"
             "&marketdata_yields.columns=SECID,PRICE,EFFECTIVEYIELD,DURATION,GSPREADBP,ZSPREADBP,YIELDDATETYPE,YIELDDATE,"
             "TRADEMOMENT")
URL_ZCYC = ISS + "/engines/stock/zcyc.json?iss.meta=off&iss.only=yearyields&date={day}"

STALE_DAYS = 4                  # архив без новых строк дольше — находка
PAGES_BAD_MIN = 3               # страниц «пришла, не разобралась» — находка (или половина проверенных, от двух)
PAGES_BAD_SHARE = 10            # … и не меньше стольких процентов проверенных: при первичной загрузке (120 в сутки) единичные
                                # неразобранные страницы из сотен — не смена вёрстки
PAGES_WINDOW_DAYS = 30
CHECK_TARGET = "/tools/hub.html#settings=api"

# поля страницы, зависящие от цены: пишутся только в столбце LTM (текущее значение — для сверки с ISS)
_MARKET_RE = re.compile(r"^(common_share|pref_share|preferred_share|market_cap|ev|p_[a-z_]+|ev_[a-z_]+|div_yield\w*|"
                        r"fcf_yield|free_float)$")
_IR_RE = re.compile(r"^(irr|ir_\w+)$")          # «IR-рейтинг» сайта — субъективная оценка, в архив не идёт (§3.4)


# ─────────────────────────── мелочи ───────────────────────────
def now_iso(now=None):
    return (now or datetime.now(MSK)).astimezone(MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")


def _today(now):
    return now.astimezone(MSK).date()


def _dec(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).replace(" ", "").replace(" ", "").replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _sdec(v):
    """Число ответа ISS (int, Decimal, строка) → строка Decimal без потерь записи ответа или None."""
    if v is None or isinstance(v, bool) or v == "":
        return None
    d = _dec(v)
    return None if d is None else str(d)


def norm_value(raw):
    """Ячейка страницы («1 908», «-231.5», «6.5%», «3 853%») → нормализованная строка числа или None."""
    if raw is None:
        return None
    s = str(raw).replace(" ", " ").strip().rstrip("%").strip()
    s = re.sub(r"(?<=\d)\s+(?=\d)", "", s)
    if not re.fullmatch(r"-?\d+(?:[.,]\d+)?", s):
        return None
    d = _dec(s)
    return None if d is None else format(d, "f")


def _iso_ddmmyyyy(s):
    m = re.fullmatch(r"\s*(\d{2})\.(\d{2})\.(\d{4})\s*", str(s or ""))
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
    except ValueError:
        return None


def _day(v):
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _json(text):
    """JSON ответа ISS: дробные числа — Decimal (запись ответа без потерь)."""
    return json.loads(text, parse_float=Decimal)


# ─────────────────────────── база и миграции ───────────────────────────
MIGRATIONS = {
    1: [
        "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
        """CREATE TABLE fin_values (
            id INTEGER PRIMARY KEY, ticker TEXT NOT NULL, page TEXT NOT NULL, standard TEXT NOT NULL,
            field TEXT NOT NULL, label TEXT, unit TEXT, period TEXT NOT NULL, report_date TEXT,
            value TEXT, raw TEXT, kind TEXT NOT NULL, url TEXT, seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL)""",
        "CREATE INDEX fin_values_key ON fin_values (ticker, field, page, standard, period, seen_at)",
        """CREATE TABLE fin_pages (
            ticker TEXT NOT NULL, page TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', checked_at TEXT,
            ok_at TEXT, next_due TEXT, trigger INTEGER NOT NULL DEFAULT 0, held INTEGER NOT NULL DEFAULT 0,
            fails INTEGER NOT NULL DEFAULT 0, http INTEGER, last_error TEXT, standard TEXT, title TEXT,
            values_new INTEGER, last_report_date TEXT, PRIMARY KEY (ticker, page))""",
        """CREATE TABLE source_state (
            source TEXT PRIMARY KEY, refused_since TEXT, refused_days INTEGER NOT NULL DEFAULT 0, last_refusal_day TEXT,
            last_refusal TEXT, retry_after TEXT, last_ok_at TEXT)""",
        """CREATE TABLE share_day (
            date TEXT NOT NULL, secid TEXT NOT NULL, board TEXT, sectype TEXT, isin TEXT, regnumber TEXT,
            listlevel INTEGER, close TEXT, issuesize TEXT, cap TEXT, value TEXT, numtrades INTEGER, seen_at TEXT NOT NULL,
            PRIMARY KEY (date, secid))""",
        """CREATE TABLE share_pairs (
            pref TEXT PRIMARY KEY, common TEXT, issuer_code TEXT, method TEXT NOT NULL, seen_at TEXT NOT NULL,
            checked_at TEXT NOT NULL)""",
        """CREATE TABLE bond_day (
            date TEXT NOT NULL, secid TEXT NOT NULL, board TEXT, price TEXT, yield TEXT, duration INTEGER,
            gspread_bp TEXT, zspread_bp TEXT, yield_date_type TEXT, yield_date TEXT, trade_moment TEXT, value TEXT,
            numtrades INTEGER, seen_at TEXT NOT NULL, PRIMARY KEY (date, secid))""",
        """CREATE TABLE bond_ref (
            id INTEGER PRIMARY KEY, secid TEXT NOT NULL, board TEXT, isin TEXT, shortname TEXT, bondtype TEXT,
            bondsubtype TEXT, coupon_details TEXT, faceunit TEXT, couponpercent TEXT, listlevel INTEGER, matdate TEXT,
            offerdate TEXT, seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL)""",
        "CREATE INDEX bond_ref_secid ON bond_ref (secid, seen_at)",
        """CREATE TABLE zcyc_day (
            date TEXT NOT NULL, period TEXT NOT NULL, value TEXT, tradetime TEXT, seen_at TEXT NOT NULL,
            PRIMARY KEY (date, period))""",
        """CREATE TABLE iss_days (
            date TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, rows INTEGER, checked_at TEXT NOT NULL,
            PRIMARY KEY (date, kind))""",
        """CREATE TABLE report_feed (
            ticker TEXT NOT NULL, period TEXT NOT NULL, standard TEXT NOT NULL, published TEXT NOT NULL, doc_url TEXT,
            first_seen_at TEXT NOT NULL, PRIMARY KEY (ticker, period, standard, published))""",
        """CREATE TABLE runs (
            id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT, sl_requests INTEGER
            NOT NULL DEFAULT 0, iss_requests INTEGER NOT NULL DEFAULT 0, summary TEXT)""",
    ],
    # сплиты, найденные по истории цен биржи; method 'not_found' — отметка «проверено, не найден» (date и ratio пусты)
    2: [
        """CREATE TABLE splits_auto (
            id INTEGER PRIMARY KEY, secid TEXT NOT NULL, date TEXT, ratio TEXT, found_at TEXT NOT NULL, method TEXT NOT NULL)""",
        "CREATE INDEX splits_auto_secid ON splits_auto (secid, method, found_at)",
    ],
    # кредитные рейтинги рублёвых корпоративных выпусков рынка со страниц биржи (valuation_ratings.py): очередь проверок,
    # строки рейтингов «как опубликовано» с историей правок, журнал шагов сбора
    3: [
        """CREATE TABLE bond_rating_checks (
            isin TEXT PRIMARY KEY, secid TEXT, status TEXT NOT NULL DEFAULT 'new', checked_at TEXT, ok_at TEXT,
            next_due TEXT, http INTEGER, last_error TEXT, fails INTEGER NOT NULL DEFAULT 0,
            gone_n INTEGER NOT NULL DEFAULT 0, gone_first TEXT, gone_last TEXT)""",
        """CREATE TABLE bond_ratings (
            id INTEGER PRIMARY KEY, isin TEXT NOT NULL, level TEXT NOT NULL, agency TEXT NOT NULL, rating TEXT,
            scale TEXT, outlook TEXT, date TEXT, withdrawn INTEGER NOT NULL DEFAULT 0, url TEXT, seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL)""",
        "CREATE INDEX bond_ratings_isin ON bond_ratings (isin, last_seen_at)",
        """CREATE TABLE bond_rating_runs (
            id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT,
            requests INTEGER NOT NULL DEFAULT 0, summary TEXT)""",
    ],
    # страницы, заведённые разовой загрузкой бумаги вне портфеля (outside_load, кнопка): суточная очередь их не берёт,
    # пока компания не попала в рынок архива, портфель или план (решение владельца)
    4: [
        "ALTER TABLE fin_pages ADD COLUMN outside INTEGER NOT NULL DEFAULT 0",
    ],
}


class NewerSchema(Exception):
    """База записана более новой версией кода: проход не пишет, чтобы не испортить её."""


def schema_version(con):
    try:
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row and str(row[0]).isdigit() else 0


def migrate(con, migrations=None, now=None):
    """Миграции вперёд до последней версии; каждая — в своей транзакции вместе с отметкой версии. → версия."""
    migrations = MIGRATIONS if migrations is None else migrations
    top = max(migrations)
    cur = schema_version(con)
    if cur > top:
        raise NewerSchema(f"база версии {cur}, код знает до {top}")
    con.commit()
    level = con.isolation_level
    con.isolation_level = None                 # явная транзакция: DDL в sqlite3 иначе идёт вне транзакции и не откатывается
    try:
        for v in sorted(k for k in migrations if k > cur):
            con.execute("BEGIN")
            try:
                for sql in migrations[v]:
                    con.execute(sql)
                con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
                con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)", (str(v),))
                con.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('created_at', ?)", (now_iso(now),))
                con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (f"migrated_{v}", now_iso(now)))
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
    finally:
        con.isolation_level = level
    return schema_version(con)


def connect(data_dir, migrations=None, now=None):
    """Открыть (создать) базу и привести схему к последней версии."""
    p = Path(data_dir) / DB
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30)
    con.row_factory = sqlite3.Row
    migrate(con, migrations, now)
    return con


def open_ro(data_dir):
    """База только на чтение (проверка сайта) или None — её ещё нет."""
    p = Path(data_dir) / DB
    if not p.is_file():
        return None
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


# ─────────────────────────── страница бумаги smart-lab ───────────────────────────
_TABLE = re.compile(r'<table[^>]*class="[^"]*financials[^"]*"[^>]*>(.*?)</table>', re.S | re.I)
_TR = re.compile(r"<tr([^>]*)>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<td([^>]*)>(.*?)</td>", re.S | re.I)
_TH = re.compile(r"<th[^>]*>(.*?)</th>", re.S | re.I)
_FIELD = re.compile(r'field="([a-z_0-9]+)"')
_LABEL = re.compile(r"^(\d{4}(?:Q[1-4])?|LTM)(?![\w])")


def _txt(s):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_page(page):
    """HTML страницы показателей (годовой /f/y/ или квартальной /f/q/) → {title, standard, labels [«2021» | «2026Q3» |
    «LTM»], rows {field: [ячейка | None]}, heads {field: подпись}} или None: таблицы нет, шапка периодов не нашлась,
    строк нужной длины нет. Строки с другим числом ячеек пропускаются (не сдвигают периоды)."""
    m = _TABLE.search(page or "")
    if not m:
        return None
    body = m.group(1)
    labels, rows, heads = None, {}, {}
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
        heads[f.group(1)] = _txt(ths[0]) if ths else ""
    if not labels or not rows:
        return None
    t = (title or "").upper()
    standard = "РСБУ" if "РСБУ" in t else "МСФО"
    return {"title": title, "standard": standard, "labels": labels, "rows": rows, "heads": heads}


def split_head(head):
    """«Выручка , млрд руб» → («Выручка», «млрд руб»); «P/E» → («P/E», «»)."""
    h = (head or "").strip()
    if "," in h:
        a, b = h.rsplit(",", 1)
        return a.strip(), b.strip()
    return h, ""


def field_kind(field):
    if _IR_RE.match(field):
        return None
    if _MARKET_RE.match(field):
        return "market"
    return "report"


def store_page(con, ticker, page, url, parsed, seen_at):
    """Разбор страницы → строки fin_values. Повтор (то же значение и та же дата отчёта, что у последней строки ключа) —
    только last_seen_at; иначе новая строка. → (новых, повторов, последняя дата отчёта)."""
    labels, rows, heads = parsed["labels"], parsed["rows"], parsed["heads"]
    std = parsed["standard"]
    dates = [_iso_ddmmyyyy(x) for x in (rows.get("date") or [None] * len(labels))]
    new = same = 0
    for field, vals in rows.items():
        if field == "date":
            continue
        kind = field_kind(field)
        if kind is None:
            continue
        label, unit = split_head(heads.get(field))
        for i, raw in enumerate(vals):
            if raw is None:
                continue
            period = labels[i]
            if kind == "market" and period != "LTM":
                continue
            rd = dates[i] if i < len(dates) else None
            last = con.execute("SELECT id, raw, report_date FROM fin_values WHERE ticker=? AND page=? AND standard=? AND "
                               "field=? AND period=? ORDER BY seen_at DESC, id DESC LIMIT 1",
                               (ticker, page, std, field, period)).fetchone()
            if last is not None and last["raw"] == raw and last["report_date"] == rd:
                con.execute("UPDATE fin_values SET last_seen_at=? WHERE id=?", (seen_at, last["id"]))
                same += 1
                continue
            con.execute("INSERT INTO fin_values (ticker, page, standard, field, label, unit, period, report_date, value, "
                        "raw, kind, url, seen_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (ticker, page, std, field, label, unit, period, rd, norm_value(raw), raw, kind, url, seen_at,
                         seen_at))
            new += 1
    return new, same, max((d for d in dates if d), default=None)


# ─────────────────────────── загрузка smart-lab ───────────────────────────
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):     # перенаправление не выполняется: 3xx приходит кодом (вход, платная выгрузка)
        return None


def http_get(url, timeout=IF.TIMEOUT):
    """GET страницы обычным браузерным User-Agent без перехода по перенаправлению → (HTTP-код, текст). Сеть — исключение."""
    rq = urllib.request.Request(url, headers={"User-Agent": IF.USER_AGENT, "Accept": "text/html",
                                              "Accept-Language": "ru-RU,ru;q=0.9"})
    op = urllib.request.build_opener(_NoRedirect)
    try:
        with op.open(rq, timeout=timeout) as r:
            raw = r.read(IF.MAX_BYTES + 1)
            if len(raw) > IF.MAX_BYTES:
                raise IF.Unavailable(f"страница больше {IF.MAX_BYTES // 1048576} МБ")
            return r.status, raw.decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, ""


def classify(code, text):
    """(HTTP-код, текст) → ok | not_found | refused | error. Заглушка защиты вместо страницы — отказ."""
    if code == 200:
        return "ok" if IF.is_source_page(text) else "refused"
    if code in (404, 410):
        return "not_found"
    if code in REFUSED_CODES or 300 <= code < 400:
        return "refused"
    return "error"


class Pacer:
    """Пауза между своими запросами (не меньше pause секунд) и общий затвор сайта gate (PaceGate) перед каждым."""

    def __init__(self, pause, gate=None, sleep=time.sleep, clock=time.monotonic):
        self.pause, self.gate, self.sleep, self.clock = pause, gate, sleep, clock
        self.last = None

    def wait(self):
        if self.last is not None:
            left = self.last + self.pause - self.clock()
            if left > 0:
                self.sleep(left)
        if self.gate is not None:
            self.gate.wait()
        self.last = self.clock()


def sl_requests_today(con, today):
    row = con.execute("SELECT COALESCE(SUM(sl_requests), 0) FROM runs WHERE substr(started_at, 1, 10) = ?",
                      (today.isoformat(),)).fetchone()
    return int(row[0] or 0)


def _source(con, name):
    row = con.execute("SELECT * FROM source_state WHERE source=?", (name,)).fetchone()
    if row is None:
        con.execute("INSERT INTO source_state (source) VALUES (?)", (name,))
        row = con.execute("SELECT * FROM source_state WHERE source=?", (name,)).fetchone()
    return row


def note_refusal(con, name, now, why):
    """Отказ источника: считается день подряд (вчера тоже был отказ без удачи — +1), повтор не раньше суток."""
    st = _source(con, name)
    today = _today(now)
    last = st["last_refusal_day"]
    if last == today.isoformat():
        days = st["refused_days"] or 1
    elif last == (today - timedelta(days=1)).isoformat() and st["refused_since"]:
        days = (st["refused_days"] or 0) + 1
    else:
        days = 1
    since = st["refused_since"] if days > 1 and st["refused_since"] else today.isoformat()
    con.execute("UPDATE source_state SET refused_since=?, refused_days=?, last_refusal_day=?, last_refusal=?, "
                "retry_after=? WHERE source=?",
                (since, days, today.isoformat(), str(why)[:300],
                 now_iso(now + timedelta(hours=SL_REFUSED_RETRY_H)), name))


def note_source_ok(con, name, now):
    _source(con, name)
    con.execute("UPDATE source_state SET refused_since=NULL, refused_days=0, retry_after=NULL, last_ok_at=? "
                "WHERE source=?", (now_iso(now), name))


def source_blocked(con, name, now):
    st = _source(con, name)
    return bool(st["retry_after"]) and st["retry_after"] > now_iso(now)


# ─────────────────────────── очередь страниц ───────────────────────────
def universe(ref, pairs):
    """Компании для страниц smart-lab: обыкновенные и расписки TQBR, привилегированные без пары (своим тикером)."""
    out = set()
    for sid, r in ref.items():
        if r.get("sectype") in ("1", "D"):
            out.add(sid)
        elif r.get("sectype") == "2" and not pairs.get(sid):
            out.add(sid)
    return sorted(out)


def company_of(key, pairs):
    """Ключ бумаги портфеля (SBERP) → тикер страницы компании (SBER)."""
    k = str(key or "").strip().upper()
    return pairs.get(k) or k


def sync_queue(con, tickers, held, planned=()):
    """Новые компании — в очередь (обе страницы, статус new); признак портфеля — по held. Ушедшие не удаляются. Компания
    рынка, портфеля или плана (planned — плановая доля > 0) снимает признак outside страниц, заведённых кнопкой: с этого
    дня они в суточной очереди."""
    for t in tickers:
        for p in SL_PAGES:
            con.execute("INSERT OR IGNORE INTO fin_pages (ticker, page) VALUES (?, ?)", (t, p))
        con.execute("UPDATE fin_pages SET outside=0 WHERE ticker=? AND outside=1", (t,))
    con.execute("UPDATE fin_pages SET held=0 WHERE held=1")
    for t in held:
        for p in SL_PAGES:
            con.execute("INSERT OR IGNORE INTO fin_pages (ticker, page) VALUES (?, ?)", (t, p))
        con.execute("UPDATE fin_pages SET held=1, outside=0 WHERE ticker=?", (t,))
    for t in planned:
        con.execute("UPDATE fin_pages SET outside=0 WHERE ticker=? AND outside=1", (t,))


def apply_reports(con, rows, now):
    """Строки таблицы вышедших отчётов → report_feed; новая строка МСФО (или без стандарта) с датой публикации не раньше
    даты прошлой удачной загрузки страницы бумаги — триггер (страница вне круга). → число новых строк."""
    n = 0
    seen = now_iso(now)
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("ticker") or not r.get("published"):
            continue
        t, std, pub = str(r["ticker"]).upper(), str(r.get("standard") or ""), str(r["published"])[:10]
        cur = con.execute("INSERT OR IGNORE INTO report_feed (ticker, period, standard, published, doc_url, first_seen_at) "
                          "VALUES (?,?,?,?,?,?)", (t, str(r.get("period") or ""), std, pub, r.get("doc_url"), seen))
        if cur.rowcount != 1:
            continue
        n += 1
        if std in ("", "МСФО"):
            con.execute("UPDATE fin_pages SET trigger=1 WHERE ticker=? AND ok_at IS NOT NULL AND substr(ok_at,1,10) <= ?",
                        (t, pub))
    return n


def pending_report(con, ticker, today):
    """Дата публикации свежего отчёта МСФО (не старше REPORT_WAIT_DAYS дней) из таблицы отчётов или None."""
    row = con.execute("SELECT MAX(published) FROM report_feed WHERE ticker=? AND standard IN ('', 'МСФО') AND published >= ?",
                      (ticker, (today - timedelta(days=REPORT_WAIT_DAYS)).isoformat())).fetchone()
    return row[0] if row and row[0] else None


def due_pages(con, now, limit):
    """Страницы к загрузке по порядку: вышел отчёт → портфель (новые) → портфель (срок перечитывания) → первичная
    загрузка рынка по алфавиту → остальные по сроку. Годовая страница компании — раньше квартальной. Страницы, заведённые
    кнопкой бумаги вне портфеля (outside=1), не берутся."""
    if limit <= 0:
        return []
    q = ("SELECT ticker, page FROM fin_pages WHERE outside=0 AND (trigger=1 OR status='new' OR next_due IS NULL "
         "OR next_due <= ?) "
         "ORDER BY CASE WHEN trigger=1 THEN 0 WHEN status='new' AND held=1 THEN 1 WHEN held=1 THEN 2 "
         "WHEN status='new' THEN 3 ELSE 4 END, COALESCE(next_due, '') ASC, ticker ASC, page DESC LIMIT ?")
    return [(r["ticker"], r["page"]) for r in con.execute(q, (now_iso(now), limit))]


def initial_fill(con):
    """Идёт ли первичная загрузка: в очереди есть страницы, ни разу не запрошенные (status new)."""
    return con.execute("SELECT 1 FROM fin_pages WHERE status='new' AND outside=0 LIMIT 1").fetchone() is not None


def _next_due(now, days=None, hours=None):
    return now_iso(now + timedelta(days=days or 0, hours=hours or 0))


def fetch_pages(con, run_id, now, getter, pacer, limit, clock, deadline, stats):
    """Загрузка страниц очереди в пределах limit. Отказ — стоп источника до конца прохода (не обходится); ERRORS_STOP
    сетевых сбоев подряд — тоже стоп (сеть сервера закрыта — не тратить суточный предел)."""
    today, errs_row, made = _today(now), 0, 0
    if limit <= 0:
        return
    for ticker, page in due_pages(con, now, 2 * limit + 10):      # квартальные без годовой пропускаются без запроса
        if made >= limit:
            break
        if clock() > deadline:
            stats["stopped"] = "время прохода"
            break
        row = con.execute("SELECT status FROM fin_pages WHERE ticker=? AND page=?", (ticker, page)).fetchone()
        y = con.execute("SELECT status FROM fin_pages WHERE ticker=? AND page='y'", (ticker,)).fetchone()
        if page == "q" and row["status"] == "new" and y is not None and y["status"] == "not_found":
            con.execute("UPDATE fin_pages SET status='not_found', checked_at=?, next_due=? WHERE ticker=? AND page='q'",
                        (now_iso(now), _next_due(now, SL_RECHECK_DAYS), ticker))
            con.commit()
            continue
        made += 1
        if made % PROGRESS_EVERY == 0:        # длинная первичная загрузка идёт полчаса без единой строки — видно, где она
            print(f"valuation: загружено страниц {made} из {limit} (предел прохода)", flush=True)
        st = fetch_page(con, run_id, now, getter, pacer, ticker, page, stats)
        if st == "refused":
            break
        errs_row = errs_row + 1 if st == "error" else 0
        con.commit()
        if errs_row >= ERRORS_STOP:
            stats["stopped"] = f"{ERRORS_STOP} сбоя сети подряд"
            break


def fetch_page(con, run_id, now, getter, pacer, ticker, page, stats):
    """Одна страница smart-lab (ticker, page) → статус ok | not_found | refused | error | no_data; запись в fin_pages /
    fin_values, счёт запроса в runs (run_id) и stats. Отказ источника — note_refusal (повтор не раньше суток, не обходится).
    Общая часть fetch_pages и разовой загрузки одной бумаги (outside_load)."""
    today = _today(now)
    url = SL_URL.format(ticker=ticker, page=page)
    pacer.wait()
    stats["sl_requests"] = stats.get("sl_requests", 0) + 1
    con.execute("UPDATE runs SET sl_requests=sl_requests+1 WHERE id=?", (run_id,))
    try:
        code, text = getter(url)
        st = classify(code, text)
    except Exception as e:  # noqa: BLE001 — сеть, таймаут, размер: страница — ошибка, проход идёт
        code, text, st = None, "", "error"
        err = f"{type(e).__name__}: {e}"[:300]
    else:
        err = None if st == "ok" else f"HTTP {code}" + (" — не страница источника" if code == 200 else "")
    ts = now_iso(now)
    if st == "refused":
        note_refusal(con, SOURCE_SL, now, f"{url}: {err}")
        con.execute("UPDATE fin_pages SET checked_at=?, http=?, last_error=?, fails=fails+1, next_due=? "
                    "WHERE ticker=? AND page=?", (ts, code, err, _next_due(now, hours=SL_REFUSED_RETRY_H),
                                                  ticker, page))
        con.commit()
        stats["refused"] = err
        return st
    if st == "ok":
        parsed = parse_page(text)
        note_source_ok(con, SOURCE_SL, now)
        if parsed is None:
            con.execute("UPDATE fin_pages SET status='no_data', checked_at=?, http=?, last_error=?, fails=fails+1, "
                        "next_due=?, trigger=0 WHERE ticker=? AND page=?",
                        (ts, code, "таблица показателей не разобралась", _next_due(now, SL_NO_DATA_RETRY_DAYS),
                         ticker, page))
            stats["no_data"] = stats.get("no_data", 0) + 1
            st = "no_data"
        else:
            new, same, last_rd = store_page(con, ticker, page, url, parsed, ts)
            pub = pending_report(con, ticker, today)
            # вышел отчёт, а страница его ещё не показывает — перечитать завтра, а не через 30 дней
            wait = pub is not None and (last_rd is None or last_rd < pub)
            con.execute("UPDATE fin_pages SET status='ok', checked_at=?, ok_at=?, http=?, last_error=NULL, fails=0, "
                        "next_due=?, trigger=0, standard=?, title=?, values_new=?, last_report_date=? "
                        "WHERE ticker=? AND page=?",
                        (ts, ts, code, _next_due(now, 1 if wait else SL_RECHECK_DAYS), parsed["standard"],
                         parsed["title"], new, last_rd, ticker, page))
            stats["pages_ok"] = stats.get("pages_ok", 0) + 1
            stats["values_new"] = stats.get("values_new", 0) + new
    elif st == "not_found":
        con.execute("UPDATE fin_pages SET status='not_found', checked_at=?, http=?, last_error=?, next_due=?, "
                    "trigger=0 WHERE ticker=? AND page=?", (ts, code, err, _next_due(now, SL_RECHECK_DAYS),
                                                             ticker, page))
        stats["not_found"] = stats.get("not_found", 0) + 1
    else:
        con.execute("UPDATE fin_pages SET status=CASE WHEN status='ok' THEN 'ok' ELSE 'error' END, checked_at=?, "
                    "http=?, last_error=?, fails=fails+1, next_due=? WHERE ticker=? AND page=?",
                    (ts, code, err, _next_due(now, SL_ERROR_RETRY_DAYS), ticker, page))
        stats.setdefault("errors", []).append(f"{ticker}/{page}: {err}")
    con.commit()
    return st


# ─────────────────────────── ISS ───────────────────────────
def iss_get(url):
    """GET JSON ISS → текст (сеть — исключение). Корень Минцифры — только для узлов ISS (ru_trust)."""
    rq = urllib.request.Request(url, headers={"User-Agent": IF.USER_AGENT, "Accept": "application/json"})
    with ru_trust.urlopen(rq, ISS_TIMEOUT) as r:
        return r.read(IF.MAX_BYTES).decode("utf-8", errors="replace")


class LimitReached(Exception):
    pass


class IssBudget:
    def __init__(self, fetch, max_req, pacer, clock, deadline):
        self.fetch, self.max_req, self.pacer, self.clock, self.deadline = fetch, max_req, pacer, clock, deadline
        self.n = 0

    def get(self, url):
        if self.n >= self.max_req or self.clock() > self.deadline:
            raise LimitReached(f"предел {self.max_req} запросов ISS за проход")
        self.pacer.wait()
        self.n += 1
        return self.fetch(url)


def _block(doc, name, required=True):
    b = doc.get(name) if isinstance(doc, dict) else None
    if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
        if required:
            raise ValueError(f"ответ ISS без блока {name} (columns/data)")
        return []
    return [dict(zip(b["columns"], r)) for r in b["data"] if isinstance(r, list)]


def parse_shares_ref(text):
    """Доска TQBR → {SECID: {sectype, isin, regnumber, listlevel, issuesize, shortname}} (только акции и расписки)."""
    out = {}
    for r in _block(_json(text), "securities"):
        sid, st = r.get("SECID"), str(r.get("SECTYPE") or "")
        if not isinstance(sid, str) or st not in SHARE_TYPES:
            continue
        out[sid] = {"sectype": st, "isin": r.get("ISIN"), "regnumber": r.get("REGNUMBER"),
                    "listlevel": r.get("LISTLEVEL"), "issuesize": _sdec(r.get("ISSUESIZE")), "shortname": r.get("SHORTNAME"),
                    "board": r.get("BOARDID") or "TQBR"}
    return out


def issuer_code(regnumber):
    """Код эмитента из рег. номера: «1-01-00013-A» → «00013-A»; «10301481B» (банки) → «01481B»; иначе None."""
    rn = str(regnumber or "").strip()
    if not rn:
        return None
    if "-" in rn:
        parts = rn.split("-", 2)
        return parts[2] if len(parts) == 3 else None
    return rn[3:] if len(rn) > 4 else None


# привилегированные, у которых обыкновенной в TQBR нет (проверка 25.11.2026; решение владельца — «пары нет», без находки);
# файл тома перекрывает: появится обыкновенная — {"ТИКЕР": "ОБЫКНОВЕННАЯ"}
NO_COMMON = ("BISVP", "HIMCP", "KRKOP", "OMZZP", "TRNFP")


def load_manual_pairs(data_dir):
    out = {k: None for k in NO_COMMON}
    try:
        d = json.loads((Path(data_dir) / PAIRS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(d, dict):
        out.update({str(k).upper(): (str(v).upper() if v else None) for k, v in d.items()})
    return out


def pair_shares(ref, manual=None):
    """Пары «привилегированная → обыкновенная»: ручная поправка; иначе тикер обыкновенной = тикер без последней P на той
    же доске и тот же код эмитента в рег. номере. Не сошлось — пары нет. → {pref: (common | None, код, способ)}."""
    manual = manual or {}
    out = {}
    for sid, r in ref.items():
        if r["sectype"] != "2":
            continue
        code = issuer_code(r.get("regnumber"))
        if sid in manual:
            out[sid] = (manual[sid], code, "manual")
            continue
        base = sid[:-1] if sid.endswith("P") else None
        c = ref.get(base) if base else None
        if c and c["sectype"] == "1" and code and issuer_code(c.get("regnumber")) == code:
            out[sid] = (base, code, "ticker+regnumber")
        else:
            out[sid] = (None, code, "none")
    return out


def store_pairs(con, pairs, now):
    ts = now_iso(now)
    for pref, (common, code, method) in pairs.items():
        cur = con.execute("SELECT common, method FROM share_pairs WHERE pref=?", (pref,)).fetchone()
        if cur is None or cur["common"] != common or cur["method"] != method:
            con.execute("INSERT OR REPLACE INTO share_pairs (pref, common, issuer_code, method, seen_at, checked_at) "
                        "VALUES (?,?,?,?,?,?)", (pref, common, code, method, ts, ts))
        else:
            con.execute("UPDATE share_pairs SET checked_at=? WHERE pref=?", (ts, pref))


def parse_history(text):
    """История TQBR на дату → (строки [{date, secid, close, value, numtrades}], всего строк по курсору | None)."""
    doc = _json(text)
    rows = []
    for r in _block(doc, "history"):
        d, sid = str(r.get("TRADEDATE") or "")[:10], r.get("SECID")
        if not isinstance(sid, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            continue
        rows.append({"date": d, "secid": sid, "close": _sdec(r.get("LEGALCLOSEPRICE")), "value": _sdec(r.get("VALUE")),
                     "numtrades": r.get("NUMTRADES") if isinstance(r.get("NUMTRADES"), int) else None})
    cur = _block(doc, "history.cursor", required=False)
    total = cur[0].get("TOTAL") if cur and isinstance(cur[0].get("TOTAL"), int) else None
    return rows, total


def store_shares(con, rows, ref, now):
    """Строки истории → share_day (только акции и расписки из справочника доски; повтор даты и бумаги — не пишется).
    Капитализация класса = LEGALCLOSEPRICE × ISSUESIZE. → новых строк."""
    ts, n = now_iso(now), 0
    for r in rows:
        info = ref.get(r["secid"])
        if info is None:
            continue
        close, size = _dec(r["close"]), _dec(info.get("issuesize"))
        cap = format((close * size).quantize(Decimal(1)), "f") if close and size and close > 0 and size > 0 else None
        cur = con.execute("INSERT OR IGNORE INTO share_day (date, secid, board, sectype, isin, regnumber, listlevel, close, "
                          "issuesize, cap, value, numtrades, seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (r["date"], r["secid"], info.get("board"), info["sectype"], info.get("isin"),
                           info.get("regnumber"), info.get("listlevel"), r["close"], info.get("issuesize"), cap,
                           r["value"], r["numtrades"], ts))
        n += cur.rowcount
    return n


def store_shares_back(con, rows, ref, now):
    """Дозагрузка прошлой даты из истории TQBR → share_day тем же форматом строк, но только тем, что знает история:
    дата, бумага, закрытие, оборот, сделок; вид, ISIN, рег. номер и доска — из справочника дня прохода (не меняются).
    Уровень листинга, число акций и капитализация на ту дату неизвестны — NULL (число акций дня прохода к цене годичной
    давности не прикладывается). Повтор даты и бумаги не пишется. → новых строк."""
    ts, n = now_iso(now), 0
    for r in rows:
        info = ref.get(r["secid"])
        if info is None:
            continue
        n += con.execute("INSERT OR IGNORE INTO share_day (date, secid, board, sectype, isin, regnumber, listlevel, close, "
                         "issuesize, cap, value, numtrades, seen_at) VALUES (?,?,?,?,?,?,NULL,?,NULL,NULL,?,?,?)",
                         (r["date"], r["secid"], info.get("board"), info["sectype"], info.get("isin"), info.get("regnumber"),
                          r["close"], r["value"], r["numtrades"], ts)).rowcount
    return n


def backfill_targets(con, today):
    """Целевые даты дозагрузки цен импульса: день отсчёта (последняя дата share_day не позже вчера; ряда нет — вчера)
    минус BACKFILL_BACK_DAYS. → [date]."""
    row = con.execute("SELECT MAX(date) FROM share_day WHERE date < ?", (today.isoformat(),)).fetchone()
    ref = _day(row[0]) if row and row[0] else today - timedelta(days=1)
    return [ref - timedelta(days=k) for k in BACKFILL_BACK_DAYS]


def _fetch_history(budget, d):
    rows, start = [], 0
    while True:
        page, total = parse_history(budget.get(URL_SHARES_HIST.format(day=d.isoformat(), start=start)))
        rows += page
        start += ISS_PAGE
        if not page or len(page) < ISS_PAGE or (total is not None and start >= total):
            return rows


def backfill_prices(con, budget, ref, now, today, stats):
    """Дозагрузка цен для импульса: для каждой цели — назад до торгового дня (не больше BACKFILL_STEPS сдвигов). Дата, уже
    лежащая в share_day, не запрашивается; пустой ответ — дата помечается closed (kind shares_back) и не повторяется.
    Предел запросов ISS — LimitReached наружу: недобранное — следующим проходом."""
    for target in backfill_targets(con, today):
        for i in range(BACKFILL_STEPS + 1):
            d = target - timedelta(days=i)
            if con.execute("SELECT 1 FROM share_day WHERE date=? LIMIT 1", (d.isoformat(),)).fetchone():
                break
            if con.execute("SELECT 1 FROM iss_days WHERE date=? AND status='closed' AND kind IN ('shares','shares_back')",
                           (d.isoformat(),)).fetchone():
                continue
            rows = _fetch_history(budget, d)
            stats["backfill_rows"] = stats.get("backfill_rows", 0) + store_shares_back(con, rows, ref, now)
            _mark_day(con, d, "shares_back", "done" if rows else "closed", len(rows), now)
            con.commit()
            if rows:
                stats.setdefault("backfill_days", []).append(d.isoformat())
                break


# ─────────────────────────── сплиты: реестр владельца и автоопределение ───────────────────────────
def load_registry(root):
    """Реестр владельца Portfolio/known-splits.json → {тикер: [{date, ratio, source:'registry'}]}. Нет файла, битый файл,
    битая запись — пусто / запись пропущена (архив реестр только читает)."""
    if root is None:
        return {}
    try:
        doc = json.loads((Path(root) / SPLITS_REGISTRY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for e in (doc.get("splits") if isinstance(doc, dict) else None) or []:
        try:
            tk, d, r = str(e["ticker"]).strip(), _day(e["date"]), Decimal(str(e["ratio"]))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
        if tk and r.is_finite() and r > 0 and r != 1:
            out.setdefault(tk, []).append({"date": d, "ratio": r, "source": "registry"})
    return out


def load_auto(con):
    """Найденные автоматически сплиты → {secid: [{date, ratio, source:'auto'}]}; нет таблицы — пусто."""
    try:
        rows = con.execute("SELECT secid, date, ratio FROM splits_auto WHERE method != 'not_found' AND date IS NOT NULL "
                           "AND ratio IS NOT NULL ORDER BY secid, date").fetchall()
    except sqlite3.OperationalError:
        return {}
    out = {}
    for r in rows:
        try:
            out.setdefault(r[0], []).append({"date": _day(r[1]), "ratio": Decimal(r[2]), "source": "auto"})
        except (ValueError, InvalidOperation):
            continue
    return out


def load_splits(con, root):
    """Все сплиты бумаг: реестр владельца ∪ автоматические; автоматическая запись на дату в ±SPLIT_DEDUP_DAYS от записи
    реестра той же бумаги отбрасывается (реестр главнее, второй раз не применяется). → {secid: [записи по дате]}."""
    reg, auto = load_registry(root), load_auto(con)
    out = {k: list(v) for k, v in reg.items()}
    for k, v in auto.items():
        for a in v:
            if not any(abs((a["date"] - g["date"]).days) <= SPLIT_DEDUP_DAYS for g in reg.get(k, [])):
                out.setdefault(k, []).append(a)
    return {k: sorted(v, key=lambda x: x["date"]) for k, v in out.items()}


def split_factor(entries, d_from, d_to):
    """Произведение ratio сплитов с датой в полуинтервале (d_from, d_to] → (множитель, [применённые записи])."""
    k, ap = Decimal(1), []
    for e in entries or ():
        if _day(d_from) < e["date"] <= _day(d_to):
            k *= e["ratio"]
            ap.append(e)
    return k, ap


def _close_near(con, secid, day):
    r = con.execute("SELECT date, close FROM share_day WHERE secid=? AND date <= ? AND close IS NOT NULL ORDER BY date DESC "
                    "LIMIT 1", (secid, day.isoformat())).fetchone()
    px = _dec(r[1]) if r else None
    return (r[0], px) if px else (None, None)


def split_suspects(con, today, splits):
    """Бумаги, у которых цена «год назад» и «месяц назад» / последняя расходятся больше чем в SPLIT_RATIO раз ПОСЛЕ поправки
    на известные сплиты (реестр и найденные). Окна — как у импульса. → [(secid, from_date, as_of)] по тикеру."""
    row = con.execute("SELECT MAX(date) FROM share_day WHERE date <= ?", (today.isoformat(),)).fetchone()
    if not row or not row[0]:
        return []
    d = _day(row[0])
    out = []
    for (secid,) in con.execute("SELECT DISTINCT secid FROM share_day ORDER BY secid").fetchall():
        t_date, t_px = _close_near(con, secid, d - timedelta(days=MOM_TO_DAYS))
        f_date, f_px = _close_near(con, secid, d - timedelta(days=MOM_FROM_DAYS))
        l_date, l_px = _close_near(con, secid, d)
        if not (t_date and f_date and (d - timedelta(days=MOM_TO_DAYS) - _day(t_date)).days <= MOM_TOL_DAYS
                and (d - timedelta(days=MOM_FROM_DAYS) - _day(f_date)).days <= MOM_TOL_DAYS):
            continue
        for px, upto in ((t_px, t_date), (l_px, l_date)):
            fa = f_px / split_factor(splits.get(secid), f_date, upto)[0]
            if px and fa and (px / fa > SPLIT_RATIO or fa / px > SPLIT_RATIO):
                out.append((secid, _day(f_date), d))
                break
    return out


def find_split_day(rows):
    """Дневная история [{date, close}] → (дата, ratio) или None. Нужен ровно один скачок закрытия к предыдущему торговому
    дню больше чем в SPLIT_JUMP раз, а отношение цен — близко к целому n (прямой сплит, ratio = n) или к 1/n (обратный,
    ratio = 1/n) в пределах SPLIT_INT_TOL; дата — первый день новой цены."""
    rs = sorted((r for r in rows if r.get("close")), key=lambda r: r["date"])
    jumps = []
    for a, b in zip(rs, rs[1:]):
        pa, pb = _dec(a["close"]), _dec(b["close"])
        if not pa or not pb or pa <= 0 or pb <= 0:
            continue
        if pa / pb > SPLIT_JUMP or pb / pa > SPLIT_JUMP:
            jumps.append((b["date"], pa, pb))
    if len(jumps) != 1:
        return None
    d, pa, pb = jumps[0]
    x = pa / pb if pa > pb else pb / pa
    n = int(x.to_integral_value())
    if n < 2 or abs(x / n - 1) > SPLIT_INT_TOL:
        return None
    return d, (Decimal(n) if pa > pb else (Decimal(1) / n).quantize(Decimal("0.00000001")))


def _fetch_secid_history(budget, secid, d_from, d_to):
    rows, start = [], 0
    while True:
        page, total = parse_history(budget.get(URL_SECID_HIST.format(secid=secid, d_from=d_from.isoformat(),
                                                                     d_to=d_to.isoformat(), start=start)))
        rows += page
        start += ISS_PAGE
        if not page or len(page) < ISS_PAGE or (total is not None and start >= total):
            return rows


def detect_splits(con, budget, now, today, stats, root=None):
    """Автоопределение сплитов подозрительных бумаг: не больше SPLIT_MAX_SECS бумаг за проход (остальные — следующим); у
    каждой — дневная история ISS за год. Найден ровно один скачок с целым отношением — строка splits_auto (method
    iss-history); иначе отметка not_found, повтор не раньше SPLIT_RECHECK_DAYS. Запросы идут в общий предел ISS_MAX_REQ;
    предел — LimitReached наружу (записанное остаётся, недобранное — следующим проходом)."""
    cutoff = (now - timedelta(days=SPLIT_RECHECK_DAYS)).astimezone(MSK).strftime("%Y-%m-%dT%H:%M:%S")
    todo = []
    for secid, f_date, as_of in split_suspects(con, today, load_splits(con, root)):
        mark = con.execute("SELECT 1 FROM splits_auto WHERE secid=? AND method='not_found' AND found_at > ? LIMIT 1",
                           (secid, cutoff)).fetchone()
        if not mark:
            todo.append((secid, f_date, as_of))
    for secid, f_date, as_of in todo[:SPLIT_MAX_SECS]:
        rows = _fetch_secid_history(budget, secid, f_date, as_of)
        hit = find_split_day(rows)
        if hit:
            con.execute("INSERT INTO splits_auto (secid, date, ratio, found_at, method) VALUES (?,?,?,?,'iss-history')",
                        (secid, hit[0], format(hit[1], "f"), now_iso(now)))
            stats.setdefault("splits_found", []).append(f"{secid} {hit[0]} ×{format(hit[1].normalize(), 'f')}")
        else:
            con.execute("INSERT INTO splits_auto (secid, date, ratio, found_at, method) VALUES (?,NULL,NULL,?,'not_found')",
                        (secid, now_iso(now)))
            stats.setdefault("splits_not_found", []).append(secid)
        con.commit()
    if len(todo) > SPLIT_MAX_SECS:
        stats["splits_left"] = len(todo) - SPLIT_MAX_SECS


def missing_days(con, today, kind="shares"):
    """Даты истории к снятию — только прошедшие (сегодняшняя история до конца вечерней сессии неполна: оборот растёт;
    закрытие основной сессии снимается следующим проходом): от дня после последней снятой (первый проход —
    ISS_BACKFILL_DAYS назад, пропуск проходов — не старше ISS_CATCHUP_DAYS) до вчера, кроме снятых и закрытых."""
    row = con.execute("SELECT MAX(date) FROM iss_days WHERE kind=? AND status IN ('done','closed')", (kind,)).fetchone()
    if row and row[0]:
        start = max(_day(row[0]) + timedelta(days=1), today - timedelta(days=ISS_CATCHUP_DAYS))
    else:
        start = today - timedelta(days=ISS_BACKFILL_DAYS)
    have = {r[0] for r in con.execute("SELECT date FROM iss_days WHERE kind=? AND status IN ('done','closed')", (kind,))}
    out, d = [], start
    while d < today:
        if d.isoformat() not in have:
            out.append(d)
        d += timedelta(days=1)
    return out


def _mark_day(con, day, kind, status, rows, now):
    con.execute("INSERT OR REPLACE INTO iss_days (date, kind, status, rows, checked_at) VALUES (?,?,?,?,?)",
                (day.isoformat(), kind, status, rows, now_iso(now)))


def parse_zcyc(text):
    """КБД → [{date, period, value, tradetime}] (блок yearyields)."""
    out = []
    for r in _block(_json(text), "yearyields"):
        d = str(r.get("tradedate") or "")[:10]
        p, v = _sdec(r.get("period")), _sdec(r.get("value"))
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d) and p is not None:
            out.append({"date": d, "period": p, "value": v, "tradetime": r.get("tradetime")})
    return out


def store_zcyc(con, rows, now):
    ts, n = now_iso(now), 0
    for r in rows:
        n += con.execute("INSERT OR IGNORE INTO zcyc_day (date, period, value, tradetime, seen_at) VALUES (?,?,?,?,?)",
                         (r["date"], r["period"], r["value"], r["tradetime"], ts)).rowcount
    return n


def parse_bonds(text, board):
    """Доска облигаций → (дата среза — день последней сделки по доске | None, [строки дня], [справочник])."""
    doc = _json(text)
    sec = {r["SECID"]: r for r in _block(doc, "securities") if isinstance(r.get("SECID"), str)}
    md = {r["SECID"]: r for r in _block(doc, "marketdata", required=False) if isinstance(r.get("SECID"), str)}
    yl = {r["SECID"]: r for r in _block(doc, "marketdata_yields", required=False) if isinstance(r.get("SECID"), str)}
    moments = [str(y.get("TRADEMOMENT") or "")[:10] for y in yl.values()]
    moments = [m for m in moments if re.fullmatch(r"\d{4}-\d{2}-\d{2}", m)]
    day = max(moments) if moments else None
    days, refs = [], []
    for sid, s in sec.items():
        y, m = yl.get(sid) or {}, md.get(sid) or {}
        refs.append({"secid": sid, "board": board, "isin": s.get("ISIN"), "shortname": s.get("SHORTNAME"),
                     "bondtype": s.get("BONDTYPE"), "bondsubtype": s.get("BONDSUBTYPE"),
                     "coupon_details": s.get("COUPON_DETAILS"), "faceunit": s.get("FACEUNIT"),
                     "couponpercent": _sdec(s.get("COUPONPERCENT")), "listlevel": s.get("LISTLEVEL"),
                     "matdate": s.get("MATDATE"), "offerdate": s.get("OFFERDATE")})
        if not y and not _dec(m.get("VALTODAY")):
            continue                                      # ни доходности, ни оборота — строки дня нет
        dur = y.get("DURATION")
        days.append({"secid": sid, "board": board, "price": _sdec(y.get("PRICE")),
                     "yield": _sdec(y.get("EFFECTIVEYIELD")), "duration": dur if isinstance(dur, int) else None,
                     "gspread_bp": _sdec(y.get("GSPREADBP")), "zspread_bp": _sdec(y.get("ZSPREADBP")),
                     "yield_date_type": y.get("YIELDDATETYPE"), "yield_date": y.get("YIELDDATE"),
                     "trade_moment": y.get("TRADEMOMENT"), "value": _sdec(m.get("VALTODAY")),
                     "numtrades": m.get("NUMTRADES") if isinstance(m.get("NUMTRADES"), int) else None})
    return day, days, refs


_REF_COLS = ("board", "isin", "shortname", "bondtype", "bondsubtype", "coupon_details", "faceunit", "couponpercent",
             "listlevel", "matdate", "offerdate")


def store_bonds(con, day, days, refs, now):
    """Срез облигаций → bond_day (повтор даты и выпуска не пишется) и bond_ref (новая строка при изменении). → (дня, спр.)"""
    ts, nd, nr = now_iso(now), 0, 0
    if day:
        for r in days:
            nd += con.execute("INSERT OR IGNORE INTO bond_day (date, secid, board, price, yield, duration, gspread_bp, "
                              "zspread_bp, yield_date_type, yield_date, trade_moment, value, numtrades, seen_at) "
                              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (day, r["secid"], r["board"], r["price"], r["yield"], r["duration"], r["gspread_bp"],
                               r["zspread_bp"], r["yield_date_type"], r["yield_date"], r["trade_moment"], r["value"],
                               r["numtrades"], ts)).rowcount
    for r in refs:
        last = con.execute("SELECT * FROM bond_ref WHERE secid=? ORDER BY seen_at DESC, id DESC LIMIT 1",
                           (r["secid"],)).fetchone()
        if last is not None and all(last[k] == r[k] for k in _REF_COLS):
            con.execute("UPDATE bond_ref SET last_seen_at=? WHERE id=?", (ts, last["id"]))
            continue
        con.execute("INSERT INTO bond_ref (secid, " + ", ".join(_REF_COLS) + ", seen_at, last_seen_at) VALUES ("
                    + ",".join("?" * (len(_REF_COLS) + 3)) + ")", (r["secid"], *[r[k] for k in _REF_COLS], ts, ts))
        nr += 1
    return nd, nr


def run_iss(con, now, budget, stats, data_dir, root=None):
    """Срез ISS: справочник TQBR и пары → история акций по недостающим прошедшим датам и КБД на них → облигации досок
    BOND_BOARDS. Каждая часть — отдельно: битый ответ одной не отменяет другие (ошибка — в stats). Предел запросов —
    стоп, недобранное — следующим проходом. → (справочник акций, пары {pref: common})."""
    ref, pairs = {}, {}

    def part(name, fn):
        try:
            fn()
            return True
        except LimitReached as e:
            con.rollback()
            stats["iss_limit"] = str(e)
            return None
        except Exception as e:  # noqa: BLE001 — битый ответ, сеть: часть пропущена, проход идёт
            con.rollback()
            stats["errors"].append(f"ISS {name}: {type(e).__name__}: {e}"[:300])
            return False

    def shares_ref():
        ref.update(parse_shares_ref(budget.get(URL_SHARES_REF)))
        ps = pair_shares(ref, load_manual_pairs(data_dir))
        store_pairs(con, ps, now)
        con.commit()
        pairs.update({k: c for k, (c, _, _) in ps.items() if c})
        stats["shares_ref"] = len(ref)

    def history():
        today = _today(now)
        for d in missing_days(con, today)[:ISS_MAX_DATES]:
            rows, start = [], 0
            while True:
                page, total = parse_history(budget.get(URL_SHARES_HIST.format(day=d.isoformat(), start=start)))
                rows += page
                start += ISS_PAGE
                if not page or len(page) < ISS_PAGE or (total is not None and start >= total):
                    break
            z = parse_zcyc(budget.get(URL_ZCYC.format(day=d.isoformat())))
            stats["share_rows"] += store_shares(con, rows, ref, now)
            stats["zcyc_rows"] += store_zcyc(con, [r for r in z if r["date"] == d.isoformat()], now)
            _mark_day(con, d, "shares", "done" if rows else "closed", len(rows), now)
            con.commit()

    def bonds(board):
        def f():
            day, days, refs = parse_bonds(budget.get(URL_BONDS.format(board=board)), board)
            nd, nr = store_bonds(con, day, days, refs, now)
            stats["bond_rows"] += nd
            stats["bond_ref_new"] += nr
            if day:
                stats.setdefault("bond_day", {})[board] = day
            con.commit()
        return f

    if part("справочник акций", shares_ref) is not None and ref:
        if part("история акций", history) is None:
            return ref, pairs
    for board in BOND_BOARDS:
        if part(f"облигации {board}", bonds(board)) is None:
            return ref, pairs
    # последней — дозагрузка цен импульса: остаток предела запросов прохода, не влезло — следующим проходом
    if ref:                                        # без справочника строки не к чему привязать
        if part("цены импульса", lambda: backfill_prices(con, budget, ref, now, _today(now), stats)) is not None:
            part("сплиты", lambda: detect_splits(con, budget, now, _today(now), stats, root))   # бумаги-подозрения без записи
    return ref, pairs


# ─────────────────────────── резервная копия и выгрузка ───────────────────────────
def backups(data_dir):
    d = Path(data_dir) / BACKUP_DIR
    return sorted(d.glob("valuation-????-??-??.sqlite")) if d.is_dir() else []


def backup(con, data_dir, today, keep=BACKUP_KEEP, every=BACKUP_EVERY_DAYS, force=False):
    """Раз в every дней — VACUUM INTO DATA/backup/valuation-ГГГГ-ММ-ДД.sqlite, хранить keep последних. → путь | None."""
    have = backups(data_dir)
    if have and not force:
        last = _day(have[-1].stem.split("-", 1)[1])
        if (today - last).days < every:
            return None
    out = Path(data_dir) / BACKUP_DIR / f"valuation-{today.isoformat()}.sqlite"
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    con.commit()
    con.execute("VACUUM INTO ?", (str(out),))
    for old in backups(data_dir)[:-keep]:
        old.unlink()
    return out


def export_jsonl(data_dir, out_path):
    """Вся база → сжатый JSON-lines: первая строка {schema, schema_version, exported_at}, далее {table, row}. → строк."""
    con = open_ro(data_dir)
    if con is None:
        raise FileNotFoundError(f"нет базы {Path(data_dir) / DB}")
    n = 0
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        with gzip.open(out_path, "wt", encoding="utf-8") as f:
            f.write(json.dumps({"schema": EXPORT_SCHEMA, "schema_version": schema_version(con),
                                "exported_at": now_iso()}, ensure_ascii=False) + "\n")
            for t in tables:
                for r in con.execute(f'SELECT * FROM "{t}"'):
                    f.write(json.dumps({"table": t, "row": dict(r)}, ensure_ascii=False) + "\n")
                    n += 1
    finally:
        con.close()
    return n


# ─────────────────────────── чтение «на дату» ───────────────────────────
def value_as_of(con, ticker, field, as_of, *, period="LTM", page="y", standard="МСФО", lag_days=1):
    """Последнее значение показателя, известное на дату as_of: дата отчёта столбца и дата, когда строку увидели сами, —
    не позже as_of − lag_days (по умолчанию день: отчёт в день D рынок узнаёт в D, сигнал — с D+1). period — «LTM»,
    конкретный («2025», «2026Q3») или «latest» (последний по дате отчёта столбец, кроме LTM). Из нескольких правок
    одного периода — последняя увиденная до срока. → dict строки fin_values или None."""
    cutoff = (_day(as_of) - timedelta(days=lag_days)).isoformat()
    sql = ("SELECT * FROM fin_values WHERE ticker=? AND field=? AND page=? AND standard=? AND substr(seen_at,1,10) <= ? "
           "AND (report_date IS NULL OR report_date <= ?) ")
    args = [ticker, field, page, standard, cutoff, cutoff]
    if period == "latest":
        sql += "AND period <> 'LTM' "
    else:
        sql += "AND period = ? "
        args.append(period)
    sql += "ORDER BY COALESCE(report_date, substr(seen_at,1,10)) DESC, seen_at DESC, id DESC LIMIT 1"
    row = con.execute(sql, args).fetchone()
    return dict(row) if row else None


def company_cap(con, ticker, day):
    """Капитализация эмитента на последнюю дату не позже day: обыкновенная + привилегированные пары. → {date, cap, classes}
    или None. Класс без цены в этот день — classes[].cap None, сумма — по тем, что есть, missing — список."""
    row = con.execute("SELECT MAX(date) FROM share_day WHERE secid=? AND date <= ?", (ticker, _day(day).isoformat())).fetchone()
    if not row or not row[0]:
        return None
    d = row[0]
    secids = [ticker] + [r[0] for r in con.execute("SELECT pref FROM share_pairs WHERE common=? ORDER BY pref", (ticker,))]
    total, classes, missing = Decimal(0), [], []
    for s in secids:
        r = con.execute("SELECT cap FROM share_day WHERE date=? AND secid=?", (d, s)).fetchone()
        cap = _dec(r["cap"]) if r else None
        classes.append({"secid": s, "cap": str(cap) if cap is not None else None})
        if cap is None:
            missing.append(s)
        else:
            total += cap
    return {"date": d, "cap": str(total), "classes": classes, "missing": missing}


# ─────────────────────────── проход ───────────────────────────
def held_tickers(root, holdings_fn=None):
    """Ключи акций портфеля — тем же способом, что факторная модель (prices_job.holdings + monitor_job.held)."""
    try:
        if holdings_fn is not None:
            hs = holdings_fn()
        else:
            import prices_job
            hs = prices_job.holdings(root)
    except Exception:  # noqa: BLE001 — нет снапшота: очередь без приоритета портфеля
        return []
    out = []
    for h in hs or []:
        if isinstance(h, dict) and h.get("asset_type") == "stock" and h.get("ticker"):
            t = str(h["ticker"]).strip().upper()
            if IF.TICKER_RE.match(t) and t not in out:
                out.append(t)
    return out


def plan_tickers(root):
    """Акции с плановой долей > 0 в Portfolio/plan.json (stocks.<T>.plan_pct) → [тикер]; файла нет — []."""
    try:
        plan = json.loads((Path(root) / "Portfolio/plan.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    out = []
    for t, v in ((plan.get("stocks") if isinstance(plan, dict) else None) or {}).items():
        try:
            ok = isinstance(v, dict) and Decimal(str(v.get("plan_pct") or 0)) > 0
        except (TypeError, ValueError, ArithmeticError):
            ok = False
        t = str(t).strip().upper()
        if ok and IF.TICKER_RE.match(t) and t not in out:
            out.append(t)
    return out


def read_report_feed(data_dir):
    try:
        d = json.loads((Path(data_dir) / REPORT_FEED_CACHE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return d.get("rows") if isinstance(d, dict) and isinstance(d.get("rows"), list) else []


def run(root, data_dir, now, *, sl_get=None, iss_fetch=None, gate=None, sleep=time.sleep, clock=time.monotonic,
        holdings_fn=None, pages_per_day=None, iss_max_req=ISS_MAX_REQ, budget_sec=None):
    """Суточный проход: ISS (справочник, пары, история акций, КБД, облигации, дозагрузка цен импульса) → очередь страниц
    smart-lab в пределах суток → резервная копия раз в неделю. Сбой одной части не отменяет другую; журнал — строка runs.
    → сводка для журнала задачи. sl_get(url) → (код, текст); iss_fetch(url) → текст; gate — общий затвор пауз к smart-lab
    (monitor_job.FEED_GATE). pages_per_day / budget_sec не заданы — по состоянию очереди: есть страницы new (первичная
    загрузка) — SL_PAGES_PER_DAY_INITIAL и BUDGET_SEC_INITIAL, нет — SL_PAGES_PER_DAY и BUDGET_SEC."""
    started = clock()
    deadline = started + (budget_sec or BUDGET_SEC)
    today = _today(now)
    con = connect(data_dir, now=now)
    stats = {"sl_requests": 0, "iss_requests": 0, "pages_ok": 0, "values_new": 0, "no_data": 0, "not_found": 0,
             "share_rows": 0, "zcyc_rows": 0, "bond_rows": 0, "bond_ref_new": 0, "reports_new": 0, "errors": []}
    run_id = con.execute("INSERT INTO runs (started_at, status) VALUES (?, 'running')", (now_iso(now),)).lastrowid
    con.commit()
    try:
        budget = IssBudget(iss_fetch or iss_get, iss_max_req, Pacer(ISS_PAUSE_SEC, None, sleep, clock), clock, deadline)
        ref, pairs = run_iss(con, now, budget, stats, data_dir, root)
        stats["iss_requests"] = budget.n
        con.execute("UPDATE runs SET iss_requests=? WHERE id=?", (budget.n, run_id))
        if not pairs:
            pairs = {r["pref"]: r["common"] for r in con.execute("SELECT pref, common FROM share_pairs WHERE common IS NOT NULL")}
        held = [company_of(t, pairs) for t in held_tickers(root, holdings_fn)]
        planned = [company_of(t, pairs) for t in plan_tickers(root)]
        if ref:
            sync_queue(con, universe(ref, pairs), held, planned)
        else:
            sync_queue(con, [], held, planned)
        stats["reports_new"] = apply_reports(con, read_report_feed(data_dir), now)
        con.commit()
        initial = initial_fill(con)
        stats["initial_fill"] = initial
        per_day = pages_per_day if pages_per_day is not None else (SL_PAGES_PER_DAY_INITIAL if initial else SL_PAGES_PER_DAY)
        if budget_sec is None and initial:
            deadline = started + BUDGET_SEC_INITIAL
        if source_blocked(con, SOURCE_SL, now):
            stats["sl_skipped"] = "источник отказывал — повтор не раньше " + _source(con, SOURCE_SL)["retry_after"]
        else:
            limit = max(0, per_day - sl_requests_today(con, today))
            try:
                fetch_pages(con, run_id, now, sl_get or http_get, Pacer(SL_PAUSE_SEC, gate, sleep, clock), limit, clock,
                            deadline, stats)
            except Exception as e:  # noqa: BLE001 — сбой очереди не отменяет записанное
                con.rollback()
                stats["errors"].append(f"smart-lab: {type(e).__name__}: {e}"[:300])
        try:
            b = backup(con, data_dir, today)
            if b:
                stats["backup"] = b.name
        except Exception as e:  # noqa: BLE001
            stats["errors"].append(f"копия: {type(e).__name__}: {e}"[:300])
        q = con.execute("SELECT status, COUNT(*) FROM fin_pages GROUP BY status").fetchall()
        stats["queue"] = {r[0]: r[1] for r in q}
        stats["pages_left"] = stats["queue"].get("new", 0)     # страниц первичной загрузки после прохода
        status = "partial" if stats["errors"] or stats.get("refused") else "ok"
        stats["status"] = status
        con.execute("UPDATE runs SET finished_at=?, status=?, summary=? WHERE id=?",
                    (now_iso(), status, json.dumps(stats, ensure_ascii=False), run_id))
        con.commit()
    except Exception as e:
        con.rollback()
        con.execute("UPDATE runs SET finished_at=?, status='error', summary=? WHERE id=?",
                    (now_iso(), json.dumps({"error": f"{type(e).__name__}: {e}"[:300]}, ensure_ascii=False), run_id))
        con.commit()
        raise
    finally:
        con.close()
    out = {k: v for k, v in stats.items()
           if v not in (0, [], None) or k in ("status", "sl_requests", "iss_requests", "initial_fill", "pages_left")}
    if stats["errors"]:
        out["error"] = "; ".join(stats["errors"][:4])[:400]
    out.pop("errors", None)
    return out


# ─────────────────────────── находки проверки ───────────────────────────
def check_items(data_dir, today):
    """Жёлтые строки проверки «llm» (тот же механизм, что monitor_events.scale_item): архив не пополняется, страницы
    отчётности не разбираются, источник отказывает дни подряд, привилегированные без пары. Базы нет — []."""
    import page_checks
    con = None
    try:
        con = open_ro(data_dir)
        if con is None or schema_version(con) < 1:
            return []
        today = _day(today)
        items = []
        last = con.execute("SELECT MAX(s) FROM (SELECT MAX(seen_at) s FROM share_day UNION ALL SELECT MAX(seen_at) "
                           "FROM bond_day UNION ALL SELECT MAX(seen_at) FROM fin_values)").fetchone()[0]
        first = con.execute("SELECT MIN(started_at) FROM runs").fetchone()[0]
        ref = last or first
        if ref:
            n = (today - _day(ref)).days
            if n >= STALE_DAYS:
                items.append(page_checks._item(
                    "valuation_stale", "valuation_stale", "yellow", f"Архив оценки не пополняется: {n} дней",
                    f"Последняя новая строка — {str(ref)[:10]}. Без ежедневных срезов не накопится история «на дату», "
                    "а пропущенные дни потом не восстановить.",
                    "Журнал задачи valuation (Claude-Memory/_jobs/): ошибка ISS или smart-lab, выключен монитор, "
                    "JOBS_OFF.", CHECK_TARGET))
        since = (today - timedelta(days=PAGES_WINDOW_DAYS)).isoformat()
        tried = con.execute("SELECT ticker, page, status FROM fin_pages WHERE status IN ('ok','no_data') AND "
                            "substr(checked_at,1,10) >= ? ORDER BY ticker", (since,)).fetchall()
        bad = [f"{r['ticker']}/{r['page']}" for r in tried if r["status"] == "no_data"]
        if (len(bad) >= PAGES_BAD_MIN and 100 * len(bad) >= PAGES_BAD_SHARE * len(tried)) \
                or (len(bad) >= 2 and 2 * len(bad) >= len(tried)):
            names = ", ".join(bad[:6]) + (f" и ещё {len(bad) - 6}" if len(bad) > 6 else "")
            items.append(page_checks._item(
                "valuation_pages", "valuation_pages", "yellow",
                f"Страницы отчётности не разбираются: {len(bad)} из {len(tried)}",
                f"Страница пришла, таблица показателей не разобралась: {names}. Их отчётность в архив не попадает.",
                "Проверить smart-lab.ru/q/<тикер>/f/y/ — если сменилась вёрстка, поправить разбор "
                "(valuation_archive.parse_page).", CHECK_TARGET))
        st = con.execute("SELECT * FROM source_state WHERE source=?", (SOURCE_SL,)).fetchone()
        if st and (st["refused_days"] or 0) >= REFUSAL_FINDING_DAYS:
            items.append(page_checks._item(
                "valuation_refused", "valuation_refused", "yellow",
                f"smart-lab отказывает в страницах отчётности {st['refused_days']} дней подряд",
                f"С {st['refused_since']}: {st['last_refusal'] or 'отказ'}. Отказ не обходится; повтор — раз в сутки.",
                "Проверить доступ к smart-lab с сервера; при платной выгрузке или блокировке — решить, нужен ли источник.",
                CHECK_TARGET))
        manual = load_manual_pairs(data_dir)
        lone = [r[0] for r in con.execute("SELECT pref FROM share_pairs WHERE common IS NULL AND method='none' ORDER BY pref")
                if r[0] not in manual]
        if lone:
            items.append(page_checks._item(
                "valuation_pairs", "valuation_pairs", "yellow", f"Привилегированные акции без пары: {len(lone)}",
                f"Не нашлась обыкновенная того же эмитента на доске TQBR: {', '.join(lone[:10])}"
                + (f" и ещё {len(lone) - 10}" if len(lone) > 10 else "")
                + ". Капитализация такого эмитента по бирже — только по одному классу.",
                f"Подтвердить в DATA/{PAIRS_FILE} тома hub-notify: {{\"ТИКЕР\": null}} — обыкновенной на бирже нет, "
                "{\"ТИКЕРP\": \"ТИКЕР\"} — пара.", CHECK_TARGET))
        return items
    except sqlite3.Error:
        return []
    finally:
        if con is not None:
            con.close()


# ─────────────────────────── командная строка ───────────────────────────
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Архив оценки: выгрузка и копия базы DATA/valuation.sqlite")
    ap.add_argument("cmd", choices=("export", "backup", "stats"))
    ap.add_argument("--data", default="/data", help="каталог тома hub-notify (DATA)")
    ap.add_argument("--out", help="export: путь .jsonl.gz")
    a = ap.parse_args(argv)
    if a.cmd == "export":
        out = a.out or str(Path(a.data) / BACKUP_DIR / f"valuation-{date.today().isoformat()}.jsonl.gz")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        print(f"{export_jsonl(a.data, out)} строк → {out}")
    elif a.cmd == "backup":
        con = connect(a.data)
        try:
            print(backup(con, a.data, date.today(), force=True))
        finally:
            con.close()
    else:
        con = open_ro(a.data)
        if con is None:
            print("базы нет")
            return 1
        for t in ("fin_values", "fin_pages", "share_day", "share_pairs", "bond_day", "bond_ref", "zcyc_day",
                  "report_feed", "runs", "splits_auto", "bond_rating_checks", "bond_ratings", "bond_rating_runs"):
            try:
                print(t, con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
            except sqlite3.OperationalError:          # база старой схемы (только чтение — миграции нет)
                print(t, "нет таблицы")
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
