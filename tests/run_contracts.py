"""可执行契约套件入口（零依赖，CI 里可换/并行跑 pytest）。

    python tests/run_contracts.py           # 跑全部，任何失败 → exit 1
    python tests/run_contracts.py -k events # 只跑名字含 events 的用例

每个测试模块都是 ``python tests/<name>.py`` 可直接跑的脚本；这里把它们串起来，
让"契约测试"从 docs/04 的清单变成一个能卡住 MR 的命令。

被收集的模块需要第三方库时会整体跳过（打印 SKIP），而不是报失败——
本机无 fastapi/pydantic 时仍应有可执行价值。
"""

from __future__ import annotations

import importlib.util
import io
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODULES = [
    "test_contract_events",
    "test_contract_env",
    "test_contract_routes",
    "test_api_composition",
    "test_db_schema",
]


def _load(name: str):
    path = TESTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - Windows cp1252 console
        pass
    keyword = ""
    if "-k" in argv:
        keyword = argv[argv.index("-k") + 1]

    passed = failed = skipped = 0
    failures: list[str] = []
    for name in MODULES:
        if keyword and keyword not in name:
            continue
        try:
            module = _load(name)
        except ImportError as exc:
            skipped += 1
            print(f"SKIP {name}: 缺少依赖（{exc}）")
            continue
        for attr in sorted(vars(module)):
            if not attr.startswith("test_") or not callable(getattr(module, attr)):
                continue
            if keyword and keyword not in attr:
                continue
            try:
                getattr(module, attr)()
            except Exception:
                failed += 1
                failures.append(f"{name}::{attr}\n" + traceback.format_exc())
                print(f"FAIL {name}::{attr}")
            else:
                passed += 1
                print(f"ok   {name}::{attr}")

    print(f"\n{passed} passed, {failed} failed, {skipped} module(s) skipped")
    if failures:
        print("\n".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
