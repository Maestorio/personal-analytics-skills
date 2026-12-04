/* rebalance-engine.js — колонка «Сейчас» в «Долях и целях» вьюера: «Сейчас» от плана акций (движок 2.1.0: + фонды класса «Акции» и режим «фонд»).
 *
 * ЗЕРКАЛО расчёта советника skills/ru-portfolio-advisor/scripts/gate_aware_sizing.py — run_auto / plan_book_pass
 * (+ stock_book, plan_book_base, auto_cycle_flags, cash_split_by_class, wait_label, _blocking_reasons, _unblock_by),
 * skills/ru-portfolio-advisor/scripts/concentration_limits.py — limit_buy_room / limit_trims / limit_last
 * (лимит на эмитента от книги после сделок), references/concentration-limits.yaml — CONC_LIMITS ниже.
 * Постановка — docs/investment/plan-book-spec.md (редакция 4). Совпадение до рубля и лота проверяет
 * tools/tests/test_rebalance_parity.py, числа сценариев §5.1 — test_plan_book_scenarios.py, перебор свойств §5.2 —
 * test_plan_book_fuzz.py. Меняешь правило здесь — меняй там.
 *
 * Правило: план акций P = доля класса «Акции» × база (портфель без ИИС-3 и фондов вне балансировки — opts.planFunds /
 * opts.fundClasses = plan.funds); цель бумаги = доля плана × P (у «продать» — 0); коридор c = opts.corridorPct (настройка
 * now.corridor_pct, по умолчанию кодлист defaults.now_corridor_pct) × P / 100, не меньше лота. Слово плана: «привести к
 * плану» — докупка до цели (если открыта) и срез до цели; «докупать» — докупка; «ждать» — ничего; «продать» — вся
 * позиция («привести к плану» при плане 0 — тоже). Блокировки закрывают только докупку. Деньги — доля свободного кеша
 * акций (cashSplitByClass — та же функция, что карточка «Что перевести»); докупки ≤ C + срезы, класс не выше P; срезы
 * перевеса ≤ перевес класса + max(0, докупки − C). Сделка меньше max(лот, 0,25 × коридор) не выдаётся («мелочь»). Лимит
 * на эмитента: докупка — от книги после сделок, срез и пометка — от max(книга после сделок, P); шаги 7–8 — круг до
 * неподвижности. Недобор, который не докупается, — «ждёт» по видам; «слово плана закрывает докупку» — пробный проход
 * со словом «привести к плану». Отметки status_mark (opts.marks {тикер: отметка}) — сделка
 * после снапшота: рубли бумаге, сумма из кеша, бумага не торгуется.
 *
 * Входы гейта и условий: runAuto(snapshot, gateInputs, conditions, opts). gateInputs = {decisions: [decision@1],
 * security_attrs, reviews, listing_fallback, last_buy_at, last_sell_at, buys_at, plan_changed_at} — гейт считает модуль
 * (б) assets/last-word.js (window.LW); conditions = {defs, state} — строки модуля (а) assets/conditions-merge.js (window.CM)
 * на opts.today. Причины блокировки (коды): gate:<status> (и gate:reviewed_reduce),
 * condition_hold:<id> («пока ждём» наблюдать и строже при любом исходе при срабатывании: само условие — «купить»,
 * «сократить», «продать» — докупку не закрывает; sell_condition — исторический код, расчёт его не ставит), ipo_gate:<q>q, add_cooldown:<дата>, liquidity_exit:<дни> (opts.liquidity),
 * no_price, no_reversal:<дата>, concentration_breach:<эмитент>:sum (opts.issuerLimits); user_plan:<слово> — dormant KEEP/SELL.
 * opts.aiMode = "off" — режим сайта «без ИИ». Нет доли класса или нет balance_summary — throw (страница: «не посчитано: …»);
 * явный 0 — предупреждение class_plan_zero.
 *
 * Вторая очередь (движок 2.1.0, docs/investment/plan-book-stage2-spec.md, решения владельца): фонды основного счёта
 * с классом «Акции» в плане и в балансировке (F_all) входят в строку «Акции» при дележе кеша — в обоих режимах.
 * opts.fund = {mode: "cash"|"fund", ticker (null — «авто»), price?, lot?, marks?: {тикер: status_mark}}: режим «фонд» — деньги акций,
 * которые ждут из-за «нет мнения» и доли без бумаг, лежат в индексном фонде; F — сумма фондов списка кодлиста
 * equity_index_funds (класс «Акции»), C' = C + min(F, max(0, P − книга после продаж − прочие фонды − C)); после результата
 * один проход фонда (fundPass): продажа на докупки без коридора, продажа сверх цели и покупка — за коридор. Лимит на
 * эмитента сквозь фонд и налог не считаются (решения 1–2).
 */
(function (root) {
  "use strict";

  var ENGINE_VERSION = "2.2.0";   // равна ?v= у rebalance-engine.js в portfolio-integrated-viewer.html (контракт-тест)
  var MONEY_MARKET_TICKERS = ["TMON", "TPAY", "LQDT", "SBMM"];
  // Кодлисты (assets/codelists.js, из _shared-references/codelists.json): в браузере — window.CL (подключён ДО движка),
  // в node (тест паритета) — require рядом лежащего файла. Блокирующие статусы гейта — maps.gate_to_block.
  var CL = (root && root.CL) || (typeof require === "function" ? require("./codelists.js") : null);
  if (!CL) throw new Error("rebalance-engine: нет кодлистов (assets/codelists.js не подключён до движка)");
  // модули (а) и (б): в браузере — window.CM / window.LW (подключены ДО движка), в node — соседние файлы
  var CM = (root && root.CM) || (typeof require === "function" ? require("./conditions-merge.js") : null);
  var LW = (root && root.LW) || (typeof require === "function" ? require("./last-word.js") : null);
  if (!CM || !LW) throw new Error("rebalance-engine: нет conditions-merge.js / last-word.js (подключить до движка)");
  var AFTER_REVIEW = "после разбора бумаги";
  var AFTER_OWNER = "после отметки владельца";
  var UNDER_REVIEW = "reviewed_under_review";
  // Единая шкала строгости вердиктов (кодлист maps.verdict_strictness; мягкое → строгое): докупать → держать
  // (добор до плана разрешён) → наблюдать (без докупки) → сократить → продать. Докупку закрывает CLOSE_RANK и строже.
  var VERDICT_RANK = CL.map("verdict_strictness");
  var CLOSE_RANK = VERDICT_RANK.WATCH;
  // условие до шкалы (нет while_pending.scale): «пока ждём» HOLD/TRIM/SELL закрывает, WATCH — нет; HOLD — как «наблюдать»
  var LEGACY_HOLD_VERDICTS = ["HOLD", "TRIM", "SELL"];
  var REDUCE_GATE = "reviewed_reduce";   // решение «сократить / продать»: по шкале закрывает докупку (gate:reviewed_reduce)
  // Слова плана владельца (user_plan) в «Сейчас» — таблица в gate_aware_sizing.py (зеркало):
  // покупку запрещают KEEP «ждать» / SELL — «ничего» (dormant); срез до плана — BALANCE; SELL режет позицию до нуля
  // без коридора. Legacy-коды WAIT, WAIT/TRIM читаются как KEEP (planWord).
  var EXPLICIT_NO_BUY_PLANS = ["KEEP", "SELL"];
  var NO_BUY_DORMANT_PLANS = ["KEEP", "SELL"];
  var AUTO_TRIM_PLANS = ["BALANCE"];
  var AUTO_SELL_PLANS = ["SELL"];
  var HOLD_IN_BASE_PLANS = ["KEEP", "BUY"];   // подпись hold прежнего правила (слова «ждать» / «докупать» без блокировок)
  var FIRST_BUY_PLANS = ["BUY", "BALANCE"];   // бумага без позиции с таким словом плана — кандидат на первую покупку
  var DIRECTION_EPS = 0.5;
  // «не посчитано» (текст ошибки; страница печатает «не посчитано: <текст>») и предупреждение результата — ЗЕРКАЛО
  // NO_CLASS_PLAN / _dup_rows_msg / CLASS_PLAN_ZERO в gate_aware_sizing.py (§10.8 спеки)
  var NO_CLASS_PLAN = "нет плановой доли класса акций";
  function dupRowsMsg(t) { return "бумага " + t + " записана в снапшоте двумя строками"; }
  var CLASS_PLAN_ZERO = "class_plan_zero";   // плановая доля акций 0 % — расчёт продаёт весь класс
  var NO_REVERSAL_DAYS = CL.defaults().no_reversal_days;          // неразворот «Сейчас», §10.6 п.6
  var DEFAULT_CORRIDOR_PCT = +(CL.defaults().now_corridor_pct || 1);   // коридор «Сейчас», % плана акций (§4.3)
  // references/concentration-limits.yaml (тест сверяет с YAML): лимит по эмитенту,
  // отраслевой в автоматическом режиме не считается (как sector_enabled=False у советника)
  var CONC_LIMITS = {
    default_issuer_limit_pct: 12,
    issuer_groups: { GRPA: ["GRPA", "GRPB"] },
    issuer_exceptions: { grpa: { issuer: "GRPA", limit_pct: 18, review_date: "2031-01-01" } }
  };

  function has(arr, x) { return arr.indexOf(x) >= 0; }
  // слово плана строки per_ticker: legacy-код (WAIT, WAIT/TRIM) → действующий (KEEP); ЗЕРКАЛО _plan_word
  function planWord(row) { return CL.canon("user_plan", row && row.user_plan != null ? row.user_plan : null); }
  function isNum(x) { return typeof x === "number" && isFinite(x); }
  // js-yaml отдаёт даты объектами Date (UTC-полночь), PyYAML — date; наружу — YYYY-MM-DD
  function dstr(v) {
    if (v instanceof Date) return v.toISOString().slice(0, 10);
    return v == null ? v : String(v);
  }
  function r2(x) { return x == null ? null : Math.round(x * 100) / 100; }

  function activeStockHoldings(snapshot) {
    var out = [];
    (snapshot.holdings || []).forEach(function (h) {
      if (!h || h.asset_type !== "stock") return;
      if (h.current_price_source === "cost_basis") return;
      if (h.is_blocked) return;
      if (has(MONEY_MARKET_TICKERS, h.ticker)) return;
      out.push(h);
    });
    return out;
  }

  function classRow(snapshot) {
    var bs = snapshot.balance_summary;
    if (!bs || typeof bs !== "object") throw new Error("В снапшоте нет balance_summary");
    var nav = bs.total_current_rub_excl_iis;
    if (!isNum(nav)) throw new Error("В balance_summary нет числового total_current_rub_excl_iis");
    var gm = bs.goals_matrix;
    if (!Array.isArray(gm)) throw new Error("В balance_summary нет списка goals_matrix");
    for (var i = 0; i < gm.length; i++) {
      var row = gm[i];
      if (row && row["Валюта"] === "RUB" && row["Бумага"] === "Акция") return { nav: nav, row: row };
    }
    throw new Error("В goals_matrix нет строки RUB/Акция");
  }

  // Контекст гейта и условий одного прогона (ЗЕРКАЛО GateContext в gate_aware_sizing.py): карточки модуля (б) по
  // тикеру (лениво) и строки модуля (а). Первая покупка — строки holdings с first_buy; бумаги снапшота — остальные.
  function qtyPos(h) { return h.qty == null || !isFinite(+h.qty) || +h.qty > 0; }   // как lwCtx: в портфеле — количество > 0 (без поля — держится)
  // zeroHeld (расчёт «Сейчас», Д5): строка позиции с количеством ≤ 0 — тоже в портфеле, гейт решения закрывает её докупку
  function gateContext(snapshot, gi, conds, today, aiMode, zeroHeld) {
    gi = gi || {};
    var first = {}, snap = {}, stock = {};
    (snapshot.holdings || []).forEach(function (h) {
      if (!h || !h.ticker) return;
      if (h.first_buy) first[h.ticker] = true; else if (zeroHeld || qtyPos(h)) snap[h.ticker] = true;
      if (h.asset_type === "stock") stock[h.ticker] = true;
    });
    var srt = function (o) { return Object.keys(o).sort(); };
    var ctx = { today: today, decisions: gi.decisions || [], reviews: gi.reviews || {}, security_attrs: gi.security_attrs || null,
                listing_fallback: gi.listing_fallback || null,   // запасные даты листинга (правило 8б модуля (б))
                snapshot_keys: srt(snap), stock_keys: srt(stock), first_buy: srt(first), ai_mode: aiMode === "off" ? "off" : "on" };
    // сделки по истории снапшотов и правки плана (необязательные входы: last_buy_at, last_sell_at, last_trade_at, buys_at,
    // plan_changed_at) — пауза докупки модуля (б) (правило 7) и неразворот (§10.6 п.6); нет входа — нет паузы и неразворота
    ["last_buy_at", "last_sell_at", "last_trade_at", "buys_at"].forEach(function (k) { if (gi[k] != null) ctx[k] = gi[k]; });
    var rows = conds ? CM.merge(conds.defs || [], conds.state || { events: [] }, today) : [];
    var cards = {};
    return { today: today, rows: rows, decisions: ctx.decisions, lastBuy: gi.last_buy_at || {}, lastSell: gi.last_sell_at || {},
             planChanged: gi.plan_changed_at || {},
             card: function (t) { if (!cards.hasOwnProperty(t)) cards[t] = LW.card(ctx, t); return cards[t]; },
             cardOn: function (t, day) { return LW.card(Object.assign({}, ctx, { today: day }), t); } };
  }

  function condRows(t, G) { return G.rows.filter(function (c) { return c.key === t && c.active; }); }

  // Цена условия печатается как String(v). Ограничение зеркала: Python пишет str(100.0) =
  // «100.0», js-yaml отдаёт 100 для обоих написаний — расхождение только у целой цены,
  // записанной в YAML с «.0»; в фикстурах теста — дробная цена.
  function pyNum(v) { return String(v); }

  // строка модуля (а): сработавшее ждёт отметки владельца (или отсрочки); ожидающее — своего триггера
  function conditionUnblockBy(c) {
    if (c.status === "fired") return c.deferred_until ? dstr(c.deferred_until) : AFTER_OWNER;
    var tr = c.trigger || {}, v = tr.value;
    if (tr.type === "date" && v) return dstr(v);
    if (tr.type === "report_published" && tr.window_end) return dstr(tr.window_end);   // окно отчётности (+3 дня)
    if (tr.type === "price_above" && v != null) return "цена ≥ " + pyNum(v) + " ₽";
    if (tr.type === "price_below" && v != null) return "цена ≤ " + pyNum(v) + " ₽";
    return "бессрочно";
  }

  function blockingReasons(h, row, G) {
    var g = G.card(h.ticker).gate, gr = g.reasons;
    var reasons = gr.filter(function (r) { return r.indexOf("gate:") === 0; });
    if (!reasons.length && g.status === REDUCE_GATE) reasons.push("gate:" + REDUCE_GATE);   // «сократить / продать»
    gr.forEach(function (r) { if (r.indexOf("gate:") !== 0) reasons.push(r); });   // ipo_gate, add_cooldown
    if (G.liquidity && G.liquidity[h.ticker]) reasons.push(G.liquidity[h.ticker]);   // дни выхода > порога монитора
    if (h.first_buy && !h.current_price) reasons.push("no_price");
    return reasons;
  }

  // Полный список причин для «Сейчас»: порядок гейт → условия → IPO и пауза → план (код стоп-условия
  // вставляется после gate:).
  function mergeStopReason(reasons, stop) {
    if (!stop) return reasons;
    var code = stop.kind + ":" + stop.c.id, out = [], put = false;
    reasons.forEach(function (r) {
      if (!put && r.indexOf("gate:") !== 0) { out.push(code); put = true; }
      out.push(r);
    });
    if (!put) out.push(code);
    return out;
  }

  function unblockBy(h, row, G, stop) {
    var g = G.card(h.ticker).gate;
    if (g.reasons.some(function (r) { return r.indexOf("gate:") === 0; })) return g.status === UNDER_REVIEW && g.expires_on ? g.expires_on : AFTER_REVIEW;
    if (g.status === REDUCE_GATE) return AFTER_REVIEW;   // решение «сократить / продать» — до нового решения
    if (stop) return conditionUnblockBy(stop.c);
    if (g.ipo_pause_until) return g.ipo_pause_until;
    if (g.add_cooldown_until) return g.add_cooldown_until;
    if (G.liquidity && G.liquidity[h.ticker]) return LIQUIDITY_UNBLOCK;
    if (h.first_buy && !h.current_price) return "когда появится цена";
    return "бессрочно";
  }

  // Условие, закрывающее докупку (зеркало _auto_stop_condition): из «пока ждём» — самое строгое по шкале (condHoldRank) при
  // любом исходе при срабатывании (само условие — «купить», «сократить», «продать» — докупку не закрывает). Только
  // действующие строки модуля (а) и только внутри окна not_before/valid_until.
  function condActiveOn(c, today) {
    if (c.not_before && today < dstr(c.not_before).slice(0, 10)) return false;
    if (c.valid_until && today > dstr(c.valid_until).slice(0, 10)) return false;
    return true;
  }
  // ранг строгости «пока ждём», если условие закрывает докупку, иначе null (ЗЕРКАЛО cond_hold_rank): по шкале
  // (verdict_scale === 2, conditions_merge.VERDICT_SCALE) — ранг ≥ CLOSE_RANK; до шкалы — HOLD/TRIM/SELL (HOLD — ранг «наблюдать»).
  // Признак сравнивается с числом, а не с CM.VERDICT_SCALE: у старой копии conditions-merge.js из кэша константы нет, и
  // undefined === undefined перевело бы все прежние HOLD в «не закрывает»
  var SCALE_V = 2;
  function condHoldRank(c) {
    var v = c && c.verdict_now;
    if (c && c.verdict_scale === SCALE_V) {
      var r = VERDICT_RANK.hasOwnProperty(v) ? VERDICT_RANK[v] : null;
      return r != null && r >= CLOSE_RANK ? r : null;
    }
    return has(LEGACY_HOLD_VERDICTS, v) ? Math.max(VERDICT_RANK[v], CLOSE_RANK) : null;
  }
  // действующие в окне на day условия (исход при срабатывании любой), чьё «пока ждём» закрывает докупку, — самое строгое первым
  // (при равной строгости — порядок модуля (а)); ЗЕРКАЛО _closing_hold_conditions; closingHoldRows — по готовому списку
  // действующих строк бумаги (вьюер: «докупку закрывает условие …», самое строгое первым)
  function closingHoldRows(rows, day) {
    var list = (rows || []).filter(function (c) {
      return c && c.active && condActiveOn(c, day) && condHoldRank(c) != null;
    });
    return list.map(function (c, i) { return [c, i]; })
      .sort(function (a, b) { return (condHoldRank(b[0]) - condHoldRank(a[0])) || (a[1] - b[1]); })
      .map(function (x) { return x[0]; });
  }
  function closingHoldConditions(t, G, day) { return closingHoldRows(condRows(t, G), day || G.today); }
  function autoStopCondition(t, G) {
    var holds = closingHoldConditions(t, G);
    return holds.length ? { kind: "condition_hold", c: holds[0] } : null;
  }

  // Первая покупка (ЗЕРКАЛО first_buy_candidates в gate_aware_sizing.py): кандидат — тикер per_ticker с planned_share_pct > 0
  // и user_plan BUY/BALANCE, которого нет среди активных акций снапшота (замороженные/cost_basis и фонды денежного рынка
  // позицией не считаются; запись с qty = 0 идёт обычным путём). Синтетическая строка: доля 0, стоимость 0; дальше те же
  // правила, что у остальных, плюс гейт модуля (б): нет решения = new_position (покупка закрыта до первого разбора);
  // IPO-пауза — по справочнику бумаг, как у позиций. Цена: живая котировка quotes@1
  // (price, lot_size), иначе цена эталонной модели (opts.refPrices либо ref_model.positions[].current_price_rub; лот неизвестен → 1),
  // иначе blocked no_price.
  function firstBuyCandidates(snapshot, quotes, refPrices) {
    var pt = ((snapshot.ref_actual || {}).per_ticker) || {};
    var active = {};
    activeStockHoldings(snapshot).forEach(function (h) { active[h.ticker] = true; });
    var items = (quotes && quotes.items) || {}, ref = {};
    ((snapshot.ref_model || {}).positions || []).forEach(function (p) { if (p && p.ticker) ref[p.ticker] = p.current_price_rub; });
    if (refPrices) Object.keys(refPrices).forEach(function (t) { ref[t] = refPrices[t]; });
    var out = [];
    Object.keys(pt).forEach(function (t) {
      var row = pt[t] || {}, plan = row.planned_share_pct;
      if (active[t] || has(MONEY_MARKET_TICKERS, t)) return;
      if (!isNum(plan) || plan <= 0 || !has(FIRST_BUY_PLANS, planWord(row))) return;
      var it = items[t] || {}, lot = it.lot_size, price = null, source = null;
      if (it.price) { price = +it.price; source = "live"; }
      else if (ref[t]) { price = +ref[t]; source = "ref"; }
      out.push({ ticker: t, asset_type: "stock", qty: 0, value_rub: 0, account: "main", current_price: price, current_price_source: "candidate",
        lot_size: lot ? lot : 1, lot_known: !!lot, price_source: source, first_buy: true });
    });
    return out;
  }

  // Неразворот «Сейчас» (ЗЕРКАЛО _no_reversal, §10.6 п.6, мягкий): докупку бумаги, проданной меньше no_reversal_days дней
  // назад, и срез купленной не предлагаем. Сделка — по истории снапшотов (день снапшота). Снимает событие ПОЗЖЕ дня сделки:
  // новое решение по ключу или правка плана (plan_changed_at); событие в день сделки не снимает; цена не снимает.
  function noReversal(t, action, G) {
    var trade = action === "buy" ? "sell" : "buy";
    var at = (trade === "sell" ? G.lastSell : G.lastBuy)[t];
    if (!at) return null;
    var day = String(at).slice(0, 10), until = LW.addDays(day, NO_REVERSAL_DAYS);
    if (!(G.today < until)) return null;
    if (G.decisions.some(function (d) { return d.key === t && String(d.recorded_at || "").slice(0, 10) > day; })) return null;
    var pc = G.planChanged[t];
    if (pc && String(pc).slice(0, 10) > day) return null;
    return { until: until, trade: trade, trade_at: day };
  }

  // Слова, блокировки и коридор (ЗЕРКАЛО auto_cycle_flags): докупка (open) — недобор > коридора и нет блокировки /
  // условия с продажей или «пока ждём» строже «держать» / неразворота / слова KEEP «ждать» / SELL; срез (trim) — перевес > коридора при BALANCE;
  // SELL — вся позиция (вес 0) без коридора; notes — причины бумаг без операции. shares {тикер: %} — доли от плана акций P.
  function autoCycleFlags(holdings, pt, G, corridorPp, shares) {
    var open = {}, trim = {}, notes = {};
    holdings.forEach(function (h) {
      var row = pt[h.ticker] || {};
      var real = row.real_share_pct, plan = row.planned_share_pct;
      if (shares && real != null && (h.ticker in shares)) real = shares[h.ticker];
      var isSell = has(AUTO_SELL_PLANS, planWord(row));
      if (real == null || (plan == null && !isSell)) return;
      var nr;
      if (isSell && real > 0) {
        nr = noReversal(h.ticker, "trim", G);
        if (nr) notes[h.ticker] = { category: "dormant", reason: "no_reversal:" + nr.until, unblock_by: nr.until, no_reversal: nr };
        else trim[h.ticker] = 0;
        return;
      }
      if (plan == null) return;
      var gap = real - plan;
      if (gap < 0) {
        var reasons = blockingReasons(h, row, G);
        var stop = autoStopCondition(h.ticker, G);
        if (reasons.length || stop) {
          notes[h.ticker] = { category: "blocked", reason: mergeStopReason(reasons, stop).join("; "), unblock_by: unblockBy(h, row, G, stop) };
        } else if (has(NO_BUY_DORMANT_PLANS, planWord(row))) notes[h.ticker] = { category: "dormant", reason: "user_plan:" + planWord(row), unblock_by: null };
        else if (-gap > corridorPp) {
          nr = noReversal(h.ticker, "buy", G);
          if (nr) notes[h.ticker] = { category: "blocked", reason: "no_reversal:" + nr.until, unblock_by: nr.until, no_reversal: nr };
          else open[h.ticker] = plan;
        }
        else notes[h.ticker] = { category: "dormant", reason: "below_hysteresis:" + (Math.round(-gap * 100) / 100).toFixed(2) + "pp", unblock_by: null };
      } else if (gap > corridorPp && has(AUTO_TRIM_PLANS, planWord(row))) {
        nr = noReversal(h.ticker, "trim", G);
        if (nr) notes[h.ticker] = { category: "dormant", reason: "no_reversal:" + nr.until, unblock_by: nr.until, no_reversal: nr };
        else trim[h.ticker] = plan;
      }
    });
    return { open: open, trim: trim, notes: notes };
  }

  // лимит «акции + облигации одного эмитента» от всего портфеля (решение владельца): считает сайт (hub-notify,
  // monitor_limits.py → поле limits файла сигналов монитора), здесь — только запрет докупки акций эмитента с breach_sum
  // (ЗЕРКАЛО concentration_limits.issuer_sum_reasons): тикер среди акций эмитента, равен коду эмитента или в его группе
  function issuerSumBreaches(holdings, block, groups) {
    var out = {}, held = {};
    if (!block || typeof block !== "object" || !Array.isArray(block.issuers)) return out;
    holdings.forEach(function (h) { held[h.ticker] = true; });
    block.issuers.forEach(function (r) {
      if (!r || typeof r !== "object" || r.breach_sum !== true || !r.id) return;
      var id = String(r.id), names = {};
      (Array.isArray(r.stocks) ? r.stocks : []).concat([id], (groups && groups[id]) || []).forEach(function (t) { names[t] = true; });
      Object.keys(names).sort().forEach(function (t) { if (held[t] && !out[t]) out[t] = "concentration_breach:" + id + ":sum"; });
    });
    return out;
  }

  // дни выхода из позиции (решение владельца): порог считает сайт (hub-notify liquidity.py → portfolio.liquidity файла
  // сигналов монитора), здесь — только вердикт block_buy (ЗЕРКАЛО concentration_limits.liquidity_reasons): бумага книги с
  // block_buy === true → "liquidity_exit:<дни>" (дни — строка блока; нулевой «слабый день» — zero). Только закрывает докупку
  // (blockingReasons), в conc не идёт: срез и продажа — только по плану владельца. Блока нет или он не той формы — {}.
  var LIQUIDITY_UNBLOCK = "когда вырастет оборот бумаги";
  function liquidityReasons(holdings, block) {
    var out = {}, held = {};
    if (!block || typeof block !== "object" || !block.items || typeof block.items !== "object" || Array.isArray(block.items)) return out;
    holdings.forEach(function (h) { held[h.ticker] = true; });
    Object.keys(block.items).sort().forEach(function (t) {
      var it = block.items[t];
      if (!held[t] || !it || typeof it !== "object" || it.block_buy !== true) return;
      var d = typeof it.days === "string" && it.days ? it.days : (it.zero_bad_day ? "zero" : "unknown");
      out[t] = "liquidity_exit:" + d;
    });
    return out;
  }

  // Лимит суммы эмитента (…:sum, считает сайт) только закрывает докупку, среза не требует (ЗЕРКАЛО issuer_sum_reasons).
  var SUM_UNBLOCK = "когда доля эмитента опустится ниже лимита";

  // ─────────────────────── «Сейчас» от плана акций (plan-book-spec.md §1–§4) ───────────────────────
  var EPS = 1e-6;
  var GAP_KINDS = ["doubt", "no_view", "unlabeled", "word", "corridor", "lots", "small", "unfunded", "limit", "class_on_plan", "marked"];
  var PROC_CODES = ["ipo_gate", "add_cooldown", "liquidity_exit", "concentration_breach", "no_price", "no_lot", "no_reversal", "gate:new_position"];
  var HOLD_REASON_DOUBT = ["business_doubt"];
  var HOLD_REASON_NO_VIEW = ["expensive", "await_report", "await_review"];
  var MARK_STATUSES = ["done", "order"];
  var ORDER_TRADING_DAYS = 3;
  var LIMIT_TRIM_MARGIN = 0.01;
  var LIMIT_FLOOR_ROUNDS = 4;   // шаги 7–8: кругов до неподвижности, не больше (ЗЕРКАЛО LIMIT_FLOOR_ROUNDS)
  var MIN_TRADE_CORRIDOR_SHARE = 0.25;   // минимальная сделка (А5): max(лот, 0,25 × коридор в рублях)
  var NO_PRICE_UNBLOCK = "когда появится цена";
  var NO_LOT_UNBLOCK = "когда появится размер лота";
  // строка — настоящая дата ГГГГ-ММ-ДД (ЗЕРКАЛО valid_day)
  function validDay(s) {
    if (typeof s !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
    var d = new Date(s + "T00:00:00Z");
    return !isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
  }
  function minTrade(lotRub, cRub) { return Math.max(lotRub, MIN_TRADE_CORRIDOR_SHARE * cRub); }
  var SELL_VERDICTS = ["TRIM", "SELL"];
  var CLASS_NAME = { "Акция": "Акции" };
  function startsAny(s, list) { for (var i = 0; i < list.length; i++) if (s.indexOf(list[i]) === 0) return true; return false; }
  function sumVals(o) { var s = 0; Object.keys(o).forEach(function (k) { s += o[k]; }); return s; }
  function mainAcc(h) { return (h.account || "main") === "main"; }
  function addWeekdays(day, n) {
    var d = new Date(String(day).slice(0, 10) + "T00:00:00Z");
    while (n > 0) { d.setUTCDate(d.getUTCDate() + 1); var w = d.getUTCDay(); if (w !== 0 && w !== 6) n--; }
    return d.toISOString().slice(0, 10);
  }

  // Книга акций основного счёта (ЗЕРКАЛО stock_book): без замороженных, заблокированных, фондов денежного рынка; бумага
  // на нескольких строках — одна строка (Д6); + отметки status_mark (§4.4)
  function stockBook(snapshot, marks, today) {
    var hold = activeStockHoldings(snapshot).filter(mainAcc);
    var cur = {}, lot = {}, by = {}, noprice = [], nolot = {};
    hold.forEach(function (h) {
      var t = h.ticker, price = isNum(h.current_price) ? +h.current_price : 0, ls = h.lot_size;
      cur[t] = (cur[t] || 0) + +(h.value_rub || 0);
      if (price > 0 && isNum(ls) && ls > 0) lot[t] = price * ls;
      else if (price > 0 && !(t in lot)) nolot[t] = true;   // цена есть, лота нет — тоже сделки нет (no_lot)
      by[t] = h;
    });
    Object.keys(cur).forEach(function (t) { if (!(t in lot)) { noprice.push(t); lot[t] = 1; } });
    var asOf = dstr(snapshot.as_of_date || "").slice(0, 10);
    today = String(today || asOf).slice(0, 10);
    var done = {}, info = {}, warns = [];
    Object.keys(marks || {}).sort().forEach(function (t) {
      var m = marks[t];
      if (!m || typeof m !== "object" || !has(MARK_STATUSES, m.status) || !isNum(m.trade_rub)) return;
      var at = String(m.at || "").slice(0, 10);
      var row = { status: m.status, at: m.at != null ? m.at : null, trade_rub: +m.trade_rub, lots: m.lots != null ? m.lots : null, applied: false, expired: false };
      info[t] = row;
      if (!validDay(at)) { row.bad_at = true; warns.push("status_mark_bad_at:" + t); return; }   // мусорная дата — не читаем
      if (at < asOf) return;
      if (m.status === "order" && today > addWeekdays(at, ORDER_TRADING_DAYS)) { row.expired = true; warns.push("order_expired:" + t); return; }
      row.applied = true;
      done[t] = +m.trade_rub;
      cur[t] = (cur[t] || 0) + done[t];
      if (!(t in lot)) lot[t] = 1;
    });
    var np = {};
    noprice.sort().forEach(function (t) { if (t in by) np[t] = nolot[t] ? "no_lot" : "no_price"; });
    return { cur: cur, lot: lot, hold: hold, by: by, done: done, marks: info, noprice: np, warnings: warns };
  }

  function fundClassName(cls) { var c = CLASS_CANON[String(cls || "").trim().toLowerCase()]; return c === "Акция" ? "Акции" : (c || "Другое"); }

  // База, план акций и коридор (ЗЕРКАЛО plan_book_base): база = NAV без ИИС − фонды вне балансировки; P = доля класса × база
  function planBookBase(snapshot, planFunds, corridorPct) {
    var cr = classRow(snapshot), nav = cr.nav, share = cr.row["Доля план"];
    if (!isNum(share)) {
      if (isNum(cr.row["Планы"]) && nav) share = cr.row["Планы"] / nav;
      else throw new Error(NO_CLASS_PLAN);
    }
    var excluded = [];
    (snapshot.holdings || []).forEach(function (h) {
      var f = h && planFunds ? planFunds[h.ticker] : null;
      if (h && mainAcc(h) && h.asset_type === "fund" && f && f.in_rebalance === false) excluded.push([h.ticker, +(h.value_rub || 0), fundClassName(f["class"])]);
    });
    var excl = 0; excluded.forEach(function (x) { excl += x[1]; });
    var base = nav - excl, P = share * base;
    return { nav: nav, base: base, excl: excl, excluded: excluded, share: share, P: P, c_rub: corridorPct / 100 * P,
             class_fact_rub: cr.row["Сейчас"] != null ? cr.row["Сейчас"] : null };
  }

  // Строки классов для дележа кеша (ЗЕРКАЛО plan_class_rows): из class_plan_vs_fact (факт «Акций» — книга), иначе оценка
  function planClassRows(snapshot, stockRub, share, excluded) {
    var bs = snapshot.balance_summary || {}, gm = bs.goals_matrix || [], cpf = bs.class_plan_vs_fact;
    var ex = {}; excluded.forEach(function (x) { ex[x[2]] = (ex[x[2]] || 0) + x[1]; });
    if (Array.isArray(cpf) && cpf.length) {
      var rows = [];
      cpf.forEach(function (r) {
        if (!r || typeof r !== "object" || !isNum(r.target_pct)) return;
        var n = r["class"];
        rows.push({ name: n, plan_pct: +r.target_pct, actual_rub: n === "Акции" ? stockRub : +(r.actual_rub || 0) - (ex[n] || 0) });
      });
      if (!rows.some(function (r) { return r.name === "Акции"; })) rows.push({ name: "Акции", plan_pct: share * 100, actual_rub: stockRub });
      return { rows: rows, estimate: false };
    }
    function gmRub(cls) { for (var i = 0; i < gm.length; i++) if (gm[i] && gm[i]["Валюта"] === "RUB" && gm[i]["Бумага"] === cls) return gm[i]; return {}; }
    var kesh = gmRub("Кеш"), keshPct = +(kesh["Доля план"] || 0) * 100, bonds = 0;
    gm.forEach(function (r) { if (r && r["Бумага"] === "Облигация") bonds += +(r["Сейчас"] || 0); });
    return { rows: [{ name: "Акции", plan_pct: share * 100, actual_rub: stockRub },
                    { name: "Кеш", plan_pct: keshPct, actual_rub: +(kesh["Сейчас"] || 0) },
                    { name: "Облигация", plan_pct: 100 - share * 100 - keshPct, actual_rub: bonds }], estimate: true };
  }

  // ─── вторая очередь: фонды класса «Акции» (ЗЕРКАЛО fund_inputs / fund_pass в gate_aware_sizing.py) ───
  // список индексных фондов акций — кодлист lists.equity_index_funds (старая копия codelists.js без списка — пустой список)
  var EQUITY_FUNDS = (function () { try { return CL.codes("equity_index_funds"); } catch (e) { return []; } })();
  function fundInClass(spec) { return !!spec && typeof spec === "object" && spec.in_rebalance !== false && fundClassName(spec["class"]) === "Акции"; }
  // фонд по умолчанию — кодлист defaults.now_fund_default (старая копия codelists.js без поля — нет)
  var FUND_DEFAULT = (function () { try { return CL.defaults().now_fund_default || null; } catch (e) { return null; } })();
  // Действующий фонд (ЗЕРКАЛО active_fund, решение владельца): (а) настройка now.fund_ticker из списка; (б) иначе купленный
  // фонд списка — held fundInputs (основной счёт, класс «Акции» в плане и в балансировке, с отметками после снапшота), при
  // нескольких — самый крупный по стоимости, при равенстве — по тикеру; (в) иначе фонд по умолчанию кодлиста.
  // → {ticker, source: "setting" | "held" | "default"}; ни одного — ticker null.
  function activeFund(setT, held, list) {
    if (setT && has(list, setT)) return { ticker: setT, source: "setting" };
    var best = null;
    Object.keys(held).sort().forEach(function (t) { if (held[t] >= 0.5 && (best === null || held[t] > held[best])) best = t; });
    if (best) return { ticker: best, source: "held" };
    return { ticker: FUND_DEFAULT && has(list, FUND_DEFAULT) ? FUND_DEFAULT : null, source: "default" };
  }
  // Фонды основного счёта (ЗЕРКАЛО fund_inputs): F_all — все фонды с классом «Акции» в плане и в балансировке, F — фонды списка
  // среди них (по тикеру); отметки status_mark фондов списка — как у акций (рубли фонду, сумма из кеша, сделки нет);
  // фонд — действующий (activeFund); режим «фонд» — только при действующем фонде с классом «Акции», настройка не из списка —
  // «кеш» и предупреждение.
  function fundInputs(snapshot, planFunds, fo, quotes, day) {
    fo = fo || {};
    var asOf = dstr(snapshot.as_of_date || "").slice(0, 10), list = EQUITY_FUNDS, pf = planFunds || {};
    var held = {}, price = {}, lotSize = {}, fOther = 0, asStock = {}, warns = [];
    (snapshot.holdings || []).forEach(function (h) {
      if (!h || !h.ticker || !mainAcc(h)) return;
      if (h.asset_type === "stock") { if (has(list, h.ticker)) asStock[h.ticker] = true; return; }
      if (h.asset_type !== "fund" || h.is_blocked || h.current_price_source === "cost_basis" || !fundInClass(pf[h.ticker])) return;
      var v = +(h.value_rub || 0), t = h.ticker;
      if (!has(list, t)) { fOther += v; return; }
      held[t] = (held[t] || 0) + v;
      if (isNum(h.current_price) && h.current_price > 0 && !(t in price)) { price[t] = +h.current_price; lotSize[t] = isNum(h.lot_size) && h.lot_size > 0 ? +h.lot_size : null; }
    });
    var items = (quotes && quotes.items) || {}, setT = fo.ticker != null && fo.ticker !== "" ? String(fo.ticker) : null;
    if (setT && has(list, setT) && isNum(fo.price) && fo.price > 0) { price[setT] = +fo.price; lotSize[setT] = isNum(fo.lot) && fo.lot > 0 ? +fo.lot : null; }
    list.forEach(function (t) {
      var it = items[t];
      if (!(t in price) && it && isNum(it.price) && it.price > 0) price[t] = +it.price;
      if (t in price && !lotSize[t] && it && isNum(it.lot_size) && it.lot_size > 0) lotSize[t] = +it.lot_size;
    });
    var done = {}, info = {}, doneSum = 0;
    Object.keys(fo.marks || {}).sort().forEach(function (t) {   // та же форма и сроки, что у отметок акций (stockBook)
      var m = fo.marks[t];
      if (!has(list, t) || !fundInClass(pf[t])) return;
      if (!m || typeof m !== "object" || !has(MARK_STATUSES, m.status) || !isNum(m.trade_rub)) return;
      var at = String(m.at || "").slice(0, 10);
      var row = { status: m.status, at: m.at != null ? m.at : null, trade_rub: +m.trade_rub, lots: m.lots != null ? m.lots : null, applied: false, expired: false };
      info[t] = row;
      if (!validDay(at)) { row.bad_at = true; warns.push("status_mark_bad_at:" + t); return; }
      if (at < asOf) return;
      if (m.status === "order" && day > addWeekdays(at, ORDER_TRADING_DAYS)) { row.expired = true; warns.push("order_expired:" + t); return; }
      row.applied = true;
      done[t] = +m.trade_rub;
      held[t] = (held[t] || 0) + done[t];
      doneSum += done[t];
    });
    Object.keys(held).forEach(function (t) { if (held[t] < 0) held[t] = 0; });   // отметка продажи больше, чем есть, — фонд не меньше нуля
    var f = 0;
    Object.keys(held).sort().forEach(function (t) { f += held[t]; });
    var act = activeFund(setT, held, list), sel = act.ticker, mode = "cash";
    if (fo.mode != null && fo.mode !== "cash" && fo.mode !== "fund") warns.push("fund_mode_unknown");   // мусор в настройке — расчёт кешем
    if (fo.mode === "fund") {
      if (setT && !has(list, setT)) warns.push("fund_not_in_list:" + setT);
      else if (!sel) warns.push("fund_not_in_list:" + (FUND_DEFAULT || ""));   // список без фонда по умолчанию — кешем
      else if (!fundInClass(pf[sel])) warns.push("fund_class_not_stocks:" + sel);
      else { mode = "fund"; if (!(sel in price)) warns.push("fund_no_price:" + sel); }
    }
    Object.keys(asStock).sort().forEach(function (t) { warns.push("fund_as_stock:" + t); });
    var lotRub = {};
    Object.keys(price).forEach(function (t) { lotRub[t] = price[t] * (lotSize[t] || 1); });
    return { mode: mode, ticker: sel, ticker_source: act.source, f_all: f + fOther, f: f, other: fOther, held: held, price: price, lot_size: lotSize,
             lot_rub: lotRub, done: done, marks: info, done_sum: doneSum, warnings: warns };
  }

  // Проход фонда (ЗЕРКАЛО fund_pass, plan-book-stage2-spec.md §1–§2): один раз после результата, без кругов. W — деньги акций,
  // не потраченные «Сейчас» (кеш и фонд), fu — их часть «не распределено по бумагам» (нет мнения + доля без бумаг).
  // Продажа на докупки (must = Fc − W) — без коридора; продажа по своей воле — класс с фондами выше плана за коридор; покупка до цели покупки — за коридор.
  // Продаётся сначала выбранный фонд, остаток — другие фонды списка по убыванию стоимости (при равенстве — по тикеру).
  // Отметка «сделал / заявка» у фонда после снапшота закрывает только сделки по своей воле (покупку и продажу сверх цели):
  // продажа на докупки остаётся — иначе деньги фонда (Fc) ушли бы на докупки без продажи. Продажа: need_part — обязательная
  // часть, over_part — сверх неё (в сумме — продажа до округления лотов); why_over = class_over, когда продажа больше
  // обязательной (класс с фондами выше плана больше коридора). Уменьшение цели фонда само фонд не продаёт.
  function fundPass(R, W, fu) {
    var fi = R.fund_in, out = { trade: 0, trades: [], why: null, must: null, t_buy: null, t_keep: null, need_part: null, over_part: null, why_over: null };
    if (fi.mode !== "fund") return out;
    var c = R.c_rub, F = fi.f, room = Math.max(0, R.P - R.A - fi.other);
    // продажа по своей воле — только класс с фондами выше плана больше коридора: удержание до места (room), иначе весь фонд
    var classOut = R.A + fi.other + F - R.P > c;
    var tBuy = Math.min(fu, room), tKeep = classOut ? Math.min(F, room) : F, must = R.Fc - W;
    if (must < 0.5) must = 0;
    out.must = must; out.t_buy = tBuy; out.t_keep = tKeep;
    var marked = Object.keys(fi.done).length > 0;   // отметка после снапшота — до нового снапшота сделок по своей воле нет
    var sel = fi.ticker;
    function lots(t, rub) {
      if (!(t in fi.price)) return null;
      return rub < 0 ? Math.ceil(-rub / fi.lot_rub[t] - 1e-9) : Math.floor(rub / fi.lot_rub[t] + 1e-9);
    }
    var over = !marked && classOut ? F - tKeep : 0;
    if (must > 0 || over > 0) {
      var sell = Math.max(must, over), rest = sell;
      var order = [sel].concat(Object.keys(fi.held).filter(function (t) { return t !== sel; })
        .sort(function (a, b) { return (fi.held[b] - fi.held[a]) || (a < b ? -1 : a > b ? 1 : 0); }));
      order.forEach(function (t) {
        var h = fi.held[t] || 0, lr = fi.lot_rub[t] || 1;
        if (rest <= 0 || h <= 0) return;
        var amt = Math.min(h, Math.ceil(rest / lr - 1e-9) * lr);
        if (!(amt > 0)) return;
        out.trades.push({ ticker: t, rub: -amt });
        out.trade -= amt;
        rest -= amt;
      });
      if (out.trades.length) {
        out.why = must > 0 ? "sell_need" : "sell_over";   // есть обязательная часть — «на докупки»
        out.need_part = must; out.over_part = Math.max(0, over - must);
        if (over - must > 0.005) out.why_over = "class_over";   // сверх обязательной части (копейка — погрешность)
      }
    } else if (!marked && tBuy - F > c) {
      var lr = fi.lot_rub[sel] || 1, buy = Math.floor((tBuy - F) / lr + 1e-9) * lr;
      if (buy >= minTrade(lr, c)) { out.trades.push({ ticker: sel, rub: buy }); out.trade = buy; out.why = "buy"; }
    }
    out.trades.forEach(function (x) { x.lots = lots(x.ticker, x.rub); x.price = (x.ticker in fi.price) ? fi.price[x.ticker] : null; });
    return out;
  }

  // Делёж свободного кеша между классами (ЗЕРКАЛО cash_split_by_class; одна функция с карточкой «Что перевести»): свободный
  // кеш = факт «Кеш» − план → классам ниже плана: сначала вне коридора пропорционально недоборам, остаток — в коридоре
  function cashSplitByClass(rows, base, corridorPct) {
    if (corridorPct == null) corridorPct = DEFAULT_CORRIDOR_PCT;
    var kesh = null;
    rows.forEach(function (r) { if (!kesh && r.name === "Кеш") kesh = r; });
    if (!kesh || !base) return { free: 0, share: {}, receivers: [], left: 0 };
    var free = kesh.actual_rub - kesh.plan_pct / 100 * base, rec = [];
    rows.forEach(function (r) {
      if (r.name === "Кеш") return;
      var d = r.plan_pct / 100 * base - r.actual_rub;
      if (d > 0) rec.push([r.name, d, d / base * 100 > corridorPct]);
    });
    var share = {}; rec.forEach(function (x) { share[x[0]] = 0; });
    var left = Math.max(0, free);
    [true, false].forEach(function (outside) {
      var grp = rec.filter(function (x) { return x[2] === outside; }), need = 0;
      grp.forEach(function (x) { need += x[1]; });
      if (need <= 0 || left <= 0) return;
      var give = Math.min(left, need);
      grp.forEach(function (x) { share[x[0]] += give * x[1] / need; });
      left -= give;
    });
    return { free: free, share: share, receivers: rec.map(function (x) { return { name: x[0], need_rub: x[1], outside: x[2] }; }), left: left };
  }

  function latestDecisions(gi) {
    var last = {};
    ((gi && gi.decisions) || []).forEach(function (d) {
      if (!d || d.key == null) return;
      if (!(d.key in last) || String(d.recorded_at) > String(last[d.key].recorded_at)) last[d.key] = d;
    });
    return last;
  }

  // Разметка «ждёт» закрытой бумаги (ЗЕРКАЛО wait_label, §3.1)
  function waitLabel(codes, d) {
    d = d || {};
    var hr = d.hold_reason != null ? d.hold_reason : null;
    if (has(SELL_VERDICTS, d.verdict) || has(HOLD_REASON_DOUBT, hr) || codes.some(function (c) { return c.indexOf("gate:" + REDUCE_GATE) === 0; })) return "doubt";
    if (has(HOLD_REASON_NO_VIEW, hr) || !codes.filter(function (c) { return !startsAny(c, PROC_CODES); }).length) return "no_view";
    if (hr == null && d.memo_id) {
      var st = (d.axes || {}).state;
      if (st === "ok") return "no_view";
      if (st != null) return "doubt";
    }
    return "unlabeled";
  }

  // лимит на эмитента от книги после сделок (ЗЕРКАЛО concentration_limits.issuer_limit_fns / limit_buy_room / limit_trims /
  // limit_last / groups_at_limit); группы — по возрастанию ключа
  function issuerLimitFns(limits, today) {   // исключение действует, пока review_date ≥ день расчёта (включительно)
    if (!limits) return null;
    var gof = {}, exc = {};
    Object.keys(limits.issuer_groups || {}).forEach(function (g) { (limits.issuer_groups[g] || []).forEach(function (m) { gof[m] = g; }); });
    Object.keys(limits.issuer_exceptions || {}).forEach(function (id) {
      var e = limits.issuer_exceptions[id];
      if (String(dstr(e.review_date)).slice(0, 10) >= String(today).slice(0, 10)) exc[e.issuer] = +e.limit_pct;
    });
    var dflt = +(limits.default_issuer_limit_pct || 15);
    return { grp: function (t) { return gof.hasOwnProperty(t) ? gof[t] : t; },
             lim: function (g) { return (exc.hasOwnProperty(g) ? exc[g] : dflt) / 100; } };
  }
  function members(cur, L, g) { return Object.keys(cur).filter(function (m) { return L.grp(m) === g; }); }
  function groupsOf(keys, L) { var s = {}; keys.forEach(function (t) { s[L.grp(t)] = true; }); return Object.keys(s).sort(); }
  function limitBuyRoom(cur, trade, buy, bookAc, L) {
    var cut = {};
    groupsOf(Object.keys(buy), L).forEach(function (g) {
      var lg = L.lim(g);
      if (lg >= 1) return;
      var ms = members(cur, L, g), gnow = 0, rest, other = 0, tot = 0;
      ms.forEach(function (m) { gnow += cur[m] + (trade[m] || 0); });
      Object.keys(buy).forEach(function (t) { if (L.grp(t) !== g) other += buy[t]; });
      rest = (bookAc - gnow) + other;
      var room = Math.max(0, lg / (1 - lg) * rest - gnow);
      ms.forEach(function (m) { if (m in buy) tot += buy[m]; });
      if (tot > room + EPS) ms.forEach(function (m) { if (m in buy) { cut[m] = buy[m] * (1 - room / tot); buy[m] *= room / tot; } });
    });
    return cut;
  }
  // шаг 7 заново на каждом круге (ЗЕРКАЛО limit_trims): база max(книга после сделок, P); base — сделки без срезов по лимиту
  function limitTrims(cur, base, word, lot, L, P) {
    var trims = {}, work = Object.assign({}, base), book = sumVals(cur);
    groupsOf(Object.keys(cur), L).forEach(function (g) {
      var lg = L.lim(g);
      if (lg >= 1) return;
      var ms = members(cur, L, g), bk = book + sumVals(work), gv = 0;
      ms.forEach(function (m) { gv += cur[m] + (work[m] || 0); });
      if (bk <= 0 || gv <= (lg + LIMIT_TRIM_MARGIN) * Math.max(bk, P)) return;
      var cutters = ms.filter(function (m) { return (word[m] === "BALANCE" || word[m] === "SELL") && (work[m] || 0) <= 0 && cur[m] + (work[m] || 0) > 0; });
      var cv = 0; cutters.forEach(function (m) { cv += cur[m] + (work[m] || 0); });
      if (cv <= 0) return;
      var x = (gv - lg * bk) / (1 - lg);
      if (bk - x < P) x = gv - lg * P;
      x = Math.min(cv, Math.max(0, x));
      cutters.forEach(function (m) {
        var rest = cur[m] + (work[m] || 0);
        var v = Math.min(Math.ceil(x * rest / cv / lot[m] - 1e-9) * lot[m], rest);
        if (v > 0) { trims[m] = v; work[m] = (work[m] || 0) - v; }
      });
    });
    return trims;
  }
  // пометка «выше лимита» по итоговой книге (ЗЕРКАЛО limits_above): база max(книга после сделок, P)
  function limitsAbove(cur, trade, lot, L, P) {
    var above = {}, bk = sumVals(cur) + sumVals(trade), base = Math.max(bk, P);
    groupsOf(Object.keys(cur), L).forEach(function (g) {
      var lg = L.lim(g);
      if (lg >= 1) return;
      var ms = members(cur, L, g), gv = 0, mlot = 0;
      ms.forEach(function (m) { gv += cur[m] + (trade[m] || 0); mlot = Math.max(mlot, lot[m]); });
      if (base > 0 && gv > lg * base + mlot) ms.forEach(function (m) { above[m] = (gv / base - lg) * 100; });
    });
    return { above: above, base: P > bk ? "plan" : "book" };
  }
  function limitLast(cur, trade, lot, cut, L) {   // → было ли урезание
    var book = sumVals(cur), changed = false;
    groupsOf(Object.keys(trade).filter(function (t) { return trade[t] > 0; }), L).forEach(function (g) {
      var lg = L.lim(g), ms = members(cur, L, g), bk = book + sumVals(trade), gv = 0;
      ms.forEach(function (m) { gv += cur[m] + (trade[m] || 0); });
      var buyers = ms.filter(function (m) { return (trade[m] || 0) > 0; });
      if (lg < 1 && gv > lg * bk + EPS) {
        var bg = 0; buyers.forEach(function (m) { bg += trade[m]; });
        var x = Math.min(bg, (gv - lg * bk) / (1 - lg));
        buyers.forEach(function (m) {
          var q = Math.floor(trade[m] * (1 - x / bg) / lot[m] + 1e-9) * lot[m];
          if (q !== trade[m]) changed = true;
          cut[m] = (cut[m] || 0) + trade[m] - q;
          trade[m] = q;
        });
      }
    });
    return changed;
  }
  function groupsAtLimit(cur, after, L) {
    var book = sumVals(cur), A = sumVals(after), n = 0;
    groupsOf(Object.keys(cur), L).forEach(function (g) {
      var lg = L.lim(g);
      if (lg >= 1) return;
      var ms = members(cur, L, g), b = 0, a = 0;
      ms.forEach(function (m) { b += cur[m]; a += after[m]; });
      if (Math.max(book ? b / book : 0, A ? a / A : 0) >= lg - 0.01) n++;
    });
    return n;
  }

  // Ручной режим: слово и доля бумаги из флагов (ЗЕРКАЛО _apply_overrides)
  function applyOverrides(snapshot, ov) {
    if (!ov || !(Object.keys(ov.open || {}).length || Object.keys(ov.trim || {}).length || (ov.selling || []).length)) return snapshot;
    var snap = JSON.parse(JSON.stringify(snapshot));
    snap.ref_actual = snap.ref_actual || {};
    var pt = snap.ref_actual.per_ticker = snap.ref_actual.per_ticker || {};
    function row(t) { if (!pt[t]) pt[t] = { ticker: t }; return pt[t]; }
    Object.keys(ov.open || {}).forEach(function (t) {
      var r = row(t), w = ov.open[t];
      if (planWord(r) !== "BALANCE" && planWord(r) !== "BUY") r.user_plan = "BUY";
      if (w != null) r.planned_share_pct = +w;
    });
    Object.keys(ov.trim || {}).forEach(function (t) { var r = row(t), w = ov.trim[t]; r.user_plan = "BALANCE"; if (w != null) r.planned_share_pct = +w; });
    (ov.selling || []).forEach(function (t) { row(t).user_plan = "SELL"; });
    return snap;
  }

  // сделки + срезы по лимиту (со знаком минус); порядок ключей — сначала tr, затем ltr (ЗЕРКАЛО _combine)
  function combine(tr, ltr) {
    var out = {};
    Object.keys(tr).forEach(function (t) { out[t] = tr[t] - (ltr[t] || 0); });
    Object.keys(ltr).forEach(function (t) { if (!(t in out)) out[t] = -ltr[t]; });
    return out;
  }

  // Один проход правила §2 (ЗЕРКАЛО plan_book_pass): 1 «продать» (и «привести к плану» при плане 0); 2 кандидаты; 3 деньги
  // (срезы ≤ X + max(0, N − C)); 4 лимит на докупку; 5 лоты и мелочь; 6 второй проход денег; 7–8 круг до неподвижности:
  // срез по лимиту заново, лимит последним, мелочь, пол класса; «ждёт» по видам
  function planBookPass(snapshot, gi, conds, o) {
    var ov = o.overrides || {};
    var pb = planBookBase(snapshot, o.planFunds, o.corridorPct);
    var P = pb.P, base = pb.base, cRub = pb.c_rub;
    var asOf = dstr(snapshot.as_of_date || "").slice(0, 10), day = String(o.today || asOf).slice(0, 10);
    var bk = stockBook(snapshot, o.marks, day), cur = bk.cur, lot = bk.lot, done = bk.done;
    var fi = fundInputs(snapshot, o.planFunds, o.fund, o.quotes, day);   // фонды класса «Акции» (вторая очередь)
    var book = sumVals(cur), pt = ((snapshot.ref_actual || {}).per_ticker) || {};
    var word = {}, wordShown = {}, plan = {}, tgt = {}, shares = {}, sell0 = {};
    Object.keys(cur).forEach(function (t) {
      wordShown[t] = planWord(pt[t] || {});
      plan[t] = (pt[t] || {}).planned_share_pct != null ? pt[t].planned_share_pct : null;
      if (wordShown[t] === "BALANCE" && isNum(plan[t]) && +plan[t] === 0) sell0[t] = true;   // план 0 — «продать» (А3)
      word[t] = sell0[t] ? "SELL" : wordShown[t];
      tgt[t] = word[t] === "SELL" ? 0 : (plan[t] || 0) / 100 * P;
      shares[t] = P > 0 ? cur[t] / P * 100 : (cur[t] > 0 ? Infinity : 0);   // план 0 — выход из класса: всё выше плана
    });
    var ptF = pt;
    if (Object.keys(sell0).length) {
      ptF = {};
      Object.keys(pt).forEach(function (t) { ptF[t] = sell0[t] ? Object.assign({}, pt[t], { user_plan: "SELL" }) : pt[t]; });
    }
    var G = gateContext(snapshot, gi, conds, day, o.aiMode, true);
    G.liquidity = liquidityReasons(activeStockHoldings(snapshot), o.liquidity);
    var fl = autoCycleFlags(bk.hold, ptF, G, o.corridorPct, shares), openW = fl.open, trimW = fl.trim, notes = fl.notes;
    var sumR = issuerSumBreaches(bk.hold, o.issuerLimits, o.limits ? o.limits.issuer_groups : null);
    var warnings = bk.warnings.slice(), noprice = bk.noprice;
    Object.keys(ov.open || {}).forEach(function (t) {
      if (!(t in cur) || word[t] === "SELL" || noprice[t]) return;
      if (sumR[t]) { warnings.push("open_override_blocked_by_concentration:" + t); return; }
      if (notes[t]) { if (notes[t].category === "blocked") warnings.push("manual_unblock:" + t); delete notes[t]; }
      if (plan[t] != null) openW[t] = +plan[t];
    });
    (ov.blocked || []).forEach(function (t) {
      if ((t in cur) && (t in openW)) { delete openW[t]; notes[t] = { category: "blocked", reason: "manual:--blocked", unblock_by: null }; }
    });
    Object.keys(noprice).sort().forEach(function (t) {   // нет цены или лота (Б9): ни докупки, ни среза — лот не посчитать
      var code = noprice[t];
      delete openW[t]; delete trimW[t];
      var n = notes[t];
      if (n && n.category === "blocked") {
        if (String(n.reason || "").split("; ").indexOf(code) < 0) n.reason = (n.reason ? n.reason + "; " : "") + code;
      } else notes[t] = { category: "blocked", reason: code, unblock_by: code === "no_lot" ? NO_LOT_UNBLOCK : NO_PRICE_UNBLOCK };
    });
    var L = issuerLimitFns(o.limits, day), mt = {};
    Object.keys(cur).forEach(function (t) { mt[t] = minTrade(lot[t], cRub); });

    var trade = {};                                                                                         // 1
    Object.keys(trimW).forEach(function (t) { if (word[t] === "SELL" && !(t in done) && cur[t] > 0) trade[t] = -cur[t]; });
    var sales = -sumVals(trade), bookAs = book - sales;
    var need = {}, over = {};                                                                               // 2
    Object.keys(openW).forEach(function (t) { if (!(t in done) && !sumR[t] && tgt[t] - cur[t] > Math.max(cRub, lot[t])) need[t] = tgt[t] - cur[t]; });
    Object.keys(trimW).forEach(function (t) { if (word[t] !== "SELL" && !(t in done) && cur[t] - tgt[t] > Math.max(cRub, lot[t])) over[t] = cur[t] - tgt[t]; });
    var rows0, estimate;                                                                                    // 3
    if (o.classRows) {
      rows0 = o.classRows.map(function (r) { var x = Object.assign({}, r); if (x.name === "Акции") x.actual_rub = book + fi.f_all; return x; });
      estimate = false;
    } else { var pc = planClassRows(snapshot, book + fi.f_all, pb.share, pb.excluded); rows0 = pc.rows; estimate = pc.estimate; }
    var doneSum = sumVals(done);
    var rows = rows0.map(function (r) {
      var x = Object.assign({}, r);
      if (x.name === "Акции") x.actual_rub = bookAs + fi.f_all;   // фонды класса «Акции» — часть класса (оба режима)
      if (x.name === "Кеш") x.actual_rub += sales - doneSum - fi.done_sum;
      return x;
    });
    var cs = cashSplitByClass(rows, base, o.corridorPct), C = cs.share["Акции"] || 0, Fc = 0;
    // режим «фонд»: рубли фондов списка — деньги акций, но не больше места до плана класса (C' = C + Fc)
    if (fi.mode === "fund") { Fc = Math.min(fi.f, Math.max(0, P - bookAs - fi.other - C)); C += Fc; }
    var card = cashSplitByClass(rows0, base, o.corridorPct).share["Акции"] || 0;
    var N = sumVals(need), T = sumVals(over), X = Math.max(0, bookAs - P);
    var t_ = Math.min(T, X + Math.max(0, N - C));   // срез перевеса — только сверх плана класса или на докупки сверх кеша (А3)
    var b_ = Math.min(N, C + t_, Math.max(0, P - bookAs) + t_);
    t_ = Math.min(t_, b_ + X);
    var k = N > EPS ? b_ / N : 1, kt = T > EPS ? t_ / T : 1;
    var buy = {};
    Object.keys(need).forEach(function (t) { buy[t] = need[t] * k; });
    Object.keys(over).forEach(function (t) { trade[t] = -over[t] * kt; });
    var cut = L ? limitBuyRoom(cur, trade, buy, bookAs - t_, L) : {};                                      // 4
    Object.keys(buy).forEach(function (t) { var q = Math.floor(buy[t] / lot[t] + 1e-9) * lot[t]; if (q > 0) trade[t] = q; });   // 5
    Object.keys(over).forEach(function (t) { if ((trade[t] || 0) < 0) trade[t] = -Math.min(Math.ceil(-trade[t] / lot[t] - 1e-9) * lot[t], cur[t]); });
    var small = {};                                       // мелочь (А5): докупки и обычные срезы меньше минимальной сделки
    Object.keys(need).concat(Object.keys(over)).forEach(function (t) {
      var a = Math.abs(trade[t] || 0);
      if (a > 0 && a < mt[t] - EPS) { small[t] = true; delete trade[t]; }
    });
    // 6: остаток денег — b с поправкой на фактические срезы после лотов и мелочи (ЗЕРКАЛО шага 6 plan_book_pass)
    var vs0 = 0;
    Object.keys(over).forEach(function (t) { if ((trade[t] || 0) < 0) vs0 += -trade[t]; });
    // как Python: сначала сумма докупок, затем вычитание одной суммой (порядок сложения — один на обе копии)
    var bought = 0;
    Object.keys(need).forEach(function (t) { bought += (trade[t] || 0); });
    var left = Math.max(0, b_ + vs0 - t_) - bought;
    Object.keys(need).sort(function (a, b) { return (need[b] - (trade[b] || 0)) - (need[a] - (trade[a] || 0)); }).forEach(function (t) {
      var n = Math.floor(Math.max(0, Math.min(left, need[t] - (trade[t] || 0))) / lot[t] + 1e-9);   // допуск 1e-9 лота — как шаг 5
      if (n > 0 && !cut[t] && (trade[t] || 0) + n * lot[t] >= mt[t] - EPS) { trade[t] = (trade[t] || 0) + n * lot[t]; left -= n * lot[t]; delete small[t]; }
    });
    // круг шагов 7–8 (ЗЕРКАЛО one_round): срез по лимиту заново → лимит последним → потолок → мелочь → пол класса → мелочь
    function oneRound(tr, ltr, ct, sm) {
      var oldTr = JSON.stringify(tr), oldL = JSON.stringify(ltr);
      Object.keys(ltr).forEach(function (t) { delete ltr[t]; });
      if (L) {
        var nl = limitTrims(cur, tr, word, lot, L, P);
        Object.keys(nl).forEach(function (t) { ltr[t] = nl[t]; });
        var tot = combine(tr, ltr);
        limitLast(cur, tot, lot, ct, L);
        Object.keys(tot).forEach(function (t) { if ((tr[t] || 0) > 0) tr[t] = tot[t]; });
      }
      // потолок: докупки ≤ C + срезы + лоты срезов и ≤ план класса − книга + срезы, той же долей вниз до лота (ЗЕРКАЛО one_round)
      var vs = 0, bs0 = 0, slack = 0;
      Object.keys(over).forEach(function (t) { if ((tr[t] || 0) < 0) { vs += -tr[t]; slack += lot[t]; } });
      Object.keys(ltr).forEach(function (t) { vs += ltr[t]; });
      var cap = Math.min(C + vs + slack, Math.max(0, P - bookAs) + vs);
      Object.keys(tr).forEach(function (t) { if (tr[t] > 0) bs0 += tr[t]; });
      if (bs0 > cap + EPS) Object.keys(need).forEach(function (t) {
        if ((tr[t] || 0) > 0) tr[t] = Math.floor(tr[t] * cap / bs0 / lot[t] + 1e-9) * lot[t];
      });
      Object.keys(need).forEach(function (t) { var v = tr[t] || 0; if (v > 0 && v < mt[t] - EPS) { sm[t] = true; tr[t] = 0; } });
      var vt = 0, bs = 0, lotTr = 0;
      Object.keys(over).forEach(function (t) { if ((tr[t] || 0) < 0) { vt += -tr[t]; lotTr += Math.max(lot[t], mt[t]); } });   // допуск — лоты и мелочь срезов
      Object.keys(tr).forEach(function (t) { if (tr[t] > 0) bs += tr[t]; });
      var allow = X + Math.max(0, bs - C);
      if (vt > allow + lotTr + EPS) {
        var prev = {}, nw = {};
        Object.keys(over).forEach(function (t) { if ((tr[t] || 0) < 0) prev[t] = -tr[t]; });
        Object.keys(prev).forEach(function (t) {
          nw[t] = Math.min(Math.ceil(prev[t] * allow / vt / lot[t] - 1e-9) * lot[t], prev[t]);
          if (nw[t] < mt[t] - EPS) nw[t] = 0;
        });
        // мелочь снята — срезов меньше нужного: недостающее — лотами у самых крупных срезов (ЗЕРКАЛО one_round)
        Object.keys(prev).sort(function (a, b) { return (prev[b] - prev[a]) || (a < b ? -1 : a > b ? 1 : 0); }).some(function (t) {
          var short = Math.min(allow, vt) - sumVals(nw);
          if (short <= EPS) return true;
          var v = Math.max(nw[t] + Math.ceil(short / lot[t] - 1e-9) * lot[t], Math.ceil(mt[t] / lot[t] - 1e-9) * lot[t]);
          nw[t] = Math.min(v, prev[t]);
          return false;
        });
        Object.keys(nw).forEach(function (t) { tr[t] = -nw[t]; });
      }
      Object.keys(over).forEach(function (t) { var v = -(tr[t] || 0); if (v > 0 && v < mt[t] - EPS) { sm[t] = true; tr[t] = 0; } });
      Object.keys(tr).forEach(function (t) { if (tr[t] === 0) delete tr[t]; });
      return JSON.stringify(tr) !== oldTr || JSON.stringify(ltr) !== oldL;
    }
    var ltr = {}, unsettled = false, rnd, settled = false;                                                   // 7, 8
    for (rnd = 0; rnd < LIMIT_FLOOR_ROUNDS; rnd++) if (!oneRound(trade, ltr, cut, small)) { settled = true; break; }
    if (!settled) unsettled = oneRound(Object.assign({}, trade), Object.assign({}, ltr), Object.assign({}, cut), Object.assign({}, small));
    if (unsettled && L) {   // докупки групп выше лимита снимаются целиком, затем ещё один круг (ЗЕРКАЛО plan_book_pass)
      var tot0 = combine(trade, ltr), bk0 = book + sumVals(tot0);
      groupsOf(Object.keys(trade).filter(function (t) { return trade[t] > 0; }), L).forEach(function (g) {
        var ms = members(cur, L, g), lg = L.lim(g), gv = 0;
        ms.forEach(function (m) { gv += cur[m] + (tot0[m] || 0); });
        if (lg < 1 && gv > lg * bk0 + EPS) ms.forEach(function (m) { if ((trade[m] || 0) > 0) { cut[m] = (cut[m] || 0) + trade[m]; delete trade[m]; } });
      });
      oneRound(trade, ltr, cut, small);
    }
    var total = combine(trade, ltr);
    trade = {};
    Object.keys(total).sort().forEach(function (t) { if (Math.abs(total[t]) > DIRECTION_EPS) trade[t] = total[t]; });
    var after = {}, A = 0;
    Object.keys(cur).forEach(function (t) { after[t] = cur[t] + (trade[t] || 0); A += after[t]; });
    var above = {}, aboveBase = "book";
    if (L) { var la = limitsAbove(cur, trade, lot, L, P); above = la.above; aboveBase = la.base; }

    var last = latestDecisions(gi), gap = {}, why = {}, wait = {}, overWhy = {}, overWord = {}, wordList = [], fundNv = 0;
    GAP_KINDS.concat(["over", "over_100"]).forEach(function (x) { gap[x] = 0; });
    Object.keys(cur).forEach(function (t) {
      var w = tgt[t] - after[t];
      if (plan[t] == null && word[t] !== "SELL") { if (after[t] > DIRECTION_EPS) gap.over += after[t]; return; }
      if (w < 0) {   // остаток < 0,5 ₽ — без пометки
        gap.over += -w;
        if (w < -DIRECTION_EPS) {
          why[t] = "over"; wait[t] = w;
          if ((t in over) && -w > lot[t] + DIRECTION_EPS) overWhy[t] = (small[t] && !(t in trade)) ? "small" : "class_below_plan";
          else if ((word[t] === "KEEP" || word[t] === "BUY") && plan[t] != null && cur[t] - tgt[t] > cRub) { overWhy[t] = "word"; overWord[t] = -w; }
        }
        return;
      }
      if (w <= DIRECTION_EPS) { gap.corridor += w; return; }
      var n = notes[t] || {}, codes = String(n.reason || "").split("; ").filter(function (c) { return c; }), r;
      if (t in done) r = "marked";   // отмечено «сделал / заявка» после снапшота — до нового снапшота не торгуется
      else if ((t in ltr) || (cut[t] || 0) > DIRECTION_EPS || ((t in above) && !(t in need))) r = "limit";
      else if (t in need) {
        if (small[t] && (trade[t] || 0) <= 0) r = "small";
        else r = (w < lot[t] + DIRECTION_EPS || k >= 1 - EPS) ? "lots" : (C < Math.max(0, P - bookAs) - EPS ? "unfunded" : "class_on_plan");
      }
      else if (sumR[t]) r = waitLabel([sumR[t]], last[t]);
      else if (n.category === "blocked" || (codes.length && !startsAny(codes[0], ["user_plan", "below_hysteresis"]))) {
        r = waitLabel(codes, last[t]);
        if (r === "no_view" && (word[t] === "BALANCE" || word[t] === "BUY")) fundNv += w;
      } else if ((word[t] === "KEEP" || word[t] === "SELL") && w > Math.max(cRub, lot[t])) { r = "word"; wordList.push(t); }
      else r = "corridor";
      gap[r] += w; why[t] = r; wait[t] = w;
    });
    var openDoubt = [];
    Object.keys(trade).forEach(function (t) {
      var d = last[t];
      if (trade[t] > 0 && d && d.memo_id && !(((d.axes || {}).state == null) || (d.axes || {}).state === "ok")) openDoubt.push(t);
    });
    var sw = 0;
    Object.keys(cur).forEach(function (t) { if (word[t] !== "SELL") sw += (pt[t] || {}).planned_share_pct || 0; });
    var unalloc = (1 - sw / 100) * P;
    if (unalloc < 0) gap.over_100 = -unalloc;
    if (sw > 100 + EPS) warnings.push("plan_sum_over_100");
    var several = unsettled || (!!L && groupsAtLimit(cur, after, L) >= 2);
    var leftOut = b_;
    Object.keys(need).forEach(function (t) { leftOut -= Math.max(0, trade[t] || 0); });
    return { P: P, base: base, nav: pb.nav, share: pb.share, c_rub: cRub, corridorPct: o.corridorPct, class_fact_rub: pb.class_fact_rub,
             book: book, book_as: bookAs, A: A, C: C, card: card, cash_rows: rows0, cash_split: cs, estimate: estimate, k: k, kt: kt,
             N: N, T: T, X: X, sales: sales, need: need, over: over, trade: trade, after: after, tgt: tgt, cur: cur, plan: plan,
             word: word, word_shown: wordShown, lot: lot, by: bk.by, notes: notes, sumR: sumR, G: G, gap: gap, why: why,
             wait: wait, over_why: overWhy, over_word: overWord, unalloc: unalloc, fund_target: fundNv + Math.max(0, unalloc),
             above: above, above_base: aboveBase, limtrim: ltr, cut: cut, small: small, mt: mt, noprice: noprice,
             several: several, open_doubt: openDoubt, word_list: wordList, trial: wordList.slice(), done: done, marks: bk.marks,
             warnings: warnings, left: leftOut, fund_in: fi, Fc: Fc };
  }

  function withCandidates(snapshot, cands) {
    if (!cands.length) return snapshot;
    var ptc = Object.assign({}, ((snapshot.ref_actual || {}).per_ticker) || {});
    cands.forEach(function (c) { ptc[c.ticker] = Object.assign({}, ptc[c.ticker], { real_share_pct: 0 }); });
    return Object.assign({}, snapshot, { holdings: (snapshot.holdings || []).concat(cands), ref_actual: Object.assign({}, snapshot.ref_actual, { per_ticker: ptc }) });
  }

  // «Сейчас» от плана акций (ЗЕРКАЛО run_auto) → поля plan-book-spec.md §4.1. opts: corridorPct, limits (по умолчанию
  // CONC_LIMITS; null — без лимитов), quotes, refPrices, today, aiMode, issuerLimits, liquidity, planFunds (или
  // fundClasses = plan.funds), marks {тикер: status_mark}, overrides {open, trim, selling, blocked}, classRows
  function runAuto(snapshot, gateInputs, conditions, opts) {
    opts = opts || {};
    var o = {
      corridorPct: opts.corridorPct != null ? +opts.corridorPct : DEFAULT_CORRIDOR_PCT,
      limits: opts.limits === undefined ? CONC_LIMITS : opts.limits,
      today: opts.today, aiMode: opts.aiMode, issuerLimits: opts.issuerLimits, liquidity: opts.liquidity,
      planFunds: opts.planFunds || opts.fundClasses || null, marks: opts.marks || null, overrides: opts.overrides || null,
      classRows: opts.classRows || null, fund: opts.fund || null, quotes: opts.quotes || null
    };
    var cands = firstBuyCandidates(snapshot, opts.quotes, opts.refPrices), candBy = {};
    cands.forEach(function (c) { candBy[c.ticker] = c; });
    var snap = applyOverrides(withCandidates(snapshot, cands), o.overrides);
    var R = planBookPass(snap, gateInputs, conditions, o), wb = null, R2 = null;
    if (R.trial.length) {
      var s2 = JSON.parse(JSON.stringify(snap));
      R.trial.forEach(function (t) { s2.ref_actual.per_ticker[t].user_plan = "BALANCE"; });   // проба со словом «привести к плану» (А1)
      R2 = planBookPass(s2, gateInputs, conditions, o);
      wb = {};
      R.trial.forEach(function (t) { wb[t] = R2.trade[t] || 0; });
    }
    return autoResult(snap, R, wb || {}, candBy, o.overrides ? "manual" : "auto", R2 ? R2.trade : null);
  }

  // Плитка кеша (ЗЕРКАЛО cash_tile, §3.4, Б7; 2.1.0 — с фондом): кеш сейчас = буфер + уйдёт на докупки «Сейчас» + сделка фонда +
  // другим классам + ждёт акций кешем + свободно; свободно < 0 — overflow. «Ждёт акций» (stock_wait_rub) — деньги акций, не
  // потраченные «Сейчас» (в режиме «фонд» — кеш и фонд): по очереди до сумм «ждёт» (сомнение / слово / не распределено по
  // бумагам), прочее — остаток; из них в фонде после «Сейчас» — min(фонды списка после сделки, ждёт), кешем — остальное.
  // Без fund (fp = null) — числа до прохода фонда (вход fundPass); без кешa — {}
  function cashTile(R, buy, sell, fp) {
    var kesh = null;
    R.cash_rows.forEach(function (r) { if (!kesh && r.name === "Кеш") kesh = r; });
    if (!kesh) return null;
    var cashNow = kesh.actual_rub - sumVals(R.done) - R.fund_in.done_sum, buffer = kesh.plan_pct / 100 * R.base, net = buy - sell, other = 0;
    Object.keys(R.cash_split.share).forEach(function (n) { if (n !== "Акции") other += R.cash_split.share[n]; });
    var stock = Math.max(0, R.C + (sell - R.sales) - buy), g = R.gap, rst = stock;
    // по очереди до сумм «ждёт» (ЗЕРКАЛО cash_tile): хватает кеша — те же числа, что в сгибе «ждёт»
    var d = Math.min(Math.max(0, g.doubt), rst); rst -= d;
    var w = Math.min(Math.max(0, g.word), rst); rst -= w;
    var fu = Math.min(Math.max(0, R.fund_target), rst);
    var short = Math.max(0, Math.max(0, g.doubt) + Math.max(0, g.word) + Math.max(0, R.fund_target) - stock);
    var ft = fp ? fp.trade : 0, inFund = R.fund_in.mode === "fund" ? Math.max(0, Math.min(R.fund_in.f + ft, stock)) : 0;
    var waitCash = stock - inFund;
    var rest = cashNow - buffer - net - ft - other - waitCash;
    return { cash_now_rub: cashNow, now_net_rub: net, other_classes_rub: other, stock_wait_rub: stock,
             stock_wait_doubt_rub: d, stock_wait_word_rub: w, stock_wait_fund_rub: fu,
             stock_wait_other_rub: stock - (d + w + fu), stock_wait_short_rub: short,
             stock_wait_cash_rub: waitCash, stock_wait_in_fund_rub: inFund, fund_net_rub: ft,
             free_left_rub: Math.max(0, rest), overflow_rub: Math.max(0, -rest) };
  }

  // обе стороны пробного прохода (ЗЕРКАЛО _trial_sides): прирост покупок S, прирост продаж T, бумаги со сделкой в пробе
  function trialSides(now, trial) {
    var buy = 0, sell = 0, out = {};
    if (!trial) return { buy: 0, sell: 0, rows: out };
    var keys = {};
    Object.keys(now).concat(Object.keys(trial)).forEach(function (t) { keys[t] = true; });
    Object.keys(keys).sort().forEach(function (t) {
      var a = now[t] || 0, b = trial[t] || 0;
      if (!(Math.abs(a - b) > DIRECTION_EPS)) return;
      buy += Math.max(0, Math.max(0, b) - Math.max(0, a));
      sell += Math.max(0, Math.max(0, -b) - Math.max(0, -a));
      out[t] = b;
    });
    return { buy: buy, sell: sell, rows: out };
  }

  function autoResult(snap, R, wb, candBy, mode, trial) {
    var pt = ((snap.ref_actual || {}).per_ticker) || {}, G = R.G, rows = [];
    Object.keys(R.cur).forEach(function (t) {
      var row = pt[t] || {}, h = R.by[t] || null, tr = R.trade[t] != null ? R.trade[t] : null, n = R.notes[t] || {}, cat;
      if ((t in R.need) || (tr || 0) > 0) cat = "open";
      else if ((tr || 0) < 0 || (t in R.over)) cat = "rebalancing";
      else if (n.category === "blocked" || R.sumR[t]) cat = "blocked";
      else cat = "dormant";
      var closed = [], stop = null;
      if (h) { stop = autoStopCondition(t, G); closed = mergeStopReason(blockingReasons(h, row, G), stop); }
      if (R.sumR[t]) closed.push(R.sumR[t]);
      if (String(n.reason || "").indexOf("no_reversal:") === 0 && n.category === "blocked") closed.push(n.reason);
      if (R.noprice[t] && closed.indexOf(R.noprice[t]) < 0) closed.push(R.noprice[t]);
      var reason = n.reason || (R.sumR[t] || null);
      var unblock = (t in R.notes) ? (n.unblock_by != null ? n.unblock_by : null) : null;
      if (unblock == null && R.sumR[t]) unblock = SUM_UNBLOCK;
      else if (unblock == null && closed.length && h) unblock = (closed.length === 1 && closed[0] === "no_price") ? NO_PRICE_UNBLOCK
        : (closed.length === 1 && closed[0] === "no_lot") ? NO_LOT_UNBLOCK : unblockBy(h, row, G, stop);
      var lotRub = R.lot[t] || 0, cand = candBy[t] || null;
      var lotKnown = !!h && h.lot_size != null && !(cand && !cand.lot_known);
      var lots = null;                                   // лот неизвестен — только сумма; срез (и «продать всё») — вверх
      if (tr && lotRub > 0 && lotKnown) lots = tr < 0 ? Math.ceil(-tr / lotRub - 1e-9) : Math.floor(tr / lotRub + 1e-9);
      var direction = (tr || 0) > 0 ? "buy" : (tr || 0) < 0 ? "trim" : ((cat === "open" || cat === "rebalancing") ? "hold" : null);
      var planRub = (R.plan[t] != null || R.word[t] === "SELL") ? R.tgt[t] : null;
      var w = (t in R.wait) ? R.wait[t] : null;
      rows.push({
        ticker: t, category: cat,
        real_pct: row.real_share_pct != null ? row.real_share_pct : null, plan_pct: R.plan[t], user_plan: R.word_shown[t],
        current_rub: r2(R.cur[t]), target_rub: (cat === "open" || cat === "rebalancing") ? r2(planRub) : null,
        delta_rub: r2(tr), direction: direction, lots: lots,
        lot_size: h && h.lot_size != null ? h.lot_size : null, price: h && h.current_price != null ? h.current_price : null,
        trade_rub: tr ? r2(Math.abs(tr)) : null,
        reason: reason, unblock_by: unblock == null ? null : String(dstr(unblock)),
        frozen: closed.length > 0, frozen_reason: closed.length ? closed.join("; ") : null,
        first_buy: !!cand, price_source: cand ? cand.price_source : null, lot_known: cand ? cand.lot_known : null,
        no_reversal: n.no_reversal || null,
        fact_pct: R.P > 0 ? r4(R.cur[t] / R.P * 100) : null,
        plan_rub: r2(planRub), need_rub: planRub != null ? r2(R.tgt[t] - R.cur[t]) : null,
        wait_rub: r2(w), wait_why: R.why[t] || null, over_why: R.over_why[t] || null,
        out_of_corridor: planRub != null && Math.abs(R.tgt[t] - R.cur[t]) > Math.max(R.c_rub, R.lot[t] || 0),   // признак таблицы «Доли и цели»
        over_word_rub: (t in R.over_word) ? r2(R.over_word[t]) : null,
        open_doubt: R.open_doubt.indexOf(t) >= 0,
        word_trade_rub: (t in wb) ? r2(wb[t]) : null,
        above_limit_pct: (t in R.above) ? r4(R.above[t]) : null,
        limit_trim_rub: (t in R.limtrim) ? r2(R.limtrim[t]) : null,
        status_mark: R.marks[t] || null
      });
    });
    rows.sort(function (a, b) { return a.ticker < b.ticker ? -1 : a.ticker > b.ticker ? 1 : 0; });
    var buy = 0, sell = 0;
    Object.keys(R.trade).forEach(function (t) { if (R.trade[t] > 0) buy += R.trade[t]; else sell -= R.trade[t]; });
    var gap = {};
    Object.keys(R.gap).forEach(function (x) { gap[x] = r2(R.gap[x]); });
    gap.unalloc = r2(Math.max(0, R.unalloc));
    gap.total = r2(R.P - R.A);
    var kesh = null;
    R.cash_rows.forEach(function (r) { if (!kesh && r.name === "Кеш") kesh = r; });
    var warnings = R.warnings.slice();
    if (R.share === 0) warnings.unshift(CLASS_PLAN_ZERO);
    if (R.estimate) warnings.push("cash_estimate");
    if (Object.keys(R.done).length || Object.keys(R.fund_in.done).length) warnings.push("done_after_snapshot");
    if (R.several) warnings.push("limits_several");
    R.fund_in.warnings.forEach(function (x) { warnings.push(x); });
    var overSum = 0, ts = trialSides(R.trade, trial), trialRows = {};
    Object.keys(ts.rows).forEach(function (t) { trialRows[t] = r2(ts.rows[t]); });
    Object.keys(R.over_word).forEach(function (t) { overSum += R.over_word[t]; });
    var tile0 = cashTile(R, buy, sell, null);
    var fp = fundPass(R, tile0 ? tile0.stock_wait_rub : 0, tile0 ? tile0.stock_wait_fund_rub : 0);
    var tileRaw = cashTile(R, buy, sell, fp), tile = {};
    if (tileRaw) Object.keys(tileRaw).forEach(function (k) { tile[k] = r2(tileRaw[k]); });
    var fi = R.fund_in, withFunds = R.A + fi.f_all + fp.trade, short = R.P - withFunds, sel = fi.ticker, selTr = null, fBuy = 0, fSell = 0;
    fp.trades.forEach(function (x) { if (x.rub > 0) fBuy += x.rub; else fSell -= x.rub; });
    fp.trades.forEach(function (x) { if (x.ticker === sel) selTr = x; });
    var heldBy = {}, fmarks = {};
    Object.keys(fi.held).sort().forEach(function (t) { heldBy[t] = r2(fi.held[t]); });
    Object.keys(fi.marks).sort().forEach(function (t) { fmarks[t] = fi.marks[t]; });
    var above = {}, trims = {};
    Object.keys(R.above).sort().forEach(function (t) { above[t] = r4(R.above[t]); });
    Object.keys(R.limtrim).sort().forEach(function (t) { trims[t] = r2(R.limtrim[t]); });
    return {
      mode: mode, as_of: dstr(snap.as_of_date), engine_version: ENGINE_VERSION, corridor_pct: R.corridorPct,
      nav_excl_iis: R.nav, base_rub_portfolio: r2(R.base), class_plan_rub: r2(R.P), class_fact_rub: R.class_fact_rub,
      class_after_rub: r2(R.A), buy_rub: r2(buy), sell_rub: r2(sell),
      // с фондами класса «Акции» (2.1.0): факт класса = книга + фонды; купить / продать = акции + сделка фонда
      class_fact_with_funds_rub: r2(R.book + fi.f_all), buy_total_rub: r2(buy + fBuy), sell_total_rub: r2(sell + fSell),
      // класс после «Сейчас» с фондами класса «Акции»; недобор = P − он; вне коридора — недобор > corridor_pct % плана акций
      class_after_with_funds_rub: r2(withFunds), class_after_pct_base: R.base ? r4(withFunds / R.base * 100) : null,
      class_short_rub: r2(short), class_short_pct_plan: R.P > 0 ? r4(short / R.P * 100) : null,
      class_short_out: R.P > 0 && short / R.P * 100 > R.corridorPct,
      gap: gap,
      funding: Object.assign({ cash_fact_rub: kesh ? r2(kesh.actual_rub) : null, cash_plan_rub: kesh ? r2(kesh.plan_pct / 100 * R.base) : null,
                 free_rub: r2(R.cash_split.free), share_rub: r2(R.C), card_promise_rub: r2(R.card), sales_rub: r2(R.sales),
                 need_rub: r2(R.N), k: r4(R.k), kt: r4(R.kt), estimate: R.estimate, done_rub: r2(sumVals(R.done)) }, tile),
      limits: { above: above, trims: trims, several: R.several, base: R.above_base },
      fund: { target_rub: r2(R.fund_target), ticker: sel, ticker_source: fi.ticker_source, mode: fi.mode, held_rub: r2(fi.f), money_rub: r2(R.Fc),
              keep_rub: r2(fp.t_keep), buy_cap_rub: r2(fp.t_buy), must_sell_rub: r2(fp.must), trade_rub: r2(fp.trade),
              lots: selTr ? selTr.lots : null, price: (sel && (sel in fi.price)) ? fi.price[sel] : null,
              after_rub: r2(fi.f + fp.trade), why: fp.why, other_rub: r2(fi.other), why_over: fp.why_over,
              need_part_rub: r2(fp.need_part), over_part_rub: r2(fp.over_part),
              trades: fp.trades.map(function (x) { return { ticker: x.ticker, rub: r2(x.rub), lots: x.lots, price: x.price }; }),
              held_by: heldBy, marks: fmarks },
      word_blocks: { n: Object.keys(wb).length, buy_rub: r2(ts.buy), sell_rub: r2(ts.sell), trial: trialRows, wait_word_rub: r2(R.gap.word),
                     over_n: Object.keys(R.over_word).length, over_rub: r2(overSum) },
      warnings: warnings,
      rows: rows
    };
  }

  // Живые цены поверх снапшота (quotes@1, tools/design-reference/live-prices-plan.md §2.2–§2.3).
  // ЗЕРКАЛО gate_aware_sizing.py::apply_quotes — меняешь правило здесь, меняй там. Чистая
  // функция: возвращает копию. opts.noShares — только для самопроверки теста (доли не
  // пересчитываются): тест доказывает, что умеет падать.
  function r4(x) { return Math.round(x * 10000) / 10000; }
  // Облигации (quotes@1 с досок TQOB/TQCB): цена — % номинала, значит value_rub = qty × (цена/100 × номинал × курс + НКД),
  // курс = 1 для рублёвого номинала, иначе курс ЦБ из quotes.fx (валюта номинала = face_unit котировки); НКД — в рублях
  // (валюта торгов SUR). Живую цену получает облигация с оценкой снапшота по MOEX, не заблокированная. Нет в котировках,
  // нет курса ЦБ для валюты номинала или НКД не в рублях (currency_id) → live_quotes.missing_bonds, а не missing: метка
  // «N бумаг по цене снапшота» говорит про акции и фонды. Ключ поиска — SECID, иначе ISIN (тикер облигации в holdings
  // часто ISIN, у ISS ключ — SECID).
  var RUB_FACE = { RUB: 1, SUR: 1 };
  // ячейка «валюта × класс» позиции — правило загрузчика (ЗЕРКАЛО _q_cell): акция — (валюта, «Акция»); облигация — корзина
  // USD/EUR/CNY → своя валюта, ОФЗ/КОРП → RUB, иначе валюта номинала; фонд — plan.funds[T], нет записи — (валюта|RUB, null)
  var CLASS_CANON = { "кеш": "Кеш", "кэш": "Кеш", "акция": "Акция", "акции": "Акция", "облигация": "Облигация",
                      "облигации": "Облигация", "золото": "Золото", "другое": "Другое" };
  function qCur(v) { var c = String(v || "RUB").trim().toUpperCase(); return c === "SUR" || c === "RUR" ? "RUB" : c; }
  function qCell(h, fundClasses) {
    if (h.asset_type === "stock") return [qCur(h.currency), "Акция"];
    if (h.asset_type === "bond") {
      var b = String(h.plan_bucket || "").trim().toUpperCase();
      if (b === "USD" || b === "EUR" || b === "CNY") return [b, "Облигация"];
      if (b === "ОФЗ" || b === "КОРП") return ["RUB", "Облигация"];
      return [qCur(h.nominal_currency || h.currency), "Облигация"];
    }
    var spec = fundClasses && fundClasses[h.ticker];
    if (!spec || typeof spec !== "object") spec = {};
    var cls = CLASS_CANON[String(spec["class"] || "").trim().toLowerCase()] || null;
    var cur = spec.currency ? qCur(spec.currency) : "";
    return cls && cur ? [cur, cls] : [cur || "RUB", null];
  }
  // сдвиг факта классов и ячеек матрицы на Δ стоимости, доли — от живого NAV (ЗЕРКАЛО _shift_class_rows)
  function shiftClassRows(bs, cells, nav) {
    function bump(row, d) {
      row.actual_rub = r2((isNum(row.actual_rub) ? row.actual_rub : 0) + d);
      row.actual_pct = nav ? r4(row.actual_rub / nav * 100) : null;
      if (isNum(row.target_pct)) {
        row.target_rub = r2(row.target_pct / 100 * nav);
        row.delta_pp = row.actual_pct != null ? r4(row.target_pct - row.actual_pct) : null;
        row.delta_rub = r2(row.target_rub - row.actual_rub);
      }
    }
    function blank(extra) {
      var r = { target_pct: null, target_rub: null, actual_rub: 0, actual_pct: null, delta_pp: null, delta_rub: null };
      Object.keys(extra).forEach(function (k) { r[k] = extra[k]; });
      return r;
    }
    var byClass = {}, keys = Object.keys(cells);
    keys.forEach(function (k) {
      var cls = cells[k].cls, name = cls === "Акция" ? "Акции" : cls, nk = name == null ? "\u0000" : name;
      byClass[nk] = (byClass[nk] || 0) + cells[k].d;
    });
    var rows = bs.class_plan_vs_fact;
    if (Array.isArray(rows) && rows.length) {
      var seen = {};
      rows.forEach(function (row) {
        if (!row || typeof row !== "object") return;
        var nk = row["class"] == null ? "\u0000" : row["class"];
        seen[nk] = true;
        bump(row, byClass[nk] || 0);
      });
      Object.keys(byClass).forEach(function (nk) {
        if (seen[nk] || !byClass[nk]) return;
        var row = blank({ "class": nk === "\u0000" ? null : nk });
        bump(row, byClass[nk]); rows.push(row);
      });
    }
    var mrows = bs.matrix_plan_vs_fact;
    if (Array.isArray(mrows) && mrows.length) {
      var seenM = {};
      mrows.forEach(function (row) {
        if (!row || typeof row !== "object") return;
        var k = String(row.currency || "") + "|" + (row["class"] == null ? "\u0000" : row["class"]);
        var d = !seenM[k] && cells[k] ? cells[k].d : 0;   // дубль ячейки — сдвиг один раз
        seenM[k] = true;
        bump(row, d);
      });
      keys.forEach(function (k) {
        if (seenM[k] || !cells[k].d) return;
        var row = blank({ currency: cells[k].cur, "class": cells[k].cls });
        bump(row, cells[k].d); mrows.push(row);
      });
    }
  }
  function bondItem(items, byIsin, h) {
    return (h.ticker && items[h.ticker]) || byIsin[h.isin || h.ticker] || null;
  }
  function applyQuotes(snapshot, quotes, opts) {
    opts = opts || {};
    var snap = JSON.parse(JSON.stringify(snapshot));
    var items = (quotes && quotes.items) || {};
    var byIsin = {};
    Object.keys(items).forEach(function (k) { var i = items[k]; if (i && i.isin) byIsin[i.isin] = i; });
    var fx = quotes && quotes.fx, usedFx = false;
    var applied = [], missing = [], appliedBonds = [], missingBonds = [], deltaMain = 0, deltaIis = 0;
    var cells = {};
    function cellAdd(h, d) {
      if (h.account !== "main" || !d) return;
      var c = qCell(h, opts.fundClasses), k = c[0] + "|" + (c[1] == null ? "\u0000" : c[1]);
      if (!cells[k]) cells[k] = { cur: c[0], cls: c[1], d: 0 };
      cells[k].d += d;
    }
    (snap.holdings || []).forEach(function (h) {
      if (h && h.asset_type === "bond") {
        if (h.current_price_source !== "moex_iss" || h.is_blocked || h.status === "blocked" || !h.qty) return;
        var bi = bondItem(items, byIsin, h);
        if (!bi || bi.price == null) { missingBonds.push(h.ticker); return; }
        if (bi.currency_id && !RUB_FACE[bi.currency_id]) { missingBonds.push(h.ticker); return; }
        var ccy = bi.face_unit || h.nominal_currency || "RUB", rate = 1;
        if (!RUB_FACE[ccy]) {
          rate = fx && fx[ccy] > 0 ? +fx[ccy] : 0;
          if (!(rate > 0)) { missingBonds.push(h.ticker); return; }
        }
        var face = bi.face_value != null ? bi.face_value : h.nominal;
        if (!(face > 0)) { missingBonds.push(h.ticker); return; }
        var acc = bi.accrued_int != null ? bi.accrued_int : (h.accrued_int || 0);
        var bold = +(h.value_rub || 0), bnv = r2(h.qty * (bi.price / 100 * face * rate + acc));
        h.current_price = bi.price;
        h.current_price_source = "moex_live";
        h.current_price_ts = bi.ts != null ? bi.ts : null;
        h.value_rub = bnv;
        h.accrued_int = acc;
        h.nominal = face;
        if (rate !== 1) usedFx = true;
        appliedBonds.push(h.ticker);
        cellAdd(h, bnv - bold);
        if (h.account === "main") deltaMain += bnv - bold; else deltaIis += bnv - bold;
        return;
      }
      if (!h || (h.asset_type !== "stock" && h.asset_type !== "fund")) return;
      if (h.current_price_source !== "moex_iss") return;
      var it = h.ticker ? items[h.ticker] : null;
      var price = it && it.price != null ? it.price : null;
      if (price == null || !h.qty) { missing.push(h.ticker); return; }
      var old = +(h.value_rub || 0), nv = r2(h.qty * price);
      h.current_price = price;
      h.current_price_source = "moex_live";
      h.current_price_ts = it.ts != null ? it.ts : null;
      h.value_rub = nv;
      if (h.lot_size == null && it.lot_size != null) h.lot_size = it.lot_size;
      applied.push(h.ticker);
      cellAdd(h, nv - old);
      if (h.account === "main") deltaMain += nv - old; else deltaIis += nv - old;
    });
    snap.live_quotes = { fetched_at: quotes && quotes.fetched_at != null ? quotes.fetched_at : null, stale: !!(quotes && quotes.stale), applied: applied, missing: missing, applied_bonds: appliedBonds, missing_bonds: missingBonds };
    if (usedFx && fx && fx.date) snap.live_quotes.fx_date = fx.date;

    var book = activeStockHoldings(snap), bookSum = 0;
    book.forEach(function (h) { bookSum += +(h.value_rub || 0); });
    var pt = (snap.ref_actual || {}).per_ticker || {};
    if (bookSum > 0 && !opts.noShares) book.forEach(function (h) {
      var row = pt[h.ticker];
      if (row && typeof row === "object" && "real_share_pct" in row) row.real_share_pct = r4(+(h.value_rub || 0) / bookSum * 100);
    });

    var bs = snap.balance_summary;
    if (bs && typeof bs === "object") {
      var shift = function (key, d) { if (isNum(bs[key])) bs[key] = r2(bs[key] + d); };
      var navOld = bs.total_current_rub_excl_iis;
      shift("total_current_rub_excl_iis", deltaMain);
      shift("total_current_rub", deltaMain);
      shift("total_current_rub_incl_iis", deltaMain + deltaIis);
      shift("iis_balance_rub", deltaIis);
      var nav = bs.total_current_rub_excl_iis;
      (bs.goals_matrix || []).forEach(function (row) {
        if (!row || row["Валюта"] !== "RUB" || row["Бумага"] !== "Акция" || !isNum(navOld)) return;
        var now = r2(bookSum);
        row["Сейчас"] = now;
        if (isNum(row["Доля план"])) row["Планы"] = r2(row["Доля план"] * nav);
        if (nav) row["Доля нынешняя"] = now / nav;
        if (isNum(row["Планы"])) row["Изменение"] = r2(row["Планы"] - now);
      });
      if (isNum(navOld) && isNum(nav) && (Object.keys(cells).length || deltaMain)) shiftClassRows(bs, cells, nav);
    }
    return snap;
  }

  // классы фондов сменились (план сайта загружен или правка funds.*) — факт классов и матрицы копии с живыми ценами
  // пересчитывается от строк исходного снапшота и Δ стоимости позиций основного счёта (по ключу тикер|ISIN|счёт), без
  // повторного applyQuotes: позиции копии не трогаются. Только вьюер; Python-зеркала нет (там класс фонда известен сразу).
  function reclassLive(base, live, fundClasses) {
    var bbs = base && base.balance_summary, lbs = live && live.balance_summary;
    if (!bbs || !lbs || !isNum(lbs.total_current_rub_excl_iis)) return live;
    var key = function (h) { return [h.ticker || "", h.isin || "", h.account || ""].join("|"); };
    var b = {}, l = {};
    (base.holdings || []).forEach(function (h) { if (h && h.account === "main") b[key(h)] = (b[key(h)] || 0) + (+(h.value_rub || 0)); });
    (live.holdings || []).forEach(function (h) {
      if (!h || h.account !== "main" || h.current_price_source !== "moex_live") return;
      var k = key(h);
      if (!l[k]) l[k] = { h: h, v: 0 };
      l[k].v += +(h.value_rub || 0);
    });
    var cells = {};
    Object.keys(l).forEach(function (k) {
      if (!(k in b)) return;
      var d = l[k].v - b[k];
      if (!d) return;
      var c = qCell(l[k].h, fundClasses), ck = c[0] + "|" + (c[1] == null ? "\u0000" : c[1]);
      if (!cells[ck]) cells[ck] = { cur: c[0], cls: c[1], d: 0 };
      cells[ck].d += d;
    });
    if (Array.isArray(bbs.class_plan_vs_fact)) lbs.class_plan_vs_fact = JSON.parse(JSON.stringify(bbs.class_plan_vs_fact));
    if (Array.isArray(bbs.matrix_plan_vs_fact)) lbs.matrix_plan_vs_fact = JSON.parse(JSON.stringify(bbs.matrix_plan_vs_fact));
    shiftClassRows(lbs, cells, lbs.total_current_rub_excl_iis);
    return live;
  }

  var api = { runAuto: runAuto, firstBuyCandidates: firstBuyCandidates, applyQuotes: applyQuotes, reclassLive: reclassLive, CONC_LIMITS: CONC_LIMITS,
              ENGINE_VERSION: ENGINE_VERSION, DEFAULT_CORRIDOR_PCT: DEFAULT_CORRIDOR_PCT, cashSplitByClass: cashSplitByClass,
              stockBook: stockBook, planBookBase: planBookBase, fundPass: fundPass, activeFund: activeFund, validDay: validDay, GAP_KINDS: GAP_KINDS.slice(),
              condHoldRank: condHoldRank, closingHoldRows: closingHoldRows, VERDICT_RANK: VERDICT_RANK, CLOSE_RANK: CLOSE_RANK,
              NO_BUY_PLANS: EXPLICIT_NO_BUY_PLANS.slice(), CLASS_PLAN_ZERO: CLASS_PLAN_ZERO };   // слова плана владельца, запрещающие покупку (окно «Разбор долей»)
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.RebalanceEngine = api;
})(typeof window !== "undefined" ? window : this);
