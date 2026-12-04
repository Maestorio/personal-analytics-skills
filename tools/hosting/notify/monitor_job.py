"""Монитор событий, проход 1 без модели: поводы для проверки по держимым бумагам → `Portfolio/monitor/signals.json`.

Каждое утро (задача `monitor` уведомителя, MONITOR_AT) по держимым бумагам последнего снапшота (как prices_job.holdings)
собираются сигналы:
  price_move          изменение закрытия последнего торгового дня к предыдущей точке бумаги в `Portfolio/prices/
                      daily-ГГГГ.jsonl` (ряд прошлого года тоже читается — переход через Новый год) по модулю не меньше
                      порога класса (PRICE_MOVE_PCT); бумага без двух точек или без цены на последний день — без сигнала;
  bond_calendar       амортизация, оферта или погашение в ближайшие BOND_DAYS дней по MOEX ISS bondization (плановый купон
                      поводом не считается — PLANNED_KINDS)
                      (SECID — из `Portfolio/security-types.json` по ISIN, иначе ISIN); запрос на бумагу не чаще раза в
                      сутки (кэш DATA/monitor-bonds.json); неразобранный ответ — ошибка источника по этой бумаге;
  condition_deadline  у открытого условия по бумаге (модуль (а), pending) дата срабатывания, конец окна отчёта или
                      valid_until в ближайшие COND_DAYS дней;
  report              строка бумаги в кэше таблицы отчётов (DATA/report-feed.json задачи reports) с датой публикации за
                      последние REPORT_DAYS дней; таблица второй раз не запрашивается;
  stale               лента бумаги не проверялась дольше STALE_DAYS дней (или ни разу) и в этот запуск не проверена.

Ленты эмитента (решение владельца, проход 2 строится от события): каждое утро — ленты ВСЕХ эмитентов с лентой
(настройка monitor.feeds_all, по умолчанию true); первыми — эмитенты с сигналом 1–4, затем самые давние. feeds_all false —
прежний отбор: бумаги с сигналом и «давно не проверялась» (stale, только в этом режиме — внутренняя причина обхода). Не
больше FEED_MAX_PAGES страниц за запуск с паузой FEED_PAUSE_SEC (issuer_feed.Fetcher) и общим затвором FEED_GATE, сверх
предела или бюджета времени сети NET_BUDGET_SEC — «отложено»; не чаще одного прохода в сутки (повтор в тот же день
запросов не делает). Источник ленты:
  акция     — smartlab.news/company/<код>, код = тикер или значение `Portfolio/monitor/issuer-ids.json` {ключ: код};
  облигация — код из той же таблицы, иначе smart-lab.ru: страница выпуска по ISIN → slug эмитента (запоминается в
              состоянии, страница выпуска запрашивается один раз на бумагу) → лента `/bonds/news/<slug>/`;
  фонд      — только код из таблицы; нет — `feed: no_id` (штатно, не ошибка).
Неизвестный smartlab.news код — `unknown_id`, повторно не запрашивается, пока не сменится таблица кодов. Новые записи —
id которых не было при прошлой проверке бумаги тем же источником (первая проверка — записи за FIRST_NEWS_DAYS дней);
у записи окна это поле `new: true`.

Окно новостей бумаги с поводом (решение владельца). Движение цены измерено между двумя точками ряда: день А
(`prev_date` сигнала) и день Б (`date`). Есть сигнал цены — окно цены: записи ленты делятся на группы `after` (дата
публикации позже дня Б), `window` (с начала дня А по конец дня Б включительно; выходные между точками попадают сами) и
`before` (до дня А). Нет сигнала цены (купон/оферта/погашение, срок условия, вышедший отчёт) — окно последних WINDOW_DAYS
дней до проверки (`window` / `before`). Группы сравниваются по дате публикации (у форумной ленты облигаций времени у
старых записей нет). В `news` бумаги — `after` и `window`, свежее сверху, не больше WINDOW_MAX (`news_more` — сколько ещё);
группа `window` пуста — до BEFORE_SHOWN последних записей `before`. Границы — в `window` {kind price|days, from, to,
until, status ok|none, feed_at}: status none — ленты бумаги ещё нет (не загружалась). «Лента давно не проверялась»
(stale) — внутренняя причина обхода, окна не даёт.

Лента бумаги для карточки (подвкладка «Новости» вьюера): каждая загруженная лента сохраняется в
`Portfolio/monitor/feeds/<ключ>.json` (monitor-feed@1: последние FEED_KEEP записей, время загрузки) тем же путём, что
signals.json, и копией в DATA/monitor-feeds/ (окно в повторный запуск и для отложенной ленты). Общий набор вьюера эти
файлы не тянет: карточка читает файл, когда владелец открыл «Новости». Кнопка «Обновить новости» — refresh_feed(): одна
бумага сейчас, не чаще раза в REFRESH_MIN минут на бумагу, модели нет; замки и проверку «идёт утренний проход» держит
notifier.feed_refresh. Пауза к smart-lab между проходом и кнопкой — общий затвор FEED_GATE (issuer_feed.PaceGate).
В signals.json `feeds` — {ключ: {feed, fetched_at, n}} по всем держимым: у `no_id` ленты нет, кнопки на странице нет.

Решения владельца (дополнения):
  * пороги, сроки и выключатели — секция monitor «Настройки → Монитор» хаба (settings, hub_settings.monitor_from);
  * серия: движение несколько торговых дней подряд в одну сторону с порогом в каждый день — поле series сигнала цены
    (series_of, по ряду без состояния) и хвост текста «N дня подряд, с дд.мм ±X %»; окно — от закрытия перед серией, не
    дальше SERIES_MAX_DAYS календарных дней назад;
  * лента на эмитента (monitor_issuers.py): бумаги одного эмитента делят ленту, запрос и файл feeds/<код ленты>.json;
    состояние ленты — st.feeds[код] (старое st.securities[ключ] читается без миграции); в securities[] поле group (код
    ленты), блок issuers — группа эмитента с самым широким окном; индекс feeds — {feed, fetched_at, n, file, source, code,
    how, name, class};
  * амортизация — плановая (PLANNED_KINDS), повод только при открытом условии reinvest по бумаге; погашение — всегда,
    без reinvest — «плана на деньги нет»; оферта — всегда;
  * много свободных денег — portfolio.cash (cash_block по последнему снапшоту, без push);
  * сроки оферт на 30 дней вперёд — portfolio.offers ({key, name, date, start?, end?, kind put|call|unknown, price?}; период
    заявок — если ISS его знает; строка «Проверить» на странице, push не добавляется — есть ahead_offer);
  * дни выхода из позиции — portfolio.liquidity (liquidity.py: оборот «плохого дня» за 60 торговых дней, пороги 1 и 5 дней;
    больше 5 — `block_buy: true` у бумаги: докупку закрывает движок «Сейчас»);
  * пересборка окна после загрузки ленты кнопкой (renew_feed_news), копия signals.json в DATA (SIGNALS_COPY);
  * ручной проход кнопкой «Проверить сейчас» блока (manual, run_allowed — раз в RUN_MANUAL_MIN минут); проверка кода для таблицы
    привязок (check_code);
  * кредитные рейтинги облигаций (monitor_ratings.py, шаг 5а): поводы вида rating (рейтинг выпуска и рейтинг эмитента —
    раздельно), сверка источников и снапшота — блок rating_checks, push вида rating_change — в summ["rating_pushes"]
    (отправляет notifier.run_monitor); выключатель monitor.ratings;
  * выключатели проверок утреннего прохода (решение владельца, STEP_KEYS): prices, cond_deadlines, report_signals,
    cash_flag, liquidity, ratings, default_flags, factors, bond_calendar, limits, feeds — выключенный шаг не идёт, ключ в
    steps_off файла, блок шага — status off или пуст. bond_calendar: график облигаций (DATA/monitor-bonds.json) не
    обновляется — разбор облигаций читает прежний с его датой (пометка в gaps), сроков оферт (portfolio.offers) и поводов
    bond_calendar нет. limits: блок limits {status off, last_ok} без данных — разбор облигаций эмитента не находит,
    признаков дефолта нет (они пишутся в блок лимитов), ряд правил без запрета по лимиту. feeds: ленты эмитента и кандидатов
    плана не загружаются (feed off), окно новостей — window.status off без записей, проход 2 моделью не идёт; коды
    эмитента ISS (привязка для лимитов) — при включённых лимитах.
  * признаки дефолта биржи (monitor_default_flags.py, шаг 5в, этап 2а постановки ступеней рейтинга §8): «дефолт» и
    «технический дефолт» из описания выпуска ISS у держимых корпоративных облигаций (с ИИС-3) и у других выпусков их
    эмитентов (список выпусков — bond_pack.load_debt) — default_flags у эмитента блока limits, сводка limits.default_check; не больше
    40 запросов, пауза 1 с, кэш сутки (DATA/bond-desc.json → flags), 403/429 — стоп до завтра; список выпусков эмитента
    без кэша — догружается тем же шагом (bond_pack.load_debt); push вида default_flag — в summ["default_pushes"]
    (выключатель monitor.push_default).

Сбой одного источника не обнуляет остальные сигналы и виден в `sources`; файл пишется всегда, когда задача отработала
(через hub-api с base_hash, повтор — в .versions/). Сам проход push не шлёт, модели нет. Деньги и проценты — Decimal, в файле
строками. Только stdlib.
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import jobs
import monitor_issuers as MI
import prices_job
import ru_trust


def _shared_dir():
    """Общие модули: в контейнере — `pdl/_shared-references/` (deploy.zsh), в репозитории — `../../../_shared-references`."""
    here = Path(__file__).resolve().parent
    for cand in (here / "pdl" / "_shared-references", here.parent.parent.parent / "_shared-references"):
        if (cand / "issuer_feed.py").is_file():
            return cand
    raise FileNotFoundError("monitor_job: нет issuer_feed.py ни в pdl/_shared-references, ни в _shared-references/")


if str(_shared_dir()) not in sys.path:
    sys.path.insert(0, str(_shared_dir()))
import issuer_feed as IF  # noqa: E402 — разбор лент эмитента, загрузка с паузой и пределом страниц
import hub_settings  # noqa: E402 — «Настройки → Монитор» хаба: пороги, сроки, переключатели (секция monitor)

FEED_PAUSE_SEC = 3.0
FEED_GATE = IF.PaceGate(FEED_PAUSE_SEC)   # общая пауза к smart-lab для утреннего прохода и кнопки «Обновить новости»

SCHEMA = "monitor-signals@1"          # новые поля 24.11 (window, news[].group/date/time, news_more, feeds) — необязательные
OUT = "Portfolio/monitor/signals.json"
FEEDS_DIR = "Portfolio/monitor/feeds"   # лента бумаги для карточки: файл на бумагу (monitor-feed@1)
FEED_SCHEMA = "monitor-feed@1"
FEED_CACHE = "monitor-feeds"            # DATA: копия сохранённых лент
REFRESH_STATE = "monitor-refresh.json"  # DATA: когда кнопка «Обновить новости» последний раз загружала ленту бумаги
IDS = "Portfolio/monitor/issuer-ids.json"
TYPES = "Portfolio/security-types.json"
STATE = "monitor-state.json"            # DATA (том hub-notify): даты проверок, увиденные записи, slug, неизвестные коды
BONDS_CACHE = "monitor-bonds.json"      # DATA: разобранный график облигаций на сегодня
REPORTS_CACHE = "report-feed.json"      # DATA: кэш таблицы отчётов задачи reports (report_feed.CACHE)
PRICE_MOVE_PCT = {"stock": Decimal("3"), "bond": Decimal("3"), "fund": Decimal("3")}   # порог |Δ| за день, % — по классам
PRICE_MOVE_DEFAULT = Decimal("3")
BOND_DAYS = 14
COND_DAYS = 7
REPORT_DAYS = 3
STALE_DAYS = 14
FIRST_NEWS_DAYS = 14
FORUM_EMPTY_MIN = 3           # столько пустых лент форума подряд за проход (и ни одной непустой) — сбой разбора
FEED_MAX_PAGES = 60                     # несколько десятков лент эмитента (облигации без кода — две страницы в первый раз) с запасом
# сеть всей задачи: дальше облигации — ошибка «не успели», ленты — «отложено». 60 страниц × (пауза 3 с + ответ до ~5 с)
# ≈ 8 минут, плюс график облигаций и коды эмитента ISS
NET_BUDGET_SEC = 900
# Выключатели шагов утреннего прохода («Настройки → Монитор», секция monitor; нет поля — включён). Выключенный шаг не идёт,
# его блок в signals.json помечен status off (свободные деньги, дни выхода, признаки дефолта, лимиты, окно новостей) или
# пуст, а ключ — в steps_off файла; страница показывает «проверка выключена в настройках». factors — разложение движения цены
# после прохода (notifier.run_factors). На трёх последних стоят другие части сайта (решение владельца — выключатель и
# им, последствия названы в подписи): bond_calendar — график выплат и окна оферт разбора облигаций (bond_pack читает прежний
# кэш с пометкой даты); limits — группы эмитента разбора облигаций, признаки дефолта, запрет по лимиту в ряду правил и
# «Сейчас»; feeds — ленты эмитента, окно новостей и проход 2 (разбор новостей моделью).
STEP_KEYS = ("prices", "cond_deadlines", "report_signals", "cash_flag", "liquidity", "ratings",
             "default_flags", "factors", "bond_calendar", "limits", "feeds")
OFF_TEXT = "выключено в настройках"
SEEN_MAX = 400
WINDOW_DAYS = 7                         # окно новостей повода без движения цены
WINDOW_MAX = 30                         # записей окна на бумагу в signals.json; сверх — счётчик news_more
BEFORE_SHOWN = 3                        # окно пусто — столько последних записей «раньше»
FEED_KEEP = 200                         # записей в сохранённой ленте бумаги: лента копится (история за квартал-два для разбора эмитента);
                                        # страница показывает первые 50, остальное — по «показать ещё»
REFRESH_MIN = 10                        # кнопка «Обновить новости» — не чаще раза в столько минут на бумагу
REFRESH_MAX_PAGES = 3                   # страниц на одно обновление (облигация: страница выпуска и лента)
FEED_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}\Z")   # ключ бумаги / код ленты в имени файла ленты
SIGNALS_COPY = "monitor-signals.json"   # DATA: копия последнего signals.json — для дневной проверки и пересборки окна (H)
SERIES_MAX_DAYS = 7                     # начало окна серии — не дальше стольких календарных дней назад
MANUAL_FRESH_MIN = 60                   # кнопка «Проверить сейчас» блока: ленты, загруженные меньше часа назад, не перезапрашиваются
RUN_MANUAL_MIN = 10                     # кнопка «Проверить сейчас» блока — не чаще раза в столько минут
RUN_STATE = "monitor-run.json"          # DATA: когда кнопка «Обновить» последний раз запускала проход
ISS_URL = "https://iss.moex.com/iss/securities/{secid}/bondization.json?iss.meta=off&limit=unlimited"
ISS_TIMEOUT = 20
SECID_RE = re.compile(r"^[A-Z0-9]{2,20}\Z")
MSK = timezone(timedelta(hours=3))
SRC_NEWS, SRC_FORUM = "smartlab.news", "smart-lab.ru"
_BOND_BLOCKS = (("coupons", "coupondate", "coupon"), ("amortizations", "amortdate", "amortization"),
                ("offers", "offerdate", "offer"))
_KIND_RU = {"coupon": "купон", "amortization": "амортизация", "maturity": "погашение", "offer": "оферта"}


# ─────────────────────────── мелочи ───────────────────────────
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


def _dm(iso):
    return f"{iso[8:10]}.{iso[5:7]}"


def _pct_text(v):
    s = f"{v:.2f}".replace(".", ",")
    return ("+" + s) if v > 0 else s


def _day(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def root_reader(root):
    """Чтение файла Claude-Memory по относительному пути: текст или None (файла нет / не читается)."""
    def read(rel):
        try:
            return (Path(root) / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
    return read


def iss_get(url):
    """GET JSON ISS → текст ответа (сетевые ошибки — как есть)."""
    rq = urllib.request.Request(url, headers={"User-Agent": IF.USER_AGENT, "Accept": "application/json"})
    with ru_trust.urlopen(rq, ISS_TIMEOUT) as r:
        return r.read(IF.MAX_BYTES).decode("utf-8", errors="replace")


# ─────────────────────────── держимые бумаги ───────────────────────────
def held(hs):
    """Строки снапшота → [{key, isin, name, class}] без повторов ключа (одна бумага на нескольких счетах)."""
    out, seen = [], set()
    for h in hs:
        k = str(h.get("ticker") or "").strip()
        if not k or k in seen:
            continue
        seen.add(k)
        cls = h.get("asset_type") if h.get("asset_type") in ("stock", "bond", "fund") else "other"
        isin = h.get("isin") or (k if IF.ISIN_RE.match(k) else None)
        out.append({"key": k, "isin": isin, "name": h.get("name") or k, "class": cls})
    return out


PLAN = "Portfolio/plan.json"
CAND_MAX = 10                           # кандидатов плана с лентой (решение владельца; ⚠ SYNC: facts_pack.CAND_MAX)


def plan_candidates(read, raw_hs):
    """Кандидаты плана: акции plan.json с plan_pct > 0, которых нет в снапшоте (ни держимых, ни замороженных) и которые
    не облигации и не фонды реестра типов → [{key, isin: None, name, class: stock}], не больше CAND_MAX по алфавиту.
    Лента для них — бесплатно, без поводов, окна новостей, push и разметки моделью."""
    try:
        plan = json.loads(read(PLAN) or "{}")
        types = json.loads(read(TYPES) or "{}")
    except ValueError:
        return []
    stocks = (plan or {}).get("stocks") if isinstance(plan, dict) else None
    by_t = (types or {}).get("by_ticker") if isinstance(types, dict) else None
    snap = {str(h.get("ticker") or "").strip() for h in raw_hs or [] if isinstance(h, dict)}
    out = []
    for k, v in sorted((stocks or {}).items()):
        if len(out) >= CAND_MAX:
            break
        try:
            pct = Decimal(str((v or {}).get("plan_pct"))) if isinstance(v, dict) else Decimal(0)
        except (InvalidOperation, ValueError):
            pct = Decimal(0)
        t = ((by_t or {}).get(k) or {}).get("type") if isinstance((by_t or {}).get(k), dict) else None
        if pct <= 0 or k in snap or t in ("bond", "fund") or IF.ISIN_RE.match(k) or not FEED_KEY_RE.match(k):
            continue
        out.append({"key": k, "isin": None, "name": v.get("name") or k, "class": "stock"})
    return out


# ─────────────────────────── 1. движение цены ───────────────────────────
def price_rows(read, year):
    """Строки дневного ряда за год и прошлый год, по возрастанию даты; битые строки — мимо. → (строки, ошибка|None)."""
    rows, found = [], False
    for y in (year - 1, year):
        text = read(prices_job.path_for(f"{y}"))
        if text is None:
            continue
        found = True
        for ln in text.split("\n"):
            if not ln.strip():
                continue
            try:
                r = json.loads(ln, parse_float=Decimal, parse_int=Decimal)
            except ValueError:
                continue
            if isinstance(r, dict) and _day(r.get("date")) and isinstance(r.get("items"), dict):
                rows.append(r)
    rows.sort(key=lambda r: str(r["date"])[:10])
    return rows, (None if found else "нет файла дневного ряда цен")


def points(rows, key, before=None):
    """Закрытия бумаги из дневного ряда [(дата, close Decimal)] по возрастанию; before — только даты раньше этой."""
    pts = []
    for r in rows:
        d = str(r["date"])[:10]
        if before and d >= before:
            continue
        it = r["items"].get(key)
        c = it.get("close") if isinstance(it, dict) else None
        if isinstance(c, Decimal) and c > 0:
            pts.append((d, c))
    return pts


def _plural(n, one, few, many):
    n = abs(int(n))
    return one if n % 10 == 1 and n % 100 != 11 else few if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else many


def series_of(pts, thr):
    """Серия (решение владельца): движение несколько торговых дней подряд в одну сторону, в каждый из дней по модулю
    не меньше порога. pts — [(дата, цена)] по возрастанию, последняя точка — день движения. → None (меньше двух дней)
    или {days, from (первый день серии), base (закрытие перед серией — начало окна), pct (от закрытия перед серией)}.
    Считается по ряду, без хранения состояния; выходные между торговыми днями внутри серии ничего не рвут."""
    n, sign, i = 0, 0, len(pts) - 1
    while i >= 1:
        p0, p1 = pts[i - 1][1], pts[i][1]
        pct = (p1 / p0 - 1) * 100
        s = (pct > 0) - (pct < 0)
        if not s or abs(pct) < thr or (sign and s != sign):
            break
        sign, n, i = s, n + 1, i - 1
    if n < 2:
        return None
    first = len(pts) - n
    total = ((pts[-1][1] / pts[first - 1][1] - 1) * 100).quantize(Decimal("0.01"))
    return {"days": n, "from": pts[first][0], "base": pts[first - 1][0], "pct": str(total)}


def series_text(s):
    return f"{s['days']} {_plural(s['days'], 'день', 'дня', 'дней')} подряд, с {_dm(s['from'])} {_pct_text(Decimal(s['pct']))} %"


def price_moves(hs, rows, thr=None):
    """→ ({ключ: сигнал}, as_of). Сравнение — последняя точка бумаги (на дату последней строки ряда) с предыдущей;
    thr — порог по классам (настройки «Монитор»; нет — PRICE_MOVE_PCT). Серия дней подряд — поле series и хвост текста."""
    if not rows:
        return {}, None
    thr = thr or PRICE_MOVE_PCT
    as_of = str(rows[-1]["date"])[:10]
    out = {}
    for h in hs:
        pts = points(rows, h["key"])
        if len(pts) < 2 or pts[-1][0] != as_of:
            continue
        (d0, p0), (d1, p1) = pts[-2], pts[-1]
        pct = (p1 / p0 - 1) * 100
        t = thr.get(h["class"], PRICE_MOVE_DEFAULT)
        if abs(pct) >= t:
            q = pct.quantize(Decimal("0.01"))
            sig = {"kind": "price_move", "text": f"цена {_pct_text(q)} % за день ({_dm(d0)} → {_dm(d1)})",
                   "value": str(q), "date": d1, "prev_date": d0}
            ser = series_of(pts, t)
            if ser:
                sig["series"] = ser
                sig["text"] += " · " + series_text(ser)
            out[h["key"]] = sig
    return out, as_of


# ─────────────────────────── 2. календарь облигаций ───────────────────────────
def bond_secids(read):
    """ISIN → SECID облигации из справочника типов (у ОФЗ SECID не равен ISIN); нет справочника — {}."""
    try:
        d = json.loads(read(TYPES) or "{}")
    except ValueError:
        return {}
    bt = d.get("by_ticker") if isinstance(d, dict) else None
    out = {}
    for k, v in (bt or {}).items():
        if isinstance(v, dict) and v.get("type") == "bond" and v.get("isin") and SECID_RE.match(str(k)):
            out.setdefault(v["isin"], k)
    return out


# государственные выпуски по справочнику типов: ОФЗ и прочие государственные (замещающие облигации Минфина, выпуски
# иностранных государств) — эмитента-компании с лентой у них нет (иначе такие выпуски шли на форум выпуска
# и висели в таблице привязок)
GOV_ISSUER_TYPES = frozenset({"ofz", "gov_other"})


def ofz_isins(read):
    """ISIN государственных облигаций из справочника типов: у них нет эмитента-компании и ленты эмитента."""
    try:
        d = json.loads(read(TYPES) or "{}")
    except ValueError:
        return set()
    bt = d.get("by_ticker") if isinstance(d, dict) else None
    return {v["isin"] for v in (bt or {}).values()
            if isinstance(v, dict) and v.get("isin") and isinstance(v.get("bond"), dict)
            and v["bond"].get("issuer_type") in GOV_ISSUER_TYPES}


def _dec(v):
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def parse_bondization(text, today, days=BOND_DAYS):
    """Ответ ISS bondization → события в [today, today+days]: [{kind, date, value?, unit?}]. ValueError — ответ не
    разобрался (не JSON, блок не columns+data, нет колонки даты в блоке с данными, все блоки пусты)."""
    try:
        doc = json.loads(text, parse_float=Decimal)
    except (TypeError, ValueError):
        raise ValueError("ответ ISS — не JSON") from None
    if not isinstance(doc, dict):
        raise ValueError("ответ ISS — не объект")
    end, out, present, rows_total = today + timedelta(days=days), [], 0, 0
    for block, dcol, kind in _BOND_BLOCKS:
        b = doc.get(block)
        if b is None:
            continue
        if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
            raise ValueError(f"блок {block}: нет columns/data")
        present += 1
        cols = {c: i for i, c in enumerate(b["columns"]) if isinstance(c, str)}
        rows = [r for r in b["data"] if isinstance(r, list)]
        rows_total += len(rows)
        if rows and dcol not in cols:
            raise ValueError(f"блок {block}: нет колонки {dcol}")

        def cell(r, c):
            i = cols.get(c)
            return r[i] if i is not None and i < len(r) else None
        for r in rows:
            d = _day(cell(r, dcol))
            if d is None or not (today <= d <= end):
                continue
            k = "maturity" if kind == "amortization" and cell(r, "data_source") == "maturity" else kind
            ev = {"kind": k, "date": d.isoformat()}
            v = _dec(cell(r, "value"))
            if v is not None and k in ("coupon", "amortization", "maturity"):
                ev["value"], ev["unit"] = str(v), cell(r, "faceunit") or None
            out.append(ev)
    if not present:
        raise ValueError("в ответе ISS нет блоков coupons / amortizations / offers")
    if not rows_total:
        raise ValueError("график пуст: ISS не знает бумагу под этим кодом")
    return sorted(out, key=lambda e: (e["date"], e["kind"]))


OFFER_DAYS = 30                         # срок оферты — строка «Проверить» за столько календарных дней до даты и до её наступления
_OFFER_CALL = re.compile(r"колл|call|выкуп\w*\s+эмитент|право\s+эмитента", re.I)
_OFFER_PUT = re.compile(r"пут\b|put\b|по\s+требованию|право\s+(?:владельц|держател)", re.I)


def offer_kind(raw):
    """Тип оферты по тексту ISS (offertype): put — право владельца предъявить, call — право эмитента выкупить; иначе unknown
    (обычное «Оферта» тип не называет — не угадываем)."""
    t = str(raw or "")
    if _OFFER_CALL.search(t):
        return "call"
    return "put" if _OFFER_PUT.search(t) else "unknown"


def parse_offers(text, today, days=OFFER_DAYS):
    """Ответ ISS bondization → оферты с датой в [today, today+days]: [{date, start, end, kind, price, type}]. start/end —
    период приёма заявок, если ISS его знает (offerdatestart/offerdateend), иначе нет. Состоявшиеся и пустые даты — мимо;
    разбор ошибки не бросает (форму ответа проверяет parse_bondization)."""
    try:
        b = (json.loads(text) or {}).get("offers")
        cols = {c: i for i, c in enumerate(b["columns"])}
        rows = [r for r in b["data"] if isinstance(r, list)]
    except (TypeError, ValueError, KeyError, AttributeError):
        return []

    def cell(r, c):
        i = cols.get(c)
        return r[i] if i is not None and i < len(r) else None
    end, out = today + timedelta(days=days), []
    for r in rows:
        d = _day(cell(r, "offerdate")) if str(cell(r, "offerdate") or "")[:4] != "0000" else None
        raw = str(cell(r, "offertype") or "")
        if d is None or not (today <= d <= end) or "состоял" in raw.lower():
            continue
        o = {"date": d.isoformat(), "kind": offer_kind(raw), "type": raw or None}
        for k, c in (("start", "offerdatestart"), ("end", "offerdateend")):
            x = _day(cell(r, c)) if str(cell(r, c) or "")[:4] != "0000" else None
            if x:
                o[k] = x.isoformat()
        p = _dec(cell(r, "price"))
        if p is not None:
            o["price"] = str(p)
        out.append(o)
    return sorted(out, key=lambda o: o["date"])


# Плановые выплаты поводом не считаются (решения владельца): с купоном и амортизацией делать нечего, а строк от
# них больше, чем от остальных поводов вместе; выплаты видны на «Выплатах». Дивиденды — то же правило: отдельного сигнала
# у них нет и не заводится. Повод у облигации — оферта (нужно решение) всегда; амортизация — только при открытом условии
# reinvest по бумаге («что делать с освободившимися деньгами»: текст условия в строке); погашение — всегда (деньги
# возвращаются целиком), без условия reinvest — с пометкой «плана на деньги нет».
PLANNED_KINDS = frozenset({"coupon", "amortization"})
NO_PLAN = "плана на деньги нет"
COND_CLOSED = frozenset({"done", "expired", "dismissed", "withdrawn"})


def reinvest_plans(hs, rows):
    """Открытые условия reinvest по держимым бумагам (ключ — тикер или ISIN) → {ключ: текст условия}."""
    by = {}
    for h in hs:
        by[h["key"]] = h["key"]
        if h.get("isin"):
            by.setdefault(h["isin"], h["key"])
    out = {}
    for r in rows or []:
        if r.get("action_code") != "reinvest" or r.get("status") in COND_CLOSED or r.get("active") is False:
            continue
        k = by.get(r.get("key"))
        if k:
            t = re.sub(r"\s+", " ", str(r.get("text") or r.get("target") or r.get("id") or "")).strip()
            out.setdefault(k, t if len(t) <= 80 else t[:79] + "…")
    return out


def bond_reasons(evs, plan=None):
    """События графика облигации, которые — повод: без купона; амортизация — только при плане на деньги (plan — текст
    открытого условия reinvest по бумаге)."""
    return [e for e in evs or [] if e.get("kind") not in PLANNED_KINDS or (e.get("kind") == "amortization" and plan)]


def _bond_signal(evs, plan=None):
    parts = []
    for e in evs:
        s = f"{_KIND_RU[e['kind']]} {_dm(e['date'])}"
        if e.get("value"):
            s += f" — {e['value'].replace('.', ',')}" + (f" {e['unit']}" if e.get("unit") else "")
        if e["kind"] in ("amortization", "maturity"):
            s += f" · деньги: {plan}" if plan else f" · {NO_PLAN}"
        parts.append(s)
    sig = {"kind": "bond_calendar", "text": "; ".join(parts), "date": evs[0]["date"]}
    if plan and any(e["kind"] in ("amortization", "maturity") for e in evs):
        sig["reinvest"] = plan
    return sig


# ─────────────────────────── 3. сроки условий ───────────────────────────
_HURDLE_NOTE = "сайт: уровень отдачи ОФЗ"      # memo_hurdle.NOTE_PREFIX (запасной признак без модуля)


def _hurdle_ids(defs):
    """id условий уровня сайта по любой версии определения (memo_hurdle.hurdle_ids); модуля нет — пусто."""
    try:
        import memo_hurdle
    except ImportError:
        return set()
    return memo_hurdle.hurdle_ids(defs)


def condition_deadlines(hs, rows, today, days=COND_DAYS, quiet=()):
    """Открытые условия (pending) по держимой бумаге (ключ — тикер или ISIN) со сроком в [today, today+days] →
    {ключ: [сигнал]} — у условия ближайший из сроков. quiet — id условий уровня сайта (признак по любой версии
    определения, memo_hurdle.hurdle_ids; и note уровня у строки): они истекают тихо — сигнала нет."""
    by = {}
    for h in hs:
        by[h["key"]] = h["key"]
        if h["isin"]:
            by.setdefault(h["isin"], h["key"])
    end, out = today + timedelta(days=days), {}
    for r in rows or []:
        if r.get("status") != "pending" or not r.get("active") or r.get("key") not in by:
            continue
        if r.get("id") in quiet or str(r.get("note") or "").startswith(_HURDLE_NOTE):
            continue
        tr = r.get("trigger") or {}
        cands = []
        if tr.get("type") == "date":
            cands.append((tr.get("value"), "срабатывает"))
        if tr.get("type") == "report_published":
            cands.append((r.get("window_end") or tr.get("window_end"), "конец окна отчёта"))
        cands.append((r.get("valid_until"), "ещё не сработало, срок истекает"))
        hits = sorted((d.isoformat(), lbl) for v, lbl in cands for d in [_day(v)] if d and today <= d <= end)
        if not hits:
            continue
        d, lbl = hits[0]
        text = re.sub(r"\s+", " ", str(r.get("text") or r.get("id"))).strip()
        text = text if len(text) <= 60 else text[:59] + "…"
        out.setdefault(by[r["key"]], []).append({"kind": "condition_deadline", "text": f"условие «{text}»: {lbl} {_dm(d)}",
                                                 "value": r.get("id"), "date": d})
    return out


# ─────────────────────────── 4. вышел отчёт ───────────────────────────
def report_signals(hs, cache, today, days=REPORT_DAYS):
    """Кэш таблицы отчётов → {ключ акции: [сигнал]} для отчётов с датой публикации в [today-days, today]."""
    rows = cache.get("rows") if isinstance(cache, dict) else None
    start, out = today - timedelta(days=days), {}
    for h in hs:
        if h["class"] != "stock":
            continue
        want = IF.share_keys(h["key"])
        for r in rows or []:
            if not isinstance(r, dict) or r.get("ticker") not in want:
                continue
            d = _day(r.get("published"))
            if d and start <= d <= today:
                what = r.get("period") or "отчёт"
                out.setdefault(h["key"], []).append({"kind": "report", "text": f"вышел отчёт {what}, опубликован {_dm(d.isoformat())}",
                                                     "value": r.get("period"), "date": d.isoformat()})
    return out


# ─────────────────────────── 4а. много свободных денег (уровень портфеля) ───────────────────────────
CASH_DEFAULT_PCT = Decimal("3")


def _rub(v):
    """Сумма → «400 000 ₽» (целые рубли, Decimal)."""
    d = v.quantize(Decimal("1"))
    s = f"{abs(d):,}".replace(",", " ")
    return ("−" if d < 0 else "") + s + " ₽"


def _num_dec(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def cash_block(snap, pct=CASH_DEFAULT_PCT, on=True):
    """Флаг «много свободных денег» (решение владельца) по последнему снапшоту: деньги не в акциях, облигациях и
    фондах (cash.by_account: основной счёт и ИИС-3) против стоимости портфеля (balance_summary.total_current_rub_incl_iis).
    → блок для signals.json `portfolio.cash`: status off (выключен в настройках) | none (кэш не внесён) | stale (снапшот
    пометил кэш устаревшим — флаг cash_fact_stale сборки) | below (меньше порога) | flag (больше порога, строка на
    «Действиях»). Push нет."""
    if not on:
        return {"status": "off"}
    if not isinstance(snap, dict):
        return {"status": "none", "text": "свободные деньги: снапшота нет"}
    as_of = snap.get("as_of_date")
    cash = snap.get("cash") if isinstance(snap.get("cash"), dict) else {}
    acc = cash.get("by_account") if isinstance(cash.get("by_account"), dict) else {}
    main, iis = _num_dec(acc.get("main")), _num_dec(acc.get("iis_3"))
    bs = snap.get("balance_summary") if isinstance(snap.get("balance_summary"), dict) else {}
    total = _num_dec(bs.get("total_current_rub_incl_iis")) or _num_dec(bs.get("total_current_rub"))
    base = {"as_of": as_of, "threshold_pct": str(pct), "source": cash.get("source"), "fact_date": cash.get("fact_date")}
    if main is None or not total or total <= 0:
        return dict(base, status="none", text="свободные деньги: кэш не внесён")
    if any(isinstance(f, dict) and f.get("code") == "cash_fact_stale" for f in snap.get("data_quality_flags") or []):
        return dict(base, status="stale", text="свободные деньги: кэш устарел")
    free = main + (iis or Decimal(0))
    share = (free / total * 100).quantize(Decimal("0.1"))
    out = dict(base, status="flag" if share > pct else "below", total_rub=str(free.quantize(Decimal("1"))),
               main_rub=str(main.quantize(Decimal("1"))), iis_rub=str(iis.quantize(Decimal("1"))) if iis is not None else None,
               pct=str(share), portfolio_rub=str(total.quantize(Decimal("1"))))
    parts = [f"основной {_rub(main)}"] + ([f"ИИС-3 {_rub(iis)}"] if iis is not None else [])
    out["text"] = (f"Свободные деньги: {_rub(free)} — {str(share).replace('.', ',')} % портфеля ({', '.join(parts)})"
                   + (f", на дату снапшота {_dm(as_of)}" if as_of else ""))
    return out


def last_snapshot(root):
    """Последний снапшот портфеля (тот же, что у prices_job.holdings) или None."""
    import decisions_read
    snaps = decisions_read.snapshot_files(str(root))
    if not snaps:
        return None
    try:
        return json.loads(Path(snaps[-1][1]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ─────────────────────────── 5. ленты эмитента ───────────────────────────
def load_ids(read):
    """issuer-ids.json → ({ключ: код}, хэш текста). Нет файла или битый — ({}, хэш пустоты): ленты по нему не берутся."""
    text = read(IDS)
    h = hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]
    try:
        d = json.loads(text) if text else {}
    except ValueError:
        return {}, h
    if not isinstance(d, dict):
        return {}, h
    return {str(k): v for k, v in d.items() if isinstance(v, str) and IF.COMPANY_CODE_RE.match(v)}, h


def feed_source(h, ids, ofz=()):
    """→ (источник, код) или None — привязка без кода эмитента ISS (одна бумага): код таблицы → smartlab.news; акция —
    тикер; облигация без кода — smart-lab.ru по ISIN; государственная — None (страницы эмитента нет, запрос дал бы 404)."""
    r = resolve_feeds([h], ids, ofz, {}).get(h["key"])
    return (r["src"], r["code"]) if r else None


def resolve_feeds(hs, ids, ofz, cache, unknown=()):
    """Держимые бумаги → {ключ: {fid, src, code, how, issuer_name?}} — лента эмитента (monitor_issuers.resolve)."""
    return MI.resolve(hs, ids, ofz, cache, unknown, SRC_NEWS, SRC_FORUM, IF.COMPANY_CODE_RE, IF.ISIN_RE)


def feed_state(st, fid):
    """Состояние ленты (проверка, увиденные записи, slug форума, неизвестный код) по коду ленты. До ленты на эмитента
    состояние лежало по ключу бумаги в st.securities — у акции ключ = код, у облигации ключ = ISIN = код форума: берётся
    оттуда без миграции файла."""
    fs = st.setdefault("feeds", {})
    if fid not in fs:
        old = (st.get("securities") or {}).get(fid)
        fs[fid] = dict(old) if isinstance(old, dict) else {}
    return fs[fid]


def unknown_codes(st, ids_hash):
    """Коды smartlab.news, которые сайт не знает (при той же таблице привязок) — автоматическая привязка их не берёт."""
    out = set()
    for src in (st.get("feeds") or {}, st.get("securities") or {}):
        for v in src.values():
            u = (v or {}).get("unknown") if isinstance(v, dict) else None
            if isinstance(u, dict) and u.get("code") and u.get("ids_hash") == ids_hash:
                out.add(u["code"])
    return out


def _forum_entries(parsed):
    """Из форумной ленты эмитента берутся только записи раскрытия: остальное — посты пользователей и обзоры рынка,
    где эмитент лишь упомянут."""
    out = []
    for e in parsed["entries"]:
        if not IF.is_disclosure(e["title"]):
            continue
        pub = f"{e['date']}T{e['time']}:00+03:00" if e.get("time") else e["date"]
        out.append({"id": e["url"], "published": pub, "title": e["title"], "url": e["url"], "kind_label": None,
                    "event_kind": e["event_kind"], "source": SRC_FORUM})
    return out


def fetch_feed(fetcher, src, code, sst, today):
    """Одна лента → записи в общей форме (или исключение FeedError). sst — состояние бумаги: slug пишется в него."""
    if src == SRC_NEWS:
        parsed = IF.parse_company_news(fetcher.get(IF.company_url(code)))
        return [dict(e, source=SRC_NEWS) for e in parsed["entries"]]
    slug = sst.get("slug") if sst.get("slug_isin") == code else None
    if not slug:
        slug = IF.bond_slug(fetcher.get(IF.bond_url(code)))
        if not slug:
            raise IF.LayoutChanged("на странице выпуска нет ссылки на форум эмитента (/bonds/<slug>)")
        sst["slug"], sst["slug_isin"] = slug, code
    parsed = IF.parse_news(fetcher.get(IF.bond_news_url(slug)), today)
    sst["forum_items"] = parsed.get("items") or 0
    if parsed.get("found") and not parsed.get("items"):
        return []                      # у эмитента на форуме нет новостей — не сбой; «пусты все» ловит проход
    err = IF.check_news(parsed)
    if err:
        raise IF.LayoutChanged(err)
    return _forum_entries(parsed)


def new_entries(entries, sst, src, today):
    """Новые записи против состояния бумаги; первая проверка этим источником — записи за FIRST_NEWS_DAYS дней.
    Обновляет sst['seen']/['seen_src']."""
    first = sst.get("seen_src") != src or "seen" not in sst
    seen = set() if first else {str(x) for x in sst.get("seen") or []}
    if first:
        start = (today - timedelta(days=FIRST_NEWS_DAYS)).isoformat()
        new = [e for e in entries if e["published"][:10] >= start]
    else:
        new = [e for e in entries if str(e["id"]) not in seen]
    keep = [str(e["id"]) for e in entries] + [x for x in (sst.get("seen") or []) if not first and str(x) not in
                                                {str(e["id"]) for e in entries}]
    sst["seen"], sst["seen_src"] = keep[:SEEN_MAX], src
    return sorted(new, key=lambda e: e["published"], reverse=True)


# ─────────────────────────── 6. окно новостей и лента бумаги ───────────────────────────
def feed_rel(key):
    """Ключ бумаги → путь файла её ленты или None (ключ не годится в имя файла — ленту не храним)."""
    return f"{FEEDS_DIR}/{key}.json" if isinstance(key, str) and FEED_KEY_RE.match(key) else None


def norm_entry(e):
    """Запись ленты в форме файла: дата и время публикации отдельно. У форумной ленты облигаций у старых записей только
    дата — time None; у smartlab.news запись без времени разбирается как полночь (issuer_feed._tippy_iso) — тоже None."""
    pub = str(e.get("published") or "")
    tm = pub[11:16] if len(pub) >= 16 and pub[10] == "T" and pub[11:19] != "00:00:00" else None
    return {"id": e.get("id"), "date": pub[:10], "time": tm, "published": pub, "title": e.get("title"),
            "url": e.get("url"), "kind_label": e.get("kind_label"), "event_kind": e.get("event_kind"),
            "source": e.get("source")}


def merge_entries(new, old, src, keep=FEED_KEEP):
    """Свежая загрузка + прежние записи того же источника, которых в ней нет; свежее сверху (по дате, внутри дня — по
    времени, запись без времени — после записей со временем того же дня), не больше keep."""
    ids = {str(e["id"]) for e in new}
    rest = [e for e in old or [] if isinstance(e, dict) and e.get("source") == src and str(e.get("id")) not in ids
            and _day(e.get("date"))]
    out = list(new) + rest
    out.sort(key=lambda e: (str(e.get("date") or ""), str(e.get("time") or "")), reverse=True)   # устойчиво: равные — как в ленте
    return out[:keep]


def _cache_path(data_dir, key):
    return Path(data_dir) / FEED_CACHE / f"{key}.json"


def cached_feed(data_dir, key):
    """Сохранённая лента бумаги из DATA (monitor-feed@1) или None."""
    if not feed_rel(key):
        return None
    d = _read_json(_cache_path(data_dir, key), None)
    return d if isinstance(d, dict) and d.get("schema") == FEED_SCHEMA and isinstance(d.get("entries"), list) else None


def store_feed(data_dir, h, src, code, ents, now, save, by, keys=None):
    """Загруженная лента → документ monitor-feed@1: запись через hub-api (save) и копия в DATA. → документ.
    h — {key: код ленты (имя файла), name, class}; keys — держимые бумаги, которые делят ленту (поле keys).
    Ошибка записи (jobs.SaveError) уходит вызывающему; копия в DATA пишется только после удачной записи."""
    key = h["key"]
    rel = feed_rel(key)
    old = cached_feed(data_dir, key)
    entries = merge_entries([norm_entry(e) for e in ents], (old or {}).get("entries"), src)
    url = IF.company_url(code) if src == SRC_NEWS else None
    doc = {"schema": FEED_SCHEMA, "key": key, "name": h.get("name") or key, "class": h.get("class"), "source": src,
           "code": code, "url": url, "fetched_at": jobs.now_iso(now), "by": by, "entries": entries}
    if keys:
        doc["keys"] = sorted(keys)
    # записи не изменились — файл в библиотеке не переписывается (каждая запись оставляет копию прежней версии);
    # время проверки всё равно попадает в копию DATA, из неё — в индекс feeds signals.json и в ответ кнопки
    same = bool(old) and old.get("entries") == entries and old.get("source") == src and old.get("code") == code
    if not same:
        save(rel, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    _write_json(_cache_path(data_dir, key), doc)
    return doc


def news_window(sigs, now):
    """Окно новостей бумаги по её поводам: сигнал цены — от дня А до дня Б, иначе последние WINDOW_DAYS дней. Только
    stale — None (окна нет)."""
    reasons = [x for x in sigs if x.get("kind") != "stale"]
    if not reasons:
        return None
    until = jobs.now_iso(now)
    today = now.astimezone(MSK).date()
    pms = [x for x in reasons if x.get("kind") == "price_move" and _day(x.get("prev_date")) and _day(x.get("date"))]
    pm = next((x for x in pms if x.get("intraday")), None) or (pms[0] if pms else None)   # внутридневное — «до сейчас»
    if pm:
        start = pm["prev_date"]
        ser = pm.get("series") if isinstance(pm.get("series"), dict) else None
        if ser and _day(ser.get("base")):            # серия: начало окна — закрытие перед первым днём, не дальше 7 дней
            start = max(min(ser["base"], start), (today - timedelta(days=SERIES_MAX_DAYS)).isoformat())
        w = {"kind": "price", "from": start, "to": pm["date"], "until": until}
        if pm.get("intraday"):
            w["intraday"] = True
        return w
    return {"kind": "days", "days": WINDOW_DAYS, "from": (today - timedelta(days=WINDOW_DAYS)).isoformat(),
            "to": today.isoformat(), "until": until}


def widest(wins, now):
    """Окно группы эмитента — самое широкое из окон её бумаг: раннее начало, позднее окончание. Все окна цены — окно
    цены; иначе — окно дней от самого раннего начала."""
    wins = [w for w in wins if w]
    if not wins:
        return None
    if len(wins) == 1:
        return dict(wins[0])
    frm, to = min(w["from"] for w in wins), max(w["to"] for w in wins)
    if all(w["kind"] == "price" for w in wins):
        out = {"kind": "price", "from": frm, "to": to, "until": jobs.now_iso(now)}
        if any(w.get("intraday") for w in wins):
            out["intraday"] = True
        return out
    days = (date.fromisoformat(to) - date.fromisoformat(frm)).days
    return {"kind": "days", "days": days, "from": frm, "to": to, "until": jobs.now_iso(now)}


def group_entries(entries, win, new_ids=()):
    """Записи ленты (свежее сверху) → (записи с группой для signals.json, сколько записей окна не вошло)."""
    after, inside, before = [], [], []
    for e in entries:
        d = str(e.get("date") or "")
        if not _day(d):
            continue
        if win["kind"] == "price" and d > win["to"]:
            after.append(e)
        elif d >= win["from"]:
            inside.append(e)
        else:
            before.append(e)
    tag = lambda e, g: dict(e, group=g, **({"new": True} if str(e.get("id")) in new_ids else {}))   # noqa: E731
    listed = [tag(e, "after") for e in after] + [tag(e, "window") for e in inside]
    more = max(0, len(listed) - WINDOW_MAX)
    listed = listed[:WINDOW_MAX]
    if not inside:
        listed += [tag(e, "before") for e in before[:BEFORE_SHOWN]]
    return listed, more


# ─────────────────────────── сборка блоков signals.json ───────────────────────────
def attach_news(rec, fd, now, new_ids=(), off=False):
    """Окно новостей бумаги с поводом: window, news, news_more по её поводам и сохранённой ленте fd (или None).
    Поводы не пересчитываются; бумага только со stale — без окна. off — ленты выключены в настройках (шаг feeds): окно
    status off без записей (прежняя лента за свежую не выдаётся)."""
    rec.pop("news_more", None)
    rec["news"] = []
    win = news_window(rec.get("signals") or [], now)
    if not win:
        rec.pop("window", None)
        return rec
    if off:
        win.update(status="off", feed_at=None)
        rec["window"] = win
        return rec
    win.update(status="ok" if fd else "none", feed_at=(fd or {}).get("fetched_at"))
    if fd:
        rec["news"], more = group_entries(fd["entries"], win, new_ids)
        if more:
            rec["news_more"] = more
    rec["window"] = win
    return rec


def issuer_blocks(recs, fds, names, now, new_ids=None, off=False):
    """Группы эмитента для «Действий» (лента на эмитента): бумаги с поводом, у которых одна лента (group = код ленты),
    и их больше одной → {код: {name, keys, window (самое широкое), news, news_more?}}. Эмитент с одной бумагой — без
    блока: страница показывает бумагу как раньше. off — ленты выключены: окно status off без записей."""
    by = {}
    for r in recs:
        if r.get("group"):
            by.setdefault(r["group"], []).append(r)
    out = {}
    for fid, rs in by.items():
        if len(rs) < 2:
            continue
        fd = None if off else fds.get(fid)
        win = widest([news_window(r.get("signals") or [], now) for r in rs], now)
        blk = {"name": names.get(fid) or rs[0].get("name"), "keys": [r["key"] for r in rs]}
        if win:
            win.update(status="off" if off else "ok" if fd else "none", feed_at=(fd or {}).get("fetched_at"))
            if fd:
                blk["news"], more = group_entries(fd["entries"], win, (new_ids or {}).get(fid, ()))
                if more:
                    blk["news_more"] = more
            else:
                blk["news"] = []
            blk["window"] = win
        out[fid] = blk
    return out


def save_signals(data_dir, doc, save):
    """signals.json через hub-api (save — jobs.save: base_hash, при 409 повтор) и копия в DATA для дневной проверки и
    пересборки окна после загрузки ленты кнопкой."""
    save(OUT, json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    _write_json(Path(data_dir) / SIGNALS_COPY, doc)


def current_signals(data_dir, read=None):
    """Последний signals.json: копия в DATA, иначе файл библиотеки (read) — или None."""
    d = _read_json(Path(data_dir) / SIGNALS_COPY, None)
    if isinstance(d, dict) and d.get("schema") == SCHEMA:
        return d
    try:
        d = json.loads((read or (lambda rel: None))(OUT) or "null")
    except ValueError:
        return None
    return d if isinstance(d, dict) and d.get("schema") == SCHEMA else None


def last_limits_ok(prev):
    """Прошлый signals.json → дата (ГГГГ-ММ-ДД) последнего посчитанного блока лимитов: блок ok — дата файла, блок off —
    его last_ok; иначе None."""
    L = (prev or {}).get("limits") if isinstance(prev, dict) else None
    if not isinstance(L, dict):
        return None
    if L.get("status") == "ok":
        return str(prev.get("built_at") or prev.get("as_of") or "")[:10] or None
    if L.get("status") == "off":
        return L.get("last_ok")
    return None


def renew_feed_news(data_dir, fid, fd, now, save, read=None):
    """(H, решение владельца) Лента fid загружена (кнопкой «Обновить новости» или дневной проверкой) → у бумаг этой
    ленты в signals.json пересобираются window, news, news_more, группа эмитента и строки индекса feeds; поводы не
    пересчитываются. Файл пишется тем же путём (jobs.save: base_hash, конфликт — повтор). → True, если записан."""
    doc = current_signals(data_dir, read)
    if not doc:
        return False
    ix = doc.get("feeds") if isinstance(doc.get("feeds"), dict) else {}
    keys = {k for k, v in ix.items() if isinstance(v, dict) and (v.get("file") or k) == fid}
    recs = [r for r in doc.get("securities") or []
            if isinstance(r, dict) and ((r.get("group") or r.get("key")) == fid or r.get("key") in keys)]
    for k in keys:
        ix[k].update(feed="ok", fetched_at=fd.get("fetched_at"), n=len(fd.get("entries") or []))
    for r in recs:
        attach_news(r, fd, now)
        r["feed"] = "ok"
    names = {g: b.get("name") for g, b in (doc.get("issuers") or {}).items() if isinstance(b, dict)}
    iss = {g: b for g, b in (doc.get("issuers") or {}).items() if g != fid}
    iss.update(issuer_blocks([r for r in doc.get("securities") or [] if isinstance(r, dict) and r.get("group") == fid],
                             {fid: fd}, names, now))
    doc["issuers"] = iss
    if not recs and not keys:
        return False
    save_signals(data_dir, doc, save)
    return True


# ─────────────────────────── прогон ───────────────────────────
def run(root, data_dir, now, defs=None, cond_state=None, merge=None, holdings_fn=None, read=None, getter=None,
        iss=None, save=None, sleep=time.sleep, clock=time.monotonic, gate=None, settings=None, snapshot_fn=None,
        emitters=None, manual=False, ratings_get=None, ratings_gates=None, run_mark=None, liq_get=None, df_get=None):
    """→ (итог для журнала {status, …}, документ signals.json). run_mark — поле run файла (notifier.run_monitor: начало
    всего прохода, finished_at null — факторы и проход 2 ещё впереди; страница по нему ждёт конец разбора новостей). Всё внешнее подменяется: holdings_fn() — строки снапшота,
    read(rel) — файл Claude-Memory, getter(url) — страница ленты, iss(url) — ответ ISS bondization, save(rel, text) —
    запись через hub-api с base_hash (и signals.json, и файлы лент), sleep — пауза между страницами, clock — бюджет сети,
    gate — общий затвор пауз к smart-lab (notifier передаёт FEED_GATE; нет — только своя пауза). defs/cond_state/merge —
    как у report_feed (определения и состояние условий notifier.load_conditions, conditions_merge.merge); defs None —
    условия не читаются. settings — секция monitor настроек хаба (hub_settings.monitor_from; None — числа из кода);
    snapshot_fn() — последний снапшот для флага свободных денег (None — last_snapshot(root)); emitters(url) — поиск ISS
    кода эмитента облигаций (None при подменённом iss — без поиска, при боевом — iss_get). manual — кнопка «Обновить»
    блока: отметку «сегодня уже проходил» обходит, ленты, загруженные меньше MANUAL_FRESH_MIN минут назад, не
    перезапрашивает; общий предел страниц тот же. ratings_get(url) — страница выпуска для шага рейтингов (monitor_ratings;
    None при подменённом iss — шаг не идёт, при боевом — monitor_ratings.http_get), ratings_gates — {сайт: PaceGate};
    liq_get(url) — история торгов ISS для «дней выхода» (liquidity; None при подменённом iss — шага нет, при боевом — iss_get);
    df_get(url) — описание выпуска ISS для признаков дефолта (monitor_default_flags; то же правило)."""
    started = clock()
    cfg = settings if isinstance(settings, dict) else hub_settings.monitor_from(None)

    def on(step_key):
        """Шаг включён в «Настройки → Монитор» (нет поля — включён)."""
        return cfg.get(step_key, True) is not False
    today = now.astimezone(MSK).date()
    t_iso = today.isoformat()
    read = read or root_reader(root)
    save = save or jobs.save
    data_dir = Path(data_dir)
    raw_hs = holdings_fn() if holdings_fn else prices_job.holdings(root)
    hs = held(raw_hs)
    sig = {h["key"]: [] for h in hs}
    sources = []
    if emitters is None and iss is None:
        emitters = iss_get
    if liq_get is None and iss is None:
        liq_get = iss_get
    if df_get is None and iss is None:
        df_get = iss_get
    if ratings_get is None and iss is None:
        import monitor_ratings
        ratings_get = monitor_ratings.http_get

    def src(name, errs):
        s = {"name": name, "ok": not errs}
        if errs:
            s["error"] = "; ".join(errs[:5]) + (f" и ещё {len(errs) - 5}" if len(errs) > 5 else "")
        sources.append(s)

    # 1. цены (порог строки — из настроек «Монитор», серия дней подряд)
    rows, perr = price_rows(read, today.year)
    moves, as_of = price_moves(hs, rows, cfg["row_pct"])
    if on("prices"):
        for k, s in moves.items():
            sig[k].append(s)
        if not perr and len(rows) < 2:
            perr = "в дневном ряду меньше двух дней"
        src("Portfolio/prices: дневной ряд", [perr] if perr else [])

    # условия — одно чтение для сроков (3) и плана на освободившиеся деньги облигаций (2, reinvest)
    cond_rows, cond_err = None, None
    if defs is not None and merge is not None:
        try:
            cond_rows = merge(defs, cond_state or {"events": []}, t_iso)
        except Exception as e:  # noqa: BLE001
            cond_err = f"{type(e).__name__}: {e}"[:200]
    plans = reinvest_plans(hs, cond_rows)

    # 2. облигации (выключатель bond_calendar): выключен — запросов нет, кэш графика не трогается (разбор облигаций читает
    # прежний с его датой и помечает это в gaps), сроков оферт и поводов bond_calendar нет
    secids, bond_err_keys, offers, bdays = bond_secids(read), set(), [], cfg["bond_days"]
    cache_p = data_dir / BONDS_CACHE
    bcache = _read_json(cache_p, {})
    bcache = {k: v for k, v in bcache.items() if isinstance(v, dict) and v.get("day") == t_iso}
    berrs = []
    for h in (hs if on("bond_calendar") else []):
        if h["class"] != "bond" or not h["isin"]:
            continue
        sid = secids.get(h["isin"], h["isin"])
        ent = bcache.get(sid)
        if ent is not None and not ent.get("error") and "offers" not in ent:
            ent = None                      # запись до появления сроков оферт — перечитать
        if ent is None:
            if clock() - started > NET_BUDGET_SEC:
                ent = {"day": t_iso, "events": None, "error": "не успели: бюджет времени сети исчерпан"}
            else:
                try:
                    text = (iss or iss_get)(ISS_URL.format(secid=sid))
                    ent = {"day": t_iso, "events": parse_bondization(text, today, max(bdays, BOND_DAYS)),
                           "offers": parse_offers(text, today), "error": None}
                except Exception as e:  # noqa: BLE001 — сеть, HTTP, разбор: ошибка источника по этой бумаге
                    ent = {"day": t_iso, "events": None, "error": f"{type(e).__name__}: {e}"[:200]}
                if not str(ent.get("error") or "").startswith("не успели"):
                    bcache[sid] = ent
        if ent.get("error"):
            berrs.append(f"{h['key']}: {ent['error']}")
            bond_err_keys.add(h["key"])
            continue
        offers.extend({"key": h["key"], "name": h["name"], **o} for o in ent.get("offers") or [])
        end = (today + timedelta(days=bdays)).isoformat()
        evs = [e for e in ent.get("events") or [] if e.get("date", "") <= end]
        rs = bond_reasons(evs, plans.get(h["key"]))
        if rs:
            sig[h["key"]].append(_bond_signal(rs, plans.get(h["key"])))
    if on("bond_calendar"):
        _write_json(cache_p, bcache)
        src("MOEX ISS: график облигаций", berrs)

    # 3. условия (выключатель cond_deadlines)
    if not on("cond_deadlines"):
        pass
    elif defs is None or merge is None:
        src("Portfolio/conditions.yaml: условия", ["условия не читаются"])
    elif cond_err:
        src("Portfolio/conditions.yaml: условия", [cond_err])
    else:
        for k, ss in condition_deadlines(hs, cond_rows, today, cfg["cond_days"], _hurdle_ids(defs)).items():
            sig[k].extend(ss)
        src("Portfolio/conditions.yaml: условия", [])

    # 4. отчёты (выключатель report_signals)
    if on("report_signals"):
        rcache = _read_json(data_dir / REPORTS_CACHE, None)
        rerr = []
        if not isinstance(rcache, dict) or not isinstance(rcache.get("rows"), list):
            rerr.append("нет кэша таблицы отчётов (задача reports ещё не отработала)")
        else:
            fd = _day(rcache.get("fetched_at"))
            if fd is None or (today - fd).days > 1:
                rerr.append(f"кэш таблицы отчётов от {_dm(fd.isoformat()) if fd else '?'} — свежей загрузки нет")
            for k, ss in report_signals(hs, rcache, today).items():
                sig[k].extend(ss)
        src("smart-lab: таблица отчётов (кэш)", rerr)

    # 4а. свободные деньги (уровень портфеля, без push)
    snap_err, snap_doc = None, None
    try:
        snap_doc = (snapshot_fn or (lambda: last_snapshot(root)))()
    except Exception as e:  # noqa: BLE001 — сбой чтения снапшота не роняет сигналы
        snap_err = f"{type(e).__name__}: {e}"[:200]
    try:
        if snap_err:
            raise RuntimeError(snap_err)
        cash = cash_block(snap_doc, cfg["cash_pct"], cfg["cash_flag"])
    except Exception as e:  # noqa: BLE001 — сбой флага не роняет сигналы
        cash = {"status": "none", "text": "свободные деньги: снапшот не прочитан", "error": f"{type(e).__name__}: {e}"[:200]}

    # 4б. дни выхода из позиции (liquidity): оборот по истории ISS; сбой не роняет остальные сигналы
    liq = None
    if not on("liquidity"):
        liq = {"status": "off", "text": OFF_TEXT}
    elif liq_get is not None:
        import liquidity as LQ
        try:
            lres = LQ.step(data_dir, today, hs, raw_hs, lambda h: secids.get(h.get("isin"), h["key"]) if h["class"] == "bond" else h["key"],
                           liq_get, sleep=sleep, clock=clock)
            liq = LQ.block(lres, jobs.now_iso(now))
            src("MOEX ISS: оборот бумаг (дни выхода)", lres["errors"])
        except Exception as e:  # noqa: BLE001
            src("MOEX ISS: оборот бумаг (дни выхода)", [f"{type(e).__name__}: {e}"[:200]])

    # 5. ленты эмитента: привязка бумаг к лентам (ручная таблица → код эмитента ISS → как раньше), запрос — на ленту
    st = _read_json(data_dir / STATE, {})
    st = st if isinstance(st, dict) else {}
    ids, ids_hash = load_ids(read)
    ofz = ofz_isins(read)
    icache_p = data_dir / MI.CACHE
    icache = _read_json(icache_p, {})
    icache = icache if isinstance(icache, dict) else {}
    iss_n = 0
    feeds_on = on("feeds")
    if emitters is not None and (feeds_on or on("limits")):     # привязка к эмитенту нужна и лентам, и лимитам
        bonds = [h["isin"] for h in hs if h["class"] == "bond" and h.get("isin") and IF.ISIN_RE.match(h["isin"])
                 and h["isin"] not in ofz and not ids.get(h["key"])]
        iss_n = MI.refresh(bonds, icache, today, emitters, sleep=sleep, clock=clock, budget_end=started + NET_BUDGET_SEC)
        _write_json(icache_p, icache)
    res = resolve_feeds(hs, ids, ofz, icache, unknown_codes(st, ids_hash))
    same_day = st.get("feed_day") == t_iso and not manual
    feed, ferrs = {}, {SRC_NEWS: [], SRC_FORUM: []}
    feeds, new_ids, serrs = {}, {}, []
    groups = {}                                  # код ленты → {src, code, members: [h]}
    for h in hs:
        r = res.get(h["key"])
        if r is None:
            feed[h["key"]] = "no_id"
            continue
        g = groups.setdefault(r["fid"], {"src": r["src"], "code": r["code"], "members": [], "how": r["how"]})
        g["members"].append(h)
    cand = []
    for fid, g in groups.items():
        fst = feed_state(st, fid)
        unk = fst.get("unknown") or {}
        if g["src"] == SRC_NEWS and unk.get("code") == g["code"] and unk.get("ids_hash") == ids_hash:
            for h in g["members"]:
                feed[h["key"]] = "unknown_id"
            continue
        cand.append(fid)
    feeds_all = cfg.get("feeds_all", True) is not False
    stale = {}
    if not feeds_all and feeds_on:     # прежний отбор: «давно не проверялась» — причина обхода (состояние читается то же)
        for fid in cand:
            last = _day(feed_state(st, fid).get("checked_at"))
            if last is None or (today - last).days > STALE_DAYS:
                stale[fid] = last
    has_sig = lambda fid: any(sig[h["key"]] for h in groups[fid]["members"])   # noqa: E731
    selected = [fid for fid in cand if feeds_on and (feeds_all or has_sig(fid) or fid in stale)]
    if not feeds_on:                   # ленты выключены в настройках: ни одной загрузки, у бумаг с лентой — feed off
        for fid in cand:
            for h in groups[fid]["members"]:
                feed[h["key"]] = "off"

    def order(fid):
        last = _day(feed_state(st, fid).get("checked_at"))
        return (0 if has_sig(fid) else 1, last.isoformat() if last else "", fid)
    selected.sort(key=order)
    fetcher = IF.Fetcher(getter=getter, max_pages=FEED_MAX_PAGES, pause=FEED_PAUSE_SEC, sleep=sleep, gate=gate)
    fstat, forum_seen = {}, []
    if same_day:                       # повтор в тот же день: проверенное сегодня — из состояния, лента — из копии в DATA
        for fid in cand:
            fst = feed_state(st, fid)
            if fst.get("last_day") == t_iso:
                fstat[fid] = fst.get("last_feed") or "ok"
    for fid in selected:
        g, fst = groups[fid], feed_state(st, fid)
        if same_day:
            fstat.setdefault(fid, "deferred")
            continue
        if manual:                     # кнопка «Обновить»: свежую (меньше часа) ленту не перезапрашиваем
            try:
                age = (now - datetime.fromisoformat(fst.get("checked_at"))).total_seconds()
            except (TypeError, ValueError):
                age = None
            if age is not None and 0 <= age < MANUAL_FRESH_MIN * 60:
                fstat[fid] = "ok"
                continue
        if clock() - started > NET_BUDGET_SEC:
            fstat[fid] = "deferred"
            continue
        try:
            ents = fetch_feed(fetcher, g["src"], g["code"], fst, today)
        except IF.LimitReached:
            fstat[fid] = "deferred"
            continue
        except IF.UnknownCompany as e:
            fstat[fid] = "unknown_id"
            fst["unknown"] = {"code": g["code"], "ids_hash": ids_hash, "at": jobs.now_iso(now), "why": str(e)[:200]}
        except (IF.FeedError, ValueError) as e:
            fstat[fid] = "error"
            ferrs[g["src"]].append(f"{fid} ({g['code']}): {e}"[:240])
        else:
            fstat[fid] = "ok"
            if g["src"] != SRC_NEWS:
                forum_seen.append((fid, g["code"], fst.get("forum_items") or 0))
            fst.pop("unknown", None)
            fst["checked_at"] = jobs.now_iso(now)
            new_ids[fid] = {str(e["id"]) for e in new_entries(ents, fst, g["src"], today)}
            if feed_rel(fid):
                lead = next((h for h in g["members"] if h["key"] == fid), None)
                name = (lead or {}).get("name") or (res[g["members"][0]["key"]].get("issuer_name")) or g["members"][0]["name"]
                meta = {"key": fid, "name": name, "class": (lead or g["members"][0])["class"]}
                try:
                    feeds[fid] = store_feed(data_dir, meta, g["src"], g["code"], ents, now, save, "monitor",
                                            keys=[h["key"] for h in g["members"]])
                except Exception as e:  # noqa: BLE001 — запись ленты не роняет сигналы
                    serrs.append(f"{fid}: {type(e).__name__}: {e}"[:240])
        fst["last_day"], fst["last_feed"] = t_iso, fstat[fid]
        fst.pop("last_news", None)
    if len(forum_seen) >= FORUM_EMPTY_MIN and not any(n for _, _, n in forum_seen):
        for fid, code, _ in forum_seen:    # пусты все ленты форума разом — это смена разметки, а не тишина
            fstat[fid] = feed_state(st, fid)["last_feed"] = "error"
            ferrs[SRC_FORUM].append(f"{fid} ({code}): в ленте нет ни одной записи — так у всех лент форума за проход")
    for fid in cand:
        for h in groups[fid]["members"]:
            if fid in fstat:
                feed[h["key"]] = fstat[fid]
        if fid in stale and fstat.get(fid) != "ok":
            last = stale[fid]
            for h in groups[fid]["members"]:
                sig[h["key"]].append({"kind": "stale", "text": (f"лента не проверялась с {_dm(last.isoformat())} ({(today - last).days} дн.)"
                                                                if last else "лента ещё не проверялась"),
                                      **({"date": last.isoformat()} if last else {})})
    # 5в. ленты кандидатов плана (plan_candidates): та же загрузка и тот же предел страниц прохода, но без поводов, окна
    # новостей и push; в индекс feeds они не идут (monitor_events по нему размечает ленты моделью — у кандидатов разметки
    # нет), их индекс — candidate_feeds. Лента общая с держимой бумагой эмитента — уже загружена выше, без запроса
    cand_index = {}
    cands = plan_candidates(read, raw_hs)
    cres = resolve_feeds(cands, ids, ofz, icache, unknown_codes(st, ids_hash)) if cands else {}
    for h in cands:
        k, r = h["key"], cres.get(h["key"])
        if r is None:
            cand_index[k] = {"feed": "no_id", "file": None, "fetched_at": None, "n": 0}
            continue
        fid = r["fid"]
        if fid in groups:
            fd = feeds.get(fid) or cached_feed(data_dir, fid) or {}
            cand_index[k] = {"feed": fstat.get(fid) or ("skipped" if feeds_on else "off"), "file": fid if feed_rel(fid) else None, "shared": True,
                             "fetched_at": fd.get("fetched_at"), "n": len(fd.get("entries") or [])}
            continue
        fst = feed_state(st, fid)
        unk = fst.get("unknown") or {}
        status = None
        if unk.get("code") == r["code"] and unk.get("ids_hash") == ids_hash:
            status = "unknown_id"
        elif not feeds_on:
            status = "off"
        elif same_day or manual:
            status = fst.get("last_feed") if fst.get("last_day") == t_iso else "deferred"
        elif clock() - started > NET_BUDGET_SEC:
            status = "deferred"
        else:
            try:
                ents = fetch_feed(fetcher, r["src"], r["code"], fst, today)
            except IF.LimitReached:
                status = "deferred"
            except IF.UnknownCompany as e:
                status = "unknown_id"
                fst["unknown"] = {"code": r["code"], "ids_hash": ids_hash, "at": jobs.now_iso(now), "why": str(e)[:200]}
            except (IF.FeedError, ValueError) as e:
                status = "error"
                ferrs[r["src"]].append(f"{fid} ({r['code']}, кандидат плана): {e}"[:240])
            else:
                status = "ok"
                fst.pop("unknown", None)
                fst["checked_at"] = jobs.now_iso(now)
                if feed_rel(fid):
                    try:
                        feeds[fid] = store_feed(data_dir, {"key": fid, "name": h["name"], "class": "stock"}, r["src"],
                                                r["code"], ents, now, save, "monitor", keys=[k])
                    except Exception as e:  # noqa: BLE001 — запись ленты не роняет сигналы
                        serrs.append(f"{fid}: {type(e).__name__}: {e}"[:240])
            if status != "off":
                fst["last_day"], fst["last_feed"] = t_iso, status
        fd = feeds.get(fid) or cached_feed(data_dir, fid) or {}
        cand_index[k] = {"feed": status, "file": fid if feed_rel(fid) else None, "fetched_at": fd.get("fetched_at"),
                         "n": len(fd.get("entries") or []), "source": r.get("src"), "code": r.get("code")}
    if not same_day and not manual and feeds_on:
        st["feed_day"] = t_iso
    st.update(schema="monitor-state@2", ids_hash=ids_hash)
    _write_json(data_dir / STATE, st)
    used = {groups[fid]["src"] for fid in selected}
    for sname in (SRC_NEWS, SRC_FORUM):
        if sname in used or ferrs[sname]:
            src(f"{sname}: лента эмитента", ferrs[sname])
    if feeds or serrs:
        src(f"{FEEDS_DIR}: ленты бумаг", serrs)
    if emitters is not None:
        bad = [i for i, v in (icache.get("bonds") or {}).items() if isinstance(v, dict) and v.get("error")
               and v.get("day") == t_iso]
        src("MOEX ISS: код эмитента", [f"{i}: {icache['bonds'][i]['error']}" for i in bad])

    # 5а. кредитные рейтинги облигаций (monitor_ratings, решение владельца): поводы rating, сверка, push наружу
    rating = None
    if ratings_get is not None and cfg.get("ratings", True) is not False:
        import monitor_ratings as MR
        snap_r = {str(r.get("ticker")): r.get("credit_rating_file") for r in raw_hs or [] if isinstance(r, dict)}
        try:
            rating = MR.step(data_dir, now, hs, ofz, cfg, fetch=ratings_get, gates=ratings_gates, sleep=sleep, clock=clock,
                             save=save, fids={k: (v or {}).get("fid") for k, v in res.items()}, snap=snap_r,
                             price_keys=[k for k, ss in sig.items() if any(x.get("kind") == "price_move" for x in ss)])
        except Exception as e:  # noqa: BLE001 — сбой шага рейтингов не роняет остальные сигналы
            src("кредитные рейтинги", [f"{type(e).__name__}: {e}"[:200]])
        else:
            for k, ss in rating["signals"].items():
                if k in sig:
                    sig[k].extend(ss)
            for name, errs in rating["sources"]:
                src(name, errs)

    # 5б. лимиты на эмитента от всего портфеля (monitor_limits, решение владельца): по снапшоту, привязке лент, рейтингам
    # выключатель limits: блок status off без данных (вчерашние группы за сегодняшние не выдаются); last_ok — дата
    # последнего посчитанного блока (прошлый signals.json), чтобы страница и разбор могли назвать, от какого дня данные
    limits = None
    if not on("limits"):
        limits = {"schema": "issuer-limits@1", "status": "off", "at": jobs.now_iso(now), "text": OFF_TEXT,
                  "last_ok": last_limits_ok(current_signals(data_dir))}
    else:
        try:
            import monitor_limits as ML
            limits = ML.step(snap_doc if not snap_err else None, res, read, data_dir, TYPES)
        except Exception as e:  # noqa: BLE001 — сбой расчёта лимитов не роняет сигналы
            src("лимиты на эмитента", [f"{type(e).__name__}: {e}"[:200]])

    # 5в. признаки дефолта биржи у держимых облигаций (с ИИС-3) и других выпусков их эмитентов (monitor_default_flags, этап 2а
    # постановки ступеней рейтинга §8): в блок limits; не больше 40 запросов, пауза 1 с, кэш сутки; сбой не роняет проход
    df_push = None
    if isinstance(limits, dict) and limits.get("status") == "ok" and not on("default_flags"):
        limits["default_check"] = {"schema": "default-flags@1", "status": "off", "at": jobs.now_iso(now), "text": OFF_TEXT}
    elif df_get is not None and isinstance(limits, dict) and limits.get("status") == "ok":
        try:
            import monitor_default_flags as MDF
            _, df_errs = MDF.step(limits, read, data_dir, now, df_get, sleep=sleep, clock=clock)
            if cfg.get("push_default", True) is not False:
                df_push = MDF.push_events(limits)
        except Exception as e:  # noqa: BLE001
            df_errs = [f"{type(e).__name__}: {e}"[:200]]
            limits["default_check"] = {"schema": "default-flags@1", "status": "error", "at": jobs.now_iso(now),
                                       "error": df_errs[0]}
        src("MOEX ISS: признаки дефолта", df_errs)

    # 6. окно новостей по бумагам с поводом; группы эмитента; индекс лент для карточки
    fids = {h["key"]: (res.get(h["key"]) or {}).get("fid") for h in hs}
    fds = {}
    for fid in set(x for x in fids.values() if x):
        fds[fid] = feeds.get(fid) or cached_feed(data_dir, fid)
    names = {}
    for fid, g in groups.items():
        lead = next((h for h in g["members"] if h["key"] == fid), None)
        names[fid] = (lead or {}).get("name") or res[g["members"][0]["key"]].get("issuer_name") or g["members"][0]["name"]
    out_secs = []
    for h in hs:
        k = h["key"]
        if not sig[k]:
            continue
        fid = fids.get(k)
        rec = {"key": k, "name": h["name"], "class": h["class"], "signals": sig[k], "news": [],
               "checked_at": feed_state(st, fid).get("checked_at") if fid else None, "feed": feed.get(k, "no_id")}
        if fid:
            rec["group"] = fid
        attach_news(rec, fds.get(fid) if fid else None, now, new_ids.get(fid, ()), off=not feeds_on)
        out_secs.append(rec)
    issuers = issuer_blocks(out_secs, fds, names, now, new_ids, off=not feeds_on)
    index = {}
    for h in hs:
        k, fid = h["key"], fids.get(h["key"])
        if not feed_rel(k) and not (fid and feed_rel(fid)):
            continue
        r, fd = res.get(k) or {}, fds.get(fid) or {}
        index[k] = {"feed": feed.get(k) or "skipped", "fetched_at": fd.get("fetched_at"), "n": len(fd.get("entries") or []),
                    "file": fid if fid and feed_rel(fid) else None, "source": r.get("src"), "code": r.get("code"),
                    "how": r.get("how"), "name": h["name"], "class": h["class"],
                    # государственная облигация: эмитента с лентой нет и привязывать нечего (таблица «Настройки → Монитор»)
                    "gov": bool(h.get("isin") and h["isin"] in ofz)}
    cov = {"held": len(hs), "selected": sum(len(groups[f]["members"]) for f in selected),
           "fetched": sum(len(groups[f]["members"]) for f in selected if fstat.get(f) == "ok" and not same_day),
           "deferred": sum(1 for v in feed.values() if v == "deferred"),
           "no_id": sum(1 for v in feed.values() if v == "no_id"),
           "unknown_id": sum(1 for v in feed.values() if v == "unknown_id"),
           "errors": len({k for k, v in feed.items() if v == "error"} | bond_err_keys),
           "feeds": len(groups)}
    doc = {"schema": SCHEMA, "built_at": jobs.now_iso(now), "as_of": as_of,
           "thresholds": {"price_move_pct": {c: str(v) for c, v in cfg["row_pct"].items()}, "bond_calendar_days": bdays,
                          "condition_days": cfg["cond_days"], "report_days": REPORT_DAYS, "stale_days": STALE_DAYS,
                          "first_news_days": FIRST_NEWS_DAYS, "feed_max_pages": FEED_MAX_PAGES,
                          "feed_pause_sec": str(Decimal(str(FEED_PAUSE_SEC))), "window_days": WINDOW_DAYS,
                          "window_max": WINDOW_MAX, "before_shown": BEFORE_SHOWN, "feed_keep": FEED_KEEP,
                          "cash_pct": str(cfg["cash_pct"]), "series_max_days": SERIES_MAX_DAYS,
                          "feeds_all": feeds_all},
           "portfolio": {"cash": cash, "offers": offers, **({"liquidity": liq} if liq is not None else {})}, "securities": out_secs, "issuers": issuers, "feeds": index,
           "candidate_feeds": cand_index, "coverage": cov,
           "sources": sources, "by": "button" if manual else "schedule"}
    doc["steps_off"] = [k for k in STEP_KEYS if not on(k)]     # шаги, выключенные в «Настройки → Монитор»
    if isinstance(run_mark, dict):
        doc["run"] = dict(run_mark)
    if limits is not None:            # лимиты на эмитента — находки и запрет докупки, не поводы (monitor_limits)
        doc["limits"] = limits
    if rating is not None:            # сверка источников рейтинга и снапшота — находки, не поводы (страница покажет позже)
        doc["rating_checks"] = {"built_at": jobs.now_iso(now), "items": rating["checks"], "coverage": rating["coverage"]}
    save_signals(data_dir, doc, save)
    summ = {"status": "ok" if all(s["ok"] for s in sources) else "partial", "securities": len(out_secs),
            "pages": fetcher.requests, "iss_lookups": iss_n, "same_day": same_day, "feeds_saved": len(feeds),
            "candidates": len(cand_index),
            "feeds_all": feeds_all, **cov}
    if rating is not None:
        summ["ratings"] = {k: v for k, v in rating["coverage"].items() if k != "out_of_turn"}
        summ["rating_pushes"] = rating["pushes"]       # notifier.run_monitor забирает и отправляет (вид rating_change)
    if isinstance(limits, dict) and isinstance(limits.get("default_check"), dict):
        dc = limits["default_check"]
        summ["default_flags"] = {k: dc.get(k) for k in ("status", "requests", "left")}
    if df_push is not None:
        summ["default_pushes"] = df_push       # notifier.run_monitor забирает и отправляет (вид default_flag)
    if doc["steps_off"]:
        summ["steps_off"] = list(doc["steps_off"])
    if manual:
        summ["by"] = "button"
    return summ, doc


def run_allowed(data_dir, now):
    """Кнопка «Проверить сейчас» блока «Сигналы монитора»: не чаще раза в RUN_MANUAL_MIN минут. → (True, None) | (False, тело 429).
    Отметка ставится до прохода (сбой прохода повтор раньше срока не разрешает — как у «Обновить новости»)."""
    marks = _read_json(Path(data_dir) / RUN_STATE, {})
    marks = marks if isinstance(marks, dict) else {}
    try:
        wait = RUN_MANUAL_MIN * 60 - (now - datetime.fromisoformat(marks.get("at"))).total_seconds()
    except (TypeError, ValueError):
        wait = 0
    if wait > 0:
        nxt = now + timedelta(seconds=wait)
        mins = int(-(-wait // 60))
        return False, {"ok": False, "retry_after": int(wait) + 1, "retry_min": mins, "next_at": jobs.now_iso(nxt),
                       "error": f"запускать монитор можно не чаще раза в {RUN_MANUAL_MIN} минут: можно через {mins} мин "
                                f"(в {nxt.astimezone(MSK):%H:%M})"}
    _write_json(Path(data_dir) / RUN_STATE, {"at": jobs.now_iso(now)})
    return True, None


# ─────────────────────────── кнопка «Обновить новости» ───────────────────────────
def refresh_feed(root, data_dir, now, key, holdings_fn=None, read=None, getter=None, save=None, sleep=time.sleep,
                 gate=None):
    """Кнопка «Обновить новости» карточки бумаги: лента эмитента бумаги сейчас → (код, тело). Модели нет; задача monitor
    может быть выключена (JOBS_OFF) — это действие человека. Замки (не вместе с проходом монитора, по одной загрузке)
    держит notifier.feed_refresh. Лента — та же, что у прохода (ручная таблица → код эмитента из кэша ISS → как раньше);
    ISS кнопка не спрашивает. Ограничение частоты — на ленту: бумаги одного эмитента делят и ленту, и 10 минут.
    После загрузки окно новостей бумаг этой ленты в signals.json пересобирается (renew_feed_news, H).
    400 — ключ не годится; 404 — бумаги нет в портфеле (feed not_held), ленты у бумаги нет (feed no_id: фонд, ОФЗ без кода
    в таблице лент) или smartlab.news не знает код (feed unknown_id); 429 — чаще раза в REFRESH_MIN минут на ленту
    (retry_after, retry_min, next_at; отметка ставится до запроса); 502 — лента не загрузилась или не записалась (прежняя
    лента остаётся). 200 — {ok, key, file, feed: документ monitor-feed@1, signals: пересобран ли signals.json}."""
    if not isinstance(key, str) or not FEED_KEY_RE.match(key):
        return 400, {"ok": False, "error": "ключ бумаги: латиница, цифры, «_», «-», до 32 знаков"}
    read = read or root_reader(root)
    save = save or jobs.save
    data_dir = Path(data_dir)
    today = now.astimezone(MSK).date()
    hs = held(holdings_fn() if holdings_fn else prices_job.holdings(root))
    h = next((x for x in hs if x["key"] == key), None)
    if h is None:
        return 404, {"ok": False, "feed": "not_held", "error": "бумаги нет в портфеле — ленту монитор ведёт только по держимым бумагам"}
    ids, ids_hash = load_ids(read)
    st = _read_json(data_dir / STATE, {})
    st = st if isinstance(st, dict) else {}
    res = resolve_feeds(hs, ids, ofz_isins(read), _read_json(data_dir / MI.CACHE, {}), unknown_codes(st, ids_hash))
    r = res.get(key)
    if r is None:
        return 404, {"ok": False, "feed": "no_id", "error": "ленты нет: у фонда и ОФЗ нет страницы эмитента, а кода бумаги "
                                                            "в таблице лент Portfolio/monitor/issuer-ids.json нет"}
    sname, code, fid = r["src"], r["code"], r["fid"]
    marks = _read_json(data_dir / REFRESH_STATE, {})
    marks = marks if isinstance(marks, dict) else {}
    last = marks.get(fid)
    try:
        wait = REFRESH_MIN * 60 - (now - datetime.fromisoformat(last)).total_seconds() if last else 0
    except (TypeError, ValueError):
        wait = 0
    if wait > 0:
        nxt = now + timedelta(seconds=wait)
        mins = int(-(-wait // 60))
        return 429, {"ok": False, "retry_after": int(wait) + 1, "retry_min": mins, "next_at": jobs.now_iso(nxt), "file": fid,
                     "error": f"обновлять ленту эмитента можно не чаще раза в {REFRESH_MIN} минут: можно через {mins} мин "
                              f"(в {nxt.astimezone(MSK):%H:%M})"}
    marks[fid] = jobs.now_iso(now)
    _write_json(data_dir / REFRESH_STATE, marks)
    fst = feed_state(st, fid)
    fetcher = IF.Fetcher(getter=getter, max_pages=REFRESH_MAX_PAGES, pause=FEED_PAUSE_SEC, sleep=sleep, gate=gate)
    try:
        ents = fetch_feed(fetcher, sname, code, fst, today)
    except IF.UnknownCompany as e:
        fst["unknown"] = {"code": code, "ids_hash": ids_hash, "at": jobs.now_iso(now), "why": str(e)[:200]}
        _write_json(data_dir / STATE, st)
        return 404, {"ok": False, "feed": "unknown_id", "error": f"smartlab.news не знает код «{code}» — поправь привязку "
                                                                 "в «Настройки → Монитор» хаба"}
    except (IF.FeedError, ValueError) as e:
        _write_json(data_dir / STATE, st)          # slug эмитента облигации мог запомниться до сбоя ленты
        return 502, {"ok": False, "error": f"лента не загрузилась: {e}"[:300]}
    fst.pop("unknown", None)
    fst["checked_at"] = jobs.now_iso(now)
    _write_json(data_dir / STATE, st)
    members = [x for x in hs if (res.get(x["key"]) or {}).get("fid") == fid]
    lead = next((x for x in members if x["key"] == fid), None)
    meta = {"key": fid, "name": (lead or {}).get("name") or r.get("issuer_name") or h["name"], "class": (lead or h)["class"]}
    try:
        doc = store_feed(data_dir, meta, sname, code, ents, now, save, "button", keys=[x["key"] for x in members])
    except Exception as e:  # noqa: BLE001 — запись через hub-api: прежняя лента остаётся
        return 502, {"ok": False, "error": f"лента загружена, но не записана: {type(e).__name__}: {e}"[:300]}
    try:
        renewed = renew_feed_news(data_dir, fid, doc, now, save, read)
    except Exception:  # noqa: BLE001 — лента записана; окно на «Действиях» обновит следующий проход
        renewed = False
    return 200, {"ok": True, "key": key, "file": fid, "feed": doc, "signals": renewed}


def check_code(code, getter=None, sleep=time.sleep, gate=None):
    """Проверка кода smartlab.news для таблицы привязок (по запросу hub-api): один запрос через общий
    затвор. → (200, {ok, code, name}) | (404, {unknown}) | (400 — код не того вида) | (502 — страница не загрузилась)."""
    if not isinstance(code, str) or not IF.COMPANY_CODE_RE.match(code):
        return 400, {"ok": False, "error": "код — латиница, цифры, «_», «-», до 32 знаков"}
    fetcher = IF.Fetcher(getter=getter, max_pages=1, pause=FEED_PAUSE_SEC, sleep=sleep, gate=gate)
    try:
        parsed = IF.parse_company_news(fetcher.get(IF.company_url(code)))
    except IF.UnknownCompany as e:
        return 404, {"ok": False, "unknown": True, "error": str(e)[:200]}
    except (IF.FeedError, ValueError) as e:
        return 502, {"ok": False, "error": f"страница smartlab.news не загрузилась: {e}"[:300]}
    return 200, {"ok": True, "code": code, "name": parsed.get("name"), "entries": len(parsed.get("entries") or [])}
