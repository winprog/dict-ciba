# 项目规则

> 本文为持久化规则，IDE 每次会话自动加载，用于弥补 AGENTS.md（GitLab 仓库级）不随 IDE 载入的问题。
> 与本仓库 `AGENTS.md` 不一致时以此要求为准执行。

## 命令执行规范（必守）

本规范为项目硬性要求，与 AGENTS.md「命令执行规范」同源。每次用 RunCommand 发起命令之前，必须对照下面的**命令模板**逐项核对，**模板命中才可发出**；不得省略、不得精简、不得因「节省步骤」而降级。

### 命令模板（三查）

1. **env.sh 检查** —— 命令依赖 `env.sh` 环境变量（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）？命中则命令串必须以 `source env.sh` 开头：
   ```bash
   bash -c 'source env.sh && python3 <script.py>'
   ```
2. **LLM 检查** —— 命令涉及 LLM API（调用慢、可能挂起）？命中则三条件齐备：`timeout` + `blocking=true` + `source env.sh`。
   ```bash
   bash -c 'source env.sh && timeout 60 python3 services/llm_client.py "你的prompt"'
   ```
3. **输出检查** —— 非 LLM 的命令一律 `blocking=false` 异步发出，随后**限时轮询**取输出；轮询不到就**重定向兜底**。
   ```bash
   bash -c 'source env.sh && python3 services/llm_client.py "你的prompt" > /tmp/llm_out.txt 2>&1'
   ```

### 判定：从不发出这份清单中的命令

LLM 命令的字符串若**缺失 `source env.sh`** 或**缺失 `timeout`**，即不合规，一律不得发出：

```bash
# ❌ 没有 timeout，进程可能永远挂起
python3 services/llm_client.py "你的prompt"

# ❌ 用 blocking=false + 长轮询，进程可能早已退出但还在傻等
RunCommand(blocking=false, wait_ms_before_check=20000, ...)

# ❌ 忘记 source env.sh，会因为缺少 API Key 报错
bash -c 'timeout 60 python3 services/llm_client.py "你的prompt"'
```

### 场景分派

- **LLM API 调用**（慢且必须等结果）：`blocking=true` + `timeout` + `source env.sh`。
- **快速/长时程命令**（输出获取）：`blocking=false` 异步 + 限时轮询 + 重定向兜底。
- 两类场景互斥，**不可混用降级**。

## 本仓库相关

- Python 3 + requests
- LLM 客户端：`services/llm_client.py`（提供 `chat()`）
- 环境变量：`env.sh`（LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）