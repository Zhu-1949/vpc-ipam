<div align="center">

<img src="docs/logo.svg" alt="vpc-ipam" width="100%">

# vpc-ipam

**几十上百个 VPC 之间谁连谁、各自用哪段地址——谁来保证这些网段永远不撞、这些连接真的画得出来。**

一个 Python 文件 + 一个 HTML 文件，零依赖、零构建、零数据库服务。

[![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)](./app.py)
[![License](https://img.shields.io/badge/license-MIT-blue)](./LICENSE)
[![Storage](https://img.shields.io/badge/storage-SQLite%20single--file-003B57?logo=sqlite&logoColor=white)](./app.py)
[![Checks](https://img.shields.io/badge/health_checks-35-orange)](#体检项这是这个系统真正的价值)
[![Version](https://img.shields.io/badge/version-v1.2.0-4a9eff)](./CHANGELOG.md)

[下载即用](#下载即用) · [它解决什么问题](#它解决什么问题) · [截图](#截图) · [体检项](#体检项这是这个系统真正的价值) · [HTTP 接口](#http-接口) · [和 NetBox 有什么不同](#和-netbox-有什么不同)

</div>

---

## 它解决什么问题

云上的 VPC 会一直长。三年后你会面对一个没人能完整回答的问题：**现在到底有多少个 VPC、各自用了哪段地址、谁和谁通、那条专线还在不在用。**

Excel 撑不住（改一格没人知道影响谁），纯画图工具撑不住（图会腐烂成装饰品），云控制台撑不住（它只看得见自己那一家）。你真正需要的是三件事：

1. **一个能算的东西**——不是画布，是能在你改完之后立刻告诉你「这两个子网撞了」「这条路由的下一跳已经删了」的校验器；
2. **一个不腐烂的图**——拓扑从数据生成，而不是人手画的，所以数据对了图就一定对；
3. **一个人能看懂的边界**——它管地址和互联，不管配置下发、不管设备发现、不管防火墙策略。

vpc-ipam 就是这三件事的最小实现：**地址空间 + 互联关系 + 静态路由的一致性台账**，配 35 项实时体检和一张从数据自动生成的拓扑图。

> 它**不强制任何拓扑形状**。你可以用一个安全 VPC 当 hub 把所有 VPC 挂上去，也可以让它们两两直连摆成一张网，还可以两种混着来。系统只负责：网段别撞、连接别登记重复、别登记根本建不起来的连接。

---

## 截图

**互联拓扑** —— VPC 是可增长的区域，内部按子网分框，设备是框里的图标；连线两端各有一个「路由 N」小标，点开就是这一侧的真实路由表。

![互联拓扑](docs/screenshots/topology.png)

| | |
|---|---|
| ![总览](docs/screenshots/overview.png)<br>**总览** —— 资源池分布与待处理问题 | ![体检](docs/screenshots/health.png)<br>**体检** —— 35 项约束实时重算，每条都写清为什么 |
| ![VPC 列表](docs/screenshots/vpc-list.png)<br>**VPC 列表** —— 主网段 / 扩展网段 / 角色 / 路由域 | ![静态路由](docs/screenshots/routes.png)<br>**静态路由** —— 目的网段 + 下一跳，全部人工登记 |

---

## 下载即用

不想装 Python？直接下打包好的版本，双击就能用。

| 你的电脑 | 下载 |
|---|---|
| Windows 10 / 11 | [vpc-ipam-windows-x64.exe](https://github.com/Zhu-1949/vpc-ipam/releases/latest/download/vpc-ipam-windows-x64.exe) |
| Mac（Apple 芯片 M1/M2/M3/M4） | [vpc-ipam-macos-arm64.zip](https://github.com/Zhu-1949/vpc-ipam/releases/latest/download/vpc-ipam-macos-arm64.zip) |
| Mac（Intel 芯片） | [vpc-ipam-macos-x64.zip](https://github.com/Zhu-1949/vpc-ipam/releases/latest/download/vpc-ipam-macos-x64.zip) |

> 不确定 Mac 是哪种芯片？左上角苹果菜单 → 关于本机，看「芯片」那一行。

**三步开始用**

1. 下载对应文件（Mac 解压得到 `vpc-ipam.app`）
2. 双击。两个系统都会拦一次，因为没买代码签名证书：
   - Windows：「更多信息」→「仍要运行」
   - macOS：**右键点图标 → 打开 → 再点「打开」**（直接双击会被拦）
3. 浏览器自动打开台账页面。首次启动时创建空库，不预填演示数据。

macOS 如果右键打开仍被拦，终端执行一次即可：

```bash
xattr -dr com.apple.quarantine /Applications/vpc-ipam.app
```

数据存在用户目录，升级版本覆盖程序不会丢：

| 系统 | 数据库位置 |
|---|---|
| Windows | `%APPDATA%\vpc-ipam\vpc_ipam.db` |
| macOS | `~/Library/Application Support/vpc-ipam/vpc_ipam.db` |

想换位置就设环境变量 `VPC_IPAM_HOME`。**备份就是复制这一个文件。**

---

## 从源码运行

```bash
git clone https://github.com/Zhu-1949/vpc-ipam.git
cd vpc-ipam
python3 app.py --port 8848
```

打开 <http://127.0.0.1:8848>。首次启动会创建空库；再次启动沿用已有数据。

想先看效果，可用 `--reset` 创建演示库。**如果指定的数据库已存在，程序会先将它改名备份，再新建演示库。** 建议用独立的数据库路径试用：

```bash
VPC_IPAM_DB=demo.db python3 app.py --port 8848 --reset
```

| 参数 | 说明 |
|---|---|
| `--port 8848` | 监听端口，默认 8848；被占用会自动往后顺延 |
| `--host 127.0.0.1` | 监听地址。要让同事访问就改成 `0.0.0.0` |
| `--reset` | 重灌演示数据。**不会直接删库**：先把现有库改名备份成 `vpc_ipam.db.bak-YYYYmmdd-HHMMSS` 再建新库，误加这个参数也能从备份捞回来 |
| `--no-browser` | 不自动开浏览器（默认只有打包版会自动开） |

源码模式下数据库是当前目录下的 `vpc_ipam.db`（SQLite）。想换路径：

```bash
VPC_IPAM_DB=/data/vpc-ipam.db python3 app.py
```

### 环境要求

| 项 | 要求 |
|---|---|
| Python | 3.8+（只用标准库：`sqlite3` / `http.server` / `ipaddress` / `csv` / `json`） |
| 浏览器 | 任意现代浏览器（单文件 SPA，无构建步骤） |
| 数据库 | 无。SQLite 单文件，首次启动自动建表 |
| 依赖 | **0**。不需要 `pip install`，不需要 Node，不需要 Docker |

---

## 功能

**地址规划**

- 资源池 → VPC → 子网 三级归属
- 主网段 + 扩展网段（云上附加 CIDR）
- 子网级重叠检测（唯一保留的地址冲突）
- 网段规范化：界面和 API 存网段时自动收成边界网段（`10.0.16.128/20` → `10.0.16.0/20`），CSV 导入进来的未对齐写法会被体检点名
- 一张分层规划参考表（`/8` → `/12` → `/16` → `/20`，见下面「推荐的分层规划」）——**它只在文档里，界面上没有这个页面**，系统不替你分配网段

**互联关系**

- 对等连接 / VPN / CN2-1124 / 云专网 / 自定义类型
- VPN / CN2-1124 / 云专网 必填 4 个 CE/PE 地址（A 端 CE、A 端 PE、B 端 CE、B 端 PE），保存后自动在「设备」台账建 4 台 `kind=router` 的 CE/PE 设备（不占子网、随 VPC 移动）
- 任意两端可连，**不要求一端是 hub**
- 重复登记、同 VPC 自连后端硬拦
- 跨路由域提示（NAT / VRF 隔离）

**静态路由**

- 目的网段 + 下一跳（互联或手填网关）
- **不自动生成**——只登记人真正配过的
- 环路 / 悬空下一跳 / 错误侧 检测
- 中转链断裂、非中转 VPC 转发检测
- 去回程不对称、前缀互相包含检测

**拓扑与排障**

- 力导向布局 + 位置级硬分离（不重叠）
- 无限画布、滚轮缩放、全屏、拖拽存档
- 设备图标（防火墙 / 路由器 / 交换机 / 服务器）
- 白天 / 夜间 / 跟随系统 三档主题（选择存 localStorage，默认跟随系统）
- 路径检查：从某 VPC 到某 IP 逐跳走通并高亮
- IP 查询：输入 IP 地址，查询它在台账中的归属。
- 拓扑导出：PNG / JPG 全图，或可编辑的 `.drawio` / `.vsdx` 简化图。
- 模板化批量导入导出（下载模板 → Excel 填 → `.xlsx` 直传 → 预览确认 → 写入，CSV 带 BOM 不乱码）

---
## 体检项（这是这个系统真正的价值）

打开「体检」页，或者看 `GET /api/data` 返回的 `issues` 数组。**每次读数据都重算一遍全部约束**，没有任何缓存，改完立刻能看到后果。

### 错误（必须修）

| Code | 含义 |
|---|---|
| `SUBNET_OVERLAP` | 不同 VPC 下的子网地址重叠。这是系统**唯一保留的地址重叠提示**：VPC 主网段/扩展网段可以自由重叠，但两个子网真的撞在一起时，路由汇总后必然冲突，必须拆子网、做 NAT/VRF，或让它们永不互通。 |
| `SUBNET_OUT_OF_VPC` | 子网不在其 VPC 的主网段或扩展网段内。通常是 VPC 缩容或子网填错。 |
| `BAD_CIDR` | 网段格式非法。 |
| `VPC_EXT_BAD` | VPC 扩展网段格式非法。 |
| `VPC_EXT_OVERLAP` | VPC 扩展网段与自己的主网段重叠；两段不能同时作为有效地址空间。 |
| `LINK_DANGLING` | 互联指向了已被删除的 VPC。 |
| `DEVICE_NO_VPC` | 设备挂在一个不存在的 VPC 上（通常是 VPC 已删）。 |
| `DEVICE_IP_BAD` | 设备管理 IP 格式非法。 |
| `DEVICE_DUP_IP` | 同一 VPC 内两台设备用了同一个 IP。 |
| `DEVICE_SUBNET_MISSING` | 设备指向的子网已被删除。 |
| `DEVICE_SUBNET_OTHER_VPC` | 设备挂的子网不属于它所在的 VPC。 |
| `DEVICE_IP_OUT_OF_SUBNET` | 管理 IP 不在所属子网网段内，这个地址实际不可达。 |
| `DEVICE_IP_OUT_OF_VPC` | 设备只挂了 VPC 没有子网，且 IP 不在该 VPC 网段内。 |
| `ROUTE_BAD_CIDR` | 路由目的网段格式非法。 |
| `ROUTE_NO_VPC` | 路由挂在一个已被删除的 VPC 上。 |
| `ROUTE_SELF` | 路由目的就是本 VPC 自己的网段。 |
| `ROUTE_DUP_DEST` | 同一 VPC 同一目的网段出现多条（正常保存被唯一约束挡住，这是历史脏数据兜底）。 |
| `ROUTE_NO_NEXT_HOP` | 路由既没选互联，也没填网关，等于没有下一跳。 |
| `ROUTE_DANGLING` | 下一跳互联已被删除。 |
| `ROUTE_WRONG_SIDE` | 下一跳选了一条根本不连这个 VPC 的互联。 |
| `ROUTE_LOOP` | 路由互相指向，形成环路。 |
| `TRANSIT_NO_ROUTE` | 中转 VPC 缺到目的网段的路由，中转链断了。 |

### 告警（该看但不用立刻停线）

| Code | 含义 |
|---|---|
| `MISALIGNED` | VPC 主网段/扩展网段没落在 CIDR 边界上（如 `10.0.16.128/20`），会导致无法汇总。只查 VPC 网段，不查子网；界面和 API 存的时候已自动规范化，所以通常只会在 CSV 导入的数据上看到。 |
| `NO_RES_POOL` | VPC 没有归属资源池，连部署在哪个机房都说不清。 |
| `LINK_CROSS_DOMAIN` | 一条互联的两端属于不同路由域。跨域直连通常需要 NAT/VRF；系统只提示域风险，不阻止登记。 |
| `VPC_ISOLATED` | VPC 一条互联都没有。 |
| `GROUP_NO_HUB` | 某个**互相连通的 VPC 组**里一个 hub 都没有。只有当你确实定义了中心 HUB 时才需要管；纯扁平组网不会报这一条。 |
| `NETWORK_FRAGMENTED` | 整个网络被切成多个互不相通的连通域。例如 A 连 B、C 连 D，但 A/B 与 C/D 之间没有任何路径。 |
| `DEVICE_NO_SUBNET` | 设备只挂了 VPC 没落到子网，无法判断它接在哪一段。 |
| `ROUTE_VIA_DOWN` | 路由的下一跳互联是停用状态，流量走不通。 |
| `ROUTE_VIA_NON_TRANSIT` | 路由要穿过一个没勾「允许作为中转」的 VPC。云上对等连接默认不转发第三方流量。 |
| `TRANSIT_PATH_DOWN` | 中转路径上有停用的互联。 |
| `ROUTE_STALE_DEST` | 路由目的网段不属于任何现有 VPC；对端改过网段时，这条路由可能变黑洞。 |
| `ROUTE_PREFIX_OVERLAP` | 同一 VPC 内两条启用路由的前缀互相包含（不完全相同），但下一跳不同。相同下一跳的包含关系不算冲突。 |
| `ROUTE_ASYMMETRIC` | 同一条互联的两端都配了路由，但 A→B 与 B→A 的下一跳不是同一条链路。去回程路径不一致，状态检测和排障都会变复杂。 |

> 早先版本有一条 `NO_PATH_TO_HUB`（spoke 没直连 hub 就报），已经删掉了。它会把合法的全互联 Mesh 组网误判成故障，而「必须经过中心」本来就是一种可以选择、不是必须遵守的架构。现在改成先算连通域，再在连通域内部判断有没有中心。

---

## 三条设计取舍

这三条决定了它和「又一个 IPAM 表格」的区别。

**1. 网段是人工登记出来的，不是自动扫描出来的。**

VPC 的网段由人按地址规划填写（或 CSV 导入），系统只校验冲突，不自动分配。这样不会出现「自动写入、写错了没人知道是谁写的」。

**2. 体检是实时算的，不是定时任务。**

每次读数据都重算一遍所有约束。没有缓存，所以你改完立刻能看到后果。

**3. 写错了能查到是什么时候进来的。**

所有写入都走 HTTP 接口，VPC 会记一个 `created_at` 时间戳（其它实体没有）。系统没有用户体系，所以它只能告诉你「这条是什么时候进来的」，不能告诉你「是谁改的」——要追人得靠反向代理的访问日志。这也是刻意不做「自动发现即自动写库」的原因：自动写库连时间戳都没有，出问题只能靠猜。

---

## 三条必须遵守的规则

**规则一：不同 VPC 的子网地址不能重叠；VPC 主网段/扩展网段可以自由重叠。**

VPC 的主网段和扩展网段只是「地址容器」：它规定子网能落在哪里、设备属于哪一段，本身不代表一段会被整体路由出去。所以两个 VPC 都写 `172.16.0.0/16` 并不可怕——只要实际使用的子网错开（比如 `172.16.50.0/24` 和 `172.16.52.0/24`），网络完全可以正常互通。

真正会冲突的是**子网级重叠**：两个不同 VPC 下出现同一个子网网段时，路由汇总后同一地址会有两条去路，流量被静默丢掉。

**规则二：VPC 网段按 `/20` 一格来规划。**（这条靠人守，系统不拦——你填 `/16` 或 `/24` 都能存进去。主机位写错也不会被拒：界面和 API 会静默规范化成边界网段，只有 CSV 导入进来的未对齐写法才会报 `MISALIGNED`）

`/20` = 4096 个地址，去掉 5 个保留地址，可用 4091 个。按 `/20` 一格规划，一个 `/16` 能装 16 个 VPC。如果某个 VPC 开成 `/16`，它就吃掉了整个 region 的位置——后面再想加 VPC 只能改网段，而改网段意味着重建 VPC。

**规则三：如果你用了 hub，它要单独预留 2–4 个连续 `/20` 的扩容空间。**

安全 VPC 会长出新的子网（新的安全域、新的 HA 心跳段、新的运维通道）。等它满了再扩，就只能从别的 VPC 手里抢。

### 推荐的分层规划

| 层级 | 块大小 | 示例 | 说明 |
|---|---|---|---|
| 企业私网 | `/8` | `10.0.0.0/8` | 所有云上私有地址的母空间 |
| 用途段 | `/12` | `10.0.0.0/12` | 云上生产主用 |
| | `/12` | `10.16.0.0/12` | 备份 / 扩容 |
| | `/11` | `10.32.0.0/11` | 预留 |
| | `/10` | `10.64.0.0/10` | 办公 / IDC |
| | `/12` | `172.16.0.0/12` | K8s Pod 网段 |
| | `/16` | `192.168.0.0/16` | 带外管理 |
| Region 段 | `/16` | `10.0.0.0/16` | 华东1（每 region 一个 /16） |
| | `/16` | `10.1.0.0/16` | 华东2 |
| VPC 段 | `/20` | `10.0.16.0/20` | 每 region 16 个 VPC |
| 子网 | `/24` | `10.0.16.0/24` | 每 VPC 16 个子网 |

```
VPC 块   = 2^n ≥ 预期 IP 峰值 × 2
Region 块 = VPC 块 × 该 region 最大 VPC 数，向上取 2 的幂
```

乘以 2 是因为要留一半给扩容。

---
## 日常怎么用

### 新业务要一个 VPC

1. 按地址规划选一个不与现有子网冲突的 `/20`，比如 `10.0.64.0/20`；系统不自动分配网段。
2. 回填工单，把这个网段写进 Terraform 的 `cidr_block`。
3. 建完后回到「VPC 列表」→「+ 新增 VPC」，把云上的 VPC ID 填进「云 ID」。首次使用请先创建资源池；要加新机房/资源池，点旁边的「＋新增」输入名称，保存后立刻选中。
4. 需要互通时，按下文手工登记互联。

### 手工建互联（直连或经 HUB 组网）

两个入口，效果一样：「互联与拓扑」→「+ 新增互联」，或「VPC 列表」某一行的「互连…」（A 端已预填）。

两个下拉框都显示「名称 + 网段」，hub 标 `[HUB]`。**任意两个 VPC 之间都能连，不要求其中一端是 hub。** 选完两端**立刻显示判定结果**，不用等保存：

| 提示 | 含义 |
|---|---|
| ✓ 可以建立连接 | 两端子网不重叠、路由域相同、也没有重复互联，可保存 |
| ✗ 两端不能是同一个 VPC | 改掉一端 |
| ⚠ 这两个 VPC 之间已经有互联了（名字） | 已存在，别重复登记 |
| ⚠ 两端子网地址重叠（A ↔ B）…这一对子网不能直连 | 同路由域下的重叠，红字警告。**仍可登记**；保存后体检报 `SUBNET_OVERLAP` |
| ⓘ 两端子网地址重叠（A ↔ B）；不同路由域「x」/「y」按 NAT/VRF 隔离… | 重叠且跨路由域，灰字提示。仍可登记，保存后体检报 `LINK_CROSS_DOMAIN` |
| ⓘ 不同路由域「x」/「y」，按 NAT/VRF 隔离处理… | 不重叠但跨域，灰字提示。仍可登记，保存后体检报 `LINK_CROSS_DOMAIN` |

同 VPC 和重复登记这两条**后端也拦**（`_link_guard`），前端提示只是提前告知；子网重叠和跨路由域**只在体检里报，不拦保存**。**VPC 主网段/扩展网段重叠不拦、不提示、不告警**：那只是地址容器。

选互联类型为 **VPN / CN2-1124 / 云专网** 时，弹窗会出现 4 个必填输入框：A 端 CE、A 端 PE、B 端 CE、B 端 PE（合法 IPv4 即可，可带 /掩码 如 192.0.2.250/30）。保存后系统自动在「设备」台账建 4 台 `kind=router` 的设备（名字 `CE-…` / `PE-…`，`devices.cepe` + `devices.link_id` 挂到这条互联，`subnet_id` 为空、不占子网），它们挂在各自 VPC 下并随 VPC 拖动；把互联类型改回对等连接时会自动删掉这 4 台。

### 静态路由：只手工登记，系统不规定条数

互联**只建立「可达关系」，不会自动往两端的路由表里写路由**。这是刻意的：云上 peering 是否传播路由、CEN 怎么发路由、有没有用 NVA，各家各账号都不一样，自动生成只会制造「看起来配好了、实际不通」的假象。

- 建完互联，系统**不写任何路由**，也**不规定每侧必须配几条**。拓扑图上每条连线两端各有一个「路由 N」小标，N 是这一侧经该互联启用的路由数，中性灰色，没有「配齐/未配齐」的判定。
- 下一跳可以不选互联、直接填网关（NVA、专线网关等），用于中转或默认路由。
- **中转/星型**：spoke 之间要经 hub 互通时，hub 还要有到对端网段的路由，并且 hub 必须勾上「允许作为中转」，否则报 `ROUTE_VIA_NON_TRANSIT`。
- 同一 VPC、同一目的网段只允许一条路由（唯一约束）。
- **删互联或删 VPC，挂在它下面的路由会自动删**（外键级联），不会留下指向空气的下一跳。

> 为什么不自动生成：自动生成的路由在改网段、换 NVA、拆互联时最容易变成「看起来还在、其实已经错了」的僵尸条目，而这类错误不会报错，只会静默黑洞。

### 拓扑图怎么摆

三层嵌套：VPC 是矩形区域，区域里按子网再分小框，设备是子网框里的图标；VPC 之间的连线才是互联关系。位置由力导向计算，**没有预设的中心或环形结构**，连到谁就画到谁。

| 操作 | 效果 |
|---|---|
| 拖动 VPC 区域 | 区域连同里面的子网框、设备一起移动，松手自动存坐标 |
| 右键 VPC / 设备名称 | 就地改名，`Enter` 保存、`Esc` 取消；重名后端拒绝 |
| 滚轮 | 以鼠标位置为中心缩放，30%–300% |
| 全屏 | 「⛶ 全屏」铺满窗口，`Esc` 退出 |
| 拖空白处 | 平移画布，距离不设限（无限画布） |
| 拖动设备 | 可拖进同 VPC 的其它子网，也可跨 VPC；归属跟着落点变，**IP 不会自动改** |
| 「重置布局」 | 清掉所有手工坐标，重新跑一遍力学布局 |

几个实现细节，用的时候会遇到：

- **松手保存的是整张图的坐标，不只是被拖的那个。** 因为布局算法会复用已有坐标当锚点，只存一个节点的话，其余节点下次会重新做一遍力学计算，摆好的相对位置就散了。
- **自动布局会做两轮修正。** 先跑力学仿真，再按几何重叠量做位置级硬分离（纯力场压不住重叠，斥力会被速度阻尼吃掉），最后按外接框等比放大铺满画布。
- **缩放只在「一个手工坐标都没有」时发生。** 只要你拖过任何节点，坐标就完全是你的。
- **坐标存在 `topo_pos` 表里**，跟着 VPC 一起删（`ON DELETE CASCADE`）。

用脚本改布局：

```bash
curl -s -X POST http://127.0.0.1:8848/api/topo/save \
  -H 'Content-Type: application/json' \
  -d '{"positions":[{"vpc_id":1,"x":300,"y":200},{"vpc_id":2,"x":700,"y":420}]}'

curl -s -X POST http://127.0.0.1:8848/api/topo/reset -d '{}'
```

### 导出拓扑图

在「互联与拓扑」页选择导出格式。导出配色跟随当前主题。

- **PNG / JPG**：浏览器用 Canvas 绘制完整拓扑，包括当前视口之外的部分。适合直接插入文档。
- **`.drawio` / `.vsdx`**：分别供 draw.io 和 Visio 继续编辑。两种格式都采用简化图形，细节与页面可能不同；需要保留画面细节时选 PNG。

### IP 查询与路径检查

想知道某个 IP 属于哪里，使用「IP 查询」，例如输入 `10.0.1.25`。脚本可向 `POST /api/ip` 提交 JSON 请求体 `{"q":"10.0.1.25"}`。想知道从指定 VPC 能否到达该地址，再做路径检查。

### 路径检查：从某个 VPC 去一个 IP / 网段

「互联与拓扑」页顶部有一条路径检查栏：填目标 IP 或网段，选发起方 VPC，点「检查」。它回答的是**「按现在登记的路由，这个 VPC 能不能到那个地址，路上经过谁」**，不是实时探测。

- **去程**：从发起方逐跳走。每一跳在当前 VPC 的 `status=active` 路由里选「最长前缀、且完整覆盖目标」的那一条（同前缀再按 `metric` 小的优先）。最多 16 跳，回到走过的 VPC 就判环路。
- **回程**：对发起方的**每一个实际地址段**（子网，没有子网时用 VPC 主/扩展网段）从目标 VPC 逐跳走回源 VPC。有一段没走通就判「部分回程」，并指出缺的是哪个网段、卡在哪一跳、为什么。
- **外部网关**：回程只配了手填网关、没走拓扑里的互联时判「回程待确认」，而不是直接算可达——拓扑里没有那条链路，验不了。
- **高亮**：去程链路青色 `#39d2ff` 加粗、回程链路绿色 `#3fb950` 虚线；同一条链路去回程都走时，青色加粗再叠一条绿色虚线。发起方 VPC 描青边、目标 VPC 描绿边。
- **只读**：不写数据库，也不发 ping/traceroute。它验证的是台账里的设计态路由。

结论（`verdict`）一共这些取值，接口和界面用的是同一套：

| verdict | 界面文案 | 含义 |
| --- | --- | --- |
| `reachable` | 可达 | 去程走通，回程也全部验证通过 |
| `local` | 本地直连 | 目标就在发起方 VPC 内，不需要路由 |
| `forward_only` | 去程可达 · 回程缺失 | 去程通，回程完全没走通 |
| `partial_return` | 部分回程 | 去程通，回程只验证了一部分源网段 |
| `return_external` | 回程待确认 | 回程靠手填网关，拓扑内无法验证 |
| `external` | 经外部网关 | 去程命中的路由只填了手填网关，下一跳不在拓扑里 |
| `unreachable` | 不可达 | 去程就断了（没路由 / 只有部分覆盖 / 环路 / 超 16 跳 / 下一跳互联不接本 VPC） |
| `unowned` | 目标未登记 | 目标地址不在任何 VPC 的子网里 |
| `no_subnet` | 无子网落点 | 目标落在某个 VPC 的主/扩展网段内，但那个 VPC 没有子网承载它 |

目标 IP 非法（如 `not-an-ip`）直接返回 HTTP 400 + `{"ok":false,"error":...}`，不算一种 verdict。

### 设备层

拓扑图里 **VPC 是一块可以长大的区域，不是一个小圆点**。左边托盘有五个图标：防火墙 / 路由器 / 交换机 / 服务器 / VPC 区域。

- **设备只挂在 VPC（可再指定子网）下，不是互联的端点。** 对等连接/VPN/CN2-1124/云专网永远建在两个 VPC 之间——云上就是这样，把设备画成连线端点看起来直观，但和真实资源对不上。
- **手工新增设备时，没有子网的 VPC 不能加设备**（前后端都拦）。先把子网建出来，这样每台设备都有明确的网段归属。
- **VPN / CN2-1124 / 云专网 互联的 CE/PE 地址会生成自动设备。** 保存互联时系统按 4 个地址建 4 台 `kind=router` 设备：`devices.cepe` 取 `a_ce` / `a_pe` / `b_ce` / `b_pe`，`devices.link_id` 指向这条互联，`subnet_id` 为空。它们不参加 `DEVICE_NO_SUBNET` / `DEVICE_IP_OUT_OF_VPC` 体检（CE/PE 地址允许在 VPC 网段之外），位置在所属 VPC 的「未指定子网」框里，随 VPC 一起移动。
- **一台设备只对应一个子网**（一对一）。要表达双归属/堆叠，就在同一 VPC 下建两台，或写进备注。
- 区域大小是**按内部子网和设备算出来的**：子网按 CIDR 排序铺成网格（1 个一列，2–4 个两列，更多三列），设备行数决定子网框高度。
- 设备位置存 `devices.dx/dy`，语义是**相对所属子网框中心的偏移**。

### 批量导入存量

VPC / 子网 / 设备三个页面都有「批量导入」，走的是**下载模板 → 用 Excel 填 → 上传预览 → 确认写入**四步：

1. **下载模板**：点「下载 CSV 模板」，拿到这个实体的模板（VPC / 子网 / 设备各一份，`GET /api/template?entity=vpc`）。模板里 `#` 开头的是说明行和示例行，示例不会入库。
2. **用 Excel 填**：填完直接存成 `.xlsx` 上传；另存为 `.csv` 或 `.txt` 也行。`.xls` 老格式不支持，会提示你另存。
3. **核对**：上传后系统只做**预演**（不写库），把解析出的文本填进下面的文本框，并告诉你「可写入 N 条，M 条同名会跳过，K 行有问题」。可以在这直接改，改完再点一次核对。
4. **写入**：点「开始导入」才真正落库。

不想下载模板也可以，把 CSV 直接粘进文本框——两个入口共用同一套解析。**导入是逐行校验的**：错的行走错误列表（带行号），对的照常写入，不会因为一行坏数据整批失败。

**首行是表头时按表头取值**，所以列的顺序随意、多出来的列会被忽略——这意味着「导出 CSV」出来的文件可以直接原样导回去。导出比模板多几列内部字段（`状态`、`允许中转`、`横向偏移` / `纵向偏移`），导入时按列名认，认不出的丢弃。表头在**前 5 行内**都能认出来，你在 Excel 顶上多写一行标题也不影响；表头被拖乱了顺序也认（只要还认得出「名称」或「VPC」列）。中英文表头都认，以前的英文 CSV 照样能导。完全没有表头时按固定列序取值，兼容手写的老格式。

```csv
名称,主网段,地域,租户,环境,角色,允许中转,云厂商,云上 VPC ID,备注,扩展网段,路由域
biz-e-prod,10.0.144.0/20,华东1,业务E,prod,spoke,0,aliyun,vpc-xxxx,新业务E生产,10.1.144.0/20,default
```

```csv
名称,类型,VPC,子网,IP,型号,状态,备注
fw-hub-01,firewall,sec-hub-01,untrust,10.0.0.10,PA-5220,active,互联网边界
```

- 「类型」取值：`firewall` / `router` / `switch` / `server`（也认 `防火墙`/`路由器`/`交换机`/`服务器`）。
- 「允许中转」填 `1` 表示允许作为中转（就是界面上那个「允许作为中转」勾选框）。
- **导入只增不改**：已存在就跳过（响应里的 `skipped`），不会覆盖你现有数据。查重键：VPC 看名字，子网看「VPC + 名字 + 网段」（同一 VPC 下允许同名甚至空名的多条子网），设备看「VPC + 名字」。想改就回界面上改，或走 `/api/save`。
- 子网名可以为空（真实台账里常见「这个 VPC 下只有一个没起名的 /24」），导出时留空列、导入时原样保留；设备名不能为空。
- 字段里带逗号时用双引号包起来（`"业务,A"`），导出时自动加引号。

导出和模板**都用中文表头**，导出带 UTF-8 BOM，Excel 打开中文不乱码。

---
## HTTP 接口

想接到 CI 或 Terraform 里，直接调接口。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/data` | 全量数据 + `issues` + `stats` |
| GET | `/api/export?what=<type>` | 导出 CSV（中文表头、带 BOM，导出的文件可直接导回），`type` 取 `vpcs` / `subnets` / `links` / `devices` / `routes` |
| POST | `/api/save` | `{"entity":"vpc","data":{...}}`，带 `id` 是改，不带是新增；`entity` 取 `vpc` / `subnet` / `res_pool` / `link` / `device` / `route` |
| POST | `/api/delete` | `{"entity":"vpc","id":7}` |
| GET | `/api/template?entity=<type>` | 下载该实体的导入模板（`type` 取 `vpc` / `subnet` / `device`），返回带说明行的 CSV |
| POST | `/api/import_file` | `{"entity":"vpc","filename":"x.xlsx","b64":"..."}`，解析 `.xlsx` / `.csv` / `.txt` 并**只预演**，返回 `preview` 与解析后的 `text`，不落库 |
| POST | `/api/import` | `{"entity":"vpc","text":"csv 内容"}`，返回 `inserted` / `skipped` / `errors`；带 `"dry_run":true` 时只预演不写入 |
| POST | `/api/ip` | `{"q":"10.0.1.25"}`，查询 IP 在台账中的归属 |
| POST | `/api/topo/save` | `{"positions":[{"vpc_id":1,"x":300,"y":200}]}`，整图坐标覆盖写 |
| POST | `/api/topo/reset` | 清空所有手工坐标 |
| POST | `/api/path` | `{"src_vpc_id":1,"target":"10.0.1.25"}`，只读路径检查 |
| POST | `/api/meta` | `{"key":"dev_subnet_coords","value":"1"}` |

> 建互联**不会自动生成路由**。`/api/save` 的 `entity=route` 是唯一写路由的入口。
>
> `entity=link` 的 data 在 `kind` 为 `vpn` / `cn2_1124` / `cloud_dedicated` 时，还要带 `a_ce` / `a_pe` / `b_ce` / `b_pe` 四个地址字段；保存后会自动建 4 台 CE/PE 设备。

### CI 里怎么用

在 Terraform apply 之前加一步：

```bash
curl -s http://ipam.internal:8848/api/data | python3 -c "
import json,sys
want = sys.argv[1]
d = json.load(sys.stdin)
if not [v for v in d['vpcs'] if v['cidr'] == want]:
    print('FAIL: ' + want + ' 不在台账里，先去申请'); sys.exit(1)
if d['stats']['errors']:
    print('FAIL: 台账有 ' + str(d['stats']['errors']) + ' 个冲突，先修'); sys.exit(1)
print('OK: ' + want)
" 10.0.64.0/20
```

这段会在两个地方拦住你：网段没申请过，或者台账当前有冲突。

---

## 和 NetBox 有什么不同

NetBox 是这个领域的事实标准，但它不是为「VPC 地址规划」设计的。两者解决的不是同一个问题：

| | vpc-ipam | NetBox / Nautobot | phpIPAM | 云控制台 |
|---|---|---|---|---|
| 部署 | 2 个文件 + `python3` | Django + PostgreSQL + Redis | PHP + MySQL | 无需部署 |
| 定位 | VPC 地址与互联的一致性台账 | 全量 DCIM / IPAM / 设备资产 | 纯 IP 地址管理 | 单云资源视图 |
| 拓扑图 | **从数据自动生成**，可拖拽存档 | 需插件（topology-views），以静态渲染为主 | 无 | 单云内可见 |
| VPC 互联建模 | 一等公民（对等/VPN/专线，带带宽与状态） | 需自建模型或插件 | 无 | 仅本云 |
| 静态路由校验 | **有**（15 项路由专项，含环路/中转链/去回程不对称） | 无内置 | 无 | 无 |
| 多 VPC 重叠语义 | 主网段可重叠、只管子网 | 全局唯一，冲突即拒 | 全局唯一 | 不适用 |
| 学习成本 | 读完本页即可 | 需要专职维护 | 低 | 最低 |

**什么时候该用它**：你要管的是「几十个 VPC 的地址规划和互通关系」，需要一个能进 CI、能被人读懂、不腐烂的台账。

**什么时候该用 NetBox**：你要管的是机房、机柜、设备、端口、线缆、电源，需要完整资产模型和多用户权限。

两者可以共存——把 vpc-ipam 当网络层的 SoT，NetBox 管设备层，采集器只报差异不自动写库，CI 里加 Batfish 做变更前验证。

---

## 它不做什么

说清楚边界，免得你期待错：

- **不发现设备、不扫网段。** 设备是手工登记（或 CSV 导入）的，它是设计态台账，不是扫描器。真实拓扑要靠 LLDP/SNMP 采集后对账。
- **不下发配置。** 不会去调阿里云 API 建 VPC。Terraform 该干嘛干嘛。
- **不自动生成路由。** 互联只代表「能连」，路由必须由人按实际转发路径添加。
- **不管防火墙策略。** 只管地址、互联和静态路由。安全域、ACL、NAT 规则要另外建模。
- **不做多用户和权限。** 单机、无认证。要多人用就放内网，前面加个反向代理做认证。
- **不做高可用、也不做自动备份。** SQLite 单文件，挂了就是挂了。数据全在一个文件里，请自己定期 `cp vpc_ipam.db vpc_ipam.db.$(date +%F)`（`--reset` 是唯一的自动备份点，见上文）。

---

## 数据模型

```
res_pools(id, name, notes)
  └─ 资源池/机房标签，name 唯一；删除时对应 VPC 置空并触发 NO_RES_POOL

vpcs(id, name, cidr, ext_cidr, routing_domain, region, tenant, env, role, transit,
     cloud, cloud_id, status, res_pool_id, notes, created_at)
  ├─ cidr 主网段 / ext_cidr 可选扩展网段：都是地址容器，子网必须落在其中一段内
  ├─ 不同 VPC 的两段可以自由重叠，不产生告警
  ├─ routing_domain 路由域标签，空串读作 default，仅用于 LINK_CROSS_DOMAIN 提示
  └─ res_pool_id → res_pools.id ON DELETE SET NULL

subnets(id, vpc_id, name, cidr, az, purpose, notes)
  └─ vpc_id → vpcs.id

links(id, name, kind, a_vpc_id, b_vpc_id, bandwidth, status, notes)
  └─ a_vpc_id / b_vpc_id → vpcs.id

routes(id, vpc_id, dest_cidr, link_id, next_hop, metric, status, notes)
  ├─ vpc_id → vpcs.id ON DELETE CASCADE
  ├─ link_id → links.id ON DELETE CASCADE（可空；空表示下一跳是手填网关）
  └─ UNIQUE(vpc_id, dest_cidr)

topo_pos(vpc_id, x, y)
  └─ vpc_id → vpcs.id ON DELETE CASCADE；存的是整张图所有 VPC 的坐标，
     每次拖动松手一次性整体提交（不是只存被拖的那个）

devices(id, name, kind, vpc_id, subnet_id, ip, model, status, notes, dx, dy, link_id, cepe)
  ├─ vpc_id → vpcs.id ON DELETE CASCADE
  ├─ subnet_id → subnets.id ON DELETE SET NULL
  ├─ link_id → links.id ON DELETE CASCADE（仅自动生成的 CE/PE 设备有；普通设备为空）
  ├─ cepe → ''（普通设备）/ a_ce / a_pe / b_ce / b_pe（自动生成的 CE/PE 设备）
  └─ dx, dy 相对所属子网框中心的偏移

meta(k, v)
  └─ 单行键值对，目前只有 dev_subnet_coords=1
```

`links.kind` 取值：`peering`（对等连接）/ `vpn` / `cn2_1124` / `cloud_dedicated`（云专网）/ `dedicated_line`（专线）/ `cen`（云企业网），也支持自定义文本（如 `SD-WAN`）。`links` 表没有单独的 CE/PE 字段：四个 CE/PE 地址存成 4 台 `devices`（见上 `devices.cepe` / `devices.link_id`），由互联保存时自动维护。资源池只有 `name` 和 `notes`，是平铺标签而不是树，所以没有 `kind` / `parent_id` 字段。

**写入约束**（后端强制，绕过界面直接打 API 也拦）：

1. 名字唯一：VPC 名、资源池名全局唯一，设备名在同一 VPC 内唯一。
2. 同一对 VPC 之间不得重复登记互联（`_link_guard()`），两端不能是同一个 VPC，互联类型必填。
3. 主网段必填且格式合法；扩展网段可选，填了必须格式合法且不与主网段重叠。
4. 子网必须归属一个存在的 VPC，网段格式合法；设备必须归属 VPC，且该 VPC 已有子网。
5. 同一 VPC、同一目的网段只允许一条路由；目的网段不能是本 VPC 自己的网段；选了下一跳互联时该互联必须真的连接这个 VPC；不选互联就必须填下一跳地址；`metric` 必须是整数。
6. 互联类型为 `vpn` / `cn2_1124` / `cloud_dedicated`（云专网）时，`a_ce` / `a_pe` / `b_ce` / `b_pe` 四个地址必填，且必须都是合法 IPv4，允许带 /掩码 写法（如 192.0.2.250/30）；不要求在 VPC 网段内。

**只体检、不拦写入的**（允许存进去，但在「体检」页报出来）：设备 IP 格式、设备 IP 是否落在所属子网/所属 VPC、路由环路、去回程不对称等。设计上是有意为之——台账要能记录「我知道这里有问题，正在修」的中间状态，而不是逼你先把数据填对才能保存。（自动生成的 CE/PE 设备跳过设备 IP 类体检。）

**既不拦也不查的**：设备的 `kind` 只影响拓扑图标，在界面或 API 里填 `firewall`/`router`/`switch`/`server` 之外的任意字符串都能存进去，界面上按默认图标画。（例外：**CSV 批量导入**会校验这个字段，只认这四个值，还接受「防火墙/路由器/交换机/服务器」四种中文写法，其余整行报错跳过。）

---

## 文件结构

```
vpc-ipam/
├── app.py                          # 后端，纯标准库
├── web/
│   └── index.html                  # 前端，单文件 SPA，无构建步骤
├── vpc-ipam.spec                   # PyInstaller 打包配置（mac 出 .app / win 出 .exe）
├── build/
│   └── icon/                       # 应用图标（.icns / .ico 由 icon-1024.png 生成）
├── scripts/
│   └── smoke_test.py               # 打包产物冒烟测试（CI 用，也可本地跑）
├── .github/
│   └── workflows/
│       └── build.yml               # 打 tag 自动构建三平台并发布 Release
├── docs/
│   ├── logo.svg
│   └── screenshots/
├── vpc_ipam.db                     # SQLite 数据（首次启动自动创建，不入库）
├── CHANGELOG.md                    # 版本变更记录
├── LICENSE
└── README.md
```

想改前端就改 `web/index.html`，刷新浏览器即可，没有编译。想改后端就改 `app.py`，重启进程。

### 自己打包

```bash
pip install pyinstaller==6.22.3
python -m PyInstaller vpc-ipam.spec --noconfirm --clean
```

- macOS → `dist/vpc-ipam.app`
- Windows → `dist/vpc-ipam.exe`

不用手工改 spec：它会按当前系统自动选图标和打包模式。要出正式版就打 tag 推上去，CI 会把三个包一起构建好挂到 Release 上。

---

## License

[MIT](LICENSE)
