"""Дневная проверка цен монитора событий (решение владельца, шаг 2 п. 3) — шаг часового прохода уведомителя.

Часовой проход (notifier.tick, будни 10:05–18:05 MSK — hourly_due) уже загрузил котировки hub-api `/api/moex/quotes` для
ценовых условий; этот шаг берёт те же котировки — запросов к бирже не прибавляется, модель не вызывается.

  * Движение: держимая бумага (как prices_job.holdings) с биржевой ценой сегодняшних торгов (price_kind last|market, время
    цены — сегодня) против последнего закрытия дневного ряда `Portfolio/prices/daily-ГГГГ.jsonl` ДО сегодняшнего дня.
    Точка отсчёта — всегда прошлое закрытие: окно новостей не зависит от того, сколько раз за день цена пересекла порог,
    меняется только правый край («до сейчас»).
  * Строка: |Δ| ≥ порога строки класса (настройки «Монитор», по умолчанию 3 % у всех) → в signals.json у бумаги сигнал
    price_move с intraday: true, временем цены (at) и окном от начала дня прошлого закрытия до «сейчас»; серия дней подряд
    (monitor_job.series_of) — по ряду плюс сегодняшняя точка. Опустилась ниже порога — внутридневной сигнал снимается
    (утренний сигнал «за день» остаётся).
  * Лента эмитента бумаги со строкой перечитывается не чаще раза в FEED_EVERY_MIN минут на ленту (общий затвор пауз к
    smart-lab monitor_job.FEED_GATE; с утренним проходом и кнопкой «Обновить новости» не пересекается — замок держит
    notifier); после загрузки окно бумаг этой ленты пересобирается.
  * Рынок: индекс Мосбиржи IMOEX — текущее значение из второго запроса котировок hub-api (доски индексов SNDX, RTSI,
    notifier.INDEX_QUOTES_URL) против закрытия основной сессии в ряду monitor_factors; нет значения или ряда — запасной путь:
    медиана движения держимых акций, если их с ценой не меньше MARKET_MIN_STOCKS. |рынок| ≥ MARKET_PCT — сводный push
    «рынок −N %, задето M бумаг» вместо отдельных push задетых бумаг.
  * Разложение (monitor_factors, решение владельца): у бумаги с моделью (окно до последнего закрытия) движение
    раскладывается на рынок, отрасль и собственный остаток по текущим значениям индексов: поля market_pct, sector_pct,
    own_pct, z, r2, n у сигнала, хвост текста «· рынок -3,1 %, ИТ -4,2 % · сама бумага -0,8 % (0,4σ)»; |z| < 1 — пометка
    explained (вместо прежней «вместе с рынком» по медиане; задетая бумага сводного push — explained). Модели нет —
    прежняя пометка «вместе с рынком» (акции и фонды того же знака, что рынок). Собственное движение |остаток| ≥ k·σ
    (monitor.sigma_k) без процентного сигнала — внутридневной сигнал own_move, без push. Облигации в сводный не входят.
  * Push (вид price_jump): |Δ| ≥ порога push класса (5 % акции и фонды, 3 % облигации); по бумаге — один в день, повторный —
    если модуль движения вырос вдвое против того, при котором слали; сводный — так же по модулю медианы. Текст короткий,
    ведёт на «Сегодня», где блок «Сигналы монитора» (команд для Claude в сигнале нет). Переключатели «push при скачке цены» и «сводный push» — настройки.

Состояние — DATA/monitor-intraday.json {day, sent {ключ: Δ при отправке}, market, feed_at {код ленты: время}}. Деньги
и проценты — Decimal. Только stdlib.
"""
import json
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import jobs
import monitor_factors as MF
import monitor_job as MJ
import prices_job

STATE = "monitor-intraday.json"
MARKET_PCT = Decimal("3")
MARKET_MIN_STOCKS = 5
FEED_EVERY_MIN = 60
FEED_MAX_PAGES = 10
VIEWER = "/tools/portfolio-integrated-viewer.html"
KIND = "price_jump"
TRADED = prices_job.TRADED


def _dec(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() and d > 0 else None


def _hm(ts):
    s = str(ts or "")
    return s[11:16] if len(s) >= 16 else None


def moves(hs, rows, quotes, today):
    """→ [{key, name, class, pct, price, at, prev_date, pts}] — бумаги с ценой сегодняшних торгов и прошлым закрытием."""
    items = (quotes or {}).get("items") or {}
    by_isin = {i["isin"]: i for i in items.values() if isinstance(i, dict) and i.get("isin")}
    t_iso, out = today.isoformat(), []
    for h in hs:
        it = items.get(h["key"]) or by_isin.get(h.get("isin") or h["key"])
        if not isinstance(it, dict) or it.get("price_kind") not in TRADED or str(it.get("ts") or "")[:10] != t_iso:
            continue
        p = _dec(it.get("price"))
        pts = MJ.points(rows, h["key"], before=t_iso)
        if p is None or not pts:
            continue
        pct = (p / pts[-1][1] - 1) * 100
        out.append({"key": h["key"], "name": h["name"], "class": h["class"], "pct": pct, "price": p,
                    "at": str(it.get("ts")), "prev_date": pts[-1][0], "pts": pts + [(t_iso, p)]})
    return out


def market(mv):
    """Медиана движения держимых акций (≥ MARKET_MIN_STOCKS с ценой) или None."""
    xs = sorted(m["pct"] for m in mv if m["class"] == "stock")
    if len(xs) < MARKET_MIN_STOCKS:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def _q(v):
    return v.quantize(Decimal("0.01"))


def signal(m, thr, mk, dec=None, k=None):
    """Внутридневной сигнал price_move бумаги m (порог строки thr, движение рынка mk при движении рынка или None; dec —
    разложение monitor_factors.intraday или None, k — порог собственного движения в σ)."""
    q = _q(m["pct"])
    hm = _hm(m["at"])
    sig = {"kind": "price_move", "intraday": True, "value": str(q), "date": m["pts"][-1][0], "prev_date": m["prev_date"],
           "at": m["at"], "price": str(m["price"]),
           "text": f"цена {MJ._pct_text(q)} % к закрытию {MJ._dm(m['prev_date'])} (сейчас" + (f", {hm}" if hm else "") + ")"}
    ser = MJ.series_of(m["pts"], thr)
    if ser:
        sig["series"] = ser
        sig["text"] += " · " + MJ.series_text(ser)
    if dec and dec.get("own") is not None:
        MF.enrich(sig, dec, k)
    elif mk is not None and m["class"] in ("stock", "fund") and (m["pct"] > 0) == (mk > 0):
        sig["with_market"] = True
        sig["text"] += " · вместе с рынком"
    return sig


def _with_market(sig):
    return bool(sig.get("with_market") or sig.get("explained"))


def _skeleton(now):
    return {"schema": MJ.SCHEMA, "built_at": jobs.now_iso(now), "as_of": None, "thresholds": {}, "portfolio": {},
            "securities": [], "issuers": {}, "feeds": {}, "coverage": {}, "sources": [], "by": "intraday"}


def _strip(doc):
    """Сравнение «изменилось ли»: без правых краёв окон и времени построения."""
    d = json.loads(json.dumps({k: doc.get(k) for k in ("securities", "issuers", "intraday")}, default=str))
    for r in d.get("securities") or []:
        (r.get("window") or {}).pop("until", None)
    for b in (d.get("issuers") or {}).values():
        (b.get("window") or {}).pop("until", None)
    (d.get("intraday") or {}).pop("at", None)
    return json.dumps(d, sort_keys=True, ensure_ascii=False)


def step(root, data_dir, now, quotes, cfg, read=None, save=None, getter=None, sleep=None, gate=None, holdings_fn=None,
         index_quotes=None):
    """→ (события push, итог для журнала). Пишет signals.json (если внутридневное что-то поменяло) и ленты эмитента.
    index_quotes — котировки досок индексов hub-api (quotes@1, index: true) или None (разложения нет, рынок — медиана)."""
    data_dir = Path(data_dir)
    read = read or MJ.root_reader(root)
    save = save or jobs.save
    today = now.astimezone(MJ.MSK).date()
    t_iso = today.isoformat()
    hs = MJ.held(holdings_fn() if holdings_fn else prices_job.holdings(root))
    rows, _ = MJ.price_rows(read, today.year)
    mv = moves(hs, rows, quotes, today)
    fst = MF.load_store(data_dir) if index_quotes else None
    mdoc = MF.load_models(data_dir) if index_quotes else None
    mk = MF.index_move(fst, index_quotes, MF.MARKET, t_iso) if fst else None
    mk_src = MF.MARKET if mk is not None else "median"
    if mk is None:
        mk = market(mv)
    mk_moved = mk is not None and abs(mk) >= MARKET_PCT
    sk = MF.sigma_k(cfg)
    hits, owns = {}, {}
    for m in mv:
        thr = cfg["row_pct"].get(m["class"], MJ.PRICE_MOVE_DEFAULT)
        dec = MF.intraday(mdoc, fst, m["key"], m["pct"], index_quotes, t_iso) if mdoc else None
        if abs(m["pct"]) >= thr:
            hits[m["key"]] = (m, signal(m, thr, mk if mk_moved else None, dec, sk))
        elif dec and dec.get("own") is not None and MF.fields(dec, sk).get("own_move"):
            owns[m["key"]] = (m, dict(MF.own_signal(dec, t_iso, m["prev_date"], True, m["at"]), **MF.fields(dec, sk)))

    doc = MJ.current_signals(data_dir, read) or _skeleton(now)
    before = _strip(doc)
    ix = doc.get("feeds") if isinstance(doc.get("feeds"), dict) else {}
    recs = {r["key"]: r for r in doc.get("securities") or [] if isinstance(r, dict) and r.get("key")}
    touched = set()
    for k, r in recs.items():
        if any(x.get("intraday") for x in r.get("signals") or []):
            r["signals"] = [x for x in r["signals"] if not x.get("intraday")]
            touched.add(k)
    for key, (m, sig) in list(hits.items()) + list(owns.items()):
        r = recs.get(key)
        if r is None:
            r = recs[key] = {"key": key, "name": m["name"], "class": m["class"], "signals": [], "news": [],
                             "checked_at": None, "feed": (ix.get(key) or {}).get("feed") or "no_id"}
            if (ix.get(key) or {}).get("file"):
                r["group"] = ix[key]["file"]
        r["signals"] = [sig] + list(r.get("signals") or [])
        touched.add(key)

    # ленты эмитента бумаг со строкой — не чаще раза в час на ленту
    ist = MJ._read_json(data_dir / STATE, {})
    ist = ist if isinstance(ist, dict) and ist.get("day") == t_iso else {"day": t_iso, "sent": {}, "market": None, "feed_at": {}}
    ist.setdefault("feed_at", {})
    st = MJ._read_json(data_dir / MJ.STATE, {})
    st = st if isinstance(st, dict) else {}
    fetcher = MJ.IF.Fetcher(getter=getter, max_pages=FEED_MAX_PAGES, pause=MJ.FEED_PAUSE_SEC,
                            sleep=sleep or (lambda s: None), gate=gate)
    fetched, errs = {}, []
    feeds_on = cfg.get("feeds", True) is not False     # «Настройки → Монитор»: ленты эмитента выключены — без загрузок
    for k in (sorted(hits) if feeds_on else []):
        e = ix.get(k) or {}
        fid, src, code = e.get("file"), e.get("source"), e.get("code")
        if not fid or not src or not code or fid in fetched or e.get("feed") in ("no_id", "unknown_id"):
            continue
        try:
            last = datetime.fromisoformat(ist["feed_at"].get(fid))
        except (TypeError, ValueError):
            last = None
        if last is not None and now - last < timedelta(minutes=FEED_EVERY_MIN):
            continue
        fst = MJ.feed_state(st, fid)
        ist["feed_at"][fid] = jobs.now_iso(now)
        try:
            ents = MJ.fetch_feed(fetcher, src, code, fst, today)
        except MJ.IF.LimitReached:
            break
        except (MJ.IF.FeedError, ValueError) as ex:
            errs.append(f"{fid}: {ex}"[:200])
            continue
        fst["checked_at"] = jobs.now_iso(now)
        keys = [x for x, v in ix.items() if isinstance(v, dict) and v.get("file") == fid]
        meta = {"key": fid, "name": (recs.get(fid) or {}).get("name") or (ix.get(fid) or {}).get("name") or e.get("name") or k,
                "class": (ix.get(fid) or e).get("class")}
        try:
            fetched[fid] = MJ.store_feed(data_dir, meta, src, code, ents, now, save, "intraday", keys=keys)
        except Exception as ex:  # noqa: BLE001 — запись ленты не роняет шаг
            errs.append(f"{fid}: {type(ex).__name__}: {ex}"[:200])
            continue
        for x in keys:
            ix[x].update(feed="ok", fetched_at=fetched[fid]["fetched_at"], n=len(fetched[fid]["entries"]))
    if fetched:
        MJ._write_json(data_dir / MJ.STATE, st)

    # окно новостей: бумаги, у которых поменялись поводы, и бумаги перечитанных лент
    fds = {}
    for r in recs.values():
        fid = r.get("group")
        if fid and fid not in fds:
            fds[fid] = fetched.get(fid) or MJ.cached_feed(data_dir, fid)
    out = []
    for k, r in recs.items():
        if not r.get("signals"):
            continue
        if k in touched or r.get("group") in fetched:
            MJ.attach_news(r, fds.get(r.get("group")) if r.get("group") else None, now, off=not feeds_on)
            if r.get("group") in fetched:
                r["feed"] = "ok"
        out.append(r)
    doc["securities"] = out
    names = {g: b.get("name") for g, b in (doc.get("issuers") or {}).items() if isinstance(b, dict)}
    for r in out:
        if r.get("group"):
            names.setdefault(r["group"], (ix.get(r["group"]) or {}).get("name") or r.get("name"))
    doc["issuers"] = MJ.issuer_blocks(out, fds, names, now, off=not feeds_on)
    doc["intraday"] = {"at": jobs.now_iso(now), "rows": len(hits), "own_moves": len(owns),
                       "market": {"pct": str(_q(mk)) if mk is not None else None, "moved": mk_moved, "source": mk_src,
                                  "stocks": sum(1 for m in mv if m["class"] == "stock"), "threshold_pct": str(MARKET_PCT)}}
    if errs:
        doc["intraday"]["errors"] = errs[:5]
    wrote = False
    if _strip(doc) != before:
        MJ.save_signals(data_dir, doc, save)
        wrote = True

    # push
    events = []
    sent = ist.setdefault("sent", {})
    # сведения без команд — на «Сегодня» (решение владельца): одна бумага — сразу её карточка на «Новостях»,
    # несколько бумаг или рынок — блок «Сигналы монитора»
    url = f"{VIEWER}#tab=today&to=today-monitor"
    picked = []
    if cfg.get("push_jump", True):
        for k, (m, sig) in sorted(hits.items()):
            push = cfg["push_pct"].get(m["class"], MJ.PRICE_MOVE_DEFAULT)
            if abs(m["pct"]) < push:
                continue
            if _with_market(sig) and mk_moved and cfg.get("push_market", True):
                continue                                        # в сводном по рынку
            prev = _dec(abs(Decimal(sent[k]))) if sent.get(k) else None
            if prev is not None and abs(m["pct"]) < 2 * prev:
                continue
            sent[k] = str(_q(m["pct"]))
            picked.append((k, m, sig))
    if len(picked) == 1:
        k, m, sig = picked[0]
        q = _q(m["pct"])
        body = f"к закрытию {MJ._dm(m['prev_date'])}" + (f" · {_hm(m['at'])}" if _hm(m["at"]) else "")
        if sig.get("series"):
            body += " · " + MJ.series_text(sig["series"])
        events.append({"key": f"{KIND}:{k}:{t_iso}:{q}", "title": f"{m['name'][:24]} {MJ._pct_text(q)} %", "body": body,
                       "url": f"{VIEWER}#tab=today&card={k}&sub=news", "kind": KIND,
                       "line": f"{m['name'][:24]} {MJ._pct_text(q)} %"})
    elif picked:
        n = len(picked)
        picked.sort(key=lambda x: -abs(x[1]["pct"]))
        parts = [f"{k} {MJ._pct_text(_q(m['pct']))} %" for k, m, _ in picked]
        events.append({"key": f"{KIND}:many:{t_iso}:" + ",".join(f"{k}={sent[k]}" for k, _, _ in picked), "kind": KIND,
                       "url": url, "title": f"{n} {MJ._plural(n, 'бумага', 'бумаги', 'бумаг')}: скачок цены",
                       "body": ", ".join(parts[:3]) + (f" и ещё {n - 3}" if n > 3 else ""),
                       "line": f"скачок цены — {n} бумаг"})
    if mk_moved and cfg.get("push_market", True):
        aff = [m for k, (m, sig) in hits.items() if _with_market(sig)]
        prev = _dec(abs(Decimal(ist["market"]))) if ist.get("market") else None
        if aff and (prev is None or abs(mk) >= 2 * prev):
            q = _q(mk)
            ist["market"] = str(q)
            n = len(aff)
            names_s = ", ".join(m["name"][:20] for m in sorted(aff, key=lambda m: -abs(m["pct"]))[:2])
            events.append({"key": f"{KIND}:market:{t_iso}:{q}", "kind": KIND, "url": url,
                           "title": f"Рынок {MJ._pct_text(q)} %",
                           "body": f"задето {n} {MJ._plural(n, 'бумага', 'бумаги', 'бумаг')}: {names_s}"
                                   + (f" и ещё {n - 2}" if n > 2 else ""),
                           "line": f"рынок {MJ._pct_text(q)} %, задето {n}"})
    MJ._write_json(data_dir / STATE, ist)
    summ = {"status": "partial" if errs else "ok", "with_price": len(mv), "rows": len(hits), "own_moves": len(owns),
            "market_pct": str(_q(mk)) if mk is not None else None, "market_moved": mk_moved, "market_source": mk_src,
            "feeds": len(fetched),
            "pages": fetcher.requests, "pushes": len(events), "wrote": wrote,
            "feed_ids": sorted(fetched)}         # перечитанные ленты — для прохода 2 (разметка их новых заголовков)
    if errs:
        summ["error"] = "; ".join(errs[:3])
    return events, summ
