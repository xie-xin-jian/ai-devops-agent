"""P3 审批去阻塞（Phase 3）包。

目前只包含与框架无关的地基：审批状态机、协调器（供 legacy 与 Pydantic AI
共用）、以及"被推迟的工具调用"结果契约。DBOS `@DBOS.step` 的持久化审批
（P3 Step 2）接在 `app/approvals/state.py` 的票据语义之上。
"""
