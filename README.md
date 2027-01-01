# notea

把语雀「小记」抓取到本地 sqlite，按月生成 HTML + Markdown，还能增量回传到语雀知识库。日常一条全局命令 `notea sync` 跑完全流程（也兼容 `python3 -m notea` 和 `notea`）。



* 抓取：默认按 **MCP（yuque-mcp）→ Playwright（浏览器）** 两级通道自动降级，MCP 优先走 Token 无需浏览器 Cookie；边抓边入库（按 id 幂等，可中断续跑）

* 存储：单文件 sqlite，字段与语雀原始结构对应，可直接用 SQL /pandas/ AI 处理

* 导出：每月一个 HTML，按年份放进 `~/.notea/exports/yyyy/`，文件名 `小记｜yyyy年MM月.html`，格式已从语雀 lake 清洗为标准 HTML

## 安装与调用（pipx 隔离 CLI）

本工具按**标准 Python CLI 工具**分发：代码安装与用户数据彻底分离。推荐使用 `pipx` 安装到独立虚拟环境，全局命令落在 `~/.local/bin/notea`（需已在 PATH 中），不依赖 pyenv 或仓库所在位置，也不需要根目录的兼容脚本。

### 1. 安装

```bash
# 在仓库目录下执行（推荐 --editable 开发模式：改包源码立即生效）
pipx install --python ~/.pyenv/versions/3.12.3/bin/python3 --editable .
# 若不想用 pyenv 的 3.12，也可直接：pipx install --editable .

# 安装或升级 playwright 后，确保对应版本的 Chromium 驱动已下载
~/.local/pipx/venvs/notea/bin/python -m playwright install chromium
```

正式使用（非开发模式）也可以 `pipx install .`，更新代码后执行 `pipx upgrade notea` 或 `pipx reinstall --editable .`。

### 2. 日常使用

装好后在**任意目录**直接敲：

```bash
notea login                   # 首次使用：弹出浏览器扫码登录
notea sync                    # 一键增量：抓 → 导 → 传
notea --help                  # 查看全部子命令
python3 -m notea sync  # 备用：在源码仓库目录下用模块方式运行
```

子命令：`login` / `fetch` / `export` / `upload` / `sync` / `status`（别名 `stats`）/ `fetch-js` / `help`。
所有子命令支持标准 `-h` / `--help`，顶层支持 `--version` 和无参帮助。退出码：`0` 成功，`1` 业务参数或运行前错误（argparse 语法解析错误为 `2`），`2` 未登录或缺少 token，`3` 接口异常（含 429）或上传有失败篇目。

### 3. 交互模式（菜单选择 / REPL）

不带子命令直接运行（或在任意目录敲 `notea repl`），默认进入**菜单选择模式**，不用记命令和参数：

- **操作方式**：每项前面都标有 `1.`、`2.`… 数字编号，直接按**数字键**立即选中执行；也可按 `↑` / `↓`（或 `k` / `j`）移动高亮后 `回车` 确认；二级菜单最后一项固定为 `0. 返回主菜单`，按 `0`（或 `q` / `Esc`）返回主菜单（主菜单按 `0` / `q` / `Esc` 退出）。右侧说明列按终端列宽对齐；每次进入/返回菜单自动清当前屏，只显示当前菜单（历史输出仍可向上滚动查看）。`状态` / `帮助` 执行完后会停留在结果页面，按任意键才返回主菜单，不会一闪而过。
- **主菜单（8 项）**：`1. 同步 sync`、`2. 抓取 fetch`、`3. 导出 export`、`4. 上传 upload`、`5. 状态 status`、`6. 手动`、`7. 帮助 help`、`8. 退出`（菜单不单列登录入口，需要登录时自动弹浏览器授权页，登录状态在「状态」里查看）。
- **二级菜单选执行方式**：选中 `sync` / `fetch` / `export` / `upload` 后会弹出对应的方式菜单，例如：
  - `sync`：增量同步、时间段同步、全量同步、`0. 返回主菜单`（不再列「增量预览」；命令行 `notea sync --dry-run` 仍可用）。
  - `fetch`：增量抓取、时间段抓取、全量抓取、`0. 返回主菜单`。
  - `export`：增量导出、时间段导出（输入起止月，结束月回车表示至今；生成该范围专属索引页）、全量重写导出、`0. 返回主菜单`。
  - `upload`：增量上传、指定范围重传（起止月）、全量重传、`0. 返回主菜单`（不再列「预览差异」；命令行 `notea upload --dry-run` 仍可用）。
  - `export`：增量导出（按指纹只写变化月份）或全量重写。
- **手动输入模式**：主菜单选「手动」可切回 `notea> ` 提示符直接敲子命令（支持 Tab 补全与历史记录）；输入 `menu`（或 `m`）回到选择菜单，`exit` 退出整个会话。
- **中断安全**：抓取/上传在菜单模式下以独立子进程执行，按 `Ctrl+C` 只中止当前这一条命令并自动清理浏览器，随后回到菜单，不会卡死会话。
- 非交互终端（管道输入、重定向）会自动降级为「编号列表 + 输入序号或名称」，方便脚本化测试。

### 4. 任务完成系统通知（macOS 原生通知中心）

跑完耗时任务后不用一直盯着终端：默认在 `sync`、`fetch`、`export`、`upload` 结束时弹 macOS 系统通知横幅（在交互菜单里执行同样生效，且只弹一次）。

- **通知内容**：成功（`✅`）/ 未完成（`❌`，附退出码）/ 已中断（`⚠️`，Ctrl+C 时），副标题与正文会带上任务摘要（如抓取新增条数、上传更新/跳过月份数、同步范围、总耗时），并配提示音（成功 `Glass`、异常/中断 `Basso`）。
- **单次关闭或强制开启**：
  - `notea sync --no-notify`：本次跑完不弹通知（`fetch` / `export` / `upload` 同理）。
  - `notea sync --notify`：即使全局默认关闭，本次也弹通知。
- **全局默认关闭**：在 `~/.notea/config.json` 里加 `"notify": false`，例如 `{"repo": "your-name/notes", "notify": false}`。
- **权限提示**：通知通过 macOS 自带 `osascript display notification` 发送（零第三方依赖）。若第一次没看到右上角横幅，去「系统设置 → 通知」找到「Script Editor」（或 osascript）开启「允许通知」并选择「横幅」样式即可。非 macOS 平台会自动跳过。


## 目录与数据位置

仓库里只放代码与打包配置（**不再存放数据库和导出文件**）：

```
notea/
├── pyproject.toml      # 打包声明：[project.scripts] notea = notea.cli:main
├── notea/ # Python 包（内部统一相对导入）
│   ├── __init__.py     # 版本号 __version__
│   ├── __main__.py     # 支持 python3 -m notea
│   ├── cli.py          # 唯一 CLI 入口：参数解析、子命令分发、退出码
│   ├── common.py       # 共享基础：路径常量、备份、月份/时间工具、建表与写库
│   ├── fetch.py        # 抓取主循环与入库调度（兼容适配器与浏览器会话）
│   ├── fetch_sources.py # MCP(stdio yuque-mcp) 抓取通道适配器（含防封 IP 节流与 429 退避）
│   ├── export.py       # 导出逻辑：按月 HTML + Markdown（纯函数 export_notes）
│   ├── api.py          # 语雀 OpenAPI 客户端（上传用）
│   └── upload.py       # Markdown 增量上传（三级漏斗：stat → 哈希 → 接口写）
├── LICENSE
└── README.md
```

所有个人数据统一存放在用户主目录下的 **`~/.notea/`**，无论从哪个目录、哪种方式调用，读写的都是这一份数据：

```
~/.notea/
├── token               # 语雀 OpenAPI Token（权限 600）
├── history             # REPL 交互模式的历史命令记录
├── profile/            # Playwright 浏览器持久化登录态
├── data/
│   ├── notea.db  # sqlite 主库（notes + uploads + export_state）
│   ├── SYNC_LOG.md     # 抓取时间线日志
│   ├── backups/        # fetch 前自动备份的 sqlite 快照（滚动保留最近 3 份）
│   └── legacy_json/    # 早期手动抓取的 JSON 中间快照归档
└── exports/            # 按月 HTML + Markdown 导出结果
    ├── 00-索引.html     # 总索引（浏览器打开它）
    ├── 00-索引.md
    └── yyyy/           # 每年一个文件夹
        ├── 小记｜yyyy年MM月.html
        └── 小记｜yyyy年MM月.md
```

默认路径来自 `common.py` 的 `DATA_HOME`（`~/.notea`）。如需整体更换数据根目录，设环境变量 `NOTEA_HOME`；单次临时指定则用 `--db` / `--out` 参数。`~/.notea/` 不在 git 仓库内，个人小记不会进入 GitHub。

上传/一键同步的目标知识库按 `--repo` 参数 → 环境变量 `NOTEA_REPO` → `~/.notea/config.json` 里的 `{"repo": "用户名/知识库"}` 顺序读取。上传 Token 放在 `~/.notea/token`（权限 `600`），也可用环境变量 `YUQUE_TOKEN`。

包内模块单向依赖：`cli.py` 调用 `fetch.py` / `export.py` / `upload.py`，后两者依赖 `common.py`，上传经 `api.py` 访问语雀 OpenAPI。

## 环境要求

* Python 3.10+（pipx 隔离环境内已装好 `playwright`，与其余依赖互不影响）
* 浏览器驱动：首次安装或 pipx 环境内 playwright 版本变化后，用 `~/.local/pipx/venvs/notea/bin/python -m playwright install chromium` 下载对应 Chromium
* 抓取与上传需要联网及相应登录态/Token；导出与查看 `status` 纯本地，不需要联网

## 一、抓取数据

抓取采用 **MCP → Playwright** 两级通道自动降级（默认 `--engine auto`）：

1. **MCP（优先通道，官方 `yuque-mcp` 服务）**：启动本地 `yuque-mcp`（stdio JSON-RPC，自动查找 `~/.local/bin/yuque-mcp` 或 PATH 中的 `yuque-mcp` / `npx -y yuque-mcp`，也可设 `NOTEA_MCP_BIN` 指定），调用 `yuque_list_notes` 工具分页抓取（单页 **50 条**，底层走 `GET /api/v2/notes` + `X-Auth-Token`）。**不需要浏览器 Cookie，不弹登录窗**。内置防封 IP 保护：默认页间隔 1.5s（叠加请求耗时约 2s 一发），通道层硬节流强制两次请求发起间隔 ≥1.5s；命中 429/限流时先冷却 20 秒重试 1 次。
   - **正文说明**：该工具为节省 token，列表只返回纯文本预览 `content_preview`（最多 100 字）。入库时启用防降级保护：**MCP 预览只更新元数据，不会覆盖库内已有的更长正文**；新出现的 id 会先记录预览，后续用 Playwright 网页接口（返回完整 `abstract`）同步时会自动补齐正文。
2. **Playwright（降级兜底）**：当发生以下任一情况时自动降级到 Playwright 浏览器网页接口抓取（单页 20 条，返回与库内完全一致的完整 `abstract`）：
   - 本机没有安装/找不到 `yuque-mcp` 服务，或启动、`initialize` 握手失败；
   - 缺少 API Token 或 Token 无效（401/403）；
   - MCP 调用过程中报错、超时、返回结构异常；
   - 被服务端限流或拦截（429 冷却重试后仍失败等）。
   Playwright 通道保留原有自动登录能力：Cookie 失效（401）时自动弹出浏览器登录授权页，登录成功后复用会话继续抓，并把登录态持久化到 `~/.notea/auth.json`（600 权限）供下次自动注入。

如需锁定某一个通道（不自动降级），可传 `--engine mcp` 或 `--engine playwright`（或设环境变量 `NOTEA_FETCH_ENGINE`）。

### 1.0 命令行同步（推荐）

一次性准备（首次使用或迁移数据目录后）：

```
# 菜单中已去掉单独的「登录」入口：
# - 抓取时若 cookie 失效（401/403），默认直接弹出浏览器登录授权页，扫码登录后自动接着抓
# - 上传时若缺少 Token 或返回 401，也会直接弹出浏览器登录授权页（上传接口走 API Token，若仍 401 需按提示更新 ~/.notea/token）
# - 菜单「5. 状态 status」会显示当前本地 Cookie 登录状态与有效期
notea login              # （可选）也可在终端手动执行：弹出浏览器扫码登录，登录态存到 ~/.notea/profile
```


登录态存在 `~/.notea/profile`，只在本机，不会上传任何服务器。

> **解释器要选对**：抓取依赖 playwright，得用装了它的那个 python。本机是 `~/.pyenv/shims/python3`（3.12.3），系统自带的 `python3` 可能没装。报 `ModuleNotFoundError: No module named 'playwright'` 时先 `~/.pyenv/shims/python3 -c "import playwright"` 确认一下，或者干脆 `alias yq='~/.pyenv/shims/notea'`。

之后日常同步：

```
notea fetch                              # 增量（默认）：遇到整页无变化就停
notea fetch --full                       # 全量：翻完所有页，补历史漏抓
notea fetch --from 2026-11               # 只抓 2026-11 至今
notea fetch --from 2026-09 --to 2026-10  # 指定区间，含边界月
notea export                             # 抓完导出 HTML + Markdown（只重写有变化的月份）
notea upload                             # 再把 Markdown 增量传到语雀知识库
notea status                             # 看库里多少条、最近几个月、Cookie 登录状态
```

**三种模式怎么选**

| 模式 | 命令 | 停止条件 | 典型耗时 |
| --- | --- | --- | --- |
| 增量（默认） | `fetch` | 某整页都没有新增或修改，就停 | MCP / Playwright 通常几秒到几十秒 |
| 全量 | `fetch --full` | 翻完所有页 | MCP 约 6–7 分钟（限速保护）；Playwright 约 9–12 分钟 |
| 时间段 | `fetch --from/--to` | 整页更新时间早于起始月就停 | 通常几秒到半分钟 |

- 日常就用默认的**增量**：只处理有新内容或改过的部分，库内旧数据不会被动。
- 换了电脑、怀疑漏抓、或做过大范围回改，跑一次 `--full` 兜底。
- 指定了 `--from/--to` 时，以时间段为准，`--full` 不生效（会提示一句）。

`fetch` 的可选参数：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--engine` | `auto` | `auto` 按 MCP → Playwright 两级自动降级；也可指定 `mcp` / `playwright` 锁定单通道 |
| `--full` | 关 | 全量模式，翻完所有页 |
| `--from` / `--to` | 不限 | 按创建时间筛，格式 `YYYY-MM` 或 `YYYY-MM-DD`，边界月包含 |
| `--db` | `~/.notea/data/notea.db` | 目标数据库 |
| `--interval` | 自动 | 每页间隔秒数（默认 MCP `1.5` 防封 IP、Playwright `1.2`；MCP 通道内置最小发起间隔硬节流，传入过小值也会按 1.5s 安全下限执行） |
| `--max-pages` | 不限 | 最多抓几页（MCP 每页 50 条，Playwright 每页 20 条） |
| `--offset` | `0` | 起始 offset，断点续跑用 |
| `--show` | 关 | 显示浏览器窗口，排查问题时看页面（仅降级到 Playwright 时生效） |
| `--no-auto-login` | 关 | 兜底浏览器抓取登录失效时只提示，不自动弹出登录窗口 |
| `--login-wait` | 300 | 自动登录最长等待秒数 |

退出码：`0` 成功、`2` 未登录或登录失效、`3` 接口异常（含 429 限流）、`1` 参数错误。

**忘了参数怎么写？**

直接不带参数跑，会把所有命令和每个命令的全部参数列出来：

```
notea           # 完整说明（命令 + 全部参数 + 常用示例）
notea help      # 同上
notea help fetch   # 只看 fetch 的参数
notea fetch -h     # 等价的传统写法
notea -h           # 同上，看总览
```

帮助内容是从参数定义自动生成的，改代码不会出现文档和实际参数对不上的情况。
命令可随时 Ctrl+C 中断，已入库数据不受影响，重跑同一条命令会接着抓。

**防降级**：列表接口对长小记只返回截断摘要（带 `note-viewmore` 标记）。写入时如果库内已有完整正文，会保留旧正文、只更新时间和标签，不会让摘要把完整内容覆盖掉。

### 1.1 一键跑完整条链路（sync，最省事）

一条命令依次跑完 `fetch → export → upload`，哪一步失败就停在哪一步，不会拿着旧数据接着传：

```
notea sync                                 # 增量：抓新 → 导变化月份 → 传变化月份
notea sync --from 2026-11                  # 时间段：只抓/只传 2026-11 至今
notea sync --from 2026-11 --to 2026-11     # 时间段：只处理 2026年11月
notea sync --full                          # 全量：全量抓 → 全量重写导出 → 全量重传
```

三个模式各自做了什么：

| 模式 | fetch | export | upload |
| --- | --- | --- | --- |
| 默认（增量） | 遇到整页无变化就停 | 全库扫描，只重写数据变了的月份 | 只传正文变了的月份 |
| `--from/--to` | 按时间段抓，整页早于起始月提前停 | 同上（保证月页与主索引链接一致） | 只传指定月份范围内有变化的 |
| `--full` | 翻完所有页 | 忽略指纹全部重写 | 忽略哈希全部重传 |

几个实用的开关：

- `--dry-run`：抓取和导出照常做，**只有最后一步上传改为预演**（不改动语雀），适合先看要动哪几篇
- `--force`：不改变 fetch/export 的模式，只让最后一步上传忽略哈希（比如 `sync --from 2026-11 --force` 强刷 11 月以来的语雀文档）
- 复用了 fetch 的全部保障：登录失效自动弹登录（`--no-auto-login` 可关）、`--interval` 限速（默认 1.2 秒）、`--show` 显示浏览器窗口

典型输出（增量日常跑，十几秒）：

```
=== 一键同步 · 增量（只抓新的 + 只导变化的 + 只传变化的） ===

[1/3] fetch 抓取小记
...
[2/3] export 导出 HTML + Markdown
共 72 个月份文件（HTML + Markdown，8825 条小记）：写入 0，跳过 72（数据未变）

[3/3] upload 上传到语雀知识库
完成：共 72 个月，新建 0，更新 1，跳过 71（文件未动 0），失败 0

三步全部完成（...），总耗时 17.3 秒。
```

### 1.2 单步分开跑

### 1.3 在助手会话里抓（另一种方式）

`fetch_notes.fetch_all()` 的第一个参数是一个「会话对象」，只要它提供 `js(code)` 方法（在已登录的小记页面上下文执行 JS 并返回字符串）即可。也可直接让豆包助手帮你抓：

> 帮我更新语雀小记数据，用 notea 抓 2026-01 到 2026-06

助手会打开 [https://www.yuque.com/dashboard/notes](https://www.yuque.com/dashboard/notes) 确认登录态，然后调用：

```
import sys
sys.path.insert(0, "<工具目录绝对路径>")
import fetch_notes

fetch_notes.fetch_all(bu)                                # 全量
fetch_notes.fetch_all(bu, start="2026-01", end="2026-06") # 指定区间
```

### 1.4 只抓指定时间段

`start` / `end` 按**创建时间**（北京时间）筛选，**边界月份包含在内**，格式 `YYYY-MM` 或 `YYYY-MM-DD`：



```
fetch_notes.fetch_all(bu, start="2026-01", end="2026-06")  # 2026 年上半年
fetch_notes.fetch_all(bu, start="2025-03", end="2025-03")  # 只要 2025 年 3 月
fetch_notes.fetch_all(bu, start="2026-08")                 # 从 2026 年 8 月至今
fetch_notes.fetch_all(bu, end="2024-12")                   # 截至 2024 年底
fetch_notes.fetch_range(bu, "2026-01", "2026-06")          # 语义化等价写法
```

抓取策略（自动，无需配置）：

1. 语雀接口只接受 `order=content_updated_at`，传 `created_at` 会直接返回 **422**，所以统一按更新时间倒序扫描。

2. **提前停止**：`created_at <= updated_at` 恒成立，因此当整页的 `updated_at` 都早于起始月时，后面不可能再命中，立即停止。停之前还会校验跨页仍是倒序（防置顶、防异常），不一致就继续扫。

3. 入库前按 `created_at` 本地过滤，只写区间内的小记，其他月份不受影响。

4. 实测 `--from 2026-11`：改前全量扫约 430 页（约 9 分钟），改后 18 页、约 47 秒，命中结果完全一致。

控制参数：

| 参数             | 默认                    | 说明                            |
| -------------- | --------------------- | ----------------------------- |
| `interval`     | `1.2`                 | 每页间隔秒数，**不要低于 1**            |
| `start_offset` | `0`                   | 起始 offset，可用于断点续跑            |
| `max_pages`    | `None`                | 最多抓几页（每页 20 条）               |
| `db_path`      | `~/.notea/data/notea.db` | 目标数据库                         |
| `fast`         | —                     | 已废弃，保留仅为兼容旧调用，传什么都不影响行为      |

返回值：`total`（入库条数）、`matched`（命中）、`scanned`（实际扫描）、`pages`、`db_path`、

`start`、`end`、`mode`（`all` / `range_updated_sorted` / `full_scan_filtered`）、`stopped_early`。

### 1.5 应急：手动在浏览器控制台跑



1. 打开 [https://www.yuque.com/dashboard/notes](https://www.yuque.com/dashboard/notes) 并登录

2. F12 → Console

3. 先取出单页脚本，改 `offset` 反复执行



```
notea fetch-js --offset 0 --limit 20
notea fetch-js --order created_at --limit 20   # 按创建时间排序
```

拿到 JSON 后自行入库（不推荐，仅用于排查问题）。

### 1.6 同步日志

每次 `fetch_all` 结束都会自动往 `~/.notea/data/SYNC_LOG.md` 追加一行，不用手动记：

| 同步时间 | 方式 | 扫描 | 新增 | 库内条数 | 最新更新 | 备注 |
|---|---|---|---|---|---|---|
| 2026-12-07 00:35 | 增量 | 80 | 0 | 8584 | 2026-12-06 12:21 | 无新增、无改动 |

* `扫描` 本次翻到的条数，`新增` 真正入库的新 id 数（重复翻页不会重复计数）
* `库内条数` / `最新更新` 抓完后的库状态，最新更新为北京时间
* 写日志失败只静默跳过，不影响抓取结果

想单独补记一条：


```
python3 -c "import yuque_common as y; y.append_sync_log(mode='手动', scanned=0, added=0, total=8584, latest='2026-12-06 12:21', note='备注')"
```

## 二、上传到语雀知识库（可选）

把 `~/.notea/exports/yyyy/小记｜yyyy年MM月.md` 同步进语雀知识库，**按正文哈希做增量**：没变的月份一个请求都不发。

```
notea upload --dry-run   # 先看差异，不改动语雀
notea upload             # 真正上传
```

典型一次输出：

```
知识库：目标知识库（your-name/notes，替换为你自己的知识库），待处理 72 个月
  小记｜2026年12月  已更新（10504 字符）

完成：共 72 个月，新建 0，更新 1，跳过 71（文件未动 71），失败 0
知识库：https://www.yuque.com/your-name/notes
```

**增量是怎么判断的**

三级漏斗，越往后越贵，能停就停：

1. **文件 stat**：`uploads` 表记着上次上传时文件的 size 与 mtime，没动就连读都不读（输出里的「文件未动 N」）
2. **正文哈希**：文件被重写过（哪怕只改了一个字节），才读出来算 sha256；和上次一致就只更新 stat、不发请求
3. **接口写**：哈希变了才 `PUT` 覆盖；语雀上没有这篇才 `POST` 新建，并自动归到对应年份目录

所以日常一轮只会有 1–3 篇真正发请求，其余 69 篇连文件都不打开。

**三种模式**

`upload` 用 `-m/--mode` 选口径，默认 `incremental`：

| 模式 | 传哪些 | 判定 | 典型场景 |
| --- | --- | --- | --- |
| `incremental`（默认） | 全部月份 | 只传正文哈希变了的 | 日常同步 |
| `range` | `--from/--to` 划的范围 | **忽略哈希，范围内全部重传** | 只想刷新某几个月 |
| `full` | 全部月份 | **忽略哈希，全部重传** | 换知识库、改过模板后整体刷新 |

```
notea upload                                  # 增量，只动有变化的
notea upload --from 2026-11 --to 2026-11      # 增量 + 只看这一个月
notea upload --mode range --from 2026-11      # 这一个月强制重传
notea upload --full                           # 全量重传（= --mode full）
```

几个约定：

- `--from/--to` 是**月份**粒度（`YYYY-MM`，也接受 `YYYY-MM-DD`，但只会取到月），两头都含
- 增量模式配 `--from/--to`，是「只在这个范围里找有变化的」，没变照样跳过
- `range` 模式必须给范围，否则直接报错退出（不会误传全库）
- `--force` 仍然保留，含义是「忽略哈希」，可单独和 `--from/--to` 组合；`--full` 就是它的全量版
- `--dry-run` 和三种模式都能一起用，先看要动几篇
- `mode range` / `mode full` 下如果中途 429 中断，重跑会从头再来一遍（因为不看哈希），建议加 `--interval 2`

**目录怎么处理**

接口 `PUT /repos/{book_id}/toc` 支持 `appendNode`。上传时先读目录：没有本年「yyyy年」分组就建一个，再把新月份尾插进去；已经在目录里的不动，所以不会出现重复节点。

**token 从哪来**

按顺序找，第一个命中就用：

1. 环境变量 `YUQUE_TOKEN`
2. `~/.notea/token`（一行纯文本；已独立存放，权限 600，不依赖 yuque skill 目录）
3. `~/.agents/skills/yuque/.env` 里的 `TOKEN` / `YUQUE_TOKEN`（既有配置，直接复用）

**参数**

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--repo` | `NOTEA_REPO` 或 `~/.notea/config.json` 中的 `repo` | 目标知识库，`用户/知识库` 形式 |
| `--out` | `~/.notea/exports/` | 从哪读 Markdown |
| `-m, --mode` | `incremental` | `incremental` / `range` / `full`，见上面三种模式 |
| `--from` / `--to` | 不限 | 月份范围，格式 `YYYY-MM`，两头都含 |
| `--full` | 关 | 等同 `--mode full`（注意和 `export --full` 不是一回事：那边是重写文件） |
| `--force` | 关 | 忽略哈希；配合 `--from/--to` 可只强刷某几段 |
| `--dry-run` | 关 | 只对比，不发写请求 |
| `--no-toc` | 关 | 只同步正文，不动目录 |
| `--interval` | 1.2 | 请求间隔秒数，**不要低于 1** |

**注意**

- 上传前先 `export`，否则传上去的是旧的导出文件
- 语雀对 token 调用有频率限制，偶发 429 会自动退避重试 3 次，仍失败就跳过这一篇、下次补
- 正文里只有本地意义的「> 返回索引：../00-索引.md」会在上传时自动去掉，语雀上不会出现死链

## 三、生成按月 HTML



```
notea export
```

默认读 `~/.notea/data/notea.db`，写到 `~/.notea/exports/`：



* `00-索引.html` — 全部月份导航（建议从这页开始看），按年分组、带相对数量条

* `yyyy/小记｜yyyy年MM月.html` — 每月一个文件，按年份分目录存放，按创建时间升序
* **默认只重写数据有变化的月份**：每月算一个内容指纹（正文 + 时间 + id 的 sha256）存在库里的 `export_state` 表，指纹没变就跳过写盘，文件 mtime 不会乱跳；要强制全量重写用 `--full`
* 索引页每次都重生成，但内容只跟数据走（页脚是「数据截至」而不是导出时刻），所以重复导出是字节级一致的

* 年份目录在导出时自动创建，例如 `exports/2026/`、`exports/2025/`；跨年的上月/下月翻页链接会自动写成 `../2025/...` 这种相对路径

**Markdown 长什么样**

按「月份 → 日期 → 时间」三级标题组织，粘贴到语雀、Obsidian 都能直接用大纲跳转：

```markdown
# 小记｜2026年12月

> 共 93 条 · 2026-12-01 至 2026-12-11 · 数据截至 2026-12-11 19:05

## 2026-12-01

### 08:07

小红书投资反向指标

### 17:13 · 改 18:02

借用一段话，低级的快乐通过放纵就可获得……
```

* 同一天改过的笔记，时间后面跟「改 HH:MM」；跨天修改的，正文前加一行 `> ✎ 更新于 …`
* 页眉写的是「数据截至 最近一条的修改时间」，不是「导出于」运行时间——只有数据真的变了正文才变，重复导出哈希不变，`upload` 的增量才有意义
* 笔记自带的标题统一降两级（`#` → `###`），不会和月份/日期/时间标题撞级；代码块里的 `#` 不动
* 链接卡片只保留「标题 + 链接」，不再把 URL 重复贴一遍（旧版会重复，已在本次修掉）
* 标签行形如 `标签：#读书 #笔记`（标签名用行内代码包裹），图片保留语雀 CDN 原地址

排版与阅读体验：



* 月份页按天分组，日期标题滚动时吸顶；每条小记左侧是时间栏，右侧是正文，长月份也能快速定位

* 时间栏显示创建时间（北京时间）；当天改过的在下方标注「改 HH:MM」，跨天改过的在正文下标注「更新于 yyyy-MM-dd HH:MM」

* 标签显示为 `#标签` 徽章；无文字内容的小记显示「（无文字内容）」，不会留下空白

* 保留标题、列表、表格、引用、图片、代码块、链接卡片；图片用原始 CDN 链接，点击在新标签页打开原图

* 宽表格放在可横向滚动的容器里，不会把页面撑开

* 跟随系统深浅色；打印时隐藏导航、避免小记被分页截断

* 页脚可返回索引、翻到上 / 下个月份

* lake 专有属性已清洗，样式内联在 `<style>` 里，粘贴到语雀 / Notion / 公众号等编辑器不易丢样式

### 2.1 只导出指定时间段



```
notea export --from 2026-01 --to 2026-06   # 2026 上半年（含两端）
notea export --from 2025-03 --to 2025-03   # 只要 2025 年 3 月
notea export --from 2026-08                 # 从 2026 年 8 月至今
notea export --to 2021-12                   # 截至 2021 年底
notea export --from 2026-01-15 --to 2026-03-31  # 精确日期也可，仍按整月归档
```



* `--from` / `--start`：起始月份（**含**）；`--to` / `--end`：结束月份（**含**）

* 按**创建时间**（北京时间）归月，跨月内容归入创建月

* 月份文件仍是同名 `小记｜yyyy年MM月.html`，只是落在各自的年份目录里（内容为该月全部小记）

* 索引页使用**独立文件名**，不覆盖全量索引：


  * 范围 `00-索引｜2026年01月-2026年06月.html`

  * 单月 `00-索引｜2025年03月.html`

  * 起始 `00-索引｜2026年08月起.html`

  * 结束 `00-索引｜截至2021年12月.html`

## 四、查看统计



```
notea stats
```

输出：总条数、有内容条数、带标签条数、时间范围、数据库路径。

## 本地数据库备份与恢复

每次执行 `fetch`（包括 `sync` 里的抓取步骤）在真正写库前，会自动把当前 sqlite 备份到 `~/.notea/data/backups/`：

- 使用 sqlite3 在线备份接口生成完整快照，滚动保留**最近 3 份**，更早的自动清理；
- 新库、空库（0 条数据）不备份，避免空快照顶掉有效备份；
- 如某次只想抓取不想生成快照，加 `--no-backup` 跳过。

万一本地库被写坏或误删，关闭工具后用任意一份快照恢复：

```bash
cp ~/.notea/data/backups/yuque_notes-最新时间戳.db ~/.notea/data/notea.db
notea status
```

## 命令速查



| 命令                                                          | 说明               |
| ----------------------------------------------------------- | ---------------- |
| `notea login`                               | 首次登录，登录态存本机      |
| `notea sync`                                | 一键：增量抓 → 导 → 传    |
| `notea sync --from 2026-11`                 | 一键：只同步 2026-11 至今   |
| `notea sync --full`                         | 一键：全量抓 → 全量导 → 全量传 |
| `notea fetch`                               | 增量同步到 sqlite（默认） |
| `notea fetch --full`                        | 全量重扫所有页        |
| `notea fetch --from 2026-11`                | 只同步 2026-11 至今    |
| `notea fetch --from 2026-09 --to 2026-10`   | 同步指定区间           |
| `notea export`                              | 同步后导出 HTML + Markdown |
| `notea upload --dry-run`                    | 看哪些月份需要上传     |
| `notea upload`                              | 增量上传到语雀知识库    |
| `notea status`                              | 看库内条数与登录态        |
| `notea`（终端下不带参数） / `notea repl`          | 进入交互模式（REPL）        |
| `notea help fetch`                          | 看某个命令的全部参数       |
| `notea export`                             | 生成全部月份 HTML + 索引 |
| `notea export --from 2026-01 --to 2026-06` | 只导出区间（含两端）       |
| `notea export --db a.db --out 目录`          | 指定数据库 / 输出目录     |
| `notea status`（或 `stats`）                              | 查看数据库统计          |
| `notea fetch-js --offset 0 --limit 20`     | 输出浏览器控制台手动抓取用的 JS        |
| `notea --help`                             | 查看帮助             |

`--from` / `--to` 同时接受 `--start` / `--end` 别名；格式支持 `YYYY-MM` 与 `YYYY-MM-DD`。

## 数据库结构

表 `notes`：



| 字段             | 类型                  | 说明                                     |
| -------------- | ------------------- | -------------------------------------- |
| `id`           | INTEGER PRIMARY KEY | 小记 ID                                  |
| `created_at`   | TEXT                | 创建时间（UTC ISO8601）                      |
| `updated_at`   | TEXT                | 更新时间（UTC ISO8601）                      |
| `published_at` | TEXT                | 发布时间（UTC ISO8601）                      |
| `tags`         | TEXT                | 标签 JSON 数组 `[{"id":...,"name":"..."}]` |
| `word_count`   | INTEGER             | 字数                                     |
| `content`      | TEXT                | 内容（语雀 lake HTML 原文）                    |

时间字段存 UTC，导出时统一转北京时间归月，所以不会出现「月初的小记跑到上月」。

可直接用 SQL、SQLiteStudio、pandas 或 AI 工具继续分析。

## 常见问题

**抓取提示未登录 / 401？**

不用管，`fetch` 会自己弹出登录窗口：识别到失效 → 提示一句 → 打开浏览器等你登录 → 登录成功自动关窗、继续把原来的同步跑完。你只要在弹出的窗口里扫码即可。

不想要这个行为就加 `--no-auto-login`，改成只提示。登录态约几个月有效，过期返回 401。
在助手会话里抓则确认浏览器已登录 [https://www.yuque.com/dashboard/notes](https://www.yuque.com/dashboard/notes)，并先导航到该页再抓取。

**`fetch` 报 http_429 / 退出码 3？**

被限流了。等几分钟到一小时再试，或把间隔调大：`notea fetch --interval 2.5`。

**提示 playwright 未安装 / 找不到浏览器？**

```
python3 -m pip install playwright
python3 -m playwright install chromium
```

**中途断网或中断了？**

直接重跑同一条命令。写入按 id 幂等，已抓的会更新而不是重复，继续补齐剩余分页。

**换了电脑怎么继续？**

`~/.notea/data/notea.db` 是全部数据，拷过去即可。登录态不跟机器走，新机器跑一次 `login` 就行。

**重新导出会覆盖旧文件吗？**

月份文件按同名覆盖，以最新数据库为准。全量导出写 `00-索引.html`；带 `--from/--to` 时写独立范围索引，**不会覆盖**全量索引。

**某个月文件缺失？**

该月没有创建过小记（按创建时间归月）。例如 2021-04 就没有记录。

**只想上传到知识库？**

用浏览器打开 `~/.notea/exports/00-索引.html`，点进月份文件全选复制，粘贴到语雀文档 / Notion 即可。图片是外部链接，粘贴后通常保留。

## 更新记录

* **2027-01-01**：抓取精简为 MCP → Playwright 官方两级通道（v1.5.0）—— 确认官方没有支持小记的 CLI 后，移除 v1.4.0 中自建的小记 CLI 通道（删除 `notea/fetch_cli.py` 与 `CliSession`）；默认先走本地 `yuque-mcp` MCP 服务（Token 鉴权、50 条/页、1.5s 防封 IP 节流与 429 冷却退避），MCP 未安装、握手失败、Token 无效、调用报错或被限流拦截（含预检任意外部异常）时自动降级 Playwright 浏览器抓取（Cookie 持久化与自动登录授权）；`--engine` 选项改为 `auto` / `mcp` / `playwright`。
* **2027-01-01**：MCP/CLI 抓取增加防封 IP 限流保护（v1.4.1）—— MCP 默认页间隔上调至 1.5s、CLI 至 0.8s，通道层加入最小请求发起间隔硬节流（MCP 强制两次请求发起间隔 ≥1.5s，防止预检与首页背靠背猛发）；命中 429/限流时按 `Retry-After` 或 20s 起步长冷却退避（不再 2–3s 短间隔重试撞封 IP），MCP 内部冷却重试 1 次仍失败则向上抛错或触发通道降级。
* **2027-01-01**：抓取支持 CLI → MCP → Playwright 三级通道自动降级（v1.4.0）—— 新增内置小记 CLI `notea.fetch_cli`（OpenAPI v2 `/api/v2/notes` + `X-Auth-Token`，单页 50 条，无需浏览器 Cookie）作为首选通道；CLI 不可用时自动降级到本地 `yuque-mcp`（`yuque_list_notes` stdio 调用，带正文防覆盖保护），前两级均失败再回退 Playwright（保留自动弹登录与 `auth.json` 注入）；新增 `--engine` 参数（fetch/sync）与 `NOTEA_FETCH_ENGINE` 环境变量；`status` 页显示 Token 可用性与抓取通道；CLI/MCP 通道默认请求间隔调整为 0.3s。
* **2027-01-01**：修复每次运行都需要重新登录（v1.3.4）—— 根因是 Chromium profile 磁盘 sqlite 中的 `_yuque_session` 因钥匙串加密解密失败被浏览器静默丢弃，而会话级 `yuque_ctoken` 关窗即失。现改为登录/抓取成功时用 Playwright `storage_state` 将内存中的有效 cookie（含会话级 cookie 统一赋 30 天有效期）显式导出到本机私有文件 `~/.notea/auth.json`（权限 600），每次启动浏览器后先 `add_cookies` 注入再访问页面；「状态」页按 `auth.json` 真实会话有效期显示；启动时自动清理残留的 profile 单实例锁与旧登录窗口。
* **2027-01-01**：修复已登录成功但一直提示需要登录授权（v1.3.3）—— 登录检测改用浏览器上下文 `ctx.request` 后台直查小记接口（共享 httpOnly cookie，不受页面 CORS/URL 限制，8 秒超时），不再死盯页面 URL 是否离开 `/login`（兼容原地 SPA 登录/新窗口授权后原页未刷新场景）；每 4 秒探测一次，识别后自动切到小记页继续；登录提示明确说明需在 notea 弹出的独立窗口内登录（日常 Chrome/Safari 的登录态不共享）。
* **2027-01-01**：修复授权登录完成后程序卡住不动（v1.3.2）—— 小记登录探测 JS 增加 AbortController + Promise.race 双重超时（防 fetch 挂起导致 evaluate 无限阻塞）；登录等待循环不再强行跳转打断 OAuth 回调/二次验证页，全程打印进度不静默空转；自动跟随最新标签页、手动关窗几秒内退出；抓取登录成功后直接复用已登录浏览器会话续抓（不再关掉重开）；关闭浏览器窗口加 8 秒超时兜底。
* **2027-01-01**：主菜单「导出」说明改为「从本地 sqlite 数据库导出生成 HTML + Markdown 文件」（v1.3.1）。
* **2027-01-01**：精简交互菜单并完善按需登录（v1.3.0）—— 各层返回项统一显示为 `0. 返回主菜单`（按 `0` 返回）；「同步」去掉增量预览；「导出」新增时间段导出；「上传」去掉预览差异；主菜单去掉单独「登录」入口，抓取/上传需要登录时自动弹出浏览器授权页；「状态」页真实检测本地语雀 Cookie 有效期并展示登录状态。
* **2027-01-01**：菜单编号改为 `1.` 样式，修复状态页一闪而过（v1.2.3）—— `status` / `help` / `login` 在独占页面执行完后保持结果展示，按回车或任意键再返回主菜单。
* **2027-01-01**：菜单切换与返回主菜单时自动清空当前屏幕（v1.2.2）—— 不再残留上一屏二级菜单或旧命令打印结果（终端向上滚动历史仍保留）。
* **2027-01-01**：精简主菜单名称（v1.2.1）——「一键同步」改为「同步」，「手动输入命令」改为「手动」。
* **2027-01-01**：优化交互菜单显示与快捷键（v1.2.0）—— 主菜单与二级菜单每项前置数字快捷键编号，右侧注释改为按终端显示列宽严格左对齐（修复中英文混排时第 7 项注释偏移），支持按 `0` 返回上级或退出，更新启动横幅提示。
* **2026-12-29**：新增任务完成系统通知（v1.1.0）—— `sync` / `fetch` / `export` / `upload` 跑完（含交互菜单内执行）自动弹 macOS 原生通知横幅与提示音，正文附任务摘要和耗时；支持 `--no-notify` / `--notify` 单次控制及 `config.json` 的 `notify` 全局开关。
* **2026-12-29**：项目与命令正式更名为 **notea**（v1.0.0）—— 命令改为 `notea`，包名为 `notea`，数据目录迁至 `~/.notea`（首次运行自动迁移旧 `~/.yuque-notes-helper` 目录与数据库），目标知识库改为通过 `--repo` / `NOTEA_REPO` / `~/.notea/config.json` 配置，仓库迁至 https://github.com/ahlon/notea 。
* **2026-12-29**：交互模式升级为菜单选择驱动（v0.7.0）—— 默认展示方向键/数字键可选主菜单，子命令提供二级执行方式选择（增量 / 时间段 / 全量 / 预览），保留「手动输入命令」模式（输 `menu` 返回菜单）；非 TTY 环境自动降级为序号选择。
* **2026-12-29** 新增交互模式（REPL）并优化启动与中断体验（v0.6.0）：终端下直接运行 `notea` 或 `notea repl` 进入交互会话（支持历史持久化、Tab 补全、`?` 帮助、`!` shell 命令、粘贴带前缀命令自动识别）；浏览器/上传类命令在独立进程组子进程运行，Ctrl+C 随时中断当前命令而不退出会话（退出码 130，无 traceback）；将 `urllib.request` 和 `hashlib` 改为按需懒加载，工具启动耗时从约 6-7 秒降至约 2 秒。
* **2026-12-29** 彻底转为 pipx 独立 CLI 工具（v0.5.0）：改用 `pipx install --editable` 安装到隔离虚拟环境，全局命令位于 `~/.local/bin/notea`；删除根目录兼容脚本 `yuque_sync.py`；默认数据与导出目录从「项目根目录」改为固定的用户数据目录 `~/.notea/`（支持 `NOTEA_HOME` 覆盖），代码仓库挪动或重装都不再影响数据。
* **2026-12-28** 收尾增强（v0.4.1）：上传 Token 独立保存到 `~/.notea/token`（权限 600），不再依赖 `~/.agents/skills/yuque/.env`；`fetch`（含 `sync`）写库前自动备份 sqlite 到 `data/backups/`（滚动保留 3 份，新增 `--no-backup` 开关）；清理 `fetch.py` 残留的旧独立说明入口与过时模块名注释。
* **2026-12-27** 标准化 CLI 与包结构（v0.4.0）：改为标准 Python 包 `notea/`（`__main__.py` 支持 `python3 -m`，包内统一相对导入），新增 `pyproject.toml` 与 `console_scripts` 全局命令 `notea`；所有子命令与参数收敛到 `cli.py` 一处定义（`export.py` 改为纯函数 `export_notes`），根目录 `yuque_sync.py` 只保留薄转发壳；恢复标准 `-h/--help` 与 `--version`，非法月份参数改为干净报错退出码 1（不再打印 traceback）；`stats` 并入 `status`（保留 `stats` 别名），`fetch-js` 并入主入口。
* **2026-12-27** 目录整理：根目录只保留主入口 `notea`（兼容入口 `yuque_sync.py`） 一个代码文件，`fetch_notes.py`、`yuque_notes.py`、`yuque_common.py`、`yuque_api.py`、`upload_notes.py` 五个模块统一收进 `core/` 包。`TOOL_DIR` 改为项目根目录，`data/`、`exports/` 位置不变；`SYNC_LOG.md` 移入 `data/`（不再进 git 仓库），早期 `data/fetched_*.json` 中间快照归档到 `data/legacy_json/`。直接跑导出子模块的命令相应改为 `notea ...`，其余命令用法不变。

* **2026-12-27** 新增 `sync` 子命令，把 `fetch → export → upload` 串成一条命令：默认增量，`--from/--to` 限定时间段（只抓和只传这段时间内变化的），`--full` 全链路全量。任何一步失败立即中止并返回对应退出码。时间段模式下 `export` 仍全库扫描但按指纹只写变化月份（避免把月页的「返回索引」改写成范围索引），`upload` 只处理指定月份范围。支持 `--dry-run`（仅上传预演）、`--force`（上传忽略哈希）、`--repo`、`--no-toc`、`--show`、`--no-auto-login` 等参数，不带参数的总览帮助里也已列出。

* **2026-12-24** 把「增量」做实，导出和上传两头都真正只动变化的部分：`export` 增加 `export_state` 表记录每月内容指纹，默认只重写数据变了的月份（`--full` 强制全量），索引页脚改为「数据截至」，重复导出字节一致；`upload` 的 `uploads` 表新增 `file_size` / `file_mtime`，先看 stat、再看哈希、最后才发请求，输出里区分「文件未动」与「内容未变」。实测：数据不变时 `export` 写入 0、`upload` 文件未动 72、耗时约 5 秒；只改一条笔记时只写那一个月、只传那一篇。

* **2026-12-24** 月页页眉由「导出于 <导出的钟点>」改为「数据截至 <本月最后一条修改时间>」。原来每次导出都会改掉 72 个文件的哈希，导致增量上传每次都要重传全库；改完导出变成幂等操作（连续导出两次 md5 一致），日常 `fetch → export → upload` 只会动当月。本轮已把 72 篇一次性对齐到新格式，之后再跑 `upload --dry-run` 恒为 72 篇跳过。

* **2026-12-15** `upload` 增加 `-m/--mode` 三档：`incremental`（默认，按哈希只传变化月份）、`range`（`--from/--to` 范围内全部重传）、`full`（全部重传，`--full` 是简写）；`range` 缺范围会直接报错，避免误传全库。输出开头会打印当前模式与范围。顺手处理了 `| head` 这类管道关闭时的 `BrokenPipeError` 报错。

* **2026-12-12** 重做 Markdown 内容结构：由「加粗时间戳 + 分割线」改为「H1 月份 → H2 日期 → H3 时间」，大纲可跳转；正文标题自动降两级避让结构层级，代码块不处理；链接卡片去掉重复 URL（18 处）；顶部信息补上日期范围。全量重导 72 个文件，条数仍是 8657，语雀侧已同步 72 篇。

* **2026-12-12** 新增 `upload` 子命令：把 `exports/yyyy/*.md` 增量上传到知识库。按正文 sha256 判断变更，未变的月份不发请求；新建月份自动在目录里建「yyyy年」分组并尾插。实测 72 个月首轮全部更新、0 失败，第二次运行 72 篇全部跳过；正文里本地专用的「返回索引」行上传时剥离。

* **2026-12-12** 导出产物按年份分目录：月份文件从 `exports/` 平铺改为 `exports/yyyy/小记｜yyyy年MM月.html`，年份目录自动创建；索引里的链接、月份页的返回索引、跨年翻月链接全部改成相对路径（跨年走 `../yyyy/`），Markdown 月页加了「返回索引」行。已把现有 144 个文件归入 2020–2026 各年目录，内容与库内 8657 条完全一致。

* **2026-12-12** 帮助体验对齐命令行习惯：不带任何参数直接打印完整说明（命令 + 每个命令的全部参数 + 常用示例 + 退出码），新增 `help [命令]` 子命令，`-h/--help` 同样输出这份总览；帮助文案由参数定义自动生成，中文字符按双宽对齐。

* **2026-12-12** 登录失效自动补登录：`fetch` 检测到 http_401 时不再只打印"请重新执行 login"，而是自动弹出登录窗口（`do_login` 与 `login` 共用同一套逻辑），登录成功后重开浏览器复探并继续原同步；新增 `--no-auto-login`、`--login-wait`（默认 300 秒）。

* 2026-12-12：重做按月 HTML 的排版。月份页改为按天分组、日期标题吸顶、左侧时间栏，正文按中文阅读节奏重设字号与间距；索引页按年分组并加相对数量条。顺带修掉几个显示问题：链接卡片 / 代码块的 class 被属性清洗误删、表格固定列宽把页面撑开、同日编辑显示成相同时间的「更新于」、正文空段落与空列表项留下的空白。导出流程与文件名不变，Markdown 产物内容不变（仅导出时间戳更新）。

* 2026-12-12：`fetch` 区分增量与全量。默认增量：整页无新增/无修改即停，日常同步十几秒完成；`--full` 才翻完所有页，用于补历史漏抓。实测同一库增量 1 页、全量按页数走完，两种结果一致。

* 2026-12-12：修复抓取不停止的问题。语雀只接受 `order=content_updated_at`，原来探测 `created_at` 永远失败，导致每次都全量扫约 430 页；改为按 `updated_at` 判断提前停止（附跨页倒序校验），`--from 2026-11` 由约 9 分钟降到 47 秒，命中结果一致。

* 2026-12-12：新增 `notea`（兼容入口 `yuque_sync.py`） 命令行入口。用 Playwright 持久化 profile 保存登录态，`login` 一次之后 `fetch` / `export` / `status` 全部可在终端直接跑，不再依赖助手会话；写入增加防降级判断，列表摘要不会覆盖库内完整正文。

* 2026-12-06：结构整理。抽出 `yuque_common.py` 作为唯一共享层，消除两个模块里重复的月份工具、时间解析、路径常量与浏览器 JS；导出产物经逐字节比对与重构前一致。

* 2026-12-02：`fetch` 新增 `start` / `end`（CLI `--from/--to`），支持只抓指定月份区间，自动探测排序能力，支持时提前停止、不支持时全量扫描后本地过滤。

* 2026-12-02：`export` 新增 `--from` / `--to`，支持只导出指定区间；范围索引用独立文件名，不覆盖全量索引。

* 2026-09-20：工具化。早期一次性转换脚本的逻辑并入 `yuque_notes.py`，新增 `stats` / `fetch-js` 子命令与 `fetch_notes.py` 抓取模块；文件名统一为「小记｜yyyy 年 MM 月」。

## License

[MIT](LICENSE) © 2026 ahlon
