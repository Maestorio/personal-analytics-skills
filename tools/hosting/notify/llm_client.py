"""Единственная точка вызова LLM для hub-notify (задача 3.1 плана site-api 2026-11-23).

OpenAI-совместимый POST {base_url}/chat/completions на stdlib urllib. Провайдер, модель,
`provider_only`/`allow_fallbacks`, таймаут и max_tokens читаются из приватного `llm.json`:
путь к файлу — `LLM_CONFIG` (так задаёт compose), иначе `LLM_PRIVATE_DIR/llm.json`, иначе
`/llm/llm.json` (контейнер) или приватный каталог репозитория;
модуль не создаёт и не изменяет приватный источник.

Порядок предохранителей (всё до сети, нарушение — LLMError, а не падение hub-notify):
  1. `settings["llm_enabled"] is True` — гейт 3.4, по умолчанию выключено (None/false → отказ);
  2. промт с маркером `<!-- stub -->` не отправляется (заглушки 3.3 ждут настоящего текста);
  3. сценарий зарегистрирован в provider-neutral реестре `_shared-references/llm-scenarios.json`;
  4. сценарий привязан к провайдеру в приватном каталоге; каталог и привязка валидны;
  5. ключ API читается из переменной окружения, чьё ИМЯ лежит в каталоге (`api_key_env`);
  6. после ответа фактический субпровайдер сверяется с `provider_only`: тихий фолбэк
     запрещён (1.2), несовпадение или отсутствие поля provider — LLMError с записью в журнал.

Привязка сценария → provider id (только приватный каталог, реестр provider-neutral):
  канонично   "scenario_providers": {"event": "primary", "digest": "primary"} — объект
              сценарий → id провайдера из providers[];
  допустимо   "scenarios": то же, либо список вида [{"id": "event", "provider": "primary"}];
  обе формы вместе с разным provider для одного сценария — ошибка конфигурации.

Повторы: транзиентные сбои (TimeoutError, URLError/ConnectionError, HTTP 429 и 5xx) —
не более MAX_RETRIES повторов всего; ошибки валидации (несовпадение provider, битое тело)
не повторяются. Один сценарий — один вызов снаружи: батчинг решает вызывающая задача.
Строгая схема ответа (сценарий с "structured": true и response_schema от вызывающего) при отказе 400 — один повтор
без неё (post_structured). Повтор по содержанию ответа — у вызывающего через call_with_retry: ОДИН повтор при ответе
не-JSON, обрыве провайдера (finish_reason length при выходе меньше 90 % предела) и сетевой ошибке.

Журнал — `jobs.log` (тот же `_jobs/log-*.jsonl`, что у остальных задач; ошибка журнала
не роняет вызов). `import notifier` здесь запрещён — реестр ищется тем же порядком
кандидатов, что `notifier._shared_dir` (прецедент decision_job.py).

Только stdlib. HTTP-транспорт инъецируется — unit-тесты сеть не используют.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCHEMA_CATALOG = "llm-catalog@1"
# необязательная цена роли: рубли за миллион токенов входа и выхода (счётчик бюджета llm_guard)
PRICE_FIELD = "price_rub_per_million"
SCHEMA_REGISTRY = "llm-scenarios@1"
RETRY_PAUSE_SEC = (2, 5)            # пауза перед первым и вторым повтором: лимит запросов у поставщика снимается не мгновенно
MAX_RETRIES = 2                    # повторов, не попыток: попыток ≤ MAX_RETRIES + 1 (3.1 «повтор ≤2»)
STUB_MARKER = "<!-- stub -->"
_HERE = Path(__file__).resolve().parent
# контейнер: compose монтирует приватный каталог в /llm (не внутрь /app — тот только на чтение);
# репозиторий: приватный каталог рядом с настройками хостинга
DEFAULT_CATALOG_CANDIDATES = (Path("/llm/llm.json"), _HERE.parent / "private" / "llm" / "llm.json")

# коды отказа LLMError.reason — контракт для run() и журнала
REASON_DISABLED = "llm_disabled"
REASON_STUB = "stub_prompt"
REASON_REGISTRY = "registry_missing"
REASON_UNREGISTERED = "scenario_unregistered"
REASON_CATALOG = "catalog_missing"
REASON_CONFIG = "config_invalid"
REASON_UNBOUND = "scenario_unbound"
REASON_KEY = "api_key_missing"
REASON_MISMATCH = "provider_mismatch"
REASON_HTTP = "http_error"
REASON_RESPONSE = "bad_response"
REASON_TRANSIENT = "transient_exhausted"
REASON_TRUNCATED = "truncated"          # finish_reason length: ответ оборван пределом max_tokens (бракует вызывающий)

# настройки сценария в реестре (provider-neutral, необязательные): поле есть — перекрывает каталог и умолчание клиента
REASONING_LEVELS = ("minimal", "low", "medium", "high")
SCENARIO_MAX_TOKENS = (256, 64000)
REASONING_BUDGET = (1024, 32000)          # "reasoning": N в реестре — предел токенов рассуждения
REASONING_OFF = {"enabled": False}        # "reasoning": {"enabled": false} в реестре — тот же объект в тело как есть
# изображения в сообщении (сценарий ocr): data URL этих типов — документация агрегатора, раздел «Изображения»
IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
VERBOSITY_LEVELS = ("low", "medium", "high")   # "verbosity" — поле верхнего уровня тела (у моделей Anthropic — усилие)
STRUCTURED_ON, STRUCTURED_REJECTED = "on", "rejected"   # строгая схема ответа отправлена / провайдер отказал (400)
PROVIDER_CUT_SHARE = Decimal("0.9")       # обрыв при выходе меньше этой доли предела — обрыв провайдера, а не нехватка предела
RETRY_REASONS = ("network", "not_json", "provider_cut")


class LLMError(Exception):
    """Контролируемый отказ LLM: reason — машинный код, текст — для журнала и UI."""

    def __init__(self, message: str, reason: str = REASON_CONFIG, *, paid=None):
        super().__init__(message)
        self.reason = reason
        # paid — {tokens_in, tokens_out, provider, model}: отказ ПОСЛЕ ответа провайдера, токены оплачены (пустой ответ);
        # run() кладёт их в результат отказа, предохранитель бюджета (llm_guard.guarded_call) записывает расход
        self.paid = paid


def llm_enabled(settings) -> bool:
    """Гейт 3.4: включено только явным `llm_enabled: true` в _hub/settings.json; по умолчанию false."""
    return isinstance(settings, dict) and settings.get("llm_enabled") is True


def default_catalog_path(environ=None) -> Path:
    """Приватный llm.json: LLM_CONFIG (файл), иначе LLM_PRIVATE_DIR/llm.json, иначе первый
    существующий из DEFAULT_CATALOG_CANDIDATES; нет ни одного — первый кандидат (отказ «каталог не найден»)."""
    env = os.environ if environ is None else environ
    config = env.get("LLM_CONFIG", "").strip()
    if config:
        return Path(config)
    private = env.get("LLM_PRIVATE_DIR", "").strip()
    if private:
        return Path(private) / "llm.json"
    return next((c for c in DEFAULT_CATALOG_CANDIDATES if c.is_file()), DEFAULT_CATALOG_CANDIDATES[0])


def load_catalog(path) -> dict:
    """Прочитать и проверить приватный каталог.

    Обязательны schema llm-catalog@1, непустой providers[] с полями id/base_url/model/
    api_key_env/provider_only/allow_fallbacks/timeout/max_tokens и limits с monthly_cap_rub
    и per_run_token_cap. allow_fallbacks обязан быть false — тихий фолбэк запрещён (1.2);
    секретов в файле нет: допустимо только имя переменной ключа (api_key_env). Необязательно у роли —
    price_rub_per_million {input, output} строками (проверка _check_price).
    Нет файла или не читается — LLMError (reason catalog_missing), битая схема — ValueError."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError as exc:
        raise LLMError(f"приватный каталог не найден: {path} — LLM off", REASON_CATALOG) from exc
    except OSError as exc:
        raise LLMError(f"приватный каталог не читается: {path}: {exc}", REASON_CATALOG) from exc
    except ValueError as exc:
        raise ValueError(f"каталог не читается: {exc}") from exc
    validate_catalog(doc)
    return doc


def validate_catalog(doc) -> None:
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_CATALOG or not isinstance(doc.get("providers"), list):
        raise ValueError("каталог не llm-catalog@1 или нет providers[]")
    if not doc["providers"]:
        raise ValueError("в каталоге нет провайдеров")
    for provider in doc["providers"]:
        required = ("id", "base_url", "model", "api_key_env", "provider_only", "allow_fallbacks", "timeout", "max_tokens")
        missing = [key for key in required if key not in provider]
        if missing:
            raise ValueError(f"провайдер {provider.get('id', '?')!r}: нет полей {', '.join(missing)}")
        if "api_key" in provider:
            raise ValueError("провайдер: секрет в каталоге запрещён, держи только api_key_env")
        if provider["allow_fallbacks"] is not False:
            raise ValueError("allow_fallbacks должен быть false — тихий фолбэк запрещён")
        if not isinstance(provider["provider_only"], list) or not all(isinstance(x, str) for x in provider["provider_only"]):
            raise ValueError("provider_only: список строк")
        if PRICE_FIELD in provider:
            _check_price(provider)
    limits = doc.get("limits") or {}
    if "monthly_cap_rub" not in limits or "per_run_token_cap" not in limits:
        raise ValueError("нужны limits.monthly_cap_rub и limits.per_run_token_cap")


def _check_price(provider) -> None:
    """Необязательная цена роли для счётчика бюджета: {"input": "…", "output": "…"} — рубли за миллион токенов
    входа и выхода, строками (деньги без float), не меньше нуля."""
    price = provider[PRICE_FIELD]
    where = f"провайдер {provider.get('id', '?')!r}: {PRICE_FIELD}"
    if not isinstance(price, dict) or set(price) != {"input", "output"}:
        raise ValueError(f"{where} — объект ровно с полями input и output")
    for key in ("input", "output"):
        value = price[key]
        if not isinstance(value, str):
            raise ValueError(f"{where}.{key} — строка с числом, например \"5.85\" (деньги без float)")
        try:
            number = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"{where}.{key}: не число {value!r}") from exc
        if not number.is_finite() or number < 0:
            raise ValueError(f"{where}.{key}: цена не может быть меньше нуля")


def role_price(provider):
    """Цена роли {"input", "output"} строками или None, если в каталоге не задана (расход тогда считается нулём)."""
    price = provider.get(PRICE_FIELD) if isinstance(provider, dict) else None
    return {"input": price["input"].strip(), "output": price["output"].strip()} if isinstance(price, dict) else None


def find_registry():
    """Путь к provider-neutral реестру `_shared-references/llm-scenarios.json` или None.

    Кандидаты в том же порядке, что `notifier._shared_dir` (notifier.py:177-185): сначала
    `pdl/_shared-references` рядом с модулем (контейнер), затем `../../../_shared-references`
    (репозиторий). notifier не импортируется намеренно."""
    here = Path(__file__).resolve().parent
    for cand in (here / "pdl" / "_shared-references", here.parent.parent.parent / "_shared-references"):
        if (cand / "llm-scenarios.json").is_file():
            return cand / "llm-scenarios.json"
    return None


def load_registry(path=None) -> dict:
    """Реестр сценариев. Нет файла или не читается — LLMError (reason registry_missing),
    битая схема — ValueError. Путь по умолчанию — find_registry()."""
    if path is None:
        found = find_registry()
        if found is None:
            raise LLMError("реестр llm-scenarios.json не найден ни в pdl/_shared-references, ни в _shared-references",
                           REASON_REGISTRY)
        path = found
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except FileNotFoundError as exc:
        raise LLMError(f"реестр llm-scenarios.json не найден: {path}", REASON_REGISTRY) from exc
    except OSError as exc:
        raise LLMError(f"реестр не читается: {path}: {exc}", REASON_REGISTRY) from exc
    except ValueError as exc:
        raise ValueError(f"реестр не читается: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_REGISTRY or not isinstance(doc.get("scenarios"), list):
        raise ValueError("реестр не llm-scenarios@1 или нет scenarios[]")
    if not all(isinstance(s, dict) and isinstance(s.get("id"), str) and s["id"] for s in doc["scenarios"]):
        raise ValueError("в реестре есть сценарий без строкового id")
    return doc


def registered_scenarios(registry=None) -> set:
    """Id зарегистрированных сценариев — для гейта вызова и будущей валидации настроек 3.4."""
    doc = load_registry() if registry is None else registry
    return {s["id"] for s in doc["scenarios"]}


def _binding_entries(catalog):
    """Все привязки (сценарий, provider_id, откуда) из scenario_providers и scenarios."""
    entries = []
    for key in ("scenario_providers", "scenarios"):
        raw = catalog.get(key)
        if isinstance(raw, dict):
            entries += [(sc, pv, key) for sc, pv in raw.items()]
        elif isinstance(raw, list):
            entries += [(e.get("id"), e.get("provider"), key)
                        for e in raw if isinstance(e, dict) and e.get("id") and "provider" in e]
        elif raw is not None:
            raise ValueError(f"{key}: ожидается объект или список {{id, provider}}")
    return entries


def resolve_provider(catalog, scenario: str) -> dict:
    """Провайдер каталога по привязке сценария (ValueError = нет/конфликт/неизвестен)."""
    entries = [e for e in _binding_entries(catalog) if e[0] == scenario]
    if not entries:
        raise ValueError(f"сценарий {scenario!r} не привязан к провайдеру в приватном каталоге")
    providers_wanted = {pv for _, pv, _ in entries}
    if len(providers_wanted) > 1:
        raise ValueError(f"сценарий {scenario!r} привязан по-разному: {sorted(providers_wanted)}")
    wanted = providers_wanted.pop()
    if not isinstance(wanted, str) or not wanted:
        raise ValueError(f"сценарий {scenario!r}: provider id должен быть непустой строкой")
    for provider in catalog["providers"]:
        if provider.get("id") == wanted:
            return provider
    raise ValueError(f"сценарий {scenario!r} привязан к неизвестному провайдеру {wanted!r}")


def chat_url(provider: dict) -> str:
    return provider["base_url"].rstrip("/") + "/chat/completions"


def check_images(images) -> list:
    """Изображения вызова → список data URL (пусто — вызов без изображений) или LLMError (reason config_invalid): каждое —
    строка «data:<тип>;base64,…» с типом из IMAGE_TYPES."""
    if images is None:
        return []
    if not isinstance(images, (list, tuple)):
        raise LLMError("images — список data URL изображений", REASON_CONFIG)
    for img in images:
        if not isinstance(img, str) or not any(img.startswith(f"data:{t};base64,") for t in IMAGE_TYPES) \
                or len(img) <= len("data:image/png;base64,"):
            raise LLMError("изображение — data URL вида data:image/jpeg;base64,… (png, jpeg, webp, gif)", REASON_CONFIG)
    return list(images)


def user_content(prompt: str, images=None):
    """Содержимое сообщения user: без изображений — строка промта (как раньше); с изображениями — список частей: сначала
    текст промта, потом изображения по порядку ({"type": "image_url", "image_url": {"url": data URL}})."""
    if not images:
        return prompt
    return [{"type": "text", "text": prompt}] + [{"type": "image_url", "image_url": {"url": u}} for u in images]


def build_chat_payload(provider: dict, prompt: str, images=None) -> dict:
    """Тело чат-вызова: JSON mode по умолчанию (ответ парсит guard 3.2); сценарий с "plain": true снимает его
    (apply_scenario). images — data URL изображений в том же сообщении после текста (user_content).

    temperature по умолчанию 0: без поля провайдер ставит 1.0, и извлечение фактов перестаёт
    быть воспроизводимым. service_tier — необязательный режим обработки из каталога."""
    payload = {
        "model": provider["model"],
        "messages": [{"role": "user", "content": user_content(prompt, images)}],
        "max_tokens": provider["max_tokens"],
        "temperature": provider.get("temperature", 0),
        "response_format": {"type": "json_object"},
        "provider": {"only": list(provider["provider_only"]), "allow_fallbacks": provider["allow_fallbacks"]},
    }
    if provider.get("service_tier"):
        payload["service_tier"] = provider["service_tier"]
    return payload


def scenario_entry(registry, scenario: str) -> dict:
    return next((s for s in (registry or {}).get("scenarios") or [] if isinstance(s, dict) and s.get("id") == scenario), {})


def structured_format(name: str, schema: dict) -> dict:
    """response_format строгой схемы ответа (OpenAI-совместимый агрегатор)."""
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}


def is_structured(payload) -> bool:
    return isinstance(payload, dict) and (payload.get("response_format") or {}).get("type") == "json_schema"


def without_structured(payload: dict) -> dict:
    """Копия тела запроса с обычным JSON mode вместо строгой схемы (повтор после отказа провайдера)."""
    return {**payload, "response_format": {"type": "json_object"}}


def is_bad_request(exc) -> bool:
    """HTTP 400 (или ошибка 400 в теле ответа) — так провайдер отказывает в неподдерживаемом параметре."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 400
    return isinstance(exc, ProviderBodyError) and exc.code == 400


def post_structured(do_request, url, *, headers, payload, timeout):
    """Один POST; если тело несёт строгую схему и провайдер ответил 400 — один повтор без неё.
    → (ответ, состояние схемы: None — не отправлялась, "on", "rejected")."""
    state = STRUCTURED_ON if is_structured(payload) else None
    try:
        response = do_request(url, method="POST", headers=headers, payload=payload, timeout=timeout)
        err = _body_error(response)
        if err is not None and state and is_bad_request(err):
            raise err
        return response, state
    except Exception as exc:  # noqa: BLE001 — только отказ в схеме повторяется здесь, прочее — выше
        if not (state and is_bad_request(exc)):
            raise
    return (do_request(url, method="POST", headers=headers, payload=without_structured(payload), timeout=timeout),
            STRUCTURED_REJECTED)


def apply_scenario(payload: dict, entry: dict, schema=None) -> dict:
    """Настройки сценария из реестра → тело запроса (на месте и возвращается):
      "reasoning": false          → reasoning {"enabled": false} (ответ без рассуждения; проверено замером на разметке событий);
      "reasoning": {"enabled": false} → тот же объект как есть (форма реестра, в которой видно, что уходит провайдеру; вид
                                    поля найден пробой на распознавании страниц — в документации агрегатора его нет:
                                    сырое "reasoning": false в теле модель понимает как «рассуждать», 40–95 с и вдесятеро
                                    дороже);
      "plain": true               → поле response_format не передаётся: ответ — обычный текст, не JSON (распознавание);
      "reasoning": "high" и т. п. → reasoning {"effort": "<уровень>"} — объект рассуждения OpenAI-совместимого агрегатора
                                    (уровень из REASONING_LEVELS; формат у провайдера не документирован, проверяется живым
                                    вызовом);
      "max_tokens": N             → max_tokens N вместо каталога (рассуждение входит в предел выхода);
      "temperature": null         → поле temperature не передаётся вовсе (у части моделей нестандартная — ошибка 400);
      "temperature": число        → это число вместо умолчания 0;
      "verbosity": "low"|…        → поле верхнего уровня "verbosity" (у моделей Anthropic агрегатор сопоставляет его с
                                    усилием; уровни VERBOSITY_LEVELS);
      "structured": true          → response_format строгой схемы (structured_format) — только если вызывающий передал
                                    schema = (имя, JSON Schema); без схемы настройка ничего не меняет.
    Поля нет — тело не меняется (прочие сценарии шлют то же, что раньше)."""
    r = entry.get("reasoning")
    if r is False or r == REASONING_OFF:
        payload["reasoning"] = dict(REASONING_OFF)
    elif isinstance(r, str) and r in REASONING_LEVELS:
        payload["reasoning"] = {"effort": r}
    elif isinstance(r, int) and not isinstance(r, bool) and REASONING_BUDGET[0] <= r <= REASONING_BUDGET[1]:
        # жёсткий предел токенов рассуждения: уровень («medium») объём не ограничивает — на замере разбор акции
        # дважды потратил на рассуждение почти весь предел выхода и не дошёл до ответа
        payload["reasoning"] = {"max_tokens": r}
    mt = entry.get("max_tokens")
    if isinstance(mt, int) and not isinstance(mt, bool) and SCENARIO_MAX_TOKENS[0] <= mt <= SCENARIO_MAX_TOKENS[1]:
        payload["max_tokens"] = mt
    if "temperature" in entry:
        t = entry["temperature"]
        if t is None:
            payload.pop("temperature", None)
        elif isinstance(t, (int, float)) and not isinstance(t, bool):
            payload["temperature"] = t
    v = entry.get("verbosity")
    if isinstance(v, str) and v in VERBOSITY_LEVELS:
        payload["verbosity"] = v
    if entry.get("plain") is True:
        payload.pop("response_format", None)
    elif entry.get("structured") is True and schema:
        name, sch = schema
        payload["response_format"] = structured_format(name, sch)
    return payload


# ───────────────────── повтор после обрыва ─────────────────────
def network_kind(exc):
    """Сетевая ошибка → "connect" (связь не установлена: имя не разрешилось, отказ в соединении), "wait" (соединение было,
    оборвалось или истёк таймаут во время ожидания ответа) или None (не сетевая: HTTP-статус, разбор, проверка)."""
    import http.client
    import socket
    if isinstance(exc, urllib.error.HTTPError):
        return None
    if isinstance(exc, urllib.error.URLError):
        r = exc.reason
        if isinstance(r, (TimeoutError, socket.timeout)):
            return "wait"
        return "connect"
    if isinstance(exc, ConnectionRefusedError):
        return "connect"
    if isinstance(exc, (TimeoutError, ConnectionError, http.client.HTTPException)):
        return "wait"
    return None


def network_message(exc, seconds=None) -> str:
    """Сетевая ошибка → текст для сводки: обрыв при ожидании ответа (с длительностью) отличается от ошибки связи."""
    kind = network_kind(exc)
    took = f" через {seconds:.0f} с" if isinstance(seconds, (int, float)) else ""
    if kind == "wait":
        return f"обрыв соединения при ожидании ответа{took}: {type(exc).__name__}: {exc}"
    if kind == "connect":
        return f"ошибка установления связи{took}: {type(exc).__name__}: {exc}"
    return f"{type(exc).__name__}: {exc}"


def provider_cut(result, max_tokens) -> bool:
    """Обрыв провайдера: ответ оборван (is_truncated), а выход меньше PROVIDER_CUT_SHARE предела. Обрыв на самом пределе —
    настоящая нехватка max_tokens: повтор того же запроса ничего не даст."""
    if not is_truncated(result) or not isinstance(max_tokens, int) or max_tokens <= 0:
        return False
    try:
        out = int(result.get("tokens_out") or 0)
    except (TypeError, ValueError):
        return False
    return Decimal(out) < PROVIDER_CUT_SHARE * max_tokens


def retry_reason(result, max_tokens, parse=None):
    """Нужен ли повтор по ответу → "provider_cut" | "not_json" | None. parse(text) → объект | None — разбор ответа
    вызывающего; не задан — not_json не проверяется."""
    if is_truncated(result):
        return "provider_cut" if provider_cut(result, max_tokens) else None
    if parse is not None and parse(str((result or {}).get("text") or "")) is None:
        return "not_json"
    return None


def call_with_retry(call, *, max_tokens, parse=None, may_retry=None, clock=time.monotonic) -> dict:
    """Вызов с ОДНИМ повтором того же запроса при обрыве провайдера (provider_cut), ответе не-JSON (not_json) и сетевой
    ошибке (network). call() → результат вызова (dict с text, tokens_out, finish_reason, …) или исключение.
    may_retry(результаты) → bool — разрешён ли повтор (предел расхода); по умолчанию разрешён.
    → {"result" — последний результат | None, "error" — исключение последней попытки | None, "calls" — все результаты
    (расход суммирует вызывающий), "attempts" — [{ok, reason | error, seconds}], "retries", "retry_reasons"}."""
    calls, attempts, reasons = [], [], []
    for n in range(2):
        started = clock()
        try:
            res = call()
        except Exception as exc:  # noqa: BLE001 — сетевые повторяются, прочие отдаются вызывающему
            secs = clock() - started
            kind = network_kind(exc)
            attempts.append({"ok": False, "error": network_message(exc, secs), "seconds": round(secs, 1)})
            if kind and n == 0 and (may_retry is None or may_retry(calls)):
                reasons.append("network")
                continue
            return {"result": None, "error": exc, "calls": calls, "attempts": attempts, "retries": len(reasons),
                    "retry_reasons": reasons}
        calls.append(res)
        why = retry_reason(res, max_tokens, parse)
        attempts.append({"ok": why is None, "reason": why, "seconds": round(clock() - started, 1)})
        if why and n == 0 and (may_retry is None or may_retry(calls)):
            reasons.append(why)
            continue
        break
    return {"result": calls[-1] if calls else None, "error": None, "calls": calls, "attempts": attempts,
            "retries": len(reasons), "retry_reasons": reasons}


def urllib_transport(url, *, method="GET", headers=None, payload=None, timeout=30):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class ProviderBodyError(Exception):
    """Провайдер ответил HTTP 200, но в теле — ошибка поставщика ({"error": {"code", "message"}}): так он сообщает,
    например, о лимите запросов у закреплённого поставщика. Без разбора это выглядело как «нет поля provider»."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _body_error(response):
    """Ошибка в теле ответа → ProviderBodyError или None (ответ с choices ошибкой не считается)."""
    if not isinstance(response, dict) or response.get("choices") or "error" not in response:
        return None
    err = response["error"]
    code, message = None, ""
    if isinstance(err, dict):
        message = str(err.get("message") or "")
        meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
        for raw in (err.get("code"), meta.get("provider_error_code")):
            try:
                code = code or int(raw)
            except (TypeError, ValueError):
                pass
        if meta.get("provider_name"):
            message = f"{message} (поставщик {meta['provider_name']})".strip()
    elif err:
        message = str(err)
    return ProviderBodyError(code, " ".join(message.split())[:300] or "ошибка без текста")


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, ProviderBodyError):
        return exc.code is None or exc.code == 429 or exc.code >= 500
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError))


def _http_message(exc) -> str:
    if isinstance(exc, ProviderBodyError):
        return f"провайдер вернул ошибку{f' {exc.code}' if exc.code else ''}: {exc.message}"
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} от провайдера"
    return f"{type(exc).__name__}: {exc}"


def _actual_provider(response: dict):
    for key in ("provider", "provider_name", "subprovider"):
        value = response.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, dict):
            actual = value.get("id") or value.get("name") or value.get("slug")
            if actual:
                return str(actual)
    return None


def _parse_result(response: dict, provider: dict, scenario: str, journal, started) -> dict:
    if not isinstance(response, dict):
        raise LLMError("ответ провайдера не объект", REASON_RESPONSE)
    actual = _actual_provider(response)
    pinned = provider["provider_only"]
    if pinned and (actual or "").casefold() not in {p.casefold() for p in pinned}:
        detail = f"фактический {actual!r}" if actual else "поле provider в ответе отсутствует"
        message = (f"сценарий {scenario!r}: несовпадение субпровайдера — ждали один из {pinned}, "
                   f"получили {detail}; тихий фолбэк запрещён")
        _journal(journal, "error", started, scenario=scenario, reason=REASON_MISMATCH, error=message)
        raise LLMError(message, REASON_MISMATCH)
    usage = response.get("usage") or {}
    try:
        tokens_in = int(usage.get("prompt_tokens") or 0)
        tokens_out = int(usage.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        raise LLMError("usage без числовых prompt_tokens/completion_tokens", REASON_RESPONSE)
    details = usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", usage.get("cached_tokens"))
    reasoning_tokens = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
    choices = response.get("choices")
    text, finish = "", None
    if isinstance(choices, list) and choices:
        text = str((choices[0] or {}).get("message", {}).get("content") or "")
        finish = (choices[0] or {}).get("finish_reason")
    if not text.strip():
        # пустой content при оплаченных токенах — типично для рассуждающей модели, упёршейся в max_tokens
        message = f"сценарий {scenario!r}: пустой ответ модели (токенов выхода {tokens_out})"
        _journal(journal, "error", started, scenario=scenario, reason=REASON_RESPONSE, error=message,
                 tokens_in=tokens_in, tokens_out=tokens_out)
        raise LLMError(message, REASON_RESPONSE, paid={"tokens_in": tokens_in, "tokens_out": tokens_out,
                                                       "provider": actual, "model": response.get("model") or provider["model"]})
    return {
        "text": text,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cached_tokens": cached,
        "provider": actual,
        "model": response.get("model") or provider["model"],
        # причина остановки как есть («stop», «length» — оборван пределом max_tokens) и токены рассуждения, если провайдер
        # их отдаёт; брак оборванного ответа — у вызывающего (is_truncated), деньги за вызов уже потрачены
        "finish_reason": finish,
        "reasoning_tokens": reasoning_tokens,
    }


def is_truncated(result) -> bool:
    """Ответ оборван пределом выхода: finish_reason «length» (OpenAI-совместимый) или «max_tokens»."""
    return isinstance(result, dict) and str(result.get("finish_reason") or "").lower() in ("length", "max_tokens")


def _default_journal():
    try:
        import jobs
        return jobs.log
    except Exception:
        return None


def _journal(journal, status, started, **extra):
    fn = journal if journal is not None else _default_journal()
    rec = {"job": "llm", "status": status, **extra}
    if fn is None:
        print("llm", json.dumps(rec, ensure_ascii=False, default=str), flush=True)
        return
    try:
        fn("llm", status, started, **extra)
    except Exception as exc:  # журнал не роняет вызов
        print(f"llm journal: {type(exc).__name__}: {exc}", flush=True)


def _coerce_error(exc, reason=REASON_CONFIG) -> LLMError:
    return exc if isinstance(exc, LLMError) else LLMError(str(exc), reason)


def call_llm(scenario: str, prompt: str, *, catalog=None, catalog_path=None, registry_path=None,
             settings=None, environ=None, transport=None, journal=None, response_schema=None, images=None) -> dict:
    """Один вызов модели по сценарию → {text, tokens_in, tokens_out, cached_tokens, provider, model, finish_reason,
    reasoning_tokens, structured}. response_schema — (имя, JSON Schema) для сценария с "structured": true в реестре;
    отказ провайдера 400 на строгую схему — один повтор без неё, structured "rejected". images — необязательный список
    data URL изображений (check_images): текст промта и изображения уходят одним сообщением user, сначала текст.

    Все предохранители — до HTTP; нарушение поднимает LLMError, а не падает (run() превращает
    его в результат отказа с записью в журнал). catalog — готовый dict или catalog_path,
    иначе default_catalog_path(environ)."""
    started = time.monotonic()
    if not llm_enabled(settings):
        raise LLMError("LLM выключен: llm_enabled не true в _hub/settings.json (3.4)", REASON_DISABLED)
    if STUB_MARKER in prompt:
        raise LLMError(f"промт сценария {scenario!r} несёт маркер {STUB_MARKER!r} — заглушка не отправляется",
                       REASON_STUB)
    images = check_images(images)
    try:
        registry = load_registry(registry_path)
        registered = registered_scenarios(registry)
        if scenario not in registered:
            raise LLMError(f"сценарий {scenario!r} не зарегистрирован в llm-scenarios.json", REASON_UNREGISTERED)
        if catalog is None:
            path = Path(catalog_path) if catalog_path else default_catalog_path(environ)
            if not path.is_file():
                raise LLMError(f"приватный каталог не найден: {path} — LLM off", REASON_CATALOG)
            catalog = load_catalog(path)
        else:
            validate_catalog(catalog)
        provider = resolve_provider(catalog, scenario)
    except LLMError:
        raise
    except (OSError, ValueError) as exc:
        raise _coerce_error(exc) from exc
    env = os.environ if environ is None else environ
    api_key = env.get(provider["api_key_env"], "")
    if not api_key:
        raise LLMError(f"переменная {provider['api_key_env']} не задана — ключ живёт только в приватном .env",
                       REASON_KEY)
    do_request = transport or urllib_transport
    url = chat_url(provider)
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = build_chat_payload(provider, prompt, images)
    # сценарий с "reasoning": false в реестре: модель отвечает без рассуждения. Замер (разметка событий, пачки по
    # 10–30 заголовков): с рассуждением около половины ответов пустые — оно съедало лимит ответа, вызов втрое дороже; без него
    # пустых нет. Поле провайдеру передаётся только когда сценарий его задал.
    apply_scenario(payload, scenario_entry(registry, scenario), response_schema)
    response = None
    last_exc = None
    structured = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            response, structured = post_structured(do_request, url, headers=headers, payload=payload,
                                                   timeout=provider["timeout"])
            if structured == STRUCTURED_REJECTED:
                payload = without_structured(payload)       # следующие попытки — уже без схемы
            body_error = _body_error(response)
            if body_error is not None:
                response = None
                raise body_error
            break
        except Exception as exc:  # noqa: BLE001 — классифицируем ниже
            if _is_transient(exc) and attempt < MAX_RETRIES:
                last_exc = exc
                pause = RETRY_PAUSE_SEC[min(attempt, len(RETRY_PAUSE_SEC) - 1)] if RETRY_PAUSE_SEC else 0
                if pause:
                    time.sleep(pause)
                continue
            if _is_transient(exc):
                message = f"провайдер недоступен после {MAX_RETRIES} повторов: {_http_message(exc)}"
                _journal(journal, "error", started, scenario=scenario, reason=REASON_TRANSIENT, error=message)
                raise LLMError(message, REASON_TRANSIENT) from exc
            message = f"HTTP-вызов не удался без retry: {_http_message(exc)}"
            _journal(journal, "error", started, scenario=scenario, reason=REASON_HTTP, error=message)
            raise LLMError(message, REASON_HTTP) from exc
    if response is None:  # защита от петли: сюда не доходим, loop либо break, либо raise
        raise LLMError(f"повторы исчерпаны: {last_exc}", REASON_TRANSIENT)
    result = _parse_result(response, provider, scenario, journal, started)
    if structured:
        result["structured"] = structured
    return result


def run(scenario: str, prompt: str, *, catalog=None, catalog_path=None, registry_path=None,
        settings=None, environ=None, transport=None, journal=None, response_schema=None, images=None) -> dict:
    """Точка входа задач hub-notify: отказ — результат, а не исключение.

    Успех: {"ok": True, "text", "tokens_in", "tokens_out", "cached_tokens", "provider", "model", "finish_reason",
    "reasoning_tokens"}.
    Отказ:  {"ok": False, "reason": код LLMError, "error": текст для журнала}; отказ после оплаченного ответа (пустой
    ответ) несёт ещё tokens_in, tokens_out, provider, model — расход по ним пишет llm_guard.guarded_call; строка пишется
    в журнал (jobs.log по умолчанию), hub-notify продолжает работать."""
    started = time.monotonic()
    try:
        result = call_llm(scenario, prompt, catalog=catalog, catalog_path=catalog_path,
                          registry_path=registry_path, settings=settings, environ=environ,
                          transport=transport, journal=journal, response_schema=response_schema, images=images)
    except LLMError as exc:
        _journal(journal, "refused", started, scenario=scenario, reason=exc.reason, error=str(exc))
        return {"ok": False, "reason": exc.reason, "error": str(exc), **(exc.paid or {})}
    _journal(journal, "ok", started, scenario=scenario, provider=result["provider"],
             tokens_in=result["tokens_in"], tokens_out=result["tokens_out"],
             cached_tokens=result["cached_tokens"])
    return {"ok": True, **result}
