"""Token 用量与成本估算契约。

数字必须与 legacy ``AgentPipeline`` 完全一致：``_record_usage`` 按调用累计
``calls/input/output/cache_read/cache_write``，``_estimate_usage_cost`` 按
"每百万 token 单价"折算人民币，``_usage_summary`` 再加 ``compactions`` 并把
成本四舍五入到 4 位。

换框架后这份计算通常由框架的 usage 对象提供——但我们的账本口径（字段名、
舍入、单位）是给用户和数据库看的，所以留在本地，框架只负责把原始字段喂进来。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 与 agent/platform/config.py 的常量保持一致（Opus 档口语化价格）。
PRICE_INPUT_PER_M = 2.0
PRICE_OUTPUT_PER_M = 8.0
PRICE_CACHE_HIT_PER_M = 0.5


@dataclass(frozen=True)
class Usage:
    """一次模型调用的原始用量（框架的 usage 对象转成这个形状）。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    @classmethod
    def from_any(cls, usage: Any) -> "Usage | None":
        if usage is None:
            return None
        return cls(
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            cache_read_input_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
            cache_creation_input_tokens=int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
        )

    @classmethod
    def from_run_usage(cls, usage: Any) -> "Usage | None":
        """转换 ``pydantic_ai.usage.RunUsage``（含 cache_read_tokens/cache_write_tokens）。"""
        if usage is None:
            return None
        return cls(
            input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
            output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
            cache_read_input_tokens=int(getattr(usage, "cache_read_tokens", 0) or 0),
            cache_creation_input_tokens=int(getattr(usage, "cache_write_tokens", 0) or 0),
        )


@dataclass
class UsageTotals:
    calls: int = 0
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def add(self, usage: Usage) -> None:
        self.calls += 1
        self.input += usage.input_tokens
        self.output += usage.output_tokens
        self.cache_read += usage.cache_read_input_tokens
        self.cache_write += usage.cache_creation_input_tokens

    def est_cost_cny(
        self,
        *,
        input_per_m: float = PRICE_INPUT_PER_M,
        output_per_m: float = PRICE_OUTPUT_PER_M,
        cache_hit_per_m: float = PRICE_CACHE_HIT_PER_M,
    ) -> float:
        return (
            self.input / 1_000_000 * input_per_m
            + self.output / 1_000_000 * output_per_m
            + self.cache_read / 1_000_000 * cache_hit_per_m
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "input": self.input,
            "output": self.output,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
        }

    def summary(self, compactions: int = 0) -> dict[str, Any]:
        """与 legacy ``_usage_summary()`` 的返回字典逐字段一致。"""
        return {
            **self.as_dict(),
            "est_cost_cny": round(self.est_cost_cny(), 4),
            "compactions": int(compactions),
        }


@dataclass
class RunUsageLedger:
    """一次 run 的累计账本：每次模型调用 ``record(usage)`` 一次。"""

    totals: UsageTotals = field(default_factory=UsageTotals)

    def record(self, usage: Usage | None) -> float:
        if usage is None:
            return 0.0
        before = self.totals.est_cost_cny()
        self.totals.add(usage)
        return self.totals.est_cost_cny() - before

    def record_aggregate(self, usage: Usage | None, *, calls: int = 1) -> float:
        """记一次 run 的聚合用量（pydantic-ai 的 ``RunUsage`` 是整次 run 汇总）。"""
        if usage is None:
            return 0.0
        before = self.totals.est_cost_cny()
        self.totals.calls += max(0, int(calls))
        self.totals.input += usage.input_tokens
        self.totals.output += usage.output_tokens
        self.totals.cache_read += usage.cache_read_input_tokens
        self.totals.cache_write += usage.cache_creation_input_tokens
        return self.totals.est_cost_cny() - before

    def summary(self, compactions: int = 0) -> dict[str, Any]:
        return self.totals.summary(compactions)
