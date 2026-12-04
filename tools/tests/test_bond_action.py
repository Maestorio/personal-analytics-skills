#!/usr/bin/env python3
"""Правило сайта для разбора облигаций эмитента — `tools/hosting/notify/bond_action.py` и таблица `bond_rules.json`
(bond-rules@1; постановка и решения владельца — §4, §8.3, §9–§10 постановки правила).

Без сети и модели, вымышленные выпуски: каждая строка таблицы на своём состоянии, порядок строк (первая подошедшая
выигрывает), оба исключения (близкое погашение — только для сигналов по цене и пробелу; эмитент без отчётности),
второе «возможны проблемы» (срок, новый независимый сигнал, новое действие агентства, сработавшее условие — и без них),
субординированный и бессрочный выпуск (действие не считается, при поводе — «разобрать вручную»), пороги — из таблицы, а
не из кода, проверка формы таблицы, полнота (любое состояние находит строку); решения владельца (§17):
ступень вне плана по плановой доле, валютные без лестницы с порогом fx_min_rating, признак технического дефолта без
даты, понижение внутри ступени не эскалирует, пометка по put-оферте при любом ответе; повторный аудит (§18):
«не платит» только по ответу модели — «разобрать вручную», признак технического дефолта без даты появления —
«разобрать вручную», «близкое погашение» — по spread_wide и gap без «держать», монотонность по ответу о кредите.
Запуск: python3 tools/tests/test_bond_action.py
"""
import copy
import itertools
import json
import sys
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools/hosting/notify"))
import bond_action as A  # noqa: E402

RULES = A.load_rules()
TODAY = "2026-11-28"


def issue(position="inside", red=None, excluded=None, known=True, offer=None, kind=None, start=None, end=None):
    det = {k: v for k, v in (("start", start), ("end", end)) if v}
    return {"isin": "RU000ZZB0001", "excluded": excluded, "type": {"known": known},
            "spread": {"position": position}, "redemption": {"date": red} if red else None,
            "offer": offer, "offer_kind": kind, "offer_detail": det or None}


def facts(**kw):
    f = {"today": TODAY, "fin_available": True, "tech_default": False, "tech_default_past": False, "downgrade": None,
         "rating": {"no_fin_ok": True, "last_action": "2026-09-01"}, "room": "open", "signals": [], "conditions": [],
         "fx_rating": "na", "step_plan": "in_plan"}
    f.update(kw)
    return f


def d(credit, signal="none", iss=None, rules=None, prev=None, **kw):
    return A.decide(credit, signal=signal, issue=iss or issue(), facts=facts(**kw), prev=prev,
                    rules=copy.deepcopy(rules or RULES))


CODES = [r["code"] for r in RULES["rows"]]


class Rows(unittest.TestCase):
    def test_order_follows_spec_order(self):
        """Порядок §8.3 п. 1: не платит → понижение до ступени с планом 0 % → второе watch → watch → unknown → ok."""
        for a, b in (("distress", "downgrade_zero"), ("downgrade_zero", "watch_second"), ("watch_second", "watch"),
                     ("watch", "unknown"), ("unknown", "ok_topup"), ("unknown", "ok_hold")):
            self.assertLess(CODES.index(a), CODES.index(b), (a, b))
        self.assertEqual(CODES[-1], "ok_hold")

    def test_distress_sell_signal_wording(self):
        x = d("ok", tech_default=True)
        self.assertEqual((x["code"], x["action"], x["action_ru"]), ("distress", "sell", "продать"))
        self.assertIn("продавать по рынку или ждать реструктуризации — решение владельца", x["why"])

    def test_distress_by_model_only_is_manual(self):
        """«Не платит» только по ответу модели (дефолта у биржи и рейтинга в дефолтной категории нет) — не «продать», а
        «разобрать вручную» с цитатой (повторный аудит 29.11, spec §18); с основанием программы — «продать»."""
        x = A.decide("distress", issue=issue(), facts=facts(), rules=copy.deepcopy(RULES),
                     quote="эмитент объявил о реструктуризации долга")
        self.assertEqual((x["code"], x["action"], x["action_ru"]), ("distress_model", "manual", "разобрать вручную"))
        self.assertIn("модель считает, что эмитент не платит — «эмитент объявил о реструктуризации долга»", x["why"])
        self.assertIn("цитаты события в ответе нет", d("distress")["why"])
        for kw in (dict(tech_default=True), dict(rating_default=True)):
            self.assertEqual((d("distress", **kw)["code"], d("distress", **kw)["action"]), ("distress", "sell"), kw)
        dg = {"to_bucket": "КОРП/B+", "to_plan_pct": "0", "to_share_pct": "1"}
        self.assertEqual(d("distress", downgrade=dg)["code"], "downgrade_zero")          # строже — остаётся «продать»
        dg = {"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "30.00"}
        self.assertEqual(d("distress", downgrade=dg)["code"], "downgrade_over_plan")

    def test_tech_default_is_distress_whatever_model_says(self):
        for c in ("ok", "watch", "unknown"):
            x = d(c, tech_default=True)
            self.assertEqual((x["code"], x["action"]), ("distress", "sell"), c)
            self.assertIn("технический дефолт", x["why"])

    def test_downgrade_to_zero_step_sell(self):
        dg = {"to_bucket": "КОРП/B+", "to_plan_pct": "0.00", "to_share_pct": "3.00"}
        for c in ("ok", "watch", "unknown"):
            x = d(c, downgrade=dg)
            self.assertEqual((x["code"], x["action"]), ("downgrade_zero", "sell"), c)
        x = d("ok", downgrade={"to_bucket": "ниже лестницы", "to_plan_pct": "0", "to_share_pct": None})
        self.assertEqual(x["action"], "sell")                      # ниже B- — ступени нет, план 0 %

    def test_downgrade_over_plan_reduce(self):
        x = d("ok", downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "25.50"})
        self.assertEqual((x["code"], x["action"], x["action_ru"]), ("downgrade_over_plan", "reduce", "снижать"))
        self.assertIn("снижать до плана", x["why"])

    def test_downgrade_within_plan_hold_closed(self):
        for dg in ({"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "20.00"},     # край: равно плану
                   {"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "5.00"},
                   {"to_bucket": None, "to_plan_pct": None, "to_share_pct": None}):            # валютный — вне лестницы
            x = d("ok", downgrade=dg)
            self.assertEqual((x["code"], x["action"]), ("downgrade", "hold_closed"), dg)

    def test_downgrade_kind_and_room_by_both_bases(self):
        """Т0-17 (bond-rating-steps-spec.md §11.4): «снижать до плана» — только если доля выше плана и от плана облигаций
        (to_share_pct), и внутри облигаций (to_share_in_pct); есть одна — по ней (нет доли класса — как до этапа 0); нет
        обеих — unknown_plan. Докупка закрыта (bucket_room), если корзина на плане или выше хотя бы по одной базе."""
        dk = lambda sp, sf, plan="20.00": A.downgrade_kind({"to_bucket": "КОРП/B+", "to_plan_pct": plan, "to_share_pct": sp,
                                                            "to_share_in_pct": sf})
        cases = ((("30.00", "40.00"), "over_plan"),            # перевешена и в плане, и внутри облигаций
                 (("28.00", "40.00"), "over_plan"),            # Т0-3: недовес класса, внутри вдвое выше плана
                 (("15.00", "40.00"), "within_plan"),          # внутри выше, от плана облигаций ниже — не «снижать»
                 (("22.00", "20.00"), "within_plan"),          # Т0-2/Т0-4: перевес класса или падение акций — только sP
                 (("20.00", "20.00"), "within_plan"),          # край: равно плану
                 ((None, "25.00"), "over_plan"),               # Т0-5: нет доли класса — по факту облигаций, как раньше
                 ((None, "15.00"), "within_plan"),
                 (("25.00", None), "over_plan"),
                 ((None, None), "unknown_plan"))
        for (sp, sf), want in cases:
            self.assertEqual(dk(sp, sf), want, (sp, sf))
        self.assertEqual(dk("30.00", "40.00", plan="0"), "zero")
        self.assertEqual(dk("30.00", "40.00", plan=None), "unknown_plan")
        self.assertEqual(A.downgrade_kind({"to_plan_pct": "20.00", "to_share_pct": "25.50"}), "over_plan")  # набор до этапа 0
        room = ((("20.00", "20.00", "10.00"), "exhausted"),    # от плана облигаций на плане
                (("20.00", "10.00", "25.00"), "exhausted"),    # внутри облигаций выше — недовес класса не открывает докупку
                (("20.00", "10.00", "15.00"), "open"),
                (("20.00", None, "20.00"), "exhausted"),
                (("20.00", None, "19.99"), "open"),
                (("20.00", None, None), None),
                ((None, "10.00", "10.00"), None))
        for (plan, sp, sf), want in room:
            self.assertEqual(A.bucket_room(plan, sp, sf), want, (plan, sp, sf))
        x = d("ok", downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "30.00", "to_share_in_pct": "25.00"})
        self.assertEqual((x["code"], x["action"]), ("downgrade_over_plan", "reduce"))
        self.assertIn("и от плана облигаций, и от факта облигаций", x["why"])
        x = d("ok", downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "15.00", "to_share_in_pct": "25.00"})
        self.assertEqual((x["code"], x["action"]), ("downgrade", "hold_closed"))
        self.assertIn("хотя бы по одной из баз", x["why"])

    def test_hold_reason_bucket_both_bases(self):
        """Т0-18: причина удержания по корзине — оба числа; перевес класса (|gap| ≥ 0,5 %) — отдельной фразой; нет плана
        облигаций — одно число с пометкой."""
        rd = lambda **kw: {"issuer": "open", "bucket": "exhausted", "bucket_name": "КОРП/A", "issuer_pct": "8.5",
                           "issuer_ceiling_pct": "10", "bucket_plan_pct": "12.0", **kw}
        cases = ((rd(bucket_fact_pct="13.20", bucket_fact_in_pct="12.00", gap_cls_pct="10.00"),
                  ["корзина КОРП/A заполнена: 13,2 % плана облигаций, 12 % факта облигаций при плане 12 %",
                   "облигаций в целом на 10 % больше плана"]),
                 (rd(bucket_fact_pct="8.40", bucket_fact_in_pct="12.00", gap_cls_pct="-30.00"),
                  ["корзина КОРП/A заполнена: 8,4 % плана облигаций, 12 % факта облигаций при плане 12 %",
                   "облигаций в целом на 30 % меньше плана"]),
                 (rd(bucket_fact_pct="12.04", bucket_fact_in_pct="12.00", gap_cls_pct="0.30"),
                  ["корзина КОРП/A заполнена: 12,04 % плана облигаций, 12 % факта облигаций при плане 12 %"]),
                 (rd(bucket_fact_pct=None, bucket_fact_in_pct="13.25", gap_cls_pct=None),
                  ["корзина КОРП/A заполнена: 13,25 % облигаций при плане 12 % (план облигаций не посчитан)"]))
        for det, want in cases:
            x = d("ok", iss=issue("inside"), room="exhausted", room_detail=det)
            self.assertEqual((x["code"], x["reasons"]), ("ok_hold", want), det)

    def test_held_in_out_of_plan_step_without_new_downgrade_holds(self):
        """Уже лежит в ступени вне плана без нового понижения — продажи нет, докупки тоже (§9, §17 п. 2)."""
        x = d("ok", step_plan="out")
        self.assertEqual((x["code"], x["action"]), ("ok_out_of_plan", "hold_closed"))
        self.assertEqual(d("ok", step_plan="na")["code"], "ok_topup")

    def test_watch_first_hold_closed(self):
        x = d("watch", "rating_action")
        self.assertEqual((x["code"], x["action"]), ("watch", "hold_closed"))
        self.assertIn("условие на отчёт или событие", x["why"])

    def test_unknown_hold_closed(self):
        self.assertEqual(d("unknown")["code"], "unknown")
        self.assertEqual(d("unknown")["action"], "hold_closed")

    def test_ok_inside_room_topup(self):
        x = d("ok")
        self.assertEqual((x["code"], x["action"], x["action_ru"]), ("ok_topup", "topup", "можно докупить"))

    def test_ok_wide_is_signal_not_permission(self):
        x = d("ok", iss=issue("wide"))
        self.assertEqual((x["code"], x["action"]), ("ok_spread_wide", "hold_closed"))
        self.assertIn("рынок требует больше, чем положено по рейтингу", x["why"])

    def test_ok_narrow_no_data_or_no_room_hold(self):
        for iss, room in ((issue("narrow"), "open"), (issue("no_data"), "open"), (issue("inside"), "exhausted"),
                          (issue("inside"), "unknown")):
            x = d("ok", iss=iss, room=room)
            self.assertEqual((x["code"], x["action"]), ("ok_hold", "hold"), (iss["spread"], room))

    def test_ok_hold_concrete_reasons(self):
        """ok_hold несёт конкретную причину (reasons, why_detail) — только верные для выпуска; код и действие те же,
        why — прежняя общая строка таблицы (страница показывает why_detail, старый черновик без него — why)."""
        rd = lambda **kw: {"issuer": "open", "bucket": "open", "bucket_name": "КОРП/A", "issuer_pct": "8.5",
                           "issuer_ceiling_pct": "10", "bucket_plan_pct": "12.0", "bucket_fact_pct": "13.25", **kw}
        narrow = issue("narrow")
        narrow["spread"].update(g_spread_bp=85, band_lo="120", band_hi="340")
        nodata = issue("no_data")
        nodata["spread"]["reason"] = "в группе меньше 5 выпусков — полосы нет"
        cases = (
            (narrow, "open", rd(), ["спред ниже полосы группы (85 б. п., полоса группы 120–340 б. п.)"]),
            (issue("narrow"), "open", rd(), ["спред ниже полосы группы"]),
            (nodata, "open", rd(), ["спред не считается: в группе меньше 5 выпусков — полосы нет"]),
            (issue("no_data"), "open", rd(), ["спред не считается: причина в наборе не записана"]),
            (issue("inside"), "exhausted", rd(issuer="exhausted", issuer_pct="10.4"),
             ["лимит на эмитента исчерпан (10,4 % при пределе 10 %)"]),
            (issue("inside"), "exhausted", rd(bucket="exhausted"), ["корзина КОРП/A исчерпана (13,25 % при плане 12 %)"]),
            (issue("inside"), "unknown", rd(issuer="unknown"), ["лимит на эмитента неизвестен"]),
            (issue("inside"), "unknown", rd(bucket="unknown", bucket_name=None), ["корзина неизвестна"]),
            (issue("inside"), "exhausted", rd(issuer="exhausted", bucket="unknown", issuer_pct=None),
             ["лимит на эмитента исчерпан", "доля корзины КОРП/A неизвестна"]),
            (issue("narrow"), "exhausted", rd(bucket="exhausted", bucket_fact_pct=None),
             ["спред ниже полосы группы", "корзина КОРП/A исчерпана"]),
            # набор без room_detail (до поля) — общая строка по оси room
            (issue("inside"), "exhausted", None, ["лимит на эмитента или корзина исчерпаны"]),
            (issue("inside"), "unknown", None, ["лимит на эмитента или корзина неизвестны"]),
        )
        for iss, room, det, want in cases:
            kw = {"room": room} if det is None else {"room": room, "room_detail": det}
            x = d("ok", iss=iss, **kw)
            self.assertEqual((x["code"], x["action"]), ("ok_hold", "hold"))
            self.assertEqual(x["reasons"], want, (iss["spread"], room, det))
            self.assertEqual(x["why_detail"], "в порядке, но " + "; ".join(want) + ": держать")
            self.assertTrue(x["why"].startswith("в порядке, но спред ниже полосы группы или не считается"))
        # спред внутри полосы — его в причинах нет; место есть — лимита и корзины нет
        x = d("ok", iss=issue("inside"), room="exhausted", room_detail=rd(issuer="exhausted"))
        self.assertFalse(any("спред" in r for r in x["reasons"]))
        x = d("ok", iss=issue("narrow"), room="open", room_detail=rd())
        self.assertFalse(any("лимит" in r or "корзин" in r for r in x["reasons"]))

    def test_concrete_reasons_only_on_why_from_rows(self):
        """У строк без why_from причины нет: reasons [] и why_detail None (страница берёт why)."""
        for x in (d("ok"), d("ok", iss=issue("wide")), d("watch"), d("unknown"),
                  A.decide("ok", issue=issue(excluded="perpetual"), facts=facts(), rules=copy.deepcopy(RULES))):
            self.assertEqual((x["reasons"], x["why_detail"]), ([], None), x["code"])

    def test_why_from_form_checked(self):
        bad = copy.deepcopy(RULES)
        next(r for r in bad["rows"] if r["code"] == "ok_hold")["why_tpl"] = "без подстановки"
        with self.assertRaises(ValueError):
            A.check_rules(bad)
        bad = copy.deepcopy(RULES)
        next(r for r in bad["rows"] if r["code"] == "ok_hold")["why_from"] = "other"
        with self.assertRaises(ValueError):
            A.check_rules(bad)

    def test_ok_type_unknown_hold(self):
        x = d("ok", iss=issue(known=False))
        self.assertEqual((x["code"], x["action"]), ("ok_type_unknown", "hold"))


class Exceptions(unittest.TestCase):
    def test_near_redemption_spread_or_gap_hold_closed(self):
        """Сигнала price программа не выдаёт (в форме ответа и проверке его нет) — строка срабатывает на рыночном
        spread_wide и пробеле gap; действие — «держать до погашения, не докупать», не свободнее первого watch (§18)."""
        for s in ("spread_wide", "gap"):
            x = d("watch", s, iss=issue(red="2027-05-27"))           # меньше 6 месяцев от 28.11.2026
            self.assertEqual((x["code"], x["action"], x["action_ru"]),
                             ("watch_near_redemption", "hold_closed", "держать, не докупать"), s)
            self.assertIn("держать до погашения, не докупать", x["why"])
        self.assertNotIn("price", A.SIGNALS)

    def test_near_redemption_not_for_credit_signals(self):
        """При понижении рейтинга, ухудшении долга или событии исключение не действует (§8.3 п. 5)."""
        for s in ("rating_action", "fin_worse", "event", "tech_default"):
            x = d("watch", s, iss=issue(red="2027-01-15"))
            self.assertEqual((x["code"], x["action"]), ("watch", "hold_closed"), s)

    def test_near_redemption_edges(self):
        self.assertEqual(d("watch", "gap", iss=issue(red="2027-05-28"))["code"], "watch")   # ровно 6 месяцев — уже нет
        self.assertEqual(d("watch", "gap", iss=issue(red="2026-11-28"))["code"], "watch_near_redemption")
        self.assertEqual(d("watch", "gap", iss=issue(red=None))["code"], "watch")
        self.assertEqual(A.add_months(date(2026, 8, 31), 6), date(2027, 2, 28))

    def test_no_fin_ok_allowed_only_hold(self):
        x = d("ok", fin_available=False)
        self.assertEqual((x["code"], x["action"], x["credit_used"]), ("ok_no_fin", "hold", "ok"))

    def test_no_fin_low_rating_becomes_unknown(self):
        x = d("ok", fin_available=False, rating={"no_fin_ok": False, "last_action": "2026-09-01"})
        self.assertEqual((x["code"], x["action"], x["credit"], x["credit_used"]), ("unknown", "hold_closed", "ok", "unknown"))
        self.assertIn("не ниже A-", x["credit_note"])
        self.assertIn("трактуется как «не оценить»", x["credit_note"])

    def test_no_fin_old_action_becomes_unknown(self):
        for la in ("2025-11-27", None):                             # старше 12 месяцев и без даты
            x = d("ok", fin_available=False, rating={"no_fin_ok": True, "last_action": la})
            self.assertEqual(x["credit_used"], "unknown", la)
        x = d("ok", fin_available=False, rating={"no_fin_ok": True, "last_action": "2025-11-28"})   # ровно 12 месяцев
        self.assertEqual(x["code"], "ok_no_fin")

    def test_no_fin_wide_still_hold_closed(self):
        x = d("ok", iss=issue("wide"), fin_available=False)
        self.assertEqual(x["code"], "ok_spread_wide")

    def test_no_fin_rule_does_not_touch_watch(self):
        x = d("watch", "event", fin_available=False, rating={"no_fin_ok": False, "last_action": None})
        self.assertEqual((x["code"], x["credit_used"]), ("watch", "watch"))


class SecondWatch(unittest.TestCase):
    PREV = {"credit": "watch", "at": "2026-10-20", "signals": [{"kind": "rating_action", "id": "issue:АКРА:down:2026-10-15"}]}

    def test_new_kind_after_30_days_reduce(self):
        x = d("watch", "event", prev=self.PREV, signals=[{"kind": "event", "id": "event:1", "date": "2026-11-20"}])
        self.assertEqual((x["code"], x["action"], x["second_watch"]), ("watch_second", "reduce", True))
        self.assertIn("новый вид сигнала", x["second_note"])

    def test_new_agency_action_same_kind_reduce(self):
        x = d("watch", "rating_action", prev=self.PREV,
              signals=[{"kind": "rating_action", "id": "issuer:НКР:down:2026-11-20", "date": "2026-11-21"}])
        self.assertEqual(x["code"], "watch_second")
        self.assertIn("новое действие агентства", x["second_note"])

    def test_condition_fired_after_first_reduce(self):
        x = d("watch", "rating_action", prev=self.PREV,
              signals=[{"kind": "rating_action", "id": "issue:АКРА:down:2026-10-15"}],
              conditions=[{"id": "c-old", "created_at": "2026-10-01", "status": "fired", "fired_at": "2026-11-01"},
                          {"id": "c-new", "created_at": "2026-10-21", "status": "fired", "fired_at": "2026-11-25"}])
        self.assertEqual(x["code"], "watch_second")
        self.assertIn("c-new", x["second_note"])

    def test_same_signal_after_30_days_is_first_watch(self):
        """Тот же неснятый сигнал через 30 дней без новых фактов не поднимает действие (§8.3 п. 3)."""
        x = d("watch", "rating_action", prev=self.PREV,
              signals=[{"kind": "rating_action", "id": "issue:АКРА:down:2026-10-15"}],
              conditions=[{"id": "c-old", "created_at": "2026-10-01", "status": "fired", "fired_at": "2026-11-01"},
                          {"id": "c-new", "created_at": "2026-10-21", "status": "pending", "fired_at": None}])
        self.assertEqual((x["code"], x["action"], x["second_watch"]), ("watch", "hold_closed", False))
        self.assertIn("нового независимого сигнала нет", x["second_note"])

    def test_younger_than_30_days_is_first_watch(self):
        prev = dict(self.PREV, at="2026-10-30")                    # 29 дней
        x = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"}])
        self.assertEqual(x["code"], "watch")
        self.assertIn("моложе 30 дней", x["second_note"])
        x = d("watch", "event", prev=dict(self.PREV, at="2026-10-29"), signals=[{"kind": "event", "id": "event:1"}])
        self.assertEqual(x["code"], "watch_second")                 # ровно 30 дней — можно

    def test_prev_not_watch_or_missing(self):
        for prev in (None, dict(self.PREV, credit="ok"), dict(self.PREV, at=None)):
            x = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"}])
            self.assertEqual(x["code"], "watch", prev)

    def test_second_watch_beats_near_redemption_and_downgrade_hold(self):
        x = d("watch", "gap", iss=issue(red="2027-01-10"), prev=self.PREV, signals=[{"kind": "event", "id": "e"}],
              downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "10.00"})
        self.assertEqual(x["code"], "watch_second")

    def test_threshold_from_table_not_code(self):
        r = copy.deepcopy(RULES)
        r["thresholds"]["watch_again_days"] = 10
        prev = dict(self.PREV, at="2026-11-15")
        self.assertEqual(d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "e"}], rules=r)["code"],
                         "watch_second")
        r["thresholds"]["near_redemption_months"] = 1
        self.assertEqual(d("watch", "gap", iss=issue(red="2027-02-01"), rules=r)["code"], "watch")
        r["thresholds"]["no_fin_action_months"] = 1
        self.assertEqual(d("ok", fin_available=False, rules=r)["credit_used"], "unknown")


class Excluded(unittest.TestCase):
    def test_subordinated_and_perpetual_no_action(self):
        for ex, w in (("subordinated", "субординированный"), ("perpetual", "бессрочный")):
            for c in ("ok", "watch", "unknown"):
                x = d(c, iss=issue(excluded=ex))
                self.assertEqual((x["code"], x["action"], x["row"]), ("excluded", None, None), (ex, c))
                self.assertIn(w, x["why"])

    def test_excluded_manual_review_with_reason(self):
        """§17 п. 6: при дефолте, техническом дефолте, рейтинге в дефолтной категории, понижении ступени или ответе
        «не платит» — не пустое действие, а «разобрать вручную: <причина>»."""
        dg = {"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "5.00"}
        cases = ((dict(tech_default=True), "технический дефолт"), (dict(tech_default_past=True), "дата неизвестна"),
                 (dict(rating_default=True), "дефолтной категории"), (dict(downgrade=dg), "ступень ниже"))
        for ex in A.EXCLUDED:
            for kw, w in cases:
                for c in ("ok", "watch", "unknown"):
                    x = d(c, iss=issue(excluded=ex), **kw)
                    self.assertEqual((x["code"], x["action"], x["action_ru"]), ("excluded_review", "manual",
                                                                               "разобрать вручную"), (ex, kw, c))
                    self.assertTrue(x["why"].startswith("разобрать вручную: "))
                    self.assertIn(w, x["why"])
            x = d("distress", iss=issue(excluded=ex))
            self.assertEqual(x["code"], "excluded_review")
            self.assertIn("не платит", x["why"])
        with self.assertRaises(ValueError):
            d("ok", iss=issue(excluded="structured"))


class Table(unittest.TestCase):
    def test_file_form_and_thresholds(self):
        raw = json.loads((REPO / "tools/hosting/notify/bond_rules.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], "bond-rules@1")
        self.assertEqual(raw["thresholds"], {"watch_again_days": 30, "near_redemption_months": 6,
                                             "no_fin_action_months": 12, "no_fin_min_rating": "A-",
                                             "spread_band_pct": [10, 90], "put_window_days": 30, "fx_min_rating": "AA-",
                                             "tech_default_hold_workdays": 15, "offer_unknown_kind_days": 180})
        self.assertIn("уточнит владелец", raw["threshold_notes"]["fx_min_rating"])
        self.assertIn("уточнит владелец", raw["threshold_notes"]["tech_default_hold_workdays"])
        self.assertIn("без календаря праздников", raw["threshold_notes"]["tech_default_hold_workdays"])
        src = (REPO / "tools/hosting/notify/bond_action.py").read_text(encoding="utf-8")
        code = src.split('"""', 2)[2]
        self.assertNotRegex(code, r"\b(30|180|365)\b")               # порогов в коде нет: срок, месяцы, полоса — из таблицы
        self.assertNotRegex(code, r"months\s*=\s*\d|\b(10, 90)\b")

    def test_bad_tables(self):
        bad = []
        for mut in (lambda r: r.update(schema="x"), lambda r: r["thresholds"].pop("watch_again_days"),
                    lambda r: r["thresholds"].update(spread_band_pct=[90, 10]),
                    lambda r: r["rows"][0].update(action="buy"),
                    lambda r: r["rows"][0].update(when={"credit": ["maybe"]}),
                    lambda r: r["rows"][0].update(when={"mood": [True]}),
                    lambda r: r["rows"][1].update(code=r["rows"][0]["code"]),
                    lambda r: r["rows"][0].update(whys=["одна"]),
                    lambda r: r.update(actions={"sell": "продать"}),
                    lambda r: r["thresholds"].update(fx_min_rating=None),
                    lambda r: r["thresholds"].update(put_window_days=-1),
                    lambda r: r["thresholds"].pop("no_fin_min_rating"),
                    lambda r: r["thresholds"].update(tech_default_hold_workdays="15"),
                    lambda r: r["thresholds"].pop("offer_unknown_kind_days")):
            r = copy.deepcopy(RULES)
            mut(r)
            bad.append(r)
        for r in bad:
            with self.assertRaises(ValueError):
                A.check_rules(r)
        with self.assertRaises(ValueError):
            d("maybe")
        with self.assertRaises(ValueError):
            d("ok", "rumor")

    def _classes(self, skip=()):
        """Значения предиката, которые таблица не различает (входят в одни и те же условия строк), — в класс."""
        rows = [(r, A._alts(r["when"])) for r in RULES["rows"]]
        cls = {}
        for k, vals in A.PREDICATES.items():
            if k in skip:
                continue
            by = {}
            for v in vals:
                by.setdefault(tuple(tuple(v in alt[k] if k in alt else None for alt in alts) for _, alts in rows),
                              []).append(v)
            cls[k] = list(by.values())
        return rows, cls

    @staticmethod
    def _row(rows, st):
        return next((r for r, alts in rows if any(A._match(alt, st) for alt in alts)), None)

    def test_enumeration(self):
        """Перебор ВСЕХ сочетаний предикатов (§16 п. 2, §17, §18). Значения предиката, которые таблица не различает,
        сведены в класс: строка зависит только от принадлежности значения условиям, поэтому представитель класса даёт
        ту же строку, что любое его значение, а число сочетаний считается с весом класса.
        Проверки: каждое сочетание находит строку; «можно докупить» — только при полном наборе условий; при сигналах,
        ступени вне плана, валютном выпуске ниже порога или без рейтинга, признаке технического дефолта (с датой после
        срока или без даты) — никогда; дефолт, технический дефолт в срок и рейтинг в дефолтной категории — всегда
        distress; «продать» — только при основании программы (дефолт / технический дефолт у биржи, рейтинг в дефолтной
        категории) или понижении в ступень вне плана — ответ модели distress сам по себе даёт «разобрать вручную»;
        признак технического дефолта без даты — не мягче «разобрать вручную»; валютный ниже порога или без рейтинга —
        не выше «разобрать вручную»."""
        P = A.PREDICATES
        rows, cls = self._classes()
        keys = list(P)
        n = topup = with_sig = 0
        sell_by = {}
        for combo in itertools.product(*(cls[k] for k in keys)):
            w = 1
            for c in combo:
                w *= len(c)
            st = {k: c[0] for k, c in zip(keys, combo)}
            row = self._row(rows, st)
            self.assertIsNotNone(row, st)
            n += w
            act = row["action"]
            if act == "topup":
                topup += w
                self.assertEqual((st["credit"], st["spread"], st["room"], st["fin"], st["type_known"], st["downgrade"],
                                  st["tech_default"], st["tech_default_past"], st["tech_default_undated"],
                                  st["rating_default"], st["signals"]),
                                 ("ok", "inside", "open", True, True, "none", False, False, False, False, False), st)
                self.assertIn(st["fx_rating"], ("na", "ok"))
                self.assertIn(st["step_plan"], ("in_plan", "na"))
            if st["signals"]:
                with_sig += w
                self.assertNotEqual(act, "topup", st)
            if st["rating_default"] or st["tech_default"]:
                self.assertEqual(row["code"], "distress", st)
            if act == "sell":
                basis = ("program" if st["tech_default"] or st["rating_default"] else
                         "downgrade_zero" if st["downgrade"] == "zero" else None)
                self.assertIsNotNone(basis, st)                    # «продать» по одному ответу модели — никогда
                sell_by[basis] = sell_by.get(basis, 0) + w
            if st["credit"] == "distress" and not (st["tech_default"] or st["rating_default"]):
                self.assertIn(act, ("sell", "reduce", "manual"), st)
                self.assertNotEqual(row["code"], "distress", st)
            if st["step_plan"] == "out" or st["tech_default_past"] or st["tech_default_undated"]:
                self.assertNotEqual(act, "topup", st)
            if st["tech_default_undated"]:
                self.assertIn(act, ("sell", "reduce", "manual"), st)
            if (st["tech_default_past"] or st["tech_default_undated"]) and row["code"] == "distress":
                self.assertTrue(st["tech_default"] or st["rating_default"], st)
            if st["fx_rating"] in ("below", "none"):
                self.assertIn(act, ("sell", "reduce", "manual"), st)
        full = 1
        for k in keys:
            full *= len(P[k])
        self.assertEqual(n, full)
        # 4 ответа × 7 сигналов × 2⁵ (тех. дефолт, признак после срока, признак без даты, дефолтный рейтинг, второй
        # watch) × 5 понижений × 2 (близкое погашение) × 4 спреда × 3 места × 2³ (отчётность, тип, сигналы) × 4 (валютный)
        # × 3 (ступень плана) = 10 321 920; докупка — ok · inside · open · отчётность · тип известен · без понижения,
        # дефолтов, признаков и сигналов · валютный ok или не валютный · ступень в плане или не применима:
        # 7 сигналов × 2 (второй watch) × 2 (близкое погашение) × 2 × 2 = 112
        self.assertEqual((n, with_sig, topup), (10321920, 5160960, 112))
        self.assertEqual(set(sell_by), {"program", "downgrade_zero"})
        self.SELL_BY = sell_by

    CREDIT_ORDER = ("ok", "unknown", "watch", "distress")
    # «свобода по докупке»: можно докупить — 2, держать (докупка — решение владельца) — 1, остальное закрывает докупку — 0
    FREEDOM = {"topup": 2, "hold": 1}
    STRICT = {"topup": 0, "hold": 1, "hold_closed": 2, "manual": 3, "reduce": 4, "sell": 5}

    def _monotone(self):
        """При прочих равных (все предикаты, кроме ответа модели) худший ответ о кредите не даёт более свободного
        действия. Порядок ответов: ok < unknown < watch < distress — unknown («судить нечем») хуже ok, потому что
        докупку без данных открывать нельзя, но лучше watch: у watch есть конкретный тревожный признак, у unknown — нет;
        distress — худший. Сигнал ответа: у ok, unknown, distress — none (так требует проверка ответа), у watch — любой,
        кроме none, с первым и вторым watch; второй watch бывает только у watch. → (нарушения «свободы по докупке»,
        нарушения полной строгости) — {(ответ, строка, худший ответ, строка): вес}."""
        rows, cls = self._classes(skip=("credit", "signal", "second_watch"))
        keys = list(cls)
        free, strict = {}, {}
        variants = {c: [("none", False)] for c in self.CREDIT_ORDER}
        variants["watch"] = [(s, sw) for s in A.SIGNALS if s != "none" for sw in (False, True)]
        for combo in itertools.product(*(cls[k] for k in keys)):
            w = 1
            for c in combo:
                w *= len(c)
            base = {k: c[0] for k, c in zip(keys, combo)}
            out = {c: [self._row(rows, dict(base, credit=c, signal=s, second_watch=sw)) for s, sw in variants[c]]
                   for c in self.CREDIT_ORDER}
            for i, a in enumerate(self.CREDIT_ORDER):
                for b in self.CREDIT_ORDER[i + 1:]:
                    for ra in out[a]:
                        for rb in out[b]:
                            key = (a, ra["code"], b, rb["code"])
                            if self.FREEDOM.get(rb["action"], 0) > self.FREEDOM.get(ra["action"], 0):
                                free[key] = free.get(key, 0) + w
                            if self.STRICT[rb["action"]] < self.STRICT[ra["action"]]:
                                strict[key] = strict.get(key, 0) + w
        return free, strict

    def test_monotone_by_credit(self):
        """Монотонность по ответу о кредите (повторный аудит 29.11, spec §18). До правки 2 016 нарушений «свободы по
        докупке» — все от строки watch_near_redemption («держать» при более мягких ответах «держать, не докупать»);
        после — ни одного. Нарушения полной строгости, которые остаются (не исправлены, перечислены в §18): ответ
        distress без основания программы даёт «разобрать вручную», а watch во второй раз — «снижать» (строже);
        докупку закрывают оба."""
        free, strict = self._monotone()
        self.assertEqual(free, {})
        self.assertEqual({(a, ra, b, rb) for a, ra, b, rb in strict}, {("watch", "watch_second", "distress", "distress_model")})
        self.assertEqual(sum(strict.values()), 165888)

    def test_put_mark_always_present(self):
        """Пометка по put-оферте в окне — при ЛЮБОМ ответе и ЛЮБОЙ строке (в том числе у исключённого выпуска): перебор
        ответов, сигналов ответа и фактов, дающих каждую строку таблицы."""
        put = issue(offer="2026-12-20", kind="put", start="2026-12-01", end="2026-12-10")
        variants = [{}, dict(tech_default=True), dict(tech_default_past=True), dict(tech_default_undated=True),
                    dict(rating_default=True),
                    dict(fx_rating="below"), dict(step_plan="out"), dict(fin_available=False), dict(room="exhausted"),
                    dict(signals=[{"kind": "event", "id": "e"}]),
                    dict(downgrade={"to_bucket": "КОРП/B+", "to_plan_pct": "0", "to_share_pct": "1"}),
                    dict(downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "30.00"}),
                    dict(downgrade={"to_bucket": "КОРП/A", "to_plan_pct": "20.00", "to_share_pct": "10.00"})]
        prev2 = {"credit": "watch", "at": "2026-10-01", "signals": []}       # второй watch: новый вид сигнала
        extra = ({"type": {"known": False}}, {"redemption": {"date": "2027-01-10"}}, {})
        codes, n = set(), 0
        for ex in (None,) + A.EXCLUDED:
            for c in A.CREDITS:
                for sg in A.SIGNALS:
                    for kw in variants:
                        for pos in ("inside", "wide", "narrow"):
                            for ext in extra:
                                for prev in (None, prev2):
                                    iss = dict(put, excluded=ex, spread={"position": pos}, **ext)
                                    x = d(c, sg, iss=iss, prev=prev, **kw)
                                    n += 1
                                    codes.add(x["code"])
                                    self.assertEqual(x["offer"]["state"], "soon", x["code"])
                                    self.assertIn("10.12.2026", x["offer_text"])
        self.assertLessEqual(set(CODES) | {"excluded", "excluded_review"}, codes)   # каждая строка таблицы
        self.assertEqual(n, 19656)


class Offer(unittest.TestCase):
    """Пометка по оферте (решение владельца, §17 п. 4); день набора — 28.11.2026, срок — 30 дней."""

    def test_put_window_states(self):
        T = date(2026, 11, 28)
        o = A.offer_info(issue(offer="2026-12-15", kind="put", start="2026-11-25", end="2026-12-05"), T, 30)
        self.assertEqual((o["state"], o["days_left"], o["window_to"]), ("open", 7, "2026-12-05"))
        o = A.offer_info(issue(offer="2027-01-20", kind="put", start="2026-12-28", end="2027-01-10"), T, 30)
        self.assertEqual(o["state"], "soon")                                    # откроется ровно через 30 дней
        self.assertIsNone(A.offer_info(issue(offer="2027-01-20", kind="put", start="2026-12-29", end="2027-01-10"), T, 30))
        self.assertIsNone(A.offer_info(issue(offer="2026-12-15", kind="put", start="2026-11-10", end="2026-11-27"), T, 30))
        o = A.offer_info(issue(offer="2026-12-20", kind="put"), T, 30)          # окна у биржи ещё нет
        self.assertEqual((o["state"], o["days_left"]), ("unset", 22))
        self.assertIsNone(A.offer_info(issue(offer="2027-03-15", kind="put"), T, 30))
        self.assertIsNone(A.offer_info(issue(offer="2026-12-20", kind="call", start="2026-12-01"), T, 30))
        self.assertIsNone(A.offer_info(issue(offer="2026-11-01", kind="put"), T, 30))
        o = A.offer_info(issue(offer="2028-06-01"), T, 30)                      # вид неизвестен — при любой будущей
        self.assertEqual((o["kind"], o["state"]), ("unknown", "unknown_kind"))
        cal = dict(issue(offer="2026-12-20"), calendar={"offers": [{"date": "2026-12-20", "kind": "put",
                                                                     "start": "2026-12-01", "end": "2026-12-10"}]})
        o = A.offer_info(cal, T, 30)                                            # окно и вид — из графика монитора
        self.assertEqual((o["kind"], o["window_from"], o["state"]), ("put", "2026-12-01", "soon"))

    def test_texts_fact_not_advice(self):
        iss = issue(offer="2026-12-15", kind="put", start="2026-11-25", end="2026-12-05")
        ok = d("ok", iss=iss)
        self.assertEqual(ok["code"], "ok_topup")                                # действие выводится как раньше
        self.assertEqual(ok["offer_text"], "окно заявок по оферте открыто: решить по оферте до 05.12.2026")
        for c, sg in (("watch", "event"), ("unknown", "none")):
            x = d(c, sg, iss=iss)
            self.assertEqual(x["offer_text"], "окно оферты открыто до 05.12.2026: это способ выйти по цене оферты — "
                                              "реши до конца окна")
            self.assertNotIn("предъяви", x["offer_text"])
        self.assertIn("проверить, не put ли это", d("ok", iss=issue(offer="2027-05-27"))["offer_text"])   # 180 дней
        self.assertIsNone(d("ok", iss=issue(offer="2027-05-28"))["offer"])          # дальше срока — только строка в gaps
        self.assertIsNone(d("ok", iss=issue(offer="2028-06-01"))["offer"])
        self.assertIn("окно заявок биржа ещё не назначила", d("ok", iss=issue(offer="2026-12-20", kind="put"))["offer_text"])
        self.assertIsNone(d("ok")["offer"])

    def test_window_days_from_table(self):
        r = copy.deepcopy(RULES)
        r["thresholds"]["put_window_days"] = 5
        iss = issue(offer="2027-01-20", kind="put", start="2026-12-10", end="2027-01-10")
        self.assertIsNone(d("ok", iss=iss, rules=r)["offer"])
        self.assertIsNotNone(d("ok", iss=iss)["offer"])


class OwnerRows(unittest.TestCase):
    """Строки таблицы по решениям владельца (§17)."""

    def test_tech_default_past_not_sell(self):
        for c in ("ok", "watch", "unknown"):
            x = d(c, "rating_action", tech_default_past=True)
            self.assertEqual((x["code"], x["action"]), ("tech_default_past", "hold_closed"), c)
            self.assertIn("проверить вручную", x["why"])
        self.assertEqual(d("distress", tech_default_past=True)["code"], "distress_model")   # основания программы нет
        self.assertEqual(d("ok", tech_default_past=True, tech_default=True)["code"], "distress")

    def test_tech_default_undated_manual(self):
        """Признак технического дефолта без даты первого появления — «разобрать вручную», строже «держать, не
        докупать» (§18); при дефолте — distress."""
        for c in ("ok", "watch", "unknown"):
            x = d(c, "tech_default", tech_default_undated=True)
            self.assertEqual((x["code"], x["action"]), ("tech_default_undated", "manual"), c)
            self.assertIn("дата появления неизвестна", x["why"])
        self.assertEqual(d("ok", tech_default_undated=True, tech_default=True)["code"], "distress")
        x = d("ok", iss=issue(excluded="subordinated"), tech_default_undated=True)
        self.assertEqual((x["code"], x["action"]), ("excluded_review", "manual"))

    def test_fx_threshold_rows(self):
        for c in ("ok", "watch", "unknown"):
            x = d(c, fx_rating="below")
            self.assertEqual((x["code"], x["action"], x["action_ru"]), ("fx_out", "manual", "разобрать вручную"), c)
            self.assertIn("вне плана валютной корзины", x["why"])
            self.assertIn("не докупать", x["why"])
            self.assertIn("рейтинга нет", d(c, fx_rating="none")["why"])
        self.assertEqual(d("ok", fx_rating="below", rating_default=True)["code"], "distress")   # D — не платит
        self.assertEqual(d("ok", fx_rating="ok", step_plan="na")["code"], "ok_topup")             # без ступени КОРП

    def test_same_tier_not_new_kind_for_second_watch(self):
        prev = {"credit": "watch", "at": "2026-10-20", "signals": [{"kind": "event", "id": "e"}]}
        x = d("watch", "rating_action", prev=prev, signals=[{"kind": "event", "id": "e"},
                                                           {"kind": "rating_action_same_tier", "id": "issue:НКР:down:x"}])
        self.assertEqual(x["code"], "watch")                                    # не повод для «снижать»
        self.assertEqual(d("ok", signals=[{"kind": "rating_action_same_tier", "id": "x"}])["code"], "ok_signals")


class SignalsGuard(unittest.TestCase):
    """ok при подтверждённых сигналах программы и рейтинг в дефолтной категории (bond-memo-spec §16, п. 2–3)."""

    def test_ok_with_any_confirmed_signal_hold_closed(self):
        for kind in ("rating_action", "fin_worse", "event", "spread_wide", "matured"):
            x = d("ok", signals=[{"kind": kind, "id": f"{kind}:1", "date": "2026-11-20"}])
            self.assertEqual((x["code"], x["action"]), ("ok_signals", "hold_closed"), kind)
        self.assertEqual(d("ok")["code"], "ok_topup")                               # без сигналов — как раньше

    def test_ok_wide_keeps_own_why(self):
        x = d("ok", iss=issue("wide"), signals=[{"kind": "spread_wide", "id": "spread:X"}])
        self.assertEqual(x["code"], "ok_spread_wide")                               # своя причина у спреда выпуска

    def test_rating_default_is_distress_whatever_model_says(self):
        for c in A.CREDITS:
            x = d(c, rating_default=True)
            self.assertEqual((x["code"], x["action"]), ("distress", "sell"), c)
            if c != "distress":                                                     # у distress — причина ответа модели
                self.assertIn("дефолтной категории", x["why"])

    def test_reference_signal_not_new_kind_for_second_watch(self):
        prev = {"credit": "watch", "at": "2026-10-20", "signals": [{"kind": "event", "id": "event:1"}]}
        x = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"},
                                                   {"kind": "matured", "id": "matured:X", "reference": True}])
        self.assertEqual(x["code"], "watch")                                        # «дата погашения прошла» — не новый вид

    def test_new_event_same_kind_is_new_signal(self):
        """Решение владельца (§18.4): новое кредитное событие того же вида — новый сигнал для второго watch;
        то же событие (тот же id) — нет."""
        prev = {"credit": "watch", "at": "2026-10-20", "signals": [{"kind": "event", "id": "event:1"}]}
        same = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"}])
        self.assertEqual(same["code"], "watch")
        x = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"}, {"kind": "event", "id": "event:2"}])
        self.assertEqual((x["code"], x["action"], x["second_watch"]), ("watch_second", "reduce", True))
        ok, why = A.second_watch(prev, {"signals": [{"kind": "event", "id": "event:2"}]}, date(2026, 11, 28), 30)
        self.assertEqual((ok, why), (True, "новое событие эмитента"))

    def test_outlook_reference_not_escalating(self):
        """Решение владельца (§18.4): негативный прогноз — справочный факт (rating_outlook, reference): не
        новый вид и не «новое действие агентства» для второго watch, «снижать» не даёт; докупку при ok закрывает."""
        self.assertIn("rating_outlook", A.REFERENCE_KINDS)
        self.assertIn("rating_outlook", A.NOT_ESCALATING)
        prev = {"credit": "watch", "at": "2026-10-20", "signals": [{"kind": "event", "id": "event:1"}]}
        x = d("watch", "event", prev=prev, signals=[{"kind": "event", "id": "event:1"},
                                                   {"kind": "rating_outlook", "id": "issuer:НКР:outlook:x",
                                                    "reference": True}])
        self.assertEqual(x["code"], "watch")
        self.assertNotEqual(x["action"], "reduce")
        self.assertEqual(d("ok", signals=[{"kind": "rating_outlook", "id": "o", "reference": True}])["code"],
                         "ok_signals")

    def test_ccc_below_ladder_out_of_plan(self):
        """CCC (ниже лестницы) без нового понижения — вне плана (§17 п. 2): докупки нет; без отчётности — «не оценить»."""
        self.assertEqual(d("ok", step_plan="out", room="unknown")["code"], "ok_out_of_plan")
        x = d("ok", fin_available=False, rating={"no_fin_ok": False, "last_action": "2026-09-01"})
        self.assertEqual((x["code"], x["credit_used"]), ("unknown", "unknown"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
