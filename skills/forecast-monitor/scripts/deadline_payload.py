#!/usr/bin/env python3
"""
deadline_payload.py — сроки прогнозов и сценариев без сети: сборщик `forecasts[]` для monitor_alerts.compute
по папкам `forecasts/` и `scenarios/` и сводка `deadline-check@1` (её пишет hub-notify в `_hub/checks/deadlines.json`).

Что считается сроком: алерты compute с датой — `review` (next_due), `horizon_passed`, `deadline`, `monitoring`
(check_date), `outcome_capture` (резолв без исхода). Пороги и фальсификаторы без даты — работа монитора с поиском
в сети, в сводку не входят. Условия, катализаторы обзоров и калибровка — не сюда (сроки условий считает hub-notify,
катализаторы и поиск — сам монитор). Отчёт монитора `monitor-reports/*` не читается и не пишется.

Плоская запись `forecasts[]` (форма входа monitor_alerts, SKILL.md forecast-monitor §2.1): верх YAML как есть плюс
`basename`, а `forecast_date`, `topic`, `domain`, `horizon`, `horizons`, `central_estimate`, `confidence` — из блока
`forecast:` (прогноз) или `matrix:` (сценарий, дата — `matrix.date`), если их нет на верхнем уровне.

`category` строки — та же категория, что монитор пишет в `alerts[]` отчёта (SKILL.md §7.2): review → stale,
horizon_passed → horizon_passed, deadline → event_window, monitoring → factor_breach, outcome_capture → prediction_due.
По basename + category вьюер прячет строку, если отчёт монитора моложе 3 дней и в нём предупреждение о том же.

Сайт поверх compute (выход монитора для модели не меняется): `severity` строки — по дате относительно `today`:
прошедшее (date < today) — цвет монитора (`red`/`yellow`), сегодня и будущее — `soon` («на этой неделе», не красное;
push берёт только `red`, поэтому будущий срок становится новым красным один раз — на следующий день после даты);
`monitor_severity` — цвет монитора как был. `reason` — что сделать: `close` (горизонт или исход — закрыть прогноз
с исходом), `monitor` (событие или проверка прошли — проверит монитор), `review` (пересмотр просрочен), `abandoned`
(матрица сценариев «похоже, забыли закрыть»: активна, но её не использует ни один активный прогноз, нет её в весах
стресса `scenarios/stress-weights-*.json` и в последнем стрессе `Portfolio/stress/stress-*.yaml` `scenario_matrix_ref`;
ставится вместо `review` у строки ревью такой матрицы, поле `abandoned.stress` — матрица, по которой считает стресс),
`matrix_review` (пересмотр используемой матрицы: матрица — карта неопределённости, по сроку не пересобирается; строка
не красная — `severity: yellow` при прошедшей дате, push её новым красным не считает).

CLI:
    python3 deadline_payload.py --root <Claude-Memory> [--today ГГГГ-ММ-ДД] [--payload] [--pretty]
      без --payload — сводка deadline-check@1; с --payload — только вход для monitor_alerts.py
Зависимости: PyYAML; monitor_alerts.py — рядом.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import monitor_alerts  # noqa: E402

SCHEMA = "deadline-check@1"
FOLDERS = ("forecasts", "scenarios")
DATED_KINDS = ("review", "horizon_passed", "deadline", "monitoring", "outcome_capture")
CATEGORY = {"review": "stale", "horizon_passed": "horizon_passed", "deadline": "event_window",
            "monitoring": "factor_breach", "outcome_capture": "prediction_due"}
LIFT = ("topic", "domain", "horizon", "horizons", "central_estimate", "confidence")
REASON = {"review": "review", "horizon_passed": "close", "outcome_capture": "close", "deadline": "monitor",
          "monitoring": "monitor"}
SEV_RANK = {"red": 0, "yellow": 1, "soon": 2}
_STRESS_RE = re.compile(r"^stress-(\d{4}-\d{2}-\d{2}).*\.ya?ml$")
_MREF_RE = re.compile(r"^scenario_matrix_ref:\s*['\"]?([^'\"\s#]+)", re.M)


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:10] if isinstance(v, date) and not isinstance(v, datetime) else v.isoformat()
    return v


def flatten(basename: str, doc: dict) -> dict:
    """Плоская запись forecasts[] для monitor_alerts.compute."""
    rec = dict(doc)
    rec["basename"] = basename
    inner = doc.get("forecast") if isinstance(doc.get("forecast"), dict) else doc.get("matrix")
    inner = inner if isinstance(inner, dict) else {}
    if rec.get("forecast_date") is None:
        rec["forecast_date"] = inner.get("date") or inner.get("created_date")
    for k in LIFT:
        if rec.get(k) is None and inner.get(k) is not None:
            rec[k] = inner[k]
    return rec


def collect(root) -> tuple[list[dict], list[dict]]:
    """→ (forecasts[], пропущенные [{file, reason}]). Нечитаемый YAML — в пропущенные, остальные идут."""
    root = Path(root).expanduser()
    out, bad = [], []
    for folder in FOLDERS:
        try:
            files = sorted(p for p in (root / folder).iterdir()
                           if p.is_file() and p.suffix in (".yaml", ".yml") and not p.name.startswith(("_", ".")))
        except FileNotFoundError:
            continue
        for p in files:
            try:
                doc = _jsonable(yaml.safe_load(p.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
                bad.append({"file": f"{folder}/{p.name}", "reason": f"{type(e).__name__}"})
                continue
            if not isinstance(doc, dict):
                bad.append({"file": f"{folder}/{p.name}", "reason": "не объект"})
                continue
            rec = flatten(p.name, doc)
            rec["_layer"] = folder
            out.append(rec)
    return out, bad


def _stem(v) -> str:
    """'scenarios/scenario-x-2026-04-30.yaml' | 'scenario-x-2026-04-30.md' | 'scenario-x-2026-04-30' → stem."""
    return re.sub(r"\.(ya?ml|md)$", "", str(v).strip().split("/")[-1])


def _strings(o):
    if isinstance(o, dict):
        for x in o.values():
            yield from _strings(x)
    elif isinstance(o, list):
        for x in o:
            yield from _strings(x)
    elif isinstance(o, str):
        yield o


def stress_matrices(root) -> list[str]:
    """Матрицы, по которым считает стресс: из весов сайта `scenarios/stress-weights-*.json` (поле matrix) и из
    последнего стресса `Portfolio/stress/stress-<дата>-*.yaml` (scenario_matrix_ref). Первая — последнего стресса."""
    root = Path(root).expanduser()
    out = []
    try:
        runs = sorted((p for p in (root / "Portfolio" / "stress").iterdir() if _STRESS_RE.match(p.name)),
                      key=lambda p: (_STRESS_RE.match(p.name).group(1), p.name))
    except OSError:
        runs = []
    if runs:
        try:
            m = _MREF_RE.search(runs[-1].read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            m = None
        if m:
            out.append(_stem(m.group(1)))
    for p in sorted((root / "scenarios").glob("stress-weights-*.json")) if (root / "scenarios").is_dir() else []:
        try:
            m = json.loads(p.read_text(encoding="utf-8")).get("matrix")
        except (OSError, ValueError, AttributeError):
            continue
        if m and _stem(m) not in out:
            out.append(_stem(m))
    return out


def abandoned_matrices(root, fc: list[dict]) -> dict:
    """Активные матрицы сценариев без пользователя: stem → {stress: матрица последнего стресса или None}.
    Пользователь — активный прогноз, у которого где угодно строкой стоит имя матрицы (conditional_on_scenarios.
    source_matrix, geopolitics_translation.source_scenario_matrix, forecast.source_scenario, axis_link.scenario_ref …:
    путь, имя с расширением или без), веса стресса или последний стресс. Упоминание темы прозой — не пользование."""
    scen = {_stem(f["basename"]) for f in fc if f.get("_layer") == "scenarios" and (f.get("status") or "active") == "active"}
    if not scen:
        return {}
    stress = stress_matrices(root)
    used = set(stress)
    for f in fc:
        if f.get("_layer") == "forecasts" and (f.get("status") or "active") == "active":
            used.update(st for st in (_stem(x) for x in _strings(f) if "scenario" in x) if st in scen)
    return {st: {"stress": stress[0] if stress else None} for st in sorted(scen - used)}


def payload(root, today: str) -> dict:
    fc, _ = collect(root)
    return {"today": today, "forecasts": [{k: v for k, v in f.items() if k != "_layer"} for f in fc]}


def _item_date(a: dict) -> str | None:
    return a.get("due_date") or a.get("horizon_date") or a.get("date") or a.get("check_date") or a.get("resolve_date")


def check(root, today: str, ran_at: str | None = None) -> dict:
    """Сводка deadline-check@1: строки-сроки по active-прогнозам и сценариям (красные первыми, затем по дате)."""
    fc, bad = collect(root)
    layer = {f["basename"]: f["_layer"] for f in fc}
    lost = abandoned_matrices(root, fc)
    res = monitor_alerts.compute({"today": today, "forecasts": [{k: v for k, v in f.items() if k != "_layer"} for f in fc]})
    items = []
    for f in res.get("active_files") or []:
        if f.get("skipped"):
            continue
        for a in f.get("alerts") or []:
            if a.get("kind") not in DATED_KINDS or a.get("severity") not in ("red", "yellow"):
                continue
            d = _item_date(a)
            ab = lost.get(_stem(f["basename"])) if a["kind"] == "review" else None
            lay = layer.get(f["basename"], "forecasts")
            mrev = a["kind"] == "review" and lay == "scenarios" and ab is None
            sev = "soon" if d and str(d)[:10] >= today else ("yellow" if mrev else a["severity"])
            items.append({
                "file": f"{lay}/{f['basename']}",
                "basename": f["basename"],
                "layer": lay,
                "topic": f.get("topic"),
                "kind": a["kind"],
                "category": CATEGORY[a["kind"]],
                "severity": sev,
                "monitor_severity": a["severity"],
                "reason": "abandoned" if ab is not None else "matrix_review" if mrev else REASON[a["kind"]],
                "abandoned": ab,
                "label": a.get("label"),
                "date": d,
                "monitoring_id": a.get("monitoring_id"),
                "description": a.get("description") if isinstance(a.get("description"), str) else None,
                "action_hint": a.get("action_hint"),
            })
    items.sort(key=lambda x: (SEV_RANK.get(x["severity"], 3), x["date"] or "9999", x["basename"], x["kind"]))
    skipped = [s for s in res.get("files_skipped") or [] if not str(s.get("reason", "")).startswith("status=")]
    return {
        "schema": SCHEMA,
        "ran_at": ran_at,
        "today": today,
        "summary": {"files": len(fc), "active": len(res.get("active_files") or []),
                    "red": sum(1 for i in items if i["severity"] == "red"),
                    "yellow": sum(1 for i in items if i["severity"] == "yellow"),
                    "soon": sum(1 for i in items if i["severity"] == "soon"),
                    "topics": len({i["file"] for i in items if i["severity"] in ("red", "yellow")}),
                    "abandoned": len(lost),
                    "unreadable": len(bad)},
        "items": items,
        "unreadable": bad + [{"file": s.get("basename"), "reason": s.get("reason")} for s in skipped],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Сроки прогнозов без сети: deadline-check@1 или вход monitor_alerts.")
    ap.add_argument("--root", required=True)
    ap.add_argument("--today")
    ap.add_argument("--payload", action="store_true", help="только вход для monitor_alerts.py")
    ap.add_argument("--pretty", action="store_true")
    a = ap.parse_args(argv)
    today = a.today or date.today().isoformat()
    if not Path(a.root).expanduser().is_dir():
        print(f"✗ нет папки {a.root}", file=sys.stderr)
        return 2
    out = payload(a.root, today) if a.payload else check(a.root, today)
    print(json.dumps(out, ensure_ascii=False, indent=2 if a.pretty else None, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
