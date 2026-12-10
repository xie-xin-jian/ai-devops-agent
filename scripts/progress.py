"""进度看板（零依赖）：按"人日 × 完成度"加权算总进度。

    python scripts/progress.py            # 打印总进度 + 分阶段 + 下一项
    python scripts/progress.py --record   # 额外把本次快照追加进 docs/progress-log.jsonl
    python scripts/progress.py --json     # 机器可读

口径：每个阶段权重 = 方案 §5 工期的中位数（人日）。阶段完成度可粗可细：
- 阶段内 10% 粒度的 ``done`` 字段是主口径；
- ``items`` 只用于展示"哪些子任务已关闭"，不参与加权（避免双重计数）。

每次推送后跑一次 ``--record``，``docs/progress-log.jsonl`` 就是一条可追溯的
"我们当时认为完成了多少"的记录，避免事后凭记忆估算。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs" / "progress.json"
LOG = ROOT / "docs" / "progress-log.jsonl"


def _utf8_stdout() -> None:
    """Windows 控制台默认 GBK：强制 utf-8，避免中文进度表变成乱码。"""

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover - 老解释器
        pass


def _load() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


def _git_sha() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        ).stdout.strip()
    except Exception:  # pragma: no cover - git may be absent
        return "unknown"


def summary(data: dict) -> dict:
    phases = data["phases"]
    total_days = sum(float(p["days"]) for p in phases)
    done_days = sum(float(p["days"]) * float(p["done"]) for p in phases)
    pct = done_days / total_days * 100 if total_days else 0.0
    rows = []
    for phase in phases:
        days = float(phase["days"])
        done = float(phase["done"])
        rows.append(
            {
                "id": phase["id"],
                "name": phase["name"],
                "days": days,
                "done": done,
                "pct": done * 100,
                "weight_pct": days / total_days * 100 if total_days else 0.0,
                "open_items": [i["label"] for i in phase.get("items", []) if not i["done"]],
            }
        )
    return {
        "pct": round(pct, 1),
        "done_days": round(done_days, 2),
        "total_days": round(total_days, 2),
        "rows": rows,
    }


def _bar(pct: float, width: int = 24) -> str:
    filled = int(round(pct / 100 * width))
    return "[" + "#" * filled + "-" * (width - filled) + "]"


def _render(result: dict) -> None:
    print(f"总进度 {result['pct']:.1f}%  {_bar(result['pct'])}  "
          f"({result['done_days']:.1f}/{result['total_days']:.1f} 人日)")
    print(f"{'阶段':<4}{'权重':>8}  {'完成':>6}  {'占总进度':>8}  说明")
    for row in result["rows"]:
        contrib = row["weight_pct"] * row["done"]
        print(
            f"{row['id']:<4}{row['weight_pct']:>7.1f}%  {row['pct']:>5.1f}%  "
            f"{contrib:>7.1f}%  {row['name']}"
        )
    nxt = [row for row in result["rows"] if row["done"] < 1.0]
    if nxt:
        row = nxt[0]
        print(f"\n下一阶段：{row['id']} {row['name']}（已完成 {row['pct']:.0f}%）")
        for label in row["open_items"]:
            print(f"  - {label}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="append snapshot to progress-log.jsonl")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)
    _utf8_stdout()

    data = _load()
    result = summary(data)
    if args.json:
        print(json.dumps({"sha": _git_sha(), **result}, ensure_ascii=False))
    else:
        _render(result)

    if args.record:
        record = {
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "sha": _git_sha(),
            "pct": result["pct"],
            "phases": {row["id"]: row["done"] for row in result["rows"]},
        }
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        if not args.json:
            print(f"\n已记录到 {LOG.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
