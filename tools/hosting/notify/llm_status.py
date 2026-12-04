"""«Настройки → API» хаба: состояние канала до модели и «Проверить связь» (hub-notify, только stdlib).

Два входа, оба зовёт notifier.py по внутреннему маршруту сервиса:
  status(...)  — статус канала. Модель не вызывается. Включён ли API (`llm_enabled` в _hub/settings.json,
                 правило llm_client.llm_enabled), есть ли ключ (только да/нет: значение не выводится и не пишется в
                 журнал), читается ли каталог моделей (текст ошибки, если нет), роли {id, model, subprovider,
                 price_set}, привязка сценариев к ролям, расход месяца и потолок строками-деньгами, вызовы и отказы,
                 расход по разделам сайта и сценариям за этот и прошлый месяц (usage; раздел — поле section реестра),
                 время последнего вызова, итог последней проверки связи, остаток на счёте провайдера.
  ping(...)    — проверка связи. Один короткий вызов роли PING_ROLE через llm_guard.guarded_call (идёт в
                 бюджет), не чаще раза в PING_MIN_SECONDS (иначе 429). Проверка связи — явное действие человека и
                 разрешена при `llm_enabled: false`, чтобы проверить канал до включения; автоматические задачи зовут
                 модель только с настройками хаба, где флаг выключен по умолчанию (гейт llm_client.call_llm).

Остаток на счёте: запрос остатка у провайдера (fetch_balance). Запрос не чаще раза в BALANCE_MIN_SECONDS, сбой не ломает
статус — показывается последний известный остаток и текст сбоя.

Цены поставщиков: запрос цен поставщиков модели у провайдера (fetch_endpoints; цена за токен пересчитывается в цену за
миллион) — таблица llm/prices.json по моделям ролей, обновляется лениво (старше PRICES_MAX_AGE_SECONDS — при status() и ping()),
сбой не ломает вызов и статус: остаётся прежняя таблица и текст сбоя. Стоимость вызова — по цене ФАКТИЧЕСКОГО поставщика
из ответа (таблица → price_rub_per_million роли → ноль с пометкой «цена не задана»); оценка бюджета ДО вызова — самая
дорогая цена среди разрешённых ролью поставщиков.

Запас в днях (решение владельца): остаток на счёте ÷ средний расход в день за RUNWAY_DAYS последних дней по
собственному счётчику (llm_guard.Budget.daily, дни без вызовов — ноль). Статус отдаёт ОБА числа: по всему расходу —
`avg_day_rub` и `runway_days` (худший случай: по нему считаются уведомление и находка «средств хватит на N дней») — и по
регулярным тратам портфеля (сценарии раздела llm_guard.REGULAR_SECTION, by_day_regular) — `avg_day_portfolio_rub` и
`runway_portfolio_days`; их нет (null), пока учёт регулярных трат не покрывает всё окно (Budget.regular_covered, переходный
период после обновления). `runway_basis`: "both" — отданы оба числа, "all" — только по всему расходу. Суммы — строки-деньги,
дни — целые вниз. Расхода за 7 дней нет — avg "0.00", дни null («не ограничен»); остаток неизвестен (нет ключа, провайдер не
отдал) — все null: запас не выдумывается. Тот же расчёт — runway().

Файлы в томе данных hub-notify (NOTIFY_DATA, в контейнере /data): llm/budget.json — месячный счётчик llm_guard
(потолок — limits.monthly_cap_rub каталога), llm/status.json — время и итог последней проверки связи и остаток.
Деньги — Decimal и строки, без float. `import notifier` здесь запрещён.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import llm_client
import llm_guard

MSK = timezone(timedelta(hours=3))
SCHEMA_STATUS = "llm-status@1"
PING_SCENARIO = "ping"
PING_ROLE = "fast"
PING_MIN_SECONDS = 60
PING_ESTIMATE_TOKENS_IN = 50            # оценка для проверки бюджета до вызова: короткий промт + лимит ответа роли
BALANCE_MIN_SECONDS = 600
BALANCE_TIMEOUT = 10
BUDGET_FILE = Path("llm") / "budget.json"
STATE_FILE = Path("llm") / "status.json"
PRICES_FILE = Path("llm") / "prices.json"
PRICES_MAX_AGE_SECONDS = 24 * 3600
PRICES_RETRY_SECONDS = 600               # после сбоя загрузки — не чаще раза в 10 минут
PRICES_TIMEOUT = 10
MILLION = Decimal(1_000_000)
SRC_PROVIDER, SRC_SETTINGS, SRC_NONE = "provider", "settings", "none"
DEFAULT_KEY_ENV = "LLM_API_KEY"
RUNWAY_DAYS = 7
SECTION_ORDER = ("Портфель", "Здоровье", "Еда", "Хаб")      # поле section реестра llm-scenarios.json
SECTION_OTHER = "Прочее"                                   # вызов без сценария или сценарий не из реестра

_lock = threading.Lock()                 # файл состояния и «не чаще раза в минуту» — один писатель, несколько потоков


def _now_iso(now) -> str:
    return now.astimezone(MSK).strftime("%Y-%m-%dT%H:%M:%S+03:00")


def _money(value) -> str:
    return str(llm_guard._dec(value).quantize(Decimal("0.01")))


def budget_path(data) -> Path:
    return Path(data) / BUDGET_FILE


def make_budget(data, catalog, *, today=None) -> llm_guard.Budget:
    """Счётчик расхода в томе данных hub-notify; потолок — limits.monthly_cap_rub каталога (ValueError, если не > 0)."""
    return llm_guard.Budget(budget_path(data), catalog["limits"]["monthly_cap_rub"], today=today)


def call_prices(provider) -> dict:
    """Цены для guarded_call: цена роли из каталога; не задана — нули (вызов разрешён, расход считается нулём)."""
    return llm_client.role_price(provider) or {"input": "0", "output": "0"}


# ---------------------------------------------------------------- таблица цен поставщиков

def _endpoint_rows(doc) -> list:
    """Строки {tag, name, input, output} (деньги за миллион токенов, строки) из ответа провайдера о ценах поставщиков."""
    node = doc
    if isinstance(node, dict) and isinstance(node.get("data"), dict):
        node = node["data"]
    items = node.get("endpoints") if isinstance(node, dict) else node
    rows = []
    for ep in items if isinstance(items, list) else []:
        pricing = ep.get("pricing") if isinstance(ep, dict) else None
        if not isinstance(pricing, dict) or "prompt" not in pricing or "completion" not in pricing:
            continue
        try:
            p_in, p_out = Decimal(str(pricing["prompt"])) * MILLION, Decimal(str(pricing["completion"])) * MILLION
        except InvalidOperation:
            continue
        if not (p_in.is_finite() and p_out.is_finite()) or p_in < 0 or p_out < 0:
            continue
        name = ep.get("provider_name") if isinstance(ep.get("provider_name"), str) else ""
        tag = ep.get("tag") if isinstance(ep.get("tag"), str) else ""
        if not (tag or name):
            continue
        rows.append({"tag": tag or name, "name": name or tag,
                     "input": format(p_in.normalize(), "f"), "output": format(p_out.normalize(), "f")})
    if not rows:
        raise ValueError("в ответе нет цен поставщиков")
    return rows


def fetch_endpoints(provider, *, timeout=PRICES_TIMEOUT) -> list:
    """Цены поставщиков модели роли; запрос без ключа (так отвечает провайдер, llm_probe.run)."""
    url = provider["base_url"].rstrip("/") + "/models/" + provider["model"].strip("/") + "/endpoints"
    with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=timeout) as response:
        doc = json.loads(response.read(1 << 20).decode("utf-8"), parse_float=Decimal)
    return _endpoint_rows(doc)


def _read_prices(data) -> dict:
    try:
        doc = json.loads((Path(data) / PRICES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) and isinstance(doc.get("models"), dict) else {}


def _write_json(path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _age(iso, now):
    try:
        return (now - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return None


def refresh_prices(data, catalog, *, now=None, fetch=None, force=False) -> dict:
    """Ленивое обновление таблицы цен → актуальная таблица {at, tried_at, error, models}. Исключений наружу нет:
    сбой загрузки оставляет прежние цены и пишет текст сбоя (повтор не чаще PRICES_RETRY_SECONDS)."""
    now = now or datetime.now(MSK)
    with _lock:
        table = _read_prices(data)
        if catalog is None:
            return table
        models = {p["model"]: p for p in catalog["providers"]}
        fresh = _age(table.get("at"), now)
        tried = _age(table.get("tried_at"), now)
        covered = all(m in table.get("models", {}) for m in models)
        if not force:
            if fresh is not None and fresh < PRICES_MAX_AGE_SECONDS and covered:
                return table
            if tried is not None and tried < PRICES_RETRY_SECONDS and table.get("error"):
                return table
        stamp = _now_iso(now)
        new_models, errors = dict(table.get("models", {})), []
        for model, provider in models.items():
            try:
                new_models[model] = (fetch or fetch_endpoints)(provider)
            except Exception as exc:  # noqa: BLE001 — цены необязательны: сбой не ломает ни вызов, ни статус
                why = f"HTTP {exc.code}" if isinstance(getattr(exc, "code", None), int) else type(exc).__name__
                errors.append(f"{model}: {why}")
        table = {"at": stamp if not errors else table.get("at"), "tried_at": stamp,
                 "error": ("цены поставщиков не получены — " + "; ".join(errors)) if errors else None,
                 "models": new_models}
        try:
            _write_json(Path(data) / PRICES_FILE, table)
        except OSError:
            pass
        return table


def _allowed_rows(provider, table) -> list:
    """Строки таблицы, разрешённые ролью: метка из provider_only, иначе имя из provider_only."""
    rows = (table.get("models") or {}).get(provider["model"]) or []
    pinned = {x.casefold() for x in provider["provider_only"]}
    by_tag = [r for r in rows if r.get("tag", "").casefold() in pinned]
    return by_tag or [r for r in rows if r.get("name", "").casefold() in pinned]


def _pair(row, source):
    return {"input": row["input"], "output": row["output"], "source": source}


def estimate_prices(provider, table) -> dict:
    """Цена для проверки бюджета ДО вызова: самая дорогая среди разрешённых поставщиков (по входу и выходу отдельно);
    таблицы нет — цена роли; нет и её — нули."""
    rows = _allowed_rows(provider, table or {})
    if rows:
        return {"input": str(max(Decimal(r["input"]) for r in rows).normalize()),
                "output": str(max(Decimal(r["output"]) for r in rows).normalize()), "source": SRC_PROVIDER}
    price = llm_client.role_price(provider)
    return {**price, "source": SRC_SETTINGS} if price else {"input": "0", "output": "0", "source": SRC_NONE}


def actual_price(provider, table, actual) -> dict:
    """Цена по ФАКТИЧЕСКОМУ поставщику из ответа (имя или метка, без учёта регистра; несколько меток одного имени —
    самая дорогая из разрешённых ролью) → цена роли → нули с источником «none»."""
    want = (actual or "").casefold()
    hits = [r for r in _allowed_rows(provider, table or {}) if want and want in (r.get("tag", "").casefold(), r.get("name", "").casefold())]
    if hits:
        row = max(hits, key=lambda r: Decimal(r["input"]) + Decimal(r["output"]))
        return _pair(row, SRC_PROVIDER)
    price = llm_client.role_price(provider)
    return {**price, "source": SRC_SETTINGS} if price else {"input": "0", "output": "0", "source": SRC_NONE}


def pricing_for(provider, table):
    """(цена оценки, функция цены по результату вызова) для guarded_call."""
    return estimate_prices(provider, table), lambda result: actual_price(provider, table, result.get("provider"))


def _read_state(data) -> dict:
    try:
        doc = json.loads((Path(data) / STATE_FILE).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(data, st) -> None:
    path = Path(data) / STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({**st, "schema": SCHEMA_STATUS}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _scrub(obj, secrets):
    """Значение ключа не уходит наружу ни при каких обстоятельствах: каждая строка ответа чистится."""
    secrets = [s for s in secrets if s]
    if isinstance(obj, str):
        for s in secrets:
            obj = obj.replace(s, "***")
        return obj
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v, secrets) for v in obj]
    return obj


def _load_catalog(catalog_path, environ):
    """(каталог, None) или (None, текст ошибки) — без исключений."""
    path = Path(catalog_path) if catalog_path else llm_client.default_catalog_path(environ)
    try:
        return llm_client.load_catalog(path), None
    except llm_client.LLMError as exc:
        return None, str(exc)
    except ValueError as exc:
        return None, f"каталог {path} не прошёл проверку: {exc}"


def _role(catalog, role_id):
    return next((p for p in catalog["providers"] if p.get("id") == role_id), None)


def _key_envs(catalog) -> list:
    names = sorted({p["api_key_env"] for p in catalog["providers"]}) if catalog else []
    return names or [DEFAULT_KEY_ENV]


def _secrets(catalog, environ) -> list:
    return [environ.get(n, "") for n in _key_envs(catalog)]


def _bindings(catalog) -> list:
    try:
        return [{"id": sc, "role": pv} for sc, pv, _ in llm_client._binding_entries(catalog) if isinstance(sc, str)]
    except ValueError:
        return []


def fetch_balance(provider, api_key, *, timeout=BALANCE_TIMEOUT) -> Decimal:
    """Остаток на счёте провайдера. Форма ответа не та — ValueError."""
    req = urllib.request.Request(provider["base_url"].rstrip("/") + "/credits", method="GET",
                                 headers={"Authorization": f"Bearer {api_key}"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        doc = json.loads(response.read(65536).decode("utf-8"), parse_float=Decimal)
    value = (doc.get("data") or {}).get("credits") if isinstance(doc, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, str)):
        raise ValueError("в ответе нет data.credits")
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"data.credits не число: {value!r}") from exc


def _balance(data, catalog, environ, now, fetch) -> dict | None:
    """Остаток с кешем BALANCE_MIN_SECONDS; сбой — последний известный остаток и текст сбоя, статус не падает."""
    provider = _role(catalog, PING_ROLE) or catalog["providers"][0]
    api_key = environ.get(provider["api_key_env"], "")
    if not api_key:
        return None
    with _lock:
        st = _read_state(data)
        cached = st.get("balance") if isinstance(st.get("balance"), dict) else None
        tried = cached and (cached.get("tried_at") or cached.get("at"))
        if tried:
            try:
                if (now - datetime.fromisoformat(tried)).total_seconds() < BALANCE_MIN_SECONDS:
                    return {k: cached.get(k) for k in ("rub", "at", "error")}
            except (TypeError, ValueError):
                pass
    stamp = _now_iso(now)
    try:
        rub = (fetch or fetch_balance)(provider, api_key)
        new = {"rub": _money(rub), "at": stamp, "tried_at": stamp, "error": None}
    except Exception as exc:  # noqa: BLE001 — остаток необязателен: сбой провайдера не ломает статус
        why = f"HTTP {exc.code}" if hasattr(exc, "code") and isinstance(getattr(exc, "code"), int) else type(exc).__name__
        new = {"rub": (cached or {}).get("rub"), "at": (cached or {}).get("at"), "tried_at": stamp,
               "error": _scrub(f"провайдер не отдал остаток: {why}", [api_key])}
    with _lock:
        st = _read_state(data)
        st["balance"] = new
        try:
            _write_state(data, st)
        except OSError:
            pass
    return {k: new.get(k) for k in ("rub", "at", "error")}


def runway(balance_rub, daily) -> dict:
    """Запас средств у провайдера: balance_rub — остаток (строка/Decimal или None), daily — {день: расход} за окно.
    → {avg_day_rub, runway_days}: остатка нет — оба None; расхода нет — avg "0.00" и runway None («не ограничен»)."""
    if balance_rub is None or daily is None:
        return {"avg_day_rub": None, "runway_days": None}
    try:
        bal = llm_guard._dec(balance_rub)
    except ValueError:
        return {"avg_day_rub": None, "runway_days": None}
    days = len(daily) or RUNWAY_DAYS
    avg = sum((llm_guard._dec(v) for v in daily.values()), Decimal(0)) / Decimal(days)
    if avg <= 0:
        return {"avg_day_rub": "0.00", "runway_days": None}
    left = max(bal, Decimal(0)) / avg
    return {"avg_day_rub": _money(avg), "runway_days": int(left.to_integral_value(rounding="ROUND_FLOOR"))}


def scenario_sections(registry_path=None) -> dict:
    """{сценарий: раздел сайта} из реестра llm-scenarios.json; реестр не читается — пусто (всё уйдёт в «Прочее»)."""
    try:
        registry = llm_client.load_registry(registry_path)
    except (llm_client.LLMError, ValueError):
        return {}
    return {s["id"]: s["section"] for s in registry["scenarios"] if isinstance(s.get("section"), str) and s["section"]}


def _month_usage(month, sections) -> dict | None:
    """Месяц бюджета ({month, spent, calls, by_scenario}) → {month, spent_rub, calls, unsplit_rub, unsplit_calls,
    sections: [{section, rub, calls, scenarios: [{id, rub, calls}]}]}. Суммы — строки с 6 знаками (доли копейки видны);
    unsplit_* — расход месяца, не попавший в разбивку (вызовы до появления разбивки)."""
    if not month:
        return None
    groups = {}
    for sc, row in (month.get("by_scenario") or {}).items():
        sec = sections.get(sc, SECTION_OTHER)
        groups.setdefault(sec, []).append((sc, row["rub"], row["calls"]))
    order = [x for x in SECTION_ORDER if x in groups] + sorted(x for x in groups if x not in SECTION_ORDER)
    six = lambda v: str(llm_guard._dec(v).quantize(Decimal("0.000001")))
    out = []
    for sec in order:
        rows = sorted(groups[sec], key=lambda r: (-r[1], r[0]))
        out.append({"section": sec, "rub": six(sum((r[1] for r in rows), Decimal(0))), "calls": sum(r[2] for r in rows),
                    "scenarios": [{"id": r[0], "rub": six(r[1]), "calls": r[2]} for r in rows]})
    split_rub = sum((llm_guard._dec(x["rub"]) for x in out), Decimal(0))
    split_calls = sum(x["calls"] for x in out)
    return {"month": month["month"], "spent_rub": six(month["spent"]), "calls": month["calls"],
            "unsplit_rub": six(max(llm_guard._dec(month["spent"]) - split_rub, Decimal(0))),
            "unsplit_calls": max(month["calls"] - split_calls, 0), "sections": out}


def usage(budget, registry_path=None) -> dict:
    """Расход по разделам сайта и сценариям за текущий и прошлый месяц: {"current": …, "previous": … | None}
    (вид — _month_usage). Нечитаемый бюджет — BudgetError."""
    br = budget.breakdown()
    sections = scenario_sections(registry_path)
    return {"current": _month_usage(br["current"], sections), "previous": _month_usage(br["previous"], sections)}


def _role_view(p, table) -> dict:
    """Роль для экрана: поставщики (все разрешённые) с ценами, источник цены, запасная цена из настроек."""
    rows = _allowed_rows(p, table)
    listed = [{"tag": r["tag"], "name": r["name"], "input": r["input"], "output": r["output"]} for r in rows]
    known = {r["tag"].casefold() for r in rows} | {r["name"].casefold() for r in rows}
    missing = [x for x in p["provider_only"] if x.casefold() not in known]
    fallback = llm_client.role_price(p)
    return {"id": p["id"], "model": p["model"], "subprovider": ", ".join(p["provider_only"]),
            "providers": listed, "providers_no_price": missing if rows else list(p["provider_only"]),
            "price_source": SRC_PROVIDER if rows else SRC_SETTINGS if fallback else SRC_NONE,
            "price_set": bool(rows) or fallback is not None, "price": fallback}


def status(settings, *, data, environ=None, catalog_path=None, now=None, balance_fetch=None, today=None,
           prices_fetch=None, registry_path=None) -> dict:
    """Состояние канала до модели для «Настройки → API». Модель не вызывается; исключений наружу нет."""
    env = os.environ if environ is None else environ
    now = now or datetime.now(MSK)
    catalog, cat_error = _load_catalog(catalog_path, env)
    envs = _key_envs(catalog)
    st = _read_state(data)
    out = {
        "schema": SCHEMA_STATUS,
        "enabled": llm_client.llm_enabled(settings),
        "key": all(env.get(n, "") for n in envs),
        "key_env": envs,
        "catalog": {"ok": catalog is not None, "error": cat_error},
        "ping_role": PING_ROLE,
        "roles": [],
        "scenarios": [],
        "budget": None,
        "usage": None,
        "last_ping": st.get("last_ping") if isinstance(st.get("last_ping"), dict) else None,
        "ping_wait": _ping_wait(st, now),
        "balance": None,
        "avg_day_rub": None,
        "runway_days": None,
        "avg_day_portfolio_rub": None,
        "runway_portfolio_days": None,
        "runway_basis": None,
        "prices": None,
    }
    if catalog is None:
        return _scrub(out, _secrets(None, env))
    table = refresh_prices(data, catalog, now=now, fetch=prices_fetch)
    out["prices"] = {"at": table.get("at"), "error": table.get("error")}
    out["roles"] = [_role_view(p, table) for p in catalog["providers"]]
    out["scenarios"] = _bindings(catalog)
    daily = daily_regular = None
    try:
        budget = make_budget(data, catalog, today=today)
        out["budget"] = {**budget.state()}
        out["budget"]["share"] = str(out["budget"]["share"])
        # запас: по всему расходу (худший случай — уведомление и находка) и по тратам портфеля, когда их учёт покрывает окно
        daily = budget.daily(RUNWAY_DAYS)
        if budget.regular_covered(RUNWAY_DAYS):
            daily_regular = budget.daily(RUNWAY_DAYS, regular=True)
        out["runway_basis"] = "both" if daily_regular is not None else "all"
        out["usage"] = usage(budget, registry_path)
    except (llm_guard.BudgetError, ValueError, InvalidOperation) as exc:
        out["budget"] = {"error": str(exc)}
    if out["key"]:
        out["balance"] = _balance(data, catalog, env, now, balance_fetch)
    bal = (out["balance"] or {}).get("rub")
    out.update(runway(bal, daily))
    if daily_regular is not None:
        rg = runway(bal, daily_regular)
        out["avg_day_portfolio_rub"], out["runway_portfolio_days"] = rg["avg_day_rub"], rg["runway_days"]
    return _scrub(out, _secrets(catalog, env))


def _ping_wait(st, now) -> int:
    last = st.get("ping_at")
    if not last:
        return 0
    try:
        wait = PING_MIN_SECONDS - (now - datetime.fromisoformat(last)).total_seconds()
    except (TypeError, ValueError):
        return 0
    return int(wait) + 1 if wait > 0 else 0


def _ping_prompt(registry_path=None) -> str:
    registry = llm_client.load_registry(registry_path)
    entry = next((s for s in registry["scenarios"] if s["id"] == PING_SCENARIO), None)
    if entry is None or not entry.get("prompt_file"):
        raise llm_client.LLMError(f"сценарий {PING_SCENARIO!r} не зарегистрирован в llm-scenarios.json",
                                  llm_client.REASON_UNREGISTERED)
    path = Path(llm_client.__file__).resolve().parent / entry["prompt_file"]
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise llm_client.LLMError(f"нет файла промта проверки связи: {entry['prompt_file']}", llm_client.REASON_REGISTRY) from exc


def _ping_validate(doc) -> list:
    return [] if isinstance(doc, dict) else [f"ответ не объект JSON: {type(doc).__name__}"]


_REASON_TEXT = {
    llm_guard.REASON_BUDGET: "месячный потолок расхода исчерпан — вызов не сделан",
    llm_guard.REASON_BUDGET_UNREADABLE: "файл расхода не читается — расход неизвестен, вызов не сделан",
}


def ping(*, data, environ=None, catalog_path=None, registry_path=None, now=None, transport=None, call=None,
         journal=None, clock=time.monotonic, today=None, prices_fetch=None):
    """«Проверить связь» → (код, тело). 200 {ok: true, model, provider, ms, tokens_in, tokens_out, cost_rub, price_set};
    409 — нечем звонить (нет каталога, роли, ключа, реестра) или бюджет не пускает; 429 — чаще раза в минуту
    (retry_after); 502 — провайдер не ответил или ответ не прошёл проверку. Значение ключа в тело не попадает."""
    env = os.environ if environ is None else environ
    now = now or datetime.now(MSK)
    catalog, cat_error = _load_catalog(catalog_path, env)
    secrets = _secrets(catalog, env)

    def done(code, body):
        return code, _scrub(body, secrets)

    if catalog is None:
        return done(409, {"ok": False, "reason": "catalog", "error": f"каталог моделей не читается: {cat_error}"})
    provider = _role(catalog, PING_ROLE)
    if provider is None:
        return done(409, {"ok": False, "reason": "role",
                          "error": f"в каталоге моделей нет роли {PING_ROLE!r} — проверке связи нечем звонить"})
    if not env.get(provider["api_key_env"], ""):
        return done(409, {"ok": False, "reason": "key",
                          "error": f"ключа нет: переменная {provider['api_key_env']} в контейнере пуста"})
    try:
        prompt = _ping_prompt(registry_path)
        budget = make_budget(data, catalog, today=today)
    except (llm_client.LLMError, ValueError, InvalidOperation) as exc:
        return done(409, {"ok": False, "reason": "config", "error": str(exc)})
    with _lock:
        st = _read_state(data)
        wait = _ping_wait(st, now)
        if wait:
            return done(429, {"ok": False, "reason": "rate", "retry_after": wait,
                              "error": f"проверка связи — не чаще раза в минуту: можно снова через {wait} с"})
        st["ping_at"] = _now_iso(now)
        _write_state(data, st)
    ping_catalog = {k: v for k, v in catalog.items() if k != "scenarios"}
    ping_catalog["scenario_providers"] = {PING_SCENARIO: PING_ROLE}     # привязка только на этот вызов, llm.json не меняется
    table = refresh_prices(data, catalog, now=now, fetch=prices_fetch)
    estimate, price_for = pricing_for(provider, table)
    started = clock()
    result = llm_guard.guarded_call(
        PING_SCENARIO, prompt, budget=budget, prices=estimate, price_for=price_for,
        settings={"llm_enabled": True},          # явное действие человека: разрешено и при выключенном API
        validate=_ping_validate, estimate_tokens=(PING_ESTIMATE_TOKENS_IN, provider["max_tokens"]),
        call=call, journal=journal, catalog=ping_catalog, registry_path=registry_path, environ=env, transport=transport)
    ms = int((clock() - started) * 1000)
    source = result.get("price_source") or estimate.get("source")
    price_set = source != SRC_NONE
    if result.get("ok"):
        code, body = 200, {"ok": True, "role": PING_ROLE, "model": result.get("model"), "provider": result.get("provider"),
                           "ms": ms, "tokens_in": result.get("tokens_in"), "tokens_out": result.get("tokens_out"),
                           "cost_rub": result.get("cost_rub"), "price_set": price_set, "price_source": source,
                           "at": _now_iso(now)}
    else:
        reason = result.get("reason") or "error"
        error = _REASON_TEXT.get(reason) or result.get("error") or "; ".join(result.get("violations") or []) or "вызов не удался"
        if reason == llm_guard.REASON_VALIDATION:
            error = "ответ модели не прошёл проверку: " + error
        code = 409 if reason in _REASON_TEXT else 502
        body = {"ok": False, "role": PING_ROLE, "reason": reason, "error": error, "ms": ms, "at": _now_iso(now),
                "cost_rub": result.get("cost_rub"), "price_set": price_set, "price_source": source}
    body = _scrub(body, secrets)
    with _lock:
        st = _read_state(data)
        st["last_ping"] = {k: body.get(k) for k in ("ok", "at", "model", "provider", "ms", "tokens_in", "tokens_out",
                                                    "cost_rub", "price_set", "price_source", "error") if k in body}
        try:
            _write_state(data, st)
        except OSError:
            pass
    return code, body
