"""P6：评估用例加载器（YAML → ``EvalCase``）。

``agent/evaluation/cases.py`` 的 ``load_cases()`` 逐字移植：只扫 ``*.yaml``（按文件名排序）、
顶层必须是 list、错误文本与顺序保持一致（``{file}[{index}]: ...``）。区别是
YAML 解析走 PyYAML ``safe_load`` 并允许注入 loader 以便零依赖环境测试。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.evals.cases import EvalCase, validate_cases

__all__ = [
    "CasesLoadError",
    "load_and_validate",
    "load_cases",
    "require_cases",
    "select_cases",
]


class CasesLoadError(ValueError):
    """用例加载/校验失败；``errors`` 保留逐条错误文本。"""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def _yaml_safe_load(text: str) -> Any:
    import yaml

    return yaml.safe_load(text)


def load_cases(
    cases_dir: str | Path,
    *,
    yaml_loader: Callable[[str], Any] | None = None,
) -> tuple[list[EvalCase], list[str]]:
    """读取目录下全部 ``*.yaml``；单个文件损坏不中断其余文件（legacy 同）。"""

    root = Path(cases_dir)
    loader = yaml_loader or _yaml_safe_load
    cases: list[EvalCase] = []
    errors: list[str] = []
    paths = sorted(root.glob("*.yaml"))
    if not paths:
        return [], [f"no case files under {root}"]

    for path in paths:
        try:
            data = loader(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - YAML/IO 错误都收进 errors
            errors.append(f"{path.name}: invalid YAML: {exc}")
            continue
        if not isinstance(data, list):
            errors.append(f"{path.name}: top level must be a list")
            continue
        for index, item in enumerate(data):
            if not isinstance(item, dict):
                errors.append(f"{path.name}[{index}]: case must be a mapping")
                continue
            try:
                cases.append(
                    EvalCase.from_mapping(item, source=f"{path.name}[{index}]")
                )
            except (TypeError, ValueError) as exc:
                errors.append(f"{path.name}[{index}]: {exc}")
    return cases, errors


def load_and_validate(
    cases_dir: str | Path,
    fixtures_dir: str | Path,
    *,
    yaml_loader: Callable[[str], Any] | None = None,
) -> tuple[list[EvalCase], list[str]]:
    """加载 + 规则校验；错误顺序与 legacy ``load()`` 相同（解析错在前，校验错在后）。"""

    cases, errors = load_cases(cases_dir, yaml_loader=yaml_loader)
    errors.extend(validate_cases(cases, fixtures_dir))
    return cases, errors


def require_cases(
    cases_dir: str | Path,
    fixtures_dir: str | Path,
    *,
    yaml_loader: Callable[[str], Any] | None = None,
) -> list[EvalCase]:
    """加载并校验，任何错误都抛 :class:`CasesLoadError`（对应 legacy ``ValueError``）。"""

    cases, errors = load_and_validate(cases_dir, fixtures_dir, yaml_loader=yaml_loader)
    if errors:
        raise CasesLoadError(errors)
    return cases


def select_cases(
    cases: list[EvalCase],
    *,
    categories: tuple[str, ...] | list[str] = (),
    case_ids: tuple[str, ...] | list[str] = (),
    tags: tuple[str, ...] | list[str] = (),
) -> list[EvalCase]:
    """按 category / case id / tags 过滤；空结果抛 ``ValueError``（legacy 同）。"""

    selected = list(cases)
    if categories:
        allowed = set(categories)
        selected = [case for case in selected if case.category in allowed]
    if case_ids:
        allowed_ids = set(case_ids)
        selected = [case for case in selected if case.id in allowed_ids]
    if tags:
        allowed_tags = set(tags)
        selected = [
            case for case in selected if allowed_tags.intersection(case.tags)
        ]
    if not selected:
        raise ValueError("no evaluation cases selected")
    return selected
