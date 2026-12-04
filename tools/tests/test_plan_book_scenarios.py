#!/usr/bin/env python3
"""Сценарии «Сейчас» от плана акций (docs/investment/plan-book-spec.md §5.1) — обе копии движка против модели.

Каждая строка таблицы §5.1 — отдельный тест: условный портфель (тыс. ₽, цена 1 000 ₽, лот 1), обе копии движка
(skills/ru-portfolio-advisor/scripts/gate_aware_sizing.run_auto и tools/assets/rebalance-engine.js runAuto) и числа
эталонной модели (tools/tests/fixtures/plan-book/reference_model.py → model-scenarios.json; модель пересобирает
фикстуру сама, движок в неё не пишет): сделки по бумагам, доля денег k, «ждёт» по видам, доля плана без бумаг, цель
фонда, «слово мешает» (со словом «докупать»), лимит (пометка, срез, база), повтор после исполнения — ноль.
Закрытие докупки — настоящим решением: «сократить» (сомнение), «наблюдать» с причиной «жду отчёта» (нет мнения);
первая покупка без решения — «новая, без разбора» (нет мнения). Плюс: отметки status_mark (сумма, отмена, срок заявки,
новый снапшот), коридор 0,25 и 3 %, Д5 (закрытая не покупается), Д6 (свёртка строк), Д8 (нет доли класса).
Ещё: Б6 (лимит-исключение эмитента по «сегодня»), Б8 (строка с количеством 0 и закрывающим решением не покупается), Б9 (нет цены —
сделки нет), Б10 (мусорная дата отметки — не читается, предупреждение). Нет node — тест ПАДАЕТ (паритет обязателен).
Без сети. Запуск: python3 tools/tests/test_plan_book_scenarios.py
"""
import copy
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills/ru-portfolio-advisor/scripts"))
sys.path.insert(0, str(REPO / "_shared-references"))
import gate_aware_sizing as gas  # noqa: E402

ENGINE = REPO / "tools/assets/rebalance-engine.js"
MODEL = json.loads((REPO / "tools/tests/fixtures/plan-book/model-scenarios.json").read_text(encoding="utf-8"))
NODE = shutil.which("node")
if not NODE:
    raise SystemExit("нет node: паритет Python ↔ JS не проверить — тест не может пройти молча (поставьте node)")
M = 1_000_000
TODAY = "2026-11-30"
LIM_AB = {"default_issuer_limit_pct": 100.0, "issuer_groups": {"AB": ["A", "B"]},
          "issuer_exceptions": {"ab": {"issuer": "AB", "limit_pct": 60.0, "review_date": "2027-12-31"}}}


# ─────────── портфель и решения ───────────
def snap(rows, bonds, cash, cls_pct=0.40, cash_pct=0.05):
    """rows: [(тикер, рубли, доля плана %|None, слово)]. Цена 1 000 ₽, лот 1 (как модель)."""
    book = sum(v for _, v, _, _ in rows)
    nav = book + bonds + cash
    hs, per = [], {}
    for t, v, w, word in rows:
        hs.append({"ticker": t, "asset_type": "stock", "value_rub": float(v), "account": "main", "current_price": 1000.0,
                   "lot_size": 1, "current_price_source": "moex_iss", "qty": v / 1000})
        per[t] = {"real_share_pct": round(v / book * 100, 4) if book else 0.0, "planned_share_pct": w, "user_plan": word}
    return {"as_of_date": "2026-11-30", "holdings": hs, "ref_actual": {"per_ticker": per},
            "balance_summary": {"total_current_rub_excl_iis": float(nav), "total_current_rub": float(nav), "goals_matrix": [
                {"Валюта": "RUB", "Бумага": "Акция", "Доля план": cls_pct, "Планы": cls_pct * nav, "Сейчас": float(book)},
                {"Валюта": "RUB", "Бумага": "Кеш", "Доля план": cash_pct, "Планы": cash_pct * nav, "Сейчас": float(cash)},
                {"Валюта": "RUB", "Бумага": "Облигация", "Доля план": 1 - cls_pct - cash_pct, "Сейчас": float(bonds)}]}}


def _gm(s, cls):
    return next(r for r in s["balance_summary"]["goals_matrix"] if r["Валюта"] == "RUB" and r["Бумага"] == cls)


def recompute(s):
    book = sum(h["value_rub"] for h in s["holdings"] if h["asset_type"] == "stock")
    for h in s["holdings"]:
        s["ref_actual"]["per_ticker"][h["ticker"]]["real_share_pct"] = round(h["value_rub"] / book * 100, 4) if book else 0.0
    _gm(s, "Акция")["Сейчас"] = book
    return s


def execute(s, res):
    """Идеальное исполнение результата: рубли бумаг += сделка, кеш −= сумма сделок (как execute4 модели)."""
    s = copy.deepcopy(s)
    tr = {r["ticker"]: r["delta_rub"] for r in res["rows"] if r["delta_rub"]}
    price = {r["ticker"]: r["price"] for r in res["rows"]}
    for h in s["holdings"]:
        if h["ticker"] in tr:
            h["value_rub"] = max(0.0, h["value_rub"] + tr.pop(h["ticker"]))
    for t, v in tr.items():                       # первая покупка — новая строка
        s["holdings"].append({"ticker": t, "asset_type": "stock", "value_rub": v, "account": "main", "lot_size": 1,
                              "current_price": price[t], "current_price_source": "moex_iss", "qty": v / price[t]})
    _gm(s, "Кеш")["Сейчас"] -= sum(r["delta_rub"] for r in res["rows"] if r["delta_rub"])
    return recompute(s)


def withdraw(s, amt):
    s = copy.deepcopy(s)
    cs = _gm(s, "Кеш")
    take = min(cs["Сейчас"], amt)
    cs["Сейчас"] -= take
    _gm(s, "Облигация")["Сейчас"] -= amt - take
    s["balance_summary"]["total_current_rub_excl_iis"] -= amt
    return recompute(s)


def dec(key, verdict, **extra):
    return dict({"schema_version": "decision@1", "id": f"2026-11-20T1000-{key}", "key": key, "verdict": verdict,
                 "target_pct": None, "review_by": "2027-02-01", "note": "синтетика", "confidence": None,
                 "conditions_created": [], "conditions_resolved": [], "author": "advisor",
                 "source": {"kind": "report", "doc": None, "mode_codes": [], "stress_id": None},
                 "recorded_at": "2026-11-20T10:00:00+03:00"}, **extra)


def gi(doubt=(), no_view=(), extra=()):
    """Закрытая докупка: «сократить» — сомнение; «наблюдать» + hold_reason «жду отчёта» — нет мнения."""
    ds = [dec(t, "TRIM") for t in doubt] + [dec(t, "WATCH", hold_reason="await_report") for t in no_view] + list(extra)
    return {"decisions": ds, "security_attrs": {"schema_version": "security-attrs@1", "by_key": {}}, "reviews": {}}


BASE = [("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
        ("D", 0.3 * M, 10.0, "KEEP")]
SI = [("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE"),
      ("D", 0.3 * M, 10.0, "BALANCE")]
SJ = [("A", 2.4 * M, 60.0, "BALANCE"), ("B", 1.4 * M, 35.0, "BALANCE"), ("C", 0.05 * M, 5.0, "BALANCE")]
SL = [("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.4 * M, 20.0, "BALANCE")]
SU = [("A", 1.2 * M, 40.0, "KEEP"), ("B", 0.9 * M, 30.0, "KEEP"), ("C", 0.4 * M, 20.0, "BALANCE"), ("D", 0.3 * M, 10.0, "KEEP")]
C_DOUBT = gi(doubt=["C"])
NONE = gi()


def with_d(rows, v, w, word):
    return [x if x[0] != "D" else ("D", v, w, word) for x in rows]


def first_buy_snap():
    s = snap(SL, bonds=5.5 * M, cash=2.0 * M)
    s["ref_actual"]["per_ticker"]["E"] = {"planned_share_pct": 10.0, "user_plan": "BUY"}
    s["ref_model"] = {"positions": [{"ticker": "E", "current_price_rub": 500.0}]}
    return s


# (снапшот, входы гейта, лимиты, доп. опции) по имени строки модели
SCEN = {
    "а": (snap(BASE, 5.8 * M, 1.4 * M), C_DOUBT, None),
    "б": (snap(with_d(BASE, 0.3 * M, 10.0, "BALANCE"), 5.8 * M, 1.4 * M), C_DOUBT, None),
    "в": (snap(BASE, 5.8 * M, 11.4 * M), C_DOUBT, None),
    "г": (snap(BASE, 5.8 * M, 0.4 * M), C_DOUBT, None),
    "д": (snap([(t, v * 0.7, w, wd) for t, v, w, wd in BASE], 5.8 * M * 0.95, 1.4 * M), C_DOUBT, None),
    "е": (snap([(t, v * 1.3, w, wd) for t, v, w, wd in BASE], 5.8 * M, 1.4 * M), C_DOUBT, None),
    "ж": (snap(SJ, 5.15 * M, 1.0 * M), C_DOUBT, None),
    "ж'": (snap(SJ, 5.15 * M, 1.0 * M), NONE, None),
    "з": (snap([(t, v, w, "KEEP") for t, v, w, _ in BASE], 5.8 * M, 1.4 * M), NONE, None),
    "и": (snap(SI, 5.2 * M, 2.0 * M), NONE, None),
    "и'": (snap(with_d(SI, 0.39 * M, 10.0, "BALANCE"), 5.11 * M, 2.0 * M), NONE, None),
    "к": (snap([("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 1.2 * M, 20.0, "KEEP"),
                ("D", 0.3 * M, 10.0, "KEEP")], 5.4 * M, 1.4 * M), NONE, None),
    "к'": (snap([("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 2.4 * M, 20.0, "KEEP"),
                 ("D", 0.3 * M, 10.0, "KEEP")], 4.2 * M, 1.4 * M), NONE, None),
    "к'' полоса": (snap([("A", 2.0 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("C", 0.85 * M, 20.0, "KEEP"),
                        ("D", 0.3 * M, 10.0, "KEEP")], 4.95 * M, 1.0 * M), NONE, None),
    "л": (snap(SL, 5.5 * M, 2.0 * M), NONE, None),
    "л'": (snap(SL, 5.5 * M, 2.0 * M), C_DOUBT, None),
    "м BCD": (snap(SI, 5.2 * M, 2.0 * M), gi(no_view="BCD"), None),
    "м CD": (snap(SI, 5.2 * M, 2.0 * M), gi(no_view="CD"), None),
    "м D": (snap(SI, 5.2 * M, 2.0 * M), gi(no_view="D"), None),
    "м —": (snap(SI, 5.2 * M, 2.0 * M), NONE, None),
    "о": (snap(BASE, 6.4 * M, 0.8 * M), C_DOUBT, None),
    "р 45 %": (snap(BASE, 5.8 * M, 1.4 * M, cls_pct=0.45), C_DOUBT, None),
    "т D 0 KEEP": (snap(with_d(BASE, 0.3 * M, 0.0, "KEEP"), 5.8 * M, 1.4 * M), C_DOUBT, None),
    "т D 0 BALANCE": (snap(with_d(BASE, 0.3 * M, 0.0, "BALANCE"), 5.8 * M, 1.4 * M), C_DOUBT, None),
    "у": (snap(SU, 5.8 * M, 1.4 * M), C_DOUBT, None),
    "у'": (snap([(t, v, w, "BALANCE" if t in "ABD" else wd) for t, v, w, wd in SU], 5.8 * M, 1.4 * M), C_DOUBT, None),
    "у-нет денег": (snap(SU, 6.7 * M, 0.5 * M), C_DOUBT, None),
    "ф": (first_buy_snap(), C_DOUBT, None),
    "ф'": (first_buy_snap(), gi(doubt=["C"], extra=[dec("E", "BUY")]), None),
    # А3: класс ниже плана, денег хватает — перевес A не режется («ждёт» со знаком минус, класс ниже плана)
    "А3 перевес при классе ниже плана": (snap([("A", 2.0 * M, 40.0, "BALANCE"), ("B", 0.5 * M, 30.0, "BALANCE"),
                                               ("C", 0.4 * M, 20.0, "BALANCE"), ("D", 0.3 * M, 10.0, "KEEP")],
                                              5.4 * M, 1.4 * M), C_DOUBT, None),
    # А5: свободного кеша 15 тыс. — доли 8,6 и 6,4 тыс. меньше минимальной сделки 10 тыс.; второй проход — A целыми лотами
    "А5 мелочь": (snap(BASE, 6.685 * M, 0.515 * M), C_DOUBT, None),
}
for _w in ("BALANCE", "KEEP", "BUY", "SELL"):
    # класс ниже плана: база лимита — план акций (А2), группа 52,5 % — среза нет
    SCEN[f"лимит AB 60 %, A «{_w}»"] = (snap([("A", 1.2 * M, 40.0, _w), ("B", 0.9 * M, 30.0, "KEEP"),
                                              ("C", 0.4 * M, 20.0, "BALANCE"), ("D", 0.3 * M, 10.0, "KEEP")],
                                             5.8 * M, 1.4 * M), C_DOUBT, LIM_AB)
    # класс на плане: группа 75 % книги — срез до 60 % у «привести к плану» и «продать», пометка у остальных
    SCEN[f"лимит AB 60 % (класс на плане), A «{_w}»"] = (snap([("A", 2.0 * M, 40.0, _w), ("B", 1.0 * M, 30.0, "KEEP"),
                                                             ("C", 0.6 * M, 20.0, "BALANCE"), ("D", 0.4 * M, 10.0, "KEEP")],
                                                            5.5 * M, 0.5 * M), C_DOUBT, LIM_AB)


# ─────────── две копии движка ───────────
def run_py(s, g, limits=None, **kw):
    return gas.run_auto(s, g, None, limits, kw.pop("corridor", 1.0), today=TODAY, **kw)


JS_BATCH = r"""
const E = require(process.argv[2]);
const cases = JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'));
const out = {};
for (const c of cases) {
  try { out[c.id] = E.runAuto(c.snap, c.gi, null, c.opts); } catch (e) { out[c.id] = { error: String(e.message || e) }; }
}
process.stdout.write(JSON.stringify(out));
"""


def run_js_batch(cases):
    """cases: [(id, снапшот, входы гейта, лимиты, {corridor, marks, ...})] → {id: результат}."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="pbs-") as tmp:
        runner, data = Path(tmp) / "r.js", Path(tmp) / "c.json"
        runner.write_text(JS_BATCH, encoding="utf-8")
        payload = []
        for cid, s, g, limits, kw in cases:
            opts = {"limits": limits, "today": TODAY, "corridorPct": kw.get("corridor", 1.0)}
            if kw.get("marks") is not None:
                opts["marks"] = kw["marks"]
            if kw.get("plan_funds") is not None:
                opts["planFunds"] = kw["plan_funds"]
            if kw.get("today") is not None:
                opts["today"] = kw["today"]
            payload.append({"id": cid, "snap": s, "gi": g, "opts": opts})
        data.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        p = subprocess.run([NODE, str(runner), str(ENGINE), str(data)], capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            raise RuntimeError(p.stderr[-2000:])
        return json.loads(p.stdout)


def trades(res):
    return {r["ticker"]: r["delta_rub"] for r in res["rows"] if r["delta_rub"]}


def close(a, b, tol=1.0):
    return a is not None and b is not None and abs(a - b) <= tol


# Поля паритета Python ↔ JS (рубли — до копейки, с допуском на округление)
ROW_EXACT = ("category", "direction", "lots", "reason", "unblock_by", "user_plan", "frozen", "frozen_reason",
             "first_buy", "wait_why", "over_why", "out_of_corridor", "open_doubt", "status_mark", "no_reversal", "price_source", "lot_known")
ROW_NUM = ("current_rub", "target_rub", "delta_rub", "trade_rub", "plan_rub", "need_rub", "wait_rub",
           "word_trade_rub", "over_word_rub", "above_limit_pct", "limit_trim_rub", "fact_pct")


def parity_diff(py, js):
    out = []
    if "error" in js:
        return [f"JS: {js['error']}"]
    for k in ("buy_rub", "sell_rub", "class_plan_rub", "class_after_rub", "base_rub_portfolio"):
        if not close(py.get(k), js.get(k), 0.011):
            out.append(f"{k}: {py.get(k)} ≠ {js.get(k)}")
    for blk in ("gap", "funding", "fund", "word_blocks", "limits"):
        if json.dumps(py.get(blk), sort_keys=True) != json.dumps(js.get(blk), sort_keys=True):
            a, b = py.get(blk) or {}, js.get(blk) or {}
            for k in sorted(set(a) | set(b)):
                x, y = a.get(k), b.get(k)
                if isinstance(x, (int, float)) and isinstance(y, (int, float)) and not isinstance(x, bool):
                    if abs(x - y) > 0.011:
                        out.append(f"{blk}.{k}: {x} ≠ {y}")
                elif x != y:
                    out.append(f"{blk}.{k}: {x} ≠ {y}")
    if py.get("warnings") != js.get("warnings"):
        out.append(f"warnings: {py.get('warnings')} ≠ {js.get('warnings')}")
    pr, jr = {r["ticker"]: r for r in py["rows"]}, {r["ticker"]: r for r in js["rows"]}
    if sorted(pr) != sorted(jr):
        return out + [f"строки: {sorted(pr)} ≠ {sorted(jr)}"]
    for t in pr:
        for f in ROW_EXACT:
            if pr[t].get(f) != jr[t].get(f):
                out.append(f"{t}.{f}: {pr[t].get(f)!r} ≠ {jr[t].get(f)!r}")
        for f in ROW_NUM:
            x, y = pr[t].get(f), jr[t].get(f)
            if (x is None) != (y is None) or (x is not None and abs(x - y) > 0.011):
                out.append(f"{t}.{f}: {x} ≠ {y}")
    return out


class Base(unittest.TestCase):
    JS = {}

    @classmethod
    def setUpClass(cls):
        cls.PY = {}
        cases = []
        for name, (s, g, lim) in SCEN.items():
            cls.PY[name] = run_py(s, g, lim)
            cases.append((name, s, g, lim, {}))
            rep = execute(s, cls.PY[name])
            cls.PY[name + " / повтор"] = run_py(rep, g, lim)
            cases.append((name + " / повтор", rep, g, lim, {}))
        cls.JS = run_js_batch(cases)

    def check_model(self, name, res, m):
        self.assertEqual({t: round(v) for t, v in trades(res).items()}, {t: round(v) for t, v in m["trade"].items()},
                         f"{name}: сделки")
        self.assertTrue(close(res["class_plan_rub"], m["P"]), f"{name}: P {res['class_plan_rub']} ≠ {m['P']}")
        self.assertTrue(close(res["funding"]["share_rub"], m["C"]), f"{name}: C")
        self.assertTrue(abs(res["funding"]["k"] - m["k"]) < 1e-3, f"{name}: k {res['funding']['k']} ≠ {m['k']}")
        self.assertTrue(close(res["class_after_rub"], m["A"]), f"{name}: книга после")
        for k_, v in m["gap"].items():
            self.assertTrue(close(res["gap"][k_], v), f"{name}: ждёт {k_} {res['gap'][k_]} ≠ {v}")
        for k_ in gas.GAP_KINDS:
            if k_ not in m["gap"]:
                self.assertTrue(close(res["gap"][k_], 0.0), f"{name}: ждёт {k_} {res['gap'][k_]} ≠ 0")
        self.assertTrue(close(res["gap"]["unalloc"], max(0.0, m["unalloc"])), f"{name}: доля без бумаг")
        self.assertTrue(close(res["fund"]["target_rub"], m["fund"]), f"{name}: цель фонда")
        word = {r["ticker"]: r["word_trade_rub"] for r in res["rows"] if r["word_trade_rub"] is not None}
        self.assertEqual({t: round(v) for t, v in word.items()}, {t: round(v) for t, v in m["word"].items()},
                         f"{name}: слово мешает")
        # тождество «ждёт»: Σ видов + без бумаг − выше плана − сверх 100 % = P − класс после сделок (1 ₽)
        g = res["gap"]
        ident = sum(g[k_] for k_ in gas.GAP_KINDS) + g["unalloc"] - g["over"] - g["over_100"]
        self.assertTrue(close(ident, g["total"], 1.0), f"{name}: тождество {ident} ≠ {g['total']}")
        if "above" in m:
            self.assertEqual({t: round(v, 2) for t, v in res["limits"]["above"].items()},
                             {t: round(v, 2) for t, v in m["above"].items()}, f"{name}: выше лимита")
            self.assertEqual({t: round(v) for t, v in res["limits"]["trims"].items()},
                             {t: round(v) for t, v in m["trims"].items()}, f"{name}: срез по лимиту")
            self.assertEqual(res["limits"]["base"], m["above_base"], f"{name}: база пометки «выше лимита»")

    def scenario(self, name):
        py = self.PY[name]
        self.check_model(name, py, MODEL[name])
        rep = self.PY[name + " / повтор"]
        self.assertEqual(trades(rep), {}, f"{name}: повтор после исполнения — ноль (н)")
        self.assertEqual(parity_diff(py, self.JS[name]), [], f"{name}: Python ≠ JS")
        self.assertEqual(parity_diff(rep, self.JS[name + " / повтор"]), [], f"{name} / повтор: Python ≠ JS")


def _make(name):
    def t(self):
        self.scenario(name)
    t.__doc__ = f"§5.1 строка «{name}»: числа модели, повтор — ноль, Python = JS"
    return t


for _i, _n in enumerate(SCEN):
    setattr(Base, f"test_s{_i:02d}", _make(_n))


class Chains(unittest.TestCase):
    """Сценарии, собранные исполнением предыдущего: о+300, п (изъятие после «а» и «и»), х (пила цены после «и»)."""

    def both(self, s, g, lim=None, **kw):
        py = run_py(s, g, lim, **dict(kw))
        js = run_js_batch([("x", s, g, lim, kw)])["x"]
        self.assertEqual(parity_diff(py, js), [], "Python ≠ JS")
        return py

    def test_o_plus_300(self):
        s0, g, _ = SCEN["о"]
        s = execute(s0, run_py(s0, g))
        _gm(s, "Кеш")["Сейчас"] += 300_000
        s["balance_summary"]["total_current_rub_excl_iis"] += 300_000
        r = self.both(recompute(s), g)
        self.assertEqual(trades(r), MODEL["о+300"]["trade"])
        self.assertTrue(abs(r["funding"]["k"] - MODEL["о+300"]["k"]) < 1e-3)
        self.assertEqual(trades(run_py(execute(s, r), g)), {}, "повтор — ноль")

    def test_p_withdrawals(self):
        for nm0 in ("а", "и"):
            s0, g, _ = SCEN[nm0 if nm0 == "а" else "м —"]
            done = execute(s0, run_py(s0, g))
            for amt in (1e6, 2e6, 3e6):
                name = f"п −{int(amt / 1000)} после {nm0}"
                with self.subTest(name):
                    r = self.both(withdraw(done, amt), g)
                    self.assertEqual({t: round(v) for t, v in trades(r).items()},
                                     {t: round(v) for t, v in MODEL[name]["trade"].items()}, name)
                    self.assertTrue(close(r["class_after_rub"], MODEL[name]["A"]), name)

    def test_x_saw(self):
        """х: после «и» цена A +3 %, −3 %, −1 %, +1,5 %, +3 % — сделка только при выходе за коридор."""
        s0, g, _ = SCEN["м —"]
        s = execute(s0, run_py(s0, g))
        for m, exp in zip((1.03, 1 / 1.03, 0.99, 1.015, 1.03), MODEL["х"]["seq"]):
            for h in s["holdings"]:
                if h["ticker"] == "A":
                    h["value_rub"] *= m
                    s["balance_summary"]["total_current_rub_excl_iis"] += h["value_rub"] * (1 - 1 / m)
            recompute(s)
            r = self.both(s, g)
            self.assertEqual({t: round(v) for t, v in trades(r).items()}, {t: round(v) for t, v in exp.items()}, m)
            s = execute(s, r)


class Marks(unittest.TestCase):
    """Отметки status_mark (§4.4): сумма, отмена, срок заявки, новый снапшот."""

    def run_both(self, s, g, marks, today=TODAY):
        py = gas.run_auto(s, g, None, None, 1.0, today=today, marks=marks)
        js = run_js_batch([("m", s, g, None, {"marks": marks})])["m"] if today == TODAY else None
        if js is not None:
            self.assertEqual(parity_diff(py, js), [], "Python ≠ JS")
        return py

    def test_done_mark(self):
        s, g, _ = SCEN["а"]
        self.assertEqual(trades(self.run_both(s, g, None)), MODEL["с без отметки"]["trade"])
        mark = {"A": {"status": "done", "at": "2026-11-30T12:00:00+03:00", "trade_rub": 400000.0, "lots": 400,
                      "engine_version": gas.ENGINE_VERSION}}
        r = self.run_both(s, g, mark)
        self.assertEqual(trades(r), MODEL["с с отметкой"]["trade"])
        a = {x["ticker"]: x for x in r["rows"]}["A"]
        self.assertTrue(a["status_mark"]["applied"])
        self.assertEqual(r["funding"]["done_rub"], 400000.0)
        self.assertIn("done_after_snapshot", r["warnings"])
        # отмена отметки — вычет снят сразу (отметки нет)
        self.assertEqual(trades(self.run_both(s, g, {})), MODEL["с без отметки"]["trade"])

    def test_partial_mark_rest_is_marked_not_corridor(self):
        """Отметка «сделал» на часть недобора (A +100 из 400): остаток 300 — далеко за коридором 40, но бумага до нового
        снапшота не торгуется → вид «ждёт» marked («отмечено — до нового снапшота»), не «коридор»."""
        s, g, _ = SCEN["а"]
        mark = {"A": {"status": "done", "at": "2026-11-30", "trade_rub": 100000.0, "lots": 100}}
        r = self.run_both(s, g, mark)
        a = {x["ticker"]: x for x in r["rows"]}["A"]
        self.assertEqual((a["wait_why"], a["wait_rub"], r["gap"]["marked"], r["gap"]["corridor"]), ("marked", 300000.0, 300000.0, 0.0))
        self.assertNotIn("A", trades(r))

    def test_mark_before_snapshot_not_applied(self):
        s, g, _ = SCEN["а"]
        mark = {"A": {"status": "done", "at": "2026-11-29", "trade_rub": 400000.0}}
        r = self.run_both(s, g, mark)
        self.assertEqual(trades(r), MODEL["с без отметки"]["trade"])   # новый снапшот уже содержит сделку
        self.assertFalse({x["ticker"]: x for x in r["rows"]}["A"]["status_mark"]["applied"])

    def test_order_expires_after_three_trading_days(self):
        s, g, _ = SCEN["а"]
        mark = {"A": {"status": "order", "at": "2026-11-30", "trade_rub": 400000.0}}
        self.assertEqual(trades(self.run_both(s, g, mark)), MODEL["с с отметкой"]["trade"])
        live = gas.run_auto(s, g, None, None, 1.0, today="2026-12-03", marks=mark)      # 3 торговых дня — ещё вычет
        self.assertEqual(trades(live), MODEL["с с отметкой"]["trade"])
        gone = gas.run_auto(s, g, None, None, 1.0, today="2026-12-04", marks=mark)      # 4-й — вычет снят
        self.assertEqual(trades(gone), MODEL["с без отметки"]["trade"])
        self.assertIn("order_expired:A", gone["warnings"])
        self.assertTrue({x["ticker"]: x for x in gone["rows"]}["A"]["status_mark"]["expired"])


class Corridor(unittest.TestCase):
    """Коридор из настройки: 0,25 % и 3 % плана акций (§4.3) — обе копии, сделки по коридору."""

    def test_corridor_bounds(self):
        s, g, _ = SCEN["м —"]
        done = execute(s, run_py(s, g))
        _gm(done, "Кеш")["Сейчас"] += 400_000           # пополнение: P 4 160 тыс., у A недобор 88 тыс. (2,1 % плана)
        done["balance_summary"]["total_current_rub_excl_iis"] += 400_000
        for h in done["holdings"]:
            if h["ticker"] == "A":
                h["value_rub"] *= 0.985
        recompute(done)
        r025 = run_py(done, g, corridor=0.25)
        r3 = run_py(done, g, corridor=3.0)
        self.assertEqual(r025["corridor_pct"], 0.25)
        self.assertIn("A", trades(r025))                 # 2,1 % > 0,25 % — докупка
        self.assertEqual(trades(r3), {})                 # 2,1 % < 3 % — в коридоре
        self.assertTrue(r3["gap"]["corridor"] > 0)
        js = run_js_batch([("a", done, g, None, {"corridor": 0.25}), ("b", done, g, None, {"corridor": 3.0})])
        self.assertEqual(parity_diff(r025, js["a"]), [])
        self.assertEqual(parity_diff(r3, js["b"]), [])

    def test_cli_corridor_validation(self):
        self.assertEqual(gas.parse_corridor("0.25"), 0.25)
        self.assertEqual(gas.parse_corridor(3), 3.0)
        for bad in ("0.2", "3.05", "x"):
            with self.assertRaises(gas.GateAwareSizingError):
                gas.parse_corridor(bad)


class Guards(unittest.TestCase):
    """Сохраняемые защиты §1: Д5 (закрытая не покупается), Д6 (свёртка строк), Д8 (нет доли класса)."""

    def test_d5_closed_never_bought(self):
        for name, (s, g, lim) in SCEN.items():
            closed = {d["key"] for d in g["decisions"] if d["verdict"] in ("TRIM", "WATCH")}
            for t, v in trades(run_py(s, g, lim)).items():
                self.assertFalse(v > 0 and t in closed, f"{name}: куплена закрытая {t}")

    def test_d6_two_rows_fold(self):
        s, g, _ = SCEN["а"]
        s2 = copy.deepcopy(s)
        a = next(h for h in s2["holdings"] if h["ticker"] == "A")
        a["value_rub"] = 700_000.0
        s2["holdings"].append(dict(a, value_rub=500_000.0, qty=500))
        r = run_py(s2, g)
        self.assertEqual(trades(r), trades(run_py(s, g)))
        self.assertEqual([x["ticker"] for x in r["rows"]].count("A"), 1)
        self.assertEqual(parity_diff(r, run_js_batch([("d6", s2, g, None, {})])["d6"]), [])

    def test_d8_no_class_share(self):
        s, g, _ = SCEN["а"]
        s2 = copy.deepcopy(s)
        row = _gm(s2, "Акция")
        row.pop("Доля план")
        row.pop("Планы")
        with self.assertRaises(gas.GateAwareSizingError) as e:
            run_py(s2, g)
        self.assertIn(gas.NO_CLASS_PLAN, str(e.exception))
        self.assertIn(gas.NO_CLASS_PLAN, run_js_batch([("d8", s2, g, None, {})])["d8"].get("error", ""))

    def test_excluded_fund_and_class_rows_parity(self):
        """Фонд вне балансировки (plan.funds, in_rebalance: false) уходит из базы и из факта своего класса; план и факт
        классов — из class_plan_vs_fact снапшота (кеш не оценка). Python = JS."""
        s, g, _ = SCEN["а"]
        s2 = copy.deepcopy(s)
        s2["holdings"].append({"ticker": "FIN", "asset_type": "fund", "value_rub": 500_000.0, "account": "main"})
        s2["balance_summary"]["total_current_rub_excl_iis"] += 500_000
        s2["balance_summary"]["class_plan_vs_fact"] = [
            {"class": "Акции", "target_pct": 40.0, "actual_rub": 2_800_000.0}, {"class": "Кеш", "target_pct": 5.0, "actual_rub": 1_400_000.0},
            {"class": "Облигация", "target_pct": 55.0, "actual_rub": 5_800_000.0}, {"class": "Другое", "target_pct": 0.0, "actual_rub": 500_000.0}]
        funds = {"FIN": {"in_rebalance": False, "class": "Другое"}}
        py = gas.run_auto(s2, g, None, None, 1.0, today=TODAY, plan_funds=funds)
        self.assertEqual((py["base_rub_portfolio"], py["class_plan_rub"]), (10_000_000.0, 4_000_000.0))
        self.assertFalse(py["funding"]["estimate"])
        self.assertEqual(trades(py), MODEL["а"]["trade"])
        js = run_js_batch([("f", s2, g, None, {"plan_funds": funds})])["f"]
        self.assertEqual(parity_diff(py, js), [])

    def test_class_plan_zero_warning(self):
        s, g, _ = SCEN["а"]
        r = run_py(snap(BASE, 5.8 * M, 1.4 * M, cls_pct=0.0), g)
        self.assertEqual(r["warnings"][0], "class_plan_zero")
        self.assertTrue(all(v < 0 for v in trades(r).values()))


class AuditFixes(unittest.TestCase):
    """Дефекты аудита (обе копии): Б6 лимит-исключение эмитента по «сегодня», Б8 строка с количеством 0 и закрывающим решением, Б9 нет
    цены, Б10 мусорная дата отметки. Каждый случай падал до правки."""
    LIMS = {"default_issuer_limit_pct": 10.0, "issuer_groups": {"GRPA": ["GRPA", "GRPB"]},
            "issuer_exceptions": {"grpa": {"issuer": "GRPA", "limit_pct": 30.0, "review_date": "2027-01-31"}}}

    def both(self, s, g, lim=None, today=TODAY, marks=None):
        py = gas.run_auto(s, g, None, lim, 1.0, today=today, marks=marks)
        js = run_js_batch([("x", s, g, lim, {"today": today, "marks": marks})])["x"]
        self.assertEqual(parity_diff(py, js), [], "Python ≠ JS")
        return py

    def test_b6_issuer_exception_limit_by_today(self):
        """Лимит-исключение эмитента 30 % до даты пересмотра включительно — по дню расчёта, не по дате снапшота: на следующий
        день после пересмотра — уже лимит по умолчанию 10 % (группа 17,9 % книги — выше лимита); в день пересмотра — ещё 30 %
        (пометки нет)."""
        s = snap([("GRPA", 0.8 * M, 10.0, "KEEP"), ("GRPB", 0.2 * M, 8.0, "KEEP"), ("A", 2.3 * M, 41.0, "KEEP"),
                  ("B", 2.3 * M, 41.0, "KEEP")], 4.84 * M, 0.56 * M, cls_pct=0.5)
        on = self.both(s, NONE, self.LIMS, today="2027-01-31")
        after = self.both(s, NONE, self.LIMS, today="2027-02-01")
        self.assertNotIn("GRPA", on["limits"]["above"])
        self.assertIn("GRPA", after["limits"]["above"])

    def test_b8_zero_qty_row_with_closing_decision_not_bought(self):
        """Строка позиции с количеством 0 и решением «сократить» / «продать» / «наблюдать» не покупается (Д5)."""
        for verdict in ("TRIM", "SELL", "WATCH"):
            with self.subTest(verdict=verdict):
                s = snap([("A", 1.2 * M, 40.0, "BALANCE"), ("B", 0.9 * M, 30.0, "BALANCE"), ("Z", 0.0, 20.0, "BALANCE"),
                          ("D", 0.3 * M, 10.0, "KEEP")], 5.4 * M, 1.8 * M)
                r = self.both(s, gi(extra=[dec("Z", verdict)]))
                z = {x["ticker"]: x for x in r["rows"]}["Z"]
                self.assertIsNone(z["delta_rub"])
                self.assertTrue(z["frozen"])

    def test_b9_no_price_no_trade(self):
        """Бумага без цены: сделки нет (не «купить 300 000 лотов»), причина no_price, недобор — «ждёт»."""
        s = snap(BASE, 5.8 * M, 1.4 * M)
        for h in s["holdings"]:
            if h["ticker"] == "B":
                h["current_price"] = None
        r = self.both(s, C_DOUBT)
        b = {x["ticker"]: x for x in r["rows"]}["B"]
        self.assertIsNone(b["delta_rub"])
        self.assertIn("no_price", b["frozen_reason"])
        self.assertEqual(b["wait_why"], "no_view")

    def test_no_lot_size_no_trade(self):
        """Цена есть, размера лота нет (lot_size не задан): сделки нет, причина no_lot («когда появится размер лота»), а не
        лот в одну бумагу. Удержание (срез) — тоже нет."""
        s = snap(BASE, 5.8 * M, 1.4 * M)
        for h in s["holdings"]:
            if h["ticker"] in ("A", "B"):
                h["lot_size"] = None
        r = self.both(s, C_DOUBT)
        rows = {x["ticker"]: x for x in r["rows"]}
        for t in ("A", "B"):
            self.assertIsNone(rows[t]["delta_rub"], t)
            self.assertIn("no_lot", rows[t]["frozen_reason"], t)
            self.assertEqual((rows[t]["wait_why"], rows[t]["unblock_by"]), ("no_view", "когда появится размер лота"), t)

    def test_b10_bad_mark_date_ignored(self):
        """Отметка с несуществующей датой не читается и не роняет расчёт — предупреждение status_mark_bad_at."""
        s, g, _ = SCEN["а"]
        for bad in ("2026-02-30", "2026-13-01", "вчера", "2026-1-5"):
            with self.subTest(at=bad):
                r = self.both(s, g, marks={"A": {"status": "done", "at": bad, "trade_rub": 400000.0}})
                self.assertEqual(trades(r), MODEL["с без отметки"]["trade"])
                self.assertIn("status_mark_bad_at:A", r["warnings"])


AUDIT = json.loads((REPO / "tools/tests/fixtures/plan-book/audit-cases.json").read_text(encoding="utf-8"))


def audit_snap(c):
    """Портфель перебора аудитора (цены и лоты — свои) → снапшот."""
    hs, per = [], {}
    book = sum(p["rub"] for p in c["papers"])
    for p in c["papers"]:
        hs.append({"ticker": p["t"], "asset_type": "stock", "value_rub": p["rub"], "account": "main",
                   "current_price": p["price"], "lot_size": p.get("lot", 1), "current_price_source": "moex_iss",
                   "qty": p["rub"] / p["price"]})
        per[p["t"]] = {"real_share_pct": round(p["rub"] / book * 100, 4) if book else 0.0,
                       "planned_share_pct": p["plan"], "user_plan": p["word"]}
    nav = book + c["cash"] + c["bonds"]
    return {"as_of_date": TODAY, "holdings": hs, "ref_actual": {"per_ticker": per},
            "balance_summary": {"total_current_rub_excl_iis": nav, "total_current_rub": nav, "goals_matrix": [
                {"Валюта": "RUB", "Бумага": "Акция", "Доля план": c["cls"], "Планы": c["cls"] * nav, "Сейчас": book},
                {"Валюта": "RUB", "Бумага": "Кеш", "Доля план": 0.05, "Планы": 0.05 * nav, "Сейчас": c["cash"]},
                {"Валюта": "RUB", "Бумага": "Облигация", "Доля план": 0.95 - c["cls"], "Сейчас": c["bonds"]}]}}


class LimitRound(unittest.TestCase):
    """Б1 и Б2 на портфелях, где движок до правки ошибался (фикстура audit-cases.json): обе копии, свойства по итогу."""

    def run_case(self, c):
        s, g = audit_snap(c), gi(doubt=[p["t"] for p in c["papers"] if p.get("closed")])
        py = gas.run_auto(s, g, None, c["lim"], c.get("corr", 1.0), today=TODAY)
        js = run_js_batch([("x", s, g, c["lim"], {"corridor": c.get("corr", 1.0)})])["x"]
        self.assertEqual(parity_diff(py, js), [], "Python ≠ JS")
        return py

    def test_b1_limit_trim_recomputed_in_round(self):
        """Группа выше «лимит + 1 %» от max(книга после, P) при срезаемых бумагах после всех сделок — не остаётся."""
        for i, c in enumerate(AUDIT["b1"]):
            with self.subTest(case=i):
                r = self.run_case(c)
                rows = {x["ticker"]: x for x in r["rows"]}
                L = c["lim"]
                grp = {m: g for g, ms in L["issuer_groups"].items() for m in ms}
                lim = {e["issuer"]: e["limit_pct"] / 100 for e in L["issuer_exceptions"].values()}
                after = {t: (x["current_rub"] or 0) + (x["delta_rub"] or 0) for t, x in rows.items()}
                base = max(r["class_after_rub"], r["class_plan_rub"])
                for g in {grp.get(t, t) for t in after}:
                    lg = lim.get(g, L["default_issuer_limit_pct"] / 100)
                    ms = [t for t in after if grp.get(t, t) == g]
                    gv = sum(after[t] for t in ms)
                    cutters = [t for t in ms if rows[t]["user_plan"] in ("BALANCE", "SELL") and after[t] > 0.5
                               and (rows[t]["delta_rub"] or 0) <= 0]
                    lot = max(rows[t]["price"] * rows[t]["lot_size"] for t in ms)
                    self.assertFalse(lg < 1 and cutters and gv > (lg + 0.01) * base + lot,
                                     f"группа {g}: {gv / base * 100:.2f} % при лимите {lg * 100:.0f} %, срезаемые {cutters}")

    def test_b2_floor_on_non_limit_part(self):
        """Пол класса (А3): обычные срезы (без доли по лимиту, Б2) ≤ X + max(0, докупки − C) + Σ max(лот, мелочь)."""
        for i, c in enumerate(AUDIT["b2"]):
            with self.subTest(case=i):
                r = self.run_case(c)
                trims = r["limits"]["trims"]
                rows = {x["ticker"]: x for x in r["rows"]}
                P, mt_c = r["class_plan_rub"], 0.25 * c.get("corr", 1.0) / 100 * r["class_plan_rub"]
                buys = sum(x["delta_rub"] for x in rows.values() if (x["delta_rub"] or 0) > 0)
                book_as = sum(x["current_rub"] for x in rows.values()) - r["funding"]["sales_rub"]
                X = max(0.0, book_as - P)
                ordn = {t: -x["delta_rub"] - trims.get(t, 0) for t, x in rows.items()
                        if (x["delta_rub"] or 0) < 0 and x["user_plan"] != "SELL" and -x["delta_rub"] - trims.get(t, 0) > 1e-6}
                slack = sum(max(rows[t]["price"] * rows[t]["lot_size"], mt_c) for t in ordn)
                self.assertLessEqual(sum(ordn.values()), X + max(0.0, buys - r["funding"]["share_rub"]) + slack + 1e-6)


if __name__ == "__main__":
    unittest.main(verbosity=1)
