# 柠檬轻断食 · AI 营养师（Python 实现）

本项目实现两条核心链路：

1. **智能计划生成**：档案 → 约束计算 → 候选召回 → LLM 选菜 → 确定性校验 → 失败回环 / 降级 → 落库
2. **AI 私教问答**：多轮记忆 → 入口安全护栏 → 查询改写 → 混合检索 → 生成 → 出口复核 → 转人工

技术栈：**FastAPI + Pydantic v2 + LangGraph 1.0 + httpx(OpenAI 兼容协议) + MySQL 8.0 / numpy 检索**；前端 **Vue 3 + Vite**。

---

## 1. 目录结构

```
lemon-fasting-agent/
├── backend/
│   ├── app/
│   │   ├── config.py            # 配置与运行模式（api / rule 自动切换）
│   │   ├── schemas.py           # Pydantic 入参校验 + 模型输出结构化校验
│   │   ├── llm.py               # DeepSeek 客户端 + 确定性规则生成器 RulePlanner
│   │   ├── store.py             # 数据仓库：MySQL 8.0 + numpy 稠密检索 + 关键词倒排 + RRF
│   │   ├── deps.py              # 单例依赖装配
│   │   ├── main.py              # FastAPI 入口（同时托管前端 dist）
│   │   ├── data/                # 食谱库 / 知识库 / 安全规则种子数据
│   │   ├── services/
│   │   │   ├── nutrition.py     # BMR/TDEE、断食方案参数、禁忌过滤、进食窗口（确定性）
│   │   │   └── safety.py        # 安全护栏：关键词规则 + 主体识别 + 时态识别 + 风险分级
│   │   ├── graphs/
│   │   │   ├── plan_graph.py    # 计划生成 LangGraph 状态机
│   │   │   └── qa_graph.py      # 私教问答 LangGraph 状态机
│   │   └── routers/             # HTTP 层（只做协议转换）
│   ├── tests/                   # 验收测试
│   ├── requirements.txt
│   └── .env.example
├── frontend/                    # Vue3 + Vite（暖奶油纸底 / 营养师手账风格）
│   └── src/components/          # ProfileForm / PlanView / ChatPanel / OpsPanel
```

---

## 2. 快速启动

### 2.1 数据库（MySQL 8.0）

默认后端就是 MySQL 8.0。库名 `lemon_fasting`，账号口令在 `backend/.env` 中自行配置。

- **无需手动建表**：服务首次启动时会自动 `CREATE DATABASE IF NOT EXISTS` 并建好 12 张表，
  再把 `app/data/*.json` 种子数据灌入（食谱 36 条 / 知识库 8 父 11 子 / 安全规则 5 条 + 20 个标记词），重复启动不会重复插入。
- 想先建好库和表再启动：

```bash
cd backend
python -m app.init_db          # 建库 + 建表 + 灌种子数据，打印每张表行数
```

- 表清单：`lemon_plan_main`、`lemon_plan_day_detail`、`lemon_chat_message`、`lemon_chat_slot`、
  `lemon_safety_hit_log`、`lemon_handoff_ticket`、`lemon_agent_task`、`lemon_recipe`、
  `lemon_kb_parent`、`lemon_kb_child`、`lemon_safety_rule`、`lemon_safety_marker`。
- 配置全部在 `backend/.env`，改主机/端口/密码不用动代码：

```ini
DB_BACKEND=mysql
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=your_password
MYSQL_DB=lemon_fasting
```

> 本地配置从 `backend/.env.example` 复制一份为 `backend/.env`，填入自己的数据库口令即可。

### 2.2 后端

```bash
cd backend
pip install -r requirements.txt

# 大模型密钥读系统环境变量 DEEPSEEK_API_KEY，不要写进代码或配置文件
# 未配置时自动降级为规则生成器，链路仍完整

uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

- 健康检查：`GET http://127.0.0.1:8000/api/health`（看板接口会返回 `backend: mysql`）
- 接口文档：`http://127.0.0.1:8000/docs`

### 2.3 前端

```bash
cd frontend
npm install
npm run dev          # 开发模式，/api 已代理到 8000
# 或
npm run build        # 产物在 frontend/dist，后端会自动托管 → 直接访问 8000
```

### 2.4 测试

```bash
cd backend
LLM_MODE=stub python -m pytest      # 走内存库，纯离线、不依赖 MySQL 与 API 额度
```

---

## 3. 接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查（返回当前 llm_mode） |
| POST | `/api/v1/plan/generate` | 生成七天计划（带 request_id 幂等） |
| POST | `/api/v1/chat/ask` | AI 私教提问（含安全护栏与转人工） |
| GET | `/api/v1/admin/stats` | 运营看板：计划数 / 降级数 / 日均热量 / 护栏命中 / 工单数 |
| GET | `/api/v1/admin/tickets` | 转人工工单列表 |
| GET | `/api/v1/admin/recipes` | 食谱库 |
| GET | `/api/v1/admin/safety-rules` | 安全规则库 |
| GET | `/api/v1/admin/kb` | 知识库目录 |

示例：生成计划

```bash
curl -X POST http://127.0.0.1:8000/api/v1/plan/generate \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "u-1001",
    "scheme": "16:8",
    "start_date": "2026-12-01",
    "request_id": "req-20261201-0001",
    "profile": {
      "age": 28, "gender": "female",
      "height": 168, "weight": 62, "target_weight": 56,
      "work_type": "day_shift",
      "allergens": ["花生"], "diet_pref": ["忌辣"],
      "disease_tags": [], "vegetarian": false
    }
  }'
```

---

## 4. 设计要点

### 4.1 智能计划生成链路

LangGraph 状态机：

```
START → load_profile → build_constraint → retrieve_recipe
      → generate_plan ⇄ validate（条件边，失败把错误原因回填 Prompt，≤2 次）
      → (超过次数) nutritionist_template → persist → END
```

三条**硬约束**均有确定性兜底：

1. **热量**：模型只选菜、不输出热量。热量 = 食谱库权威 `kcal × portion_ratio`，
   分量由 `autoscale_day()` 统一缩放并夹在 0.6~1.6 倍，保证全天贴住目标区间（±8%）；
2. **禁忌**：过敏原/忌口/慢性病/素食在召回阶段就按标签**硬过滤**，模型根本看不到禁忌菜品；
3. **进食时间**：按作息平移进食窗口（夜班/轮班自动顺延）。

**降级策略**：API 失败 → `RulePlanner` 规则生成（确定性、可复现）；两次校验仍不过 → 营养师预设模板。
返回体 `llm_source` 明确标注 `api / rule / template / cached`，前端与看板可区分。

**幂等**：同一 `request_id` 直接返回已有计划，不重复生成。

### 4.2 AI 私教问答链路

```
START → load_memory → guard_in（入口护栏）
      ├─ 高危 → handoff（建工单）→ END
      └─ 通过 → rewrite_query → retrieve → generate
                → guard_out（出口复核）→ save_memory → END
```

- **混合检索**：numpy 稠密余弦 + 关键词倒排，两路 **RRF 融合**（k=60），再按父块去重回填；
  稠密侧设相似度下限，避免「宇宙飞船怎么造」召回孕期知识；
- **护栏降误杀**：`SafetyGuard` 做三件事——说话主体识别（我 / 我妈妈 / 我朋友）、
  时态识别（以前 / 现在 / 如果）、规则风险分级；朋友/过去时降低风险，自身/现在时升到拦截；
- **出口复核**：生成后再次过护栏，命中则改写答案并附免责声明。

### 4.3 服务边界

HTTP 路由只做协议转换与错误出口，业务全部在 `graphs/` 状态机里，即「Agent 服务与业务服务拆分」的边界约定。

---

## 5. 前端页面

四个标签页（营养师手账 / 植物标本册视觉）：

| 页面 | 内容 |
|---|---|
| 01 健康建档 | 身高体重目标、作息、过敏原、忌口、慢性病、素食 |
| 02 七天计划 | 每日三餐卡片、热量区间校验状态、降级来源标注 |
| 03 AI 私教 | 多轮对话、引用来源、转人工工单气泡、安全提示 |
| 04 运营看板 | 计划数 / 降级数 / 日均热量 / 护栏命中 / 工单 / 规则命中 |

---

## 6. 运行验证

| 项 | 结果 |
|---|---|
| 后端单测 `pytest`（stub 模式） | 全部通过 |
| 前端构建 `npm run build` | 成功 |
| 端到端链路（建档 → 计划 → 对话 → 高危转人工 → 看板） | 全流程连通，无前端报错 |
| 真实模型（DeepSeek api 模式） | 一次通过校验，`llm_source=api`，幂等命中正常 |
| HTTP 层链路 | 计划 `passed=True`，目标热量与实际一致；问答带来源；「我怀孕了」`blocked=True, handoff=True` |
| 硬约束校验（素食 + 花生过敏 + 忌辣 + 夜班 18:6） | 21 餐按食谱标签核对 0 次禁忌命中，进食窗口按作息顺延 |
| MySQL 8.0 后端 | 自动建库 + 12 张表，种子数据完整灌入 |
| 规则生成器达标率（1200 / 1410 / 1650 / 1970 / 2200 kcal） | 每档 7/7 天落在 ±8% 区间，同种子结果可复现 |
