#!/usr/bin/env python3
"""«Сейчас» от плана акций, вторая очередь — индексный фонд вместо кеша (docs/investment/plan-book-stage2-spec.md, движок 2.1.0).

Сценарии §5.1 постановки (11 строк таблицы и «сверх таблицы») на обеих копиях движка (gate_aware_sizing.run_auto и
tools/assets/rebalance-engine.js runAuto): условный портфель (тыс. ₽): облигации 5 800 (план 55 %), кеш 2 400 (5 %),
акции 2 800 — A 1 200 (40 %, «привести к плану»), B 900 (30 %), C 400 (20 %, закрыта «наблюдать» + «жду отчёта» — нет
мнения), D 300 (10 %, «ждать»); P = 4 400, коридор 1 % = 44; акции — 1 000 ₽ и лот 1, фонд — 10 ₽ и лот 1. Числа таблицы
получены моделью tools/research/plan-book-stage2/fund_sim.py (движок первой очереди + поправка денег + проход фонда).
Решения владельца: фонды списка equity_index_funds считаются одним фондом в сумме (покупка — выбранный, продажа —
сначала выбранный, остаток — по убыванию стоимости, лот у каждого свой); недобор класса вне коридора — больше corridor_pct %
плана акций; лимита сквозь фонд, top_issuers и налога нет.
Плюс: отметка «сделал» у фонда, режим «фонд» без фонда / с фондом не из списка / с классом не «Акции» — расчёт кешем и
предупреждение, нет цены фонда, тикер списка акцией в снапшоте, прочие фонды класса «Акции», сторож «F_all = 0 и режим
«кеш» = 2.0.0» на всех сценариях первой очереди, паритет Python ↔ JS на случайных портфелях с фондами (весь результат).
Нет node — тест ПАДАЕТ. Без сети. Запуск: python3 tools/tests/test_plan_book_fund.py
"""
import copy
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills/ru-portfolio-advisor/scripts"))
sys.path.insert(0, str(REPO / "_shared-references"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_aware_sizing as gas  # noqa: E402

ENGINE = REPO / "tools/assets/rebalance-engine.js"
NODE = shutil.which("node")
if not NODE:
    raise SystemExit("нет node: паритет Python ↔ JS не проверить — тест не может пройти молча (поставьте node)")
M = 1_000_000
K = 1_000
TODAY = "2026-11-30"
STOCKS = {"class": "Акции", "currency": "RUB", "in_rebalance": True}
PF = {"SBMX": STOCKS, "TMOS": STOCKS, "EQMX": STOCKS, "BCSR": STOCKS, "XOTH": STOCKS}


# ─────────── портфель ───────────
def snap(rows, bonds, cash, funds=None, cls=0.40, cash_pct=0.05, fund_price=10.0, fund_lot=1):
    """rows: [(тикер, рубли, доля %, слово)]; funds: {тикер: рубли} — фонды основного счёта (цена fund_price, лот fund_lot)."""
    funds = funds or {}
    book = sum(v for _, v, _, _ in rows)
    nav = book + bonds + cash + sum(funds.values())
    hs, per = [], {}
    for t, v, w, word in rows:
        hs.append({"ticker": t, "asset_type": "stock", "value_rub": float(v), "account": "main", "current_price": 1000.0,
                   "lot_size": 1, "current_price_source": "moex_iss", "qty": v / 1000})
        per[t] = {"real_share_pct": round(v / book * 100, 4) if book else 0.0, "planned_share_pct": w, "user_plan": word}
    for t, v in funds.items():
        p = fund_price[t] if isinstance(fund_price, dict) else fund_price
        lt = fund_lot[t] if isinstance(fund_lot, dict) else fund_lot
        hs.append({"ticker": t, "asset_type": "fund", "value_rub": float(v), "account": "main", "current_price": p,
                   "lot_size": lt, "current_price_source": "moex_iss", "qty": v / p})
    return {"as_of_date": TODAY, "holdings": hs, "ref_actual": {"per_ticker": per},
            "balance_summary": {"total_current_rub_excl_iis": float(nav), "total_current_rub": float(nav), "goals_matrix": [
                {"Валюта": "RUB", "Бумага": "Акция", "Доля план": cls, "Планы": cls * nav, "Сейчас": float(book)},
                {"Валюта": "RUB", "Бумага": "Кеш", "Доля план": cash_pct, "Планы": cash_pct * nav, "Сейчас": float(cash)},
                {"Валюта": "RUB", "Бумага": "Облигация", "Доля план": 1 - cls - cash_pct, "Сейчас": float(bonds)}]}}


def _gm(s, cls):
    return next(r for r in s["balance_summary"]["goals_matrix"] if r["Бумага"] == cls)


def renav(s):
    """NAV = классы матрицы + фонды; «Планы» — от него; доли бумаг — от книги."""
    s = copy.deepcopy(s)
    book = sum(h["value_rub"] for h in s["holdings"] if h["asset_type"] == "stock")
    _gm(s, "Акция")["Сейчас"] = book
    for h in s["holdings"]:
        if h["asset_type"] == "stock":
            s["ref_actual"]["per_ticker"][h["ticker"]]["real_share_pct"] = round(h["value_rub"] / book * 100, 4) if book else 0.0
    nav = sum(r["Сейчас"] for r in s["balance_summary"]["goals_matrix"]) + \
        sum(h["value_rub"] for h in s["holdings"] if h["asset_type"] == "fund")
    s["balance_summary"]["total_current_rub_excl_iis"] = s["balance_summary"]["total_current_rub"] = nav
    for r in s["balance_summary"]["goals_matrix"]:
        r["Планы"] = r["Доля план"] * nav
    return s


def execute(s, res, price=10.0, lot=1):
    """Идеальное исполнение: бумаги и фонды += сделки, кеш −= их сумма."""
    s = copy.deepcopy(s)
    tr = {r["ticker"]: r["delta_rub"] for r in res["rows"] if r["delta_rub"]}
    ft = {x["ticker"]: x["rub"] for x in res["fund"]["trades"]}
    for h in s["holdings"]:
        if h["ticker"] in tr and h["asset_type"] == "stock":
            h["value_rub"] = max(0.0, h["value_rub"] + tr[h["ticker"]])
        if h["ticker"] in ft and h["asset_type"] == "fund":
            h["value_rub"] = max(0.0, h["value_rub"] + ft.pop(h["ticker"]))
            h["qty"] = h["value_rub"] / h["current_price"]
    for t, v in ft.items():                       # первая покупка фонда — новая строка
        s["holdings"].append({"ticker": t, "asset_type": "fund", "value_rub": v, "account": "main", "current_price": price,
                              "lot_size": lot, "current_price_source": "moex_iss", "qty": v / price})
    _gm(s, "Кеш")["Сейчас"] -= sum(tr.values()) + res["fund"]["trade_rub"]
    return renav(s)


def scale(s, f):
    """Акции и фонды × f (цена), облигации и кеш на месте."""
    s = copy.deepcopy(s)
    for h in s["holdings"]:
        h["value_rub"] *= f
        h["current_price"] *= f
    return renav(s)


def withdraw(s, amt):
    s = copy.deepcopy(s)
    _gm(s, "Кеш")["Сейчас"] -= amt
    return renav(s)


def dec(key, verdict, **extra):
    return dict({"schema_version": "decision@1", "id": f"2026-11-20T1000-{key}", "key": key, "verdict": verdict,
                 "target_pct": None, "review_by": "2027-02-01", "note": "синтетика", "confidence": None,
                 "conditions_created": [], "conditions_resolved": [], "author": "advisor",
                 "source": {"kind": "report", "doc": None, "mode_codes": [], "stress_id": None},
                 "recorded_at": "2026-11-20T10:00:00+03:00"}, **extra)


def gi(doubt=(), no_view=()):
    ds = [dec(t, "TRIM") for t in doubt] + [dec(t, "WATCH", hold_reason="await_report") for t in no_view]
    return {"decisions": ds, "security_attrs": {"schema_version": "security-attrs@1", "by_key": {}}, "reviews": {}}


G_NV, G_OPEN, G_DOUBT = gi(no_view=["C"]), gi(), gi(doubt=["C"])
BASE = [("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
        ("D", 0.3 * M, 10.0, "KEEP")]
FUND = {"mode": "fund", "ticker": "SBMX", "price": 10.0, "lot": 1}
CASH = {"mode": "cash", "ticker": "SBMX"}


# ─────────── две копии движка ───────────
JS_BATCH = r"""
const E = require(process.argv[2]);
const cases = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
const out = {};
for (const c of cases) {
  try { out[c.id] = E.runAuto(c.snap, c.gi, null, c.opts); } catch (e) { out[c.id] = { error: String(e.message || e) }; }
}
process.stdout.write(JSON.stringify(out));
"""


def run_py(s, g, fund=None, pf=PF, lim=None, corridor=1.0, quotes=None):
    return gas.run_auto(s, g, None, lim, corridor, today=TODAY, plan_funds=pf, fund=fund, quotes=quotes)


def run_js_batch(cases):
    """cases: [(id, снапшот, гейт, fund, plan_funds, лимиты, коридор, котировки)] → {id: результат}."""
    with tempfile.TemporaryDirectory(prefix="pbf-") as tmp:
        runner, data = Path(tmp) / "r.js", Path(tmp) / "c.json"
        runner.write_text(JS_BATCH, encoding="utf-8")
        payload = [{"id": cid, "snap": s, "gi": g,
                    "opts": {"limits": lim, "today": TODAY, "corridorPct": corr, "planFunds": pf, "fund": fund, "quotes": q}}
                   for cid, s, g, fund, pf, lim, corr, q in cases]
        data.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        p = subprocess.run([NODE, str(runner), str(ENGINE), str(data)], capture_output=True, text=True, timeout=600)
        if p.returncode != 0:
            raise RuntimeError(p.stderr[-2000:])
        return json.loads(p.stdout)


def deep_diff(a, b, path="", tol=0.011):
    """Весь результат: числа — до копейки (допуск 0,011), прочее — равенство."""
    out = []
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None or isinstance(a, str) or isinstance(b, str):
        if a != b:
            out.append(f"{path}: {a!r} ≠ {b!r}")
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if abs(a - b) > tol:
            out.append(f"{path}: {a} ≠ {b}")
    elif isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}.{k}: есть только в {'Python' if k in a else 'JS'}")
            else:
                out += deep_diff(a[k], b[k], f"{path}.{k}", tol)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: длина {len(a)} ≠ {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                out += deep_diff(x, y, f"{path}[{i}]", tol)
    elif a != b:
        out.append(f"{path}: {a!r} ≠ {b!r}")
    return out


def norm(r):
    return json.loads(json.dumps(r, ensure_ascii=False, default=str))


def trades(r):
    return {x["ticker"]: round(x["delta_rub"] / K) for x in r["rows"] if x["delta_rub"]}


def kth(x):
    return round(x / K, 1)


class Both(unittest.TestCase):
    """Каждый расчёт — обе копии; Python = JS по всему результату."""

    def both(self, s, g, fund=None, pf=PF, lim=None, corridor=1.0, quotes=None):
        py = run_py(s, g, fund, pf, lim, corridor, quotes)
        js = run_js_batch([("x", s, g, fund, pf, lim, corridor, quotes)])["x"]
        self.assertNotIn("error", js, js.get("error"))
        self.assertEqual(deep_diff(norm(py), js), [], "Python ≠ JS")
        return py

    def class_pct(self, r):
        return round(r["class_after_with_funds_rub"] / r["base_rub_portfolio"] * 100, 1)


class Table(Both):
    """Строки таблицы §5.1 (тыс. ₽)."""

    def s1(self, mode=FUND):
        s = snap(BASE, 5.8 * M, 2.4 * M)
        r = self.both(s, G_NV, mode)
        return s, r

    def test_01_base(self):
        s, rc = self.s1(CASH)
        self.assertEqual(trades(rc), {"A": 560, "B": 420})
        self.assertEqual((rc["fund"]["trade_rub"], rc["fund"]["mode"]), (0, "cash"))
        self.assertEqual(round(rc["class_after_with_funds_rub"] / K), 3780)
        self.assertEqual(self.class_pct(rc), 34.4)
        self.assertEqual((round(rc["gap"]["no_view"] / K), round(rc["gap"]["word"] / K)), (480, 140))
        self.assertEqual(round((2.4 * M - rc["buy_rub"]) / K), 1420)                              # кеш после
        self.assertEqual(rc["funding"]["stock_wait_cash_rub"], rc["funding"]["stock_wait_rub"])
        self.assertEqual(rc["funding"]["stock_wait_in_fund_rub"], 0)
        s, rf = self.s1(FUND)
        self.assertEqual(trades(rf), {"A": 560, "B": 420})
        f = rf["fund"]
        self.assertEqual((kth(f["trade_rub"]), f["why"], f["mode"], f["ticker"]), (480.0, "buy", "fund", "SBMX"))
        self.assertEqual(f["trades"], [{"ticker": "SBMX", "rub": 480000.0, "lots": 48000, "price": 10.0}])
        self.assertEqual((f["lots"], f["price"]), (48000, 10.0))
        self.assertEqual(round(rf["class_after_with_funds_rub"] / K), 4260)
        self.assertEqual(self.class_pct(rf), 38.7)
        self.assertEqual(round((2.4 * M - rf["buy_rub"] - f["trade_rub"]) / K), 940)
        # тождество плитки кеша: кеш = буфер + докупки + фонд + другие классы + ждёт кешем + свободно − overflow
        fu = rf["funding"]
        ident = (fu["cash_plan_rub"] + fu["now_net_rub"] + fu["fund_net_rub"] + fu["other_classes_rub"] + fu["stock_wait_cash_rub"]
                 + fu["free_left_rub"] - fu["overflow_rub"])
        self.assertAlmostEqual(ident, fu["cash_now_rub"], delta=0.05)
        self.assertEqual((kth(fu["stock_wait_in_fund_rub"]), kth(fu["stock_wait_cash_rub"]), kth(fu["fund_net_rub"])),
                         (480.0, 140.0, 480.0))
        # недобор класса с фондом 140 = 3,18 % плана акций > коридора 1 % — вне коридора (ждёт слово «ждать»)
        self.assertEqual((rf["class_short_rub"], rf["class_short_pct_plan"], rf["class_short_out"]), (140000.0, 3.1818, True))
        self.assertEqual((rc["class_short_rub"], rc["class_short_out"]), (620000.0, True))

    def test_02_cash_short(self):
        s = snap(BASE, 5.8 * M, 1.4 * M)
        rc = self.both(s, G_NV, CASH)
        self.assertEqual(trades(rc), {"A": 400, "B": 300})
        self.assertEqual((round(rc["class_after_with_funds_rub"] / K), self.class_pct(rc)), (3500, 35.0))
        rf = self.both(s, G_NV, FUND)
        self.assertEqual(trades(rf), {"A": 400, "B": 300})
        self.assertEqual(kth(rf["fund"]["trade_rub"]), 100.0)                       # резерв слова (100) раньше фонда
        self.assertEqual((round(rf["class_after_with_funds_rub"] / K), self.class_pct(rf)), (3600, 36.0))

    def after1(self):
        s, r = self.s1(FUND)
        return execute(s, r)

    def test_03_repeat_zero(self):
        r = self.both(self.after1(), G_NV, FUND)
        self.assertEqual((trades(r), r["fund"]["trade_rub"], r["fund"]["trades"]), ({}, 0, []))
        self.assertEqual(kth(r["fund"]["held_rub"]), 480.0)

    def test_04_c_opens(self):
        s2 = self.after1()
        r = self.both(s2, G_OPEN, FUND)
        self.assertEqual(trades(r), {"C": 480})
        f = r["fund"]
        # решение 12 (вариант «б»): продаётся только обязательная часть 340 — класс с фондом 4 740 выше плана на 340, до
        # плана; цель фонда 0 сама фонд не продаёт; остаток 140 — в фонде
        self.assertEqual((kth(f["trade_rub"]), f["why"], kth(f["must_sell_rub"]), kth(f["keep_rub"])), (-340.0, "sell_need", 340.0, 140.0))
        self.assertEqual((f["need_part_rub"], f["over_part_rub"], f["why_over"]), (340000.0, 0.0, None))
        self.assertEqual((round(r["class_after_with_funds_rub"] / K), kth(f["after_rub"])), (4400, 140.0))
        self.assertEqual(round(_gm(s2, "Кеш")["Сейчас"] / K), 940)
        s3 = execute(s2, r)
        self.assertEqual(round(_gm(s3, "Кеш")["Сейчас"] / K), 800)                 # кеш 940 → 800: доля класса 140, срезов нет
        r3 = self.both(s3, G_OPEN, FUND)
        self.assertEqual((trades(r3), r3["fund"]["trade_rub"]), ({}, 0))

    def test_05_noise_3pct(self):
        for f, held, keep in ((0.97, 465.6, 465.6), (1.03, 494.4, 494.4)):   # класс не выше плана за коридор — удержание = F
            r = self.both(scale(self.after1(), f), G_NV, FUND)
            self.assertEqual((trades(r), r["fund"]["trade_rub"]), ({}, 0), f)
            self.assertEqual((kth(r["fund"]["held_rub"]), kth(r["fund"]["keep_rub"])), (held, keep), f)

    def test_06_rally(self):
        for f, fund_tr in ((1.06, 0.0), (1.12, -166.7), (1.20, -371.2)):
            r = self.both(scale(self.after1(), f), G_NV, FUND)
            self.assertEqual(trades(r), {}, f"{f}: акции не режутся")
            self.assertEqual(kth(r["fund"]["trade_rub"]), fund_tr, f)
            if fund_tr:
                self.assertEqual((r["fund"]["why"], r["fund"]["why_over"], self.class_pct(r)), ("sell_over", "class_over", 40.0), f)
                self.assertEqual((r["fund"]["need_part_rub"], r["fund"]["over_part_rub"]), (0.0, -r["fund"]["trade_rub"]), f)
            else:
                self.assertEqual(self.class_pct(r), 40.1, f)

    def test_07_cash_mode_keeps_fund(self):
        s2 = self.after1()
        r = self.both(s2, G_NV, CASH)
        self.assertEqual((trades(r), r["fund"]["trade_rub"], r["fund"]["mode"]), ({}, 0, "cash"))
        r = self.both(s2, G_OPEN, CASH)
        self.assertEqual(trades(r), {"C": 140})
        self.assertEqual(r["funding"]["k"], 0.2917)
        self.assertEqual((r["fund"]["trade_rub"], round(r["class_after_with_funds_rub"] / K)), (0, 4400))
        # без учёта фонда в классе (движок 2.0.0) — C +277 и класс 4 537: фонд не той класса — тот же портфель кешем
        r20 = self.both(s2, G_OPEN, CASH, pf={})
        self.assertEqual(trades(r20), {"C": 277})

    def test_08_withdraw(self):
        for w, fund_tr, cls in ((0.5, -60.0, 4200), (0.9, -220.0, 4040)):
            s = withdraw(self.after1(), w * M)
            r = self.both(s, G_NV, FUND)
            self.assertEqual(trades(r), {}, w)
            self.assertEqual((kth(r["fund"]["trade_rub"]), r["fund"]["why"], r["fund"]["why_over"]), (fund_tr, "sell_over", "class_over"), w)
            self.assertEqual(round(r["class_after_with_funds_rub"] / K), cls, w)
            self.assertEqual(round(r["class_plan_rub"] / K), cls, w)

    def test_09_on_plan_c_opens(self):
        rows = [("A", 1.76 * M, 40.0, "BALANCE"), ("B", 1.32 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
                ("D", 0.44 * M, 10.0, "KEEP")]
        s = snap(rows, 6.05 * M, 0.55 * M, {"SBMX": 0.48 * M})
        r = self.both(s, G_NV, FUND)
        self.assertEqual((trades(r), r["fund"]["trade_rub"]), ({}, 0))
        r = self.both(s, G_OPEN, FUND)
        self.assertEqual(trades(r), {"C": 480})
        self.assertEqual((kth(r["fund"]["trade_rub"]), r["fund"]["why"], kth(r["fund"]["must_sell_rub"])), (-480.0, "sell_need", 480.0))
        r2 = self.both(execute(s, r), G_OPEN, FUND)
        self.assertEqual((trades(r2), r2["fund"]["trade_rub"]), ({}, 0))

    def test_10_unallocated(self):
        rows = [("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE")]
        r = self.both(snap(rows, 5.8 * M, 2.7 * M), G_NV, FUND)
        self.assertEqual(trades(r), {"A": 560, "B": 420})
        self.assertEqual(kth(r["fund"]["trade_rub"]), 920.0)                       # нет мнения 480 + без бумаг 440
        self.assertEqual((round(r["class_after_with_funds_rub"] / K), self.class_pct(r)), (4400, 40.0))
        self.assertFalse(r["class_short_out"])

    def test_11_doubt_waits_cash(self):
        s = snap(BASE, 5.8 * M, 2.4 * M)
        for mode in (CASH, FUND):
            r = self.both(s, G_DOUBT, mode)
            self.assertEqual(trades(r), {"A": 560, "B": 420})
            self.assertEqual((r["fund"]["trade_rub"], round(r["gap"]["doubt"] / K)), (0, 480))

    def test_11b_doubt_after_fund_stays(self):
        """Решение 12: C получила «сократить» уже после покупки фонда — цель фонда 0, но класс с фондом (4 260) ниже плана:
        фонд не продаётся, деньги C остаются в фонде; повтор — ноль."""
        r = self.both(self.after1(), G_DOUBT, FUND)
        f = r["fund"]
        self.assertEqual((trades(r), f["trade_rub"], kth(f["target_rub"]), kth(f["keep_rub"]), kth(f["held_rub"])), ({}, 0, 0.0, 480.0, 480.0))


class BeyondTable(Both):
    """«Сверх таблицы» §5.1 и решения владельца."""

    def test_mark_done_fund(self):
        s = snap(BASE, 5.8 * M, 2.4 * M)
        r0 = self.both(s, G_NV, FUND)
        mark = {"status": "done", "at": TODAY, "trade_rub": r0["fund"]["trade_rub"], "lots": r0["fund"]["lots"]}
        r = self.both(s, G_NV, dict(FUND, marks={"SBMX": mark}))
        f = r["fund"]
        self.assertEqual((f["trade_rub"], f["trades"], kth(f["held_rub"])), (0, [], 480.0))          # F + сделка, повтор — ноль
        self.assertTrue(f["marks"]["SBMX"]["applied"])
        self.assertIn("done_after_snapshot", r["warnings"])
        self.assertAlmostEqual(r["funding"]["cash_now_rub"], 2.4 * M - 480 * K, delta=1)            # вычет из кеша
        self.assertEqual(trades(r), {"A": 560, "B": 420})
        old = self.both(s, G_NV, dict(FUND, marks={"SBMX": dict(mark, at="2026-11-29")}))           # до снапшота — уже в нём
        self.assertEqual(kth(old["fund"]["trade_rub"]), 480.0)
        bad = self.both(s, G_NV, dict(FUND, marks={"SBMX": dict(mark, at="2026-02-30")}))
        self.assertIn("status_mark_bad_at:SBMX", bad["warnings"])

    def test_mode_fund_without_fund_counts_as_cash(self):
        s = snap(BASE, 5.8 * M, 2.4 * M)
        base = self.both(s, G_NV, CASH)
        for fund, warn in (({"mode": "fund", "ticker": "OPNR"}, "fund_not_in_list:OPNR"),
                           ({"mode": "fund", "ticker": None}, "fund_class_not_stocks:TMOS"),   # авто → TMOS, класс не «Акции»
                           ({"mode": "fund", "ticker": "TMOS"}, "fund_class_not_stocks:TMOS")):
            pf = {"SBMX": STOCKS, "TMOS": {"class": "Облигация", "in_rebalance": True}}
            r = self.both(s, G_NV, fund, pf=pf)
            self.assertIn(warn, r["warnings"])
            self.assertEqual((r["fund"]["mode"], r["fund"]["trade_rub"], trades(r)), ("cash", 0, trades(base)), warn)
        r = self.both(s, G_NV, {"mode": "fund", "ticker": "SBMX"}, pf={"SBMX": dict(STOCKS, in_rebalance=False)})
        self.assertIn("fund_class_not_stocks:SBMX", r["warnings"])                  # вне балансировки — тоже кешем

    def test_active_fund_order(self):
        """Решение владельца 13: действующий фонд — настройка (из списка) → купленный фонд списка на основном счёте
        (крупнейший, при равенстве — по тикеру) → defaults.now_fund_default (TMOS). Покупка — в действующий; режим «кеш»
        тоже отдаёт действующий фонд (для показа), сделок нет."""
        s0 = snap(BASE, 5.8 * M, 2.4 * M)
        auto = {"mode": "fund", "ticker": None}
        r = self.both(s0, G_NV, auto)                                              # фондов нет, фонд не выбран — TMOS
        f = r["fund"]
        self.assertEqual((f["ticker"], f["ticker_source"], f["mode"], f["why"]), ("TMOS", "default", "fund", "buy"))
        self.assertEqual(([x["ticker"] for x in f["trades"]], kth(f["trade_rub"])), (["TMOS"], 480.0))
        self.assertNotIn("fund_not_selected", r["warnings"])
        rc = self.both(s0, G_NV, {"mode": "cash", "ticker": None})                 # «кеш»: тот же фонд, сделок нет
        self.assertEqual((rc["fund"]["ticker"], rc["fund"]["ticker_source"], rc["fund"]["trades"], rc["fund"]["trade_rub"]),
                         ("TMOS", "default", [], 0))
        self.assertEqual(self.both(s0, G_NV, None)["fund"]["ticker"], "TMOS")      # без входа fund — так же
        # купленный фонд вместо умолчания; при нескольких — крупнейший; при равенстве — по тикеру
        s1 = snap(BASE, 5.8 * M, 2.3 * M, {"EQMX": 0.1 * M})
        r1 = self.both(s1, G_NV, auto)
        self.assertEqual((r1["fund"]["ticker"], r1["fund"]["ticker_source"]), ("EQMX", "held"))
        self.assertEqual({x["ticker"] for x in r1["fund"]["trades"]}, {"EQMX"})
        self.assertEqual(self.both(s1, G_NV, {"mode": "cash"})["fund"]["ticker"], "EQMX")
        s2 = snap(BASE, 5.8 * M, 2.1 * M, {"EQMX": 0.1 * M, "SBMX": 0.2 * M, "BCSR": 0.05 * M})
        self.assertEqual(self.both(s2, G_NV, auto)["fund"]["ticker"], "SBMX")
        s3 = snap(BASE, 5.8 * M, 2.2 * M, {"SBMX": 0.1 * M, "EQMX": 0.1 * M})
        self.assertEqual(self.both(s3, G_NV, auto)["fund"]["ticker"], "EQMX")
        # фонд другого счёта, не из списка и с классом в плане не «Акции» — не «купленный»
        s4 = snap(BASE, 5.8 * M, 2.3 * M, {"XOTH": 0.1 * M, "SBMX": 0.05 * M})
        next(h for h in s4["holdings"] if h["ticker"] == "SBMX")["account"] = "iis"
        self.assertEqual(self.both(s4, G_NV, auto)["fund"]["ticker"], "TMOS")
        r4 = self.both(s1, G_NV, auto, pf=dict(PF, EQMX={"class": "Облигация", "in_rebalance": True}))
        self.assertEqual((r4["fund"]["ticker"], r4["fund"]["ticker_source"], r4["fund"]["mode"]), ("TMOS", "default", "fund"))
        # настройка главнее купленного
        r5 = self.both(s2, G_NV, {"mode": "fund", "ticker": "BCSR"})
        self.assertEqual((r5["fund"]["ticker"], r5["fund"]["ticker_source"]), ("BCSR", "setting"))
        # настройка не из списка: режим «фонд» — кешем с предупреждением, показ — купленный / умолчание
        r6 = self.both(s1, G_NV, {"mode": "fund", "ticker": "OPNR"})
        self.assertEqual((r6["fund"]["mode"], r6["fund"]["ticker"], r6["fund"]["ticker_source"]), ("cash", "EQMX", "held"))
        self.assertIn("fund_not_in_list:OPNR", r6["warnings"])

    def test_no_price(self):
        s = snap(BASE, 5.8 * M, 2.4 * M)
        r = self.both(s, G_NV, {"mode": "fund", "ticker": "TMOS"})
        self.assertIn("fund_no_price:TMOS", r["warnings"])
        self.assertEqual((kth(r["fund"]["trade_rub"]), r["fund"]["lots"], r["fund"]["price"]), (480.0, None, None))
        q = {"schema": "quotes@1", "items": {"TMOS": {"price": 6.5, "lot_size": 1}}}
        r = self.both(s, G_NV, {"mode": "fund", "ticker": "TMOS"}, quotes=q)
        self.assertNotIn("fund_no_price:TMOS", r["warnings"])
        self.assertEqual((r["fund"]["lots"], r["fund"]["price"]), (73846, 6.5))     # вниз до лота: 479 999 ₽

    def test_fund_as_stock(self):
        s = snap(BASE + [("TMOS", 0.1 * M, None, None)], 5.8 * M, 2.3 * M)
        r = self.both(s, G_NV, CASH)
        self.assertIn("fund_as_stock:TMOS", r["warnings"])

    def test_several_funds_as_one(self):
        """Решение 3: фонды списка — один фонд в сумме; покупка — в выбранный; продажа — сначала выбранный, затем по
        убыванию стоимости (при равенстве — по тикеру), лот у каждого свой."""
        funds = {"SBMX": 0.1 * M, "TMOS": 0.2 * M, "EQMX": 0.15 * M}
        prices, lots = {"SBMX": 10.0, "TMOS": 7.0, "EQMX": 100.0}, {"SBMX": 1, "TMOS": 1, "EQMX": 10}
        s = snap(BASE, 5.8 * M, 1.95 * M, funds, fund_price=prices, fund_lot=lots)
        r = self.both(s, G_NV, {"mode": "fund", "ticker": "SBMX"})
        self.assertEqual(kth(r["fund"]["held_rub"]), 450.0)
        self.assertEqual(r["fund"]["held_by"], {"EQMX": 150000.0, "SBMX": 100000.0, "TMOS": 200000.0})
        self.assertEqual(r["fund"]["other_rub"], 0)
        # покупка — в выбранный SBMX (цель 480, держим 450 → меньше коридора 44: сделки нет); больше кеша — покупка в SBMX
        self.assertEqual(r["fund"]["trade_rub"], 0)
        s_more = snap(BASE, 5.8 * M, 2.4 * M, {"SBMX": 0.1 * M, "TMOS": 0.2 * M}, fund_price=prices, fund_lot=lots)
        rb = self.both(s_more, G_NV, {"mode": "fund", "ticker": "SBMX"})
        self.assertEqual(([x["ticker"] for x in rb["fund"]["trades"]], rb["fund"]["why"]), (["SBMX"], "buy"))
        self.assertEqual(round(rb["fund"]["after_rub"] / K), 504)   # цель — нет мнения C: 20 % × P 4 520 − 400
        # C открылась, D без мнения (цель фонда 140): продать 340 — сначала SBMX целиком (100), затем TMOS (210, больше
        # EQMX) целиком, остаток 30 — EQMX своим лотом (10 × 100 ₽)
        rows = [("A", 1.76 * M, 40.0, "BALANCE"), ("B", 1.32 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
                ("D", 0.3 * M, 10.0, "BALANCE")]
        s_sell = snap(rows, 5.8 * M, 0.94 * M, {"SBMX": 0.1 * M, "TMOS": 0.21 * M, "EQMX": 0.17 * M}, fund_price=prices, fund_lot=lots)
        ro = self.both(s_sell, gi(no_view=["D"]), {"mode": "fund", "ticker": "SBMX"})
        self.assertEqual(trades(ro), {"C": 480})
        self.assertEqual(ro["fund"]["trades"], [{"ticker": "SBMX", "rub": -100000.0, "lots": 10000, "price": 10.0},
                                                {"ticker": "TMOS", "rub": -210000.0, "lots": 30000, "price": 7.0},
                                                {"ticker": "EQMX", "rub": -30000.0, "lots": 30, "price": 100.0}])
        self.assertEqual((ro["fund"]["why"], ro["fund"]["trade_rub"], ro["fund"]["after_rub"]), ("sell_need", -340000.0, 140000.0))
        self.assertEqual((ro["fund"]["lots"], ro["fund"]["price"]), (10000, 10.0))   # верхний уровень — выбранный фонд
        # равные стоимости — по тикеру
        s_eq = snap(BASE, 5.8 * M, 1.95 * M, {"SBMX": 0.05 * M, "TMOS": 0.2 * M, "EQMX": 0.2 * M}, fund_price=prices, fund_lot=lots)
        re_ = self.both(s_eq, G_OPEN, {"mode": "fund", "ticker": "SBMX"})
        self.assertEqual([x["ticker"] for x in re_["fund"]["trades"]][:2], ["SBMX", "EQMX"])

    def test_other_funds_in_class(self):
        """Прочие фонды класса «Акции» (не из списка): в классе и в строке дележа кеша (F_all), сделок по ним нет, место фонда
        меньше. Точные числа: P 4 480 (NAV 11 200), докупки A +592, B +444, фонд +296, класс 3 836 + 200 + 296 = 4 332."""
        s = snap(BASE, 5.8 * M, 2.4 * M, {"XOTH": 0.2 * M})
        r = self.both(s, G_NV, FUND)
        f = r["fund"]
        self.assertEqual((f["other_rub"], f["held_rub"], f["money_rub"]), (200000.0, 0, 0))
        self.assertEqual(trades(r), {"A": 592, "B": 444})                          # строка класса — с F_all (200), не с F (0)
        self.assertEqual(f["trades"], [{"ticker": "SBMX", "rub": 296000.0, "lots": 29600, "price": 10.0}])
        self.assertEqual((r["class_after_with_funds_rub"], r["class_fact_with_funds_rub"]), (4332000.0, 3000000.0))
        self.assertEqual((r["buy_total_rub"], r["sell_total_rub"]), (1332000.0, 0.0))

    def test_other_funds_class_over(self):
        """Класс с фондами выше плана из-за прочего фонда: место фонда и Fc — без прочих (P − книга − прочие − C):
        P 4 520, книга 3 920, прочие 300, кеш акциям 0 → Fc = 300 из 480; обязательная продажа 48 (докупка A), сверх неё —
        до плана класса: всего 228 = 48 + 180, класс 4 520 = P."""
        rows = [("A", 1.76 * M, 40.0, "BALANCE"), ("B", 1.32 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
                ("D", 0.44 * M, 10.0, "KEEP")]
        r = self.both(snap(rows, 6.05 * M, 0.55 * M, {"SBMX": 0.48 * M, "XOTH": 0.3 * M}), G_NV, FUND)
        f = r["fund"]
        self.assertEqual(trades(r), {"A": 48})
        self.assertEqual((f["money_rub"], f["must_sell_rub"], f["keep_rub"], f["trade_rub"]), (300000.0, 48000.0, 252000.0, -228000.0))
        self.assertEqual((f["why"], f["why_over"], f["need_part_rub"], f["over_part_rub"]), ("sell_need", "class_over", 48000.0, 180000.0))
        self.assertEqual((r["class_after_with_funds_rub"], r["class_plan_rub"], r["class_fact_with_funds_rub"]), (4520000.0, 4520000.0, 4700000.0))
        self.assertEqual((r["buy_total_rub"], r["sell_total_rub"]), (48000.0, 228000.0))

    def test_sell_rounds_up_to_lot(self):
        """Продажа фонда с лотом > 1 — вверх до лота: EQMX 150 ₽ × 10, обязательно 476 000 → 318 лотов = 477 000."""
        s = snap(BASE, 5.8 * M, 1.4 * M, {"EQMX": 0.6 * M}, fund_price={"EQMX": 150.0}, fund_lot={"EQMX": 10})
        r = self.both(s, G_OPEN, {"mode": "fund", "ticker": "EQMX"})
        f = r["fund"]
        self.assertEqual((f["must_sell_rub"], f["trade_rub"], f["lots"]), (476000.0, -477000.0, 318))
        self.assertEqual(f["trades"], [{"ticker": "EQMX", "rub": -477000.0, "lots": 318, "price": 150.0}])

    def test_partial_mark_and_cash(self):
        """Отметка «сделал» на часть суммы при нехватке кеша (§5.1 (2), кеш 1 400, расчёт — фонд +100; отмечено 50): фонд 50,
        отметка вычтена из кеша при дележе (свободно 850, не 900), докупки прежние; покупки фонда по своей воле до нового
        снапшота нет; ждут кешем 150, в фонде 50."""
        r = self.both(snap(BASE, 5.8 * M, 1.4 * M), G_NV,
                      dict(FUND, marks={"SBMX": {"status": "done", "at": TODAY, "trade_rub": 50000.0, "lots": None}}))
        fu, f = r["funding"], r["fund"]
        self.assertEqual(trades(r), {"A": 400, "B": 300})
        self.assertEqual((f["held_rub"], f["trade_rub"], f["after_rub"]), (50000.0, 0, 50000.0))
        self.assertEqual((fu["cash_now_rub"], fu["free_rub"], fu["share_rub"], fu["overflow_rub"]), (1350000.0, 850000.0, 900000.0, 0))
        self.assertEqual((fu["stock_wait_in_fund_rub"], fu["stock_wait_cash_rub"]), (50000.0, 150000.0))

    def test_mark_blocks_only_voluntary(self):
        """Отметка закрывает только сделки по своей воле: A, B и фонд отмечены «сделал» по расчёту (1), затем открылась C →
        C +480, фонд −340 (обязательная часть: Fc 480 − ждёт 140), назначений больше кеша нет; класс 4 400 = P."""
        s = snap(BASE, 5.8 * M, 2.4 * M)
        fm = {"SBMX": {"status": "done", "at": TODAY, "trade_rub": 480000.0, "lots": 48000}}
        sm = {"A": {"status": "done", "at": TODAY, "trade_rub": 560000.0, "lots": 560},
              "B": {"status": "done", "at": TODAY, "trade_rub": 420000.0, "lots": 420}}
        py = gas.run_auto(s, G_OPEN, None, None, 1.0, today=TODAY, plan_funds=PF, fund=dict(FUND, marks=fm), marks=sm)
        with tempfile.TemporaryDirectory(prefix="pbf-") as tmp:
            runner, data = Path(tmp) / "r.js", Path(tmp) / "c.json"
            runner.write_text("const E = require(process.argv[2]); const c = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));"
                              "process.stdout.write(JSON.stringify(E.runAuto(c.s, c.g, null, c.o)));", encoding="utf-8")
            data.write_text(json.dumps({"s": s, "g": G_OPEN, "o": {"limits": None, "today": TODAY, "corridorPct": 1.0, "planFunds": PF,
                                        "fund": dict(FUND, marks=fm), "marks": sm}}, ensure_ascii=False), encoding="utf-8")
            js = json.loads(subprocess.run([NODE, str(runner), str(ENGINE), str(data)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(deep_diff(norm(py), js), [], "Python ≠ JS")
        f, fu = py["fund"], py["funding"]
        self.assertEqual(trades(py), {"C": 480})
        self.assertEqual((f["trade_rub"], f["why"], f["must_sell_rub"], f["after_rub"]), (-340000.0, "sell_need", 340000.0, 140000.0))
        self.assertEqual((fu["overflow_rub"], fu["cash_now_rub"], py["class_after_with_funds_rub"]), (0, 940000.0, 4400000.0))

    def test_mark_sale_bigger_than_held(self):
        """Отметка продажи больше, чем есть (−300 при 100): фонд 0, не минус."""
        r = self.both(snap(BASE, 5.8 * M, 2.4 * M, {"SBMX": 0.1 * M}), G_NV,
                      dict(FUND, marks={"SBMX": {"status": "done", "at": TODAY, "trade_rub": -300000.0, "lots": None}}))
        self.assertEqual((r["fund"]["held_rub"], r["fund"]["held_by"], r["fund"]["after_rub"]), (0, {"SBMX": 0}, 0))

    def test_mode_unknown(self):
        """Мусор в режиме — предупреждение fund_mode_unknown, расчёт кешем."""
        r = self.both(snap(BASE, 5.8 * M, 2.4 * M), G_NV, {"mode": "Fund", "ticker": "SBMX"})
        self.assertEqual((r["fund"]["mode"], r["fund"]["trade_rub"]), ("cash", 0))
        self.assertIn("fund_mode_unknown", r["warnings"])

    def test_class_short_fields(self):
        s = snap(BASE, 5.8 * M, 1.4 * M)
        r = self.both(s, G_NV, CASH)
        P, A = r["class_plan_rub"], r["class_after_with_funds_rub"]
        self.assertEqual(r["class_short_rub"], round(P - A, 2))
        self.assertAlmostEqual(r["class_short_pct_plan"], (P - A) / P * 100, places=3)
        self.assertTrue(r["class_short_out"])                                       # 500 из 4 000 = 12,5 % > 1 %
        self.assertEqual(r["class_short_pct_plan"], 12.5)
        # решение 9: порог — % плана акций, не % базы: недобор 1,5 % плана (0,6 % базы) при коридоре 1 % — вне коридора
        rows = [("A", 1.6 * M, 40.0, "BALANCE"), ("B", 1.2 * M, 30.0, "BALANCE"), ("C", 0.8 * M, 20.0, "BALANCE"),
                ("D", 0.3 * M, 10.0, "KEEP")]
        r = self.both(snap(rows, 5.5 * M, 0.5 * M), G_NV, CASH)
        self.assertEqual(r["class_short_pct_plan"], 1.5152)
        self.assertLess(r["class_short_rub"] / r["base_rub_portfolio"] * 100, 1.0)
        self.assertTrue(r["class_short_out"])


class FundPassUnit(unittest.TestCase):
    """Проход фонда напрямую (обе копии): порог обязательной части 0,5 ₽, отметка и продажа по своей воле."""

    @staticmethod
    def R(Fc, F=1000.0, P=10000.0, A=9000.0, other=0.0, target=0.0, done=None, lot=1.0):
        fi = {"mode": "fund", "ticker": "SBMX", "f": F, "other": other, "held": {"SBMX": F}, "price": {"SBMX": lot},
              "lot_rub": {"SBMX": lot}, "done": done or {}}
        return {"fund_in": fi, "c_rub": 100.0, "P": P, "A": A, "fund_target": target, "Fc": Fc}

    def both(self, R, W, fu):
        py = gas.fund_pass(R, W, fu)
        with tempfile.TemporaryDirectory(prefix="pbf-") as tmp:
            runner, data = Path(tmp) / "r.js", Path(tmp) / "c.json"
            runner.write_text("const E = require(process.argv[2]); const c = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));"
                              "process.stdout.write(JSON.stringify(E.fundPass(c.R, c.W, c.fu)));", encoding="utf-8")
            data.write_text(json.dumps({"R": R, "W": W, "fu": fu}), encoding="utf-8")
            js = json.loads(subprocess.run([NODE, str(runner), str(ENGINE), str(data)], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(deep_diff(norm(py), js, tol=1e-9), [], "Python ≠ JS")
        return py

    def test_must_threshold(self):
        self.assertEqual((self.both(self.R(100.4), 100.0, 0.0)["trade"], self.both(self.R(100.4), 100.0, 0.0)["must"]), (0, 0))
        o = self.both(self.R(100.6), 100.0, 0.0)
        self.assertEqual((o["trade"], o["why"], o["need_part"]), (-1.0, "sell_need", o["must"]))
        self.assertAlmostEqual(o["must"], 0.6, places=9)

    def test_voluntary_only_class_over(self):
        # класс с фондом 10 000 = P (не выше за коридор 100) при цели фонда 0 — продажи нет, удержание = F
        o = self.both(self.R(0.0, F=1000.0, A=9000.0, target=0.0), 0.0, 0.0)
        self.assertEqual((o["trade"], o["t_keep"]), (0, 1000.0))
        # класс выше плана на 101 > коридора — продажа до плана (101), сверх — class_over
        o = self.both(self.R(0.0, F=1000.0, A=9101.0, target=5000.0), 0.0, 0.0)
        self.assertEqual((o["trade"], o["why"], o["why_over"], o["over_part"], o["t_keep"]), (-101.0, "sell_over", "class_over", 101.0, 899.0))
        # ровно на коридоре — нет
        self.assertEqual(self.both(self.R(0.0, F=1000.0, A=9100.0), 0.0, 0.0)["trade"], 0)
        # прочие фонды — в классе и в месте фонда
        o = self.both(self.R(0.0, F=1000.0, A=8800.0, other=400.0), 0.0, 0.0)
        self.assertEqual((o["trade"], o["t_keep"]), (-200.0, 800.0))

    def test_mark_keeps_must(self):
        o = self.both(self.R(500.0, F=1000.0, A=9500.0, done={"SBMX": 100.0}), 200.0, 0.0)   # класс выше плана на 500
        self.assertEqual((o["trade"], o["why"], o["need_part"], o["over_part"], o["why_over"]), (-300.0, "sell_need", 300.0, 0.0, None))
        o = self.both(self.R(0.0, F=0.0, A=8000.0, done={"SBMX": 100.0}), 0.0, 2000.0)          # покупки по своей воле нет
        self.assertEqual(o["trade"], 0)

    def test_sell_up_to_lot(self):
        o = self.both(self.R(1000.0, F=5000.0, A=4000.0, lot=1500.0), 0.0, 0.0)                # 1 000 → лот 1 500
        self.assertEqual((o["trade"], o["trades"][0]["lots"]), (-1500.0, 1))


class Guard(unittest.TestCase):
    """Сторож: без фондов класса «Акции» режим «кеш» (и вход fund) даёт результат 2.0.0 до рубля на всех сценариях
    первой очереди (tools/tests/test_plan_book_scenarios.py SCEN)."""

    def test_first_queue_unchanged(self):
        import test_plan_book_scenarios as pbs
        bad = []
        for name, (s, g, lim) in pbs.SCEN.items():
            a = gas.run_auto(s, g, None, lim, 1.0, today=TODAY)
            for fund in ({"mode": "cash", "ticker": "SBMX"}, {"mode": "cash"}):
                b = gas.run_auto(s, g, None, lim, 1.0, today=TODAY, fund=fund)
                a2, b2 = copy.deepcopy(a), copy.deepcopy(b)
                a2.pop("fund"), b2.pop("fund")
                d = deep_diff(norm(a2), norm(b2), tol=0.0)
                if d:
                    bad.append((name, d[:3]))
            f = a["fund"]
            if (f["trade_rub"], f["held_rub"], f["money_rub"], f["mode"], f["trades"]) != (0, 0, 0, "cash", []):
                bad.append((name, "fund"))
            if abs(a["class_after_with_funds_rub"] - a["class_after_rub"]) > 0.005:
                bad.append((name, "класс с фондами ≠ книга"))
        self.assertEqual(bad, [])


# ─────────── паритет на случайных портфелях с фондами ───────────
def gen(rng):
    n = rng.randint(2, 7)
    names = "ABCDEFG"[:n]
    ws = [rng.uniform(1, 30) for _ in names]
    tot = sum(ws)
    cap = rng.choice([100, 100, 90, 80])
    ws = [round(w / tot * cap, 1) for w in ws]
    rows, doubt, nv = [], [], []
    for t, w in zip(names, ws):
        rows.append((t, round(rng.uniform(0, 2.0) * w / 100 * 4 * M, -3), w, rng.choice(["BALANCE", "BALANCE", "BUY", "KEEP"])))
        x = rng.random()
        if x < 0.2:
            doubt.append(t)
        elif x < 0.45:
            nv.append(t)
    funds = {}
    for t in ("SBMX", "TMOS", "EQMX", "XOTH"):
        if rng.random() < 0.35:
            funds[t] = round(rng.uniform(0, 0.4) * 4 * M / 2, -1)
    prices = {"SBMX": 10.0, "TMOS": 6.5, "EQMX": 150.0, "XOTH": 1000.0}
    lots = {"SBMX": 1, "TMOS": 1, "EQMX": 10, "XOTH": 1}
    s = snap(rows, round(rng.uniform(4.5, 6.5) * M, -3), round(rng.uniform(0.1, 2.5) * M, -3), funds,
             fund_price=prices, fund_lot=lots)
    sel = rng.choice(["SBMX", "TMOS", "EQMX", None, "OPNR"])
    fund = {"mode": rng.choice(["fund", "fund", "fund", "cash"]), "ticker": sel}
    if sel and rng.random() < 0.3:
        fund["marks"] = {sel: {"status": rng.choice(["done", "order"]), "at": TODAY, "trade_rub": 10_000.0, "lots": 1000}}
    return s, gi(doubt=doubt, no_view=nv), fund


class Parity(unittest.TestCase):
    def test_random_portfolios_with_funds(self):
        rng = random.Random(20261130)
        cases = []
        for i in range(400):
            s, g, fund = gen(rng)
            lim = None if i % 2 else {"default_issuer_limit_pct": 35.0, "issuer_groups": {"GRP": ["A", "B"]},
                                      "issuer_exceptions": {"g": {"issuer": "GRP", "limit_pct": 30.0, "review_date": "2027-12-31"}}}
            cases.append((f"c{i}", s, g, fund, PF, lim, rng.choice([0.5, 1.0, 2.0]), None))
        js = run_js_batch(cases)
        bad, trades_n = [], 0
        for cid, s, g, fund, pf, lim, corr, q in cases:
            py = run_py(s, g, fund, pf, lim, corr, q)
            trades_n += bool(py["fund"]["trades"])
            d = deep_diff(norm(py), js[cid])
            if d:
                bad.append((cid, d[:4]))
        print(f"\n  паритет: {len(cases)} портфелей, со сделкой фонда {trades_n}", file=sys.stderr)
        self.assertGreater(trades_n, 50)
        self.assertEqual(bad, [], "Python ≠ JS")


class ReportBlock(unittest.TestCase):
    """Отчёт советника (build_report_block): строка сделки фонда, класс с фондами, кеш с фондом и предупреждения фонда словами;
    режим «кеш» без фондов — строки фонда нет. Только поля результата."""

    def test_buy_line(self):
        r = run_py(snap(BASE, 5.8 * M, 2.4 * M), G_NV, FUND)
        text = gas.build_report_block(r)
        self.assertIn("**Индексный фонд SBMX: купить 480 000 ₽ — деньги ждущих акций** (SBMX +480 000 ₽, 48000 лот.).", text)
        self.assertIn("В фонде — только деньги бумаг без мнения и доля плана без бумаг; сомнение и слово «ждать» ждут кешем.", text)
        self.assertIn("С фондами класса «Акции» после «Сейчас» — 4 260 000 ₽ (38,7 % портфеля); в индексных фондах списка 0 ₽ → 480 000 ₽.", text)
        self.assertIn("уйдёт в фонд 480 000 ₽", text)
        self.assertIn("из них в фонде 480 000 ₽, кешем 140 000 ₽", text)
        self.assertNotIn("фонда пока нет", text)
        self.assertNotIn("налог", text.lower())
        self.assertEqual(gas.lint_draft(text, {"A", "B", "C", "D"}), [])

    def test_sell_need_and_cash_mode(self):
        s2 = execute(snap(BASE, 5.8 * M, 2.4 * M), run_py(snap(BASE, 5.8 * M, 2.4 * M), G_NV, FUND))
        text = gas.build_report_block(run_py(s2, G_OPEN, FUND))
        self.assertIn("**Индексный фонд SBMX: продать 340 000 ₽ — на докупки** (SBMX −340 000 ₽, 34000 лот.).", text)
        self.assertIn("придёт из фонда 340 000 ₽", text)
        plain = gas.build_report_block(run_py(snap(BASE, 5.8 * M, 2.4 * M), G_NV, CASH))
        self.assertNotIn("Индексный фонд", plain)
        self.assertNotIn("С фондами класса", plain)
        self.assertNotIn("в фонд", plain)

    def test_sell_need_over_part(self):
        """Продажа на докупки с частью сверх обязательной больше минимальной сделки (0,25 коридора в рублях) — «, из них N —
        класс выше плана», как строка фонда во вьюере; часть не больше минимальной сделки — без хвоста."""
        rows = [("A", 1.76 * M, 40.0, "BALANCE"), ("B", 1.32 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
                ("D", 0.44 * M, 10.0, "KEEP")]
        r = run_py(snap(rows, 6.05 * M, 0.55 * M, {"SBMX": 0.48 * M, "XOTH": 0.3 * M}), G_NV, FUND)
        self.assertEqual((r["fund"]["why"], r["fund"]["over_part_rub"]), ("sell_need", 180000.0))
        self.assertIn("**Индексный фонд SBMX: продать 228 000 ₽ — на докупки, из них 180 000 ₽ — класс выше плана** (SBMX −228 000 ₽",
                      gas.build_report_block(r))
        fake = {"class_plan_rub": 4_000_000.0, "corridor_pct": 1.0,
                "fund": {"why": "sell_need", "trades": [{"ticker": "SBMX", "rub": -50000.0, "lots": 5000}]}}
        for op, tail in ((10000.0, False), (10000.01, True), (0.0, False)):   # минимальная сделка 0,25 × 40 000 = 10 000 ₽
            line = gas.fund_report_lines({**fake, "fund": {**fake["fund"], "over_part_rub": op}})[0]
            self.assertEqual("класс выше плана" in line, tail, (op, line))

    def test_warnings_in_words(self):
        r = run_py(snap(BASE, 5.8 * M, 2.4 * M), G_NV, {"mode": "fund", "ticker": None})   # авто: фонд по умолчанию
        text = gas.build_report_block(r)
        self.assertIn("**Индексный фонд TMOS: купить 480 000 ₽ — деньги ждущих акций**", text)
        self.assertNotIn("не выбран", text)
        self.assertNotIn("fund_not_selected", gas.FUND_WARN_RU)
        r = run_py(snap(BASE, 5.8 * M, 2.4 * M), G_NV, FUND, pf={"SBMX": {"class": "Облигация", "in_rebalance": True}})
        self.assertIn("⚠️ У фонда SBMX в плане не стоит класс «Акции» (или он вне балансировки) — расчёт идёт кешем; "
                      "проставьте класс на вкладке «Фонды».", gas.build_report_block(r))


if __name__ == "__main__":
    unittest.main(verbosity=1)
