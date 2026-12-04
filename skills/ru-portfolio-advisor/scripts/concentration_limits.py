#!/usr/bin/env python3
"""
concentration_limits.py

Проверка лимитов концентрации акционной книги — по эмитенту (с группировкой
привилегированных/обыкновенных акций и именованными исключениями из конфига) и,
опционально, по сектору. Лимит «акции + облигации одного эмитента» от всего портфеля
(issuer_limits конфига) считает сайт; `issuer_sum_reasons` переводит его превышение в
запрет докупки акций эмитента. Постановка — `docs/investment/spec-gate-aware-sizing-trim-fix.md`
§9 (задача C). Конфиг значений — `references/concentration-limits.yaml`.

Отчёт `compute_concentration` меряет фактическую акционную книгу L2_cur (какой риск несётся СЕГОДНЯ). Расчёт
«Сейчас» (`gate_aware_sizing.py`, plan-book-spec.md §1) берёт отсюда лимит на эмитента другой формой — от книги
ПОСЛЕ сделок расчёта: докупка урезается одной формулой (`limit_buy_room`), группа выше «лимит + 1 % книги» режется до
лимита у слов «привести к плану» / «продать» (`limit_trims`), лимит проверяется ещё раз последним шагом (`limit_last`).

Проводка в `gate_aware_sizing.py` (§9/§11 «Волна 3» спеки) завершена: этот модуль
больше НЕ держит собственную копию фильтра активных holdings. `active_stock_holdings`
ниже делегирует `gate_aware_sizing.active_stock_holdings` — единственный источник
(книга акций у обоих модулей обязана совпадать буквально, не только по тесту-
регрессии). Импорт — ЛЕНИВЫЙ (внутри функции, не на верхнем уровне модуля): у пары
файлов циклическая зависимость (`gate_aware_sizing.py` импортирует этот модуль на
верхнем уровне ради `compute_concentration`/`load_limits_config`), и обратный импорт
на верхнем уровне здесь дал бы `ImportError` при том порядке первого импорта, где
`gate_aware_sizing.py` загружается раньше. При любом порядке первого импорта отложенный
`import` внутри функции срабатывает уже на полностью загруженном модуле —
см. `TestSingleSourceActiveStockHoldings` в тестах и отчёт по правке волны 3.

CLI:
    python3 concentration_limits.py \\
        --snapshot <путь к portfolio-<date>.json> \\
        --limits <путь к references/concentration-limits.yaml> \\
        [--sector] \\
        [--json]

Exit codes: 0 — успех; 2 — ошибка входа (снапшот/конфиг/данные), сообщение без
traceback.

Требует PyYAML для чтения конфига лимитов (`--limits`); без него скрипт
завершается exit 2 с понятным сообщением (в отличие от gate_aware_sizing.py,
где YAML опционален, здесь конфиг лимитов — обязательный вход, деградации нет).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import date
from typing import Any

# ─────────────────────────── константы ───────────────────────────

_REQUIRED_EXCEPTION_FIELDS = ("issuer", "limit_pct", "basis", "review_date")
ISSUER_RATING_CLASSES = ("AAA", "AA", "A", "low")   # классы потолка лимита на эмитента (issuer_limits)


class ConcentrationLimitsError(Exception):
    """Понятная ошибка входа/конфига/данных — CLI ловит и завершается exit 2 без traceback."""


# ─────────────────────────── загрузка снапшота ───────────────────────────

def load_snapshot(path: str) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        raise ConcentrationLimitsError(f"Снапшот не найден: {path!r}")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConcentrationLimitsError(f"Не удалось прочитать/распарсить снапшот {path!r}: {exc}")


def active_stock_holdings(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """holdings[] c asset_type == 'stock', за вычетом бумаг по цене покупки (cost_basis),
    is_blocked и money-market фондов. Делегирует `gate_aware_sizing.active_stock_holdings`
    (единственный источник фильтра, см. docstring модуля) — импорт ленивый, чтобы не
    зациклить импорт с `gate_aware_sizing.py`. Ошибка входа транслируется в
    `ConcentrationLimitsError`, чтобы контракт ошибок этого модуля не зависел от того,
    что реализация теперь делегирует, а не дублирует."""
    import gate_aware_sizing as _gas
    try:
        return _gas.active_stock_holdings(snapshot)
    except _gas.GateAwareSizingError as exc:
        raise ConcentrationLimitsError(str(exc)) from exc


def compute_l2_cur(holdings: list[dict[str, Any]]) -> float:
    """Фактическая акционная книга — сумма value_rub активных holdings. Знаменатель
    ВСЕХ лимитов концентрации в этом модуле; НЕ T*."""
    return sum(float(h.get("value_rub") or 0.0) for h in holdings)


# ─────────────────────────── конфиг лимитов ───────────────────────────

def _parse_date(value: Any, *, field_name: str) -> date:
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ConcentrationLimitsError(f"Конфиг лимитов: {field_name} должно быть датой ISO (YYYY-MM-DD), получено {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ConcentrationLimitsError(f"Конфиг лимитов: {field_name}={value!r} не парсится как дата ISO (YYYY-MM-DD)")


def _validate_limits_config(data: dict[str, Any], *, source: str) -> None:
    if "default_issuer_limit_pct" not in data or not isinstance(data["default_issuer_limit_pct"], (int, float)):
        raise ConcentrationLimitsError(f"{source}: нет числового default_issuer_limit_pct")
    if "sector_limit_pct" not in data or not isinstance(data["sector_limit_pct"], (int, float)):
        raise ConcentrationLimitsError(f"{source}: нет числового sector_limit_pct")

    issuer_groups = data.get("issuer_groups") or {}
    if not isinstance(issuer_groups, dict):
        raise ConcentrationLimitsError(f"{source}: issuer_groups должен быть словарём {{группа: [тикеры]}}")
    for group_key, tickers in issuer_groups.items():
        if not isinstance(tickers, list) or not all(isinstance(t, str) for t in tickers):
            raise ConcentrationLimitsError(f"{source}: issuer_groups.{group_key} должен быть списком тикеров")

    exceptions = data.get("issuer_exceptions") or {}
    if not isinstance(exceptions, dict):
        raise ConcentrationLimitsError(f"{source}: issuer_exceptions должен быть словарём {{id: {{...}}}}")

    seen_issuers: dict[str, str] = {}
    for exc_id, entry in exceptions.items():
        if not isinstance(entry, dict):
            raise ConcentrationLimitsError(f"{source}: issuer_exceptions.{exc_id} должен быть словарём")
        missing = [f for f in _REQUIRED_EXCEPTION_FIELDS if entry.get(f) in (None, "")]
        if missing:
            # Специально понятная формулировка про review_date — это самая опасная
            # молчаливая деградация (исключение без даты пересмотра = отмена лимита навсегда).
            raise ConcentrationLimitsError(
                f"{source}: issuer_exceptions.{exc_id} не хватает поля(ей) {missing} — "
                f"исключение без review_date конфиг не принимает (молчаливая отмена лимита)"
            )
        if not isinstance(entry["limit_pct"], (int, float)):
            raise ConcentrationLimitsError(f"{source}: issuer_exceptions.{exc_id}.limit_pct должен быть числом")
        _parse_date(entry["review_date"], field_name=f"issuer_exceptions.{exc_id}.review_date")

        issuer = entry["issuer"]
        if issuer in seen_issuers:
            raise ConcentrationLimitsError(
                f"{source}: два исключения ({seen_issuers[issuer]!r} и {exc_id!r}) ссылаются на один issuer={issuer!r} — неоднозначно"
            )
        seen_issuers[issuer] = exc_id

    il = data.get("issuer_limits")
    if il is not None:
        if not isinstance(il, dict):
            raise ConcentrationLimitsError(f"{source}: issuer_limits должен быть словарём")
        rc = il.get("rating_ceiling_pct")
        if not isinstance(rc, dict) or set(rc) != set(ISSUER_RATING_CLASSES) or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) for v in rc.values()):
            raise ConcentrationLimitsError(
                f"{source}: issuer_limits.rating_ceiling_pct — числа ровно для классов {list(ISSUER_RATING_CLASSES)}")
        for k in ("quasi_pct", "sum_limit_pct"):
            if not isinstance(il.get(k), (int, float)) or isinstance(il.get(k), bool):
                raise ConcentrationLimitsError(f"{source}: нет числового issuer_limits.{k}")


def load_limits_config(path: str) -> dict[str, Any]:
    if not path or not os.path.exists(path):
        raise ConcentrationLimitsError(f"Конфиг лимитов не найден: {path!r}")
    try:
        import yaml
    except ImportError:
        raise ConcentrationLimitsError("PyYAML недоступен — конфиг лимитов концентрации требует PyYAML (pip install pyyaml)")
    with open(path, encoding="utf-8") as f:
        try:
            data = yaml.safe_load(f)
        except Exception as exc:  # noqa: BLE001 — любая ошибка парсинга YAML понятна пользователю
            raise ConcentrationLimitsError(f"Не удалось распарсить YAML {path!r}: {exc}")
    if not isinstance(data, dict):
        raise ConcentrationLimitsError(f"Конфиг лимитов пуст или не словарь: {path!r}")
    _validate_limits_config(data, source=path)
    return data


# ─────────────────────────── группировка эмитента ───────────────────────────

def _group_key_for_ticker(ticker: str, issuer_groups: dict[str, list[str]]) -> str:
    """Группа эмитента ИЗ КОНФИГА, не эвристикой по суффиксу. Тикер, не упомянутый
    ни в одной группе, — сам себе группа."""
    for group_key, tickers in issuer_groups.items():
        if ticker in tickers:
            return group_key
    return ticker


def _exceptions_by_issuer(limits_config: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """issuer -> (exception_id, entry). Уникальность issuer уже проверена при загрузке конфига."""
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for exc_id, entry in (limits_config.get("issuer_exceptions") or {}).items():
        out[entry["issuer"]] = (exc_id, entry)
    return out


# ─────────────────────────── по эмитенту ───────────────────────────

def _compute_by_issuer(
    holdings: list[dict[str, Any]],
    l2_cur: float,
    limits_config: dict[str, Any],
    today: date,
) -> tuple[dict[str, dict[str, Any]], list[str], set[str]]:
    issuer_groups = limits_config.get("issuer_groups") or {}
    default_limit = float(limits_config["default_issuer_limit_pct"])
    exceptions_by_issuer = _exceptions_by_issuer(limits_config)

    # group_key -> список holdings-тикеров в группе.
    members: dict[str, list[str]] = {}
    values: dict[str, float] = {}
    for h in holdings:
        ticker = h.get("ticker")
        if not ticker:
            continue
        group_key = _group_key_for_ticker(ticker, issuer_groups)
        members.setdefault(group_key, []).append(ticker)
        values[group_key] = values.get(group_key, 0.0) + float(h.get("value_rub") or 0.0)

    warnings: list[str] = []
    blocked_for_open: set[str] = set()
    by_issuer: dict[str, dict[str, Any]] = {}

    for group_key in sorted(values):
        value_rub = values[group_key]
        share_pct = (value_rub / l2_cur * 100.0) if l2_cur else 0.0

        limit_pct = default_limit
        limit_source = "default"

        exc = exceptions_by_issuer.get(group_key)
        if exc is not None:
            exc_id, entry = exc
            review_date = _parse_date(entry["review_date"], field_name=f"issuer_exceptions.{exc_id}.review_date")
            if review_date >= today:
                limit_pct = float(entry["limit_pct"])
                limit_source = f"exception:{exc_id}"
            else:
                # Истёкшее исключение НЕ применяется — деградация к лимиту по умолчанию + warning.
                warnings.append(f"exception_expired:{exc_id}")

        limit_rub = limit_pct / 100.0 * l2_cur
        headroom_pp = limit_pct - share_pct
        breach = (value_rub - limit_rub) > 1e-6
        trim_to_limit_rub = round(max(0.0, value_rub - limit_rub), 2)

        if breach:
            warnings.append(f"concentration_breach:{group_key}")
            blocked_for_open.update(members[group_key])

        by_issuer[group_key] = {
            "tickers": sorted(members[group_key]),
            "value_rub": round(value_rub, 2),
            "share_pct": share_pct,
            "limit_pct": limit_pct,
            "limit_source": limit_source,
            "headroom_pp": headroom_pp,
            "breach": breach,
            "trim_to_limit_rub": trim_to_limit_rub,
        }

    return by_issuer, warnings, blocked_for_open


# ─────────────────────────── по сектору ───────────────────────────

def _compute_by_sector(
    holdings: list[dict[str, Any]],
    l2_cur: float,
    limits_config: dict[str, Any],
    sector_enabled: bool,
) -> tuple[dict[str, Any], list[str], set[str]]:
    if not sector_enabled:
        return {"status": "disabled", "reason": "sector_flag_off"}, [], set()

    null_value = sum(float(h.get("value_rub") or 0.0) for h in holdings if h.get("sector") is None)
    null_share_pct = (null_value / l2_cur * 100.0) if l2_cur else 0.0
    threshold = float(limits_config.get("sector_null_share_threshold_pct", 5.0))

    if null_share_pct > threshold:
        return (
            {
                "status": "disabled",
                "reason": "sector_coverage_below_threshold",
                "null_share_pct": round(null_share_pct, 2),
            },
            ["sector_limit_disabled"],
            set(),
        )

    sector_limit = float(limits_config["sector_limit_pct"])
    members: dict[str, list[str]] = {}
    values: dict[str, float] = {}
    for h in holdings:
        sector = h.get("sector")
        if sector is None:
            continue
        ticker = h.get("ticker")
        members.setdefault(sector, []).append(ticker)
        values[sector] = values.get(sector, 0.0) + float(h.get("value_rub") or 0.0)

    warnings: list[str] = []
    blocked_for_open: set[str] = set()
    by_sector: dict[str, Any] = {}
    for sector in sorted(values):
        value_rub = values[sector]
        share_pct = (value_rub / l2_cur * 100.0) if l2_cur else 0.0
        limit_rub = sector_limit / 100.0 * l2_cur
        headroom_pp = sector_limit - share_pct
        breach = (value_rub - limit_rub) > 1e-6
        trim_to_limit_rub = round(max(0.0, value_rub - limit_rub), 2)
        if breach:
            warnings.append(f"concentration_breach:{sector}")
            blocked_for_open.update(members[sector])
        by_sector[sector] = {
            "tickers": sorted(members[sector]),
            "value_rub": round(value_rub, 2),
            "share_pct": share_pct,
            "limit_pct": sector_limit,
            "headroom_pp": headroom_pp,
            "breach": breach,
            "trim_to_limit_rub": trim_to_limit_rub,
        }

    return by_sector, warnings, blocked_for_open


# ─────────────────────────── эмитент от всего портфеля ───────────────────────────

def issuer_sum_reasons(
    holdings: list[dict[str, Any]],
    issuer_limits: dict[str, Any] | None,
    issuer_groups: dict[str, list[str]] | None = None,
) -> dict[str, str]:
    """Запрет докупки акций эмитента, у которого акции + облигации больше лимита суммы от всего портфеля
    (issuer_limits.sum_limit_pct). Арифметику считает сайт (hub-notify, monitor_limits.py) в блок `limits` файла
    Portfolio/monitor/signals.json; здесь — только чтение поля breach_sum. → {тикер: "concentration_breach:<эмитент>:sum"}
    для бумаг книги: тикер среди акций эмитента, равен коду эмитента или входит в его группу issuer_groups.
    ЗЕРКАЛО issuerSumBreaches в tools/assets/rebalance-engine.js. Блока нет или он не той формы — {}."""
    out: dict[str, str] = {}
    if not isinstance(issuer_limits, dict) or not isinstance(issuer_limits.get("issuers"), list):
        return out
    held = {h.get("ticker") for h in holdings}
    groups = issuer_groups or {}
    for r in issuer_limits["issuers"]:
        if not isinstance(r, dict) or r.get("breach_sum") is not True or not r.get("id"):
            continue
        iid = str(r["id"])
        names = set(r.get("stocks") or []) | {iid} | set(groups.get(iid) or [])
        for t in sorted(names):
            if t in held and t not in out:
                out[t] = f"concentration_breach:{iid}:sum"
    return out


def load_issuer_limits(path: str) -> dict[str, Any] | None:
    """Файл сигналов монитора (Portfolio/monitor/signals.json, поле limits) или сам блок limits → блок или None."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConcentrationLimitsError(f"Не удалось прочитать лимиты на эмитента {path!r}: {exc}")
    if isinstance(d, dict) and isinstance(d.get("limits"), dict):
        d = d["limits"]
    return d if isinstance(d, dict) and isinstance(d.get("issuers"), list) else None


def liquidity_reasons(
    holdings: list[dict[str, Any]],
    liquidity: dict[str, Any] | None,
) -> dict[str, str]:
    """Запрет докупки по дням выхода из позиции. Порог (выход дольше 5 торговых дней) считает сайт (hub-notify,
    liquidity.py) в блок `portfolio.liquidity` файла Portfolio/monitor/signals.json; здесь — только вердикт
    items[тикер].block_buy is True. → {тикер: "liquidity_exit:<дни>"} для бумаг книги (дни — строка блока; нулевой
    «слабый день» — zero). Закрывает только докупку: срез и продажу не вызывает и не освобождает.
    ЗЕРКАЛО liquidityReasons в tools/assets/rebalance-engine.js. Блока нет или он не той формы — {}."""
    out: dict[str, str] = {}
    if not isinstance(liquidity, dict) or not isinstance(liquidity.get("items"), dict):
        return out
    held = {h.get("ticker") for h in holdings}
    for t in sorted(liquidity["items"]):
        it = liquidity["items"][t]
        if t not in held or not isinstance(it, dict) or it.get("block_buy") is not True:
            continue
        d = it.get("days")
        d = d if isinstance(d, str) and d else ("zero" if it.get("zero_bad_day") else "unknown")
        out[t] = f"liquidity_exit:{d}"
    return out


def load_liquidity(path: str) -> dict[str, Any] | None:
    """Файл сигналов монитора (Portfolio/monitor/signals.json, поле portfolio.liquidity) или сам блок → блок или None."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConcentrationLimitsError(f"Не удалось прочитать дни выхода из позиции {path!r}: {exc}")
    if isinstance(d, dict) and isinstance(d.get("portfolio"), dict):
        d = d["portfolio"].get("liquidity")
    return d if isinstance(d, dict) and isinstance(d.get("items"), dict) else None


# ─────────────────────────── публичная функция ───────────────────────────

def compute_concentration(
    snapshot: dict[str, Any],
    limits_config: dict[str, Any],
    *,
    sector_enabled: bool = False,
    today: str | date | None = None,
) -> dict[str, Any]:
    """Основная точка входа для импорта из другого скрипта (напр. будущая проводка
    в gate_aware_sizing.py). `today` — параметр (не date.today() внутри логики по
    умолчанию используется только когда явно не передан) — чтобы тесты не зависели
    от календаря.

    Возвращает:
        {
          "l2_cur": float,                     # фактическая акционная книга — знаменатель
          "concentration": {
              "by_issuer": {group_key: {...}},
              "by_sector": {sector: {...}} | {"status": "disabled", "reason": ..., ...},
          },
          "warnings": [str, ...],
          "blocked_for_open": [TICKER, ...],    # нельзя классифицировать Open — блокирует докупку
        }
    """
    if today is None:
        today_date = date.today()
    elif isinstance(today, date):
        today_date = today
    else:
        today_date = date.fromisoformat(today)

    holdings = active_stock_holdings(snapshot)
    l2_cur = compute_l2_cur(holdings)
    if l2_cur <= 0:
        raise ConcentrationLimitsError("Акционная книга (L2_cur) пуста или неположительна — проверить снапшот")

    by_issuer, issuer_warnings, issuer_blocked = _compute_by_issuer(holdings, l2_cur, limits_config, today_date)
    by_sector, sector_warnings, sector_blocked = _compute_by_sector(holdings, l2_cur, limits_config, sector_enabled)

    return {
        "l2_cur": round(l2_cur, 2),
        "concentration": {"by_issuer": by_issuer, "by_sector": by_sector},
        "warnings": issuer_warnings + sector_warnings,
        "blocked_for_open": sorted(issuer_blocked | sector_blocked),
    }


# ─────────────────── лимит на эмитента в «Сейчас» от плана акций (plan-book-spec.md §1, §2) ───────────────────
# Три шага расчёта движка (gate_aware_sizing.plan_book_pass; ЗЕРКАЛО limitBuyRoom / limitTrims / limitLast /
# limitsAbove в tools/assets/rebalance-engine.js):
#   4 — докупки группы урезаются одной формулой от книги после сделок, без итераций (знаменатель — книга после
#       сделок: проверка при докупке консервативна);
#   7 — срез по лимиту: группа выше «лимит + 1 %» режется до лимита у слов «привести к плану» / «продать»; знаменатель —
#       max(книга после сделок, план акций P): группа не режется из-за того, что деньги класса ждут кешем;
#   8 — лимит ещё раз последним шагом: докупки группы выше лимита в книге после всех сделок — вниз до лимита.
# Шаги 7 и 8 повторяются кругом до неподвижности (не больше 4 кругов). Группы обходятся по возрастанию ключа.

LIMIT_TRIM_MARGIN = 0.01   # срез по лимиту включается выше «лимит + 1 %» (защита от пилы, §1)
_LIM_EPS = 1e-6


def issuer_limit_fns(limits_config: dict[str, Any] | None, today: Any) -> tuple[Any, Any] | None:
    """(группа тикера, лимит группы долей единицы) из конфига лимитов; исключение действует, пока review_date ≥ today
    (день расчёта, не дата снапшота; день review_date включительно). Конфига нет — None (лимитов нет)."""
    if not limits_config:
        return None
    gof = {m: g for g, ms in (limits_config.get("issuer_groups") or {}).items() for m in ms}
    exc = {e["issuer"]: float(e["limit_pct"]) for e in (limits_config.get("issuer_exceptions") or {}).values()
           if str(e.get("review_date"))[:10] >= str(today)[:10]}
    dflt = float(limits_config.get("default_issuer_limit_pct") or 15.0)
    return (lambda t: gof.get(t, t)), (lambda g: exc.get(g, dflt) / 100)


def _members(cur: dict[str, float], grp: Any, g: str) -> list[str]:
    return [m for m in cur if grp(m) == g]


def limit_buy_room(cur: dict[str, float], trade: dict[str, float], buy: dict[str, float], book_ac: float,
                   grp: Any, lim: Any) -> dict[str, float]:
    """Шаг 4: докупки группы g ×= min(1, room / Σ докупок g), room = L/(1−L) × (книга после − рубли g) − рубли g.
    `trade` — продажи и срезы до лотов, `book_ac` — книга после продаж и срезов. Меняет `buy`; → {тикер: урезано ₽}."""
    cut: dict[str, float] = {}
    for g in sorted({grp(t) for t in buy}):
        lg = lim(g)
        if lg >= 1:
            continue
        ms = _members(cur, grp, g)
        gnow = sum(cur[m] + trade.get(m, 0.0) for m in ms)
        rest = (book_ac - gnow) + sum(v for t, v in buy.items() if grp(t) != g)
        room = max(0.0, lg / (1 - lg) * rest - gnow)
        tot = sum(buy[m] for m in ms if m in buy)
        if tot > room + _LIM_EPS:
            for m in ms:
                if m in buy:
                    cut[m] = buy[m] * (1 - room / tot)
                    buy[m] *= room / tot
    return cut


def limit_base(bk: float, P: float) -> float:
    """Знаменатель среза по лимиту и пометки «выше лимита»: max(книга после сделок, план акций P)."""
    return max(bk, P)


def limit_trims(cur: dict[str, float], base: dict[str, float], word: dict[str, Any], lot: dict[str, float],
                grp: Any, lim: Any, P: float = 0.0, margin: float = LIMIT_TRIM_MARGIN) -> dict[str, float]:
    """Шаг 7 (считается заново на каждом круге шага 8): группа выше «лимит + margin» от max(книга после сделок, P) →
    бумаги со словом «привести к плану» / «продать», которые не докупаются, режутся ровно до лимита той же базы
    (x — корень «рубли g − x = L × max(книга − x, P)», пропорционально рублям, вверх до лота, не больше позиции).
    `base` — сделки без срезов по лимиту (не меняется). → {тикер: срез по лимиту ₽ > 0}."""
    trims: dict[str, float] = {}
    work = dict(base)
    book = sum(cur.values())
    for g in sorted({grp(t) for t in cur}):
        lg = lim(g)
        if lg >= 1:
            continue
        ms = _members(cur, grp, g)
        bk = book + sum(work.values())
        gv = sum(cur[m] + work.get(m, 0.0) for m in ms)
        if bk <= 0 or gv <= (lg + margin) * limit_base(bk, P):
            continue
        cutters = [m for m in ms if word.get(m) in ("BALANCE", "SELL") and work.get(m, 0) <= 0
                   and cur[m] + work.get(m, 0) > 0]
        cv = sum(cur[m] + work.get(m, 0.0) for m in cutters)
        if cv <= 0:
            continue
        x = (gv - lg * bk) / (1 - lg)
        if bk - x < P:
            x = gv - lg * P
        x = min(cv, max(0.0, x))
        for m in cutters:
            rest = cur[m] + work.get(m, 0.0)
            v = min(math.ceil(x * rest / cv / lot[m] - 1e-9) * lot[m], rest)
            if v > 0:
                trims[m] = v
                work[m] = work.get(m, 0.0) - v
    return trims


def limits_above(cur: dict[str, float], trade: dict[str, float], lot: dict[str, float], grp: Any, lim: Any,
                 P: float = 0.0) -> tuple[dict[str, float], str]:
    """Пометка «выше лимита на N %» по итоговой книге (после всех сделок): у всех бумаг группы выше лимита больше чем
    на лот; база — max(книга после сделок, P). → ({тикер: % базы сверх лимита}, "plan" | "book")."""
    above: dict[str, float] = {}
    bk = sum(cur.values()) + sum(trade.values())
    base = limit_base(bk, P)
    for g in sorted({grp(t) for t in cur}):
        lg = lim(g)
        if lg >= 1:
            continue
        ms = _members(cur, grp, g)
        gv = sum(cur[m] + trade.get(m, 0.0) for m in ms)
        if base > 0 and gv > lg * base + max(lot[m] for m in ms):
            above.update({m: (gv / base - lg) * 100 for m in ms})
    return above, ("plan" if P > bk else "book")


def limit_last(cur: dict[str, float], trade: dict[str, float], lot: dict[str, float], cut: dict[str, float],
               grp: Any, lim: Any) -> bool:
    """Шаг 8: группа с докупками выше лимита в книге после всех сделок → её докупки урезаются вниз до лимита
    (x = (рубли g − L × книга)/(1 − L) пропорционально докупкам, вниз до лота). Меняет `trade` и `cut`; → было ли
    урезание (урезание одной группы уменьшает книгу — проход повторяют до неподвижности)."""
    changed = False
    book = sum(cur.values())
    for g in sorted({grp(t) for t, v in trade.items() if v > 0}):
        lg = lim(g)
        ms = _members(cur, grp, g)
        bk, gv = book + sum(trade.values()), sum(cur[m] + trade.get(m, 0.0) for m in ms)
        buyers = [m for m in ms if trade.get(m, 0) > 0]
        if lg < 1 and gv > lg * bk + _LIM_EPS:
            bg = sum(trade[m] for m in buyers)
            x = min(bg, (gv - lg * bk) / (1 - lg))
            for m in buyers:
                q = math.floor(trade[m] * (1 - x / bg) / lot[m] + 1e-9) * lot[m]
                if q != trade[m]:
                    changed = True
                cut[m] = cut.get(m, 0.0) + trade[m] - q
                trade[m] = q
    return changed


def groups_at_limit(cur: dict[str, float], after: dict[str, float], grp: Any, lim: Any, near: float = 0.01) -> int:
    """Число групп у лимита: рубли группы ≥ лимит − near книги до или после сделок (`limits.several` при двух и более)."""
    book, A = sum(cur.values()), sum(after.values())
    n = 0
    for g in sorted({grp(t) for t in cur}):
        lg = lim(g)
        if lg >= 1:
            continue
        ms = _members(cur, grp, g)
        before = sum(cur[m] for m in ms) / book if book else 0.0
        post = sum(after[m] for m in ms) / A if A else 0.0
        if max(before, post) >= lg - near:
            n += 1
    return n


# ─────────────────────────── форматирование (CLI, текстовый режим) ───────────────────────────

def _fmt_rub(x: float) -> str:
    return f"{round(x):,}".replace(",", " ") + " ₽"


def _fmt_pct(x: float, nd: int = 2) -> str:
    s = f"{x:.{nd}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(".", ",")


def build_text_report(result: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"Акционная книга (L2_cur): {_fmt_rub(result['l2_cur'])}.")
    lines.append("")
    lines.append("По эмитенту:")
    for group_key, row in result["concentration"]["by_issuer"].items():
        mark = " — НАРУШЕНИЕ" if row["breach"] else ""
        lines.append(
            f"- {group_key} ({'+'.join(row['tickers'])}): {_fmt_rub(row['value_rub'])} "
            f"= {_fmt_pct(row['share_pct'])}% (лимит {_fmt_pct(row['limit_pct'])}%, {row['limit_source']}, "
            f"запас {_fmt_pct(row['headroom_pp'])} пп){mark}"
        )
        if row["breach"]:
            lines.append(f"  срез до лимита: {_fmt_rub(row['trim_to_limit_rub'])}")

    by_sector = result["concentration"]["by_sector"]
    lines.append("")
    if by_sector.get("status") == "disabled":
        lines.append(f"По сектору: не считается ({by_sector.get('reason')}).")
    else:
        lines.append("По сектору:")
        for sector, row in by_sector.items():
            mark = " — НАРУШЕНИЕ" if row["breach"] else ""
            lines.append(
                f"- {sector}: {_fmt_rub(row['value_rub'])} = {_fmt_pct(row['share_pct'])}% "
                f"(лимит {_fmt_pct(row['limit_pct'])}%, запас {_fmt_pct(row['headroom_pp'])} пп){mark}"
            )

    if result["warnings"]:
        lines.append("")
        lines.append("Предупреждения: " + "; ".join(result["warnings"]))
    if result["blocked_for_open"]:
        lines.append("")
        lines.append("Заблокировано для докупки (Open): " + ", ".join(result["blocked_for_open"]))

    return "\n".join(lines)


# ─────────────────────────── CLI ───────────────────────────

def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Лимиты концентрации акционной книги (по эмитенту / сектору).")
    ap.add_argument("--snapshot", required=True, help="Путь к portfolio-<date>.json")
    ap.add_argument("--limits", required=True, help="Путь к references/concentration-limits.yaml")
    ap.add_argument("--sector", action="store_true", help="Включить секторный лимит (гейт на sector=null coverage)")
    ap.add_argument("--json", action="store_true", help="JSON-выход вместо текстового отчёта")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)

    try:
        snapshot = load_snapshot(args.snapshot)
        limits_config = load_limits_config(args.limits)
        result = compute_concentration(snapshot, limits_config, sector_enabled=args.sector)
    except ConcentrationLimitsError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(build_text_report(result))

    return 0


if __name__ == "__main__":
    sys.exit(main())
