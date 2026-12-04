#!/usr/bin/env python3
"""Перебор свойств режима «фонд» (docs/investment/plan-book-stage2-spec.md §5.2, движок 2.1.0, решение 12 — вариант «б») —
постоянный тест, зёрна фиксированы, обе копии движка (gate_aware_sizing.run_auto и rebalance-engine.js runAuto одним пакетом
node на набор).

Генератор (модель — tools/research/plan-book-stage2/fund_fuzz.py, здесь шире): 2–7 бумаг, слова «привести к плану» /
«докупать» / «ждать», 20 % бумаг под сомнением, 25 % без мнения, доли 80–100 %, кеш 0,1–2,5 млн; фонды списка SBMX (10 ₽,
лот 1), TMOS (6,5 ₽, лот 1), EQMX (150 ₽, лот 10), BCSR (10 ₽, лот 100) — каждый с вероятностью 0,3; фонд класса «Акции» не из
списка XOTH — 0,2; выбранный фонд — любой из списка, цена из котировки или нет (фонда нет в портфеле — «цена не загружена»);
отметка фонда «сделал» на часть суммы (в том числе продажа больше, чем есть) — 0,15; облигации заметно ниже плана — 0,25.
Наборы: plain (без лимитов) и lim (группа GRP из двух бумаг с лимитом 20–45 %, остальные 35 %). На каждом портфеле: расчёт,
идеальное исполнение (отметка и сделки — в снапшот) и повтор, шум цен ±1 % после исполнения.
Строгие свойства (0 нарушений на каждом зерне):
  1 фонд после ≥ 0 и каждый фонд ≥ 0; 2 покупка фонда не поднимает класс с фондами выше P (1 ₽);
  3 нет продажи по своей воле, когда класс с фондами (A + прочие + F) не выше плана больше коридора;
  4 «в фонде после» ≤ фонд после; 5 продажа фонда — вверх до лота (или весь фонд), обязательная часть ≥ 0,5 ₽ или 0;
    need_part + over_part = продажа до округления (продажа ≥ min(части, F), ≤ части + лоты);
  6 кеш после ≥ min(кеш до, буфер) − лот акции, если фонд покупался (без отметок);
  7 повтор после исполнения — сделок акций и фонда нет там, где по правилу это обязано: другим классам кеш не идёт
    (other_classes_rub = 0), среза по лимиту и отметок нет.
Отчёт в stderr (не строго): повтор со сделкой фонда — доля портфелей, смена знака, медиана и максимум шага в % плана акций;
повтор акций у портфелей, где кеш идёт другим классам или был срез по лимиту; шум ±1 % — сделка фонда.
Python = JS по всему результату на всех расчётах. Нет node — тест ПАДАЕТ.
Запуск: python3 tools/tests/test_plan_book_fund_fuzz.py
"""
import copy
import random
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_plan_book_fund as F  # noqa: E402  — портфель, исполнение, обе копии, сравнение результата

SEEDS = (20261130, 777, 1)
SIZES = {"plain": 3000, "lim": 1500}
M = F.M
FUND = F.FUND


LIST = {"SBMX": (10.0, 1), "TMOS": (6.5, 1), "EQMX": (150.0, 10), "BCSR": (10.0, 100)}
OTHER = {"XOTH": (1000.0, 1)}


def gen(rng, kind):
    n = rng.randint(2, 7)
    names = "ABCDEFG"[:n]
    ws = [rng.uniform(1, 30) for _ in names]
    tot = sum(ws)
    cap = rng.choice([100, 100, 90, 80])
    ws = [round(w / tot * cap, 1) for w in ws]
    rows, doubt, nv = [], [], []
    for t, w in zip(names, ws):
        word = rng.choice(["BALANCE", "BALANCE", "BUY", "KEEP"])
        rows.append((t, round(rng.uniform(0, 2.0) * w / 100 * 4 * M, -3), w, word))
        r = rng.random()
        if r < 0.2:
            doubt.append(t)
        elif r < 0.45:
            nv.append(t)
    funds = {}
    for t in LIST:
        if rng.random() < 0.3:
            funds[t] = round(rng.uniform(0, 0.4) * 4 * M / 2, -3)
    if rng.random() < 0.2:
        funds["XOTH"] = round(rng.uniform(0, 0.3) * 4 * M / 2, -3)
    funds = {t: v for t, v in funds.items() if v > 0}
    px = {t: v[0] for t, v in {**LIST, **OTHER}.items()}
    lt = {t: v[1] for t, v in {**LIST, **OTHER}.items()}
    cash = round(rng.uniform(0.1, 2.5) * M, -3)
    bonds = round(rng.uniform(2.5, 4.0) * M, -3) if rng.random() < 0.25 else round(rng.uniform(4.5, 6.5) * M, -3)
    s = F.snap(rows, bonds, cash, funds, fund_price=px, fund_lot=lt)
    sel = rng.choice(sorted(LIST))
    fund = {"mode": "fund", "ticker": sel}
    quotes = None
    if sel in funds or rng.random() < 0.7:                    # не в портфеле и без котировки — «цена не загружена»
        quotes = {"schema": "quotes@1", "items": {t: {"price": p, "lot_size": l} for t, (p, l) in LIST.items()}}
    if rng.random() < 0.15:
        fund["marks"] = {sel: {"status": "done", "at": F.TODAY, "trade_rub": float(round(rng.uniform(-0.3, 0.3) * M, -3)), "lots": None}}
    lim = None
    if kind == "lim":
        lim = {"default_issuer_limit_pct": 35.0, "issuer_groups": {"GRP": [rows[0][0], rows[1][0]]},
               "issuer_exceptions": {"g": {"issuer": "GRP", "limit_pct": float(rng.choice([20, 30, 45])), "review_date": "2027-12-31"}}}
    return s, F.gi(doubt=doubt, no_view=nv), lim, fund, quotes


def cash_of(s):
    return F._gm(s, "Кеш")["Сейчас"]


def apply_marks(s, fund):
    """Отметка фонда — в снапшот (новый снапшот после исполнения): фонд += сумма (не меньше 0), кеш −= сумма."""
    s = copy.deepcopy(s)
    for t, m in (fund.get("marks") or {}).items():
        h = next((x for x in s["holdings"] if x["ticker"] == t and x["asset_type"] == "fund"), None)
        if h is None:
            p, lot = LIST[t]
            h = {"ticker": t, "asset_type": "fund", "value_rub": 0.0, "account": "main", "current_price": p, "lot_size": lot,
                 "current_price_source": "moex_iss", "qty": 0.0}
            s["holdings"].append(h)
        h["value_rub"] = max(0.0, h["value_rub"] + m["trade_rub"])
        h["qty"] = h["value_rub"] / h["current_price"]
        F._gm(s, "Кеш")["Сейчас"] -= m["trade_rub"]
    return F.renav(s)


def fuzz(kind, n, seed):
    rng = random.Random(seed)
    noise = random.Random(seed + 1)
    counts, parity, steps = {}, [], []
    cases = [gen(rng, kind) for _ in range(n)]

    def note(k):
        counts[k] = counts.get(k, 0) + 1

    def both(batch):
        js = F.run_js_batch([(i, s, g, fund, F.PF, lim, 1.0, q) for i, (s, g, lim, fund, q) in batch.items()])
        out = {}
        for i, (s, g, lim, fund, q) in batch.items():
            py = F.run_py(s, g, fund, F.PF, lim, 1.0, q)
            d = F.deep_diff(F.norm(py), js[i])
            if d:
                parity.append((i, d[:3]))
            out[i] = py
        return out

    r1 = both({f"a{i}": c for i, c in enumerate(cases)})
    rep, trades_n = {}, 0
    for i, (s, g, lim, fund, q) in enumerate(cases):
        r = r1[f"a{i}"]
        fd = r["fund"]
        P, c = r["class_plan_rub"], 0.01 * r["class_plan_rub"]
        A, held, ft, other = r["class_after_rub"], fd["held_rub"], fd["trade_rub"], fd["other_rub"]
        trades_n += bool(ft)
        if fd["after_rub"] < -1e-6 or any(v < -1e-6 for v in fd["held_by"].values()):
            note("1 фонд после < 0")
        if ft > 0 and r["class_after_with_funds_rub"] > P + 1:
            note("2 покупка фонда подняла класс выше плана")
        if ft < 0 and ((fd["over_part_rub"] or 0) > 0.005 or not fd["must_sell_rub"]) and A + other + held - P <= c + 1e-6:
            note("3 продажа по своей воле при классе не выше плана за коридор")
        if r["funding"].get("stock_wait_in_fund_rub", 0) > fd["after_rub"] + 0.01:
            note("4 «в фонде» больше фонда после")
        if fd["must_sell_rub"] and fd["must_sell_rub"] < 0.5:
            note("5 обязательная часть меньше 0,5 ₽")
        for x in fd["trades"]:
            if x["rub"] < 0 and x["price"] is not None:
                lot_rub = x["price"] * (LIST[x["ticker"]][1])
                k_ = -x["rub"] / lot_rub
                if abs(k_ - round(k_)) > 1e-6 and abs(-x["rub"] - fd["held_by"].get(x["ticker"], 0)) > 0.01:
                    note("5 продажа фонда не кратна лоту")
        if ft < 0:
            parts = (fd["need_part_rub"] or 0) + (fd["over_part_rub"] or 0)
            mx = sum(x["price"] * LIST[x["ticker"]][1] if x["price"] is not None else 1.0 for x in fd["trades"])
            if -ft < min(parts, held) - 0.02 or -ft > parts + mx + 0.02:
                note("5 части продажи не сходятся с продажей")
        K = cash_of(s)
        buf = 0.05 * s["balance_summary"]["total_current_rub_excl_iis"]
        cash_after = K - sum(x["delta_rub"] for x in r["rows"] if x["delta_rub"]) - ft
        if not fund.get("marks") and cash_after < min(K, buf) - 1000 - 1:
            note("6 кеш после ниже min(кеш до, буфер) — покупкой фонда" if ft > 0 else "6' кеш ниже — сделки акций первой очереди (отчёт)")
        p_sel, l_sel = LIST[fund["ticker"]]
        s_ex = F.execute(apply_marks(s, fund), r, p_sel, l_sel)
        rep[f"b{i}"] = (s_ex, g, lim, {"mode": "fund", "ticker": fund["ticker"]}, q)
    r2 = both(rep)
    noisy = {}
    for i, (s, g, lim, fund, q) in enumerate(cases):
        r, a = r2[f"b{i}"], r1[f"a{i}"]
        # отметка закрывает сделки по своей воле до нового снапшота — отложенная сделка на повторе ожидаема, вне статистики
        marked = bool(fund.get("marks"))
        strict = not a["funding"].get("other_classes_rub") and not a["limits"]["trims"] and not marked
        if F.trades(r):
            note("7 повтор: сделки акций" if strict and kind == "plain"
                 else "7' повтор: сделки акций — кеш другим классам, лимит или отметка (отчёт)")
        ft2 = r["fund"]["trade_rub"]
        if ft2 and marked:
            note("7' повтор после отметки: отложенная сделка фонда (отчёт)")
        elif ft2:
            note("7 повтор: сделка фонда" if strict and not F.trades(r) else "7' повтор: сделка фонда (отчёт)")
            ft1 = a["fund"]["trade_rub"]
            steps.append((abs(ft2) / a["class_plan_rub"] * 100, bool(ft1) and (ft1 > 0) != (ft2 > 0)))
        noisy[f"c{i}"] = (F.scale(rep[f"b{i}"][0], noise.uniform(0.99, 1.01)), g, lim, rep[f"b{i}"][3], q)
    r3 = both(noisy)
    for i in range(n):
        if r3[f"c{i}"]["fund"]["trade_rub"]:
            note("8 шум ±1 %: сделка фонда (отчёт)")
    return counts, parity, trades_n, steps


def repeat_stats(steps, n):
    """Повтор после исполнения (без отметок): доля портфелей со сделкой фонда, смена знака, медиана и максимум шага
    (% плана акций)."""
    if not steps:
        return f"повтор со сделкой фонда 0 из {n}"
    xs = sorted(x for x, _ in steps)
    med = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2
    return (f"повтор со сделкой фонда {len(steps)} из {n} ({len(steps) / n * 100:.1f} %), смена знака {sum(1 for _, s in steps if s)}, "
            f"шаг: медиана {med:.1f} %, максимум {xs[-1]:.1f} % плана акций")


class FundFuzz(unittest.TestCase):
    def run_kind(self, kind, strict):
        for seed in SEEDS:
            with self.subTest(kind=kind, seed=seed):
                t = time.time()
                counts, parity, trades_n, steps = fuzz(kind, SIZES[kind], seed)
                print(f"\n  набор {kind}, зерно {seed}: портфелей {SIZES[kind]}, со сделкой фонда {trades_n}, "
                      f"{time.time() - t:.1f} с; {repeat_stats(steps, SIZES[kind])}", file=sys.stderr)
                for k in sorted(counts):
                    print(f"    {k}: {counts[k]} ({counts[k] / SIZES[kind] * 100:.2f} %)", file=sys.stderr)
                self.assertEqual(parity, [], "Python ≠ JS")
                self.assertGreater(trades_n, SIZES[kind] // 10, "сделок фонда слишком мало — генератор сломан")
                bad = {k: v for k, v in counts.items() if k.startswith(strict)}
                self.assertEqual(bad, {}, "нарушения свойств")

    STRICT = ("1 ", "2 ", "3 ", "4 ", "5 ", "6 ", "7 ")

    def test_plain(self):
        self.run_kind("plain", self.STRICT)

    def test_with_group_limits(self):
        self.run_kind("lim", self.STRICT)


if __name__ == "__main__":
    unittest.main(verbosity=1)
