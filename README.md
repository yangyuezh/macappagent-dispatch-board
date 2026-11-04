# macappagent-dispatch-board

本机 Agent 分发统计看板。三个 Python 标准库脚本，加一个 macOS 双击入口：人工指定任务、原位读取 App 记录、生成静态网页。无需数据库、第三方 Python 包或常驻服务。

## 打开使用

需要 macOS、Python 3，以及各 App 自己的安装和登录状态。仓库只包含代码和离线测试，不携带账户或原 App 数据。

```sh
git clone https://github.com/yangyuezh/macappagent-dispatch-board.git
cd macappagent-dispatch-board
python3 -B board
open board.html
```

也可以在 Finder 双击仓库里的 `打开Agent看板.command`。入口使用自身所在目录，支持移动整个文件夹；Python 优先使用 `/opt/homebrew/bin/python3`，否则从 PATH 查找。

每次运行会重新读取本机记录并查询 Codex 额度。浏览器刷新仅重读已有 HTML；需要最新数据时重新双击入口。额度查询失败时显示未知。页面不是系统菜单栏 App。

## 三个脚本

| 文件 | 功能 |
|---|---|
| `collect` | 原位读取元数据和用量，向标准输出提供 JSON；默认不查询账户 |
| `board` | 读取 collect 输出、默认查询 Codex 额度，生成可覆盖重建的 board.html |
| `dispatch` | 按指定 App、模型和目录同步调用原生 CLI，返回原生会话 ID 与结果 |

```sh
python3 -B collect
python3 -B collect --app cursor
python3 -B collect --session 原生会话ID
python3 -B collect --codex-quota
python3 -B board --offline
python3 -B board --stdin < 本地采集结果.json
```

`--app` 支持 `codex`、`claude-code`、`claude-desktop`、`cursor`、`claude-science`、`antigravity`、`gemini`、`grok`、`muse`。`--session` 可重复使用。

数据位置可通过 `--codex-home`、`--claude-home`、`--cursor-db`、`--science-home`、`--antigravity-home`、`--desktop-claude-home` 指定。默认读取原 App 的现有目录；Codex/Claude 也支持各自的数据根目录环境变量。

## 派发任务

派发会真实执行任务并消耗所选 App 的额度；采集与渲染不调用模型。人决定 App、模型和工作目录。

```sh
python3 -B dispatch claude-code -m sonnet -C /你的工作目录 "任务内容" -- --permission-mode dontAsk
python3 -B dispatch codex -m 你的可用模型 -C /你的工作目录 "任务内容" -- --sandbox read-only
```

长提示词可从标准输入传入，将任务参数写为 `-`。需要已安装且已登录的原生 CLI。

额外参数仅开放 Codex 的 `--sandbox read-only|workspace-write`、`--skip-git-repo-check`，以及 Claude 的 `--permission-mode manual|dontAsk|plan|acceptEdits`。恢复会话、备用模型、后台模式、关闭持久化等参数会被拒绝。

请求生成的 ID 不代表原生已确认 ID。执行结果包含退出码、原生状态与会话 ID；日志是否落盘仍由 collect 对照。进程中断会清理本次派发的进程组。

## 已接入范围

| App | 原记录统计 | 自动账户额度 | 派发 |
|---|---|---|---|
| Codex | 会话、历史模型、累计 token、状态与时间 | 原生 app-server 额度接口 | 支持 |
| Claude Code | 按消息 ID 去重的用量、模型、状态与时间 | 未接入 | 支持 |
| Claude 桌面 Code | cliSessionId 关联 Code 日志，属于同一份记录，不重复加总 | 未接入 | 通过 Code CLI；普通聊天/Cowork 未接入 |
| Cursor | 会话、模型、状态；token 零值含义未核实时保持未知 | 未接入 | 未接入 |
| Claude Science | 原生 frame 主／辅助计数 | 未接入 | 未接入 |
| Antigravity | 会话及已识别 protobuf 中的模型/token | 未接入 | 未接入 |
| Gemini / Grok / Muse | 安装与接入状态；会话统计未接入 | 未接入 | 未接入 |

Claude、Gemini、Muse 的用量页面曾在本机人工验证可读，这不代表脚本能自动采集。原 App 协议和文件格式可能变化；缺少可靠字段时保留未知。

Codex 额度通过临时原生 `codex -s read-only -a never --no-daemon app-server --stdio` 查询，只调用初始化和 `account/rateLimits/read`，随后退出。认证由原客户端处理；没有返回月窗口时不解释为零或无限。其他 App 的账户额度不从 token 反推。

## 统计口径和边界

- 不另建任务库、会话库或历史账本；不复制原会话正文和交付物。HTML 是可覆盖重建的派生视图，原日志删除后不能回溯。
- 不提取认证文件、Cookie、钥匙串或登录令牌；不管理 API Key 计费，不自动调度、轮换账户或评估任务质量。
- Codex 取最后累计快照；子会话需首快照无继承基数且各次增量匹配自身请求。计数回退、继承基数或归属不明保持未知。
- 复制父历史的分支使用 `subagent_history_start_ordinal` 和该位置匹配自身 ID 的 `thread_settings_applied` 确认边界，排除复制的模型、状态和 token；缺失或异常边界保持未知，不按时间戳猜测。
- Claude Code 按 message.id 去重；总量为普通输入、缓存读、缓存写和输出。独立 subagents 子目录暂未汇入。
- Claude Science 输入已含缓存；主输入＋主输出＋辅助输入＋辅助输出计总量。辅助模型归属未知时不强行分给主模型。
- Antigravity 按原生 response/bot ID 去重 generation/retry；推理、文本属于输出子项。协议不匹配、计数冲突或关键字段缺失时保持未知。
- SQLite 以 `mode=ro`、`query_only` 和读事务访问，包含已提交 WAL；不复制数据库、不 checkpoint、不读取认证表。
- 不合并跨 App token 总数，不把 token 当作账单或剩余额度。未知、无法关联和确认的零分别显示。
- 日／周／月按会话开始日期归组整段累计用量，尚非按每次请求日期统计的每日消耗。
- 日志模型是历史标识，不代表当前可选模型全集；执行结束不代表任务效果通过。原记录路径和计数字段可在页面中展开追溯。

## 离线验证

```sh
python3 -B -m unittest discover -s tests -p 'test_*.py'
```

78 项测试覆盖计数去重、父子归属、SQLite、界面输出、派发参数和额度协议。使用临时样本与假 CLI，不查询账户、不发送真实模型任务。派发进程测试使用 POSIX 信号，适用 macOS/Linux；GUI 打开入口面向 macOS。

## 参考

界面和原生额度查询思路参考 [CodexBar](https://github.com/steipete/CodexBar)。未引入其 OAuth/Cookie 查询、历史 SQLite、图标或 Swift 源码。

Antigravity 字段参考固定版本：[CodexBar 897bff3](https://github.com/steipete/CodexBar/blob/897bff31731bb4b21b105f6e8bf4c32a8a8bf095/Sources/CodexBarCore/Providers/Antigravity/AntigravityProtoReader.swift)、[ccusage d41bf3d](https://github.com/ccusage/ccusage/blob/d41bf3d48a911e9742793087142e323093ae6a4f/rust/adapters/antigravity/src/parser.rs#L684)。Python reader 根据字段描述独立实现，未引入 Swift/Rust 库。
