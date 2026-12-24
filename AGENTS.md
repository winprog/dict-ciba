# AGENTS.md

本文件为仓库级规则，任何加载本项目的 Agent（IDE 会话、CI、子代理等）都必须遵守，**不得省略、不得精简、不得降级执行**。项目根目录下的 `.trae/rules/project_rules.md` 是本规则在 IDE 会话中的持久化副本，冲突时以 `.trae/rules/project_rules.md` 为准。

## 项目规则

### 1. 运行依赖 env.sh 环境变量的脚本：必须先 source

凡依赖 `env.sh` 中环境变量（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）的脚本，执行前**必须**先加载环境变量：

```bash
bash -c 'source env.sh && python3 <script.py>'
```

**必须禁止**直接执行 `python3 script.py` 而不先 source env.sh，否则会因为缺少环境变量而报错。`env.sh` 位于仓库根目录。

### 2. 执行涉及 LLM API 的命令：timeout + blocking=true + source env.sh 三条件同时满足

LLM API 调用天生慢（5-30秒），且可能因网络波动无限挂起。执行时必须**同时满足**以下三点：

1. **加 `timeout`** — 防止进程无限挂起
2. **用 `blocking=true`** — 不要用手动轮询等待（`wait_ms_before_check`），让工具自行监听进程退出信号
3. **正确加载 env.sh** — 参见第 1 条

**正确示例：**

```bash
bash -c 'source env.sh && timeout 60 python3 services/llm_client.py "你的prompt"'
```

**错误示例（任一出现即不合规，不得发出）：**

```bash
# ❌ 没有 timeout，进程可能永远挂起
python3 services/llm_client.py "你的prompt"

# ❌ 用 blocking=false + 长轮询，进程可能早已退出但还在傻等
RunCommand(blocking=false, wait_ms_before_check=20000, ...)

# ❌ 忘记 source env.sh，会因为缺少 API Key 报错
bash -c 'timeout 60 python3 services/llm_client.py "你的prompt"'
```

**判定：** LLM 命令的字符串若不含 `source env.sh` 或不含 `timeout`，即不合规，不得发出。

### 3. 执行命令的输出获取：异步 + 限时轮询 + 重定向兜底

根本原因：通过控制台调用命令时，**结果输出有时收不到**（响应丢失）。因此命令**以异步方式执行**（`blocking=false`），并**限时轮询**获取结果输出：

1. **异步执行** — 用 `RunCommand(blocking=false)` 启动命令，避免阻塞
2. **限时轮询** — 在有限时间内多次用 `CheckCommandStatus` 轮询结果输出，不让轮询无限持续
3. **重定向兜底** — 若结果输出始终无法通过轮询获取（进程已退出、输出丢失等），则把命令重定向到临时文件再读取该文件获取输出

**示例：**

```bash
bash -c 'source env.sh && python3 services/llm_client.py "你的prompt" > /tmp/llm_out.txt 2>&1'
```

### 4. 冲突裁量：两种命令场景不可混用降级

- 第 2 条（LLM API 调用：`blocking=true` + timeout）与第 3 条（通用命令输出获取：`blocking=false` 异步 + 限时轮询）针对不同场景：**慢且必须等结果的 LLM 调用**用第 2 条；**快速/长时程命令的输出获取**用第 3 条异步 + 限时轮询 + 重定向。两者不可混用、不可因「节省步骤」而降级。

### 项目依赖

- Python 3
- requests 库
- LLM API（需要 env.sh 中配置 API Key）

### 文件结构

- `services/llm_client.py` — 通用 LLM 客户端，提供 chat() 函数
- `env.sh` — 环境变量配置（LLM_API_KEY, LLM_BASE_URL, LLM_MODEL）