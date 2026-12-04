"""Разложение движения цены бумаги: рынок + отрасль + собственный остаток (шаг 2 п. 8 плана).

Странно искать причину движения одной бумаги в её новостях, когда просел весь рынок или вся отрасль. Код раскладывает
дневную доходность бумаги на часть, которую объясняют рынок и отрасль, и собственный остаток; сопоставлять с событиями
потом предполагается только остаток. Сейчас главное — правильно собирать данные; выводы — через месяцы. Модели нет,
в прогнозы и стресс модель не входит (заморозка методики не затронута; беты стресса — отдельный расчёт
skills/portfolio-scenario-stress, его числа здесь не используются).

Модель — обычная регрессия по дневным доходностям за окно WINDOW торговых дней (меньше MIN_POINTS точек — «мало данных»):
    r_бумага = α + β1·r_рынок + β2·(r_отрасль − r_рынок) + ε
  * доходность — изменение цены закрытия к предыдущему торговому дню (календарь — торговые дни индекса рынка), в %;
    день без цены бумаги в одной из двух дат — не точка (доходность через пропуск не считается);
  * акции и фонды: рынок — индекс Мосбиржи IMOEX; отрасль — отраслевой индекс биржи, в состав которого входит бумага
    (состав — запросом ISS analytics, кэш COMP_TTL_DAYS дней; ручная поправка «бумага → индекс» — необязательный файл
    DATA/MAP); фонд — только рынок, если поправки нет;
  * облигации: рынок — RGBI (ценовой индекс государственных облигаций); отрасль — ценовой индекс корпоративных облигаций
    RUCBCPNS (доска RTSI: прежний RUCBICP на доске SNDX не обновляется с 31.05.2023 — разведка 24.11), у замещающих и
    валютных выпусков — индекс замещающих облигаций (RURPLCP / RURPLGBCP у государственных), у юаневых — RUCNYCP;
    государственная рублёвая — только RGBI. Ценовой индекс, а не полной доходности: цена облигации в ряду — чистая (% от
    номинала, без НКД), у индекса полной доходности купон даёт ступеньку, которой в цене нет. Редко торгуемый выпуск
    (дней с ценой в окне меньше RARE_SHARE) — регрессия не считается, остаётся простое изменение цены;
  * отраслевой индекс без истории, с нулевой дисперсией или почти совпадающий с рынком (коллинеарность) — только рынок;
    рынок без дисперсии или бумага без дисперсии — регрессии нет (статус flat_market / flat);
  * остаток дня ε = r − (α + β1·r_рынок + β2·(r_отрасль − r_рынок)); σ — стандартное отклонение остатков окна
    (√(SSR / (n − p))); z = ε / σ. Остаток дня считается по модели, оценённой на окне ДО этого дня (вне выборки):
    утренний расчёт за день D — по окну, кончающемуся D−1; дневная проверка цен сегодня — по окну, кончающемуся
    последним закрытием.

float, а не Decimal или fractions: регрессия — статистика по зашумлённым ценам с 3–6 значащими цифрами, двойная точность
(15–16 знаков) избыточна на много порядков, суммы — math.fsum; корень σ иррационален, fractions его не дают, Decimal не
даёт ни точности, ни смысла. float живёт ТОЛЬКО внутри этого модуля: всё, что уходит наружу (signals.json, файлы, push),
— строки с фиксированным числом знаков (FMT), а проценты, нужные порогам дневной проверки (рынок по IMOEX), — Decimal
(index_move). В monitor_job / monitor_intraday / monitor_events float не протекает (сторож — тесты).

Данные (том hub-notify, в библиотеку большие ряды не пишутся):
  DATA/monitor-factors.json         monitor-factors@1: ряды закрытий {бумага: {secid, board, pts {дата: строка}, loaded}},
                                    индексы {код: {pts, checked}}, состав отраслевых индексов {код: {day, members}};
  DATA/monitor-factors-models.json  monitor-factors-models@1: модели по окну ДО последнего закрытия (для дневной проверки),
                                    разложение последнего торгового дня (для утренних сигналов), факторы бумаги;
  DATA/monitor-factor-map.json      ручная поправка (необязательно): {ключ: "MOEXFN"} или {ключ: {"market", "sector"}}.
История: по каждой держимой бумаге с биржевой ценой — один раз на HISTORY_DAYS календарных дней назад (ISS history,
LEGALCLOSEPRICE — официальное закрытие основной сессии: ближе всего к цене 19:00 дневного ряда сайта; CLOSE включает
вечернюю сессию), дальше ряд бумаги пополняется дневным рядом сайта `Portfolio/prices/daily-ГГГГ.jsonl` (на общих датах
выигрывает ISS — одна методика закрытия); индексы — раз в сутки с последней даты (ISS history CLOSE: IMOEX — основная
сессия, IMOEX2 — весь день). Пределы прохода: MAX_REQ запросов к ISS, пауза PAUSE_SEC, бюджет времени BUDGET_SEC;
не успели — следующим проходом. Запросы — только через ru_trust.urlopen (monitor_job.iss_get).

Фонды: модель против IMOEX строится только для фонда класса «Акция» в плане сайта (Portfolio/plan.json funds[T].class,
читается раз за проход). Прочие классы (Кеш, Облигация, Золото, Другое) и фонд без записи или класса в плане — статус
not_applicable: ряда бумаги и индекса для них не грузится, остатка и разложения нет; порог дневного движения
(monitor_job.PRICE_MOVE_PCT) у них остаётся.

ОФЗ с плавающим купоном (ОФЗ-ПК) и с индексируемым номиналом (ОФЗ-ИН): RGBI — индекс выпусков с постоянным купоном, для них
он не фактор — статус not_applicable с причиной, поведение как у фондов не-акций. Вид выпуска — поле issue_kind среза оценки
Portfolio/monitor/valuation.json (bonds.securities[ISIN], коды valuation_bonds.kind_of; читается раз за проход), в старых срезах
без поля — по причине «плавающий купон» / «линкер»; записи нет — запасной путь по номеру серии (SECID или название). Вид
неизвестен — модель строится как раньше. Корпоративные флоатеры не трогаются.

Что пишется наружу (через вызывающего: notifier / monitor_intraday / monitor_events):
  * у сигнала цены в signals.json — market_pct, market_index, sector_pct, sector_index, own_pct, z, r2, n, explained
    (|z| < EXPLAINED_Z), own_move; текст дополняется «· рынок -3,1 %, ИТ -4,2 % · сама бумага -0,8 % (0,4σ)». Пороги
    сигнала и push не меняются; own_move — |остаток| ≥ k·σ (настройка monitor.sigma_k, по умолчанию 3) и не меньше
    OWN_MIN_PCT; бумага с own_move без процентного сигнала — отдельный сигнал вида own_move без push;
  * ряд для будущего анализа `Portfolio/monitor/residuals/ГГГГ.jsonl` — строка на торговый день (дозапись через
    дозапись через hub-api, раз в сутки; повтор даты не пишется, неполная строка исправляется строкой с fix: true —
    append_residuals), у бумаги — σ и её вид, оборот и число сделок дня (из кэша liquidity, новых запросов нет);
  * журнал сигналов `Portfolio/monitor/signals-log/ГГГГ.jsonl` — строка на окончательный сигнал дня (log_signals);
  * реакция цены к событию (monitor_events) — остаток и z в день реакции и на следующий торговый день;
  * вечер (цена бумаги за сегодня в дневном ряду есть, закрытия индекса за сегодня в истории нет): разложение сегодняшнего
    дня и остаток события — по котировке индекса hub-api, provisional: true (source quote, at); в ряд остатков не пишется,
    утренний проход заменяет окончательным (provisional_day, provisional_move, Context(index_quotes, today));
  * сверка гипотез (только данные): own_after — накопленный остаток за 5 и 20 торговых дней после события.
Только stdlib.
"""
import json
import math
import re
import statistics
import time
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import jobs
import liquidity as LQ
import monitor_job as MJ

SCHEMA = "monitor-factors@1"
MODELS_SCHEMA = "monitor-factors-models@1"
STORE = "monitor-factors.json"
MODELS = "monitor-factors-models.json"
MAP = "monitor-factor-map.json"
RESIDUALS_DIR = "Portfolio/monitor/residuals"
SIGNALS_LOG_DIR = "Portfolio/monitor/signals-log"
SIGNALS_LOG_MARK = "monitor-signals-log-written.json"
SIGNALS_LOG_KEEP_DAYS = 30   # сколько дней ключей журнала хранит отметка записи (защита от отстающего зеркала)
WINDOW = 120                 # торговых дней (доходностей) в окне
MIN_POINTS = 40              # меньше — «мало данных»
HISTORY_DAYS = 180           # дозагрузка истории — столько календарных дней назад
MAX_REQ = 200                # запросов к ISS за проход: первая дозагрузка всего набора (две страницы на бумагу) укладывается в один проход; дальше — единицы запросов в день
PAUSE_SEC = 0.5
BUDGET_SEC = 240
PAGE = 100                   # ISS history отдаёт не больше 100 строк на страницу
COMP_TTL_DAYS = 30
RETRY_DAYS = 1
RARE_SHARE = 0.8             # облигация: доля дней с ценой в окне ниже — «редко торгуется»
EXPLAINED_Z = 1.0            # |z| меньше — движение объяснено рынком и отраслью
OWN_MIN_PCT = 0.1            # own_move не ниже стольких % (фонд денежного рынка: σ в сотые доли — шум)
# по умолчанию 3σ, не 2,5σ: устойчивая σ при толстых хвостах даёт 3,7–5,3 % превышений порога 2,5σ вместо ожидавшихся ~1,2 % —
# на наборе бумаг портфеля это несколько шумовых поводов в день (по литературному обзору; решение владельца)
SIGMA_K_DEFAULT = Decimal("3")
EPS_VAR = 1e-12              # средний квадрат отклонения меньше — дисперсии нет
COLLINEAR = 1e-9             # 1 − corr² меньше — отрасль совпадает с рынком
STALE_INDEX_DAYS = 10        # индекс без значения дольше стольких дней до последней даты рынка — «нет истории»
OK_KINDS = ("last", "market", "close")    # виды цены дневного ряда сайта, означающие «торговалось»

MARKET = "IMOEX"
GOV = "RGBI"
CORP = "RUCBCPNS"
INDEXES = {                   # код → (доска ISS, краткое имя для текста)
    "IMOEX": ("SNDX", "рынок"), "RGBI": ("SNDX", "гособлигации"),
    "RUCBCPNS": ("RTSI", "корп. облигации"), "RURPLCP": ("RTSI", "замещающие облигации"),
    "RURPLGBCP": ("RTSI", "гос. замещающие"), "RUCNYCP": ("RTSI", "облигации в юанях"),
    "MOEXOG": ("SNDX", "нефть и газ"), "MOEXEU": ("SNDX", "электроэнергетика"), "MOEXMM": ("SNDX", "металлы и добыча"),
    "MOEXFN": ("SNDX", "финансы"), "MOEXCN": ("SNDX", "потребсектор"), "MOEXCH": ("SNDX", "химия"),
    "MOEXTN": ("SNDX", "транспорт"), "MOEXIT": ("RTSI", "ИТ"), "MOEXRE": ("RTSI", "недвижимость"),
}
# отраслевые индексы акций (MOEXTL не обновляется с 19.03.2026 — разведка 24.11, в списке нет)
SECTORS = ("MOEXFN", "MOEXOG", "MOEXMM", "MOEXEU", "MOEXCN", "MOEXCH", "MOEXTN", "MOEXIT", "MOEXRE")
MARKET_DAT = {"IMOEX": "рынке", "RGBI": "гособлигациях"}
BOARD_MARKET = {"TQOB": "bonds", "TQCB": "bonds", "TQIR": "bonds", "SNDX": "index", "RTSI": "index"}
ISS = "https://iss.moex.com/iss"
HIST_URL = (ISS + "/history/engines/stock/markets/{market}/boards/{board}/securities/{secid}.json?from={frm}&till={till}"
            "&start={start}&iss.meta=off&iss.only=history&history.columns=TRADEDATE,CLOSE,LEGALCLOSEPRICE")
COMP_URL = ISS + "/statistics/engines/stock/markets/index/analytics/{code}.json?iss.meta=off&limit=100"
# фиксированное число знаков строк наружу
FMT = {"pct": 3, "z": 2, "r2": 3, "beta": 3, "alpha": 4, "sigma": 4, "t": 2, "p": 4}


# ─────────────────────────── мелочи ───────────────────────────
def _s(v, kind):
    """float → строка с фиксированным числом знаков (FMT[kind]); None/нечисло — None."""
    if v is None or not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return None
    out = f"{v:.{FMT[kind]}f}"
    return "0." + "0" * FMT[kind] if out.lstrip("-").strip("0.") == "" else out   # без «-0.000»


def _f(v):
    """Строка / Decimal / число → float > 0 или None (цены)."""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(str(v))
    except ValueError:
        return None
    return x if math.isfinite(x) and x > 0 else None


def _num(v):
    """Строка с числом (в том числе отрицательным) → float или None."""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(str(v))
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _ru1(v):
    """Процент для текста: одна цифра после запятой, знак плюс у роста (как MJ._pct_text, но короче)."""
    s = f"{v:.1f}"
    if s in ("-0.0", "0.0"):
        s = "0.0"
    s = s.replace(".", ",")
    return ("+" + s) if v > 0 and s != "0,0" else s


def _z1(z):
    return f"{abs(z):.1f}".replace(".", ",") + "σ"


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ─────────────────────────── регрессия ───────────────────────────
def _betacf(a, b, x):
    """Непрерывная дробь неполной бета-функции (метод Ленца)."""
    tiny, c, d = 1e-300, 1.0, 1.0 - (a + b) * x / (a + 1.0)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                    -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1.0 + num * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + num / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1.0) < 1e-12:
            break
    return h


def t_pvalue(t, df):
    """Двусторонний p-value статистики Стьюдента с df степенями свободы: P(|T| ≥ |t|) = I_x(df/2, 1/2), x = df/(df+t²)."""
    if t is None or df <= 0:
        return None
    x = df / (df + t * t)
    if x >= 1.0:
        return 1.0
    if x <= 0.0:
        return 0.0
    a, b = df / 2.0, 0.5
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return min(1.0, front * _betacf(a, b, x) / a)
    return max(0.0, 1.0 - front * _betacf(b, a, 1.0 - x) / b)


STILL_SHARE = 0.25           # дней без движения цены больше — сигма обычная, не устойчивая
MAD_K = 1.4826               # медиана абсолютных отклонений → σ нормального распределения


def robust_sigma(res):
    """Устойчивый размах остатков: MAD_K · медиана |e − медиана e| (решение владельца). Редкие выбросы — день
    отчёта, шок без новости — её почти не двигают, поэтому после сильного дня следующие события не кажутся слабее.
    Больше половины остатков совпадают (бумага почти не торгуется) — None: берётся обычная оценка."""
    if not res:
        return None
    med = statistics.median(res)
    mad = statistics.median(abs(e - med) for e in res)
    return MAD_K * mad if mad > 0 else None


def fit(y, x1, x2=None):
    """МНК с константой: y = α + b1·x1 (+ b2·x2). → dict {status, n, alpha, b1, b2, sigma, r2, dropped, t1, p1, t2, p2}
    (float). sigma — устойчивая (robust_sigma), sigma_ols — обычная √(SSR/(n − p)), для сравнения. t и p — проверка «коэффициент равен нулю» (двусторонняя, Стьюдент с n − p степенями свободы); ошибки
    коэффициентов устойчивы к разной дисперсии по дням (Уайт, HC1) — у дневных доходностей она непостоянна.
    status: ok | few (меньше MIN_POINTS) | flat_market (нет дисперсии x1) | flat (нет дисперсии y).
    x2 без дисперсии или почти коллинеарный x1 — отбрасывается (dropped: flat | collinear), модель с одним фактором."""
    n = len(y)
    out = {"status": "ok", "n": n, "alpha": None, "b1": None, "b2": None, "sigma": None, "sigma_kind": None, "r2": None, "dropped": None,
           "t1": None, "p1": None, "t2": None, "p2": None}
    if n < MIN_POINTS:
        out["status"] = "few"
        return out
    my, m1 = math.fsum(y) / n, math.fsum(x1) / n
    dy = [v - my for v in y]
    d1 = [v - m1 for v in x1]
    syy, s11 = math.fsum(v * v for v in dy), math.fsum(v * v for v in d1)
    s1y = math.fsum(a * b for a, b in zip(d1, dy))
    if s11 / n < EPS_VAR:
        out["status"] = "flat_market"
        return out
    if syy / n < EPS_VAR:
        out["status"] = "flat"
        return out
    b2, m2 = None, 0.0
    if x2 is not None:
        m2 = math.fsum(x2) / n
        d2 = [v - m2 for v in x2]
        s22 = math.fsum(v * v for v in d2)
        s12 = math.fsum(a * b for a, b in zip(d1, d2))
        s2y = math.fsum(a * b for a, b in zip(d2, dy))
        if s22 / n < EPS_VAR:
            out["dropped"] = "flat"
        else:
            det = s11 * s22 - s12 * s12
            if det <= COLLINEAR * s11 * s22:
                out["dropped"] = "collinear"
            else:
                b1 = (s1y * s22 - s2y * s12) / det
                b2 = (s2y * s11 - s1y * s12) / det
    if b2 is None:
        b1 = s1y / s11
        m2 = 0.0
        x2 = None
    alpha = my - b1 * m1 - (b2 * m2 if b2 is not None else 0.0)
    res = [y[i] - alpha - b1 * x1[i] - (b2 * x2[i] if b2 is not None else 0.0) for i in range(n)]
    ssr = math.fsum(e * e for e in res)
    p = 3 if b2 is not None else 2
    sigma_ols = math.sqrt(ssr / (n - p))
    still = sum(1 for v in y if v == 0.0) / n            # дни без движения цены: бумага торгуется редко
    rob = None if still > STILL_SHARE else robust_sigma(res)   # там медиана остатков — про «нет сделок», не про размах
    out.update(alpha=alpha, b1=b1, b2=b2, sigma=rob or sigma_ols, sigma_kind="mad" if rob else "ols", sigma_ols=sigma_ols,
               r2=max(0.0, 1.0 - ssr / syy))
    # ошибки коэффициентов (HC1) по центрированным факторам: «бутерброд» (X'X)⁻¹ · Σ e²·x·x' · (X'X)⁻¹ · n/(n − p)
    k = n / (n - p)
    if b2 is None:
        v1, v2 = k * math.fsum(e * e * a * a for e, a in zip(res, d1)) / (s11 * s11), None
    else:
        m11 = math.fsum(e * e * a * a for e, a in zip(res, d1))
        m22 = math.fsum(e * e * b * b for e, b in zip(res, d2))
        m12 = math.fsum(e * e * a * b for e, a, b in zip(res, d1, d2))
        v1 = k * (s22 * s22 * m11 - 2 * s22 * s12 * m12 + s12 * s12 * m22) / (det * det)
        v2 = k * (s12 * s12 * m11 - 2 * s11 * s12 * m12 + s11 * s11 * m22) / (det * det)
    for name, bv, vv in (("1", b1, v1), ("2", b2, v2)):
        if bv is not None and vv is not None and vv > 0:
            tv = bv / math.sqrt(vv)
            out["t" + name], out["p" + name] = tv, t_pvalue(tv, n - p)
    return out


def predict(m, rm, rs=None):
    """Объяснённая часть доходности: α + b1·r_рынок + b2·(r_отрасль − r_рынок); отрасли в модели нет — без неё.
    Модель — dict fit() или прочитанная из файла (строки)."""
    a, b1, b2 = _num(m.get("alpha")), _num(m.get("b1")), _num(m.get("b2"))
    if a is None or b1 is None:
        return None
    v = a + b1 * rm
    if b2 is not None:
        if rs is None:
            return None
        v += b2 * (rs - rm)
    return v


# ─────────────────────────── ряды и доходности ───────────────────────────
def _pct(p1, p0):
    return (p1 / p0 - 1.0) * 100.0


def returns(sec, mkt, sect=None, upto=None, inclusive=True, window=WINDOW):
    """Доходности на календаре рынка: последние window пар соседних торговых дней рынка до upto (inclusive — включая
    upto). sec/mkt/sect — {дата: float}. → (строки [(дата, r, rm, rs|None)] только с ценой бумаги в обе даты, сколько дат
    окна с ценой бумаги, сколько дат в окне)."""
    ds = sorted(d for d in mkt if upto is None or (d <= upto if inclusive else d < upto))
    ds = ds[-(window + 1):]
    rows = []
    for d0, d1 in zip(ds, ds[1:]):
        if d0 in sec and d1 in sec:
            rs = _pct(sect[d1], sect[d0]) if sect and d0 in sect and d1 in sect else None
            rows.append((d1, _pct(sec[d1], sec[d0]), _pct(mkt[d1], mkt[d0]), rs))
    return rows, sum(1 for d in ds if d in sec), len(ds)


def model(sec, mkt, sect=None, upto=None, inclusive=True, cls="stock"):
    """Модель бумаги по окну. → dict (float) с полями fit() + window {from, to, days}, sector_used, priced_share."""
    rows, priced, days = returns(sec, mkt, sect, upto, inclusive)
    share = priced / days if days else 0.0
    base = {"window": {"from": rows[0][0] if rows else None, "to": rows[-1][0] if rows else None, "days": days},
            "priced_share": share, "sector_used": False}
    if cls == "bond" and days >= MIN_POINTS and share < RARE_SHARE:
        return dict(fit([], []), status="rare", n=len(rows), **base)
    with_s = [r for r in rows if r[3] is not None]
    dropped = None
    if sect and len(with_s) >= MIN_POINTS and len(with_s) >= 0.9 * len(rows):
        m = fit([r[1] for r in with_s], [r[2] for r in with_s], [r[3] - r[2] for r in with_s])
        if m["status"] != "ok":
            return {**m, **base}
        if m["b2"] is not None:
            base["window"]["from"], base["window"]["to"] = with_s[0][0], with_s[-1][0]
            return {**m, **base, "sector_used": True}
        dropped = m["dropped"]
    m = fit([r[1] for r in rows], [r[2] for r in rows])
    if sect and m["status"] == "ok":
        m["dropped"] = dropped or "no_history"
    return {**m, **base}


def day_move(sec, mkt, sect, day):
    """Доходности дня day к предыдущей торговой дате рынка: (r, rm, rs|None) или None (нет цены бумаги в одну из дат)."""
    ds = sorted(d for d in mkt if d <= day)
    if len(ds) < 2 or ds[-1] != day:
        return None
    d0 = ds[-2]
    if d0 not in sec or day not in sec:
        return None
    rs = _pct(sect[day], sect[d0]) if sect and d0 in sect and day in sect else None
    return _pct(sec[day], sec[d0]), _pct(mkt[day], mkt[d0]), rs


def decompose(m, r, rm, rs=None):
    """Разложение одной доходности по модели → dict строк {r, market, sector, fit, own, z} или None (модель не годна).
    market / sector — движение индексов за день (как в тексте), fit — объяснённая моделью часть, own = r − fit."""
    if not m or m.get("status") != "ok":
        return None
    use_s = _num(m.get("b2")) is not None
    fv = predict(m, rm, rs if use_s else None)
    if fv is None:
        return None
    own = r - fv
    sg = _num(m.get("sigma"))
    z = own / sg if sg and sg > 0 else None
    return {"r": _s(r, "pct"), "market": _s(rm, "pct"), "sector": _s(rs, "pct") if use_s and rs is not None else None,
            "fit": _s(fv, "pct"), "own": _s(own, "pct"), "z": _s(z, "z")}


def model_out(m, spec, today_iso):
    """Модель для файла: строки с фиксированным числом знаков."""
    return {"status": m["status"], "n": m["n"], "alpha": _s(m.get("alpha"), "alpha"), "b1": _s(m.get("b1"), "beta"),
            "b2": _s(m.get("b2"), "beta") if m.get("sector_used") else None, "sigma": _s(m.get("sigma"), "sigma"), "sigma_kind": m.get("sigma_kind"),
            "sigma_ols": _s(m.get("sigma_ols"), "sigma"),
            "r2": _s(m.get("r2"), "r2"), "t1": _s(m.get("t1"), "t"), "p1": _s(m.get("p1"), "p"),
            "t2": _s(m.get("t2"), "t") if m.get("sector_used") else None,
            "p2": _s(m.get("p2"), "p") if m.get("sector_used") else None,
            "window": m.get("window"), "dropped": m.get("dropped"),
            "market": spec["market"], "sector": spec["sector"] if m.get("sector_used") else None,
            "sector_wanted": spec["sector"], "how": spec["how"], "computed": today_iso}


# ─────────────────────────── ISS ───────────────────────────
def _block(text, name):
    doc = json.loads(text)
    b = doc.get(name) if isinstance(doc, dict) else None
    if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
        raise ValueError(f"ответ ISS без блока {name} (columns/data)")
    return [dict(zip(b["columns"], r)) for r in b["data"] if isinstance(r, list)]


def parse_history(text):
    """ISS history → ([(дата, строка закрытия)], строк в ответе). Закрытие — LEGALCLOSEPRICE (официальное основной
    сессии), нет — CLOSE; нули и пустые — мимо. ValueError — не та форма ответа."""
    rows = _block(text, "history")
    out = []
    for r in rows:
        d = str(r.get("TRADEDATE") or "")[:10]
        v = r.get("LEGALCLOSEPRICE")
        if _f(v) is None:
            v = r.get("CLOSE")
        if MJ._day(d) and _f(v) is not None:
            out.append((d, str(v)))
    return out, len(rows)


def parse_composition(text, code):
    """ISS analytics индекса → тикеры состава (secids, иначе ticker). ValueError — не та форма или чужой индекс."""
    rows = _block(text, "analytics")
    out = []
    for r in rows:
        if r.get("indexid") not in (None, code):
            raise ValueError(f"в ответе состав другого индекса: {r.get('indexid')}")
        t = r.get("secids") or r.get("ticker")
        if isinstance(t, str) and t.strip():
            out.append(t.strip())
    return sorted(set(out))


def blank_store():
    return {"schema": SCHEMA, "secs": {}, "idx": {}, "comp": {}}


def load_store(data_dir):
    st = _read_json(Path(data_dir) / STORE, None)
    if not isinstance(st, dict) or st.get("schema") != SCHEMA:
        return blank_store()
    for k in ("secs", "idx", "comp"):
        if not isinstance(st.get(k), dict):
            st[k] = {}
    return st


def save_store(data_dir, st):
    MJ._write_json(Path(data_dir) / STORE, st)


class Budget:
    """Счётчик запросов к ISS за проход: предел, пауза между запросами, бюджет времени."""

    def __init__(self, fetch, max_req=MAX_REQ, pause=PAUSE_SEC, sleep=time.sleep, clock=time.monotonic,
                 budget_sec=BUDGET_SEC):
        self.fetch, self.max_req, self.pause, self.sleep, self.clock = fetch, max_req, pause, sleep, clock
        self.end = clock() + budget_sec
        self.n = 0

    def left(self):
        return self.n < self.max_req and self.clock() <= self.end

    def get(self, url):
        if not self.left():
            raise LimitReached()
        if self.n:
            self.sleep(self.pause)
        self.n += 1
        return self.fetch(url)


class LimitReached(Exception):
    pass


def _load_pts(ent, url_for, today, b):
    """Дозагрузка ряда с последней даты (или HISTORY_DAYS назад), постранично. → True, если догружено до конца."""
    pts = ent.setdefault("pts", {})
    last = max(pts) if pts else None
    frm = (date.fromisoformat(last) + timedelta(days=1)).isoformat() if last else \
        (today - timedelta(days=HISTORY_DAYS)).isoformat()
    if frm > today.isoformat():
        return True
    start = 0
    while True:
        got, raw_n = parse_history(b.get(url_for(frm, today.isoformat(), start)))
        for d, v in got:
            pts[d] = v
        if raw_n < PAGE:
            return True
        start += PAGE


def refresh(st, specs, today, b, map_manual=None, respec=None):
    """Освежить ряды: IMOEX/RGBI, состав отраслевых индексов (раз в COMP_TTL_DAYS дней), нужные индексы (раз в сутки),
    история бумаг (один раз на бумагу). specs — {ключ: {class, secid, board, market, sector}}; respec() — те же specs
    заново (после загрузки состава отрасль акции может появиться). → список ошибок «что: почему»."""
    t_iso, errs = today.isoformat(), []

    def index(code):
        ent = st["idx"].setdefault(code, {"pts": {}})
        if ent.get("checked") == t_iso:
            return
        board = INDEXES.get(code, ("SNDX", code))[0]
        try:
            if _load_pts(ent, lambda f, t, s: HIST_URL.format(market="index", board=board, secid=code, frm=f, till=t,
                                                              start=s), today, b):
                ent["checked"] = t_iso
                ent.pop("error", None)
        except LimitReached:
            raise
        except Exception as e:  # noqa: BLE001 — сеть, HTTP, разбор: повтор следующим проходом
            ent["error"] = f"{type(e).__name__}: {e}"[:200]
            errs.append(f"{code}: {ent['error']}")

    classes = {s["class"] for s in specs.values()}
    try:
        if classes & {"stock", "fund"}:
            index(MARKET)
        if "bond" in classes:
            index(GOV)
        if "stock" in classes and any(k not in (map_manual or {}) for k, s in specs.items() if s["class"] == "stock"):
            for code in SECTORS:
                ent = st["comp"].get(code) or {}
                d = MJ._day(ent.get("day"))
                ttl = RETRY_DAYS if ent.get("error") else COMP_TTL_DAYS
                if d is not None and (today - d).days < ttl:
                    continue
                try:
                    st["comp"][code] = {"day": t_iso, "members": parse_composition(b.get(COMP_URL.format(code=code)), code)}
                except LimitReached:
                    raise
                except Exception as e:  # noqa: BLE001
                    st["comp"][code] = {"day": t_iso, "members": ent.get("members") or [],
                                        "error": f"{type(e).__name__}: {e}"[:200]}
                    errs.append(f"состав {code}: {st['comp'][code]['error']}")
            if respec is not None:
                specs = respec()
        need = []
        for k, s in specs.items():
            for code in (s.get("market"), s.get("sector")):
                if code and code not in need and code not in (MARKET, GOV):
                    need.append(code)
        for code in need:
            index(code)
        order = sorted(specs, key=lambda k: ({"stock": 0, "bond": 1}.get(specs[k]["class"], 2), k))
        for k in order:
            s = specs[k]
            ent = st["secs"].setdefault(k, {"pts": {}})
            if not s.get("secid") or not s.get("board"):
                continue
            if ent.get("secid") != s["secid"] or ent.get("board") != s["board"]:
                ent.clear()
                ent.update(secid=s["secid"], board=s["board"], pts={})
            if ent.get("loaded"):
                continue
            market = BOARD_MARKET.get(s["board"], "bonds" if s["class"] == "bond" else "shares")
            try:
                if _load_pts(ent, lambda f, t, p: HIST_URL.format(market=market, board=s["board"], secid=s["secid"],
                                                                  frm=f, till=t, start=p), today, b):
                    ent["loaded"] = t_iso
                    ent.pop("error", None)
            except LimitReached:
                raise
            except Exception as e:  # noqa: BLE001
                ent["error"] = f"{type(e).__name__}: {e}"[:200]
                errs.append(f"{k}: {ent['error']}")
    except LimitReached:
        errs.append("предел запросов или времени прохода — остальное следующим проходом")
    return errs


# ─────────────────────────── факторы бумаги ───────────────────────────
STOCK_FUND_CLASS = "Акция"       # класс фонда в плане сайта (plan.json funds[T].class), для которого модель против IMOEX имеет смысл


def fund_skip_reason(fund_class):
    """Класс фонда в плане → текст «не применяется…» или None (класс — акции: модель строится)."""
    if fund_class == STOCK_FUND_CLASS:
        return None
    what = f"фонд класса «{fund_class}»" if fund_class else "класс фонда в плане не задан"
    return f"не применяется: {what} — сравнение с индексом акций не имеет смысла"


def mark_funds(hs, read):
    """Фонды держимых → h["fund_class"] и h["fund_skip"] (текст причины) по plan.json funds[T].class; plan.json читается один
    раз за проход. Нет плана, записи или класса — fund_skip «класс не задан». Меняет hs на месте."""
    funds = None
    if any(h["class"] == "fund" for h in hs):
        try:
            plan = json.loads(read(MJ.PLAN) or "{}")
        except (ValueError, TypeError):
            plan = {}
        funds = plan.get("funds") if isinstance(plan, dict) and isinstance(plan.get("funds"), dict) else {}
    for h in hs:
        if h["class"] != "fund":
            continue
        rec = funds.get(h["key"])
        c = rec.get("class") if isinstance(rec, dict) else None
        c = c.strip() if isinstance(c, str) and c.strip() else None
        h["fund_class"] = c
        reason = fund_skip_reason(c)
        if reason:
            h["fund_skip"] = reason
        else:
            h.pop("fund_skip", None)
    return hs


VALUATION = "Portfolio/monitor/valuation.json"
OFZ_WHAT = {"floater": "ОФЗ с плавающим купоном", "linker": "ОФЗ с индексируемым номиналом"}
# ⚠ SYNC: начала причин valuation_bonds.WHY["floater"] / ["linker"] — старые срезы без issue_kind (тест-контракт)
OFZ_WHY_PREFIX = {"floater": "плавающий купон", "linker": "линкер"}
# Запасной путь — номер серии, не данные о купоне: SECID SU29xxxRMFS / SU24xxxRMFS — ОФЗ-ПК, SU52xxxRMFS — ОФЗ-ИН (то же
# правило внутри valuation_bonds.kind_of); название «ОФЗ-ПК», «ОФЗ-ИН», «ОФЗ 29xxx» — последним.
OFZ_SERIES = ((re.compile(r"^SU52\d{3}RMFS"), "linker"), (re.compile(r"^SU(?:29|24)\d{3}RMFS"), "floater"))
OFZ_NAME = ((re.compile(r"ОФЗ[\s-]*(?:ИН|52\d{3})(?!\w)", re.I), "linker"),
            (re.compile(r"ОФЗ[\s-]*(?:ПК|29\d{3}|24\d{3})(?!\w)", re.I), "floater"))


def ofz_skip_reason(kind):
    return f"не применяется: {OFZ_WHAT[kind]} — сравнение с индексом RGBI не имеет смысла" if kind in OFZ_WHAT else None


def ofz_kind(h, rec, secid, gov_isins=()):
    """Вид ОФЗ для модели → (floater | linker | None, источник valuation | series | name | None). rec — запись среза оценки
    bonds.securities; вид из среза берётся только у государственной (справочник типов или kind «ofz» записи) — корпоративный
    флоатер не трогается. Запись с видом решает; без записи и вида — номер серии (только у ОФЗ по построению)."""
    if isinstance(rec, dict) and (h.get("isin") in gov_isins or rec.get("kind") == "ofz"):
        ik = rec.get("issue_kind")
        if isinstance(ik, str) and ik:
            return (ik, "valuation") if ik in OFZ_WHAT else (None, "valuation")
        why = str(rec.get("reason") or "")
        for k, p in OFZ_WHY_PREFIX.items():
            if why.startswith(p):
                return k, "valuation"
    for rx, k in OFZ_SERIES:
        if rx.match(str(secid or "")):
            return k, "series"
    for rx, k in OFZ_NAME:
        if rx.search(str(h.get("name") or "")):
            return k, "name"
    return None, None


def mark_ofz(hs, read, gov_isins, ids):
    """Облигации держимых → h["ofz_kind"], h["ofz_kind_src"] и h["ofz_skip"] (текст причины) у ОФЗ-ПК и ОФЗ-ИН. Срез оценки
    читается один раз за проход и только при облигациях в портфеле. Меняет hs на месте."""
    bonds = [h for h in hs if h["class"] == "bond"]
    if not bonds:
        return hs
    try:
        val = json.loads(read(VALUATION) or "{}")
    except (ValueError, TypeError):
        val = {}
    vb = val.get("bonds") if isinstance(val, dict) else None
    secs = vb.get("securities") if isinstance(vb, dict) and isinstance(vb.get("securities"), dict) else {}
    for h in bonds:
        sid = (ids.get(h["key"]) or (None, None))[0]
        rec = secs.get(h.get("isin") or "") or secs.get(h["key"]) or (secs.get(sid) if sid else None)
        k, src = ofz_kind(h, rec, sid, gov_isins)
        for f in ("ofz_kind", "ofz_kind_src", "ofz_skip"):
            h.pop(f, None)
        if k in OFZ_WHAT:
            h.update(ofz_kind=k, ofz_kind_src=src, ofz_skip=ofz_skip_reason(k))
    return hs


def load_map(data_dir):
    """Ручная поправка «бумага → индекс»: {ключ: "КОД"} (отрасль) или {ключ: {"market": КОД, "sector": КОД|null}}."""
    raw = _read_json(Path(data_dir) / MAP, {})
    out = {}
    for k, v in (raw if isinstance(raw, dict) else {}).items():
        if isinstance(v, str) and v in INDEXES:
            out[k] = {"sector": v}
        elif isinstance(v, dict):
            e = {}
            if v.get("market") in INDEXES:
                e["market"] = v["market"]
            if "sector" in v and (v["sector"] is None or v["sector"] in INDEXES):
                e["sector"] = v["sector"]
            if e:
                out[k] = e
    return out


def bond_sector(face_unit, gov):
    fu = str(face_unit or "").upper()
    if fu in ("USD", "EUR"):
        return "RURPLGBCP" if gov else "RURPLCP"
    if fu == "CNY":
        return "RUCNYCP"
    return None if gov else CORP


def factor_spec(h, comp, manual, gov_isins=(), face_unit=None):
    """Факторы бумаги → {market, sector, how}: manual — ручная поправка, composition — состав отраслевого индекса,
    bond — правило облигаций, market — только рынок."""
    cls = h["class"]
    if cls == "bond":
        spec = {"market": GOV, "sector": bond_sector(face_unit, h.get("isin") in gov_isins), "how": "bond"}
    else:
        spec = {"market": MARKET, "sector": None, "how": "market"}
        if cls == "stock":
            for code in SECTORS:
                if h["key"] in ((comp.get(code) or {}).get("members") or []):
                    spec.update(sector=code, how="composition")
                    break
    m = manual.get(h["key"])
    if m:
        spec.update({k: v for k, v in m.items()}, how="manual")
    return spec


def secids(hs, quotes):
    """Держимые → {ключ: (SECID, доска)} по котировкам hub-api (облигация — по ISIN: у ОФЗ SECID не равен ISIN)."""
    items = (quotes or {}).get("items") or {}
    by_isin = {}
    for sid, it in items.items():
        if isinstance(it, dict) and it.get("isin"):
            by_isin.setdefault(it["isin"], (sid, it))
    out = {}
    for h in hs:
        it = items.get(h["key"])
        if isinstance(it, dict) and not it.get("index"):
            out[h["key"]] = (h["key"], it.get("board"))
            continue
        hit = by_isin.get(h.get("isin") or h["key"])
        if hit:
            out[h["key"]] = (hit[0], hit[1].get("board"))
    return out


def series(st, key, rows=None):
    """Ряд бумаги {дата: float}: история ISS плюс даты дневного ряда сайта, которых в ISS нет (виды OK_KINDS)."""
    out = {d: v for d, v in ((d, _f(x)) for d, x in ((st["secs"].get(key) or {}).get("pts") or {}).items()) if v}
    for r in rows or []:
        d = str(r.get("date"))[:10]
        it = (r.get("items") or {}).get(key)
        if d in out or not isinstance(it, dict) or it.get("kind") not in OK_KINDS:
            continue
        v = _f(it.get("close"))
        if v:
            out[d] = v
    return out


def index_series(st, code, upto=None):
    """Ряд индекса {дата: float}; пусто, если индекса нет или он отстал от рынка больше STALE_INDEX_DAYS."""
    pts = {d: v for d, v in ((d, _f(x)) for d, x in ((st["idx"].get(code) or {}).get("pts") or {}).items()) if v}
    if not pts:
        return {}
    ref = upto or max(pts)
    if (date.fromisoformat(ref) - date.fromisoformat(max(pts))).days > STALE_INDEX_DAYS:
        return {}
    return pts


# ─────────────────────────── суточный расчёт ───────────────────────────
def _face_units(rows):
    out = {}
    for r in rows or []:
        for k, it in (r.get("items") or {}).items():
            if isinstance(it, dict) and it.get("face_unit"):
                out[k] = it["face_unit"]
    return out


def compute(st, hs, rows, comp_manual, gov_isins, today_iso):
    """Модели и разложение последнего торгового дня по всем держимым → (models {ключ: модель для файла}, day {ключ:
    разложение строками}, as_of {код рынка: дата})."""
    fu = _face_units(rows)
    models, day, as_of = {}, {}, {}
    for h in hs:
        if h["class"] not in ("stock", "bond", "fund"):
            continue
        if h.get("fund_skip"):      # фонд не-акций: остаток против индекса акций бессмыслен (порог дневного движения остаётся)
            models[h["key"]] = {"status": "not_applicable", "fund_class": h.get("fund_class"), "reason": h["fund_skip"],
                                "computed": today_iso}
            continue
        if h.get("ofz_skip"):       # ОФЗ-ПК / ОФЗ-ИН: RGBI для них не фактор (порог дневного движения остаётся)
            models[h["key"]] = {"status": "not_applicable", "ofz_kind": h["ofz_kind"], "kind_src": h.get("ofz_kind_src"),
                                "reason": h["ofz_skip"], "computed": today_iso}
            continue
        spec = factor_spec(h, st["comp"], comp_manual, gov_isins, fu.get(h["key"]))
        mkt = index_series(st, spec["market"])
        if not mkt:
            models[h["key"]] = {"status": "no_market", "market": spec["market"], "sector": None,
                                "sector_wanted": spec["sector"], "how": spec["how"], "computed": today_iso}
            continue
        d = max(mkt)
        as_of[spec["market"]] = d
        sect = index_series(st, spec["sector"], d) if spec["sector"] else None
        sec = series(st, h["key"], rows)
        m_now = model(sec, mkt, sect, d, True, h["class"])
        models[h["key"]] = model_out(m_now, spec, today_iso)
        mv = day_move(sec, mkt, sect, d)
        if mv is None:
            continue
        m_prev = model(sec, mkt, sect, d, False, h["class"])
        dec = decompose(model_out(m_prev, spec, today_iso), *mv)
        entry = {"date": d, "status": m_prev["status"], "r": _s(mv[0], "pct"), "market_index": spec["market"],
                 "market": _s(mv[1], "pct")}
        if dec:
            mo = model_out(m_prev, spec, today_iso)
            entry.update(dec, sector_index=mo["sector"], r2=mo["r2"], n=mo["n"], sigma=mo["sigma"], sigma_kind=mo["sigma_kind"])
        day[h["key"]] = entry
    return models, day, as_of


def load_models(data_dir):
    d = _read_json(Path(data_dir) / MODELS, None)
    return d if isinstance(d, dict) and d.get("schema") == MODELS_SCHEMA else None


def turnover_secs(data_dir):
    """Кэш оборота ликвидности (DATA/liquidity.json, пишет liquidity.step одним суточным запросом ISS history на бумагу) →
    {SECID: {pts {дата: [оборот ₽, закрытие(, сделок)]}}}; нет файла — пусто. Новых запросов к ISS нет."""
    d = _read_json(Path(data_dir) / LQ.CACHE, {})
    secs = d.get("secs") if isinstance(d, dict) else None
    return secs if isinstance(secs, dict) else {}


def attach_turnover(day, ids, data_dir):
    """Оборот ₽ и число сделок торгового дня каждой бумаги → day[ключ]["turnover_rub"], ["trades"] (целые). Нет дня в
    кэше — полей нет (не ноль: «не знаем» не равно «торгов не было»). Меняет day на месте."""
    secs = turnover_secs(data_dir)
    for key, e in day.items():
        sid = (ids.get(key) or (key, None))[0]
        ent = secs.get(sid) if isinstance(secs.get(sid), dict) else secs.get(key)
        v, n = LQ.day_turnover((ent or {}).get("pts") if isinstance(ent, dict) else None, e.get("date"))
        if v is not None:
            e["turnover_rub"] = v
        if n is not None:
            e["trades"] = n
    return day


def line_complete(line):
    """Строка ряда остатков полная: у каждой бумаги с годной моделью (status ok) есть остаток. Поле complete строки
    главнее; у старых строк без него — по составу."""
    if not isinstance(line, dict):
        return False
    if isinstance(line.get("complete"), bool):
        return line["complete"]
    return not any(isinstance(e, dict) and "own" not in e and e.get("status") == "ok"
                   for e in (line.get("items") or {}).values())


def residual_line(day, built_at):
    """Строка ряда остатков за торговый день: дата и по бумаге {r, market, sector, own, z, r2, n, index, sigma,
    sigma_kind, turnover_rub, trades} строками/целыми. Бумаги без годной модели — только r и market (status). complete —
    у каждой бумаги с годной моделью остаток есть (нет: индекс бумаги ещё не отдал закрытие дня — строку исправит
    следующий проход, append_residuals)."""
    if not day:
        return None
    d = max(v["date"] for v in day.values())
    items = {}
    for k, v in sorted(day.items()):
        if v["date"] != d:
            continue
        e = {"r": v["r"], "market": v["market"], "market_index": v["market_index"]}
        if v.get("own") is not None:
            e.update(sector=v.get("sector"), index=v.get("sector_index"), fit=v.get("fit"), own=v["own"], z=v.get("z"),
                     r2=v.get("r2"), n=v.get("n"), sigma=v.get("sigma"), sigma_kind=v.get("sigma_kind"))
        else:
            e["status"] = v.get("status")
        for f in ("turnover_rub", "trades"):
            if v.get(f) is not None:
                e[f] = v[f]
        items[k] = e
    line = {"date": d, "built_at": built_at, "window": WINDOW, "items": items}
    line["complete"] = line_complete(line)
    return line


def residuals_rel(d):
    return f"{RESIDUALS_DIR}/{d[:4]}.jsonl"


def _lines_of(text, day, rel_key="date"):
    """Строки файла jsonl с rel_key == day (битые пропускаются)."""
    out = []
    for ln in (text or "").split("\n"):
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get(rel_key) == day:
            out.append(r)
    return out


def append_residuals(line, read, append, data_dir):
    """Дозапись строки дня в ряд остатков. Файл только дописывается, поэтому исправление — новая строка того же дня с
    fix: true; читатель берёт последнюю строку дня (rule_checks.load_series). Правило:
      нет строки дня — пишем (полную или неполную: день не пропадает);
      есть полная — не пишем;
      есть только неполная: новая полная — пишем с fix: true; новая тоже неполная — не пишем.
    Отметка DATA/monitor-factors-written.json {путь: день, complete: bool} держит правило, пока зеркало библиотеки отстаёт;
    старая отметка без complete — «строка была, полнота неизвестна» (по файлу). → 'written' | 'corrected' | 'exists' | 'none'."""
    if not line:
        return "none"
    rel = residuals_rel(line["date"])
    have = _lines_of(read(rel), line["date"])
    full = any(line_complete(r) for r in have)
    seen = bool(have)
    stp = Path(data_dir) / "monitor-factors-written.json"
    mark = _read_json(stp, {})
    if isinstance(mark, dict) and mark.get(rel) == line["date"]:
        seen = True
        full = full or mark.get("complete") is True
    new_full = line_complete(line)
    if full or (seen and not new_full):
        return "exists"
    out = dict(line, complete=new_full)
    if seen:
        out["fix"] = True
    append(rel, [json.dumps(out, ensure_ascii=False, separators=(",", ":"))])
    MJ._write_json(stp, {rel: line["date"], "complete": new_full})
    return "corrected" if seen else "written"


def run(root, data_dir, now, quotes, *, read=None, fetch=None, append=None, sleep=time.sleep, clock=time.monotonic,
        holdings_fn=None, max_req=MAX_REQ, index_quotes=None):
    """Суточный проход (после утреннего прохода монитора): ряды и индексы из ISS в пределах, модели, разложение
    последнего торгового дня, строка ряда остатков. → сводка {status, requests, models, day_date, errors…}.
    quotes — котировки hub-api (SECID и доска держимых); fetch(url) — ответ ISS (по умолчанию monitor_job.iss_get);
    append(rel, [строки]) — дозапись через hub-api (jobs.append); index_quotes — котировки досок индексов hub-api:
    вечером, пока в истории индекса нет сегодняшнего закрытия, разложение сегодняшнего дня — предварительное
    (provisional_day; в ряд остатков не пишется, утренний проход заменяет окончательным)."""
    data_dir = Path(data_dir)
    read = read or MJ.root_reader(root)
    today = now.astimezone(MJ.MSK).date()
    raw_hs = holdings_fn() if holdings_fn else MJ.prices_job.holdings(root)
    hs = mark_funds(MJ.held(raw_hs), read)
    rows, _ = MJ.price_rows(read, today.year)
    st = load_store(data_dir)
    manual = load_map(data_dir)
    ids = secids(hs, quotes)
    gov = MJ.ofz_isins(read)
    mark_ofz(hs, read, gov, ids)
    fu = _face_units(rows)

    def build_specs():
        out = {}
        for h in hs:
            if h["class"] not in ("stock", "bond", "fund") or h.get("fund_skip") or h.get("ofz_skip"):
                continue
            sp = factor_spec(h, st["comp"], manual, gov, fu.get(h["key"]))
            sid, board = ids.get(h["key"], (None, None))
            out[h["key"]] = {"class": h["class"], "secid": sid, "board": board, **sp}
        return out
    specs = build_specs()
    b = Budget(fetch or MJ.iss_get, max_req=max_req, sleep=sleep, clock=clock)
    errs = refresh(st, specs, today, b, manual, respec=build_specs)
    held_keys = set(specs)
    save_store(data_dir, st)
    models, day, as_of = compute(st, hs, rows, manual, gov, today.isoformat())
    try:
        attach_turnover(day, ids, data_dir)         # оборот и сделки дня из кэша ликвидности (новых запросов нет)
    except Exception:  # noqa: BLE001 — справка не роняет разложение
        pass
    prov = provisional_day(st, hs, rows, models, index_quotes, today.isoformat(), manual, gov)
    doc = {"schema": MODELS_SCHEMA, "built_at": jobs.now_iso(now), "as_of": as_of, "sigma_k_default": str(SIGMA_K_DEFAULT),
           "window": WINDOW, "min_points": MIN_POINTS, "models": models, "day": {**day, **prov}}
    if prov:
        doc["provisional"] = {"date": today.isoformat(), "n": len(prov), "source": "quote"}
    MJ._write_json(data_dir / MODELS, doc)
    wrote, werr = "none", None
    if append is not None:
        try:
            wrote = append_residuals(residual_line(day, jobs.now_iso(now)), read, append, data_dir)   # только окончательное
        except Exception as e:  # noqa: BLE001 — ряд остатков не роняет проход: строка допишется следующим
            werr = f"{type(e).__name__}: {e}"[:200]
    ok = sum(1 for m in models.values() if m.get("status") == "ok")
    summ = {"status": "partial" if errs or werr else "ok", "requests": b.n, "held": len(held_keys), "models_ok": ok,
            "models": len(models), "day_date": max((v["date"] for v in day.values()), default=None),
            "day_items": len(day), "residuals": wrote, "provisional": len(prov),
            "loaded": sum(1 for k in held_keys if (st["secs"].get(k) or {}).get("loaded"))}
    if errs or werr:
        summ["error"] = "; ".join((errs + ([werr] if werr else []))[:4])
    return summ


# ─────────────────────────── signals.json ───────────────────────────
def sigma_k(cfg):
    try:
        k = Decimal(str((cfg or {}).get("sigma_k", SIGMA_K_DEFAULT)))
    except InvalidOperation:
        return float(SIGMA_K_DEFAULT)
    return float(k) if Decimal("1") <= k <= Decimal("5") else float(SIGMA_K_DEFAULT)


def name_of(code):
    return INDEXES.get(code, (None, code))[1]


def fields(dec, k):
    """Разложение (строки) → поля сигнала цены: market_pct, market_index, sector_pct, sector_index, own_pct, z, r2, n,
    explained, own_move, move_pct."""
    z, own = _num(dec.get("z")), _num(dec.get("own"))
    out = {"market_pct": dec.get("market"), "market_index": dec.get("market_index"), "sector_pct": dec.get("sector"),
           "sector_index": dec.get("sector_index") if dec.get("sector") is not None else None,
           "own_pct": dec.get("own"), "z": dec.get("z"), "r2": dec.get("r2"), "n": dec.get("n")}
    if dec.get("r") is not None:            # полное движение бумаги за тот же промежуток: страница показывает «рынок и
        out["move_pct"] = dec.get("r")      # отрасль объясняют (движение − остаток)» и у сигнала own_move, где value — остаток
    if z is not None:
        out["explained"] = abs(z) < EXPLAINED_Z
        out["own_move"] = abs(z) >= k and own is not None and abs(own) >= OWN_MIN_PCT
    for f in ("turnover_rub", "trades"):             # справка к сигналу: оборот и число сделок дня (не входят в правило)
        if dec.get(f) is not None and not dec.get("provisional"):
            out[f] = dec[f]
    return out


def text(dec):
    """«рынок -3,1 %, ИТ -4,2 % · сама бумага -0,8 % (0,4σ)»."""
    parts = [f"{name_of(dec.get('market_index'))} {_ru1(_num(dec['market']))} %"]
    if dec.get("sector") is not None and dec.get("sector_index"):
        parts.append(f"{name_of(dec['sector_index'])} {_ru1(_num(dec['sector']))} %")
    s = ", ".join(parts)
    own, z = _num(dec.get("own")), _num(dec.get("z"))
    if own is not None:
        s += f" · сама бумага {_ru1(own)} %" + (f" ({_z1(z)})" if z is not None else "")
    return s


def own_text(dec):
    """«собственное движение: +2,1 %, 2,8σ при рынке -0,2 %»."""
    mi = dec.get("market_index")
    return (f"собственное движение: {_ru1(_num(dec['own']))} %, {_z1(_num(dec['z']))} при "
            f"{MARKET_DAT.get(mi, name_of(mi))} {_ru1(_num(dec['market']))} %")


REBASE_MIN_PCT = 0.05        # процент сигнала и доходность разложения расходятся на столько п.п. — остаток от процента сигнала


def rebase(dec, value):
    """Разложение, пересчитанное к проценту сигнала. Процент сигнала — по дневному ряду сайта (цена на 19:00), модель и
    разложение дня — по официальному закрытию биржи; на странице метка цены могла стоять рядом с разложением
    с другим процентом, и это сбивало. Объяснённая часть (fit) и движение индексов остаются, остаток = процент сигнала − fit, z — к той же σ.
    Нет fit или σ, либо расхождение меньше REBASE_MIN_PCT — разложение как есть."""
    v, r, fit, sg = (_num(x) for x in (value, dec.get("r"), dec.get("fit"), dec.get("sigma")))
    if None in (v, r, fit) or not sg or sg <= 0 or abs(v - r) < REBASE_MIN_PCT:
        return dec
    own = v - fit
    return dict(dec, r=_s(v, "pct"), own=_s(own, "pct"), z=_s(own / sg, "z"), basis="signal")


def enrich(sig, dec, k):
    """Дополнить сигнал цены полями разложения и хвостом текста; модель негодна — только factor_status."""
    if not dec:
        return sig
    if dec.get("own") is None:
        sig["factor_status"] = dec.get("status") or "none"
        return sig
    dec = rebase(dec, sig.get("value"))
    if dec.get("basis") == "signal":
        sig["factor_basis"] = "signal"
    else:
        sig.pop("factor_basis", None)
    if "text_base" in sig:                       # файл прежней версии: текст был с хвостом разложения — вернуть без него
        sig["text"] = sig.pop("text_base")
    for x in ("provisional", "provisional_src"):
        sig.pop(x, None)
    sig.update(fields(dec, k))                   # разложение — поля; страница собирает из них строку сама, text — процент и период
    if dec.get("provisional"):
        sig.update(provisional=True, provisional_src={"source": dec.get("source") or "quote", "at": dec.get("at")})
    return sig


def own_signal(dec, day, prev_day=None, intraday=False, at=None):
    s = {"kind": "own_move", "value": dec["own"], "date": day, "text": own_text(dec)}
    if prev_day:
        s["prev_date"] = prev_day
    if intraday:
        s["intraday"] = True
        s["at"] = at
    return s


def apply_morning(doc, mdoc, cfg, now, data_dir):
    """Утренний signals.json + разложение дня (models.json) → сигналы цены дополнены, бумаги с own_move без процентного
    сигнала получают сигнал own_move (без push). Окно новостей новых бумаг и группы эмитента пересобираются. → True,
    если документ изменился."""
    if not isinstance(doc, dict) or not isinstance(mdoc, dict):
        return False
    k = sigma_k(cfg)
    day = mdoc.get("day") or {}
    before = json.dumps(doc, sort_keys=True, ensure_ascii=False, default=str)
    recs = {r["key"]: r for r in doc.get("securities") or [] if isinstance(r, dict) and r.get("key")}
    for key, r in recs.items():
        r["signals"] = [x for x in r.get("signals") or [] if not (x.get("kind") == "own_move" and not x.get("intraday"))]
        dec = day.get(key)
        for s in r["signals"]:
            if s.get("kind") == "price_move" and not s.get("intraday") and dec and s.get("date") == dec.get("date") \
                    and (("own_pct" not in s and "factor_status" not in s)
                         or (s.get("provisional") and not dec.get("provisional"))):   # предварительное → окончательное
                enrich(s, dec, k)
    ix = doc.get("feeds") if isinstance(doc.get("feeds"), dict) else {}
    new = []
    for key, dec in day.items():
        if dec.get("own") is None or dec.get("date") != doc.get("as_of"):
            continue
        f = fields(dec, k)
        r = recs.get(key)
        if not f.get("own_move") or (r and any(x.get("kind") == "price_move" and not x.get("intraday")
                                               for x in r.get("signals") or [])):
            continue
        if r is None:
            meta = ix.get(key) or {}
            r = recs[key] = {"key": key, "name": meta.get("name") or key, "class": meta.get("class") or "other",
                             "signals": [], "news": [], "checked_at": None, "feed": meta.get("feed") or "no_id"}
            if meta.get("file"):
                r["group"] = meta["file"]
            doc.setdefault("securities", []).append(r)
        osig = dict(own_signal(dec, dec["date"]), **f)
        if dec.get("provisional"):
            osig.update(provisional=True, provisional_src={"source": dec.get("source") or "quote", "at": dec.get("at")})
        r["signals"].append(osig)
        new.append(key)
    if new:
        fds = {}
        for key in new:
            fid = recs[key].get("group")
            if fid and fid not in fds:
                fds[fid] = MJ.cached_feed(data_dir, fid)
            MJ.attach_news(recs[key], fds.get(fid) if fid else None, now)
        names = {g: b.get("name") for g, b in (doc.get("issuers") or {}).items() if isinstance(b, dict)}
        for r in doc["securities"]:
            if r.get("group") and r["group"] not in fds:
                fds[r["group"]] = MJ.cached_feed(data_dir, r["group"])
            if r.get("group"):
                names.setdefault(r["group"], (ix.get(r["group"]) or {}).get("name") or r.get("name"))
        doc["issuers"] = MJ.issuer_blocks(doc["securities"], fds, names, now)
    liq = ((doc.get("portfolio") or {}).get("liquidity") or {}).get("items") or {}
    for key, r in recs.items():                  # оборот и сделки дня в окончательных сигналах + средний дневной оборот 60 дней
        dec = day.get(key) or {}
        for sg in r.get("signals") or []:
            if sg.get("kind") not in ("price_move", "own_move") or sg.get("intraday") or sg.get("provisional") \
                    or dec.get("provisional") or sg.get("date") != dec.get("date"):
                continue
            for f in ("turnover_rub", "trades"):
                if dec.get(f) is not None:
                    sg[f] = dec[f]
            avg = _num((liq.get(key) or {}).get("avg_rub")) if isinstance(liq.get(key), dict) else None
            if avg is not None and sg.get("turnover_rub") is not None:
                sg["turnover_avg_rub"] = int(round(avg))
    doc["securities"] = [r for r in doc.get("securities") or [] if not isinstance(r, dict) or r.get("signals")]
    doc["factors"] = {"built_at": mdoc.get("built_at"), "as_of": mdoc.get("as_of"), "sigma_k": f"{k:g}",
                      "window": WINDOW, "min_points": MIN_POINTS}
    return json.dumps(doc, sort_keys=True, ensure_ascii=False, default=str) != before


# ─────────────────────────── журнал сигналов по дням ───────────────────────────
def signals_log_rel(d):
    return f"{SIGNALS_LOG_DIR}/{d[:4]}.jsonl"


def signal_log_lines(doc, mdoc, version, logged_at):
    """signals.json и разложение дня → строки журнала: по окончательному (не предварительному, не дневному) сигналу цены
    или собственного движения торгового дня as_of. Поля: дата, бумага, класс, вид, движение и остаток в %, z, σ и её вид
    (mad — устойчивая, ols — обычная), R², оборот ₽ и сделки дня, средний оборот 60 дней, признак own_move, число
    заголовков ленты в окне и состояние ленты (событий нет ≠ источника нет), версия уведомителя. Строки — строками/целыми,
    как в signals.json."""
    if not isinstance(doc, dict):
        return []
    day = (mdoc or {}).get("day") or {}
    as_of = doc.get("as_of")
    out = []
    for r in doc.get("securities") or []:
        if not isinstance(r, dict) or not r.get("key"):
            continue
        dec = day.get(r["key"]) or {}
        for sg in r.get("signals") or []:
            if not isinstance(sg, dict) or sg.get("kind") not in ("price_move", "own_move") or sg.get("intraday") \
                    or sg.get("provisional") or not as_of or sg.get("date") != as_of:
                continue
            move = sg.get("move_pct")
            if move is None and sg["kind"] == "price_move":
                move = sg.get("value")
            line = {"date": sg["date"], "key": r["key"], "class": r.get("class"), "kind": sg["kind"], "move_pct": move,
                    "own_pct": sg.get("own_pct"), "z": sg.get("z"), "sigma": dec.get("sigma"),
                    "sigma_kind": dec.get("sigma_kind"), "r2": sg.get("r2"), "n": sg.get("n"),
                    "own_move": sg.get("own_move") is True, "turnover_rub": sg.get("turnover_rub"),
                    "trades": sg.get("trades"), "turnover_avg_rub": sg.get("turnover_avg_rub"),
                    "news_n": len(r.get("news") or []), "feed": r.get("feed"), "notifier": version, "logged_at": logged_at}
            if sg["kind"] == "price_move":
                line["price_pct"] = sg.get("value")
            out.append(line)
    return out


def log_signals(doc, mdoc, read, append, data_dir, version, now):
    """Дозапись журнала сигналов Portfolio/monitor/signals-log/ГГГГ.jsonl (дозапись через hub-api): строка на (день, бумага,
    вид); повторный проход дня дубля не пишет. Исключение — строка без остатка (индекс отрасли в тот проход ещё не отдал
    закрытие), а теперь остаток есть: пишется строка с fix: true, читатель берёт последнюю строку ключа. Отметка
    DATA/monitor-signals-log-written.json держит ключи последних SIGNALS_LOG_KEEP_DAYS дней, пока зеркало отстаёт.
    → число записанных строк."""
    lines = signal_log_lines(doc, mdoc, version, jobs.now_iso(now))
    if not lines:
        return 0
    stp = Path(data_dir) / SIGNALS_LOG_MARK
    mark = _read_json(stp, {})
    mark = mark if isinstance(mark, dict) else {}
    known = {}                                   # "день|бумага|вид" → есть ли остаток у последней строки
    for k, v in mark.items():
        known[k] = bool(v)
    by_rel = {}
    for ln in lines:
        by_rel.setdefault(signals_log_rel(ln["date"]), []).append(ln)
    out = []
    for rel in by_rel:
        text = read(rel) or ""
        for ln in text.split("\n"):
            if not ln.strip():
                continue
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("date") and r.get("key"):
                k = f"{r['date']}|{r['key']}|{r.get('kind')}"
                known[k] = known.get(k, False) or r.get("own_pct") is not None
    for ln in lines:
        k = f"{ln['date']}|{ln['key']}|{ln['kind']}"
        has = ln.get("own_pct") is not None
        if k in known and (known[k] or not has):
            continue
        if k in known:
            ln["fix"] = True
        known[k] = has
        out.append(ln)
    if not out:
        return 0
    by_new = {}
    for ln in out:
        by_new.setdefault(signals_log_rel(ln["date"]), []).append(json.dumps(ln, ensure_ascii=False, separators=(",", ":")))
    for rel, ls in by_new.items():
        append(rel, ls)
    keep = (date.fromisoformat(max(ln["date"] for ln in lines)) - timedelta(days=SIGNALS_LOG_KEEP_DAYS)).isoformat()
    MJ._write_json(stp, {k: v for k, v in known.items() if k.split("|")[0] >= keep})
    return len(out)


# ─────────────────────────── factors.json: разложение последнего дня для карточки бумаги ───────────────────────────
FACTORS_OUT = "Portfolio/monitor/factors.json"
FACTORS_SCHEMA = "monitor-factors@1"
FACTORS_COPY = "monitor-factors-out.json"        # DATA: что записано в библиотеку в прошлый раз (пишем только при изменении)


def factors_doc(mdoc):
    """DATA/monitor-factors-models.json → документ для страницы (monitor-factors@1): у каждой бумаги с моделью — разложение
    последнего торгового дня и модель простыми числами (строки). Бумаги без годной модели — model.status (few, rare, flat,
    flat_market, no_market, not_applicable — фонд не-акций, ОФЗ-ПК / ОФЗ-ИН: с reason, у фонда fund_class, у ОФЗ ofz_kind) без
    разложения. Только последний день: файл остаётся малым. None — моделей нет."""
    if not isinstance(mdoc, dict) or not isinstance(mdoc.get("models"), dict):
        return None
    day = mdoc.get("day") if isinstance(mdoc.get("day"), dict) else {}
    last = max((v.get("date") for v in day.values() if isinstance(v, dict) and v.get("date")), default=None)
    by_key = {}
    for key, m in sorted(mdoc["models"].items()):
        if not isinstance(m, dict):
            continue
        model = {"status": m.get("status") or "none", "n": m.get("n"), "window": m.get("window"), "b1": m.get("b1"),
                 "b2": m.get("b2"), "r2": m.get("r2"), "p1": m.get("p1"), "p2": m.get("p2"), "sigma": m.get("sigma")}
        if model["status"] == "not_applicable":
            model["reason"] = m.get("reason")
            if m.get("ofz_kind"):
                model["ofz_kind"] = m["ofz_kind"]
            else:
                model["fund_class"] = m.get("fund_class")
        rec = {"model": model}
        d = day.get(key)
        if isinstance(d, dict) and d.get("date") == last and d.get("own") is not None and model["status"] == "ok":
            mi, si = d.get("market_index"), d.get("sector_index") if d.get("sector") is not None else None
            rec.update(day=d["date"], r=d.get("r"), market=d.get("market"), market_index=mi, market_name=name_of(mi),
                       sector=d.get("sector") if si else None, sector_index=si, sector_name=name_of(si) if si else None,
                       own=d.get("own"), z=d.get("z"), provisional=True if d.get("provisional") else None)
            if rec["provisional"] is None:
                del rec["provisional"]
        by_key[key] = rec
    return {"schema": FACTORS_SCHEMA, "generated_at": mdoc.get("built_at"), "as_of": mdoc.get("as_of"), "day": last,
            "window": WINDOW, "by_key": by_key}


def write_factors(data_dir, mdoc, save):
    """factors.json в библиотеку тем же путём, что signals.json (save — jobs.save: base_hash, при 409 повтор), только при
    изменении против прошлой записи (рабочая копия в DATA). → True, если записан."""
    doc = factors_doc(mdoc)
    if not doc:
        return False
    body = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    cp = Path(data_dir) / FACTORS_COPY
    try:
        if cp.read_text(encoding="utf-8") == body:
            return False
    except OSError:
        pass
    save(FACTORS_OUT, body)
    cp.write_text(body, encoding="utf-8")
    return True


# ─────────────────────────── дневная проверка цен ───────────────────────────
def _quote_value(index_quotes, code, today_iso):
    it = ((index_quotes or {}).get("items") or {}).get(code)
    if not isinstance(it, dict) or str(it.get("ts") or "")[:10] != today_iso:
        return None
    return it.get("price")


def index_move(st, index_quotes, code, today_iso):
    """Движение индекса сегодня к последнему закрытию ряда (до сегодня) → Decimal % или None (нет значения или ряда)."""
    v = _quote_value(index_quotes, code, today_iso)
    pts = (st["idx"].get(code) or {}).get("pts") or {}
    prev = [d for d in pts if d < today_iso]
    if v is None or not prev:
        return None
    try:
        cur, base = Decimal(str(v)), Decimal(str(pts[max(prev)]))
    except InvalidOperation:
        return None
    if not cur.is_finite() or cur <= 0 or base <= 0:
        return None
    return (cur / base - 1) * 100


def intraday(mdoc, st, key, pct, index_quotes, today_iso):
    """Разложение сегодняшнего движения бумаги (pct — Decimal % к прошлому закрытию) по модели, оценённой до последнего
    закрытия, и текущим значениям индексов. → dict строк (как decompose + date, market_index, sector_index, r2, n) или
    None."""
    m = ((mdoc or {}).get("models") or {}).get(key)
    if not m or m.get("status") != "ok":
        return None
    rm = index_move(st, index_quotes, m["market"], today_iso)
    if rm is None:
        return None
    rs = index_move(st, index_quotes, m["sector"], today_iso) if m.get("sector") else None
    if m.get("sector") and rs is None:
        return None
    dec = decompose(m, _num(pct), _num(rm), _num(rs) if rs is not None else None)
    if not dec:
        return None
    dec.update(date=today_iso, market_index=m["market"], sector_index=m.get("sector"), r2=m.get("r2"), n=m.get("n"),
               sigma=m.get("sigma"))
    return dec


# ─────────────────────────── предварительный остаток за сегодня (вечер) ───────────────────────────
def _quote_at(index_quotes, code):
    it = ((index_quotes or {}).get("items") or {}).get(code)
    return (str(it.get("ts") or "") or None) if isinstance(it, dict) else None


def provisional_move(st, sec, mkt, market, sector, index_quotes, today_iso):
    """Сегодня в ряду бумаги цена есть, а в истории индекса сегодняшнего закрытия ещё нет (история догружается раз в
    сутки, утром) → доходности дня по текущему значению индекса из котировок hub-api против прошлого закрытия индекса из
    истории (то же правило, что index_move: у IMOEX LASTVALUE котировки включает вечернюю сессию, закрытие основной
    сессии берётся только из истории). Отраслевой индекс модели без котировки — None (как intraday).
    → {move (r, rm, rs | None), at, prev} или None (нет котировки, нет прошлой цены бумаги)."""
    if today_iso in mkt or today_iso not in sec:
        return None
    prev = [d for d in mkt if d < today_iso]
    if not prev or max(prev) not in sec:
        return None
    d0 = max(prev)
    rm = index_move(st, index_quotes, market, today_iso)
    if rm is None:
        return None
    rs = None
    if sector:
        rs = index_move(st, index_quotes, sector, today_iso)
        if rs is None:
            return None
    r = _pct(sec[today_iso], sec[d0])
    return {"move": (r, _num(str(rm)), _num(str(rs)) if rs is not None else None), "at": _quote_at(index_quotes, market),
            "prev": d0}


def provisional_day(st, hs, rows, models, index_quotes, today_iso, comp_manual=None, gov_isins=()):
    """Вечером (цена бумаги за сегодня в дневном ряду есть, закрытия индекса за сегодня в истории нет) — разложение
    сегодняшнего движения по модели окна до последнего закрытия и текущим значениям индексов (котировки hub-api) →
    {ключ: запись как у compute().day + provisional: true, source: quote, at}. В ряд остатков не пишется (только
    окончательное, утром); нет котировки индекса — {}."""
    if not index_quotes:
        return {}
    fu = _face_units(rows)
    out = {}
    for h in hs:
        if h["class"] not in ("stock", "bond", "fund"):
            continue
        m = models.get(h["key"])
        if not m or m.get("status") != "ok":
            continue
        spec = factor_spec(h, st["comp"], comp_manual, gov_isins, fu.get(h["key"]))
        mkt = index_series(st, spec["market"])
        if not mkt:
            continue
        sec = series(st, h["key"], rows)
        pv = provisional_move(st, sec, mkt, m["market"], m.get("sector"), index_quotes, today_iso)
        dec = decompose(m, *pv["move"]) if pv else None
        if not dec:
            continue
        out[h["key"]] = {"date": today_iso, "status": "ok", "market_index": m["market"], **dec,
                         "sector_index": m.get("sector"), "r2": m.get("r2"), "n": m.get("n"), "sigma": m.get("sigma"),
                         "provisional": True, "source": "quote", "at": pv["at"]}
    return out


# ─────────────────────────── событие: остаток дня и сверка гипотез ───────────────────────────
class Context:
    """Ряды и факторы для расчёта остатка любого дня (вне выборки): реакция цены к событию и сверка гипотез."""

    def __init__(self, data_dir, read=None, year=None, index_quotes=None, today=None):
        self.st = load_store(data_dir)
        self.mdoc = load_models(data_dir) or {}
        self.rows = MJ.price_rows(read, year)[0] if read and year else []
        self.iq, self.today = index_quotes, today
        self._cache = {}

    def spec(self, key):
        m = (self.mdoc.get("models") or {}).get(key)
        return m if isinstance(m, dict) and m.get("market") else None

    def own_on(self, key, day):
        """Остаток бумаги в торговый день day по модели окна до него → {own_pct, z, fit_pct} строками или None."""
        ck = (key, day)
        if ck in self._cache:
            return self._cache[ck]
        sp, out = self.spec(key), None
        if sp:
            mkt = index_series(self.st, sp["market"])
            want = sp.get("sector") or sp.get("sector_wanted")
            sect = index_series(self.st, want, day) if want else None
            sec = series(self.st, key, self.rows)
            mv = day_move(sec, mkt, sect, day) if mkt else None
            cls = "bond" if sp["market"] == GOV else "stock"
            if mv:
                m = model(sec, mkt, sect, day, False, cls)
                dec = decompose(model_out(m, {"market": sp["market"], "sector": want, "how": sp.get("how")}, day), *mv)
                if dec:
                    out = {"own_pct": dec["own"], "z": dec["z"], "fit_pct": dec["fit"]}
            elif mkt and day == self.today and day not in mkt and self.iq:
                # вечер: сегодняшнего закрытия индекса в истории ещё нет — по котировке индекса, с пометкой
                m = model(sec, mkt, sect, day, False, cls)
                mo = model_out(m, {"market": sp["market"], "sector": want, "how": sp.get("how")}, day)
                pv = provisional_move(self.st, sec, mkt, sp["market"], mo.get("sector"), self.iq, day)
                dec = decompose(mo, *pv["move"]) if pv else None
                if dec:
                    out = {"own_pct": dec["own"], "z": dec["z"], "fit_pct": dec["fit"], "provisional": True,
                           "source": "quote", "at": pv["at"]}
        self._cache[ck] = out
        return out

    def trading_days(self, key):
        sp = self.spec(key)
        return sorted(index_series(self.st, sp["market"])) if sp else []


def attach_event_own(p, keys, ctx):
    """Реакция цены к событию (dict monitor_events.event_price) → own_by_key {ключ: {own_pct, z, fit_pct} | None} в день
    реакции и у следующего дня. Меняет p на месте."""
    if not isinstance(p, dict) or not p.get("day"):
        return p
    p["own_by_key"] = {k: ctx.own_on(k, p["day"]) for k in keys}
    nx = p.get("next")
    if isinstance(nx, dict) and nx.get("day"):
        nx["own_by_key"] = {k: ctx.own_on(k, nx["day"]) for k in keys}
    return p


def _final(v):
    """Остаток посчитан окончательно (не None и не предварительный по котировке индекса)."""
    return isinstance(v, dict) and not v.get("provisional")


def own_complete(p, keys):
    """Остаток к событию посчитан окончательно у обоих дней (предварительный — пересчитывается следующим проходом)."""
    if not isinstance(p, dict) or not isinstance(p.get("own_by_key"), dict):
        return False
    nx = p.get("next")
    return (all(_final(p["own_by_key"].get(k)) for k in keys) and isinstance(nx, dict)
            and isinstance(nx.get("own_by_key"), dict) and all(_final(nx["own_by_key"].get(k)) for k in keys))


def own_after(ctx, key, start_day, ns=(5, 20)):
    """Сверка гипотез (только данные): накопленный собственный остаток бумаги за N торговых дней, начиная с торгового
    дня реакции start_day (первый торговый день ≥ start_day). → {"5": {status: ok, own_pct, days, from, to} |
    {status: pending, have}, "20": …}. Сумма дневных остатков в процентных пунктах (каждый день — вне выборки)."""
    days = [d for d in ctx.trading_days(key) if d >= start_day]
    out = {}
    for n in ns:
        got = days[:n]
        if len(got) < n:
            out[str(n)] = {"status": "pending", "have": len(got), "need": n}
            continue
        vals = [ctx.own_on(key, d) for d in got]
        if any(v is None for v in vals):
            out[str(n)] = {"status": "no_model", "have": sum(1 for v in vals if v), "need": n}
            continue
        out[str(n)] = {"status": "ok", "own_pct": _s(math.fsum(float(v["own_pct"]) for v in vals), "pct"), "days": n,
                       "from": got[0], "to": got[-1]}
    return out
