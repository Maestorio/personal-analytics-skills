#!/usr/bin/env python3
"""Запуск тестов по реестру `docs/test-registry.md` (версия для открытой витрины).

Реестр — единственный список тестов: строки `python3 <файл> [аргументы]`. Запуск из корня репозитория:

  python3 tools/run_tests.py                 # все тесты: быстрые, затем браузерные
  python3 tools/run_tests.py --tier fast     # без браузера
  python3 tools/run_tests.py --tier browser  # только браузерные (Playwright)
  python3 tools/run_tests.py stress -x       # только команды с подстрокой; -x — до первого падения
  python3 tools/run_tests.py --list          # показать, что будет запущено
  python3 tools/run_tests.py -j 1            # строго по очереди

Ярусы: браузерный — файл теста, в тексте которого есть «playwright»; остальные — быстрые. Итоговая строка —
«Итого: N из M прошли …»; код возврата ненулевой, если хоть один тест упал. Только stdlib.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "docs" / "test-registry.md"
TIER_JOBS = {"fast": 4, "browser": 3}


def registry_commands(path: Path = REGISTRY) -> list[str]:
    """Команды реестра по порядку, без повторов: строки, начинающиеся с `python3 `."""
    seen, out = set(), []
    for ln in path.read_text(encoding="utf-8").splitlines():
        if ln.startswith("python3 "):
            cmd = ln.split("#")[0].strip()
            if cmd not in seen:
                seen.add(cmd)
                out.append(cmd)
    return out


def is_browser(cmd: str) -> bool:
    """Браузерный ли тест: файл скрипта из команды упоминает playwright."""
    for arg in shlex.split(cmd)[1:]:
        if arg.endswith(".py"):
            try:
                return "playwright" in (ROOT / arg).read_text(encoding="utf-8")
            except OSError:
                return False
    return False


def run_one(cmd: str, py: str, timeout: int):
    args = shlex.split(cmd)
    args[0] = py
    start = time.time()
    try:
        r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        rc, out = r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        rc, out = -1, f"таймаут {timeout} с"
    return cmd, rc, out, time.time() - start


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("filters", nargs="*", help="подстроки команды (ИЛИ)")
    ap.add_argument("--tier", choices=("fast", "browser", "all"), default="all")
    ap.add_argument("--list", action="store_true", help="только показать команды с ярусом")
    ap.add_argument("-x", "--fail-fast", action="store_true")
    ap.add_argument("-j", "--jobs", type=int, default=None, help="параллельность (1 — по очереди)")
    ap.add_argument("--python", default=sys.executable, help="интерпретатор тестов (по умолчанию текущий)")
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--tail", type=int, default=15, help="строк вывода упавшего теста")
    a = ap.parse_args(argv)

    cmds = [c for c in registry_commands() if not a.filters or any(f in c for f in a.filters)]
    tiers = {c: ("browser" if is_browser(c) else "fast") for c in cmds}
    if a.tier != "all":
        cmds = [c for c in cmds if tiers[c] == a.tier]
    if not cmds:
        print(f"нет тестов под фильтр {a.filters} (ярус {a.tier})")
        return 2
    if a.list:
        print("\n".join(f"{tiers[c]:7s} {c}" for c in cmds))
        return 0

    passed, failed, done, t0 = 0, [], 0, time.time()

    def report(cmd, rc, out, dt):
        nonlocal passed, done
        done += 1
        last = out.splitlines()[-1] if out else ""
        print(f"[{done}/{len(cmds)}] {'OK  ' if rc == 0 else 'FAIL'} {cmd[8:]}  ({dt:.0f} с) {last[:120]}", flush=True)
        if rc == 0:
            passed += 1
        else:
            failed.append((cmd, out))

    for tier in ("fast", "browser"):
        batch = [c for c in cmds if tiers[c] == tier]
        if not batch or (failed and a.fail_fast):
            continue
        jobs = a.jobs if a.jobs is not None else min(TIER_JOBS[tier], os.cpu_count() or 1)
        if jobs <= 1 or a.fail_fast:
            for c in batch:
                report(*run_one(c, a.python, a.timeout))
                if failed and a.fail_fast:
                    break
        else:
            with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
                for fut in cf.as_completed([ex.submit(run_one, c, a.python, a.timeout) for c in batch]):
                    report(*fut.result())
    print(f"\nИтого: {passed} из {len(cmds)} прошли за {time.time() - t0:.0f} с (python: {a.python})")
    for cmd, out in failed:
        print(f"\n── FAIL {cmd}")
        print("\n".join(out.splitlines()[-a.tail:]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
