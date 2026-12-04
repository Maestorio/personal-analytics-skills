"""Лента на эмитента, а не на бумагу (решение владельца): какая лента у держимой бумаги и какие бумаги её делят.

Привязка «бумага → лента», по старшинству:
  1. ручная таблица `Portfolio/monitor/issuer-ids.json` {ключ бумаги: код smartlab.news} (пишет только hub-api из
     «Настройки → Монитор»; нужна дочерним выпускам — «Компания А Капитал» → AAAA: у них другой эмитент в ISS);
  2. автоматически: акция — свой тикер, привилегированная при держимой обыкновенной того же эмитента — тикер
     обыкновенной (issuer_feed.share_keys); облигация — по коду эмитента MOEX ISS: эмитент выпуска
     (`/iss/securities.json?q=<ISIN>` → emitent_id, emitent_inn) и акция того же эмитента на доске TQBR
     (`/iss/securities.json?q=<ИНН>&group_by=group&group_by_filter=stock_shares` → строки с тем же emitent_id и
     primary_boardid TQBR; обыкновенная первой) — облигация берёт ленту smartlab.news по тикеру этой акции;
  3. иначе как раньше: облигация — форум эмитента smart-lab.ru по странице выпуска (несколько облигаций одного эмитента
     без акции — одна лента по ISIN первого выпуска); государственная — ленты нет; фонд — только из таблицы.
Код автоматической привязки, который smartlab.news не знает (монитор запомнил unknown), не берётся — облигация идёт на
форум. В `/iss/securities/<secid>.json?iss.only=description` (его читает security_types.py скилла) кода эмитента нет —
поэтому поиск ISS; справочник типов `Portfolio/security-types.json` эмитента не несёт.

Кэш ответов ISS — в томе данных hub-notify `DATA/monitor-issuers.json`: эмитент выпуска и акции эмитента — раз в
ISS_TTL_DAYS дней, неудача — повтор через ISS_RETRY_DAYS; за один запуск не больше ISS_MAX_PER_RUN запросов с паузой
ISS_PAUSE_SEC (остальное — в следующий запуск). Запросы к ISS — через ru_trust.urlopen (корень Минцифры). Кнопка
«Обновить новости» ISS не спрашивает — берёт кэш.

Код ленты (fid) — имя файла `Portfolio/monitor/feeds/<fid>.json`: у smartlab.news — код (у акции = тикер), у форума —
ISIN. Поэтому файлы, записанные до перехода на ленту эмитента (ключ бумаги = тикер = код, у облигации = ISIN), читаются
без миграции. Только stdlib.
"""
import json
import re
import time
from datetime import timedelta

ISS_SEARCH = "https://iss.moex.com/iss/securities.json?q={q}&iss.meta=off&iss.only=securities"
ISS_SHARES = ("https://iss.moex.com/iss/securities.json?q={q}&group_by=group&group_by_filter=stock_shares"
              "&iss.meta=off&iss.only=securities")
CACHE = "monitor-issuers.json"
ISS_TTL_DAYS = 30
ISS_RETRY_DAYS = 1
ISS_MAX_PER_RUN = 30
ISS_PAUSE_SEC = 0.3
SHARE_BOARD = "TQBR"
INN_RE = re.compile(r"^\d{10,12}$")
_LEGAL = re.compile(r"^(публичное|непубличное|открытое|закрытое)?\s*(акционерное общество|общество с ограниченной "
                    r"ответственностью)\s*", re.I)


def _rows(text):
    """Ответ ISS securities.json → [dict] (ValueError — не та форма)."""
    doc = json.loads(text)
    b = doc.get("securities") if isinstance(doc, dict) else None
    if not isinstance(b, dict) or not isinstance(b.get("columns"), list) or not isinstance(b.get("data"), list):
        raise ValueError("ответ ISS без блока securities (columns/data)")
    cols = b["columns"]
    return [dict(zip(cols, r)) for r in b["data"] if isinstance(r, list)]


def parse_emitter(text, isin):
    """Поиск ISS по ISIN → {emitent_id, inn, title} выпуска или None (ISS бумагу не знает)."""
    for r in _rows(text):
        if r.get("isin") == isin or r.get("secid") == isin:
            eid = r.get("emitent_id")
            if not isinstance(eid, int) or isinstance(eid, bool):
                return None
            inn = str(r.get("emitent_inn") or "")
            return {"emitent_id": eid, "inn": inn if INN_RE.match(inn) else None, "title": r.get("emitent_title") or None}
    return None


def parse_shares(text, emitent_id):
    """Поиск ISS акций по ИНН → тикеры акций эмитента на TQBR: обыкновенные первыми, затем по тикеру."""
    out = []
    for r in _rows(text):
        if r.get("emitent_id") != emitent_id or r.get("primary_boardid") != SHARE_BOARD or r.get("is_traded") in (0, False):
            continue
        sid = r.get("secid")
        if isinstance(sid, str) and re.match(r"^[A-Z0-9]{1,8}$", sid):
            out.append((0 if r.get("type") == "common_share" else 1, sid))
    return [s for _, s in sorted(set(out))]


def clean_title(t):
    """«Публичное акционерное общество "Компания А"» → «Компания А» (для заголовка группы эмитента)."""
    s = _LEGAL.sub("", str(t or "")).strip()
    s = s.strip('"«»').strip()
    return s or (str(t).strip() if t else None)


def _fresh(ent, today):
    if not isinstance(ent, dict) or not ent.get("day"):
        return False
    try:
        from datetime import date
        d = date.fromisoformat(ent["day"][:10])
    except ValueError:
        return False
    ttl = ISS_RETRY_DAYS if ent.get("error") else ISS_TTL_DAYS
    return today - d < timedelta(days=ttl)


def refresh(bonds, cache, today, fetch, sleep=time.sleep, clock=time.monotonic, budget_end=None,
            max_req=ISS_MAX_PER_RUN):
    """Освежить кэш эмитентов по ISIN облигаций (без государственных и без ручной привязки) → число запросов.
    cache — {"bonds": {isin: {day, emitent_id, inn, title, error?}}, "emitters": {id: {day, shares, error?}}}; fetch(url)
    → текст ответа ISS (сеть подменяется). Неудача — запись с error (повтор через ISS_RETRY_DAYS)."""
    cb, ce = cache.setdefault("bonds", {}), cache.setdefault("emitters", {})
    n, t_iso = 0, today.isoformat()

    def get(url):
        nonlocal n
        if n:
            sleep(ISS_PAUSE_SEC)
        n += 1
        return fetch(url)

    for isin in bonds:
        if n >= max_req or (budget_end is not None and clock() > budget_end):
            break
        if _fresh(cb.get(isin), today):
            continue
        try:
            info = parse_emitter(get(ISS_SEARCH.format(q=isin)), isin)
            cb[isin] = dict(info or {"emitent_id": None}, day=t_iso)
        except Exception as e:  # noqa: BLE001 — сеть, HTTP, разбор: повтор завтра
            cb[isin] = {"day": t_iso, "error": f"{type(e).__name__}: {e}"[:200]}
    for isin in bonds:
        ent = cb.get(isin) or {}
        eid, inn = ent.get("emitent_id"), ent.get("inn")
        if not eid or not inn or _fresh(ce.get(str(eid)), today):
            continue
        if n >= max_req or (budget_end is not None and clock() > budget_end):
            break
        try:
            ce[str(eid)] = {"day": t_iso, "shares": parse_shares(get(ISS_SHARES.format(q=inn)), eid)}
        except Exception as e:  # noqa: BLE001
            ce[str(eid)] = {"day": t_iso, "error": f"{type(e).__name__}: {e}"[:200]}
    return n


def resolve(hs, ids, ofz, cache, unknown=(), news_src="smartlab.news", forum_src="smart-lab.ru", code_re=None,
            isin_re=None):
    """Держимые бумаги → {ключ: {fid, src, code, how, issuer, issuer_name}} (нет ленты — бумаги в ответе нет).
    how: manual — таблица, auto — акция эмитента (свой тикер, обыкновенная вместо привилегированной, акция эмитента
    облигации по ISS), forum — форум выпуска. unknown — коды smartlab.news, которые сайт не знает: автоматическая привязка
    такой код не берёт. issuer — код эмитента ISS (или тикер акции), по нему группа на «Действиях» совпадает с fid."""
    cb, ce = (cache or {}).get("bonds") or {}, (cache or {}).get("emitters") or {}
    held_stock = {h["key"]: h for h in hs if h["class"] == "stock"}
    out = {}
    for h in sorted(hs, key=lambda x: 0 if x["class"] == "stock" else 1):   # акции первыми: облигация берёт их код
        k = h["key"]
        code = ids.get(k)
        if code:
            out[k] = {"fid": code, "src": news_src, "code": code, "how": "manual"}
            continue
        if h["class"] == "stock" and code_re.match(k):
            pair = [x for x in _share_keys(k) if x in held_stock]
            c = pair[-1] if len(pair) > 1 else k          # AAAAP при держимой AAAA → лента AAAA
            out[k] = {"fid": c, "src": news_src, "code": c, "how": "auto" if c != k else "own"}
            continue
        if h["class"] != "bond" or not h.get("isin") or not isin_re.match(h["isin"]) or h["isin"] in ofz:
            continue
        ent = cb.get(h["isin"]) or {}
        shares = [s for s in ((ce.get(str(ent.get("emitent_id"))) or {}).get("shares") or [])
                  if code_re.match(s) and s not in unknown]
        held_sh = [s for s in shares if s in held_stock]
        if shares:
            c = (held_sh or shares)[0]
            c = out.get(c, {}).get("code", c) if c in held_stock else c
            out[k] = {"fid": c, "src": news_src, "code": c, "how": "auto", "issuer_name": clean_title(ent.get("title"))}
            continue
        out[k] = {"fid": h["isin"], "src": forum_src, "code": h["isin"], "how": "forum",
                  "emitent_id": ent.get("emitent_id"), "issuer_name": clean_title(ent.get("title"))}
    # несколько облигаций одного эмитента без акции — одна лента форума: ISIN первого выпуска по порядку
    lead = {}
    for k in sorted(out):
        v = out[k]
        if v["how"] == "forum" and v.get("emitent_id"):
            lead.setdefault(v["emitent_id"], v["code"])
    for v in out.values():
        if v["how"] == "forum" and v.get("emitent_id") in lead:
            v["fid"] = v["code"] = lead[v["emitent_id"]]
    return out


def _share_keys(t):
    """Тикер акции → [тикер, тикер обыкновенной] у привилегированной (5 знаков на P), как issuer_feed.share_keys."""
    t = t.upper()
    return [t, t[:-1]] if len(t) == 5 and t.endswith("P") else [t]
