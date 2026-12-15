# P0 API

统一前缀 `/api/v1`，成功响应 `{ "code": 0, "message": "ok", "data": ... }`。

| 方法 | 路径 | 行为 |
|---|---|---|
| POST | /auth/register | 注册本地账号（用户名/显示名/密码/工号/邀请码/密保），自动建设置与工作区；重名或工号重复 409，邀请码错误 403 |
| GET | /auth/registration-config | 公开标志：是否开放注册、是否需要邀请码（读 `app_settings`，`.env` 兜底；`.env ALLOW_SELF_REGISTRATION=false` 强制关闭） |
| POST | /auth/security-question | 按用户名查询密保问题（不发放 token）；双计数限流：IP 200 次/小时 + IP+用户名 10 次/小时 |
| POST | /auth/reset-password | 校验密保答案，返回一次性 reset_token（15 分钟） |
| POST | /auth/confirm-reset | 用一次性 token 改密并使旧会话失效 |
| POST | /auth/login | 本地账号登录，返回 access token 并写 HttpOnly refresh cookie |
| POST | /auth/refresh | 旋转 refresh token，旧 token 立即失效 |
| POST | /auth/logout | 撤销 refresh token 并清 cookie |
| GET | /auth/me | 返回当前用户与设置 |
| GET | /user/profile | 返回当前用户与工作区名称 |
| GET/PATCH | /user/settings | 读取/保存主题、语言、默认落地页 |
| GET | /stats/overview | P0 返回真实零值，后续接入业务表 |
| GET | /admin/users | 管理员：用户列表（含角色/状态/工作区） |
| POST | /admin/users | 管理员：创建用户（无需邀请码/限流）；`password` 省略则返回一次 `initial_password`；用户名/工号重复 409 |
| GET | /admin/invites | 管理员：邀请码列表（仅 `code_hint`，不返回明文） |
| POST | /admin/invites | 管理员：生成邀请码，`{code}` 仅此一次；`max_uses` 1–1000、`expires_in_days` 可选 |
| PATCH | /admin/invites/{id} | 管理员：停用/启用邀请码 |
| GET | /admin/registration-settings | 管理员：`{allow_self_registration, require_invite, active_invite_count}` |
| PATCH | /admin/registration-settings | 管理员：切换自助注册 / 需邀请码（写 `app_settings`） |
| PATCH | /admin/users/{id} | 管理员：改显示名/部门/工号/内线分机/角色/状态，禁止降级或停用最后一个可用管理员；工号重复 409 |
| POST | /admin/users/{id}/reset-password | 管理员：重置指定用户密码（≥8 位） |
| DELETE | /admin/users/{id} | 管理员：删除用户及其关联记录，禁止删除自己与最后一个管理员 |

认证：access token 15 分钟，仅前端内存保存；refresh token 在 Redis 白名单，记住我 1 天/30 天。登录失败按 IP+用户名计数，达到 5 次锁 15 分钟。

Cookie：HttpOnly、SameSite=Lax、path=/api/v1/auth；开发 HTTP 可 `COOKIE_SECURE=false`，生产 HTTPS 必须 true。注册、登录、刷新和登出校验 Origin：开发环境放行 localhost/127.0.0.1/::1 的任意端口（便于 VS Code 预览），生产环境严格按 `CORS_ORIGINS` 白名单。

注册：密码与密保答案均用 Argon2 加盐哈希（`users` 表），用户名格式 `^[A-Za-z0-9_.-]+$`、长度 3–64，密码至少 8 位且不能全同字符。密保答案入库前做归一化（去所有空白 + 大小写折叠），比对时同规则，避免中文答案多打空格导致永久无法找回。**无 email**：内网无投递通道，身份字段改为部门/工号/内线分机（工号唯一）。邀请码由 `REGISTRATION_INVITE_CODE` 控制，留空即开放注册。注册不自动登录，前端跳回登录页并预填用户名，并写审计 `auth.register`（含 `invite_used`）。

管理接口全部经 `get_current_admin` 校验，非管理员返回 403。`default_landing_page=admin` 表示登录后进入用户管理页（仅管理员可选）。

**已知权衡（G7）**：`rotate_refresh_token` 当前用 `GETDEL` 先原子消费旧 token，再查用户状态；若账号在消费后被停用，会留下一个孤儿新 token。P0 单机场景可接受（token 仍受 TTL 限制，且下次请求会校验用户状态并撤销）。P1 若需严格原子，改为 Lua 脚本或"先读→校验→再删"。此权衡在此登记，避免后来人误判为已原子。

### P1 已实现（2026-11-29）

| 方法 | 路径 | 用途 |
|---|---|---|
| GET/POST/PATCH/DELETE | `/knowledge-bases` `/knowledge-bases/{id}` | 知识库 CRUD（owner 隔离，跨用户 404） |
| POST | `/knowledge-bases/{id}/documents` | 上传文档（multipart，PDF/DOCX/MD/TXT，单文件≤20MB） |
| GET | `/knowledge-bases/{id}/documents` | 文档列表（含 status/chunk_count） |
| GET/DELETE | `/documents/{id}` | 文档详情 / 删除 |
| POST | `/documents/{id}/reindex` | 重新解析索引 |
| GET | `/tasks/{id}` | 解析任务进度 |
| POST | `/retrieval/search` | 精确余弦检索，返回 chunk/page_no/score |
| GET/POST/PATCH/DELETE | `/model-providers` `/model-providers/{id}` | 供应商管理（api_key Fernet 加密、SSRF 白名单） |
| POST | `/model-providers/{id}/health` | 连通性检查 |
| POST | `/models/discover` | 从 OpenAI 兼容 `/v1/models` 拉取并落库 |
| GET/POST/PATCH/DELETE | `/models` `/models/{id}` | 模型管理，支持 `?capability=LLM` 过滤 |

**权限**：`/model-providers`、`/models` 的**写操作（POST/PATCH/DELETE、health、discover）仅管理员**，普通成员 403；读操作全员可用（P2 编辑器要选模型）。`/model-providers/{id}/health` 30 秒内同供应商去重（429）。

嵌入模型由后端配置（`EMBEDDING_*`），不进模型列表。未配真实端点时默认用确定性 fake embedding（`EMBEDDING_FALLBACK=true`），非语义，仅供离线演示；`/health` 的 `data.embedding` 返回 `fake|real`，生产环境 `EMBEDDING_FALLBACK=true` 会拒绝启动。上传支持 `.pdf/.docx/.md/.txt`（文档）、`.xlsx/.xls/.csv`（表格）、`.pptx`（演示文稿）、`.html/.htm`（网页）、`.wps/.et/.dps`（WPS 文字/表格/演示）；旧版 `.doc` 返回 400 提示另存为 docx，单文件≤20MB。WPS 新版文件（docx/xlsx/pptx 内核）按 zip 内标记嗅探后走对应解析器，**老版 OLE2 二进制暂不支持，提示另存为新格式**。表格按工作表分页、PPT 按幻灯片分页，均转为可检索文本。解析依赖 `openpyxl`/`xlrd`/`python-pptx`（见 requirements）；缺依赖时对应文档置 failed 并提示安装，不影响其他文档。扫描件 PDF 明确返回 failed（需二期 OCR），错误信息不回显服务器路径。接口变更后必须重跑 `npm run codegen`。

### P2 应用与对话（已实现）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | `/assistants` | 我的应用列表 / 创建（默认 draft） |
| GET/PATCH/DELETE | `/assistants/{id}` | 详情 / 修改 / 删除（删除后会话保留） |
| POST | `/assistants/{id}/publish` `/unpublish` | 发布 / 撤回；发布前必须绑定模型 |
| POST | `/assistants/{id}/preview` | 调试预览（SSE），不落库、不产生会话 |
| POST/GET | `/assistants/{id}/sessions` | 开会话（仅 published）/ 历史会话列表 |
| GET/PATCH/DELETE | `/sessions/{id}` | 会话详情 / 改名 / 删除（显式清理子表） |
| GET | `/sessions/{id}/messages` | 消息记录（含引用，支持 `before`/`limit` 分页） |
| POST | `/sessions/{id}/chat` | SSE 对话：reference/delta/reasoning/compact/done/error |

SSE 事件见 `docs/11-P2方案.md` §4.2。模型不可用前置校验返回 400 中文提示，不再断流；access token 过期时前端 SSE 自动续期。

**已移除**：会话分享 `/charts`（用户决策彻底不做，`placeholders.py` 不再保留 501 兜底，访问返回 404）；通用对话页已由占位改为真实功能，见下。

**模型参数约束**（F2-07）：管理员可通过 `PATCH /models/{id}` 的 `params` 为模型预置默认参数，作为工作室参数分层的下层。部分推理模型参数受限（实测 Kimi K3.1 Pro 仅接受 `temperature=1`、`top_p=0.95`），预置后应用无需逐个手改。compact 摘要复用会话实际生效参数，不再用固定通用参数。上游 4xx 的错误 message 截断去敏后透传到 SSE `error` 事件与日志。

**参数范围**（2026-12-09 更新）：`temperature` 0–1.5（默认 0.7）、`top_p` 0.05–1（默认 0.9）、`max_tokens` 64–**32768**（默认 2048，原上限 8192）。越界返回 422，`data` 为字段级明细（`loc`/`msg`），前端映射为中文提示。为避免撑爆 65k 窗口，工作室对话按 `max_tokens` 反推输入预算裁剪历史（`app/core/context_budget.py`），输出上限越大保留的历史越少；通用对话本次不改。

**429 退避**（F2-09）：流式请求遇 429 最多重试 2 次（指数退避 1s/2s），仅在首 token 之前；已产出内容不重试，避免重复。

### P3 统计、设置与通用对话（已实现 2026-12-08）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/stats/overview` | 改为真实聚合：assistants / knowledge_bases / documents / monthly_conversations / local_model_calls，均按当前用户过滤 |

**统计口径（2026-12-08 审查整改）**

- **时区**：库里 `created_at` 存 UTC-naive；统计边界先按 `TIMEZONE` 算本地时间点再换算成 UTC-naive 去比，分组时把 UTC 转回 `TIMEZONE` 再取日期。本地 00:00–08:00 的消息因此记在「今天」，不会左移到昨天；月初前 8 小时也不再漏计。
- **documents**：只统计 `status='ready'` 的可用文档，与 `knowledge_bases.doc_count` 口径一致；解析中/失败的文档不计入。
- **monthly_conversations**：本月新建的会话数；**local_model_calls**：本月 assistant 消息数（一次回答算一次调用）。
- 注入给模型的「当前时间」同样按 `TIMEZONE` 渲染，不再用 UTC。
| GET | `/stats/trend?days=7` | 最近 N 天消息数（1–30），无数据的天补 0；按 `TIMEZONE` 展示时区分组 |
| PATCH | `/user/profile` | 自助改 `display_name`/`department`/`employee_no`/`phone_ext`；工号被占用 409；空补丁 400 |
| POST | `/user/change-password` | 校验原密码 + 新密码强度；成功后 `token_version += 1` 并吊销全部 refresh token；5 分钟内最多 10 次 |
| PATCH | `/user/settings` | 新增 `notification_config`，服务端按类型白名单（`kb_ready`/`kb_failed`/`system`）过滤，未知 key 丢弃、值只收 bool |
| GET | `/notifications?unread_only=&page=&page_size=` | 我的通知分页列表，附 `unread_count` |
| POST | `/notifications/{id}/read` | 单条已读（他人通知 404） |
| POST | `/notifications/read-all` | 全部已读，返回 `updated` 条数 |
| POST/GET | `/general/sessions` | 新建 / 列出通用会话（`assistant_id` 为空） |
| GET | `/general/sessions/{id}/messages` | 通用会话消息记录（`references` 恒为空） |
| POST | `/general/sessions/{id}/chat` | 通用对话 SSE，复用 P2 五类事件；请求体 `{content, model_id, enable_thinking}` |

**通用对话约束**：
- 模型可见性沿用 `/models?capability=LLM`——列表里所有已启用的 LLM 模型都可切换；不存在/非 LLM/已停用/供应商停用一律 400。
- 深度思考：判据为 `models.params.supports_thinking`（discover 与手工建模型时按名称启发式猜测，管理员可用 `PATCH /models/{id}` 的 `supports_thinking` 纠正）；`enable_thinking=true` 且模型不支持时返回 **400「当前模型不支持深度思考」**，不静默忽略。
- 参数固定为 `GENERAL_CHAT_PARAMS`，请求体带任何模型参数（`PARAM_FIELDS`）直接 422。
- 隔离：所有 `/general/*` 查询强制 `user_id = 当前用户 AND assistant_id IS NULL`；拿工作室 session_id 调 `/general/*` 返回 404，通用 session 调 `/sessions/{id}/chat` 也返回 404。
- 压缩：通用会话压缩使用请求里所选模型，参数与通用对话一致。

**通知产生源**：文档解析成功写 `kb_ready`、失败写 `kb_failed`（`document_service.process_document` 提交后调用）；用户关掉对应 `notification_config` 开关则不写入；写通知失败只记 warning，不影响文档主流程。

**模型视图新增字段**：`ModelOut.supports_thinking`（由 `params.supports_thinking` 派生），前端据此渲染深度思考开关提示。`models.params` 中的元数据键在进入工作室参数合并前剥离，不会因 `ModelParams(extra="forbid")` 报 500。
