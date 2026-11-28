---
title: 数据持久化与迭代保护
description: clarkweiTV 本地工作区的数据存放位置、备份策略与迭代更新时的保护步骤
---

# 数据持久化与迭代保护

clarkweiTV 的本地形态把**用户数据**和**代码**完全分开：代码在仓库里随迭代更新，用户数据在数据目录里跨迭代保留。本页说明数据放在哪里、哪些文件不能删，以及做迭代更新（换代码、重建后端、改模型清单）时如何保证已有数据不丢。

## 一、数据存放位置

数据目录由后端启动参数 `CANVAS_BACKEND_DATA_DIR` 决定。**这个参数是唯一真源** —— 数据库、模型配置快照、资源文件都在它下面，换目录等于换工作区。

| 部署形态 | 数据目录 | 说明 |
| --- | --- | --- |
| 本地开发（`start.sh`） | `backend/data/` | `CLARKWEITV_DATA` 可覆盖，默认 `./backend/data` |
| 公网形态（watchdog） | `~/.local/share/clarkwei/data/` | `CLARKWEITV_BACKEND_DATA` 可覆盖 |
| 仓库内本地调试 | `.local/prod-data/` | 通过 `CANVAS_BACKEND_DATA_DIR` 显式指定，Git 忽略 |

### 数据目录里的关键文件

| 路径 | 内容 | 能否删除 |
| --- | --- | --- |
| `open_ai_canvas.db` | 主数据库：项目、画布、任务、资源元数据、助手回合 | **绝对不能** |
| `open_ai_canvas.db-wal` / `-shm` | SQLite WAL 模式的事务日志 | 只能在后端完全停止后删除 |
| `local-model-config.json` | 模型渠道与清单快照（前端模型选择器的唯一真源） | **绝对不能** |
| `local-model-config.json.bak` | 上一次保存的快照（后端每次保存自动轮转） | 可删，但会失去回滚点 |
| `.settings-key` | 工作区设置加密密钥 | **绝对不能**（换了就解不开已加密的设置） |
| `agent_host_token` / `agent_owner_token` | 本机机器凭据 | **绝对不能**（换了要重新签发客户端） |
| `resources/` | 用户上传与生成的媒体文件 | **绝对不能**（数据库记录只是引用，文件才是本体） |
| `workspace/` | 画布工作区附属数据 | 不能删 |
| `chunk-sessions/` | 分片上传会话 | 可删（只是断点续传的临时态） |
| `sessions/`、`pi-agent/` | 会话与 Agent 运行时状态 | 不建议删 |
| `backups/` | 迁移前的结构备份（`VACUUM INTO` 生成） | 可删 |
| `plugin-packages/`、`skill-packages/` | 已安装的插件与技能包 | 可删（会重新下载） |

### 容易踩的三个坑

**数据库文件名不是 `clarkwei.db`。** 代码里写死的是 `open_ai_canvas.db`（见 `backend/internal/database/database.go`）。任务里如果让你确认 `.local/prod-data/clarkwei.db`，那个文件**不存在** —— 真实文件是 `open_ai_canvas.db`。数据目录里可能还存在一个 0 字节的 `clarkwei.db`（旧版本遗留的空文件），它没有任何数据，不要把它当成主库。

**`.local/cache/` 不存在。** 仓库规则提到过本地缓存放 `.local/cache`，但当前代码没有引用这个路径；实际存在的是 `.local/accel-bench/`（性能测试产物）和 `.local/preview/`（手工预览图）。媒体缓存实际落在数据目录的 `resources/` 里。

**模型清单不在数据库里。** 本地模式下 `model_channels` / `channel_models` 两张表是空的，前端模型选择器读的是数据目录里的 `local-model-config.json` 快照，而且每次请求都重新读文件 —— 所以改 JSON 立即生效，不需要重启后端。

**品牌改名不会搬走数据。** 2026-11 的品牌改名把运行时目录从 `~/.local/share/beeftv/` 换到 `~/.local/share/clarkwei/`，但**用户的库还在旧目录**（`~/.local/share/beeftv/data/open_ai_canvas.db`）。如果新脚本只认新路径而没有回退迁移，用户的所有项目、画布、任务会凭空消失。

`deploy/scripts/clarkwei-public-watchdog.sh` 因此保留了两个历史路径的回退：目标数据目录里没有 `open_ai_canvas.db` 而旧目录里有时，自动整目录拷贝过去（数据库、WAL、快照、密钥、资源文件一起搬）。代理脚本同理：新路径没有副本时从 `~/.local/share/beeftv/beeftv_proxy.py` 复制。

迁移只在新目录**为空**时触发（判断依据是目标目录里有没有 `open_ai_canvas.db`），所以它是幂等的 —— 新目录一旦有自己的库，旧目录就不会再被读。

## 二、备份策略

### 什么时候必须备份

- 升级后端二进制之前（迁移可能改结构）
- 替换数据目录之前
- 跑任何会重写模型清单的脚本之前
- 批量删除资源或执行数据清理之前

### 怎么备份

```sh
# 数据目录整体备份（推荐，包含数据库、快照、密钥与媒体文件）
DATA_DIR="$HOME/.local/share/clarkwei/data"      # 按实际部署改
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
cp -a "$DATA_DIR" "$DATA_DIR.backup-$STAMP"

# 只备份数据库：必须先停后端，否则 WAL 里的事务可能没落盘
sqlite3 "$DATA_DIR/open_ai_canvas.db" ".backup '$DATA_DIR/db-$STAMP.db'"

# 只备份模型配置快照
cp -a "$DATA_DIR/local-model-config.json" "$DATA_DIR/local-model-config.json.$STAMP.bak"
```

`sqlite3 .backup`（或代码里的 `VACUUM INTO`）是**在线一致性快照**，不要求停机；直接 `cp` 一个还在写的 WAL 数据库可能得到不一致的副本。

### 后端已经自动做的事

- 每次保存模型配置快照，都会先轮转出 `local-model-config.json.bak`，再用「临时文件 + `rename`」原子替换，文件权限 `0600`、目录权限 `0700`。
- 每次本地结构迁移之前，会用 `VACUUM INTO` 在 `backups/` 下生成一份 `before-schema-v<N>-*.db`。
- 结构迁移与版本记录写在同一个事务里：迁移失败就整体回滚，不会留下半迁移状态。

## 三、迭代更新时的保护步骤

### 标准流程

```sh
# 1. 先备份，再动代码
DATA_DIR="$HOME/.local/share/clarkwei/data"
cp -a "$DATA_DIR" "$DATA_DIR.backup-$(date -u +%Y%m%dT%H%M%SZ)"

# 2. 确认 git 工作区干净，别把别人的改动混进来
git status --short

# 3. 重建后端（Go 是编译产物，不重建就是在跑旧代码）
cd backend && go build -o /tmp/clarkwei-server ./cmd/server

# 4. 用新二进制替换运行中的那个：先覆盖，再杀进程
#    顺序反了会被 watchdog 用旧二进制拉起，表现为「改了没生效」
cp /tmp/clarkwei-server ~/.local/share/clarkwei/clarkwei-server
pkill -f clarkwei-server

# 5. 起新后端后确认结构版本和数据行数没变
sqlite3 "$DATA_DIR/open_ai_canvas.db" "SELECT MAX(version) FROM local_schema_migrations;"
sqlite3 "$DATA_DIR/open_ai_canvas.db" "SELECT COUNT(*) FROM tasks;"
```

### 迁移是加性的，不会删你的数据

本地结构迁移（`backend/internal/database/local_schema.go`）遵循三条硬规则：

1. **只增不删。** 每个版本只新增表、列和索引，不重建已有表，不删列。v1–v15 全部是追加式的。
2. **启动时校验，不重建。** 每次启动跑 `requireReconciledSchema()` 校验结构完整性；结构缺表缺列就报错退出，**不会**删掉重建。旧迁移的实现和校验和不允许修改 —— 改了就等于伪造历史。
3. **不清理用户数据。** 迁移不会删任务、不会删素材、不会删画布。

一个例外要说明白：v14 `public-auth-accounts` 建立过 `accounts` / `auth_sessions` 两张表，v15 `retire-account-system` 把它们**删掉**了。这是唯一一次破坏性迁移，因为账号系统本身在 2026-11-07 从产品里整体退役。v15 之后的任何迁移都不会再出现这类操作；`requireReconciledSchema()` 现在会主动断言这两张表**不存在**，存在即报错。

### 模型清单会被脚本覆盖 —— 这是最容易丢配置的地方

模型清单的**唯一维护者**是 `scripts/expand_local_model_roster.py`。它在 `start.sh` 启动时自动跑，**会覆盖**数据目录里的快照。手工 PUT 的清单活不过下一次重启 —— 症状是「刚配好 36 个模型，一重启又只剩 4 个」。

想改模型清单，改代理的 `GET /v1/models` 列表（代理才是「这台机器到底能跑什么」的权威），不要改 `local-model-config.json`。

> **历史事故**：`start.sh` 的 `configure_channels()` 曾经内联一份只含 5 个模型的 JSON，直接 `PUT /api/workspace/model-config`。那是一次盲写 —— 一旦执行，代理侧的 36 个模型清单就被打回 5 个，用户挑不到 FLUX.2 Dev / H3 ref2v / AISHELL 音色等条目。该函数现在只调用 `scripts/heal-model-links.sh`，只在快照确实不完整时才重建。

自愈脚本 `scripts/heal-model-links.sh` 负责修复**链接完整性**，不是模型数量本身：

```sh
scripts/heal-model-links.sh              # 检查并修复
scripts/heal-model-links.sh --check-only # 只报告，不修复
scripts/heal-model-links.sh --strict     # 有问题时退出码非 0（给 CI 用）
```

诊断逻辑放在独立文件 `scripts/heal_model_links_check.py`（不是内嵌 heredoc —— bash 3.2 在 `$(...)` 里解析带引号的 heredoc 时，遇到注释里的撇号会直接语法报错，整个脚本都跑不起来）。

它检查五件事，诊断输出到 stderr，永远不影响启动流程：

1. 本地渠道的每个 profile 都带 `logicalModelId`（前端把它作为任务的 `logicalModelId` 提交；缺这个字段，后端会拒绝任务并报「必须指定系统渠道和模型」）
2. 五个默认选择（`imageModel` / `videoModel` / `textModel` / `audioModel` / `assistantModel`）都指向真实存在的模型
3. 四个能力清单（`imageModels` / `videoModels` / `textModels` / `audioModels`）都非空
4. 本地渠道 id 在后端准入表（admission map）里能查到 —— 退役渠道（如 `dgx-deepseek-local`）留着会被判成「模型目录已更新，请重新选择」
5. **本地 profile 没有指向代理已经不再提供的模型**。代理的 `GET /v1/models` 是「这台机器到底能跑什么」的权威；SDXL 在 2026-11-24 退役后，快照里仍留着 `dgx-sdxl-local::sdxl-base`，症状是选择器里仍能选中它，生成时才报一个和真实原因无关的上游错误。

修复优先走后端写路径（`PUT /api/workspace/model-config` 带 `expectedRevision`），revision 账本保持一致；后端没起来时退回直接改文件，并先留一份时间戳备份（`local-model-config.json.heal-<时间戳>.bak`）。

### 迭代后必查

```sh
# 结构版本没倒退、账号表确实已退役
sqlite3 "$DATA_DIR/open_ai_canvas.db" "SELECT MAX(version) FROM local_schema_migrations;"
sqlite3 "$DATA_DIR/open_ai_canvas.db" "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('accounts','auth_sessions');"   # 期望空

# 数据行数没变
sqlite3 "$DATA_DIR/open_ai_canvas.db" "SELECT COUNT(*) FROM tasks; SELECT COUNT(*) FROM resources;"

# 模型链接完整
scripts/heal-model-links.sh --check-only

# 清单与代理对齐（代理有 token 时要带头，否则会静默回落成最小清单）
scripts/verify_model_catalog_alignment.py
```

## 四、启动脚本的安全性

审计过的脚本（`start.sh`、`deploy/scripts/start-public.sh`、`deploy/scripts/clarkwei-public-watchdog.sh`、`scripts/heal-model-links.sh`）都没有针对主数据库的 `rm -rf`、`DROP TABLE` 或删数据目录的操作。具体边界：

- watchdog 的 `rm -rf` 只作用于**前端构建产物**目录（`~/.local/share/clarkwei/web.new`、临时 nginx 配置），不碰数据目录。
- 数据目录路径来自 `CANVAS_BACKEND_DATA_DIR` / `CLARKWEITV_BACKEND_DATA`，没有任何脚本会删除它。
- 迁移走 GORM / `local_schema.go` 的版本化迁移，不执行直接 SQL `DROP`。
- `start.sh` 的 `configure_channels()` 现在只跑自愈脚本（只读诊断 + 必要时重建），不再盲写模型配置。
- 唯一带 `DELETE FROM` 的是 `backend/cmd/migrate_local_models/main.go`，它清的是 `model_channels` / `channel_models` / `channel_model_variants` 三张**渠道目录表**，而且要交互式输入 `y` 才继续。本地模式下这三张表本来就是空的，这个工具也不在启动路径上。

### 品牌改名留下的两个坑

改名前后存在两套 label 与两套运行时目录，混用会让「改了没生效」：

| 旧 | 新 | 处理 |
| --- | --- | --- |
| launchd `com.beeftv.public-watchdog` | `com.clarkwei.public-watchdog` | `start-public.sh` 启动前自动 `bootout` 旧 label，否则两个实例抢同一批端口（18080 / 13001 / 8198） |
| launchd `com.beeftv.ngrok-watchdog` | `com.clarkwei.ngrok-watchdog` | 同上 |
| `~/.local/bin/beeftv-public-watchdog.sh` | `~/.local/bin/clarkwei-public-watchdog.sh` | `sync_watchdog()` 同步新副本；`stop` 同时杀旧副本 |
| `~/.local/share/beeftv/data/` | `~/.local/share/clarkwei/data/` | watchdog 自动迁移（见上文「品牌改名不会搬走数据」） |

启动前务必确认只有一个 watchdog 实例在跑。判断依据不是 `pgrep -f` 的数量（watchdog fork 出去的辅助子 shell 继承脚本 argv，会被误算成第二个实例），而是锁目录里的 PID 与父子关系。

### 改名留下的第三个坑：浏览器里的令牌键

品牌改名把前端存令牌的 `localStorage` 键一起换了名：

| 旧键 | 新键 | 存的东西 |
| --- | --- | --- |
| `beeftv.access.token` | `clarkweitv.access.token` | 部署级访问令牌（公网形态的入口凭据） |
| `beeftv.auth.token` | `clarkweitv.auth.token` | 会话令牌（账号系统退役后已无写入方，但旧浏览器里还留着） |

改名后如果只读新键，**老用户浏览器里存的令牌会变成孤儿**：读不到 → 以匿名身份发请求 → 配了 `CANVAS_ACCESS_TOKEN` 的实例全量 401，表现为「升级后突然什么都写不了」。

现在的处理：`web/src/services/api/access-token.ts` 与 `auth-token.ts` 在读不到新键时会回读旧键，**把值迁移到新键**再删除旧键（登出时两个键都清掉）。迁移是幂等的，不会丢令牌。

对应的请求头也保留了两个名字，后端两个都收：

| 头名 | 状态 |
| --- | --- |
| `X-Beeftv-Access-Token` | 改名前的构建在发，后端仍接受 |
| `X-Clarkwei-Access-Token` | 改名后的构建在发，后端仍接受 |

后端优先读 canonical 头，读不到再读别名头，然后是 `?access_token=` 查询参数，最后是 `clarkwei_access` cookie（改名前的 `beeftv_access` 也读）（**只在 GET/HEAD 生效**，写操作不认 cookie，所以不引入 CSRF 面）。CORS 的 `Access-Control-Allow-Headers` 两个名字都要列出，否则预检会失败。

回归测试：`web/test/token-key-migration.test.ts`（5 项，锁定旧键迁移与登出清理）、`backend/internal/handler/access_token_test.go` 的 `TestAccessTokenAcceptsBothHeaderNames`（锁定两个头名必须是不同的字面量，防止批量改名脚本再次把它们折叠成同一个名字）。

## 五、数据保护清单

迭代更新前逐条确认：

- [ ] 已备份整个数据目录（或至少数据库 + 模型配置快照）
- [ ] `git status --short` 干净，不覆盖别人的改动
- [ ] 后端**重新编译**后再替换二进制，且先覆盖文件再杀进程
- [ ] 知道哪个目录是本次真正的数据目录（不要把 `backend/data` 当成正式库）
- [ ] 没有手工编辑 `local-model-config.json` 并指望它留下来（清单的唯一真源是代理）
- [ ] 迭代后跑过 `heal-model-links.sh --check-only`，并核对任务/资源行数没变
- [ ] 迭代后浏览器里令牌仍然有效（配置了 `CANVAS_ACCESS_TOKEN` 的实例尤其要试一次写操作）
- [ ] 没有删除 `open_ai_canvas.db`、`local-model-config.json`、`.settings-key`、`resources/`
