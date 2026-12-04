/* class-loss.js — расчёт справочного инструмента «Доли классов» (docs/api-migration/share-analysis-spec.md §20).
 * Чистые функции: ни DOM, ни сети. Данные — объект схемы class-bad-years@1 (_shared-references/class-bad-years.json;
 * на странице — window.CLASS_BAD_YEARS из сгенерированного assets/class-bad-years.js); каждая функция принимает его
 * первым аргументом, так что тест подставляет вымышленные ряды. Каждое число результата несёт происхождение:
 * ряд, год, «заменитель» или нет, допущение.
 *
 * ПРАВИЛА (§20.2–§20.4)
 *  1. Ряд идёт в расчёт, только если в нём не меньше min_years лет и он не помечен reference_only.
 *  2. Якорный год Y — rank-й по глубине (rank = anchor.rank, 2) календарный год ряда акций; справкой — худший и третий.
 *  3. Мягкая потеря класса — минус результат класса в году Y; у хеджа положительный результат не зачитывается (ноль);
 *     у облигаций и валюты положительный результат уменьшает потерю.
 *  4. Строгая потеря класса — минус результат класса в его собственный второй по глубине год (strict_rule.rank), не меньше
 *     нуля. Ряд без года-контроля (strict_rule.control_year — явное число в файле, 2008) — худший год ряда
 *     (strict_rule.missing_worst_rank): второй год короткого ряда без кризиса мягче. Признак — noYear у части. Сумма таких
 *     лет — не верхняя граница. Для чувствительности у акций берётся худший или третий год (opts.eqRank).
 *     Инвариант: строгая потеря класса не меньше мягкой; нарушен — признак inv у класса (inv у потери портфеля), не правится.
 *  4а. Потеря «весь портфель в году Y» (variant 'year', Y = opts.year или год-контроль): каждый класс — минус его результат
 *     за Y (плюс облигаций и валюты уменьшает потерю, плюс хеджа не зачитывается — как в мягком), дефолтная часть — как в
 *     строгом; ряд без года Y — по строгому правилу (правило 4), признак notInYear у части.
 *  4в. Курс вместо цены облигаций (price.fx_rate — валютные облигации, где ценовая часть — изменение курса валюты номинала,
 *     а не индекс облигаций): в варианте 'year' при opts.fxNoGain (осторожные допущения) плюс курса не засчитывается —
 *     ценовая часть 0, остаётся дефолтная часть; признак fxNoGain у части. Курс не видит падения цен самих облигаций
 *     (спреды в кризис); склейка корпоративных — индекс облигаций, под правило не попадает (fx_rate у неё нет).
 *  4б. Согласованность рядов (seriesCheck): расчётные ряды кончаются одним годом, год-контроль задан и равен худшему году
 *     ряда акций; иначе — предупреждения, расчёт не пересчитывается молча.
 *  5. Дефолтная часть ступени = стресс-дефолтность × (1 − возврат): строгая потеря — строгий возврат, мягкая — мягкий.
 *     Стресс-дефолтность — монотонная огибающая по лестнице stress_pd_order (stressPd): ступень ниже не меньше ступени выше;
 *     исходное число когорты — pdRaw, ступень, до уровня которой поднято, — liftedTo.
 *  6. Потеря портфеля = Σ доля × потеря класса. Класс с ненулевой долей без потери — потеря портфеля не считается,
 *     класс назван (за ноль не принимается).
 *  7. Потолок доли акций (в % портфеля): e ≤ (L − h·Lh − o·Lo − (1 − h − c − o)·Lb) / (Le − Lb); Lb — потеря
 *     облигационной части в пропорциях плана. Исходы: noloss (нет потери класса с долей), nobonds (нет пропорций
 *     облигаций), equal (Le = Lb — доля акций на потерю не влияет), eqsafer (Le < Lb — акции по этим данным теряют
 *     меньше облигаций, потолка нет), breached (Le > Lb, числитель < 0 — предел нарушен и без акций), unbounded
 *     (потолок ≥ остатка), ok. Сравнение Le с Lb — раньше «нарушен»: при Le ≤ Lb доля акций не ограничивает потерю сверху
 *     (noEqOver — предел нарушен при нулевой доле акций). Остатка 1 − h − c − o нет — norest (или breached, если предел
 *     нарушен и так); числитель около нуля — ok с atZero (предел достигается при нулевой доле акций). Нижней границы нет.
 *  5а. Ступень плана корзины со смесью ступеней (unknown_tier_range[корзина].plan): конкретных бумаг у плана нет —
 *     стресс-дефолтность = процентиль (percentile, линейная интерполяция) огибающих стресс-дефолтностей ступеней tiers (planTierPd).
 *  7а. Доля акций при реальном годе (ceilingYear): то же уравнение, что в правиле 7, но потери классов — минус результат ряда
 *     класса за год Y по правилам Г1/Г3 (плюсы засчитаны, кеш — своей потерей, дефолтной надбавки нет).
 *  8. Свободные деньги — класс с наибольшим недобором против плана в п. п.; кеш и хедж не сравниваются. Равные недоборы
 *     (допуск opts.tieTol, 0,005 п. п.) — все классы (tie, ids, labels); противоречие проверяется, если акции среди них.
 *  9. Сумма долей (shareSum): доли классов должны давать 100 % с допуском sum_tolerance_pp; иначе сторона не считается.
 *  Диапазоны («Другое» как кеш…как акции, ступень корзины без рейтинга BBB…B, курс валютных в году-контроле — правило 4в)
 *  собирает страница: два прогона одних и тех же функций с разными отнесениями и opts — здесь их нет.
 */
(function (root) {
  "use strict";

  var EPS = 1e-9;
  function r4(x) { return Math.round(x * 10000) / 10000; }
  function num(x) { return typeof x === "number" && isFinite(x) ? x : (x != null && x !== "" && isFinite(+x) ? +x : null); }

  // ---- ряды ----
  function series(D, sid) { return (D && D.series && D.series[sid]) || null; }
  // правило 1: годный ряд — достаточно лет и не справочный
  function usable(D, sid) {
    var s = series(D, sid);
    if (!s || !s.years) return { ok: false, why: "ряда " + sid + " в файле нет" };
    var n = Object.keys(s.years).length, min = num(D.min_years) || 0;
    if (s.reference_only) return { ok: false, why: "ряд " + sid + " только справкой (" + n + " лет)" };
    if (n < min) return { ok: false, why: "ряд " + sid + " короче " + min + " лет (" + n + ")" };
    return { ok: true, n: n };
  }
  // годы по глубине: сначала худший; равные — по году (раньше первым), чтобы порядок не зависел от порядка ключей
  function ranked(D, sid) {
    var s = series(D, sid);
    if (!s || !s.years) return [];
    return Object.keys(s.years).map(function (y) { return { year: +y, pct: num(s.years[y]) }; })
      .filter(function (x) { return x.pct != null; })
      .sort(function (a, b) { return a.pct - b.pct || a.year - b.year; });
  }
  function nth(D, sid, rank) { var r = ranked(D, sid); return r.length >= rank ? r[rank - 1] : null; }
  function pctIn(D, sid, year) { var s = series(D, sid); return s && s.years ? num(s.years[String(year)]) : null; }

  // правило 2: якорный год и справочные годы
  function anchor(D) {
    var a = (D && D.anchor) || {}, sid = a.series || "MCFTR", rank = num(a.rank) || 2;
    var u = usable(D, sid);
    if (!u.ok) return { ok: false, series: sid, why: u.why };
    var y = nth(D, sid, rank);
    if (!y) return { ok: false, series: sid, why: "в ряду " + sid + " меньше " + rank + " лет" };
    return { ok: true, series: sid, rank: rank, year: y.year, pct: y.pct, worst: nth(D, sid, 1), second: nth(D, sid, 2), third: nth(D, sid, 3) };
  }

  // ---- дефолтная часть ----
  // правило 5: огибающая стресс-дефолтности — максимум по ступени и всем ступеням выше неё в stress_pd_order.
  // { pct (в расчёт), raw (когорта), liftedTo (ступень, до уровня которой поднято) | null } или null
  function stressPd(D, tier) {
    var dp = (D && D.default_part) || {}, tab = dp.stress_pd_pct || {}, t = tab[tier];
    if (!t) return planTierPd(D, tier);
    if (num(t.pct) == null) return null;
    var raw = num(t.pct), ord = dp.stress_pd_order || [], i = ord.indexOf(tier), best = raw, to = null;
    for (var k = 0; k < i; k++) {
      var u = tab[ord[k]], v = u ? num(u.pct) : null;
      if (v != null && v > best + EPS) { best = v; to = ord[k]; }
    }
    return { pct: best, raw: raw, liftedTo: to };
  }
  function defaultPart(D, tier, variant) {
    var dp = (D && D.default_part) || {}, t = tier ? (dp.stress_pd_pct || {})[tier] : null;
    if (!tier) return null;
    var R = ((dp.recovery_pct || {})[variant === "soft" ? "soft" : "strict"] || {}).pct, S = stressPd(D, tier);
    if (!(t || (S && S.plan)) || !S || num(R) == null) return { part: "default", tier: tier, none: true, why: "нет стресс-дефолтности ступени " + tier };
    var out = { part: "default", tier: tier, pd: S.pct, pdRaw: S.raw, liftedTo: S.liftedTo, recovery: num(R), loss: r4(S.pct * (1 - num(R) / 100)),
      assumption: true, source: t ? t.source || null : S.plan.source, recoverySource: (dp.recovery_pct || {}).source || null };
    if (S.plan) out.plan = S.plan;
    return out;
  }
  // правило 5а: ступень плана корзины со смесью ступеней (unknown_tier_range[корзина].plan) — у плана конкретных бумаг нет,
  // стресс-дефолтность — процентиль (percentile, линейная интерполяция между соседними по порядку, как PERCENTILE.INC)
  // стресс-дефолтностей ступеней корзины (tiers) после огибающей правила 5; { pct, raw, liftedTo: null, plan } или null
  function planTierPd(D, tier) {
    var dp = (D && D.default_part) || {}, U = dp.unknown_tier_range || {}, R = null;
    Object.keys(U).forEach(function (k) { if (!R && U[k] && U[k].plan && U[k].plan.tier === tier) R = Object.assign({ bucket: k }, U[k].plan); });
    if (!R || !Array.isArray(R.tiers) || !R.tiers.length || num(R.percentile) == null) return null;
    var xs = R.tiers.map(function (x) { return stressPd(D, x); });
    if (xs.some(function (x) { return !x; })) return null;
    function pq(a) {
      a = a.slice().sort(function (p, q) { return p - q; });
      var pos = num(R.percentile) / 100 * (a.length - 1), i = Math.floor(pos), f = pos - i;
      return i + 1 < a.length ? a[i] + f * (a[i + 1] - a[i]) : a[i];
    }
    var pct = r4(pq(xs.map(function (x) { return x.pct; }))), raw = r4(pq(xs.map(function (x) { return x.raw; })));
    return { pct: pct, raw: raw, liftedTo: null, plan: { bucket: R.bucket, tiers: R.tiers.slice(), percentile: num(R.percentile), label: R.label || null,
      source: R.source || null, by: R.tiers.map(function (x, i) { return { tier: x, pct: xs[i].pct }; }) } };
  }
  // правило 4: год-контроль — явное поле strict_rule.control_year (не вычисляется: новый год только в ряду акций не должен
  // молча переключать правило у всех классов); нет поля — null (правило «нет года — худший год» не применяется)
  function controlYear(D) {
    return num(((D && D.strict_rule) || {}).control_year);
  }
  // правило 4б: согласованность рядов. { ok, last (общий последний год | null), warnings: [{ id, text }] }
  function seriesCheck(D) {
    var cc = (D && D.calc_classes) || {}, as = ((D && D.anchor) || {}).series || "MCFTR", sids = [as], warn = [], by = {};
    Object.keys(cc).forEach(function (k) { var P = cc[k].price; if (P && P.series && sids.indexOf(P.series) < 0) sids.push(P.series); });
    sids.forEach(function (sid) {
      if (!usable(D, sid).ok) return;
      var m = Math.max.apply(null, Object.keys(series(D, sid).years).map(Number));
      (by[m] = by[m] || []).push(sid);
    });
    var ends = Object.keys(by).map(Number).sort(function (a, b) { return a - b; });
    if (ends.length > 1) warn.push({ id: "ends", ends: by, text: "ряды обновлены не вместе: " + ends.map(function (y) { return by[y].join(", ") + " — по " + y + " год"; }).join("; ")
      + " — числа считаются по разным годам; обновите ряды вместе" });
    var cy = controlYear(D), w = usable(D, as).ok ? nth(D, as, 1) : null;
    if (cy == null) warn.push({ id: "control", text: "год-контроль не задан в справочном файле (strict_rule.control_year): правило «нет года-контроля — худший год ряда» и строка «весь портфель в одном году» не считаются" });
    else if (w && w.year !== cy) warn.push({ id: "control", text: "год-контроль " + cy + " — не худший год ряда акций " + as + " (худший — " + w.year + "): проверьте strict_rule.control_year" });
    return { ok: !warn.length, last: ends.length === 1 ? ends[0] : null, controlYear: cy, warnings: warn };
  }

  // ---- правила 3–5: потеря класса ----
  // cls — ключ calc_classes; tier — ступень дефолтной части (или null); opts.eqRank — ранг года акций в строгом варианте
  function classLoss(D, cls, tier, opts) {
    opts = opts || {};
    var C = ((D && D.calc_classes) || {})[cls];
    if (!C) return { cls: cls, none: true, why: "класс расчёта не задан" };
    if (C.not_assessed) return { cls: cls, none: true, notAssessed: true, why: "не оценивается" };
    var A = anchor(D), out = { cls: cls, ru: C.ru, hedge: !!C.hedge, tier: tier || null };
    var Y = opts.year != null ? num(opts.year) : controlYear(D);
    function one(variant) {
      var parts = [], P = C.price;
      if (!P) return { none: true, why: C.price_why || "ценовой части нет" };
      if (P.zero) parts.push({ part: "price", zero: true, loss: 0, why: P.why || null });
      else {
        var u = usable(D, P.series);
        if (!u.ok) return { none: true, why: u.why };
        var y, pct, noYear = null, notInYear = null;
        if (variant === "year" && Y == null) return { none: true, why: "год-контроль не задан в справочном файле" };
        var yHit = variant === "year" ? pctIn(D, P.series, Y) : null;
        if (variant === "soft") {
          if (!A.ok) return { none: true, why: A.why };
          y = A.year; pct = pctIn(D, P.series, y);
          if (pct == null) return { none: true, why: "в ряду " + P.series + " нет " + y + " года" };
        } else if (yHit != null) {
          y = Y; pct = yHit;
        } else {
          // строгое правило; в варианте 'year' — для ряда без года Y (notInYear)
          if (variant === "year") notInYear = Y;
          var eqR = variant === "strict" && cls === "equity" && opts.eqRank ? opts.eqRank : null;
          var SR = (D && D.strict_rule) || {}, rank = eqR || (num(SR.rank) || 2);
          var cy = controlYear(D); noYear = cy != null && pctIn(D, P.series, cy) == null ? cy : null;
          if (noYear != null && !eqR) rank = num(SR.missing_worst_rank) || 1;
          var x = nth(D, P.series, rank);
          if (!x) return { none: true, why: "в ряду " + P.series + " меньше " + rank + " лет" };
          y = x.year; pct = x.pct;
        }
        var loss = -pct, strictLike = variant === "strict" || notInYear != null, fxNoGain = false;
        if (strictLike && loss < 0) loss = 0;                       // строгая — не меньше нуля
        if (!strictLike && C.hedge && loss < 0) loss = 0;           // плюс хеджа не зачитывается
        // правило 4в: курс вместо цены облигаций — в варианте по году при осторожных допущениях плюс курса не засчитывается
        if (variant === "year" && !strictLike && P.fx_rate && opts.fxNoGain && loss < 0) { loss = 0; fxNoGain = true; }
        parts.push({ part: "price", series: P.series, year: y, pct: pct, loss: r4(loss), substitute: !!P.substitute, fxRate: !!P.fx_rate,
          derived: !!(series(D, P.series) || {}).derived, why: P.why || null, clipped: loss !== -pct, fxNoGain: fxNoGain,
          noYear: strictLike && noYear != null ? noYear : null, notInYear: notInYear });
      }
      if (C.default === "by_tier" && tier) {
        var dp = defaultPart(D, tier, variant === "soft" ? "soft" : "strict");
        if (dp && dp.none) return { none: true, why: dp.why };
        if (dp) parts.push(dp);
      }
      var v = parts.reduce(function (s, p) { return s + p.loss; }, 0);
      return { v: r4(v), parts: parts };
    }
    out.strict = one("strict");
    out.soft = one("soft");
    out.year = one("year");
    // инвариант: строгая потеря класса не меньше мягкой (кроме чувствительности по другому году акций)
    if (!opts.eqRank && out.strict && out.soft && out.strict.v != null && out.soft.v != null && out.strict.v < out.soft.v - EPS)
      out.inv = { strict: out.strict.v, soft: out.soft.v };
    return out;
  }

  // ---- правило 6: потеря портфеля ----
  // alloc: [{ id, label, share (% портфеля), cls | null, tier, unassigned }]; variant 'strict' | 'soft' | 'year'; opts → classLoss
  function portfolioLoss(D, alloc, variant, opts) {
    var parts = [], missing = [], total = 0, inv = [];
    (alloc || []).forEach(function (a) {
      var sh = num(a.share) || 0;
      if (Math.abs(sh) < EPS) return;
      var cl = a.cls ? classLoss(D, a.cls, a.tier, opts) : null, L = cl ? cl[variant] : null;
      if (!cl || cl.none || !L || L.none) {
        missing.push({ id: a.id, label: a.label || a.id, share: sh, why: a.why || (!a.cls ? "класс страницы не отнесён к классам расчёта" : (cl && cl.none ? cl.why : (L && L.why) || "нет потери класса")) });
        return;
      }
      var c = sh * L.v / 100;
      total += c;
      if (cl.inv) inv.push({ id: a.id, label: a.label || a.id, cls: a.cls, strict: cl.inv.strict, soft: cl.inv.soft });
      parts.push({ id: a.id, label: a.label || a.id, cls: a.cls, tier: a.tier || null, share: sh, loss: L.v, contrib: r4(c), from: L.parts, hedge: cl.hedge });
    });
    if (missing.length) return { ok: false, variant: variant, missing: missing, parts: parts, inv: inv };
    return { ok: true, variant: variant, v: r4(total), parts: parts, inv: inv };
  }

  // ---- правило 7: потолок доли акций ----
  // P: { L (% предела), h, c (% портфеля), others: [{id,label,share,cls,tier}], bonds: [{id,label,w (вес в плане облигаций),cls,tier}] }
  // variant: 'strict' | 'soft'; opts.eqRank — для строгого по худшему (1) и третьему (3) году
  function ceiling(D, P, variant, opts) {
    var L = num(P.L) != null ? num(P.L) : num(D.limit_pct);
    var h = (num(P.h) || 0) / 100, c = (num(P.c) || 0) / 100;
    var missing = [];
    var eq = classLoss(D, "equity", null, opts), Le = eq[variant];
    if (eq.none || !Le || Le.none) missing.push({ id: "equity", label: "акции", why: (Le && Le.why) || eq.why });
    var Lh = null, hedge = null;
    if (h > EPS) {
      hedge = classLoss(D, P.hedgeCls || "hedge_gold", null, opts);
      var hv = hedge[variant];
      if (hedge.none || !hv || hv.none) missing.push({ id: "hedge", label: "хедж", why: (hv && hv.why) || hedge.why });
      else Lh = hv.v;
    }
    var o = 0, oLoss = 0, others = [];
    (P.others || []).forEach(function (x) {
      var sh = (num(x.share) || 0) / 100;
      if (sh < EPS) return;
      o += sh;
      var cl = x.cls ? classLoss(D, x.cls, x.tier, opts) : null, v = cl ? cl[variant] : null;
      if (!cl || cl.none || !v || v.none) { missing.push({ id: x.id, label: x.label || x.id, why: x.why || (!x.cls ? "класс страницы не отнесён к классам расчёта" : (cl && cl.none ? cl.why : v.why)) }); return; }
      oLoss += sh * v.v; others.push({ id: x.id, label: x.label || x.id, share: x.share, loss: v.v, from: v.parts });
    });
    var bw = 0, bl = 0, bonds = [];
    (P.bonds || []).forEach(function (b) {
      var w = num(b.w) || 0;
      if (w < EPS) return;
      var cl = b.cls ? classLoss(D, b.cls, b.tier, opts) : null, v = cl ? cl[variant] : null;
      if (!cl || cl.none || !v || v.none) { missing.push({ id: b.id, label: b.label || b.id, why: !b.cls ? "корзина не отнесена к классам расчёта" : (cl && cl.none ? cl.why : v.why) }); return; }
      bw += w; bl += w * v.v; bonds.push({ id: b.id, label: b.label || b.id, w: w, loss: v.v, from: v.parts });
    });
    var rem = 1 - h - c - o;
    var base = { variant: variant, eqRank: opts && opts.eqRank || null, year: variant === "year" ? (opts && opts.year != null ? num(opts.year) : controlYear(D)) : null, L: L, h: r4(h * 100), c: r4(c * 100), o: r4(o * 100), rest: r4(rem * 100) };
    if (missing.length) return Object.assign(base, { outcome: "noloss", missing: missing });
    if (rem > EPS && bw < EPS) return Object.assign(base, { outcome: "nobonds" });
    var Lb = bw > EPS ? bl / bw : 0, LeV = Le.v;
    var Lhc = h > EPS ? h * Lh : 0;
    var numr = L - Lhc - oLoss - Math.max(rem, 0) * Lb;
    Object.assign(base, { Le: LeV, Lb: r4(Lb), Lh: Lh, eqFrom: Le.parts, hedgeFrom: hedge && hedge[variant] ? hedge[variant].parts : null,
      bonds: bonds, others: others, numerator: r4(numr) });
    var noEqOver = numr < -EPS;
    function breached() {
      var parts = [];
      if (h > EPS) parts.push({ id: "hedge", label: "хедж", contrib: r4(Lhc) });
      others.forEach(function (x) { parts.push({ id: x.id, label: x.label, contrib: r4(x.share / 100 * x.loss) }); });
      bonds.forEach(function (b) { parts.push({ id: b.id, label: b.label, contrib: r4(Math.max(rem, 0) * b.w / bw * b.loss) }); });
      return Object.assign(base, { outcome: "breached", lossNoEquity: r4(L - numr), parts: parts });
    }
    // остатка на акции и облигации нет — доле акций неоткуда взяться: «нарушен без акций» или norest (раньше сравнения Le с Lb)
    if (rem <= EPS) return noEqOver ? breached() : Object.assign(base, { outcome: "norest", noEqOver: false });
    if (Math.abs(LeV - Lb) <= EPS) return Object.assign(base, { outcome: "equal", noEqOver: noEqOver });
    if (LeV < Lb) return Object.assign(base, { outcome: "eqsafer", noEqOver: noEqOver });
    if (noEqOver) return breached();
    var x = numr / (LeV - Lb);
    if (x >= rem - EPS) return Object.assign(base, { outcome: "unbounded", x: r4(rem * 100) });
    var xp = r4(Math.max(0, x) * 100);
    // atZero: числитель около нуля — предел достигается уже при нулевой доле акций (на экране «0,0 %» не пишется)
    return Object.assign(base, { outcome: "ok", x: xp, atZero: xp < 0.05 });
  }

  // все варианты потолка: строгий, мягкий, «весь портфель в году-контроле» (year), строгий по худшему и по третьему году акций;
  // opts (fxNoGain — правило 4в) идут во все варианты, действуют только в year
  function ceilings(D, P, opts) {
    var o = opts || {}, w = function (x) { return Object.assign({}, o, x); };
    return { strict: ceiling(D, P, "strict", o), soft: ceiling(D, P, "soft", o), year: ceiling(D, P, "year", o),
      strictWorst: ceiling(D, P, "strict", w({ eqRank: 1 })), strictThird: ceiling(D, P, "strict", w({ eqRank: 3 })) };
  }

  // правило 7а: доля акций, при которой результат портфеля за реальный год Y (правила Г1, Г3 — плюсы засчитаны, кеш и короткие —
  // ряд денежного рынка, дефолтной надбавки нет) равен −L. Потеря класса ℓ = −r_класса(Y) со знаком (прирост — отрицательная
  // потеря); остальное — как в правиле 7, но кеш входит своей потерей: e = (L − h·ℓh − c·ℓc − Σo·ℓo − (1 − h − c − o)·ℓb)/(ℓe − ℓb).
  // Исходы и поля — те же, что у ceiling (variant 'real', year). opts.fxNoGain — осторожные допущения (Г3)
  function ceilingYear(D, P, year, opts) {
    opts = opts || {};
    var L = num(P.L) != null ? num(P.L) : num(D.limit_pct), Y = num(year);
    var h = (num(P.h) || 0) / 100, c = (num(P.c) || 0) / 100, missing = [];
    var base = { variant: "real", year: Y, L: L, h: r4(h * 100), c: r4(c * 100) };
    if (Y == null) return Object.assign(base, { o: 0, rest: r4((1 - h - c) * 100), outcome: "noloss", missing: [{ id: "year", label: "год", why: "год не задан" }] });
    function lossOf(id, label, cls, why) {
      if (!cls) { missing.push({ id: id, label: label, why: why || "класс страницы не отнесён к классам расчёта" }); return null; }
      var q = yearRet(D, cls, Y, opts);
      if (q.none) { missing.push({ id: id, label: label, why: q.why }); return null; }
      return { v: r4(-q.pct), q: q };
    }
    var eq = lossOf("equity", "акции", "equity"), Lh = null, Lc = null, hq = null;
    if (h > EPS) { hq = lossOf("hedge", "хедж", P.hedgeCls || "hedge_gold"); Lh = hq ? hq.v : null; }
    if (c > EPS) { var cq = lossOf("cash", "кеш", "cash"); Lc = cq ? cq.v : null; }
    var o = 0, oLoss = 0, others = [];
    (P.others || []).forEach(function (x) {
      var sh = (num(x.share) || 0) / 100;
      if (sh < EPS) return;
      o += sh;
      var v = lossOf(x.id, x.label || x.id, x.cls, x.why);
      if (v) { oLoss += sh * v.v; others.push({ id: x.id, label: x.label || x.id, share: x.share, loss: v.v, from: [v.q] }); }
    });
    var bw = 0, bl = 0, bonds = [];
    (P.bonds || []).forEach(function (b) {
      var w = num(b.w) || 0;
      if (w < EPS) return;
      var v = lossOf(b.id, b.label || b.id, b.cls, b.cls ? null : "корзина не отнесена к классам расчёта");
      if (v) { bw += w; bl += w * v.v; bonds.push({ id: b.id, label: b.label || b.id, w: w, loss: v.v, from: [v.q] }); }
    });
    var rem = 1 - h - c - o;
    Object.assign(base, { o: r4(o * 100), rest: r4(rem * 100) });
    if (missing.length) return Object.assign(base, { outcome: "noloss", missing: missing });
    if (rem > EPS && bw < EPS) return Object.assign(base, { outcome: "nobonds" });
    var Lb = bw > EPS ? bl / bw : 0, LeV = eq.v, Lhc = h > EPS ? h * Lh : 0, Lcc = c > EPS ? c * Lc : 0;
    var numr = L - Lhc - Lcc - oLoss - Math.max(rem, 0) * Lb;
    Object.assign(base, { Le: LeV, Lb: r4(Lb), Lh: Lh, Lc: Lc, bonds: bonds, others: others, numerator: r4(numr) });
    var noEqOver = numr < -EPS;
    function breached() {
      var parts = [];
      if (h > EPS) parts.push({ id: "hedge", label: "хедж", contrib: r4(Lhc) });
      if (c > EPS) parts.push({ id: "cash", label: "кеш", contrib: r4(Lcc) });
      others.forEach(function (x) { parts.push({ id: x.id, label: x.label, contrib: r4(x.share / 100 * x.loss) }); });
      bonds.forEach(function (b) { parts.push({ id: b.id, label: b.label, contrib: r4(Math.max(rem, 0) * b.w / bw * b.loss) }); });
      return Object.assign(base, { outcome: "breached", lossNoEquity: r4(L - numr), parts: parts });
    }
    if (rem <= EPS) return noEqOver ? breached() : Object.assign(base, { outcome: "norest", noEqOver: false });
    if (Math.abs(LeV - Lb) <= EPS) return Object.assign(base, { outcome: "equal", noEqOver: noEqOver });
    if (LeV < Lb) return Object.assign(base, { outcome: "eqsafer", noEqOver: noEqOver });
    if (noEqOver) return breached();
    var x = numr / (LeV - Lb);
    if (x >= rem - EPS) return Object.assign(base, { outcome: "unbounded", x: r4(rem * 100) });
    var xp = r4(Math.max(0, x) * 100);
    return Object.assign(base, { outcome: "ok", x: xp, atZero: xp < 0.05 });
  }

  // срок возврата уровня ряда после плохого года: уровень конца года year−1 = 1, годовые результаты с year — до первого
  // конца года, где уровень ≥ 1. { year, from (год уровня-эталона), back (год возврата) | null, after (лет после year) }
  function recovery(D, sid, year) {
    var s = series(D, sid);
    if (!s || !s.years || num(s.years[String(year)]) == null) return null;
    var ys = Object.keys(s.years).map(Number).filter(function (y) { return y >= year; }).sort(function (a, b) { return a - b; });
    var lvl = 1, last = null;
    for (var i = 0; i < ys.length; i++) {
      if (ys[i] !== (last == null ? year : last + 1)) break;        // разрыв в ряду — дальше не считаем
      lvl *= 1 + num(s.years[String(ys[i])]) / 100; last = ys[i];
      if (lvl >= 1 - EPS) return { year: year, from: year - 1, back: ys[i], after: ys[i] - year, level: r4(lvl) };
    }
    return { year: year, from: year - 1, back: null, last: last, level: r4(lvl) };
  }

  // дефолт крупнейшего эмитента: доля портфеля × (1 − строгий возврат)
  function issuerDefault(D, sharePct) {
    var sh = num(sharePct);
    var R = num((((D && D.default_part) || {}).recovery_pct || {}).strict && D.default_part.recovery_pct.strict.pct);
    if (sh == null || R == null) return null;
    return { share: sh, recovery: R, v: r4(sh * (1 - R / 100)), assumption: true, source: D.default_part.recovery_pct.source || null };
  }

  // правило 8: куда идут свободные деньги. rows: [{ id, label, plan, fact, skip }] (п. п. портфеля); skip — кеш и хедж
  function freeMoney(rows, opts) {
    opts = opts || {};
    var tol = num(opts.tieTol) != null ? num(opts.tieTol) : 0.005, cand = [];
    (rows || []).forEach(function (r) {
      if (r.skip) return;
      var p = num(r.plan), f = num(r.fact);
      if (p == null || f == null) return;
      var gap = p - f;
      if (gap > EPS) cand.push({ id: r.id, label: r.label || r.id, gap: gap, equity: !!r.equity });
    });
    if (!cand.length) return { none: true };
    var mx = Math.max.apply(null, cand.map(function (c) { return c.gap; }));
    // равные недоборы (с допуском) — все; противоречие проверяется, если акции среди них
    var top = cand.filter(function (c) { return c.gap >= mx - tol; });
    var best = { id: top[0].id, label: top[0].label, gap: r4(mx), equity: top.some(function (c) { return c.equity; }), tie: top.length > 1,
      ids: top.map(function (c) { return c.id; }), labels: top.map(function (c) { return c.label; }) };
    var lf = num(opts.factLoss), L = num(opts.L);
    best.conflict = !!(best.equity && lf != null && L != null && lf > L + EPS);
    return best;
  }

  // правило 9: сумма долей. rows: [{ name, <fld> }]; tol — допуск в п. п. (по умолчанию D.sum_tolerance_pp или 0,5)
  function shareSum(D, rows, fld, tol) {
    var t = num(tol) != null ? num(tol) : (num(D && D.sum_tolerance_pp) != null ? num(D.sum_tolerance_pp) : 0.5);
    var any = false, sum = 0;
    (rows || []).forEach(function (r) { var v = num(r[fld]); if (v != null) { any = true; sum += v; } });
    if (!any) return { none: true };
    return { sum: r4(sum), tol: t, ok: Math.abs(sum - 100) <= t + EPS };
  }

  // ---- план по годам истории и цена доли акций (docs/api-migration/class-years-spec.md) ----
  // Правила (years_calc справочного файла):
  //  Г1. Результат года Y: R(Y) = Σ доля · r_класса(Y), в % портфеля; r — ряд класса из years_calc.classes (ряд файла или
  //      reference_series). До первого года основного ряда — объявленный заменитель (before), пометка substitute.
  //  Г2. Год считается, если у каждого класса с ненулевой долей есть ряд (или заменитель) и есть инфляция года; иначе
  //      «не считается» с причиной, в меры не входит.
  //  Г3. Валютные (fx_rate): при opts.fxNoGain (осторожные допущения) плюс курса не засчитан только в кризисный год (явный
  //      список years_calc.crisis.years; нет списка — минус ряда crisis.series); минус курса засчитан всегда. Дефолтной
  //      надбавки нет. Пустые доли — { none } (не «годы с нулём»).
  //  Г4. Темп — с ежегодной ребалансировкой: Π(1 + R)^(1/N) − 1; сверх инфляции — Π((1 + R)/(1 + π))^(1/N) − 1.
  //  Г5. Медиана — средняя двух средних лет при чётном N; худший и лучший при равенстве — ранний год.
  //  Г6. Разница темпа строки и строки плана — по общим годам; проверки: половины (первые ⌊N/2⌋ лет и остальные), год
  //      старта из первой половины (наименьшая и наибольшая), без двух лет — пара, сильнее всего сдвигающая разницу к нулю
  //      и за него (со знаком), из K = N(N−1)/2 сочетаний; при N < 3 общих лет «без двух лет» не считается (drop2: null).
  function refSeries(D, sid) { return (D && D.reference_series && D.reference_series[sid]) || series(D, sid); }
  function refPct(D, sid, y) { var s = refSeries(D, sid); return s && s.years ? num(s.years[String(y)]) : null; }
  function firstYear(D, sid) { var s = refSeries(D, sid); return s && s.years ? Math.min.apply(null, Object.keys(s.years).map(Number)) : null; }
  function crisisYear(D, y) {
    var YC = (D && D.years_calc) || {}, cl = YC.crisis && YC.crisis.years;
    if (Array.isArray(cl)) return cl.map(Number).indexOf(+y) >= 0;
    var sid = (YC.crisis && YC.crisis.series) || "MCFTR", v = refPct(D, sid, y);
    return v != null && v < 0;
  }
  // правило Г1/Г3: результат класса за год. { pct, raw, series, substitute, note, fxRate, fxNoGain, crisis } | { none, why }
  function yearRet(D, cls, y, opts) {
    var YC = D && D.years_calc;
    if (!YC) return { none: true, why: "правил расчёта по годам в справочном файле нет (years_calc)" };
    var C = (YC.classes || {})[cls], CC = ((D && D.calc_classes) || {})[cls];
    if (!C) return { none: true, why: CC && CC.not_assessed ? "не оценивается" : "нет ряда у класса «" + (CC ? CC.ru : cls) + "»" };
    var sid = C.series, pct = refPct(D, sid, y), sub = false, note = C.note || null, f0 = firstYear(D, sid);
    if (pct == null && C.before && f0 != null && y < f0) { sid = C.before.series; pct = refPct(D, sid, y); sub = true; note = C.before.note || null; }
    if (pct == null) return { none: true, why: "в ряду " + sid + " нет " + y + " года" };
    var cr = crisisYear(D, y), out = { pct: pct, raw: pct, series: sid, substitute: sub, note: note, fxRate: !!C.fx_rate, fxNoGain: false, crisis: cr };
    if (C.fx_rate && opts && opts.fxNoGain && pct > 0 && cr) { out.pct = 0; out.fxNoGain = true; }
    return out;
  }
  // правило Г1–Г2: результат долей alloc ([{ id, label, share, cls }]) по годам окна. opts.from / opts.to — границы окна
  // (по умолчанию years_calc.from и последний год ряда кризиса); opts.fxNoGain — осторожные допущения
  function years(D, alloc, opts) {
    opts = opts || {};
    var YC = (D && D.years_calc) || null;
    if (!YC) return { none: true, why: "правил расчёта по годам в справочном файле нет (years_calc)", rows: [] };
    var cs = (YC.crisis && YC.crisis.series) || "MCFTR", s = refSeries(D, cs);
    var from = num(opts.from) != null ? num(opts.from) : num(YC.from), to = num(opts.to) != null ? num(opts.to)
      : (s && s.years ? Math.max.apply(null, Object.keys(s.years).map(Number)) : null);
    if (from == null || to == null) return { none: true, why: "окно лет не задано", rows: [] };
    var rows = [], al = (alloc || []).filter(function (a) { return Math.abs(num(a.share) || 0) > EPS; });
    if (!al.length) return { none: true, why: "долей нет", rows: [] };
    for (var y = from; y <= to; y++) {
      var parts = [], miss = [], R = 0, infl = YC.inflation ? refPct(D, YC.inflation, y) : null;
      al.forEach(function (a) {
        var sh = num(a.share);
        var q = a.cls ? yearRet(D, a.cls, y, opts) : { none: true, why: a.why || "класс страницы не отнесён к классам расчёта" };
        if (q.none) { miss.push({ id: a.id, label: a.label || a.id, why: q.why }); return; }
        var c = sh * q.pct / 100;
        R += c;
        parts.push({ id: a.id, label: a.label || a.id, cls: a.cls, share: sh, pct: q.pct, raw: q.raw, contrib: r4(c), series: q.series, substitute: q.substitute,
          note: q.note, fxRate: q.fxRate, fxNoGain: q.fxNoGain });
      });
      var row = { year: y, crisis: crisisYear(D, y), infl: infl, parts: parts };
      if (miss.length) { row.ok = false; row.missing = miss; row.why = "нет ряда у класса " + miss.map(function (m) { return "«" + m.label + "» (" + m.why + ")"; }).join(", "); }
      else if (infl == null) { row.ok = false; row.why = "нет инфляции за " + y + " год"; }
      else { row.ok = true; row.R = r4(R); row.Rraw = R; row.Rreal = ((1 + R / 100) / (1 + infl / 100) - 1) * 100; }
      rows.push(row);
    }
    return { ok: rows.some(function (r) { return r.ok; }), from: from, to: to, rows: rows };
  }
  // правило Г4: темп по годам ys (строки years с ok); { nominal, real } в % в год, без округления
  function pace(rows) {
    var n = rows.length, p = 1, q = 1;
    if (!n) return null;
    rows.forEach(function (r) { p *= 1 + r.Rraw / 100; q *= (1 + r.Rraw / 100) / (1 + r.infl / 100); });
    return { n: n, nominal: (Math.pow(p, 1 / n) - 1) * 100, real: (Math.pow(q, 1 / n) - 1) * 100 };
  }
  // правила Г4–Г5: меры. Y — результат years; L — предел потери (%, положительный)
  function yearsMeasures(D, Y, L) {
    var ok = (Y && Y.rows || []).filter(function (r) { return r.ok; });
    if (!ok.length) return { none: true, N: 0, skipped: (Y && Y.rows || []).filter(function (r) { return !r.ok; }) };
    var by = ok.slice().sort(function (a, b) { return a.Rraw - b.Rraw || a.year - b.year; }), n = by.length;
    var best = ok.slice().sort(function (a, b) { return b.Rraw - a.Rraw || a.year - b.year; })[0];
    var med = n % 2 ? by[(n - 1) / 2].Rraw : (by[n / 2 - 1].Rraw + by[n / 2].Rraw) / 2;
    var lim = num(L) != null ? num(L) : num(D && D.limit_pct), P = pace(ok);
    return { N: n, worst: { year: by[0].year, R: by[0].R }, best: { year: best.year, R: best.R }, median: r4(med),
      neg: ok.filter(function (r) { return r.Rraw < -EPS; }).length, belowLimit: lim == null ? null : ok.filter(function (r) { return r.Rraw < -lim - EPS; }).length,
      negReal: ok.filter(function (r) { return r.Rreal < -EPS; }).length, belowLimitReal: lim == null ? null : ok.filter(function (r) { return r.Rreal < -lim - EPS; }).length,
      L: lim, nominal: P.nominal, real: P.real, skipped: Y.rows.filter(function (r) { return !r.ok; }) };
  }
  // правило Г6: разница темпа сверх инфляции строки A и строки B (A − B, п. п. в год) и три проверки
  function paceDiff(A, B) {
    var mb = {};
    (B && B.rows || []).forEach(function (r) { if (r.ok) mb[r.year] = r; });
    var pa = [], pb = [];
    (A && A.rows || []).forEach(function (r) { if (r.ok && mb[r.year]) { pa.push(r); pb.push(mb[r.year]); } });
    var n = pa.length;
    if (n < 2) return { none: true, N: n };
    var d = function (ix) { var a = ix.map(function (i) { return pa[i]; }), b = ix.map(function (i) { return pb[i]; }); return pace(a).real - pace(b).real; };
    var all = pa.map(function (_, i) { return i; }), h = Math.floor(n / 2), D0 = d(all);
    var first = all.slice(0, h), second = all.slice(h);
    var st = all.slice(0, h).map(function (i) { return { year: pa[i].year, d: d(all.slice(i)) }; });
    var stMin = st.reduce(function (m, x) { return x.d < m.d ? x : m; }, st[0]), stMax = st.reduce(function (m, x) { return x.d > m.d ? x : m; }, st[0]);
    var sg = D0 >= 0 ? 1 : -1, best = null, K = 0;
    for (var i = 0; n >= 3 && i < n; i++) for (var j = i + 1; j < n; j++) {
      K++;
      var rest = all.filter(function (k) { return k !== i && k !== j; }), v = d(rest);
      if (!best || sg * v < sg * best.d - 1e-12) best = { d: v, years: [pa[i].year, pa[j].year] };
    }
    return { N: n, years: pa.map(function (r) { return r.year; }), d: D0,
      halves: [{ from: pa[0].year, to: pa[h - 1].year, d: d(first) }, { from: pa[h].year, to: pa[n - 1].year, d: d(second) }],
      start: { min: stMin, max: stMax, n: st.length }, drop2: best ? { d: best.d, years: best.years, K: K } : null };
  }
  // без ребалансировки: доли в конце окна у частей alloc (по годам ok); { parts: [{ id, start, end }], N }
  function drift(Y) {
    var ok = (Y && Y.rows || []).filter(function (r) { return r.ok; });
    if (!ok.length) return null;
    var v = {}, s0 = {};
    ok[0].parts.forEach(function (p) { v[p.id] = p.share; s0[p.id] = p.share; });
    ok.forEach(function (r) { r.parts.forEach(function (p) { if (v[p.id] != null) v[p.id] *= 1 + p.pct / 100; }); });
    var tot = Object.keys(v).reduce(function (s, k) { return s + v[k]; }, 0);
    return { N: ok.length, parts: Object.keys(v).map(function (k) { return { id: k, start: s0[k], end: tot > 0 ? r4(v[k] / tot * 100) : null }; }) };
  }
  // цена доли акций (§4.4): строки для долей акций xs (%) и плановой planEq; остальное — как у потолка: хедж, кеш и прочие
  // по плану (P.h, P.c, P.others), остаток — облигациям в пропорциях P.bonds (w). Строка — { x, plan, alloc, years, m, diff }
  function equityPrice(D, P, xs, planEq, opts) {
    var h = num(P.h) || 0, c = num(P.c) || 0, o = 0;
    (P.others || []).forEach(function (x) { o += num(x.share) || 0; });
    var bw = 0;
    (P.bonds || []).forEach(function (b) { bw += num(b.w) || 0; });
    var list = (xs || []).map(Number), pe = num(planEq);
    if (pe != null && !list.some(function (x) { return Math.abs(x - pe) < 1e-6; })) list.push(pe);
    list.sort(function (a, b) { return a - b; });
    var rows = list.map(function (x) {
      var isPlan = pe != null && Math.abs(x - pe) < 1e-6, rest = 100 - x - h - c - o;
      if (rest < -1e-6) return { x: x, plan: isPlan, none: true, why: "не помещается: хедж, кеш и прочие классы плана занимают " + r4(h + c + o) + " %" };
      if (rest > 1e-6 && bw < EPS) return { x: x, plan: isPlan, none: true, why: "нет пропорций облигаций в плане" };
      var al = [{ id: "equity", label: "акции", share: x, cls: "equity" }];
      if (h > EPS) al.push({ id: "hedge", label: "хедж", share: h, cls: P.hedgeCls || "hedge_gold" });
      if (c > EPS) al.push({ id: "cash", label: "кеш", share: c, cls: "cash" });
      (P.others || []).forEach(function (q) { al.push({ id: q.id, label: q.label || q.id, share: num(q.share) || 0, cls: q.cls || null, why: q.why || null }); });
      (P.bonds || []).forEach(function (b) { if ((num(b.w) || 0) > EPS) al.push({ id: b.id, label: b.label || b.id, share: Math.max(rest, 0) * num(b.w) / bw, cls: b.cls || null }); });
      var Y = years(D, al, opts);
      return { x: x, plan: isPlan, alloc: al, years: Y, m: yearsMeasures(D, Y) };
    });
    var pr = rows.filter(function (r) { return r.plan && !r.none; })[0] || null;
    rows.forEach(function (r) { if (!r.none && pr) r.diff = r === pr ? null : paceDiff(r.years, pr.years); });
    return { rows: rows, planRow: pr };
  }

  var CLS = { usable: usable, ranked: ranked, nth: nth, pctIn: pctIn, shareSum: shareSum, anchor: anchor, stressPd: stressPd, controlYear: controlYear, seriesCheck: seriesCheck, defaultPart: defaultPart, classLoss: classLoss,
    portfolioLoss: portfolioLoss, ceiling: ceiling, ceilings: ceilings, ceilingYear: ceilingYear, planTierPd: planTierPd, issuerDefault: issuerDefault, freeMoney: freeMoney, recovery: recovery,
    refSeries: refSeries, refPct: refPct, crisisYear: crisisYear, yearRet: yearRet, years: years, pace: pace, yearsMeasures: yearsMeasures,
    paceDiff: paceDiff, drift: drift, equityPrice: equityPrice };
  root.CLS = CLS;
  if (typeof module !== "undefined" && module.exports) module.exports = CLS;
})(typeof window !== "undefined" ? window : (typeof globalThis !== "undefined" ? globalThis : this));
