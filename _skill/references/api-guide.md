# 智谱 API 完整指南（实测版）

> 读完能做到：申请 Key → curl 实测 → 看懂报错 → 写进代码。错误码全部实测（非猜测）。

## 一、申请 Key

1. 打开 https://open.bigmodel.cn ，手机号注册
2. 控制台 → 左侧「API Keys」→ 创建 → **只显示一次，立刻复制**
3. **确认免费模型名**：控制台实际列出为准（glm-4-flash / glm-4.5-flash / glm-4.7-flash…）。模型名会调整，代码里用环境变量 `LLM_MODEL` 配置。

## 二、curl 实测（拿到 Key 后先做这一步）

Windows cmd（`set` 设变量，JSON 引号用 `\"`）：

```bat
set ZHIPU_API_KEY=你的Key
curl -X POST "https://open.bigmodel.cn/api/paas/v4/chat/completions" -H "Authorization: Bearer %ZHIPU_API_KEY%" -H "Content-Type: application/json" -d "{\"model\":\"glm-4.7-flash\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}"
```

PowerShell 必须写 `curl.exe`（不带 .exe 是 Invoke-WebRequest 别名）：

```powershell
$env:ZHIPU_API_KEY="你的Key"
curl.exe -X POST "https://open.bigmodel.cn/api/paas/v4/chat/completions" -H "Authorization: Bearer $env:ZHIPU_API_KEY" -H "Content-Type: application/json" -d '{\"model\":\"glm-4.7-flash\",\"messages\":[{\"role\":\"user\",\"content\":\"hi\"}]}'
```

成功：返回 JSON 含 `choices[0].message.content`（中文回答）和 `usage`（token 计数）。

## 三、错误码（实测）

| 返回 | 意思 | 处理 |
|---|---|---|
| `HTTP 401` + `{"error":{"code":"1000","message":"身份验证失败。"}}` | Key 无效/写错/已作废 | 重新创建 Key；检查空格 |
| `{"error":{"code":"1001","message":"Header中未收到Authorization参数…"}}` | 没带 Key | 检查 `-H "Authorization: Bearer <Key>"` |
| `HTTP 429` | 频率限制 | 退避重试（代码已内置：4 次，`2**attempt` 秒） |
| 模型不存在 | 名字错 | 换控制台里的名字 |
| 连接超时 | 网络 | 换网/重试 |

**易错**：`Authorization: Bearer <Key>` 的 Bearer 后必须有空格；少写 Bearer = 没带 Key（返回 1001 而不是 1000）。

## 四、Python 调用（本项目实际代码）

```python
import os, requests

SESSION = requests.Session()  # 建议挂 Retry
resp = requests.post(
    "https://open.bigmodel.cn/api/paas/v4/chat/completions",
    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    json={
        "model": "glm-4.7-flash",
        "messages": [{"role": "system", "content": "...设定..."},
                     {"role": "user", "content": "..."}],
        "temperature": 0.3,
        "response_format": {"type": "json_object"},   # 需要结构化输出时
    },
    timeout=120,
)
answer = resp.json()["choices"][0]["message"]["content"]
```

要点：
- `messages` 是列表：`system`（长期设定）→ `user`（本次提问）→ 可选 `assistant`（多轮）
- `temperature` 0.2~0.3 用于翻译/标注（要准确），创意任务才用高值
- **重试**：429 时 `time.sleep(2**attempt)`；json 解析失败重试
- **限流防御**：逐段调用之间 `sleep(1.5)`

## 五、配置交接

| 场景 | 方法 |
|---|---|
| 本机 | 项目根 `.env`：`ZHIPU_API_KEY=...` 与 `LLM_MODEL=...`（等号无空格无引号；存成 `.env.txt` 代码也能读） |
| GitHub Actions | Settings → Secrets → Actions → `ZHIPU_API_KEY`；workflow 里 `env:` 注入 |
| 换平台 | 改 `ZHIPU_ENDPOINT` + `MODEL`（OpenAI 兼容格式，硅基流动：`https://api.siliconflow.cn/v1/chat/completions`） |

## 六、安全红线

- Key 只存 `.env` 与 GitHub Secrets 两处
- `.gitignore` 必须含 `.env`
- 推送后在 GitHub 网页翻文件列表确认无 `.env`；误传立即作废重建
- 不截图、不进群、不写作业
- 免费额度也记 token 用量，控制台「资源包/用量」页定期自查（Flash 标价 0，不扣费，但有频率限制）
