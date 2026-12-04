"""Предохранитель вызовов LLM с сайта: месячный бюджет и проверки ответа модели.

Три слоя, все детерминированные и без сети:
  A. `Budget` — месячный счётчик расхода в одном JSON-файле (`llm-budget@1`). Потолок
     исчерпан или файл битый — вызов модели не делается вовсе. Битый файл никогда не
     обнуляется молча: расход неизвестен, значит платить нельзя.
  B. Проверки ответа — чистые функции, возвращают список нарушений (пустой = ок):
     схема, дословная цитата из источника, числа из разрешённого набора, URL только на
     разрешённые внешние хосты. Придуманная цитата, лишнее поле или число «из головы»
     отбраковываются, а не доходят до пользователя.
  C. `guarded_call` — порядок: бюджет → вызов клиента → запись фактического расхода →
     разбор JSON → проверки. Расход пишется сразу после успешного вызова, до проверок:
     деньги потрачены, даже если ответ забракован; пустой ответ при оплаченных токенах — тоже.
     Расход копится и по сценариям месяца (`by_scenario`, ключ — id сценария реестра), итог прошлого
     месяца — `prev_month`.

Деньги и числа — только `Decimal` (JSON читается с `parse_float=Decimal`); в файле бюджета
сумма — строка, float там не появляется. Писатель один (hub-notify), поэтому достаточно
`threading.Lock` внутри процесса; запись атомарна: временный файл в той же папке + `os.replace`.

Журнал — тот же `llm_client._journal`, что у клиента (jobs.log, ошибка журнала не роняет вызов).
`import notifier` здесь запрещён. Только stdlib.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
import threading
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

import llm_client

SCHEMA_BUDGET = "llm-budget@1"
WARN_SHARE = Decimal("0.8")
MILLION = Decimal(1_000_000)
_MONEY_FILE = Decimal("0.000001")     # в файле — 6 знаков: копеечное округление каждого вызова копило бы ошибку
DAYS_KEEP = 40                        # расход по дням (by_day) — для среднего за 7 дней («хватит на N дней»)
OTHER_SCENARIO = "прочее"             # ключ by_scenario для вызова без сценария
# регулярные траты — сценарии этого раздела (поле section реестра llm-scenarios.json): по ним одним считается запас «хватит
# на N дней»; остальные разделы — разовые вызовы владельца, для прогноза шум. Потолок месяца считает весь расход
REGULAR_SECTION = "Портфель"

REASON_BUDGET = "budget_exceeded"
REASON_BUDGET_UNREADABLE = "budget_unreadable"
REASON_VALIDATION = "validation_failed"


class BudgetError(Exception):
    """Файл бюджета нечитаем или не пишется: расход неизвестен — LLM не вызывается."""


def _dec(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    try:
        return Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError(f"не число: {value!r}") from exc


def cost_rub(tokens_in, tokens_out, price_in_per_million, price_out_per_million) -> Decimal:
    """Стоимость вызова в рублях: токены × цена за миллион, без округления."""
    return (Decimal(int(tokens_in)) * _dec(price_in_per_million)
            + Decimal(int(tokens_out)) * _dec(price_out_per_million)) / MILLION


def _money(value: Decimal, places: str = "0.01") -> str:
    return str(value.quantize(Decimal(places)))


def _scenarios_in(raw) -> dict:
    """by_scenario из файла → {сценарий: {"rub": Decimal, "calls": int}}; нет поля — пусто, не та форма — ValueError."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("by_scenario — объект")
    out = {}
    for key, row in raw.items():
        if not isinstance(row, dict):
            raise ValueError(f"by_scenario.{key} — объект {{rub, calls}}")
        rub, calls = _dec(row.get("rub", 0)), int(row.get("calls", 0))
        if rub < 0 or calls < 0:
            raise ValueError(f"by_scenario.{key}: отрицательные значения")
        out[str(key)] = {"rub": rub, "calls": calls}
    return out


def _scenarios_out(rows) -> dict:
    return {k: {"rub": _money(v["rub"], "0.000001"), "calls": v["calls"]} for k, v in sorted((rows or {}).items())}


_PATH_LOCKS: dict = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _lock_for(path: Path):
    """Один замок на путь файла бюджета для всех объектов Budget процесса: маршруты строят Budget на каждый вызов, и у
    замка на объект чтение-изменение-запись budget.json между потоками теряла бы записи."""
    key = os.path.abspath(path)
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.RLock())


class Budget:
    """Месячный счётчик расхода. `path` и `today` инъецируются (контейнер — /data/llm/budget.json)."""

    def __init__(self, path, monthly_cap_rub, *, today=None):
        self.path = Path(path)
        self.cap = _dec(monthly_cap_rub)
        if self.cap <= 0:
            raise ValueError("monthly_cap_rub должен быть больше нуля")
        self._today = today
        self._lock = _lock_for(self.path)

    def _month(self, day=None) -> str:
        """Месяц дня `day` (строка ГГГГ-ММ-ДД); не задан — по часам. Операция берёт день ОДИН раз и передаёт сюда, чтобы
        месяц и день записи не разошлись, если полночь пришлась между чтениями."""
        if day is None:
            day = self._date()
        return day[:7]

    def _date(self) -> str:
        day = self._today() if callable(self._today) else (self._today or date.today())
        return day[:10] if isinstance(day, str) else day.isoformat()

    def _load(self, day=None) -> dict:
        """Состояние текущего месяца. Нет файла — ноль; чужой месяц — ноль; битый — BudgetError. Расход по дням (by_day)
        переживает смену месяца: среднее за 7 дней не обнуляется первого числа. Расход по сценариям (by_scenario) копится
        за месяц; при смене месяца итог завершившегося месяца уходит в prev_month (хранится один прошлый месяц)."""
        month = self._month(day)
        fresh = {"month": month, "spent": Decimal(0), "calls": 0, "refused": 0, "last_call_at": None, "by_day": {},
                 "by_scenario": {}, "prev_month": None, "by_day_regular": {}, "regular_since": None}
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return fresh
        except OSError as exc:
            raise BudgetError(f"файл бюджета не читается: {self.path}: {exc}") from exc
        try:
            doc = json.loads(raw, parse_float=Decimal)
            if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_BUDGET:
                raise ValueError("не llm-budget@1")
            doc_month = doc["month"]
            spent = _dec(doc["spent_rub"])
            calls = int(doc.get("calls", 0))
            refused = int(doc.get("refused", 0))
            last_call_at = doc.get("last_call_at")       # поля нет в файлах до 24.11 — None
            if not isinstance(doc_month, str) or spent < 0 or calls < 0 or refused < 0:
                raise ValueError("недопустимые значения")
            if last_call_at is not None and not isinstance(last_call_at, str):
                raise ValueError("last_call_at — строка или null")
            by_day = {str(k): _dec(v) for k, v in (doc.get("by_day") or {}).items()}   # поля нет в файлах до 1.39.0
            # регулярный расход по дням и дата начала его учёта (полей нет в файлах до разбивки — None/пусто)
            by_day_regular = {str(k): _dec(v) for k, v in (doc.get("by_day_regular") or {}).items()}
            regular_since = doc.get("regular_since")
            if regular_since is not None:
                date.fromisoformat(regular_since)                                    # не дата — ValueError/TypeError
            by_scenario = _scenarios_in(doc.get("by_scenario"))                     # поля нет в файлах до разбивки
            prev = doc.get("prev_month")
            if prev is not None:
                if not isinstance(prev, dict) or not isinstance(prev.get("month"), str):
                    raise ValueError("prev_month — объект с month или null")
                prev = {"month": prev["month"], "spent": _dec(prev.get("spent", 0)), "calls": int(prev.get("calls", 0)),
                        "by_scenario": _scenarios_in(prev.get("by_scenario"))}
        except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
            raise BudgetError(f"файл бюджета повреждён: {self.path}: {exc}") from exc
        if doc_month != month:
            # дата вызова и дни переживают смену месяца; итог завершившегося месяца — в prev_month (разбивка до этого
            # обновления не копилась: by_scenario у такого месяца пуст, сумма и вызовы — общие)
            return {**fresh, "last_call_at": last_call_at, "by_day": by_day, "by_day_regular": by_day_regular,
                    "regular_since": regular_since,
                    "prev_month": {"month": doc_month, "spent": spent, "calls": calls, "by_scenario": by_scenario}}
        return {"month": month, "spent": spent, "calls": calls, "refused": refused, "last_call_at": last_call_at,
                "by_day": by_day, "by_scenario": by_scenario, "prev_month": prev, "by_day_regular": by_day_regular,
                "regular_since": regular_since}

    def _save(self, st: dict, day=None) -> None:
        doc = {"schema": SCHEMA_BUDGET, "month": st["month"], "spent_rub": _money(st["spent"], "0.000001"),
               "calls": st["calls"], "refused": st["refused"], "last_call_at": st.get("last_call_at"),
               "by_day": {k: _money(v, "0.000001") for k, v in sorted((st.get("by_day") or {}).items())[-DAYS_KEEP:]},
               "by_scenario": _scenarios_out(st.get("by_scenario")),
               "by_day_regular": {k: _money(v, "0.000001")
                                  for k, v in sorted((st.get("by_day_regular") or {}).items())[-DAYS_KEEP:]},
               # с какого дня копится by_day_regular: ставится при первой записи файла этой версией и не меняется
               "regular_since": st.get("regular_since") or day or self._date()}
        prev = st.get("prev_month")
        if prev:
            doc["prev_month"] = {"month": prev["month"], "spent": _money(prev["spent"], "0.000001"), "calls": prev["calls"],
                                 "by_scenario": _scenarios_out(prev.get("by_scenario"))}
        tmp_name = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, self.path)
            tmp_name = None
        except OSError as exc:
            raise BudgetError(f"файл бюджета не пишется: {self.path}: {exc}") from exc
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def _level(self, spent: Decimal) -> str:
        share = spent / self.cap
        return "blocked" if share >= 1 else "warn" if share >= WARN_SHARE else "ok"

    def state(self) -> dict:
        """{month, spent_rub, cap_rub, share, level, calls, refused, last_call_at}; нечитаемый файл — BudgetError."""
        with self._lock:
            st = self._load()
        return {"month": st["month"], "spent_rub": _money(st["spent"]), "spent_rub_exact": _money(st["spent"], "0.000001"), "cap_rub": _money(self.cap),
                "share": (st["spent"] / self.cap).quantize(Decimal("0.0001")), "level": self._level(st["spent"]),
                "calls": st["calls"], "refused": st["refused"], "last_call_at": st["last_call_at"]}

    def allow(self, estimate_rub=Decimal(0)) -> bool:
        """false: потолок исчерпан, spent + оценка его превысит, или файл нечитаем."""
        try:
            with self._lock:
                spent = self._load()["spent"]
        except BudgetError:
            return False
        if self._level(spent) == "blocked":
            return False
        return spent + _dec(estimate_rub) <= self.cap

    def readable(self) -> bool:
        try:
            with self._lock:
                self._load()
            return True
        except BudgetError:
            return False

    def record(self, cost, *, at=None, scenario=None, regular=False) -> None:
        """Добавить расход вызова, увеличить счётчик вызовов и запомнить время вызова (at — строка ISO;
        по умолчанию — сейчас по часам контейнера, часовой пояс задаёт compose). scenario — id сценария реестра:
        расход и вызов копятся ещё и в by_scenario месяца; без сценария — под ключом OTHER_SCENARIO. regular — вызов
        регулярных трат (сценарий раздела REGULAR_SECTION): расход дня копится ещё и в by_day_regular."""
        with self._lock:
            day = self._date()                 # день и месяц записи — из одного чтения часов
            st = self._load(day)
            st["spent"] += _dec(cost)
            st["calls"] += 1
            key = str(scenario) if scenario else OTHER_SCENARIO
            row = st.setdefault("by_scenario", {}).setdefault(key, {"rub": Decimal(0), "calls": 0})
            row["rub"] += _dec(cost)
            row["calls"] += 1
            st.setdefault("by_day", {})[day] = st["by_day"].get(day, Decimal(0)) + _dec(cost)
            if regular:
                st["by_day_regular"][day] = st["by_day_regular"].get(day, Decimal(0)) + _dec(cost)
            st["last_call_at"] = at or datetime.now().astimezone().isoformat(timespec="seconds")
            self._save(st, day)

    def breakdown(self) -> dict:
        """Разбивка расхода по сценариям: {"current": {month, spent, calls, by_scenario}, "previous": … | None};
        суммы — Decimal, by_scenario — {сценарий: {"rub": Decimal, "calls": int}}. Нечитаемый файл — BudgetError."""
        with self._lock:
            st = self._load()
        return {"current": {"month": st["month"], "spent": st["spent"], "calls": st["calls"],
                            "by_scenario": st["by_scenario"]},
                "previous": st["prev_month"]}

    def regular_covered(self, days=7) -> bool:
        """by_day_regular покрывает целиком окно daily(days): учёт начался раньше первого дня окна (день начала — неполный:
        вызовы до обновления в нём не разнесены). Нет даты начала — False. Нечитаемый файл — BudgetError."""
        from datetime import timedelta
        today = self._date()
        with self._lock:
            since = self._load(today)["regular_since"]
        if not since:
            return False
        return date.fromisoformat(since) < date.fromisoformat(today) - timedelta(days=days - 1)

    def daily(self, days=7, *, regular=False) -> dict:
        """Расход за последние `days` календарных дней по сегодня включительно: {date: Decimal}, дни без вызовов — ноль.
        regular=True — только регулярные траты (by_day_regular). Нечитаемый файл — BudgetError."""
        from datetime import timedelta
        today = self._date()
        with self._lock:
            by = self._load(today)["by_day_regular" if regular else "by_day"]
        end = date.fromisoformat(today)
        return {(end - timedelta(days=i)).isoformat(): by.get((end - timedelta(days=i)).isoformat(), Decimal(0))
                for i in range(days - 1, -1, -1)}

    def record_refusal(self) -> None:
        """Посчитать отказ по бюджету (деньги не тратятся)."""
        with self._lock:
            st = self._load()
            st["refused"] += 1
            self._save(st)


# ---------------------------------------------------------------- проверки ответа

class _Optional:
    def __init__(self, types):
        self.types = types


def optional(types) -> _Optional:
    """Пометить поле спецификации необязательным: `{"note": optional(str)}`."""
    return _Optional(types)


def _type_ok(value, types) -> bool:
    types = types if isinstance(types, tuple) else (types,)
    if isinstance(value, bool):
        return bool in types
    if isinstance(value, int) and float in types:
        return True
    return isinstance(value, tuple(types))


def _type_names(types) -> str:
    types = types if isinstance(types, tuple) else (types,)
    return "|".join(getattr(t, "__name__", str(t)) for t in types)


def check_schema(doc, spec) -> list:
    """Объект с ровно теми полями и типами, что в spec; bool не считается int, лишние поля — нарушение."""
    if not isinstance(doc, dict):
        return [f"ответ не объект JSON: {type(doc).__name__}"]
    violations = []
    for field, wanted in spec.items():
        is_optional = isinstance(wanted, _Optional)
        types = wanted.types if is_optional else wanted
        if field not in doc:
            if not is_optional:
                violations.append(f"нет обязательного поля {field!r}")
            continue
        if not _type_ok(doc[field], types):
            violations.append(f"поле {field!r}: ждали {_type_names(types)}, получили {type(doc[field]).__name__}")
    violations += [f"лишнее поле {field!r}" for field in doc if field not in spec]
    return violations


_SPACES = re.compile(r"[\s  ]+")


def _norm_spaces(text: str) -> str:
    return _SPACES.sub(" ", text).strip()


_DECODER = json.JSONDecoder(parse_float=Decimal)


def last_json(text, want=dict):
    """Последнее JSON-значение верхнего уровня в тексте ответа (модель может написать черновик перед итогом, обернуть
    ответ ограждением ```json или пояснением) → значение | None. Скан слева направо: с каждой «{» / «[» вне уже
    разобранного значения — попытка разбора; вложенные значения разобранного не считаются; побеждает последнее.
    want — тип итога (dict по умолчанию; None — любой объект или список). Числа с точкой — Decimal."""
    text = str(text or "")
    found, i, n = None, 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "{[":
            try:
                value, end = _DECODER.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            if want is None or isinstance(value, want):
                found = value
            i = end
            continue
        i += 1
    return found


def check_quote(quote, source_text, *, min_len=8) -> list:
    """Цитата — дословная подстрока источника (после схлопывания пробелов); регистр, кавычки и ё/е не правятся."""
    if not isinstance(quote, str) or not quote.strip():
        return ["цитата пуста или не строка"]
    norm = _norm_spaces(quote)
    if len(norm) < min_len:
        return [f"цитата короче {min_len} символов"]
    if not isinstance(source_text, str) or norm not in _norm_spaces(source_text):
        return ["цитаты нет в исходном тексте дословно"]
    return []


_NUMBER = re.compile(r"[-−]?\d[\d\s  ]*(?:[.,]\d+)?")


def parse_number(text):
    """Первое число из текста как Decimal или None; пробелы-разделители тысяч и запятая-дробь
    понимаются, единицы и множители («млн ₽») отбрасываются без умножения."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, Decimal)):
        return Decimal(text)
    if isinstance(text, float):
        return Decimal(str(text))
    if not isinstance(text, str):
        return None
    match = _NUMBER.search(text)
    if not match:
        return None
    raw = _SPACES.sub("", match.group(0)).replace("−", "-").replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def check_numbers(values, allowed) -> list:
    """Каждое число из values обязано совпасть по значению с одним из allowed."""
    allowed_set = set()
    for item in allowed:
        parsed = parse_number(item)
        if parsed is not None:
            allowed_set.add(parsed)
    violations = []
    for value in values:
        parsed = parse_number(value)
        if parsed is None:
            violations.append(f"не число: {value!r}")
        elif parsed not in allowed_set:
            violations.append(f"число {value!r} не из разрешённых")
    return violations


def check_url(url, allowed_hosts) -> list:
    """Только https на разрешённый хост или его поддомен; IP, localhost, порт, userinfo — нарушение."""
    if not isinstance(url, str) or not url.strip():
        return ["URL пуст"]
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError as exc:
        return [f"URL не разобран: {exc}"]
    if parts.scheme.lower() != "https":
        return [f"схема {parts.scheme!r}: допустим только https"]
    if not host:
        return ["в URL нет хоста"]
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return ["в URL есть userinfo"]
    if port is not None:
        return [f"в URL указан порт {port}"]
    try:
        ipaddress.ip_address(host)
        return [f"хост {host!r} — IP-адрес"]
    except ValueError:
        pass
    if host == "localhost" or host.endswith(".localhost"):
        return ["localhost запрещён"]
    allowed = {h.lower().rstrip(".") for h in allowed_hosts}
    if not any(host == a or host.endswith("." + a) for a in allowed):
        return [f"хост {host!r} не из разрешённых"]
    return []


# ---------------------------------------------------------------- обёртка вызова

def is_regular(scenario, registry_path=None) -> bool:
    """Сценарий — регулярная трата: его section в реестре llm-scenarios.json равен REGULAR_SECTION. Реестр не читается,
    сценария нет в реестре или нет сценария — False (разовый)."""
    if not scenario:
        return False
    try:
        registry = llm_client.load_registry(registry_path)
    except (llm_client.LLMError, ValueError):
        return False
    entry = next((s for s in registry["scenarios"] if s.get("id") == scenario), None)
    return bool(entry) and entry.get("section") == REGULAR_SECTION


def guarded_call(scenario, prompt, *, budget, prices, settings, validate=None, estimate_tokens=(0, 0),
                 call=None, journal=None, price_for=None, plain=False, **client_kwargs) -> dict:
    """Вызов модели под бюджетом и проверками → {"ok": True, text, tokens_*, doc, cost_rub, budget, ...}
    или {"ok": False, "reason": ..., ...}. Исключений наружу не бросает.

    Отказы: budget_exceeded / budget_unreadable (клиент не вызывался), отказ клиента (как есть; расход пишется только
    если отказ несёт оплаченные токены — пустой ответ модели, тогда в ответе ещё cost_rub), validation_failed (деньги потрачены и записаны; violations — список нарушений).

    `prices` — цена для оценки ДО вызова (для роли с несколькими поставщиками — самая дорогая). `price_for(result)` —
    необязательная функция цены ПОСЛЕ вызова по фактическому поставщику: возвращает {"input","output"[, "source"]};
    без неё (или если вернула None) стоимость считается по `prices`. Источник цены — в ответе, поле price_source.
    plain=True — ответ обычный текст (сценарий с "plain": true, распознавание страниц): JSON не разбирается, doc None,
    validate(text) получает строку ответа."""
    started = time.monotonic()
    do_call = call or llm_client.run
    price_in, price_out = _dec(prices["input"]), _dec(prices["output"])
    estimate = cost_rub(estimate_tokens[0], estimate_tokens[1], price_in, price_out)

    def refuse(reason, message, **extra):
        llm_client._journal(journal, "refused", started, scenario=scenario, reason=reason, error=message)
        return {"ok": False, "reason": reason, "error": message, **extra}

    if not budget.readable():
        return refuse(REASON_BUDGET_UNREADABLE, "файл бюджета нечитаем: расход неизвестен, LLM не вызывается")
    if not budget.allow(estimate):
        try:
            budget.record_refusal()
        except BudgetError:
            pass
        return refuse(REASON_BUDGET, "месячный бюджет LLM исчерпан или оценка вызова его превысит",
                      budget=budget.state())

    result = do_call(scenario, prompt, settings=settings, journal=journal, **client_kwargs)

    def priced():
        final, src = prices, None
        if price_for is not None:
            try:
                picked = price_for(result)
            except Exception:  # noqa: BLE001 — сбой выбора цены не роняет вызов: считаем по цене оценки
                picked = None
            if isinstance(picked, dict) and "input" in picked and "output" in picked:
                final, src = picked, picked.get("source")
        return cost_rub(result.get("tokens_in") or 0, result.get("tokens_out") or 0,
                        _dec(final["input"]), _dec(final["output"])), src

    if not result.get("ok"):
        # отказ после оплаченного ответа (пустой ответ при токенах): деньги потрачены — расход пишется, отказ остаётся
        if (result.get("tokens_in") or 0) or (result.get("tokens_out") or 0):
            cost, _ = priced()
            try:
                budget.record(cost, scenario=scenario, regular=is_regular(scenario, client_kwargs.get("registry_path")))
            except BudgetError as exc:
                llm_client._journal(journal, "error", started, scenario=scenario, reason=REASON_BUDGET_UNREADABLE,
                                    error=str(exc), cost_rub=_money(cost, "0.000001"))
            return {**result, "cost_rub": _money(cost, "0.000001")}
        return result

    cost, source = priced()
    try:
        budget.record(cost, scenario=scenario, regular=is_regular(scenario, client_kwargs.get("registry_path")))
    except BudgetError as exc:
        llm_client._journal(journal, "error", started, scenario=scenario, reason=REASON_BUDGET_UNREADABLE,
                            error=str(exc), cost_rub=_money(cost, "0.000001"))
        return {"ok": False, "reason": REASON_BUDGET_UNREADABLE, "error": str(exc)}
    cost_text = _money(cost, "0.000001")

    def invalid(violations):
        llm_client._journal(journal, "error", started, scenario=scenario, reason=REASON_VALIDATION,
                            cost_rub=cost_text, error="; ".join(violations))
        return {"ok": False, "reason": REASON_VALIDATION, "violations": violations,
                "cost_rub": cost_text, "budget": budget.state()}

    if plain:
        doc = None
    else:
        try:
            doc = json.loads(result.get("text") or "", parse_float=Decimal)
        except ValueError as exc:
            return invalid([f"ответ не JSON: {exc}"])
    try:
        violations = list(validate((result.get("text") or "") if plain else doc)) if validate else []
    except Exception as exc:  # noqa: BLE001 — упавшая проверка не подтверждает ответ
        violations = [f"проверка ответа упала: {type(exc).__name__}: {exc}"]
    if violations:
        return invalid(violations)
    llm_client._journal(journal, "ok", started, scenario=scenario, reason=None, cost_rub=cost_text,
                        tokens_in=result.get("tokens_in"), tokens_out=result.get("tokens_out"))
    return {**result, "ok": True, "doc": doc, "cost_rub": cost_text, "price_source": source, "budget": budget.state()}
