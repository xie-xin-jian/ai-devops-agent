# app/db/migrations

Phase 0 **不**在这里放 Alembic 目录。当前迁移仍是仓库根部的 `alembic/`
（`alembic.ini: script_location = alembic`，6 个 revision），原因有两条：

1. 迁移属于部署面：现在切目录等于让所有部署脚本、CI、文档的路径同时失效，
   收益为零；
2. `docs/06-DB迁移方案.md` §2 要求 DBOS 系统表与应用表**分库**、并用
   `include_object` 过滤 `dbos_*`。这件事必须和 DBOS 首次启动（Phase 4）
   一起做，单独提前改环境只会制造一个"看起来对但没人验证"的 env.py。

## Phase 4 接手清单

- [ ] `context.configure(target_metadata=app.db.models.metadata(), include_schemas=False, ...)`
      —— 见方案 §2 的 `include_object` 片段；
- [ ] 系统库独立 `dbos_system`（或同库 `dbos` schema），应用账号仅有 `CREATE`/`USAGE`；
- [ ] 基线 revision 的 `downgrade()` 必须真正可执行（CI：`upgrade → downgrade → upgrade`）；
- [ ] 新索引一律 `CONCURRENTLY`，且单独一个 revision（事务外执行）；
- [ ] 只加列不删列、不改类型、不改名（方案 §4 五条硬规则）。

## 与契约快照的关系

任何会改变列/可空性/唯一约束的 schema 改动，都必须同时更新
`contracts/golden/schema.json`（`python scripts/schema_snapshot.py --write`），
否则 `python scripts/selfcheck.py` 的 `db-schema` 项会失败 —— 这是刻意的闸门。
