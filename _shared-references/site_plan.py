#!/usr/bin/env python3
"""План сайта поверх плановых полей снапшота: плановые доли — только из `Portfolio/plan.json`, снапшот — факт.

Снапшот собирается с планом на дату сборки; после правки плана на сайте его плановые поля устаревают. Скрипты,
которые читают план (доли бумаг, слова плана, доли классов, матрица «валюта × класс», корзины облигаций), берут
снапшот через `apply` — копию с планом сайта. ЗЕРКАЛО вьюера: `planApplyToSnapshot` (бумаги), `planClassPct` /
`planMatrixPct` / `planBucketPct` (классы, матрица, корзины), `nowPlanSnapshot` (доля RUB/Акция для «Сейчас»).
Формулы производных полей — как у загрузчика (`assemble_snapshot.py`: build_class_breakdown, _bonds_plan_base).

Чистые функции, кроме `load` / `near`. Плана нет — снапшот как есть; доли нет в плане — значение снапшота.
В упакованном скилле модуль лежит в `scripts/` (pack.sh кладёт по импорту).
"""
from __future__ import annotations

import copy
import json
import os
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# поля строки ref_actual.per_ticker ← поля plan.stocks.<T> (ЗЕРКАЛО planApplyToSnapshot)
STOCK_FIELDS = (("planned_share_pct", "plan_pct"), ("user_plan", "user_plan"), ("user_status", "user_status"),
                ("user_note_ref", "note_ref"), ("user_note_ai", "note_ai"), ("ref_new_pct", "ref_new_pct"),
                ("ref_old_pct", "ref_old_pct"))
CLASS_OF_MATRIX = {"Акция": "Акции"}   # класс матрицы → класс classes (остальные совпадают)


def load(path: str) -> dict[str, Any] | None:
    """plan.json по пути; нет файла или не JSON-объект — None."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def near(snapshot_path: str) -> dict[str, Any] | None:
    """Portfolio/plan.json рядом со снапшотом (Portfolio/snapshots/…); нет — None."""
    return load(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(snapshot_path))), "plan.json"))


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def share_to_pct(share: Any) -> float | None:
    """Доля единицы → %, два знака, половина вверх (как _shareToPct страницы и загрузчик)."""
    s = _num(share)
    return None if s is None else float((Decimal(str(s)) * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def stock_fields(pe: dict[str, Any]) -> dict[str, Any]:
    """Поля строки ref_actual.per_ticker из записи plan.stocks.<T> (ЗЕРКАЛО planApplyToSnapshot)."""
    out = {dst: pe.get(src) for dst, src in STOCK_FIELDS}
    n, o = _num(pe.get("ref_new_pct")), _num(pe.get("ref_old_pct"))
    if n is not None and o is not None:
        out["ref_delta_pct"] = round(n - o, 4)
    return out


def shares(plan_doc: dict[str, Any] | None) -> dict[str, dict]:
    """Доли плана единицы: {classes {класс: доля}, matrix {(валюта, класс): доля}, buckets {ключ: доля}}; без
    числа — нет ключа. Ячейка RUB/Акция без матрицы — доля класса «Акции» (ЗЕРКАЛО nowPlanSnapshot)."""
    p = plan_doc if isinstance(plan_doc, dict) else {}

    def rows(sec):
        return [r for r in p.get(sec) or [] if isinstance(r, dict) and _num(r.get("share")) is not None]
    cl = {r.get("class"): _num(r["share"]) for r in rows("classes")}
    mx = {(r.get("currency"), r.get("class")): _num(r["share"]) for r in rows("matrix")}
    if ("RUB", "Акция") not in mx and "Акции" in cl:
        mx[("RUB", "Акция")] = cl["Акции"]
    return {"classes": cl, "matrix": mx, "buckets": {r.get("key"): _num(r["share"]) for r in rows("bond_buckets")}}


def _same(share: float, old: Any) -> bool:
    o = _num(old)
    return o is not None and abs(share - o) < 1e-9


def _set_target(row: dict[str, Any], pct: float, base: float | None) -> bool:
    """target_pct и производные строки «план / факт» (target_rub = % × база, delta_pp, delta_rub); % тот же, что
    в снапшоте, — строка как есть (False)."""
    old = _num(row.get("target_pct"))
    if old is not None and abs(old - pct) < 1e-9:
        return False
    row["target_pct"] = pct
    if base is not None:
        row["target_rub"] = round(pct / 100 * base, 2)
        if _num(row.get("actual_rub")) is not None:
            row["delta_rub"] = round(row["target_rub"] - float(row["actual_rub"]), 2)
    if _num(row.get("actual_pct")) is not None:
        row["delta_pp"] = round(pct - float(row["actual_pct"]), 4)
    return True


def apply(snapshot: dict[str, Any], plan_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Копия снапшота с планом сайта: бумаги (ref_actual.per_ticker), классы (class_plan_vs_fact), матрица
    (goals_matrix «Доля план» / «Планы» / «Изменение», matrix_plan_vs_fact), корзины облигаций (bonds_plan_vs_fact,
    bonds_plan_base). Метка `site_plan` = {applied, updated_at}. Плана нет — снапшот как есть (тот же объект)."""
    if not isinstance(snapshot, dict) or not isinstance(plan_doc, dict):
        return snapshot
    snap = copy.deepcopy(snapshot)
    stocks = plan_doc.get("stocks")
    if isinstance(stocks, dict) and isinstance(snap.get("ref_actual"), dict):
        pt = snap["ref_actual"].get("per_ticker")
        if not isinstance(pt, dict):
            pt = snap["ref_actual"]["per_ticker"] = {}
        for t, pe in stocks.items():
            if isinstance(pe, dict):
                row = pt.get(t) if isinstance(pt.get(t), dict) else {"ticker": t}
                row.update(stock_fields(pe))
                pt[t] = row
    sh = shares(plan_doc)
    bs = snap.get("balance_summary")
    if isinstance(bs, dict):
        nav = _num(bs.get("total_current_rub_excl_iis"))
        for r in bs.get("class_plan_vs_fact") or []:
            if isinstance(r, dict) and sh["classes"].get(r.get("class")) is not None:
                _set_target(r, share_to_pct(sh["classes"][r["class"]]), nav)
        for r in bs.get("matrix_plan_vs_fact") or []:
            if isinstance(r, dict) and sh["matrix"].get((r.get("currency"), r.get("class"))) is not None:
                _set_target(r, share_to_pct(sh["matrix"][(r["currency"], r["class"])]), nav)
        for r in bs.get("goals_matrix") or []:
            s = sh["matrix"].get((r.get("Валюта"), r.get("Бумага"))) if isinstance(r, dict) else None
            if s is None or _same(s, r.get("Доля план")):   # доля та же — строка снапшота как есть
                continue
            r["Доля план"] = s
            if nav:
                r["Планы"] = round(s * nav, 2)
                if _num(r.get("Сейчас")) is not None:
                    r["Изменение"] = round(r["Планы"] - float(r["Сейчас"]), 2)
        _apply_buckets(bs, sh)
    snap["site_plan"] = {"applied": True, "updated_at": plan_doc.get("updated_at")}
    return snap


def _apply_buckets(bs: dict[str, Any], sh: dict[str, dict]) -> None:
    """Корзины облигаций: target_pct — доля корзины от плана облигаций; target_rub — от плана класса «Облигация»
    (target_rub строки класса); поля *_of_plan и bonds_plan_base — от Pb = доля класса × база без фондов вне
    балансировки (база — bonds_plan_base.base_rub снапшота), как _bonds_plan_base загрузчика."""
    rows = [r for r in bs.get("bonds_plan_vs_fact") or [] if isinstance(r, dict)]
    if not rows:
        return
    obl = next((r for r in bs.get("class_plan_vs_fact") or [] if isinstance(r, dict) and r.get("class") == "Облигация"), {})
    cls_rub = _num(obl.get("target_rub"))
    cls_changed = obl.get("target_pct") is not None and _num(obl.get("target_pct")) != _num((bs.get("bonds_plan_base") or {}).get("class_plan_pct"))
    changed = cls_changed
    for r in rows:
        s = sh["buckets"].get(r.get("bucket_key"))
        if s is not None and _set_target(r, share_to_pct(s), cls_rub):
            changed = True
        elif cls_changed and _num(r.get("target_pct")) is not None and cls_rub is not None:   # план класса сменился — рубли корзин
            r["target_rub"] = round(float(r["target_pct"]) / 100 * cls_rub, 2)
            if _num(r.get("actual_rub")) is not None:
                r["delta_rub"] = round(r["target_rub"] - float(r["actual_rub"]), 2)
    pbb = bs.get("bonds_plan_base")
    if not isinstance(pbb, dict) or not changed:
        return
    B = _num(pbb.get("base_rub"))
    p = share_to_pct(sh["classes"]["Облигация"]) if sh["classes"].get("Облигация") is not None else _num(obl.get("target_pct"))
    pb = None if p is None or B is None or B <= 0 else (0.0 if p == 0 else p / 100 * B)
    fb = sum(_num(r.get("actual_rub")) or 0.0 for r in rows)
    for r in rows:
        a = _num(r.get("actual_rub")) or 0.0
        t = _num(r.get("target_pct"))
        r["actual_pct_of_plan"] = round(a / pb * 100, 4) if pb else None
        r["delta_pp_of_plan"] = round(t - r["actual_pct_of_plan"], 4) if t is not None and r["actual_pct_of_plan"] is not None else None
        r["target_rub_of_plan"] = round(t / 100 * pb, 2) if pb is not None and t is not None else None
        r["delta_rub_of_plan"] = round(r["target_rub_of_plan"] - a, 2) if r["target_rub_of_plan"] is not None else None
    pbb.update({"class_plan_pct": p, "plan_rub": round(pb, 2) if pb is not None else None,
                "gap_cls_pct": round((fb - pb) / pb * 100, 4) if pb else None})
