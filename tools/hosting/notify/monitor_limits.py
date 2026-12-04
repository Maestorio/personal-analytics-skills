"""Лимиты на эмитента от всего портфеля, без модели (решение владельца) — блок `limits` файла сигналов монитора.

Считается в утреннем проходе монитора (monitor_job.run, после шага рейтингов) по последнему снапшоту; страница только
показывает. Потолки — от всего портфеля с ИИС-3 (balance_summary.total_current_rub_incl_iis, как у флага свободных денег):
  ОФЗ                                   без лимита (строка «ОФЗ» справочно)
  AAA · AA+, AA, AA− · A+, A, A− · BBB+ и ниже, без рейтинга — потолок класса (RATING_CEILING_PCT)
  квазигосударственные                  QUASI_PCT
  акции + облигации одного эмитента     SUM_LIMIT_PCT (у эмитента только с акциями — тоже: сумма его бумаг)
⚠ SYNC: числа — копия skills/ru-portfolio-advisor/references/concentration-limits.yaml → issuer_limits (равенство держит
тест). Лимит акций советника (от книги акций, у эмитента с именованным исключением — своё значение) — отдельная проверка,
здесь не считается и не меняется.

Эмитент облигации, по старшинству:
  1. ручная поправка {ISIN: {issuer?, name?, class? (ofz | quasi), rating?}}: файл библиотеки Portfolio/monitor/issuer-map.json
     (его пишет страница, «Настройки → Монитор → Эмитент для лимитов», hub-api) поверх запасного DATA/monitor-issuer-map.json
     (необязательный файл в томе hub-notify, как monitor-factor-map.json) — по каждому ISIN выигрывает файл библиотеки;
     битый файл библиотеки читается как отсутствующий; class ofz — выпуск считается ОФЗ, quasi — потолок 10 %;
  2. ОФЗ по справочнику типов (issuer_type ofz) — строка «ОФЗ», без лимита;
  3. лента эмитента монитора (monitor_issuers.resolve): таблица кодов «Настройки → Монитор» или акция эмитента по ISS
     (how manual / auto) — код акции; форум выпуска при известном коде эмитента ISS — первый выпуск этого эмитента;
  4. иначе — «эмитент не определён» (прочие государственные: регион, другое государство, замещающие Минфина; ISS эмитента
     не назвал; у бумаги нет биржевой цены): в лимиты не идёт, находка проверки со списком — не догадка.
Эмитент акции — код ленты (привилегированная при держимой обыкновенной — обыкновенная), затем группа issuer_groups YAML.
Рейтинг эмитента: поправка → действующий рейтинг эмитента по проверке сайта (ratings, основной источник; у нескольких
агентств и выпусков — худший; отозванный не считается) → рейтинг бумаги по плану сайта (plan.json bonds.<ISIN>.rating — тот
же, из которого выводится корзина) → «Рейтинг» снапшота → нет (потолок 2 %). Источник рейтинга пишется рядом.
Сектор акций — отраслевой индекс факторной модели (Portfolio/monitor/factors.json: состав отраслевых индексов ISS; поле
sector снапшота смешивает две схемы именования) — справочная строка, без плана и без лимита.
Превышение закрывает докупку: облигации — строка «Проверок сайта» и пометка в карточке, акции эмитента при превышении
суммы — в расчёте «Сейчас» (rebalance-engine.js и gate_aware_sizing.py читают поле breach_sum). Продажу сайт не предлагает.
Деньги и проценты — Decimal, в файле строками. Только stdlib.
"""
from decimal import Decimal, InvalidOperation

import monitor_ratings as MR

SCHEMA = "issuer-limits@1"
MAP = "monitor-issuer-map.json"
LIB_MAP = "Portfolio/monitor/issuer-map.json"
FACTORS = "Portfolio/monitor/factors.json"
PLAN = "Portfolio/plan.json"
# ⚠ SYNC: concentration-limits.yaml → issuer_limits (тест сверяет)
RATING_CEILING_PCT = {"AAA": Decimal("12"), "AA": Decimal("6"), "A": Decimal("4"), "low": Decimal("1")}
QUASI_PCT = Decimal("8")
SUM_LIMIT_PCT = Decimal("12")
# группы эмитентов: обыкновенная и привилегированная акции одной компании (вымышленный пример)
ISSUER_GROUPS = {"GRPA": ("GRPA", "GRPB")}
MONEY_MARKET = ("TMON", "TPAY", "LQDT", "SBMM")       # как rebalance-engine.js MONEY_MARKET_TICKERS
CLASS_RU = {"AAA": "AAA", "AA": "AA", "A": "A", "low": "BBB и ниже", "quasi": "квазигосударственный"}
_Q2 = Decimal("0.01")
WHY_GOV = "государственный выпуск не ОФЗ (регион, другое государство или замещающий Минфина)"
WHY_NO_PRICE = "у бумаги нет биржевой цены — эмитента по бирже не найти"
WHY_NO_ISS = "биржа не назвала эмитента выпуска"


def _dec(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _s(d):
    return str(d.quantize(_Q2)) if d is not None else None


def _qty_pos(h):
    q = _dec(h.get("qty"))
    return q is None or q > 0


def rating_class(sc):
    """Ступень шкалы (AAA…D) → класс потолка: AAA | AA | A | low (BBB+ и ниже; нет рейтинга — тоже low)."""
    if sc == "AAA":
        return "AAA"
    if sc in ("AA+", "AA", "AA-"):
        return "AA"
    if sc in ("A+", "A", "A-"):
        return "A"
    return "low"


def _worst(cands):
    """[(ступень, источник)] → худшая ступень с источником или None."""
    cands = [c for c in cands if c[0] in MR.RANK]
    return max(cands, key=lambda c: MR.RANK[c[0]]) if cands else None


def _site_issuer(rec, primary):
    """Запись бумаги ratings → [(ступень, источник)] действующих рейтингов эмитента основного источника."""
    cur = ((rec or {}).get("current") or {}).get(primary) or {}
    out = []
    for r in MR.active(cur.get("issuer")):
        sc = r.get("scale") or MR.scale(r.get("rating"))
        if sc in MR.RANK:
            out.append((sc, {"by": "site", "level": "issuer", "agency": r.get("agency"), "date": r.get("date")}))
    return out


def _source_text(src):
    """Откуда рейтинг — словами для страницы."""
    by = (src or {}).get("by")
    if by == "manual":
        return "поправка вручную"
    if by == "site":
        d = str(src.get("date") or "")
        parts = [x for x in (src.get("agency"), f"{d[8:10]}.{d[5:7]}.{d[:4]}" if len(d) >= 10 else None) if x]
        return "рейтинг эмитента" + (" " + ", ".join(parts) if parts else "") + " (проверка сайта)"
    if by == "plan":
        return "рейтинг выпуска по плану"
    if by == "snapshot":
        return "рейтинг выпуска в снапшоте"
    return "рейтинга нет"


def group_of(ticker, groups=None):
    """Тикер акции → ключ группы эмитента (issuer_groups YAML) или сам тикер."""
    for g, ts in (groups if groups is not None else ISSUER_GROUPS).items():
        if ticker in ts:
            return g
    return ticker


def build(snapshot, res, types, ratings, plan_bonds, manual, factors):
    """→ блок limits. snapshot — последний снапшот; res — monitor_issuers.resolve ({ключ: {fid, how, emitent_id?,
    issuer_name?}}); types — {ISIN: issuer_type}; ratings — рабочая копия monitor_ratings (securities, primary); plan_bonds —
    plan.json bonds; manual — DATA/monitor-issuer-map.json; factors — Portfolio/monitor/factors.json."""
    if not isinstance(snapshot, dict):
        return {"schema": SCHEMA, "status": "none", "text": "лимиты на эмитента: снапшота нет"}
    bs = snapshot.get("balance_summary") if isinstance(snapshot.get("balance_summary"), dict) else {}
    total = _dec(bs.get("total_current_rub_incl_iis")) or _dec(bs.get("total_current_rub"))
    as_of = snapshot.get("as_of_date")
    if not total or total <= 0:
        return {"schema": SCHEMA, "status": "none", "as_of": as_of, "text": "лимиты на эмитента: в снапшоте нет стоимости портфеля"}
    res, types, manual = res or {}, types or {}, manual if isinstance(manual, dict) else {}
    plan_bonds = plan_bonds if isinstance(plan_bonds, dict) else {}
    rsecs = (ratings or {}).get("securities") if isinstance((ratings or {}).get("securities"), dict) else {}
    primary = (ratings or {}).get("primary") or MR.PRIMARY
    fby = (factors or {}).get("by_key") if isinstance((factors or {}).get("by_key"), dict) else {}

    # облигации — по ISIN (одна бумага на нескольких счетах — одна строка), все счета
    bonds = {}
    for h in snapshot.get("holdings") or []:
        if not isinstance(h, dict) or h.get("asset_type") != "bond" or not _qty_pos(h):
            continue
        v = _dec(h.get("value_rub"))
        if not v or v <= 0:
            continue
        key = str(h.get("ticker") or h.get("isin") or "")
        isin = h.get("isin") or key
        if not key:
            continue
        b = bonds.setdefault(isin, {"key": key, "isin": isin, "name": h.get("name") or key, "rub": Decimal(0),
                                    "file_rating": h.get("credit_rating_file")})
        b["rub"] += v
        b["file_rating"] = b["file_rating"] or h.get("credit_rating_file")
    stocks = {}
    for h in snapshot.get("holdings") or []:
        if not isinstance(h, dict) or h.get("asset_type") != "stock" or not _qty_pos(h) or not h.get("ticker"):
            continue
        if h.get("current_price_source") == "cost_basis" or h.get("is_blocked") or h["ticker"] in MONEY_MARKET:
            continue
        v = _dec(h.get("value_rub"))
        if not v or v <= 0:
            continue
        s = stocks.setdefault(h["ticker"], {"ticker": h["ticker"], "name": h.get("name") or h["ticker"], "rub": Decimal(0)})
        s["rub"] += v
    bonds_total = sum((b["rub"] for b in bonds.values()), Decimal(0))
    stocks_total = sum((s["rub"] for s in stocks.values()), Decimal(0))

    issuers, ofz, unknown = {}, [], []

    def issuer(iid):
        return issuers.setdefault(iid, {"id": iid, "names": {}, "bonds": [], "stocks": [], "bonds_rub": Decimal(0),
                                        "stocks_rub": Decimal(0), "_cands": [], "_manual": None, "_quasi": False})

    for isin, b in bonds.items():
        m = manual.get(isin) or manual.get(b["key"])
        m = m if isinstance(m, dict) else {}
        it = types.get(isin)
        if m.get("class") == "ofz" or (it == "ofz" and not m.get("issuer")):
            ofz.append(b)
            continue
        r = res.get(b["key"]) or {}
        iid, name = m.get("issuer"), m.get("name")
        if not iid:
            if r.get("how") in ("manual", "auto") and r.get("fid"):
                iid = r["fid"]
            elif r.get("how") == "forum" and r.get("emitent_id") and r.get("fid"):
                iid = r["fid"]
        if not iid:
            why = WHY_GOV if it == "gov_other" else WHY_NO_PRICE if b["key"] not in res else WHY_NO_ISS
            unknown.append({"key": b["key"], "isin": isin, "name": b["name"], "rub": _s(b["rub"]),
                            "pct": _s(b["rub"] / total * 100), "why": why})
            continue
        g = issuer(group_of(iid))
        for k, v in (("manual", name), ("iss", r.get("issuer_name")), ("bond", b["name"])):
            if v:
                g["names"].setdefault(k, v)
        g["bonds"].append({"key": b["key"], "isin": isin, "name": b["name"], "rub": _s(b["rub"])})
        g["bonds_rub"] += b["rub"]
        if m.get("class") == "quasi":
            g["_quasi"] = True
        if m.get("rating"):
            sc = MR.scale(str(m["rating"]))
            if sc:
                g["_manual"] = _worst([x for x in [g["_manual"], (sc, {"by": "manual", "level": "issuer"})] if x])
        g["_cands"].append((_site_issuer(rsecs.get(b["key"]) or rsecs.get(isin), primary),
                            ((plan_bonds.get(isin) or {}).get("rating") if isinstance(plan_bonds.get(isin), dict) else None),
                            b.get("file_rating")))

    for t, s in stocks.items():
        r = res.get(t) or {}
        iid = group_of(r.get("fid") or t)
        g = issuer(iid)
        if t == iid or "stock" not in g["names"]:     # имя эмитента — по обыкновенной акции группы
            g["names"]["stock"] = s["name"]
        g["stocks"].append(t)
        g["stocks_rub"] += s["rub"]

    out_iss = []
    for g in issuers.values():
        rating = None
        if g["bonds"]:
            if g["_manual"]:
                rating = g["_manual"]
            else:
                site = [x for c in g["_cands"] for x in c[0]]
                rating = _worst(site)
                if rating is None:   # рейтинга эмитента сайт не нашёл — рейтинг бумаги по тому же правилу, что корзина
                    rating = _worst([(MR.scale(str(c[1])), {"by": "plan", "level": "issue"}) for c in g["_cands"] if c[1]])
                if rating is None:
                    rating = _worst([(MR.scale(str(c[2])), {"by": "snapshot", "level": "issue"}) for c in g["_cands"] if c[2]])
        cls = ("quasi" if g["_quasi"] else rating_class(rating[0] if rating else None)) if g["bonds"] else None
        ceil = (QUASI_PCT if cls == "quasi" else RATING_CEILING_PCT[cls]) if cls else None
        sum_rub = g["bonds_rub"] + g["stocks_rub"]
        pct = g["bonds_rub"] / total * 100
        sum_pct = sum_rub / total * 100
        out_iss.append({
            "id": g["id"], "name": next((g["names"][k] for k in ("manual", "stock", "iss", "bond") if g["names"].get(k)), g["id"]), "bonds": sorted(g["bonds"], key=lambda x: x["isin"]), "stocks": sorted(g["stocks"]),
            "bonds_rub": _s(g["bonds_rub"]), "stocks_rub": _s(g["stocks_rub"]), "sum_rub": _s(sum_rub),
            "pct": _s(pct), "bond_pct": _s(g["bonds_rub"] / bonds_total * 100) if bonds_total else None, "sum_pct": _s(sum_pct),
            "rating": rating[0] if rating else None, "rating_from": dict(rating[1], text=_source_text(rating[1])) if rating else (
                {"by": None, "text": "рейтинга нет"} if g["bonds"] else None),
            "class": cls, "class_ru": CLASS_RU.get(cls) if cls else None,
            "ceiling_pct": _s(ceil),
            "breach_bonds": bool(ceil is not None and pct > ceil),
            # сумма — только у эмитента с акциями и облигациями: у одних акций свой лимит (доля книги акций),
            # у одних облигаций — потолок по рейтингу (решение владельца)
            "breach_sum": bool(g["bonds"] and g["stocks"] and sum_pct > SUM_LIMIT_PCT),
            "_sum": sum_rub})
    out_iss.sort(key=lambda x: (-x["_sum"], x["id"]))
    for x in out_iss:
        x.pop("_sum")

    ofz_rub = sum((b["rub"] for b in ofz), Decimal(0))
    sectors = {}
    for t, s in stocks.items():
        f = fby.get(t) if isinstance(fby.get(t), dict) else {}
        code = f.get("sector_index") or None
        e = sectors.setdefault(code, {"index": code, "name": (f.get("sector_name") or "без отрасли") if code else "без отрасли",
                                      "rub": Decimal(0), "stocks": []})
        e["rub"] += s["rub"]
        e["stocks"].append(t)
    sec = sorted(sectors.values(), key=lambda e: (-e["rub"], e["name"]))
    breaches = [x["id"] for x in out_iss if x["breach_bonds"] or x["breach_sum"]]
    return {
        "schema": SCHEMA, "status": "ok", "as_of": as_of,
        "total_rub": _s(total), "bonds_rub": _s(bonds_total), "stocks_rub": _s(stocks_total),
        "ceilings": dict({k: _s(v) for k, v in RATING_CEILING_PCT.items()}, quasi=_s(QUASI_PCT), ofz=None),
        "sum_limit_pct": _s(SUM_LIMIT_PCT),
        "issuers": out_iss,
        "ofz": {"rub": _s(ofz_rub), "pct": _s(ofz_rub / total * 100), "bond_pct": _s(ofz_rub / bonds_total * 100) if bonds_total else None,
                "n": len(ofz), "keys": sorted({b["key"] for b in ofz} | {b["isin"] for b in ofz})},
        "unknown": sorted(unknown, key=lambda x: x["isin"]),
        "sectors": [{"index": e["index"], "name": e["name"], "stocks": sorted(e["stocks"]), "rub": _s(e["rub"]),
                     "pct": _s(e["rub"] / stocks_total * 100) if stocks_total else None, "pct_total": _s(e["rub"] / total * 100)}
                    for e in sec],
        "breaches": breaches,
    }


def issuer_types(read, types_rel):
    """Справочник типов → {ISIN: issuer_type} облигаций (ofz | gov_other | corp)."""
    import json
    try:
        d = json.loads(read(types_rel) or "{}")
    except ValueError:
        return {}
    bt = d.get("by_ticker") if isinstance(d, dict) else None
    return {v["isin"]: v["bond"].get("issuer_type") for v in (bt or {}).values()
            if isinstance(v, dict) and v.get("isin") and isinstance(v.get("bond"), dict)}


def step(snapshot, res, read, data_dir, types_rel):
    """Шаг прохода монитора: собрать входы и посчитать блок. Сбой чтения необязательного файла — вход пустой."""
    import json
    from pathlib import Path

    def rj(rel):
        try:
            return json.loads(read(rel) or "null")
        except ValueError:
            return None
    plan = rj(PLAN)
    try:
        manual = json.loads((Path(data_dir) / MAP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manual = {}
    manual = manual if isinstance(manual, dict) else {}
    lib = rj(LIB_MAP)           # файл библиотеки: по каждому ISIN сильнее DATA-файла; битый/не объект — как нет файла
    if isinstance(lib, dict):
        manual = {**manual, **{k: v for k, v in lib.items() if isinstance(v, dict)}}
    return build(snapshot, res, issuer_types(read, types_rel), MR.load(data_dir),
                 (plan or {}).get("bonds") if isinstance(plan, dict) else None, manual, rj(FACTORS))
