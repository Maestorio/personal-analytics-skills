#!/usr/bin/env python3
"""Эталонная модель «Сейчас» от плана акций (docs/investment/plan-book-spec.md, редакция 5) — независимо от движка.

Копия модели автора постановки `planbook4.rule4` (ред. 4) с правилами ред. 5, записанными самым простым кодом:
  А2 срез по лимиту и порог «лимит + 1 %» — от max(книга после сделок, P); пометка «выше лимита» — по той же базе;
  А3 срез перевеса ≤ перевес класса X + max(0, докупки − C); «привести к плану» при плане 0 — «продать» (вся позиция);
  А5 докупка и обычный срез меньше max(лот, 0,25 × коридор в рублях) не выдаются — «ждёт: мелочь»; второй проход
     мелочь не плодит;
  Б1 срез по лимиту пересчитывается кругом вместе с лимитом при докупке и полом класса (не больше 4 кругов);
  Б2 пол класса правит не-лимитную часть среза;
  Б5 пол класса работает и без конфига лимитов.
Сверх них (их нашёл перебор, постановка §2): второй проход берёт деньги по фактическим срезам после лотов (целые лоты с
допуском 1e-9 лота — как обе копии движка); потолок
круга — докупки ≤ C + срезы + лоты срезов и не выше плана класса; пол добирает снятую мелочь лотами у крупных срезов;
не сошлось за 4 круга — докупки групп выше лимита снимаются, ещё один круг.

ГРАНИЦА НЕЗАВИСИМОСТИ. Модель проверяет независимо от движка (своим кодом): деньги (делёж кеша, t и b, доли k и kt, А3),
лимит на эмитента (шаги 4, 7, 8, база А2), лоты, мелочь (А5), второй проход, круг до неподвижности (потолок, пол, Б1, Б2,
Б5), разметку «ждёт» по видам и пробный проход слова. НЕ проверяет независимо — берёт из движка: классификацию
(gate_aware_sizing.auto_cycle_flags — слова, блокировки, коридор, неразворот), гейт решений и условий (GateContext,
модули last_word / conditions_merge), кандидатов первой покупки (first_buy_candidates), чтение входов и plan_word.
Ошибку в них модель повторит; их закрывают сценарные тесты gate_aware (skills/ru-portfolio-advisor/tests/
test_gate_aware_sizing.py) и паритет Python ↔ JS. Не моделируются: бумага без цены или лота (Б9), строка с количеством 0
(Б8), отметки с мусорной датой (Б10) — они в AuditFixes теста сценариев. Данных владельца нет: только условные портфели.

Запуск: python3 tools/tests/fixtures/plan-book/reference_model.py — пересобирает model-scenarios.json рядом из сценариев
tools/tests/test_plan_book_scenarios.py (тест сценариев сверяет с ним обе копии движка).
"""
import copy
import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
sys.path.insert(0, str(REPO / "skills/ru-portfolio-advisor/scripts"))
sys.path.insert(0, str(REPO / "_shared-references"))
sys.dont_write_bytecode = True
import gate_aware_sizing as gas  # noqa: E402

EPS = 1e-6
ROUNDS = 4
PROC = ("ipo_gate", "add_cooldown", "liquidity_exit", "concentration_breach", "no_price", "no_reversal",
        "gate:new_position")


def gm(snap, cls):
    return next(r for r in snap["balance_summary"]["goals_matrix"] if r.get("Валюта") == "RUB" and r.get("Бумага") == cls)


def cash_split(rows, base, corr):
    """Свободный кеш (факт − план кеша) → классам ниже плана: вне коридора пропорционально недоборам, остаток — в коридоре."""
    kesh = next(r for r in rows if r["name"] == "Кеш")
    left = max(0.0, kesh["actual"] - kesh["plan"] / 100 * base)
    defs = [(r["name"], r["plan"] / 100 * base - r["actual"]) for r in rows if r["name"] != "Кеш"]
    defs = [(n, d) for n, d in defs if d > 0]
    share = {n: 0.0 for n, _ in defs}
    for outside in (True, False):
        grp = [(n, d) for n, d in defs if (d / base * 100 > corr) == outside]
        tot = sum(d for _, d in grp)
        if tot > 0 and left > 0:
            give = min(left, tot)
            for n, d in grp:
                share[n] += give * d / tot
            left -= give
    return share.get("Акции", 0.0)


def label(codes, d):
    """«Ждёт» закрытой бумаги: сомнение / нет мнения / не размечено (§3.1)."""
    d = d or {}
    hr = d.get("hold_reason")
    if d.get("verdict") in ("TRIM", "SELL") or hr == "business_doubt" or any(c.startswith("gate:reviewed_reduce") for c in codes):
        return "doubt"
    if hr in ("expensive", "await_report", "await_review") or all(c.startswith(PROC) for c in codes):
        return "no_view"
    if hr is None and d.get("memo_id"):
        st = (d.get("axes") or {}).get("state")
        if st == "ok":
            return "no_view"
        if st is not None:
            return "doubt"
    return "unlabeled"


def rule5(I, snap, corridor_pct=1.0, done=None, word_trial=True):
    """I = {gi, cond, today, limits}; done = {T: ₽} — отметки «сделал» после снапшота."""
    nav = snap["balance_summary"]["total_current_rub_excl_iis"]
    base = nav
    P = gm(snap, "Акция")["Доля план"] * base
    c_rub = corridor_pct / 100 * P
    cands = gas.first_buy_candidates(snap, None)
    if cands:
        snap = copy.deepcopy(snap)
        snap["holdings"] += cands
        for c in cands:
            snap["ref_actual"]["per_ticker"][c["ticker"]]["real_share_pct"] = 0.0
    hold = [h for h in gas.active_stock_holdings(snap) if h.get("account", "main") == "main"]
    cur, lot = {}, {}
    for h in hold:
        cur[h["ticker"]] = cur.get(h["ticker"], 0.0) + float(h.get("value_rub") or 0)
        lot[h["ticker"]] = float(h.get("current_price") or 0) * float(h.get("lot_size") or 1) or 1.0
    done = done or {}
    for t, v in done.items():
        cur[t] = cur.get(t, 0.0) + v
    book = sum(cur.values())
    pt = snap["ref_actual"]["per_ticker"]
    shown = {t: gas._plan_word(pt.get(t) or {}) for t in cur}
    plan = {t: (pt.get(t) or {}).get("planned_share_pct") for t in cur}
    word = {t: "SELL" if shown[t] == "BALANCE" and plan[t] == 0 else shown[t] for t in cur}       # А3: план 0 — «продать»
    tgt = {t: 0.0 if word[t] == "SELL" else (plan[t] or 0) / 100 * P for t in cur}
    mt = {t: max(lot[t], 0.25 * c_rub) for t in cur}                                               # А5
    s_f = copy.deepcopy(snap)
    for t in cur:
        if word[t] == "SELL":
            s_f["ref_actual"]["per_ticker"][t]["user_plan"] = "SELL"
    ctx = gas.GateContext(snap, I["gi"], I.get("cond"), I["today"], "on", None, zero_held=True)
    shares = {t: v / P * 100 for t, v in cur.items()}
    open_w, trim_w, notes, _ = gas.auto_cycle_flags(s_f, I["gi"], I.get("cond"), corridor_pct, I["today"], "on",
                                                     shares=shares, ctx=ctx, holdings=hold)
    L = I.get("limits")
    if L:
        gof = {m: g for g, ms in (L.get("issuer_groups") or {}).items() for m in ms}
        exc = {e["issuer"]: e["limit_pct"] for e in (L.get("issuer_exceptions") or {}).values()
               if str(e["review_date"]) >= str(I["today"])}
        grp = lambda t: gof.get(t, t)  # noqa: E731
        lim = lambda g: exc.get(g, L.get("default_issuer_limit_pct", 15.0)) / 100  # noqa: E731
    groups = sorted({grp(t) for t in cur}) if L else []

    def gsum(g, tr):
        return sum(cur[m] + tr.get(m, 0.0) for m in cur if grp(m) == g)

    # 1 «продать», 2 кандидаты
    sale = {t: -cur[t] for t in trim_w if word[t] == "SELL" and t not in done and cur[t] > 0}
    book_as = book + sum(sale.values())
    need = {t: tgt[t] - cur[t] for t in open_w if t not in done and tgt[t] - cur[t] > max(c_rub, lot[t])}
    over = {t: cur[t] - tgt[t] for t in trim_w if word[t] != "SELL" and t not in done and cur[t] - tgt[t] > max(c_rub, lot[t])}
    # 3 деньги
    rows = [{"name": "Акции", "plan": P / base * 100, "actual": book_as},
            {"name": "Кеш", "plan": gm(snap, "Кеш")["Доля план"] * 100,
             "actual": gm(snap, "Кеш")["Сейчас"] - sum(sale.values()) - sum(done.values())},
            {"name": "Облигация", "plan": 100 - P / base * 100 - gm(snap, "Кеш")["Доля план"] * 100,
             "actual": sum(float(r.get("Сейчас") or 0) for r in snap["balance_summary"]["goals_matrix"] if r.get("Бумага") == "Облигация")}]
    C = cash_split(rows, base, corridor_pct)
    N, T, X = sum(need.values()), sum(over.values()), max(0.0, book_as - P)
    t_ = min(T, X + max(0.0, N - C))
    b_ = min(N, C + t_, max(0.0, P - book_as) + t_)
    t_ = min(t_, b_ + X)
    k = b_ / N if N > EPS else 1.0
    kt = t_ / T if T > EPS else 1.0
    buy = {t: v * k for t, v in need.items()}
    trim = {t: v * kt for t, v in over.items()}          # обычные срезы — положительные рубли
    cut = {}
    if L:                                                 # 4 лимит на докупку — от книги после сделок, одной формулой
        for g in groups:
            bg = sum(v for t, v in buy.items() if grp(t) == g)
            if bg <= 0 or lim(g) >= 1:
                continue
            bk = book_as - t_ + sum(buy.values())
            gv = gsum(g, {t: sale.get(t, 0.0) - trim.get(t, 0.0) + buy.get(t, 0.0) for t in cur})
            room = lim(g) / (1 - lim(g)) * (bk - gv) - (gv - bg)
            f = max(0.0, min(1.0, room / bg))
            for t in buy:
                if grp(t) == g and f < 1 - 1e-12:
                    cut[t] = buy[t] * (1 - f)
                    buy[t] *= f
    # 5 лоты: докупка вниз, срез вверх (≤ позиции); мелочь
    buy = {t: math.floor(v / lot[t] + 1e-9) * lot[t] for t, v in buy.items()}
    trim = {t: min(math.ceil(v / lot[t] - 1e-9) * lot[t], cur[t]) for t, v in trim.items()}
    small = set()
    for d in (buy, trim):
        for t, v in list(d.items()):
            if 0 < v < mt[t] - EPS:
                small.add(t)
                d[t] = 0.0
    # 6 второй проход: деньги — b с поправкой на фактические срезы; без мелочи
    left = max(0.0, b_ + sum(trim.values()) - t_) - sum(buy.values())
    for t in sorted(need, key=lambda u: -(need[u] - buy[u])):
        n = int(math.floor(max(0.0, min(left, need[t] - buy[t])) / lot[t] + 1e-9))
        if n > 0 and not cut.get(t) and buy[t] + n * lot[t] >= mt[t] - EPS:
            buy[t] += n * lot[t]
            left -= n * lot[t]
            small.discard(t)

    def total(ltr):
        return {t: sale.get(t, 0.0) + buy.get(t, 0.0) - trim.get(t, 0.0) - ltr.get(t, 0.0) for t in cur}

    def limit_trims():                                    # 7 (А2): база max(книга после сделок, P)
        ltr = {}
        for g in groups:
            if lim(g) >= 1:
                continue
            tr = total(ltr)
            bk = book + sum(tr.values())
            gv = gsum(g, tr)
            if bk <= 0 or gv <= (lim(g) + 0.01) * max(bk, P):
                continue
            cutters = [m for m in cur if grp(m) == g and word[m] in ("BALANCE", "SELL") and buy.get(m, 0) <= 0
                       and cur[m] + tr[m] > 0]
            cv = sum(cur[m] + tr[m] for m in cutters)
            if cv <= 0:
                continue
            x = (gv - lim(g) * bk) / (1 - lim(g))
            if bk - x < P:
                x = gv - lim(g) * P
            x = min(cv, max(0.0, x))
            for m in cutters:
                v = min(math.ceil(x * (cur[m] + tr[m]) / cv / lot[m] - 1e-9) * lot[m], cur[m] + tr[m])
                if v > 0:
                    ltr[m] = v
        return ltr

    def one_round(ltr):
        old = (dict(buy), dict(trim), dict(ltr))
        ltr.clear()
        if L:
            ltr.update(limit_trims())
            for g in groups:                              # 8 лимит последним — на докупки, от книги после всех сделок
                bg = sum(v for t, v in buy.items() if grp(t) == g and v > 0)
                tr = total(ltr)
                bk = book + sum(tr.values())
                gv = gsum(g, tr)
                if bg > 0 and lim(g) < 1 and gv > lim(g) * bk + EPS:
                    x = min(bg, (gv - lim(g) * bk) / (1 - lim(g)))
                    for t in list(buy):
                        if grp(t) == g and buy[t] > 0:
                            q = math.floor(buy[t] * (1 - x / bg) / lot[t] + 1e-9) * lot[t]
                            cut[t] = cut.get(t, 0.0) + buy[t] - q
                            buy[t] = q
        vs = sum(trim.values()) + sum(ltr.values())       # потолок: докупки ≤ C + срезы + лоты срезов, ≤ план класса
        cap = min(C + vs + sum(lot[t] for t, v in trim.items() if v > 0), max(0.0, P - book_as) + vs)
        bs = sum(buy.values())
        if bs > cap + EPS:
            for t in buy:
                buy[t] = math.floor(buy[t] * cap / bs / lot[t] + 1e-9) * lot[t]
        for t in buy:
            if 0 < buy[t] < mt[t] - EPS:
                small.add(t)
                buy[t] = 0.0
        bs = sum(buy.values())                            # пол класса (А3, Б2): обычные срезы ≤ X + max(0, докупки − C)
        vt = sum(trim.values())
        allow = X + max(0.0, bs - C)
        if vt > allow + sum(max(lot[t], mt[t]) for t, v in trim.items() if v > 0) + EPS:
            prev = {t: v for t, v in trim.items() if v > 0}
            for t, v in prev.items():
                trim[t] = min(math.ceil(v * allow / vt / lot[t] - 1e-9) * lot[t], v)
                if trim[t] < mt[t] - EPS:
                    trim[t] = 0.0
            for t in sorted(prev, key=lambda u: (-prev[u], u)):
                short = min(allow, vt) - sum(trim.values())
                if short <= EPS:
                    break
                trim[t] = min(max(trim[t] + math.ceil(short / lot[t] - 1e-9) * lot[t],
                                  math.ceil(mt[t] / lot[t] - 1e-9) * lot[t]), prev[t])
        for t in trim:
            if 0 < trim[t] < mt[t] - EPS:
                small.add(t)
                trim[t] = 0.0
        return (buy, trim, ltr) != old

    ltr = {}
    several = False
    for _ in range(ROUNDS):
        if not one_round(ltr):
            break
    else:
        b0, t0, l0, c0, s0 = dict(buy), dict(trim), dict(ltr), dict(cut), set(small)
        several = one_round(ltr)
        buy.clear(); buy.update(b0); trim.clear(); trim.update(t0)  # noqa: E702
        ltr = l0
        cut.clear(); cut.update(c0); small.clear(); small.update(s0)  # noqa: E702
        if several and L:
            tr = total(ltr)
            bk = book + sum(tr.values())
            for g in groups:
                if lim(g) < 1 and any(buy.get(t, 0) > 0 for t in buy if grp(t) == g) and gsum(g, tr) > lim(g) * bk + EPS:
                    for t in buy:
                        if grp(t) == g and buy[t] > 0:
                            cut[t] = cut.get(t, 0.0) + buy[t]
                            buy[t] = 0.0
            one_round(ltr)
    trade = {t: v for t, v in total(ltr).items() if abs(v) > 0.5}
    after = {t: cur[t] + trade.get(t, 0.0) for t in cur}
    A = sum(after.values())
    above, above_base = {}, "book"
    if L:
        bk = A
        bse = max(bk, P)
        above_base = "plan" if P > bk else "book"
        for g in groups:
            ms = [m for m in cur if grp(m) == g]
            gv = sum(after[m] for m in ms)
            if lim(g) < 1 and gv > lim(g) * bse + max(lot[m] for m in ms):
                above.update({m: (gv / bse - lim(g)) * 100 for m in ms})
    # «ждёт» по видам
    last = {}
    for d in I["gi"].get("decisions") or []:
        if d["key"] not in last or str(d["recorded_at"]) > str(last[d["key"]]["recorded_at"]):
            last[d["key"]] = d
    gap = {k_: 0.0 for k_ in ("doubt", "no_view", "unlabeled", "word", "corridor", "lots", "small", "unfunded", "limit",
                              "class_on_plan", "marked", "over", "over_100")}
    word_list, fund_nv = [], 0.0
    for t in cur:
        w = tgt[t] - after[t]
        if plan[t] is None and word[t] != "SELL":
            gap["over"] += max(0.0, after[t])
            continue
        if w < 0:
            gap["over"] += -w
            continue
        if w <= 0.5:
            gap["corridor"] += w
            continue
        n_ = notes.get(t) or {}
        codes = [c for c in str(n_.get("reason") or "").split("; ") if c]
        if t in done:
            r = "marked"
        elif t in ltr or cut.get(t, 0) > 0.5 or (t in above and t not in need):
            r = "limit"
        elif t in need:
            if t in small and buy.get(t, 0) <= 0:
                r = "small"
            elif w < lot[t] + 0.5 or k >= 1 - EPS:
                r = "lots"
            else:
                r = "unfunded" if C < max(0.0, P - book_as) - EPS else "class_on_plan"
        elif n_.get("category") == "blocked" or (codes and not codes[0].startswith(("user_plan", "below_hysteresis"))):
            r = label(codes, last.get(t))
            if r == "no_view" and word[t] in ("BALANCE", "BUY"):
                fund_nv += w
        elif word[t] in ("KEEP", "SELL") and w > max(c_rub, lot[t]):
            r = "word"
            word_list.append(t)
        else:
            r = "corridor"
        gap[r] += w
    sw = sum((pt.get(t) or {}).get("planned_share_pct") or 0 for t in cur if word[t] != "SELL")
    unalloc = (1 - sw / 100) * P
    if unalloc < 0:
        gap["over_100"] = -unalloc
    res = dict(P=P, C=C, k=k, A=A, trade=trade, gap=gap, unalloc=unalloc, fund=fund_nv + max(0.0, unalloc),
               above=above, above_base=above_base, limtrim=ltr, several=several, word={})
    if word_trial and word_list:                          # А1: пробный проход со словом «привести к плану»
        s2 = copy.deepcopy(snap)
        for t in word_list:
            s2["ref_actual"]["per_ticker"][t]["user_plan"] = "BALANCE"
        r2 = rule5(I, s2, corridor_pct, done, False)
        res["word"] = {t: r2["trade"].get(t, 0.0) for t in word_list}
    return res


# ─────────── пересборка model-scenarios.json из сценариев теста ───────────
def _pack(r, with_limits):
    out = {"P": round(r["P"], 2), "C": round(r["C"], 2), "k": round(r["k"], 6), "A": round(r["A"], 2),
           "trade": {t: round(v, 2) for t, v in sorted(r["trade"].items())},
           "gap": {k_: round(v, 2) for k_, v in r["gap"].items() if abs(v) > 0.5},
           "unalloc": round(r["unalloc"], 2), "fund": round(r["fund"], 2),
           "word": {t: round(v, 2) for t, v in sorted(r["word"].items())}}
    if with_limits:
        out.update(above={t: round(v, 4) for t, v in sorted(r["above"].items())},
                   trims={t: round(v, 2) for t, v in sorted(r["limtrim"].items())}, above_base=r["above_base"])
    return out


def main():
    sys.path.insert(0, str(REPO / "tools/tests"))
    import test_plan_book_scenarios as S
    out = {"_note": "Числа эталонной модели reference_model.rule5 (редакция 5 постановки docs/investment/plan-book-spec.md "
                    "§5.1), условные примеры в рублях; генератор — reference_model.py рядом (запуск без аргументов). Поля: "
                    "trade — сделки по бумагам, k — доля денег на докупки, gap — «ждёт» по видам, unalloc — доля плана без "
                    "бумаг, fund — цель фонда, word — сумма признака «слово плана закрывает докупку» (пробный проход со словом «привести к плану»), "
                    "above/trims/above_base — лимит (пометка, срез по лимиту, база пометки: book | plan)."}

    def I_of(g, lim):
        return {"gi": g, "today": S.TODAY, "limits": lim}

    def exe(s, r):
        return S.execute(s, {"rows": [{"ticker": t, "delta_rub": v, "price": 1000.0} for t, v in r["trade"].items()]})

    for name, (s, g, lim) in S.SCEN.items():
        r = rule5(I_of(g, lim), s)
        out[name] = _pack(r, lim is not None)
        out[name]["repeat"] = {t: round(v, 2) for t, v in rule5(I_of(g, lim), exe(s, r))["trade"].items()}
    s0, g, _ = S.SCEN["о"]
    s1 = exe(s0, rule5(I_of(g, None), s0))
    S._gm(s1, "Кеш")["Сейчас"] += 300_000
    s1["balance_summary"]["total_current_rub_excl_iis"] += 300_000
    s1 = S.recompute(s1)
    out["о+300"] = _pack(rule5(I_of(g, None), s1), False)
    for nm0 in ("а", "и"):
        s0, g, _ = S.SCEN[nm0 if nm0 == "а" else "м —"]
        done = exe(s0, rule5(I_of(g, None), s0))
        for amt in (1e6, 2e6, 3e6):
            out[f"п −{int(amt / 1000)} после {nm0}"] = _pack(rule5(I_of(g, None), S.withdraw(done, amt)), False)
    s0, g, _ = S.SCEN["м —"]
    s = exe(s0, rule5(I_of(g, None), s0))
    seq = []
    for m in (1.03, 1 / 1.03, 0.99, 1.015, 1.03):
        for h in s["holdings"]:
            if h["ticker"] == "A":
                h["value_rub"] *= m
                s["balance_summary"]["total_current_rub_excl_iis"] += h["value_rub"] * (1 - 1 / m)
        S.recompute(s)
        r = rule5(I_of(g, None), s)
        seq.append({t: round(v, 2) for t, v in sorted(r["trade"].items())})
        s = exe(s, r)
    out["х"] = {"seq": seq}
    s0, g, _ = S.SCEN["а"]
    out["с без отметки"] = _pack(rule5(I_of(g, None), s0), False)
    out["с с отметкой"] = _pack(rule5(I_of(g, None), s0, done={"A": 400_000.0}), False)
    (HERE / "model-scenarios.json").write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("записано:", HERE / "model-scenarios.json", len(out) - 1, "строк")


if __name__ == "__main__":
    main()
