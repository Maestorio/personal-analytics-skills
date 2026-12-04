#!/usr/bin/env python3
"""Перебор свойств «Сейчас» от плана акций (docs/investment/plan-book-spec.md §5.2) — постоянный тест, зёрна фиксированы.

Случайные портфели четырёх наборов: small (2–7 бумаг, без лимитов), small_lim (40 % с лимитами 20–45 % на группу из
двух бумаг), large (8–20 бумаг, лимит 15 %, группа 20 %), large_nolim (как large, конфиг лимитов не загружен). Цены
5–6 000 ₽, лоты 1, 10 и 100 штук (лот не дороже 60 000 ₽), нулевые позиции (количество 0). Закрытая бумага — решение
«сократить» (закрывает докупку; у строки с количеством 0 — тоже). На каждом портфеле — расчёт движка
(gate_aware_sizing.plan_book_pass), идеальное исполнение и повтор, тот же портфель с бо́льшим кешем, движение цен внутри
коридора. Свойства:
  1 закрытая (и при «ждать», «продать») не покупается; 2 докупка не выше плановых рублей; 3 потолок класса при докупках;
  4 пол класса (А3): обычные срезы (их не-лимитная часть, Б2) ≤ перевес класса X + max(0, докупки − C) + Σ max(лот,
  мелочь) срезов;
  5 лимит не нарушается докупкой; 6 тождество «ждёт» (1 ₽); 7 повтор после исполнения — ноль с допуском
  max(лот, минимальная сделка А5); 8 больше денег — докупок не меньше (лот); 9 движение цен внутри коридора не даёт
  сделок; 10 мелочь (А5): докупка и не-лимитная часть обычного среза — 0 или не меньше минимальной сделки;
  11 «привести к плану» при плане 0 — продана вся позиция (А3).
Критерий — на каждом из трёх зёрен 20261130, 777, 1 (выбраны до прогона): без лимитов (small, large_nolim) — 1–6, 8–11
без нарушений; 7 — доля портфелей с повтором больше допуска и максимум повтора (% плана акций) печатаются, порог — §5.2
(обоснование механизмом там же); с лимитами — 1–3, 6, 10, 11 без нарушений, 4 и 5 — без нарушений при нуле или одной
группе у лимита; 4, 5 при двух и более группах, 7, 8, 9 — отчёт в stderr, не провал.
Группа называется GRP (не тикером): в переборе модели группа «G» сливалась в движке с бумагой «G» (grp(t) = t вне групп).
Группы у лимита считаются с ключом «группа / бумага».
Запуск: python3 tools/tests/test_plan_book_fuzz.py
"""
import copy
import random
import sys
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills/ru-portfolio-advisor/scripts"))
sys.path.insert(0, str(REPO / "_shared-references"))
import gate_aware_sizing as gas  # noqa: E402

SEEDS = (20261130, 777, 1)
SIZES = {"small": 6000, "small_lim": 6000, "large": 3000, "large_nolim": 1500}
TODAY = "2026-11-30"
PRICES = [5.0, 50.0, 100.0, 100.0, 500.0, 1300.0, 3000.0, 6000.0]
# свойство 7 без лимитов (§5.2): повтор больше max(лот, мелочь А5) — нарушение; исключение — механизм дележа кеша между
# двумя классами ниже плана (повтор = доля C2 кеша, оставшегося после исполнения), его величина не больше REPEAT_PCT_MAX
# % плана акций (по зёрнам — в выводе)
REPEAT_PCT_MAX = 3.0


def gen(rng, kind):
    large = kind.startswith("large")
    n = rng.randint(8, 20) if large else rng.randint(2, 7)
    choices = [1, 2, 3, 5, 6, 8, 10] if large else [0, 2, 5, 10, 15, 20, 25, 30]
    plans = [rng.choice(choices) for _ in range(n)]
    s = sum(plans) or 1
    sc = rng.choice([1.0, 100 / s if s > 100 else 1.0, 95 / s])
    plans = [round(p * sc, 2) for p in plans]
    if large and plans[0] + plans[1] > 19:                       # группа из двух бумаг — план не выше лимита 20 %
        plans[0] = plans[1] = 9.5
    ps = []
    for i in range(n):
        price = rng.choice(PRICES)
        lot = rng.choice([1, 10, 100])
        while price * lot > 60_000:
            lot //= 10
        lr = price * lot
        rub = round(max(lr, plans[i] / 100 * 1_000_000 * (rng.uniform(0.5, 1.4) if large else rng.uniform(0.2, 1.9))) / lr) * lr
        if rng.random() < 0.04:                                  # нулевая позиция (строка с количеством 0)
            rub = 0.0
        ps.append(dict(t=chr(65 + i) if i < 26 else f"T{i}", rub=rub, plan=plans[i] if rng.random() > 0.05 else None,
                       price=price, lot=lot, word=rng.choice(["BALANCE"] * 4 + ["BUY", "KEEP", "SELL"]),
                       closed=rng.random() < 0.25, label=rng.choice(["doubt", "no_view", "unlabeled"])))
    book = sum(p["rub"] for p in ps) or 1.0
    cls = rng.choice([0.3, 0.4, 0.5])
    base = book / cls * rng.uniform(0.6, 1.5)
    cash = base * rng.choice([0.0, 0.02, 0.05, 0.08, 0.15, 0.3])
    bonds = max(0.0, base - book - cash)
    if rng.random() < 0.2:                       # облигации тоже ниже плана, кеша мало: кеш делится между классами
        bonds = (0.95 - cls) * base * rng.uniform(0.85, 0.99)
        cash = max(0.0, base - book - bonds)
    lim = None
    if kind == "large" or (kind == "small_lim" and rng.random() < 0.4):
        lim = {"default_issuer_limit_pct": 15.0 if large else float(rng.choice([100, 35])),
               "issuer_groups": {"GRP": [ps[0]["t"], ps[1]["t"]]},
               "issuer_exceptions": {"g": {"issuer": "GRP", "limit_pct": 20.0 if large else float(rng.choice([20, 30, 45])),
                                           "review_date": "2027-12-31"}}}
    return dict(papers=ps, cls=cls, cash=cash, bonds=bonds, lim=lim)


def build(case, cash=None, bonds=None):
    hs, per, book = [], {}, 0.0
    for p in case["papers"]:
        hs.append({"ticker": p["t"], "asset_type": "stock", "value_rub": p["rub"], "account": "main",
                   "current_price": p["price"], "lot_size": p["lot"], "current_price_source": "moex_iss",
                   "qty": p["rub"] / p["price"]})
        book += p["rub"]
    for p in case["papers"]:
        per[p["t"]] = {"real_share_pct": round(p["rub"] / book * 100, 4) if book else 0.0, "planned_share_pct": p["plan"],
                       "user_plan": p["word"]}
    cash = case["cash"] if cash is None else cash
    bonds = case["bonds"] if bonds is None else bonds
    nav = book + cash + bonds
    cls = case["cls"]
    return {"as_of_date": TODAY, "holdings": hs, "ref_actual": {"per_ticker": per},
            "balance_summary": {"total_current_rub_excl_iis": nav, "total_current_rub": nav, "goals_matrix": [
                {"Валюта": "RUB", "Бумага": "Акция", "Доля план": cls, "Планы": cls * nav, "Сейчас": book},
                {"Валюта": "RUB", "Бумага": "Кеш", "Доля план": 0.05, "Планы": 0.05 * nav, "Сейчас": cash},
                {"Валюта": "RUB", "Бумага": "Облигация", "Доля план": 0.95 - cls, "Сейчас": bonds}]}}


def gate_inputs(case):
    ds = [{"schema_version": "decision@1", "id": f"x-{p['t']}", "key": p["t"], "verdict": "TRIM", "review_by": "2027-02-01",
           "source": {"kind": "report"}, "author": "advisor", "recorded_at": "2026-11-20T10:00:00+03:00"}
          for p in case["papers"] if p["closed"]]
    return {"decisions": ds, "security_attrs": {"schema_version": "security-attrs@1", "by_key": {}}, "reviews": {}}


def run(case, s):
    return gas.plan_book_pass(s, gate_inputs(case), None, case["lim"], 1.0, today=TODAY)


def execute(snap, r):
    s = copy.deepcopy(snap)
    tr = dict(r["trade"])
    for h in s["holdings"]:
        if h["ticker"] in tr:
            h["value_rub"] = max(0.0, float(h["value_rub"]) + tr.pop(h["ticker"]))
            h["qty"] = h["value_rub"] / h["current_price"]
    book = sum(h["value_rub"] for h in s["holdings"])
    for h in s["holdings"]:
        s["ref_actual"]["per_ticker"][h["ticker"]]["real_share_pct"] = round(h["value_rub"] / book * 100, 4) if book else 0.0
    gm = {r_["Бумага"]: r_ for r_ in s["balance_summary"]["goals_matrix"]}
    gm["Кеш"]["Сейчас"] -= sum(r["trade"].values())
    gm["Акция"]["Сейчас"] = book
    return s


def n_at_limit(case, r):
    """Групп у лимита или выше (≥ лимит − 1 % книги) — до сделок или после."""
    L = case["lim"]
    g = L["issuer_groups"]["GRP"]
    # ключ группы — не тикер: бумага с тикером «G» иначе затирала группу «G» (так было в limit_split.py модели)
    groups = {("группа", "GRP"): (g, L["issuer_exceptions"]["g"]["limit_pct"] / 100)}
    for p in case["papers"]:
        if p["t"] not in g:
            groups[("бумага", p["t"])] = ([p["t"]], L["default_issuer_limit_pct"] / 100)
    n = 0
    for ms, lim in groups.values():
        if lim >= 1:
            continue
        before = sum(r["cur"][m] for m in ms) / r["book"] if r["book"] else 0
        after = sum(r["after"][m] for m in ms) / r["A"] if r["A"] else 0
        if max(before, after) >= lim - 0.01:
            n += 1
    return n


def ident(r):
    g = r["gap"]
    return (sum(g[k] for k in gas.GAP_KINDS) + max(0.0, r["unalloc"]) - g["over"] - g["over_100"]) - (r["P"] - r["A"])


def fuzz(kind, n_cases, seed=None, trace=None):
    """→ (counts, повторы в % плана акций, худшие); trace — список, куда пишутся (свойство, портфель) нарушений."""
    seed = SEEDS[0] if seed is None else seed
    rng = random.Random(seed)
    move = rng if kind == "small" else random.Random(seed + 1)
    counts, mags, worst = {}, [], {}

    def note(key, lim_n=None, rub=None, pct=None):
        k = key if lim_n is None else f"{key} [групп у лимита: {'≥2' if lim_n >= 2 else lim_n}]"
        counts[k] = counts.get(k, 0) + 1
        if trace is not None:
            trace.append((k, copy.deepcopy(c)))
        if rub is not None and rub > worst.get(k, (0, 0))[0]:
            worst[k] = (rub, pct)

    for _ in range(n_cases):
        c = gen(rng, kind)
        s = build(c)
        r = run(c, s)
        byT = {p["t"]: p for p in c["papers"]}
        tr = r["trade"]
        lt = r["limtrim"]
        nl = n_at_limit(c, r) if c["lim"] else None
        lot = {t: byT[t]["price"] * byT[t]["lot"] for t in byT}
        mt = r["mt"]
        P = r["P"] or 1.0
        buys = sum(v for v in tr.values() if v > 0)
        sell0 = {t for t in byT if byT[t]["word"] == "BALANCE" and byT[t]["plan"] == 0}
        ordinary = {t: -v - lt.get(t, 0.0) for t, v in tr.items()
                    if v < 0 and byT[t]["word"] != "SELL" and t not in sell0 and -v - lt.get(t, 0.0) > 1e-6}
        for t, v in tr.items():
            if v > 0 and (byT[t]["closed"] or byT[t]["word"] in ("KEEP", "SELL")):
                note("1 покупка закрытой или при «ждать»/«продать»", rub=v, pct=v / P * 100)
            if v > 0 and r["after"][t] > r["tgt"][t] + 1e-6:
                note("2 докупка выше плановых рублей")
            if v > 0 and v < mt[t] - 1e-6:
                note("10 мелочь: докупка меньше минимальной сделки")
        for t, v in ordinary.items():
            if v < mt[t] - 1e-6:
                note("10 мелочь: обычный срез меньше минимальной сделки")
        for t in sell0:
            if byT[t]["rub"] > 0 and r["after"][t] > 0.5 and t not in r["noprice"] and not r["notes"].get(t, {}).get("no_reversal"):
                note("11 план 0 «привести к плану» — не продана целиком")
        if buys > 0 and r["A"] > max(r["P"], r["book_as"]) + 1e-6:
            note("3 потолок класса")
        X = max(0.0, r["book_as"] - r["P"])
        vtr = sum(ordinary.values())
        allow = X + max(0.0, buys - r["C"]) + sum(max(lot[t], mt[t]) for t in ordinary)
        if vtr > allow + 1e-6:
            note("4 пол класса", nl, rub=vtr - allow, pct=(vtr - allow) / P * 100)
        if c["lim"]:
            g = c["lim"]["issuer_groups"]["GRP"]
            gv = sum(r["after"][t] for t in g)
            if any(tr.get(t, 0) > 0 for t in g) and gv > c["lim"]["issuer_exceptions"]["g"]["limit_pct"] / 100 * r["A"] + 1e-6:
                over = gv - c["lim"]["issuer_exceptions"]["g"]["limit_pct"] / 100 * r["A"]
                note("5 лимит нарушен докупкой группы", nl, rub=over, pct=over / P * 100)
            for t, v in tr.items():
                if t not in g and v > 0 and r["after"][t] > c["lim"]["default_issuer_limit_pct"] / 100 * r["A"] + 1e-6:
                    note("5 лимит нарушен докупкой бумаги", nl)
        if abs(ident(r)) > 1.0:
            note("6 тождество «ждёт»")
        s2 = execute(s, r)
        r2 = run(c, s2)
        if r2["trade"]:
            big = {t: abs(v) for t, v in r2["trade"].items() if abs(v) > max(lot[t], mt[t]) * 1.0001}
            mags.append(sum(abs(v) for v in r2["trade"].values()) / P * 100)
            # механизм §5.2: кеша меньше недоборов, ниже плана и акции, и другой класс — кеш делится пропорционально
            # недоборам; после исполнения недобор акций меньше, но и кеш, и акции снова получают долю C2 оставшегося кеша
            split = (r["k"] < 1 - 1e-9 and any(x["name"] != "Акции" for x in r["cash_split"]["receivers"])
                     and all(v > 0 for v in r2["trade"].values())
                     and sum(r2["trade"].values()) <= r2["C"] + max(lot.values()) + 1e-6)
            if big and split:
                m = sum(big.values())
                note("7 повтор — доля кеша двух классов ниже плана (§5.2)", rub=m, pct=m / P * 100)
            elif big:
                m = sum(big.values())
                note("7 повтор больше допуска", rub=m, pct=m / P * 100)
            else:
                note("7 повтор ≠ 0 — в допуске")
        nav = s["balance_summary"]["total_current_rub_excl_iis"]
        d = min(c["bonds"], 0.1 * nav)
        r3 = run(c, build(c, cash=c["cash"] + d, bonds=c["bonds"] - d))
        b3 = sum(v for v in r3["trade"].values() if v > 0)
        if b3 < buys - max(max(lot.values()), max(mt.values())) - 1e-6:
            note("8 монотонность по деньгам", rub=buys - b3, pct=(buys - b3) / P * 100)
        if not r2["trade"]:
            c2 = copy.deepcopy(c)
            for p in c2["papers"]:
                p["rub"] = r["after"][p["t"]]
            c2["cash"] = next(x for x in s2["balance_summary"]["goals_matrix"] if x["Бумага"] == "Кеш")["Сейчас"]
            for p in c2["papers"]:
                if p["rub"] > 0:
                    m = max(1 + move.choice([-1, 1]) * 0.3 * r["c_rub"] / p["rub"] * move.random(), 0.5)
                    p["rub"] *= m
                    p["price"] *= m
            r4 = run(c2, build(c2))
            inside = {t for t in r4["cur"] if abs(r4["cur"][t] - r4["tgt"][t]) <= r4["c_rub"]
                      and abs(r["after"][t] - r["tgt"][t]) <= r["c_rub"]}
            if any(byT[t]["word"] != "SELL" and t in inside for t in r4["trade"]):
                note("9 сделки при движении внутри коридора")
    return counts, mags, worst


class Fuzz(unittest.TestCase):
    def report(self, kind, seed, counts, mags, worst, n, sec):
        print(f"\n  набор {kind}, зерно {seed}: портфелей {n}, {sec:.1f} с", file=sys.stderr)
        for k in sorted(counts):
            w = worst.get(k)
            tail = f" (худший {w[0]:,.0f} ₽ = {w[1]:.3f} % плана акций)" if w else ""
            print(f"    {k}: {counts[k]} ({counts[k] / n * 100:.2f} %){tail}", file=sys.stderr)
        if mags:
            m = sorted(mags)
            print(f"    повтор ≠ 0: {len(m)} портфелей, медиана {m[len(m) // 2]:.3f} % плана акций, макс {m[-1]:.3f} %",
                  file=sys.stderr)

    def strict(self, counts, prefixes):
        bad = {k: v for k, v in counts.items() if k.startswith(prefixes)}
        self.assertEqual(bad, {}, "нарушения свойств")

    def _without_limits(self, kind):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                t = time.time()
                counts, mags, worst = fuzz(kind, SIZES[kind], seed)
                self.report(kind, seed, counts, mags, worst, SIZES[kind], time.time() - t)
                self.strict(counts, ("1 ", "2 ", "3 ", "4 ", "5 ", "6 ", "7 повтор больше", "8 ", "9 ", "10 ", "11 "))
                w = worst.get("7 повтор — доля кеша двух классов ниже плана (§5.2)")
                self.assertTrue(not w or w[1] <= REPEAT_PCT_MAX, f"повтор долей кеша больше {REPEAT_PCT_MAX} % плана акций: {w}")

    def test_small_without_limits(self):
        self._without_limits("small")

    def test_large_without_limits_config(self):
        """Конфиг лимитов не загружен (Б5: пол класса работает и без него)."""
        self._without_limits("large_nolim")

    def _with_limits(self, kind):
        for seed in SEEDS:
            with self.subTest(seed=seed):
                t = time.time()
                counts, mags, worst = fuzz(kind, SIZES[kind], seed)
                self.report(kind, seed, counts, mags, worst, SIZES[kind], time.time() - t)
                self.strict(counts, ("1 ", "2 ", "3 ", "6 ", "10 ", "11 "))
                strict45 = {k: v for k, v in counts.items() if k.startswith(("4 ", "5 ")) and "≥2" not in k}
                self.assertEqual(strict45, {}, "пол класса или лимит нарушены при нуле или одной группе у лимита")

    def test_small_lim(self):
        self._with_limits("small_lim")

    def test_large(self):
        self._with_limits("large")


if __name__ == "__main__":
    unittest.main(verbosity=1)
