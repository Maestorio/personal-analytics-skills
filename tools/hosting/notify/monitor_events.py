"""Монитор событий, проход 2: разметка новых заголовков лент эмитента моделью (решения владельца).

Проход строится ОТ СОБЫТИЯ, а не от реакции цены: модель каждый день смотрит НОВЫЕ заголовки ленты каждого эмитента и
отмечает, какие из них — значимое событие и какого типа (кодлист EVENT_TYPES). Цену модель не видит вообще: вход
собирается только из разрешённых полей (id, дата, время, заголовок, тип записи ленты; название эмитента, вид бумаг,
сегодняшняя дата, открытые условия владельца вида event), записи о движении цены («Причина роста/падения», «акции
выросли на …») код отбрасывает до сборки (price_headline). Цену к событию прикладывает код (event_price).

Когда: после утреннего прохода монитора (все ленты индекса signals.json) и после дневной проверки цен (только перечитанные
ленты) — notifier.run_monitor / run_intraday. Гейты (gates): `llm_enabled` И `monitor.llm_news` в _hub/settings.json,
каталог моделей читается, роль FIRST_ROLE есть, ключ в окружении, бюджет не исчерпан. Иначе — ни одного вызова, причина
в сводке прохода (status skip, reason).

Новые заголовки — те, которых нет в состоянии DATA/monitor-events-state.json (по ленте: id → дата разметки | pre | price |
failed). Первый запуск по ленте размечает только записи за FIRST_DAYS дней, остальные — «pre» (до начала разметки).
Пачка — до BATCH_MAX заголовков на вызов, свежие первыми. Нет новых — нет вызова.

Раскрытие без сути («Решения совета директоров», «События, оказывающие влияние…», «Иное сообщение» — BARE_FORMS,
bare_disclosure): сайт до вызова модели открывает страницу записи по ссылке ленты, выделяет основной текст (main_text) и
передаёт модели первые TEXT_MAX знаков полем text; событие или нет — по содержанию (решение владельца). Общий
затвор пауз с лентами (MJ.FEED_GATE), до TEXT_PAGES_MAX страниц за проход, кэш по id записи (DATA/monitor-event-texts.json);
сбой — заголовок уходит без текста с пометкой text_missing. Промт — prompt_file сценария tag в реестре (сейчас tag-v3),
версия промта (имя файла) — в журнале вызовов и в записи события.

Для разбора «какие события двигают цену» в записи события и во входе строки журнала — время записи до минуты, признак
«после 19:00 / неторговый день → отнесено к торговому дню ДД.ММ» (timing), был ли передан текст; вход каждого вызова
пишется целиком (и заголовки, не признанные событием). События проданных бумаг из файлов не удаляются.

Две модели (экономия на кеше): первый вызов по каждой ленте — роль FIRST_ROLE с длинным неизменным началом промта (кеш
провайдера), данные — в конце. По отмеченным заголовкам — второй вызов ролью SECOND_ROLE тем же промтом: отмеченные плюс до
NEIGHBOURS соседних неотмеченных для контекста. Итог по событию: confirmed (обе отметили, тип совпал), type_disputed (тип
разный — записаны оба), disputed (вторая не отметила), single (второй нет в каталоге, она не ответила или не прошла
проверку). Известное ограничение: заголовки, которые первая модель не отметила, второй не показываются — пропуск первой
модели вторая не ловит.

Проверки ответа кодом (check_answer): id есть во входе; цитата — подстрока заголовка этого id или переданного модели
текста этого id (после схлопывания пробелов); тип из кодлиста; condition_id из входа; лишние поля отбрасываются; note — до NOTE_MAX знаков, с оценочными
словами — выбрасывается (note_dropped). Нарушение — весь ответ «проверка не удалась», событий из него нет. Повторы: один
тип и одна дата — одно событие (самая ранняя запись; поздние — dups события), в том числе против уже записанных;
отчётность РСБУ и МСФО одного дня — два события (report_std).

Сбой первой модели по пачке — id НЕ помечаются размеченными, повтор следующим проходом; после MAX_ATTEMPTS попыток —
«failed» с причиной. Запасная роль: первая роль отказала по сети или провайдеру (PROVIDER_DOWN: сеть после повторов,
HTTP, несовпадение поставщика, пустой или негодный ответ), роль SECOND_ROLE есть в каталоге с ключом и пределы прохода
не выбраны — та же пачка тем же промтом ОДИН раз ролью SECOND_ROLE (тот же guarded_call: потолок расхода, режим API);
строка журнала — role SECOND_ROLE, purpose FALLBACK_PURPOSE (сводка — «tag/fast_alt/fallback»); события и совпадения из
такого ответа несут fallback: SECOND_ROLE, models {FIRST_ROLE: None, SECOND_ROLE: модель}, статус single (второй
проверки нет). Провайдер недоступен и у запасной (или её нет) — проход останавливается: остальные ленты — следующим
проходом. Пределы: CALLS_MAX вызовов на проход, токены — limits.per_run_token_cap каталога.

Файлы (запись — через hub-api, только при изменении):
  Portfolio/monitor/events/<код ленты>.json   monitor-events@1: события эмитента (до EVENTS_KEEP) и совпадения с условиями;
  Portfolio/monitor/event-matches.json        monitor-event-matches@1: совпадения открытых условий со state open |
                                              confirmed | rejected | snoozed (решения владельца — decide, DATA/DECISIONS);
  Portfolio/monitor/event-labels.jsonl        строка на решение владельца по совпадению (размеченный набор, дозапись);
  Portfolio/monitor/llm-log/ГГГГ-ММ.jsonl     строка на вызов модели (дозапись; ключа и заголовков авторизации нет);
  Portfolio/monitor/llm-stats.json            llm-stats@1: по сценарию и роли за месяц;
  signals.json                                блок events и у бумаги events / event_flags (event_reaction, event_quiet,
                                              move_no_event, fresh_n — считает код).

Реакция цены на событие — код, одно правило (event_react) для файла событий, signals.json и страницы (страница читает
готовое, сама не считает): по бумаге и дню — если у бумаги за этот день есть собственный остаток факторной модели
(price.own_by_key / next.own_by_key, monitor_factors), реакция = |z| ≥ monitor.sigma_k (по умолчанию 3); остатка нет —
прежнее правило «сырое движение ≥ порога строки класса» (monitor.row_pct). Сдвинулась — в день реакции (d0) или на
следующий торговый (d1). Вывод — в записи события: price.react_by_key {ключ: {day: d0 | d1 | null, by: own | raw | null
(правило решающего дня; без реакции — правило дня реакции, его нет — следующего), rules {d0, d1: own | raw | null —
правило по дню, null — цены дня ещё нет}} | null — цены нет}; пересчитывается каждым проходом у всех событий (и с полной
ценой), старые записи без поля читаются тем же правилом на лету. В signals.json у события бумаги — react, own, own_next.

Порог существенности (решение владельца, monitor_scale): промт tag-v3 возвращает сумму события с цитатой (amount_rub;
валюта — amount и currency, пересчёт кодом по курсу ЦБ дневного ряда — event_amount) и долю акционера (stake_pct);
check_answer проверяет цитату и число (clean_amount / clean_stake: не сошлось — сумма отбрасывается, событие остаётся).
Масштаб эмитента — monitor_scale.ScaleLoader (страница показателей smart-lab, кэш 30 дней, только у лент с событиями-
суммами), правило — monitor_scale.event_scale: scale small | ok | unknown, scale_basis, scale_hint в записи события
(старые события без amount_rub — дозаполнение регуляркой). Мелкое (small) — не свежее, в event_flags и счётчик by_key.n не
входит (n_small — отдельно); совпадения с условиями порог не трогает. Повтор отраслевого решения: sanctions с маркером
повтора в заголовке при записанном sanctions за SANCTIONS_REPEAT_DAYS дней — dups (sanctions_repeat_of).
Уточнение масштаба по тексту (решение владельца, retry_due / retry_result): событие порогового типа с «масштаб
неизвестен» из-за отсутствия суммы (или доли), размеченное без текста записи, не старше SCALE_RETRY_DAYS дней, у эмитента
масштаб известен — сайт дочитывает текст записи (TextLoader: общий с раскрытиями без сути предел TEXT_PAGES_MAX страниц,
кэш, затвор) и вызывает модель второй раз (роль FIRST_ROLE, тот же промт, поле text; не больше SCALE_RETRY_MAX вызовов за
проход). Из ответа — только сумма или доля (amount_source "text" / stake.source "text"), тип не меняется (расхождение —
scale_retry.type_retry). В записи события scale_retry {at, status ok | no_amount | rejected | deferred | text_missing,
need, prompt, attempts?, why?}: после ok / no_amount / rejected повтора нет, deferred (предел страниц или вызовов) —
следующим проходом, text_missing — до SCALE_RETRY_TEXT_TRIES попыток в разные дни; API выключен, бюджет, провайдер —
молча до следующего прохода. Строка журнала — с purpose "scale_retry", сводка — ключ «tag/fast/scale_retry».
Предварительный остаток события за сегодня (вечер, индекс — по котировке hub-api, index_quotes) — monitor_factors.Context:
provisional у own и у вывода реакции, пересчитывается следующим проходом.

Свежесть (строка под бумагой на «Сегодня»): день реакции события — один из EVENT_ROW_DAYS последних торговых дней ряда
цен (сегодняшний торговый день ряда и предыдущий) или ещё не наступил в ряду (событие после последнего дня ряда, не старше
FRESH_GUARD_DAYS дней) — поле fresh у события в signals.json, fresh_n у бумаги в event_flags, row_days в блоке events.
Признаки event_reaction / event_quiet / move_no_event считаются по свежим событиям; move_no_event — движение цены без
свежего события, лента за окно свежести (от торгового дня перед окном) размечена не вся — «untagged».
Том данных hub-notify: состояние, копии событий (DATA/monitor-events/), недописанные строки журнала
(DATA/llm/log-pending.jsonl), последние вызовы для находок (DATA/llm/calls.json), сводка месяца (DATA/llm/stats.json).

Деньги и проценты — Decimal, в файлах строками. Только stdlib. `import notifier` запрещён.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import event_text as ET
import jobs
import llm_client
import llm_guard
import llm_status
import monitor_job as MJ
import monitor_scale as MS

hub_settings = MJ.hub_settings
IF = MJ.IF                                   # issuer_feed: загрузка страниц с паузой, проверка «страница сайта, не заглушка»

SCENARIO = "tag"
PROMPT_FILE = "prompts/tag-v3.md"            # запасной путь: основной — prompt_file сценария tag в llm-scenarios.json


def prompt_version(rel):
    """Версия промта — имя файла без расширения («prompts/tag-v2.md» → «tag-v2»): пишется в журнал и в событие."""
    return Path(str(rel)).stem


PROMPT_VERSION = prompt_version(PROMPT_FILE)
FIRST_ROLE, SECOND_ROLE = "fast", "fast_alt"
FALLBACK_PURPOSE = "fallback"        # строка журнала вызова запасной ролью вместо отказавшей первой
EVENT_TYPES = {                      # кодлист типов события — единственное место; русские названия идут в файлы для страницы
    "report": "отчётность",
    "dividend": "дивиденды",
    "offer_buyback": "оферта или выкуп",
    "issuance": "допэмиссия или размещение",
    "deal": "сделка: слияние, поглощение, продажа актива",
    "rating": "кредитный рейтинг",
    "legal": "суд, дело, проверка регулятора",
    "management": "смена руководства или собственника",
    "sanctions": "санкции",
    "listing": "листинг и индексы",
    "credit": "дефолт, реструктуризация, ковенанты",
    "other": "прочее значимое",
}
STATUSES = ("confirmed", "type_disputed", "disputed", "single")
STATUS_RU = {"confirmed": "обе модели согласны", "type_disputed": "модели разошлись в типе",
             "disputed": "вторая модель не согласна", "single": "не перепроверено"}
BATCH_MAX = 40
FIRST_DAYS = 14
MAX_ATTEMPTS = 3
CALLS_MAX = 80
NEIGHBOURS = 5
EVENTS_KEEP = 300
RECENT_DAYS = 14                    # события в signals.json — за столько дней
EVENT_ROW_DAYS = 2                  # «свежее» событие (строкой на «Сегодня»): день реакции — последние столько торговых дней ряда
FRESH_GUARD_DAYS = 7                # день реакции ещё не в ряду цен — свежее, только если событие не старше стольких дней
SIGMA_K_DEFAULT = Decimal("3")      # ⚠ SYNC: monitor_factors.SIGMA_K_DEFAULT — запасной k, если модуль разложения не грузится
NOTE_MAX = 120
RAW_MAX = 4000
QUOTE_MIN = 8
EVENING = "19:00"                   # событие после этого времени — реакция следующего торгового дня
MARKET_MIN_STOCKS = 5               # ⚠ SYNC: monitor_intraday.MARKET_MIN_STOCKS — та же медиана держимых акций
STATE = "monitor-events-state.json"
EVENTS_CACHE = "monitor-events"
EVENTS_DIR = "Portfolio/monitor/events"
EVENTS_SCHEMA = "monitor-events@1"
MATCHES_FILE = "Portfolio/monitor/event-matches.json"
MATCHES_SCHEMA = "monitor-event-matches@1"
LOG_DIR = "Portfolio/monitor/llm-log"
STATS_FILE = "Portfolio/monitor/llm-stats.json"
STATS_SCHEMA = "llm-stats@1"
PENDING_LOG = Path("llm") / "log-pending.jsonl"
CALLS_FILE = Path("llm") / "calls.json"
STATS_CACHE = Path("llm") / "stats.json"
CALLS_KEEP = 400
PRICE_KINDS = frozenset({"Причина роста", "Причина падения"})
# заголовок о движении цены бумаги: такие записи модели не показываются вовсе (цену модель не видит)
PRICE_RE = re.compile(r"(акци\w*|бумаг\w*|котировк\w*|капитализаци\w*)[^.;:]{0,60}?"
                      r"(вырос\w*|выраст\w*|раст[уеё]т|прибав\w*|подорож\w*|дорожа\w*|упал\w*|упад\w*|сниж\w*|снизил\w*|"
                      r"тер[яе]\w*|подешев\w*|дешеве\w*|закрыл\w* на отметке|обвал\w*|взлет\w*|взлёт\w*|рухну\w*)", re.I)
EVAL_RE = re.compile(r"\b(хорош\w*|плох\w*|сильн\w*|слаб\w*|позитив\w*|негатив\w*|важн\w*|отличн\w*|ужасн\w*|"
                     r"стоит купить|стоит продать|выгодн\w*|опасн\w*|риск\w*|перспектив\w*|"
                     r"вырастут|упадут|ожида\w*|вероятн\w*)", re.I)
_HEADER = re.compile(r"\A\s*<!--.*?-->\s*", re.S)
_LEFT = re.compile(r"\{\{\s*[a-z_]+\s*\}\}")
PLACEHOLDERS = ("today", "issuer", "kind", "conditions_json", "headlines_json")
INPUT_FIELDS = ("id", "date", "time", "title", "kind")       # единственные поля заголовка, которые видит модель
TEXT_FIELDS = ("text", "text_missing")                       # только у раскрытий без сути (bare_disclosure)
PROVIDER_DOWN = frozenset({llm_client.REASON_TRANSIENT, llm_client.REASON_HTTP, llm_client.REASON_MISMATCH,
                           llm_client.REASON_RESPONSE})
STOP_REASONS = frozenset({llm_guard.REASON_BUDGET, llm_guard.REASON_BUDGET_UNREADABLE, llm_client.REASON_KEY,
                          llm_client.REASON_CATALOG, llm_client.REASON_CONFIG, llm_client.REASON_REGISTRY,
                          llm_client.REASON_UNREGISTERED, llm_client.REASON_STUB, llm_client.REASON_DISABLED,
                          llm_client.REASON_UNBOUND}) | PROVIDER_DOWN


# ─────────────────────────── мелочи ───────────────────────────
def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


_write_json = MJ._write_json


def _sid(v):
    return str(v).strip() if v is not None else ""


def _dec(v):
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except Exception:  # noqa: BLE001
        return None


def _q2(v):
    return str(v.quantize(Decimal("0.01")))


def price_headline(e):
    """Запись о движении цены (тип ленты «Причина роста/падения» или «акции выросли/упали …»): модели не показывается."""
    if (e.get("kind_label") or "") in PRICE_KINDS:
        return True
    return bool(PRICE_RE.search(str(e.get("title") or "")))


def securities_kind(classes):
    """Классы держимых бумаг эмитента → «акции» | «облигации» | «акции и облигации» | «фонды»."""
    cs = set(classes)
    if "stock" in cs and "bond" in cs:
        return "акции и облигации"
    if "bond" in cs:
        return "облигации"
    if "fund" in cs and "stock" not in cs:
        return "фонды"
    return "акции"


def headline_input(e, text=None):
    """Запись ленты → вход модели: только INPUT_FIELDS (никаких цен, ссылок и служебных полей). text — для раскрытия без
    сути (bare_disclosure): строка — начало текста сообщения (поле text), None — текста нет; TEXT_MISSING — текст нужен,
    но не получен (поле text_missing: true — модель судит по заголовку)."""
    kind = e.get("kind_label")
    out = {"id": e.get("id"), "date": str(e.get("date") or "")[:10], "time": e.get("time"),
           "title": str(e.get("title") or ""), "kind": None if kind in PRICE_KINDS else kind}
    if isinstance(text, str) and text:
        out["text"] = text[:TEXT_MAX]
    elif text is TEXT_MISSING:
        out["text_missing"] = True
    return out


# ─────────────────────────── текст раскрытий без сути (код, не модель) ───────────────────────────
# Заголовок вида «"Эмитент" Решения совета директоров» суть не называет: событие или нет — по содержанию (решение
# владельца). Для таких записей сайт до вызова модели открывает страницу записи по её ссылке из ленты
# (smartlab.news/read/… или пост форума smart-lab.ru/blog/….php), выделяет основной текст и передаёт модели первые
# TEXT_MAX знаков. Общий затвор пауз с лентами (monitor_job.FEED_GATE), не больше TEXT_PAGES_MAX страниц за проход, кэш
# текста по id записи в томе данных (повторно не скачивается). Сбой загрузки — заголовок идёт модели без текста с
# пометкой text_missing, проход не падает.
BARE_FORMS = (                         # формы раскрытия без сути — единственное место; тест — на наборе заголовков
    r"решени[яе]\s+(?:совета\s+директоров|наблюдательного\s+совета)",
    r"решени[яе]\s+(?:общих|общего)\s+собрани[йя]",
    r"событи[яе]\s+\(действи[яе]\),?\s+оказывающ",
    r"информаци[яи]\s+об\s+иных\s+событиях",
    r"(?:сообщение\s+о\s+)?существенн(?:ый|ом)\s+факте?\s*$",
    r"иное\s+сообщение",
    r"совершение\s+(?:подконтрольной\s+эмитенту\s+организацией|эмитентом)\s+существенной\s+сделки",
    r"(?:прекращение|приобретение)\s+у?\s*лиц(?:ом|а)\s+права\s+распоряжаться",
    r"финансовые\s+результаты\s+деятельности\s+эмитента",
    r"сообщение\s+об\s+изменении\s+или\s+корректировке",
)
# перед формой — только название эмитента (без двоеточия: «Сделка Инсайдера: …» и заголовки с сутью не попадают)
BARE_RE = re.compile(r"^[\W_]*[^:]{0,70}?\s*(?:" + "|".join(BARE_FORMS) + r")", re.I)
TEXT_MAX = ET.TEXT_MAX                 # 1500; разбор страницы записи — event_text (общий с набором для разбора акции)
TEXT_PAGES_MAX = 15
TEXT_CACHE = "monitor-event-texts.json"
TEXT_CACHE_KEEP = 3000
TEXT_MISSING = object()                # «текст нужен, но не получен» для headline_input
TEXT_URL_RE = ET.TEXT_URL_RE


def bare_disclosure(e_or_title):
    """Заголовок раскрытия без сути (форма раскрытия без содержания) → True. Принимает запись ленты или строку."""
    t = e_or_title.get("title") if isinstance(e_or_title, dict) else e_or_title
    return bool(BARE_RE.search(str(t or "")))


main_text = ET.main_text               # HTML страницы записи → начало основного текста (event_text.main_text)


def read_texts(data_dir):
    d = _read_json(Path(data_dir) / TEXT_CACHE, {})
    return d.get("by") if isinstance(d, dict) and isinstance(d.get("by"), dict) else {}


def write_texts(data_dir, by):
    if len(by) > TEXT_CACHE_KEEP:                        # самые старые записи уходят (порядок вставки)
        by = dict(list(by.items())[-TEXT_CACHE_KEEP:])
    _write_json(Path(data_dir) / TEXT_CACHE, {"schema": "monitor-event-texts@1", "by": by})


class TextLoader:
    """Тексты раскрытий без сути за один проход: кэш по id записи (DATA/monitor-event-texts.json), не больше max_pages
    загрузок, общий затвор пауз gate (monitor_job.FEED_GATE), пауза pause между своими запросами. getter — подмена
    загрузки в тестах (по умолчанию issuer_feed.http_get). text(e) → (текст | TEXT_MISSING, откуда: cache | fetched |
    error: … | limit | bad_url)."""

    def __init__(self, data_dir, *, getter=None, gate=None, max_pages=TEXT_PAGES_MAX, pause=None, sleep=time.sleep, now=None):
        self.data_dir = Path(data_dir)
        self.by = read_texts(data_dir)
        self.fetcher = IF.Fetcher(getter=getter, max_pages=max_pages, gate=MJ.FEED_GATE if gate is None else gate,
                                  pause=MJ.FEED_PAUSE_SEC if pause is None else pause, sleep=sleep)
        self.now, self.changed, self.stats = now, False, {"cache": 0, "fetched": 0, "failed": 0, "limit": 0}

    def text(self, e):
        i = _sid(e.get("id"))
        hit = self.by.get(i)
        if isinstance(hit, dict) and hit.get("text"):
            self.stats["cache"] += 1
            return hit["text"], "cache"
        url = str(e.get("url") or "")
        if not TEXT_URL_RE.match(url):
            self.stats["failed"] += 1
            return TEXT_MISSING, "bad_url"
        try:
            html = self.fetcher.get(url)
        except IF.LimitReached:
            self.stats["limit"] += 1
            return TEXT_MISSING, "limit"
        except Exception as exc:  # noqa: BLE001 — сбой одной страницы не роняет проход
            self.stats["failed"] += 1
            return TEXT_MISSING, f"error: {type(exc).__name__}: {exc}"[:160]
        t = main_text(html)
        if not t:
            self.stats["failed"] += 1
            return TEXT_MISSING, "error: текста на странице не нашлось"
        self.by[i] = {"text": t, "len": len(t), "url": url, "at": jobs.now_iso(self.now) if self.now else None}
        self.changed = True
        self.stats["fetched"] += 1
        return t, "fetched"

    def save(self):
        if self.changed:
            write_texts(self.data_dir, self.by)
            self.changed = False


def open_event_conditions(rows, keys):
    """Открытые условия владельца вида event по бумагам эмитента → [{condition_id, text}]. rows — строки
    conditions_merge.merge; keys — ключи (тикер или ISIN) бумаг эмитента."""
    out, seen = [], set()
    keys = set(keys)
    for r in rows or []:
        if not isinstance(r, dict) or r.get("key") not in keys or r.get("status") in MJ.COND_CLOSED:
            continue
        if r.get("active") is False or r.get("status") not in (None, "pending"):
            continue
        tr = r.get("trigger") or {}
        if tr.get("type") != "event" or r.get("id") in seen:
            continue
        text = re.sub(r"\s+", " ", str(r.get("event_text") or tr.get("value") or r.get("text") or "")).strip()
        if not text:
            continue
        seen.add(r["id"])
        out.append({"condition_id": r["id"], "text": text[:300]})
    return out


# ─────────────────────────── промт ───────────────────────────
def prompt_file(registry_path=None):
    """Файл промта сценария tag — prompt_file из реестра llm-scenarios.json (смена версии промта — одна строка реестра);
    реестр не читается — PROMPT_FILE."""
    try:
        reg = llm_client.load_registry(registry_path)
        rel = next((s.get("prompt_file") for s in reg["scenarios"] if s.get("id") == SCENARIO), None)
    except Exception:  # noqa: BLE001 — без реестра llm_client вызов всё равно не пропустит; путь — запасной
        rel = None
    return rel if isinstance(rel, str) and rel.strip() else PROMPT_FILE


def prompt_path(registry_path=None):
    return Path(llm_client.__file__).resolve().parent / prompt_file(registry_path)


def render_prompt(template, *, today, issuer, kind, headlines, conditions):
    """Шапка-комментарий вырезается, плейсхолдеры подставляются; оставшийся плейсхолдер или заглушка — ValueError.
    headlines — уже входные записи (headline_input), conditions — [{condition_id, text}]."""
    if llm_client.STUB_MARKER in template:
        raise ValueError("промт — заглушка")
    body = _HEADER.sub("", template, count=1)
    rows = [{**{k: h.get(k) for k in INPUT_FIELDS}, **{k: h[k] for k in TEXT_FIELDS if h.get(k)}} for h in headlines]
    values = {"today": today, "issuer": issuer, "kind": kind,
              "conditions_json": json.dumps([{"condition_id": c["condition_id"], "text": c["text"]} for c in conditions],
                                            ensure_ascii=False, indent=1),
              "headlines_json": json.dumps(rows, ensure_ascii=False, indent=1)}
    for key in PLACEHOLDERS:
        body = body.replace("{{" + key + "}}", str(values[key]))
    left = _LEFT.findall(body)
    if left:
        raise ValueError(f"в промте остались плейсхолдеры: {', '.join(sorted(set(left)))}")
    return body


# ─────────────────────────── проверка ответа ───────────────────────────
def clean_note(note):
    """note → (текст до NOTE_MAX или None, выброшен ли за оценочные слова)."""
    if not isinstance(note, str) or not note.strip():
        return None, False
    t = re.sub(r"\s+", " ", note).strip()
    if EVAL_RE.search(t):
        return None, True
    return (t if len(t) <= NOTE_MAX else t[:NOTE_MAX - 1] + "…"), False


def quote_problem(quote, h):
    """Цитата — подстрока заголовка этого id ИЛИ переданного модели текста этого id (раскрытие без сути). → нарушения."""
    ml = min(QUOTE_MIN, len(llm_guard._norm_spaces(h["title"])))
    q = llm_guard.check_quote(quote, h["title"], min_len=ml)
    if q and h.get("text") and not llm_guard.check_quote(quote, h["text"], min_len=ml):
        return []
    return q


AMOUNT_KEYS = ("amount_rub", "amount", "currency", "amount_quote")


def _in_source(q, h):
    """Цитата суммы или доли — подстрока заголовка или переданного текста этого id (после схлопывания пробелов)."""
    if not isinstance(q, str) or not q.strip():
        return False
    n = llm_guard._norm_spaces(q)
    return any(n in llm_guard._norm_spaces(str(src)) for src in (h.get("title"), h.get("text")) if src)


def clean_amount(e, h):
    """Сумма события из ответа (промт tag-v3, правило 15) → {amount: {value, currency, quote} | None, amount_why?} или
    {} — модель полей суммы не вернула. Цитата — подстрока заголовка или текста этого id, число согласуется с цитатой
    (monitor_scale.number_matches: «тыс./млн/млрд/трлн»); иначе сумма отбрасывается (amount_why), событие остаётся.
    Ответ целиком из-за суммы не отклоняется."""
    if not any(k in e for k in AMOUNT_KEYS):
        return {}
    rub, val, cur, q = e.get("amount_rub"), e.get("amount"), e.get("currency"), e.get("amount_quote")
    if rub not in (None, "", 0):
        val, cur = rub, "RUB"
    if val in (None, "", 0):
        return {"amount": None}
    v, c = MS._dec(val), MS.currency_code(cur) or ("RUB" if rub not in (None, "", 0) else None)
    if v is None or v <= 0 or c is None:
        return {"amount": None, "amount_why": "amount_mismatch"}
    if not _in_source(q, h) or not MS.number_matches(v, q):
        return {"amount": None, "amount_why": "amount_mismatch"}
    return {"amount": {"value": MS.rub_str(v) if v == v.to_integral_value() else str(v), "currency": c,
                       "quote": llm_guard._norm_spaces(q)}}


def clean_stake(e, h):
    """Доля акционера (правило 16): ключ stake_pct в ответе — событие входа или выхода из капитала → {stake: {pct |
    None, quote, why?}}; нет ключа — {}. Доля 0…100, цитата — подстрока, число в цитате."""
    if "stake_pct" not in e:
        return {}
    pct, q = MS._dec(e.get("stake_pct")), e.get("stake_quote")
    if pct is None:
        return {"stake": {"pct": None}}
    if not (Decimal(0) < pct <= Decimal(100)) or not _in_source(q, h) or not MS.number_matches(pct, q):
        return {"stake": {"pct": None, "why": "amount_mismatch"}}
    return {"stake": {"pct": str(pct), "quote": llm_guard._norm_spaces(q)}}


def check_answer(doc, batch, conditions):
    """Ответ модели против входа → (чистый ответ {events, matches} | None, нарушения). Пустые нарушения — принят.
    batch — входные записи (headline_input), conditions — [{condition_id, text}]. Лишние поля отбрасываются."""
    if not isinstance(doc, dict):
        return None, [f"ответ не объект JSON: {type(doc).__name__}"]
    by_id = {_sid(h["id"]): h for h in batch}
    cond_ids = {_sid(c["condition_id"]): c["condition_id"] for c in conditions}
    v = []
    evs, mts = doc.get("events"), doc.get("matches", [])
    if not isinstance(evs, list):
        v.append("нет списка events")
        evs = []
    if not isinstance(mts, list):
        v.append("matches — не список")
        mts = []
    out_e, out_m, seen = [], [], set()
    for i, e in enumerate(evs):
        if not isinstance(e, dict):
            v.append(f"events[{i}]: не объект")
            continue
        h = by_id.get(_sid(e.get("id")))
        if h is None:
            v.append(f"events[{i}]: id {e.get('id')!r} нет во входе")
            continue
        if e.get("type") not in EVENT_TYPES:
            v.append(f"events[{i}]: тип {e.get('type')!r} не из кодлиста")
        q = quote_problem(e.get("quote"), h)
        if q:
            v.append(f"events[{i}] (id {h['id']}): {q[0]}")
        if _sid(h["id"]) in seen:
            continue                                   # повтор того же id в ответе — первый остаётся
        seen.add(_sid(h["id"]))
        note, dropped = clean_note(e.get("note"))
        out_e.append({"id": h["id"], "type": e.get("type"), "quote": llm_guard._norm_spaces(str(e.get("quote") or "")),
                      "note": note, **({"note_dropped": True} if dropped else {}), **clean_amount(e, h),
                      **clean_stake(e, h)})
    mseen = set()
    for i, m in enumerate(mts):
        if not isinstance(m, dict):
            v.append(f"matches[{i}]: не объект")
            continue
        cid = cond_ids.get(_sid(m.get("condition_id")))
        h = by_id.get(_sid(m.get("id")))
        if cid is None:
            v.append(f"matches[{i}]: condition_id {m.get('condition_id')!r} нет во входе")
            continue
        if h is None:
            v.append(f"matches[{i}]: id {m.get('id')!r} нет во входе")
            continue
        q = quote_problem(m.get("quote"), h)
        if q:
            v.append(f"matches[{i}] (id {h['id']}): {q[0]}")
        k = (_sid(cid), _sid(h["id"]))
        if k in mseen:
            continue
        mseen.add(k)
        out_m.append({"condition_id": cid, "id": h["id"], "quote": llm_guard._norm_spaces(str(m.get("quote") or ""))})
    if v:
        return None, v
    return {"events": out_e, "matches": out_m}, []


_STD = (("msfo", re.compile(r"МСФО|IFRS", re.I)), ("rsbu", re.compile(r"РСБУ|\bRAS\b", re.I)))


def report_std(*texts):
    """Стандарт отчётности по заголовку (и тексту): msfo | rsbu | None — не назван (или названы оба)."""
    t = " ".join(str(x or "") for x in texts)
    hit = [k for k, rx in _STD if rx.search(t)]
    return hit[0] if len(hit) == 1 else None


def _same_event(etype, std_a, std_b):
    """Отчётность: РСБУ и МСФО за один день — два события (решение владельца); не названный стандарт сливается
    с любым. Остальные типы — один тип и одна дата — одно событие."""
    return etype != "report" or std_a is None or std_b is None or std_a == std_b


REPEAT_RE = re.compile(r"подтверди\w*|подтвержд\w*|напомни\w*|напомина\w*|вновь|повторно|ещ[её] раз|"
                       r"ранее сообща\w*|как сообща\w*", re.I)   # маркеры повтора решения (правило 10 tag-v3)
SANCTIONS_REPEAT_DAYS = 30


def sanctions_repeat_of(etype, h, existing):
    """Повтор отраслевого решения (решение владельца): событие sanctions с маркером повтора в заголовке
    («подтвердила», «напомнила», «ранее сообщалось») при уже записанном событии sanctions этого эмитента не старше
    SANCTIONS_REPEAT_DAYS дней до него — повтор записанного (dups), а не новое. → записанное событие или None."""
    if etype != "sanctions" or not REPEAT_RE.search(str(h.get("title") or "")):
        return None
    try:
        d = date.fromisoformat(str(h.get("date") or "")[:10])
    except ValueError:
        return None
    best = None
    for x in existing:
        if x.get("type") != "sanctions":
            continue
        try:
            xd = date.fromisoformat(str(x.get("date") or "")[:10])
        except ValueError:
            continue
        if 0 <= (d - xd).days <= SANCTIONS_REPEAT_DAYS and (best is None or str(x.get("date")) > str(best.get("date"))):
            best = x
    return best


def dedup(events, batch, existing=()):
    """Один тип + одна дата — одно событие: остаётся самая ранняя запись (по времени, затем по порядку ленты), поздние —
    в dups события. Исключение — отчётность: РСБУ и МСФО одного дня — разные события (report_std; запись без
    названного стандарта сливается с отчётом дня). existing — уже записанные события ленты ({id, type, date, time,
    std}): новое того же типа и дня позже записанного — повтор записанного. → (события, {id повтора: id события})."""
    info = {_sid(h["id"]): h for h in batch}
    order = {_sid(h["id"]): i for i, h in enumerate(batch)}

    def key(e):
        h = info[_sid(e["id"])]
        return (str(h.get("date") or ""), str(h.get("time") or "99:99"), -order[_sid(e["id"])])

    keep, dups = [], {}                                  # keep: [(тип, дата, стандарт группы, событие)]
    for e in sorted(events, key=key):
        h = info[_sid(e["id"])]
        day = str(h.get("date") or "")
        std = report_std(h.get("title"), h.get("text")) if e["type"] == "report" else None
        rep_of = sanctions_repeat_of(e["type"], h, existing)
        if rep_of is not None:                           # «ЕК подтвердила запрет…» при записанном sanctions за 30 дней
            dups[_sid(e["id"])] = rep_of["id"]
            continue
        old = next((x for x in existing if (x.get("type"), x.get("date")) == (e["type"], day)
                    and _same_event(e["type"], x.get("std"), std)), None)
        if old is not None and (str(old.get("time") or "99:99") <= str(h.get("time") or "99:99")
                                or not h.get("time")):
            dups[_sid(e["id"])] = old["id"]
            continue
        n = next((i for i, (t, d, s, _) in enumerate(keep) if (t, d) == (e["type"], day) and _same_event(t, s, std)), None)
        if n is not None:
            t, d, s, first = keep[n]
            keep[n] = (t, d, s or std, first)            # группа без стандарта получает стандарт первой записи с ним
            dups[_sid(e["id"])] = first["id"]
            continue
        keep.append((e["type"], day, std, e))
    return [e for e in events if any(e is x[3] for x in keep)], dups


def neighbours(batch, flagged_ids, n=NEIGHBOURS):
    """До n соседних неотмеченных записей (ближайшие по порядку ленты к отмеченным) — контекст второй модели."""
    flagged = {_sid(x) for x in flagged_ids}
    pos = [i for i, h in enumerate(batch) if _sid(h["id"]) in flagged]
    cand = [(min(abs(i - p) for p in pos), i) for i, h in enumerate(batch) if _sid(h["id"]) not in flagged] if pos else []
    take = {i for _, i in sorted(cand)[:n]}
    return [h for i, h in enumerate(batch) if _sid(h["id"]) in flagged or i in take]


def agree(first, second):
    """Итог согласия по событиям первой модели. second — чистый ответ второй или None (не было / не ответила) →
    {id: (статус, тип второй | None)}."""
    out = {}
    sec = {_sid(e["id"]): e["type"] for e in (second or {}).get("events") or []} if second is not None else None
    for e in first:
        if sec is None:
            out[_sid(e["id"])] = ("single", None)
        elif _sid(e["id"]) not in sec:
            out[_sid(e["id"])] = ("disputed", None)
        elif sec[_sid(e["id"])] == e["type"]:
            out[_sid(e["id"])] = ("confirmed", sec[_sid(e["id"])])
        else:
            out[_sid(e["id"])] = ("type_disputed", sec[_sid(e["id"])])
    return out


def agree_matches(first, second):
    sec = None if second is None else {(_sid(m["condition_id"]), _sid(m["id"])) for m in second.get("matches") or []}
    out = {}
    for m in first:
        k = (_sid(m["condition_id"]), _sid(m["id"]))
        out[k] = "single" if sec is None else ("confirmed" if k in sec else "disputed")
    return out


# ─────────────────────────── реакция цены (код) ───────────────────────────
def trading_days(rows):
    return sorted({str(r["date"])[:10] for r in rows if r.get("items")})


def effective_day(ev_date, ev_time, days):
    """Торговый день реакции: день события; событие после EVENING или в неторговый день — следующий торговый день.
    Ряда на этот день ещё нет — None (досчитается следующим проходом)."""
    if not ev_date:
        return None
    after = bool(ev_time) and str(ev_time) >= EVENING
    for d in days:
        if (d > ev_date) if after else (d >= ev_date):
            return d
    return None


def _move(rows, key, day):
    """Изменение закрытия бумаги в торговый день против предыдущего закрытия → Decimal % или None."""
    pts = MJ.points(rows, key)
    cur = next((p for d, p in pts if d == day), None)
    prev = [p for d, p in pts if d < day]
    if cur is None or not prev:
        return None
    return (cur / prev[-1] - 1) * 100


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if n < MARKET_MIN_STOCKS:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _day_moves(rows, keys, stocks, day):
    by = {k: (_q2(m) if (m := _move(rows, k, day)) is not None else None) for k in keys}
    mk = _median([m for k in stocks if (m := _move(rows, k, day)) is not None])
    return {"day": day, "by_key": by, "market_pct": _q2(mk) if mk is not None else None}


def event_price(ev, keys, stocks, rows):
    """Реакция цены на событие: {day, by_key {ключ: % | None}, market_pct, next {то же за следующий торговый день} | None}
    или None — торгового дня реакции в ряду ещё нет. Decimal, в файле строками."""
    days = trading_days(rows)
    day = effective_day(ev.get("date"), ev.get("time"), days)
    if day is None:
        return None
    out = _day_moves(rows, keys, stocks, day)
    nxt = next((d for d in days if d > day), None)
    out["next"] = _day_moves(rows, keys, stocks, nxt) if nxt else None
    return out


def timing(ev_date, ev_time, days):
    """Время записи для разбора «какие события двигают цену» → {published_at (до минуты), after_close (после EVENING),
    non_trading_day (true | false | null — неизвестно), trade_day (торговый день реакции | null — ещё не наступил),
    shift (evening | non_trading | null), shift_text («после 19:00 → отнесено к торговому дню 25.11»)}. days — торговые
    дни ряда цен (trading_days); за его концом неторговый день — по календарю (суббота, воскресенье)."""
    d = str(ev_date or "")[:10]
    t = str(ev_time or "")[:5] or None
    after = bool(t) and t >= EVENING
    if not d:
        return {"published_at": None, "after_close": after, "non_trading_day": None, "trade_day": None, "shift": None,
                "shift_text": None}
    if days and d <= days[-1]:
        non_trading = d not in days
    else:
        try:
            non_trading = date.fromisoformat(d).weekday() >= 5 or None
        except ValueError:
            non_trading = None
    eff = effective_day(d, t, days or [])
    shift = "evening" if after else ("non_trading" if non_trading else None)
    why = {"evening": f"после {EVENING}", "non_trading": "неторговый день"}.get(shift)
    text = (f"{why} → отнесено к торговому дню {_ddmm(eff)}" if eff else f"{why} → следующий торговый день") if why else None
    return {"published_at": f"{d}T{t}" if t else d, "after_close": after, "non_trading_day": non_trading,
            "trade_day": eff, "shift": shift, "shift_text": text}


def price_complete(p, keys):
    return isinstance(p, dict) and p.get("next") is not None and all((p.get("by_key") or {}).get(k) is not None for k in keys)


# ─────────────────────────── признаки для signals.json ───────────────────────────

def sigma_k(cfg):
    """k для реакции по остатку: настройка monitor.sigma_k (1…5, по умолчанию 3) → Decimal. ⚠ SYNC: monitor_factors.sigma_k
    (тот же разбор; модуль разложения здесь не импортируется — его грузит только шаг остатка к событию)."""
    try:
        k = Decimal(str((cfg or {}).get("sigma_k", SIGMA_K_DEFAULT)))
    except (ArithmeticError, ValueError):
        return SIGMA_K_DEFAULT
    return k if Decimal("1") <= k <= Decimal("5") else SIGMA_K_DEFAULT


def _day_rule(pct, own, thr, k):
    """Один день реакции → (правило, сдвинулась): own — у бумаги есть остаток с z (|z| ≥ k); raw — сырое движение
    (|движение| ≥ thr); (None, None) — цены дня нет."""
    z = _dec(own.get("z")) if isinstance(own, dict) else None
    if z is not None:
        return "own", abs(z) >= k
    d = _dec(pct)
    if d is None:
        return None, None
    return "raw", abs(d) >= thr


def event_react(p, key, thr, k):
    """Реакция цены бумаги key на событие (p — price события) → {day: d0 | d1 | None, by, rules {d0, d1}} или None (цены
    нет). Правило — в шапке модуля; thr — порог строки класса бумаги, k — monitor.sigma_k."""
    if not isinstance(p, dict):
        return None
    nx = p.get("next") if isinstance(p.get("next"), dict) else None
    o0 = (p.get("own_by_key") or {}).get(key)
    o1 = (nx.get("own_by_key") or {}).get(key) if nx else None
    r0, m0 = _day_rule((p.get("by_key") or {}).get(key), o0, thr, k)
    r1, m1 = _day_rule((nx.get("by_key") or {}).get(key), o1, thr, k) if nx else (None, None)
    day = "d0" if m0 else "d1" if m1 else None
    by = r0 if day == "d0" else r1 if day == "d1" else (r0 or r1)
    out = {"day": day, "by": by, "rules": {"d0": r0, "d1": r1}}
    # предварительный остаток (индекс за сегодня — по котировке, monitor_factors): вывод уточнится утром
    pairs = {"d0": [(o0, r0)], "d1": [(o1, r1)]}.get(day, [(o0, r0), (o1, r1)])
    used = [o for o, r in pairs if r == "own"]
    if any(isinstance(o, dict) and o.get("provisional") for o in used):
        out["provisional"] = True
    return out


def react_of(e, key, thr, k):
    """Реакция события на бумагу: готовая запись price.react_by_key (проход уже посчитал), иначе — тем же правилом."""
    p = e.get("price")
    rb = p.get("react_by_key") if isinstance(p, dict) else None
    if isinstance(rb, dict) and key in rb:
        return rb[key]
    return event_react(p, key, thr, k)


def row_since(days, n=EVENT_ROW_DAYS):
    """Первый торговый день окна свежести: n последних торговых дней ряда (нет ряда — None)."""
    return days[-n] if len(days) >= n else (days[0] if days else None)


def event_fresh(e, days, since, today):
    """Свежее ли событие (строкой на «Сегодня»): день реакции ≥ since; дня реакции в ряду ещё нет — не старше
    FRESH_GUARD_DAYS дней от today."""
    d = str(e.get("date") or "")[:10]
    if not d:
        return False
    p = e.get("price") if isinstance(e.get("price"), dict) else {}
    rd = p.get("day") or effective_day(d, e.get("time"), days or [])
    if rd is None:
        return today is None or d >= (today - timedelta(days=FRESH_GUARD_DAYS)).isoformat()
    return since is not None and rd >= since


def event_flags(key, cls, evs, rec, tagged_window, thr, *, days=None, today=None, k=SIGMA_K_DEFAULT):
    """Признаки бумаги (считает код) по свежим событиям (days — торговые дни ряда; None — без окна свежести: все события
    и окно новостей бумаги, как до 1.44.0):
      event_reaction — свежее событие и реакция цены бумаги (event_react) в день реакции или следующий торговый;
      event_quiet    — свежее событие, у которого оба дня известны и реакции нет;
      move_no_event  — движение цены от порога (сигнал price_move) без свежего события: true/false, «untagged» — лента за
                       окно свежести размечена не вся (признак не ставится);
      fresh_n        — число свежих событий (только при days)."""
    react = quiet = False
    since = row_since(days) if days is not None else None
    evs = [e for e in evs if not MS.is_small(e)]       # мелкое событие (порог существенности) — не повод и не «свежее»
    fresh = [e for e in evs if event_fresh(e, days, since, today)] if days is not None else list(evs)
    for e in fresh:
        r = react_of(e, key, thr, k)
        if r and r["day"]:
            react = True
        elif r and r["rules"]["d0"] and r["rules"]["d1"]:
            quiet = True
    out = {"event_reaction": react, "event_quiet": quiet}
    if days is not None:
        out["fresh_n"] = len(fresh)
    moved = any(s.get("kind") == "price_move" for s in (rec or {}).get("signals") or [])
    if moved:
        if days is not None:
            prev = [d for d in days if since and d < since]
            # ряда цен нет — окно по календарю (свежие тогда — события не старше FRESH_GUARD_DAYS)
            frm = prev[-1] if prev else (since or ((today - timedelta(days=FRESH_GUARD_DAYS)).isoformat() if today else None))
            to = today.isoformat() if today else None
            out["move_no_event"] = "untagged" if not tagged_window(frm, to) else (not fresh)
        else:
            w = (rec or {}).get("window") or {}
            frm, to = w.get("from"), str(w.get("until") or w.get("to") or "")[:10]
            in_win = [e for e in evs if frm and frm <= str(e.get("date") or "") <= (to or "9999")]
            out["move_no_event"] = "untagged" if not tagged_window(frm, to) else (not in_win)
    return out


def compact(e, key=None, *, react=None, fresh=None):
    p = e.get("price") or {}
    c = {"id": e["id"], "date": e.get("date"), "time": e.get("time"), "type": e["type"], "type_ru": EVENT_TYPES[e["type"]],
         "title": e.get("title"), "url": e.get("url"), "note": e.get("note"), "status": e.get("status")}
    if e.get("scale") in MS.SCALES:                  # порог существенности (monitor_scale): страница читает готовое
        c["scale"] = e["scale"]
        c["scale_hint"] = e.get("scale_hint")
    if e.get("fallback"):                            # размечено запасной ролью — страница пишет тихую подпись
        c["fallback"] = e["fallback"]
    if isinstance(e.get("types"), dict):              # спорное по типу: оба типа с русскими названиями — страница назовёт оба
        c["types"] = {r: {"type": t, "type_ru": EVENT_TYPES.get(t)} for r, t in e["types"].items() if t}
    if key is not None:
        c["pct"] = (p.get("by_key") or {}).get(key)
        c["pct_next"] = ((p.get("next") or {}).get("by_key") or {}).get(key)
        c["day"] = p.get("day")
        c["market_pct"] = p.get("market_pct")
        c["react"] = react                            # event_react: страница читает готовое (сдвинулась / нет / когда)
        c["own"] = (p.get("own_by_key") or {}).get(key)
        c["own_next"] = ((p.get("next") or {}).get("own_by_key") or {}).get(key)
    if fresh is not None:
        c["fresh"] = fresh
    return c


def attach_signals(doc, ev_docs, st, cfg, today, now, days=None):
    """signals.json ← события за RECENT_DAYS дней и признаки: блок events {built_at, days, row_days, types, by_feed, by_key},
    у бумаги с поводом — events (с движением её цены, реакцией и свежестью) и event_flags, у группы эмитента — events.
    days — торговые дни ряда цен (окно свежести; None — без него). Поводы не пересчитываются."""
    since = (today - timedelta(days=RECENT_DAYS)).isoformat()
    k = sigma_k(cfg)
    r_since = row_since(days) if days is not None else None

    def fr(e):
        if days is None:
            return None
        return False if MS.is_small(e) else event_fresh(e, days, r_since, today)

    ix = doc.get("feeds") if isinstance(doc.get("feeds"), dict) else {}
    recs = {r["key"]: r for r in doc.get("securities") or [] if isinstance(r, dict) and r.get("key")}
    by_feed, by_key = {}, {}

    def tagged_window(fid):
        fst = (st.get("feeds") or {}).get(fid) or {}
        tg = fst.get("tagged") or {}
        ents = (MJ.cached_feed(st.get("_data"), fid) or {}).get("entries") or [] if st.get("_data") else []

        def ok(frm, to):
            if not frm or fid not in ev_docs:
                return False
            for e in ents:
                d = str(e.get("date") or "")
                if frm <= d <= (to or "9999"):
                    v = tg.get(_sid(e.get("id")))
                    if v is None or v in ("failed", "pre"):
                        return False
            return True
        return ok

    for key, meta in ix.items():
        fid = (meta or {}).get("file") if isinstance(meta, dict) else None
        if not fid or fid not in ev_docs:
            continue
        evs = [e for e in ev_docs[fid].get("events") or [] if str(e.get("date") or "") >= since]
        by_feed.setdefault(fid, [compact(e, fresh=fr(e)) for e in evs])
        cls = meta.get("class") or "stock"
        thr = cfg["row_pct"].get(cls, MJ.PRICE_MOVE_DEFAULT)
        rec = recs.get(key)
        flags = event_flags(key, cls, evs, rec, tagged_window(fid), thr, days=days, today=today, k=k)
        by_key[key] = {"file": fid, "n": sum(1 for e in evs if not MS.is_small(e)), "n_small": sum(1 for e in evs if MS.is_small(e)),
                       "flags": flags}
        if rec is not None:
            rec["events"] = [compact(e, key, react=react_of(e, key, thr, k), fresh=fr(e)) for e in evs]
            rec["event_flags"] = flags
    for fid, blk in (doc.get("issuers") or {}).items():
        if isinstance(blk, dict) and fid in by_feed:
            blk["events"] = by_feed[fid]
    doc["events"] = {"built_at": jobs.now_iso(now), "days": RECENT_DAYS, "types": EVENT_TYPES, "statuses": STATUS_RU,
                     "by_feed": by_feed, "by_key": by_key}
    if days is not None:
        doc["events"].update(row_days=EVENT_ROW_DAYS, row_since=r_since, sigma_k=f"{k:g}")
    return doc


# ─────────────────────────── файлы событий ───────────────────────────
def events_rel(fid):
    return f"{EVENTS_DIR}/{fid}.json" if MJ.feed_rel(fid) else None


def cached_events(data_dir, fid):
    d = _read_json(Path(data_dir) / EVENTS_CACHE / f"{fid}.json", None)
    return d if isinstance(d, dict) and d.get("schema") == EVENTS_SCHEMA else None


def _strip_time(d):
    return json.dumps({k: v for k, v in d.items() if k != "updated_at"}, sort_keys=True, ensure_ascii=False, default=str)


def store_events(data_dir, doc, old, save, now):
    """Документ событий ленты → hub-api (только при изменении) и копия в DATA. → True, если записан в библиотеку."""
    doc["events"] = sorted(doc["events"], key=lambda e: (str(e.get("date") or ""), str(e.get("time") or "")),
                           reverse=True)[:EVENTS_KEEP]
    changed = old is None or _strip_time(old) != _strip_time(doc)
    if changed:
        doc["updated_at"] = jobs.now_iso(now)
        save(events_rel(doc["key"]), json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    else:
        doc["updated_at"] = old.get("updated_at")
    _write_json(Path(data_dir) / EVENTS_CACHE / f"{doc['key']}.json", doc)
    return changed


def matches_doc(ev_docs, cond_texts, now):
    """Сводка открытых совпадений с условиями по всем лентам. cond_texts — {id условия: текст} открытых условий
    (None — условия не прочитаны: остаются все)."""
    out = []
    for fid, d in sorted(ev_docs.items()):
        for m in d.get("matches") or []:
            if cond_texts is not None and m.get("condition_id") not in cond_texts:
                continue
            out.append({**m, "file": fid, "name": d.get("name"), "state": "open"})
    out.sort(key=lambda m: (str(m.get("date") or ""), str(m.get("time") or "")), reverse=True)
    return {"schema": MATCHES_SCHEMA, "built_at": jobs.now_iso(now), "matches": out}


# ─────────────────────────── решение владельца по совпадению с условием ───────────────────────────
# Кнопки строки «Действия → Сделать» (страница → hub-api → hub-notify): «Да, это оно» (confirmed —
# условие срабатывает событием владельца, его пишет hub-api), «Нет, не то» (rejected — этот заголовок по этому условию
# больше не предлагается), «Отложить» (snoozed на SNOOZE_DAYS дней, потом совпадение снова open). Решения — в томе данных
# (DECISIONS, ключ «condition_id|id»), применяются к event-matches.json при каждой его сборке; каждое решение — строка
# Portfolio/monitor/event-labels.jsonl (размеченный набор). Сборку файла и решение разделяет MATCHES_LOCK.
DECISIONS = "monitor-event-decisions.json"
DECISION_KINDS = ("confirmed", "rejected", "snoozed")
DECISION_RU = {"confirmed": "да, это оно", "rejected": "нет, не то", "snoozed": "отложено"}   # подписи кнопок страницы (5.14.0)
SNOOZE_DAYS = 3
LABELS_FILE = "Portfolio/monitor/event-labels.jsonl"
LABELS_PENDING = Path("llm") / "labels-pending.jsonl"
DECIDE_LOCK_WAIT = 5.0
MATCHES_LOCK = threading.Lock()


def _mkey(cid, hid):
    return f"{_sid(cid)}|{_sid(hid)}"


def read_decisions(data_dir):
    d = _read_json(Path(data_dir) / DECISIONS, {})
    return d.get("by") if isinstance(d, dict) and isinstance(d.get("by"), dict) else {}


def _live(dec, today):
    """Решение ещё действует: confirmed / rejected — всегда, snoozed — до until (в день until совпадение снова open)."""
    if not isinstance(dec, dict) or dec.get("decision") not in DECISION_KINDS:
        return False
    return dec["decision"] != "snoozed" or str(dec.get("until") or "") > today


def apply_decisions(md, decisions, today):
    """Состояние совпадений по решениям владельца: state confirmed | rejected | snoozed (+ until) и decided_at; истёкшее
    «отложить» — снова open (с snoozed_until — когда откладывали). Меняет и возвращает md."""
    for m in md.get("matches") or []:
        dec = (decisions or {}).get(_mkey(m.get("condition_id"), m.get("id")))
        for k in ("decided_at", "until", "snoozed_until"):
            m.pop(k, None)
        if not isinstance(dec, dict) or dec.get("decision") not in DECISION_KINDS:
            m["state"] = "open"
        elif _live(dec, today):
            m["state"] = dec["decision"]
            m["decided_at"] = dec.get("at")
            if dec["decision"] == "snoozed":
                m["until"] = dec.get("until")
        else:
            m["state"] = "open"
            m["snoozed_until"] = dec.get("until")
    return md


def _flush_labels(data_dir, lines, append):
    """Строки размеченного набора → hub-api одним дописыванием; сбой — в DATA (LABELS_PENDING), повтор при следующем
    решении. → "written" | "pending"."""
    pend_p = Path(data_dir) / LABELS_PENDING
    try:
        pending = [x for x in pend_p.read_text(encoding="utf-8").split("\n") if x.strip()]
    except OSError:
        pending = []
    allx = pending + [json.dumps(x, ensure_ascii=False, default=str) for x in lines]
    try:
        append(LABELS_FILE, allx)
    except Exception:  # noqa: BLE001 — решение уже записано; строка набора ждёт следующего решения
        pend_p.parent.mkdir(parents=True, exist_ok=True)
        pend_p.write_text("\n".join(allx[-2000:]) + "\n", encoding="utf-8")
        return "pending"
    try:
        pend_p.unlink()
    except OSError:
        pass
    return "written"


def decide(data_dir, body, now, *, save=None, append=None, lock_wait=DECIDE_LOCK_WAIT):
    """Решение владельца по совпадению {condition_id, id, decision} → (код, тело). 200 {ok, decision, match, labels};
    400 — неверный вход; 404 — совпадения нет в event-matches.json; 409 already_decided — по нему уже решено (повтор
    после истёкшего «отложить» — можно); 503 busy — идёт сборка файла или запись не удалась (решение не записано, повторить).
    Событие условия для «Да, это оно» пишет hub-api (автор — владелец), здесь — только состояние совпадения и набор."""
    save = save or jobs.save
    append = append or jobs.append
    b = body if isinstance(body, dict) else {}
    cid, hid, decision = b.get("condition_id"), b.get("id"), b.get("decision")
    if not isinstance(cid, str) or not cid.strip() or len(cid) > 120:
        return 400, {"ok": False, "error": "condition_id — непустая строка"}
    if isinstance(hid, bool) or not isinstance(hid, (str, int)) or not _sid(hid) or len(_sid(hid)) > 64:
        return 400, {"ok": False, "error": "id — номер заголовка ленты"}
    if decision not in DECISION_KINDS:
        return 400, {"ok": False, "error": f"decision — одно из {', '.join(DECISION_KINDS)}"}
    if not MATCHES_LOCK.acquire(timeout=lock_wait):
        return 503, {"ok": False, "error": "busy", "message": "монитор сейчас пересобирает совпадения — повтори через минуту",
                     "retry": True}
    try:
        data_dir = Path(data_dir)
        today = now.astimezone(MJ.MSK).date().isoformat()
        cache = _read_json(data_dir / EVENTS_CACHE / "_matches.json", None)
        if not isinstance(cache, dict) or not isinstance(cache.get("matches"), list):
            return 404, {"ok": False, "error": "not_found", "message": "совпадений с условиями нет — монитор их ещё не собирал"}
        k = _mkey(cid, hid)
        m = next((x for x in cache["matches"] if isinstance(x, dict) and _mkey(x.get("condition_id"), x.get("id")) == k), None)
        if m is None:
            return 404, {"ok": False, "error": "not_found",
                         "message": "этого совпадения уже нет — условие закрыто или монитор пересобрал список"}
        decisions = read_decisions(data_dir)
        cur = decisions.get(k)
        if _live(cur, today):
            when = _ddmm(cur.get("at"))
            tail = f" до {_ddmm(cur.get('until'))}" if cur["decision"] == "snoozed" else ""
            return 409, {"ok": False, "error": "already_decided", "decision": cur,
                         "message": f"по этому совпадению уже решено{f' {when}' if when else ''}: «{DECISION_RU[cur['decision']]}»{tail}"}
        rec = {"decision": decision, "at": jobs.now_iso(now), "by": "owner"}
        if decision == "snoozed":
            rec["until"] = (now.astimezone(MJ.MSK).date() + timedelta(days=SNOOZE_DAYS)).isoformat()
        new = dict(decisions)
        new[k] = rec
        md = apply_decisions(json.loads(json.dumps(cache)), new, today)
        md["built_at"] = jobs.now_iso(now)
        try:
            save(MATCHES_FILE, json.dumps(md, ensure_ascii=False, indent=1) + "\n")
        except Exception as exc:  # noqa: BLE001 — файл не записан: решение не сохраняем, страница повторит
            return 503, {"ok": False, "error": "busy", "retry": True,
                         "message": f"файл совпадений не записался ({type(exc).__name__}) — повтори", "detail": str(exc)[:200]}
        _write_json(data_dir / DECISIONS, {"schema": "monitor-event-decisions@1", "by": new})
        _write_json(data_dir / EVENTS_CACHE / "_matches.json", md)
        row = next(x for x in md["matches"] if _mkey(x.get("condition_id"), x.get("id")) == k)
        line = {"at": rec["at"], "condition_id": m.get("condition_id"), "condition_text": m.get("condition_text"),
                "id": m.get("id"), "file": m.get("file"), "date": m.get("date"), "time": m.get("time"), "title": m.get("title"),
                "url": m.get("url"), "quote": m.get("quote"), "decision": decision, "until": rec.get("until"),
                "status": m.get("status"), "models": m.get("models"), "tagged_at": m.get("tagged_at"), "by": "owner"}
        labels = _flush_labels(data_dir, [{x: v for x, v in line.items() if v is not None}], append)
        return 200, {"ok": True, "decision": rec, "match": row, "labels": labels}
    finally:
        MATCHES_LOCK.release()


def _ddmm(s):
    s = str(s or "")[:10]
    return f"{s[8:10]}.{s[5:7]}" if re.match(r"^\d{4}-\d{2}-\d{2}$", s) else ""


# ─────────────────────────── журнал и сводка ───────────────────────────
def _month_rel(now):
    return f"{LOG_DIR}/{now.astimezone(MJ.MSK):%Y-%m}.jsonl"


def flush_log(data_dir, lines, now, append, pending=PENDING_LOG):
    """Строки журнала вызовов → hub-api одним дописыванием; сбой — строки в DATA (pending, по умолчанию log-pending.jsonl),
    повтор следующим вызовом с тем же pending. Разборы акций и облигаций (memo_run.write_call_log) пишут тот же журнал со
    своим pending-файлом: проход монитора и разбор идут в разных потоках. → (дописано, отложено)."""
    pend_p = Path(data_dir) / pending
    try:
        pending = [x for x in pend_p.read_text(encoding="utf-8").split("\n") if x.strip()]
    except OSError:
        pending = []
    allx = pending + [json.dumps(x, ensure_ascii=False, default=str) for x in lines]
    if not allx:
        return 0, 0
    try:
        append(_month_rel(now), allx)
    except Exception:  # noqa: BLE001 — журнал не роняет проход: строки ждут следующего прохода
        pend_p.parent.mkdir(parents=True, exist_ok=True)
        pend_p.write_text("\n".join(allx[-2000:]) + "\n", encoding="utf-8")
        return 0, len(allx)
    try:
        pend_p.unlink()
    except OSError:
        pass
    return len(allx), 0


def _blank_stats():
    return {"calls": 0, "ok": 0, "validation_failed": 0, "provider_errors": 0, "other_refusals": 0, "headlines": 0,
            "flagged": 0, "tokens_in": 0, "tokens_out": 0, "cached_tokens": 0, "cost_rub": "0"}


def stats_add(stats, now, line):
    """Сводка месяца по сценарию и роли (DATA/llm/stats.json); смена месяца — с нуля."""
    month = f"{now.astimezone(MJ.MSK):%Y-%m}"
    if stats.get("month") != month:
        stats.clear()
        stats.update({"schema": STATS_SCHEMA, "month": month, "by": {}})
    key = f"{line['scenario']}/{line['role']}" + (f"/{line['purpose']}" if line.get("purpose") else "")
    s = stats["by"].setdefault(key, _blank_stats())
    s["calls"] += 1
    if line["check"] == "ok":
        s["ok"] += 1
    elif line.get("reason") == llm_guard.REASON_VALIDATION:
        s["validation_failed"] += 1
    elif line.get("reason") in PROVIDER_DOWN:
        s["provider_errors"] += 1
    else:
        s["other_refusals"] += 1
    s["headlines"] += len(line.get("input") or [])
    s["flagged"] += len(((line.get("result") or {}).get("events")) or [])
    for k in ("tokens_in", "tokens_out", "cached_tokens"):
        s[k] += int(line.get(k) or 0)
    s["cost_rub"] = str((_dec(s["cost_rub"]) or Decimal(0)) + (_dec(line.get("cost_rub")) or Decimal(0)))


def stats_view(stats, now):
    """Сводка для файла библиотеки: суммы и доли (строки Decimal)."""
    def share(a, b):
        return str((Decimal(a) / Decimal(b)).quantize(Decimal("0.0001"))) if b else None
    by = {}
    for k, s in (stats.get("by") or {}).items():
        if k.endswith("/agreement"):
            total = sum(s.values())
            by[k] = {**s, "total": total, "shares": {x: share(s.get(x, 0), total) for x in STATUSES}}
            continue
        by[k] = {**s, "cost_rub": _q2(_dec(s["cost_rub"]) or Decimal(0)),
                 "validation_share": share(s["validation_failed"], s["calls"]),
                 "flagged_share": share(s["flagged"], s["headlines"]),
                 "cached_share": share(s["cached_tokens"], s["tokens_in"])}
    return {"schema": STATS_SCHEMA, "month": stats.get("month"), "built_at": jobs.now_iso(now), "by": by}


def calls_add(data_dir, now, lines):
    """Последние вызовы (для находок _hub/checks/llm.json): {at, scenario, role, ok, reason}."""
    p = Path(data_dir) / CALLS_FILE
    cur = _read_json(p, [])
    cur = cur if isinstance(cur, list) else []
    cur += [{"at": x["at"], "scenario": x["scenario"], "role": x["role"], "ok": x["check"] == "ok",
             "reason": x.get("reason"), **({"purpose": x["purpose"]} if x.get("purpose") else {})} for x in lines]
    _write_json(p, cur[-CALLS_KEEP:])


# ─────────────────────────── гейты ───────────────────────────
def gates(settings, data_dir, *, environ=None, catalog_path=None, today=None):
    """→ (контекст | None, причина отказа | None). Контекст: catalog, first, second (или None), budget, env."""
    s = settings if isinstance(settings, dict) else {}
    if s.get("llm_enabled") is not True:
        return None, "API выключен («Настройки → API»)"
    if not hub_settings.monitor_from(s.get("monitor"))["llm_news"]:
        return None, "разбор новостей моделью выключен («Настройки → Монитор»)"
    env = os.environ if environ is None else environ
    catalog, err = llm_status._load_catalog(catalog_path, env)
    if catalog is None:
        return None, f"каталог моделей не читается: {err}"
    first = llm_status._role(catalog, FIRST_ROLE)
    if first is None:
        return None, f"в каталоге моделей нет роли {FIRST_ROLE!r}"
    if not env.get(first["api_key_env"], ""):
        return None, f"ключа нет: переменная {first['api_key_env']} пуста"
    try:
        budget = llm_status.make_budget(data_dir, catalog, today=today)
    except (ValueError, Exception) as exc:  # noqa: BLE001
        return None, f"бюджет не настроен: {exc}"
    if not budget.readable():
        return None, "файл расхода не читается — расход неизвестен"
    if not budget.allow(Decimal(0)):
        return None, "месячный потолок расхода исчерпан"
    second = llm_status._role(catalog, SECOND_ROLE)
    if second is not None and not env.get(second["api_key_env"], ""):
        second = None
    return {"catalog": catalog, "first": first, "second": second, "budget": budget, "env": env}, None


# ─────────────────────────── вызов модели ───────────────────────────
def _quiet_journal(*_a, **_k):
    return None


def call_role(ctx, role, prompt, batch, conditions, *, settings, call=None, transport=None, registry_path=None,
              table=None, clock=time.monotonic, version=PROMPT_VERSION):
    """Один вызов роли под бюджетом → (чистый ответ | None, строка журнала без контекста ленты)."""
    provider = ctx["first"] if role == FIRST_ROLE else ctx["second"]
    cat = {k: v for k, v in ctx["catalog"].items() if k != "scenarios"}
    cat["scenario_providers"] = {SCENARIO: role}             # привязка на этот вызов; приватный llm.json не меняется
    estimate, price_for = llm_status.pricing_for(provider, table or {})
    captured, holder = {}, {}

    def cap(*a, **k):
        r = (call or llm_client.run)(*a, **k)
        captured.clear()
        captured.update(r if isinstance(r, dict) else {})
        return r

    def validate(doc):
        clean, v = check_answer(doc, batch, conditions)
        holder["clean"] = clean
        return v

    started = clock()
    res = llm_guard.guarded_call(SCENARIO, prompt, budget=ctx["budget"], prices=estimate, price_for=price_for,
                                 settings=settings, validate=validate,
                                 estimate_tokens=(len(prompt) // 3, provider["max_tokens"]), call=cap,
                                 journal=_quiet_journal, catalog=cat, registry_path=registry_path, environ=ctx["env"],
                                 transport=transport)
    line = {"scenario": SCENARIO, "prompt": version, "role": role,
            "model": captured.get("model") or provider["model"], "provider": captured.get("provider"),
            "raw": str(captured.get("text") or "")[:RAW_MAX],
            "check": "ok" if res.get("ok") else (res.get("violations") or [res.get("error") or res.get("reason")]),
            "reason": None if res.get("ok") else res.get("reason"),
            "tokens_in": captured.get("tokens_in"), "tokens_out": captured.get("tokens_out"),
            "cached_tokens": captured.get("cached_tokens"), "cost_rub": res.get("cost_rub"),
            "price_source": res.get("price_source") or estimate.get("source"), "ms": int((clock() - started) * 1000)}
    if not res.get("ok"):
        line["error"] = str(res.get("error") or "")[:300] or None
    return (holder.get("clean") if res.get("ok") else None), line


# ─────────────────────────── проход ───────────────────────────
def log_input(h, days):
    """Заголовок входа вызова → строка журнала: всё, что видела модель (id, дата, время, заголовок, тип записи, текст до
    TEXT_MAX), и время записи (timing) — по журналу восстановимы и заголовки, не признанные событием."""
    row = {"id": h["id"], "date": h["date"], "time": h.get("time"), "title": h["title"], "kind": h.get("kind")}
    if h.get("text"):
        row.update(text=h["text"][:TEXT_MAX], text_len=len(h["text"]))
    elif h.get("text_missing"):
        row["text_missing"] = True
    tm = timing(h["date"], h.get("time"), days)
    row.update(published_at=tm["published_at"], after_close=tm["after_close"], non_trading_day=tm["non_trading_day"],
               trade_day=tm["trade_day"])
    return row


def _held_meta(hs, ix):
    """{код ленты: {keys, classes, name}} по индексу feeds signals.json."""
    by = {}
    names = {}
    for k, meta in ix.items():
        if not isinstance(meta, dict) or not meta.get("file"):
            continue
        g = by.setdefault(meta["file"], {"keys": [], "classes": [], "name": None})
        g["keys"].append(k)
        g["classes"].append(meta.get("class") or "stock")
        if k == meta["file"] or not names.get(meta["file"]):
            names[meta["file"]] = meta.get("name")
    for fid, g in by.items():
        g["name"] = names.get(fid) or fid
    return by


# ─────────────────────────── уточнение масштаба по тексту записи ───────────────────────────
# Решение владельца: масштаб события неизвестен из-за отсутствия суммы (или доли), а текст записи модель при
# разметке не видела — сайт дочитывает текст записи (TextLoader: тот же кэш, тот же предел страниц за проход, общий с
# раскрытиями без сути, те же паузы) и спрашивает модель второй раз тем же сценарием и промтом, уже с полем text. Из
# второго ответа берутся только сумма и доля (проверка цитаты — по заголовку и тексту этой записи, как при разметке);
# тип события не меняется — расхождение пишется в scale_retry для журнала. Одна роль FIRST_ROLE, метка purpose в строке
# журнала и отдельный ключ сводки («tag/fast/scale_retry»).
SCALE_RETRY_PURPOSE = "scale_retry"
SCALE_RETRY_DAYS = 7                # уточняются события не старше стольких дней (окно новостей; архив — нет)
SCALE_RETRY_MAX = 15                # вызовов уточнения за проход (страниц и так не больше TEXT_PAGES_MAX на всё)
SCALE_RETRY_TEXT_TRIES = 2          # текст не загрузился — не больше стольких попыток в разные дни
SCALE_RETRY_FINAL = ("ok", "no_amount", "rejected")   # после этих — повтора нет; deferred и text_missing — повтор


def retry_due(e, today):
    """Нужно ли уточнять масштаб события по тексту записи → причина (monitor_scale.retry_why: no_amount | no_stake) или
    None. Не уточняются: размеченное по тексту (text_passed), старше SCALE_RETRY_DAYS дней, с итоговой попыткой
    (SCALE_RETRY_FINAL), с text_missing после SCALE_RETRY_TEXT_TRIES попыток или уже пробованное сегодня. Масштаб
    эмитента проверяет вызывающий (у no_amount без масштаба эмитента текст не поможет)."""
    why = MS.retry_why(e)
    if why is None or e.get("text_passed"):
        return None
    d = str(e.get("date") or "")[:10]
    if not d or d < (today - timedelta(days=SCALE_RETRY_DAYS)).isoformat():
        return None
    r = e.get("scale_retry")
    if isinstance(r, dict):
        st = r.get("status")
        if st in SCALE_RETRY_FINAL:
            return None
        if st == "text_missing" and (int(r.get("attempts") or 0) >= SCALE_RETRY_TEXT_TRIES
                                     or str(r.get("at") or "")[:10] == today.isoformat()):
            return None
    return why


def retry_result(rec, second, why, fx, fx_date):
    """Второй ответ (чистый ответ check_answer или None — отклонён проверкой) → (статус ok | no_amount | rejected, поля
    для записи события, тип второй разметки | None — событием её не отметила). Берутся только сумма (why no_amount:
    поля event_amount + amount_source "text") или доля (why no_stake: stake с source "text"); тип второй разметки —
    только для журнала. Сумма или доля, не сошедшаяся с цитатой (amount_mismatch), — rejected."""
    if second is None:
        return "rejected", {}, None
    e2 = next((x for x in second.get("events") or [] if _sid(x.get("id")) == _sid(rec.get("id"))), None)
    if e2 is None:
        return "no_amount", {}, None
    t2 = e2.get("type")
    if why == "no_stake":
        st = e2.get("stake")
        if not isinstance(st, dict):
            return "no_amount", {}, t2
        if st.get("pct") is None:
            return ("rejected" if st.get("why") == "amount_mismatch" else "no_amount"), {}, t2
        return "ok", {"stake": {**st, "source": "text"}}, t2
    if not isinstance(e2.get("amount"), dict):
        return ("rejected" if e2.get("amount_why") == "amount_mismatch" else "no_amount"), {}, t2
    return "ok", {**event_amount(e2, fx, fx_date), "amount_source": "text"}, t2


def event_amount(e, fx, fx_date):
    """Сумма проверенного ответа (clean_amount) → поля записи события: amount_rub (строка рублей | None), amount
    {value, currency, quote[, rate, fx_date]} | None, amount_why — почему суммы нет (no_amount | amount_mismatch |
    fx_missing). Иностранная валюта — пересчёт кодом по курсу ЦБ дневного ряда цен (monitor_scale.to_rub); курса нет —
    amount_rub None, fx_missing."""
    a = e.get("amount")
    if not isinstance(a, dict):
        return {"amount_rub": None, "amount": None, "amount_why": e.get("amount_why") or "no_amount"}
    rub, rate = MS.to_rub(a["value"], a["currency"], fx)
    out = {"amount": dict(a)}
    if rate is not None:
        out["amount"].update(rate=str(rate), fx_date=fx_date)
    if rub is None:
        return {**out, "amount_rub": None, "amount_why": "fx_missing"}
    return {**out, "amount_rub": MS.rub_str(rub)}


def run(root, data_dir, now, *, settings, fids=None, cond_rows=None, read=None, save=None, append=None, call=None,
        transport=None, environ=None, catalog_path=None, registry_path=None, holdings_fn=None, prices_fetch=None,
        signals_lock=None, today=None, clock=time.monotonic, page_getter=None, text_gate=None, text_sleep=time.sleep,
        index_quotes=None, scale_getter=None):
    """Проход 2 по лентам fids (None — все ленты индекса signals.json) → сводка для журнала задачи
    {status ok|partial|skip|error, reason?, feeds, calls, headlines, flagged, events_new, matches_new, failed, tokens,
    cost_rub, log_written, log_pending}. Всё внешнее подменяется: save/append — hub-api, call/transport — модель,
    environ — окружение с ключом, cond_rows — строки условий (conditions_merge), signals_lock — замок записи signals.json,
    page_getter / text_gate / text_sleep — загрузка страниц раскрытий без сути, затвор пауз (по умолчанию FEED_GATE) и сон;
    scale_getter — загрузка страницы показателей эмитента (monitor_scale, тот же затвор и сон); index_quotes — котировки
    досок индексов hub-api (предварительный остаток события за сегодня, monitor_factors) или None."""
    data_dir = Path(data_dir)
    read = read or MJ.root_reader(root)
    save = save or jobs.save
    append = append or jobs.append
    day = now.astimezone(MJ.MSK).date()
    t_iso = day.isoformat()
    ctx, why = gates(settings, data_dir, environ=environ, catalog_path=catalog_path, today=today)
    if ctx is None:
        return {"status": "skip", "reason": why, "calls": 0}
    sig = MJ.current_signals(data_dir, read)
    if not sig:
        return {"status": "skip", "reason": "signals.json ещё нет — проход 1 не отработал", "calls": 0}
    if fids is None and "feeds" in (sig.get("steps_off") or []):    # утренний проход без лент: новых заголовков нет
        return {"status": "skip", "reason": "ленты эмитента выключены в «Настройки → Монитор» — разбирать нечего", "calls": 0}
    ix = sig.get("feeds") if isinstance(sig.get("feeds"), dict) else {}
    groups = _held_meta(None, ix)
    todo = sorted(groups) if fids is None else [f for f in fids if f in groups]
    rel = prompt_file(registry_path)
    version = prompt_version(rel)
    try:
        template = prompt_path(registry_path).read_text(encoding="utf-8")
    except OSError as exc:
        return {"status": "error", "reason": f"нет промта {rel}: {exc}", "calls": 0}
    rows, _ = MJ.price_rows(read, day.year)
    days = trading_days(rows)
    fx, fx_date = MS.fx_of(rows)
    with_amount = "amount_quote" in template          # промт с суммой события (tag-v3 и новее): поле amount_rub в записи
    texts = TextLoader(data_dir, getter=page_getter, gate=text_gate, sleep=text_sleep, now=now)
    table = llm_status.refresh_prices(data_dir, ctx["catalog"], now=now, fetch=prices_fetch)
    cap_tokens = int(ctx["catalog"]["limits"].get("per_run_token_cap") or 0)
    st_p = data_dir / STATE
    st = _read_json(st_p, {})
    st = st if isinstance(st, dict) and st.get("schema") == "monitor-events-state@1" else {"schema": "monitor-events-state@1", "feeds": {}}
    stats = _read_json(data_dir / STATS_CACHE, {})
    stats = stats if isinstance(stats, dict) else {}
    secrets = [ctx["env"].get(p["api_key_env"], "") for p in ctx["catalog"]["providers"]]
    lines, statuses_all = [], []
    summ = {"feeds": 0, "calls": 0, "headlines": 0, "flagged": 0, "events_new": 0, "matches_new": 0, "failed": 0,
            "tokens": 0, "cost_rub": Decimal(0), "limit": None, "provider_down": None}
    ev_docs, touched = {}, set()
    cond_open = {c["condition_id"]: c["text"] for c in open_event_conditions(cond_rows, [k for g in groups.values() for k in g["keys"]])} \
        if cond_rows is not None else None
    stop = False

    def log_line(line, fid, batch, attempt, result=None):
        line = {"at": jobs.now_iso(now), **line, "feed": fid, "attempt": attempt,
                "input": [log_input(h, days) for h in batch], "result": result}
        line = llm_status._scrub(line, secrets)
        lines.append(line)
        summ["calls"] += 1
        summ["tokens"] += int(line.get("tokens_in") or 0) + int(line.get("tokens_out") or 0)
        summ["cost_rub"] += _dec(line.get("cost_rub")) or Decimal(0)
        return line

    for fid in todo:
        if stop:
            break
        feed = MJ.cached_feed(data_dir, fid)
        g = groups[fid]
        old = cached_events(data_dir, fid)
        doc = json.loads(json.dumps(old)) if old else {"schema": EVENTS_SCHEMA, "key": fid, "name": g["name"],
                                                         "keys": sorted(g["keys"]), "types": EVENT_TYPES,
                                                         "events": [], "matches": []}
        doc.update(name=(feed or {}).get("name") or g["name"], keys=sorted(g["keys"]), types=EVENT_TYPES)
        ev_docs[fid] = doc
        if not feed:
            continue
        first_run = fid not in st["feeds"]
        fst = st["feeds"].setdefault(fid, {"since": t_iso, "tagged": {}, "attempts": {}, "failed_why": {}})
        tg, att = fst.setdefault("tagged", {}), fst.setdefault("attempts", {})
        start = (day - timedelta(days=FIRST_DAYS)).isoformat()
        cand = []
        for e in feed.get("entries") or []:
            i = _sid(e.get("id"))
            if not i or i in tg:
                continue
            if first_run and str(e.get("date") or "") < start:
                tg[i] = "pre"
            elif price_headline(e):
                tg[i] = "price"
            else:
                cand.append(e)
        cand.sort(key=lambda e: (str(e.get("date") or ""), str(e.get("time") or "")), reverse=True)
        if not cand:
            continue
        summ["feeds"] += 1
        conds = open_event_conditions(cond_rows, g["keys"])
        kind = securities_kind(g["classes"])
        for b0 in range(0, len(cand), BATCH_MAX):
            if summ["calls"] >= CALLS_MAX:
                summ["limit"] = f"предел {CALLS_MAX} вызовов за проход"
                stop = True
                break
            if cap_tokens and summ["tokens"] >= cap_tokens:
                summ["limit"] = f"предел {cap_tokens} токенов за проход (limits.per_run_token_cap)"
                stop = True
                break
            ents = cand[b0:b0 + BATCH_MAX]
            batch = [headline_input(e, texts.text(e)[0] if bare_disclosure(e) else None) for e in ents]
            texts.save()
            by_e = {_sid(e["id"]): e for e in ents}
            attempt = max(int(att.get(_sid(h["id"]), 0)) for h in batch) + 1
            prompt = render_prompt(template, today=t_iso, issuer=doc["name"], kind=kind, headlines=batch, conditions=conds)
            first, l1 = call_role(ctx, FIRST_ROLE, prompt, batch, conds, settings=settings, call=call, transport=transport,
                                  registry_path=registry_path, table=table, clock=clock, version=version)
            summ["headlines"] += len(batch)
            used = FIRST_ROLE
            if (first is None and l1.get("reason") in PROVIDER_DOWN and ctx["second"] is not None
                    and summ["calls"] + 2 <= CALLS_MAX
                    and not (cap_tokens and summ["tokens"] + int(l1.get("tokens_in") or 0)
                             + int(l1.get("tokens_out") or 0) >= cap_tokens)):
                # первая роль отказала по сети или провайдеру — один вызов запасной ролью тем же промтом
                log_line(l1, fid, batch, attempt, {"outcome": "check_failed", "fallback": SECOND_ROLE})
                first, l1 = call_role(ctx, SECOND_ROLE, prompt, batch, conds, settings=settings, call=call,
                                      transport=transport, registry_path=registry_path, table=table, clock=clock,
                                      version=version)
                l1 = {**l1, "purpose": FALLBACK_PURPOSE}
                used = SECOND_ROLE
            if first is None:
                log_line(l1, fid, batch, attempt, {"outcome": "check_failed"})
                for h in batch:
                    i = _sid(h["id"])
                    att[i] = int(att.get(i, 0)) + 1
                    if att[i] >= MAX_ATTEMPTS:
                        tg[i] = "failed"
                        fst.setdefault("failed_why", {})[i] = (l1.get("reason") or "проверка не удалась")[:100]
                        summ["failed"] += 1
                if l1.get("reason") in STOP_REASONS:
                    summ["provider_down"] = l1.get("error") or l1.get("reason")
                    stop = True
                    break
                continue
            flagged = first["events"]
            second, l2, ctx_batch = None, None, []
            if (flagged or first["matches"]) and ctx["second"] is not None and used == FIRST_ROLE:
                ids = [e["id"] for e in flagged] + [m["id"] for m in first["matches"]]
                ctx_batch = neighbours(batch, ids)
                p2 = render_prompt(template, today=t_iso, issuer=doc["name"], kind=kind, headlines=ctx_batch,
                                   conditions=conds)
                second, l2 = call_role(ctx, SECOND_ROLE, p2, ctx_batch, conds, settings=settings, call=call,
                                       transport=transport, registry_path=registry_path, table=table, clock=clock,
                                       version=version)
            existing = [{"id": x["id"], "type": x["type"], "date": x.get("date"), "time": x.get("time"),
                         "std": x.get("std")} for x in doc["events"]]
            kept, dups = dedup(flagged, batch, existing)
            ag = agree(kept, second)
            am = agree_matches(first["matches"], second)
            models = {FIRST_ROLE: l1["model"], SECOND_ROLE: (l2 or {}).get("model") if l2 and second is not None else None}
            if used == SECOND_ROLE:                  # ответ запасной роли: первой нет, второй проверки нет
                models = {FIRST_ROLE: None, SECOND_ROLE: l1["model"]}
            fb = {"fallback": SECOND_ROLE} if used == SECOND_ROLE else {}
            res1 = {"outcome": "ok", "events": [{"id": e["id"], "type": e["type"], "status": ag[_sid(e["id"])][0]}
                                                for e in kept],
                    "dups": dups, "matches": [{"condition_id": m["condition_id"], "id": m["id"]} for m in first["matches"]],
                    **fb}
            log_line(l1, fid, batch, attempt, res1)
            if l2 is not None:
                log_line(l2, fid, ctx_batch, 1, {"outcome": "ok" if second is not None else "check_failed",
                             "events": [{"id": e["id"], "type": e["type"]} for e in (second or {}).get("events") or []]})
            by_h = {_sid(h["id"]): h for h in batch}
            for e in kept:
                src = by_e[_sid(e["id"])]
                h = by_h[_sid(e["id"])]
                status, t2 = ag[_sid(e["id"])]
                rec = {"id": src["id"], "date": src.get("date"), "time": src.get("time"), "title": src.get("title"),
                       "url": src.get("url"), "type": e["type"], "type_ru": EVENT_TYPES[e["type"]], "quote": e["quote"],
                       "note": e.get("note"), "status": status, "models": models, "prompt": version,
                       "tagged_at": jobs.now_iso(now), "text_passed": bool(h.get("text")),
                       **({"text_len": len(h["text"])} if h.get("text") else {}),
                       **({"text_missing": True} if h.get("text_missing") else {}),
                       **timing(src.get("date"), src.get("time"), days), "price": None, **fb}
                if e["type"] == "report":
                    rec["std"] = report_std(src.get("title"), h.get("text"))
                if with_amount:
                    rec.update(event_amount(e, fx, fx_date))
                if e.get("stake") is not None:
                    rec["stake"] = e["stake"]
                if status == "type_disputed":
                    rec["types"] = {FIRST_ROLE: e["type"], SECOND_ROLE: t2}
                if e.get("note_dropped"):
                    rec["note_dropped"] = True
                d_ids = [i for i, to in dups.items() if _sid(to) == _sid(e["id"])]
                if d_ids:
                    rec["dups"] = [by_e[i]["id"] for i in d_ids]
                doc["events"].append(rec)
                statuses_all.append(status)
                summ["events_new"] += 1
            for i, to in dups.items():               # повтор уже записанного события
                old_ev = next((x for x in doc["events"] if _sid(x["id"]) == _sid(to) and x.get("tagged_at") != jobs.now_iso(now)), None)
                if old_ev is not None:
                    old_ev.setdefault("dups", [])
                    if by_e[i]["id"] not in old_ev["dups"]:
                        old_ev["dups"].append(by_e[i]["id"])
            for m in first["matches"]:
                src = by_e[_sid(m["id"])]
                doc["matches"] = [x for x in doc.get("matches") or []
                                  if (_sid(x.get("condition_id")), _sid(x.get("id"))) != (_sid(m["condition_id"]), _sid(m["id"]))]
                doc["matches"].append({"condition_id": m["condition_id"],
                                       "condition_text": next((c["text"] for c in conds if c["condition_id"] == m["condition_id"]), None),
                                       "id": src["id"], "date": src.get("date"), "time": src.get("time"),
                                       "title": src.get("title"), "url": src.get("url"), "quote": m["quote"],
                                       "status": am[(_sid(m["condition_id"]), _sid(m["id"]))], "models": models,
                                       "tagged_at": jobs.now_iso(now), **fb})
                summ["matches_new"] += 1
            summ["flagged"] += len(kept)
            for h in batch:
                tg[_sid(h["id"])] = t_iso
                att.pop(_sid(h["id"]), None)
            touched.add(fid)
        # состояние не растёт без предела: id, которых в ленте уже нет, уходят (лента хранит до 200 записей)
        live = {_sid(e.get("id")) for e in feed.get("entries") or []}
        if len(tg) > 3 * MJ.FEED_KEEP:
            fst["tagged"] = {k: v for k, v in tg.items() if k in live}
        # размеченная лента записывается сразу (события и состояние «что уже размечено»): проход по всем лентам идёт
        # минуты, и прерванный (перезапуск контейнера) терял всё оплаченное. Цена к событию — в конце прохода.
        if fid in touched:
            try:
                store_events(data_dir, doc, cached_events(data_dir, fid), save, now)
                _write_json(st_p, st)
            except Exception:  # noqa: BLE001 — запись повторится в конце прохода, ошибка попадёт в сводку там
                pass

    # реакция цены — код: по событиям без цены или без следующего дня; торговый день реакции — в запись события
    hs = MJ.held(holdings_fn() if holdings_fn else MJ.prices_job.holdings(root))
    stocks = [h["key"] for h in hs if h["class"] == "stock"]
    try:                               # собственный остаток бумаги в день реакции и на следующий (monitor_factors)
        import monitor_factors as MF
        fctx = MF.Context(data_dir, read, day.year, index_quotes=index_quotes, today=t_iso)
    except Exception:  # noqa: BLE001 — без рядов разложения реакция цены считается как раньше
        MF = fctx = None
    cfg = hub_settings.monitor_from((settings or {}).get("monitor"))
    k_sig = sigma_k(cfg)
    scales = MS.ScaleLoader(data_dir, getter=scale_getter, gate=text_gate, sleep=text_sleep, now=now)
    retry = {"stop": stop, "calls": 0}

    def retry_mark(e, status, **kw):
        e["scale_retry"] = {"at": jobs.now_iso(now), "status": status, "prompt": version,
                            **{k: v for k, v in kw.items() if v is not None}}
        sr = summ.setdefault("scale_retry", {})
        sr[status] = sr.get(status, 0) + 1

    def retry_feed(fid, doc, iss):
        """Уточнение масштаба по тексту записи (блок «уточнение масштаба» выше) по событиям ленты."""
        src_by = {_sid(x.get("id")): x for x in (MJ.cached_feed(data_dir, fid) or {}).get("entries") or []}
        kind = securities_kind(groups[fid]["classes"])
        for e in doc["events"]:
            if retry["stop"]:
                return
            why = retry_due(e, day)
            if why is None or (why == "no_amount" and not MS.issuer_known(iss)):
                continue
            prev = e.get("scale_retry") if isinstance(e.get("scale_retry"), dict) else {}
            if (retry["calls"] >= SCALE_RETRY_MAX or summ["calls"] >= CALLS_MAX
                    or (cap_tokens and summ["tokens"] >= cap_tokens)):
                retry_mark(e, "deferred", need=why, why="calls_limit")
                continue
            src = {**(src_by.get(_sid(e.get("id"))) or {}),
                   **{k: e.get(k) for k in ("id", "date", "time", "title", "url") if e.get(k) is not None}}
            t, how = texts.text(src)
            if how == "limit":                         # предел страниц за проход — следующим проходом
                retry_mark(e, "deferred", need=why, why="pages_limit")
                continue
            if t is TEXT_MISSING:
                n = int(prev.get("attempts") or 0) + 1 if prev.get("status") == "text_missing" else 1
                retry_mark(e, "text_missing", need=why, attempts=SCALE_RETRY_TEXT_TRIES if how == "bad_url" else n,
                           why=str(how)[:100])
                continue
            h = headline_input(src, t)
            prompt = render_prompt(template, today=t_iso, issuer=doc["name"], kind=kind, headlines=[h], conditions=[])
            second, ln = call_role(ctx, FIRST_ROLE, prompt, [h], [], settings=settings, call=call, transport=transport,
                                   registry_path=registry_path, table=table, clock=clock, version=version)
            retry["calls"] += 1
            ln = {**ln, "purpose": SCALE_RETRY_PURPOSE}
            if second is None and ln.get("reason") in STOP_REASONS:   # бюджет, ключ, провайдер — молча до следующего прохода
                log_line(ln, fid, [h], 1, {"outcome": "deferred", "id": e["id"]})
                retry["stop"] = True
                return
            status, fields, t2 = retry_result(e, second, why, fx, fx_date)
            if fields:
                if "amount_rub" in fields and "amount_why" not in fields:
                    e.pop("amount_why", None)
                e.update(fields)
            differs = t2 is not None and t2 != e.get("type")
            retry_mark(e, status, need=why, type_retry=t2 if differs else None, type_differs=True if differs else None,
                       flagged=False if second is not None and t2 is None else None)
            log_line(ln, fid, [h], int(prev.get("attempts") or 0) + 1,
                     {"outcome": "ok" if second is not None else "check_failed", "id": e["id"], "status": status,
                      "type": e.get("type"), "type_retry": t2, **({"type_differs": True} if differs else {})})

    for fid in list(ev_docs):
        doc = ev_docs[fid]
        keys = groups[fid]["keys"]
        due = [e for e in doc["events"] if retry_due(e, day) == "no_amount"] if not retry["stop"] else []
        # порог существенности (monitor_scale): масштаб эмитента — только если есть событие с суммой (или событие без
        # суммы, которое уточняется по тексту записи)
        iss = None
        if any(MS.needs_issuer(e) for e in doc["events"]) or due:
            try:
                iss = scales.get(fid, [k for k, c in zip(keys, groups[fid]["classes"]) if c == "stock"])
            except Exception:  # noqa: BLE001 — масштаб не получен: события с «масштаб неизвестен»
                iss = scales.cached(fid)
        if not retry["stop"]:
            retry_feed(fid, doc, iss)
        for e in doc["events"]:
            MS.apply(e, iss)
        thrs = {k: cfg["row_pct"].get(c, MJ.PRICE_MOVE_DEFAULT) for k, c in zip(keys, groups[fid]["classes"])}
        for e in doc["events"]:
            if not price_complete(e.get("price"), keys):
                p = event_price(e, keys, stocks, rows)
                if p is not None:
                    e["price"] = p
                    e.update(timing(e.get("date"), e.get("time"), days))
            if fctx is not None and isinstance(e.get("price"), dict) and not MF.own_complete(e["price"], keys):
                MF.attach_event_own(e["price"], keys, fctx)
            # вывод «сдвинулась / нет» — у всех событий с ценой, и у старых с полной ценой (поле дописывается)
            if isinstance(e.get("price"), dict):
                e["price"]["react_by_key"] = {k: event_react(e["price"], k, thrs[k], k_sig) for k in keys}
    errs = []
    for fid, doc in ev_docs.items():
        if not doc["events"] and not doc.get("matches") and cached_events(data_dir, fid) is None:
            continue
        try:
            store_events(data_dir, doc, cached_events(data_dir, fid), save, now)
        except Exception as exc:  # noqa: BLE001 — запись одной ленты не роняет проход
            errs.append(f"{fid}: {type(exc).__name__}: {exc}"[:200])
    all_docs = {}
    for p in sorted((data_dir / EVENTS_CACHE).glob("*.json")) if (data_dir / EVENTS_CACHE).is_dir() else []:
        d = cached_events(data_dir, p.stem)
        if d:
            all_docs[p.stem] = d
    try:
        with MATCHES_LOCK:                     # решение владельца (decide) пишет тот же файл
            md = apply_decisions(matches_doc(all_docs, cond_open, now), read_decisions(data_dir), t_iso)
            old_m = _read_json(data_dir / EVENTS_CACHE / "_matches.json", None)
            if not isinstance(old_m, dict) or old_m.get("matches") != md["matches"]:
                save(MATCHES_FILE, json.dumps(md, ensure_ascii=False, indent=1) + "\n")
                _write_json(data_dir / EVENTS_CACHE / "_matches.json", md)
    except Exception as exc:  # noqa: BLE001
        errs.append(f"event-matches: {type(exc).__name__}: {exc}"[:200])

    # signals.json: события за 14 дней и признаки — под замком записи (кнопки и дневной проход пишут тот же файл)

    def _attach():
        cur = MJ.current_signals(data_dir, read)
        if not cur:
            return False
        before = json.dumps(cur.get("events"), sort_keys=True, default=str) + json.dumps(
            [(r.get("key"), r.get("events"), r.get("event_flags")) for r in cur.get("securities") or []], default=str)
        st["_data"] = str(data_dir)
        attach_signals(cur, all_docs, st, cfg, day, now, days=days)
        st.pop("_data", None)
        after = json.dumps(cur.get("events"), sort_keys=True, default=str) + json.dumps(
            [(r.get("key"), r.get("events"), r.get("event_flags")) for r in cur.get("securities") or []], default=str)
        if before.replace(cur["events"]["built_at"], "") == after.replace(cur["events"]["built_at"], ""):
            return False
        MJ.save_signals(data_dir, cur, save)
        return True
    try:
        if signals_lock is not None:
            with signals_lock:
                wrote = _attach()
        else:
            wrote = _attach()
    except Exception as exc:  # noqa: BLE001
        wrote = False
        errs.append(f"signals.json: {type(exc).__name__}: {exc}"[:200])

    _write_json(st_p, st)
    for ln in lines:
        stats_add(stats, now, ln)
    if statuses_all:
        stats_add_status(stats, now, statuses_all)
    _write_json(data_dir / STATS_CACHE, stats)
    if lines:
        calls_add(data_dir, now, lines)
        try:
            save(STATS_FILE, json.dumps(stats_view(stats, now), ensure_ascii=False, indent=1) + "\n")
        except Exception as exc:  # noqa: BLE001
            errs.append(f"llm-stats: {type(exc).__name__}: {exc}"[:200])
    written, pending = flush_log(data_dir, lines, now, append)
    texts.save()
    scales.save()
    out = {**summ, "cost_rub": str(summ["cost_rub"].quantize(Decimal("0.000001"))), "log_written": written,
           "log_pending": pending, "signals": wrote, "prompt": version,
           "texts": {k: v for k, v in texts.stats.items() if v} or None,
           "scale": {k: v for k, v in scales.stats.items() if v} or None}
    out = {k: v for k, v in out.items() if v is not None}
    out["status"] = "partial" if (errs or summ["provider_down"] or summ["failed"]) else "ok"
    if errs:
        out["error"] = "; ".join(errs[:3])
    return out


def stats_add_status(stats, now, statuses):
    month = f"{now.astimezone(MJ.MSK):%Y-%m}"
    if stats.get("month") != month:
        stats.clear()
        stats.update({"schema": STATS_SCHEMA, "month": month, "by": {}})
    sc = stats["by"].setdefault(f"{SCENARIO}/agreement", {k: 0 for k in STATUSES})
    for s in statuses:
        sc[s] = sc.get(s, 0) + 1


# ─────────────────────────── находки и деньги (_hub/checks/llm.json) ───────────────────────────
CHECK_PAGE = "llm"
CHECK_FAIL_LAST = 5                  # последние столько вызовов — все сбои провайдера → «провайдер недоступен»
CHECK_VALID_DAYS = 7
CHECK_VALID_SHARE = Decimal("0.2")
CHECK_VALID_MIN = 5                  # меньше вызовов за 7 дней — долю не считаем
RUNWAY_RED_DAYS = 2
HUB_API = "/tools/hub.html#settings=api"
FIX_API = "Открыть хаб → «Настройки → API»: «Проверить связь», расход и остаток."


def _rub_text(v):
    d = _dec(v)
    if d is None:
        return "?"
    s = f"{d.quantize(Decimal('1')):,}".replace(",", " ")
    return f"{s} ₽"


def _days_word(n):
    return MJ._plural(n, "день", "дня", "дней")


def money_state(status, settings):
    """Деньги у провайдера по статусу llm_status.status() и порогам настроек → {balance, runway_days, avg_day_rub,
    warn_rub, warn_days, low_balance, low_runway, red} или None — остаток неизвестен (находки и push нет)."""
    bal = _dec(((status or {}).get("balance") or {}).get("rub"))
    if bal is None:
        return None
    warn_rub = hub_settings.llm_balance_warn_from(settings)
    warn_days = hub_settings.llm_runway_warn_from(settings)
    rd = (status or {}).get("runway_days")
    low_bal = bal < warn_rub
    low_run = isinstance(rd, int) and rd < warn_days
    return {"balance": bal, "runway_days": rd, "avg_day_rub": (status or {}).get("avg_day_rub"), "warn_rub": warn_rub,
            "warn_days": warn_days, "low_balance": low_bal, "low_runway": low_run,
            "red": low_bal or (isinstance(rd, int) and rd < RUNWAY_RED_DAYS)}


def balance_text(ms):
    """«У провайдера 100 ₽ — хватит примерно на 10 дней» (запас — по ВСЕМУ расходу, худший случай; не ограничен — только рубли)."""
    t = f"У провайдера {_rub_text(ms['balance'])}"
    if isinstance(ms.get("runway_days"), int):
        n = ms["runway_days"]
        t += f" — хватит примерно на {n} {_days_word(n)}"
    return t


SCALE_BAD_MIN = 3                      # столько эмитентов с неразобранной страницей показателей — находка


def scale_item(scale):
    """Находка «страница показателей smart-lab не разбирается» (решение владельца): без неё порог существенности
    отваливается молча — события получают «масштаб неизвестен» вместо «мелкое». scale — кэш monitor_scale ({код ленты:
    запись}). Считаются эмитенты с акцией, у которых страница загружалась: no_data (таблицы нет или в ней нет выручки
    и капитализации) и error. Находка — от SCALE_BAD_MIN таких эмитентов или когда их не меньше половины проверенных
    (и хотя бы два). → dict page_checks._item или None."""
    import page_checks
    tried = {k: v for k, v in (scale or {}).items()
             if isinstance(v, dict) and v.get("status") in ("ok", "no_data", "error")}
    bad = sorted(k for k, v in tried.items() if v["status"] != "ok")
    if not (len(bad) >= SCALE_BAD_MIN or (len(bad) >= 2 and 2 * len(bad) >= len(tried))):
        return None
    names = ", ".join(str(tried[k].get("ticker") or k) for k in bad[:6]) + (f" и ещё {len(bad) - 6}" if len(bad) > 6 else "")
    return page_checks._item("scale_source", "scale_source", "yellow",
                             f"Размер компаний не определяется: {len(bad)} из {len(tried)}",
                             f"Страница показателей smart-lab не разбирается у {names}. Порог существенности для их "
                             "событий не работает: вместо «мелкое» — «масштаб неизвестен».",
                             "Проверить страницу smart-lab.ru/q/<тикер>/f/y/ — если сменилась вёрстка, поправить разбор "
                             "(monitor_scale.parse_fundamentals).", HUB_API)


def check_items(status, settings, calls, today, scale=None):
    """Находки проверки «llm» (форма page-check@1, как у page_checks._item): провайдер недоступен, доля отказов
    проверки, расход месяца, деньги у провайдера, источник размера компаний (scale_item)."""
    import page_checks
    items = []
    tag = [c for c in calls or [] if isinstance(c, dict)]
    last = tag[-CHECK_FAIL_LAST:]
    if len(last) == CHECK_FAIL_LAST and all(not c.get("ok") and c.get("reason") in PROVIDER_DOWN for c in last):
        items.append(page_checks._item("llm_provider_down", "llm_provider", "red", "Провайдер модели недоступен",
                                       f"Последние {CHECK_FAIL_LAST} вызовов модели — сбои провайдера "
                                       f"({last[-1].get('reason')}, последний {str(last[-1].get('at'))[:16].replace('T', ' ')}).",
                                       FIX_API, HUB_API))
    since = (date.fromisoformat(today) - timedelta(days=CHECK_VALID_DAYS)).isoformat()
    week = [c for c in tag if str(c.get("at") or "")[:10] > since]
    bad = sum(1 for c in week if c.get("reason") == llm_guard.REASON_VALIDATION)
    if len(week) >= CHECK_VALID_MIN and Decimal(bad) / Decimal(len(week)) > CHECK_VALID_SHARE:
        pct = (Decimal(bad) * 100 / Decimal(len(week))).quantize(Decimal("1"))
        items.append(page_checks._item("llm_validation", "llm_validation", "yellow",
                                       f"Ответы модели не проходят проверку: {pct} % за 7 дней",
                                       f"{bad} из {len(week)} вызовов за {CHECK_VALID_DAYS} дней не прошли проверку ответа "
                                       "(чужой id, цитата не из заголовка, тип вне кодлиста).",
                                       "Разобрать журнал Portfolio/monitor/llm-log/ и поправить промт или модель.", HUB_API))
    b = (status or {}).get("budget") or {}
    share = _dec(b.get("share"))
    if share is not None and share >= llm_guard.WARN_SHARE:
        red = share >= 1
        items.append(page_checks._item("llm_budget", "llm_budget", "red" if red else "yellow",
                                       f"Расход месяца на модель: {_rub_text(b.get('spent_rub'))} из {_rub_text(b.get('cap_rub'))}",
                                       ("Потолок исчерпан — вызовы модели не делаются до следующего месяца."
                                        if red else "Израсходовано 80 % и больше месячного потолка."),
                                       "Поднять потолок limits.monthly_cap_rub в llm.json или подождать нового месяца.", HUB_API))
    ms = money_state(status, settings)
    if ms is not None and (ms["low_balance"] or ms["low_runway"] or ms["red"]):
        if isinstance(ms["runway_days"], int):
            title = f"Средств у провайдера хватит примерно на {ms['runway_days']} {_days_word(ms['runway_days'])}"
        else:
            title = f"У провайдера {_rub_text(ms['balance'])} — меньше порога {_rub_text(ms['warn_rub'])}"
        detail = (f"Остаток {_rub_text(ms['balance'])}; средний расход за 7 дней (весь, не только портфель) — "
                  f"{_rub_text(ms['avg_day_rub']) if ms['avg_day_rub'] else '?'} в день; пороги: {_rub_text(ms['warn_rub'])} "
                  f"и {ms['warn_days']} {_days_word(ms['warn_days'])}.")
        items.append(page_checks._item("llm_balance", "llm_balance", "red" if ms["red"] else "yellow", title, detail,
                                       "Пополнить счёт у провайдера модели.", HUB_API))
    si = scale_item(scale)
    if si is not None:
        items.append(si)
    return items


def check_doc(status, settings, calls, today, ran_at, scale=None):
    import page_checks
    return page_checks._doc(CHECK_PAGE, today, check_items(status, settings, calls, today, scale), ran_at)


def read_scale(data_dir):
    return MS.read_cache(data_dir)


def read_calls(data_dir):
    d = _read_json(Path(data_dir) / CALLS_FILE, [])
    return d if isinstance(d, list) else []


def balance_event(status, settings, today):
    """Push «остаток у провайдера» (не чаще раза в сутки: ключ на дату) или None — порогов не пересекли / остаток
    неизвестен. Условие: остаток ниже порога в рублях ИЛИ запас меньше порога в днях."""
    ms = money_state(status, settings)
    if ms is None or not (ms["low_balance"] or ms["low_runway"]):
        return None
    title = balance_text(ms)
    body = f"Порог: {_rub_text(ms['warn_rub'])} или {ms['warn_days']} {_days_word(ms['warn_days'])} · пополни счёт провайдера"
    return {"key": f"llm_balance:{today}", "title": title, "body": body, "url": HUB_API, "kind": "llm_balance",
            "line": title}
