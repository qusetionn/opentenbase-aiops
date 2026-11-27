# 课程实践任务提交 · OpenTenBase AIOps 工程应用实践

- 姓名：张庭凯　学号：2601210559　GitHub：[@qusetionn](https://github.com/qusetionn)
- 方向选择：**实践任务三选一 → AIOps 应用**
- 项目仓库：https://github.com/qusetionn/opentenbase-aiops（本提交对应 commit `7f96a87`）

## 一、做了什么

基于 OpenTenBase v5.0（1 GTM + 1 CN + 2 DN，单机 `192.168.126.129`）与 DeepSeek（OpenAI 兼容协议），
实现了一个可演示的智能运维平台，覆盖课程要求的五个模块：

| 模块 | 功能 | 入口 |
|---|---|---|
| 智能问答 | 结合 30 条真实运维案例知识库回答 OpenTenBase / TXSQL 常见报错 | `app/modules/qa.py` |
| 健康巡检 | 12 项检查加权评分（节点、forward 端口、锁、膨胀、倾斜、磁盘内存等） | `app/modules/health.py` |
| 会话异常诊断 | 逐节点采集锁、还原"等待方 → 阻塞方"阻塞链、识别冗余索引与空闲事务 | `app/modules/session_diag.py` |
| 慢查询诊断 | `EXPLAIN (ANALYZE, BUFFERS)` 计划判读 + CSV 慢日志热点分析 | `app/modules/slow_query.py` |
| SQL 审核 | 静态规则 + `EXPLAIN` 计划双层审核，阻断无 WHERE 的 UPDATE/DELETE 等 | `app/modules/sql_audit.py` |

## 二、交付物对照（课程要求：可演示 Demo、设计说明、结果分析）

| 要求 | 交付物 | 位置 |
|---|---|---|
| 可演示 Demo | 一键演示脚本（含 LLM 与 `--no-llm` 规则引擎两种模式）、桌面版 GUI、Web 版 | `demo.py`、`desktop.py`、`run.py`、`web/` |
| 设计说明 | 架构、LLM 接入与幻觉抑制、知识库检索、五个模块设计取舍、已知限制 | [`docs/设计说明.md`](docs/设计说明.md) |
| 结果分析 | 28 项端到端测试、知识库命中率 12/12、各模块真实运行数据 | [`docs/结果分析.md`](docs/结果分析.md) |
| 代码与测试 | 五个模块实现 + 逐模块测试 + HTTP 端到端测试 | `app/`、`tests/` |

## 三、快速复现

```bash
git clone https://github.com/qusetionn/opentenbase-aiops.git
cd opentenbase-aiops
pip install -r requirements.txt

# 1) 按你的环境填写 config.json 中的 host / port / user / password
#    如需 LLM，把 api_key 写进 config.local.json（.gitignore 已忽略），或设置环境变量 AIOPS_LLM_KEY

# 2) 演示
python demo.py            # 五个模块走查（含 LLM）
python demo.py --no-llm   # 纯规则引擎，断网也可演示

# 3) 桌面版 / Web 版
python desktop.py         # 桌面窗口
python run.py             # http://127.0.0.1:8770

# 4) 测试
python tests/test_modules.py
python tests/test_desktop.py
python tests/test_api.py
```

> Demo 需要一台可连接的 OpenTenBase 集群（课程实验环境即可）；无集群时 Web/桌面界面可打开，但巡检与诊断类结果会显示连接错误。

## 四、验证摘要（真实执行）

- 28 项端到端测试全部通过（首页静态资源、元信息、巡检、会话诊断、SQL 审核、慢查询、智能问答）；
- 知识库检索：12 条查询 top-1 命中率 12/12（错误码精确匹配得分最高 188.95）；
- 健康巡检实测：健康分 59.9 / critical，正确识别"可用内存 1.9%、swap 39.4%"的 critical 项，
  并给出"索引未使用 13 个 / 统计信息为空 / 慢日志阈值 10000ms 过高"等 warn 项；
- 会话诊断在真实环境中还原了 C → B → A 的锁阻塞链并定位根阻塞源。

## 五、AI 使用说明

开发、调试与文档整理使用 AI 辅助；平台本身调用 DeepSeek 生成运维结论，并通过 `narrative_source`
字段在界面上明确标注每条结论来自 LLM 还是规则引擎，避免把规则输出误当成模型结论。
