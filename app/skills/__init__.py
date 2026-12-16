"""P5 6c：技能注册表（``agent/platform/skill.py`` 的框架化移植）。

差异只在"何时扫描"和"工具化"：legacy 在 import 时扫描一次 ``SKILLS_DIR``，并把
``list_skills`` / ``load_skill`` 挂成普通函数；这里的 :class:`SkillRegistry` 由
组合根显式扫描/重载，并可通过 :meth:`SkillRegistry.toolset` 变成 Pydantic AI
``FunctionToolset``（或由 :func:`skill_tools` 返回可直接并入 Agent 的工具列表）。
"""

from app.skills.loader import (
    DEFAULT_FRONTMATTER_ERROR,
    SkillRegistry,
    parse_frontmatter,
    skills_dir_from_env,
)

__all__ = [
    "DEFAULT_FRONTMATTER_ERROR",
    "SkillRegistry",
    "parse_frontmatter",
    "skills_dir_from_env",
]
