"""P5 6c：技能加载与工具化。

对应 legacy ``agent/platform/skill.py``：

* 扫描目录：只接受子目录里的 ``SKILL.md``，按目录名排序；
* frontmatter：``---`` 包裹的 YAML，解析失败按空 map 处理，正文取 ``parts[2].strip()``；
* ``name`` 缺省用目录名，``description`` 缺省用正文首行去掉 ``#``；
* ``list_skills()`` / ``load_skill(name)`` 的返回文案逐字一致；
* ``content`` 保存原始文件全文（legacy 同）。

YAML 优先用 PyYAML（存在时行为完全一致）；不可用时退化为只解析 ``key: value``
的单行 frontmatter，保证零依赖环境里注册表仍可用。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

__all__ = [
    "DEFAULT_FRONTMATTER_ERROR",
    "SkillRegistry",
    "parse_frontmatter",
    "skills_dir_from_env",
]

DEFAULT_FRONTMATTER_ERROR = "yaml unavailable; falling back to simple key: value parsing"


def _load_yaml(text: str) -> tuple[dict[str, Any], bool]:
    try:
        import yaml
    except ImportError:  # pragma: no cover - 有 PyYAML 的环境不会走到
        meta: dict[str, Any] = {}
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, _, value = stripped.partition(":")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            meta[key.strip()] = value
        return meta, True
    try:
        loaded = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 - legacy 捕获 yaml.YAMLError 后按空 map 处理
        return {}, False
    return (loaded if isinstance(loaded, dict) else {}), False


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """返回 (frontmatter map, 正文)；与 legacy ``_parse_frontmatter`` 一致。"""

    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta, _ = _load_yaml(parts[1])
    return meta, parts[2].strip()


def skills_dir_from_env(environ: dict[str, str] | None = None) -> Path:
    """技能目录：``SKILLS_DIR`` 环境变量优先，否则 ``<cwd>/skills``（legacy 同）。"""

    env = os.environ if environ is None else environ
    raw = env.get("SKILLS_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path.cwd() / "skills"


class SkillRegistry:
    """技能注册表（实例化版本，不再依赖 import 期副作用）。"""

    def __init__(self, skills_dir: str | Path | None = None) -> None:
        self.skills_dir = Path(skills_dir) if skills_dir is not None else skills_dir_from_env()
        self.skills: dict[str, dict[str, Any]] = {}

    # legacy 模块级名字的别名
    @property
    def registry(self) -> dict[str, dict[str, Any]]:
        return self.skills

    def scan(self) -> dict[str, dict[str, Any]]:
        """重新扫描目录；目录不存在时清空（legacy 同）。"""

        self.skills.clear()
        root = self.skills_dir
        if not root.exists():
            return self.skills
        for directory in sorted(root.iterdir()):
            if not directory.is_dir():
                continue
            manifest = directory / "SKILL.md"
            if not manifest.exists():
                continue
            raw = manifest.read_text(encoding="utf-8")
            meta, _ = parse_frontmatter(raw)
            name = str(meta.get("name", directory.name))
            desc = str(meta.get("description", raw.split("\n")[0].lstrip("#").strip()))
            self.skills[name] = {
                "name": name,
                "description": desc,
                "content": raw,
            }
        return self.skills

    # ---- 工具化的方法（docstring 即 Pydantic AI 工具描述） ----
    def list_skills(self) -> str:
        """List all available skills."""

        if not self.skills:
            return "(no skills found)"
        return "\n".join(
            f"- {skill['name']}: {skill['description']}"
            for skill in self.skills.values()
        )

    def load_skill(self, name: str) -> str:
        """Load a specific skill's full content into context."""

        skill = self.skills.get(name)
        if not skill:
            available = ", ".join(self.skills.keys()) or "(none)"
            return f"Skill not found: {name}. Available: {available}"
        return skill["content"]

    # ---- 工具化 ----
    def tools(self) -> list[Any]:
        """返回两个 Pydantic AI ``Tool``（列表/加载），供工具注册器合并。"""

        from pydantic_ai import Tool

        return [
            Tool(self.list_skills, name="list_skills"),
            Tool(self.load_skill, name="load_skill"),
        ]

    def toolset(self) -> Any:
        """返回含 ``list_skills`` / ``load_skill`` 的 ``FunctionToolset``。"""

        from pydantic_ai.toolsets import FunctionToolset

        return FunctionToolset(tools=self.tools())
