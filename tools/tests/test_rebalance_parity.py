#!/usr/bin/env python3
"""Сверка двух реализаций одной арифметики: колонка «Сейчас» в «Долях и целях» вьюера.

Вьюер считает «купить/продать N лотов» в браузере (tools/assets/rebalance-engine.js,
runAuto) — чтобы свежие гейты и условия советника учитывались без перезагрузки
портфеля (решение владельца, вариант А). Та же арифметика у советника —
gate_aware_sizing.py --auto (run_auto). Две копии расходятся молча, поэтому тест:

  1. прогоняет обе на одинаковых входах (синтетика на каждое правило + снапшоты
     хранилища (по флагу) с решениями и справочником бумаг временного корня и условиями, мигрированными
     в conditions@2 во временную папку, если всё это есть) и требует совпадения категорий,
     направлений, лотов, причин блокировки текстом, «до чего стоит» и сумм до 2 копеек;
  2. входы гейта и условий (шаг 11 цикла машиночитаемости): решения decision@1, справочник бумаг
     security-attrs@1, строки обзоров, определения conditions@2 + состояние conditions-state@1 —
     обе стороны получают один JSON (даты строками, как требуют модули (а) и (б)); гейт считает
     модуль (б) last_word, условия — модуль (а) conditions_merge; файла гейтов нет;
  3. сверяет лимиты концентрации JS (CONC_LIMITS) с references/concentration-limits.yaml;
  4. проверяет сам себя: на заведомо изменённом правиле сверка обязана упасть;
  5. живые цены поверх снапшота (quotes@1, план tools/design-reference/live-prices-plan.md):
     apply_quotes (Python) против applyQuotes (JS) по всем изменённым полям, затем
     run_auto/runAuto на результате; на снапшотах хранилища со сдвинутыми ценами; проверка P0
     (цены равны снапшотным → доли и строка класса не меняются); самопроверка «JS без
     пересчёта долей расходится».

  6. перебор: случайные портфели наборов §5.2 (без лимитов и с лимитами) — Python = JS по всем полям результата.

Правило — «Сейчас» от плана акций (docs/investment/plan-book-spec.md); числа сценариев §5.1 против модели —
test_plan_book_scenarios.py, свойства перебора — test_plan_book_fuzz.py.
Меняешь правило в одном месте — тест упадёт, пока не поменяешь во втором.
Нужен node (вьюерный движок — обычный JS); без node тест ПАДАЕТ (паритет обязателен, молча не проходит).
Данные хранилища тест читает только по явному флагу: аргумент --real или переменная
окружения PARITY_REAL_DATA=1; без флага части на данных хранилища (4, 5б, 5б2) пропускаются с сообщением, остальное —
на фикстурах и синтетике репозитория.
Запуск: python3 tools/tests/test_rebalance_parity.py [--real]
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "skills/ru-portfolio-advisor/scripts"))
sys.path.insert(0, str(REPO / "_shared-references"))

import yaml  # noqa: E402
from gate_aware_sizing import run_auto, apply_quotes, load_gate_inputs, load_conditions_inputs  # noqa: E402
from concentration_limits import load_limits_config  # noqa: E402

ENGINE = REPO / "tools/assets/rebalance-engine.js"
LIMITS = REPO / "skills/ru-portfolio-advisor/references/concentration-limits.yaml"
# Лимиты концентрации синтетики — свои, вымышленные: сценарии не зависят от чисел файла лимитов (его сверку с JS —
# часть 2 — держат настоящие CONC_LIMITS и YAML). Данные хранилища (--real) считаются на настоящем файле.
TEST_LIMITS = {"default_issuer_limit_pct": 16.0, "issuer_groups": {"GRPA": ["GRPA", "GRPB"]},
               "issuer_exceptions": {"grpa": {"issuer": "GRPA", "limit_pct": 22.0, "review_date": "2030-12-31"}}}
CM_ROOT = Path.home() / "storage/Claude-Memory"
# данные хранилища — только по явному флагу (--real или PARITY_REAL_DATA=1); без него MEM = None, части 4/5б/5б2 — пропуск
REAL = "--real" in sys.argv or os.environ.get("PARITY_REAL_DATA") == "1"
MEM = CM_ROOT / "Portfolio" if REAL else None
REAL_OFF = "пропуск — данные хранилища не читаются без флага (--real или PARITY_REAL_DATA=1)"

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}  {detail}")


NODE = shutil.which("node")
if not NODE:
    print("rebalance_parity: НЕ ПРОЙДЕН — нет node (JS-движок вьюера нечем запустить; паритет не проверен)")
    sys.exit(1)

JS_RUNNER = r"""
const fs = require('fs');
const [engine, snapPath, giPath, condPath, optsJson] = process.argv.slice(1);
const E = require(engine);
const load = (p) => (!p || p === '-') ? null : JSON.parse(fs.readFileSync(p, 'utf8'));
const opts = JSON.parse(optsJson);
if (opts.limits === 'none') opts.limits = null;
const out = E.runAuto(JSON.parse(fs.readFileSync(snapPath, 'utf8')), load(giPath), load(condPath), opts);
process.stdout.write(JSON.stringify({ out, conc: E.CONC_LIMITS }));
"""


def _json_tmp(obj, name):
    """Вход гейта/условий в JSON-файл для node (None → «-»)."""
    if obj is None:
        return "-"
    p = tmp / f"{name}.json"
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return str(p)


def run_js(snap_path, gi, cond, opts=None):
    opts = dict(opts or {})
    if opts.get("limits") == "real":                # данные хранилища — настоящие CONC_LIMITS движка
        del opts["limits"]
    else:
        opts.setdefault("limits", TEST_LIMITS)      # синтетика — на тестовых лимитах, как run_py
    r = subprocess.run([NODE, "-e", JS_RUNNER, str(ENGINE), str(snap_path),
                        _json_tmp(gi, "gi"), _json_tmp(cond, "cond"), json.dumps(opts)],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:500])
    return json.loads(r.stdout)


JS_APPLY_RUNNER = r"""
const fs = require('fs');
const [engine, snapPath, quotesPath, giPath, condPath, optsJson] = process.argv.slice(1);
const E = require(engine);
const load = (p) => (!p || p === '-') ? null : JSON.parse(fs.readFileSync(p, 'utf8'));
const opts = JSON.parse(optsJson);
const snap0 = JSON.parse(fs.readFileSync(snapPath, 'utf8')), before = JSON.stringify(snap0);
const snap = E.applyQuotes(snap0, JSON.parse(fs.readFileSync(quotesPath, 'utf8')), opts);
const pure = JSON.stringify(snap0) === before;
const out = E.runAuto(snap, load(giPath), load(condPath), opts.limits === undefined ? {} : { limits: opts.limits });
process.stdout.write(JSON.stringify({ snap, out, pure }));
"""


def run_js_apply(snap_path, quotes_path, gi=None, cond=None, opts=None):
    r = subprocess.run([NODE, "-e", JS_APPLY_RUNNER, str(ENGINE), str(snap_path), str(quotes_path),
                        _json_tmp(gi, "gia"), _json_tmp(cond, "conda"), json.dumps(opts or {})],
                       capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:500])
    return json.loads(r.stdout)


def snap_diff(a, b, path=""):
    """Рекурсивное расхождение двух снапшотов: рубли ±0.02, real_share_pct ±1e-4, доли ±1e-9."""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}.{k}: нет с одной стороны")
            else:
                out += snap_diff(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: длина {len(a)} против {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                out += snap_diff(x, y, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        key = path.rsplit(".", 1)[-1]
        tol = 1e-4 if key == "real_share_pct" else 1e-9 if key == "Доля нынешняя" else 0.02
        if abs(a - b) > tol:
            out.append(f"{path}: py={a!r} js={b!r}")
    elif a != b:
        out.append(f"{path}: py={a!r} js={b!r}")
    return out


def shifted_quotes(snap, factor=None, skip=None, lot_default=1):
    """quotes@1 из цен снапшота: ±7 % детерминированно (чётность суммы кодов тикера); skip(t) → тикера нет."""
    items = {}
    for h in snap["holdings"]:
        if h.get("asset_type") not in ("stock", "fund") or h.get("current_price_source") != "moex_iss":
            continue
        t, p = h["ticker"], h.get("current_price")
        if not p or (skip and skip(t)):
            continue
        k = factor if factor is not None else (1.07 if sum(map(ord, t)) % 2 == 0 else 0.93)
        items[t] = {"price": round(p * k, 2), "price_kind": "last", "lot_size": h.get("lot_size") or lot_default,
                    "board": "TQBR", "ts": "2026-10-14 11:00:00", "prev_close": p}
    return {"schema": "quotes@1", "fetched_at": "2026-10-14T11:15:00+03:00", "source": "moex_iss",
            "delayed_min": 15, "stale": False, "boards": {"TQBR": {"fetched_at": "2026-10-14T11:15:00+03:00", "stale": False}},
            "items": items}


def run_py(snap_path, gi, cond, corridor=1.0, quotes=None, ai_mode="on", limits=TEST_LIMITS, **kw):
    snap = json.loads(Path(snap_path).read_text(encoding="utf-8"))
    out = run_auto(snap, gi, cond, limits, corridor, quotes=quotes, ai_mode=ai_mode, **kw)
    return json.loads(json.dumps(out, default=str))


NUM = ("current_rub", "target_rub", "delta_rub", "trade_rub", "price", "real_pct", "plan_pct", "fact_pct", "plan_rub",
       "need_rub", "wait_rub", "word_trade_rub", "over_word_rub", "above_limit_pct", "limit_trim_rub")
EXACT = ("category", "direction", "lots", "lot_size", "reason", "unblock_by", "user_plan", "first_buy", "price_source", "lot_known", "frozen", "frozen_reason",
         "no_reversal", "wait_why", "over_why", "out_of_corridor", "open_doubt", "status_mark")
TOP_NUM = ("nav_excl_iis", "class_plan_rub", "class_fact_rub", "class_after_rub", "base_rub_portfolio", "buy_rub", "sell_rub",
           "corridor_pct")
BLOCKS = ("gap", "funding", "limits", "fund", "word_blocks")


def _blk_diff(name, a, b, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            _blk_diff(f"{name}.{k}", a.get(k), b.get(k), out)
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        if abs(a - b) > 0.02:
            out.append(f"{name}: py={a!r} js={b!r}")
    elif a != b:
        out.append(f"{name}: py={a!r} js={b!r}")


def diff(py, js):
    """Список расхождений (пусто — совпали): поля результата §4.1 plan-book-spec.md и строки бумаг."""
    out = []
    for k in ("mode", "as_of", "engine_version", "warnings"):
        if py.get(k) != js.get(k):
            out.append(f"{k}: py={py.get(k)!r} js={js.get(k)!r}")
    for k in TOP_NUM:
        a, b = py.get(k), js.get(k)
        if (a is None) != (b is None) or (a is not None and abs(a - b) > 0.02):
            out.append(f"{k}: py={a!r} js={b!r}")
    for k in BLOCKS:
        _blk_diff(k, py.get(k), js.get(k), out)
    pr, jr = {r["ticker"]: r for r in py["rows"]}, {r["ticker"]: r for r in js["rows"]}
    if list(pr) != list(jr):
        out.append(f"тикеры: py={list(pr)} js={list(jr)}")
    for t in pr:
        if t not in jr:
            continue
        for k in EXACT:
            if pr[t].get(k) != jr[t].get(k):
                out.append(f"{t}.{k}: py={pr[t].get(k)!r} js={jr[t].get(k)!r}")
        for k in NUM:
            a, b = pr[t].get(k), jr[t].get(k)
            if (a is None) != (b is None) or (a is not None and abs(a - b) > 0.02):
                out.append(f"{t}.{k}: py={a!r} js={b!r}")
    return out


# ─────────── синтетика: по случаю на каждое правило ───────────
def make_snapshot(rows, nav=10_000_000.0, plan=4_000_000.0, as_of="2026-10-13", cash=3_000_000.0):
    """rows: (ticker, value_rub, plan_pct|None, user_plan, extra) — real_share_pct считается от книги.
    Возраста листинга в снапшоте нет: IPO-пауза — только из справочника бумаг (модуль (б)). План акций P = plan
    (доля класса plan / nav × NAV); кеш `cash` при плане 5 % — денег на докупки хватает (свободно cash − 5 % NAV)."""
    book = sum(v for t, v, *_ in rows if t not in ("TMON",) and not (_[2] or {}).get("frozen"))
    holdings, per = [], {}
    for t, v, plan_pct, user_plan, extra in rows:
        extra = extra or {}
        h = {"ticker": t, "asset_type": "stock", "value_rub": v, "account": "main",
             "current_price": extra.get("price", 100.0), "lot_size": extra.get("lot", 1),
             "current_price_source": "cost_basis" if extra.get("frozen") else "moex_iss",
             "is_blocked": bool(extra.get("frozen"))}
        holdings.append(h)
        if t == "TMON" or extra.get("frozen"):
            continue
        per[t] = {"real_share_pct": round(v / book * 100, 4), "planned_share_pct": plan_pct,
                  "ref_new_pct": extra.get("ref"), "user_plan": user_plan}
    return {"as_of_date": as_of, "holdings": holdings, "ref_actual": {"per_ticker": per},
            "balance_summary": {"total_current_rub_excl_iis": nav, "goals_matrix": [
                {"Валюта": "RUB", "Бумага": "Акция", "Доля план": plan / nav, "Планы": plan, "Сейчас": book},
                {"Валюта": "RUB", "Бумага": "Кеш", "Доля план": 0.05, "Планы": 0.05 * nav, "Сейчас": cash},
                {"Валюта": "RUB", "Бумага": "Облигация", "Доля план": 0.95 - plan / nav, "Сейчас": max(0.0, nav - book - cash)}]}}


def T(day, hm="10:00"):
    return f"{day}T{hm}:00+03:00"


def dec(key, day, verdict, review_by=None):
    """Решение decision@1 (форма — как пишет decision_write.py)."""
    return {"schema_version": "decision@1", "id": f"{day}T1000-{key}", "key": key, "verdict": verdict,
            "target_pct": None, "review_by": review_by, "note": "фикстура", "confidence": None,
            "conditions_created": [], "conditions_resolved": [],
            "source": {"kind": "backfill", "doc": None, "mode_codes": [], "stress_id": None},
            "author": "owner", "recorded_at": T(day)}


def flagged(day):
    """Строка обзора с флагом «нужен разбор» (flags.gate_review_required)."""
    return [{"review_date": day, "recorded_at": T(day, "00:00"), "advisor_verdict": "HOLD",
             "advisor_verdict_confidence": 0.5, "advisor_verdict_basis": "флаг обзора", "gate_review_required": True,
             "doc": f"weekly-review-stock-{day}.yaml"}]


def ipo(listed):
    return {"ticker_class": "ipo", "listed_at": listed, "note": None, "updated_at": T("2026-10-31"), "updated_by": "owner"}


def gate_inputs(decisions=(), reviews=None, attrs=None, **trades):
    """trades — входы сделок и правок плана (last_buy_at, last_sell_at, buys_at, plan_changed_at): пауза докупки
    модуля (б) — от первой покупки после решения, неразворот «Сейчас» (§10.6)."""
    return {"decisions": list(decisions), "reviews": reviews or {},
            "security_attrs": {"schema_version": "security-attrs@1", "by_key": attrs or {}}, **trades}


def cdef(cid, key, trigger, on=None, while_=None, not_before=None, valid_until=None, scale=None):
    """Определение условия conditions@2 (даты строками); scale — while_pending.scale (2 — единая шкала, нет — до шкалы)."""
    wp = {"verdict": while_} if while_ else None
    if wp is not None and scale is not None:
        wp["scale"] = scale
    d = {"id": cid, "version": 1, "key": key, "kind": "trade", "trigger": trigger,
         "on_trigger": {"action": "set_verdict", "verdict": on, "text": "фикстура"},
         "while_pending": wp,
         "created_at": T("2026-09-01"), "created_by": "owner"}
    if not_before:
        d["not_before"] = not_before
    if valid_until:
        d["valid_until"] = valid_until
    return d


def ev(cid, event, at, **data):
    e = {"condition_id": cid, "event": event, "at": at, "by": "owner"}
    if data:
        e["data"] = data
    return e


def conds(defs, events=()):
    return {"defs": list(defs), "state": {"schema_version": "conditions-state@1", "events": list(events)}}


GATES = gate_inputs(
    [dec("AAAA", "2026-10-01", "WATCH", "2026-12-01"),   # на пересмотре со сроком → «до 2026-12-01»
     dec("BBBB", "2026-10-01", "HOLD", "2026-12-01")],
    attrs={"NEWCO": ipo("2025-10-13")})                  # IPO: ровно 4 кв. к as_of 2026-10-13
CONDS = conds(
    [cdef("condb-price", "CONDB", {"type": "price_below", "value": 45}, on="BUY", while_="WATCH", scale=2),
     cdef("cccc-date", "CCCC", {"type": "date", "value": "2026-10-01"}, on="BUY")],
    [ev("cccc-date", "fired", T("2026-10-01", "09:00")), ev("cccc-date", "done", T("2026-10-02", "09:00"))])

BASE_ROWS = [
    ("GRPA", 500_000, 18.0, "BUY", None),            # группа GRPA+GRPB 23% книги > лимита-исключения 22% → докупка до лимита книги после сделок
    ("GRPB", 200_000, 7.0, "BUY", None),
    ("AAAA", 300_000, 12.0, "BUY", None),            # решение WATCH со сроком → gate:reviewed_under_review
    ("BBBB", 400_000, 11.0, "KEEP", None),            # перевес у KEEP — стоит
    ("CCCC", 300_000, 10.0, "BUY", {"price": 200.0, "lot": 10}),  # условие сработало и закрыто «сделал» — не блокирует
    ("EEEE", 250_000, 10.0, "BUY", {"price": 1000.0, "lot": None}),  # без размера лота → сделки нет (no_lot)
    ("FFFF", 350_000, 7.0, "BALANCE", {"price": 1000.0, "lot": 1}),   # перевес BALANCE > 1 % плана акций → срез, лоты вверх
    ("NEWCO", 150_000, 6.0, "BUY", None),            # IPO-пауза по справочнику бумаг
    ("WAITR", 100_000, 5.0, "WAIT", None),            # прежнее «ждать» (упразднено 30.11.2026) — читается как KEEP
    ("CONDB", 200_000, 8.0, "BUY", None),            # ожидающее условие на покупку с ценой, «пока ждём — наблюдать»
    ("NOPLAN", 150_000, None, None, {"ref": 5.0}),     # нет моего плана — без сигнала
    ("CHEAP", 100_000, 12.0, "BUY", {"price": 120.0, "lot": 10}),     # докупка, лоты вниз
    ("FROZEN", 90_000, None, None, {"frozen": True}),  # заморожена (US) — вне книги
    ("TMON", 100_000, None, None, None),              # фонд денежного рынка — вне книги
]

tmp = Path(tempfile.mkdtemp(prefix="rebal-parity-"))

CASES = {
    "все правила (гейты, условия, IPO, WAIT, лимит эмитента, срез, лоты)": (make_snapshot(BASE_ROWS), True),
    "гейтов нет": (make_snapshot([r for r in BASE_ROWS if r[0] in ("BBBB", "EEEE", "CHEAP", "CCCC", "FFFF")]), False),
    "перевес BALANCE в коридоре — без среза": (make_snapshot([("FFFF", 310_000, 30.0, "BALANCE", None), ("EEEE", 690_000, 70.0, "BUY", None)]), False),
    # семь бумаг с планом 14,25% (ниже лимита эмитента 16%) и недобором > коридора, открыто 99,75% класса
    "открыто ≈ весь класс": (make_snapshot([(f"S{i}", 90_000, 14.25, "BUY", None) for i in range(7)] + [("C", 5_000, 0.25, None, None), ("BIGD", 250_000, 28.24, None, None)]), True),
    # класс выше плана (книга 1 340 000 при P 1 000 000): перевес «привести к плану» режется (А3 — сверх плана класса)
    "перевес BALANCE при классе выше плана — срез, лоты вверх": (make_snapshot([("FFFF", 350_000, 7.0, "BALANCE", {"price": 1000.0, "lot": 1}), ("EEEE", 690_000, 70.0, "BUY", None), ("KZ", 300_000, 23.0, "KEEP", None)], plan=1_000_000.0), False),
}

print("== 1. Совпадение Python (gate_aware_sizing --auto) и JS (rebalance-engine.js) ==")
for name, (snap, with_inputs) in CASES.items():
    sp = tmp / "snap.json"
    sp.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    gr, cd = (GATES, CONDS) if with_inputs else (None, None)
    py = run_py(sp, gr, cd)
    js = run_js(sp, gr, cd)["out"]
    d = diff(py, js)
    check(f"{name}: {len(py['rows'])} бумаг, план акций {py['class_plan_rub']}", not d, "; ".join(d[:6]))

# сами случаи должны покрывать то, что заявлено (иначе «совпало» ничего не значит)
sp = tmp / "snap.json"
sp.write_text(json.dumps(CASES[next(iter(CASES))][0], ensure_ascii=False), encoding="utf-8")
py = run_py(sp, GATES, CONDS)
by = {r["ticker"]: r for r in py["rows"]}
_sb = by["GRPA"]["current_rub"] + (by["GRPA"]["delta_rub"] or 0) + by["GRPB"]["current_rub"] + (by["GRPB"]["delta_rub"] or 0)
check("покрытие: лимит эмитента (GRPA+GRPB 22 %) — докупка группы не выше лимита книги после сделок, недобор — «ждёт: лимит»",
      (_sb <= 0.22 * py["class_after_rub"] + 1 or not ((by["GRPA"]["delta_rub"] or 0) > 0 or (by["GRPB"]["delta_rub"] or 0) > 0))
      and by["GRPA"]["wait_why"] == "limit", (_sb, py["class_after_rub"], by["GRPA"]))
check("покрытие: решение «на пересмотре» со сроком → gate:reviewed_under_review «до 2026-12-01»",
      by["AAAA"]["reason"] == "gate:reviewed_under_review" and by["AAAA"]["unblock_by"] == "2026-12-01", by["AAAA"])
check("покрытие: условие с ценой → «цена ≤ 45 ₽»",
      (by["CONDB"]["reason"], by["CONDB"]["unblock_by"]) == ("condition_hold:condb-price", "цена ≤ 45 ₽"), by["CONDB"])
check("покрытие: IPO-пауза по справочнику (ipo_gate:4q, до 2027-10-13) блокирует; прежнее WAIT — как KEEP (dormant user_plan:KEEP)",
      by["NEWCO"]["category"] == "blocked" and by["NEWCO"]["reason"] == "ipo_gate:4q" and by["NEWCO"]["unblock_by"] == "2027-10-13"
      and by["WAITR"]["category"] == "dormant" and by["WAITR"]["reason"] == "user_plan:KEEP" and by["WAITR"]["user_plan"] == "KEEP",
      (by["NEWCO"], by["WAITR"]))
check("покрытие: условие сработало и закрыто «сделал» — докупку не держит (не blocked, причины нет)",
      by["CCCC"]["reason"] is None and by["CCCC"]["category"] != "blocked", by["CCCC"])
check("покрытие: перевес BALANCE при классе ниже плана и кеше на докупки — среза нет (А3), «ждёт» со знаком минус",
      by["FFFF"]["direction"] == "hold" and by["FFFF"]["over_why"] == "class_below_plan" and by["FFFF"]["wait_rub"] < 0, by["FFFF"])
sp.write_text(json.dumps(CASES["перевес BALANCE при классе выше плана — срез, лоты вверх"][0], ensure_ascii=False), encoding="utf-8")
_ff = {r["ticker"]: r for r in run_py(sp, None, None)["rows"]}["FFFF"]
check("покрытие: срез BALANCE с лотами вверх (класс выше плана)", _ff["direction"] == "trim" and (_ff["lots"] or 0) > 0, _ff)
check("покрытие: докупка с лотами вниз; без размера лота — сделки нет, причина no_lot (лот не посчитать)",
      by["CHEAP"]["direction"] == "buy" and by["CHEAP"]["lots"] is not None and by["EEEE"]["delta_rub"] is None
      and "no_lot" in (by["EEEE"]["frozen_reason"] or ""), (by["CHEAP"], by["EEEE"]))
check("покрытие: перевес KEEP и бумага без плана — без сигнала", by["BBBB"]["category"] == "dormant" and by["NOPLAN"]["category"] == "dormant")
check("покрытие: замороженная бумага и фонд денежного рынка — вне книги", "FROZEN" not in by and "TMON" not in by)
sp.write_text(json.dumps(CASES["открыто ≈ весь класс"][0], ensure_ascii=False), encoding="utf-8")
_dg = run_py(sp, None, None)
check("покрытие: открыто почти всё — считается (прежняя «вырожденная база» ушла по построению), сделки — докупки",
      _dg["buy_rub"] > 0 and _dg["sell_rub"] == 0, (_dg["buy_rub"], _dg["sell_rub"]))

# 2026-10-26: докупка с гистерезисом + условия с продажей / «держать» (condition_hold, окно; условие с продажей само докупку
# не закрывает — решение владельца, закрывает его «пока ждём»);
# шаг 11: строки модуля (а) — сработавшее «ждёт владельца» держит докупку, закрытое «сделал» — нет
AUTO_CONDS = conds(
    [cdef("sellc-gate", "SELLC", {"type": "price_above", "value": 1200}, on="SELL", while_="WATCH", scale=2),
     cdef("holdc-review", "HOLDC", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD"),
     cdef("holdexp", "HOLDEXP", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD", valid_until="2026-10-20"),
     cdef("holdfut", "HOLDFUT", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD", not_before="2026-11-01"),
     cdef("holdwin", "HOLDWIN", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD",
          not_before="2026-10-01", valid_until="2026-10-31"),
     cdef("holdfired", "HOLDFIRED", {"type": "price_below", "value": 90.5}, on="HOLD", while_="HOLD"),
     cdef("holddone", "HOLDDONE", {"type": "price_below", "value": 90.5}, on="HOLD", while_="HOLD"),
     cdef("holddef", "HOLDDEF", {"type": "price_below", "value": 90.5}, on="HOLD", while_="HOLD"),
     cdef("buyc-buy", "BUYC", {"type": "date", "value": "2026-10-31"}, on="BUY", while_="HOLD"),
     cdef("buyh-buy", "BUYH", {"type": "price_below", "value": 3.5}, on="BUY", while_="HOLD", scale=2),
     cdef("holdrep", "HOLDREP", {"type": "report_published", "value": "МСФО за 9М", "window_end": "2026-11-06"},
          on="HOLD", while_="HOLD")],
    [ev("holdfired", "fired", T("2026-10-20")),
     ev("holddone", "fired", T("2026-10-20")), ev("holddone", "done", T("2026-10-21")),
     ev("holddef", "fired", T("2026-10-20")), ev("holddef", "owner_mark", T("2026-10-21"), mark="deferred", until="2026-11-05")])
# (тикер, стоимость при книге 1 000 000 и плане акций 1 250 000 → доля = стоимость/12 500 % плана акций)
AUTO_ROWS = [
    ("BIGGAP", 50_000, 8.0, "BUY", {"price": 100.0}),      # 4,0 → 8,0: недобор 4 % плана акций > коридора → докупка
    ("SMALL", 100_000, 8.5, "BUY", None),                   # недобор 0,5 → в коридоре
    ("SELLC", 50_000, 7.0, "BUY", None),                    # недобор 1 п.п.+ и условие с продажей, «пока ждём — наблюдать» → condition_hold
    ("HOLDC", 50_000, 7.0, "BUY", None),                    # condition_hold
    ("HOLDEXP", 50_000, 7.0, "BUY", None),                  # окно истекло → докупка
    ("HOLDFUT", 50_000, 7.0, "BUY", None),                  # окно не началось → докупка
    ("HOLDWIN", 50_000, 7.0, "BUY", None),                  # сегодня 26.10 внутри окна 01–31.10 → блок
    ("HOLDFIRED", 50_000, 7.0, "BUY", None),                # сработавшее, ждёт владельца → блок «после отметки владельца»
    ("HOLDDONE", 50_000, 7.0, "BUY", None),                 # сработавшее и закрытое «сделал» → докупка
    ("HOLDDEF", 50_000, 7.0, "BUY", None),                  # сработавшее, отложено до 05.11 → блок до даты отсрочки
    ("BUYC", 50_000, 7.0, "BUY", None),                     # условие на покупку, «пока ждём» до шкалы HOLD (= наблюдать) → condition_hold
    ("BUYH", 50_000, 7.0, "BUY", None),                     # условие на покупку, «пока ждём — держать» по шкале → докупка 
    ("HOLDREP", 50_000, 7.0, "BUY", None),                  # ждём отчётность → condition_hold до конца окна (window_end)
    ("REST", 350_000, 35.0, "KEEP", None),                   # на плане
]
snap_auto = make_snapshot(AUTO_ROWS, plan=1_250_000.0, as_of="2026-10-26")
sp_auto = tmp / "snap-auto.json"
sp_auto.write_text(json.dumps(snap_auto, ensure_ascii=False), encoding="utf-8")
for hy in (1.0, 0.3):
    py = run_py(sp_auto, None, AUTO_CONDS, hy)
    js = run_js(sp_auto, None, AUTO_CONDS, {"corridorPct": hy})["out"]
    check(f"гистерезис на докупку и условия (порог {hy} п.п.): {len(py['rows'])} бумаг, купить {py['buy_rub']}",
          not diff(py, js), "; ".join(diff(py, js)[:6]))
py = run_py(sp_auto, None, AUTO_CONDS)
by = {r["ticker"]: r for r in py["rows"]}
check("покрытие: недобор > порога — докупка", by["BIGGAP"]["direction"] == "buy" and by["BIGGAP"]["category"] == "open", by["BIGGAP"])
# SMALL в коридоре от плана акций (10,0 против 10,5 % P) — докупки нет (каскада больше нет: доли от плана, не от книги)
check("покрытие: недобор внутри коридора от плана акций — без сделки, «ждёт: коридор»",
      by["SMALL"]["direction"] is None and by["SMALL"]["wait_why"] == "corridor", by["SMALL"])
check("покрытие: условие с продажей и «пока ждём — наблюдать» — condition_hold:<id> (sell_condition не ставится)",
      by["SELLC"]["reason"] == "condition_hold:sellc-gate" and by["SELLC"]["direction"] is None, by["SELLC"])
check("покрытие: условие «держать» — condition_hold:<id>", by["HOLDC"]["reason"] == "condition_hold:holdc-review", by["HOLDC"])
check("покрытие: окно истекло / не началось / сработавшее и закрытое — не закрывают докупку",
      all(by[t]["direction"] == "buy" for t in ("HOLDEXP", "HOLDFUT", "HOLDDONE")), [by[t]["reason"] for t in ("HOLDEXP", "HOLDFUT", "HOLDDONE")])
check("покрытие: сработавшее «ждёт владельца» держит докупку — «после отметки владельца»; отложенное — до даты отсрочки",
      (by["HOLDFIRED"]["reason"], by["HOLDFIRED"]["unblock_by"], by["HOLDDEF"]["reason"], by["HOLDDEF"]["unblock_by"])
      == ("condition_hold:holdfired", "после отметки владельца", "condition_hold:holddef", "2026-11-05"), (by["HOLDFIRED"], by["HOLDDEF"]))
check("покрытие: условие внутри окна закрывает; условие на покупку закрывает только своим «пока ждём» (condition_hold, срок — триггер)",
      by["HOLDWIN"]["reason"] == "condition_hold:holdwin"
      and (by["BUYC"]["reason"], by["BUYC"]["unblock_by"]) == ("condition_hold:buyc-buy", "2026-10-31"), (by["HOLDWIN"], by["BUYC"]))
check("покрытие: условие на покупку с «пока ждём — держать» докупку не закрывает (решение владельца)",
      (by["BUYH"]["direction"], by["BUYH"]["category"], by["BUYH"]["reason"]) == ("buy", "open", None), by["BUYH"])
check("покрытие: код pending_buy_condition расчёт «Сейчас» больше не ставит (Python и JS)",
      "pending_buy_condition" not in json.dumps(py, ensure_ascii=False)
      and "pending_buy_condition" not in json.dumps(run_js(sp_auto, None, AUTO_CONDS, {})["out"], ensure_ascii=False))
check("покрытие: условие «ждём отчётность» — снимется к концу окна window_end",
      (by["HOLDREP"]["reason"], by["HOLDREP"]["unblock_by"]) == ("condition_hold:holdrep", "2026-11-06"), by["HOLDREP"])
py03 = run_py(sp_auto, None, AUTO_CONDS, 0.3)
check("покрытие: порог 0,3 п.п. возвращает докупку по SMALL", {r["ticker"]: r for r in py03["rows"]}["SMALL"]["direction"] == "buy")

# слова плана владельца (user_plan) — таблица семантики «Сейчас»; полный набор причин блокировки
WORDS_GATES = gate_inputs([dec("AGEP", "2026-06-01", "HOLD", "2026-09-01")], reviews={"WGATE": flagged("2026-10-23")})
WORDS_CONDS = conds(
    [cdef("wh-sellgate", "WHOLD", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD"),
     cdef("wk-hold", "WKEEP2", {"type": "date", "value": "2026-11-30"}, on="HOLD", while_="HOLD")])
WORDS_ROWS = [
    ("KUNDER", 50_000, 8.0, "KEEP", {"price": 100.0}),     # KEEP, недобор 3 п.п. → ничего (dormant user_plan:KEEP)
    ("KOVER", 100_000, 5.0, "KEEP", None),                 # KEEP, перевес → ничего
    ("BUNDER", 50_000, 8.0, "BUY", {"price": 100.0}),      # BUY, недобор → докупка
    ("BOVER", 100_000, 5.0, "BUY", None),                  # BUY, перевес → ничего
    ("WUNDER", 50_000, 8.0, "WAIT", None),                 # прежнее WAIT, недобор → как KEEP: dormant user_plan:KEEP
    ("SOVER", 120_000, 5.0, "SELL", {"price": 130.0, "lot": 10}),  # SELL, перевес → срез до нуля, лоты вверх
    ("SZERO", 90_000, 0.0, "SELL", {"price": 100.0, "lot": 10}),   # SELL, план 0 → срез до нуля
    ("SNULL", 80_000, None, "SELL", {"price": 100.0, "lot": 10}),  # SELL, плана нет → срез до нуля (не отбрасывается)
    ("SSMALL", 20_000, 1.5, "SELL", {"price": 100.0, "lot": 10}), # SELL, перевес 0,05 п.п. (в коридоре) → всё равно срез
    ("SUNDER", 50_000, 8.0, "SELL", {"price": 100.0, "lot": 10}),  # SELL, недобор → всё равно срез до нуля (3.94)
    ("WHOLD", 50_000, 8.0, "WAIT", None),                  # прежнее WAIT + condition_hold → как KEEP: только условие
    ("WGATE", 50_000, 8.0, "WAIT", None),                  # прежнее WAIT + флаг обзора новее решения → только gate:review_needed
    ("WKEEP2", 50_000, 8.0, "KEEP", None),                 # KEEP + condition_hold → только условие
    ("AGEP", 50_000, 8.0, "BUY", None),                    # срок решения истёк с недобором → blocked до разбора
    ("REST", 400_000, 50.0, "BUY", None),
]
snap_w = make_snapshot(WORDS_ROWS, plan=1_000_000.0, as_of="2026-10-28")
sp_w = tmp / "snap-words.json"
sp_w.write_text(json.dumps(snap_w, ensure_ascii=False), encoding="utf-8")
py_w = run_py(sp_w, WORDS_GATES, WORDS_CONDS)
js_w = run_js(sp_w, WORDS_GATES, WORDS_CONDS)["out"]
check(f"слова плана и полные причины: {len(py_w['rows'])} бумаг, продать {py_w['sell_rub']}, купить {py_w['buy_rub']}",
      not diff(py_w, js_w), "; ".join(diff(py_w, js_w)[:6]))
bw = {r["ticker"]: r for r in py_w["rows"]}
check("слова: KEEP при недоборе — dormant, не open", bw["KUNDER"]["category"] == "dormant" and bw["KUNDER"]["direction"] is None and bw["KUNDER"]["reason"] == "user_plan:KEEP", bw["KUNDER"])
check("слова: KEEP при перевесе — ничего", bw["KOVER"]["category"] == "dormant" and bw["KOVER"]["direction"] is None, bw["KOVER"])
check("слова: BUY при недоборе — докупка (open)", bw["BUNDER"]["category"] == "open" and bw["BUNDER"]["direction"] == "buy", bw["BUNDER"])
check("слова: BUY при перевесе — ничего", bw["BOVER"]["category"] == "dormant" and bw["BOVER"]["direction"] is None, bw["BOVER"])
check("слова: прежнее WAIT при недоборе — как KEEP (dormant user_plan:KEEP, слово в выводе KEEP)",
      {k: bw["WUNDER"][k] for k in ("category", "direction", "reason", "user_plan")}
      == {"category": "dormant", "direction": None, "reason": "user_plan:KEEP", "user_plan": "KEEP"}, bw["WUNDER"])
for t, qty_lots in (("SOVER", -(-120_000 // 1300)), ("SZERO", 90), ("SNULL", 80), ("SSMALL", 20)):
    r = bw[t]
    check(f"слова: SELL {t} — срез до нуля, лотов ceil(qty/lot) = {qty_lots}",
          r["category"] == "rebalancing" and r["direction"] == "trim" and r["target_rub"] == 0 and r["delta_rub"] == -r["current_rub"] and r["lots"] == qty_lots, r)
check("слова: SELL при недоборе — всё равно срез до нуля (3.94)", bw["SUNDER"]["category"] == "rebalancing" and bw["SUNDER"]["direction"] == "trim" and bw["SUNDER"]["target_rub"] == 0 and bw["SUNDER"]["lots"] == 50, bw["SUNDER"])
check("полные причины: прежнее WAIT + «держать» — как KEEP, только условие, дата условия",
      bw["WHOLD"]["reason"] == "condition_hold:wh-sellgate" and bw["WHOLD"]["unblock_by"] == "2026-11-30", bw["WHOLD"])
check("полные причины: прежнее WAIT + флаг обзора новее решения — только гейт, «после разбора бумаги»",
      bw["WGATE"]["reason"] == "gate:review_needed" and bw["WGATE"]["unblock_by"] == "после разбора бумаги", bw["WGATE"])
check("срок решения истёк (review_aging) с недобором — blocked, gate:review_aging, «после разбора бумаги»",
      bw["AGEP"]["category"] == "blocked" and bw["AGEP"]["reason"] == "gate:review_aging" and bw["AGEP"]["unblock_by"] == "после разбора бумаги", bw["AGEP"])
check("полные причины: KEEP + «держать» — только условие", bw["WKEEP2"]["reason"] == "condition_hold:wk-hold", bw["WKEEP2"])

# (решение владельца): единая шкала строгости — для бумаги действует самое строгое из вердикта решения и «пока ждём»
# ждущих условий в своём окне; докупку закрывает «наблюдать» и строже; условие без while_pending.scale — по-старому
# (HOLD/TRIM/SELL закрывают, WATCH — нет); условие с продажей само не закрывает  — только его «пока ждём»;
# решение «сократить / продать» — gate:reviewed_reduce
D30 = {"type": "date", "value": "2026-11-30"}
SC_GATES = gate_inputs([dec("SCTRIM", "2026-11-20", "TRIM", "2026-12-20"), dec("SCSELL", "2026-11-20", "SELL", "2026-12-20"),
                        dec("SCKEEP", "2026-11-20", "HOLD", "2026-12-20")])
SC_CONDS = conds(
    [cdef("ex-a-hold", "SCEX", D30, on="HOLD", while_="HOLD", scale=2),     # пример: два «держать» + «наблюдать»
     cdef("ex-b-hold", "SCEX", D30, on="HOLD", while_="HOLD", scale=2),
     cdef("ex-c-watch", "SCEX", D30, on="HOLD", while_="WATCH", scale=2),
     cdef("ho-a", "SCHOLD", D30, on="HOLD", while_="HOLD", scale=2),        # только «держать» по шкале → докупка
     cdef("ho-b", "SCHOLD", D30, on="HOLD", while_="HOLD_TO_MAT", scale=2),
     cdef("lg-hold", "SCLEG", D30, on="HOLD", while_="HOLD"),               # до шкалы: «держать» закрывает
     cdef("lg-watch", "SCLEGW", D30, on="HOLD", while_="WATCH"),            # до шкалы: «наблюдать» не закрывает
     cdef("sl-sell", "SCSL", {"type": "price_above", "value": 1200}, on="TRIM", while_="HOLD", scale=2),   # продажа + «держать» → докупка
     cdef("wn-watch", "SCWIN", D30, on="HOLD", while_="WATCH", scale=2, valid_until="2026-11-20"),        # окно вышло
     cdef("wf-watch", "SCFUT", D30, on="HOLD", while_="WATCH", scale=2, not_before="2026-11-25"),         # окно не началось
     cdef("st-a-leg", "SCSTR", D30, on="HOLD", while_="HOLD"),              # до шкалы «держать» = «наблюдать» по строгости
     cdef("st-b-trim", "SCSTR", D30, on="HOLD", while_="TRIM", scale=2),    # строже — «сократить»
     cdef("st-c-watch", "SCSTR", D30, on="HOLD", while_="WATCH", scale=2),
     cdef("mx-leg", "SCMIX", D30, on="HOLD", while_="HOLD"),                # первым по порядку, равная строгость — порядок модуля
     cdef("mx-watch", "SCMIX", D30, on="HOLD", while_="WATCH", scale=2),
     cdef("kp-watch", "SCKEEP", D30, on="HOLD", while_="WATCH", scale=2)])  # решение «держать» + условие «наблюдать» → закрыто
SC_ROWS = [(t, 50_000, 8.0, "BUY", {"price": 100.0}) for t in
           ("SCEX", "SCHOLD", "SCLEG", "SCLEGW", "SCSL", "SCWIN", "SCFUT", "SCSTR", "SCMIX", "SCTRIM", "SCSELL", "SCKEEP")] \
    + [("REST", 400_000, 4.0, "KEEP", None)]
snap_sc = make_snapshot(SC_ROWS, plan=1_250_000.0, as_of="2026-11-22")   # класс ниже плана — есть место на докупки
sp_sc = tmp / "snap-scale.json"
sp_sc.write_text(json.dumps(snap_sc, ensure_ascii=False), encoding="utf-8")
py_sc = run_py(sp_sc, SC_GATES, SC_CONDS)
js_sc = run_js(sp_sc, SC_GATES, SC_CONDS)["out"]
check(f"единая шкала: Python = JS ({len(py_sc['rows'])} бумаг, купить {py_sc['buy_rub']})", not diff(py_sc, js_sc), "; ".join(diff(py_sc, js_sc)[:6]))
bs = {r["ticker"]: r for r in py_sc["rows"]}
check("шкала: пример — два «держать» и одно «наблюдать» → закрыто, причина — условие «наблюдать»",
      bs["SCEX"]["category"] == "blocked" and bs["SCEX"]["reason"] == "condition_hold:ex-c-watch" and bs["SCEX"]["unblock_by"] == "2026-11-30", bs["SCEX"])
check("шкала: только «держать» (и «держать до погашения») по шкале — докупка открыта",
      bs["SCHOLD"]["direction"] == "buy" and bs["SCHOLD"]["category"] == "open", bs["SCHOLD"])
check("переходный режим: «держать» без признака шкалы — закрыто (как раньше)", bs["SCLEG"]["reason"] == "condition_hold:lg-hold", bs["SCLEG"])
check("переходный режим: «наблюдать» без признака — не закрывает (как раньше)", bs["SCLEGW"]["direction"] == "buy", bs["SCLEGW"])
check("шкала: условие с продажей и «пока ждём — держать» докупку не закрывает (решение владельца)",
      bs["SCSL"]["direction"] == "buy" and bs["SCSL"]["category"] == "open" and not bs["SCSL"].get("reason"), bs["SCSL"])
check("шкала: «наблюдать» вне окна (срок вышел / не начался) — не закрывает",
      bs["SCWIN"]["direction"] == "buy" and bs["SCFUT"]["direction"] == "buy", (bs["SCWIN"], bs["SCFUT"]))
check("шкала: несколько закрывающих — причина самое строгое («сократить» строже «наблюдать» и «держать» до шкалы)",
      bs["SCSTR"]["reason"] == "condition_hold:st-b-trim", bs["SCSTR"])
check("шкала: равная строгость (до шкалы «держать» = «наблюдать») — первое по порядку модуля (а)",
      bs["SCMIX"]["reason"] == "condition_hold:mx-leg", bs["SCMIX"])
check("шкала: решение «сократить» / «продать» закрывает докупку — gate:reviewed_reduce, до нового решения",
      all(bs[t]["category"] == "blocked" and bs[t]["reason"] == "gate:reviewed_reduce" and bs[t]["unblock_by"] == "после разбора бумаги"
          for t in ("SCTRIM", "SCSELL")), (bs["SCTRIM"], bs["SCSELL"]))
check("шкала: решение «держать» + ждущее «наблюдать» — самое строгое из двух закрывает",
      bs["SCKEEP"]["reason"] == "condition_hold:kp-watch", bs["SCKEEP"])

# шаг 11: «пять бумаг с разными причинами — текст совпадает у JS и Python» (decision.md §4 строка 11)
RS_GATES = gate_inputs(
    [dec("R_AGE", "2026-06-01", "HOLD", "2026-09-01"), dec("R_UNDER", "2026-10-01", "WATCH", "2026-12-15"),
     dec("R_COOL", "2026-10-20", "ADD", "2026-12-15"), dec("R_MIX", "2026-10-25", "BUY", "2026-12-15"),
     dec("R_KEEP", "2026-09-01", "HOLD", "2026-12-15")],
    attrs={"R_IPO": ipo("2025-04-28"), "R_MIX": ipo("2026-04-01"), "R_KEEP": ipo("2019-01-10")},
    # пауза докупки — от первой покупки после решения BUY/ADD (правило 7 модуля (б), 11.11): покупки в дни решений
    last_buy_at={"R_COOL": T("2026-10-20"), "R_MIX": T("2026-10-25")})
RS_CONDS = conds(
    [cdef("r-waitc", "R_WAITC", {"type": "price_below", "value": 99.5}, on="BUY", while_="HOLD"),
     cdef("r-sell", "R_SELL", {"type": "price_above", "value": 1200}, on="TRIM", while_="HOLD")],
    [ev("r-waitc", "fired", T("2026-10-27"))])
RS_EXPECT = {   # тикер: (причина, когда снимется)
    "R_AGE": ("gate:review_aging", "после разбора бумаги"),
    "R_UNDER": ("gate:reviewed_under_review", "2026-12-15"),
    "R_IPO": ("ipo_gate:6q", "2027-04-28"),
    "R_COOL": ("add_cooldown:2026-11-10", "2026-11-10"),
    "R_WAITC": ("condition_hold:r-waitc", "после отметки владельца"),   # покупка при срабатывании, «пока ждём» до шкалы HOLD
    "R_SELL": ("condition_hold:r-sell", "цена ≥ 1200 ₽"),   # продажа при срабатывании, «пока ждём» до шкалы HOLD
    "R_MIX": ("ipo_gate:2q; add_cooldown:2026-11-15", "2028-04-01"),   # прежнее WAIT — как KEEP, причины плана нет
    "R_KEEP": (None, None),
}
RS_ROWS = [(t, 50_000, 8.0, "WAIT" if t == "R_MIX" else "BUY", None) for t in RS_EXPECT] + [("REST", 350_000, 36.0, "KEEP", None)]
sp_r = tmp / "snap-reasons.json"
sp_r.write_text(json.dumps(make_snapshot(RS_ROWS, plan=1_000_000.0, as_of="2026-10-28"), ensure_ascii=False), encoding="utf-8")
py_r, js_r = run_py(sp_r, RS_GATES, RS_CONDS), run_js(sp_r, RS_GATES, RS_CONDS)["out"]
check(f"разные причины блокировки: Python = JS ({len(py_r['rows'])} бумаг)", not diff(py_r, js_r), "; ".join(diff(py_r, js_r)[:6]))
br, bj = {r["ticker"]: r for r in py_r["rows"]}, {r["ticker"]: r for r in js_r["rows"]}
for t, (rs, ub) in RS_EXPECT.items():
    check(f"причина {t}: «{rs}» · снимется «{ub}» — текст у Python и JS",
          (br[t]["reason"], br[t]["unblock_by"]) == (rs, ub) == (bj[t]["reason"], bj[t]["unblock_by"]),
          (br[t]["reason"], br[t]["unblock_by"], bj[t]["reason"], bj[t]["unblock_by"]))
check("разные причины: каждая заблокированная бумага — blocked и без сделки, R_KEEP (старое IPO, без паузы) — open",
      all(br[t]["category"] == "blocked" and br[t]["direction"] is None for t in RS_EXPECT if t != "R_KEEP")
      and br["R_KEEP"]["category"] == "open" and br["R_KEEP"]["reason"] is None, br["R_KEEP"])

# режим «без ИИ» (решение владельца): блокируют те же статусы и причины, что при ИИ; блок снимает решение владельца, не разбор
py_o, js_o = (run_py(sp_r, RS_GATES, RS_CONDS, ai_mode="off"),
              run_js(sp_r, RS_GATES, RS_CONDS, {"aiMode": "off"})["out"])
check(f"без ИИ: Python = JS ({len(py_o['rows'])} бумаг)", not diff(py_o, js_o), "; ".join(diff(py_o, js_o)[:6]))
bo = {r["ticker"]: r for r in py_o["rows"]}
for t in ("R_AGE", "R_UNDER"):
    check(f"без ИИ: {t} (истёкший срок / «наблюдать») блокирует, как при ИИ",
          bo[t]["category"] == "blocked" and bo[t]["direction"] is None, bo[t])
for t in RS_EXPECT:
    if t == "R_KEEP":
        continue
    check(f"без ИИ: {t} блокирует, как при ИИ: «{RS_EXPECT[t][0]}» · «{RS_EXPECT[t][1]}»",
          (bo[t]["category"], bo[t]["reason"], bo[t]["unblock_by"]) == ("blocked", RS_EXPECT[t][0], RS_EXPECT[t][1]), bo[t])
check("без ИИ: R_KEEP (старое IPO, нет причин) открыта; строки off = строки on по категории и причине у всех бумаг",
      bo["R_KEEP"]["category"] == "open" and bo["R_KEEP"]["reason"] is None
      and all((bo[t]["category"], bo[t]["reason"]) == (br[t]["category"], br[t]["reason"]) for t in bo), bo["R_KEEP"])
# лоты в «Сейчас»: истёкший срок, пауза докупки и IPO-пауза — без лотов в обоих режимах
LT_GATES = gate_inputs([dec("L_AGE", "2026-06-01", "HOLD", "2026-09-01"), dec("L_COOL", "2026-10-20", "ADD", "2026-12-15")],
                       attrs={"L_IPO": ipo("2025-04-28")}, last_buy_at={"L_COOL": T("2026-10-21")})
LT_ROWS = [(t, 50_000, 14.0, "BUY", {"price": 100.0, "lot": 10}) for t in ("L_AGE", "L_COOL", "L_IPO")] + [("REST", 450_000, 75.0, "KEEP", None)]
sp_l = tmp / "snap-lots.json"
sp_l.write_text(json.dumps(make_snapshot(LT_ROWS, plan=1_000_000.0, as_of="2026-10-28"), ensure_ascii=False), encoding="utf-8")
lt = {m: ({r["ticker"]: r for r in run_py(sp_l, LT_GATES, None, ai_mode=m)["rows"]},
          {r["ticker"]: r for r in run_js(sp_l, LT_GATES, None, {"aiMode": m})["out"]["rows"]}) for m in ("on", "off")}
for m in ("on", "off"):
    check(f"лоты, {m}: Python = JS", not diff(run_py(sp_l, LT_GATES, None, ai_mode=m), run_js(sp_l, LT_GATES, None, {"aiMode": m})["out"]))
for side, nm in ((0, "Python"), (1, "JS")):
    check(f"лоты ({nm}): истёкший срок — blocked без лотов в обоих режимах (снимает разбор при ИИ, решение владельца без ИИ)",
          all(lt[m][side]["L_AGE"]["category"] == "blocked" and not lt[m][side]["L_AGE"]["lots"]
              and lt[m][side]["L_AGE"]["direction"] is None for m in ("on", "off")), (lt["on"][side]["L_AGE"], lt["off"][side]["L_AGE"]))
    check(f"лоты ({nm}): пауза докупки и IPO-пауза блокируют в обоих режимах, без лотов",
          all(lt[m][side][t]["category"] == "blocked" and not lt[m][side][t]["lots"] and lt[m][side][t]["direction"] is None
              for m in ("on", "off") for t in ("L_COOL", "L_IPO")), [lt[m][side][t]["reason"] for m in ("on", "off") for t in ("L_COOL", "L_IPO")])
check("при ИИ (по умолчанию и явное on) R_AGE и R_UNDER по-прежнему blocked",
      br["R_AGE"]["category"] == br["R_UNDER"]["category"] == "blocked"
      and run_py(sp_r, RS_GATES, RS_CONDS, ai_mode="on") == py_r
      and run_js(sp_r, RS_GATES, RS_CONDS, {"aiMode": "on"})["out"] == js_r)

# «держать» и «привести к плану» от плана акций (plan-book-spec.md §1): «держать» не торгуется, его недобор — «ждёт:
# слово»; «привести к плану» докупается до доли плана × P; повтор после идеального исполнения — ноль (Python = JS)
def after_exec(rows_src, out):
    """Строки снапшота после идеального исполнения сделок результата (рубли += сделка)."""
    tr = {r["ticker"]: (r["delta_rub"] or 0) for r in out["rows"]}
    return [(t, v + tr.get(t, 0), pl, up, ex) for t, v, pl, up, ex in rows_src]


BASE_KEEP_ROWS = [(f"K{i}", 100_000, 12.0, "KEEP", {"price": 100.0}) for i in range(1, 7)] + [("BAL", 50_000, 10.0, "BALANCE", {"price": 100.0})]
sp_k = tmp / "snap-keep.json"
sp_k.write_text(json.dumps(make_snapshot(BASE_KEEP_ROWS, plan=1_000_000.0, as_of="2026-10-28"), ensure_ascii=False), encoding="utf-8")
py_k, js_k = run_py(sp_k, None, None), run_js(sp_k, None, None)["out"]
check("«держать» + «привести к плану»: Python = JS", not diff(py_k, js_k), "; ".join(diff(py_k, js_k)[:6]))
bk = {r["ticker"]: r for r in py_k["rows"]}
check("«держать» не торгуется (недобор 20 000 > коридора — «ждёт: слово»), BAL докупается до 10 % плана акций (100 000)",
      all(bk[f"K{i}"]["direction"] is None and bk[f"K{i}"]["wait_why"] == "word" for i in range(1, 7))
      and bk["BAL"]["direction"] == "buy" and abs(bk["BAL"]["delta_rub"] - 50_000) < 1 and abs(py_k["gap"]["word"] - 120_000) < 1,
      (bk["K1"], bk["BAL"], py_k["gap"]))
check("«слово мешает»: пробный проход со словом «привести к плану» — по 20 000 у каждой «держать», счётчик 6 бумаг",
      all(abs((bk[f"K{i}"]["word_trade_rub"] or 0) - 20_000) < 1 for i in range(1, 7)) and py_k["word_blocks"]["n"] == 6,
      (py_k["word_blocks"], bk["K1"]["word_trade_rub"]))

INV_ROWS = [("W", 100_000, 20.0, "WAIT", None), ("K1", 125_000, 10.0, "KEEP", {"price": 100.0}), ("K2", 75_000, 10.0, "KEEP", {"price": 100.0}),
            ("R", 460_000, 30.0, "BUY", {"price": 100.0}), ("B", 140_000, 10.0, "BALANCE", {"price": 100.0}), ("O", 100_000, 20.0, "BUY", {"price": 100.0})]
FI_ROWS = [("W", 300_000, 10.0, "WAIT", None), ("K1", 200_000, 20.0, "KEEP", {"price": 100.0}),
           ("BAL", 400_000, 25.0, "BALANCE", {"price": 100.0}), ("O", 100_000, 15.0, "BUY", {"price": 100.0})]
for label, rows_i, plan_i in (("прежний «инвариант базы»", INV_ROWS, 1_500_000.0), ("заморозка выше плана + срез + докупка", FI_ROWS, 1_000_000.0)):
    sp_i = tmp / "snap-inv.json"
    sp_i.write_text(json.dumps(make_snapshot(rows_i, plan=plan_i, as_of="2026-10-28"), ensure_ascii=False), encoding="utf-8")
    py_i, js_i = run_py(sp_i, None, None), run_js(sp_i, None, None)["out"]
    check(f"{label}: Python = JS", not diff(py_i, js_i), "; ".join(diff(py_i, js_i)[:6]))
    ri = {r["ticker"]: r for r in py_i["rows"]}
    check(f"{label}: докупка не выше плана бумаги, «держать» и прежнее «ждать» не торгуются",
          all(r["delta_rub"] is None or r["delta_rub"] < 0 or r["current_rub"] + r["delta_rub"] <= r["plan_rub"] + 1 for r in ri.values())
          and all(ri[t]["direction"] is None for t in ri if ri[t]["user_plan"] == "KEEP"), [(t, r["delta_rub"]) for t, r in ri.items()])
    sp_a = tmp / "snap-inv-after.json"
    sp_a.write_text(json.dumps(make_snapshot(after_exec(rows_i, py_i), plan=plan_i, as_of="2026-10-28"), ensure_ascii=False), encoding="utf-8")
    py_a, js_a = run_py(sp_a, None, None), run_js(sp_a, None, None)["out"]
    check(f"{label}: повтор после исполнения — ноль сделок (Python и JS)",
          not [r for r in py_a["rows"] + js_a["rows"] if r["direction"] in ("buy", "trim")],
          [(r["ticker"], r["direction"], r["delta_rub"]) for r in py_a["rows"] if r["direction"] in ("buy", "trim")])

# константы слов плана — одни и те же множества в Python и в JS
_src_js = ENGINE.read_text(encoding="utf-8")
_src_py = (REPO / "skills/ru-portfolio-advisor/scripts/gate_aware_sizing.py").read_text(encoding="utf-8")
import re as _re
for _name in ("EXPLICIT_NO_BUY_PLANS", "NO_BUY_DORMANT_PLANS", "AUTO_TRIM_PLANS", "AUTO_SELL_PLANS", "HOLD_IN_BASE_PLANS", "FIRST_BUY_PLANS"):
    _j = _re.search(r"var " + _name + r" = \[([^\]]*)\]", _src_js)
    _p = _re.search(r"^" + _name + r" = \{([^}]*)\}", _src_py, _re.M)
    _sj = set(_re.findall(r'"([^"]+)"', _j.group(1))) if _j else None
    _sp = set(_re.findall(r'"([^"]+)"', _p.group(1))) if _p else None
    check(f"константа {_name}: Python = JS", _sj is not None and _sj == _sp, (_sj, _sp))


# 2026-10-28 (3.90.0): первая покупка — бумага плана BUY/BALANCE без позиции; гейт должен разрешать, нет записи = «новая»
FB_GATES = gate_inputs(
    [dec("NEWQ", "2026-09-01", "HOLD", "2026-12-01"), dec("NEWI", "2026-09-01", "ADD", "2026-12-01"),
     dec("NEWX", "2026-09-01", "HOLD", "2026-12-01"), dec("NEWK", "2026-09-01", "HOLD", "2026-12-01"),
     dec("NEWD", "2026-03-01", "SELL", "2026-05-01"),     # продана давно, срок решения истёк → разбор перед покупкой
     dec("NEWU", "2026-10-01", "WATCH", "2026-12-01"),
     dec("NSELL", "2026-09-01", "HOLD", "2026-12-01"), dec("NKEEP", "2026-09-01", "HOLD", "2026-12-01"),
     dec("NWAIT", "2026-09-01", "HOLD", "2026-12-01")],
    attrs={"NEWIPO": ipo("2026-04-28")})
FB_ROWS = [("REST", 800_000, 70.0, "BUY", None), ("OTHER", 200_000, 20.0, "BUY", None)]
FB_CAND = {   # тикер: (план %, слово плана)
    "NEWQ": (4.0, "BUY"), "NEWI": (3.0, "BALANCE"), "NEWX": (2.0, "BUY"), "NEWK": (2.0, "BUY"), "NEWN": (2.0, "BUY"),
    "NEWP": (2.0, "BUY"), "NEWD": (2.0, "BUY"), "NEWU": (2.0, "BUY"), "NEWIPO": (2.0, "BUY"),
    "NSELL": (2.0, "SELL"), "NKEEP": (2.0, "KEEP"), "NWAIT": (2.0, "WAIT"), "NZERO": (0.0, "BUY"),
}
snap_fb = make_snapshot(FB_ROWS, plan=1_300_000.0, as_of="2026-10-28")   # класс ниже плана — есть место на докупки
for _t, (_p, _w) in FB_CAND.items():
    snap_fb["ref_actual"]["per_ticker"][_t] = {"real_share_pct": 0.0, "planned_share_pct": _p, "ref_new_pct": _p, "user_plan": _w}
snap_fb["ref_model"] = {"positions": [{"ticker": "NEWI", "current_price_rub": 80.0}, {"ticker": "NEWQ", "current_price_rub": 999.0},
                                     {"ticker": "NEWN", "current_price_rub": 50.0}, {"ticker": "NEWP", "current_price_rub": 50.0},
                                     {"ticker": "NEWD", "current_price_rub": 50.0}, {"ticker": "NEWU", "current_price_rub": 50.0},
                                     {"ticker": "NSELL", "current_price_rub": 50.0}, {"ticker": "NEWIPO", "current_price_rub": 50.0}]}   # NEWX, NEWK — цены нет нигде (NEWK — есть котировка без цены)
fb_quotes = {"schema": "quotes@1", "items": {"NEWQ": {"price": 250.0, "lot_size": 10}, "NEWK": {"price": None, "lot_size": 1}}}
sp_fb = tmp / "snap-fb.json"
sp_fb.write_text(json.dumps(snap_fb, ensure_ascii=False), encoding="utf-8")
for _label, _q in (("с котировкой (живая цена и лот)", fb_quotes), ("без котировок (цена эталонной модели, лот неизвестен)", None)):
    py_fb = run_py(sp_fb, FB_GATES, None, quotes=_q)
    js_fb = run_js(sp_fb, FB_GATES, None, {"quotes": _q} if _q else {})["out"]
    check(f"первая покупка, {_label}: {len(py_fb['rows'])} бумаг, купить {py_fb['buy_rub']}", not diff(py_fb, js_fb), "; ".join(diff(py_fb, js_fb)[:6]))
py_fb = run_py(sp_fb, FB_GATES, None, quotes=fb_quotes)
bf = {r["ticker"]: r for r in py_fb["rows"]}
q = bf["NEWQ"]
check("первая покупка: NEWQ (гейт разрешает, котировка) — open/buy, цена и лот котировки, цель = доля × план акций, лоты целые",
      q["category"] == "open" and q["direction"] == "buy" and q["first_buy"] and q["price_source"] == "live" and q["lot_known"] and q["lot_size"] == 10
      and q["price"] == 250.0 and q["current_rub"] == 0 and abs(q["target_rub"] - 0.04 * py_fb["class_plan_rub"]) < 0.02
      and q["lots"] >= 1 and abs(q["trade_rub"] - q["lots"] * 2500) < 0.01 and q["trade_rub"] <= q["target_rub"], q)
py_fb2 = run_py(sp_fb, FB_GATES, None)
b2 = {r["ticker"]: r for r in py_fb2["rows"]}
i = b2["NEWI"]
check("первая покупка: NEWI (BALANCE, без котировки) — по цене эталонной модели 80, лот неизвестен → lots null (только сумма, паритет с JS), пометки source=ref / lot_known=False",
      i["category"] == "open" and i["direction"] == "buy" and i["price_source"] == "ref" and i["lot_known"] is False and i["lot_size"] == 1 and i["price"] == 80.0
      and i["lots"] is None and i["delta_rub"] > 0 and i["trade_rub"] == i["delta_rub"], i)
check("первая покупка: котировка перебивает цену эталонной модели (NEWQ: 250, не 999), без котировки — цена эталонной модели", b2["NEWQ"]["price"] == 999.0 and b2["NEWQ"]["price_source"] == "ref", b2["NEWQ"])
check("первая покупка: нет решения → blocked gate:new_position, «после разбора бумаги»",
      all(bf[t]["category"] == "blocked" and bf[t]["reason"] == "gate:new_position" and bf[t]["unblock_by"] == "после разбора бумаги"
          and bf[t]["direction"] is None for t in ("NEWN", "NEWP")), (bf["NEWN"], bf["NEWP"]))
check("первая покупка: проданная бумага со старым истёкшим решением → blocked gate:review_aging, «после разбора бумаги»",
      bf["NEWD"]["category"] == "blocked" and bf["NEWD"]["reason"] == "gate:review_aging" and bf["NEWD"]["unblock_by"] == "после разбора бумаги", bf["NEWD"])
check("первая покупка: IPO-пауза по справочнику и у бумаги без позиции — gate:new_position; ipo_gate:2q",
      bf["NEWIPO"]["category"] == "blocked" and bf["NEWIPO"]["reason"] == "gate:new_position; ipo_gate:2q", bf["NEWIPO"])
check("первая покупка: прочие блокирующие гейты — как обычно (на пересмотре с датой)",
      bf["NEWU"]["category"] == "blocked" and bf["NEWU"]["reason"] == "gate:reviewed_under_review" and bf["NEWU"]["unblock_by"] == "2026-12-01", bf["NEWU"])
check("первая покупка: цены нет ни в котировках, ни у эталонной модели → blocked no_price",
      bf["NEWX"]["category"] == "blocked" and bf["NEWX"]["reason"] == "no_price" and bf["NEWX"]["unblock_by"] == "когда появится цена", bf["NEWX"])
check("первая покупка: котировка без цены не считается ценой (NEWK → no_price)", bf["NEWK"]["reason"] == "no_price", bf["NEWK"])
check("первая покупка: SELL / KEEP / WAIT / план 0 без позиции — строк нет", all(t not in bf for t in ("NSELL", "NKEEP", "NWAIT", "NZERO")), [t for t in ("NSELL", "NKEEP", "NWAIT", "NZERO") if t in bf])
check("первая покупка: обычные бумаги не помечены first_buy", not bf["REST"]["first_buy"] and bf["REST"]["price_source"] is None)
check("первая покупка: в итог «купить» входит сумма кандидата", py_fb["buy_rub"] >= bf["NEWQ"]["trade_rub"], py_fb["buy_rub"])
check("первая покупка: самопроверка — без решений Python и JS с решениями расходятся (тест умеет падать)",
      bool(diff(run_py(sp_fb, None, None), run_js(sp_fb, FB_GATES, None)["out"])))

# ── неразворот 14 дней (§10.6 п.6 прежней спеки, сохраняется в новом правиле) — Python = JS и смысл
def _snap_file(name, rows, plan=1_000_000.0, as_of="2026-11-11", prices=None, cash=3_000_000.0):
    sn = make_snapshot(rows, plan=plan, as_of=as_of, cash=cash)
    for h in sn["holdings"]:
        if prices and h["ticker"] in prices:
            h["current_price"] = prices[h["ticker"]]
    pth = tmp / f"snap-{name}.json"
    pth.write_text(json.dumps(sn, ensure_ascii=False), encoding="utf-8")
    return pth


def _both(pth, gi=None, cond=None, label=""):
    py_, js_ = run_py(pth, gi, cond), run_js(pth, gi, cond)["out"]
    check(f"{label}: Python = JS", not diff(py_, js_), "; ".join(diff(py_, js_)[:6]))
    return py_, {r["ticker"]: r for r in py_["rows"]}


KEEP6 = [(f"K{i}", 140_000, 13.9, "KEEP", {"price": 100.0}) for i in range(6)]

# неразворот 14 дней: срез → докупка в 14 дней нет; новое решение / правка плана позже дня сделки — есть; через 14 дней — есть
NR = KEEP6[:5] + [("B", 70_000, 10.0, "BALANCE", {"price": 100.0}), ("H", 120_000, 10.0, "BALANCE", {"price": 100.0})]   # H ниже лимита эмитента
sp_nr = _snap_file("nr", NR)
_nr_sold = gate_inputs(last_sell_at={"B": T("2026-11-05", "00:00")}, last_buy_at={"H": T("2026-11-03", "00:00")})
py_nr, b_nr = _both(sp_nr, _nr_sold, label="неразворот")
check("неразворот: B продана 05.11 — докупки нет до 19.11 (blocked, no_reversal), H куплена 03.11 — среза нет до 17.11",
      (b_nr["B"]["category"], b_nr["B"]["direction"], b_nr["B"]["reason"], b_nr["B"]["unblock_by"]) == ("blocked", None, "no_reversal:2026-11-19", "2026-11-19")
      and b_nr["B"]["no_reversal"] == {"until": "2026-11-19", "trade": "sell", "trade_at": "2026-11-05"}
      and (b_nr["H"]["category"], b_nr["H"]["direction"], b_nr["H"]["reason"]) == ("dormant", None, "no_reversal:2026-11-17"), (b_nr["B"], b_nr["H"]))
_, b_nr2 = _both(sp_nr, dict(_nr_sold, decisions=[dec("B", "2026-11-06", "HOLD", "2026-12-31")]), label="неразворот снят решением")
_, b_nr3 = _both(sp_nr, dict(_nr_sold, plan_changed_at={"B": T("2026-11-07", "12:00"), "H": T("2026-11-03", "18:00")}), label="неразворот, правка плана")
# через 14 дней: кеш на плане (свободного нет) — докупку B оплачивает срез H (А3: срез — на докупки сверх кеша)
sp_nr4 = _snap_file("nr4", NR, cash=500_000.0)
_, b_nr4 = _both(sp_nr4, dict(_nr_sold, last_sell_at={"B": T("2026-10-28", "00:00")}, last_buy_at={"H": T("2026-10-28", "00:00")}), label="неразворот через 14 дней")
check("неразворот снимает новое решение после дня сделки (B докупается)", b_nr2["B"]["direction"] == "buy" and b_nr2["B"]["no_reversal"] is None, b_nr2["B"])
check("неразворот снимает правка плана после дня сделки (B), правка в день сделки — нет (H)",
      b_nr3["B"]["direction"] == "buy" and b_nr3["H"]["reason"] == "no_reversal:2026-11-17", (b_nr3["B"], b_nr3["H"]))
check("неразворот: через 14 дней после сделки — снова докупка и срез", b_nr4["B"]["direction"] == "buy" and b_nr4["H"]["direction"] == "trim", (b_nr4["B"], b_nr4["H"]))


print("== 2. Лимиты концентрации JS = references/concentration-limits.yaml ==")
conc_js = run_js(sp, None, None)["conc"]
cfg = yaml.safe_load(LIMITS.read_text(encoding="utf-8"))
check("лимит по эмитенту по умолчанию", float(cfg["default_issuer_limit_pct"]) == conc_js["default_issuer_limit_pct"])
check("группы эмитентов", {k: sorted(v) for k, v in cfg["issuer_groups"].items()} == {k: sorted(v) for k, v in conc_js["issuer_groups"].items()})
ex_y = {k: (v["issuer"], float(v["limit_pct"]), str(v["review_date"])) for k, v in cfg["issuer_exceptions"].items()}
ex_j = {k: (v["issuer"], float(v["limit_pct"]), str(v["review_date"])) for k, v in conc_js["issuer_exceptions"].items()}
check("именованные исключения (эмитент, лимит, дата пересмотра)", ex_y == ex_j, f"{ex_y} vs {ex_j}")

print("== 2б. Лимит «акции + облигации эмитента» от всего портфеля: JS = Python (блок limits сигналов монитора) ==")
# считает сайт (monitor_limits.py); движки только закрывают докупку акций эмитента с breach_sum. ALFA — своя акция,
# GRPB — по группе эмитента GRPA (основной бумаги в книге нет), BETA — без превышения, GAMMA — превышения нет в блоке
_il_snap = make_snapshot([("ALFA", 100_000, 30.0, "BUY", None), ("GRPB", 100_000, 30.0, "BUY", None),
                          ("BETA", 100_000, 20.0, "BUY", None), ("GAMMA", 700_000, 20.0, "BUY", None)])
_il_block = {"schema": "issuer-limits@1", "status": "ok", "sum_limit_pct": "10.00", "issuers": [
    {"id": "ALFA", "stocks": ["ALFA"], "bonds": [{"isin": "RU000AFAKE01"}], "breach_sum": True, "breach_bonds": False},
    {"id": "GRPA", "stocks": [], "bonds": [{"isin": "RU000AFAKE02"}], "breach_sum": True, "breach_bonds": True},
    {"id": "BETA", "stocks": ["BETA"], "bonds": [], "breach_sum": False, "breach_bonds": False}]}
sp_il = tmp / "snap-il.json"
sp_il.write_text(json.dumps(_il_snap, ensure_ascii=False), encoding="utf-8")
_il_py = json.loads(json.dumps(run_auto(_il_snap, None, None, TEST_LIMITS, 1.0, issuer_limits=_il_block), default=str))
_il_js = run_js(sp_il, None, None, {"issuerLimits": _il_block})["out"]
check("лимит суммы эмитента: Python = JS", not diff(_il_py, _il_js), "; ".join(diff(_il_py, _il_js)[:6]))
_ilb = {r["ticker"]: r for r in _il_py["rows"]}
# «когда откроется» у лимита суммы — без подсказки о срезе: сайт продажу не предлагает (25.11.2026)
check("лимит суммы эмитента: докупка ALFA закрыта причиной concentration_breach:ALFA:sum, «когда доля эмитента опустится ниже лимита»",
      _ilb["ALFA"]["category"] == "blocked" and _ilb["ALFA"]["reason"] == "concentration_breach:ALFA:sum"
      and _ilb["ALFA"]["unblock_by"] == "когда доля эмитента опустится ниже лимита", _ilb["ALFA"])
check("лимит суммы эмитента: GRPB закрыта по группе эмитента GRPA (issuer_groups)",
      _ilb["GRPB"]["category"] == "blocked" and _ilb["GRPB"]["reason"] == "concentration_breach:GRPA:sum", _ilb["GRPB"])
check("лимит суммы эмитента: без превышения (BETA) — докупка открыта", _ilb["BETA"]["category"] == "open", _ilb["BETA"])
_il_none = json.loads(json.dumps(run_auto(_il_snap, None, None, TEST_LIMITS, 1.0), default=str))
check("лимит суммы эмитента: без блока limits — ALFA открыта (проверки нет)",
      {r["ticker"]: r for r in _il_none["rows"]}["ALFA"]["category"] == "open")
check("лимит суммы эмитента: JS без блока при Python с блоком → расхождение найдено",
      bool(diff(_il_py, run_js(sp_il, None, None, {})["out"])))
from concentration_limits import issuer_sum_reasons  # noqa: E402
check("issuer_sum_reasons: блок не той формы — пусто", issuer_sum_reasons([{"ticker": "ALFA"}], {"issuers": "x"}) == {}
      and issuer_sum_reasons([{"ticker": "ALFA"}], None) == {})

print("== 2в. Дни выхода из позиции: JS = Python (блок portfolio.liquidity сигналов монитора, вердикт block_buy) ==")
# порог считает сайт (liquidity.py), движки читают только block_buy: докупка закрыта, срез и продажа — только по плану
# владельца (как IPO-пауза, не как лимит эмитента). Лимиты концентрации выключены с обеих сторон, чтобы не смешивать причины.
# LQB — недобор BUY (закрыта), LQO — перевес BUY (не режется), LQT — перевес BALANCE (режется), LQS — SELL (продаётся
# целиком), OK1 — недобор BUY без флага (докупается); LQW — ban без block_buy (движки уровень не читают — открыта).
_lq_rows = [("LQB", 100_000, 30.0, "BUY", None), ("LQO", 400_000, 20.0, "BUY", None), ("LQT", 400_000, 20.0, "BALANCE", None),
            ("LQS", 100_000, 10.0, "SELL", None), ("OK1", 100_000, 20.0, "BUY", None), ("LQW", 50_000, 10.0, "BUY", None)]
_lq_snap = make_snapshot(_lq_rows, plan=1_150_000.0)   # план акций = книге: доли бумаг от плана — как от книги
_lq_block = {"status": "ok", "window": 60, "bad_pct": 20, "share_pct": 10, "warn_days": 1.0, "ban_days": 5.0, "items": {
    "LQB": {"level": "ban", "days": "7.20", "block_buy": True, "name": "LQB"},
    "LQO": {"level": "ban", "days": "12.00", "block_buy": True},
    "LQT": {"level": "ban", "days": None, "zero_bad_day": True, "block_buy": True},
    "LQS": {"level": "ban", "days": "6.10", "block_buy": True},
    "OK1": {"level": "warn", "days": "2.00"},
    "LQW": {"level": "ban", "days": "9.00"},
    "NOTHELD": {"level": "ban", "days": "9.00", "block_buy": True}}}
sp_lq = tmp / "snap-lq.json"
sp_lq.write_text(json.dumps(_lq_snap, ensure_ascii=False), encoding="utf-8")


def _lq_both(block, label):
    py_ = json.loads(json.dumps(run_auto(_lq_snap, None, None, None, 1.0, liquidity=block), default=str))
    js_ = run_js(sp_lq, None, None, {"limits": "none", **({"liquidity": block} if block is not None else {})})["out"]
    check(f"ликвидность {label}: Python = JS", not diff(py_, js_), "; ".join(diff(py_, js_)[:6]))
    return py_, {r["ticker"]: r for r in py_["rows"]}


_lq_py, _lqb = _lq_both(_lq_block, "с блоком")
_lq_none, _lqn = _lq_both(None, "без блока")
check("ликвидность: недобранная LQB с block_buy не покупается — blocked, liquidity_exit:7.20, «когда вырастет оборот бумаги», рубли в F",
      _lqb["LQB"]["category"] == "blocked" and _lqb["LQB"]["reason"] == "liquidity_exit:7.20" and _lqb["LQB"]["direction"] is None
      and _lqb["LQB"]["unblock_by"] == "когда вырастет оборот бумаги" and _lqb["LQB"]["frozen"] is True, _lqb["LQB"])
check("ликвидность: без блока та же LQB докупается (контраст)", _lqn["LQB"]["direction"] == "buy", _lqn["LQB"])
check("ликвидность: перевешенная LQO (план BUY) с block_buy НЕ режется — как и без блока (hold, не rebalancing)",
      _lqb["LQO"]["category"] == "dormant" and _lqb["LQO"]["direction"] is None and _lqb["LQO"]["trade_rub"] is None
      and _lqn["LQO"]["category"] == "dormant", (_lqb["LQO"], _lqn["LQO"]))
check("ликвидность: frozen_reason перевешенной LQO — liquidity_exit:12.00 (подпись, не продажа)",
      _lqb["LQO"]["frozen_reason"] == "liquidity_exit:12.00", _lqb["LQO"])
# срез даёт только слово плана: флаг дней выхода его не включает и не выключает
check("ликвидность: перевешенная LQT с планом BALANCE (и своим block_buy) режется до плана; срезаемая и без блока",
      _lqb["LQT"]["category"] == "rebalancing" and _lqb["LQT"]["direction"] == "trim" and _lqb["LQT"]["reason"] is None
      and _lqn["LQT"]["category"] == "rebalancing", (_lqb["LQT"], _lqn["LQT"]))
check("ликвидность: LQS с планом SELL продаётся целиком (цель 0), как без блока",
      _lqb["LQS"]["direction"] == "trim" and _lqb["LQS"]["target_rub"] == 0 and _lqn["LQS"]["direction"] == "trim", _lqb["LQS"])
check("ликвидность: OK1 без флага докупается; LQW с level ban без block_buy — открыта (движки читают только вердикт)",
      _lqb["OK1"]["direction"] == "buy" and _lqb["LQW"]["category"] == "open", (_lqb["OK1"], _lqb["LQW"]))
check("ликвидность: недобор LQB — «ждёт: нет мнения» (процедура) с блоком, без блока — нет",
      _lqb["LQB"]["wait_why"] == "no_view" and (_lq_py["gap"]["no_view"] or 0) > 0 and not _lq_none["gap"]["no_view"],
      (_lqb["LQB"]["wait_why"], _lq_py["gap"], _lq_none["gap"]))
_lq_t, _ = _lq_both({"items": {"LQT": {"level": "ban", "days": "8.00", "block_buy": True},
                                "LQS": {"level": "ban", "days": "6.10", "block_buy": True}}}, "флаг только у срезаемой и продаваемой")
_tr = lambda o: {r["ticker"]: r["delta_rub"] for r in o["rows"]}  # noqa: E731
check("ликвидность: флаг только у срезаемой (BALANCE) и продаваемой (SELL) бумаг — сделки те же, что без блока",
      _tr(_lq_t) == _tr(_lq_none), (_tr(_lq_t), _tr(_lq_none)))
_lq_bad, _lqx = _lq_both({"items": [{"LQB": {"block_buy": True}}]}, "блок не той формы")
check("ликвидность: блок не той формы — блокировки нет (LQB докупается)", _lqx["LQB"]["direction"] == "buy", _lqx["LQB"])
check("ликвидность: JS без блока при Python с блоком → расхождение найдено",
      bool(diff(_lq_py, run_js(sp_lq, None, None, {"limits": "none"})["out"])))
from concentration_limits import liquidity_reasons  # noqa: E402
check("liquidity_reasons: нулевой слабый день — liquidity_exit:zero; бумаги не в книге — нет; не та форма — пусто",
      liquidity_reasons([{"ticker": "LQT"}, {"ticker": "LQB"}], _lq_block) == {"LQT": "liquidity_exit:zero", "LQB": "liquidity_exit:7.20"}
      and liquidity_reasons([{"ticker": "LQB"}], None) == {} and liquidity_reasons([{"ticker": "LQB"}], {"items": []}) == {})

print("== 2г. Сохраняемые защиты (plan-book-spec.md §1): Д5 закрытая не покупается, Д8 нет доли класса, Д6 свёртка строк ==")
from gate_aware_sizing import GateAwareSizingError  # noqa: E402
_WATCH_C = gate_inputs([dec("C", "2026-11-01", "WATCH", "2026-12-31")])


def _executed_rows(out):
    """Идеальное исполнение результата: рубли бумаги += сделка (строки make_snapshot, цена 100)."""
    return [(r["ticker"], r["current_rub"] + (r["delta_rub"] or 0), r["plan_pct"], r["user_plan"], {"price": 100.0})
            for r in out["rows"]]


def _fx_pair(pth, gi=None, cond=None, issuer=None, liq=None):
    """(Python, JS) без лимитов эмитента; ошибка расчёта — ("ERR", текст)."""
    try:
        p = json.loads(json.dumps(run_auto(json.loads(pth.read_text(encoding="utf-8")), gi, cond, None, 1.0,
                                           issuer_limits=issuer, liquidity=liq), default=str))
    except GateAwareSizingError as exc:
        p = ("ERR", str(exc))
    opts = {"limits": "none", **({"issuerLimits": issuer} if issuer else {}), **({"liquidity": liq} if liq else {})}
    try:
        j = run_js(pth, gi, cond, opts)["out"]
    except RuntimeError as exc:
        j = ("ERR", str(exc))
    return p, j


def _closed_case(name, rows, plan, label):
    pth = _snap_file(name, rows, plan=plan)
    p, j = _fx_pair(pth, _WATCH_C)
    check(f"Д5 {label}: Python = JS", isinstance(p, dict) and isinstance(j, dict) and not diff(p, j),
          "; ".join(diff(p, j)[:6]) if isinstance(p, dict) and isinstance(j, dict) else (p, j))
    rc = {r["ticker"]: r for r in p["rows"]}["C"]
    check(f"Д5 {label}: закрытая решением «наблюдать» C не получает покупки (frozen, причина gate:)",
          rc["direction"] != "buy" and rc["frozen"] and "gate:" in (rc["frozen_reason"] or "")
          and not any(r["ticker"] == "C" and r["direction"] == "buy" for r in j["rows"]), rc)
    rp = _snap_file(name + "-2", _executed_rows(p), plan=plan)
    p2, j2 = _fx_pair(rp, _WATCH_C)
    for nm, out in (("Python", p2), ("JS", j2)):
        check(f"Д5 {label} ({nm}): повторный расчёт после идеального исполнения — ноль сделок",
              isinstance(out, dict) and not [r["ticker"] for r in out["rows"] if r["direction"] in ("buy", "trim")],
              out if not isinstance(out, dict) else [(r["ticker"], r["direction"], r["delta_rub"]) for r in out["rows"]])
    return p


# Д5: C закрыта решением «наблюдать»; прежде база упиралась в план класса и закрытая C получала «купить»
_D5R = [("A", 80_000, 40.0, "BALANCE", None), ("B", 60_000, 30.0, "BALANCE", None),
        ("C", 90_000, 20.0, "BALANCE", None), ("D", 150_000, 10.0, "KEEP", None)]
_d5b = _closed_case("d5-first", _D5R, 480_000.0, "план класса выше книги")
_b5 = {r["ticker"]: r for r in _d5b["rows"]}
check("Д5: A и B докупаются не выше плановых рублей (192 000 и 144 000), класс после сделок не выше плана акций",
      _b5["A"]["direction"] == _b5["B"]["direction"] == "buy" and _b5["A"]["current_rub"] + _b5["A"]["delta_rub"] <= 192_000
      and _b5["B"]["current_rub"] + _b5["B"]["delta_rub"] <= 144_000 and _d5b["class_after_rub"] <= 480_000 + 1,
      (_b5["A"]["delta_rub"], _b5["B"]["delta_rub"], _d5b["class_after_rub"]))
_d5p = _snap_file("d5-kinds", _D5R, plan=480_000.0)
p, j = _fx_pair(_d5p)
check("Д5 контроль: без закрытия C (недобор больше коридора) докупается — Python = JS",
      not diff(p, j) and {r["ticker"]: r for r in p["rows"]}["C"]["direction"] == "buy", {r["ticker"]: r["direction"] for r in p["rows"]})
for _lab, _kw, _code in (
        ("условие «пока ждём: наблюдать»", {"cond": conds([cdef("c-hold", "C", {"type": "date", "value": "2026-12-31"}, on="HOLD",
                                                                  while_="WATCH", scale=2)])}, "condition_hold:c-hold"),
        ("условие на покупку, «пока ждём: наблюдать»", {"cond": conds([cdef("c-buy", "C", {"type": "price_below", "value": 50.5}, on="BUY",
                                                                           while_="WATCH", scale=2)])}, "condition_hold:c-buy"),
        ("пауза после IPO", {"gi": gate_inputs(attrs={"C": ipo("2026-06-01")})}, "ipo_gate:"),
        ("дни выхода", {"liq": {"items": {"C": {"level": "ban", "days": "9.00", "block_buy": True}}}}, "liquidity_exit:9.00"),
        ("лимит суммы эмитента", {"issuer": {"schema": "issuer-limits@1", "status": "ok", "issuers": [
            {"id": "C", "stocks": ["C"], "bonds": [], "breach_sum": True, "breach_bonds": False}]}}, "concentration_breach:C:sum"),
        ("неразворот (продана 05.11)", {"gi": gate_inputs(last_sell_at={"C": "2026-11-05"})}, "no_reversal:")):
    p, j = _fx_pair(_d5p, **_kw)
    rc = {r["ticker"]: r for r in p["rows"]}["C"]
    check(f"Д5 закрытие «{_lab}»: C не покупается, Python = JS",
          not diff(p, j) and rc["direction"] is None and rc["frozen"] and (_code is None or _code in (rc["frozen_reason"] or "")), (rc, diff(p, j)[:3]))
p, j = _fx_pair(_d5p, cond=conds([cdef("c-buy", "C", {"type": "price_below", "value": 50.5}, on="BUY", while_="HOLD", scale=2)]))
check("Д5 условие на покупку с «пока ждём: держать» — C докупается, Python = JS",
      not diff(p, j) and {r["ticker"]: r for r in p["rows"]}["C"]["direction"] == "buy", ({r["ticker"]: r for r in p["rows"]}["C"], diff(p, j)[:3]))
# Д5 со срезами соседей: A и B выше плана срезаются, C закрыта — недобор C ждёт, а не покупается
_d5a = _closed_case("d5-trims", [("A", 120_000, 40.0, "BALANCE", None), ("B", 90_000, 30.0, "BALANCE", None),
                                 ("C", 40_000, 20.0, "BALANCE", None)], 220_000.0, "срезы соседей")   # класс выше плана на 30 000
check("Д5 срезы соседей: A и B срезаются, C — «ждёт», не покупается",
      {r["ticker"]: r["direction"] for r in _d5a["rows"]} == {"A": "trim", "B": "trim", "C": None}, [(r["ticker"], r["direction"]) for r in _d5a["rows"]])

# Д8: доли класса нет (ни «Доля план», ни «Планы» — нет / null / не число) → «не посчитано», одинаково; явный 0 → расчёт с предупреждением
_P8 = [("A", 140_000, 60.0, "BALANCE", None), ("B", 60_000, 30.0, "KEEP", None)]
for _lab, _mut in (("полей нет", lambda gm: (gm.pop("Планы"), gm.pop("Доля план"))),
                   ("null", lambda gm: gm.update({"Планы": None, "Доля план": None})),
                   ("строка", lambda gm: gm.update({"Планы": "500000", "Доля план": "0.05"}))):
    _s8 = make_snapshot(_P8, plan=500_000.0, as_of="2026-11-11")
    _mut(_s8["balance_summary"]["goals_matrix"][0])
    _p8 = tmp / "snap-d8.json"
    _p8.write_text(json.dumps(_s8, ensure_ascii=False), encoding="utf-8")
    p, j = _fx_pair(_p8)
    check(f"Д8 доля класса {_lab}: «не посчитано: нет плановой доли класса акций» в Python и JS",
          p == ("ERR", "нет плановой доли класса акций") and isinstance(j, tuple) and "нет плановой доли класса акций" in j[1], (p, j))
p, j = _fx_pair(_snap_file("d8-zero", _P8, plan=0.0))
check("Д8 доля класса 0: расчёт идёт, Python = JS, предупреждение class_plan_zero первым в обоих, A продаётся до нуля",
      isinstance(p, dict) and isinstance(j, dict) and not diff(p, j) and p.get("warnings", [None])[0] == "class_plan_zero"
      and j.get("warnings", [None])[0] == "class_plan_zero" and {r["ticker"]: r for r in p["rows"]}["A"]["target_rub"] == 0, (p, j))
p, j = _fx_pair(_snap_file("d8-ok", _P8, plan=500_000.0))
check("Д8 обычный план: предупреждения class_plan_zero нет", "class_plan_zero" not in p["warnings"] and "class_plan_zero" not in j["warnings"],
      (p.get("warnings"), j.get("warnings")))

# Д6: один тикер двумя строками основного счёта → одна строка (свёртка по тикеру), одинаково; строка ИИС-3 того же тикера
# в книгу не входит (книга — основной счёт); замороженные строки не мешают
_D6 = [("A", 100_000, 30.0, "BALANCE", None), ("A", 100_000, 30.0, "BALANCE", None), ("B", 600_000, 50.0, "BALANCE", None),
       ("C", 200_000, 20.0, "KEEP", None)]
p, j = _fx_pair(_snap_file("d6-dup", _D6))
check("Д6 тикер двумя строками: свёртка — одна строка A на 200 000, Python = JS",
      isinstance(p, dict) and isinstance(j, dict) and not diff(p, j)
      and [r["current_rub"] for r in p["rows"] if r["ticker"] == "A"] == [200_000.0], (p if not isinstance(p, dict) else diff(p, j)))
_s6 = make_snapshot(_D6, plan=1_000_000.0, as_of="2026-11-11")
_s6["holdings"][1]["account"] = "iis_3"
_p6 = tmp / "snap-d6-iis.json"
_p6.write_text(json.dumps(_s6, ensure_ascii=False), encoding="utf-8")
p, j = _fx_pair(_p6)
check("Д6/Д7 тот же тикер на основном счёте и на ИИС-3: в книге только основной счёт (A 100 000), Python = JS",
      isinstance(p, dict) and isinstance(j, dict) and not diff(p, j)
      and [r["current_rub"] for r in p["rows"] if r["ticker"] == "A"] == [100_000.0], (p if not isinstance(p, dict) else diff(p, j)))
_F6 = [("A", 200_000, 30.0, "BALANCE", None), ("A", 50_000, None, "KEEP", {"frozen": True}), ("FZ", 50_000, None, "KEEP", {"frozen": True}),
       ("FZ", 70_000, None, "KEEP", {"frozen": True}), ("B", 600_000, 50.0, "BALANCE", None), ("C", 200_000, 20.0, "KEEP", None)]
p, j = _fx_pair(_snap_file("d6-frozen", _F6))
check("Д6 замороженные строки (cost_basis) того же тикера или повтор замороженной — расчёт идёт, Python = JS",
      isinstance(p, dict) and isinstance(j, dict) and not diff(p, j), (p if not isinstance(p, dict) else "", j if not isinstance(j, dict) else ""))

print("== 3. Сверка ловит расхождение (тест проверяет сам себя) ==")
sp.write_text(json.dumps(CASES["перевес BALANCE в коридоре — без среза"][0], ensure_ascii=False), encoding="utf-8")
check("другой коридор в JS на докупке → расхождение найдено",
      bool(diff(run_py(sp_auto, None, AUTO_CONDS, 2.5), run_js(sp_auto, None, AUTO_CONDS, {"corridorPct": 1.0})["out"])))
check("другой коридор в JS → расхождение найдено", bool(diff(run_py(sp, None, None), run_js(sp, None, None, {"corridorPct": 0.5})["out"])))
sp.write_text(json.dumps(CASES[next(iter(CASES))][0], ensure_ascii=False), encoding="utf-8")
check("без лимитов концентрации в JS → расхождение найдено",
      bool(diff(run_py(sp, GATES, CONDS), run_js(sp, GATES, CONDS, {"limits": "none"})["out"])))
_mut = tmp / "mut"
_mut.mkdir()
for _f in ("rebalance-engine.js", "codelists.js", "conditions-merge.js", "last-word.js"):
    shutil.copy(REPO / "tools/assets" / _f, _mut / _f)
_lw = (_mut / "last-word.js").read_text(encoding="utf-8")
(_mut / "last-word.js").write_text(_lw.replace("ADD_COOLDOWN_DAYS = D.add_cooldown_days", "ADD_COOLDOWN_DAYS = D.add_cooldown_days + 1"), encoding="utf-8")
_eng, ENGINE = ENGINE, _mut / "rebalance-engine.js"
_dm = diff(run_py(sp_r, RS_GATES, RS_CONDS), run_js(sp_r, RS_GATES, RS_CONDS)["out"])
ENGINE = _eng
check("модуль (б) в JS с паузой докупки на день длиннее → расхождение найдено (R_COOL, R_MIX)",
      any(x.startswith("R_COOL.") for x in _dm) and any(x.startswith("R_MIX.") for x in _dm), _dm[:4])

print("== 4. Снапшоты хранилища с решениями и справочником бумаг и условиями conditions@2 ==")


def real_inputs():
    """Входы гейта и условий из рабочей папки (decision.md §4.2), только чтением:
    decisions/ + security-attrs.json и conditions.yaml (conditions@2) + conditions-state.json. Чего нет — None."""
    gi = None
    dec, attrs = MEM / "decisions", MEM / "security-attrs.json"
    if dec.is_dir():
        gi, _w = load_gate_inputs(str(dec), str(attrs) if attrs.exists() else None)
    cond = None
    if (MEM / "conditions.yaml").exists() and (MEM / "conditions-state.json").exists():
        cond, _w = load_conditions_inputs(str(MEM / "conditions.yaml"), str(MEM / "conditions-state.json"))
    return gi, cond


snaps = sorted((MEM / "snapshots").glob("portfolio-*.json")) if MEM and (MEM / "snapshots").is_dir() else []
gi_real, cd_real = real_inputs() if snaps else (None, None)
if not snaps:
    print("  · " + (REAL_OFF if not REAL else "пропуск — хранилище не смонтировано"))
else:
    print(f"  · решений {len((gi_real or {}).get('decisions') or [])}, условий {len((cd_real or {}).get('defs') or [])}"
          + ("" if gi_real else " — временного корня шага 9 нет, гейт без решений"))
    for sp in snaps[-3:]:
        try:
            py = run_py(sp, gi_real, cd_real, limits=load_limits_config(str(LIMITS)))
        except Exception as exc:  # noqa: BLE001 — старый снапшот без нужных полей: не про сверку
            print(f"  · {sp.name}: Python не посчитал ({str(exc)[:80]}) — пропуск")
            continue
        js = run_js(sp, gi_real, cd_real, {"limits": "real"})["out"]
        d = diff(py, js)
        acts = sum(1 for r in py["rows"] if r["direction"] in ("buy", "trim"))
        blk = sum(1 for r in py["rows"] if r["category"] == "blocked")
        check(f"{sp.name}: совпало ({len(py['rows'])} бумаг, действий {acts}, заблокировано {blk})", not d, "; ".join(d[:6]))

print("== 5. Живые цены поверх снапшота (apply_quotes / applyQuotes) ==")


def live_synth():
    """Синтетика: make_snapshot + qty, ИИС-позиция, фонд, итоги и строка класса с «Доля план»."""
    snap = make_snapshot(BASE_ROWS)
    for h in snap["holdings"]:
        h["qty"] = h["value_rub"] / h["current_price"]
        h["current_price_ts"] = "2026-10-13 09:00:00"
    snap["holdings"] += [
        {"ticker": "IISBK", "asset_type": "fund", "account": "iis_3", "qty": 100.0, "current_price": 50.0, "value_rub": 5000.0,
         "current_price_source": "moex_iss", "lot_size": 10, "is_blocked": False},          # ИИС: цену получает, NAV без ИИС не трогает
        {"ticker": "FUNDX", "asset_type": "fund", "account": "main", "qty": 1000.0, "current_price": 12.5, "value_rub": 12500.0,
         "current_price_source": "moex_iss", "lot_size": None, "is_blocked": False},         # фонд: цена + лот из котировки
        {"ticker": "BONDY", "asset_type": "bond", "account": "main", "qty": 10.0, "current_price": 98.0, "value_rub": 9800.0,
         "current_price_source": "moex_iss", "lot_size": 1, "is_blocked": False},            # облигации — вне волны 1
    ]
    bs = snap["balance_summary"]
    bs.update({"total_current_rub": bs["total_current_rub_excl_iis"], "total_current_rub_incl_iis": bs["total_current_rub_excl_iis"] + 600_000.0,
               "iis_balance_rub": 600_000.0})
    row = bs["goals_matrix"][0]
    row.update({"Доля план": 0.4, "Планы": 0.4 * bs["total_current_rub_excl_iis"],
                "Доля нынешняя": row["Сейчас"] / bs["total_current_rub_excl_iis"], "Изменение": 0.4 * bs["total_current_rub_excl_iis"] - row["Сейчас"]})
    return snap


syn = live_synth()
sp, qp = tmp / "snap.json", tmp / "quotes.json"
sp.write_text(json.dumps(syn, ensure_ascii=False), encoding="utf-8")
SKIP = {"BBBB", "NEWCO"}                                  # без котировки → missing, цена снапшота
q = shifted_quotes(syn, skip=lambda t: t in SKIP)
q["items"]["FUNDX"]["lot_size"] = 100
qp.write_text(json.dumps(q, ensure_ascii=False), encoding="utf-8")
py_snap = apply_quotes(json.loads(sp.read_text(encoding="utf-8")), q)
js = run_js_apply(sp, qp, GATES, CONDS, {"limits": TEST_LIMITS})
d = snap_diff(py_snap, js["snap"])
check("синтетика: apply_quotes Py = applyQuotes JS по всем полям снапшота", not d, "; ".join(d[:6]))
check("синтетика: JS не мутирует входной снапшот", js["pure"])
orig = json.loads(sp.read_text(encoding="utf-8"))
check("синтетика: Python не мутирует входной снапшот", syn == orig and apply_quotes(syn, q) is not syn)
d = diff(json.loads(json.dumps(run_auto(py_snap, GATES, CONDS, TEST_LIMITS, 1.0), default=str)), js["out"])
check("синтетика: run_auto / runAuto на пересчитанном снапшоте совпали", not d, "; ".join(d[:6]))

H = {h["ticker"]: h for h in py_snap["holdings"]}
H0 = {h["ticker"]: h for h in syn["holdings"]}
check("покрытие: применено moex_live, цена ×1.07/0.93, value_rub = qty×цена",
      H["GRPA"]["current_price_source"] == "moex_live" and abs(H["GRPA"]["value_rub"] - H["GRPA"]["qty"] * H["GRPA"]["current_price"]) < 0.01
      and H["GRPA"]["current_price"] != H0["GRPA"]["current_price"] and H["GRPA"]["current_price_ts"] == "2026-10-14 11:00:00")
check("покрытие: тикер без котировки — цена снапшота, в live_quotes.missing",
      all(H[t]["current_price"] == H0[t]["current_price"] and H[t]["current_price_source"] == "moex_iss" for t in SKIP)
      and sorted(py_snap["live_quotes"]["missing"]) == sorted(SKIP) and "GRPA" in py_snap["live_quotes"]["applied"], py_snap["live_quotes"])
check("покрытие: cost_basis не тронут", H["FROZEN"] == H0["FROZEN"])
check("покрытие: облигации не тронуты (волна 2)", H["BONDY"] == H0["BONDY"])
check("покрытие: лот фонда из котировки (был null), у остальных не меняется",
      H["FUNDX"]["lot_size"] == 100 and H["CCCC"]["lot_size"] == H0["CCCC"]["lot_size"])
bs, bs0 = py_snap["balance_summary"], syn["balance_summary"]
d_main = sum(H[t]["value_rub"] - H0[t]["value_rub"] for t in H if H[t].get("account") == "main")
d_iis = H["IISBK"]["value_rub"] - H0["IISBK"]["value_rub"]
check("покрытие: ИИС получил цену, NAV без ИИС сдвинулся только на main",
      H["IISBK"]["current_price_source"] == "moex_live" and d_iis != 0
      and abs(bs["total_current_rub_excl_iis"] - (bs0["total_current_rub_excl_iis"] + d_main)) < 0.02
      and abs(bs["total_current_rub"] - bs["total_current_rub_excl_iis"]) < 0.02
      and abs(bs["total_current_rub_incl_iis"] - (bs0["total_current_rub_incl_iis"] + d_main + d_iis)) < 0.02
      and abs(bs["iis_balance_rub"] - (bs0["iis_balance_rub"] + d_iis)) < 0.02, (bs, d_main, d_iis))
book_sum = sum(H[t]["value_rub"] for t in H if H[t]["asset_type"] == "stock" and H[t]["current_price_source"] != "cost_basis"
               and not H[t]["is_blocked"] and t != "TMON")
row = bs["goals_matrix"][0]
check("покрытие: Сейчас = Σ книги, Планы = Доля план × NAV', Изменение = Планы − Сейчас",
      abs(row["Сейчас"] - book_sum) < 0.02 and abs(row["Планы"] - 0.4 * bs["total_current_rub_excl_iis"]) < 0.02
      and abs(row["Изменение"] - (row["Планы"] - row["Сейчас"])) < 0.02
      and abs(row["Доля нынешняя"] - row["Сейчас"] / bs["total_current_rub_excl_iis"]) < 1e-9, row)
pt = py_snap["ref_actual"]["per_ticker"]
check("покрытие: доли активной книги суммируются в 100 %, planned_share_pct/user_plan не тронуты",
      abs(sum(v["real_share_pct"] for v in pt.values()) - 100) < 0.01
      and all(pt[t]["planned_share_pct"] == syn["ref_actual"]["per_ticker"][t]["planned_share_pct"] for t in pt))

print("-- 5б. Три снапшота хранилища, цены сдвинуты ±7 % по чётности тикера, каждый пятый без котировки --")
real = sorted((MEM / "snapshots").glob("portfolio-*.json"))[-3:] if MEM and (MEM / "snapshots").is_dir() else []
if not real:
    print("  · " + (REAL_OFF if not REAL else "пропуск — хранилище не смонтировано"))
for rp in real:
    snap = json.loads(rp.read_text(encoding="utf-8"))
    qr = shifted_quotes(snap, skip=lambda t: sum(map(ord, t)) % 5 == 0)
    qrp = tmp / "q_real.json"
    qrp.write_text(json.dumps(qr, ensure_ascii=False), encoding="utf-8")
    try:
        pys = apply_quotes(snap, qr)
        jsr = run_js_apply(rp, qrp, gi_real, cd_real)
        pya = json.loads(json.dumps(run_auto(pys, gi_real, cd_real, load_limits_config(str(LIMITS)), 1.0), default=str))
    except Exception as exc:  # noqa: BLE001 — старый снапшот без нужных полей: не про сверку
        print(f"  · {rp.name}: не посчитался ({str(exc)[:80]}) — пропуск")
        continue
    d = snap_diff(pys, jsr["snap"]) + diff(pya, jsr["out"])
    lq = pys["live_quotes"]
    check(f"{rp.name}: Py = JS (применено {len(lq['applied'])}, без котировки {len(lq['missing'])}, NAV' {pys['balance_summary']['total_current_rub_excl_iis']:.0f})",
          not d and jsr["pure"], "; ".join(d[:6]))

print("-- 5б2. Факт классов и матрицы валюта × класс по живым ценам: Σ классов = Σ ячеек = NAV' (фонды — класс из plan.funds) --")
_plan_p = MEM / "plan.json" if MEM else None
_funds = json.loads(_plan_p.read_text(encoding="utf-8")).get("funds") if _plan_p and _plan_p.is_file() else None
for rp in real:
    snap = json.loads(rp.read_text(encoding="utf-8"))
    bs0 = snap.get("balance_summary") or {}
    if not bs0.get("class_plan_vs_fact") or not bs0.get("matrix_plan_vs_fact"):
        print(f"  · {rp.name}: нет class_plan_vs_fact — пропуск")
        continue
    qr = shifted_quotes(snap, skip=lambda t: sum(map(ord, t)) % 5 == 0)
    qrp = tmp / "q_real_cls.json"
    qrp.write_text(json.dumps(qr, ensure_ascii=False), encoding="utf-8")
    pys = apply_quotes(snap, qr, _funds)
    jsr = run_js_apply(rp, qrp, gi_real, cd_real, {"fundClasses": _funds})
    d = snap_diff(pys, jsr["snap"])
    bsl = pys["balance_summary"]
    nav = bsl["total_current_rub_excl_iis"]
    sc0 = sum(r["actual_rub"] or 0 for r in bs0["class_plan_vs_fact"])
    sc = sum(r["actual_rub"] or 0 for r in bsl["class_plan_vs_fact"])
    sm = sum(r["actual_rub"] or 0 for r in bsl["matrix_plan_vs_fact"])
    st = next((r for r in bsl["class_plan_vs_fact"] if r["class"] == "Акции"), None)
    gm = next((r for r in bsl.get("goals_matrix") or [] if r.get("Валюта") == "RUB" and r.get("Бумага") == "Акция"), None)
    check(f"{rp.name}: классы по живым ценам — Py = JS", not d, "; ".join(d[:6]))
    # снапшот: Σ классов = NAV загрузчика; после цен расхождение не растёт (сдвиг ровно на ΣΔ main)
    check(f"{rp.name}: Σ классов − NAV' = Σ классов − NAV снапшота ({sc - nav:+.2f}), Σ ячеек матрицы = Σ классов",
          abs((sc - nav) - (sc0 - bs0["total_current_rub_excl_iis"])) < 0.5 and abs(sm - sc) < 0.5, (sc, sm, nav, sc0))
    check(f"{rp.name}: доли классов — от NAV', delta_rub = target_rub − actual_rub, «Акции» = Σ книги (goals_matrix)",
          all(r["actual_pct"] is None or abs(r["actual_pct"] - r["actual_rub"] / nav * 100) < 1e-3 for r in bsl["class_plan_vs_fact"])
          and all(r["target_pct"] is None or abs(r["delta_rub"] - (r["target_rub"] - r["actual_rub"])) < 0.02 for r in bsl["class_plan_vs_fact"])
          and (st is None or gm is None or abs(st["actual_rub"] - gm["Сейчас"]) < 0.5 + abs(sc0 - bs0["total_current_rub_excl_iis"])),
          (st, gm))

# синтетика: фонд с классом в плане (Золото USD), фонд без записи → «не отнесён», облигация валютной корзины, ИИС не сдвигает
_cs = make_snapshot([("GRPA", 400_000, 40.0, "BUY", {"price": 100.0})], nav=1_000_000.0)
for h in _cs["holdings"]:
    h["qty"] = h["value_rub"] / h["current_price"]
_cs["holdings"] += [
    {"ticker": "GLDF", "asset_type": "fund", "account": "main", "qty": 1000.0, "current_price": 100.0, "value_rub": 100_000.0, "current_price_source": "moex_iss"},
    {"ticker": "NOPLAN", "asset_type": "fund", "account": "main", "qty": 100.0, "current_price": 100.0, "value_rub": 10_000.0, "current_price_source": "moex_iss"},
    {"ticker": "IISF", "asset_type": "fund", "account": "iis_3", "qty": 100.0, "current_price": 100.0, "value_rub": 10_000.0, "current_price_source": "moex_iss"},
    {"ticker": "USDB", "isin": "XS000USDB", "asset_type": "bond", "account": "main", "qty": 10.0, "current_price": 100.0, "value_rub": 90_000.0,
     "nominal": 100.0, "nominal_currency": "USD", "plan_bucket": "USD", "accrued_int": 0.0, "current_price_source": "moex_iss", "is_blocked": False}]
_cs["balance_summary"].update({"total_current_rub_excl_iis": 1_000_000.0, "class_plan_vs_fact": [
    {"class": "Кеш", "target_pct": 10.0, "target_rub": 100_000.0, "actual_rub": 400_000.0, "actual_pct": 40.0, "delta_pp": -30.0, "delta_rub": -300_000.0},
    {"class": "Акции", "target_pct": 40.0, "target_rub": 400_000.0, "actual_rub": 400_000.0, "actual_pct": 40.0, "delta_pp": 0.0, "delta_rub": 0.0},
    {"class": "Облигация", "target_pct": 40.0, "target_rub": 400_000.0, "actual_rub": 90_000.0, "actual_pct": 9.0, "delta_pp": 31.0, "delta_rub": 310_000.0},
    {"class": "Золото", "target_pct": 10.0, "target_rub": 100_000.0, "actual_rub": 100_000.0, "actual_pct": 10.0, "delta_pp": 0.0, "delta_rub": 0.0},
    {"class": None, "target_pct": None, "target_rub": None, "actual_rub": 10_000.0, "actual_pct": 1.0, "delta_pp": None, "delta_rub": None}],
    "matrix_plan_vs_fact": [
    {"currency": "RUB", "class": "Акция", "target_pct": 40.0, "target_rub": 400_000.0, "actual_rub": 400_000.0, "actual_pct": 40.0, "delta_pp": 0.0, "delta_rub": 0.0},
    {"currency": "USD", "class": "Облигация", "target_pct": 40.0, "target_rub": 400_000.0, "actual_rub": 90_000.0, "actual_pct": 9.0, "delta_pp": 31.0, "delta_rub": 310_000.0}]})
_cq = {"schema": "quotes@1", "fetched_at": "2026-10-14T11:15:00+03:00", "stale": False, "fx": {"USD": 95.0, "date": "2026-10-14"}, "items": {
    "GRPA": {"price": 110.0, "lot_size": 1}, "GLDF": {"price": 90.0}, "NOPLAN": {"price": 120.0}, "IISF": {"price": 200.0},
    "USDB": {"price": 100.0, "face_value": 100.0, "face_unit": "USD", "accrued_int": 0.0, "isin": "XS000USDB"}}}
_csp, _cqp = tmp / "snap-cls.json", tmp / "q-cls.json"
_csp.write_text(json.dumps(_cs, ensure_ascii=False), encoding="utf-8")
_cqp.write_text(json.dumps(_cq, ensure_ascii=False), encoding="utf-8")
_cf = {"GLDF": {"class": "Золото", "currency": "USD"}}
_cpy = apply_quotes(_cs, _cq, _cf)
_cjs = run_js_apply(_csp, _cqp, None, None, {"fundClasses": _cf})["snap"]
check("классы, синтетика: Py = JS", not snap_diff(_cpy, _cjs), "; ".join(snap_diff(_cpy, _cjs)[:6]))
_cr = {r["class"]: r for r in _cpy["balance_summary"]["class_plan_vs_fact"]}
_mr = {(r["currency"], r["class"]): r for r in _cpy["balance_summary"]["matrix_plan_vs_fact"]}
# Δ: GRPA +40 000 (Акции), GLDF −10 000 (Золото, USD), NOPLAN +2 000 («не отнесён»), USDB 10×(100/100×100×95) = 95 000 → +5 000; ИИС вне
check("классы, синтетика: Акции 440 000, Золото 90 000, не отнесён 12 000, Облигация 95 000, Кеш 400 000; NAV' 1 037 000 = Σ",
      abs(_cr["Акции"]["actual_rub"] - 440_000) < 0.01 and abs(_cr["Золото"]["actual_rub"] - 90_000) < 0.01
      and abs(_cr[None]["actual_rub"] - 12_000) < 0.01 and abs(_cr["Облигация"]["actual_rub"] - 95_000) < 0.01
      and abs(_cr["Кеш"]["actual_rub"] - 400_000) < 0.01 and abs(_cpy["balance_summary"]["total_current_rub_excl_iis"] - 1_037_000) < 0.01
      and abs(sum(r["actual_rub"] for r in _cr.values()) - 1_037_000) < 0.01, _cr)
check("классы, синтетика: доли и дельты от NAV' (Акции 42,4301 %, target 414 800, delta −25 200), ячейки USD/Облигация и новая USD/Золото",
      abs(_cr["Акции"]["actual_pct"] - 42.4301) < 1e-4 and abs(_cr["Акции"]["target_rub"] - 414_800) < 0.01
      and abs(_cr["Акции"]["delta_rub"] + 25_200) < 0.01 and abs(_mr[("USD", "Облигация")]["actual_rub"] - 95_000) < 0.01
      and abs(_mr[("USD", "Золото")]["actual_rub"] + 10_000) < 0.01 and _mr[("USD", "Золото")]["target_pct"] is None
      and abs(_mr[("RUB", "Акция")]["actual_rub"] - 440_000) < 0.01, (_cr["Акции"], _mr))
_rcl = subprocess.run([NODE, "-e", r"""
const fs = require('fs'); const E = require(process.argv[1]);
const s0 = JSON.parse(fs.readFileSync(process.argv[2], 'utf8')), q = JSON.parse(fs.readFileSync(process.argv[3], 'utf8')), fc = JSON.parse(process.argv[4]);
const want = E.applyQuotes(s0, q, { fundClasses: fc }), got = E.applyQuotes(s0, q, {});
const h0 = JSON.stringify(got.holdings);
E.reclassLive(s0, got, fc);
process.stdout.write(JSON.stringify({ same: JSON.stringify(got.balance_summary) === JSON.stringify(want.balance_summary), holdings: JSON.stringify(got.holdings) === h0 }));
""", str(ENGINE), str(_csp), str(_cqp), json.dumps(_cf)], capture_output=True, text=True, timeout=60)
_rcj = json.loads(_rcl.stdout) if _rcl.returncode == 0 else {}
check("классы: reclassLive (вьюер, план загрузился после цен) = applyQuotes с plan.funds, позиции копии не тронуты", _rcj == {"same": True, "holdings": True}, _rcl.stderr[:300] or _rcj)
_cn = apply_quotes(_cs, _cq)
check("классы, синтетика: без plan.funds фонд GLDF — в «не отнесён» (правило загрузчика), Σ классов = NAV'",
      abs({r["class"]: r for r in _cn["balance_summary"]["class_plan_vs_fact"]}[None]["actual_rub"] - 2_000) < 0.01
      and abs(sum(r["actual_rub"] for r in _cn["balance_summary"]["class_plan_vs_fact"]) - 1_037_000) < 0.01)

print("-- 5в. P0: цена = value_rub/qty снапшота → доли и строка класса «Акция» не меняются --")
# Реальные value_rub снапшота НЕ равны qty × current_price (оценка снапшота из таблицы учёта идёт по другой
# цене, расхождение на книгу невелико). Поэтому «равные цены» берём как value_rub/qty —
# так проверяется сама формула (доли от книги, Сейчас = Σ книги, Планы = Доля план × NAV').
# Скачок от оценки снапшота к рыночной qty × цена — отдельно, справочно (не ошибка пересчёта).
for rp in real:
    snap = json.loads(rp.read_text(encoding="utf-8"))
    qeq = shifted_quotes(snap, factor=1.0)
    for h in snap["holdings"]:
        if h["ticker"] in qeq["items"] and h.get("qty"):
            qeq["items"][h["ticker"]]["price"] = h["value_rub"] / h["qty"]
    same = apply_quotes(snap, qeq)
    try:
        row0 = next(r for r in snap["balance_summary"]["goals_matrix"] if r["Валюта"] == "RUB" and r["Бумага"] == "Акция")
        row1 = next(r for r in same["balance_summary"]["goals_matrix"] if r["Валюта"] == "RUB" and r["Бумага"] == "Акция")
        p0, p1 = snap["ref_actual"]["per_ticker"], same["ref_actual"]["per_ticker"]
        bad = [t for t in p0 if p0[t].get("real_share_pct") is not None and abs(p0[t]["real_share_pct"] - p1[t]["real_share_pct"]) > 0.01]
        # Снапшот без таблицы учёта (balance_carried_from): строка «Акция» перенесена с другого дня и
        # с holdings не совпадает по построению — ждём не «не изменилась», а «= Σ книги по value_rub».
        if snap.get("balance_carried_from"):
            book = sum(float(h.get("value_rub") or 0) for h in snap["holdings"]
                       if h.get("asset_type") == "stock" and h.get("qty") and h.get("current_price_source") != "cost_basis")
            # доли ref_actual в таком снапшоте — тоже с дня баланса (extraction_date), сверяем с долями от книги
            val = {}
            for h in snap["holdings"]:
                if h.get("asset_type") == "stock" and h.get("qty") and h.get("current_price_source") != "cost_basis":
                    val[h["ticker"]] = val.get(h["ticker"], 0.0) + float(h.get("value_rub") or 0)
            bad = [t for t in p1 if p1[t].get("real_share_pct") is not None and t in val and book
                   and abs(p1[t]["real_share_pct"] - val[t] / book * 100) > 0.01]
            ok = (not bad and abs(row1["Сейчас"] - book) < 1)
            check(f"{rp.name}: баланс перенесён с {snap['balance_carried_from']} — доли = книга ±0.01 п.п. ({len(p1)} бумаг), Сейчас = Σ книги ±1 ₽ ({row1['Сейчас']:.0f})",
                  ok, f"доли: {bad[:4]}; Сейчас {row0['Сейчас']} → {row1['Сейчас']} при книге {book:.2f}")
        else:
            ok = (not bad and abs(row0["Сейчас"] - row1["Сейчас"]) < 1 and abs(row0["Планы"] - row1["Планы"]) < 1)
            check(f"{rp.name}: real_share_pct ±0.01 п.п. ({len(p0)} бумаг), Сейчас/Планы ±1 ₽ ({row1['Сейчас']:.0f} / {row1['Планы']:.0f})",
                  ok, f"доли: {bad[:4]}; Сейчас {row0['Сейчас']} → {row1['Сейчас']}; Планы {row0['Планы']} → {row1['Планы']}")
        mk = apply_quotes(snap, shifted_quotes(snap, factor=1.0))
        pm = mk["ref_actual"]["per_ticker"]
        print(f"    · справочно, цены = current_price снапшота: Сейчас {row0['Сейчас']:.0f} → "
              f"{next(r for r in mk['balance_summary']['goals_matrix'] if r['Валюта'] == 'RUB' and r['Бумага'] == 'Акция')['Сейчас']:.0f}, "
              f"макс. сдвиг доли {max(abs(p0[t]['real_share_pct'] - pm[t]['real_share_pct']) for t in p0 if p0[t].get('real_share_pct') is not None):.3f} п.п.")
    except (StopIteration, KeyError, TypeError) as exc:
        print(f"  · {rp.name}: в снапшоте нет нужных полей ({exc!r}) — пропуск")

print("-- 5г. Самопроверка: JS без пересчёта долей обязан разойтись --")
d = snap_diff(py_snap, run_js_apply(sp, qp, GATES, CONDS, {"noShares": True})["snap"])
check("applyQuotes без пересчёта real_share_pct → расхождение найдено", any("real_share_pct" in x for x in d), d[:3])

print("-- 5д. Облигации (TQOB/TQCB): цена — % номинала × курс ЦБ (валютные) + НКД в ₽; поиск SECID → ISIN; заблокированные не трогаются; нет курса — в missing_bonds --")
bsyn = live_synth()
bsyn["holdings"] = [h for h in bsyn["holdings"] if h["ticker"] != "BONDY"] + [
    {"ticker": "RU000A0ZZZ01", "isin": "RU000A0ZZZ01", "asset_type": "bond", "account": "main", "qty": 100.0, "current_price": 98.0,
     "nominal": 1000.0, "nominal_currency": "RUB", "accrued_int": 20.0, "value_rub": 100000.0, "current_price_source": "moex_iss", "is_blocked": False},   # ключ — ISIN (SECID у ISS другой)
    {"ticker": "RU000A1CORP", "isin": "RU000A1CORP", "asset_type": "bond", "account": "iis_3", "qty": 7.0, "current_price": 101.0,
     "nominal": 1000.0, "nominal_currency": "RUB", "accrued_int": 5.5, "value_rub": 7000.0, "current_price_source": "moex_iss", "is_blocked": False},   # ИИС, ключ — SECID
    {"ticker": "RU000A0ZZZ02", "isin": "RU000A0ZZZ02", "asset_type": "bond", "account": "main", "qty": 3.0, "current_price": 99.0,
     "nominal": 10000.0, "nominal_currency": "CNY", "accrued_int": 1400.0, "value_rub": 250000.0, "current_price_source": "moex_iss", "is_blocked": False},  # замещайка — по снапшоту
    {"ticker": "RU000A1GONE", "isin": "RU000A1GONE", "asset_type": "bond", "account": "main", "qty": 5.0, "current_price": 90.0,
     "nominal": 1000.0, "nominal_currency": "RUB", "accrued_int": 1.0, "value_rub": 4600.0, "current_price_source": "moex_iss", "is_blocked": False},    # нет в котировках
    {"ticker": "RU000A1BLCK", "isin": "RU000A1BLCK", "asset_type": "bond", "account": "main", "qty": 2.0, "current_price": 50.0,
     "nominal": 1000.0, "nominal_currency": "RUB", "accrued_int": 0.0, "value_rub": 1000.0, "current_price_source": "moex_iss", "is_blocked": True},      # заблокирована
]
bq = shifted_quotes(bsyn)
bq["items"]["SU99001RMFS1"] = {"price": 99.0, "price_kind": "last", "lot_size": 1, "board": "TQOB", "ts": "2026-10-14 11:00:00", "prev_close": 99.0,
                               "isin": "RU000A0ZZZ01", "accrued_int": 22.0, "face_value": 1000, "face_unit": "SUR"}
bq["items"]["RU000A1CORP"] = {"price": 100.5, "price_kind": "market", "lot_size": 1, "board": "TQCB", "ts": "2026-10-14 11:00:00", "prev_close": 100.0,
                              "isin": "RU000A1CORP", "accrued_int": 6.0, "face_value": 800, "face_unit": "SUR"}   # номинал амортизировался
bq["items"]["RU000A0ZZZ02"] = {"price": 98.5, "price_kind": "market", "lot_size": 1, "board": "TQOB", "ts": "2026-10-14 11:00:00", "prev_close": 99.0,
                               "isin": "RU000A0ZZZ02", "accrued_int": 1450.0, "face_value": 10000, "face_unit": "CNY", "currency_id": "SUR"}
bq["fx"] = {"USD": 80.0, "EUR": 90.0, "CNY": 11.5, "date": "2026-10-14"}
bq["items"]["RU000A1BLCK"] = {"price": 60.0, "price_kind": "last", "lot_size": 1, "board": "TQCB", "ts": "2026-10-14 11:00:00", "prev_close": 50.0,
                              "isin": "RU000A1BLCK", "accrued_int": 0.0, "face_value": 1000, "face_unit": "SUR"}
bsp, bqp = tmp / "snap_b.json", tmp / "quotes_b.json"
bsp.write_text(json.dumps(bsyn, ensure_ascii=False), encoding="utf-8")
bqp.write_text(json.dumps(bq, ensure_ascii=False), encoding="utf-8")
bpy = apply_quotes(json.loads(bsp.read_text(encoding="utf-8")), bq)
bjs = run_js_apply(bsp, bqp, GATES, CONDS)
d = snap_diff(bpy, bjs["snap"])
check("облигации: apply_quotes Py = applyQuotes JS по всем полям", not d, "; ".join(d[:6]))
BH = {h["ticker"]: h for h in bpy["holdings"]}
BH0 = {h["ticker"]: h for h in bsyn["holdings"]}
ofz, corp = BH["RU000A0ZZZ01"], BH["RU000A1CORP"]
check("облигация по ISIN: value = qty × (цена/100 × номинал + НКД) котировки, moex_live",
      ofz["current_price_source"] == "moex_live" and ofz["current_price"] == 99.0 and ofz["accrued_int"] == 22.0
      and abs(ofz["value_rub"] - 100 * (99.0 / 100 * 1000 + 22.0)) < 0.01, ofz)
check("облигация по SECID с амортизированным номиналом: берётся номинал котировки",
      corp["nominal"] == 800 and abs(corp["value_rub"] - 7 * (100.5 / 100 * 800 + 6.0)) < 0.01, corp)
fxb = BH["RU000A0ZZZ02"]
check("валютная облигация: value = qty × (цена/100 × номинал × курс ЦБ + НКД в ₽), moex_live",
      fxb["current_price_source"] == "moex_live"
      and abs(fxb["value_rub"] - 3 * (98.5 / 100 * 10000 * 11.5 + 1450.0)) < 0.01, fxb)
check("заблокированная и без котировки — по снапшоту",
      all(BH[t] == BH0[t] for t in ("RU000A1GONE", "RU000A1BLCK")))
lqb = bpy["live_quotes"]
check("missing_bonds: только пропавшая; заблокированные молча; в missing облигаций нет; fx_date — дата курса ЦБ",
      lqb["missing_bonds"] == ["RU000A1GONE"] and sorted(lqb["applied_bonds"]) == ["RU000A0ZZZ01", "RU000A0ZZZ02", "RU000A1CORP"]
      and not any(t.startswith("RU000") for t in lqb["missing"]) and lqb.get("fx_date") == "2026-10-14", lqb)
# нет курса / НКД не в рублях: валютная — в missing_bonds, остальное без изменений; Py = JS
for tag, mut in (("нет блока fx", lambda q: q.pop("fx")),
                 ("currency_id CNY (НКД не в рублях)", lambda q: q["items"]["RU000A0ZZZ02"].update(currency_id="CNY"))):
    q2 = copy.deepcopy(bq)
    mut(q2)
    q2p = tmp / "quotes_b2.json"
    q2p.write_text(json.dumps(q2, ensure_ascii=False), encoding="utf-8")
    p2 = apply_quotes(json.loads(bsp.read_text(encoding="utf-8")), q2)
    j2 = run_js_apply(bsp, q2p, GATES, CONDS)
    h2 = {h["ticker"]: h for h in p2["holdings"]}
    check(f"валютная облигация, {tag}: missing_bonds, по снапшоту, без fx_date; Py = JS",
          "RU000A0ZZZ02" in p2["live_quotes"]["missing_bonds"] and h2["RU000A0ZZZ02"] == BH0["RU000A0ZZZ02"]
          and "fx_date" not in p2["live_quotes"] and not snap_diff(p2, j2["snap"]), p2["live_quotes"])
bb, bb0 = bpy["balance_summary"], bsyn["balance_summary"]
d_main_b = sum(BH[t]["value_rub"] - BH0[t]["value_rub"] for t in BH if BH[t].get("account") == "main")
d_iis_b = sum(BH[t]["value_rub"] - BH0[t]["value_rub"] for t in BH if BH[t].get("account") != "main")
check("облигации сдвигают NAV и ИИС как акции (ΣΔ по счетам)",
      abs(bb["total_current_rub_excl_iis"] - (bb0["total_current_rub_excl_iis"] + d_main_b)) < 0.02
      and abs(bb["iis_balance_rub"] - (bb0["iis_balance_rub"] + d_iis_b)) < 0.02)

print("== 6. Перебор: Python = JS на случайных портфелях (наборы перебора §5.2, с лимитами — шаги 4, 7, 8) ==")
sys.path.insert(0, str(REPO / "tools/tests"))
import random as _random  # noqa: E402
import test_plan_book_fuzz as _FZ  # noqa: E402
JS_BATCH = r"""
const E = require(process.argv[1]);
const cases = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
const out = {};
for (const c of cases) { try { out[c.id] = E.runAuto(c.snap, c.gi, null, c.opts); } catch (e) { out[c.id] = { error: String(e.message || e) }; } }
process.stdout.write(JSON.stringify(out));
"""
for _kind, _n in (("small", 150), ("small_lim", 250), ("large", 150)):
    _rng = _random.Random(_FZ.SEEDS[0])
    _cases, _py = [], {}
    for _i in range(_n):
        _c = _FZ.gen(_rng, _kind)
        _s = _FZ.build(_c)
        _g = _FZ.gate_inputs(_c)
        _py[str(_i)] = json.loads(json.dumps(run_auto(_s, _g, None, _c["lim"], 1.0, today=_FZ.TODAY), default=str))
        _cases.append({"id": str(_i), "snap": _s, "gi": _g, "opts": {"limits": _c["lim"], "today": _FZ.TODAY, "corridorPct": 1.0}})
    _cp = tmp / f"fz-{_kind}.json"
    _cp.write_text(json.dumps(_cases, ensure_ascii=False), encoding="utf-8")
    _r = subprocess.run([NODE, "-e", JS_BATCH, str(ENGINE), str(_cp)], capture_output=True, text=True, timeout=300)
    _js = json.loads(_r.stdout) if _r.returncode == 0 else {}
    _bad = [(k, diff(_py[k], _js.get(k) or {"rows": []})[:3]) for k in _py if "error" in (_js.get(k) or {"error": 1})
            or diff(_py[k], _js[k])]
    check(f"перебор {_kind}: {_n} портфелей — Python = JS (сделки, «ждёт», лимиты, «слово мешает»)", not _bad, _bad[:2])



def _odd_gen(rng):
    """Цены с дробной частью (13,7 ₽, 287,5 ₽) и лоты 1–100: суммы на точной границе лота (класс расхождения —
    второй проход давал в JS на лот больше: порядок вычитания докупок и floor без допуска)."""
    n = rng.randint(2, 18)
    plans = [rng.choice([0, 1, 2, 3, 5, 8, 10, 15, 20, 30]) for _ in range(n)]
    sc = rng.choice([1.0, 100 / (sum(plans) or 1), 97 / (sum(plans) or 1)])
    ps = []
    for i in range(n):
        price, lot = rng.choice([1.0, 13.7, 100.0, 287.5, 1500.0, 6000.0]), rng.choice([1, 1, 10, 100])
        rub = max(0, round(round(plans[i] * sc, 2) / 100 * 2_000_000 * rng.uniform(0.0, 2.0) / (price * lot))) * price * lot
        ps.append(dict(t=f"T{i:02d}", rub=float(rub), plan=round(plans[i] * sc, 2) if rng.random() > 0.07 else None,
                       price=price, lot=lot, word=rng.choice(["BALANCE"] * 4 + ["BUY", "KEEP", "SELL"]), closed=rng.random() < 0.25))
    book = sum(p_["rub"] for p_ in ps)
    cls = rng.choice([0.25, 0.4, 0.55])
    base = max(book, 1) / cls * rng.uniform(0.5, 1.6)
    cash = base * rng.choice([0.0, 0.01, 0.05, 0.1, 0.25])
    return dict(papers=ps, cls=cls, cash=cash, bonds=max(0.0, base - book - cash), lim=None,
                corr=rng.choice([0.25, 0.5, 1.0, 2.0, 3.0]))


_AUDIT = json.loads((REPO / "tools/tests/fixtures/plan-book/audit-cases.json").read_text(encoding="utf-8"))
_rng = _random.Random(31337)
_odd = list(_AUDIT["parity"]) + [_odd_gen(_rng) for _ in range(600)]
_cases, _py = [], {}
for _i, _c in enumerate(_odd):
    _s, _g = _FZ.build(_c), _FZ.gate_inputs(_c)
    _py[str(_i)] = json.loads(json.dumps(run_auto(_s, _g, None, None, _c["corr"], today=_FZ.TODAY), default=str))
    _cases.append({"id": str(_i), "snap": _s, "gi": _g, "opts": {"limits": None, "today": _FZ.TODAY, "corridorPct": _c["corr"]}})
_cp = tmp / "fz-odd.json"
_cp.write_text(json.dumps(_cases, ensure_ascii=False), encoding="utf-8")
_r = subprocess.run([NODE, "-e", JS_BATCH, str(ENGINE), str(_cp)], capture_output=True, text=True, timeout=300)
_js = json.loads(_r.stdout) if _r.returncode == 0 else {}
_bad = [(k, diff(_py[k], _js.get(k) or {"rows": []})[:3]) for k in _py if "error" in (_js.get(k) or {"error": 1})
        or diff(_py[k], _js[k])]
check(f"перебор «дробные цены» (зерно 31337, коридор 0,25–3 %, граничный случай первым): {len(_odd)} портфелей — Python = JS", not _bad, _bad[:2])

shutil.rmtree(tmp, ignore_errors=True)
print(f"\nrebalance_parity: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
