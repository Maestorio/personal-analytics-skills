#!/usr/bin/env python3
"""Лимиты на эмитента от всего портфеля (`tools/hosting/notify/monitor_limits.py`, блок limits файла сигналов монитора).

Потолки по классу рейтинга, квазигосударственный потолок и лимит «акции + облигации одного эмитента» — от всего портфеля
с ИИС-3; ОФЗ без лимита. Сети нет, фикстуры вымышленные (портфель 10 000 000 ₽, чтобы проценты читались в уме); потолки и
группа эмитента на время проверок подменены тестовыми (TEST_*), так что сценарии не зависят от чисел файла лимитов, а
равенство модуля и YAML проверяется отдельно на настоящих константах модуля. Проверки: потолок каждого класса (на потолке — не превышение, выше — превышение), ОФЗ без
лимита, эмитент без рейтинга, акция и облигации одного эмитента (сумма), акция одна выше 10 %, «эмитент не определён» —
находка, а не догадка (прочий государственный, ISS не назвал эмитента, бумага без биржевой цены), доля от портфеля и от
облигационной части, порядок рейтинга (поправка → сайт по эмитенту, худший, отозванный мимо → план → снапшот), ручная
поправка (квазигосударственный, «это ОФЗ», эмитент для прочего государственного), отрасли акций по факторной модели,
чистый портфель без превышений, константы модуля = references/concentration-limits.yaml, проводка в monitor_job.run.

Запуск из корня репозитория: python3 tools/tests/test_monitor_limits.py
"""
import json
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools/hosting/notify"))
sys.path.insert(0, str(REPO / "_shared-references"))
import monitor_job as MJ  # noqa: E402
import monitor_limits as ML  # noqa: E402
import conditions_merge as CMRG  # noqa: E402

# настоящие константы модуля — для сверки с YAML; сценарии ниже идут на тестовых
REAL = {"RATING_CEILING_PCT": ML.RATING_CEILING_PCT, "QUASI_PCT": ML.QUASI_PCT, "SUM_LIMIT_PCT": ML.SUM_LIMIT_PCT,
        "ISSUER_GROUPS": ML.ISSUER_GROUPS}
TEST = {"RATING_CEILING_PCT": {"AAA": Decimal("12"), "AA": Decimal("4"), "A": Decimal("2"), "low": Decimal("1")},
        "QUASI_PCT": Decimal("8"), "SUM_LIMIT_PCT": Decimal("12"),
        "ISSUER_GROUPS": {"GRPA": ("GRPA", "GRPB")}}    # обыкновенная + привилегированная одной компании
_PATCHES = [mock.patch.object(ML, k, v) for k, v in TEST.items()]


def setUpModule():
    for p in _PATCHES:
        p.start()


def tearDownModule():
    for p in _PATCHES:
        p.stop()


MSK = timezone(timedelta(hours=3))
NOW = datetime(2026, 11, 25, 8, 15, tzinfo=MSK)
TOTAL = 10_000_000.0


def bond(isin, rub, name=None, account="main", rating=None):
    return {"ticker": isin, "isin": isin, "asset_type": "bond", "name": name or isin, "qty": 10, "value_rub": rub,
            "account": account, "current_price_source": "moex_iss", "credit_rating_file": rating}


def stock(t, rub, name=None, frozen=False):
    return {"ticker": t, "isin": None, "asset_type": "stock", "name": name or t, "qty": 10, "value_rub": rub, "account": "main",
            "current_price_source": "cost_basis" if frozen else "moex_iss", "is_blocked": frozen}


def snap(holdings, total=TOTAL):
    return {"as_of_date": "2026-11-24", "holdings": holdings,
            "balance_summary": {"total_current_rub_incl_iis": total, "total_current_rub": total * 0.9}}


def row(scale, agency="АКРА", date="2026-06-01", withdrawn=False):
    return {"level": "issuer", "agency": agency, "rating": None if withdrawn else scale, "scale": None if withdrawn else scale,
            "outlook": None, "date": date, "withdrawn": withdrawn, "url": None, "source": "moex"}


def rated(*rows):
    return {"current": {"moex": {"issue": [], "issuer": list(rows), "at": "2026-11-24T08:00:00+03:00"}}}


# вымышленный портфель: облигации разных классов, ОФЗ, акция эмитента с облигациями, бумаги без эмитента
B_OFZ, B_OFZ2 = "RU000AOFZ001", "RU000AOFZ002"
B_AAA, B_AA, B_A, B_BBB, B_NR = "RU000AAAA001", "RU000AAA0001", "RU000AA00001", "RU000ABBB001", "RU000ANR0001"
B_GOV, B_NOISS, B_NOPX = "RU000AGOV001", "RU000ANOISS1", "RU000ANOPX01"
HOLD = [bond(B_OFZ, 3_000_000), bond(B_OFZ2, 500_000, account="iis_3"),
        bond(B_AAA, 600_000, "Альфа БО-1"), bond(B_AAA, 300_000, "Альфа БО-1", account="iis_3"),
        bond(B_AA, 600_000, "Бета 001Р"), bond(B_A, 200_000, "Гамма 01"), bond(B_BBB, 250_000, "Дельта 1", rating="BBB"),
        bond(B_NR, 100_000, "Эпсилон 1"), bond(B_GOV, 250_000, "Регион 35"), bond(B_NOISS, 100_000, "Зета 1"),
        bond(B_NOPX, 100_000, "Эта 1"),
        stock("ALFA", 400_000, "Альфа"), stock("OMEGA", 1_100_000, "Омега"), stock("GRPA", 300_000, "Компания Г"),
        stock("GRPB", 100_000, "Компания Г, прив."), stock("FROZ", 900_000, "Замороженная", frozen=True),
        {"ticker": "FUND1", "asset_type": "fund", "value_rub": 500_000, "qty": 1, "current_price_source": "moex_iss"}]
TYPES = {B_OFZ: "ofz", B_OFZ2: "ofz", B_GOV: "gov_other"}
RES = {B_AAA: {"fid": "ALFA", "how": "auto", "issuer_name": "Альфа"},
       B_AA: {"fid": B_AA, "how": "forum", "emitent_id": 101, "issuer_name": "Бета"},
       B_A: {"fid": "GAMMA", "how": "manual"},
       B_BBB: {"fid": B_BBB, "how": "forum", "emitent_id": 102, "issuer_name": "Дельта"},
       B_NR: {"fid": B_NR, "how": "forum", "emitent_id": 103, "issuer_name": "Эпсилон"},
       B_NOISS: {"fid": B_NOISS, "how": "forum", "emitent_id": None},
       "ALFA": {"fid": "ALFA", "how": "own"}, "OMEGA": {"fid": "OMEGA", "how": "own"},
       "GRPA": {"fid": "GRPA", "how": "own"}, "GRPB": {"fid": "GRPA", "how": "auto"}}
RATINGS = {"schema": "monitor-ratings@1", "primary": "moex", "securities": {
    B_AAA: rated(row("AAA", "АКРА", "2026-06-29"), row("AA", "НКР", "2025-01-01", withdrawn=True)),
    B_AA: rated(row("AA", "Эксперт РА"), row("AA-", "НКР", "2026-09-01")),
    B_A: rated(row("A", "НКР", withdrawn=True))}}
PLAN = {B_A: {"rating": "A+"}, B_BBB: {"rating": None}}
FACTORS = {"by_key": {"ALFA": {"sector_index": "MOEXOG", "sector_name": "нефть и газ"},
                      "OMEGA": {"sector_index": "MOEXFN", "sector_name": "финансы"},
                      "GRPA": {"sector_index": "MOEXFN", "sector_name": "финансы"},
                      "GRPB": {"sector_index": "MOEXFN", "sector_name": "финансы"}}}


def build(holdings=HOLD, res=RES, types=TYPES, ratings=RATINGS, plan=PLAN, manual=None, factors=FACTORS, total=TOTAL):
    return ML.build(snap(holdings, total), res, types, ratings, plan, manual or {}, factors)


def by_id(block):
    return {r["id"]: r for r in block["issuers"]}


class Ceilings(unittest.TestCase):
    def setUp(self):
        self.b = build()
        self.r = by_id(self.b)

    def test_rating_class_ladder(self):
        got = {s: ML.rating_class(s) for s in ("AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BB", None)}
        self.assertEqual(got, {"AAA": "AAA", "AA+": "AA", "AA": "AA", "AA-": "AA", "A+": "A", "A": "A", "A-": "A",
                               "BBB+": "low", "BBB": "low", "BB": "low", None: "low"})

    def test_aaa_bonds_ok_sum_breach(self):
        a = self.r["ALFA"]
        # облигации 900 000 (с ИИС-3) = 9 % портфеля — ниже потолка AAA 12 %; с акцией 400 000 — 13 % > суммы 12 %
        self.assertEqual((a["class"], a["ceiling_pct"], a["pct"], a["sum_pct"]), ("AAA", "12.00", "9.00", "13.00"))
        self.assertEqual((a["breach_bonds"], a["breach_sum"]), (False, True))
        self.assertEqual((a["stocks"], [b["isin"] for b in a["bonds"]], a["bonds_rub"]), (["ALFA"], [B_AAA], "900000.00"))

    def test_aa_breach_worst_agency(self):
        b = self.r[B_AA]
        self.assertEqual((b["rating"], b["class"], b["ceiling_pct"], b["pct"], b["breach_bonds"]), ("AA-", "AA", "4.00", "6.00", True))
        self.assertEqual(b["rating_from"]["agency"], "НКР")         # худший из действующих

    def test_a_at_ceiling_is_not_breach(self):
        g = self.r["GAMMA"]
        # рейтинг эмитента на сайте отозван → рейтинг выпуска по плану A+; 2 % ровно на потолке A
        self.assertEqual((g["rating"], g["rating_from"]["by"], g["class"], g["pct"], g["breach_bonds"]), ("A+", "plan", "A", "2.00", False))
        self.assertEqual(g["rating_from"]["text"], "рейтинг выпуска по плану")

    def test_bbb_from_snapshot(self):
        d = self.r[B_BBB]
        self.assertEqual((d["rating"], d["rating_from"]["by"], d["class_ru"], d["ceiling_pct"], d["breach_bonds"]),
                         ("BBB", "snapshot", "BBB и ниже", "1.00", True))

    def test_no_rating_low_ceiling(self):
        e = self.r[B_NR]
        self.assertEqual((e["rating"], e["rating_from"], e["class"], e["ceiling_pct"], e["pct"], e["breach_bonds"]),
                         (None, {"by": None, "text": "рейтинга нет"}, "low", "1.00", "1.00", False))

    def test_site_issuer_source_text(self):
        self.assertEqual(self.r["ALFA"]["rating_from"]["text"], "рейтинг эмитента АКРА, 29.06.2026 (проверка сайта)")

    def test_ofz_no_limit(self):
        o = self.b["ofz"]
        self.assertEqual((o["n"], o["pct"], o["bond_pct"]), (2, "35.00", "58.33"))
        self.assertNotIn(B_OFZ, [b["isin"] for r in self.b["issuers"] for b in r["bonds"]])
        self.assertEqual(self.b["ceilings"]["ofz"], None)

    def test_share_of_portfolio_and_bond_part(self):
        self.assertEqual((self.b["total_rub"], self.b["bonds_rub"]), ("10000000.00", "6000000.00"))
        self.assertEqual(self.r[B_AA]["bond_pct"], "10.00")           # 600 000 из 6 000 000 облигаций
        self.assertEqual(self.r["ALFA"]["bond_pct"], "15.00")

    def test_stock_only_issuer_sum(self):
        # одна акция 11 % портфеля: лимит суммы считается только у эмитента с акциями и облигациями (решение владельца) —
        # у одних акций действует свой лимит от книги акций, второй лимит на то же не нужен
        om = self.r["OMEGA"]
        self.assertEqual((om["bonds"], om["class"], om["ceiling_pct"], om["sum_pct"], om["breach_bonds"], om["breach_sum"]),
                         ([], None, None, "11.00", False, False))
        g = self.r["GRPA"]    # GRPA + GRPB — одна группа эмитента (issuer_groups)
        self.assertEqual((g["stocks"], g["sum_pct"], g["breach_sum"], g["name"]), (["GRPA", "GRPB"], "4.00", False, "Компания Г"))
        self.assertNotIn("FROZ", [t for r in self.b["issuers"] for t in r["stocks"]])   # замороженные — не в лимитах

    def test_unknown_is_finding_not_guess(self):
        u = {x["isin"]: x["why"] for x in self.b["unknown"]}
        self.assertEqual(u, {B_GOV: ML.WHY_GOV, B_NOISS: ML.WHY_NO_ISS, B_NOPX: ML.WHY_NO_PRICE})
        ids = [b["isin"] for r in self.b["issuers"] for b in r["bonds"]]
        self.assertFalse(set(u) & set(ids))

    def test_breaches_list_and_order(self):
        self.assertEqual(sorted(self.b["breaches"]), sorted(["ALFA", B_AA, B_BBB]))
        sums = [Decimal(r["sum_rub"]) for r in self.b["issuers"]]
        self.assertEqual(sums, sorted(sums, reverse=True))

    def test_sectors_from_factor_model(self):
        s = {x["name"]: (x["pct"], x["stocks"]) for x in self.b["sectors"]}
        # акции 1 900 000: финансы 1 500 000 (78,95 %), нефть и газ 400 000
        self.assertEqual(s, {"финансы": ("78.95", ["GRPA", "GRPB", "OMEGA"]), "нефть и газ": ("21.05", ["ALFA"])})
        no_f = build(factors=None)
        self.assertEqual([x["name"] for x in no_f["sectors"]], ["без отрасли"])

    def test_money_strings_not_floats(self):
        def walk(x):
            if isinstance(x, float):
                raise AssertionError(f"float в блоке: {x!r}")
            if isinstance(x, dict):
                for v in x.values():
                    walk(v)
            if isinstance(x, list):
                for v in x:
                    walk(v)
        walk(self.b)
        json.dumps(self.b)


class Manual(unittest.TestCase):
    def test_quasi_rating_ofz_and_issuer_for_gov(self):
        man = {B_NR: {"class": "quasi"}, B_BBB: {"rating": "AA"}, B_AA: {"class": "ofz"},
               B_GOV: {"issuer": "REGION", "name": "Регион", "rating": "AAA"}}
        r = by_id(build(manual=man))
        self.assertEqual((r[B_NR]["class"], r[B_NR]["ceiling_pct"]), ("quasi", "8.00"))
        self.assertEqual((r[B_BBB]["rating"], r[B_BBB]["rating_from"]["by"], r[B_BBB]["class"], r[B_BBB]["breach_bonds"]),
                         ("AA", "manual", "AA", False))
        self.assertNotIn(B_AA, r)
        self.assertEqual((r["REGION"]["name"], r["REGION"]["rating"], r["REGION"]["ceiling_pct"]), ("Регион", "AAA", "12.00"))
        self.assertNotIn(B_GOV, [u["isin"] for u in build(manual=man)["unknown"]])


class Clean(unittest.TestCase):
    def test_clean_portfolio_has_no_breach(self):
        hs = [bond(B_OFZ, 6_000_000), bond(B_AAA, 500_000), bond(B_AA, 400_000), bond(B_A, 200_000),
              bond(B_NR, 100_000), stock("ALFA", 300_000), stock("OMEGA", 900_000)]
        res = {k: v for k, v in RES.items() if k != B_NOISS}
        b = build(holdings=hs, res=res)
        self.assertEqual((b["status"], b["breaches"], b["unknown"]), ("ok", [], []))
        self.assertFalse(any(r["breach_bonds"] or r["breach_sum"] for r in b["issuers"]))

    def test_no_snapshot_or_total(self):
        self.assertEqual(ML.build(None, {}, {}, {}, {}, {}, {})["status"], "none")
        self.assertEqual(build(total=0)["status"], "none")


class Yaml(unittest.TestCase):
    def test_numbers_equal_yaml(self):
        import yaml
        cfg = yaml.safe_load((REPO / "skills/ru-portfolio-advisor/references/concentration-limits.yaml").read_text(encoding="utf-8"))
        il = cfg["issuer_limits"]
        self.assertEqual({k: Decimal(str(v)) for k, v in il["rating_ceiling_pct"].items()}, REAL["RATING_CEILING_PCT"])
        self.assertEqual(Decimal(str(il["quasi_pct"])), REAL["QUASI_PCT"])
        self.assertEqual(Decimal(str(il["sum_limit_pct"])), REAL["SUM_LIMIT_PCT"])
        self.assertIsNone(il["ofz_limit_pct"])
        self.assertEqual({k: sorted(v) for k, v in cfg["issuer_groups"].items()},
                         {k: sorted(v) for k, v in REAL["ISSUER_GROUPS"].items()})

    def test_scenarios_use_test_ceilings(self):
        # сценарии не опираются на числа файла лимитов: подмена действует, и выдача показывает тестовые потолки
        b = build()
        self.assertEqual((b["ceilings"]["AAA"], b["ceilings"]["quasi"], b["sum_limit_pct"]), ("12.00", "8.00", "12.00"))

    def test_module_has_no_float_and_no_model(self):
        src = (REPO / "tools/hosting/notify/monitor_limits.py").read_text(encoding="utf-8")
        for bad in ("float(", "import notifier", "llm_client", "llm_guard", "urllib"):
            self.assertNotIn(bad, src)


class Wiring(unittest.TestCase):
    """monitor_job.run: блок limits в signals.json по снапшоту (snapshot_fn), таблице кодов, справочнику типов и плану."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="monitor-limits-"))
        self.root, self.data = self.tmp / "cm", self.tmp / "data"
        (self.root / "Portfolio/monitor").mkdir(parents=True)
        self.data.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, rel, obj):
        (self.root / rel).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def test_run_writes_limits_block(self):
        hs = [bond(B_OFZ, 6_000_000), bond(B_AA, 600_000, "Бета 001Р"), bond(B_NOISS, 100_000, "Зета 1"), stock("ALFA", 200_000)]
        self.put("Portfolio/security-types.json", {"by_ticker": {"SU0001": {"type": "bond", "isin": B_OFZ, "bond": {"issuer_type": "ofz"}},
                                                                 B_AA: {"type": "bond", "isin": B_AA, "bond": {"issuer_type": "corp"}}}})
        self.put("Portfolio/monitor/issuer-ids.json", {B_AA: "BETA"})
        self.put("Portfolio/plan.json", {"bonds": {B_AA: {"rating": "AA"}}})
        saved = []
        _, doc = MJ.run(self.root, self.data, NOW, defs=[], cond_state={"events": []}, merge=CMRG.merge,
                        holdings_fn=lambda: hs, getter=lambda u: (_ for _ in ()).throw(OSError("нет сети в тесте")),
                        iss=lambda u: (_ for _ in ()).throw(OSError("нет сети в тесте")), save=lambda p, t: saved.append((p, t)),
                        sleep=lambda s: None, snapshot_fn=lambda: snap(hs))
        L = doc["limits"]
        self.assertEqual((L["schema"], L["status"], L["as_of"]), ("issuer-limits@1", "ok", "2026-11-24"))
        r = by_id(L)
        self.assertEqual((r["BETA"]["rating"], r["BETA"]["rating_from"]["by"], r["BETA"]["pct"], r["BETA"]["breach_bonds"]),
                         ("AA", "plan", "6.00", True))
        self.assertEqual([u["isin"] for u in L["unknown"]], [B_NOISS])     # форум без кода эмитента ISS — не определён
        self.assertEqual(L["ofz"]["n"], 1)
        self.assertEqual(json.loads(saved[-1][1])["limits"], json.loads(json.dumps(L)))

    def _run_unknown(self, hs):
        _, doc = MJ.run(self.root, self.data, NOW, defs=[], cond_state={"events": []}, merge=CMRG.merge,
                        holdings_fn=lambda: hs, getter=lambda u: (_ for _ in ()).throw(OSError("нет сети в тесте")),
                        iss=lambda u: (_ for _ in ()).throw(OSError("нет сети в тесте")), save=lambda p, t: None,
                        sleep=lambda s: None, snapshot_fn=lambda: snap(hs))
        return doc["limits"]

    def test_library_issuer_map_applies_and_beats_data_file(self):
        hs = [bond(B_NOISS, 100_000, "Зета 1"), bond(B_GOV, 100_000, "РФ ЗО"), bond(B_NR, 100_000, "Эта 2")]
        self.assertEqual({u["isin"] for u in self._run_unknown(hs)["unknown"]}, {B_NOISS, B_GOV, B_NR})
        # файл библиотеки: эмитент для неопределённой, ОФЗ для государственной
        self.put("Portfolio/monitor/issuer-map.json", {B_NOISS: {"issuer": "ZETA", "name": "Зета", "rating": "A"}, B_GOV: {"class": "ofz"}})
        L = self._run_unknown(hs)
        self.assertEqual([u["isin"] for u in L["unknown"]], [B_NR])
        self.assertEqual(by_id(L)["ZETA"]["rating"], "A")
        self.assertEqual(L["ofz"]["n"], 1)
        # запасной DATA-файл: действует там, где файла библиотеки по ISIN нет; по общему ISIN выигрывает файл библиотеки
        (self.data / ML.MAP).write_text(json.dumps({B_NOISS: {"issuer": "OLD", "rating": "BBB"}, B_NR: {"issuer": "ETA", "class": "quasi"}}), encoding="utf-8")
        L = self._run_unknown(hs)
        r = by_id(L)
        self.assertEqual(L["unknown"], [])
        self.assertIn("ZETA", r)
        self.assertNotIn("OLD", r)
        self.assertEqual((r["ETA"]["class"], r["ETA"]["ceiling_pct"]), ("quasi", "8.00"))

    def test_broken_library_issuer_map_is_like_no_file(self):
        hs = [bond(B_NOISS, 100_000, "Зета 1")]
        (self.data / ML.MAP).write_text(json.dumps({B_NOISS: {"issuer": "OLD"}}), encoding="utf-8")
        for raw in ("{битый json", "[1, 2]", json.dumps({B_NOISS: "не объект"})):
            (self.root / "Portfolio/monitor/issuer-map.json").write_text(raw, encoding="utf-8")
            L = self._run_unknown(hs)
            self.assertEqual(L["status"], "ok")
            self.assertEqual(L["unknown"], [])
            self.assertIn("OLD", by_id(L))                      # DATA-файл остаётся запасным

    def test_run_without_snapshot_keeps_signals(self):
        _, doc = MJ.run(self.root, self.data, NOW, defs=[], cond_state={"events": []}, merge=CMRG.merge,
                        holdings_fn=lambda: [], getter=lambda u: "", iss=lambda u: "", save=lambda p, t: None,
                        sleep=lambda s: None, snapshot_fn=lambda: None)
        self.assertEqual(doc["limits"]["status"], "none")


if __name__ == "__main__":
    unittest.main(verbosity=1)
