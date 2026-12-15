# 17 · PostgreSQL 双库适配（SQLite 保留 + PG 可选，达梦兼容）

> 状态：代码适配完成（2026-12-14）。用户决定改用 PostgreSQL，SQLite 保留作开发/演示/测试，
> 达梦代码路径**保留兼容、不再主推**。三者靠 `DATABASE_URL` 前缀切换，业务代码零改动。

---

## 1. 怎么切

只改 `.env` 的 `DATABASE_URL`（和必要的 `PG_TIMEZONE`），不碰源码：

```ini
# SQLite —— 本机开发、测试、演示（零外部依赖）
DATABASE_URL=sqlite:///D:/.../app-data/zhiyu.db

# PostgreSQL —— 目标环境可选（psycopg 3）
DATABASE_URL=postgresql+psycopg://zhiyu:<密码>@127.0.0.1:5432/zhiyu
PG_TIMEZONE=UTC

# 达梦 —— 保留兼容，驱动需从 DM_HOME 安装介质获取
DATABASE_URL=dm+dmPython://AIASSISTANT:<密码>@192.168.1.111:5236
DM_SCHEMA=AIASSISTANT
```

判定逻辑在 `app/core/config.py`，由 `make_url().get_backend_name()` 自动识别：
- `is_sqlite` / `is_postgres` / `is_dm` 三个属性；
- `db_schema`：**只有达梦**返回 `AIASSISTANT`，SQLite 与 PG 均返回 `None`（PG 走 public schema）。
  这一点是关键——若 PG 也套 `AIASSISTANT`，会在 public 之外凭空建一套表。

---

## 2. 代码改动清单

| 文件 | 改动 |
|---|---|
| `app/core/config.py` | 新增 `is_postgres` / `is_dm`；`db_schema` 改为只对达梦生效；新增 `PG_TIMEZONE=UTC` |
| `app/core/database.py` | 引擎分支支持 psycopg；PG 连接钩子执行 `SET TIME ZONE 'UTC'`；驱动错误提示按方言区分 |
| `requirements.txt` | 新增 `psycopg[binary]==3.2.9`（离线 wheel 需一并下载） |
| `alembic/versions/0010_general_kb.py` | 系统账号插入改为按 `context.is_offline_mode()` 分支：离线用 `INSERT ... WHERE NOT EXISTS`（PG/SQLite 可渲染），在线仍先查后插（达梦兼容） |
| `tests/test_dm_compat.py` | schema 断言改为按方言分支；新增三方言 `db_schema` 判定用例 |
| `tests/test_fault_injection.py` | 达梦 mock 补 `is_postgres=False` |

**没改的**：所有业务 ORM、查询、JSONText（存 TEXT）、向量存储（`LargeBinary` → PG 的 `BYTEA`）、
其余 9 个迁移（都是方言无关的 `create_table`/`add_column`/`batch_alter_table`）。

---

## 3. 已验证

| 项 | 结果 |
|---|---|
| SQLite 全量 pytest | **323 passed / 3 skipped**（3 skip 为 PG 实机门控），ruff 全绿 |
| SQLite 在线迁移 | `alembic upgrade head` → `0010_general_kb (head)`，全新库通过 |
| **PG 离线迁移** | `DATABASE_URL=postgresql+psycopg://... alembic upgrade head --sql` → 424 行 SQL，全部渲染成功 |
| PG 建表类型 | `embedding BYTEA`、`created_at TIMESTAMP WITHOUT TIME ZONE DEFAULT now()`、`enabled BOOLEAN`，符合预期 |
| PG 系统账号幂等插入 | 离线脚本输出 `INSERT ... SELECT ... WHERE NOT EXISTS`，幂等 |
| PG 实机门控测试 | `tests/test_postgres_integration.py`：无 `PG_TEST_URL` 时 skip，有则跑迁移+类型+事务回滚+JSON 往返 |
| PG 自检脚本 | `scripts/verify_pg.py` 纳入项目：连库、`show timezone`、版本、20 表、BYTEA/BOOLEAN、事务写后回滚 |
| ruff / tsc / eslint | 全绿 |

**未验证（需目标机实做）**：
- **PG 实机连接与 `alembic upgrade head`**：本机未装 psycopg、无 PG 实例。
- **达梦离线 `--sql`**：本机无 dmSQLAlchemy 方言（`KeyError: 'dm'`），属已知环境限制；
  达梦在线路径代码未改，保持原样。
- **`now()` 时区语义**：靠 `PG_TIMEZONE=UTC` 连接钩子保证 `TIMESTAMP WITHOUT TIME ZONE` 落 UTC-naive，
  目标机需确认 PG 账号允许 `SET TIME ZONE`（一般都允许；若不允许，改在库级设 `timezone=UTC`）。

---

## 4. PG 部署步骤（目标机）

### 4.1 两种拓扑，二选一

**A. PG 进 Docker（推荐，离线包需含 `postgres:16-alpine` 镜像）**

项目已提供 `docker-compose.pg.yml` 覆盖层,与 `docker-compose.deploy.yml` 叠加使用:

```bash
# .env 里（注意：容器内的 DATABASE_URL 来自 env_file: .env，不是 compose 的 --env-file）
PG_DB=zhiyu
PG_USER=zhiyu
PG_PASSWORD=<与 DATABASE_URL 一致>
DATABASE_URL=postgresql+psycopg://zhiyu:<密码>@postgres:5432/zhiyu
PG_TIMEZONE=UTC

docker compose -f docker-compose.yml -f docker-compose.deploy.yml \
  -f docker-compose.pg.yml up -d --no-build
```
`@postgres:5432` 是 compose 内网服务名。覆盖层已给 api/worker/beat 加 `depends_on: postgres(service_healthy)`。

**B. PG 在宿主机或独立机**

```ini
DATABASE_URL=postgresql+psycopg://zhiyu:<密码>@<宿主机IP>:5432/zhiyu
```
- PG 需监听 `0.0.0.0`,`pg_hba.conf` 放行 Docker 网段;
- 若 PG 就在 Docker 宿主机,可写 `host.docker.internal:5432`(compose 已给 api/worker 加 `host-gateway`;
  **beat 服务未加**,其连库失败不影响 API,但要让 beat 也用 PG 就手动补一条 extra_hosts);
- 不需要 `docker-compose.pg.yml`。

### 4.2 建库与启动

```sql
-- DBA 执行；库级固定 UTC，避免迁移连接不经过应用钩子时漂移
CREATE USER zhiyu WITH PASSWORD '...';
CREATE DATABASE zhiyu OWNER zhiyu;
ALTER DATABASE zhiyu SET timezone TO 'UTC';   -- 双保险，见下方 P2-1
```
容器入口 `docker-start.sh` 会自动 `alembic upgrade head`（`alembic/env.py` 也已对 PG 连接执行 `SET TIME ZONE`,与运行时一致）;手工部署则显式执行一次。

### 4.3 实机自检（上线前必做）

```bash
# 把脚本拷进 api 容器跑：连库/时区/版本/20表/BYTEA/BOOLEAN/事务写后回滚/JSON 往返
docker cp server/scripts/verify_pg.py $(docker compose ps -q api):/tmp/verify_pg.py
docker compose exec api python /tmp/verify_pg.py

# 门控 pytest（本机开发时无 PG_TEST_URL 自动跳过，目标机设置后跑真实迁移+CRUD）
PG_TEST_URL=postgresql+psycopg://zhiyu:<密码>@postgres:5432/zhiyu \
  pytest -q server/tests/test_postgres_integration.py
```
再走业务验收：`/health` → 登录 → 建分类/KB → 上传 → 检索 → 通用对话引用。

**可选审阅**：`alembic upgrade head --sql` 可生成静态 SQL 给 DBA 过目。

### 4.4 时区双保险

应用引擎与 alembic 连接都会执行 `SET TIME ZONE 'UTC'`;再加库级 `ALTER DATABASE ... SET timezone TO 'UTC'`
是为了覆盖 DBA 手工用其他客户端连库执行 SQL 的场景。`PG_TIMEZONE` 已在配置层做格式校验,拒绝引号等非法字符。

---

## 5. 与 pgvector 的关系

当前向量走 `BYTEA` + numpy 精确检索，三方言一致，不依赖 PG 扩展。
PG 上若将来要上 pgvector，属于**可选优化**（换取大规模下的索引检索），
需要新建迁移装扩展、改列类型、改 `vector_store.py`，不在本次双库适配范围。
现有 20k 切片暖查 P95 约 2ms，内网规模够用，不必急着上。

---

## 6. 回滚

切回 SQLite 或达梦只需改 `DATABASE_URL` 并重跑迁移即可，代码无需回滚。
注意**数据在各自库里，不自动互通**——切换前若需迁移历史数据，单独做导出导入。

## 7. 关联文档

- `docs/00`：决策 1 变更登记（D-01）
- `docs/08` / `docs/09`：达梦接入与向量方案（保留兼容）
- `docs/06`：离线制品清单（psycopg wheel 需纳入）
- `docs/16`：本机打包 → 服务器交付


---

## 8. 服务器 env 模板（2026-12-14 镜像验证补充）

新增 `.env.server.example`：**服务器专用,容器内网地址**,不要直接拷本机 `.env`。
本机 `.env` 的 `sqlite:///D:/...` 与 `redis://127.0.0.1:6379/0` 在 Linux 容器里都不可达——
D 盘路径不存在,127.0.0.1 指向容器自身。模板里已改为：

```ini
DATABASE_URL=postgresql+psycopg://...@postgres:5432/zhiyu
REDIS_URL=redis://redis:6379/0
PG_DB=zhiyu
PG_USER=zhiyu
PG_PASSWORD=...
```
并默认 `APP_ENV=production` / `COOKIE_SECURE=true` / `EMBEDDING_FALLBACK=false`,
配合 `docker-compose.deploy.yml` 的 `REDIS_URL` 环境变量覆盖,容器内可达。

**镜像依赖**：`server/requirements.txt` 补 `cryptography==43.0.3`——`app/core/secrets.py`
的 Fernet 依赖它,开发机是间接装上的所以 SQLite 测试没暴露;干净镜像构建后启动会
`ModuleNotFoundError: No module named 'cryptography'`。补上后重建 `yiming-server` 即可。

**构建上下文**：新增 `web/.dockerignore`（排除 node_modules/dist，本机 node_modules 约 167MB），
避免 140MB+ 依赖传进 Docker 构建上下文。


---

## 9. 打包期三处阻断（2026-12-14 11:06 补记）

| 阻断 | 处理 |
|---|---|
| 构建机 `.env` 无 `PG_PASSWORD`，`docker compose config` 报 `required variable PG_PASSWORD is missing` | `scripts/build-bundle.sh` 构建期 `export PG_PASSWORD="${PG_PASSWORD:-build-only-placeholder}"`——打包只构建/导出镜像不连 PG，占位即可；真实密码在服务器 `.env` 填 |
| `COOKIE_SECURE=true` 与 HTTP 80 冲突：Secure cookie 在 HTTP 下不回传，登录后刷新/15 分钟 refresh 失败掉登录 | 新增 `ALLOW_INSECURE_HTTP`（默认 false，生产仍强制 HTTPS）。服务器模板设 `COOKIE_SECURE=false` + `ALLOW_INSECURE_HTTP=true` 并告警日志；上 HTTPS 后改回 |
| 服务器模板模型/嵌入地址仍是 `127.0.0.1`，容器里指向自己，上传(嵌入)和对话(LLM)都会失败 | 模板改 `host.docker.internal`，并加入 `MODEL_HOST_ALLOWLIST` 例外；已验证模板能通过生产守卫 |

已验证：无 PG_PASSWORD 时 compose config 失败、加占位后成功；模板构造的 Settings 通过生产守卫
（backend=postgresql、schema=None、cookie_secure=false、allow_insecure_http=true、
embedding_fallback=false、host.docker.internal 在白名单）。
