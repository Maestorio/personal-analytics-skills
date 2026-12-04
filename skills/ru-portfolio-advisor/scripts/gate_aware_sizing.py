#!/usr/bin/env python3
"""
gate_aware_sizing.py

Расчёт «Сейчас» для акций от плана акций (постановка docs/investment/plan-book-spec.md, движок 2.1.0 — вторая очередь plan-book-stage2-spec.md): сбор входов
(классификация бумаг из snapshot + решений по бумаге (гейт — модуль (б) `last_word.py`) + справочника бумаг (IPO-пауза)
+ условий conditions@2 с состоянием (модуль (а) `conditions_merge.py`)), правило §1–§2 (`plan_book_pass`) и готовый
текст для отчёта (`build_report_block`). Тот же расчёт во вьюере — tools/assets/rebalance-engine.js (runAuto),
совпадение до рубля и лота проверяет tools/tests/test_rebalance_parity.py.

Правило одной строкой: план акций P = доля класса × база (портфель без ИИС-3 и фондов вне балансировки); цель бумаги =
доля плана × P; коридор c = `now_corridor_pct` × P / 100 (не меньше лота); слово плана решает, что делать вне коридора
(«привести к плану» — докупка и срез, «докупать» — докупка, «ждать» — ничего, «продать» — вся позиция);
(«привести к плану» при плане 0 — «продать»); блокировки закрывают только докупку; деньги — доля свободного кеша акций
по правилу карточки «Что перевести» (`cash_split_by_class`); срез перевеса — только сверх плана класса или на докупки
сверх кеша; сделка меньше max(лот, 0,25 × коридор) не выдаётся («мелочь»); лимит на эмитента — докупка от книги после
сделок, срез и пометка от max(книга после сделок, P) (`concentration_limits.limit_*`). Недобор, который не докупается, —
«ждёт» по видам (сомнение / нет мнения / не размечено / слово / коридор / лоты / мелочь / нет денег / лимит / класс на
плане); «слово плана закрывает докупку» — пробный проход со словом «привести к плану».

Область применения — ТОЛЬКО акции основного счёта. Скрипт строго read-only: ничего не пишет на диск, вся выдача — в
stdout. Ручной режим (--open / --trim / --selling / --blocked) — то же правило: флаги меняют слово и долю бумаги или
снимают / ставят закрытие докупки, расчёт тот же.

Ряд «состояние правил» hub-notify (набор фактов разбора заморожен) считает `rules_view_v1` — прежний
авто-режим 1.14.2 целиком (классификация от книги, коридор 1 % книги, лимит от книги, база, отсев, горизонт, каскад);
настройку коридора не читает. Условия на покупку ряд считает по действующему правилу (как «Сейчас»).

CLI:
    python3 gate_aware_sizing.py \\
        --snapshot <путь к portfolio-<date>.json> \\
        [--decisions <Portfolio/decisions>] [--security-attrs <Portfolio/security-attrs.json>] \\
        [--reviews weekly-review-stock-*.yaml ...] \\
        [--conditions <Portfolio/conditions.yaml> --conditions-state <Portfolio/conditions-state.json>] \\
        [--today YYYY-MM-DD] [--ai-mode on|off] \\
        [--corridor-pct N]                # коридор, % плана акций (0,25–3; по умолчанию кодлист now_corridor_pct)
        [--plan Portfolio/plan.json]      # доли классов, фонды вне балансировки и отметки status_mark; по умолчанию plan.json рядом
        [--open TICKER[=weight_pct][,...]] [--trim TICKER[=weight_pct][,...]] [--selling TICKER[,...]] \\
        [--blocked TICKER[,...]] \\
        [--concentration-limits FILE.yaml] [--issuer-limits signals.json] [--liquidity signals.json] \\
        [--quotes quotes@1.json] [--json | --text] [--auto]

    # линт черновика перед эмиссией:
    python3 gate_aware_sizing.py --snapshot <snapshot> --lint-draft <файл с черновиком>

Exit codes: 0 — успех (и для --lint-draft — черновик чист); 1 — --lint-draft нашёл нарушения; 2 — ошибка входа
(снапшот/поля/данные, «не посчитано»), сообщение без traceback.

Stdlib only для основной логики; PyYAML опционален (`try: import yaml`) — без него условия conditions.yaml не читаются
(warning `yaml_unavailable`); решения (JSON) и справочник бумаг читаются всегда. Причины блокировки: gate:<status>
(и gate:reviewed_reduce — решение «сократить / продать» закрывает докупку),
condition_hold:<id>, ipo_gate:<q>q, add_cooldown:<дата>, liquidity_exit:<дни>, no_price,
no_reversal:<дата>, concentration_breach:<эмитент>:sum (user_plan:<слово> — причина dormant у KEEP/SELL) — тексты
совпадают с rebalance-engine.js (test_rebalance_parity.py). Условие само докупку не закрывает ни при каком исходе
при срабатывании («купить», «сократить», «продать»): закрывает его «пока ждём» наблюдать и строже (condition_hold:<id>);
так же считает ряд правил (rules_view_v1). Коды pending_buy_condition и sell_condition — исторические: расчёт их не
ставит, читатели старых записей понимают их как «ждёт условия» и «условие с продажей».
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from datetime import date, timedelta
from math import ceil, floor, isfinite
from typing import Any

# Канонические примитивы — общий движок из _shared-references/constraint_engine.py (нужен только rules_view_v1).
# Из репо берётся из _shared-references/; в упакованном .skill — из своей scripts/
# (туда его кладёт pack.sh, и Python сам добавляет каталог скрипта в sys.path).
_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (_HERE, os.path.normpath(os.path.join(_HERE, "..", "..", "..", "_shared-references"))):
    if _cand not in sys.path:
        sys.path.insert(0, _cand)
from constraint_engine import compute_fixed_point_target  # noqa: E402
import codelists  # noqa: E402  — кодлисты, тот же путь поиска (каталог скрипта, затем _shared-references)
import conditions_merge as cm  # noqa: E402  — модуль (а): строки «определение + состояние» условий
import last_word as lw  # noqa: E402  — модуль (б): «последнее слово» и статус гейта (schema.md §3.5)
import site_plan  # noqa: E402  — план сайта поверх плановых полей снапшота

# Лимиты концентрации: concentration_limits.py лежит рядом в scripts/ (тот же _HERE уже в sys.path выше). Импорт НА
# ВЕРХНЕМ УРОВНЕ здесь безопасен: concentration_limits.py ссылается на этот модуль ЛЕНИВО (внутри функции) —
# см. docstring concentration_limits.active_stock_holdings.
from concentration_limits import (  # noqa: E402
    ConcentrationLimitsError,
    compute_concentration,
    groups_at_limit,
    issuer_limit_fns,
    issuer_sum_reasons,
    limit_buy_room,
    limit_last,
    limit_trims,
    limits_above,
    liquidity_reasons,
    load_issuer_limits,
    load_limits_config,
    load_liquidity,
)


# ─────────────────────────── константы ───────────────────────────

# Версия расчёта (ЗЕРКАЛО ENGINE_VERSION в tools/assets/rebalance-engine.js; поле engine_version результата и ряда
# правил). Поднимается вместе с ?v= движка во вьюере.
ENGINE_VERSION = "2.2.0"

# Money-market фонды, классифицированные в snapshot как asset_type == "stock" — не входят
# в акционную книгу. Близнец этой константы — build_weekly_stock_stub.py
# (skills/ru-portfolio-advisor/scripts/build_weekly_stock_stub.py::MONEY_MARKET_TICKERS).
# Тест test_gate_aware_sizing.py сверяет два множества — расхождение не должно проходить
# незамеченным.
MONEY_MARKET_TICKERS = {"TMON", "TPAY", "LQDT", "SBMM"}

# Статусы гейта (модуль (б)), которые блокируют докупку (кодлисты maps.gate_to_block).
BLOCKING_GATE_STATUSES = set(codelists.map_("gate_to_block"))
UNDER_REVIEW = "reviewed_under_review"
AFTER_REVIEW = "после разбора бумаги"
AFTER_OWNER = "после отметки владельца"
LIQUIDITY_UNBLOCK = "когда вырастет оборот бумаги"   # дни выхода из позиции (ЗЕРКАЛО LIQUIDITY_UNBLOCK)

# Слова плана владельца (user_plan, ref_actual.per_ticker), запрещающие покупку: KEEP «ждать» / SELL — «ничего»:
# нечего разблокировать, в причины блокировки не входят, уходят в dormant. Legacy-коды WAIT, WAIT/TRIM читаются
# как KEEP (_plan_word).
EXPLICIT_NO_BUY_PLANS = {"KEEP", "SELL"}
NO_BUY_DORMANT_PLANS = {"KEEP", "SELL"}


def _plan_word(row: dict) -> Any:
    """Слово плана строки per_ticker: legacy-код (WAIT, WAIT/TRIM) → действующий (KEEP), ЗЕРКАЛО planWord движка."""
    return codelists.canon("user_plan", (row or {}).get("user_plan"))

# Порог (₽), ниже которого рублёвая величина считается float-шумом, а не сделкой или недобором.
_DIRECTION_EPS = 0.5

# Коридор «Сейчас» — % плана акций (plan-book-spec.md §1, §4.3): настройка `now.corridor_pct` в _hub/settings.json,
# запасное значение — кодлист defaults.now_corridor_pct; границы проверяет hub-api и CLI.
DEFAULT_CORRIDOR_PCT = float(codelists.defaults().get("now_corridor_pct", 1))
CORRIDOR_MIN_PCT, CORRIDOR_MAX_PCT = 0.25, 3.0

# Коридор ряда правил (rules_view_v1): 1 % КНИГИ, настройку не читает (набор фактов разбора заморожен, §4.2).
RULES_VIEW_CORRIDOR_PP = 1.0

# Путь по умолчанию к конфигу лимитов концентрации, рядом со скиллом. CLI-флаг --concentration-limits переопределяет.
_DEFAULT_CONCENTRATION_LIMITS_PATH = os.path.normpath(
    os.path.join(_HERE, "..", "references", "concentration-limits.yaml")
)

# --lint-draft: запрещённая нотация (формула и имена функций/скриптов никогда не выводятся в отчёт; «база докупки» —
# термин прежнего правила, в новых отчётах — «план акций», plan-book-spec.md §3.4).
_FORBIDDEN_NOTATION_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"T\*"), "T*"),
    (re.compile(r"T_full"), "T_full"),
    (re.compile(r"F\s*/\s*\(\s*1\s*[−-]\s*S\s*\)"), "F/(1−S)"),
    (re.compile(r"1\s*/\s*\(\s*1\s*[−-]"), "1/(1−"),
    (re.compile(r"неподвижн", re.IGNORECASE), "«неподвижн…»"),
    (re.compile(r"compute_fixed_point_target"), "compute_fixed_point_target"),
    (re.compile(r"база докупки", re.IGNORECASE), "«база докупки» (прежнее правило; теперь — «план акций»)"),
]

_PURCHASE_VERB_RE = re.compile(r"докуп|добрать|купить|нараст", re.IGNORECASE)
_RUB_SUM_RE = re.compile(r"\d[\d\s ]*\s*₽")
_PLAN_MENTION_RE = re.compile(r"план акций", re.IGNORECASE)


class GateAwareSizingError(Exception):
    """Понятная ошибка входа/данных — CLI ловит и завершается exit 2 без traceback."""


# ─────────────────────────── загрузка входов ───────────────────────────

def load_snapshot(path: str) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        raise GateAwareSizingError(f"Снапшот не найден: {path!r}")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise GateAwareSizingError(f"Не удалось прочитать/распарсить снапшот {path!r}: {exc}")


def _iso_str(v: Any) -> str | None:
    """Время из YAML строкой (PyYAML разбирает ISO-время в datetime/date — модулю (б) нужна строка)."""
    if v is None or v == "":
        return None
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


def load_review_rows(paths: list[str] | None) -> tuple[dict[str, list[dict]], list[str]]:
    """Строки обзоров недели акций для модуля (б) (`reviews`, форма — докстринг last_word.py): по бумаге `per_stock`
    → review_date, recorded_at (шапки обзора), advisor_verdict, …, gate_review_required (`flags.gate_review_required`),
    doc. Нужны для `review_needed` (флаг обзора новее решения). Обзор без recorded_at — warning, строки не источник."""
    rows: dict[str, list[dict]] = {}
    warnings: list[str] = []
    if not paths:
        return rows, warnings
    import yaml  # noqa: PLC0415
    for path in paths:
        if not os.path.exists(path):
            raise GateAwareSizingError(f"Обзор не найден: {path!r}")
        try:
            with open(path, encoding="utf-8") as f:
                doc = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise GateAwareSizingError(f"Не удалось прочитать обзор {path!r}: {exc}")
        rec = _iso_str(doc.get("recorded_at"))
        if not rec:
            warnings.append(f"review_without_recorded_at:{os.path.basename(path)}")
        for key, r in (doc.get("per_stock") or {}).items():
            if not isinstance(r, dict):
                continue
            rows.setdefault(key, []).append({
                "review_date": _iso_str(doc.get("review_date")), "recorded_at": rec,
                "advisor_verdict": r.get("advisor_verdict"),
                "advisor_verdict_confidence": r.get("advisor_verdict_confidence"),
                "advisor_verdict_basis": r.get("advisor_verdict_basis"),
                "gate_review_required": (r.get("flags") or {}).get("gate_review_required") is True,
                "doc": os.path.basename(path)})
    return rows, warnings


def load_gate_inputs(decisions_dir: str | None, attrs_path: str | None,
                     reviews_paths: list[str] | None = None,
                     outside_dir: str | None = None) -> tuple[dict[str, Any] | None, list[str]]:
    """Входы модуля (б): решения папки (только прошедшие валидатор decision@1; остальные — warning
    `invalid_decision:<файл>`), справочник бумаг и строки обзоров недели акций (`--reviews`, для `review_needed`).
    Запасные даты листинга (правило 8б модуля (б): первый день торгов по бирже из загрузок бумаг вне портфеля) — из
    outside_dir, по умолчанию `monitor/outside` рядом со справочником бумаг (`Portfolio/`); нет папки — пусто.
    Ничего не задано — (None, []): гейта нет ни у одной бумаги."""
    if not decisions_dir and not attrs_path and not reviews_paths:
        return None, []
    import decisions_read as dr  # noqa: PLC0415 — общий модуль (в .skill — рядом, pack.sh по импорту)
    warnings: list[str] = []
    decisions: list[dict[str, Any]] = []
    if decisions_dir:
        if not os.path.isdir(decisions_dir):
            raise GateAwareSizingError(f"Папка решений не найдена: {decisions_dir!r}")
        decisions, invalid = dr.load_dir(decisions_dir)
        warnings += [f"invalid_decision:{x['file']}" for x in invalid]
    attrs = None
    if attrs_path:
        if not os.path.exists(attrs_path):
            raise GateAwareSizingError(f"Справочник бумаг не найден: {attrs_path!r}")
        try:
            with open(attrs_path, encoding="utf-8") as f:
                attrs = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise GateAwareSizingError(f"Не удалось прочитать справочник бумаг {attrs_path!r}: {exc}")
    reviews, rw = load_review_rows(reviews_paths)
    if outside_dir is None and attrs_path:
        outside_dir = os.path.join(os.path.dirname(os.path.abspath(attrs_path)), "monitor", "outside")
    listing = dr.load_listing_dir(outside_dir) if outside_dir else {}
    return ({"decisions": decisions, "security_attrs": attrs, "reviews": reviews, "listing_fallback": listing},
            warnings + rw)


def _merge_snapshot_listing(base: dict[str, Any] | None, snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Запасные даты листинга + `holdings[].listing_date` снапшота (ЗЕРКАЛО lwCtx вьюера). Нет ни того, ни другого — None."""
    import decisions_read as dr  # noqa: PLC0415
    return dr.merge_snapshot_listing(base, snapshot) or None


def load_trade_inputs(snapshot_path: str, as_of: Any = None) -> dict[str, Any]:
    """Сделки и правки плана для паузы докупки (правило 7 модуля (б)) и неразворота «Сейчас» (§10.6 п.6): история
    снапшотов той же папки, что `--snapshot` (не позже его даты) — decisions_read.trade_times; журнал плана
    `../plan-journal.jsonl` рядом с папкой снапшотов — decisions_read.plan_changed_at. Нет файлов — пустые словари
    (паузы и неразворота тогда нет)."""
    import decisions_read as dr  # noqa: PLC0415
    folder = os.path.dirname(os.path.abspath(snapshot_path))
    try:
        paths = [os.path.join(folder, n) for n in os.listdir(folder)]
    except OSError:
        paths = []
    out = dr.trade_times(paths, str(as_of)[:10] if as_of else None)
    out["plan_changed_at"] = dr.plan_changed_at(os.path.join(os.path.dirname(folder), "plan-journal.jsonl"))
    return out


def load_conditions_inputs(defs_path: str | None, state_path: str | None) -> tuple[dict[str, Any] | None, list[str]]:
    """Входы модуля (а): определения conditions@2 (даты строками) + состояние conditions-state@1.
    Определений нет — (None, []); формат не conditions@2 — ошибка; без состояния — событий нет (warning)."""
    if not defs_path:
        return None, []
    try:
        import yaml  # noqa: F401,PLC0415
    except ImportError:
        return None, ["yaml_unavailable"]
    if not os.path.exists(defs_path):
        raise GateAwareSizingError(f"Файл не найден: {defs_path!r}")
    try:
        doc = cm.load_yaml(defs_path)
    except Exception as exc:  # noqa: BLE001 — любая ошибка парсинга YAML понятна пользователю
        raise GateAwareSizingError(f"Не удалось распарсить YAML {defs_path!r}: {exc}")
    if not isinstance(doc, dict) or doc.get("schema_version") != "conditions@2":
        sv = doc.get("schema_version") if isinstance(doc, dict) else None
        raise GateAwareSizingError(f"{defs_path!r}: формат {sv!r}, нужен conditions@2")
    warnings: list[str] = []
    state: dict[str, Any] = {"events": []}
    if state_path:
        try:
            with open(state_path, encoding="utf-8") as f:
                state = json.load(f) or {"events": []}
        except (OSError, json.JSONDecodeError) as exc:
            raise GateAwareSizingError(f"Не удалось прочитать состояние условий {state_path!r}: {exc}")
    else:
        warnings.append("conditions_state_missing")
    return {"defs": doc.get("conditions") or [], "state": state}, warnings


def get_nav_and_class_row(snapshot: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    """nav_excl_iis + строка {'Валюта': 'RUB', 'Бумага': 'Акция'} из balance_summary.goals_matrix.

    Пути проверены на реальной структуре снапшота. Отсутствующее поле —
    понятная ошибка и exit 2; похожее по имени поле НЕ подставляется (история дефекта —
    rpa-17-field-paths-audit.md).
    """
    bs = snapshot.get("balance_summary")
    if not isinstance(bs, dict):
        raise GateAwareSizingError("В снапшоте нет balance_summary (объекта) — проверь путь/версию снапшота")

    nav = bs.get("total_current_rub_excl_iis")
    if not isinstance(nav, (int, float)):
        raise GateAwareSizingError(
            "В balance_summary нет числового total_current_rub_excl_iis — не подставляю похожее поле"
        )

    goals_matrix = bs.get("goals_matrix")
    if not isinstance(goals_matrix, list):
        raise GateAwareSizingError("В balance_summary нет списка goals_matrix — проверь путь/версию снапшота")

    for row in goals_matrix:
        if isinstance(row, dict) and row.get("Валюта") == "RUB" and row.get("Бумага") == "Акция":
            return float(nav), row

    raise GateAwareSizingError(
        "В balance_summary.goals_matrix нет строки {'Валюта': 'RUB', 'Бумага': 'Акция'} — "
        "не подставляю похожее поле (история дефекта — rpa-17-field-paths-audit.md)"
    )


NO_CLASS_PLAN = "нет плановой доли класса акций"
CLASS_PLAN_ZERO = "class_plan_zero"   # предупреждение: плановая доля акций 0 % — расчёт продаёт весь класс


def _dup_rows_msg(ticker: str) -> str:
    return f"бумага {ticker} записана в снапшоте двумя строками"


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(v)


def _check_class_inputs(snapshot: dict[str, Any]) -> tuple[float, dict[str, Any], list[dict[str, Any]]]:
    """Входы расчёта класса (ЗЕРКАЛО проверок runAuto, §10.8 спеки) → (nav, строка класса, торгуемые акции).
    Плановой доли класса нет (поля «Планы» нет или не число) — «не посчитано» (GateAwareSizingError(NO_CLASS_PLAN)):
    прежде пустой план читался как 0 и «привести к плану» резал все бумаги до нуля. Явный 0 — выход из класса, считается
    (вызывающий код добавляет предупреждение CLASS_PLAN_ZERO). Один тикер дважды среди торгуемых акций (любой счёт) —
    «не посчитано»: строки по тикеру не сворачиваются, а копии движка считали бы такую бумагу по-разному."""
    nav, class_row = get_nav_and_class_row(snapshot)
    if not _is_num(class_row.get("Планы")):
        raise GateAwareSizingError(NO_CLASS_PLAN)
    holdings = active_stock_holdings(snapshot)
    seen: set[str] = set()
    for h in holdings:
        if h.get("ticker") in seen:
            raise GateAwareSizingError(_dup_rows_msg(h.get("ticker")))
        seen.add(h.get("ticker"))
    return nav, class_row, holdings


def active_stock_holdings(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """holdings[] c asset_type == 'stock', за вычетом бумаг по цене покупки (cost_basis),
    is_blocked и money-market фондов (§T1 п.2)."""
    holdings = snapshot.get("holdings")
    if not isinstance(holdings, list):
        raise GateAwareSizingError("В снапшоте нет списка holdings — проверь путь/версию снапшота")
    out = []
    for h in holdings:
        if not isinstance(h, dict) or h.get("asset_type") != "stock":
            continue
        if h.get("current_price_source") == "cost_basis":
            continue
        if h.get("is_blocked"):
            continue
        if h.get("ticker") in MONEY_MARKET_TICKERS:
            continue
        out.append(h)
    return out


def all_stock_tickers(snapshot: dict[str, Any]) -> set[str]:
    """Все тикеры с asset_type == 'stock' в снапшоте, БЕЗ фильтров — для --lint-draft
    (§T1 п.8: «тикер, который в снапшоте — акция», фильтры фактической книги здесь не при чём)."""
    holdings = snapshot.get("holdings")
    if not isinstance(holdings, list):
        return set()
    return {h["ticker"] for h in holdings if isinstance(h, dict) and h.get("asset_type") == "stock" and h.get("ticker")}


# ─────────────────────────── классификация ───────────────────────────

def _parse_manual_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [t.strip().upper() for t in raw.split(",") if t.strip()]


def _parse_open_arg(raw: str | None) -> dict[str, float | None]:
    """'AAA=10,BBB,CCC=5.5' → {'AAA': 10.0, 'BBB': None, 'CCC': 5.5}."""
    out: dict[str, float | None] = {}
    for token in _parse_manual_list(raw):
        if "=" in token:
            ticker, weight = token.split("=", 1)
            ticker = ticker.strip().upper()
            out[ticker] = float(weight.strip())
        else:
            out[token] = None
    return out


def _qty_pos(h: dict[str, Any]) -> bool:
    """Бумага в портфеле для модуля (б) (как lwCtx вьюера: количество > 0). Записи без поля qty (синтетические
    фикстуры) считаются держимыми; явное qty ≤ 0 — нет."""
    if h.get("qty") is None:
        return True
    try:
        return float(h["qty"]) > 0
    except (TypeError, ValueError):
        return True


NO_REVERSAL_DAYS = int(codelists.defaults()["no_reversal_days"])


class GateContext:
    """Гейт и условия одного прогона (ЗЕРКАЛО gateContext в rebalance-engine.js).

    gate_inputs = {"decisions": [decision@1], "security_attrs": security-attrs@1, "reviews": {ключ: [строка обзора]}}
    — карточки модуля (б) `last_word.card` по тикеру (лениво); conditions = {"defs": [определения conditions@2],
    "state": conditions-state@1} — строки модуля (а) `conditions_merge.merge` на today (по умолчанию as_of_date
    снапшота). Первая покупка — строки holdings с first_buy, бумаги снапшота — остальные, акции — asset_type stock."""

    def __init__(self, snapshot: dict[str, Any], gate_inputs: dict[str, Any] | None,
                 conditions: dict[str, Any] | None, today: str | None = None, ai_mode: str = "on",
                 liquidity: dict[str, Any] | None = None, zero_held: bool = False):
        self.today = today or str(snapshot.get("as_of_date") or "")[:10]
        gi = gate_inputs or {}
        holds = [h for h in snapshot.get("holdings") or [] if isinstance(h, dict) and h.get("ticker")]
        # дни выхода из позиции (блок portfolio.liquidity сигналов монитора; ЗЕРКАЛО G.liquidity): {тикер: liquidity_exit:<дни>}
        # для акций книги с вердиктом block_buy — причина в _blocking_reasons, как ipo_gate; None — проверки нет
        self.liquidity = liquidity_reasons(active_stock_holdings(snapshot), liquidity)
        # сделки по истории снапшотов и правки плана (необязательные входы gate_inputs; считает вызывающий —
        # decisions_read.trade_times / plan_changed_at, во вьюере dsLastTradeAt / журнал плана): пауза докупки модуля (б)
        # (правило 7) и неразворот «Сейчас» (§10.6 п.6). Нет входа — паузы и неразворота нет.
        self.last_buy_at = gi.get("last_buy_at") or {}
        self.last_sell_at = gi.get("last_sell_at") or {}
        self.plan_changed_at = gi.get("plan_changed_at") or {}
        self.decisions = gi.get("decisions") or []
        self._ctx = {
            "today": self.today, "decisions": self.decisions, "reviews": gi.get("reviews") or {},
            "security_attrs": gi.get("security_attrs"),
            # запасные даты листинга (правило 8б модуля (б)); ЗЕРКАЛО gi.listing_fallback движка вьюера
            # + биржевая дата листинга из снапшота (decisions_read.merge_snapshot_listing; из двух дат — более ранняя)
            "listing_fallback": _merge_snapshot_listing(gi.get("listing_fallback"), snapshot),
            # как lwCtx вьюера: бумага в портфеле — количество > 0. zero_held (расчёт «Сейчас», Д5): строка позиции с
            # количеством ≤ 0 — тоже в портфеле, гейт решения закрывает её докупку (иначе «ушла» и решение не читается)
            "snapshot_keys": sorted({h["ticker"] for h in holds if not h.get("first_buy") and (zero_held or _qty_pos(h))}),
            "stock_keys": sorted({h["ticker"] for h in holds if h.get("asset_type") == "stock"}),
            "first_buy": sorted({h["ticker"] for h in holds if h.get("first_buy")}),
            "ai_mode": ai_mode,
        }
        for k in ("last_buy_at", "last_sell_at", "last_trade_at", "buys_at"):
            if gi.get(k) is not None:
                self._ctx[k] = gi[k]
        self.rows = (cm.merge(conditions.get("defs") or [], conditions.get("state") or {"events": []}, self.today)
                     if conditions else [])
        self._cards: dict[str, dict[str, Any]] = {}

    def card(self, ticker: str) -> dict[str, Any]:
        if ticker not in self._cards:
            self._cards[ticker] = lw.card(self._ctx, ticker)
        return self._cards[ticker]

    def card_on(self, ticker: str, day: str) -> dict[str, Any]:
        """Карточка модуля (б) на другую дату."""
        return lw.card(dict(self._ctx, today=day), ticker)

    def cond_rows(self, ticker: str) -> list[dict[str, Any]]:
        return [c for c in self.rows if c["key"] == ticker and c["active"]]


def _condition_unblock_by(condition: dict[str, Any]) -> str:
    """Строка модуля (а): сработавшее ждёт отметки владельца (или отсрочки); ожидающее — своего триггера."""
    if condition.get("status") == cm.FIRED:
        return str(condition["deferred_until"]) if condition.get("deferred_until") else AFTER_OWNER
    trigger = condition.get("trigger") or {}
    ttype = trigger.get("type")
    value = trigger.get("value")
    if ttype == "date" and value:
        return str(value)
    if ttype == "report_published" and trigger.get("window_end"):
        return str(trigger["window_end"])   # окно отчётности (+3 дня)
    if ttype == "price_above" and value is not None:
        return f"цена ≥ {value} ₽"
    if ttype == "price_below" and value is not None:
        return f"цена ≤ {value} ₽"
    return "бессрочно"


SUM_UNBLOCK = "когда доля эмитента опустится ниже лимита"


def _conc_unblock(reason: str | None) -> str:
    """«Когда откроется» для причины концентрации: лимит суммы эмитента (…:sum) среза не требует — сайт продажу не
    предлагает; остальные лимиты — «после среза». ЗЕРКАЛО concUnblock в rebalance-engine.js."""
    return SUM_UNBLOCK if isinstance(reason, str) and reason.endswith(":sum") else "после среза до лимита концентрации"


# Прежняя классификация Open/Blocked/Dormant/Selling/Rebalancing — нужна только ряду правил (rules_view_v1, §4.2
# plan-book-spec.md: набор фактов разбора заморожен); расчёт «Сейчас» классифицирует auto_cycle_flags от плана акций.
def classify_stocks(
    holdings: list[dict[str, Any]],
    per_ticker: dict[str, Any],
    ctx: GateContext,
    open_overrides: dict[str, float | None],
    selling_tickers: list[str],
    blocked_overrides: list[str],
    trim_overrides: dict[str, float | None],
    concentration_reason_by_ticker: dict[str, str] | None = None,
    hold_weights: dict[str, float] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Возвращает ({'open': [...], 'blocked': [...], 'dormant': [...], 'selling': [...],
    'rebalancing': [...]}, warnings).

    Пятая категория — Rebalancing (docs/investment/spec-gate-aware-sizing-trim-fix.md §4.1):
    срез до ОПРЕДЕЛЁННОЙ плановой доли, а не полный выход. Вне `F` (в отличие от Dormant —
    после исполнения позиция ещё не на таргете, она к нему только идёт), но, как и Open,
    участвует в `S` со своим `w_i` — арифметика в compute_sizing не различает Open и
    Rebalancing, кроме знака ожидаемой дельты.

    Приоритет при пересечении ручных множеств: Selling > Rebalancing > Open > остальное —
    полный выход старше частичного среза, явное решение аналитика сильнее автоклассификации
    (§T1 п.4; §4.3 спеки trim-fix). Тикер и в --trim, и в --selling → Selling, с warning
    (полный выход не должен молча выигрывать без объяснения — 5.4 в спеке).

    `concentration_reason_by_ticker` (§9/§11 «Волна 3» spec-gate-aware-sizing-trim-fix.md) —
    {ticker: "concentration_breach:<группа>"} для тикеров с нарушением лимита концентрации
    (по compute_concentration, знаменатель — фактическая книга L2_cur). Нарушение лимита
    блокирует Open СИЛЬНЕЕ, чем автоклассификация (gate/pending/IPO/user_plan): те
    --open ПЕРЕБИВАЕТ (manual_unblock), а лимит концентрации — нет, ручным флагом риск-лимит
    не обходится. `--trim` (Rebalancing) этой проверке не подчиняется вообще — срез это и
    есть лечение нарушения, блокировать движение ВНИЗ нельзя (§9.2); возможный разворот
    среза в докупку у уже нарушающей лимит бумаги гасится позже, в run_sizing, после того
    как арифметика посчитает цель (см. compute_sizing/apply_acted_guard)."""
    warnings: list[str] = []
    selling_set = set(selling_tickers)
    blocked_manual_set = set(blocked_overrides)
    trim_set = set(trim_overrides)

    open_list: list[dict[str, Any]] = []
    blocked_list: list[dict[str, Any]] = []
    dormant_list: list[dict[str, Any]] = []
    selling_list: list[dict[str, Any]] = []
    rebalancing_list: list[dict[str, Any]] = []

    for h in holdings:
        ticker = h["ticker"]
        current_rub = float(h.get("value_rub") or 0.0)
        row = per_ticker.get(ticker) or {}
        real_pct = row.get("real_share_pct")
        planned_pct = row.get("planned_share_pct")
        ref_pct = row.get("ref_new_pct")

        if ticker in selling_set:
            if ticker in trim_set:
                warnings.append(f"trim_overridden_by_selling:{ticker}")
            selling_list.append({"ticker": ticker, "current_rub": current_rub})
            continue

        if ticker in trim_set:
            override_weight = trim_overrides[ticker]
            if override_weight is not None:
                weight_pct, weight_source = override_weight, "override"
            elif planned_pct is not None:
                weight_pct, weight_source = planned_pct, "planned"
            elif ref_pct is not None:
                weight_pct, weight_source = ref_pct, "ref"
                warnings.append(f"weight_fallback_ref:{ticker}")
            else:
                raise GateAwareSizingError(
                    f"{ticker}: нет веса для --trim — planned_share_pct и ref_new_pct оба "
                    f"null, и не передан --trim {ticker}=<weight_pct>"
                )
            rebalancing_list.append({
                "ticker": ticker, "weight_pct": weight_pct, "weight_source": weight_source,
                "current_rub": current_rub,
            })
            continue

        if ticker in open_overrides:
            conc_reason = (concentration_reason_by_ticker or {}).get(ticker)
            if conc_reason is not None:
                # §9.2/§9.3 spec-gate-aware-sizing-trim-fix.md — нарушение лимита
                # концентрации СИЛЬНЕЕ явного --open: в отличие от gate/pending/IPO/
                # user_plan (которые --open преодолевает с manual_unblock), риск-лимит
                # ручным флагом не обходится. Тикер уходит в Blocked, а не в Open —
                # арифметика S/T* его не видит вовсе, как и любой другой Blocked.
                warnings.append(f"open_override_blocked_by_concentration:{ticker}")
                blocked_list.append({
                    "ticker": ticker,
                    "current_rub": current_rub,
                    "reason": conc_reason,
                    "unblock_by": _conc_unblock(conc_reason),
                    "plan_weight_pct": planned_pct,
                })
                continue

            override_weight = open_overrides[ticker]
            if override_weight is not None:
                weight_pct, weight_source = override_weight, "override"
            elif planned_pct is not None:
                weight_pct, weight_source = planned_pct, "planned"
            elif ref_pct is not None:
                weight_pct, weight_source = ref_pct, "ref"
                warnings.append(f"weight_fallback_ref:{ticker}")
            else:
                raise GateAwareSizingError(
                    f"{ticker}: нет веса — planned_share_pct и ref_new_pct оба null, "
                    f"и не передан --open {ticker}=<weight_pct>"
                )

            auto_reasons = _blocking_reasons(h, row, ctx)
            target_not_achieved = real_pct is not None and real_pct < weight_pct
            would_be_auto_blocked = target_not_achieved and bool(auto_reasons)
            if would_be_auto_blocked or ticker in blocked_manual_set:
                # Решение аналитика (--open) сильнее автоклассификации — тикер остаётся Open,
                # но снятие блокировки не проходит молча (§T1 п.4).
                warnings.append(f"manual_unblock:{ticker}")

            open_list.append({
                "ticker": ticker,
                "weight_pct": weight_pct,
                "weight_source": weight_source,
                "current_rub": current_rub,
                # Чем именно решение аналитика перебило автоклассификацию (для отчёта).
                "overridden_block_reason": "; ".join(auto_reasons) if would_be_auto_blocked else None,
            })
            continue

        # Автоклассификация Blocked/Dormant — те же причины, что у авто-режима (§10.6 п.3): гейт, условия, чьё «пока ждём»
        # закрывает докупку (_auto_stop_condition), IPO, пауза, план, лимит эмитента.
        weight_pct = planned_pct if planned_pct is not None else ref_pct
        target_not_achieved = real_pct is not None and weight_pct is not None and real_pct < weight_pct
        stop = _auto_stop_condition(ticker, ctx)
        reasons = _merge_stop_reason(_blocking_reasons(h, row, ctx), stop)
        conc_reason = (concentration_reason_by_ticker or {}).get(ticker)
        if not reasons and conc_reason is not None:
            reasons = [conc_reason]
        is_manual_blocked = ticker in blocked_manual_set

        if target_not_achieved and (reasons or is_manual_blocked):
            reason_text = "; ".join(reasons) if reasons else "manual:--blocked"
            unblock_by = (_conc_unblock(conc_reason) if reasons == [conc_reason]
                          else _unblock_by(h, row, ctx, stop))
            blocked_list.append({
                "ticker": ticker,
                "current_rub": current_rub,
                "reason": reason_text,
                "unblock_by": unblock_by,
                "plan_weight_pct": planned_pct,
            })
        else:
            item = {"ticker": ticker, "current_rub": current_rub, "plan_weight_pct": planned_pct,
                    "user_plan": _plan_word(row)}
            if ticker in (hold_weights or {}):
                # подпись hold (слова «ждать» / «докупать», авто-режим): операций нет, вес входит в S, деньги — не в F
                item["base_weight_pct"] = float(hold_weights[ticker])
            dormant_list.append(item)

    return (
        {
            "open": open_list, "blocked": blocked_list, "dormant": dormant_list,
            "selling": selling_list, "rebalancing": rebalancing_list,
        },
        warnings,
    )


def _blocking_reasons(h: dict[str, Any], row: dict[str, Any], ctx: GateContext) -> list[str]:
    """Причины блокировки докупки (ЗЕРКАЛО blockingReasons): гейт модуля (б) (gate:<status>; решение «сократить /
    продать» — gate:reviewed_reduce, хотя модуль (б) его не блокирует: по шкале докупку закрывает) → IPO-пауза и пауза докупки модуля (б) (ipo_gate:<q>q, add_cooldown:<дата>) → дни выхода
    из позиции дольше порога монитора (liquidity_exit:<дни>) → нет цены у первой покупки (no_price); слово плана
    причиной блокировки не бывает (KEEP «ждать» / SELL — dormant user_plan:<слово>; прежний код WAIT читается как KEEP). Все они закрывают только докупку: срез и продажу решает план владельца."""
    g = ctx.card(h["ticker"])["gate"]
    gr = g["reasons"]
    reasons = [r for r in gr if r.startswith("gate:")]
    if not reasons and g.get("status") == REDUCE_GATE:   # решение «сократить / продать»: по шкале докупка закрыта
        reasons.append(f"gate:{REDUCE_GATE}")
    reasons += [r for r in gr if not r.startswith("gate:")]
    if h["ticker"] in ctx.liquidity:
        reasons.append(ctx.liquidity[h["ticker"]])
    if h.get("first_buy") and not h.get("current_price"):
        reasons.append("no_price")
    return reasons


def _merge_stop_reason(reasons: list[str], stop: tuple[str, dict[str, Any]] | None) -> list[str]:
    """Порядок причин: гейт → условия → IPO и пауза докупки → план; код стоп-условия идёт после
    gate: (зеркало mergeStopReason во вьюере)."""
    if stop is None:
        return reasons
    code = f"{stop[0]}:{stop[1].get('id')}"
    out: list[str] = []
    put = False
    for r in reasons:
        if not put and not r.startswith("gate:"):
            out.append(code)
            put = True
        out.append(r)
    if not put:
        out.append(code)
    return out


def _unblock_by(
    h: dict[str, Any], row: dict[str, Any], ctx: GateContext,
    stop: tuple[str, dict[str, Any]] | None = None,
) -> str:
    """Когда снимется блокировка (ЗЕРКАЛО unblockBy): гейт — срок решения у «на пересмотре», иначе «после разбора
    бумаги»; условие — его триггер или отметка владельца; IPO-пауза и пауза докупки — их дата."""
    g = ctx.card(h["ticker"])["gate"]
    if any(r.startswith("gate:") for r in g["reasons"]):   # гейт блокирует; в режиме «без ИИ» срок — предупреждение
        return g["expires_on"] if g["status"] == UNDER_REVIEW and g["expires_on"] else AFTER_REVIEW
    if g["status"] == REDUCE_GATE:   # решение «сократить / продать» — до нового решения по бумаге
        return AFTER_REVIEW
    if stop is not None:
        return _condition_unblock_by(stop[1])
    if g["ipo_pause_until"]:
        return g["ipo_pause_until"]
    if g["add_cooldown_until"]:
        return g["add_cooldown_until"]
    if h["ticker"] in ctx.liquidity:
        return LIQUIDITY_UNBLOCK
    if h.get("first_buy") and not h.get("current_price"):
        return "когда появится цена"
    return "бессрочно"



# ─────────────────────────── лоты ───────────────────────────

def compute_lots(delta_rub: float, quote: dict[str, Any] | None) -> tuple[int | None, float | None, float | None]:
    """(lots, remainder_rub, price) — направление округления явное (docs/investment/
    spec-gate-aware-sizing-trim-fix.md §4.3, ревью-риск №3):

      delta_rub > 0 (покупка) → floor(|delta| / lot_rub) — недокупить лучше, чем выйти за cap;
      delta_rub < 0 (срез)    → ceil(|delta| / lot_rub)  — дорезать лучше, чем недорезать:
                                 недорезав, остаёшься выше cap — то, что механизм не должен
                                 допускать.

    remainder — со знаком, соответствующим направлению: >= 0 для покупки (неизрасходованный
    остаток), <= 0 для среза (продано сверх запрошенного, т.к. лот дорезается вверх).
    None-triple, если данных не хватает (нет quote / нет цены / нет lot_size) либо delta == 0."""
    if not delta_rub or not quote:
        return None, None, None
    price = quote.get("last")
    if price is None:
        price = quote.get("prev_close")
    lot_size = quote.get("lot_size")
    if not price or not lot_size:
        return None, None, None
    lot_rub = price * lot_size
    if delta_rub > 0:
        lots = floor(delta_rub / lot_rub)
        remainder = delta_rub - lots * lot_rub
    else:
        lots = ceil(abs(delta_rub) / lot_rub)
        remainder = -(lots * lot_rub - abs(delta_rub))
    return lots, remainder, price



def _fmt_rub(x: float) -> str:
    return f"{round(x):,}".replace(",", " ") + " ₽"

def _fmt_rub_100(x: float) -> str:
    """Докупки округляются до 100 ₽ (§T1 п.7)."""
    return _fmt_rub(round(x / 100.0) * 100)

def _fmt_pct(x: float, nd: int = 1) -> str:
    """Проценты в русской типографике: десятичная запятая, без хвостовых нулей."""
    s = f"{x:.{nd}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


# ─────────────────────────── кеш и отчёт (читатели результата) ───────────────────────────

def compute_cash_buffer(result: dict[str, Any]) -> dict[str, Any] | None:
    """Плитка кеша (plan-book-spec.md §3.4) — только поля расчёта (funding): всего · плановый буфер · уйдёт на докупки
    «Сейчас» · сделка фонда (`fund_net_rub`) · доля других классов (делёж «Что перевести») · ждёт акций (сомнение / слово /
    не распределено по бумагам / прочее; из них в фонде — `in_fund_rub`, кешем — `wait_cash_rub`) · свободно; назначений
    больше кеша — `overflow_rub` («назначений больше, чем кеша, на Z»). `estimate` — кеш оценкой. Нет кеша в результате —
    None. Решение, что делать со свободным кешем, — за владельцем."""
    f = result.get("funding") or {}
    if f.get("cash_now_rub") is None or f.get("cash_plan_rub") is None:
        return None
    return {"cash_rub": f["cash_now_rub"], "buffer_rub": f["cash_plan_rub"], "now_net_rub": f.get("now_net_rub") or 0.0,
            "other_rub": f.get("other_classes_rub") or 0.0, "stock_wait_rub": f.get("stock_wait_rub") or 0.0,
            "wait_doubt_rub": f.get("stock_wait_doubt_rub") or 0.0, "wait_word_rub": f.get("stock_wait_word_rub") or 0.0,
            "fund_rub": f.get("stock_wait_fund_rub") or 0.0, "wait_other_rub": f.get("stock_wait_other_rub") or 0.0,
            "free_rub": f.get("free_left_rub") or 0.0, "overflow_rub": f.get("overflow_rub") or 0.0,
            "wait_cash_rub": f.get("stock_wait_cash_rub") or 0.0, "in_fund_rub": f.get("stock_wait_in_fund_rub") or 0.0,
            "fund_net_rub": f.get("fund_net_rub") or 0.0, "estimate": bool(f.get("estimate"))}


# предупреждения фонда «Сейчас» словами (те же, что на плитке вьюера, NOW_WARN_RU / nowWarnText)
FUND_WARN_RU = {
    "fund_class_not_stocks": "у фонда {t} в плане не стоит класс «Акции» (или он вне балансировки) — расчёт идёт кешем; "
                             "проставьте класс на вкладке «Фонды»",
    "fund_no_price": "цена фонда {t} не загружена — лот уточните",
    "fund_as_stock": "фонд {t} пришёл в снапшот акцией — пересоберите снапшот",
    "fund_not_in_list": "фонд {t} не из списка индексных фондов акций — расчёт идёт кешем",
}


def fund_report_lines(result: dict[str, Any]) -> list[str]:
    """Строки отчёта о фонде «Сейчас» (вторая очередь) — только поля fund.* результата: сделка по фондам (фонды списка
    считаются одним фондом; продажа — сначала выбранный) и класс после «Сейчас» с фондами класса «Акции». Режим «кеш» без
    фондов класса — пусто. Лимит на эмитента сквозь фонд и налог не считаются."""
    fd = result.get("fund") or {}
    out: list[str] = []
    trs = [x for x in fd.get("trades") or [] if abs(x.get("rub") or 0) >= 0.5]
    if trs:
        buy = sum(x["rub"] for x in trs if x["rub"] > 0)
        sell = -sum(x["rub"] for x in trs if x["rub"] < 0)
        why = {"buy": "деньги ждущих акций", "sell_need": "на докупки",
               "sell_over": "класс выше плана"}.get(fd.get("why") or "", "")
        # продажа на докупки с частью сверх неё больше минимальной сделки (0,25 коридора в рублях) — «из них N — класс выше
        # плана», как строка фонда во вьюере (nowFundView)
        op = fd.get("over_part_rub") or 0.0
        min_tr = MIN_TRADE_CORRIDOR_SHARE * (result.get("corridor_pct") or 0.0) / 100.0 * (result.get("class_plan_rub") or 0.0)
        if fd.get("why") == "sell_need" and op > min_tr and op >= 0.5:
            why += f", из них {_fmt_rub(op)} — класс выше плана"
        name = ("Индексные фонды " if len(trs) > 1 else "Индексный фонд ") + ", ".join(x["ticker"] for x in trs)
        per = "; ".join(f"{x['ticker']} {'+' if x['rub'] > 0 else '−'}{_fmt_rub(abs(x['rub']))}"
                        + (f", {x['lots']} лот." if x.get("lots") is not None else ", цена не загружена — лот уточните")
                        for x in trs)
        out.append(f"**{name}: {'купить' if buy >= 0.5 else 'продать'} {_fmt_rub(buy if buy >= 0.5 else sell)}"
                   f"{' — ' + why if why else ''}** ({per}).")
        out.append("В фонде — только деньги бумаг без мнения и доля плана без бумаг; сомнение и слово «ждать» ждут кешем.")
    held, other = fd.get("held_rub") or 0.0, fd.get("other_rub") or 0.0
    if fd.get("mode") == "fund" or held + other >= 0.5:
        a, pct = result.get("class_after_with_funds_rub"), result.get("class_after_pct_base")
        if a is not None:
            out.append(f"С фондами класса «Акции» после «Сейчас» — {_fmt_rub(a)}"
                       + (f" ({_fmt_pct(pct)} % портфеля)" if pct is not None else "")
                       + f"; в индексных фондах списка {_fmt_rub(held)} → {_fmt_rub(fd.get('after_rub') or 0.0)}"
                       + (f", прочие фонды акций {_fmt_rub(other)}" if other >= 0.5 else "") + ".")
    return out


GAP_RU = {"doubt": "сомнение", "no_view": "нет мнения", "unlabeled": "не размечено", "word": "слово плана",
          "corridor": "коридор", "lots": "лоты", "small": "мелочь", "unfunded": "нет денег", "limit": "лимит на эмитента",
          "class_on_plan": "класс на плане", "marked": "отмечено — до нового снапшота", "unalloc": "доля плана без бумаг"}


def build_report_block(result: dict[str, Any]) -> str:
    """Готовый текст для отчёта советника по результату run_auto (термины plan-book-spec.md §3.4: «план акций», «ждёт:
    вид»; проценты — «%» с базой). Формулы и имена функций в текст не попадают."""
    P, nav = result["class_plan_rub"], result.get("base_rub_portfolio") or result["nav_excl_iis"]
    pct = lambda x: _fmt_pct(x / nav * 100) if nav else "—"  # noqa: E731
    lines: list[str] = []
    warns = result.get("warnings") or []
    if CLASS_PLAN_ZERO in warns:
        lines += ["**Внимание: плановая доля акций 0 % — расчёт продаёт весь класс.** Если это не выход из акций, "
                  "проверь долю класса в плане.", ""]
    book = sum(r["current_rub"] or 0 for r in result["rows"])
    lines.append(f"**План акций — {_fmt_rub(P)} ({pct(P)} % портфеля).** Сейчас в акциях {_fmt_rub(book)} "
                 f"({pct(book)} %), после «Сейчас» — {_fmt_rub(result['class_after_rub'])} "
                 f"({pct(result['class_after_rub'])} %). Коридор — {_fmt_pct(result['corridor_pct'], nd=2)} % плана "
                 f"акций ({_fmt_rub(result['corridor_pct'] / 100 * P)}).")
    lines.append("")
    trades = [r for r in result["rows"] if r["direction"] in ("buy", "trim")]
    if not trades:
        lines.append("**Сделок «Сейчас» нет.**")
    else:
        lines.append("**Сделки «Сейчас»:**")
        for r in trades:
            sign = "+" if r["direction"] == "buy" else "−"
            lots = f", {r['lots']} лот." if r.get("lots") is not None else ""
            verb = "купить" if r["direction"] == "buy" else "продать"
            lines.append(f"- {r['ticker']}: {verb} {sign}{_fmt_rub(r['trade_rub'])}{lots} (план "
                         f"{_fmt_rub(r['plan_rub'] or 0)}, сейчас {_fmt_rub(r['current_rub'])})")
        tot = []
        if result["buy_rub"]:
            tot.append(f"купить {_fmt_rub(result['buy_rub'])}")
        if result["sell_rub"]:
            tot.append(f"продать {_fmt_rub(result['sell_rub'])}")
        lines.append(f"Итого: {'; '.join(tot)}. Лоты — по цене снапшота.")
    fl = fund_report_lines(result)
    if fl:
        lines += [""] + fl
    f = result.get("funding") or {}
    if (f.get("k") or 1) < 1:
        lines.append(f"Денег на докупки {_fmt_rub(f.get('share_rub') or 0)} из {_fmt_rub(f.get('need_rub') or 0)} — "
                     "докупки урезаны одной долей.")
    gap = result.get("gap") or {}
    parts = [f"{GAP_RU[k]} {_fmt_rub(gap[k])}" for k in GAP_RU if (gap.get(k) or 0) > 0.5]
    if parts:
        lines += ["", f"**Ждёт (до плана акций не хватает {_fmt_rub(max(0.0, gap.get('total') or 0))}):** "
                  + "; ".join(parts) + "."]
    wb = result.get("word_blocks") or {}
    if wb.get("n"):
        sell = wb.get("sell_rub") or 0
        lines.append(f"Слово плана закрывает докупку: {wb['n']} бумаг, ≈ {_fmt_rub(wb.get('buy_rub') or 0)} "
                     f"(до плана из-за слов — {_fmt_rub(wb.get('wait_word_rub') or 0)}); слово «привести к плану» её откроет "
                     f"(продаж ≈ {_fmt_rub(sell)}).")
    for r in result["rows"]:
        if r.get("over_word_rub"):
            lines.append(f"- {r['ticker']}: перевес ≈ {_fmt_rub(r['over_word_rub'])} — срез откроет слово «привести к плану».")
    lim = result.get("limits") or {}
    base_ru = "плана акций" if lim.get("base") == "plan" else "книги акций"
    for t, v in (lim.get("above") or {}).items():
        trim = (lim.get("trims") or {}).get(t)
        tail = f": срез {_fmt_rub(trim)}" if trim else "; срез откроет слово «привести к плану»"
        lines.append(f"- {t}: выше лимита на {_fmt_pct(v)} % (от {base_ru}){tail}.")
    if lim.get("several"):
        lines.append("⚠️ Несколько групп у лимита: расчёт приблизительный, после исполнения пересчитайте.")
    cb = compute_cash_buffer(result)
    if cb:
        est = " (кеш — оценка)" if cb["estimate"] else ""
        now = (f"уйдёт на докупки «Сейчас» {_fmt_rub(cb['now_net_rub'])}" if cb["now_net_rub"] >= 0
               else f"придёт от продаж «Сейчас» {_fmt_rub(-cb['now_net_rub'])}")
        fnet = cb["fund_net_rub"]
        fund_part = ((f" · уйдёт в фонд {_fmt_rub(fnet)}" if fnet > 0 else f" · придёт из фонда {_fmt_rub(-fnet)}")
                     if abs(fnet) >= 0.5 else "")
        in_fund = (f"; из них в фонде {_fmt_rub(cb['in_fund_rub'])}, кешем {_fmt_rub(cb['wait_cash_rub'])}"
                   if cb["in_fund_rub"] >= 0.5 else "")
        lines += ["", f"**Кеш{est}:** всего {_fmt_rub(cb['cash_rub'])} · плановый буфер {_fmt_rub(cb['buffer_rub'])} · "
                  f"{now}{fund_part} · другим классам по карточке «Что перевести» {_fmt_rub(cb['other_rub'])} · ждёт акций "
                  f"{_fmt_rub(cb['stock_wait_rub'])} (сомнение {_fmt_rub(cb['wait_doubt_rub'])}, слово "
                  f"{_fmt_rub(cb['wait_word_rub'])}, не распределено по бумагам {_fmt_rub(cb['fund_rub'])}, "
                  f"прочее {_fmt_rub(cb['wait_other_rub'])}{in_fund}) · свободно {_fmt_rub(cb['free_rub'])}"
                  + (f" · назначений больше, чем кеша, на {_fmt_rub(cb['overflow_rub'])}" if cb["overflow_rub"] > 0.5 else "")
                  + "."]
    for w in warns:
        if w.startswith("manual_unblock:"):
            lines += ["", f"⚠️ {w.split(':', 1)[1]} открыт вопреки закрытию докупки (--open) — причина должна быть в отчёте."]
        elif w.startswith("open_override_blocked_by_concentration:"):
            lines += ["", f"⚠️ {w.split(':', 1)[1]}: докупка (--open) закрыта лимитом «акции + облигации эмитента» — "
                          "ручной флаг его не снимает."]
        elif w.startswith("order_expired:"):
            lines += ["", f"⚠️ {w.split(':', 1)[1]}: заявка не исполнена? Отметка старше трёх торговых дней не вычитается."]
        elif w.startswith("status_mark_bad_at:"):
            lines += ["", f"⚠️ {w.split(':', 1)[1]}: у отметки «сделал / заявка» неверная дата — отметка не учтена."]
        elif w.split(":", 1)[0] in FUND_WARN_RU:
            fw = FUND_WARN_RU[w.split(":", 1)[0]].format(t=w.split(":", 1)[1] if ":" in w else "")
            lines += ["", "⚠️ " + fw[:1].upper() + fw[1:] + "."]
    return "\n".join(lines)


# ─────────────────────────── lint-draft ───────────────────────────

def lint_draft(text: str, stock_tickers: set[str]) -> list[tuple[int, str]]:
    """Две проверки: запрещённая нотация (формула, имена функций, термин прежнего правила «база докупки») и сумма
    докупки акции без строки «План акций» в черновике. Возвращает [(line_no, message), ...]."""
    violations: list[tuple[int, str]] = []
    lines = text.splitlines()

    for i, line in enumerate(lines, start=1):
        for pattern, label in _FORBIDDEN_NOTATION_PATTERNS:
            if pattern.search(line):
                violations.append((i, f"запрещённая нотация: {label}"))

    if not _PLAN_MENTION_RE.search(text):
        for i, line in enumerate(lines, start=1):
            if not _PURCHASE_VERB_RE.search(line) or not _RUB_SUM_RE.search(line):
                continue
            matched_ticker = next(
                (t for t in stock_tickers if re.search(rf"\b{re.escape(t)}\b", line)), None
            )
            if matched_ticker:
                violations.append((i, f"сумма докупки {matched_ticker} без строки «План акций» в черновике"))

    return sorted(violations)


# ─────────────────────────── первая покупка, живые цены, условия ───────────────────────────

AUTO_TRIM_PLANS = {"BALANCE"}
AUTO_SELL_PLANS = {"SELL"}
HOLD_IN_BASE_PLANS = {"KEEP", "BUY"}   # подпись hold (слова «ждать» / «докупать» без блокировок) — нужна только rules_view_v1
FIRST_BUY_PLANS = {"BUY", "BALANCE"}   # слова плана, при которых бумага без позиции — кандидат на первую покупку


def first_buy_candidates(snapshot: dict[str, Any], quotes: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Синтетические «позиции» для первой покупки (ЗЕРКАЛО firstBuyCandidates в rebalance-engine.js).

    Кандидат — тикер ref_actual.per_ticker с planned_share_pct > 0 и user_plan BUY/BALANCE, которого нет среди
    активных акций снапшота (замороженные/cost_basis и фонды денежного рынка позицией не считаются; запись
    с qty = 0 идёт обычным путём). Это строка с долей 0 и стоимостью 0: дальше она проходит те же правила, что
    остальные, плюс правило гейта модуля (б): первая покупка без решения — new_position (покупка закрыта до
    первого разбора); остальные блокировки — гейт, условия, IPO-пауза по справочнику бумаг, лимит эмитента — как обычно.
    Цена: живая котировка quotes@1 (price, lot_size), иначе цена эталонной модели (ref_model.positions[].current_price_rub,
    лот неизвестен → 1), иначе строка blocked `no_price`.
    """
    per_ticker = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    active = {h["ticker"] for h in active_stock_holdings(snapshot)}
    items = (quotes or {}).get("items") or {}
    ref_price = {p.get("ticker"): p.get("current_price_rub")
                for p in ((snapshot.get("ref_model") or {}).get("positions") or []) if isinstance(p, dict)}
    out: list[dict[str, Any]] = []
    for ticker in per_ticker:
        row = per_ticker[ticker] or {}
        plan = row.get("planned_share_pct")
        if ticker in active or ticker in MONEY_MARKET_TICKERS:
            continue
        if not isinstance(plan, (int, float)) or plan <= 0 or _plan_word(row) not in FIRST_BUY_PLANS:
            continue
        it = items.get(ticker) or {}
        lot = it.get("lot_size")
        if it.get("price"):
            price, source = float(it["price"]), "live"
        elif ref_price.get(ticker):
            price, source = float(ref_price[ticker]), "ref"
        else:
            price, source = None, None
        out.append({
            "ticker": ticker, "asset_type": "stock", "qty": 0, "value_rub": 0.0, "account": "main",
            "current_price": price, "current_price_source": "candidate",
            "lot_size": lot if lot else 1, "lot_known": bool(lot),
            "price_source": source, "first_buy": True,
        })
    return out


_CLASS_CANON = {"кеш": "Кеш", "кэш": "Кеш", "акция": "Акция", "акции": "Акция", "облигация": "Облигация",
                "облигации": "Облигация", "золото": "Золото", "другое": "Другое"}


def _q_cur(v: Any) -> str:
    c = str(v or "RUB").strip().upper()
    return {"SUR": "RUB", "RUR": "RUB"}.get(c, c)


def _q_cell(h: dict[str, Any], fund_classes: dict[str, Any] | None) -> tuple[str, str | None]:
    """Ячейка «валюта × класс» позиции — правило загрузчика (assemble_snapshot.build_class_breakdown): акция —
    (валюта, «Акция»); облигация — корзина плана USD/EUR/CNY → своя валюта, ОФЗ/КОРП → RUB, иначе валюта номинала;
    фонд — plan.funds[T] (класс и валюта), нет записи — (валюта или RUB, None) = строка «не отнесён»."""
    at = h.get("asset_type")
    if at == "stock":
        return _q_cur(h.get("currency")), "Акция"
    if at == "bond":
        b = str(h.get("plan_bucket") or "").strip().upper()
        if b in ("USD", "EUR", "CNY"):
            return b, "Облигация"
        if b in ("ОФЗ", "КОРП"):
            return "RUB", "Облигация"
        return _q_cur(h.get("nominal_currency") or h.get("currency")), "Облигация"
    spec = (fund_classes or {}).get(h.get("ticker"))
    spec = spec if isinstance(spec, dict) else {}
    cls = _CLASS_CANON.get(str(spec.get("class") or "").strip().lower())
    cur = _q_cur(spec.get("currency")) if spec.get("currency") else ""
    return (cur, cls) if cls and cur else (cur or "RUB", None)


def apply_quotes(snapshot: dict[str, Any], quotes: dict[str, Any],
                 fund_classes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Живые цены поверх снапшота → копия снапшота' (quotes@1, план live-prices-plan.md §2.2–§2.3).

    Чистая функция: исходный снапшот не меняется. Цену получают только stock/fund с
    current_price_source == "moex_iss" (cost_basis и implied_from_value не трогаются);
    ИИС-позиции цену получают, но в NAV без ИИС не входят. Тикера нет в quotes →
    остаётся цена снапшота, тикер уходит в live_quotes.missing.
    Облигации (доски TQOB/TQCB): не заблокированная, moex_iss → qty × (цена/100 × номинал × курс + НКД)
    из котировки (поиск по SECID, затем ISIN); курс = 1 для рублёвого номинала, иначе курс ЦБ quotes.fx[face_unit];
    НКД в рублях. Нет в котировках, нет курса для валюты номинала или currency_id не SUR/RUB →
    live_quotes.missing_bonds (в missing не идут); использован курс → live_quotes.fx_date.
    Пересчитываются: value_rub; real_share_pct активной книги (то же множество, что в
    run_auto — active_stock_holdings); строка goals_matrix RUB/Акция (Сейчас/Планы/
    Доля нынешняя/Изменение); total_current_rub_excl_iis и total_current_rub — на ΣΔ main;
    total_current_rub_incl_iis — на ΣΔ всех позиций, iis_balance_rub — на ΣΔ ИИС.
    Факт классов и матрицы валюта × класс (class_plan_vs_fact / matrix_plan_vs_fact, основной счёт без ИИС):
    actual_rub сдвигается на Δ стоимости позиций по правилу загрузчика (_q_cell; фонды — по `fund_classes` =
    plan.funds, без записи — строка «не отнесён»), actual_pct / target_rub / delta_* — от живого NAV без ИИС;
    Σ actual_rub классов = живой NAV, как в снапшоте.
    planned_share_pct, user_plan, ref_* — решения, не цены: не меняются.

    ЗЕРКАЛО: tools/assets/rebalance-engine.js (applyQuotes); совпадение проверяет
    tools/tests/test_rebalance_parity.py — меняешь правило здесь, меняй там.
    """
    snap = copy.deepcopy(snapshot)
    items = (quotes or {}).get("items") or {}
    by_isin = {i["isin"]: i for i in items.values() if isinstance(i, dict) and i.get("isin")}
    applied: list[str] = []
    missing: list[str] = []
    applied_bonds: list[str] = []
    missing_bonds: list[str] = []
    delta_main = delta_iis = 0.0
    cells: dict[tuple[str, str | None], float] = {}

    def _cell_add(h: dict[str, Any], d: float) -> None:
        if h.get("account") == "main" and d:
            k = _q_cell(h, fund_classes)
            cells[k] = cells.get(k, 0.0) + d
    rub_face = ("RUB", "SUR")
    fx = (quotes or {}).get("fx")
    used_fx = False
    for h in snap.get("holdings") or []:
        if isinstance(h, dict) and h.get("asset_type") == "bond":
            # облигации: цена — % номинала; живую получает рублёвая, не заблокированная, с оценкой снапшота
            # по MOEX; валютные остаются по снапшоту молча; нет в котировках → missing_bonds (не missing)
            if h.get("current_price_source") != "moex_iss" or h.get("is_blocked") \
                    or h.get("status") == "blocked" or not h.get("qty"):
                continue
            bi = (items.get(h.get("ticker")) if h.get("ticker") else None) or by_isin.get(h.get("isin") or h.get("ticker"))
            if not isinstance(bi, dict) or bi.get("price") is None:
                missing_bonds.append(h.get("ticker"))
                continue
            if bi.get("currency_id") and bi["currency_id"] not in rub_face:
                missing_bonds.append(h.get("ticker"))
                continue
            ccy = bi.get("face_unit") or h.get("nominal_currency") or "RUB"
            rate = 1.0
            if ccy not in rub_face:
                rate = float(fx.get(ccy) or 0) if isinstance(fx, dict) else 0.0
                if not rate > 0:
                    missing_bonds.append(h.get("ticker"))
                    continue
            face = bi["face_value"] if bi.get("face_value") is not None else h.get("nominal")
            if not (isinstance(face, (int, float)) and face > 0):
                missing_bonds.append(h.get("ticker"))
                continue
            acc = bi["accrued_int"] if bi.get("accrued_int") is not None else (h.get("accrued_int") or 0)
            old = h.get("value_rub") or 0.0
            new = round(h["qty"] * (bi["price"] / 100 * face * rate + acc), 2)
            h["current_price"] = bi["price"]
            h["current_price_source"] = "moex_live"
            h["current_price_ts"] = bi.get("ts")
            h["value_rub"] = new
            h["accrued_int"] = acc
            h["nominal"] = face
            if rate != 1.0:
                used_fx = True
            applied_bonds.append(h.get("ticker"))
            _cell_add(h, new - old)
            if h.get("account") == "main":
                delta_main += new - old
            else:
                delta_iis += new - old
            continue
        if not isinstance(h, dict) or h.get("asset_type") not in ("stock", "fund"):
            continue
        if h.get("current_price_source") != "moex_iss":
            continue
        t = h.get("ticker")
        it = items.get(t) if t else None
        price = it.get("price") if isinstance(it, dict) else None
        if price is None or not h.get("qty"):
            missing.append(t)
            continue
        old = h.get("value_rub") or 0.0
        new = round(h["qty"] * price, 2)
        h["current_price"] = price
        h["current_price_source"] = "moex_live"
        h["current_price_ts"] = it.get("ts")
        h["value_rub"] = new
        if h.get("lot_size") is None and it.get("lot_size") is not None:
            h["lot_size"] = it["lot_size"]
        applied.append(t)
        _cell_add(h, new - old)
        if h.get("account") == "main":
            delta_main += new - old
        else:
            delta_iis += new - old
    snap["live_quotes"] = {
        "fetched_at": (quotes or {}).get("fetched_at"), "stale": bool((quotes or {}).get("stale")),
        "applied": applied, "missing": missing,
        "applied_bonds": applied_bonds, "missing_bonds": missing_bonds,
    }
    if used_fx and isinstance(fx, dict) and fx.get("date"):
        snap["live_quotes"]["fx_date"] = fx["date"]

    # реальные доли — от активной книги после новых цен (знаменатель меняется у всех)
    book = [h for h in active_stock_holdings(snap)]
    book_sum = sum(h.get("value_rub") or 0.0 for h in book)
    per_ticker = (snap.get("ref_actual") or {}).get("per_ticker") or {}
    if book_sum > 0:
        for h in book:
            row = per_ticker.get(h.get("ticker"))
            if isinstance(row, dict) and "real_share_pct" in row:
                row["real_share_pct"] = round((h.get("value_rub") or 0.0) / book_sum * 100, 4)

    bs = snap.get("balance_summary")
    if isinstance(bs, dict):
        def shift(key: str, d: float) -> None:
            if isinstance(bs.get(key), (int, float)):
                bs[key] = round(bs[key] + d, 2)
        nav_old = bs.get("total_current_rub_excl_iis")
        shift("total_current_rub_excl_iis", delta_main)
        shift("total_current_rub", delta_main)
        shift("total_current_rub_incl_iis", delta_main + delta_iis)
        shift("iis_balance_rub", delta_iis)
        nav = bs.get("total_current_rub_excl_iis")
        for row in bs.get("goals_matrix") or []:
            if isinstance(row, dict) and row.get("Валюта") == "RUB" and row.get("Бумага") == "Акция" \
                    and isinstance(nav_old, (int, float)):
                now = round(book_sum, 2)
                row["Сейчас"] = now
                if isinstance(row.get("Доля план"), (int, float)):
                    row["Планы"] = round(row["Доля план"] * nav, 2)
                if nav:
                    row["Доля нынешняя"] = now / nav
                if isinstance(row.get("Планы"), (int, float)):
                    row["Изменение"] = round(row["Планы"] - now, 2)
        if isinstance(nav_old, (int, float)) and isinstance(nav, (int, float)) and (cells or delta_main):
            _shift_class_rows(bs, cells, nav)
    return snap


def _shift_class_rows(bs: dict[str, Any], cells: dict[tuple[str, str | None], float], nav: float) -> None:
    """Сдвиг факта классов и ячеек матрицы на Δ стоимости и пересчёт долей от живого NAV (зеркало shiftClassRows)."""
    def bump(row: dict[str, Any], d: float) -> None:
        a = row.get("actual_rub")
        row["actual_rub"] = round((a if isinstance(a, (int, float)) else 0.0) + d, 2)
        row["actual_pct"] = round(row["actual_rub"] / nav * 100, 4) if nav else None
        tp = row.get("target_pct")
        if isinstance(tp, (int, float)):
            row["target_rub"] = round(tp / 100 * nav, 2)
            row["delta_pp"] = round(tp - row["actual_pct"], 4) if row["actual_pct"] is not None else None
            row["delta_rub"] = round(row["target_rub"] - row["actual_rub"], 2)

    def blank(**kw: Any) -> dict[str, Any]:
        return {**kw, "target_pct": None, "target_rub": None, "actual_rub": 0.0, "actual_pct": None,
                "delta_pp": None, "delta_rub": None}

    by_class: dict[str | None, float] = {}
    for (_cur, cls), d in cells.items():
        name = "Акции" if cls == "Акция" else cls
        by_class[name] = by_class.get(name, 0.0) + d
    rows = bs.get("class_plan_vs_fact")
    if isinstance(rows, list) and rows:
        seen: set[str | None] = set()
        for row in rows:
            if isinstance(row, dict):
                seen.add(row.get("class"))
                bump(row, by_class.get(row.get("class"), 0.0))
        for name, d in by_class.items():
            if name not in seen and d:
                row = blank(**{"class": name})
                bump(row, d)
                rows.append(row)
    mrows = bs.get("matrix_plan_vs_fact")
    if isinstance(mrows, list) and mrows:
        seen_m: set[tuple[str, str | None]] = set()
        for row in mrows:
            if isinstance(row, dict):
                k = (str(row.get("currency") or ""), row.get("class"))
                d = cells.get(k, 0.0) if k not in seen_m else 0.0   # дубль ячейки — сдвиг один раз
                seen_m.add(k)
                bump(row, d)
        for k, d in cells.items():
            if k not in seen_m and d:
                row = blank(currency=k[0], **{"class": k[1]})
                bump(row, d)
                mrows.append(row)


def _plan_funds_near(snapshot_path: str) -> dict[str, Any] | None:
    """plan.funds из Portfolio/plan.json рядом со снапшотом (Portfolio/snapshots/…) — классы фондов для apply_quotes;
    нет файла — None (фонды с живой ценой уходят в «не отнесён»; на базу «Сейчас» это не влияет)."""
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(snapshot_path))), "plan.json")
        with open(p, encoding="utf-8") as f:
            funds = (json.load(f) or {}).get("funds")
        return funds if isinstance(funds, dict) else None
    except (OSError, ValueError, AttributeError):
        return None


SELL_VERDICTS = ("TRIM", "SELL")
# Единая шкала строгости и правило «пока ждём закрывает докупку» — conditions_merge (общее место: сводки читают то же)
VERDICT_RANK = cm.VERDICT_RANK
CLOSE_RANK = cm.CLOSE_RANK
HOLD_VERDICTS = cm.HOLD_VERDICTS
# Решение по бумаге «сократить / продать» (статус модуля (б) reviewed_reduce) по шкале закрывает докупку: причина gate:<статус>
REDUCE_GATE = "reviewed_reduce"


def cond_hold_rank(c: dict[str, Any]) -> int | None:
    """Ранг строгости «пока ждём» условия, если оно закрывает докупку, иначе None (ЗЕРКАЛО condHoldRank);
    правило — conditions_merge.cond_hold_rank."""
    return cm.cond_hold_rank(c)


def _cond_active_on(c: dict[str, Any], today: str) -> bool:
    """Условие действует в окне [not_before, valid_until] (включительно; как apply_condition)."""
    nb, vu = c.get("not_before"), c.get("valid_until")
    if nb and today < str(nb)[:10]:
        return False
    if vu and today > str(vu)[:10]:
        return False
    return True


def _closing_hold_conditions(ticker: str, ctx: GateContext, day: str | None = None) -> list[dict[str, Any]]:
    """Действующие в окне на day условия (исход при срабатывании любой), чьё «пока ждём» закрывает докупку
    (cond_hold_rank), самое строгое первым (при равной строгости — порядок модуля (а): ключ, id)."""
    day = day or ctx.today
    out = [c for c in ctx.cond_rows(ticker) if _cond_active_on(c, day) and cond_hold_rank(c) is not None]
    return sorted(out, key=lambda c: -(cond_hold_rank(c) or 0))


def _auto_stop_condition(ticker: str, ctx: GateContext) -> tuple[str, dict[str, Any]] | None:
    """Автоматический режим: действующее условие (строка модуля (а)), закрывающее докупку.
    ('condition_hold', c) — самое строгое из условий, чьё «пока ждём» закрывает докупку по шкале (cond_hold_rank: по
    шкале — WATCH и строже, до шкалы — HOLD / TRIM / SELL) — при любом исходе при срабатывании: само условие («купить»,
    «сократить», «продать») докупку не закрывает. Только действующие (pending или fired — «ждёт владельца») и только
    внутри окна not_before/valid_until."""
    holds = _closing_hold_conditions(ticker, ctx)
    return ("condition_hold", holds[0]) if holds else None


def _no_reversal(ticker: str, action: str, ctx: GateContext) -> dict[str, Any] | None:
    """Неразворот «Сейчас» (§10.6 п.6, мягкий; ЗЕРКАЛО noReversal): докупку бумаги, проданной меньше
    defaults.no_reversal_days дней назад, и срез бумаги, купленной меньше этого срока назад, не предлагаем. Сделка —
    по истории снапшотов (last_sell_at / last_buy_at, день снапшота). Снимает событие ПОЗЖЕ дня сделки: новое решение
    по ключу (любой источник) или правка плана бумаги (plan_changed_at — user_plan / доля плана в журнале плана);
    событие в день сделки не снимает (порядок внутри дня неизвестен, решение, по которому сделка, — обычно того же
    дня). Цена запрет не снимает. → {until, trade: sell|buy, trade_at} или None."""
    trade = "sell" if action == "buy" else "buy"
    at = (ctx.last_sell_at if trade == "sell" else ctx.last_buy_at).get(ticker)
    if not at:
        return None
    day = str(at)[:10]
    until = lw.add_days(day, NO_REVERSAL_DAYS)
    if not ctx.today < until:
        return None
    if any(d.get("key") == ticker and str(d.get("recorded_at") or "")[:10] > day for d in ctx.decisions):
        return None
    pc = ctx.plan_changed_at.get(ticker)
    if pc and str(pc)[:10] > day:
        return None
    return {"until": until, "trade": trade, "trade_at": day}



def auto_cycle_flags(
    snapshot: dict[str, Any],
    gate_inputs: dict[str, Any] | None,
    conditions: dict[str, Any] | None,
    corridor_pp: float = RULES_VIEW_CORRIDOR_PP,
    today: str | None = None,
    ai_mode: str = "on",
    shares: dict[str, float] | None = None,
    ctx: GateContext | None = None,
    holdings: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, float], dict[str, float], dict[str, dict[str, Any]], dict[str, float]]:
    """(open {ticker: plan_pct}, trim {ticker: plan_pct}, notes, hold {ticker: plan_pct}) — слова, блокировки и коридор
    (ЗЕРКАЛО autoCycleFlags). `shares` {ticker: %} — доли бумаг (движок «Сейчас» — от плана акций P, гистерезис =
    коридор; rules_view_v1 — None: real_share_pct снапшота, доли книги). `holdings` — строки книги (по умолчанию все
    активные акции снапшота).
    Докупка (open) — недобор > коридора и ни гейт/IPO/пауза/дни выхода, ни действующее условие с «пока ждём» WATCH
    и строже (при любом исходе при срабатывании), ни неразворот, ни слово KEEP/SELL её не закрывают. Срез (trim) — перевес > коридора
    при BALANCE; SELL — вся позиция (вес 0) без коридора. notes {ticker: {category, reason, unblock_by[, no_reversal]}} —
    причины бумаг без операции. hold — подпись hold: слова «ждать» / «докупать» без блокировок (нужна только rules_view_v1)."""
    per_ticker = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    ctx = ctx or GateContext(snapshot, gate_inputs, conditions, today, ai_mode)
    open_w: dict[str, float] = {}
    trim_w: dict[str, float] = {}
    notes: dict[str, dict[str, Any]] = {}
    hold_w: dict[str, float] = {}
    for h in (holdings if holdings is not None else active_stock_holdings(snapshot)):
        ticker = h["ticker"]
        row = per_ticker.get(ticker) or {}
        real, plan = row.get("real_share_pct"), row.get("planned_share_pct")
        if shares is not None and real is not None and ticker in shares:
            real = shares[ticker]
        if _plan_word(row) in HOLD_IN_BASE_PLANS and plan is not None and real is not None \
                and not _blocking_reasons(h, row, ctx) \
                and _auto_stop_condition(ticker, ctx) is None:
            hold_w[ticker] = float(plan)
        is_sell = _plan_word(row) in AUTO_SELL_PLANS
        if real is None or (plan is None and not is_sell):
            continue
        # SELL: вся позиция на продажу — независимо от доли, коридора, гейтов и условий (кроме неразворота)
        if is_sell and float(real) > 0:
            nr = _no_reversal(ticker, "trim", ctx)
            if nr is not None:
                notes[ticker] = {"category": "dormant", "reason": f"no_reversal:{nr['until']}",
                                 "unblock_by": nr["until"], "no_reversal": nr}
            else:
                trim_w[ticker] = 0.0
            continue
        if plan is None:   # «продать» без плановой доли и без позиции — операции нет
            continue
        gap = float(real) - float(plan)
        if gap < 0:
            reasons = _blocking_reasons(h, row, ctx)
            stop = _auto_stop_condition(ticker, ctx)
            if reasons or stop is not None:
                notes[ticker] = {"category": "blocked",
                                 "reason": "; ".join(_merge_stop_reason(reasons, stop)),
                                 "unblock_by": _unblock_by(h, row, ctx, stop)}
            elif _plan_word(row) in NO_BUY_DORMANT_PLANS:
                notes[ticker] = {"category": "dormant", "reason": f"user_plan:{_plan_word(row)}",
                                 "unblock_by": None}
            elif -gap > corridor_pp:
                nr = _no_reversal(ticker, "buy", ctx)
                if nr is not None:
                    notes[ticker] = {"category": "blocked", "reason": f"no_reversal:{nr['until']}",
                                     "unblock_by": nr["until"], "no_reversal": nr}
                else:
                    open_w[ticker] = float(plan)
            else:
                notes[ticker] = {"category": "dormant", "reason": f"below_hysteresis:{floor(-gap * 100 + 0.5) / 100:.2f}pp",
                                 "unblock_by": None}
        elif gap > corridor_pp and _plan_word(row) in AUTO_TRIM_PLANS:
            nr = _no_reversal(ticker, "trim", ctx)
            if nr is not None:
                notes[ticker] = {"category": "dormant", "reason": f"no_reversal:{nr['until']}",
                                 "unblock_by": nr["until"], "no_reversal": nr}
            else:
                trim_w[ticker] = float(plan)
    for t in list(hold_w):
        if t in open_w or t in trim_w:
            del hold_w[t]
    return open_w, trim_w, notes, hold_w


# ─────────────────────── «Сейчас» от плана акций (plan-book-spec.md §1–§4) ───────────────────────
# ЗЕРКАЛО tools/assets/rebalance-engine.js (stockBook, planBookBase, cashSplitByClass, planBookPass, runAuto);
# совпадение до рубля и лота — tools/tests/test_rebalance_parity.py; числа сценариев §5.1 и свойства перебора §5.2 —
# tools/tests/test_plan_book_scenarios.py и test_plan_book_fuzz.py.

_EPS = 1e-6
GAP_KINDS = ("doubt", "no_view", "unlabeled", "word", "corridor", "lots", "small", "unfunded", "limit", "class_on_plan",
             "marked")
# процедура (IPO, пауза, дни выхода, нет цены, неразворот, «новая, без разбора», лимит суммы эмитента) — «нет мнения»
PROC_CODES = ("ipo_gate", "add_cooldown", "liquidity_exit", "concentration_breach", "no_price", "no_lot", "no_reversal",
              "gate:new_position")
HOLD_REASON_DOUBT = ("business_doubt",)
HOLD_REASON_NO_VIEW = ("expensive", "await_report", "await_review")
MARK_STATUSES = ("done", "order")   # status_mark: «сделал» / «поставил заявку»
ORDER_TRADING_DAYS = 3              # заявка без исполнения — вычет снимается через 3 торговых дня (будни)
LIMIT_FLOOR_ROUNDS = 4             # шаг 8: кругов «срез по лимиту → лимит → мелочь → пол класса» до неподвижности
MIN_TRADE_CORRIDOR_SHARE = 0.25    # минимальная сделка (А5): max(лот, 0,25 × коридор в рублях)
NO_PRICE_UNBLOCK = "когда появится цена"
NO_LOT_UNBLOCK = "когда появится размер лота"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CLASS_PLAN_ZERO = "class_plan_zero"   # предупреждение: плановая доля акций 0 % — расчёт продаёт весь класс


def _main_acc(h: dict[str, Any]) -> bool:
    return (h.get("account") or "main") == "main"


def add_weekdays(day: str, n: int) -> str:
    """День + n торговых дней (будни; праздников биржи нет — оценка «заявка не исполнена?»)."""
    d = date.fromisoformat(str(day)[:10])
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d.isoformat()


def stock_book(snapshot: dict[str, Any], marks: dict[str, Any] | None = None,
               today: str | None = None) -> dict[str, Any]:
    """Книга акций основного счёта (§1; ЗЕРКАЛО stockBook): активные акции без замороженных, заблокированных и фондов
    денежного рынка, бумага на нескольких строках — одна строка (свёртка по тикеру, Д6); + отметки status_mark (§4.4):
    отметка с `at` ≥ даты снапшота — рубли бумаге (знак сделки), сумма — из кеша, бумага до нового снапшота не
    торгуется; «поставил заявку» дольше ORDER_TRADING_DAYS торговых дней — вычета нет, предупреждение order_expired:<T>;
    дата отметки не ГГГГ-ММ-ДД или не настоящая — отметка не читается, предупреждение status_mark_bad_at:<T>.
    Бумага без цены (нет current_price > 0) или без лота (нет lot_size > 0) — в `noprice` {T: no_price | no_lot}: сделки по
    ней нет (лот не посчитать).
    → {cur {T: ₽}, lot {T: ₽ лота}, hold [строки], by {T: строка}, done {T: ₽}, marks {T: отметка + applied, expired},
    noprice [T], warnings}."""
    hold = [h for h in active_stock_holdings(snapshot) if _main_acc(h)]
    cur: dict[str, float] = {}
    lot: dict[str, float] = {}
    by: dict[str, dict[str, Any]] = {}
    noprice: set[str] = set()
    nolot: set[str] = set()       # цена есть, лота нет (lot_size не задан): лот не посчитать — тоже сделки нет, причина no_lot
    for h in hold:
        t = h["ticker"]
        cur[t] = cur.get(t, 0.0) + float(h.get("value_rub") or 0)
        price = float(h.get("current_price") or 0) if _is_num(h.get("current_price")) else 0.0
        ls = h.get("lot_size")
        if price > 0 and _is_num(ls) and ls > 0:
            lot[t] = price * float(ls)
        elif price > 0 and t not in lot:
            nolot.add(t)
        by[t] = h
    for t in cur:
        if t not in lot:
            noprice.add(t)
            lot[t] = 1.0
    as_of = str(snapshot.get("as_of_date") or "")[:10]
    today = str(today or as_of)[:10]
    done: dict[str, float] = {}
    info: dict[str, dict[str, Any]] = {}
    warns: list[str] = []
    for t in sorted(marks or {}):
        m = (marks or {})[t]
        if not isinstance(m, dict) or m.get("status") not in MARK_STATUSES or not _is_num(m.get("trade_rub")):
            continue
        at = str(m.get("at") or "")[:10]
        row = {"status": m["status"], "at": m.get("at"), "trade_rub": float(m["trade_rub"]), "lots": m.get("lots"),
               "applied": False, "expired": False}
        info[t] = row
        if not valid_day(at):             # мусорная дата — отметку не читаем (сервер такую не пишет)
            row["bad_at"] = True
            warns.append(f"status_mark_bad_at:{t}")
            continue
        if at < as_of:                    # сделка уже в снапшоте
            continue
        if m["status"] == "order" and today > add_weekdays(at, ORDER_TRADING_DAYS):
            row["expired"] = True
            warns.append(f"order_expired:{t}")
            continue
        row["applied"] = True
        done[t] = float(m["trade_rub"])
        cur[t] = cur.get(t, 0.0) + done[t]
        lot.setdefault(t, 1.0)
    return {"cur": cur, "lot": lot, "hold": hold, "by": by, "done": done, "marks": info,
            "noprice": {t: ("no_lot" if t in nolot else "no_price") for t in sorted(noprice) if t in by},
            "warnings": warns}


def valid_day(s: Any) -> bool:
    """Строка — настоящая дата ГГГГ-ММ-ДД (ЗЕРКАЛО validDay)."""
    if not isinstance(s, str) or not _DATE_RE.match(s):
        return False
    try:
        return date.fromisoformat(s).isoformat() == s
    except ValueError:
        return False


def _fund_class_name(cls: Any) -> str:
    c = _CLASS_CANON.get(str(cls or "").strip().lower())
    return "Акции" if c == "Акция" else (c or "Другое")


def plan_book_base(snapshot: dict[str, Any], plan_funds: dict[str, Any] | None = None,
                   corridor_pct: float = DEFAULT_CORRIDOR_PCT) -> dict[str, Any]:
    """База, план акций и коридор (§1; ЗЕРКАЛО planBookBase): база = total_current_rub_excl_iis − фонды основного счёта
    вне балансировки (plan.funds[T].in_rebalance === false) — та же база, что у «Общих долей»; P = доля класса «Акции»
    (goals_matrix RUB/Акция «Доля план»; нет — «Планы» / NAV) × база; нет доли класса — «не посчитано» (Д8);
    c = corridor_pct × P / 100 (не меньше лота — у бумаги). → {nav, base, excl, excluded [(T, ₽, класс)], share, P,
    c_rub, class_fact_rub}."""
    nav, row = get_nav_and_class_row(snapshot)
    share = row.get("Доля план")
    if not _is_num(share):
        plans = row.get("Планы")
        if _is_num(plans) and nav:
            share = float(plans) / float(nav)
        else:
            raise GateAwareSizingError(NO_CLASS_PLAN)
    excluded = []
    for h in snapshot.get("holdings") or []:
        if isinstance(h, dict) and _main_acc(h) and h.get("asset_type") == "fund" and \
                ((plan_funds or {}).get(h.get("ticker")) or {}).get("in_rebalance") is False:
            excluded.append((h.get("ticker"), float(h.get("value_rub") or 0),
                             _fund_class_name(((plan_funds or {}).get(h.get("ticker")) or {}).get("class"))))
    excl = sum(v for _t, v, _c in excluded)
    base = float(nav) - excl
    P = float(share) * base
    return {"nav": float(nav), "base": base, "excl": excl, "excluded": excluded, "share": float(share), "P": P,
            "c_rub": corridor_pct / 100 * P, "class_fact_rub": row.get("Сейчас")}


def plan_class_rows(snapshot: dict[str, Any], stock_rub: float, share: float,
                    excluded: list[tuple[str, float, str]]) -> tuple[list[dict[str, Any]], bool]:
    """Строки классов для дележа кеша (ЗЕРКАЛО planClassRows): [{name, plan_pct, actual_rub}], `estimate`.
    Есть balance_summary.class_plan_vs_fact — план и факт классов из него (факт без фондов вне балансировки своего
    класса, как карточка «Что перевести»), факт «Акций» — книга акций `stock_rub`. Нет — оценка по goals_matrix:
    «Акции» (доля плана, книга), «Кеш» (RUB/Кеш), «Облигация» (остаток плана, все валюты) — `estimate` = True."""
    bs = snapshot.get("balance_summary") or {}
    gm = bs.get("goals_matrix") or []
    cpf = bs.get("class_plan_vs_fact")
    ex: dict[str, float] = {}
    for _t, v, c in excluded:
        ex[c] = ex.get(c, 0.0) + v
    if isinstance(cpf, list) and cpf:
        rows = []
        for r in cpf:
            if not isinstance(r, dict) or not _is_num(r.get("target_pct")):
                continue
            n = r.get("class")
            a = stock_rub if n == "Акции" else float(r.get("actual_rub") or 0) - ex.get(n, 0.0)
            rows.append({"name": n, "plan_pct": float(r["target_pct"]), "actual_rub": a})
        if not any(r["name"] == "Акции" for r in rows):
            rows.append({"name": "Акции", "plan_pct": share * 100, "actual_rub": stock_rub})
        return rows, False

    def gm_rub(cls: str) -> dict[str, Any]:
        return next((r for r in gm if isinstance(r, dict) and r.get("Валюта") == "RUB" and r.get("Бумага") == cls), {})
    kesh = gm_rub("Кеш")
    kesh_pct = float(kesh.get("Доля план") or 0) * 100
    bonds = sum(float(r.get("Сейчас") or 0) for r in gm if isinstance(r, dict) and r.get("Бумага") == "Облигация")
    return [{"name": "Акции", "plan_pct": share * 100, "actual_rub": stock_rub},
            {"name": "Кеш", "plan_pct": kesh_pct, "actual_rub": float(kesh.get("Сейчас") or 0)},
            {"name": "Облигация", "plan_pct": 100 - share * 100 - kesh_pct, "actual_rub": bonds}], True


# ─── вторая очередь (движок 2.1.0, docs/investment/plan-book-stage2-spec.md, решения владельца): фонды класса «Акции» ───
def _equity_funds() -> list[str]:
    """Список индексных фондов акций — кодлист lists.equity_index_funds (нет списка — пустой)."""
    try:
        return codelists.codes("equity_index_funds")
    except KeyError:
        return []


EQUITY_FUNDS = _equity_funds()


def _fund_in_class(spec: Any) -> bool:
    return isinstance(spec, dict) and spec.get("in_rebalance") is not False and _fund_class_name(spec.get("class")) == "Акции"


FUND_DEFAULT = codelists.defaults().get("now_fund_default") or None   # фонд по умолчанию (кодлист defaults.now_fund_default)


def active_fund(set_t: str | None, held: dict[str, float], lst: list[str]) -> dict[str, Any]:
    """Действующий фонд (ЗЕРКАЛО activeFund, решение владельца): (а) настройка now.fund_ticker из списка; (б) иначе
    купленный фонд списка — held fund_inputs (основной счёт, класс «Акции» в плане и в балансировке, с отметками после
    снапшота), при нескольких — самый крупный по стоимости, при равенстве — по тикеру; (в) иначе фонд по умолчанию
    кодлиста. → {ticker, source: setting | held | default}; ни одного — ticker None."""
    if set_t and set_t in lst:
        return {"ticker": set_t, "source": "setting"}
    best = None
    for t in sorted(held):
        if held[t] >= 0.5 and (best is None or held[t] > held[best]):
            best = t
    if best:
        return {"ticker": best, "source": "held"}
    return {"ticker": FUND_DEFAULT if FUND_DEFAULT and FUND_DEFAULT in lst else None, "source": "default"}


def fund_inputs(snapshot: dict[str, Any], plan_funds: dict[str, Any] | None, fo: dict[str, Any] | None,
                quotes: dict[str, Any] | None, day: str) -> dict[str, Any]:
    """Фонды основного счёта (ЗЕРКАЛО fundInputs): F_all — все фонды с классом «Акции» в плане и в балансировке (не
    заблокированные, не по цене покупки), F — фонды списка equity_index_funds среди них (по тикеру); отметки status_mark
    фондов списка (fo["marks"]) — как у акций: рубли фонду, сумма из кеша, сделки до нового снапшота нет. Фонд —
    действующий (active_fund; fo["ticker"] None — «авто»). Режим «фонд» — только при действующем фонде с классом «Акции» в
    плане и в балансировке, иначе «кеш» и предупреждение fund_not_in_list:<T> (настройка не из списка) /
    fund_class_not_stocks:<T>; нет цены — fund_no_price:<T> (сделка — только суммой). Тикер списка, пришедший в снапшот
    акцией, — fund_as_stock:<T>. Цена и лот: fo price/lot фонда настройки, строка снапшота, котировка quotes@1."""
    fo = fo or {}
    as_of = str(snapshot.get("as_of_date") or "")[:10]
    lst = EQUITY_FUNDS
    pf = plan_funds or {}
    held: dict[str, float] = {}
    price: dict[str, float] = {}
    lot_size: dict[str, float | None] = {}
    f_other = 0.0
    as_stock: set[str] = set()
    warns: list[str] = []
    for h in snapshot.get("holdings") or []:
        if not isinstance(h, dict) or not h.get("ticker") or not _main_acc(h):
            continue
        t = h["ticker"]
        if h.get("asset_type") == "stock":
            if t in lst:
                as_stock.add(t)
            continue
        if h.get("asset_type") != "fund" or h.get("is_blocked") or h.get("current_price_source") == "cost_basis" \
                or not _fund_in_class(pf.get(t)):
            continue
        v = float(h.get("value_rub") or 0)
        if t not in lst:
            f_other += v
            continue
        held[t] = held.get(t, 0.0) + v
        cp = h.get("current_price")
        if _is_num(cp) and cp > 0 and t not in price:
            price[t] = float(cp)
            ls = h.get("lot_size")
            lot_size[t] = float(ls) if _is_num(ls) and ls > 0 else None
    items = (quotes or {}).get("items") or {}
    set_t = str(fo["ticker"]) if fo.get("ticker") not in (None, "") else None
    if set_t and set_t in lst and _is_num(fo.get("price")) and fo["price"] > 0:
        price[set_t] = float(fo["price"])
        lot_size[set_t] = float(fo["lot"]) if _is_num(fo.get("lot")) and fo["lot"] > 0 else None
    for t in lst:
        it = items.get(t)
        if t not in price and isinstance(it, dict) and _is_num(it.get("price")) and it["price"] > 0:
            price[t] = float(it["price"])
        if t in price and not lot_size.get(t) and isinstance(it, dict) and _is_num(it.get("lot_size")) and it["lot_size"] > 0:
            lot_size[t] = float(it["lot_size"])
    done: dict[str, float] = {}
    info: dict[str, dict[str, Any]] = {}
    done_sum = 0.0
    marks = fo.get("marks") or {}
    for t in sorted(marks):                  # та же форма и сроки, что у отметок акций (stock_book)
        m = marks[t]
        if t not in lst or not _fund_in_class(pf.get(t)):
            continue
        if not isinstance(m, dict) or m.get("status") not in MARK_STATUSES or not _is_num(m.get("trade_rub")):
            continue
        at = str(m.get("at") or "")[:10]
        row = {"status": m["status"], "at": m.get("at"), "trade_rub": float(m["trade_rub"]), "lots": m.get("lots"),
               "applied": False, "expired": False}
        info[t] = row
        if not valid_day(at):
            row["bad_at"] = True
            warns.append(f"status_mark_bad_at:{t}")
            continue
        if at < as_of:
            continue
        if m["status"] == "order" and day > add_weekdays(at, ORDER_TRADING_DAYS):
            row["expired"] = True
            warns.append(f"order_expired:{t}")
            continue
        row["applied"] = True
        done[t] = float(m["trade_rub"])
        held[t] = held.get(t, 0.0) + done[t]
        done_sum += done[t]
    for t in held:                           # отметка продажи больше, чем есть, — фонд не меньше нуля
        if held[t] < 0:
            held[t] = 0.0
    f = 0.0
    for t in sorted(held):
        f += held[t]
    act = active_fund(set_t, held, lst)
    sel = act["ticker"]
    mode = "cash"
    if fo.get("mode") is not None and fo.get("mode") not in ("cash", "fund"):
        warns.append("fund_mode_unknown")    # мусор в настройке — расчёт кешем
    if fo.get("mode") == "fund":
        if set_t and set_t not in lst:
            warns.append(f"fund_not_in_list:{set_t}")
        elif not sel:
            warns.append(f"fund_not_in_list:{FUND_DEFAULT or ''}")   # список без фонда по умолчанию — кешем
        elif not _fund_in_class(pf.get(sel)):
            warns.append(f"fund_class_not_stocks:{sel}")
        else:
            mode = "fund"
            if sel not in price:
                warns.append(f"fund_no_price:{sel}")
    for t in sorted(as_stock):
        warns.append(f"fund_as_stock:{t}")
    lot_rub = {t: p * (lot_size.get(t) or 1) for t, p in price.items()}
    return {"mode": mode, "ticker": sel, "ticker_source": act["source"], "f_all": f + f_other, "f": f, "other": f_other, "held": held, "price": price,
            "lot_size": lot_size, "lot_rub": lot_rub, "done": done, "marks": info, "done_sum": done_sum, "warnings": warns}


def fund_pass(R: dict[str, Any], W: float, fu: float) -> dict[str, Any]:
    """Проход фонда (ЗЕРКАЛО fundPass, plan-book-stage2-spec.md §1–§2): один раз после результата, без кругов. W — деньги
    акций, не потраченные «Сейчас» (кеш и фонд), fu — их часть «не распределено по бумагам» (нет мнения + доля без бумаг).
    room = max(0, P − класс после − прочие фонды), t_buy = min(fu, room); продажа на докупки
    must = Fc − W (< 0,5 ₽ — ноль) — без коридора; покупка до t_buy — за коридор c.
    Продажа — вверх до лота, сначала выбранный фонд, остаток — другие фонды списка по убыванию стоимости (при равенстве —
    по тикеру); покупка — выбранный фонд, вниз до лота, не меньше минимальной сделки. Отметка у фонда после снапшота
    закрывает только сделки по своей воле (покупку и продажу сверх цели), продажа на докупки остаётся. Продажа: need_part —
    обязательная часть, over_part — сверх неё (в сумме — продажа до округления лотов); why_over = class_over, когда продажа
    больше обязательной. Продажа по своей воле — только класс с фондами выше плана больше коридора (t_keep = min(F, room)),
    иначе t_keep = F: уменьшение цели фонда само фонд не продаёт."""
    fi = R["fund_in"]
    out: dict[str, Any] = {"trade": 0.0, "trades": [], "why": None, "must": None, "t_buy": None, "t_keep": None,
                           "need_part": None, "over_part": None, "why_over": None}
    if fi["mode"] != "fund":
        return out
    c, F = R["c_rub"], fi["f"]
    room = max(0.0, R["P"] - R["A"] - fi["other"])
    # продажа по своей воле — только класс с фондами выше плана больше коридора: удержание до места (room), иначе весь фонд
    class_out = R["A"] + fi["other"] + F - R["P"] > c
    t_buy, t_keep = min(fu, room), (min(F, room) if class_out else F)
    must = R["Fc"] - W
    if must < 0.5:
        must = 0.0
    out.update(must=must, t_buy=t_buy, t_keep=t_keep)
    marked = bool(fi["done"])                # отметка после снапшота — до нового снапшота сделок по своей воле нет
    sel = fi["ticker"]
    over = F - t_keep if not marked and class_out else 0.0
    if must > 0 or over > 0:
        sell = max(must, over)
        rest = sell
        others = sorted((t for t in fi["held"] if t != sel), key=lambda t: (-fi["held"][t], t))
        for t in [sel] + others:
            h = fi["held"].get(t, 0.0)
            lr = fi["lot_rub"].get(t) or 1.0
            if rest <= 0 or h <= 0:
                continue
            amt = min(h, ceil(rest / lr - 1e-9) * lr)
            if not amt > 0:
                continue
            out["trades"].append({"ticker": t, "rub": -amt})
            out["trade"] -= amt
            rest -= amt
        if out["trades"]:
            out["why"] = "sell_need" if must > 0 else "sell_over"   # есть обязательная часть — «на докупки»
            out["need_part"], out["over_part"] = must, max(0.0, over - must)
            if over - must > 0.005:             # сверх обязательной части (копейка — погрешность)
                out["why_over"] = "class_over"
    elif not marked and t_buy - F > c:
        lr = fi["lot_rub"].get(sel) or 1.0
        buy = floor((t_buy - F) / lr + 1e-9) * lr
        if buy >= min_trade(lr, c):
            out["trades"].append({"ticker": sel, "rub": buy})
            out["trade"] = buy
            out["why"] = "buy"
    for x in out["trades"]:
        t, rub = x["ticker"], x["rub"]
        if t in fi["price"]:
            x["lots"] = int(ceil(-rub / fi["lot_rub"][t] - 1e-9)) if rub < 0 else int(floor(rub / fi["lot_rub"][t] + 1e-9))
        else:
            x["lots"] = None
        x["price"] = fi["price"].get(t)
    return out


def cash_split_by_class(rows: list[dict[str, Any]], base: float, corridor_pct: float = DEFAULT_CORRIDOR_PCT) -> dict[str, Any]:
    """Делёж свободного кеша между классами (§4.4) — одна функция для движка и карточки «Что перевести» (ЗЕРКАЛО
    cashSplitByClass): свободный кеш = факт «Кеш» − его план (без коридора) → классам ниже плана: сначала классам вне
    коридора (недобор > corridor_pct % базы) пропорционально недоборам (каждому ≤ недобора), остаток — классам в
    коридоре. → {free, share {класс: ₽}, receivers [{name, need_rub, outside}], left}."""
    kesh = next((r for r in rows if r.get("name") == "Кеш"), None)
    if kesh is None or not base:
        return {"free": 0.0, "share": {}, "receivers": [], "left": 0.0}
    free = kesh["actual_rub"] - kesh["plan_pct"] / 100 * base
    rec = []
    for r in rows:
        if r["name"] == "Кеш":
            continue
        d = r["plan_pct"] / 100 * base - r["actual_rub"]
        if d > 0:
            rec.append((r["name"], d, d / base * 100 > corridor_pct))
    share = {n: 0.0 for n, _d, _o in rec}
    left = max(0.0, free)
    for outside in (True, False):
        grp = [(n, d) for n, d, o in rec if o == outside]
        need = sum(d for _n, d in grp)
        if need <= 0 or left <= 0:
            continue
        give = min(left, need)
        for n, d in grp:
            share[n] += give * d / need
        left -= give
    return {"free": free, "share": share,
            "receivers": [{"name": n, "need_rub": d, "outside": o} for n, d, o in rec], "left": left}


def latest_decisions(gate_inputs: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Новейшее решение по ключу (recorded_at)."""
    last: dict[str, dict[str, Any]] = {}
    for d in (gate_inputs or {}).get("decisions") or []:
        k = d.get("key") if isinstance(d, dict) else None
        if k is None:
            continue
        if k not in last or str(d.get("recorded_at")) > str(last[k].get("recorded_at")):
            last[k] = d
    return last


def wait_label(codes: list[str], decision: dict[str, Any] | None) -> str:
    """Разметка «ждёт» закрытой бумаги (§3.1; ЗЕРКАЛО waitLabel): решение «сократить / продать» или hold_reason
    business_doubt → doubt; процедура (PROC_CODES) или hold_reason expensive / await_report / await_review → no_view;
    поля нет — по ответу разбора сайта (axes.state хуже ok → doubt, ok → no_view); не из чего взять — unlabeled."""
    d = decision or {}
    hr = d.get("hold_reason")
    if d.get("verdict") in SELL_VERDICTS or hr in HOLD_REASON_DOUBT or any(c.startswith("gate:" + REDUCE_GATE) for c in codes):
        return "doubt"
    if hr in HOLD_REASON_NO_VIEW or not [c for c in codes if not c.startswith(PROC_CODES)]:
        return "no_view"
    if hr is None and d.get("memo_id"):
        st = (d.get("axes") or {}).get("state")
        if st == "ok":
            return "no_view"
        if st is not None:
            return "doubt"
    return "unlabeled"


def _apply_overrides(snapshot: dict[str, Any], ov: dict[str, Any] | None) -> dict[str, Any]:
    """Ручной режим: слово и доля бумаги из флагов (--selling → SELL; --trim T[=w] → BALANCE и доля w; --open T[=w] →
    BUY, если слово не BALANCE/BUY, и доля w). Копия снапшота; без флагов — исходный."""
    if not ov or not (ov.get("selling") or ov.get("trim") or ov.get("open")):
        return snapshot
    snap = copy.deepcopy(snapshot)
    pt = snap.setdefault("ref_actual", {}).setdefault("per_ticker", {})
    for t, w in (ov.get("open") or {}).items():
        row = pt.setdefault(t, {"ticker": t})
        if _plan_word(row) not in ("BALANCE", "BUY"):
            row["user_plan"] = "BUY"
        if w is not None:
            row["planned_share_pct"] = float(w)
    for t, w in (ov.get("trim") or {}).items():
        row = pt.setdefault(t, {"ticker": t})
        row["user_plan"] = "BALANCE"
        if w is not None:
            row["planned_share_pct"] = float(w)
    for t in ov.get("selling") or []:
        pt.setdefault(t, {"ticker": t})["user_plan"] = "SELL"
    return snap


def _combine(tr: dict[str, float], ltr: dict[str, float]) -> dict[str, float]:
    """Сделки + срезы по лимиту (со знаком минус); порядок ключей — как у JS-зеркала (сначала tr, затем ltr)."""
    out = {t: v - ltr.get(t, 0.0) for t, v in tr.items()}
    for t, v in ltr.items():
        if t not in out:
            out[t] = -v
    return out


def min_trade(lot_rub: float, c_rub: float) -> float:
    """Минимальная сделка (А5): докупка или обычный срез меньше max(лот, 0,25 × коридор в рублях) не выдаётся."""
    return max(lot_rub, MIN_TRADE_CORRIDOR_SHARE * c_rub)


def plan_book_pass(snapshot: dict[str, Any], gate_inputs: dict[str, Any] | None, conditions: dict[str, Any] | None,
                   limits_config: dict[str, Any] | None, corridor_pct: float = DEFAULT_CORRIDOR_PCT,
                   today: str | None = None, ai_mode: str = "on", issuer_limits: dict[str, Any] | None = None,
                   liquidity: dict[str, Any] | None = None, plan_funds: dict[str, Any] | None = None,
                   marks: dict[str, Any] | None = None, overrides: dict[str, Any] | None = None,
                   class_rows: list[dict[str, Any]] | None = None, fund: dict[str, Any] | None = None,
                   quotes: dict[str, Any] | None = None) -> dict[str, Any]:
    """Один проход правила §2 (ЗЕРКАЛО planBookPass) на снапшоте с кандидатами первой покупки → внутренний результат
    (рубли без округления): сделки, «ждёт» по видам, деньги, лимиты. Шаги: 1 «продать» (и «привести к плану» при плане
    0) — вся позиция; 2 кандидаты (недобор > c при открытой докупке и слове BALANCE/BUY, перевес > c при BALANCE);
    3 деньги — доля свободного кеша акций C (cash_split_by_class): срезы t ≤ перевес класса X + max(0, докупки − C),
    докупки b ≤ C + t и не выше плана класса, доли k и kt; 4 лимит на докупку от книги после сделок; 5 лоты (докупка
    вниз, срез вверх), мелочь (А5); 6 второй проход денег целыми лотами, не меньше минимальной сделки; 7–8 круг до
    неподвижности (не больше 4): срез по лимиту заново (база max(книга после, P)), лимит последним на докупки, мелочь,
    пол класса на обычные срезы (их не-лимитная часть); не сошлось — limits_several. Вторая очередь (2.1.0): фонды класса
    «Акции» (fund_inputs) — в строке «Акции» дележа кеша; режим «фонд» — C' = C + min(F, max(0, P − книга после продаж −
    прочие фонды − C)); `fund` = {mode, ticker, price, lot, marks}, `quotes` — цена и лот фонда."""
    ov = overrides or {}
    pb = plan_book_base(snapshot, plan_funds, corridor_pct)
    P, base, c_rub = pb["P"], pb["base"], pb["c_rub"]
    as_of = str(snapshot.get("as_of_date") or "")[:10]
    day = str(today or as_of)[:10]
    bk = stock_book(snapshot, marks, day)
    cur, lot, done, by = bk["cur"], bk["lot"], bk["done"], bk["by"]
    fi = fund_inputs(snapshot, plan_funds, fund, quotes, day)          # фонды класса «Акции» (вторая очередь)
    book = sum(cur.values())
    pt = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    word_shown = {t: _plan_word(pt.get(t) or {}) for t in cur}
    plan = {t: (pt.get(t) or {}).get("planned_share_pct") for t in cur}
    # «привести к плану» при плане 0 — «продать» (А3): продаётся вся позиция, без коридора и пола класса
    sell0 = {t for t in cur if word_shown[t] == "BALANCE" and _is_num(plan[t]) and float(plan[t]) == 0}
    word = {t: "SELL" if t in sell0 else word_shown[t] for t in cur}
    tgt = {t: 0.0 if word[t] == "SELL" else (plan[t] or 0) / 100 * P for t in cur}
    # доли от плана акций; план 0 (выход из класса) — любая позиция «бесконечно выше плана»
    shares = {t: v / P * 100 if P > 0 else (float("inf") if v > 0 else 0.0) for t, v in cur.items()}
    snap_f = snapshot
    if sell0:
        snap_f = dict(snapshot)
        ref = dict(snapshot.get("ref_actual") or {})
        ref["per_ticker"] = {t: (dict(r, user_plan="SELL") if t in sell0 else r) for t, r in pt.items()}
        snap_f["ref_actual"] = ref
    ctx = GateContext(snapshot, gate_inputs, conditions, day, ai_mode, liquidity, zero_held=True)
    open_w, trim_w, notes, _hold = auto_cycle_flags(snap_f, gate_inputs, conditions, corridor_pct, day, ai_mode,
                                                    shares=shares, ctx=ctx, holdings=bk["hold"])
    sum_r = issuer_sum_reasons(bk["hold"], issuer_limits, (limits_config or {}).get("issuer_groups"))
    warnings: list[str] = list(bk["warnings"])
    noprice = dict(bk["noprice"])
    # ручной режим: --open снимает закрытие (кроме лимита суммы эмитента и нет цены), --blocked закрывает
    for t, w in (ov.get("open") or {}).items():
        if t not in cur or word.get(t) == "SELL" or t in noprice:
            continue
        if t in sum_r:
            warnings.append(f"open_override_blocked_by_concentration:{t}")
            continue
        if t in notes:
            if notes[t].get("category") == "blocked":
                warnings.append(f"manual_unblock:{t}")
            notes.pop(t)
        if plan[t] is not None:
            open_w[t] = float(plan[t])
    for t in ov.get("blocked") or []:
        if t in cur and t in open_w:
            open_w.pop(t)
            notes[t] = {"category": "blocked", "reason": "manual:--blocked", "unblock_by": None}
    for t, code in sorted(noprice.items()):    # нет цены или лота (Б9): ни докупки, ни среза — лот не посчитать
        open_w.pop(t, None)
        trim_w.pop(t, None)
        n_ = notes.get(t)
        if n_ and n_.get("category") == "blocked":
            if code not in str(n_.get("reason") or "").split("; "):
                n_["reason"] = (n_["reason"] + "; " if n_.get("reason") else "") + code
        else:
            notes[t] = {"category": "blocked", "reason": code, "unblock_by": NO_LOT_UNBLOCK if code == "no_lot" else NO_PRICE_UNBLOCK}
    lim_fns = issuer_limit_fns(limits_config, day)
    grp = lim_fns[0] if lim_fns else (lambda t: t)
    mt = {t: min_trade(lot[t], c_rub) for t in cur}

    trade = {t: -cur[t] for t in trim_w if word[t] == "SELL" and t not in done and cur[t] > 0}              # 1
    sales = -sum(trade.values())
    book_as = book - sales
    need = {t: tgt[t] - cur[t] for t in open_w if t not in done and t not in sum_r
            and tgt[t] - cur[t] > max(c_rub, lot[t])}                                                        # 2
    over = {t: cur[t] - tgt[t] for t in trim_w if word[t] != "SELL" and t not in done
            and cur[t] - tgt[t] > max(c_rub, lot[t])}
    if class_rows is not None:                                                                               # 3 деньги
        rows0, estimate = [dict(r) for r in class_rows], False
        for r in rows0:
            if r.get("name") == "Акции":
                r["actual_rub"] = book + fi["f_all"]
    else:
        rows0, estimate = plan_class_rows(snapshot, book + fi["f_all"], pb["share"], pb["excluded"])
    rows = [dict(r) for r in rows0]
    done_sum = sum(done.values())
    for r in rows:
        if r["name"] == "Акции":
            r["actual_rub"] = book_as + fi["f_all"]      # фонды класса «Акции» — часть класса (оба режима)
        if r["name"] == "Кеш":
            r["actual_rub"] += sales - done_sum - fi["done_sum"]
    cs = cash_split_by_class(rows, base, corridor_pct)
    C = cs["share"].get("Акции", 0.0)
    Fc = 0.0
    if fi["mode"] == "fund":        # рубли фондов списка — деньги акций, но не больше места до плана класса (C' = C + Fc)
        Fc = min(fi["f"], max(0.0, P - book_as - fi["other"] - C))
        C += Fc
    card = cash_split_by_class(rows0, base, corridor_pct)["share"].get("Акции", 0.0)
    N, T = sum(need.values()), sum(over.values())
    X = max(0.0, book_as - P)
    t_ = min(T, X + max(0.0, N - C))       # срез перевеса — только сверх плана класса или на докупки сверх кеша (А3)
    b_ = min(N, C + t_, max(0.0, P - book_as) + t_)
    t_ = min(t_, b_ + X)
    k = b_ / N if N > _EPS else 1.0
    kt = t_ / T if T > _EPS else 1.0
    buy = {t: v * k for t, v in need.items()}
    for t, v in over.items():
        trade[t] = -v * kt
    cut: dict[str, float] = {}
    if lim_fns:                                                                                              # 4
        cut = limit_buy_room(cur, trade, buy, book_as - t_, grp, lim_fns[1])
    for t, x in buy.items():                                                                                 # 5
        q = floor(x / lot[t] + 1e-9) * lot[t]
        if q > 0:
            trade[t] = q
    for t in over:
        if trade.get(t, 0) < 0:
            trade[t] = -min(ceil(-trade[t] / lot[t] - 1e-9) * lot[t], cur[t])
    small: set[str] = set()                    # мелочь (А5): докупки и обычные срезы меньше минимальной сделки
    for t in list(need) + list(over):
        if 0 < abs(trade.get(t, 0.0)) < mt[t] - _EPS:
            small.add(t)
            trade.pop(t)
    # 6: остаток денег — b с поправкой на фактические срезы после лотов и мелочи (срез вверх до лота даёт выручку сверх
    # расчёта, снятый мелочью — меньше): без неё выручка округления ждала бы следующего расчёта (повтор после исполнения)
    vs0 = sum(-trade[t] for t in over if trade.get(t, 0) < 0)
    left = max(0.0, b_ + vs0 - t_) - sum(trade.get(t, 0) for t in need)
    for t in sorted(need, key=lambda u: -(need[u] - trade.get(u, 0))):
        # целые лоты с тем же допуском 1e-9 лота, что у шага 5 (ЗЕРКАЛО JS): на точной границе лота обе копии считают одно
        n = int(floor(max(0.0, min(left, need[t] - trade.get(t, 0))) / lot[t] + 1e-9))
        if n > 0 and not cut.get(t) and trade.get(t, 0) + n * lot[t] >= mt[t] - _EPS:
            trade[t] = trade.get(t, 0) + n * lot[t]
            left -= n * lot[t]
            small.discard(t)

    def one_round(tr: dict[str, float], ltr: dict[str, float], ct: dict[str, float], sm: set[str]) -> bool:
        """Круг шагов 7–8: срез по лимиту заново от сделок без него → лимит последним (докупки) → потолок (докупки ≤ C +
        срезы + лоты срезов и ≤ план класса − книга после продаж + срезы, той же долей вниз до лота) → мелочь → пол класса (обычные срезы ≤ X + max(0, докупки − C) + Σ max(лот,
        мелочь), той же долей вверх до лота; снятая мелочь добирается лотами у крупных срезов) → мелочь. `tr` — сделки без
        срезов по лимиту, `ltr` — срезы по лимиту. → изменилось ли что-то."""
        old = (dict(tr), dict(ltr))
        ltr.clear()
        if lim_fns:
            ltr.update(limit_trims(cur, tr, word, lot, grp, lim_fns[1], P))
            tot = _combine(tr, ltr)
            limit_last(cur, tot, lot, ct, grp, lim_fns[1])
            for t, v in tot.items():
                if tr.get(t, 0) > 0:
                    tr[t] = v
        # потолок: докупки ≤ C + срезы (обычные и по лимиту) с точностью до лотов срезов и строго не выше плана класса —
        # срез, снятый мелочью или полом, не оставляет докупку без денег; той же долей вниз до лота
        vs = sum(-tr[t] for t in over if tr.get(t, 0) < 0) + sum(ltr.values())
        slack = sum(lot[t] for t in over if tr.get(t, 0) < 0)
        cap = min(C + vs + slack, max(0.0, P - book_as) + vs)
        bs = sum(v for v in tr.values() if v > 0)
        if bs > cap + _EPS:
            for t in need:
                if tr.get(t, 0) > 0:
                    tr[t] = floor(tr[t] * cap / bs / lot[t] + 1e-9) * lot[t]
        for t in need:
            if 0 < tr.get(t, 0.0) < mt[t] - _EPS:
                sm.add(t)
                tr[t] = 0.0
        vt = sum(-tr[t] for t in over if tr.get(t, 0) < 0)
        bs = sum(v for v in tr.values() if v > 0)
        allow = X + max(0.0, bs - C)
        if vt > allow + sum(max(lot[t], mt[t]) for t in over if tr.get(t, 0) < 0) + _EPS:   # допуск — лоты и мелочь срезов
            prev = {t: -tr[t] for t in over if tr.get(t, 0) < 0}
            new = {t: min(ceil(v * allow / vt / lot[t] - 1e-9) * lot[t], v) for t, v in prev.items()}
            for t in new:
                if new[t] < mt[t] - _EPS:
                    new[t] = 0.0
            # мелочь снята — срезов меньше нужного (докупки − C): недостающее — лотами у самых крупных срезов (не больше
            # прежнего), иначе потолок урезал бы докупки на целые лоты
            for t in sorted(prev, key=lambda u: (-prev[u], u)):
                short = min(allow, vt) - sum(new.values())
                if short <= _EPS:
                    break
                v = max(new[t] + ceil(short / lot[t] - 1e-9) * lot[t], ceil(mt[t] / lot[t] - 1e-9) * lot[t])
                new[t] = min(v, prev[t])
            for t, v in new.items():
                tr[t] = -v
        for t in over:
            if 0 < -tr.get(t, 0.0) < mt[t] - _EPS:
                sm.add(t)
                tr[t] = 0.0
        for t in [t for t, v in tr.items() if v == 0]:
            del tr[t]
        return (tr, ltr) != old

    ltr: dict[str, float] = {}
    unsettled = False
    for _rnd in range(LIMIT_FLOOR_ROUNDS):                                                                  # 7, 8
        if not one_round(trade, ltr, cut, small):
            break
    else:                                       # кругов не хватило: ещё один круг что-то сдвинул бы — флаг
        unsettled = one_round(dict(trade), dict(ltr), dict(cut), set(small))
        if unsettled and lim_fns:               # докупки групп выше лимита снимаются целиком, затем ещё один круг
            tot = _combine(trade, ltr)
            bk_ = book + sum(tot.values())
            for g in sorted({grp(t) for t, v in trade.items() if v > 0}):
                ms = [m for m in cur if grp(m) == g]
                lg = lim_fns[1](g)
                if lg < 1 and sum(cur[m] + tot.get(m, 0.0) for m in ms) > lg * bk_ + _EPS:
                    for m in ms:
                        if trade.get(m, 0) > 0:
                            cut[m] = cut.get(m, 0.0) + trade.pop(m)
            one_round(trade, ltr, cut, small)
    total = _combine(trade, ltr)
    trade = {t: total[t] for t in sorted(total) if abs(total[t]) > _DIRECTION_EPS}
    after = {t: cur[t] + trade.get(t, 0.0) for t in cur}
    A = sum(after.values())
    above: dict[str, float] = {}
    above_base = "book"
    if lim_fns:
        above, above_base = limits_above(cur, trade, lot, grp, lim_fns[1], P)

    # «ждёт» по видам (§3.1): лимит → правило / решение → слово → коридор; у торгуемых — лоты / мелочь / нет денег /
    # класс на плане
    last = latest_decisions(gate_inputs)
    gap = {k_: 0.0 for k_ in GAP_KINDS + ("over", "over_100")}
    why: dict[str, str] = {}
    wait: dict[str, float] = {}
    over_why: dict[str, str] = {}
    word_list: list[str] = []
    over_word: dict[str, float] = {}
    fund_nv = 0.0
    for t in cur:
        w = tgt[t] - after[t]
        if plan[t] is None and word[t] != "SELL":
            if after[t] > _DIRECTION_EPS:
                gap["over"] += after[t]
            continue
        if w < 0:                       # выше плана; остаток меньше 0,5 ₽ — в сумму без пометки строки (тождество точное)
            gap["over"] += -w
            if w < -_DIRECTION_EPS:
                why[t], wait[t] = "over", w
                if t in over and -w > lot[t] + _DIRECTION_EPS:
                    over_why[t] = "small" if t in small and t not in trade else "class_below_plan"
                elif word[t] in ("KEEP", "BUY") and plan[t] is not None and cur[t] - tgt[t] > c_rub:
                    over_why[t] = "word"
                    over_word[t] = -w
            continue
        if w <= _DIRECTION_EPS:         # недобор меньше 0,5 ₽ — коридор, без пометки строки
            gap["corridor"] += w
            continue
        n_ = notes.get(t) or {}
        codes = [c for c in str(n_.get("reason") or "").split("; ") if c]
        if t in done:                   # отмечено «сделал / заявка» после снапшота — до нового снапшота не торгуется
            r = "marked"
        elif t in ltr or cut.get(t, 0) > _DIRECTION_EPS or (t in above and t not in need):
            r = "limit"
        elif t in need:
            if t in small and trade.get(t, 0) <= 0:
                r = "small"
            else:
                r = "lots" if w < lot[t] + _DIRECTION_EPS or k >= 1 - _EPS else (
                    "unfunded" if C < max(0.0, P - book_as) - _EPS else "class_on_plan")
        elif t in sum_r:
            r = wait_label([sum_r[t]], last.get(t))
        elif n_.get("category") == "blocked" or (codes and not codes[0].startswith(("user_plan", "below_hysteresis"))):
            r = wait_label(codes, last.get(t))
            if r == "no_view" and word[t] in ("BALANCE", "BUY"):
                fund_nv += w
        elif word[t] in ("KEEP", "SELL") and w > max(c_rub, lot[t]):
            r = "word"
            word_list.append(t)
        else:
            r = "corridor"
        gap[r] += w
        why[t], wait[t] = r, w
    open_doubt = []
    for t, v in trade.items():
        d = last.get(t)
        if v > 0 and d and d.get("memo_id") and (d.get("axes") or {}).get("state") not in (None, "ok"):
            open_doubt.append(t)
    sw = sum((pt.get(t) or {}).get("planned_share_pct") or 0 for t in cur if word[t] != "SELL")
    unalloc = (1 - sw / 100) * P
    if unalloc < 0:
        gap["over_100"] = -unalloc
    if sw > 100 + _EPS:
        warnings.append("plan_sum_over_100")
    several = unsettled or (bool(lim_fns) and groups_at_limit(cur, after, grp, lim_fns[1]) >= 2)
    return {"P": P, "base": base, "nav": pb["nav"], "share": pb["share"], "c_rub": c_rub, "corridor_pct": corridor_pct,
            "class_fact_rub": pb["class_fact_rub"], "book": book, "book_as": book_as, "A": A, "C": C, "card": card,
            "cash_rows": rows0, "cash_split": cs, "estimate": estimate, "k": k, "kt": kt, "N": N, "T": T, "X": X,
            "sales": sales, "need": need, "over": over, "trade": trade, "after": after, "tgt": tgt, "cur": cur,
            "plan": plan, "word": word, "word_shown": word_shown, "lot": lot, "by": by, "notes": notes, "sum_r": sum_r,
            "ctx": ctx, "gap": gap, "why": why, "wait": wait, "over_why": over_why, "over_word": over_word,
            "unalloc": unalloc, "fund_target": fund_nv + max(0.0, unalloc), "above": above, "above_base": above_base,
            "limtrim": ltr, "cut": cut, "small": small, "mt": mt, "noprice": noprice, "several": several,
            "open_doubt": open_doubt, "word_list": word_list, "trial": list(word_list), "done": done,
            "marks": bk["marks"], "warnings": warnings, "left": b_ - sum(max(0.0, trade.get(t, 0)) for t in need),
            "fund_in": fi, "Fc": Fc}


def _with_candidates(snapshot: dict[str, Any], cands: list[dict[str, Any]]) -> dict[str, Any]:
    """Снапшот с синтетическими строками первой покупки (доля 0)."""
    if not cands:
        return snapshot
    snapshot = dict(snapshot)
    snapshot["holdings"] = list(snapshot.get("holdings") or []) + cands
    ref_actual = dict(snapshot.get("ref_actual") or {})
    pt0 = dict(ref_actual.get("per_ticker") or {})
    for c in cands:
        pt0[c["ticker"]] = dict(pt0[c["ticker"]], real_share_pct=0.0)
    ref_actual["per_ticker"] = pt0
    snapshot["ref_actual"] = ref_actual
    return snapshot


def _r2(x: float | None) -> float | None:
    """До копейки — как Math.round(x × 100) / 100 в JS-зеркале (половина — вверх)."""
    return None if x is None else floor(x * 100 + 0.5) / 100


def _r4(x: float | None) -> float | None:
    return None if x is None else floor(x * 10000 + 0.5) / 10000


def run_auto(
    snapshot: dict[str, Any],
    gate_inputs: dict[str, Any] | None,
    conditions: dict[str, Any] | None,
    limits_config: dict[str, Any] | None,
    corridor_pct: float = DEFAULT_CORRIDOR_PCT,
    quotes: dict[str, Any] | None = None,
    today: str | None = None,
    ai_mode: str = "on",
    issuer_limits: dict[str, Any] | None = None,
    liquidity: dict[str, Any] | None = None,
    plan_funds: dict[str, Any] | None = None,
    marks: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    class_rows: list[dict[str, Any]] | None = None,
    fund: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """«Сейчас» от плана акций → канонический результат (его же отдаёт JS-зеркало runAuto; поля — plan-book-spec.md
    §4.1). `quotes` (quotes@1) — цена и лот кандидатов первой покупки; `plan_funds` — plan.funds (фонды вне
    балансировки); `marks` {T: status_mark} — отметки «сделал / поставил заявку» (§4.4); `overrides` — ручной режим
    {open {T: w|None}, trim {T: w|None}, selling [T], blocked [T]}; `class_rows` — строки классов карточки «Что
    перевести» (по умолчанию из снапшота). `issuer_limits` / `liquidity` — блоки файла сигналов монитора (лимит суммы
    эмитента и дни выхода закрывают докупку). `fund` — вторая очередь: {mode: cash|fund, ticker, price?, lot?, marks?
    {T: status_mark}} (plan-book-stage2-spec.md). Нет доли класса — GateAwareSizingError(NO_CLASS_PLAN) («не посчитано»)."""
    cands = first_buy_candidates(snapshot, quotes)
    cand_by = {c["ticker"]: c for c in cands}
    snap = _apply_overrides(_with_candidates(snapshot, cands), overrides)
    args = dict(gate_inputs=gate_inputs, conditions=conditions, limits_config=limits_config, corridor_pct=corridor_pct,
                today=today, ai_mode=ai_mode, issuer_limits=issuer_limits, liquidity=liquidity, plan_funds=plan_funds,
                marks=marks, overrides=overrides, class_rows=class_rows, fund=fund, quotes=quotes)
    R = plan_book_pass(snap, **args)
    wb: dict[str, float] = {}
    tr2: dict[str, float] | None = None
    if R["trial"]:      # «слово плана закрывает докупку» (§3.3): пробный проход со словом «привести к плану» (А1)
        s2 = copy.deepcopy(snap)
        for t in R["trial"]:
            s2["ref_actual"]["per_ticker"][t]["user_plan"] = "BALANCE"
        R2 = plan_book_pass(s2, **args)
        wb = {t: R2["trade"].get(t, 0.0) for t in R["trial"]}
        tr2 = R2["trade"]
    return _auto_result(snap, R, wb, cand_by, "manual" if overrides else "auto", tr2)


def cash_tile(R: dict[str, Any], buy: float, sell: float, fp: dict[str, Any] | None = None) -> dict[str, float]:
    """Плитка кеша (§3.4, Б7; ЗЕРКАЛО cashTile; 2.1.0 — с фондом) — все числа из расчёта: кеш сейчас (факт − отмеченные
    сделки акций и фондов) = плановый буфер + уйдёт на докупки «Сейчас» (докупки − продажи этого расчёта) + сделка фонда
    (fund_net_rub) + доля других классов (делёж «Что перевести») + ждёт акций кешем + свободно; свободно < 0 —
    «назначений больше, чем кеша». «Ждёт акций» (stock_wait_rub) — деньги акций, не потраченные «Сейчас» (доля C + обычные
    срезы − докупки; в режиме «фонд» C включает фонд): по видам по очереди до их сумм «ждёт» (сомнение → слово → не
    распределено по бумагам = fund.target_rub → прочее — остаток; stock_wait_short_rub — на сколько суммы видов больше);
    из них в фонде после «Сейчас» (stock_wait_in_fund_rub) — min(фонды списка после сделки, ждёт), кешем — остальное.
    `fp` — результат fund_pass (None — числа до прохода фонда). Нет строки «Кеш» — {}."""
    kesh = next((r for r in R["cash_rows"] if r["name"] == "Кеш"), None)
    if kesh is None:
        return {}
    cash_now = kesh["actual_rub"] - sum(R["done"].values()) - R["fund_in"]["done_sum"]
    buffer = kesh["plan_pct"] / 100 * R["base"]
    net = buy - sell
    other = sum(v for n, v in R["cash_split"]["share"].items() if n != "Акции")
    stock = max(0.0, R["C"] + (sell - R["sales"]) - buy)
    g = R["gap"]
    sp: dict[str, float] = {}
    rest_ = stock
    for k_, v in (("doubt", g["doubt"]), ("word", g["word"]), ("fund", R["fund_target"])):
        sp[k_] = min(max(0.0, v), rest_)
        rest_ -= sp[k_]
    short = max(0.0, max(0.0, g["doubt"]) + max(0.0, g["word"]) + max(0.0, R["fund_target"]) - stock)
    ft = fp["trade"] if fp else 0.0
    in_fund = max(0.0, min(R["fund_in"]["f"] + ft, stock)) if R["fund_in"]["mode"] == "fund" else 0.0
    wait_cash = stock - in_fund
    rest = cash_now - buffer - net - ft - other - wait_cash
    return {"cash_now_rub": cash_now, "now_net_rub": net, "other_classes_rub": other, "stock_wait_rub": stock,
            "stock_wait_doubt_rub": sp["doubt"], "stock_wait_word_rub": sp["word"], "stock_wait_fund_rub": sp["fund"],
            "stock_wait_other_rub": stock - (sp["doubt"] + sp["word"] + sp["fund"]), "stock_wait_short_rub": short,
            "stock_wait_cash_rub": wait_cash, "stock_wait_in_fund_rub": in_fund, "fund_net_rub": ft,
            "free_left_rub": max(0.0, rest),
            "overflow_rub": max(0.0, -rest)}


def _trial_sides(now: dict[str, float], trial: dict[str, float] | None) -> tuple[float, float, dict[str, float]]:
    """Обе стороны пробного прохода (ЗЕРКАЛО trialSides): докупок больше на S, продаж больше на T (по каждой бумаге —
    прирост её покупки и её продажи), бумаги, чья сделка в пробе другая, → (S, T, {T: сделка в пробе})."""
    if trial is None:
        return 0.0, 0.0, {}
    buy = sell = 0.0
    out: dict[str, float] = {}
    for t in sorted(set(now) | set(trial)):
        a, b = now.get(t, 0.0), trial.get(t, 0.0)
        if abs(a - b) <= _DIRECTION_EPS:
            continue
        buy += max(0.0, max(0.0, b) - max(0.0, a))
        sell += max(0.0, max(0.0, -b) - max(0.0, -a))
        out[t] = b
    return buy, sell, out


def _auto_result(snap: dict[str, Any], R: dict[str, Any], wb: dict[str, float], cand_by: dict[str, Any],
                 mode: str, trial: dict[str, float] | None = None) -> dict[str, Any]:
    """Внутренний результат прохода → поля §4.1 (рубли до копейки, доли — 4 знака)."""
    pt = (snap.get("ref_actual") or {}).get("per_ticker") or {}
    ctx = R["ctx"]
    rows: list[dict[str, Any]] = []
    for t in R["cur"]:
        row = pt.get(t) or {}
        h = R["by"].get(t)
        tr = R["trade"].get(t)
        n_ = R["notes"].get(t) or {}
        if t in R["need"] or (tr or 0) > 0:
            cat = "open"
        elif (tr or 0) < 0 or t in R["over"]:
            cat = "rebalancing"
        elif n_.get("category") == "blocked" or t in R["sum_r"]:
            cat = "blocked"
        else:
            cat = "dormant"
        closed: list[str] = []
        stop = None
        if h is not None:
            stop = _auto_stop_condition(t, ctx)
            closed = _merge_stop_reason(_blocking_reasons(h, row, ctx), stop)
        if t in R["sum_r"]:
            closed.append(R["sum_r"][t])
        if str(n_.get("reason") or "").startswith("no_reversal:") and n_.get("category") == "blocked":
            closed.append(n_["reason"])
        if t in R["noprice"] and R["noprice"][t] not in closed:
            closed.append(R["noprice"][t])
        reason = n_.get("reason") or (R["sum_r"].get(t) if t in R["sum_r"] else None)
        unblock = n_.get("unblock_by") if t in R["notes"] else None
        if unblock is None and t in R["sum_r"]:
            unblock = SUM_UNBLOCK
        elif unblock is None and closed and h is not None:
            unblock = (NO_PRICE_UNBLOCK if closed == ["no_price"] else NO_LOT_UNBLOCK if closed == ["no_lot"]
                       else _unblock_by(h, row, ctx, stop))
        lot_rub = R["lot"].get(t) or 0.0
        cand = cand_by.get(t)
        lot_known = (h or {}).get("lot_size") is not None and not (cand and not cand["lot_known"])
        lots = None                                       # лот неизвестен — только сумма; срез (и «продать всё») — вверх
        if tr and lot_rub > 0 and lot_known:
            lots = int(ceil(-tr / lot_rub - 1e-9)) if tr < 0 else int(floor(tr / lot_rub + 1e-9))
        direction = "buy" if (tr or 0) > 0 else "trim" if (tr or 0) < 0 else ("hold" if cat in ("open", "rebalancing") else None)
        plan_rub = R["tgt"][t] if (R["plan"][t] is not None or R["word"][t] == "SELL") else None
        w = R["wait"].get(t)
        rows.append({
            "ticker": t, "category": cat,
            "real_pct": row.get("real_share_pct"), "plan_pct": R["plan"][t], "user_plan": R["word_shown"][t],
            "current_rub": _r2(R["cur"][t]),
            "target_rub": _r2(plan_rub) if cat in ("open", "rebalancing") else None,
            "delta_rub": _r2(tr), "direction": direction, "lots": lots,
            "lot_size": (h or {}).get("lot_size"), "price": (h or {}).get("current_price"),
            "trade_rub": _r2(abs(tr)) if tr else None,
            "reason": reason, "unblock_by": unblock if unblock is None else str(unblock),
            "frozen": bool(closed), "frozen_reason": "; ".join(closed) if closed else None,
            "first_buy": t in cand_by,
            "price_source": cand["price_source"] if cand else None,
            "lot_known": cand["lot_known"] if cand else None,
            "no_reversal": n_.get("no_reversal"),
            "fact_pct": _r4(R["cur"][t] / R["P"] * 100) if R["P"] > 0 else None,
            "plan_rub": _r2(plan_rub), "need_rub": _r2(R["tgt"][t] - R["cur"][t]) if plan_rub is not None else None,
            "wait_rub": _r2(w), "wait_why": R["why"].get(t), "over_why": R["over_why"].get(t),
            # вне коридора: |цель − рубли| больше max(коридор, лот) — признак таблицы «Доли и цели» (страница не считает сама)
            "out_of_corridor": plan_rub is not None and abs(R["tgt"][t] - R["cur"][t]) > max(R["c_rub"], R["lot"].get(t) or 0.0),
            "over_word_rub": _r2(R["over_word"][t]) if t in R["over_word"] else None,
            "open_doubt": t in R["open_doubt"],
            "word_trade_rub": _r2(wb[t]) if t in wb else None,
            "above_limit_pct": _r4(R["above"][t]) if t in R["above"] else None,
            "limit_trim_rub": _r2(R["limtrim"][t]) if t in R["limtrim"] else None,
            "status_mark": R["marks"].get(t),
        })
    rows.sort(key=lambda x: x["ticker"])
    buy = sum(v for v in R["trade"].values() if v > 0)
    sell = -sum(v for v in R["trade"].values() if v < 0)
    gap = {k_: _r2(v) for k_, v in R["gap"].items()}
    gap["unalloc"] = _r2(max(0.0, R["unalloc"]))
    gap["total"] = _r2(R["P"] - R["A"])
    kesh = next((r for r in R["cash_rows"] if r["name"] == "Кеш"), None)
    warnings = list(R["warnings"])
    if R["share"] == 0:
        warnings.insert(0, CLASS_PLAN_ZERO)
    if R["estimate"]:
        warnings.append("cash_estimate")
    fi = R["fund_in"]
    if R["done"] or fi["done"]:
        warnings.append("done_after_snapshot")
    if R["several"]:
        warnings.append("limits_several")
    warnings.extend(fi["warnings"])
    t_buy, t_sell, t_rows = _trial_sides(R["trade"], trial)
    tile0 = cash_tile(R, buy, sell)
    fp = fund_pass(R, tile0.get("stock_wait_rub", 0.0), tile0.get("stock_wait_fund_rub", 0.0))
    fund = cash_tile(R, buy, sell, fp)
    with_funds = R["A"] + fi["f_all"] + fp["trade"]
    short = R["P"] - with_funds
    sel = fi["ticker"]
    sel_tr = next((x for x in fp["trades"] if x["ticker"] == sel), None)
    f_buy = sum(x["rub"] for x in fp["trades"] if x["rub"] > 0)
    f_sell = -sum(x["rub"] for x in fp["trades"] if x["rub"] < 0)
    return {
        "mode": mode, "as_of": snap.get("as_of_date"), "engine_version": ENGINE_VERSION,
        "corridor_pct": R["corridor_pct"],
        "nav_excl_iis": R["nav"], "base_rub_portfolio": _r2(R["base"]), "class_plan_rub": _r2(R["P"]),
        "class_fact_rub": R["class_fact_rub"], "class_after_rub": _r2(R["A"]),
        "buy_rub": _r2(buy), "sell_rub": _r2(sell),
        # с фондами класса «Акции» (2.1.0): факт класса = книга + фонды; купить / продать = акции + сделка фонда
        "class_fact_with_funds_rub": _r2(R["book"] + fi["f_all"]),
        "buy_total_rub": _r2(buy + f_buy), "sell_total_rub": _r2(sell + f_sell),
        # класс после «Сейчас» с фондами класса «Акции»; недобор = P − он; вне коридора — недобор > corridor_pct % плана акций
        "class_after_with_funds_rub": _r2(with_funds),
        "class_after_pct_base": _r4(with_funds / R["base"] * 100) if R["base"] else None,
        "class_short_rub": _r2(short), "class_short_pct_plan": _r4(short / R["P"] * 100) if R["P"] > 0 else None,
        "class_short_out": R["P"] > 0 and short / R["P"] * 100 > R["corridor_pct"],
        "gap": gap,
        "funding": dict({"cash_fact_rub": _r2(kesh["actual_rub"]) if kesh else None,
                         "cash_plan_rub": _r2(kesh["plan_pct"] / 100 * R["base"]) if kesh else None,
                         "free_rub": _r2(R["cash_split"]["free"]), "share_rub": _r2(R["C"]),
                         "card_promise_rub": _r2(R["card"]), "sales_rub": _r2(R["sales"]), "need_rub": _r2(R["N"]),
                         "k": _r4(R["k"]), "kt": _r4(R["kt"]), "estimate": R["estimate"],
                         "done_rub": _r2(sum(R["done"].values()))}, **{k_: _r2(v) for k_, v in fund.items()}),
        "limits": {"above": {t: _r4(v) for t, v in sorted(R["above"].items())},
                   "trims": {t: _r2(v) for t, v in sorted(R["limtrim"].items())}, "several": R["several"],
                   "base": R["above_base"]},
        "fund": {"target_rub": _r2(R["fund_target"]), "ticker": sel, "ticker_source": fi["ticker_source"], "mode": fi["mode"], "held_rub": _r2(fi["f"]),
                 "money_rub": _r2(R["Fc"]), "keep_rub": _r2(fp["t_keep"]), "buy_cap_rub": _r2(fp["t_buy"]),
                 "must_sell_rub": _r2(fp["must"]), "trade_rub": _r2(fp["trade"]),
                 "lots": sel_tr["lots"] if sel_tr else None, "price": fi["price"].get(sel) if sel else None,
                 "after_rub": _r2(fi["f"] + fp["trade"]), "why": fp["why"], "other_rub": _r2(fi["other"]),
                 "why_over": fp["why_over"], "need_part_rub": _r2(fp["need_part"]), "over_part_rub": _r2(fp["over_part"]),
                 "trades": [{"ticker": x["ticker"], "rub": _r2(x["rub"]), "lots": x["lots"], "price": x["price"]}
                            for x in fp["trades"]],
                 "held_by": {t: _r2(v) for t, v in sorted(fi["held"].items())},
                 "marks": {t: v for t, v in sorted(fi["marks"].items())}},
        "word_blocks": {"n": len(wb), "buy_rub": _r2(t_buy), "sell_rub": _r2(t_sell),
                        "trial": {t: _r2(v) for t, v in t_rows.items()}, "wait_word_rub": _r2(R["gap"]["word"]),
                        "over_n": len(R["over_word"]), "over_rub": _r2(sum(R["over_word"].values()))},
        "warnings": warnings,
        "rows": rows,
    }


# ─────────────────── ряд «состояние правил» hub-notify — заморожен (plan-book-spec.md §4.2) ───────────────────

def rules_view_v1(
    snapshot: dict[str, Any],
    gate_inputs: dict[str, Any] | None,
    conditions: dict[str, Any] | None,
    limits_config: dict[str, Any] | None,
    quotes: dict[str, Any] | None = None,
    today: str | None = None,
    ai_mode: str = "on",
    issuer_limits: dict[str, Any] | None = None,
    liquidity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Прежняя классификация «Сейчас» (движок 1.14.2, авто-режим целиком) для ряда «состояние правил»: доли и коридор
    1 % от КНИГИ, лимит на эмитента от книги (нарушение закрывает докупку), база T* = F / (1 − S) с пределом плана класса
    и горизонтом известных дат, отсев Д5(а) и каскад за один расчёт (§10.6 п.1 прежней спеки: доли после идеального
    исполнения → переклассификация, пока набор торгуемых не перестанет меняться; итог — от книги сейчас с набором каскада,
    иначе первый проход). Настройку коридора не читает. Набор фактов разбора от неё не меняется (сторож —
    tools/tests/test_rules_view_v1.py: эталон снят запуском прежнего кода). → {engine_version, rows [{ticker, category,
    frozen, reason, frozen_reason, unblock_by}]}; нет плановой доли класса («Планы») или тикер двумя строками —
    GateAwareSizingError, как прежде."""
    snapshot = _with_candidates(snapshot, first_buy_candidates(snapshot, quotes))
    gctx = GateContext(snapshot, gate_inputs, conditions, today, ai_mode, liquidity)
    holdings_now = active_stock_holdings(snapshot)

    def movers(rr: dict[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        c = rr["cls"]
        return tuple(sorted(x["ticker"] for x in c["open"])), tuple(sorted(x["ticker"] for x in c["rebalancing"]))

    args = (snapshot, gate_inputs, conditions, limits_config, today, ai_mode, gctx, issuer_limits, liquidity)
    limit = len(holdings_now) + 1
    sticky_open: dict[str, float] = {}
    sticky_trim: dict[str, float] = {}
    shares = None
    first = None
    prev_key = None
    seen: set = set()
    converged = False
    iterations = 0
    r = None
    while iterations < limit:
        iterations += 1
        r = _v1_pass(*args, shares, sticky_open, sticky_trim)
        if first is None:
            first = r
        key = movers(r)
        if key == prev_key or (prev_key is None and r["base"] is None):
            converged = True
            break
        if key in seen or r["base"] is None:
            break
        seen.add(key)
        prev_key = key
        sticky_open = {x["ticker"]: x["weight_pct"] for x in r["cls"]["open"]}
        sticky_trim = {x["ticker"]: x["weight_pct"] for x in r["cls"]["rebalancing"]}
        post: dict[str, float] = {}
        for cat in ("open", "rebalancing", "blocked", "dormant", "selling"):
            for x in r["cls"].get(cat, []):
                cur = x["current_rub"]
                tg = r["targets"].get(x["ticker"]) if cat in ("open", "rebalancing") else None
                d = _v1_direction(cat, (tg - cur) if tg is not None else None)
                post[x["ticker"]] = tg if d in ("buy", "trim") else cur
        book = sum(post.values())
        if book <= 0:
            break
        shares = {t: round(v / book * 100, 4) for t, v in post.items()}
    if converged and iterations > 2:
        c = r["cls"]
        r = _v1_pass(*args, None, {x["ticker"]: x["weight_pct"] for x in c["open"]},
                     {x["ticker"]: x["weight_pct"] for x in c["rebalancing"]})
    elif not converged or iterations <= 2:
        r = first
    per_ticker = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    cls, notes = r["cls"], r["notes"]
    hold_by = {h["ticker"]: h for h in holdings_now}

    def frozen_reason(item: dict[str, Any], cat: str, pt_row: dict[str, Any]) -> str | None:
        if not (cat == "blocked" or (cat == "dormant" and "base_weight_pct" not in item)):
            return None
        t = item["ticker"]
        if t in notes and notes[t].get("reason"):
            return notes[t]["reason"]
        if item.get("reason"):
            return item["reason"]
        hd = hold_by.get(t)
        if hd is None:
            return None
        rs = _merge_stop_reason(_blocking_reasons(hd, pt_row, gctx), _auto_stop_condition(t, gctx))
        return "; ".join(rs) if rs else None

    rows = []
    for cat in ("open", "rebalancing", "blocked", "dormant"):
        for item in cls[cat]:
            t = item["ticker"]
            n = notes.get(t) or {}
            rows.append({
                "ticker": t, "category": cat,
                "frozen": cat == "blocked" or (cat == "dormant" and "base_weight_pct" not in item),
                "reason": (n["reason"] if t in notes else item.get("reason")),
                "frozen_reason": frozen_reason(item, cat, per_ticker.get(t) or {}),
                "unblock_by": (n["unblock_by"] if t in notes
                               else str(item["unblock_by"]) if item.get("unblock_by") is not None else None),
            })
    rows.sort(key=lambda x: x["ticker"])
    return {"engine_version": ENGINE_VERSION, "rows": rows}


V1_HORIZON_DAYS = int(codelists.defaults()["known_dates_horizon_days"])


def _v1_direction(category: str, delta_rub: float | None) -> str | None:
    """Направление прежнего прохода: buy / trim (только Rebalancing) / hold / None."""
    if delta_rub is None:
        return None
    if delta_rub > _DIRECTION_EPS:
        return "buy"
    if delta_rub < -_DIRECTION_EPS and category == "rebalancing":
        return "trim"
    return "hold"


def _v1_cond_lift(c: dict[str, Any], price: float | None) -> tuple[str, bool] | None:
    """Известная дата снятия условия (прежний _cond_lift, горизонт известных дат)."""
    if c.get("status") != cm.PENDING:
        return None
    t = c.get("trigger") or {}
    tt, v = t.get("type"), t.get("value")
    if tt == "date" and v:
        return str(v)[:10], False
    nb = c.get("not_before")
    if tt in ("price_above", "price_below") and nb and v is not None and price:
        if (tt == "price_above" and price >= float(v)) or (tt == "price_below" and price <= float(v)):
            return str(nb)[:10], True
    return None


def _v1_known_open_date(h: dict[str, Any], row: dict[str, Any], ctx: GateContext) -> tuple[str, bool] | None:
    """Прежний _known_open_date: блокировка докупки снимается в известную дату d ≤ today + горизонт и на d гейт открыт."""
    g = ctx.card(h["ticker"])["gate"]
    price = h.get("current_price")
    dates: list[str] = []
    for r in _blocking_reasons(h, row, ctx):
        if r.startswith("ipo_gate:") and g["ipo_pause_until"]:
            dates.append(str(g["ipo_pause_until"]))
        elif r.startswith("add_cooldown:") and g["add_cooldown_until"]:
            dates.append(str(g["add_cooldown_until"]))
        else:
            return None

    def blocking_conds(day: str) -> list[dict[str, Any]]:
        # закрывают докупку на day: «пока ждём» наблюдать и строже при любом исходе — как _auto_stop_condition
        return [c for c in ctx.cond_rows(h["ticker"]) if _cond_active_on(c, day) and cond_hold_rank(c) is not None]

    cond_price = False
    for c in blocking_conds(ctx.today):
        lift = _v1_cond_lift(c, price)
        if lift is None:
            return None
        dates.append(lift[0])
        cond_price = cond_price or lift[1]
    if not dates:
        return None
    d = max(dates)
    if not (ctx.today < d <= lw.add_days(ctx.today, V1_HORIZON_DAYS)):
        return None
    if ctx.card_on(h["ticker"], d)["gate"]["reasons"]:
        return None
    for c in blocking_conds(d):
        lift = _v1_cond_lift(c, price)
        if lift is None or lift[0] > d:
            return None
        cond_price = cond_price or lift[1]
    return d, cond_price


def _v1_flags(snapshot: dict[str, Any], ctx: GateContext,
              shares: dict[str, float] | None) -> tuple[dict, dict, dict, dict]:
    """Прежний auto_cycle_flags: общий auto_cycle_flags (доли — снапшота или после исполнения прохода, коридор 1 %
    книги, все счета) + горизонт известных дат у закрытых бумаг ниже плана вне коридора и прежняя запись
    below_hysteresis (без округления половины вверх)."""
    if shares is not None:
        snapshot = dict(snapshot)
        ref_actual = dict(snapshot.get("ref_actual") or {})
        ref_actual["per_ticker"] = {t: (dict(r, real_share_pct=shares[t]) if isinstance(r, dict) and t in shares
                                       and r.get("real_share_pct") is not None else r)
                                   for t, r in (ref_actual.get("per_ticker") or {}).items()}
        snapshot["ref_actual"] = ref_actual
    open_w, trim_w, notes, hold_w = auto_cycle_flags(snapshot, None, None, RULES_VIEW_CORRIDOR_PP, ctx.today, ctx=ctx)
    per_ticker = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    for h in active_stock_holdings(snapshot):
        t = h["ticker"]
        n = notes.get(t)
        row = per_ticker.get(t) or {}
        real, plan = row.get("real_share_pct"), row.get("planned_share_pct")
        if n is None or real is None or plan is None or _plan_word(row) in AUTO_SELL_PLANS:
            continue
        gap = float(real) - float(plan)
        if str(n.get("reason") or "").startswith("below_hysteresis:"):
            n["reason"] = f"below_hysteresis:{-gap:.2f}pp"
        elif n.get("category") == "blocked" and gap < 0 and -gap > RULES_VIEW_CORRIDOR_PP \
                and _plan_word(row) not in NO_BUY_DORMANT_PLANS and "no_reversal" not in n:
            ko = _v1_known_open_date(h, row, ctx)
            if ko is not None:
                n.update(opens_on=ko[0], if_price_holds=ko[1], horizon_weight=float(plan))
    return open_w, trim_w, notes, hold_w


def _v1_sizing(cls: dict[str, list[dict[str, Any]]], class_plan: float, horizon: dict[str, float]) -> tuple[float | None, dict[str, float]]:
    """Прежний compute_sizing (только база и цели): T* = F / (1 − S) с пределом плана класса; горизонт известных дат —
    база срезов как будто бумаги, открывающиеся в горизонте, уже открыты. Почти вырожденная база — (None, {})."""
    blocked_sum = sum(x["current_rub"] for x in cls["blocked"])
    dormant_sum = sum(x["current_rub"] for x in cls["dormant"])
    weights = {x["ticker"]: (x["weight_pct"] or 0.0) / 100.0 for x in cls["open"] + cls["rebalancing"]}

    def solve(w: dict[str, float], blocked: float) -> dict[str, Any]:
        try:
            return compute_fixed_point_target(blocked_sum=blocked, dormant_sum=dormant_sum, open_weights=w,
                                              extra_cash_from_sales=0.0, t_full=class_plan, full_plan_without_gates=False)
        except ValueError as exc:
            raise GateAwareSizingError(str(exc))

    def base_of(rr: dict[str, Any]) -> float | None:
        if rr["near_degenerate"]:
            return None
        return class_plan if rr["degenerate"] else rr["T_star"]

    r = solve(weights, blocked_sum)
    base = base_of(r)
    horizon = {t: w for t, w in horizon.items() if any(x["ticker"] == t for x in cls["blocked"])}
    base_trim = None
    if horizon and base is not None and cls["rebalancing"]:
        hw = dict(weights)
        hw.update({t: float(w) / 100.0 for t, w in horizon.items()})
        hb = blocked_sum - sum(x["current_rub"] for x in cls["blocked"] if x["ticker"] in horizon)
        try:
            rh = solve(hw, hb)
        except GateAwareSizingError:
            rh = None
        if rh is not None and not rh["near_degenerate"]:
            base_trim = base_of(rh)
    targets: dict[str, float] = {}
    if base is not None:
        reb = {x["ticker"] for x in cls["rebalancing"]}
        for t, w in weights.items():
            targets[t] = w * (base_trim if (base_trim is not None and t in reb) else base)
    return base, targets


def _v1_pass(snapshot: dict[str, Any], gate_inputs: dict[str, Any] | None, conditions: dict[str, Any] | None,
             limits_config: dict[str, Any] | None, today: str | None, ai_mode: str, ctx: GateContext,
             issuer_limits: dict[str, Any] | None, liquidity: dict[str, Any] | None, shares: dict[str, float] | None,
             sticky_open: dict[str, float], sticky_trim: dict[str, float]) -> dict[str, Any]:
    """Один проход прежнего авто-режима (_auto_pass 1.14.2): слова и блокировки (доли — снапшота или после исполнения),
    бумаги каскада (sticky), классификация с лимитом эмитента от книги, база и цели; отсев Д5(а) до неподвижности."""
    open_w, trim_w, notes, hold_w = _v1_flags(snapshot, ctx, shares)
    for t, w in sticky_trim.items():
        trim_w[t] = w
        open_w.pop(t, None)
        notes.pop(t, None)
        hold_w.pop(t, None)
    for t, w in sticky_open.items():
        if t not in trim_w:
            open_w[t] = w
            notes.pop(t, None)
            hold_w.pop(t, None)
    if shares is not None:
        snapshot = dict(snapshot)
        ref_actual = dict(snapshot.get("ref_actual") or {})
        ref_actual["per_ticker"] = {t: (dict(r, real_share_pct=shares[t]) if isinstance(r, dict) and t in shares
                                       and r.get("real_share_pct") is not None else r)
                                   for t, r in (ref_actual.get("per_ticker") or {}).items()}
        snapshot["ref_actual"] = ref_actual
    blocked_by_cond = sorted(t for t, n in notes.items() if n["category"] == "blocked")
    horizon = {t: n["horizon_weight"] for t, n in notes.items() if n.get("opens_on")}
    _nav, class_row, holdings = _check_class_inputs(snapshot)
    class_plan = float(class_row["Планы"])
    per_ticker = (snapshot.get("ref_actual") or {}).get("per_ticker") or {}
    conc: dict[str, str] = {}
    forced: set[str] = set()
    if limits_config is not None:
        try:
            cr = compute_concentration(snapshot, limits_config, sector_enabled=False, today=snapshot.get("as_of_date"))
        except ConcentrationLimitsError:
            cr = None
        for g, row in ((cr or {}).get("concentration") or {}).get("by_issuer", {}).items():
            if row["breach"]:
                for t in row["tickers"]:
                    conc[t] = f"concentration_breach:{g}"
                    forced.add(t)
    for t, why in issuer_sum_reasons(holdings, issuer_limits, (limits_config or {}).get("issuer_groups")).items():
        conc.setdefault(t, why)
    hold_by = {h["ticker"]: h for h in holdings}
    # прежний _parse_open_arg: веса через repr и обратно
    o_w = {t: float(repr(w)) for t, w in open_w.items()}
    t_w = {t: float(repr(w)) for t, w in trim_w.items()}
    while True:
        cls, _w = classify_stocks(holdings, per_ticker, GateContext(snapshot, gate_inputs, conditions, today, ai_mode,
                                                                     liquidity),
                                  dict(o_w), [], blocked_by_cond, dict(t_w), concentration_reason_by_ticker=conc,
                                  hold_weights=hold_w)
        base, targets = _v1_sizing(cls, class_plan, {t: w for t, w in horizon.items() if t not in forced})
        if base is not None:
            for x in cls["rebalancing"]:
                if x["ticker"] in forced and targets.get(x["ticker"]) is not None \
                        and targets[x["ticker"]] > x["current_rub"] + _DIRECTION_EPS:
                    targets[x["ticker"]] = x["current_rub"]
        drop = [x["ticker"] for x in cls["open"]
                if base is not None and targets.get(x["ticker"]) is not None
                and targets[x["ticker"]] - x["current_rub"] < -_DIRECTION_EPS]
        drop_t = [x["ticker"] for x in cls["rebalancing"]
                  if base is not None and targets.get(x["ticker"]) is not None
                  and targets[x["ticker"]] - x["current_rub"] > _DIRECTION_EPS
                  and _v1_buy_closed(hold_by[x["ticker"]], per_ticker.get(x["ticker"]) or {}, ctx, conc)]
        if not drop and not drop_t:
            return {"cls": cls, "notes": notes, "base": base, "targets": targets}
        for t in drop:
            o_w.pop(t, None)
        for t in drop_t:
            t_w.pop(t, None)


def _v1_buy_closed(h: dict[str, Any], row: dict[str, Any], ctx: GateContext, conc: dict[str, str]) -> bool:
    """Докупка закрыта (прежний _buy_closed): блокировка, условие, лимит эмитента, слово плана, неразворот докупки."""
    if _blocking_reasons(h, row, ctx) or _auto_stop_condition(h["ticker"], ctx) or conc.get(h["ticker"]):
        return True
    if _plan_word(row) in EXPLICIT_NO_BUY_PLANS:
        return True
    return _no_reversal(h["ticker"], "buy", ctx) is not None


# ─────────────────────────── CLI ───────────────────────────

def _plan_near(snapshot_path: str) -> dict[str, Any] | None:
    """Portfolio/plan.json рядом со снапшотом (Portfolio/snapshots/…) — доли классов, фонды вне балансировки и отметки status_mark;
    нет файла — None."""
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(snapshot_path))), "plan.json")
        with open(p, encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def plan_marks(plan_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Отметки «сделал / поставил заявку» плана: stocks.<T>.status_mark → {T: отметка}."""
    stocks = (plan_doc or {}).get("stocks") if isinstance(plan_doc, dict) else None
    return {t: v["status_mark"] for t, v in (stocks or {}).items()
            if isinstance(v, dict) and isinstance(v.get("status_mark"), dict)}


def plan_fund_marks(plan_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Отметки «сделал / поставил заявку» фондов плана: funds.<T>.status_mark → {T: отметка} (вторая очередь)."""
    funds = (plan_doc or {}).get("funds") if isinstance(plan_doc, dict) else None
    return {t: v["status_mark"] for t, v in (funds or {}).items()
            if isinstance(v, dict) and isinstance(v.get("status_mark"), dict)}


def parse_corridor(v: Any) -> float:
    """Коридор «Сейчас», % плана акций: число в границах 0,25–3 (настройка now.corridor_pct) — иначе ошибка."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise GateAwareSizingError(f"коридор {v!r} — не число")
    if not (CORRIDOR_MIN_PCT <= x <= CORRIDOR_MAX_PCT):
        raise GateAwareSizingError(f"коридор {x} вне границ {CORRIDOR_MIN_PCT}–{CORRIDOR_MAX_PCT} % плана акций")
    return x


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="«Сейчас» для акций от плана акций (plan-book-spec.md).")
    ap.add_argument("--snapshot", required=True, help="Путь к portfolio-<date>.json")
    ap.add_argument("--decisions", metavar="DIR", help="Папка решений Portfolio/decisions (decision@1) — гейт модулем (б)")
    ap.add_argument("--security-attrs", metavar="FILE",
                    help="Справочник бумаг Portfolio/security-attrs.json (security-attrs@1) — IPO-пауза")
    ap.add_argument("--reviews", metavar="FILE", action="append",
                    help="YAML обзора акций недели (weekly-review-stock-*.yaml); можно несколько — строки бумаг для "
                         "модуля (б): флаг gate_review_required обзора новее решения даёт review_needed")
    ap.add_argument("--conditions", metavar="FILE", help="Определения условий Portfolio/conditions.yaml (conditions@2)")
    ap.add_argument("--conditions-state", metavar="FILE",
                    help="Состояние условий Portfolio/conditions-state.json (conditions-state@1); без него — событий нет")
    ap.add_argument("--today", metavar="YYYY-MM-DD",
                    help="Дата гейта и условий (сроки решений, паузы, окна условий); по умолчанию as_of_date снапшота")
    ap.add_argument("--ai-mode", choices=("on", "off"), default="on",
                    help="Режим сайта (по умолчанию on). off блокирует теми же статусами, что on, но решение владельца "
                         "снимает блок как любое (правило 9а при off не действует)")
    ap.add_argument("--corridor-pct", "--hysteresis-pp", dest="corridor_pct", default=None,
                    help=f"Коридор «Сейчас», %% плана акций (0,25–3); по умолчанию — настройка now.corridor_pct "
                         f"(_hub/settings.json, читает советник), без неё — кодлист ({DEFAULT_CORRIDOR_PCT:g})")
    ap.add_argument("--wait-in", dest="wait_in", choices=("cash", "fund"), default=None,
                    help="Где ждут деньги акций «нет мнения» и доли без бумаг (настройка now.wait_in, читает советник): "
                         "cash — кешем (по умолчанию, кодлист defaults.now_wait_in), fund — в индексном фонде (--fund-ticker "
                         "или авто)")
    ap.add_argument("--fund-ticker", dest="fund_ticker", default=None,
                    help="Индексный фонд акций из кодлиста equity_index_funds (настройка now.fund_ticker; необязателен). "
                         "Без него — авто: купленный фонд списка (крупнейший), если ни одного — кодлист "
                         "defaults.now_fund_default; фонд не из списка или класс в плане не «Акции» — расчёт кешем с "
                         "предупреждением")
    ap.add_argument("--plan", metavar="FILE",
                    help="План сайта Portfolio/plan.json — доли классов, фонды вне балансировки и отметки status_mark; по умолчанию "
                         "plan.json рядом с папкой снапшотов")
    ap.add_argument("--open", help="TICKER[=weight_pct][,...] — ручной режим: докупка разрешена (закрытие снято, кроме "
                                   "лимита суммы эмитента), доля — явная или плановая")
    ap.add_argument("--selling", help="TICKER[,...] — ручной режим: продать всю позицию")
    ap.add_argument("--trim", help="TICKER[=weight_pct][,...] — ручной режим: «привести к плану» (срез вне коридора) до "
                                   "явной или плановой доли")
    ap.add_argument("--blocked", help="TICKER[,...] — ручной режим: докупка закрыта")
    ap.add_argument("--concentration-limits", metavar="FILE",
                    help="Конфиг лимитов концентрации (лимит на эмитента от книги после сделок); по умолчанию "
                         f"{_DEFAULT_CONCENTRATION_LIMITS_PATH!r}. Отказ загрузки — расчёт без лимита с warning'ом "
                         "concentration_check_unavailable")
    ap.add_argument("--issuer-limits", metavar="FILE",
                    help="Лимиты на эмитента от всего портфеля: Portfolio/monitor/signals.json (поле limits, считает сайт) — "
                         "превышение суммы «акции + облигации» закрывает докупку акций эмитента")
    ap.add_argument("--liquidity", metavar="FILE",
                    help="Дни выхода из позиции: Portfolio/monitor/signals.json (поле portfolio.liquidity, считает сайт) — "
                         "бумага с block_buy не докупается; срез и продажу не трогает")
    ap.add_argument("--quotes", help="quotes@1 (moex_quotes.py --emit quotes@1): живые цены поверх снапшота до расчёта "
                                     "(apply_quotes), цена и лот первой покупки")
    ap.add_argument("--json", action="store_true", help="Только JSON-результат")
    ap.add_argument("--text", action="store_true", help="Только текстовый блок отчёта")
    ap.add_argument("--lint-draft", metavar="FILE", help="Режим линта черновика ответа (запрещённая нотация, сумма докупки "
                                                         "акции без строки «План акций»); числа сделок — lint_numbers.py")
    ap.add_argument("--auto", action="store_true",
                    help="Автоматический режим (колонка «Сейчас» вьюера): --open/--trim/--selling/--blocked "
                         "игнорируются; печатает компактный JSON (зеркало — tools/assets/rebalance-engine.js)")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)

    try:
        snapshot = load_snapshot(args.snapshot)
    except GateAwareSizingError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    if args.lint_draft:
        try:
            with open(args.lint_draft, encoding="utf-8") as f:
                draft_text = f.read()
        except OSError as exc:
            print(f"Ошибка: не удалось прочитать черновик {args.lint_draft!r}: {exc}", file=sys.stderr)
            return 2
        violations = lint_draft(draft_text, all_stock_tickers(snapshot))
        if not violations:
            print("Линт чист.")
            return 0
        for line_no, message in violations:
            print(f"{line_no}: {message}")
        return 1

    try:
        corridor = DEFAULT_CORRIDOR_PCT if args.corridor_pct is None else parse_corridor(args.corridor_pct)
        if args.plan:
            try:
                with open(args.plan, encoding="utf-8") as f:
                    plan_doc = json.load(f)
            except (OSError, ValueError) as exc:
                raise GateAwareSizingError(f"Не удалось прочитать план {args.plan!r}: {exc}")
        else:
            plan_doc = _plan_near(args.snapshot)
        plan_funds = (plan_doc or {}).get("funds") if isinstance((plan_doc or {}).get("funds"), dict) else None
        snapshot = site_plan.apply(snapshot, plan_doc)   # все плановые доли и слова — из плана сайта, как у вьюера (до котировок)
        live = None
        if args.quotes:
            try:
                with open(args.quotes, encoding="utf-8") as f:
                    live = json.load(f) or {}
            except (OSError, ValueError) as exc:
                raise GateAwareSizingError(f"не удалось прочитать котировки {args.quotes!r}: {exc}")
            if live.get("schema") != "quotes@1":
                raise GateAwareSizingError(f"{args.quotes!r} — не quotes@1 (нужен moex_quotes.py --emit quotes@1)")
            snapshot = apply_quotes(snapshot, live, plan_funds)
        gate_inputs, _gr_warnings = load_gate_inputs(args.decisions, args.security_attrs, args.reviews)
        if gate_inputs is not None:
            gate_inputs.update(load_trade_inputs(args.snapshot, snapshot.get("as_of_date")))
        conditions, _cond_warnings = load_conditions_inputs(args.conditions, args.conditions_state)
        limits_config = None
        limits_path = args.concentration_limits or _DEFAULT_CONCENTRATION_LIMITS_PATH
        extra_warnings: list[str] = []
        try:
            limits_config = load_limits_config(limits_path)
        except ConcentrationLimitsError as exc:
            extra_warnings.append(f"concentration_check_unavailable:{exc}")
        try:
            issuer_limits = load_issuer_limits(args.issuer_limits) if args.issuer_limits else None
            liquidity = load_liquidity(args.liquidity) if args.liquidity else None
        except ConcentrationLimitsError as exc:
            raise GateAwareSizingError(str(exc)) from exc
        overrides = None
        if not args.auto and (args.open or args.trim or args.selling or args.blocked):
            overrides = {"open": _parse_open_arg(args.open), "trim": _parse_open_arg(args.trim),
                         "selling": _parse_manual_list(args.selling), "blocked": _parse_manual_list(args.blocked)}
        wait_in = args.wait_in or codelists.defaults().get("now_wait_in") or "cash"
        fund_opt = {"mode": wait_in, "ticker": args.fund_ticker, "marks": plan_fund_marks(plan_doc)}
        result = run_auto(snapshot, gate_inputs, conditions, limits_config, corridor, quotes=live, today=args.today,
                          ai_mode=args.ai_mode, issuer_limits=issuer_limits, liquidity=liquidity, plan_funds=plan_funds,
                          marks=plan_marks(plan_doc), overrides=overrides, fund=fund_opt)
        result["warnings"] = result["warnings"] + extra_warnings + _gr_warnings + _cond_warnings
    except GateAwareSizingError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    if args.auto:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    show_json = args.json or not (args.json or args.text)
    show_text = args.text or not (args.json or args.text)
    if show_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    if show_json and show_text:
        print()
    if show_text:
        print(build_report_block(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
