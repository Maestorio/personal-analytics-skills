#!/usr/bin/env python3
"""
decision_write.py — писатель решений по бумаге `Portfolio/decisions/*.json` (`decision@1`, schema.md §3.1).

Один файл на запись: `Portfolio/decisions/{ГГГГ-ММ-ДД}T{ЧЧММ}-{KEY}.json`, имя = поле `id`, время — МСК записи.
Скрипт сам пишет на mount по `--root <корень Claude-Memory>` (schema.md §1 п.1): решение проходит валидатор
`ds_schemas.validate_decision`, запись — временный файл рядом и `os.replace`; файл с таким именем уже есть —
ошибка, не перезапись. Скрипт ничего не удаляет. Модель заполняет только поля блока (verdict, target_pct,
review_by, note и по желанию confidence, keep_open, axes, hold_reason); остальное ставит скрипт. Модель видит только вывод скрипта.

Вызов:  python3 decision_write.py <команда> --root <корень> [аргументы]
Выход — JSON в stdout. Ошибка — код выхода 1 и JSON {"ok": false, "error": "...", ...}.

Команды:
  from-report  --doc Portfolio/reports/<файл>.md [--stress <stress_id>] [--by model|owner] [--created id1,id2]
               [--influenced-by "KEY=forecast,stress;KEY2=none"] [--today ГГГГ-ММ-ДД]
               Читает шапку сохранённого отчёта (report@1), проверяет её валидатором `ds_schemas.validate_report`
               и для каждой записи блока `decisions:` пишет решение:
                 source = {kind: report, doc: --doc, mode_codes: из шапки, stress_id: --stress или null};
                 conditions_resolved = id условий ключа, ждущих владельца (waits_owner) по модулю (а) на --today, минус keep_open;
                 conditions_created = --created (id должны быть в Portfolio/conditions.yaml);
                 author = --by (по умолчанию model); recorded_at — время записи;
                 influenced_by = ответ владельца из --influenced-by по ключу (ключа в аргументе нет — поля нет);
                 axes = три ответа записи блока {state, price, return} как есть (нет в записи — поля нет);
                 hold_reason = причина записи блока как есть (нет в записи — поля нет; из axes не выводится;
                 только у решения «наблюдать» (докупка закрыта); у «держать» докупка до плана открыта, причины нет — ошибка);
                 ключ аргумента не из блока или с вердиктом без действия — ошибка. Из шапки поле не читается:
                 отметку ставит только владелец (в блоке `decisions:` validate_report его отклоняет).
               Все записи проверяются до первой записи на диск: ошибка в любой — ни одного файла.
               Две бумаги одного отчёта — два файла с одной минутой, различаются ключом.
  owner        --key K --verdict V --note "…" [--target-pct N] [--review-by ГГГГ-ММ-ДД] [--confidence 0..1]
               [--keep-open id1,id2] [--created id1,id2] [--influenced-by forecast,stress|forecast|stress|none]
               [--today ГГГГ-ММ-ДД]
               Решение по слову владельца: source = {kind: owner, doc: null, mode_codes: [], stress_id: null},
               author = owner; conditions_resolved — как у from-report; --influenced-by — ответ владельца
               «прогноз / стресс изменил действие» (none → [], аргумента нет → поля нет; только при вердикте с действием).
  digest       --key K [--limit N] [--today ГГГГ-ММ-ДД]
               Последние решения по ключу коротко (новые первыми, по recorded_at) — контекст советника (C5),
               и строка latest: последнее решение, гейт по решениям ключа (только акции; модуль (б) last_word через
               decisions_read.gate, без строк обзоров) и статусы его conditions_created/resolved по модулю (а) на --today.
               «Последнее слово» по бумаге целиком (решения + обзоры) — last_word.card, не эта команда.

Блок `decisions:` в шапке отчёта — вход только этой команды (from-report) и валидатора шапки; после записи кодом
не читается (срез, правило 2 схемы): источник истины — файлы `Portfolio/decisions/`.

Условия: `Portfolio/conditions.yaml` (conditions@2) и `Portfolio/conditions-state.json` читаются модулем (а)
`conditions_merge`; нет файла определений — conditions_resolved пуст и `conditions_missing: true` в выводе.

Время записи (recorded_at и время в id) — time_msk.now_iso(); скрытый аргумент `--now <ГГГГ-ММ-ДДTЧЧ:ММ:СС+03:00>`
подменяет его целиком (детерминизм тестов). --today — дата оценки модуля (а), по умолчанию — дата записи.

Зависимости: stdlib + PyYAML (чтение шапки отчёта и YAML условий).
"""

import argparse
import json
import os
import sys

# Общие модули — канон в _shared-references/; в упакованном .skill — в своей scripts/ (pack.sh кладёт их по
# импортам вместе с транзитивными). Как у apply_condition: сначала каталог скрипта.
_HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (_HERE, os.path.normpath(os.path.join(_HERE, "..", "..", "..", "_shared-references"))):
    if _cand not in sys.path:
        sys.path.insert(0, _cand)
import codelists  # noqa: E402
import conditions_merge as cm  # noqa: E402
import decisions_read as dr  # noqa: E402
import hub_settings  # noqa: E402
import ds_schemas as ds  # noqa: E402
import time_msk  # noqa: E402

SCHEMA_VERSION = "decision@1"
PORTFOLIO = "Portfolio"
DECISIONS_DIR = "decisions"
REPORTS_PREFIX = "Portfolio/reports/"
DEFS_REL = (PORTFOLIO, "conditions.yaml")
STATE_REL = (PORTFOLIO, "conditions-state.json")
CONDITIONS_SCHEMA = "conditions@2"
AUTHORS = ds.CODELISTS["author"]
DIGEST_LIMIT = 5


class CmdError(Exception):
    """Ошибка команды: код выхода 1, JSON {"ok": false, "error": ..., **extra}."""

    def __init__(self, message, **extra):
        super().__init__(message)
        self.extra = extra


# ----------------------------------------------------------------------------- файлы

def _root(root):
    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(os.path.join(root, PORTFOLIO)):
        raise CmdError(f"в корне {root} нет папки {PORTFOLIO}/ — неверный --root или mount не подключён")
    return root


def _decisions_dir(root):
    return os.path.join(root, PORTFOLIO, DECISIONS_DIR)


def _read_report(root, doc):
    """Шапка сохранённого отчёта (даты остаются строками)."""
    if not isinstance(doc, str) or not doc.startswith(REPORTS_PREFIX) or not doc.endswith(".md") \
            or ".." in doc.split("/"):
        raise CmdError(f"--doc: ожидается путь от корня вида {REPORTS_PREFIX}<файл>.md, получено {doc!r}")
    path = os.path.join(root, *doc.split("/"))
    if not os.path.isfile(path):
        raise CmdError(f"нет отчёта {path} — сначала сохранить отчёт (Workflow N), потом решения")
    with open(path, encoding="utf-8") as f:
        fm = ds.report_frontmatter(f.read())
    if fm is None:
        raise CmdError(f"{doc}: нет YAML-шапки")
    return fm


def _conditions(root, today):
    """Плоские строки модуля (а) на today; (строки, известные id, нет файла определений)."""
    defs_path, state_path = os.path.join(root, *DEFS_REL), os.path.join(root, *STATE_REL)
    if not os.path.isfile(defs_path):
        return [], set(), True
    try:
        doc = cm.load_yaml(defs_path)
    except Exception as e:  # noqa: BLE001 — битый YAML: отказ с текстом, решение не пишется
        raise CmdError(f"файл условий не читается: {type(e).__name__}: {str(e).splitlines()[0][:160]}") from None
    if not isinstance(doc, dict) or doc.get("schema_version") != CONDITIONS_SCHEMA:
        sv = doc.get("schema_version") if isinstance(doc, dict) else None
        raise CmdError(f"{defs_path}: формат {sv!r}, нужен {CONDITIONS_SCHEMA} "
                       f"(перевод — tools/data-structures/migrations/migrate_conditions_v2.py)")
    defs = doc.get("conditions") or []
    state = {"events": []}
    if os.path.isfile(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    ids = {d.get("id") for d in defs if isinstance(d, dict)}
    return cm.merge(defs, state, today), ids, False


def _write_new(path, obj):
    """Новый файл: существует — ошибка; иначе временный файл рядом → os.replace."""
    if os.path.exists(path):
        raise CmdError(f"файл решения уже есть: {path} — решения не перезаписываются")
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):  # кто-то успел записать за время записи временного файла
        raise CmdError(f"файл решения появился во время записи: {path} — временный файл {tmp} оставлен")
    os.replace(tmp, path)


# ----------------------------------------------------------------------------- сборка решения

def _ids_arg(value):
    return [x.strip() for x in (value or "").split(",") if x.strip()]


def _resolved(rows, key, keep_open):
    """Условия ключа, ждущие владельца (waits_owner: сработали и не отложены им), минус keep_open;
    отложенное владельцем («отложить до») решение не закрывает; keep_open вне этого набора — ошибка."""
    fired = [r["id"] for r in cm.select(rows, keys=[key]) if r["waits_owner"]]
    stray = [c for c in keep_open if c not in fired]
    if stray:
        raise CmdError(f"keep_open по {key}: условия {', '.join(stray)} не в сработавших по ключу "
                       f"({', '.join(fired) or 'сработавших нет'})", key=key, fired=fired)
    return [c for c in fired if c not in keep_open]


def _check_created(created, known_ids, missing):
    if not created:
        return
    if missing:
        raise CmdError("--created: нет файла условий Portfolio/conditions.yaml — нечего связывать")
    unknown = [c for c in created if c not in known_ids]
    if unknown:
        raise CmdError(f"--created: нет условий с id {', '.join(unknown)} в Portfolio/conditions.yaml")


def _influence_arg(value, where="--influenced-by"):
    """«forecast,stress» | «forecast» | «stress» | «none» → список кодов decision_influence (none → [])."""
    parts = [x.strip() for x in (value or "").split(",") if x.strip()]
    if parts == ["none"]:
        return []
    allowed = ds.CODELISTS["decision_influence"]
    bad = [x for x in parts if x not in allowed]
    if not parts or bad:
        raise CmdError(f"{where}: ожидается {', '.join(allowed)} через запятую или none, получено {value!r}")
    if len(set(parts)) != len(parts):
        raise CmdError(f"{where}: повтор кода в {value!r}")
    return parts


def _influence_map(value, block):
    """--influenced-by from-report «KEY=forecast,stress;KEY2=none» → {ключ: список}; ключ не из блока или
    с вердиктом без действия — ошибка (до любой записи)."""
    verdicts = {e.get("key"): e.get("verdict") for e in block}
    out = {}
    for part in (x.strip() for x in (value or "").split(";")):
        if not part:
            continue
        key, sep, codes = part.partition("=")
        key = key.strip()
        if not sep or not key:
            raise CmdError(f"--influenced-by: ожидается KEY=коды через «;», получено {part!r}")
        if key in out:
            raise CmdError(f"--influenced-by: ключ {key} указан дважды")
        if key not in verdicts:
            raise CmdError(f"--influenced-by: ключа {key} нет в блоке decisions: отчёта "
                           f"({', '.join(map(str, verdicts))}) — ни одного файла не записано")
        if verdicts[key] not in ds.ACTION_VERDICTS:
            raise CmdError(f"--influenced-by: у {key} вердикт {verdicts[key]} без действия — по «держать» и "
                           f"«наблюдать» владельца не спрашивают; ни одного файла не записано")
        out[key] = _influence_arg(codes, f"--influenced-by {key}")
    if not out:
        raise CmdError(f"--influenced-by: пустой аргумент {value!r}")
    return out


def hold_reason_from_axes(axes):
    """Причина решения по трём ответам разбора сайта → код hold_reason | None (оси не заданы или не в форме).
    Бизнес «возможны проблемы» и хуже (doubt, broken) → business_doubt; бизнес «в порядке» и цена «дорогая» → expensive;
    иначе (бизнес ok при цене не «дорогая»; бизнес «не оценить») → await_report."""
    if not isinstance(axes, dict) or not isinstance(axes.get("state"), str):
        return None
    if axes["state"] in ("doubt", "broken"):
        return "business_doubt"
    if axes["state"] == "ok" and axes.get("price") == "expensive":
        return "expensive"
    return "await_report"


def _decision(now, entry, source, author, resolved, created):
    d = {
        "schema_version": SCHEMA_VERSION,
        "id": f"{now[:10]}T{now[11:13]}{now[14:16]}-{entry['key']}",
        "key": entry["key"],
        "verdict": entry["verdict"],
        "target_pct": entry.get("target_pct"),
        "review_by": entry.get("review_by"),
        "note": entry.get("note"),
    }
    if entry.get("confidence") is not None:
        d["confidence"] = entry["confidence"]
    if entry.get("influenced_by") is not None:   # отметка владельца; нет — владельца не спрашивали
        d["influenced_by"] = list(entry["influenced_by"])
    if entry.get("hold_reason") is not None:     # причина решения «наблюдать» (кодлист hold_reason); нет — поля нет
        d["hold_reason"] = entry["hold_reason"]
    if entry.get("memo_id") is not None:         # разбор с сайта, подписанный решением; нет — решение не из разбора
        d["memo_id"] = entry["memo_id"]
    if entry.get("axes") is not None:            # три ответа: разбора с сайта (с memo_id) или блока decisions: отчёта
        ax = entry["axes"]                      # порядок state/price/return; форму проверяет validate_decision
        d["axes"] = ({k: ax[k] for k in ("state", "price", "return") if k in ax} | ax) if isinstance(ax, dict) else ax
    d.update({"conditions_created": list(created), "conditions_resolved": list(resolved), "source": source,
              "author": author, "recorded_at": now})
    return d


def _write_all(root, decisions):
    """Проверка всех решений и имён до записи; затем запись по одному файлу."""
    ddir = _decisions_dir(root)
    errors = {}
    for d in decisions:
        errs = ds.validate_decision(d)
        if errs:
            errors[d.get("key")] = errs
    if errors:
        raise CmdError("валидация не пройдена — ни одного файла не записано", errors=errors)
    paths = [os.path.join(ddir, f"{d['id']}.json") for d in decisions]
    if len(set(paths)) != len(paths):
        raise CmdError("два решения с одним id (повтор ключа) — ни одного файла не записано")
    exist = [p for p in paths if os.path.exists(p)]
    if exist:
        raise CmdError("файл решения уже есть — решения не перезаписываются; ни одного файла не записано",
                       existing=exist)
    os.makedirs(ddir, exist_ok=True)
    for p, d in zip(paths, decisions):
        _write_new(p, d)
    return [os.path.relpath(p, root).replace(os.sep, "/") for p in paths]


# ----------------------------------------------------------------------------- команды

def cmd_from_report(args):
    root = _root(args.root)
    hub_settings.require_ai(root, "decision_write.py from-report", "запись решений из отчёта", zones=("Portfolio", "scenarios"))   # вход — шапка отчёта модели
    fm = _read_report(root, args.doc)
    errs = ds.validate_report(fm)
    if errs:
        raise CmdError(f"{args.doc}: шапка не проходит validate-report", errors=errs)
    block = fm.get("decisions")
    if not block:
        raise CmdError(f"{args.doc}: в шапке нет блока decisions: — записывать нечего")
    if args.stress is not None and not args.stress.strip():
        raise CmdError("--stress: пустая строка")
    created = _ids_arg(args.created)
    now = args.now or time_msk.now_iso()
    today = args.today or now[:10]
    rows, known, missing = _conditions(root, today)
    _check_created(created, known, missing)
    influence = _influence_map(args.influenced_by, block) if args.influenced_by is not None else {}
    source = {"kind": "report", "doc": args.doc, "mode_codes": list(fm["mode_codes"]), "stress_id": args.stress}
    decisions = []
    for entry in block:
        resolved = _resolved(rows, entry["key"], entry.get("keep_open") or [])
        if entry["key"] in influence:
            entry = dict(entry, influenced_by=influence[entry["key"]])
        decisions.append(_decision(now, entry, dict(source), args.by or "model", resolved, created))
    written = _write_all(root, decisions)
    out = {"ok": True, "command": "from-report", "today": today, "written": written, "decisions": decisions}
    if missing:
        out["conditions_missing"] = True
    return out


def build_owner(root, entry, now, today=None, created=()):
    """Решение владельца — чистая сборка без записи: проверка полей блока (`validate_report_decisions`), условия
    ключа, ждущие владельца (`_resolved`), запись `_decision` и её проверка `validate_decision`.
    Единственная сборка для CLI `owner` и для сайта (hub-notify `decision_job`).
    entry — {key, verdict, target_pct, review_by, note, confidence[, keep_open][, influenced_by][, hold_reason][, memo_id, axes]}; now —
    МСК-время записи; influenced_by — ответ владельца (список кодов decision_influence, [] = «нет»; None или нет ключа —
    поля нет); memo_id и axes — разбор с сайта, который владелец подписывает этим решением (None или нет ключа — полей нет);
    hold_reason — слово владельца; нет, а решение по разбору (memo_id + axes) с вердиктом, закрывающим докупку («наблюдать»), — выводится из осей
    (`hold_reason_from_axes`).
    → (решение, conditions_missing); CmdError — поля, условия или схема не прошли."""
    keep_open = list(entry.get("keep_open") or [])
    owner_only = ("influenced_by", "memo_id", "axes", "hold_reason")    # поля владельца; hold_reason проверяет validate_decision
    extra = {k: entry[k] for k in owner_only if entry.get(k) is not None}
    entry = {k: v for k, v in entry.items() if k not in owner_only}
    if "hold_reason" not in extra and entry.get("verdict") in ds.BUY_CLOSING_VERDICTS and extra.get("memo_id"):
        hr = hold_reason_from_axes(extra.get("axes"))          # решение по разбору сайта: причина — из его осей
        if hr:
            extra["hold_reason"] = hr
    errs = ds.validate_report_decisions([entry])
    if errs:
        raise CmdError("решение владельца не проходит проверку полей", errors=errs)
    created = list(created or [])
    today = today or now[:10]
    rows, known, missing = _conditions(root, today)
    _check_created(created, known, missing)
    resolved = _resolved(rows, entry["key"], keep_open)
    source = {"kind": "owner", "doc": None, "mode_codes": [], "stress_id": None}
    entry.update(extra)
    d = _decision(now, entry, source, "owner", resolved, created)
    errs = ds.validate_decision(d)
    if errs:
        raise CmdError("валидация не пройдена — ни одного файла не записано", errors={d["key"]: errs})
    return d, missing


def cmd_owner(args):
    root = _root(args.root)
    if not args.key or not args.verdict or args.note is None:
        raise CmdError("owner: нужны --key, --verdict и --note (одна фраза «почему», ≤ 200 знаков)")
    entry = {"key": args.key, "verdict": args.verdict, "target_pct": args.target_pct,
             "review_by": args.review_by, "note": args.note, "confidence": args.confidence}
    keep_open = _ids_arg(args.keep_open)
    if keep_open:
        entry["keep_open"] = keep_open
    if args.influenced_by is not None:
        entry["influenced_by"] = _influence_arg(args.influenced_by)
    now = args.now or time_msk.now_iso()
    today = args.today or now[:10]
    d, missing = build_owner(root, entry, now, today, _ids_arg(args.created))
    hub_settings.guard_mirror(root, "decision_write.py owner", "запись решения владельца", zones=("Portfolio", "scenarios"))   # зеркало отстаёт → код 4
    written = _write_all(root, [d])
    out = {"ok": True, "command": "owner", "today": today, "written": written, "decisions": [d]}
    if missing:
        out["conditions_missing"] = True
    return out


def cmd_digest(args):
    root = _root(args.root)
    if not args.key:
        raise CmdError("digest: нужен --key")
    if args.limit < 1:
        raise CmdError("--limit: ожидается целое ≥ 1")
    today = args.today or (args.now or time_msk.now_iso())[:10]
    return {"ok": True, "command": "digest", **dr.digest(root, args.key, today, args.limit)}


COMMANDS = {"from-report": cmd_from_report, "owner": cmd_owner, "digest": cmd_digest}


# ----------------------------------------------------------------------------- CLI

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise CmdError(f"аргументы: {message}")


def _parser():
    ap = _Parser(description="Решения по бумаге decision@1: from-report / owner / digest")
    ap.add_argument("command", choices=sorted(COMMANDS))
    ap.add_argument("--root", required=True, help="корень Claude-Memory (в Cowork — $HOME/mnt/Claude-Memory)")
    ap.add_argument("--doc", default=None, help="from-report: путь отчёта от корня, Portfolio/reports/<файл>.md")
    ap.add_argument("--stress", default=None, help="from-report: id действующего стресса (source.stress_id)")
    ap.add_argument("--by", default=None, choices=AUTHORS, help="from-report: автор решения (model | owner)")
    ap.add_argument("--created", default=None, help="id условий, созданных в том же сохранении, через запятую")
    ap.add_argument("--today", default=None, help="дата оценки условий ГГГГ-ММ-ДД (по умолчанию — дата записи)")
    ap.add_argument("--key", default=None, help="owner/digest: ключ бумаги (тикер или ISIN)")
    ap.add_argument("--verdict", default=None, help="owner: вердикт (кодлист verdict)")
    ap.add_argument("--target-pct", dest="target_pct", type=float, default=None, help="owner: целевая доля, %%")
    ap.add_argument("--review-by", dest="review_by", default=None, help="owner: срок пересмотра ГГГГ-ММ-ДД")
    ap.add_argument("--note", default=None, help="owner: одна фраза «почему» (≤ 200 знаков)")
    ap.add_argument("--confidence", type=float, default=None, help="owner: уверенность 0..1")
    ap.add_argument("--keep-open", dest="keep_open", default=None,
                    help="owner: сработавшие условия ключа, которые решение не закрывает, через запятую")
    ap.add_argument("--influenced-by", dest="influenced_by", default=None,
                    help="ответ владельца «прогноз / стресс изменил действие»: owner — forecast,stress | forecast | "
                         "stress | none; from-report — «KEY=forecast,stress;KEY2=none»")
    ap.add_argument("--limit", type=int, default=DIGEST_LIMIT, help="digest: сколько последних решений")
    ap.add_argument("--now", default=None, help=argparse.SUPPRESS)  # подмена time_msk.now_iso() для тестов
    return ap


def run(argv):
    """(код выхода, объект вывода). Побочный эффект — только запись файлов решений командами from-report/owner."""
    try:
        args = _parser().parse_args(argv)
        if args.today is not None and not ds.is_date(args.today):
            raise CmdError(f"--today: ожидается ГГГГ-ММ-ДД, получено {args.today!r}")
        if args.now is not None and not ds.is_time(args.now):
            raise CmdError(f"--now: ожидается ГГГГ-ММ-ДДTЧЧ:ММ:СС+03:00, получено {args.now!r}")
        if args.command == "from-report" and not args.doc:
            raise CmdError("from-report: нужен --doc Portfolio/reports/<файл>.md")
        out = COMMANDS[args.command](args)
    except CmdError as exc:
        return 1, {"ok": False, "error": str(exc), **exc.extra}
    except Exception as exc:  # noqa: BLE001 — нечитаемый YAML/JSON, ввод-вывод: модель получает JSON, не трассу
        return 1, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return 0, out


def main():
    code, out = run(sys.argv[1:])
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
