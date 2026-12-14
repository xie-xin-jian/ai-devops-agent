"""Legacy tool execution binding inventory (zero-dependency contract).

`scripts/tool_bindings.py --write` statically resolves, for every tool the
legacy runtime can execute, which function actually runs it:

* the four top-level ``*_TOOL_HANDLERS`` maps in ``agent/tools/shell.py``,
  ``agent/tools/ops.py``, ``agent/tools/file_tools.py`` and
  ``agent/targets/tools.py`` (module-level ``dict`` literals mapping tool name
  to a function defined in that module), and
* the business mixins (``MemoryToolsMixin`` etc.) that register closures via
  ``self.tool_registry.register_many(tools, handlers)`` where ``handlers`` is
  a local ``dict`` of nested ``def``s or ``lambda`` expressions.

The snapshot is the machine-checkable "everything else stays" list for the
P1/P2 registration migration: a new Pydantic AI tool must call the *same*
handler (or a documented replacement) with the same execution mode, so the
side-effect path, target-id injection and error surface do not drift.

Diagnostics only need the standard library, so this module must stay
importable without FastAPI / pydantic / SQLAlchemy installed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BINDINGS_PATH = Path(__file__).with_name("bindings.json")

#: Runtime modes a tool can have in the legacy executor.
MODE_HANDLER = "handler"
MODE_SANDBOX = "sandbox"
MODE_BASH = "bash"
MODE_TARGET = "target"
MODES = (MODE_HANDLER, MODE_SANDBOX, MODE_BASH, MODE_TARGET)

#: How the handler callable is defined in the legacy source.
KIND_MODULE = "module_function"
KIND_NESTED = "nested_function"
KIND_LAMBDA = "lambda"
KINDS = (KIND_MODULE, KIND_NESTED, KIND_LAMBDA)


class BindingsError(RuntimeError):
    """The binding inventory is missing, stale or internally inconsistent."""


@dataclass(frozen=True)
class ToolBinding:
    name: str
    batch: str
    mode: str
    handler_kind: str
    handler_module: str
    handler_function: str
    handler_line: int
    handler_expression: str
    target_id_injected: bool
    read_only: bool
    risk_level: str
    requires_approval: bool
    sandbox_required: bool
    timeout_seconds: float

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> "ToolBinding":
        return cls(
            name=name,
            batch=str(data["batch"]),
            mode=str(data["mode"]),
            handler_kind=str(data["handler_kind"]),
            handler_module=str(data["handler_module"]),
            handler_function=str(data.get("handler_function", "")),
            handler_line=int(data["handler_line"]),
            handler_expression=str(data.get("handler_expression", "")),
            target_id_injected=bool(data.get("target_id_injected", False)),
            read_only=bool(data.get("read_only", False)),
            risk_level=str(data.get("risk_level", "low")),
            requires_approval=bool(data.get("requires_approval", False)),
            sandbox_required=bool(data.get("sandbox_required", False)),
            timeout_seconds=float(data.get("timeout_seconds", 0)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch": self.batch,
            "mode": self.mode,
            "handler_kind": self.handler_kind,
            "handler_module": self.handler_module,
            "handler_function": self.handler_function,
            "handler_line": self.handler_line,
            "handler_expression": self.handler_expression,
            "target_id_injected": self.target_id_injected,
            "read_only": self.read_only,
            "risk_level": self.risk_level,
            "requires_approval": self.requires_approval,
            "sandbox_required": self.sandbox_required,
            "timeout_seconds": self.timeout_seconds,
        }

    @property
    def handler_ref(self) -> str:
        """Human/file reference: ``module.py:function`` or ``module.py:<lambda>``."""
        module = self.handler_module
        if self.handler_kind == KIND_LAMBDA:
            return f"{module}:<lambda@{self.handler_line}>"
        return f"{module}:{self.handler_function}"


@dataclass(frozen=True)
class Bindings:
    static_tools: int
    dynamic_prefix: str
    execution_contract: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, ToolBinding] = field(default_factory=dict)
    generated_from: tuple[str, ...] = ()

    def get(self, name: str) -> ToolBinding | None:
        return self.tools.get(str(name or ""))


def load(path: Path | str = DEFAULT_BINDINGS_PATH) -> Bindings:
    """Load the binding snapshot, raising :class:`BindingsError` on bad data."""
    target = Path(path)
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:  # pragma: no cover - operator error path
        raise BindingsError(f"binding snapshot not found: {target}") from exc
    except json.JSONDecodeError as exc:
        raise BindingsError(f"binding snapshot is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("tools"), dict):
        raise BindingsError("binding snapshot must be an object with a 'tools' object")
    tools: dict[str, ToolBinding] = {}
    for name, entry in raw["tools"].items():
        if not isinstance(entry, dict):
            raise BindingsError(f"binding entry for {name!r} must be an object")
        try:
            binding = ToolBinding.from_dict(name, entry)
        except (KeyError, TypeError, ValueError) as exc:
            raise BindingsError(f"binding entry for {name!r} is incomplete: {exc}") from exc
        if binding.mode not in MODES:
            raise BindingsError(f"binding for {name!r} has unknown mode {binding.mode!r}")
        if binding.handler_kind not in KINDS:
            raise BindingsError(
                f"binding for {name!r} has unknown handler_kind {binding.handler_kind!r}"
            )
        tools[str(name)] = binding
    return Bindings(
        static_tools=int(raw.get("static_tools", len(tools))),
        dynamic_prefix=str(raw.get("dynamic_prefix", "mcp__")),
        execution_contract=dict(raw.get("execution_contract") or {}),
        tools=tools,
        generated_from=tuple(raw.get("generated_from") or ()),
    )


def check_catalog(
    bindings: Bindings,
    catalog_tools: Iterable[Mapping[str, Any]],
) -> list[str]:
    """Return contract violations between a binding snapshot and the catalog."""
    catalog = {str(tool["name"]): tool for tool in catalog_tools}
    problems: list[str] = []
    for name in sorted(set(catalog) - set(bindings.tools)):
        problems.append(f"tool {name!r} has no execution binding")
    for name in sorted(set(bindings.tools) - set(catalog)):
        problems.append(f"binding {name!r} is not a catalog tool")
    for name, binding in sorted(bindings.tools.items()):
        tool = catalog.get(name)
        if tool is None:
            continue
        for key in ("read_only", "risk_level", "requires_approval", "sandbox_required"):
            expected = tool.get(key)
            if expected is not None and getattr(binding, key) != expected:
                problems.append(
                    f"{name!r}: {key} drifted (binding={getattr(binding, key)!r}, "
                    f"catalog={expected!r})"
                )
        if binding.mode == MODE_SANDBOX and not binding.sandbox_required:
            problems.append(f"{name!r}: sandbox mode but sandbox_required is false")
        if binding.mode == MODE_TARGET and not binding.target_id_injected:
            problems.append(f"{name!r}: target mode must inject target_id")
        if binding.mode != MODE_TARGET and binding.target_id_injected:
            problems.append(f"{name!r}: only target tools inject target_id")
    return problems


def resolve_handler_line(
    module: str,
    function: str,
    repo_root: Path | str = DEFAULT_REPO_ROOT,
) -> int | None:
    """Return the 1-based ``def`` line of ``function`` inside ``module``."""
    module_path = Path(repo_root) / module
    if not module_path.is_file() or not function:
        return None
    text = module_path.read_text(encoding="utf-8-sig")
    pattern = re.compile(
        r"^[ \t]*(?:async[ \t]+)?def[ \t]+"
        + re.escape(function)
        + r"[ \t]*\(",
        re.MULTILINE,
    )
    match = pattern.search(text)
    return None if match is None else text.count("\n", 0, match.start()) + 1


__all__ = [
    "DEFAULT_BINDINGS_PATH",
    "DEFAULT_REPO_ROOT",
    "KIND_LAMBDA",
    "KIND_MODULE",
    "KIND_NESTED",
    "KINDS",
    "MODE_BASH",
    "MODE_HANDLER",
    "MODE_SANDBOX",
    "MODE_TARGET",
    "MODES",
    "Bindings",
    "BindingsError",
    "ToolBinding",
    "check_catalog",
    "load",
    "resolve_handler_line",
]
