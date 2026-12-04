#!/usr/bin/env python3
"""
hub_settings.py — режим сайта «с ИИ / без ИИ» для скриптов-писателей Claude-Memory (hub-settings@1).

Флаг пишет только hub-api в `Claude-Memory/_hub/settings.json`. Скрипт на локальной машине
читает его **сначала по сети** (переменные окружения `HUB_URL` — адрес сайта, `HUB_AUTH` — значение заголовка
авторизации), **иначе из файла зеркала** хранилища. Нет ни файла, ни сети — режим `on` (обратная совместимость).
Файл на зеркале может отставать от хранилища: если `updated_at` старше `max_age_days`, модуль предупреждает в stderr.

  ai_mode(path, max_age_days=7)        → "on" | "off"; path — корень Claude-Memory или любой путь внутри него
  require_ai(path, script, action="запись")
                                       → при "off" печатает причину в stderr и завершает процесс кодом 3;
                                         для писателей, чей вход — вывод модели (гейт по происхождению входа);
                                         при доступной сети дополнительно сверяет зеркало с хранилищем (mirror_lag) —
                                         отстаёт → код 4, запись не делается
  guard_mirror(path, script, action="запись", zones=None)
                                       → только сверка зеркала (без проверки режима): отстаёт → код 4, нельзя проверить
                                         → молча None. Зовут писатели группы Б (вход от владельца: decision_write owner,
                                         apply_condition --by owner, security_attrs set, known_splits CLI, intake,
                                         audit_history spending/trip/balances) прямо перед записью; `--force`-подобные флаги не обходят
  mirror_lag(path, hours=6, zones=None) → None, если проверить нельзя (нет HUB_URL/HUB_AUTH или сайт не ответил);
                                         иначе {"checked", "behind": [пути, где зеркало не совпало с хранилищем], "truncated"}
  find_root(path)                      → корень Claude-Memory по маркерам (`_hub/`, `Portfolio/` + `INDEX.md`, имя
                                         `Claude-Memory`) или None
  read(path)                           → {"ai_mode", "source": network|file|default, "settings", "stale": bool}
  checks(path)                         → {"library", "deadlines", "health", "food", "money", "archive", "reports": bool} — переключатели фоновых
                                         проверок hub-notify (хаб → «Настройки» → «Проверки»); нет поля, ключа, файла или
                                         сети — включено
  llm_enabled(path)                    → bool — включена ли модель через API (хаб → «Настройки» → «API»); включает
                                         только явное true; нет поля, файла или сети — false. От ai_mode не зависит
  monitor(path)                        → секция `monitor` (хаб → «Настройки» → «Монитор»): числа и переключатели монитора
                                         событий; недостающее и негодное — MONITOR_DEFAULTS; проценты — Decimal, сроки —
                                         int; нет секции, файла или сети — всё по умолчанию
  monitor_llm_news(path)               → bool — «Разбор новостей моделью» включён И включён общий переключатель API
  memo(path)                           → {"horizon_years": int, "day_max": int} — срок проверки тезиса (1…10 лет, по
                                         умолчанию 2; поле в файле допускает сервер) и предел разборов в сутки (1…50, по
                                         умолчанию 12; хаб → «Настройки» → «API»); секция `memo`
  llm_balance_warn_rub(path)           → Decimal — порог остатка на счёте провайдера (₽), ниже — находка и push;
                                         нет поля, файла или сети — LLM_BALANCE_WARN_DEFAULT (100)
  llm_runway_warn_days(path)           → int — порог запаса в днях (остаток ÷ средний расход в день за 7 дней);
                                         нет поля — LLM_RUNWAY_WARN_DEFAULT (7)

В репозитории модуль лежит в `_shared-references/`, в упакованном скилле — в `scripts/` (pack.sh кладёт по импорту).
Зависимости: stdlib.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "hub-settings@1"
FILE_REL = Path("_hub") / "settings.json"
MODES = ("on", "off")
CHECKS = ("library", "deadlines", "health", "food", "money", "archive", "reports", "llm")   # портфель (2) + страницы «Здоровье», «Еда», «Деньги» + архив Claude-Memory + таблица отчётов (RPT-FEED)
EXIT_OFF = 3
EXIT_LAG = 4
LAG_HOURS = 6
_MSK = timezone(timedelta(hours=3))
_NET_TIMEOUT = 3.0


def find_root(path) -> Path | None:
    """Корень Claude-Memory: сам путь или ближайший предок с `_hub/`, с `Portfolio/` и `INDEX.md`, либо с именем
    `Claude-Memory`. Файл → от его папки."""
    p = Path(os.path.expanduser(str(path))).resolve()
    if p.is_file():
        p = p.parent
    for cand in (p, *p.parents):
        if cand.name == "Claude-Memory" or (cand / "_hub").is_dir() or ((cand / "Portfolio").is_dir() and (cand / "INDEX.md").is_file()):
            return cand
    return None


def _parse(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA or doc.get("ai_mode") not in MODES:
        raise ValueError(f"ожидается {SCHEMA} с ai_mode on|off")
    return doc


def _read_network() -> dict | None:
    url, auth = os.environ.get("HUB_URL", "").rstrip("/"), os.environ.get("HUB_AUTH", "")
    if not url or not auth:
        return None
    req = urllib.request.Request(url + "/api/hub/settings", headers={"Authorization": auth, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_NET_TIMEOUT) as r:
            body = json.loads(r.read().decode("utf-8"))
        return _parse(body.get("settings"))
    except Exception:   # сеть, 403, формат — всё одинаково: падаем на файл зеркала
        return None


def _read_file(root: Path | None) -> dict | None:
    if root is None:
        return None
    p = root / FILE_REL
    if not p.is_file():
        return None
    try:
        return _parse(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        print(f"⚠ {p}: файл флага не читается ({exc}) — считаю режим «с ИИ»", file=sys.stderr)
        return None


def _stale(settings: dict, max_age_days: int) -> bool:
    upd = settings.get("updated_at")
    if not isinstance(upd, str) or len(upd) < 19:
        return False
    try:
        t = datetime.fromisoformat(upd)
    except ValueError:
        return False
    if t.tzinfo is None:
        t = t.replace(tzinfo=_MSK)
    return datetime.now(_MSK) - t > timedelta(days=max_age_days)


def read(path, max_age_days: int = 7) -> dict:
    """Режим и откуда он взят. Сеть → файл зеркала → по умолчанию `on`."""
    net = _read_network()
    if net is not None:
        return {"ai_mode": net["ai_mode"], "source": "network", "settings": net, "stale": False}
    root = find_root(path)
    doc = _read_file(root)
    if doc is not None:
        stale = _stale(doc, max_age_days)
        if stale:
            print(f"⚠ флаг режима на зеркале от {doc.get('updated_at')} — старше {max_age_days} дн.; "
                  f"сверь с сайтом (хаб → «Режим») или задай HUB_URL/HUB_AUTH", file=sys.stderr)
        return {"ai_mode": doc["ai_mode"], "source": "file", "settings": doc, "stale": stale}
    return {"ai_mode": "on", "source": "default", "settings": None, "stale": False}


def ai_mode(path, max_age_days: int = 7) -> str:
    return read(path, max_age_days)["ai_mode"]


def checks(path, max_age_days: int = 7) -> dict:
    """Переключатели фоновых проверок: {имя: bool} по CHECKS. Чужие ключи и не-bool значения не учитываются —
    такая проверка считается включённой (выключает только явное false)."""
    raw = (read(path, max_age_days).get("settings") or {}).get("checks")
    raw = raw if isinstance(raw, dict) else {}
    return {k: raw.get(k) is not False for k in CHECKS}


def llm_enabled(path, max_age_days: int = 7) -> bool:
    """Модель через API включена только явным `llm_enabled: true` (то же правило, что `llm_client.llm_enabled`);
    файл до появления поля, нет файла или сети — выключено."""
    return (read(path, max_age_days).get("settings") or {}).get("llm_enabled") is True


# ⚠ SYNC: те же значения и пределы — HUB_MONITOR_DEFAULT / HUB_MONITOR_PCT_RANGE / HUB_MONITOR_DAYS_RANGE в
# tools/hosting/api/server.py (сторож — tools/tests/test_hub_monitor_settings.py). Проценты в файле — строки («3», «0.5»).
SIGMA_K_LEGACY = ("2.5", "2.50")     # прежнее значение по умолчанию порога собственного движения (до 28.11.2026)
MONITOR_DEFAULTS = {
    "enabled": True,            # монитор событий: утренний и дневной проходы (JOBS_OFF=monitor в compose сильнее)
    "llm_news": False,          # проход 2 — разбор новостей моделью (действует только при llm_enabled)
    "row_pct": {"stock": "3", "bond": "3", "fund": "3"},     # порог строки на «Действиях», % движения цены
    "push_pct": {"stock": "5", "bond": "3", "fund": "5"},    # порог push дневной проверки, %
    "push_jump": True,          # push при скачке цены бумаги
    "push_market": True,        # сводный push при движении рынка
    "bond_days": 14,            # календарь облигаций: оферта, погашение, амортизация в ближайшие N дней
    "cond_days": 7,             # срок условия в ближайшие N дней
    "cash_flag": True,          # флаг «много свободных денег»
    "cash_pct": "3",            # порог флага: доля свободных денег в стоимости портфеля, %
    "feeds_all": True,          # ленты эмитента каждое утро по ВСЕМ эмитентам с лентой (false — только с поводом и давние)
    "ratings": True,            # кредитные рейтинги облигаций кодом (monitor_ratings: биржа и сверочный источник, раз в ratings_days)
    "ratings_days": 7,          # рейтинг бумаги — раз в N дней (1…60)
    "push_rating": True,        # push при понижении или отзыве рейтинга (вид rating_change)
    "ratings_verify": False,    # сверочный источник рейтингов: выключен, пока доступ не подтверждён
    "sigma_k": "3",             # собственное движение бумаги: |остаток| ≥ k·σ (monitor_factors, признак own_move, без push)
    # выключатели шагов утреннего прохода (monitor_job.STEP_KEYS; cash_flag и ratings — выше); все включены
    "prices": True,             # сигналы движения цены за день (шаг 1)
    "cond_deadlines": True,     # сроки условий по бумагам (шаг 3)
    "report_signals": True,     # вышедшие отчёты по бумагам (шаг 4, кэш таблицы отчётов)
    "liquidity": True,          # дни выхода из позиции (шаг 4б, liquidity.py)
    "default_flags": True,      # признаки дефолта биржи (шаг 5в, monitor_default_flags.py)
    "factors": True,            # разложение движения цены и собственное движение (после прохода, monitor_factors)
    "push_default": True,       # push при появлении признака дефолта биржи (вид default_flag)
    "bond_calendar": True,      # график облигаций и сроки оферт (шаг 2, кэш monitor-bonds.json)
    "limits": True,             # лимиты на эмитента (шаг 5б, monitor_limits.py; в его блок пишутся и признаки дефолта)
    "feeds": True,              # ленты эмитента, кандидаты плана и окно новостей (шаги 5, 5в, 6; проход 2 читает ленты)
    # фоновые задачи портфеля уведомителя (notifier.JOB_SWITCH): выключенная не запускается; все включены
    "job_rules_state": True,    # ряд «состояние правил» (rules_state, 09:00)
    "job_facts": True,          # набор фактов и отбор (facts_pack, 09:10)
    "job_spread": True,         # разброс по истории цен (monitor_spread, 09:20)
    "job_valuation": True,      # архив оценки «на дату» (valuation_archive, 19:45)
    "job_bond_ratings": True,   # рейтинги выпусков рынка (valuation_ratings, 22:30)
}
MONITOR_PCT_RANGE = ("0.5", "50")
MONITOR_DAYS_RANGE = (1, 60)
MONITOR_SIGMA_RANGE = ("1", "5")
MONITOR_CLASSES = ("stock", "bond", "fund")
MONITOR_BOOLS = ("enabled", "llm_news", "push_jump", "push_market", "cash_flag", "feeds_all", "ratings", "push_rating", "ratings_verify",
                 "prices", "cond_deadlines", "report_signals", "liquidity", "default_flags", "factors",
                 "push_default", "bond_calendar", "limits", "feeds",
                 "job_rules_state", "job_facts", "job_spread", "job_valuation", "job_bond_ratings")


def _pct(v, default):
    from decimal import Decimal, InvalidOperation
    try:
        d = Decimal(str(v).replace(",", "."))
    except (InvalidOperation, ValueError):
        return Decimal(default)
    lo, hi = (Decimal(x) for x in MONITOR_PCT_RANGE)
    return d if d.is_finite() and lo <= d <= hi else Decimal(default)


def _sigma(v, default):
    """Порог собственного движения k: Decimal 1…5; негодное — по умолчанию."""
    from decimal import Decimal, InvalidOperation
    try:
        d = Decimal(str(v).replace(",", "."))
    except (InvalidOperation, ValueError):
        return Decimal(default)
    lo, hi = (Decimal(x) for x in MONITOR_SIGMA_RANGE)
    return d if d.is_finite() and lo <= d <= hi else Decimal(default)


def monitor_from(raw) -> dict:
    """Секция `monitor` файла (или None) → полные настройки монитора: недостающее и негодное — по умолчанию."""
    raw = raw if isinstance(raw, dict) else {}
    D = MONITOR_DEFAULTS
    out = {k: (raw[k] if isinstance(raw.get(k), bool) else D[k]) for k in MONITOR_BOOLS}
    for k in ("row_pct", "push_pct"):
        src = raw.get(k) if isinstance(raw.get(k), dict) else {}
        out[k] = {c: _pct(src.get(c, D[k][c]), D[k][c]) for c in MONITOR_CLASSES}
    out["cash_pct"] = _pct(raw.get("cash_pct", D["cash_pct"]), D["cash_pct"])
    # Переключателя порога на экране нет (решение владельца), поэтому «2.5» в файле настроек — не выбор владельца, а
    # прежнее значение по умолчанию, которое сервер записал при сохранении других настроек. С 28.11 по умолчанию 3 —
    # сохранённое прежнее значение читается как новое; любое другое число из файла действует как записано.
    sk = raw.get("sigma_k", D["sigma_k"])
    if str(sk).strip().replace(",", ".") in SIGMA_K_LEGACY:
        sk = D["sigma_k"]
    out["sigma_k"] = _sigma(sk, D["sigma_k"])
    lo, hi = MONITOR_DAYS_RANGE
    for k in ("bond_days", "cond_days", "ratings_days"):
        v = raw.get(k)
        out[k] = v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else D[k]
    return out


def monitor(path, max_age_days: int = 7) -> dict:
    """Настройки монитора событий из `_hub/settings.json` (секция monitor); нет файла или секции — MONITOR_DEFAULTS."""
    return monitor_from((read(path, max_age_days).get("settings") or {}).get("monitor"))


def monitor_llm_news(path, max_age_days: int = 7) -> bool:
    """Разбор новостей моделью (проход 2 монитора): включает только `monitor.llm_news: true` при `llm_enabled: true`.
    Читает проход 2 монитора (tools/hosting/notify/monitor_events.py)."""
    s = read(path, max_age_days).get("settings") or {}
    return s.get("llm_enabled") is True and monitor_from(s.get("monitor"))["llm_news"] is True


# Разбор акции после повода (memo_pack.py, memo_run.py, hub-notify): срок проверки тезиса в годах — планка «ОФЗ на этом
# сроке» (поле в файле допускает сервер, со страницы не пишется); day_max — предел разборов в сутки на все бумаги
# («Настройки → API»). ⚠ SYNC: те же значения — HUB_MEMO_DEFAULT / HUB_MEMO_HORIZON_RANGE / HUB_MEMO_DAY_MAX_RANGE в
# tools/hosting/api/server.py (сторож — tools/tests/test_memo_pack.py).
MEMO_DEFAULTS = {"horizon_years": 2, "day_max": 12}
MEMO_HORIZON_RANGE = (1, 10)
MEMO_DAY_MAX_RANGE = (1, 50)


def _memo_int(raw, name, rng):
    """Целое поле секции memo в пределах rng → число; нет, не целое, bool, вне пределов → None."""
    v = raw.get(name) if isinstance(raw, dict) else None
    return v if isinstance(v, int) and not isinstance(v, bool) and rng[0] <= v <= rng[1] else None


def memo_from(raw) -> dict:
    """Секция `memo` файла (или None) → {horizon_years: int, day_max: int}; недостающее и негодное — по умолчанию."""
    h, d = _memo_int(raw, "horizon_years", MEMO_HORIZON_RANGE), _memo_int(raw, "day_max", MEMO_DAY_MAX_RANGE)
    return {"horizon_years": MEMO_DEFAULTS["horizon_years"] if h is None else h,
            "day_max": MEMO_DEFAULTS["day_max"] if d is None else d}


def memo_day_max_explicit(raw):
    """Предел разборов в сутки, если поле явно есть в секции `memo` и годно (1…50); иначе None — тогда действует окружение
    hub-notify (MEMO_DAY_MAX, по умолчанию 12)."""
    return _memo_int(raw, "day_max", MEMO_DAY_MAX_RANGE)


def memo(path, max_age_days: int = 7) -> dict:
    """Настройки разбора акции из `_hub/settings.json` (секция memo); нет файла или секции — MEMO_DEFAULTS."""
    return memo_from((read(path, max_age_days).get("settings") or {}).get("memo"))


# ⚠ SYNC: те же значения и пределы — HUB_LLM_BALANCE_* / HUB_LLM_RUNWAY_* в tools/hosting/api/server.py
# (сторож — tools/tests/test_monitor_events.py). Рубли в файле — строка («100», «50.5»), дни — целое.
LLM_BALANCE_WARN_DEFAULT = "100"
LLM_BALANCE_WARN_RANGE = ("0", "100000")
LLM_RUNWAY_WARN_DEFAULT = 7
LLM_RUNWAY_WARN_RANGE = (1, 60)


def llm_balance_warn_from(settings):
    """Порог остатка у провайдера из словаря настроек (или None) → Decimal; негодное — по умолчанию."""
    from decimal import Decimal, InvalidOperation
    v = (settings or {}).get("llm_balance_warn_rub") if isinstance(settings, dict) else None
    try:
        d = Decimal(str(v).replace(",", ".")) if v is not None and not isinstance(v, bool) else None
    except (InvalidOperation, ValueError):
        d = None
    lo, hi = (Decimal(x) for x in LLM_BALANCE_WARN_RANGE)
    return d if d is not None and d.is_finite() and lo <= d <= hi else Decimal(LLM_BALANCE_WARN_DEFAULT)


def llm_runway_warn_from(settings):
    """Порог запаса в днях из словаря настроек (или None) → int; негодное — по умолчанию."""
    v = (settings or {}).get("llm_runway_warn_days") if isinstance(settings, dict) else None
    lo, hi = LLM_RUNWAY_WARN_RANGE
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else LLM_RUNWAY_WARN_DEFAULT


def llm_balance_warn_rub(path, max_age_days: int = 7):
    """Порог остатка на счёте провайдера, ₽ (Decimal): ниже — находка «llm» и push об остатке."""
    return llm_balance_warn_from(read(path, max_age_days).get("settings"))


def llm_runway_warn_days(path, max_age_days: int = 7) -> int:
    """Порог запаса в днях: средств у провайдера меньше чем на столько дней — находка и push."""
    return llm_runway_warn_from(read(path, max_age_days).get("settings"))


def mirror_lag(path, hours: int = LAG_HOURS, zones=None) -> dict | None:
    """Сверка зеркала с хранилищем: файлы, изменённые в хранилище за последние `hours` часов (список изменений с sha256),
    против файлов зеркала; `zones` — только пути с этими префиксами (зона скрипта: ("Portfolio", "scenarios") у
    портфельных, ("Health",) у здоровья …), None — все. Отставать могут только файлы, которые пишет сайт, поэтому
    зона сужает проверку без потери защиты. None — проверить нельзя (нет HUB_URL/HUB_AUTH, нет корня, сайт не ответил)."""
    import hashlib
    url, auth = os.environ.get("HUB_URL", "").rstrip("/"), os.environ.get("HUB_AUTH", "")
    root = find_root(path)
    if not url or not auth or root is None:
        return None
    since = (datetime.now(_MSK) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S+03:00")
    req = urllib.request.Request(url + "/api/hub/changes?since=" + urllib.parse.quote(since),
                                 headers={"Authorization": auth, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_NET_TIMEOUT * 4) as r:
            body = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    files = body.get("files") if isinstance(body, dict) else None
    if not isinstance(files, list):
        return None
    if zones:
        zs = tuple(z.rstrip("/") + "/" for z in zones)
        files = [f for f in files if ((f or {}).get("path") or "").startswith(zs)]
    behind = []
    for f in files:
        rel, sha = (f or {}).get("path") or "", (f or {}).get("sha256")
        if not rel or not sha:
            continue
        local = root / rel
        try:
            ok = local.is_file() and hashlib.sha256(local.read_bytes()).hexdigest() == sha
        except OSError:
            ok = False
        if not ok:
            behind.append(rel)
    return {"checked": len(files), "behind": behind, "truncated": bool(body.get("truncated"))}


def guard_mirror(path, script: str, action: str = "запись", zones=None) -> dict | None:
    """Отстающее зеркало — stderr и выход кодом EXIT_LAG; проверить нельзя — молча None (запись идёт)."""
    lag = mirror_lag(path, zones=zones)
    if lag and lag["behind"]:
        shown = ", ".join(lag["behind"][:5]) + (" …" if len(lag["behind"]) > 5 else "")
        print(f"✗ локальное зеркало отстаёт от сервера: {len(lag['behind'])} файл(ов) не совпадают ({shown}). {script} — {action} "
              f"не выполняется, иначе запись пойдёт поверх устаревшей копии. Дождись окончания синхронизации и повтори.",
              file=sys.stderr)
        raise SystemExit(EXIT_LAG)
    return lag


def require_ai(path, script: str, action: str = "запись", zones=None) -> dict:
    """Гейт писателя с входом от модели: при `off` — stderr и выход кодом EXIT_OFF; при доступной сети — ещё и сверка
    зеркала (guard_mirror, код EXIT_LAG); иначе возвращает read()."""
    info = read(path)
    if info["ai_mode"] == "off":
        since = (info["settings"] or {}).get("off_since") or "?"
        print(f"✗ сайт в режиме «без ИИ» (с {since}): {script} — {action} в Claude-Memory не выполняется, "
              f"правки идут с сайта. Вернуть режим «с ИИ»: хаб → «Режим» → «Вернуться к ИИ».", file=sys.stderr)
        raise SystemExit(EXIT_OFF)
    guard_mirror(path, script, action, zones)
    return info


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    info = read(argv[0])
    print(json.dumps({"ai_mode": info["ai_mode"], "source": info["source"], "stale": info["stale"],
                      "root": str(find_root(argv[0]) or "")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
