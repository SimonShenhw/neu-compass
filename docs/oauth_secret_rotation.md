# Runbook · OAuth Client Secret Rotation

> **目的**: rotate `GOOGLE_OAUTH_CLIENT_SECRET`(Google OAuth 2.0 client secret),把当前在 chat / 截图里 leak 过的 secret 作废。
> **场景**: PLAN v2.3 §3.8 — Week 7 部署期间 secret 截图在 chat 暴露过(虽然概率低,视为已暴露)。
> **时间**：预留构建、部署、登录验收和回退的维护窗口。
> **权限**：能管理对应的 Google OAuth 客户端、更新可信发布工作树的配置并部署到目标 NAS。

---

## 0. 安全前提(必读)

- 轮换前核对 Google 项目、客户端 ID 和回调地址。仅更换 OAuth 客户端密钥，保持 `SESSION_SECRET` 不变，已有会话可继续使用。旧密钥停用后，仍用旧值换取令牌的新登录会失败。
- 在发布 PC 核对 `scripts/deploy.ps1` 固定的 `ProjectRoot` 和 `WslProject` 都指向获准的发布版本。确认 WSL、SSH、目标目录写权限和 Docker 权限可用。核对目标主机、部署目录和完整配置差异，确保其余设置不变。
- 脚本会打包工作树，另传整份 `.env`，默认重建所有服务镜像。web 构建失败也会阻止 API 更新。先确认构建条件，备好可回退的镜像和兼容配置，再进入维护窗口轮换。

---

## 1. 操作步骤

### 1.1 Google Cloud Console rotate

1. 打开 [https://console.cloud.google.com/](https://console.cloud.google.com/) → 切到 NEU-Compass project
2. 左侧 **APIs & Services** → **Credentials**
3. 按已核对的客户端 ID 打开对应条目，确认旧密钥的标识。
4. 如可并存，先新增密钥，按 1.2–1.3 部署并按 2.2 验证新登录，然后立即停用旧项，再完成第 2 节验收。
5. 如只能重置，先确认已进入维护窗口。重置后立即写入新值并部署，期间新登录可能中断。

### 1.2 写入发布配置

用受控编辑器把新值直接写入发布工作树 `.env` 的 `GOOGLE_OAUTH_CLIENT_SECRET`。不要把密钥放进命令参数、命令历史、日志、截图或聊天。不要打印配置内容。

### 1.3 更新 NAS 上的 API

在发布 PC 的 PowerShell 中运行。下例使用已核对的目标变量。若目标目录与默认值不同，同时指定 `-NasPath`。

```powershell
.\scripts\deploy.ps1 -NasHost $NasHost -NasUser $NasUser
```

也可预设 `NEU_NAS_HOST` 和 `NEU_NAS_USER` 后省略对应参数。不要加 `-SkipCode`，它会跳过配置上传。不要加 `-SyncData`。核对部署完成、API 容器已用新配置重建且 `/ready` 返回 200。本地重启 uvicorn 不会更新生产服务。

### 1.4 网页

R8 已删除 Streamlit。网页不持有 OAuth 客户端密钥。

### 1.5 隧道

仅轮换 OAuth 客户端密钥无需重启隧道。

---

## 2. 验证

### 2.1 核对旧项已停用

在对应项目和客户端 ID 下，按旧密钥标识核对禁用或撤销记录。只记录状态和时间。客户端 ID 为空或错误也可能导致请求被拒，单凭 401 无法确认旧密钥失效。另做受控验证时先确认客户端身份，确保密钥不进入参数、历史或日志。

### 2.2 新 secret 完整 round-trip

用没有现成会话的浏览器打开生产站点，点击「用 NEU 邮箱登录」，用获准的学校账号完成授权。确认回到站点，侧栏显示名字或邮箱。旧项停用后再做一次全新登录。

按本次登录时间核对 NAS 上 API 容器日志的 `auth.callback.success`。本地 uvicorn 看不到生产回调。

### 2.3 失败回滚

保持维护窗口，检查客户端 ID、目标配置和容器重建结果。必要时回退到已验证的镜像并保留有效的新密钥，再做第 2 节验收。不要恢复已暴露的旧密钥。

---

## 3. 后续

### 3.1 Audit 旧 secret 是否真的 leak 了

- 翻 chat history / Slack / Lark 看 Week 7 部署期间是否有 secret 字符串(15+ 字符,通常 `GOCSPX-` 前缀)
- 如果**确认 leak**:除 rotate 外,看 Google Cloud Console → IAM & Admin → Audit Logs,过滤 `oauth2.googleapis.com` API call,看是否有非预期 IP / 非预期时间窗的 token exchange
- 如果**只是怀疑 leak**(本 SOP 默认场景):rotate 即可,无需 audit

### 3.2 更新 incident 记录

- `docs/postmortem_week7.md` 已经覆盖部署期间的 8 类踩坑;secret leak 不在其中(单独事项)
- 在私人 incident log 里记一笔(项目级 incident.md 不入 git):
  ```
  <轮换日期> secret rotation
  - Cause: client_secret 截图在团队 chat 暴露过(.env 操作截图)
  - 操作：记录客户端密钥轮换和 NAS 部署结果，不记密钥值。
  - 验证：记录旧项停用状态、新登录结果和 API 回调结果。
  - Followup: 后续部署文档不再贴 .env 截图,改文字 redact (xxxxx)
  ```

### 3.3 预防

- README / `.env.example` / 任何文档里**禁止贴真 secret 占位符** — 用 `your_oauth_client_secret` 而非看起来像真值的字符串
- 截图 .env 时**先 redact** — 用 macOS Preview / Snipping Tool 的黑色矩形涂掉
- pre-commit `detect-secrets` 严格模式已经覆盖 commit 时的检测;chat / 截图层面靠纪律

---

## 4. 参考

- Google Cloud OAuth 2.0 client secret rotation 官方:[https://support.google.com/cloud/answer/15549257](https://support.google.com/cloud/answer/15549257)
- 项目本地实现:[api/google_oauth.py](../api/google_oauth.py) `exchange_code_for_token`(R2a 从 app/auth.py 搬来)
- 配置层:`config.settings.google_oauth_client_secret` (pydantic-settings,lru_cache 单例)
- 合规红线:`PLAN_v2.3.md` §1 + `README.md` §红线
