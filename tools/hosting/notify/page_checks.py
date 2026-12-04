"""Фоновые проверки страниц «Здоровье», «Еда», «Деньги» без модели (решение владельца) → `_hub/checks/<page>.json`.

Формат — page-check@1: {schema, page, ran_at, today, summary: {red, yellow}, items: [{key, rule, sev, title, detail, fix,
target?}]}; items — сначала red, затем yellow; key стабилен между прогонами. Красное — данные врут или теряются, жёлтое —
желательно поправить. Push нет: находки видит только своя страница (кнопка «Проверки · N»).

Правила (только то, чего страница сама не показывает — сверено с health.html / food.html / money.html):
  health  (анализы — по виду слияния labs.json + labs-site.json, labs_merge.view)
          lab_study_ref   red     видимая точка series[].study → id, которого нет в studies.json
          study_file      red     studies[].file / more_files[] → файла нет в Health/studies/
          lab_unit_mix    yellow  в видимых точках одного показателя разные написания единицы
          lab_layer_conflict yellow  на ключ (показатель, дата) точка сайта и точка документа с разными значениями
          lab_hide_orphan yellow  надгробие слоя сайта (hide), чьей точки в labs.json уже нет
          lab_pdf_orphan  yellow  PDF в Health/studies/, на который ничего не ссылается (прежние попытки внесения
                                  из PDF на сайте); не удаляется автоматически — одна находка со списком имён
          labs_merge_missing red  модуль вида слияния labs_merge.py не найден — проверки анализов не сделаны
  food    recipe_missing_product  red  ингредиент Food/recipes/*.json с product_id, которого нет в products.json
                                       (страница такую строку не помечает: product_id есть — «связать» не рисуется)
  money   stale_backups   yellow  удаляемых копий данных учёта больше BACKUP_MAX — одна находка. Удаляемая (prune_plan — тот же
                                       отбор у кнопки «Удалить старые копии» hub-api): старше BACKUP_DAYS
                                       (по mtime) И не последняя копия своего исходного файла; смотрит только
                                       резервные копии папки аудита и карты учёта (BACKUP_GLOBS), без symlink;
                                       items[].groups — [{folder, title, count, lines, kinds:[{kind, pattern, count, example, mb}]}]
                                       (страница рисует title и lines списком), items[].old — {count, oldest, newest, mb, all_count,
                                       kept_last}, items[].prune — {count, bytes, size, sources} (страница рисует кнопку)
Не делаются: срок годности лекарств и следующая доза прививок, «без КБЖУ — итог занижен», «нет в каталоге» у ингредиента
без product_id (баннер и метка в рецепте), «справка не заполнена» (панель лекарства), «месяц не закрыт» (money.html) —
это страницы уже показывают; «файл не внесён» из папки первоисточников — вне Claude-Memory, контейнеру не видна.

Нет файла данных или он не читается — правила по нему молчат, прогон не падает (в итоге для журнала — missing).
Переключатели — `checks.health|food|money` в `_hub/settings.json` (хаб → «Настройки» → «Проверки»); выключенную проверку
раннер notifier не запускает, файл не трогается. Запись — через hub-api (jobs.save); писатель `_hub/checks/` —
только hub-notify. Зависимости: stdlib.
"""
import fnmatch
import hashlib
import importlib.util
import json
import os
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

SCHEMA = "page-check@1"
PAGES = ("health", "food", "money")
BACKUP_DAYS = 30
BACKUP_MAX = 5
ARCHIVE_MAX_DAYS = 40                      # отметка архива Claude-Memory старше — жёлтая находка
ARCHIVE_MARK = "_backup/last-archive.json"
ARCHIVE_SCHEMA = "claude-memory-archive@1"
ARCHIVE_FIX = "Проверить задачу Планировщика хранилища (STORAGE-SETUP.md, раздел «Месячный архив Claude-Memory»)."
_MSK = timezone(timedelta(hours=3))
_SEV = {"red": 0, "yellow": 1}


def check_path(page):
    return f"_hub/checks/{page}.json"


def _read_json(root, rel, missing):
    """JSON-файл данных или None; нет / не читается — путь в missing (для журнала), прогон идёт дальше."""
    try:
        return json.loads((Path(root) / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        missing.append(rel)
        return None


def _list(doc, key):
    v = doc.get(key) if isinstance(doc, dict) else None
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _item(key, rule, sev, title, detail, fix, target=None):
    it = {"key": key, "rule": rule, "sev": sev, "title": title, "detail": detail, "fix": fix}
    if target:
        it["target"] = target
    return it


def _doc(page, today, items, ran_at=None):
    items = sorted(items, key=lambda i: (_SEV[i["sev"]], i["key"]))
    return {"schema": SCHEMA, "page": page, "ran_at": ran_at, "today": today,
            "summary": {"red": sum(i["sev"] == "red" for i in items), "yellow": sum(i["sev"] == "yellow" for i in items)},
            "items": items}


def _ru_date(d):
    s = str(d or "")
    return f"{s[8:10]}.{s[5:7]}.{s[:4]}" if len(s) >= 10 else s


def _plural(n, one, few, many):
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    return one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many


def _unit(u):
    return unicodedata.normalize("NFC", str(u)).strip() if u is not None else ""


# ─────────────────────────── Здоровье ───────────────────────────
_LM = None


def _labs_merge(root):
    """Модуль labs_merge.py (вид слияния анализов) по пути файла: рядом (pdl/_shared-references в контейнере hub-notify),
    канон репозитория, копии на томе контейнеров. Нет — None."""
    global _LM
    if _LM is not None:
        return _LM or None
    here = Path(__file__).resolve().parent
    for cand in (here / "pdl/_shared-references", here.parent.parent.parent / "_shared-references", here,
                 Path(root) / "private/api", Path(root) / "private/notify/pdl/_shared-references"):
        f = cand / "labs_merge.py"
        if f.is_file():
            try:
                spec = importlib.util.spec_from_file_location("labs_merge", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                _LM = mod
                return mod
            except Exception:  # noqa: BLE001 — битый модуль: находка, прогон идёт
                continue
    _LM = False
    return None


def _refs_any(x, fname):
    if isinstance(x, str):
        return x == fname or x.endswith("/" + fname)
    if isinstance(x, list):
        return any(_refs_any(y, fname) for y in x)
    if isinstance(x, dict):
        return any(_refs_any(y, fname) for y in x.values())
    return False


def _health(root, today):
    """→ (находки, missing)."""
    missing = []
    raw = _read_json(root, "Health/labs.json", missing)
    site_p = Path(root) / "Health/labs-site.json"
    site = _read_json(root, "Health/labs-site.json", missing) if site_p.exists() else None
    studies_doc = _read_json(root, "Health/studies.json", missing)
    items = []
    lm = _labs_merge(root)
    labs = raw
    if raw is not None and lm is None:
        items.append(_item("labs-merge-missing", "labs_merge_missing", "red", "Проверки анализов не сделаны",
                           "Модуль вида слияния анализов (labs_merge.py) не найден рядом с проверками",
                           "Выложить сайт заново (deploy.zsh кладёт labs_merge.py в private/api и private/notify)"))
        labs = None
    elif raw is not None:
        labs = lm.view(raw, site)
        diag = lm.diagnostics(raw, site)
        for c in diag["conflicts"]:
            sv = c["site"]["value"] if c["site"]["value"] is not None else c["site"]["text"]
            kv = c["skill"]["value"] if c["skill"]["value"] is not None else c["skill"]["text"]
            items.append(_item(
                f"lab-layer-conflict|{c['marker']}|{c['date']}", "lab_layer_conflict", "yellow",
                f"«{c.get('name') or c['marker']}» {_ru_date(c['date'])}: на сайте и в документе разные значения",
                f"Показано значение с сайта ({sv}); в документе — {kv}",
                "Открыть точку: «Изменить» (оставить своё — документ скроется) или «Удалить» (вернётся значение документа)",
                {"kind": "marker", "id": c["marker"]}))
        for o in diag["orphan_hides"]:
            items.append(_item(
                f"lab-hide-orphan|{o['marker']}|{o['date']}", "lab_hide_orphan", "yellow",
                f"Скрытая точка «{o.get('name') or o['marker']}» {_ru_date(o['date'])} — её уже нет в документах",
                "Запись о скрытии осталась, а точки, которую она скрывала, в labs.json больше нет — запись ни на что не влияет",
                "Ничего делать не нужно; запись уберёт следующий этап (чистка слоя сайта)"))
    markers, studies = _list(labs, "biomarkers"), _list(studies_doc, "studies")

    if labs is not None and studies_doc is not None:
        ids = {s.get("id") for s in studies}
        for m in markers:
            bad = sorted({p.get("study") for p in _list(m, "series") if p.get("study") and p.get("study") not in ids})
            for sid in bad:
                dates = sorted(p.get("date") or "" for p in _list(m, "series") if p.get("study") == sid)
                n = len(dates)
                items.append(_item(
                    f"lab-study-ref|{m.get('id')}|{sid}", "lab_study_ref", "red",
                    f"Показатель «{m.get('name') or m.get('id')}» ссылается на исследование, которого нет",
                    f"{n} {_plural(n, 'результат', 'результата', 'результатов')} ({', '.join(_ru_date(d) for d in dates[:3])}"
                    f"{' …' if n > 3 else ''}) привязаны к исследованию, которого нет в списке исследований",
                    "/health-labs Привяжи показатели к исследованию",
                    {"kind": "marker", "id": m.get("id")}))

    sdir = Path(root) / "Health/studies"
    for s in studies:
        files = [f for f in [s.get("file"), *(s.get("more_files") or [])] if isinstance(f, str) and f]
        gone = [f for f in files if not (sdir / unicodedata.normalize("NFC", f)).is_file() and not (sdir / f).is_file()]
        if gone:
            label = " ".join(x for x in (s.get("kind"), _ru_date(s.get("date"))) if x) or s.get("id")
            items.append(_item(
                f"study-file|{s.get('id')}", "study_file", "red",
                f"Исследование «{label}» ссылается на файл, которого нет",
                "Не открывается " + ("файл" if len(gone) == 1 else "файлы") + ": " + ", ".join(f"«{Path(f).name}»" for f in gone),
                "Вернуть файл в папку исследований или заменить его в карточке исследования",
                {"kind": "study", "id": s.get("id")}))

    sdir_all = Path(root) / "Health/studies"
    if raw is not None and studies_doc is not None and sdir_all.is_dir():
        srcs = {p.get("src") for m in _list(raw, "biomarkers") for p in _list(m, "series")} | {
            p.get("src") for p in _list(site, "points")}
        orphans = []
        for f in sorted(sdir_all.iterdir()):
            n = unicodedata.normalize("NFC", f.name)
            if not f.is_file() or f.is_symlink() or n.startswith(".") or not n.lower().endswith(".pdf"):
                continue
            if n in srcs or f.name in srcs or _refs_any(studies, n) or _refs_any(studies, f.name):
                continue
            orphans.append(n)
        if orphans:
            k = len(orphans)
            items.append(_item(
                "lab-pdf-orphan", "lab_pdf_orphan", "yellow",
                f"{k} {_plural(k, 'PDF', 'PDF', 'PDF')} в папке исследований ни к чему не привязаны",
                "Остались от прежних попыток внесения анализов из PDF: " + ", ".join(f"«{x}»" for x in orphans[:10])
                + (" …" if k > 10 else ""),
                "Если файл не нужен — удалить его в папке Health/studies на хранилище; нужен — привязать к исследованию"))

    for m in markers:
        units = {}
        for p in _list(m, "series"):
            u = _unit(p.get("unit"))
            if u:
                units[u] = units.get(u, 0) + 1
        if len(units) > 1:
            name = m.get("name") or m.get("id")
            items.append(_item(
                f"lab-unit-mix|{m.get('id')}", "lab_unit_mix", "yellow",
                f"У показателя «{name}» разные написания единицы",
                "; ".join(f"«{u}» — {n} {_plural(n, 'результат', 'результата', 'результатов')}"
                          for u, n in sorted(units.items(), key=lambda x: (-x[1], x[0]))),
                f"/health-labs Приведи единицы показателя «{name}» к одному написанию",
                {"kind": "marker", "id": m.get("id")}))
    return items, missing


# ─────────────────────────── Еда ───────────────────────────
def _food(root, today):
    """→ (находки, missing)."""
    missing = []
    prods_doc = _read_json(root, "Food/products.json", missing)
    items = []
    rdir = Path(root) / "Food/recipes"
    if prods_doc is not None and rdir.is_dir():
        pids = {p.get("id") for p in _list(prods_doc, "products")}
        for f in sorted(rdir.glob("*.json")):
            if f.name.startswith("."):
                continue
            try:
                r = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                missing.append(f"Food/recipes/{f.name}")
                continue
            bad = [g for g in _list(r, "ingredients") if g.get("product_id") and g.get("product_id") not in pids]
            if not bad:
                continue
            n, rid = len(bad), f.stem
            names = ", ".join(f"«{g.get('name') or g.get('product_id')}»" for g in bad)
            items.append(_item(
                f"recipe-missing-product|{rid}", "recipe_missing_product", "red",
                f"Рецепт «{r.get('title') or rid}»: нет связи с каталогом у " + ("ингредиента " if n == 1 else "ингредиентов ") + names,
                "Без связи у " + ("него" if n == 1 else "них") + " не считаются КБЖУ и фасовка",
                "Открыть рецепт и связать " + ("ингредиент с продуктом" if n == 1 else "ингредиенты с продуктами") + " каталога",
                {"kind": "recipe", "id": rid}))
    elif not rdir.is_dir():
        missing.append("Food/recipes/")
    return items, missing


# ─────────────────────────── Деньги ───────────────────────────
BACKUP_GLOBS = (("Money", "money-map.backup*.md"), ("Money/audit", "*.bak*"), ("Money/audit", "*.before*"))
_KIND_ORDER = ("before", "bak", "bak-date", "map", "other")
_KIND_RU = {"before": ("….before-<причина>-<дата>", "сохранена перед правкой истории"),
            "bak": ("….bak", "сохранена перед последней записью"),
            "bak-date": ("….bak-<дата>", "разовая копия перед записью"),
            "map": ("money-map.backup-….md", "копия карты категорий перед правкой"),
            "other": ("прочие", "")}


def _no_link_dir(root, folder):
    """Папка копий — настоящий каталог: ни она, ни её родители внутри корня не symlink (иначе отбор её не смотрит)."""
    p = Path(root)
    for part in folder.split("/"):
        p = p / part
        if p.is_symlink() or not p.is_dir():
            return None
    return p


def backup_source(name, folder):
    """Исходный файл копии: имя до «.before»/«.bak» (facts.json.before-csv-… → facts.json); копия карты — money-map.md."""
    if folder == "Money":
        return "money-map.md"
    cut = [i for i in (name.find(".before"), name.find(".bak")) if i > 0]
    return name[:min(cut)] if cut else name


def backup_files(root):
    """Все копии, которые видит проверка и может удалить кнопка (один отбор на оба): имена по BACKUP_GLOBS, только
    обычные файлы (symlink не берётся — ни файл, ни папка), только папки BACKUP_GLOBS. → [{folder, name, rel, size,
    mtime_ns, date, kind, source}] по (папка, имя)."""
    out, seen = [], set()
    for folder, pat in BACKUP_GLOBS:
        d = _no_link_dir(root, folder)
        if d is None:
            continue
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            if (folder, e.name) in seen or not fnmatch.fnmatchcase(e.name, pat):
                continue
            try:
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            seen.add((folder, e.name))
            out.append({"folder": folder, "name": e.name, "rel": f"{folder}/{e.name}", "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns, "date": datetime.fromtimestamp(st.st_mtime, _MSK).date().isoformat(),
                        "kind": _kind(e.name, folder), "source": backup_source(e.name, folder)})
    return sorted(out, key=lambda f: (f["folder"], f["name"]))


def prune_plan(root, today, days=BACKUP_DAYS):
    """Что удаляет кнопка «Удалить старые копии» и что считает находка (решение владельца): копия старше
    `days` дней (дата mtime по МСК раньше today − days) И не последняя (самая свежая по mtime) копия своего исходного
    файла. → {today, days, delete: [файл], keep: [файл + why], old_last: [последние копии старше days], sources,
    count, bytes, plan}. plan — отпечаток списка delete (путь|размер|mtime): удаление идёт, только если он совпал."""
    files = backup_files(root)
    edge = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    last = {}
    for f in files:
        k = (f["folder"], f["source"])
        if k not in last or (f["mtime_ns"], f["name"]) > (last[k]["mtime_ns"], last[k]["name"]):
            last[k] = f
    delete, keep, old_last = [], [], []
    for f in files:
        old = f["date"] < edge
        if last[(f["folder"], f["source"])] is f:
            keep.append(dict(f, why=f"последняя копия {f['source']}"))
            if old:
                old_last.append(f)
        elif not old:
            keep.append(dict(f, why=f"младше {days} дней"))
        else:
            delete.append(f)
    fp = hashlib.sha256("\n".join(f"{f['rel']}|{f['size']}|{f['mtime_ns']}" for f in delete).encode("utf-8")).hexdigest()[:16]
    return {"today": today, "days": days, "delete": delete, "keep": keep, "old_last": old_last,
            "sources": sorted({f["source"] for f in files}), "count": len(delete),
            "bytes": sum(f["size"] for f in delete), "plan": fp}


def _kind(name, folder):
    if folder == "Money":
        return "map"
    if ".before" in name:
        return "before"
    if name.endswith(".bak"):
        return "bak"
    return "bak-date" if ".bak-" in name else "other"


def _mb(b):
    return f"{max(1, round(b / 1024))} КБ" if b < 102400 else f"{b / 1048576:.1f}".replace(".", ",") + " МБ"


def mb_text(b):
    return _mb(b)


def _kind_line(k, v):
    label, why = _KIND_RU[k]
    ex = min(v, key=lambda x: x[0])[1]
    return f"{label}" + (f" ({why})" if why else "") + f" — {len(v)} {_plural(len(v), 'файл', 'файла', 'файлов')}, " \
           f"{_mb(sum(x[2] for x in v))}; пример: {ex}"


def _money(root, today):
    """→ (находки, missing). Находка — только про копии, которые удалит кнопка (prune_plan): старые последние копии
    своих файлов в число не входят и находку не вызывают."""
    missing = []
    items = []
    if not (Path(root) / "Money").is_dir():
        missing.append("Money/")
        return items, missing
    plan = prune_plan(root, today)
    n = plan["count"]
    if n > BACKUP_MAX:
        old = {}                                    # папка → вид → [(дата, имя, байт)]
        for f in plan["delete"]:
            old.setdefault(f["folder"], {}).setdefault(f["kind"], []).append((date.fromisoformat(f["date"]), f["name"], f["size"]))
        allv = [x for kinds in old.values() for v in kinds.values() for x in v]
        total = plan["bytes"]
        d0, d1 = min(x[0] for x in allv), max(x[0] for x in allv)
        groups = []
        for folder in sorted(old):
            kinds = old[folder]
            cnt = sum(len(v) for v in kinds.values())
            groups.append({
                "folder": f"Claude-Memory/{folder}/",
                "title": f"Claude-Memory/{folder}/ — {cnt} {_plural(cnt, 'файл', 'файла', 'файлов')}, "
                         f"{_mb(sum(x[2] for v in kinds.values() for x in v))}",
                "count": cnt,
                "lines": [_kind_line(k, kinds[k]) for k in _KIND_ORDER if k in kinds],
                "kinds": [{"kind": k, "pattern": _KIND_RU[k][0], "count": len(kinds[k]),
                           "example": min(kinds[k], key=lambda x: x[0])[1],
                           "mb": round(sum(x[2] for x in kinds[k]) / 1048576, 1)} for k in _KIND_ORDER if k in kinds]})
        kept = len(plan["old_last"])
        detail = ("Это копии файлов статистики «Денег»: они сохраняются перед каждой перезаписью истории "
                  "(пересчёт из выгрузки, правка мест и категорий). "
                  f"Самая старая — {_ru_date(d0)}, самая новая из старых — {_ru_date(d1)}; всего {_mb(total)}; "
                  f"копий вместе со свежими — {len(plan['delete']) + len(plan['keep'])}. "
                  "Сайт и скилл эти копии не читают: удаление на данные не влияет, они нужны только для отката "
                  "к состоянию на дату копии.")
        if kept:
            detail += (f" Ещё {kept} {_plural(kept, 'старая копия оставлена', 'старые копии оставлены', 'старых копий оставлены')} "
                       "как последние копии своих файлов — они не считаются.")
        fix = (f"Нажать «Удалить старые копии» (последняя копия каждого файла останется) или удалить вручную "
               f"в хранилище — только старше {BACKUP_DAYS} дней и не последнюю копию своего файла")
        it = _item("stale-backups", "stale_backups", "yellow",
                   f"Старых копий файлов статистики «Денег» — {n} (старше {BACKUP_DAYS} дней)", detail, fix)
        it["groups"] = groups
        it["old"] = {"count": n, "oldest": d0.isoformat(), "newest": d1.isoformat(), "mb": round(total / 1048576, 1),
                     "all_count": len(plan["delete"]) + len(plan["keep"]), "kept_last": kept}
        it["prune"] = {"count": n, "bytes": total, "size": _mb(total), "sources": plan["sources"]}
        items.append(it)
    return items, missing


def _archive(root, today):
    """Архив Claude-Memory (BKP-1): отметку `_backup/last-archive.json` пишет только скрипт на сервере. Красного уровня нет:
    нет отметки / не читается / чужая схема / нет made_at / старше ARCHIVE_MAX_DAYS — одна жёлтая находка."""
    p = Path(root) / ARCHIVE_MARK
    if not p.exists():
        return [_item("archive_none", "archive", "yellow", "Архив ещё не делался",
                      f"Отметки {ARCHIVE_MARK} нет — задача Планировщика хранилища не запускалась или не поставлена.", ARCHIVE_FIX)], []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or doc.get("schema") != ARCHIVE_SCHEMA:
        why = "не читается" if doc is None else "чужая схема" if isinstance(doc, dict) else "не объект"
        return [_item("archive_bad", "archive", "yellow", f"Отметка архива: {why}",
                      f"Файл {ARCHIVE_MARK} ({why}); ожидается схема {ARCHIVE_SCHEMA}.", ARCHIVE_FIX)], []
    try:
        made = date.fromisoformat(str(doc.get("made_at"))[:10])
        age = (date.fromisoformat(today) - made).days
    except ValueError:
        return [_item("archive_bad", "archive", "yellow", "Отметка архива: нет даты made_at",
                      f"В {ARCHIVE_MARK} нет читаемой даты made_at.", ARCHIVE_FIX)], []
    if age > ARCHIVE_MAX_DAYS:
        return [_item("archive_stale", "archive", "yellow", f"Архив Claude-Memory от {made.strftime('%d.%m')}, {age} дн.",
                      f"Последний архив сделан {_ru_date(made.isoformat())} — {age} {_plural(age, 'день', 'дня', 'дней')} назад "
                      f"(порог {ARCHIVE_MAX_DAYS}).", ARCHIVE_FIX)], []
    return [], []


_RULES = {"health": _health, "food": _food, "money": _money, "archive": _archive}


def health(root, today, ran_at=None):
    return _doc("health", today, _health(root, today)[0], ran_at)


def food(root, today, ran_at=None):
    return _doc("food", today, _food(root, today)[0], ran_at)


def money(root, today, ran_at=None):
    return _doc("money", today, _money(root, today)[0], ran_at)


def archive(root, today, ran_at=None):
    return _doc("archive", today, _archive(root, today)[0], ran_at)


def run_page(page, root, now_iso, save):
    """Прогон проверки страницы → итог для журнала. Файл _hub/checks/<page>.json пишется всегда, когда проверка прошла."""
    items, missing = _RULES[page](root, now_iso[:10])
    doc = _doc(page, now_iso[:10], items, now_iso)
    save(check_path(page), json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    s = doc["summary"]
    out = {"status": "ok", "red": s["red"], "yellow": s["yellow"]}
    if missing:
        out["missing"] = missing[:10]
    return out
