"""P5 6c：技能加载与工具化测试。"""

from __future__ import annotations

from pathlib import Path

from app.skills.loader import (
    SkillRegistry,
    parse_frontmatter,
    skills_dir_from_env,
)


def _skill(root: Path, dirname: str, manifest: str) -> None:
    directory = root / dirname
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(manifest, encoding="utf-8")


def test_parse_frontmatter_variants():
    meta, body = parse_frontmatter("---\nname: demo\ndescription: says hi\n---\n# Body\ntext\n")
    assert meta == {"name": "demo", "description": "says hi"}
    assert body == "# Body\ntext"

    meta, body = parse_frontmatter("no front matter")
    assert meta == {} and body == "no front matter"

    meta, body = parse_frontmatter("---\nunclosed")
    assert meta == {} and body == "---\nunclosed"

    meta, body = parse_frontmatter("---\n[bad, yaml\n---\nbody")
    assert meta == {} and body == "body"


def test_scan_registry_and_texts(tmp_path):
    _skill(tmp_path, "alpha", "---\nname: alpha-skill\ndescription: first skill\n---\n# Alpha\nbody")
    _skill(tmp_path, "beta", "# Beta heading\nmore text")
    (tmp_path / "not-a-skill").mkdir()
    (tmp_path / "stray.md").write_text("ignored", encoding="utf-8")

    registry = SkillRegistry(tmp_path)
    registry.scan()
    assert set(registry.skills) == {"alpha-skill", "beta"}
    assert registry.skills["beta"]["description"] == "Beta heading"
    assert registry.skills["alpha-skill"]["content"].startswith("---\nname: alpha-skill")

    # 目录名排序：alpha 在 beta 之前
    assert registry.list_skills() == (
        "- alpha-skill: first skill\n- beta: Beta heading"
    )
    assert registry.load_skill("alpha-skill") == registry.skills["alpha-skill"]["content"]
    assert registry.load_skill("missing") == "Skill not found: missing. Available: alpha-skill, beta"


def test_empty_registry_and_rescan(tmp_path):
    registry = SkillRegistry(tmp_path)
    registry.scan()
    assert registry.list_skills() == "(no skills found)"
    assert registry.load_skill("x") == "Skill not found: x. Available: (none)"

    _skill(tmp_path, "gamma", "---\nname: gamma\n---\nbody")
    registry.scan()
    assert list(registry.skills) == ["gamma"]
    registry.scan()
    assert list(registry.skills) == ["gamma"]


def test_missing_directory_and_env(tmp_path):
    registry = SkillRegistry(tmp_path / "nope")
    assert registry.scan() == {}
    assert skills_dir_from_env({}) == Path.cwd() / "skills"
    assert skills_dir_from_env({"SKILLS_DIR": str(tmp_path)}) == tmp_path


def test_tools_and_toolset_expose_two_skill_tools(tmp_path):
    _skill(tmp_path, "alpha", "---\nname: alpha\ndescription: first\n---\nbody")
    registry = SkillRegistry(tmp_path)
    registry.scan()

    tools = registry.tools()
    assert {tool.name for tool in tools} == {"list_skills", "load_skill"}

    toolset = registry.toolset()
    assert isinstance(toolset, object)
    assert toolset is not None
