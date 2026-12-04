#!/usr/bin/env python3
"""Сверка покупок с рядом «состояние правил» — блок `rule_checks` журнала решений (rule-checks@1; Q37 и Q38,
решение владельца: «журнал как минимум», вести с первого дня ряда, назад по истории сделок не идём).

Материал для разбора, не сигнал: push и строк на «Сегодня» нет; вьюер показывает одну строку и список на «Динамике».

Входы (корень библиотеки — тот же `--memory`, что у сборщика журнала):
  * ряд `Portfolio/monitor/rules-state/ГГГГ.jsonl` (rules-state@1, пишет hub-notify rules_state.py): строка на день,
    бумаги, закрытые расчётом «Сейчас» для докупки, с кодами причин; у одной даты главная — ПОСЛЕДНЯЯ строка;
  * ряд остатков монитора `Portfolio/monitor/residuals/ГГГГ.jsonl` (monitor_factors.residual_line): по торговому дню и
    бумаге собственный остаток own (п.п.) и z;
  * события монитора `Portfolio/monitor/events/<код ленты>.json` (monitor-events@1): события ленты и ключи её бумаг;
  * порог k — `monitor.sigma_k` из `_hub/settings.json` (тот же, что у монитора; нет файла — 3);
  * сделки — выгрузка сделок (Trade), класс бумаги — реестр типов и холдинги снапшотов.

Правила (зафиксированы до первых данных):
  * покупка = сделка «Покупка» акции, облигации или фонда (без денежных фондов MONEY_FUNDS); сделки одного дня по
    одной бумаге — одна покупка (сумма); проверяются только покупки с датой ≥ первой даты ряда (since);
  * against_rule (Q37; решение владельца, Р1) — ближайшая строка ряда без error НЕ ПОЗЖЕ даты сделки и не
    старше STATE_MAX_AGE дней до неё: бумага в её blocked хотя бы с одной причиной-запретом (BAN_PREFIXES: решение gate:* /
    decision:*, условия condition_hold / pending_buy_condition / sell_condition, IPO-пауза, пауза после докупки,
    ликвидность, лимит концентрации) → запись {date, key, class, buy_rub, reasons[коды-запреты], other_reasons?,
    unblock_by, state_date, changed_same_day, owner_comment?, answered_at?}. Бумага в blocked только по слову плана,
    коридору, неразвороту или техническим причинам (нет цены, лота, ручная) — НЕ «вопреки запрету»: запись в
    blocked_not_ban {date, key, class, buy_rub, reasons, state_date} (так объясняется прежнее число). changed_same_day —
    в день покупки по бумаге записано решение или менялось условие (определение создано/снято, событие состояния);
    owner_comment / answered_at — последний комментарий владельца из `Portfolio/decision-journal/buy-comments.jsonl`
    (buy-comment@1, пишет hub-api POST /api/pv/buy-comment; последняя строка пары (date, key) главная).
    Строки нет → unknown {date, key, buy_rub, why}. Строка с полем checked_keys, а бумаги нет ни в blocked, ни в
    checked_keys → unknown («расчёт дня бумагу не оценивал»); строки без поля — как раньше. Класс, который ряд ведёт
    (акции всегда; облигации — с первой строки ряда со scope bond), а строки нет или в её scope класса нет (сбой части
    облигаций) → unknown; не охвачено (счётчик rule_not_covered) — только классы, которых ряд не ведёт (фонды;
    облигации до первой строки со scope bond);
  * inputs_off (строка ряда с полем inputs_off — проверки монитора, выключенные в тот день): покупка, НЕ признанная
    «вопреки запрету» по другим причинам, класс которой касается выключенной проверки (INPUT_CLASSES: limits — облигации,
    liquidity — акции), получает inputs_off: [проверки]; классификация не меняется. Такие покупки — список
    inputs_off_buys {date, key, class, buy_rub, inputs_off, state_date}, их число — summary.inputs_off_n; у записи
    blocked_not_ban то же поле. Покупка «вопреки» и покупка, ушедшая в unknown, пометки не несут;
  * поздняя строка (решение владельца): строка ряда дописана позже LATE_AFTER МСК (время built_at строки,
    у старых строк — written_at, если есть) и её дата = дата покупки — у записи state_late: true и state_written_at
    «ЧЧ:ММ» (строка могла вобрать решения, принятые днём); классификацию это не меняет;
  * after_weakening (решение владельца) — покупка бумаги, по которой владелец ослабил запрет, поставленный не
    им (версия условия с пометкой weakened {reason, what, until}; пишет apply_condition edit не автору условия только с
    причиной) или снял его отметкой «не актуально» (событие owner_mark dismissed с data.reason и data.ban_until — what
    ["dismissed"]) или снял условие (withdraw: withdrawn.ban_until — what ["withdrawn"]): дата покупки в окне [дата этой версии,
    weakened.until], не позже дня «вернуть» (reopened по условию закрывает окно: покупки со дня «вернуть» не в счёте), и покупка
    НЕ «вопреки запрету» и не unknown →
    запись {date, key, class, buy_rub, condition_id, version, weakened_at, until, reason, what}; несколько ослаблений —
    последнее по дате. Покупка попадает в один счёт: «вопреки» > unknown > «после ослабления» > blocked_not_ban / inputs_off.
    Счёт по дням: покупка утром в день ослабления, сделанного вечером, тоже в окне. Число — summary.after_weakening. Определения — из owner (owner_context журнала, все версии);
    без owner — пустой список;
  * ban_rules: BAN_RULES — версия правил «запрет / не запрет» в блоке (2 — с Р1: blocked_not_ban отдельно);
    страница и hub-api по ней отличают блок, собранный по прежним правилам (поля нет), от нового;
  * dip_without_event (Q38) — в день сделки (или в предыдущий торговый день ряда остатков, не дальше PREV_MAX_DAYS)
    у бумаги z ≤ −k, и в событиях монитора за EVENT_DAYS дня до сделки (включая день сделки) по ней нет ни одного
    события: {date, key, buy_rub, own_pct, z, res_date, events_checked}; events_checked: false — ни одна лента событий не
    числит эту бумагу (событий не проверить), запись всё равно есть;
  * нет ряда «состояние правил» — блок {schema, status: "no_state"} без падения.
Только stdlib.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

SCHEMA = "rule-checks@1"
STATE_DIR = "Portfolio/monitor/rules-state"
RESIDUALS_DIR = "Portfolio/monitor/residuals"
EVENTS_DIR = "Portfolio/monitor/events"
SETTINGS_REL = "_hub/settings.json"
STATE_MAX_AGE = 3          # дней: строка ряда старше — состояние на день сделки неизвестно
LATE_AFTER = "12:00"       # МСК: строка ряда (пишется в 09:00, повтор 09:30), дописанная позже, — «записано не утром»
BAN_RULES = 2              # версия правил «запрет / не запрет» блока (Р1: blocked_not_ban отдельно)
PREV_MAX_DAYS = 5          # предыдущий торговый день ряда остатков — не дальше стольких календарных дней
EVENT_DAYS = 2             # события за столько дней до сделки (и в день сделки)
SIGMA_K_DEFAULT = Decimal("3")
CLASSES = ("stock", "bond", "fund")
# денежные фонды — парковка свободных денег, а не покупка бумаги (CASH_EQUIV_TICKERS загрузчика + SBMM у advisor)
MONEY_FUNDS = frozenset({"LQDT", "TMON", "TPAY", "SBMM"})
_YEAR = re.compile(r"^\d{4}\.jsonl$")
COMMENTS_REL = "Portfolio/decision-journal/buy-comments.jsonl"
# причины-запреты (Р1): только они делают покупку «вопреки запрету»; слово плана (user_plan:*), коридор и размер
# (below_hysteresis, no_reversal), технические (no_price, no_lot, manual:*) — нет
BAN_PREFIXES = ("gate:", "decision:", "condition_hold:", "sell_condition:", "ipo_gate:", "add_cooldown:",
                "liquidity_exit:", "concentration_breach:", "pending_buy_condition:")
# pending_buy_condition и sell_condition:<id> — исторические коды («ждёт условия на покупку», «условие с продажей»):
# расчёт их больше не ставит, но прежние строки ряда правил их несут — читаются как запрет
BAN_EXACT = frozenset({"pending_buy_condition"})
# какие классы касается выключенная проверка монитора (rules_state.INPUT_STEPS): лимиты эмитентов — облигации,
# ликвидность выхода — акции; фондов не касается ни одна
INPUT_CLASSES = {"limits": ("bond",), "liquidity": ("stock",)}


def is_ban(code: str) -> bool:
    return code in BAN_EXACT or code.startswith(BAN_PREFIXES)


def load_comments(root: Path) -> dict[tuple[str, str], dict]:
    """buy-comments.jsonl → {(date, key): последняя строка пары}; битые строки пропускаются."""
    out: dict[tuple[str, str], dict] = {}
    try:
        text = (Path(root) / COMMENTS_REL).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return out
    for ln in text.splitlines():
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("date"), str) and isinstance(r.get("key"), str) \
                and isinstance(r.get("owner_comment"), str) and r["owner_comment"].strip():
            out[(r["date"], r["key"])] = r
    return out


def _day(v) -> str:
    return str(v or "")[:10]


def changed_same_day(owner: dict | None, keys: list[str], day: str) -> bool:
    """В день покупки по бумаге записано решение, создано или снято условие, или было событие состояния условия."""
    if not owner:
        return False
    ks = set(keys)
    if any(d.get("key") in ks and _day(d.get("recorded_at")) == day for d in owner.get("decisions") or []):
        return True
    ids = set()
    for d in owner.get("defs") or []:
        if d.get("key") not in ks:
            continue
        ids.add(d.get("id"))
        wd = d.get("withdrawn")
        if _day(d.get("created_at")) == day or (isinstance(wd, dict) and _day(wd.get("at")) == day):
            return True
    return any(e.get("condition_id") in ids and _day(e.get("at")) == day for e in owner.get("events") or [])


def _lines(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    out = []
    for ln in text.splitlines():
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("date"), str):
            out.append(r)
    return out


def load_series(root: Path, rel_dir: str) -> dict[str, dict]:
    """Годовые файлы ряда → {дата: последняя строка даты}."""
    d = Path(root) / rel_dir
    out: dict[str, dict] = {}
    try:
        files = sorted(f for f in d.iterdir() if _YEAR.match(f.name))
    except OSError:
        return out
    for f in files:
        for r in _lines(f):
            out[r["date"]] = r
    return out


def load_events(root: Path) -> tuple[dict[str, list[str]], set[str]]:
    """События монитора → ({ключ бумаги: [даты событий]}, ключи, которые числит хоть одна лента)."""
    d = Path(root) / EVENTS_DIR
    by_key: dict[str, list[str]] = {}
    covered: set[str] = set()
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return by_key, covered
    for f in files:
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or doc.get("schema") != "monitor-events@1":
            continue
        keys = [k for k in (doc.get("keys") or []) if isinstance(k, str)]
        if isinstance(doc.get("key"), str):
            keys.append(doc["key"])
        covered.update(keys)
        dates = []
        for e in doc.get("events") or []:
            if isinstance(e, dict):
                for fld in ("date", "trade_day"):
                    if isinstance(e.get(fld), str) and re.match(r"^\d{4}-\d{2}-\d{2}", e[fld]):
                        dates.append(e[fld][:10])
        for k in keys:
            by_key.setdefault(k, []).extend(dates)
    return by_key, covered


def sigma_k(root: Path) -> Decimal:
    """monitor.sigma_k из _hub/settings.json тем же разбором, что у монитора (hub_settings.monitor_from)."""
    try:
        doc = json.loads((Path(root) / SETTINGS_REL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    raw = doc.get("monitor") if isinstance(doc, dict) else None
    try:
        import hub_settings  # noqa: PLC0415 — общий модуль (_shared-references; в .skill — рядом)
        return hub_settings.monitor_from(raw)["sigma_k"]
    except ImportError:
        pass
    try:
        k = Decimal(str((raw or {}).get("sigma_k", SIGMA_K_DEFAULT)).replace(",", "."))
    except (InvalidOperation, ValueError):
        return SIGMA_K_DEFAULT
    return k if k.is_finite() and Decimal(1) <= k <= Decimal(5) else SIGMA_K_DEFAULT


def holdings_index(snaps: list[tuple[dt.date, dict]]) -> dict[str, tuple[str, list[str]]]:
    """Тикер / ISIN / «name:<название>» из снапшотов → (класс, ключи бумаги [тикер, ISIN]); поздний снапшот главнее."""
    out: dict[str, tuple[str, list[str]]] = {}
    for _, s in sorted(snaps, key=lambda x: x[0]):
        for h in (s or {}).get("holdings") or []:
            if not isinstance(h, dict):
                continue
            keys = [k for k in (h.get("ticker"), h.get("isin")) if k]
            cls = h.get("asset_type")
            for k in keys:
                out[k] = (cls, keys)
            if h.get("name"):
                out["name:" + str(h["name"]).strip()] = (cls, keys)
    return out


def buys(trades, since: str, types: dict, hidx: dict) -> list[dict]:
    """Покупки с даты since: одна запись на (день, бумага), класс stock | bond | fund."""
    agg: dict[tuple[str, str], dict] = {}
    for t in trades:
        if t.operation != "Покупка" or t.ticker.startswith("Деньги") or t.ticker in MONEY_FUNDS:
            continue
        d = t.date.isoformat()
        if d < since:
            continue
        hit = hidx.get(t.ticker) or (hidx.get("name:" + t.name.strip()) if t.name else None)
        keys = list(hit[1]) if hit else [t.ticker]
        cls = types.get(t.ticker) or (hit[0] if hit else None)
        if cls not in CLASSES:
            for k in keys:
                if types.get(k) in CLASSES:
                    cls = types[k]
                    break
        if cls not in CLASSES:
            continue
        key = t.ticker if cls == "stock" else keys[0]
        a = agg.setdefault((d, key), {"date": d, "key": key, "class": cls, "keys": keys, "buy_rub": 0.0})
        a["buy_rub"] += abs(t.rub_amount)
    return sorted(agg.values(), key=lambda x: (x["date"], x["key"]))


def late_of(st: dict | None, day: str) -> str | None:
    """Строка ряда за день покупки, записанная позже LATE_AFTER МСК → «ЧЧ:ММ» её записи; иначе None."""
    if not isinstance(st, dict) or st.get("date") != day:
        return None
    at = str(st.get("built_at") or st.get("written_at") or "")
    m = re.match(r"^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2})", at)
    if not m:
        return None
    hm = m.group(1)
    try:                                   # время с поясом не МСК — к МСК
        t = dt.datetime.fromisoformat(at)
        if t.tzinfo is not None:
            hm = t.astimezone(dt.timezone(dt.timedelta(hours=3))).strftime("%H:%M")
    except ValueError:
        pass
    return hm if hm > LATE_AFTER else None


def state_for(state: dict[str, dict], day: str) -> dict | None:
    """Ближайшая строка ряда без error не позже day и не старше STATE_MAX_AGE дней."""
    d0 = dt.date.fromisoformat(day)
    for d in sorted((x for x in state if x <= day), reverse=True):
        if (d0 - dt.date.fromisoformat(d)).days > STATE_MAX_AGE:
            return None
        if not state[d].get("error"):
            return state[d]
    return None


def _num(v) -> Decimal | None:
    try:
        x = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return x if x.is_finite() else None


def residual_for(res: dict[str, dict], keys: list[str], day: str) -> tuple[str, dict] | None:
    """Остаток бумаги в день сделки; нет — в предыдущий торговый день ряда (не дальше PREV_MAX_DAYS)."""
    d0 = dt.date.fromisoformat(day)
    cands = [day] + sorted((x for x in res if x < day), reverse=True)[:1]
    for d in cands:
        if (d0 - dt.date.fromisoformat(d)).days > PREV_MAX_DAYS:
            break
        items = (res.get(d) or {}).get("items") or {}
        for k in keys:
            e = items.get(k)
            if isinstance(e, dict) and _num(e.get("z")) is not None:
                return d, e
    return None


def weakenings(owner: dict | None) -> dict[str, list[dict]]:
    """Версии условий с пометкой weakened (ослабление чужого запрета владельцем) → {ключ бумаги: [{id, version, at, until,
    reason, what}]}; битые пометки пропускаются."""
    out: dict[str, list[dict]] = {}
    for d in (owner or {}).get("defs") or []:
        w = d.get("weakened") if isinstance(d, dict) else None
        at = _day(d.get("created_at")) if isinstance(w, dict) else ""
        until = str(w.get("until") or "")[:10] if isinstance(w, dict) else ""
        if not (isinstance(w, dict) and re.match(r"^\d{4}-\d{2}-\d{2}$", at) and re.match(r"^\d{4}-\d{2}-\d{2}$", until)
                and isinstance(w.get("reason"), str) and w["reason"].strip() and isinstance(d.get("key"), str)):
            continue
        out.setdefault(d["key"], []).append({"id": d.get("id"), "version": d.get("version"), "at": at, "until": until,
                                             "reason": w["reason"].strip(), "what": list(w.get("what") or [])})
    # снятие чужого запрета (withdrawn.ban_until пишет apply_condition withdraw у условия-запрета не автора): день снятия — начало окна
    for d in (owner or {}).get("defs") or []:
        wd = d.get("withdrawn") if isinstance(d, dict) else None
        at = _day(wd.get("at")) if isinstance(wd, dict) else ""
        until = str(wd.get("ban_until") or "")[:10] if isinstance(wd, dict) else ""
        if (isinstance(wd, dict) and isinstance(d.get("key"), str) and isinstance(wd.get("reason"), str) and wd["reason"].strip()
                and re.match(r"^\d{4}-\d{2}-\d{2}$", at) and re.match(r"^\d{4}-\d{2}-\d{2}$", until)):
            out.setdefault(d["key"], []).append({"id": d.get("id"), "version": d.get("version"), "at": at, "until": until,
                                                 "reason": wd["reason"].strip(), "what": ["withdrawn"]})
    # снятие чужого запрета отметкой «не актуально» (owner_mark dismissed с data.reason и data.ban_until — пишет hub-api
    # только у чужого условия-запрета); старые отметки без причины — не ослабление
    key_of = {d.get("id"): d.get("key") for d in (owner or {}).get("defs") or [] if isinstance(d, dict)}
    for e in (owner or {}).get("events") or []:
        data = e.get("data") if isinstance(e.get("data"), dict) else {}
        at, until = _day(e.get("at")), str(data.get("ban_until") or "")[:10]
        key = key_of.get(e.get("condition_id"))
        if not (e.get("event") == "owner_mark" and data.get("mark") == "dismissed" and e.get("by") == "owner"
                and isinstance(data.get("reason"), str) and data["reason"].strip() and isinstance(key, str)
                and re.match(r"^\d{4}-\d{2}-\d{2}$", at) and re.match(r"^\d{4}-\d{2}-\d{2}$", until)):
            continue
        out.setdefault(key, []).append({"id": e["condition_id"], "version": e.get("version"), "at": at, "until": until,
                                        "reason": data["reason"].strip(), "what": ["dismissed"]})
    # «вернуть» (reopened) условия закрывает окно: покупки со дня «вернуть» в счёт «после ослабления» не идут (запрет снова
    # действует); «вернуть» раньше ослабления окна не трогает
    reopened: dict[Any, list[str]] = {}
    for e in (owner or {}).get("events") or []:
        if e.get("event") == "reopened" and re.match(r"^\d{4}-\d{2}-\d{2}$", _day(e.get("at"))):
            reopened.setdefault(e.get("condition_id"), []).append(_day(e.get("at")))
    for ws in out.values():
        for w in ws:
            w["closed"] = min((x for x in reopened.get(w["id"], []) if x >= w["at"]), default=None)
    return out


def build(trades, snaps: list[tuple[dt.date, dict]], types: dict, state: dict[str, dict], res: dict[str, dict],
          events: tuple[dict[str, list[str]], set[str]], k: Decimal, comments: dict | None = None,
          owner: dict | None = None) -> dict:
    """Блок rule_checks журнала (форма — шапка модуля). comments — load_comments, owner — owner_context журнала
    (решения, определения и события условий) для changed_same_day."""
    if not state:
        return {"schema": SCHEMA, "status": "no_state", "since": None}
    since = min(state)
    bond_since = min((d for d, r in state.items() if "bond" in ((r or {}).get("scope") or [])), default=None)
    ev_by, covered = events
    hidx = holdings_index(snaps)
    comments = comments or {}
    against, soft, dips, unknown, off_buys, after_w = [], [], [], [], [], []
    weak = weakenings(owner)
    n_rule = n_na = 0
    bs = buys(trades, since, types or {}, hidx)
    for b in bs:
        base = {"date": b["date"], "key": b["key"], "buy_rub": round(b["buy_rub"], 2)}
        n_ag0, n_un0, n_so0, n_of0 = len(against), len(unknown), len(soft), len(off_buys)
        st = state_for(state, b["date"])
        scope = (st or {}).get("scope") or ["stock"]
        # классы, которые ряд ведёт на дату сделки: акции всегда, облигации — с первой строки со scope bond
        led = {"stock"} | ({"bond"} if bond_since and b["date"] >= bond_since else set())
        late = late_of(st, b["date"])
        lt = {"state_late": True, "state_written_at": late} if late else {}
        if st is not None and b["class"] not in scope and b["class"] in led:
            unknown.append(dict(base, why="в строке ряда этот класс не посчитан (сбой части расчёта)", state_date=st["date"]))
        elif b["class"] not in led and b["class"] not in scope:
            n_na += 1
        elif st is None:
            unknown.append(dict(base, why=f"нет строки ряда за {STATE_MAX_AGE} дня до сделки"))
        else:
            blocked = st.get("blocked") or {}
            hit = next(((kk, blocked[kk]) for kk in b["keys"] if kk in blocked), None)
            ck = st.get("checked_keys")
            unk = hit is None and isinstance(ck, list) and not any(kk in ck for kk in b["keys"])
            if unk:
                unknown.append(dict(base, why="расчёт дня бумагу не оценивал", state_date=st["date"]))
            else:
                n_rule += 1
            # покупка, ушедшая в unknown, пометки inputs_off не несёт: одна покупка — в одном списке
            offs = [] if unk else [x for x in (st.get("inputs_off") or []) if b["class"] in INPUT_CLASSES.get(x, ())]
            if hit:
                codes = [c for c in str(hit[1].get("reason") or "").split("; ") if c]
                ban = [c for c in codes if is_ban(c)]
                rest = [c for c in codes if not is_ban(c)]
                if not ban:
                    soft.append(dict(base, **{"class": b["class"]}, reasons=codes, state_date=st["date"], **lt,
                                     **({"inputs_off": offs} if offs else {})))
                else:
                    rec = dict(base, **{"class": b["class"]}, reasons=ban, unblock_by=hit[1].get("unblock_by"),
                               state_date=st["date"], changed_same_day=changed_same_day(owner, b["keys"], b["date"]), **lt)
                    if rest:
                        rec["other_reasons"] = rest
                    cm_ = comments.get((b["date"], b["key"]))
                    if cm_:
                        rec["owner_comment"] = cm_["owner_comment"]
                        rec["answered_at"] = cm_.get("answered_at")
                    against.append(rec)
            if offs and not (hit and any(is_ban(c) for c in str(hit[1].get("reason") or "").split("; "))):
                off_buys.append(dict(base, **{"class": b["class"]}, inputs_off=offs, state_date=st["date"]))
        # покупка после ослабления чужого запрета (не «вопреки» и не unknown). Одна покупка — в одном счёте: приоритет
        # «вопреки» > unknown > «после ослабления» > blocked_not_ban / inputs_off (последние два объясняют причину блока, а
        # ослабление её сняло — покупка уходит из них в «после ослабления»). dip_without_event — отдельное измерение (по ряду
        # остатков, не по запрету), с остальными не пересекается по смыслу
        if len(against) == n_ag0 and len(unknown) == n_un0:
            ws = [w for kk in b["keys"] for w in weak.get(kk, [])
                  if w["at"] <= b["date"] <= w["until"] and (w["closed"] is None or b["date"] < w["closed"])]
            if ws:
                del soft[n_so0:], off_buys[n_of0:]
                w = max(ws, key=lambda x: (x["at"], x["version"] or 0))
                after_w.append(dict(base, **{"class": b["class"]}, condition_id=w["id"], version=w["version"],
                                    weakened_at=w["at"], until=w["until"], reason=w["reason"], what=w["what"]))
        r = residual_for(res, b["keys"], b["date"])
        if r is not None and _num(r[1].get("z")) <= -k:
            d0 = dt.date.fromisoformat(b["date"])
            lo = (d0 - dt.timedelta(days=EVENT_DAYS)).isoformat()
            checked = any(kk in covered for kk in b["keys"])
            had = any(lo <= x <= b["date"] for kk in b["keys"] for x in ev_by.get(kk, []))
            if not had:
                dips.append(dict(base, own_pct=r[1].get("own"), z=r[1].get("z"), res_date=r[0], events_checked=checked))
    return {
        "schema": SCHEMA, "status": "ok", "ban_rules": BAN_RULES, "since": since, "last_state": max(state), "sigma_k": f"{k:g}",
        "summary": {"since": since, "buys_checked": len(bs), "rule_checked": n_rule, "against_rule": len(against),
                    "against_rule_unanswered": sum(1 for x in against if not x.get("owner_comment")),
                    "blocked_not_ban": len(soft), "inputs_off_n": len(off_buys), "after_weakening": len(after_w),
                    "dip_without_event": len(dips), "unknown": len(unknown), "rule_not_covered": n_na},
        "against_rule": against, "blocked_not_ban": soft, "inputs_off_buys": off_buys, "after_weakening": after_w,
        "dip_without_event": dips, "unknown": unknown,
    }


def build_from_root(root: Path, trades, snaps: list[tuple[dt.date, dict]], types: dict | None,
                    owner: dict | None = None) -> dict:
    """Чтение рядов и комментариев из корня библиотеки + build. Файлов нет — no_state; сбой чтения не роняет сборку журнала."""
    root = Path(root)
    return build(trades, snaps, types or {}, load_series(root, STATE_DIR), load_series(root, RESIDUALS_DIR),
                 load_events(root), sigma_k(root), load_comments(root), owner)
