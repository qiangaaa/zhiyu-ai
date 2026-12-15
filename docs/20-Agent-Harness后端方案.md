# Agent Harness 后端方案（离线 · 麒麟优先 · Windows 兼容）

日期：2026-12-14  
状态：方案稿  
关联：`docs/11-P2方案.md` §12、`docs/19-Agent前端进度-2026-12-14.md`  
前端已确定：用户不编排 Agent；工具内置且不可选；任务产物和审计必须保留；知识库入口在输入框下方，用户可自行增删。

## 0. 目标架构（已确认：在用户电脑执行）

浏览器页面**不能**直接执行用户电脑上的命令，也无法可靠判断/使用用户电脑的系统能力。
产品目标已经确认：**Agent 操作用户自己的电脑（麒麟或 Windows），不操作部署服务器**。
因此每台用户电脑安装本地 Runner；服务器只做模型编排、知识库检索、审批、产物索引与审计。

部署形态：

| 形态 | 适用 | 说明 |
|---|---|---|
| **B. 服务器 + 用户电脑 Runner（目标形态）** | 多用户共用服务器，Agent 操作用户自己的电脑 | 每台用户电脑安装本地 Runner，主动连接服务器；任务下发、审批、产物、审计仍在服务器 |
| A. 同机开发模式（仅开发调试，不是产品形态） | 开发机本地联调 | API、Worker、Runner 同机；只用于开发/自动化测试，不得作为交付架构 |

服务器侧不安装执行用户系统命令的 Runner，不读写用户电脑的本地文件；Runner 必须部署在用户电脑上。
Runner 启动时上报本机 OS、架构与沙箱能力；服务器据此决定任务能否执行。

> 结论：Runner 启动时先上报 OS 与沙箱能力；服务器据此决定任务能否执行。前端只展示 Runner 上报的结果，不用 `navigator.platform` 做安全判断。

## 1. 总体结构

```text
用户电脑浏览器（Chat / Agent 工作台）
        │  HTTPS + SSE
        ▼
API + Worker（任务规划、知识库检索、审批、审计、产物索引）
        │  Redis/Celery + PostgreSQL
        │  任务下发（Runner 主动出站拉取，服务器不反连用户电脑）
        ▼
用户电脑本地 Runner（麒麟或 Windows，原生轻量进程，非 Docker）
        │
        ├─ OS 探测 / 沙箱自检 / 脚本清单
        ├─ 固定内置工具（文件、表格、文档、系统脚本）
        ├─ 每任务独立 workspace
        └─ 系统沙箱（systemd-run / unshare；Windows 低权限+ACL+Job Object）
```

- 服务器只做模型、知识库、审批与审计；**不执行用户电脑的系统命令、不读写用户本地文件**。
- Runner **主动出站**连接服务器：注册、心跳、长轮询领取任务、上报步骤/日志、上传产物；内网防火墙无需开放用户电脑入站端口。
- 服务器侧任务规划调用本地模型；知识库检索在服务器侧完成，Runner 不直接访问知识库存储。
- 工具执行结果、审批、产物、审计都回写服务器；Runner 本地只保留必要工作区与日志。
- 低性能机器上：**不引入 Docker、Chromium、Electron、本地 embedding、在线依赖安装**；Runner 用单个原生可执行文件 + 系统脚本。

## 2. 固定 Agent 与内置工具约定

### 2.1 不做的事

- 不做用户可编辑的 Agent 编排器；
- 不做工具勾选、添加工具、发布工具；`/agent/builder` 已在前端移除并重定向到 `/agent`；
- 不开放不受控 Shell、用户脚本上传、任意网络请求、任意路径读写；
- 不让好友关系自动带来知识库/执行权限。

### 2.2 内置工具清单（固定，版本随 Runner 包发布）

分为服务器侧工具和 Runner 侧工具：

| 工具 | 执行侧 | 风险 | 说明 |
|---|---|---|---|
| `kb.search` | 服务器 | 只读 | 只在本次任务绑定的、用户有权限的知识库内检索；返回片段+引用 |
| `file.list` / `file.read` | Runner | 只读 | 仅任务 workspace；路径规范化、禁止 `..`/符号链接逃逸 |
| `sheet.read` | Runner | 只读 | 读取 xlsx/csv；复用现有解析能力/标准库 |
| `file.write` / `doc.write` | Runner | 写入 | 输出到 workspace；**必须人工确认** |
| `sheet.write` | Runner | 写入 | 生成汇总表；**必须人工确认**；不覆盖原文件 |
| `artifact.register` | Runner | 写入 | 登记产物（名称、mime、sha256、大小） |
| `ops.system_info` | Runner | 只读 | OS、内核、架构、CPU/内存/磁盘摘要 |
| `ops.disk_usage` | Runner | 只读 | 固定脚本；只返回可读摘要 |
| `ops.service_status` | Runner | 只读 | 固定脚本查询指定服务状态（参数白名单） |
| `ops.log_tail` | Runner | 只读 | 固定白名单日志文件+行数，输出截断 |
| `ops.script` | Runner | 执行 | 只能执行内置脚本清单中的条目，参数按 schema 校验；**必须人工确认** |
| `ops.command` | Runner | 执行 | 受控 CLI：只允许内置可执行文件+参数白名单，禁止 shell 字符串/管道/重定向；**必须人工确认**；沙箱失败时禁用 |

具体首批脚本需业务确认（见 §10）；**不允许用户自建脚本或让模型拼命令字符串**。受控 CLI 只用于常见系统操作（如 `df`、`systemctl status`、`ip` 查询），不是任意 Shell；新增脚本/命令白名单只能由管理员离线更新 Runner 包和签名清单。

### 2.3 任务规划与工具调用

- 后台 Worker 用现有模型配置；不假设模型支持 OpenAI function calling，采用“受限 JSON 计划/工具调用”：
  - system 中给固定工具名、参数 schema、风险级别；
  - 模型每轮只能输出 `{thought, tool, args}` 或 `{final, artifacts}`；
  - 服务器校验工具名在固定清单中、参数通过 JSON Schema/白名单、路径必须在 workspace 或用户明确选择并授权的本地目录/文件内；
  - 校验失败回到模型重试，超过次数失败；不允许把模型输出直接拼 shell。
- 不设总步骤/总时长/总 Token 上限；单次工具执行保留超时、输出截断、资源限制；低性能机器默认并发 1。
- 只读工具直接执行；写入/执行工具生成审批请求，等待用户确认后才下发 Runner。
- 知识库由用户从输入框下方增删；服务端记录任务绑定的 KB 集合，每次 `kb.search` 只检索当前绑定且用户仍有权限的库；权限撤销后立即失效。

### 2.4 连续循环、上下文压缩与安全边界

**不设置循环上限**。Agent 可持续对话、连续调用工具，直到任务完成或用户手动停止；不按步数/时长/Token 强制截断任务。

保留的只是**执行安全限制**，不是循环次数上限：

| 安全限制 | 默认 | 说明 |
|---|---|---|
| 单次工具执行超时 | 60 秒（脚本可按工具配置） | 杀掉本次进程/单元；超时作为工具结果返回给模型，不终止后续循环 |
| 输出大小 | stdout/stderr 各 256KB | 截断并标记，防止撑爆内存/审计 |
| 审批等待 | 10 分钟过期 | 自动按拒绝处理；任务可继续/由用户重试 |
| 手动停止 | 任意时刻 | 立即取消；Runner 杀进程树/Job；产物保留 |
| Runner 进程限制 | 内存 512MB、CPU 50%、最多 32 进程；并发 1 | 低配机由 cgroup/Job Object 限制，限制的是单次执行资源 |
| 工具失败重试 | 由工具定义（如只读工具最多 2 次） | 失败返回给模型，模型可换方案；不因失败次数直接终止长任务 |

**上下文压缩（复用现有 compact）**：

- 每个 Agent 规划迭代在调用模型前估算上下文 Token；接近上下文窗口阈值时，先同步执行 compact，再调用模型，避免超窗；
- 复用现有 `compact_service` 的摘要逻辑（最近 N 轮保留、较早轮次压缩为摘要、摘要长度有上限），并扩展 Agent 场景的摘要输入：
  - 用户目标、约束、关键决策；
  - 已调用的工具、结果摘要、失败原因（完整输出留在审计/产物，不全部塞进上下文）；
  - 当前产物列表、路径和哈希；当前等待中的审批；
- 摘要写入任务/会话的 summary 字段，后续每轮在 system 中注入；近期消息和最近工具结果保留原文；
- 已批准/拒绝的决策、产物清单、审批状态单独存任务状态，不能因为压缩摘要丢失；
- 压缩是核心能力而非可选：若摘要生成失败，不能静默截断关键上下文；应记录日志并重试/提示，必要时保留最近轮次以保证继续执行；
- 前端显示“上下文 8.4k · 自动压缩”，压缩过程产生的事件写入时间线/审计，不要求用户手动清空历史；
- 模型上下文窗口本身是硬物理上限（由所选模型决定），compact 是对策；任务循环本身没有步数上限。

补充规则：

- 工具调用由服务器强制校验清单/schema/路径，Runner 只做受限执行；
- 同一工具重复调用不设默认硬终止（轮询/重试是正常行为）；由模型根据结果决定，用户可随时停止；
- 低性能用户电脑默认串行执行、并发 1；任务规划在服务器，Runner 只做受限执行；
- 管理员可配置告警阈值（例如任务时长告警），但**默认不把告警变成循环硬上限**；如需合规硬限制，只能由管理员显式开启并记录。

## 3. OS 探测与运行环境

### 3.1 Runner 启动探测（不是浏览器探测）

Runner 启动、注册时上报 `runtime`：

```json
{
  "os_family": "kylin",
  "os_version": "Kylin Linux Advanced Server V10 (SP3)",
  "arch": "x86_64",
  "kernel": "4.19.90",
  "sandbox_engine": "systemd-run",
  "sandbox_version": "systemd 243",
  "network_isolated": true,
  "filesystem_isolated": true,
  "cgroup": "v2",
  "script_manifest_sha256": "...",
  "runner_version": "1.0.0"
}
```

探测顺序：

1. `platform.system()`：`Linux` / `Windows`；
2. Linux 读取 `/etc/os-release`，识别麒麟/内核/架构，但**版本只用于展示，不作为放行条件**；麒麟定制版、未知发行版只要能力探针通过即可运行；
3. 检查 `systemd-run --version`、`unshare --version`、`bash`、cgroup 版本；实际跑一次无害探针，验证能否创建隔离单元/用户命名空间/网络命名空间/只读挂载（兼容未知的麒麟定制版）；
4. Windows 检查版本、PowerShell、当前用户权限、Job Object 探针、是否可配置防火墙规则；
5. 得到 `sandbox_level`：
   - `linux-systemd`：管理员已配置受限 systemd 瞬态单元权限，可用 system 级 systemd-run 强隔离；
   - `linux-systemd-user`：可用 systemd 用户单元隔离；
   - `linux-unshare`：可用非特权用户命名空间；
   - `linux-restricted`：只能做用户级工作目录 ACL/受限脚本（降级，需明确标记）；
   - `windows-restricted`：低权限用户 + PowerShell 受限语言 + Job Object（能力较弱，见 §5）；
   - `unsupported`：没有通过沙箱自检。
6. 上报到服务器（包括设备名/设备 ID）；前端 Agent 页面展示“运行环境 / 沙箱”信息。**`unsupported` 时拒绝写入/执行类任务**，只允许服务器侧知识库检索；前端显示明确原因，不静默降级。
7. 麒麟版本未知或定制：`os_family` 可标为 `linux`/`kylin`，前端展示“Linux（麒麟/定制，能力探测）”；平台名不决定沙箱等级，能力探针结果才决定。

### 3.2 运行位置判断

- 产品形态下，**每台用户电脑的 Runner 检测自己的 OS**，用户看到自己设备的状态；任务只能路由给该用户已绑定且能力满足的 Runner；
- 服务器 OS 与用户电脑 OS 无关；服务端只做任务编排、知识库、审批和权限校验；
- 开发/同机模式可以用于联调，但交付给用户时必须安装用户电脑 Runner；不能把 Runner 装在服务器上替用户操作电脑。
- 同一用户有多台设备（例如办公室 Windows、家里麒麟）时，UI 必须让用户明确选择执行设备；任务绑定具体 `runner_id`。

### 3.3 多设备绑定与切换

- 同一用户可绑定多台 Runner；每台保存设备名、OS、架构、沙箱等级、在线状态、最后在线时间、是否默认；
- Agent 工作台顶部显示「执行设备」下拉（当前设备名+在线状态），新建任务时绑定选择的 `runner_id`；任务详情和审计记录设备 ID/名称/OS；
- **会话按设备隔离**：切换设备时，会话列表、当前会话、消息上下文、compact 摘要、产物列表都只取当前设备的数据；不合并、不继承、不跨设备续聊；
- **文件按设备隔离**：文件选择器只列出当前任务绑定设备上的文件；设备 A 的会话/任务/路径 token 不能用于设备 B；服务器不提供“在设备 B 上操作设备 A 文件”的接口；
- 切换设备时前端清空当前会话视图，显示该设备自己的会话或空状态；正在进行的任务仍绑定原设备，不能在另一台设备继续操作其文件；
- 任务进行中不自动换设备：本机文件/路径/正在运行进程只存在于原设备；设备离线时任务等待/提示，用户可停止后在另一台设备新建任务（需要新的本地文件授权）；不静默迁移；
- 产物归属原设备会话；默认列表/下载只在该设备的会话内出现，不把设备 A 的产物挂到设备 B 的会话；需要跨设备取用由用户自行导出/传输，不作为系统路径；
- 每台 Runner 独立配对码与 token，可单独吊销；用户不能把自己的任务下发给别人的 Runner。

### 3.4 Runner 分发与自动安装引导（不从服务器手工逐台拷贝）

目标：用户进入 Agent 工作台时，如果当前设备没有可用 Runner，**自动弹出安装引导并从当前服务器下载对应安装包**；用户不需要每台电脑去找包、拷包、手填服务器地址。

- **包托管在服务器**：管理员把离线构建好的 Runner 包放到服务器包目录（配置项 `AGENT_RUNNER_PACKAGES_DIR`，如 `agent-runner-packages/`），服务器生成 manifest（OS/架构/版本/大小/sha256/下载路径）；包和脚本一起随离线交付包发布，不联网下载。
- **自动触发**：`/agent/devices` 返回当前用户设备；若没有可用/在线 Runner，或浏览器检测到的 OS 与已绑定设备不匹配（仅用于推荐）→ 工作台自动打开「安装 Runner」弹窗；有设备时仍保留“安装 Runner”按钮。
- **推荐下载**：浏览器 UA 只用于推荐 Windows/麒麟包，**不能作为安全判断**；Linux 架构无法可靠识别时列出 x86_64/ARM64/LoongArch 让用户选；最终系统/能力由 Runner 启动自检上报。
- **下载包**：认证接口下载；下载时服务器为该用户生成短期一次性配对 token，动态在包内放入 `pairing.json`（服务器地址、用户 ID、配对 token、TLS CA 配置），或要求安装器读取界面配对码；下载和配对 token 一次有效/约 10 分钟过期；包校验 sha256。
- **安装体验**：
  - Windows：用户级安装（当前普通用户，不写系统目录、不装 SYSTEM 服务），解压/双击安装器后创建 `%LOCALAPPDATA%\ZhiyuAgent`，注册用户登录自启（用户级计划任务或启动项），启动 Runner 并自动注册；无需管理员权限。
  - 麒麟/定制 Linux：`tar.gz` + `install.sh`，安装到用户目录，优先注册 systemd 用户单元或 XDG autostart，普通用户运行，无需 root；没有 systemd 用户实例时退化为用户进程自启。
  - 安装后 Runner 自动用配对 token 注册，工作台轮询/SSE 看到新设备，弹窗提示“已连接”；不需要用户手填服务器地址/端口。
- **浏览器边界**：浏览器不能静默执行安装包、也不能代替用户点“运行/授权”。可以自动弹窗并自动开始下载（可能被浏览器拦截，因此始终显示手动下载按钮）；安装动作仍需用户在本机运行一次。每台电脑只需要这一次安装，不需要每台手工拷贝配置。
- **离线更新/卸载**：后续升级包仍从服务器下载；Runner 校验 manifest/sha256；卸载脚本删除用户级服务/自启与本地配置；不删除用户文件/工作区（除非用户确认清理）。
- **包缺失处理**：服务器没有对应架构包时，弹窗明确显示“管理员尚未上传该架构 Runner 包”，不提供错误下载；服务器不联网补包。

## 4. 沙箱方案（核心）

### 4.1 威胁模型

必须防：
- 提示注入让 Agent 执行危险文件读写/命令；
- 模型或脚本拼命令导致命令注入；
- 路径穿越、符号链接逃出 workspace；
- 读取服务器/用户无关文件、环境变量、密钥；
- 内网/外网数据外传；
- 资源耗尽（CPU/内存/磁盘/进程）、无限循环；
- 进程残留、杀不掉、并发叠加；
- 审计被篡改、产物被覆盖。

### 4.2 通用约束（两种系统都做）

- **工作目录**：每个任务独立 `/var/lib/zhiyu-agent/workspaces/{task_id}`（Windows: `C:\ProgramData\Zhiyu\agent\workspaces\{task_id}`）；产物只能写入该目录；
- **不覆盖原文件**：写入使用新文件名或临时文件 + 原子 rename；
- **参数校验**：脚本用 `argv` 列表调用，禁止 `shell=True`/字符串拼接；模型只能产生受 schema 约束的参数；
- **脚本清单**：脚本随 Runner 包发布，manifest 记录路径、风险、参数 schema、sha256；执行前校验哈希；脚本目录只读；
- **环境清理**：只传最小 `PATH`、`HOME=workspace`、`TMPDIR`；不传 DB/API/模型密钥、Runner token、代理配置；
- **输出限制**：stdout/stderr 分流，分别截断（默认 256KB），事件流只回传摘要；不记录密钥；
- **进程控制**：独立进程组/Job，超时/取消时杀整棵进程树；
- **资源限制**：默认内存 512MB、CPU 50%、最多 32 进程、单任务磁盘配额（可配置）；低性能机器默认单任务；
- **网络**：Runner 工具沙箱内无网络；任务不需要 Runner 调用模型或知识库；
- **权限**：用户电脑 Runner 默认以当前普通用户或专用低权限用户运行，**不以 root/管理员/SYSTEM 常驻**；需要修改系统设置/服务时，必须通过麒麟 polkit 或 Windows UAC 由用户授权，且逐次确认；禁止后台提权；
- **本地文件访问**：浏览器不能浏览用户本地磁盘。用户在界面选择文件/目录时，由服务器转发请求给 Runner，Runner 返回当前用户可访问的文件列表；用户明确选择后才允许读取，写入必须经过确认；
- **默认允许目录**：桌面（`Desktop`）、文档（`Documents`）作为默认可选根目录；用户可通过文件选择器显式添加“指定目录”；下载目录可选、默认不自动开放；**不扫描整个 home、不访问系统目录、隐藏配置、其他用户目录**；
- **文件范围**：每个任务只允许访问用户本次选中的文件/目录 + 任务 workspace；原文件默认只读，写入生成新文件或经确认后写入用户选择目录，绝不静默覆盖；访问路径、读写和审批写审计；
- **失败关闭**：任一关键隔离能力验证失败，拒绝写入/执行类工具，页面显示“当前设备未通过沙箱自检”。

### 4.3 麒麟 / Linux（首选强隔离）

首选：`systemd-run` 瞬态单元 + 加固属性（麒麟自带 systemd，不额外下载依赖）：

```bash
systemd-run --unit=zhiyu-agent-TASK --wait --pipe --collect \
  --property=User=zhiyu-agent --property=Group=zhiyu-agent \
  --property=WorkingDirectory=/var/lib/zhiyu-agent/workspaces/TASK \
  --property=ProtectSystem=strict \
  --property=ProtectHome=yes \
  --property=PrivateTmp=yes \
  --property=PrivateNetwork=yes \
  --property=NoNewPrivileges=yes \
  --property=ReadWritePaths=/var/lib/zhiyu-agent/workspaces/TASK \
  --property=MemoryMax=512M \
  --property=CPUQuota=50% \
  --property=TasksMax=32 \
  --property=TimeoutStopSec=70 \
  --property=RestrictAddressFamilies=AF_UNIX \
  /usr/bin/bash /opt/zhiyu-agent/scripts/ops_disk_usage.sh --workspace /var/lib/zhiyu-agent/workspaces/TASK
```

> 上述为设计示例，实际属性在麒麟版本上先用 Runner 自检验证；不支持的加固项降级时必须显式记录并拒绝升级风险。
> 在普通用户电脑上，系统级 `systemd-run` 通常需要管理员配置；首选用 systemd 用户单元/非特权 `unshare`。只有在管理员离线安装时配置了受限 polkit/sudoers 权限的情况下，才使用上面的 system 级瞬态单元。

关键点：

- 独立系统用户 `zhiyu-agent`，非 root；Runner 服务本身也不是 root；
- `ProtectSystem=strict` 让 `/usr`、`/etc` 等只读；`ProtectHome=yes` 屏蔽用户目录；`PrivateTmp` 隔离临时目录；
- **`PrivateNetwork=yes` + `RestrictAddressFamilies=AF_UNIX`** 让脚本不能访问内网/外网（只保留必要本地 socket；如脚本不需要 socket 可进一步收紧）；
- `ReadWritePaths` 只放行当前任务 workspace；
- cgroup 限制内存/CPU/进程数；低性能机器降低到 256–512MB、单任务；
- 超时/取消由 Runner 停止对应 unit；单元名包含 task id，便于清理残留。

备用：若麒麟版本 `systemd-run` 不可用或权限不足，尝试非特权 `unshare --user --mount --pid --net --fork` 或已安装的 `bwrap`；只有探针通过才启用。**两者都没有 → `controller` 拒绝执行类工具**。

权限模型：
- Runner 以用户本人或专用 `zhiyu-agent` 普通用户运行；
- 用户电脑上的 `systemd-run` 可能没有 system 单元权限。优先尝试 systemd 用户单元/非特权 `unshare`；若安装时管理员配置了最小权限 polkit 规则（只允许管理 `zhiyu-agent-*` 单元）或专用受限 sudoers 条目，才使用示例中的 system 级瞬态单元；**绝不能让 Runner 常驻 root**；
- 脚本目录 `/opt/zhiyu-agent/scripts`、manifest 只读，Runner 无权改写。

### 4.4 Windows（兼容，但要诚实）

Windows 没有与 Linux namespace 等价的零依赖可用方案，且不能联网下载沙箱组件。建议分两级：

**基础级（离线默认，可部署）**

- **按当前登录的普通用户运行**（非管理员、非 SYSTEM）；任务 workspace 通过 `icacls` 只授权该用户/Runner 账户；**不要以 SYSTEM 服务方式常驻**；随用户登录启动（用户级计划任务/启动项）或由用户手动启动；
- 只运行内置 `.ps1`/`.exe` 脚本清单；脚本签名/哈希校验；参数用固定 schema；
- PowerShell 启动参数固定：`-NoProfile -NonInteractive -ExecutionPolicy Bypass -File <fixed.ps1>`；wrapper 内把 `$ExecutionContext.SessionState.LanguageMode` 设为 `ConstrainedLanguage`，禁止动态调用/下载；不从用户输入拼接脚本；
- 用 Win32 **Job Object**：限制进程数/内存，任务结束/取消时 `TerminateJobObject` 杀进程树（静态 Runner 直接调用 Win32 API；Python 实现则用 `ctypes`）；
- 最小环境变量；不传 API/DB/Runner 密钥；日志输出截断；
- 默认只允许 workspace 内文件操作；系统只读查询走固定内置脚本；
- 若非管理员安装时不能保证 ACL/Job Object，Runner 自检失败 → 禁止写入/执行类工具。
- **需要管理员权限的操作**：普通用户 Runner 不执行/不提权；如业务要求，必须由用户通过 UAC 单独确认并交给系统授权，Runner 不保存管理员凭据、不常驻管理员会话；首期建议直接禁止管理员级系统修改，只做普通用户可执行的操作。

**强化级（可选，按客户环境）**

- 安装阶段管理员用 Windows 防火墙给 Runner 用户/子进程增加出站拦截规则，并验证从脚本内无法连接网络；
- 或使用系统自带的 Windows Sandbox / WSL（仅当目标机器可用；低性能机器不建议默认开启）；能部署隔离虚拟机/容器的客户优先把 Executor 放在麒麟/Windows 专用隔离机；
- 如果客户要求“高保证隔离”，**优先推荐麒麟 Runner 的 systemd 强隔离**；Windows 基础级不能宣称与 Linux 命名空间等价。

> Windows 的关键边界：任何用户输入都不能进入 `cmd /c` 或 PowerShell 表达式拼接；只能调用固定脚本 + 白名单参数。否则沙箱再好，命令注入仍成立。

### 4.5 自检与失败关闭矩阵

| 能力 | 麒麟 | Windows | 未通过时的行为 |
|---|---|---|---|
| 文件 workspace 隔离 | ✅ systemd/ReadWritePaths | ✅ ACL | 拒绝写入类工具 |
| 无网络 | ✅ PrivateNetwork | ⚠️ 依赖防火墙/增强级 | 拒绝执行类工具 |
| 资源限制 | ✅ cgroup | ✅ Job Object | 拒绝执行类工具 |
| 非 root/低权限 | ✅ 普通用户/专用用户 | ✅ 当前普通用户 | 拒绝执行 |
| 固定脚本清单 | ✅ sha256 | ✅ sha256 | 拒绝未知脚本 |

## 5. 低性能与离线约束

1. **Runner 不依赖 Docker / 不依赖目标机 Python**：单个轻量原生静态可执行文件；麒麟用 systemd（用户/系统最小权限）或用户级启动，Windows 随当前普通用户启动。避免在线 pip、避免目标机运行时缺失。
2. **推荐静态编译 Runner**（Go 标准库足够，跨 Linux/Windows，无 glibc/Python 依赖；若团队坚持 Python/PyInstaller，必须按目标麒麟的 glibc/Python 版本分别构建并在目标机验证）。附带 shell/PowerShell 固定脚本、manifest、安装脚本；按目标架构构建（x86_64、ARM64、LoongArch 等），**不支持的架构明确拒绝运行**，不靠模拟。
3. **不使用**：Chromium/Electron、Docker Desktop、本地 embedding/rerank、在线包管理、系统级大依赖。
4. **资源**：低配默认单并发、内存上限 256–512MB、脚本超时 60s；任务结果、日志、产物做大小上限和过期清理；避免同时起多个模型/重排进程。
5. **任务队列**：服务器已有 Redis/Celery；Runner 领取任务用长轮询（或低频 WebSocket），低配机器不维持耗资源长连接；UI 事件用 SSE。
6. **离线升级**：Runner 通过离线更新包升级，携带脚本清单、校验和、回滚版本；不自动联网下载更新。
7. **麒麟版本/架构**：版本未知或定制也不靠版本号硬编码；运行时能力探测（systemd-run/unshare/cgroup）决定沙箱等级；不同架构分别出静态包并做目标机兼容测试。
8. **Windows**：优先 Windows 10/11 x64；按当前普通用户运行，不装 SYSTEM 服务、不默认要求管理员；PowerShell 5.1 常驻；防火墙规则/管理员级操作如必需，由管理员/用户显式授权，不能后台默认开启。

## 6. 数据模型（新增，迁移名按 head 顺延）

建议迁移 `0012_agent_runtime`（若协作 `0011` 尚未落库，按实际 head 顺延；不改变已有表语义）。

| 表 | 关键字段 |
|---|---|
| `agent_tasks` | id, user_id, agent_key（固定内置）, status（pending/running/waiting_approval/stopped/completed/failed）, goal, runner_id（执行设备）, summary（compact 摘要）, summary_updated_at, created_at, updated_at, finished_at, error, token_usage |
| `agent_messages` | id, task_id, role（user/assistant/tool）, content, tool_call_id, created_at；供模型上下文与 compact 使用；完整工具输出仍在 tool_calls/产物/审计 |
| `agent_steps` | id, task_id, seq, status, summary, created_at, updated_at |
| `agent_tool_calls` | id, task_id, step_id, tool_name, risk, args_json（脱敏）, status, runner_id, approval_id, exit_code, output_summary, script_sha256, os_info, started_at, finished_at |
| `agent_approvals` | id, task_id, tool_call_id, status（pending/approved/denied/expired）, scope（once/always_task）, decided_by, decided_at, expires_at |
| `agent_artifacts` | id, task_id, name, mime, size, sha256, storage_key, source（runner/server）, created_at |
| `agent_task_kbs` | task_id, kb_id, added_by, created_at；唯一约束 `(task_id, kb_id)`；增删写审计 |
| `agent_runners` | id, user_id, device_id, name（如办公室 Windows）, is_default, os_family, os_version, arch, runner_version, sandbox_level, capabilities_json, status, last_seen, token_hash, created_at |
| `agent_events` | id, task_id, seq, event_type, payload_json, created_at（用于 SSE 重放/前端刷新） |

- **设备隔离**：`agent_tasks.runner_id` 必填；任务列表、详情、消息、compact 摘要、产物、文件选择器查询都必须带当前用户的设备约束；`agent_messages` 通过任务继承设备归属；不存在跨设备会话合并或跨设备文件路径解析；
- 复用现有 `audit_logs` 记录任务/工具/审批/产物/知识库绑定变更的元数据；不记录工具输出中的敏感原文；
- `notifications` 可新增 `agent_approval`、`agent_completed` 类型；
- 证据链字段至少保留：tool_name、args、脚本 sha256、runner OS/版本、审批人、开始结束时间、产物 sha256；不可由用户修改。
- `agent_task_kbs` 只允许添加当前用户拥有或被授权的 KB；共享授权沿用知识库权限方案，好友关系不自动授权。

## 7. API 设计（服务器）

前缀 `/api/v1`；用户态接口需现有登录态，Runner 接口需配对后的 runner token（可选 mTLS）。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/agent/devices` | 当前用户绑定的多台 Runner/设备及 OS/沙箱/在线状态；前端“执行设备”下拉 |
| GET | `/agent/runtime?runner_id=` | 指定设备的能力（兼容旧前端） |
| POST | `/agent/tasks` | 新建任务：`{goal, kb_ids?, runner_id}`，固定 Agent，必须绑定当前用户的执行设备 |
| GET | `/agent/tasks?runner_id=` / `/agent/tasks/{id}` | 任务/会话列表按设备过滤返回，不跨设备合并；详情必须校验任务属于当前用户和该设备 |
| POST | `/agent/tasks/{id}/messages` | 给任务补充要求（触发后续规划） |
| POST | `/agent/tasks/{id}/kbs` / DELETE `/agent/tasks/{id}/kbs/{kb_id}` | 输入框下方增删知识库；校验 ACL 并写审计 |
| POST | `/agent/tasks/{id}/approve` | `{tool_call_id, decision: allow_once/allow_task/deny}` |
| POST | `/agent/tasks/{id}/cancel` | 停止任务；通知 Runner 杀进程树 |
| GET | `/agent/tasks/{id}/events` | SSE 事件：step/tool/approval/artifact/task 状态，以及 `context.compacted`（压缩完成/摘要长度）；支持 Last-Event-ID |
| GET | `/agent/tasks/{id}/artifacts` / `/agent/artifacts/{id}/download` | 产物列表/鉴权下载 |
| GET | `/agent/devices/{runner_id}/fs?path=` / POST `/agent/devices/{runner_id}/fs` | 经服务器转发给绑定 Runner 的本地文件选择器：列目录/选择文件；路径 token 绑定 `runner_id`，不能跨设备复用；仅返回用户选中根目录范围 |
| GET | `/agent/runner-packages` | 列出服务器上可下载的 Runner 包（OS/架构/版本/sha256/是否存在）；认证后返回 |
| POST | `/agent/runner-packages/{package_id}/download` | 下载对应包并生成一次性配对 token；包内带 `pairing.json`（或返回配对码），短时有效、一次有效 |
| POST | `/agent/runners/register` | 用一次性配对码注册 Runner，上报 OS/能力/沙箱自检 |
| POST | `/agent/runners/heartbeat` | 心跳、更新能力/版本 |
| POST | `/agent/runners/claim` | Runner 主动领取待执行任务（长轮询/租约） |
| POST | `/agent/runners/tasks/{id}/step` / `/tool` / `/artifact` | 上报步骤、工具结果、产物 |
| POST | `/agent/runners/tasks/{id}/complete` / `/fail` | 结束任务 |

- 错误语义：沙箱不支持 → `409`/`agent_runtime_unsupported`；任务非本人 → 404；审批过期 → 409；Runner 离线 → 任务保持 pending 并提示；不允许前端伪造 Runner 能力；
- 流式接口继续复用现有 fetch+SSE 方式（Authorization 头），nginx SSE 关闭缓冲已有配置。

## 8. Runner 协议与安全

- 安装/配对：管理员或用户在 Runner 端输入服务器地址 + 一次性配对码（由服务器生成，绑定用户，有限期）；注册后签发 runner token，存哈希，可吊销/重新配对；
- Runner 身份绑定用户；任务只能下发给任务所有者绑定的 Runner；多 Runner 时选择在线且能力满足的；
- **任务/会话按设备隔离**：Runner 只能执行 `task.runner_id == runner.id` 的任务；任务的消息、compact 摘要、产物、文件路径 token 均绑定设备；被换设备/离线时服务器不把任务转给其他 Runner；
- Runner 主动出站，服务器不暴露用户电脑端口；
- 请求签名/时间戳/重放窗口；HTTPS 证书校验；离线部署可用内部 CA，不关闭校验；
- Runner 不保存模型/DB/API 密钥；通信仅 HTTPS；日志脱敏；
- 任务取消：服务器记录状态 + Runner 轮询/长连接收到取消；超时由 Runner 杀进程组/Job；
- 断线恢复：Runner 重启后未完成任务标记 `orphaned`，由服务器重试/人工确认，不重复执行已成功的写操作（幂等键 = tool_call_id）。
- 低配长轮询：`claim` 默认 10–20s 超时，避免高频轮询；空闲退避。

## 9. 审计、产物与审批

- **审计**：任务创建、步骤、每次工具请求/执行、参数（脱敏）、退出码、耗时、脚本哈希、Runner OS、审批人/时间、产物哈希、知识库增删；前端“审计与确认”展示核心摘要，完整记录可导出；
- **产物**：Runner 在 workspace 生成，登记 name/mime/size/sha256；远程 Runner 上传到服务器对象/文件存储（复用现有 app-data 或 MinIO 二期）；下载必须鉴权；只展示当前设备/任务的产物，跨设备会话不展示、不能通过其他设备会话访问；
- **审批**：写入/执行类工具默认拒绝等待；前端显示“等待你确认：写入文件/系统操作”；`allow_once`、`allow_task`、`deny`；`allow_task` 只限当前任务、不跨任务持久化；审批过期自动拒绝；
- **权限**：管理员可看审计元数据；私聊消息与 Agent 任务正文的可见性策略需单独定；Agent 任务产物默认只有任务所有者可下载。

## 10. 待确认（影响实现与打包）

1. **执行设备**：已确认操作用户电脑且可能多设备；是否需要“默认设备”记忆、设备名称由用户自定义、以及同一任务是否禁止跨设备迁移（方案默认禁止）？
2. **麒麟/架构**：版本未知、可能是定制版；需要确认实际存在的 CPU 架构（x86_64、ARM64、LoongArch 等）和目标机样本，Runner 用静态二进制+能力探测，不按版本硬编码。
3. **Windows 版本/权限**：已确认普通用户运行；仍需确认 Windows 10/11 还是 Server，是否接受普通用户下的网络隔离较弱（无管理员防火墙规则时执行类工具需失败关闭）。
4. **首批系统操作**：磁盘/内存/服务状态/日志/文件处理分别需要哪些内置脚本/受控 CLI 白名单？是否完全禁止任意 Shell（本方案默认禁止）。
5. **文件范围**：已确认可访问桌面、文档、指定目录；是否需要下载目录也默认开放？写回原目录是否允许，还是产物只进 workspace/另存新文件？
6. **运行权限**：Windows 已确认当前普通用户；麒麟是当前用户还是专用低权限用户？管理员级系统操作是否首期完全禁止（方案默认禁止，仅保留普通用户可执行操作）？
7. **模型工具调用方式**：是否接受服务器“受限 JSON 工具调用”方案（不依赖模型原生 function calling）？
8. **数据保留/审计导出**：产物和审计保留多久？管理员是否能查看任务内容/审计全文？
9. **Runner 安装包**：用户电脑是否允许安装用户级后台进程/托盘？离线安装由谁执行（管理员一次性部署，还是用户自助）？

## 11. 分阶段实施建议

| 阶段 | 内容 | 验收重点 |
|---|---|---|
| M0（已完成） | 前端移除编排页/工具选择；知识库放输入框下方可增删；任务产物+审计保留；执行设备下拉（多设备 mock）；上下文/连续执行文案；旧 `/agent/builder` 重定向 | tsc/eslint；浏览器自动化：无编排入口、KB 可增删、产物/审计可见、设备选择可用 |
| M1 服务器 + Runner 协议闭环 | 迁移、任务/消息/审批/产物/审计 API、SSE、KB 绑定；**无循环硬上限的 Agent 循环 + compact 上下文压缩**；Runner 配对码/注册/心跳/多设备/长轮询领取/上报协议；用开发机 stub Runner 跑通全流程 | 持续多轮工具调用与 compact；审批；产物下载；审计落库；KB 增删审计；任务绑定设备/离线/取消状态正确 |
| M2 麒麟用户电脑 Runner | OS 能力探测、自检、固定脚本/受控 CLI、用户级 systemd/unshare 强隔离、资源/超时/取消、安装与注册 | 在麒麟/定制 Linux 样本机（不预设版本）断网执行；越权/路径穿越/超时/内存/残留进程测试；普通用户不常驻 root |
| M3 Windows 用户电脑 Runner | 当前普通用户/ACL/受限 PowerShell/Job Object/固定脚本；能力降级策略；安装与注册 | Windows 10/11 用户电脑自检与失败关闭；命令注入与越权测试 |
| M4 本地文件访问、自动分发与多设备路由 | Runner 本地文件选择器（经服务器转发）、默认桌面/文档+指定目录、产物回写/下载、多设备绑定与任务路由；服务器托管 Runner 包、一次性配对、进入工作台自动弹出下载/安装引导 | 选中文件读取与授权；多 Runner 任务路由；首次进入自动弹窗下载并安装一次后自动出现设备；取消/离线/重连 |
| M5 离线打包/硬化 | 麒麟/Windows 离线安装包、脚本清单签名、升级回滚、低配机压测、验收报告 | 无网络安装；低配机稳定；全部安全用例 |

## 12. 验收清单（最低安全闭环）

- [ ] Runner 安装并运行在**用户电脑**（麒麟/Windows），服务器不执行用户系统命令、不读写用户本地文件；
- [ ] 用户电脑 Runner 上报本机 OS/架构/沙箱能力；前端显示该设备信息，任务绑定到具体 Runner；
- [ ] 默认根目录为桌面/文档，用户可指定额外目录；Runner 本地文件选择器只能读取用户明确选择的目录/文件；写入需确认，不扫描 home 全盘；
- [ ] 普通用户不常驻 root/管理员/SYSTEM；需要管理员权限的系统操作走 UAC/polkit 且逐次确认（或明确禁止）；
- [ ] 麒麟/定制 Linux 启动自检：不依赖具体版本号，按能力探测上报 `linux-systemd`/`linux-systemd-user`/`linux-unshare` 等；
- [ ] Windows 启动自检：以当前普通用户运行，ACL/Job Object 探针成功，上报 `windows-restricted`；
- [ ] 连续工具调用不被步数/时长硬截断；上下文接近窗口时自动 compact 并继续；压缩不丢产物/审批/关键决策；
- [ ] 同一用户多设备可切换，任务绑定到指定设备；任务不静默换设备；
- [ ] 不同设备会话列表/消息/上下文/产物完全隔离；设备 A 的路径 token 不能在设备 B 使用，不能从设备 B 操作设备 A 的文件；
- [ ] 不支持/自检失败：写入和执行类工具被拒绝，界面明确提示；
- [ ] 沙箱内无法访问外网/内网（至少无法建立 TCP 连接）；
- [ ] 读取 workspace 外文件、`..`、符号链接逃逸、绝对路径注入全部被拒；
- [ ] 模型生成的工具名/参数不在白名单时被拒，不执行；
- [ ] 脚本输出超限被截断，超时被杀进程树/unit；内存/进程/CPU 限额生效；
- [ ] 写入/执行必须审批；拒绝/过期不能执行；审批记录入审计；
- [ ] 产物有 sha256，原文件不被覆盖，下载鉴权；
- [ ] 任务取消/断开 Runner/重启 Runner 后状态正确，不重复写入；
- [ ] 用户只能在输入框下方增删自己有权限的 KB；增删写入审计；
- [ ] 好友不能自动访问知识库或 Runner；任务不可跨用户读取；
- [ ] 进入 Agent 工作台且无可用 Runner 时自动弹出安装引导；从当前服务器下载匹配 OS/架构的包；包缺失有明确提示；
- [ ] 一次性配对 token 下载/注册有效，过期/重复使用被拒；安装器以普通用户安装并自动注册，不需要管理员、不需要手工填服务器地址；
- [ ] 安装完成后设备自动出现在执行设备列表；同一台电脑不需要重复手工拷贝安装包；
- [ ] 浏览器不能静默执行安装包的限制有明确提示（自动弹窗/下载，用户运行一次安装程序）；
- [ ] 前端：无 Agent 编排/工具选择；执行设备可选；输入框下方知识库可增删；产物与审计可见；无网络/离线安装可用。
