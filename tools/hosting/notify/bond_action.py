"""Правило сайта для разбора облигаций эмитента: действие по выпуску из ответа модели о кредите и того, что знает только
сайт (рейтинг и план по ступеням, спред к полосе группы, лимит и корзина, срок до погашения или безотзывной оферты).
Таблица — `bond_rules.json` (bond-rules@1); постановка, ревью и решения владельца — `docs/api-migration/bond-memo-spec.md`
§4, §8.3, §9–§10, §17, реализация — там же, §12.

decide(credit, *, signal, issue, facts, prev, rules=None, quote=None) → {row, code, action, action_ru, why, note, credit,
credit_used, credit_note, second_watch, state, offer, offer_text, reasons, why_detail}:
  credit  ответ модели о кредите: ok | watch | distress | unknown;
  signal  вид сигнала в ответе модели: rating_action | fin_worse | event | gap | spread_wide | tech_default | none;
  quote   цитата события из ответа модели (bond_check: computed.distress_quote) — подставляется в строку distress_model;
  issue   запись выпуска из набора bond-pack@1 (issues[]): нужны excluded, type.known, spread.position, redemption.date,
          offer, offer_kind, offer_detail {start, end}, calendar.offers (окно заявок оферты);
  facts   то, что программа знает о выпуске (bond_pack.issue_facts):
            today            ГГГГ-ММ-ДД — день набора;
            fin_available    есть ли отчётность эмитента в архиве;
            tech_default     дефолт по описанию биржи (HASDEFAULT) или технический дефолт (HASTECHNICALDEFAULT), признак
                             которого появился после прошлого разбора — строка distress при любом ответе модели;
            tech_default_past признак технического дефолта у биржи стоит дольше thresholds.tech_default_hold_workdays
                             рабочих дней от разбора, на котором замечен впервые: «возможны проблемы — проверить
                             вручную», не «продать» (§17 п. 5, §18);
            tech_default_undated признак технического дефолта у биржи без даты первого появления (прошлого разбора нет,
                             он был без описания биржи или признак стоял уже на нём без даты): «разобрать вручную» (§18);
            rating_default   действующий рейтинг выпуска или эмитента в дефолтной категории шкалы (RD, SD, D) — та же
                             строка distress, что у технического дефолта, при любом ответе модели;
            downgrade        None | {to_bucket, to_plan_pct, to_share_pct, to_share_in_pct, gap_cls_pct} — СМЕНА СТУПЕНИ
                             худшего действующего рейтинга на худшую после последнего разбора с ответом ok (нет такого —
                             весь журнал агентств; §16, §17 п. 1): ступень плана, в которую перешла бумага, её плановая
                             доля и фактическая — от плана облигаций (to_share_pct) и внутри облигаций (to_share_in_pct),
                             проценты строкой; to_plan_pct «0» у ступени ниже лестницы. «Снижать до плана» — только если
                             доля выше плана по обеим базам, есть одна — по ней (bond-rating-steps-spec.md §11.4).
                             Понижение внутри ступени и понижение агентством, чей рейтинг не худший, сюда не попадают —
                             это сигнал rating_action_same_tier;
            rating           {no_fin_ok: bool | None, last_action: ГГГГ-ММ-ДД | None} — худший действующий рейтинг не
                             ниже thresholds.no_fin_min_rating и дата последнего действия агентства (эмитент без отчётности);
            fx_rating        na (выпуск не валютный) | ok | below | none — валютный или замещающий выпуск: худший
                             действующий рейтинг не ниже thresholds.fx_min_rating, ниже, действующего нет (§17 п. 7);
            step_plan        in_plan | out | na — ступень худшего действующего рейтинга по плану: плановая доля больше 0,
                             вне плана (план 0 % или ниже лестницы), не применимо или план неизвестен (§17 п. 2);
            room             open | exhausted | unknown — лимит на эмитента и корзина плана (корзина закрыта, если
                             заполнена хотя бы по одной базе — bucket_room);
            room_detail      из чего сложился room (bond_pack.issue_facts): {issuer, bucket: open | exhausted | unknown,
                             issuer_pct, issuer_ceiling_pct, bucket_name, bucket_plan_pct, bucket_fact_pct (от плана
                             облигаций), bucket_fact_in_pct (внутри облигаций), gap_cls_pct (перевес класса, % плана
                             облигаций)}; на выбор
                             строки не влияет — только конкретная причина строки с why_from (нет — общая формулировка);
            signals          [{kind, id, date, reference?}] — сигналы, подтверждённые программой (bond_pack.watch_signals)
                             по эмитенту, в том числе справочные (REFERENCE_KINDS: «дата погашения прошла»); непустой
                             список закрывает докупку при ответе ok (строка ok_signals — защита от ответа, нарушившего
                             промт); справочные и NOT_ESCALATING не считаются «новым видом» для второго watch;
            conditions       [{id, created_at, status, fired_at}] — открытые условия по выпускам эмитента;
  prev    прошлый разбор эмитента или None: {credit, at: ГГГГ-ММ-ДД, signals: [{kind, id}]};
  rules   таблица (dict формы bond-rules@1); по умолчанию — файл bond_rules.json рядом с модулем.
«Не платит» по ответу модели без основания, подтверждённого программой (tech_default, rating_default), — строка
distress_model «разобрать вручную», не «продать» (§18).
Порядок вычисления: (0) пометка по оферте (offer_info) — при любом ответе и любой строке, в том числе у исключённого
выпуска; (1) выпуск исключён (субординированный, бессрочный): при поводе (дефолт, технический дефолт, рейтинг в
дефолтной категории, понижение ступени, ответ distress) — строка excluded_review «разобрать вручную: <причина>», иначе
action None; таблица не смотрится; (2) эмитент без отчётности: ok допустим только при rating.no_fin_ok и действии
агентства не старше no_fin_action_months — иначе ok трактуется как unknown (credit_used, credit_note); (3) предикаты
состояния (state); (4) строки таблицы по порядку.
Предикаты: credit, signal, tech_default, tech_default_past, tech_default_undated, rating_default, downgrade (zero | over_plan | within_plan |
unknown_plan | none), second_watch, near_redemption, spread (inside | wide | narrow | no_data), room, fin, type_known,
signals (есть ли подтверждённые сигналы программы по эмитенту), fx_rating, step_plan. Условие строки — объект {предикат:
[допустимые значения]} или список таких объектов (подходит любой); неизвестный предикат или значение — ValueError.

Конкретная причина (строка таблицы с why_from: spread_room — ok_hold): reasons — те из причин «спред ниже полосы
группы» / «спред не считается: <почему>» / «лимит на эмитента исчерпан» / «корзина <имя> исчерпана» / «лимит на
эмитента (доля корзины) неизвестен», что верны для выпуска (оси spread и room, как у выбора строки), и why_detail —
why_tpl строки с ними; у остальных строк reasons [] и why_detail None. Код и действие строки от этого не меняются.

Чистая функция без ввода-вывода (кроме чтения таблицы по умолчанию). Только stdlib, проценты — Decimal.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "bond_rules.json"
RULES_SCHEMA = "bond-rules@1"
CREDITS = ("ok", "watch", "distress", "unknown")
SIGNALS = ("rating_action", "fin_worse", "event", "gap", "spread_wide", "tech_default", "none")
ACTIONS = ("sell", "reduce", "manual", "hold_closed", "hold", "topup")
PREDICATES = {"credit": CREDITS, "signal": SIGNALS, "tech_default": (True, False), "tech_default_past": (True, False),
              "tech_default_undated": (True, False), "rating_default": (True, False),
              "downgrade": ("zero", "over_plan", "within_plan", "unknown_plan", "none"), "second_watch": (True, False),
              "near_redemption": (True, False), "spread": ("inside", "wide", "narrow", "no_data"),
              "room": ("open", "exhausted", "unknown"), "fin": (True, False), "type_known": (True, False),
              "signals": (True, False), "fx_rating": ("na", "ok", "below", "none"),
              "step_plan": ("in_plan", "out", "na")}
# справочные сигналы программы: не про кредит, закрывают только докупку; негативный прогноз агентства — справочный факт
# (решение владельца, bond-memo-spec §18.4)
REFERENCE_KINDS = ("matured", "rating_outlook")
NEW_BY_ID = ("rating_action", "event")   # новое событие того же вида (новый id) — новый сигнал (решение)
# подтверждённые сигналы, которые закрывают докупку, но поводом для «снижать» не служат: понижение внутри ступени или
# агентством, чей рейтинг не худший (решение владельца, §17 п. 1) — «новым видом» второго watch не считаются
NOT_ESCALATING = REFERENCE_KINDS + ("rating_action_same_tier",)
THRESHOLDS = ("watch_again_days", "near_redemption_months", "no_fin_action_months", "no_fin_min_rating",
              "spread_band_pct", "put_window_days", "fx_min_rating", "tech_default_hold_workdays",
              "offer_unknown_kind_days")
INT_THRESHOLDS = ("watch_again_days", "near_redemption_months", "no_fin_action_months", "put_window_days",
                  "tech_default_hold_workdays", "offer_unknown_kind_days")
RATING_THRESHOLDS = ("no_fin_min_rating", "fx_min_rating")     # ступень сравнимой шкалы; шкалу сверяет bond_pack
EXCLUDED = ("subordinated", "perpetual")
EXCLUDED_WHY = {"subordinated": "субординированный выпуск — в первой версии не разбирается: списание возможно без дефолта "
                                "эмитента; действие не считается",
                "perpetual": "бессрочный выпуск — в первой версии не разбирается; действие не считается"}
EXCLUDED_NAME = {"subordinated": "субординированный выпуск", "perpetual": "бессрочный выпуск"}
EXIT_CREDITS = ("watch", "unknown", "distress")    # при таком ответе (или действии ниже «держать») оферта — способ выйти
EXIT_ACTIONS = ("sell", "reduce", "manual")
WHY_FROM = ("spread_room",)     # строки с конкретной причиной по осям spread и room (hold_reasons)


def load_rules(path=None):
    """Таблица правила из файла (по умолчанию bond_rules.json рядом с модулем) → dict; форма проверяется."""
    with open(path or RULES_FILE, encoding="utf-8") as f:
        return check_rules(json.load(f))


def _int(x):
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None


def check_rules(rules):
    """Проверка формы таблицы bond-rules@1 → та же таблица; не та форма — ValueError."""
    if not isinstance(rules, dict) or rules.get("schema") != RULES_SCHEMA:
        raise ValueError(f"таблица правила — не {RULES_SCHEMA}")
    th = rules.get("thresholds")
    if not isinstance(th, dict) or set(THRESHOLDS) - set(th):
        raise ValueError("thresholds: нужны " + ", ".join(THRESHOLDS))
    for k in INT_THRESHOLDS:
        if _int(th[k]) is None:
            raise ValueError(f"thresholds.{k} — целое неотрицательное число, получено {th[k]!r}")
    for k in RATING_THRESHOLDS:
        if not isinstance(th[k], str) or not th[k].strip():
            raise ValueError(f"thresholds.{k} — ступень сравнимой шкалы строкой (например \"A-\"), получено {th[k]!r}")
    band = th["spread_band_pct"]
    if (not isinstance(band, list) or len(band) != 2 or any(_int(x) is None for x in band)
            or not 0 < band[0] < band[1] < 100):
        raise ValueError(f"thresholds.spread_band_pct — [нижний, верхний] процентиль, 0 < нижний < верхний < 100, "
                         f"получено {band!r}")
    acts = rules.get("actions")
    if not isinstance(acts, dict) or set(acts) != set(ACTIONS):
        raise ValueError("actions — подпись на каждое действие " + ", ".join(ACTIONS))
    rows = rules.get("rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("в таблице правила нет строк rows")
    codes = set()
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or not r.get("code"):
            raise ValueError(f"строка {i}: нет code")
        if r["code"] in codes:
            raise ValueError(f"строка {i}: код {r['code']} повторяется")
        codes.add(r["code"])
        if r.get("action") not in ACTIONS:
            raise ValueError(f"строка {i} ({r['code']}): action из {', '.join(ACTIONS)}")
        alts = _alts(r.get("when"))
        for alt in alts:
            for k, v in alt.items():
                if k not in PREDICATES or not isinstance(v, list) or not v or any(x not in PREDICATES[k] for x in v):
                    raise ValueError(f"строка {i} ({r['code']}): условие {k!r} — список значений из "
                                     f"{', '.join(map(str, PREDICATES.get(k, ())))}")
        whys = r.get("whys")
        if whys is not None and (not isinstance(whys, list) or len(whys) != len(alts)
                                 or not all(w is None or isinstance(w, str) for w in whys)):
            raise ValueError(f"строка {i} ({r['code']}): whys — по строке (или null) на каждый вариант when")
        if "why_from" in r and (r["why_from"] not in WHY_FROM or not isinstance(r.get("why_tpl"), str)
                                or "{reasons}" not in r["why_tpl"]):
            raise ValueError(f"строка {i} ({r['code']}): why_from из {', '.join(WHY_FROM)} и why_tpl с {{reasons}}")
    return rules


def _alts(when):
    if isinstance(when, dict):
        return [when]
    if isinstance(when, list) and when and all(isinstance(x, dict) for x in when):
        return when
    raise ValueError(f"условие строки — объект или список объектов, получено {when!r}")


def _pct(x):
    if x is None or isinstance(x, bool):
        return None
    try:
        v = Decimal(str(x).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return None
    return v if v.is_finite() else None


def _day(x):
    try:
        return date.fromisoformat(str(x)[:10])
    except (TypeError, ValueError):
        return None


def add_months(d, n):
    """Дата + n календарных месяцев (31.08 + 6 → 28/29.02)."""
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
    return date(y, m, min(d.day, last))


def downgrade_kind(dg):
    """facts.downgrade → zero | over_plan | within_plan | unknown_plan | none (см. шапку модуля). Доля ступени — по
    обеим базам (bond-rating-steps-spec.md §11.4): over_plan, только если доля выше плана и от плана облигаций
    (to_share_pct), и внутри облигаций (to_share_in_pct); есть одна из них — по ней; нет обеих — unknown_plan."""
    if not isinstance(dg, dict):
        return "none"
    plan = _pct(dg.get("to_plan_pct"))
    if plan is None:
        return "unknown_plan"
    if plan == 0:
        return "zero"
    shares = [v for v in (_pct(dg.get("to_share_pct")), _pct(dg.get("to_share_in_pct"))) if v is not None]
    if not shares:
        return "unknown_plan"
    return "over_plan" if min(shares) > plan else "within_plan"


def bucket_room(plan, fact, fact_in):
    """Закрытие докупки по корзине (bond-rating-steps-spec.md §11.4) → exhausted | open | None: exhausted, если доля
    на плане или выше хотя бы по одной базе (от плана облигаций fact, внутри облигаций fact_in); плана или обеих долей
    нет — None."""
    plan, shares = _pct(plan), [v for v in (_pct(fact), _pct(fact_in)) if v is not None]
    if plan is None or not shares:
        return None
    return "exhausted" if max(shares) >= plan else "open"


def second_watch(prev, facts, today, days):
    """Второе «возможны проблемы» (решение владельца, §8.3 п. 3 и §10): прошлый разбор с watch не моложе days
    дней И (новый независимый сигнал — вид, которого не было в прошлом разборе, или новое событие того же вида: действие
    агентства или событие эмитента с id, которого не было (у event id — от даты, типа и заголовка; решение владельца
), — ИЛИ сработало условие, заведённое после прошлого разбора). → (bool, причина).
    prev.series (bond_drafts.series_of, серверный контур §19) — серия подряд идущих разборов watch: срок — от начала
    серии, «новый» — сигнал, которого не было ни в одном разборе серии; без series — прежнее правило по prev."""
    if not isinstance(prev, dict):
        return False, None
    ser = prev.get("series")
    if isinstance(ser, dict) and ser.get("credit") == "watch" and prev.get("credit") == "watch":
        prev = {**prev, "at": ser.get("since") or prev.get("at"), "signals": ser.get("signals") or []}
    if prev.get("credit") != "watch":
        return False, None
    at = _day(prev.get("at"))
    if at is None or today is None:
        return False, "дата прошлого разбора неизвестна — как первое «возможны проблемы»"
    if (today - at).days < days:
        return False, f"прошлый разбор с тем же ответом моложе {days} дней — как первое «возможны проблемы»"
    old = [s for s in prev.get("signals") or [] if isinstance(s, dict)]
    kinds, ids = {s.get("kind") for s in old}, {s.get("id") for s in old if s.get("id")}
    for s in facts.get("signals") or []:
        if not isinstance(s, dict) or s.get("kind") in NOT_ESCALATING:
            continue
        if s.get("kind") not in kinds:
            return True, f"новый вид сигнала: {s.get('kind')}"
        if s.get("kind") in NEW_BY_ID and s.get("id") and s["id"] not in ids:
            return True, "новое действие агентства" if s["kind"] == "rating_action" else "новое событие эмитента"
    for c in facts.get("conditions") or []:
        if not isinstance(c, dict):
            continue
        ca = _day(c.get("created_at"))
        if ca is not None and ca > at and (c.get("status") == "fired" or c.get("fired_at")):
            return True, f"сработало условие {c.get('id')}, заведённое после прошлого разбора"
    return False, "нового независимого сигнала нет и условие, заведённое после прошлого разбора, не сработало — как первое"


def near_redemption(issue, today, months):
    """До погашения или безотзывной оферты (issue.redemption.date) меньше months месяцев → True | False (даты нет — False)."""
    d = _day(((issue or {}).get("redemption") or {}).get("date"))
    if d is None or today is None:
        return False
    return today <= d < add_months(today, months)


def _ru(d):
    return f"{d.day:02d}.{d.month:02d}.{d.year}"


def offer_window(issue, off=None):
    """Окно заявок оферты выпуска → (вид put | call | None, начало, конец) — даты date | None. Источник один для правила,
    набора (next_event) и проверки ответа: issues[].offer_detail (набор фактов), иначе запись графика монитора
    calendar.offers той же даты; вид — offer_kind выпуска, иначе kind из offer_detail или графика."""
    it = issue or {}
    off = off or _day(it.get("offer"))
    kind = it.get("offer_kind") if it.get("offer_kind") in ("put", "call") else None
    det = it.get("offer_detail") if isinstance(it.get("offer_detail"), dict) else {}
    cal = next((o for o in ((it.get("calendar") or {}).get("offers") or []) if isinstance(o, dict)
                and off is not None and _day(o.get("date")) == off), {})
    wf, wt = _day(det.get("start") or cal.get("start")), _day(det.get("end") or cal.get("end"))
    if kind is None and (det.get("kind") == "put" or cal.get("kind") == "put"):
        kind = "put"
    return kind, wf, wt


def offer_info(issue, today, days, unknown_days=None):
    """Пометка по оферте выпуска (решение владельца, §17 п. 4) → None | {kind, offer_date, window_from,
    window_to, days_left, state}:
      put, окно заявок известно (offer_detail.start/end или calendar.offers той же даты): окно ещё не закрылось и
        открыто (state open) либо откроется не позже чем через days дней (state soon); days_left — дней до конца окна;
      put, окна у биржи ещё нет: дата оферты не позже чем через days дней (state unset; окно биржа заполняет за одну–две
        недели до оферты); days_left — до даты оферты;
      вид оферты неизвестен (нет описания биржи и вида у монитора): если дата оферты не дальше unknown_days дней
        (thresholds.offer_unknown_kind_days; None — без предела) (state unknown_kind); дальше — None (строка в gaps
        набора остаётся);
      call, оферты нет или она прошла — None. Даты — ГГГГ-ММ-ДД. Окно — offer_window."""
    it = issue or {}
    off = _day(it.get("offer"))
    if off is None or today is None or off < today:
        return None
    kind, wf, wt = offer_window(it, off)
    if kind == "call":
        return None
    base = {"kind": kind or "unknown", "offer_date": off.isoformat(), "window_from": wf and wf.isoformat(),
            "window_to": wt and wt.isoformat()}
    if kind is None:
        if unknown_days is not None and off > today + timedelta(days=unknown_days):
            return None
        return dict(base, days_left=(off - today).days, state="unknown_kind")
    end = wt or off
    if wf is not None or wt is not None:
        if end < today or (wf is not None and wf > today + timedelta(days=days)):
            return None
        return dict(base, days_left=(end - today).days, state="open" if wf is None or wf <= today else "soon")
    if off > today + timedelta(days=days):
        return None
    return dict(base, days_left=(off - today).days, state="unset")


def offer_text(info, credit_used, action):
    """Строка пометки по оферте (факт, без совета «предъяви»): при ответе watch / unknown / distress или действии продать
    / снижать / разобрать вручную — «это способ выйти по цене оферты», иначе — «решить по оферте до <дата>»."""
    if not info:
        return None
    off = _ru(_day(info["offer_date"]))
    if info["state"] == "unknown_kind":
        return f"вид оферты {off} неизвестен: проверить, не put ли это"
    exit_ = credit_used in EXIT_CREDITS or action in EXIT_ACTIONS
    if info["state"] == "unset":
        return (f"оферта по требованию держателя {off}: окно заявок биржа ещё не назначила — "
                + ("это способ выйти по цене оферты, реши до её даты" if exit_ else "решить по оферте до её даты"))
    wt = _ru(_day(info["window_to"] or info["offer_date"]))
    if info["state"] == "soon":
        wf = _ru(_day(info["window_from"]))
        return (f"окно заявок по оферте откроется {wf} и закроется {wt}: "
                + ("это способ выйти по цене оферты — реши до конца окна" if exit_ else f"решить по оферте до {wt}"))
    if exit_:
        return f"окно оферты открыто до {wt}: это способ выйти по цене оферты — реши до конца окна"
    return f"окно заявок по оферте открыто: решить по оферте до {wt}"


def excluded_reasons(credit, facts):
    """Поводы разобрать вручную исключённый выпуск (§17 п. 6): дефолт, технический дефолт, рейтинг в дефолтной
    категории, понижение ступени, ответ «не платит» → [строки]."""
    out = []
    if credit == "distress":
        out.append("ответ о кредите — не платит")
    if facts.get("tech_default"):
        out.append("дефолт или технический дефолт по данным биржи")
    if facts.get("tech_default_past") or facts.get("tech_default_undated"):
        out.append("признак технического дефолта у биржи, дата неизвестна")
    if facts.get("rating_default"):
        out.append("рейтинг в дефолтной категории")
    if downgrade_kind(facts.get("downgrade")) != "none":
        out.append("понижение рейтинга на ступень ниже")
    return out


def state(credit, signal, issue, facts, prev, rules):
    """Предикаты таблицы и пояснения → (state, credit_used, credit_note, second_note)."""
    th = rules["thresholds"]
    today = _day(facts.get("today"))
    fin = bool(facts.get("fin_available"))
    used, note = credit, None
    if credit == "ok" and not fin:
        r = facts.get("rating") if isinstance(facts.get("rating"), dict) else {}
        la = _day(r.get("last_action"))
        fresh = la is not None and today is not None and la >= add_months(today, -th["no_fin_action_months"])
        if r.get("no_fin_ok") is not True or not fresh:
            used = "unknown"
            note = (f"эмитент без отчётности: «в порядке» допустимо только при худшем действующем рейтинге не ниже "
                    f"{th['no_fin_min_rating']} и действии агентства не старше {th['no_fin_action_months']} месяцев — "
                    + ("рейтинг ниже порога или не определён" if r.get("no_fin_ok") is not True
                       else "последнее действие агентства старше срока или без даты") + "; трактуется как «не оценить»")
    sw, sw_note = (second_watch(prev, facts, today, th["watch_again_days"]) if used == "watch" else (False, None))
    sp = ((issue or {}).get("spread") or {}).get("position")
    st = {"credit": used, "signal": signal, "tech_default": bool(facts.get("tech_default")),
          "tech_default_past": bool(facts.get("tech_default_past")) and not facts.get("tech_default"),
          "tech_default_undated": bool(facts.get("tech_default_undated")) and not facts.get("tech_default"),
          "rating_default": bool(facts.get("rating_default")),
          "downgrade": downgrade_kind(facts.get("downgrade")), "second_watch": sw,
          "near_redemption": near_redemption(issue, today, th["near_redemption_months"]),
          "spread": sp if sp in PREDICATES["spread"] else "no_data",
          "room": facts.get("room") if facts.get("room") in PREDICATES["room"] else "unknown",
          "fin": fin, "type_known": bool(((issue or {}).get("type") or {}).get("known")),
          "signals": any(isinstance(s, dict) for s in facts.get("signals") or []),
          "fx_rating": facts.get("fx_rating") if facts.get("fx_rating") in PREDICATES["fx_rating"] else "na",
          "step_plan": facts.get("step_plan") if facts.get("step_plan") in PREDICATES["step_plan"] else "na"}
    return st, used, note, sw_note


def _match(alt, st):
    return all(st[k] in v for k, v in alt.items())


def _quote(why, quote):
    if "{quote}" not in why:
        return why
    q = " ".join(str(quote or "").split())
    return why.replace("{quote}", f"«{q[:200]}»" if q else "цитаты события в ответе нет")


def _num(x):
    """Процент строкой набора → «12,5» (запятая, без хвостовых нулей); не число — None."""
    v = _pct(x)
    if v is None:
        return None
    t = format(v.normalize(), "f")
    return t.replace(".", ",")


def hold_reasons(st, issue, facts, rules):
    """Конкретные причины строки с why_from spread_room (ok_hold: ответ ok, но не «спред внутри полосы и место есть») —
    только верные для выпуска, по тем же осям spread и room, что выбор строки → [строки]. room_detail нет (набор до
    этого поля) — по общему room одной строкой «лимит на эмитента или корзина исчерпаны / неизвестны»."""
    out = []
    sp = (issue or {}).get("spread") if isinstance((issue or {}).get("spread"), dict) else {}
    lo, hi = rules["thresholds"]["spread_band_pct"]
    g = _num(sp.get("g_spread_bp"))
    blo, bhi = _num(sp.get("band_lo") or sp.get(f"p{lo}")), _num(sp.get("band_hi") or sp.get(f"p{hi}"))
    band = f"полоса группы {blo}–{bhi} б. п." if blo and bhi else None
    if st["spread"] in ("narrow", "wide"):
        side = "ниже" if st["spread"] == "narrow" else "выше"
        out.append(f"спред {side} полосы группы" + (f" ({g} б. п., {band})" if g and band else ""))
    elif st["spread"] == "no_data":
        why = " ".join(str(sp.get("reason") or "").split())
        out.append("спред не считается: " + (why[:160] if why else "причина в наборе не записана"))
    if st["room"] != "open":
        rd = facts.get("room_detail") if isinstance(facts.get("room_detail"), dict) else None
        if rd is None:
            out.append("лимит на эмитента или корзина " + ("исчерпаны" if st["room"] == "exhausted" else "неизвестны"))
        else:
            pct, ceil = _num(rd.get("issuer_pct")), _num(rd.get("issuer_ceiling_pct"))
            if rd.get("issuer") == "exhausted":
                out.append("лимит на эмитента исчерпан" + (f" ({pct} % при пределе {ceil} %)" if pct and ceil else ""))
            elif rd.get("issuer") != "open":
                out.append("лимит на эмитента неизвестен")
            name = f" {rd['bucket_name']}" if rd.get("bucket_name") else ""
            fact, plan = _num(rd.get("bucket_fact_pct")), _num(rd.get("bucket_plan_pct"))
            fact_in = _num(rd.get("bucket_fact_in_pct"))
            if rd.get("bucket") == "exhausted":
                # обе базы (bond-rating-steps-spec.md §11.5); набор до этапа 0 — без fact_in, прежней формулировкой
                if fact_in is not None and plan and fact is not None:
                    out.append(f"корзина{name} заполнена: {fact} % плана облигаций, {fact_in} % факта облигаций при "
                               f"плане {plan} %")
                    gap = _pct(rd.get("gap_cls_pct"))
                    if gap is not None and abs(gap) >= Decimal("0.5"):        # перевес класса — отдельной фразой
                        d = _num(abs(gap).quantize(Decimal("0.1")))
                        out.append(f"облигаций в целом на {d} % {'больше' if gap > 0 else 'меньше'} плана")
                elif fact_in is not None and plan:
                    out.append(f"корзина{name} заполнена: {fact_in} % облигаций при плане {plan} % (план облигаций не посчитан)")
                else:
                    out.append(f"корзина{name} исчерпана" + (f" ({fact} % при плане {plan} %)" if fact and plan else ""))
            elif rd.get("bucket") != "open":
                out.append(f"доля корзины{name} неизвестна" if name else "корзина неизвестна")
    return out


def decide(credit, *, signal="none", issue=None, facts=None, prev=None, rules=None, quote=None):
    """Действие сайта по выпуску (шапка модуля) → dict."""
    rules = check_rules(rules) if rules is not None else load_rules()
    if credit not in CREDITS:
        raise ValueError(f"credit: значение {credit!r} не из {', '.join(CREDITS)}")
    if signal not in SIGNALS:
        raise ValueError(f"signal: значение {signal!r} не из {', '.join(SIGNALS)}")
    facts = facts if isinstance(facts, dict) else {}
    th = rules["thresholds"]
    oi = offer_info(issue, _day(facts.get("today")), th["put_window_days"], th["offer_unknown_kind_days"])
    ex = (issue or {}).get("excluded")
    if ex:
        if ex not in EXCLUDED:
            raise ValueError(f"issue.excluded: значение {ex!r} не из {', '.join(EXCLUDED)}")
        why = excluded_reasons(credit, facts)
        act = "manual" if why else None
        return {"row": None, "code": "excluded_review" if why else "excluded", "action": act,
                "action_ru": rules["actions"][act] if act else None,
                "why": (f"разобрать вручную: {'; '.join(why)} — {EXCLUDED_NAME[ex]} таблицей не разбирается"
                        if why else EXCLUDED_WHY[ex]), "note": None,
                "credit": credit, "credit_used": None, "credit_note": None, "second_watch": False, "second_note": None,
                "state": None, "offer": oi, "offer_text": offer_text(oi, credit, act), "reasons": [], "why_detail": None}
    st, used, note, sw_note = state(credit, signal, issue, facts, prev, rules)
    for i, r in enumerate(rules["rows"], 1):
        alts = _alts(r["when"])
        hit = next((j for j, alt in enumerate(alts) if _match(alt, st)), None)
        if hit is None:
            continue
        whys = r.get("whys")
        why = whys[hit] if isinstance(whys, list) and whys[hit] else r.get("why") or ""
        reasons = hold_reasons(st, issue, facts, rules) if r.get("why_from") == "spread_room" else []
        return {"row": i, "code": r["code"], "action": r["action"], "action_ru": rules["actions"][r["action"]],
                "why": _quote(why, quote), "note": r.get("note"), "credit": credit, "credit_used": used, "credit_note": note,
                "second_watch": st["second_watch"], "second_note": sw_note, "state": st,
                "offer": oi, "offer_text": offer_text(oi, used, r["action"]), "reasons": reasons,
                "why_detail": r["why_tpl"].replace("{reasons}", "; ".join(reasons)) if reasons else None}
    raise ValueError(f"ни одна строка таблицы правила не подошла к состоянию {st}")
