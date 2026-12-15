# 知语 AI · 离线本地化平台

当前实现 P0 基础底座：本地注册（工号+邀请码+密保）、登录、刷新令牌旋转、登录限流、密保找回、系统门户、工作室导航、主题与默认落地页持久化、内网身份资料（部门/工号/分机）、管理员用户管理。知识库、应用编排、对话、统计和通知仅保留后续阶段入口。

**内网无邮箱投递**：用户表不含 email，改用部门/工号/内线分机（见 `docs/00` D-10）。`.env` 的 `REGISTRATION_INVITE_CODE` 设了邀请码（当前为 `HlDJg3s0JOJD`），注册时必须填写；清空该项即恢复开放注册。密保答案做了去空白+大小写折叠，中文答案多打空格也能找回。

**管理员**登录后默认进入「用户管理」页（`/admin/users`），头像下拉也有入口；可查看用户列表、改角色/状态、重置密码、删除用户。保护措施：不能降级/停用/删除最后一个管理员，不能操作当前登录账号。普通用户访问管理接口返回 403，前端路由也会拦截。管理员可在「设置 → 登录后默认进入」改回其他页面。

**目标数据库是达梦（DM）**；本机演示可先用 SQLite 顶替，两者通过 `.env` 的 `DATABASE_URL` 一行切换，代码无需改动。Docker/Nginx 文件仅作留档，当前不作为启动方式。

## 目录

- `web/`：React 18 + TypeScript + Vite + Tailwind，视觉来自 `../output/ai-ui-prototype.html`
- `server/`：FastAPI + 同步 SQLAlchemy 2 + Alembic + Celery，当前用 conda base Python 3.13
- `docs/`：数据表、API、达梦接入和验收说明
- `nginx/`、`infra/`、`docker-compose*.yml`：后续容器化留档，当前不使用

## 本机演示启动（SQLite）

**最省事**：在工程根目录用 PowerShell 执行一键启动（自动拉起 Redis、后端、前端）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start-local.ps1
```

脚本会检测端口，已启动的服务不会重复拉起。浏览器打开它提示的地址即可；若 5173 被占用，Vite 会自动切到 5174，以终端显示的地址为准。

### 1. 依赖

- Redis 服务（已验证：`E:\Redis\start.bat`，默认 `redis://127.0.0.1:6379/0`）
- **Python：conda base（`D:\conda\python.exe`，3.13.5）为主解释器**，项目依赖已用清华源装入该环境；项目内 `.venv` 仅作回退
- Node 22；前端依赖放在 `web/`
- SQLite 使用 Python 内置驱动，无需额外安装

### 2. 配置

工程根目录 `.env` 已配好本机演示值（已被 gitignore）：

```text
APP_ENV=development
DATABASE_URL=sqlite:///D:/workbuddy_workspace/spaces/2026_11_20_16-37-16/zhiyu-ai/app-data/zhiyu.db
REDIS_URL=redis://127.0.0.1:6379/0
DM_SCHEMA=AIASSISTANT
```

### 3. 初始化与启动

```bash
cd server
/d/conda/python.exe -m alembic upgrade head
ADMIN_PASSWORD=你的密码 /d/conda/python.exe -m scripts.create_admin
/d/conda/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

> PowerShell 里把 `/d/conda/python.exe` 换成 `D:\conda\python.exe`。本机全部后端命令（测试、迁移、启动）都用 conda base；`scripts/start-local.ps1` 已默认指向它。

后端 8080 端口说明：本机 8000 被 `Manager.exe` 占用，故改用 8080；前端代理已同步指向 8080。

另一个终端启动前端：

```bash
cd web
npm run dev
```

访问 `http://127.0.0.1:5173`，用管理员账号登录，或点击「立即注册」创建自己的本地账号（用户名至少 3 位，密码至少 8 位，密保问题用于找回密码；注册后自动建个人工作区）。前端把 `/api` 代理到 `127.0.0.1:8080`。

开发环境下 Origin 校验放行所有本机来源（任意端口），所以从 VS Code 预览或 WorkBuddy 面板访问也能登录；生产环境仍严格按 `CORS_ORIGINS` 白名单校验。

## 切换到达梦

在能连接达梦的机器上，把 `.env` 的 `DATABASE_URL` 改为：

```text
dm+dmPython://AIASSISTANT:<数据库密码>@192.168.1.111:5236
```

并从达梦安装介质的 `drivers/python` 安装 `dmPython` 与官方方言包 `dmSQLAlchemy`（**PyPI 上没有 `sqlalchemy_dm`，不要用 pip 装**，详见 `docs/08-达梦数据库接入.md`），重新执行 `alembic upgrade head` 与 `create_admin` 即可。方言会自动决定是否使用 `AIASSISTANT` schema。

## 验证

```bash
cd web && npm run build && npm run lint
cd server && /d/conda/python.exe -m pytest -p no:cacheprovider
```

P0 验收只认三件事：本地账号登录、主题刷新后保持、门户与工作室导航闭环。达梦实机连接与迁移必须单独验证；离线从空机安装、Docker 化和断网部署属于后续工作。
