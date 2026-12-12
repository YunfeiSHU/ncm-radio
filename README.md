# 网易云随心听 · 桌面私人电台 (`NcmRadio`)

一款运行在 Windows 桌面的本地网易云音乐双轨推荐播放器：无需额外 Node.js 服务、无需重型机器学习框架，启动即可弹出迷你桌面电台小窗直接听歌，并支持托盘驻留、全局快捷键、个人音乐脸谱调参、本地曲库扫描与试听片段主动过滤。

## 界面预览

> **«镜外暮林 / 镜外晴空»** 桌面浮窗：默认 `360 × 176 px` 无边框极简迷你态，支持一键切换日/夜双主题；点击右上角 `⚙` 向下展开 `360 × 448 px` 三页控制抽屉（调参 / 脸谱 / 账号）。

<table>
  <tr>
    <th align="center">日间 · 镜外晴空（<code>360 × 176</code>）</th>
    <th align="center">夜间 · 镜外暮林（<code>360 × 176</code>）</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/mini-light.png" width="360" alt="日间迷你态 · 镜外晴空" /></td>
    <td align="center"><img src="docs/screenshots/mini-dark.png" width="360" alt="夜间迷你态 · 镜外暮林" /></td>
  </tr>
</table>

<table>
  <tr>
    <th align="center">抽屉 · 定制调参（<code>调参</code>）</th>
    <th align="center">抽屉 · 个人脸谱（<code>脸谱</code>）</th>
    <th align="center">抽屉 · 账号与同步（<code>账号</code>）</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/drawer-tune.png" width="260" alt="抽屉调参面板" /></td>
    <td align="center"><img src="docs/screenshots/drawer-persona.png" width="260" alt="个人音乐脸谱雷达图与基因胶囊" /></td>
    <td align="center"><img src="docs/screenshots/drawer-account.png" width="260" alt="账号绑定与数据源同步" /></td>
  </tr>
</table>

---

## 核心特性

- **极简桌面体验**：基于 `pywebview`（无边框 `frameless=True` + Win11 DWM 原生圆角/亚克力）+ **React / Tailwind CSS / Framer Motion** 前端与内嵌 `FastAPI`，默认仅 `360 × 176 px`（展开抽屉 `360 × 448 px`），支持封面抽取双色渐变、星尘交互进度条、自由拖拽、关闭最小化到托盘、开机自启（`--minimized`）与 `ncmradio://` 协议唤醒。
- **个人音乐脸谱与定制调参**：纯本地构建六轴曲风雷达图与标签/歌手基因胶囊，支持轻点基因实时循环 **置顶强化（Pin）→ 屏蔽降权（Ban）→ 恢复**，并提供 **舒适 / 均衡 / 挖宝 / 怀旧** 四档预设及「探索度、歌手↔曲风、大众↔小众、云端日推/FM 占比」细粒度滑块。
- **多路召回、MMR 重排与试听过滤**：整合云端日推/私人 FM、相似单曲、相似歌单共现与百科曲风标签，叠加 2 小时短期跳过衰减与 MMR 多样性打散；批量预检曲目直链与自动标准音质降级，主动剔除仅 VIP 试听片段或无版权曲目并补足完整歌单。
- **全局快捷键**：`Ctrl+Alt+M` 显示/隐藏窗口、`Ctrl+Alt+P` 播放/暂停、`Ctrl+Alt+Right` 下一首、`Ctrl+Alt+L` 红心喜欢当前歌曲（无需管理员权限）。
- **纯 Python 直连网易云 & 渐进流缓存**：内置 `weapi` / `eapi` 加密客户端直接请求 `music.163.com`（支持 DPAPI 加密落盘 Cookie 或主页链接/UID 绑定）；内置 `AudioStreamCache` 支持音频分块磁盘缓存与 `Range` 断点自动续传，彻底避免长流中断导致的播到一半跳歌；亦支持 `local_dir` 扫描本地 `.mp3/.flac/.m4a` 曲库直接播放。
- **双态推荐与网易云双向同步**：**新歌 / 听过** 无打断切换；点击 `♥` 红心（含取消）同步写入网易云 `/weapi/song/like`，点击 `✕` 不喜欢同步写入 `/weapi/v1/radio/trash/add`。

---

## 快速开始

### 1. 环境准备

- Windows 10 / 11（内置 Edge WebView2 运行时）
- Python 3.10+

```bash
cd ncm-recommender
pip install -r requirements.txt
```

### 2. 启动桌面端

- **直接运行**：双击 `NcmRadio.pyw`（无控制台黑框）或运行 `radio.bat` / `python -m desktop`
- **调试模式**：`python NcmRadio.pyw --debug`（开启 WebView 开发者工具与控制台日志）
- **后台静默启动**：`pythonw NcmRadio.pyw --minimized`（仅驻留系统托盘）
- **独立 Web 服务模式（可选）**：`python run.py` 后访问 `http://127.0.0.1:8000`（完整面板）或 `/mini`（迷你电台）

> 首次使用点击播放器右上角 `⚙` 展开折叠设置区，粘贴网易云 Cookie（支持红心/拉黑双向同步）或主页链接/UID 并点击「同步」；也可切换 `local_dir`（本地音乐目录）或 `mock`（离线模拟数据）模式。

### 3. 从源码构建（可选）

```bash
cd frontend && npm install && npm run build   # 编译 React + Tailwind 前端至 static/dist/
cd ..
pip install pyinstaller
python packaging/build.py
```

产物输出至 `dist/NcmRadio/NcmRadio.exe`，随后可使用 Inno Setup 编译 `packaging/installer.iss` 生成免管理员安装程序。

---

## 核心功能实现原理

### 1. 桌面端架构与进程生命周期（`desktop/`）

```text
NcmRadio.pyw
  └─ DesktopApp (desktop/app.py)
       ├─ SingleInstance   ──► Windows 命名管道 IPC，保证单实例并转发 ncmradio:// 指令
       ├─ EmbeddedServer   ──► 后台线程运行 uvicorn + FastAPI，端口持久化至 desktop.json
       ├─ pywebview 窗口    ──► 无边框 360×176 小窗（Win11 DWM 圆角 + React UI），⚙ 动态调高
       ├─ Tray (pystray)   ──► 托盘菜单、当前曲目气泡与自启开关
       ├─ HotkeyThread     ──► Win32 RegisterHotKey 消息循环，全局快捷键控制
       └─ JobObject        ──► Win32 Job Object，进程退出或崩溃时内核级清理子进程
```

- **单实例与协议唤醒（`desktop/single_instance.py`, `desktop/winutil.py`）**：启动时先读取 `%APPDATA%/NcmRadio/instance.json` 中记录的命名管道地址（`\\.\pipe\NcmRadio-<user>-<tag>`）与 16 字节随机 `authkey`。若已有实例存活，直接通过 `multiprocessing.connection.Client` 发送命令（如 `show`、`next`、`toggle`）后退出；否则作为主实例开启 `Listener` 监听，并在 `HKCU\Software\Classes\ncmradio` 注册自定义 URL Scheme。
- **内嵌服务与端侧桥接（`desktop/server.py`, `desktop/app.py`）**：`EmbeddedServer` 在同进程守护线程中启动 `uvicorn.Server`，优先复用上次保存的本地端口以保证前端 `localStorage`（主题、音量）不丢失。前端通过 `window.pywebview.api` 调用 Python 端能力（隐藏、调节窗口高度、打开完整面板、上报当前曲目更新托盘提示），Python 端通过 `window.evaluate_js` 调用 `window.ncmRadio.*` 响应托盘与全局快捷键操作。
- **Win32 原生能力纯 `ctypes` 封装（`desktop/winutil.py`）**：不依赖 `pywin32`，直接调用 `kernel32` / `user32` / `shell32` / `winreg` 实现：
  - `RegisterHotKey` + `GetMessageW` 独立消息循环，支持无管理员权限的全局热键；
  - `CreateJobObjectW` 配合 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`，在主进程异常退出时由系统自动终止附属进程；
  - `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` 读写开机自启与 `--minimized` 参数。
- **数据目录隔离与迁移（`desktop/paths.py`, `app/config.py`）**：运行时设置 `NCM_DATA_DIR=%APPDATA%/NcmRadio`，将 SQLite 数据库、会话文件、封面缓存、用户覆盖配置 `user_config.yaml` 与滚动日志统一保存在用户目录；首次启动自动迁移旧版项目内 `data/` 数据并升级加密会话。

---

### 2. 纯 Python 网易云直连与会话安全（`app/adapters/` + `app/dpapi.py`）

- **`weapi` / `eapi` 协议加密（`app/adapters/ncm_client.py`）**：
  - **`weapi_encrypt`**：生成随机 16 位 Base62 密钥 `secKey`，对请求 JSON 先用固定 `nonce` 做一次 AES-128-CBC（IV `0102030405060708`），再用 `secKey` 做二次 AES-128-CBC 加密得到 `params`；同时将逆序 `secKey` 通过网易云公钥进行 RSA 模幂运算（`pow(num, 0x10001, modulus)`）得到 256 位十六进制 `encSecKey`。用于拉取歌单、我喜欢、听歌排行、歌曲详情、相似歌曲与歌手热门歌曲。
  - **`eapi_encrypt`**：按 `nobody{api_path}use{json}md5forencrypt` 计算 MD5 摘要，以 `-36cd479b6b5-` 拼接接口路径、明文与摘要后做 AES-128-ECB 加密转大写十六进制，直连 `interface3.music.163.com/eapi/song/enhance/player/url/v1` 获取播放直链（并内置 5 分钟内存缓存及 `/song/url` 兜底）。
- **Windows DPAPI 会话加密（`app/dpapi.py`）**：登录导入的 Cookie 通过 `crypt32.CryptProtectData`（附加固定熵 `NcmRadioSessionV1`）加密为 `dpapi:<base64>` 存入 `session.json`，仅当前 Windows 登录用户可解密还原；同时兼容仅粘贴个人主页链接或数字 UID 的无 Cookie 只读绑定。
- **Range 音频流代理与封面缓存（`app/api/routes.py`）**：
  - `/api/ncm/stream/{song_id}` 透传请求头中的 `Range` 并按 64KB 分块流式返回上游音频，使内置 `<audio>` 原生支持进度条拖拽与实时出声；
  - `/api/ncm/cover/{song_id}` 附带 `Referer` 拉取专辑封面并缓存在 `data/covers/`，规避 WebView 防盗链限制；
  - `/api/local/audio/{song_id}` 严格校验路径位于已配置的本地音乐目录（`is_relative_to`）后再输出本地文件。
- **本地音乐目录扫描（`app/adapters/local_dir_adapter.py`）**：递归扫描标准音频文件，使用 `mutagen` 解析标题、歌手、专辑、年代、流派与时长，缺失标签时按网易云常见文件名格式 `歌手 - 歌名` 兜底，并将子目录名自动映射为风格标签。

---

### 3. 个人品味画像建模（`app/engine/profiler.py`）

全部计算基于纯 Python 标准库与 `math` 完成，结果持久化于 SQLite `user_profile` 表：

1. **基础行为权重**：遍历 `user_library`，对每首曲目计算基础贡献：

$$
\mathrm{base} = 1.0 + 0.6 \cdot \mathbb{I}(\mathrm{favorite}) + \min\bigl(2.5,\; 0.5\ln(1 + \mathrm{playCount})\bigr) + \min\bigl(0.5,\; 0.15 \cdot |\mathrm{playlists}|\bigr)
$$

2. **抑制头部垄断**：将基础分累加至歌手与风格标签（同时把自建歌单名称作为弱风格信号），再经 `math.log1p` 压缩并按峰值归一化到 $[0, 1]$，避免单曲循环极多的某个歌手吞没整体画像。
3. **实时反馈叠加修正**：
   - `like`：对应歌手权重 `+0.3`、标签权重 `+0.2`；
   - `dislike`：对应歌手权重 `-0.15`、标签权重 `-0.1`，并写入永久排除黑名单。
4. **年代与热度画像**：统计各年代占比（`decade_weights`），计算曲库热度的均值 $\mu$、标准差 $\sigma$ 与小众指数 `1 - mean / 100`，并选出 Top 10 种子歌曲与 Top 10 种子歌手用于抓取未收藏候选池。

---

### 4. 双轨推荐与网易云双向同步（`app/engine/recommender.py`, `app/adapters/`）

- **轨道 A：听过的歌（`recommend_collected`）**：
  - 过滤 `dislike` 黑名单及 `recent_recommend_hours`（默认 24 小时）内刚推过的歌曲；候选不足 `limit` 时，从冷却池中按「距离上次推荐时间最久」顺序回补。
  - 对历史播放次数做全局最大值对数归一化：$S_{\mathrm{play}} = \frac{\ln(1 + \mathrm{playCount})}{\ln(1 + \max(\mathrm{playCount}))}$，统一融合播放频次、歌手/标签偏好与时间唤醒分：`0.35 * S_play + 0.25 * W_artist + 0.15 * W_tag + 0.25 * min(1, days / 730)`。
- **轨道 B：发现新歌（`recommend_discovery`）**：
  1. **严格硬过滤与跨版本去重**：排除已收藏与已拉黑的 `song_id`；通过 `app/utils.py` 中的 `dedupe_key` 正则剥离中英文括号内容及 `Live / Remix / 伴奏 / 翻唱 / Remastered` 等后缀，对「标准化歌名 + 排序歌手名」去重。
  2. **四维内容相似度与可控探索**：
     - 歌手匹配 $S_{\mathrm{artist}}$、Top-K 标签余弦相似度 $S_{\mathrm{tag}}$、年代分段衰减匹配 $S_{\mathrm{decade}}$（同年代 `1.0` / 相邻年代 `0.6` / 其余 `0.2`）与热度高斯匹配 $S_{\mathrm{pop}} = \exp\bigl(-\frac{(pop-\mu)^2}{2\sigma^2}\bigr)$；
     - 内容分加权：`base = 0.35 * S_artist + 0.35 * S_tag + 0.15 * S_decade + 0.15 * S_pop`，再按探索度混合：

$$
\mathrm{score} = (1 - r_{\mathrm{explore}}) \cdot \mathrm{base} + r_{\mathrm{explore}} \cdot \epsilon,\quad \epsilon \sim U(0, 1)
$$

  3. **短期降权与多样性重排**：近 6 小时内出现过的发现曲目（`recent_discovery`）对其最终得分乘以 `0.2` 软后置，并通过 `_diversify` 限制单批中同一歌手最多出现 `max_per_artist` 首（默认 2 首）。
- **喜欢 / 不喜欢双向同步**：Cookie 登录态下，`like`/`unlike` 通过 `weapi` 调用 `/weapi/song/like`，`dislike` 调用 `/weapi/v1/radio/trash/add`；UID 只读或离线时自动降级为仅本地生效。

---

## 目录结构

```text
ncm-recommender/
├── NcmRadio.pyw               # Windows 桌面端无控制台启动入口
├── radio.bat                  # 桌面端命令行/快捷启动脚本
├── run.py                     # 可选：独立 FastAPI Web 服务入口
├── config.yaml                # 默认配置（端口、数据源模式、推荐权重）
├── requirements.txt           # Python 依赖
├── desktop/                   # 桌面端外壳层
│   ├── app.py                 # 主控逻辑、Bridge JS API、定时后台同步
│   ├── paths.py               # %APPDATA%/NcmRadio 路径管理与旧数据迁移
│   ├── server.py              # 同进程内嵌 Uvicorn 服务
│   ├── single_instance.py     # 命名管道单实例 IPC
│   ├── tray.py                # pystray 系统托盘菜单
│   ├── winutil.py             # ctypes Win32 API（JobObject / 全局热键 / 注册表）
│   ├── ncm_api.py             # 可选：外部 NeteaseCloudMusicApi 进程托管（http 模式）
│   └── icon.py                # PIL 动态生成应用图标与 .ico
├── app/                       # FastAPI 核心后端与推荐引擎
│   ├── main.py                # 应用工厂与静态页面挂载
│   ├── config.py              # 多级配置合并（默认值 + config.yaml + user_config.yaml + 环境变量）
│   ├── db.py                  # SQLite WAL 访问层（songs / user_library / user_feedback / user_profile）
│   ├── models.py              # Pydantic 请求与响应模型
│   ├── dpapi.py               # Windows DPAPI 加解密
│   ├── utils.py               # 歌名归一化、去重键与时间计算
│   ├── mock_data.py           # 离线模拟曲库生成器
│   ├── api/routes.py          # REST API、音频流 Range 代理与封面缓存
│   ├── adapters/
│   │   ├── base.py            # 数据源抽象与 orpheus:// 链接生成
│   │   ├── ncm_client.py      # 纯 Python weapi / eapi 网易云客户端
│   │   ├── ncm_adapter.py     # 网易云同步、候选抓取与音频直链缓存
│   │   └── local_dir_adapter.py # 本地音频目录扫描器
│   └── engine/
│       ├── profiler.py        # 个人听歌品味画像建模
│       ├── recommender.py     # 双轨推荐打分与多样性重排
│       └── explainer.py       # 中文推荐理由生成器
├── frontend/                  # React + Vite + Tailwind + Framer Motion 极简 UI 源码
├── static/
│   ├── dist/                  # Vite 编译输出（由桌面端 /mini 加载）
│   ├── index.html             # 独立 Web 完整面板（可选 python run.py）
│   └── favicon.svg
├── packaging/                 # PyInstaller 规格与 Inno Setup 安装脚本
└── tests/                     # pytest 单元测试与端到端测试
```

---

## 常用配置项（`config.yaml`）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `data_source.mode` | `ncm` | `ncm`（网易云账号）/ `local_dir`（本地目录）/ `mock`（模拟数据） |
| `data_source.ncm_transport` | `direct` | `direct`（纯 Python 直连）/ `http`（外部 NeteaseCloudMusicApi） |
| `data_source.min_interval` / `max_interval` | `0.3` / `0.8` | 请求随机延迟区间（秒），同步与抓取候选时防风控 |
| `recommend.max_per_artist` | `2` | 单批推荐中同一歌手最多出现曲目数 |
| `recommend.rediscover_min_age_days` | `60` | 判定为「遗忘老歌」的最少收藏天数 |
| `recommend.recent_recommend_hours` | `24` | 收藏曲目短期防重窗口（小时） |
| `recommend.explore_rate` | `0.2` | 发现新歌默认探索度（`0.0` 保守 ↔ `1.0` 随机探索） |
| `recommend.weights` | `0.35 / 0.35 / 0.15 / 0.15` | 未收藏发现的 `artist / tag / decade / popularity` 内容相似度权重 |

环境变量可覆盖配置：`NCM_DATA_DIR`、`NCM_CONFIG`、`NCM_MODE`、`NCM_DB_PATH`、`NCM_PORT`、`NCM_NCM_API`。

---

## 测试

```bash
cd ncm-recommender
python -m pytest
```

涵盖个人画像构建与反馈修正、双轨推荐硬过滤与去重、本地目录扫描、纯 Python `weapi/eapi` 加密与 DPAPI 会话持久化、桌面端单实例转发与 Win32 工具测试。

---

## 免责声明

仅供个人本地学习与日常听歌使用，请遵守网易云音乐用户协议，避免高频请求或传播抓取得来的数据。
