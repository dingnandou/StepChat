<p align="center">
  <img src="./frontend/src/assets/favicon.svg" width="84" height="84" alt="StepChat Logo" />
</p>

<h1 align="center">StepChat</h1>

<p align="center">
  <strong>面向英文文献精读与长期科研工作的极简本地 AI 工作台</strong>
</p>

<p align="center">
  零 Docker · 零 GPU · 单进程 Python + SQLite · Zotero 7 零拷贝联动 · 双视图 PDF/Markdown 阅读 · 类 Overleaf 双向中英段落定位 · 划词语境速译
</p>

<p align="center">
  <img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT License" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB.svg" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/Frontend-React%2018%20%2B%20TypeScript-61DAFB.svg" alt="React 18 + TypeScript" />
  <img src="https://img.shields.io/badge/Storage-Local%20SQLite%20(WAL%20%2B%20FTS5)-003B57.svg" alt="SQLite WAL + FTS5" />
</p>

---

## 为什么做 StepChat？

市面上通用的 AI 聊天网页与客户端往往只关注“发消息”，但在**精读英文科研论文**的高频场景下存在大量割裂感：

- 论文反复上传，不同对话间无法共享且占用大量磁盘；与 **Zotero 7** 文库完全割裂；
- 普通 PDF 预览要么是浏览器黑盒无法感知页码与划词，要么用纯文本粗暴抽出“每行空一整行”、丢掉标题与上标引用；
- 长篇中英对照翻译动辄几十段，看英文找不到对应中文、看中文找不到原文位置；
- 查一个专业生词要么跳去外部词典缺乏学科语境，要么直接发给聊天框污染主对话上下文；
- 部署动辄 Docker + 向量库 + Redis，常驻内存臃肿。

**StepChat** 基于 DeepSeek 开源前端 [`deepseek-ai/chat-demo`](https://github.com/deepseek-ai/chat-demo)（MIT License）高保真二次开发，搭配极轻单进程 **FastAPI + SQLite + PyMuPDF + PDF.js** 本地后端，在保持极简流畅体验的同时，为英文文献精读与科研推导做了大量针对性工程优化。

---

## 核心特色优化与具体作用

### 1. `PDF 原文` + 零 GPU 学术 `Markdown` 双视图连续阅读器
- **做了什么优化**：
  - **PDF 原文视图**：内置 `PDF.js`（Web Worker 异步解码 + 视口 `±2` 页懒渲染 + 离屏自动释放 Canvas 显存），完整接入官方 `endOfContent` + `selectionchange` 选区防漂移锁，并统一 Canvas 与文字层像素对齐精度；
  - **Markdown 精排视图**：无需部署 MinerU 或本地 GPU，基于 `PyMuPDF` 提取真实字号、粗细、栏位、基线与自适应行距，纯内存 LRU 实时重构学术版面（合并单栏宽行距与双栏自然段、还原 `H1~H3` 章节层级、右上角上标引用如 `interactions¹`、图注卡片、DOI/邮箱链接、规整 `ﬁ/ﬂ` 连字与常见复合词跨行连字符），支持字号调节记忆（`A− / A+` 与 `Ctrl + 滚轮`）及 `Ctrl+F` 跨全篇高亮搜索。
- **具体作用**：
  - **彻底告别“每行空一整行”的粗糙文本**，让英文 PDF 拥有博客级连续阅读手感，且**不额外占一字节硬盘空间**；
  - **鼠标双击单字 100% 精准不带出周围多余词**；
  - **消除双工具栏打架**：滚轮翻到哪一页，顶部页码框、**「发第 X 页给模型」** 与 **「Zotero 打开 ↗」** 自动实时同步。

### 2. 类 Overleaf 双向中英段落双击定位高亮
- **做了什么优化**：
  - 自研纯前端跨语言锚点对齐引擎（[pdfSync.ts](./frontend/src/services/pdfSync.ts)），联合提取图表/公式编号（`Fig. 3e` ↔ `图 3e`）、文献引用号（`[13]` ↔ 英文词尾上标 `13`）、中英双语章节映射（`致谢` ↔ `Acknowledgements`、`摘要` ↔ `Abstract`）、保留英文术语/缩写、数值单位，并结合全局阅读进度比例进行协同匹配。
- **具体作用**：
  - **左 → 右**：分屏开启时双击左侧任意中文译文段，右侧 `Markdown` 或 `PDF 原文` 自动滚至对应页的对应英文段落并闪起柔和淡黄框；
  - **右 → 左**：双击右侧英文段落，左侧对话平滑滚至对应中文译文段并闪起柔蓝高亮；
  - **同时兼容带 `[p.X]` 角标的精读回复和无页码的整篇「翻译全文」**，历史已翻译对话无需重翻直接生效。

### 3. PDF 划词语境速译（~1 秒零污染）+ 选页高清视觉识图
- **做了什么优化**：
  - `PDF 原文` 与 `Markdown` 共用极简 **`[ 翻译 | 问 AI | 复制 ]`** 划词浮窗（松手仅弹按钮，不误发请求）；
  - 后端专用 `POST /api/chat/quick-translate` 接口自动提取所在原句精简语境、强制低推理开销（`low` 档零隐式思考）流式返回、内置内存缓存，且**不落库、不写入主对话历史**；
  - 右侧顶部支持输入单页或页码范围（如 `5`、`3-5`，单次最多 4 页），按需渲染高清页面图直接附带给多模态模型。
- **具体作用**：
  - 查专业多义词（如光学/材料/生物领域术语）结合原句语境远比普通词典精准，**不打断、不污染左侧主对话**；
  - 遇到矢量光路图、实验结果曲线、复杂公式矩阵，一键发页图给视觉模型直接“看图讲”。

### 4. Zotero 7 深度零拷贝联动（支持自动检测连接）
- **做了什么优化**：
  - 自动只读解析本机 Zotero 的 `profiles.ini` 与 `prefs.js`（精准识别迁移到任意盘符的自定义数据目录与 `baseAttachmentPath`，并兜底检查官方默认目录 `~/Zotero`），新用户打开即自动连上文库；
  - 通过带并发锁的临时快照机制只读拷贝运行中的 `zotero.sqlite`（连同 `-wal` / `-shm`），支持按文库分类树、标题、作者、年份、DOI 毫秒检索；
  - 选中后采用 **本地只读引用模式（不复制、不修改、不删除原 PDF）** + 跨模式 SHA-256 附件去重；
  - 阅读器顶栏自动识别 Zotero 条目 Key，提供一键 **`Zotero 打开 ↗`**（`zotero://open-pdf/library/items/{KEY}?page={N}`）。
- **具体作用**：
  - **零重复文件拷贝**，绝不锁定或破坏正在运行的 Zotero 7 数据库；
  - 在 StepChat 里读懂某页内容后，一键拉起 Zotero 7 直达同一页画高亮、留长期笔记，形成完整科研闭环。

### 5. 长对话 60fps 流畅度与极致轻量本地架构
- **做了什么优化**：
  - **零重中间件**：仅单进程 FastAPI + SQLite（WAL 模式 + **FTS5 全文检索** + `auto_vacuum=INCREMENTAL`），支持跨标题、正文、附件名与论文内容毫秒搜索，一键在线 ZIP 热备份/恢复（自动剔除 API Key）与数据目录迁移；
  - **前端高性能渲染**：历史消息稳定引用防流式期重复解析 Markdown/KaTeX、32ms 流式微批合并、KaTeX 公式 500 条模块级 LRU 缓存、前端 8 会话 LRU 内存上限、PyMuPDF 主动释放底层 C 缓存（`store_shrink(100)`）；
  - **阅读细节打磨**：DeepSeek 同款右侧悬浮上下文导览、分屏开启自动收紧左侧留白扩大 ~15%~20% 译文可读宽度、顶栏 `PDF 分屏 / 文献 (N)` 快捷入口（重开长对话无需上翻即可呼出 PDF）、正文右上角紧凑页码上标引用。
- **具体作用**：
  - 几十轮长文翻译 + 满屏 LaTeX 公式依旧丝滑不掉帧；
  - 硬盘与内存占用极克制，全部知识资产 100% 掌控在自己本地电脑。

### 6. 浏览器原生多标签体验 + SSE 长连接智能退服 + 多模型安全接入
- **做了什么优化**：
  - 双击桌面图标无黑窗在 Edge 浏览器普通标签页打开（可选 `start.bat --app` 独立应用窗口）；
  - 通过轻量 **SSE 长连接（`/api/client/watch`）** 实时监测标签页存活，替代传统 `setInterval` 心跳；
  - API Key 加密写入 **Windows 凭据管理器**（前端永不接触明文 Key，日志自动脱敏）；支持 **阶跃星辰 Step Plan**（默认锁定 `/step_plan/v1` 防误走按量付费 + 内置 StepSearch 按需联网搜索）及 **DeepSeek / OpenAI / Gemini / Kimi / GLM / Qwen / 书生·端砚 / 本地 Ollama** 等所有 OpenAI 兼容格式接口。
- **具体作用**：
  - 切去其他网页或 AI 标签页放几小时**绝不会被浏览器后台休眠节流误断**；真正点 `×` 关闭所有 StepChat 标签页约 8 秒后，后台进程自动优雅退出释放内存（`F5` 刷新不误退）；
  - 既像桌面应用一样即开即用，又像网页标签一样随时和其他工具同窗切换。

---

## 系统架构与目录结构

```text
用户浏览器 (Edge / Chrome, http://127.0.0.1:8765)
        │  HTTP / SSE (对话流 + 划词速译流 + 长连接保活)
        ▼
StepChat 本地单进程后端 (FastAPI, 仅监听 127.0.0.1)
  ├── SQLite (WAL + FTS5 全文检索 + 增量真空 + 在线热备份)
  ├── 系统凭据管理器 (Windows Credential Manager 加密存储 API Key)
  ├── 本地附件与 Zotero 7 只读快照联动 (SHA-256 跨模式去重)
  ├── PyMuPDF 结构化 Markdown 重建 (内存 LRU) + 按需单页高清渲染
  └── 多模型 OpenAI 兼容适配层 ──→ Step Plan / DeepSeek / OpenAI / Gemini / Ollama ...
```

```text
StepChat/
├── backend/
│   ├── app/
│   │   ├── main.py            # FastAPI 入口、安全中间件、SSE 标签页保活与静态托管
│   │   ├── db.py              # SQLite 表结构、FTS5 全文索引与增量回收
│   │   ├── pdf_parser.py      # 双栏/单栏结构化 Markdown 重建、连字符还原与按需渲染
│   │   ├── zotero.py          # Zotero 7 只读快照读取、文库检索与无拷贝引用
│   │   ├── files.py           # 流式分块 SHA-256 去重与本地引用双模式
│   │   ├── context.py         # 长对话上下文预算控制与论文片段召回
│   │   ├── web_search.py      # 按需联网搜索 (StepSearch MCP) 与公网网页抓取
│   │   ├── secrets.py         # 系统凭据管理器加密存储与日志脱敏
│   │   ├── providers/         # OpenAI 兼容多模型流式与工具调用适配层
│   │   └── routers/           # 会话、流式聊天/划词速译、附件、供应商、Zotero、存储备份路由
│   ├── tests/                 # pytest 自动化回归测试套件
│   └── requirements.txt       # 极简 Python 依赖（仅 11 项）
├── frontend/                  # React 18 + TypeScript + Rspack + PDF.js + KaTeX + Prism
├── scripts/                   # 安装初始化、无黑窗启停、原创图标与桌面快捷方式生成
├── install.bat                # Windows 首次一键安装脚本
├── start.bat                  # Windows 日常一键启动脚本
├── stop.bat                   # Windows 精准安全停服脚本
├── .env.example
└── LICENSE
```

---

## 快速开始

### 前置环境
- **Python 3.10+**（推荐 3.11 / 3.12）
- **Node.js 20+**（仅首次构建前端静态产物时需要，日常运行无需常驻 Node）
- 现代浏览器（推荐 Microsoft Edge / Google Chrome）

### Windows 一键安装与启动（推荐）

#### 获取代码（任选一种）
- **方式 A（小白推荐，无需懂 Git）**：点击本页面右上角绿色 **`Code`** 按钮 → 选择 **`Download ZIP`** → 解压到任意文件夹（例如 `D:\StepChat`）；
- **方式 B（使用 Git）**：
  ```bash
  git clone https://github.com/dingnandou/StepChat.git
  cd StepChat
  ```

#### 两步安装并启动
1. **首次安装**：进入解压后的文件夹，双击根目录 **`install.bat`**（自动创建独立 `.venv` 虚拟环境、安装极简依赖、构建前端并自动在桌面生成 **`StepChat`** 快捷方式，整个过程约 1~2 分钟）；
2. **日常使用**：直接双击桌面 **`StepChat`** 图标（或运行 `start.bat`），无黑窗自动在 Edge 浏览器标签页打开 `http://127.0.0.1:8765`；
   - 如偏好独立无地址栏应用窗口，可执行 `start.bat --app`；
   - 关闭所有 StepChat 标签页约 8 秒后，后台服务自动退出释放内存（也可随时双击 `stop.bat` 立即停服）。

### macOS / Linux 手动启动

```bash
git clone https://github.com/dingnandou/StepChat.git
cd StepChat

# 1. 创建虚拟环境并安装后端依赖
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

# 2. 构建前端生产产物
cd frontend && npm install && npm run build && cd ..

# 3. 启动本地服务（仅监听 127.0.0.1:8765）
python backend/run_server.py
```

随后在浏览器打开 `http://127.0.0.1:8765` 即可。

---

## 模型 API 与 Zotero 7 配置

### 1. 配置模型供应商（支持所有 OpenAI 兼容格式）
启动后点击左下角 **「设置」→「模型与 API」**：
- **默认内置**：阶跃星辰 Step Plan（`https://api.stepfun.com/step_plan/v1`，默认模型 `step-5`，自动支持按需联网与视觉识图）；
- **添加其他厂商**：点击 **`+ 添加其他厂商模型供应商（OpenAI 兼容）`**，内置一键模板并支持自定义任意兼容接口：

| 平台示例 | Base URL | 示例模型 ID |
|---|---|---|
| 阶跃星辰 Step Plan | `https://api.stepfun.com/step_plan/v1` | `step-5` |
| DeepSeek 官方 | `https://api.deepseek.com/v1` | `deepseek-chat` / `deepseek-reasoner` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o` |
| Google Gemini (OpenAI 兼容) | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-pro` |
| 书生·端砚 墨点计划 | `https://discovery-api.intern-ai.org.cn/v1` | 按平台模型列表填写 |
| Kimi / 智谱 GLM / 通义千问 / Ollama | 填写对应 `/v1` 接口地址 | 按平台模型列表填写 |

> 可用模型数量 `>= 2` 时，聊天输入框底部会自动显示模型切换下拉框；若接入多模态视觉模型，可在对应供应商卡片下添加模型并勾选「支持视觉识图」。

### 2. 配置 Zotero 7 零拷贝联动（开箱自动检测）
- **默认自动连接**：首次点击输入框右下角 Zotero 图标时，StepChat 会自动只读探测本机 Zotero 6/7 的 `profiles.ini` / `prefs.js`（哪怕你的数据目录已迁移到其他盘符也能精准识别）及默认目录 `~/Zotero`，检测到即自动连接并加载文库；
- **手动微调**：若使用绿色版或自定义目录未能自动发现，可进入 **「设置」→「通用」→「Zotero 7 文库数据目录」**，点击 **「自动检测」** 或 **「选择目录」** 指向包含 `zotero.sqlite` 的文件夹即可。

---

## 本地开发与测试

```bash
# 运行后端全量自动化测试（含流式聊天、划词速译、双栏与单栏 Markdown 提取、SSE 保活、备份恢复等）
.venv/Scripts/python.exe -m pytest backend/tests/test_stepchat.py -v

# 前端类型检查与生产构建
cd frontend
npm run type
npm run build
```

---

## 安全与隐私原则

- 仅监听 `127.0.0.1` 回环地址，内置 `Host` / `Origin` 校验与路径遍历防护；
- API Key 优先加密保存在系统凭据管理器，前端永不读取明文 Key，日志与导出备份自动脱敏；
- 所有对话、论文索引、本地附件与缓存均存储在本地 `data/` 目录（可在设置中一键迁移或 ZIP 备份），不经过任何第三方中转服务器。

---

## 反馈与联系

如果你在使用过程中遇到问题，或者有好的科研阅读体验改进建议，非常欢迎通过以下方式交流反馈：

- **GitHub Issues（推荐）**：[提交 Issue / 功能建议](https://github.com/dingnandou/StepChat/issues)
- **联系邮箱**：`13831022478@163.com`

---

## 致谢与开源协议

- 前端界面设计系统与基础交互源自 DeepSeek 官方开源项目 [`deepseek-ai/chat-demo`](https://github.com/deepseek-ai/chat-demo)（MIT License）；
- PDF 矢量渲染与文字层引擎基于 Mozilla [`PDF.js`](https://github.com/mozilla/pdf.js)；
- 本地 PDF 版面几何解析与按需渲染基于 [`PyMuPDF`](https://github.com/pymupdf/PyMuPDF)。

本项目采用 [MIT License](./LICENSE) 开源，欢迎提 Issue、PR 与 Star！
