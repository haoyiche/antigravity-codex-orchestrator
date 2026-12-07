# Antigravity × Codex Orchestrator

> **L0–L3 分层双引擎编排插件**：让 **Antigravity (Gemini)** 担任主架构师、代码探索与 UI/浏览器主驾，并将本地 **OpenAI Codex CLI** 作为隔离的对抗审校官（Red Team）、独立盲审门禁与白名单受控执行器。

---

## 核心架构（L0–L3 分层路由）

```mermaid
flowchart TD
    U[用户需求 / 开发阶段] --> R{任务复杂度与风险评估}

    R -->|L0: 常规开发 / 探索 / UI / 浏览器| AG[Antigravity 直接完成<br/>零 Codex 延迟与开销]
    R -->|L1: 架构选型 / 高风险重构| C1["orchestrate.py challenge<br/>(read-only, high)"]
    R -->|L2: 阶段验收 / 提交前质量门禁| C2["orchestrate.py review<br/>(read-only, blind git diff)"]
    R -->|L3: 并发 / 算法 / 顽固 Bug| C3["orchestrate.py delegate<br/>(workspace-write + --allow 白名单)"]

    C1 --> OUT1[输出 P0 缺陷 / 盲区 / 简化建议<br/>Antigravity 综合拍板]
    C2 --> OUT2{VERDICT & P0/P1?<br/>最多收敛 2 轮}
    OUT2 -->|CHANGES_REQUESTED <= 2 轮| AG
    OUT2 -->|APPROVE / 达 2 轮上限| USER[主驾验收 / 交由用户决策]
    C3 --> CHK{检查 scope_violation<br/>& 本地验证命令}
    CHK -->|无越界 & 测试通过| USER
```

### 分层定位与默认参数

| 层级 | 适用场景 | 子命令 | 沙箱权限 | 默认推理强度 | 收敛上限 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **L0** | 日常编码、文件检索、UI/前端、浏览器调试、文档 | *不调用 Codex* | — | — | — |
| **L1** | 架构选型、数据库/协议变更、高风险重构 | `challenge` | `read-only` | `high` | 1 轮 |
| **L2** | 关键阶段门禁、复杂逻辑、提交前独立盲审（主力） | `review` | `read-only` | `high`（可选 `xhigh`） | **2 轮** |
| **L3** | 深层算法、并发竞态、连续 2 次失败的顽固 Bug | `delegate` | `workspace-write` | `xhigh` | 1 轮 + 主驾验收 |

---

## 快速安装

### 1. 前置条件
- **Python 3.9+**（纯标准库，零第三方依赖）
- **Git**（用于 L2 diff 提取与 L3 白名单校验）
- 本地已安装并完成登录的 **OpenAI Codex CLI**（支持 Windows Microsoft Store `OpenAI.Codex` 包、`~/.codex/.sandbox-bin/`、`PATH` 或通过 `DUAL_ENGINE_CODEX_BIN` 指定）

### 2. 安装为 Antigravity 插件

#### Windows (PowerShell)
```powershell
git clone https://github.com/haoyiche/antigravity-codex-orchestrator.git
cd antigravity-codex-orchestrator

# 标准安装（包含轻量 L0-L3 路由规则 rules/AGENTS.md）
.\scripts\install.ps1

# 纯按需 Skill 模式（不安装 rules/AGENTS.md，覆盖已有目录可加 -Force）
.\scripts\install.ps1 -NoRules -Force
```

#### macOS / Linux (Bash)
```bash
git clone https://github.com/haoyiche/antigravity-codex-orchestrator.git
cd antigravity-codex-orchestrator

# 标准安装
bash ./scripts/install.sh

# 纯按需 Skill 模式（不安装 rules/AGENTS.md）
bash ./scripts/install.sh --no-rules --force
```

---

## 环境变量配置（可选）

| 变量名 | 说明 | 默认值 |
| :--- | :--- | :--- |
| `DUAL_ENGINE_CODEX_MODEL` | 默认 Codex 模型 | `gpt-6.2-sol` |
| `DUAL_ENGINE_CODEX_EFFORT` | 覆盖默认推理强度（`low` / `medium` / `high` / `xhigh` / `max` / `ultra`） | `high` (`L1/L2`) / `xhigh` (`L3`) |
| `DUAL_ENGINE_RUNS_DIR` | 指定运行产物存储根目录（也可用 `--runs-dir` 参数覆盖） | `<workdir>/.dual-engine/runs` |
| `DUAL_ENGINE_CODEX_BIN` | 显式指定 Codex 可执行文件路径 | 自动发现 |
| `DUAL_ENGINE_GIT_BIN` | 显式指定 `git` 可执行文件路径 | 自动发现 |

---

## 命令行用法示例

> 下面以安装目录中的 `orchestrate.py` 为例（Windows 下用 `python`，macOS/Linux 用 `python3`）。

### 0. 环境预检（Preflight）
```bash
python skills/dual-engine/scripts/orchestrate.py preflight --json
```

### 1. L1 方案对抗挑战（`challenge`）
```bash
python skills/dual-engine/scripts/orchestrate.py challenge \
  --workdir /path/to/repo \
  --plan ./plan-brief.md
```

### 2. L2 去上下文盲审门禁（`review`）
```bash
# 审查工作区改动（只传目标与测试摘要，不传对话历史）
python skills/dual-engine/scripts/orchestrate.py review \
  --workdir /path/to/repo \
  --goal "Fix token refresh race condition without breaking offline fallback" \
  --verification "pytest tests/test_auth.py passed (18/18)"
```
支持 `--staged`（仅暂存区）或 `--base main`（分支对比）。

### 3. L3 白名单契约委派（`delegate`）
```bash
python skills/dual-engine/scripts/orchestrate.py delegate \
  --workdir /path/to/repo \
  --brief ./task-brief.md \
  --allow src/core/engine.py \
  --allow tests/test_engine.py
```

### 运行产物结构
默认情况下，每次执行会在目标仓库 `.dual-engine/runs/<YYYYMMDD-HHMMSS>-<mode>/` 下留痕（支持 `DUAL_ENGINE_RUNS_DIR` 或 `--runs-dir` 改存到仓库外；使用默认路径时，工具会自动将 `.dual-engine/` 写入目标仓库本地 `.git/info/exclude`，不改动仓库自身的 `.gitignore`）：
- `prompt.md` — 实际发给 Codex 的隔离提示词
- `result.md` — Codex 的结构化最终输出
- `summary.json` — 退出码、耗时、`verdict`、严重级别统计与 L3 `scope_violation` 检测结果
- `stderr.log` — Codex CLI 原始标准错误日志

---

## 核心安全与防死循环护栏

1. **上下文严格隔离**：严禁向 Codex 倾倒漫长历史对话；L2 仅传递目标摘要、`git diff` 与验证结论，消除先入为主偏差。
2. **只读沙箱锁死**：L1（`challenge`）与 L2（`review`）在代码层面强制锁定 `-s read-only`。
3. **2 轮收敛上限**：Antigravity `dual-engine` Skill 工作流在 L2 盲审阶段严格限制最多 **2 轮**，超出后停机并交由用户拍板，防止双模型无限拉扯（独立 CLI 调用默认无状态，由调用方负责轮次控制）。
4. **L3 白名单越界检测**：`delegate` 在执行前后对 `git status` 做内容哈希快照，一旦修改或新增 `--allow` 之外的文件，立刻标记 `SCOPE_VIOLATION=true`。
5. **敏感文件自动排除**：L2 diff 提取默认排除 `.env`、`.env.*`、`auth.json`、`*.pem`、`*.key` 等常见凭据文件并在 `summary.json` 中记录。

---

## 仓库结构

```text
antigravity-codex-orchestrator/
├── plugin.json
├── LICENSE
├── README.md
├── rules/
│   └── AGENTS.md
├── scripts/
│   ├── install.ps1
│   └── install.sh
├── skills/
│   └── dual-engine/
│       ├── SKILL.md
│       ├── references/
│       │   ├── blind-review-prompt.md
│       │   ├── challenge-prompt.md
│       │   └── delegate-brief.md
│       └── scripts/
│           ├── orchestrate.py
│           └── run-codex.ps1
└── tests/
    └── test_orchestrate.py
```

## License

[MIT](LICENSE)
