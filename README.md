# OpenTenBase AIOps 平台

基于 **OpenTenBase v5.0 + 大模型（DeepSeek）** 的智能运维平台，覆盖五大功能：
智能问答、集群健康巡检、会话异常诊断、慢查询诊断、SQL 审核。

> 设计说明见 [`docs/设计说明.md`](docs/设计说明.md)
> 实测结果见 [`docs/结果分析.md`](docs/结果分析.md)（28 项端到端测试全通过）

---

> ⚠️ **提交前必读**
> 
> `config.local.json` 里是**真实的大模型 API 密钥**。打包发给老师前请确认：
> 
> 1. 删除 `config.local.json`（或把 `api_key` 改成 `sk-xxx` 占位符）；
> 2. 确认 `config.json` 里的 `llm.api_key` 是**空的**；
> 3. 删除 `data/`（运行时生成的 SQLite 历史）和所有 `__pycache__/`。
> 
> 删掉 `config.local.json` 后平台依然能跑，只是所有 AI 功能降级为规则引擎（`narrative_source = rule`）。

---

## ⚠️ 开始前必看：集群必须先启动

**启动虚拟机 ≠ 启动 OpenTenBase。** 开机只把 Linux 拉起来，数据库进程仍是 `Stopped`，
此时连 11003 会报：

```
OperationalError: connection to server at "192.168.126.129", port 11003 failed:
Connection refused (0x0000274D/10061) Is the server running on that host ...?
```

三种解决办法（任选其一）：

1. **在平台里点「启动集群」** —— 桌面版检测到集群未就绪时会显示提示条和按钮，
   点一下即可（实测 `0/4 → 4/4` 约 20 秒），启动后界面自动刷新。
2. 在虚拟机里执行：
   ```bash
   cd /data/opentenbase/install
   ./opentenbase_bin_v5.0/bin/opentenbase_ctl start -c opentenbase_config.ini
   ```
3. 用 Python 调用内置模块：
   ```bash
   python -c "from app import cluster_ctl; print(cluster_ctl.ensure_running(auto_start=True)['message'])"
   ```

检查是否已就绪：

```bash
python -c "from app import cluster_ctl; print(cluster_ctl.status()['raw'])"
```

## 两种运行方式

| 方式 | 入口 | 说明 |
|---|---|---|
| **桌面应用（推荐）** | 双击 `start.bat` 或 `python desktop.py` | **独立窗口，不需要浏览器**。tkinter 实现，浅色主题，直接调用模块，无 HTTP 层 |
| Web 版（可选） | `python run.py` | FastAPI + 单页前端，适合远程访问或二次开发 |

> 两者共用同一套 `app/modules/*` 业务代码，功能完全一致。

## 快速开始（桌面版）

双击 **`start.bat`**（或 `启动.bat`，内容相同），或在命令行：

```bash
python desktop.py
```

窗口出现后：
- **左侧** 是 6 个功能页（总览 / 巡检 / 会话诊断 / 慢查询 / SQL 审核 / 智能问答）
- **左下角** 显示集群状态和大模型状态（`● 集群 4/4 运行中`）
- **集群未启动时** 顶部会出现红色提示条 + 「启动集群」按钮

### 1. 环境要求

- Python 3.10+（需带 tkinter，Windows 官方安装包默认包含）
- 能访问 OpenTenBase 集群的 CN 端口（默认 `192.168.126.129:11003`）
- 可选：能访问 `api.deepseek.com`（没有也能用，自动降级到规则引擎）

> **桌面版核心功能不依赖 fastapi/uvicorn**，只需要 `psycopg2`（连库）和 `paramiko`（SSH 查磁盘/内存/日志）。

依赖已随项目附带在 `../.pywheels`（psycopg2）和 `../.pylibs`（paramiko）中，
若要从零安装：

```bash
pip install psycopg2-binary requests paramiko
```

### 2. 配置

把真实密钥放进 **`config.local.json`**（已在 `.gitignore` 里忽略，**提交前请确认它没有被一起打包**）：

```json
{ "llm": { "api_key": "sk-..." } }
```

`config.json` 是可以提交的模板，密钥字段留空。加载优先级：

```
config.json  →  config.local.json  →  环境变量(AIOPS_LLM_KEY 等)
```

集群连接信息直接写在 `config.json` 里：

```json
{
  "cluster": {
    "cn":  { "host": "192.168.126.129", "port": 11003, "user": "opentenbase", "password": "" },
    "dns": [
      { "name": "dn0001", "host": "192.168.126.129", "port": 11006 },
      { "name": "dn0002", "host": "192.168.126.129", "port": 11009 }
    ],
    "ssh": { "host": "192.168.126.129", "user": "opentenbase", "password": "",
             "install_dir": "/data/opentenbase/install" }
  }
}
```

> 仓库中示例不含真实密码（`password` 均为空），请按自己环境填写 host / port / user / password；含密钥的配置请放在 `config.local.json`（已被 `.gitignore` 排除）。

### 3. 启动

**桌面版（推荐）**

```bash
双击 启动.bat
# 或
python desktop.py
```

**Web 版（可选，需要浏览器）**

```bash
python run.py          # 默认 127.0.0.1:8770
python run.py 8771     # 指定端口
# 浏览器打开 http://127.0.0.1:8770
```

### 4. 一键演示（课堂讲解用）

```bash
python demo.py            # 跑完 5 个模块并打印走查记录（含 LLM）
python demo.py --no-llm   # 全部走规则引擎，断网也能演示
```

演示脚本会**现场制造一个真实行锁**并让平台抓出来，跑完再释放，不留残留。

### 5. 测试

```bash
# 桌面版
python tests/test_desktop.py                       # 构造/切页/审核/浅色主题（无需浏览器）
python tests/test_desktop_down.py                  # 集群未启动 → 提示条 → 一键恢复

# 业务模块
python tests/test_knowledge.py                     # 知识库检索命中率
python tests/test_health.py                        # 健康巡检
python tests/test_session.py                       # 会话诊断（会自动造真实行锁）
python tests/test_modules.py                       # 问答 / SQL审核 / 慢查询
python tests/test_slowlog.py                       # 慢日志通道

# Web 版（可选）
python tests/check_frontend.py                     # 前端语法 + DOM/API 接线
python tests/test_api.py http://127.0.0.1:8770     # HTTP 端到端（28 项）
```

---

## 五大模块

| 模块 | 桌面版入口 | 说明 |
|---|---|---|
| **智能问答助手** | 智能问答页 | 30 条真实运维案例知识库；错误码精确匹配 + TF-IDF 检索；支持文本 / 日志 / 截图三种输入 |
| **智能化监控** | 智能监控·巡检页 | 12 项检查加权评分，严重项一票否决；LLM 生成巡检报告 |
| **会话异常诊断** | 会话异常诊断页 | **逐节点**采集 `pg_locks` 还原阻塞链；空闲事务、死锁日志、冗余索引 |
| **慢查询诊断** | 慢查询诊断页 | `EXPLAIN (ANALYZE, BUFFERS)` + 7 条规则判读 + LLM 优化建议 |
| **SQL 审核** | SQL 审核页 | 静态规则 + 计划审核双层；DML 无 WHERE 直接阻断 |

### API 一览

```
GET  /api/meta                      元信息（集群/LLM/知识库状态）
GET  /api/health/checks             健康检查项（结构化）
POST /api/health/report?use_llm=    完整巡检 + 自然语言报告
POST /api/health/ask                针对巡检数据的问答
GET  /api/sessions                  会话 / 阻塞 / 空闲事务快照
POST /api/sessions/diagnose         综合会话诊断
POST /api/sessions/terminate        终止会话（需 confirm=true）
GET  /api/slow/history              慢查询历史
GET  /api/slow/live?threshold_ms=   当前正在跑的慢语句
GET  /api/slow/log?limit=           日志中的耗时记录
POST /api/slow/diagnose             分析一条 SQL
POST /api/slow/enable-log           逐节点调整慢日志阈值
POST /api/audit                     审核一条 SQL
POST /api/qa/ask                    智能问答
POST /api/qa/log                    日志通道问答
POST /api/qa/image                  截图通道（需配置视觉模型）
GET  /api/knowledge/cases           知识库列表
```

---

## 项目结构

```
opentenbase-aiops/
├── start.bat                双击启动桌面版（纯 ASCII，兼容中文 cmd）
├── 启动.bat                 同上（中文名，便于识别）
├── desktop.py               ★ 桌面应用（tkinter，浅色主题，推荐入口）
├── config.json              连接配置（可提交，密钥留空）
├── config.local.json        私有密钥（**不提交**，已在 .gitignore）
├── .gitignore
├── run.py                   Web 版启动入口（可选）
├── demo.py                  一键演示（5 个模块走查，控制台输出）
├── app/
│   ├── config.py  db.py  ssh.py  llm.py  knowledge.py
│   ├── cluster_ctl.py       集群状态检查 / 一键启动（解决"启动虚拟机≠启动数据库"）
│   ├── main.py              Web 版路由（可选）
│   └── modules/  qa.py  health.py  session_diag.py  slow_query.py  sql_audit.py
├── knowledge/cases.json     30 条真实运维案例
├── web/                     Web 版单页前端（可选）
├── docs/                    设计说明 + 结果分析
└── tests/                   逐模块测试 + 桌面版测试 + 端到端测试
    └── debug/               排查过程中的锁表 dump 脚本（证据留存）
```

---

## 已知限制

| 限制              | 原因                                                                                  |
| --------------- | ----------------------------------------------------------------------------------- |
| 慢查询无法自动还原原始 SQL | 本构建**没有 `pg_stat_statements`**（`.so` 不存在），且 CN/DN 日志只记录 `Remote Fragment`。以手动分析为主路径 |
| 截图诊断需外部视觉模型     | DeepSeek chat 不支持图像输入；未配置时明确提示改用文本通道                                                |
| 死锁日志依赖 SSH      | 日志在虚拟机文件系统上；SSH 不可用时该项降级为 `unknown`                                                 |
| SQL 改写不自动执行     | 只给建议，人工确认后再执行（语义风险）                                                                 |

详细分析见 [`docs/设计说明.md`](docs/设计说明.md) 第六章。
