"""Оценка облигаций для подвкладки «Оценка» карточки облигации — раздел `bonds` файла Portfolio/monitor/valuation.json
(схема valuation-view@1, раздел необязательный; решение владельца «облигации — отдельным шагом после акций»; конструкция —
`docs/api-migration/valuation-model-research.md` §3.6). Считается в шаге вида оценки (valuation_view.build) из архива «на дату»
(valuation_archive: bond_day, bond_ref, zcyc_day). Модели нет — работает в обоих режимах сайта. Только stdlib.

Мера — G-спред к кривой бескупонной доходности ОФЗ (КБД), б.п.:
  g = (EFFECTIVEYIELD − КБД(дюрация)) × 100.
EFFECTIVEYIELD и DURATION — у биржи к той дате, которую она сама выбрала (YIELDDATETYPE: MATDATE — к погашению, OFFER — к
оферте, если оферта ближе). КБД — точки zcyc_day ТОГО ЖЕ дня (линейная интерполяция по сроку в годах; за крайними точками —
крайняя точка и пометка). День расчёта — последний день, на который в архиве есть и срез облигаций, и кривая (кривая
снимается архивом за прошедшие дни, поэтому расчёт обычно на вчерашний срез). G-спред биржи (GSPREADBP) — только сверка:
расхождение больше ISS_TOL_BP — пометка.

Группа сравнения — «класс рейтинга × корзина дюрации»: класс тем же правилом, что лимиты эмитента (monitor_limits.rating_class:
AAA, AA, A, BBB и ниже), корзины до 1 года, 1–3, 3–5, больше 5 лет. Рейтинг — по старшинству: ручная поправка «Эмитент для
лимитов» (Portfolio/monitor/issuer-map.json, рейтинг эмитента) → действующий рейтинг выпуска по проверке сайта
(Portfolio/monitor/ratings.json, основной источник; у нескольких агентств — худший) → рейтинг выпуска по плану
(Portfolio/plan.json bonds.<ISIN>.rating) → действующий рейтинг эмитента по проверке сайта → рейтинг из архива оценки
(archive_ratings: таблицы bond_rating_checks / bond_ratings, страницы выпусков биржи по всему рынку — задача bond_ratings,
valuation_ratings.py, до 300 страниц в сутки; рейтинг выпуска, нет его — эмитента; отозванные не учитываются; у
нескольких агентств — худший). Файлы сайта есть только у держимых бумаг, архив даёт рейтинги соседей; набор наполняется
постепенно. Рейтинг эмитента вместо рейтинга выпуска — пометка. Рейтинга нет — «рейтинга в архиве нет — сравнения нет».
ОФЗ — отдельная группа: спред показывается, сравнения с соседями нет (кривая построена по ним же).

В группу не идут (причина словами; спред у части посчитан — показывается, но не сравнивается): плавающий купон, линкер,
валютный номинал, структурная и конвертируемая, купон ≤ 0,1 % (похоже на структурную ноту), особый расчёт доходности биржей,
бессрочная (нет даты погашения) — спред не считается; будущие купоны не объявлены, дюрация меньше DUR_MIN_DAYS, медианный
оборот ниже VOL_MIN, последняя сделка старше STALE_DAYS — спред посчитан, вне группы. Амортизация номинала — не причина:
выпуск в группе наравне с обычными (корзина — по дюрации биржи, она учитывает выплаты номинала), с пометкой amort и полем
amort: true у записи и в списках соседей. Субординированность и дефолт в архиве не хранятся (NOT_STORED) — такие выпуски из
группы не исключаются.
Вид выпуска пишется в запись кодом issue_kind (коды kind_of: fixed, floater, linker, fx, struct, conv, coupon_zero,
perpetual, yield_type, amort, unknown_coupons, type_unknown); старые файлы без поля страница читает по тексту причины.

К соседям: группа ≥ GROUP_MIN выпусков — место по убыванию спреда (RANK_ORDER, 1 — самый широкий спред), медиана без самой
бумаги, перцентиль (доля соседей со спредом ниже), распределение для шкалы (min, p5, p10, медиана, p90, p95, max и значения от
большего к меньшему; band_lo–band_hi — устойчивая полоса группы для разбора облигаций bond_pack: p10 и p90 без выбросов дальше
BAND_MAD_K×MAD×1,4826 от медианы, band_n — сколько значений в полосе, band_out — отсеяно; MAD = 0 или меньше BAND_MIN_N после
отсева — обычные p10/p90; выпуск не-ОФЗ со спредом ниже SPREAD_FLOOR_BP — excluded как артефакт данных); меньше — соседи поимённо (от большего спреда к меньшему), без медианы.
Пометки: низкий оборот, оферта раньше погашения, цена старше PRICE_OLD_DAYS, рейтинг эмитента вместо выпуска, амортизация
номинала, расхождение с G-спредом биржи, дюрация за точками кривой. Слов «дёшево/дорого/выгодно» нет — только числа с
основанием и датой. Числа — строки Decimal.

В файл (prune) идут держимые облигации полной записью и их соседи краткой (brief): участники групп держимых и названные
поимённо; группы без держимых не пишутся — размер ограничен группами держимых, а не числом выпусков с рейтингом.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import valuation_archive as VA

GROUP_MIN = 5
RANK_ORDER = "desc"                       # место в группе: 1 — самый широкий спред (решение владельца)
DUR_MIN_DAYS = 90                         # меньше квартала — спред шумит от дней до погашения, точка кривой 0,25 года
VOL_MIN = Decimal(500_000)                # медианный оборот за день, ₽: ниже — в группу не идёт
VOL_LOW = Decimal(3_000_000)              # ниже — пометка «низкий оборот»
VOL_DAYS = 20                             # оборот — медиана по стольким последним дням архива
STALE_DAYS = 7                            # последняя сделка старше (≈ 5 торговых дней) — в группу не идёт (§3.6)
PRICE_OLD_DAYS = 3                        # старше — пометка «цена старше 3 дней»
ISS_TOL_BP = Decimal(30)                  # свой G-спред и спред биржи расходятся больше — пометка
COUPON_STRUCT = Decimal("0.1")            # купон ≤ 0,1 % — похоже на структурную ноту
SCALE_P = (Decimal("0.05"), Decimal("0.95"))
BAND_P = (Decimal("0.10"), Decimal("0.90"))  # полоса группы для разбора облигаций (решение владельца): p10 и p90
BAND_MAD_K = Decimal(3)                   # выброс: дальше стольких масштабированных MAD от медианы группы (решение владельца)
BAND_MAD_SCALE = Decimal("1.4826")        # MAD × 1,4826 ≈ σ при нормальном распределении
BAND_MIN_N = 5                            # после отсева меньше значений — полоса по всем (обычные p10/p90)
SPREAD_FLOOR_BP = Decimal(-300)           # корпоративный спред ниже — артефакт данных, в группу не идёт (28.11.2026)
BUCKETS = (("lt1", "до 1 года", Decimal(1)), ("1_3", "1–3 года", Decimal(3)), ("3_5", "3–5 лет", Decimal(5)),
           ("gt5", "больше 5 лет", None))
CLASS_RU = {"AAA": "AAA", "AA": "AA", "A": "A", "low": "BBB и ниже"}
OFZ_GROUP = "ОФЗ"
NOT_STORED = ("субординированность", "дефолт")
RATINGS = "Portfolio/monitor/ratings.json"
ISSUER_MAP = "Portfolio/monitor/issuer-map.json"
PLAN = "Portfolio/plan.json"
Q1 = Decimal("0.1")
Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")
# ⚠ SYNC: monitor_ratings.SCALE и monitor_ratings.scale (сравнимая шкала; модуль рейтингов тянет сеть монитора, здесь —
# только чтение готовых ступеней; равенство держит тест)
SCALE = ("AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-", "B+", "B", "B-",
         "CCC+", "CCC", "CCC-", "CC", "C", "RD", "SD", "D")
RANK = {s: i for i, s in enumerate(SCALE)}
_CYR = str.maketrans("АВСЕНКМОРТХ", "ABCEHKMOPTX")

T_FIXED = "Облигация с фиксированным (известным) купоном"
T_UNKNOWN = "Облигация с фиксированным (неизвестным) купоном"
T_AMORT = "Амортизируемая облигация"
T_FLOAT = "Облигация с плавающим купоном"
T_STRUCT = "Структурная облигация"
T_FX = "Валютная облигация"
T_CONV = "Конвертируемая облигация"

WHY = {
    "floater": "плавающий купон — спред к кривой не считается",
    "linker": "линкер (номинал или купон привязан к инфляции) — спред к номинальной кривой не считается",
    "fx": "валютный номинал — спред к рублёвой кривой не считается",
    "struct": "структурная облигация — доход зависит от базового актива, спред не считается",
    "conv": "конвертируемая облигация — спред не считается",
    "coupon_zero": "купон не больше 0,1 % — похоже на структурную ноту, спред не считается",
    "yield_type": "биржа считает доходность особым способом ({t}) — спред к кривой не считается",
    "perpetual": "нет даты погашения (бессрочная) — спред не считается",
    "no_yield": "у биржи нет доходности или дюрации на день цен",
    "type_unknown": "тип выпуска «{t}» — спред не сравнивается",
    "unknown_coupons": "будущие купоны не объявлены — доходность условная, в группу не идёт",
    "short": "дюрация меньше 3 месяцев — спред шумит от дней до погашения, в группу не идёт",
    "illiquid": "оборот ниже порога: медиана {v} ₽ в день за {n} дн. архива — в группу не идёт",
    "stale": "последняя сделка {d} — старше {k} дней, цена устарела, в группу не идёт",
    "spread_floor": "доходность ниже кривой ОФЗ больше чем на {v} б.п. — похоже на ошибку данных или нестандартный купон",
    "no_rating": "рейтинга в архиве нет — сравнения нет",
    "ofz": "ОФЗ — кривая построена по ним же, сравнения с соседями нет",
}
# амортизация номинала — не причина исключения, а пометка: выпуск в группе наравне с обычными (решение владельца);
# дюрация биржи учитывает выплаты номинала частями, поэтому корзина — по дюрации, а не по сроку до погашения
AMORT_FLAG = "амортизация номинала: номинал гасится частями, дюрация короче срока до погашения"


# ─────────────────────────── мелочи ───────────────────────────
def _d(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        x = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return x if x.is_finite() else None


def _s(x, q=Q4):
    return None if x is None else str(x.quantize(q))


def _dm(iso):
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}" if iso and len(iso) >= 10 else None


def _ru(x, q=None):
    """Decimal → «0,25» / «20» для текста пометок."""
    t = format(x.quantize(q) if q else x.normalize(), "f")
    return t.replace(".", ",")


def _ru_int(x):
    return f"{int(x):,}".replace(",", " ")


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _quantile(xs, p):
    n = len(xs)
    if not n:
        return None
    pos = (n - 1) * p
    lo = int(pos)
    hi = min(lo + 1, n - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _band(xs):
    """Устойчивая полоса группы: p10 и p90 по значениям без выбросов (дальше BAND_MAD_K × MAD×1,4826 от медианы).
    MAD = 0 или после отсева меньше BAND_MIN_N значений — обычные p10/p90 по всем. → (lo, hi, n в полосе, отсеяно)."""
    med = _median(xs)
    mad = _median([abs(x - med) for x in xs]) * BAND_MAD_SCALE
    kept = [x for x in xs if abs(x - med) <= BAND_MAD_K * mad] if mad > 0 else xs
    if len(kept) < BAND_MIN_N:
        kept = xs
    return _quantile(kept, BAND_P[0]), _quantile(kept, BAND_P[1]), len(kept), len(xs) - len(kept)


def _dist(vals):
    xs = sorted(vals)
    lo, hi, bn, bo = _band(xs)
    return {"band_lo": _s(lo, Q1), "band_hi": _s(hi, Q1), "band_n": bn, "band_out": bo,
            **{"n": len(xs), "min": _s(xs[0], Q1), "p5": _s(_quantile(xs, SCALE_P[0]), Q1),
            "p10": _s(_quantile(xs, BAND_P[0]), Q1), "median": _s(_median(xs), Q1),
            "p90": _s(_quantile(xs, BAND_P[1]), Q1), "p95": _s(_quantile(xs, SCALE_P[1]), Q1), "max": _s(xs[-1], Q1)}}


def scale(raw):
    """Рейтинг как написан → ступень сравнимой шкалы (ruA+ → A+, AA-(RU) → AA-) или None. ⚠ SYNC: monitor_ratings.scale."""
    if not isinstance(raw, str):
        return None
    s = re.sub(r"\s+", "", raw)
    s = re.sub(r"(?i)(\(ru\)|\.ru|\|ru\||\(rus\))$", "", s)
    s = re.sub(r"^(?:ru|RU)(?=[A-DRSa-dАВСаbвс])", "", s)
    s = s.upper().translate(_CYR)
    return s if s in RANK else None


def rating_class(sc):
    """Ступень → класс группы: AAA | AA | A | low (BBB+ и ниже). ⚠ SYNC: monitor_limits.rating_class (без «нет рейтинга»)."""
    if sc == "AAA":
        return "AAA"
    if sc in ("AA+", "AA", "AA-"):
        return "AA"
    if sc in ("A+", "A", "A-"):
        return "A"
    return "low" if sc in RANK else None


def bucket_of(years):
    for code, name, top in BUCKETS:
        if top is None or years < top:
            return code, name
    return BUCKETS[-1][0], BUCKETS[-1][1]


def curve_at(points, years):
    """points [(срок, ставка %)] по возрастанию → (ставка %, вне точек: bool). Линейная интерполяция; за краями — крайняя."""
    if not points:
        return None, False
    if years <= points[0][0]:
        return points[0][1], years < points[0][0]
    if years >= points[-1][0]:
        return points[-1][1], years > points[-1][0]
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        if t0 <= years <= t1:
            return v0 + (v1 - v0) * (years - t0) / (t1 - t0), False
    return points[-1][1], True


# ─────────────────────────── входы ───────────────────────────
def _read_json(root, rel):
    if root is None:
        return None
    try:
        return json.loads((Path(root) / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _worst(cands):
    cands = [c for c in cands if c and c[0] in RANK]
    return max(cands, key=lambda c: RANK[c[0]]) if cands else None


def archive_ratings(con):
    """Рейтинги выпусков рынка из архива (таблицы bond_rating_checks / bond_ratings, задача bond_ratings) → {ISIN: {scale,
    level, by: 'archive', text}}: строки последней удачной проверки, отозванные не учитываются; действующий рейтинг выпуска
    (у нескольких агентств — худший), нет его — действующий рейтинг эмитента. Нет таблиц (база старой схемы) — пусто."""
    if con is None:
        return {}
    try:
        rows = con.execute("SELECT r.isin, r.level, r.agency, r.rating, r.scale, r.date, c.ok_at FROM bond_ratings r "
                           "JOIN bond_rating_checks c ON c.isin = r.isin WHERE c.ok_at IS NOT NULL "
                           "AND r.last_seen_at = c.ok_at AND r.withdrawn = 0").fetchall()
    except Exception:  # noqa: BLE001 — sqlite3.OperationalError: таблиц ещё нет
        return {}
    by = {}
    for r in rows:
        sc = r["scale"] or scale(r["rating"])
        if sc in RANK:
            by.setdefault(r["isin"], {}).setdefault(r["level"], []).append((sc, dict(r)))
    out = {}
    for isin, lv in by.items():
        level = "issue" if lv.get("issue") else "issuer"
        w = _worst(lv.get(level) or [])
        if not w:
            continue
        r = w[1]
        tail = ", ".join(x for x in (r.get("agency"), _dm(str(r.get("date") or ""))) if x)
        seen = _dm(str(r.get("ok_at") or "")[:10])
        out[isin] = {"scale": w[0], "level": level, "by": "archive",
                     "text": f"рейтинг {'выпуска' if level == 'issue' else 'эмитента'} {w[0]}" + (f" ({tail})" if tail else "")
                             + " — страница биржи" + (f" от {seen}" if seen else "") + ", архив оценки"}
    return out


def load_ratings(root, con=None):
    """Рейтинги из файлов сайта и архива → {ISIN: {scale, level, by, text}} по старшинству (см. шапку модуля). Битый файл —
    как нет; con None — без архива."""
    out = dict(archive_ratings(con))                    # самый слабый источник: файлы сайта ниже его перекрывают
    imap = _read_json(root, ISSUER_MAP)
    rat = _read_json(root, RATINGS)
    plan = _read_json(root, PLAN)
    site_issue, site_issuer = {}, {}
    if isinstance(rat, dict) and isinstance(rat.get("securities"), dict):
        prim = rat.get("primary") or "moex"
        for k, rec in rat["securities"].items():
            if not isinstance(rec, dict):
                continue
            isin = rec.get("isin") or k
            cur = ((rec.get("current") or {}).get(prim)) or {}
            for lvl, dst in (("issue", site_issue), ("issuer", site_issuer)):
                cands = [((r.get("scale") or scale(r.get("rating"))), r) for r in cur.get(lvl) or []
                         if isinstance(r, dict) and not r.get("withdrawn")]
                w = _worst(cands)
                if w:
                    r = w[1]
                    d = str(r.get("date") or "")
                    tail = ", ".join(x for x in (r.get("agency"), _dm(d)) if x)
                    dst[isin] = {"scale": w[0], "level": lvl, "by": "site",
                                 "text": f"рейтинг {'выпуска' if lvl == 'issue' else 'эмитента'} {w[0]}"
                                         + (f" ({tail})" if tail else "") + " — проверка сайта"}
    pb = (plan or {}).get("bonds") if isinstance(plan, dict) else None
    plan_r = {}
    if isinstance(pb, dict):
        for isin, b in pb.items():
            sc = scale(str(b.get("rating"))) if isinstance(b, dict) and b.get("rating") else None
            if sc:
                plan_r[isin] = {"scale": sc, "level": "issue", "by": "plan", "text": f"рейтинг выпуска {sc} — по плану"}
    manual, ofz = {}, set()
    if isinstance(imap, dict):
        for isin, e in imap.items():
            if not isinstance(e, dict):
                continue
            if e.get("class") == "ofz":
                ofz.add(isin)
            sc = scale(str(e["rating"])) if e.get("rating") else None
            if sc:
                manual[isin] = {"scale": sc, "level": "issuer", "by": "manual",
                                "text": f"рейтинг эмитента {sc} — поправка вручную («Эмитент для лимитов»)"}
    for src in (site_issuer, plan_r, site_issue, manual):      # позже — сильнее
        out.update(src)
    return out, ofz


def _bond_rows(con, as_of):
    """Срез дня as_of: [{строка bond_day + справочник bond_ref, известный на день}]."""
    rows = con.execute("SELECT * FROM bond_day WHERE date=?", (as_of,)).fetchall()
    cutoff = as_of + "T99"
    out = []
    for r in rows:
        ref = con.execute("SELECT * FROM bond_ref WHERE secid=? AND seen_at <= ? ORDER BY seen_at DESC, id DESC LIMIT 1",
                          (r["secid"], cutoff)).fetchone()
        if ref is None:
            ref = con.execute("SELECT * FROM bond_ref WHERE secid=? ORDER BY seen_at, id LIMIT 1", (r["secid"],)).fetchone()
        out.append((dict(r), dict(ref) if ref else {}))
    return out


def _turnover(con, secid, as_of):
    vals = [_d(r[0]) or Decimal(0) for r in con.execute(
        "SELECT value FROM bond_day WHERE secid=? AND date <= ? ORDER BY date DESC LIMIT ?", (secid, as_of, VOL_DAYS))]
    return (_median(vals), len(vals)) if vals else (None, 0)


def _day_pair(con, day):
    """Последний день не позже day, на который есть и срез облигаций, и кривая → (дата, [(срок, ставка)]) | (None, [])."""
    r = con.execute("SELECT MAX(b.date) FROM bond_day b WHERE b.date <= ? AND EXISTS "
                    "(SELECT 1 FROM zcyc_day z WHERE z.date = b.date AND z.value IS NOT NULL)", (day,)).fetchone()
    if not r or not r[0]:
        return None, []
    pts = sorted((_d(x["period"]), _d(x["value"])) for x in con.execute(
        "SELECT period, value FROM zcyc_day WHERE date=?", (r[0],)) if _d(x["period"]) is not None and _d(x["value"]) is not None)
    return r[0], pts


def is_ofz(day_row, ref, ofz_manual):
    isin = ref.get("isin") or day_row["secid"]
    return (isin in ofz_manual or day_row["secid"] in ofz_manual or day_row.get("board") == "TQOB"
            or bool(re.match(r"^SU\d{5}RMFS", day_row["secid"])) or str(ref.get("shortname") or "").startswith("ОФЗ"))


def kind_of(day_row, ref):
    """Тип для фильтров → (код | None, спред считать: bool). None — обычный фиксированный купон."""
    bt, cd = ref.get("bondtype") or "", (ref.get("coupon_details") or "").lower()
    sid, fu = day_row["secid"], (ref.get("faceunit") or "SUR").upper()
    if fu not in ("SUR", "RUB", "RUR") or bt == T_FX:
        return "fx", False
    if re.search(r"ипц|инфляц", cd) or re.match(r"^SU52\d{3}RMFS", sid):
        return "linker", False
    if bt == T_FLOAT or re.search(r"ключев|ruonia|руониа|кбд|g-curve|плава", cd) or re.match(r"^SU(29|24)\d{3}RMFS", sid):
        return "floater", False
    if bt == T_STRUCT:
        return "struct", False
    if bt == T_CONV:
        return "conv", False
    cp = _d(ref.get("couponpercent"))
    if cp is not None and cp <= COUPON_STRUCT:
        return "coupon_zero", False
    md = str(ref.get("matdate") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", md) or md.startswith("0000"):
        return "perpetual", False
    yt = day_row.get("yield_date_type")
    if yt and yt not in ("MATDATE", "OFFER"):
        return "yield_type", False
    if bt == T_AMORT:
        return "amort", True
    if bt == T_UNKNOWN or "неизвестн" in cd:
        return "unknown_coupons", True
    if bt and bt != T_FIXED:
        return "type_unknown", True
    return None, True


# ─────────────────────────── сборка ───────────────────────────
def build(con, day, root=None):
    """Архив + файлы сайта → раздел bonds (dict). day — дата прохода (ISO); root — корень библиотеки для рейтингов."""
    as_of, pts = _day_pair(con, str(day)[:10])
    base = {"rules": {"group_min": GROUP_MIN, "rank_order": RANK_ORDER, "dur_min_days": DUR_MIN_DAYS, "vol_min_rub": str(VOL_MIN),
                      "vol_low_rub": str(VOL_LOW), "vol_days": VOL_DAYS, "stale_days": STALE_DAYS,
                      "price_old_days": PRICE_OLD_DAYS, "iss_tol_bp": str(ISS_TOL_BP),
                      "band_mad_k": str(BAND_MAD_K), "band_min_n": BAND_MIN_N, "spread_floor_bp": str(SPREAD_FLOOR_BP),
                      "buckets": [[c, n] for c, n, _ in BUCKETS], "classes": CLASS_RU, "not_stored": list(NOT_STORED)}}
    if as_of is None:
        has_days = con.execute("SELECT COUNT(*) FROM bond_day").fetchone()[0]
        return {**base, "status": "no_data", "as_of": None, "curve": None, "groups": {}, "securities": {}, "coverage": {},
                "reason": ("в архиве нет кривой ОФЗ на день среза облигаций — кривая снимается за прошедшие дни, расчёт будет "
                           "со следующего прохода") if has_days else "в архиве нет среза облигаций"}
    ratings, ofz_manual = load_ratings(root, con)
    secs, members = {}, {}
    src_n = {"manual": 0, "site_issue": 0, "site_issuer": 0, "plan": 0, "archive_issue": 0, "archive_issuer": 0}
    total = rated = 0
    for row, ref in _bond_rows(con, as_of):
        isin = ref.get("isin") or row["secid"]
        key = isin if isin else row["secid"]
        total += 1
        ofz = is_ofz(row, ref, ofz_manual)
        k, can = kind_of(row, ref)
        y, dur = _d(row.get("yield")), row.get("duration")
        rec = {"secid": row["secid"], "board": row.get("board"), "name": ref.get("shortname") or row["secid"],
               "kind": "ofz" if ofz else "corp", "status": "ok", "reason": None, "g_spread_bp": None, "curve_pct": None,
               "yield_pct": _s(y), "yield_to": {"MATDATE": "maturity", "OFFER": "offer"}.get(row.get("yield_date_type")),
               "yield_date": row.get("yield_date"), "duration_days": dur if isinstance(dur, int) else None,
               "duration_years": None, "bucket": None, "bucket_name": None, "class": None, "class_name": None,
               "rating": None, "group": None, "peers": None, "price_date": str(row.get("trade_moment") or "")[:10] or None,
               "turnover": None, "iss_g_spread_bp": _s(_d(row.get("gspread_bp")), Q1), "matdate": ref.get("matdate"),
               "offerdate": ref.get("offerdate"), "flags": [],
               # вид выпуска кодом kind_of (fixed — обычный фиксированный купон): страница («Ступени рейтинга») узнаёт флоатер
               # по полю, а не по тексту причины; на расчёт среза не влияет
               "issue_kind": k or "fixed"}
        secs[key] = rec
        r = None if ofz else (ratings.get(isin) or ratings.get(row["secid"]))
        if r:
            rated += 1
            src_n[r["by"] if r["by"] in ("manual", "plan") else f"{r['by']}_{r['level']}"] += 1
            cls = rating_class(r["scale"])
            rec.update({"rating": r, "class": cls, "class_name": CLASS_RU.get(cls)})
        if not can:
            rec.update(status="no_spread", reason=WHY[k].format(t=row.get("yield_date_type") or ""),
                       peers={"mode": "none", "reason": WHY[k].format(t=row.get("yield_date_type") or "")})
            continue
        if y is None or not isinstance(dur, int) or dur <= 0:
            rec.update(status="no_spread", reason=WHY["no_yield"], peers={"mode": "none", "reason": WHY["no_yield"]})
            continue
        years = Decimal(dur) / 365
        cv, outside = curve_at(pts, years)
        g = (y - cv) * 100
        bc, bn = bucket_of(years)
        rec.update(g_spread_bp=_s(g, Q1), curve_pct=_s(cv), duration_years=_s(years, Q2), bucket=bc, bucket_name=bn)
        fl = rec["flags"]
        if outside:
            fl.append({"code": "curve_edge", "text": f"дюрация {_ru(years, Q2)} года вне точек кривой "
                                                    f"({_ru(pts[0][0])}–{_ru(pts[-1][0])} лет) — взята крайняя точка"})
        iss = _d(row.get("gspread_bp"))
        if iss is not None and abs(g - iss) > ISS_TOL_BP:
            fl.append({"code": "iss_mismatch", "text": f"свой G-спред {_ru_int(g.quantize(Decimal(1)))} б.п. и спред биржи "
                                                      f"{_ru_int(iss.quantize(Decimal(1)))} б.п. расходятся больше чем на {ISS_TOL_BP} б.п."})
        md, od = str(ref.get("matdate") or ""), str(ref.get("offerdate") or "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", od) and od < md and od >= as_of:
            fl.append({"code": "offer_first", "text": f"оферта {_dm(od)} раньше погашения {_dm(md)} — "
                       + ("доходность и дюрация к оферте" if row.get("yield_date_type") == "OFFER"
                          else "биржа считает доходность к погашению")})
        tv, tn = _turnover(con, row["secid"], as_of)
        rec["turnover"] = {"median_rub": _s(tv, Decimal(1)) if tv is not None else None, "days": tn}
        pd = rec["price_date"]
        age = (VA._day(as_of) - VA._day(pd)).days if pd and re.fullmatch(r"\d{4}-\d{2}-\d{2}", pd) else None
        if age is not None and PRICE_OLD_DAYS < age <= STALE_DAYS:
            fl.append({"code": "price_old", "text": f"цена старше {PRICE_OLD_DAYS} дней: последняя сделка {_dm(pd)}"})
        if tv is not None and VOL_MIN <= tv < VOL_LOW:
            fl.append({"code": "low_turnover", "text": f"низкий оборот: медиана {_ru_int(tv)} ₽ в день за {tn} дн. архива"})
        if r and r["level"] == "issuer":
            fl.append({"code": "issuer_rating", "text": "рейтинг эмитента вместо рейтинга выпуска: " + r["text"]})
        if k == "amort":                  # в группе наравне с обычными, с пометкой (решение владельца)
            rec["amort"] = True
            fl.append({"code": "amort", "text": AMORT_FLAG})
        # фильтры «спред есть, в группу не идёт»
        why = None
        if k and k != "amort":
            why = WHY[k].format(t=ref.get("bondtype") or "")
        elif not ofz and g < SPREAD_FLOOR_BP:
            why = WHY["spread_floor"].format(v=_ru_int(-SPREAD_FLOOR_BP))
        elif dur < DUR_MIN_DAYS:
            why = WHY["short"]
        elif tv is not None and tv < VOL_MIN:
            why = WHY["illiquid"].format(v=_ru_int(tv), n=tn)
        elif age is not None and age > STALE_DAYS:
            why = WHY["stale"].format(d=_dm(pd), k=STALE_DAYS)
        if ofz:
            rec["group"] = OFZ_GROUP
            rec["peers"] = {"mode": "none", "reason": WHY["ofz"]}
            if why:
                rec.update(status="excluded", reason=why)
            continue
        if why:
            rec.update(status="excluded", reason=why, peers={"mode": "none", "reason": why})
            continue
        if not r:
            rec.update(status="no_rating", reason=WHY["no_rating"], peers={"mode": "none", "reason": WHY["no_rating"]})
            continue
        gname = f"{CLASS_RU[rec['class']]} · {bn}"
        rec["group"] = gname
        members.setdefault(gname, []).append((g, key))
    groups = {}

    def peer(k2, v, name=False):
        """Строка соседа в списке группы: ключ, значение; у амортизируемого — amort: true (значок на странице)."""
        x = {"key": k2, **({"name": secs[k2]["name"]} if name else {}), "value": _s(v, Q1)}
        if secs[k2].get("amort"):
            x["amort"] = True
        return x
    for gname, mem in members.items():
        mem.sort(key=lambda x: (-x[0], x[1]))           # от большего спреда к меньшему (место 1 — самый широкий)
        vals = [v for v, _ in mem]
        if len(mem) >= GROUP_MIN:
            first = secs[mem[0][1]]
            groups[gname] = {"class": first["class"], "bucket": first["bucket"], **_dist(vals),
                             "values": [peer(k2, v) for v, k2 in mem]}
        for v, k2 in mem:
            others = [x for x, kk in mem if kk != k2]
            if len(mem) >= GROUP_MIN:
                below = sum(1 for x in others if x < v)
                secs[k2]["peers"] = {"mode": "rank", "n": len(mem), "rank": 1 + sum(1 for x in others if x > v),
                                     "median": _s(_median(others), Q1),
                                     "percentile": str((Decimal(below) * 100 / len(others)).quantize(Decimal(1)))}
            else:
                secs[k2]["peers"] = {"mode": "named", "n": len(mem),
                                     "list": [peer(kk, x, name=True) for x, kk in mem if kk != k2]}
    n_spread = sum(1 for s in secs.values() if s["g_spread_bp"] is not None)
    corp = sum(1 for s in secs.values() if s["kind"] == "corp")
    total_secs = len(secs)
    groups_total = len(groups)
    held = held_keys(root)
    if held:                              # нет снапшота с облигациями — отсеивать не от чего: остаются все
        secs = prune(secs, held)
        groups = {g: v for g, v in groups.items() if any(s.get("group") == g and not s.get("brief") for s in secs.values())}
    return {**base, "status": "ok", "as_of": as_of, "reason": None,
            "curve": {"date": as_of, "points": [[str(t), str(v)] for t, v in pts]},
            "coverage": {"bonds": total, "corp": corp, "with_spread": n_spread, "rated": rated,
                         "rated_share_corp_pct": str((Decimal(rated) * 100 / corp).quantize(Q1)) if corp else None,
                         "in_groups": sum(len(m) for m in members.values()),
                         "groups_ge_min": groups_total, "rating_sources": src_n},
            "groups": groups, "securities": secs, "securities_total": total_secs}


def held_keys(root):
    """ISIN и коды облигаций последнего снапшота (держимые) — их записи остаются в файле при любом статусе."""
    if not root:
        return set()
    d = Path(root) / "Portfolio/snapshots"
    try:
        names = sorted(n.name for n in d.iterdir() if re.match(r"^portfolio-\d{4}-\d{2}-\d{2}\.json$", n.name))
        snap = json.loads((d / names[-1]).read_text(encoding="utf-8")) if names else {}
    except (OSError, ValueError):
        return set()
    out = set()
    for h in snap.get("holdings") or []:
        if isinstance(h, dict) and h.get("asset_type") == "bond":
            out.update(str(h[k]) for k in ("isin", "ticker") if h.get(k))
    return out


# поля краткой записи соседа (не держимого выпуска): странице нужно имя соседа для шкалы и таблицы «К соседям», остальное —
# для сверки; основание, кривая, пометки и оборот — только у держимых
BRIEF_FIELDS = ("secid", "board", "name", "kind", "status", "group", "class", "bucket", "g_spread_bp", "duration_years",
                "yield_pct", "price_date", "amort")


def brief(s):
    """Полная запись выпуска → краткая запись соседа (brief: true; рейтинг — ступень, уровень, источник)."""
    out = {k: s.get(k) for k in BRIEF_FIELDS if s.get(k) is not None}
    r = s.get("rating")
    if isinstance(r, dict):
        out["rating"] = {k: r.get(k) for k in ("scale", "level", "by")}
    out["brief"] = True
    return out


def prune(secs, keep):
    """В файл идут не все ~2 300 выпусков рынка (файл читает страница, вместе с оценкой акций): держимые бумаги — полной
    записью при любом статусе; соседи держимых — участники их групп сравнения (их спред нужен шкале и таблице) и названные
    поимённо в малой группе — краткой записью (brief). Группы без держимых бумаг в файл не идут: с ростом числа выпусков
    с рейтингом размер ограничен группами держимых (их не больше 4 классов × 4 корзин), а не всем рынком. Счётчики охвата
    (coverage) считаются по всему рынку до отсева."""
    held = {k for k, s in secs.items() if k in keep or str(s.get("isin") or "") in keep or str(s.get("secid") or "") in keep}
    hgroups = {secs[k].get("group") for k in held if secs[k].get("group") and secs[k].get("group") != OFZ_GROUP}
    named = set()
    for k in held:
        for x in ((secs[k].get("peers") or {}).get("list") or []):
            if isinstance(x, dict) and x.get("key"):
                named.add(str(x["key"]))
    out = {}
    for k, s in secs.items():
        if k in held:
            out[k] = s
        elif k in named or (s.get("group") in hgroups and s.get("status") == "ok"):
            out[k] = brief(s)
    return out

