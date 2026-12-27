# DOZO 工作台

通过 Simulation Computer 的 HTTPS 入口登录。**Simulation** 启动实验，**Run history** 保存运行记录，**Data & training** 管理数据、标注和模型，**Spatial** 读取已接入设备。首次安装、账户和网络见[部署指南](deployment-guide.zh-CN.md)。物理设备名称与绑定由本站设置，见[站点配置](configuration.zh-CN.md)。

## 术语

工作台界面、提示信息和本手册对同一事物只用一个名称。

| 名称 | 含义 |
| --- | --- |
| **Simulation Computer** | 承载工作台、账户、仿真和训练的 GPU 计算机。 |
| **Onboard Computer** | 工作站内运行相机和机械臂的计算机。 |
| **Scene editor** | 搭建、保存和运行场景的页面。 |
| **World transfer** | 把采集的工作站场景带入仿真、再回到实物试验的页面。 |
| **Import from Hugging Face** | **Integrations → Hugging Face imports** 中按固定版本下载模型或数据集的操作。 |
| **Simulation run** | 一次内置任务运行，列在 **Run history** 中。Scene editor 中的运行称为 **scene recording**（场景录制）。 |
| **Completed** | 运行正常结束。 |
| **Succeeded** | 评估或操作成功。 |
| **Training run** | **Data & training → Manage runs** 中产生检查点的一次训练。 |
| **Evaluation** | 对检查点运行一次评测，通过 **Run benchmark** 启动。 |
| **Job** | 仿真运行、场景录制、训练运行或评测中的任意一种。**Jobs** 列出最新的作业，机器接收的也是 job。 |
| **Device** | 相机、机械臂或传感器，在 **Hardware → Devices** 中登记。 |
| **Machine** | 运行 job 的计算机，列在 **Compute** 中。 |
| **Hardware status** | 所有机器和设备的状态，见 **Hardware → Status** 和侧栏摘要。 |
| **Assistant** | 科研助手，即 **Research assistant** 页面及其浮动窗口。 |

## 查找页面

在侧边栏或手机端的 **Menu** 中切换 **Simulation**、**Data & training**、**Evaluation**、**Research**、**Workcell** 和 **Platform** 各组的页面。以 **Simulation** 组为例，运行内置任务选 **Simulation**，搭建场景选 [Scene editor](/workbench/?studio=scene#simulation)，查看结果选 **Run history**。

手机底部提供 **Home** 和 **Jobs** 快捷入口。**Assistant** 和 **Status** 在功能可用且账户有权使用时显示。点 **Menu** 查看完整页面列表。桌面端从账户菜单打开 **Getting started**。原有书签仍指向原来的页面。

**Home** 的数据集、检查点和通知列表默认每 60 秒刷新一次，当 **Running work** 或 **Machines** 检测到作业运行时，每 30 秒刷新一次。如果布局中没有这两个组件，则保持 60 秒的间隔。通知铃铛发现新消息后也会更新通知列表。

默认配置下，收起的设备摘要每 15 秒刷新一次。打开状态面板或实时视图后默认每 2 秒刷新。多个视图共享最快的请求频率。在 **Monitoring** 展开设备可查看曲线。**Not reporting** 列出近期没有测量值的设备，有历史样本时还会显示最后采样时间。

点击顶栏的 **Search**，或在 macOS 上按 **⌘K**，在 Windows 和 Linux 上按 **Ctrl+K**。输入页面名或分组名的一部分，例如 `training metrics`、`scene editor`、`scene recordings`、`archive`、`OpenVLA`、`SimReady` 或 `devices`。页面结果排在最前，其后按名称或 ID 列出你可以打开的记录：检查点、训练运行、仿真运行、数据集、研究、场景、场景录制、设备、机器、竞技场模型、RSI 线路和适配器，管理员还能找到账户和工作区。搜索框留空时，**Recent** 最多显示五条最近打开的记录，并按当前账户和工作区重新核对可见性。每类记录最多显示五条，仿真运行只搜索最新的 500 条。搜索在打开时读取一次各个列表，之后新建的记录要下次打开搜索才会出现。如果某个列表读取失败，搜索会用一行文字说明哪些记录未能搜索，关闭后重新打开即可重试。选中记录会打开它所在的页面；页面没有直达链接时（例如设备）打开对应列表。用方向键选择，按回车打开，按 Esc 退出。结果取决于当前安装和工作区权限。在文本框之外按 **?** 可查看键盘快捷键。打开新页面后按一次 Tab，选择 **Skip to content** 即可跳过导航。

**Training** 概览在同一页显示运行卡片、评测结果和训练曲线。切换到 **Manage runs** 再返回时，已选的训练运行和对比会保留。在 **Annotation** 和 **Augmentation** 之间切换时，当前数据集版本也会保留。如需切换版本，可使用版本选择器，或返回 **Datasets**。

加入多个工作区时，桌面端可在顶栏切换工作区，手机端请打开 **Menu**。铃铛图标的名称包含未读数量，点击打开通知。账户头像打开一个菜单，包含 **Account & access**、**Settings**、**User guide**、**Getting started**，以及与它们分开的 **Sign out**。手机端这些入口位于 **Menu** 末尾。侧边栏底部显示机器和设备的硬件状态。科研助手在工作台内以独立窗口打开。

将鼠标移到图表上可查看数值。监控图表先显示指标名称，下方标明对应机器。CPU、GPU 和内存曲线在总览和分图中使用一致的颜色。在小图上单击或轻触可固定读数，按 Esc 取消固定。查看录制的片段时，可在信号时间轴上单击或拖动定位到某一帧。带交互图例的折线图可以通过图例切换曲线。

工作台会随窗口大小等比例调整文字、图标、控件和图表。还可以使用浏览器的缩放功能调整显示大小。手机端的 **Menu** 打开全部页面，**Research assistant** 中的对话气泡打开会话列表 **Conversations**。

在 **Home** 选择研究快捷入口可直接打开各模块。没有运行或排队的作业时，**Running work** 只显示一行说明，点 **Open Jobs** 可打开本工作区的作业列表。

**Jobs** 按从新到旧的顺序，最多显示当前工作区内 100 条匹配的仿真运行、场景录制、训练运行和评测。可输入名称、编号或发起人搜索，也可按类型、状态、机器筛选。有权查看对应计算记录时，列表还会显示机器、排队位置或执行进度，以及已知的耗时。缺少的数据以 **—** 表示。点击行可打开原始记录。默认情况下，有任务在运行时，训练和评测列表每 2.5 秒刷新，场景录制列表每 30 秒刷新。上述列表空闲时改为每 60 秒刷新。仿真历史每 30 秒刷新。可在 **Run history**、**Manage runs** 或 **Benchmarks** 查看更早的记录。失去工作区访问权限后列表会清空。

打开 **Evaluation → Compare checkpoints** 且未指定检查点时，DOZO 会优先选择使用同一已核验评测协议的两个检查点。手动选择和链接中指定的检查点优先。

## 第一次仿真

工作区编辑者可选 **Home → Build a scene**，或 **Getting started → Simulation → Scene editor**。在[场景编辑器](scene-studio.zh-CN.md)放入一台机械臂，点 **Save scene**。再点 **Set up a demonstration** 跳转到录制设置。确认仿真引擎、任务和机械臂后，点 **Run simulation** 才会提交仿真。

在 **Compute** 点 **Check recipe readiness** 可查看 Simulation Computer 能运行的训练配方和各自缺少的条件。**Data & training → Manage runs** 提供数据集准备、场景录制和基础模型设置入口。点 **OpenVLA setup guide** 可查看安装命令。从数值配方打开 **Datasets** 会选中对应的输入通道，选 **All channels** 可清除筛选。

**Simulation** 监视器显示内置示例的输出。即使 GPU 空闲，内置示例也需要先配置视觉模型。场景预览和脚本演示可使用已安装的仿真器，无需视觉模型。在 **Run history → Scene recordings** 查看它们的结果。完成的演示可为场景策略训练提供回合数据。要构建数值数据集，请在 **Datasets** 选择符合条件的仿真记录。

要停止当前内置仿真，请在 **Run monitor** 中选中它并点击 **Cancel**。工作区编辑者也可以在运行详情页取消。按钮会显示 **Cancelling…** 并禁用，直到状态变化。系统给原生进程最多 10 秒退出，再停止其余辅助进程。正常情况下请预留 15 秒释放资源。对于 Isaac 和工作单元运行，即使启动器异常退出，独立守护进程也会保留 GPU 和预览占用，直到 Docker 确认本次运行的容器已删除。如果 Docker 暂不可用，清理可能需要更长时间。**Cancelled** 保留日志和已生成的文件，不计分。运行超时则显示 **Failed** 并注明时限秒数。

### 对照黄方块抓取记录

下表列出[抓取配置](../configs/simulation/grasp.json)的默认值。回看历史结果时，请以该次保存的配置和仿真器修订为准。保持阶段持续完整的 1 秒，最低抬升达到 50 毫米，双侧夹爪同时接触的步数占比至少为 95%，并且全程不接触桌面，才算通过。控制器输入和计分窗口有差异，比较时请按协议分组。

| 证据 | 内置 MuJoCo | 内置 Isaac | 场景编辑器 |
| --- | --- | --- | --- |
| 选点 | 取选中像素所在黄色区域的中心。绿色通道值须大于 65，面积为 16 至 2,500 像素。 | 取选中黄色区域的中心，面积为 16 至 2,000 像素。没有单独的绿色通道下限。 | 视觉定位方法通过标定相机将选中像素投影到指定方块的顶面。 |
| 原生测量 | 500 Hz，读取物理求解器中的夹爪和桌面有效接触。 | 240 Hz，接触力须大于 0.001 牛。 | 按选定引擎的频率测量，使用末尾完整 1 秒的数据。测量窗口不完整时不作判定。 |
| 完成记录 | `result.json` 包含 `engine`、`seed`、`simulator_revision` 和顶层 `status`。 | `result.json` 包含 `engine`、`simulator_revision` 和 `status`。完成保持测量时另有 `native_control_steps`。 | `report.json` 分别记录 `engine` 和 `engine_version`。方法与对照运行记录 `target_id` 和 `metrics.task_success`。 |
| 选点失败 | 有可见目标却未选中时记录 `grasp_failed` 和 `target_missed`。空白帧算运行错误。 | 单次选点沿用同一规则。多轮策略可以重试。进入保持阶段前耗尽预算时，记录 `budget_censored` 和 `valid_for_success_rate=false`。 | 视觉定位方法记录决策和 `selected_center_m`。保持测量决定最终结果。 |
| 进度与回放 | 可用时提供含 JPEG 的 `mujoco-event.json`、`trajectory.jsonl`、`hold.jsonl` 和 `replay.mp4`。 | 可用时提供含 JPEG 的 `isaac-grasp-event.json`、同名轨迹与保持记录，以及 `replay.mp4`。 | 可用时提供 `progress.json`、`frame.jpg`、`trace.jsonl` 和 `replay.mp4`。 |

## 模型榜（Model arena）

登录后打开 **Evaluation → Model arena**。所有模型榜页面共用一个页头，包含四个视图：**Overview**、**Leaderboards**、**Compare** 和 **Sources**。单个模型的页面保留页头，并在下方显示返回总览的面包屑导航。**Refresh results** 重新读取已登记的来源，**Run in the lab** 打开最近测得的套件对应的实验室标签页，在其中选择检查点并点击 **Run benchmark**。**Compare** 最多比较四个公开模型。**Compare lab checkpoints** 打开 **Compare checkpoints**，用于比较自己的结果。[打开模型榜](/workbench/#arena)

默认榜单展示实验室关注的模型，包括已登记的基础模型、OpenVLA、本工作区已登记且 ID 匹配的算法适配器、已导入且与榜单匹配的模型、可见检查点的基础模型，以及它们的公开变体。勾选 **Full model list** 可查看完整榜单，选择按账号和工作区保存，也适用于榜单详情。官方排名始终保留发布者的名次和参评总数。研究网关每 30 秒索引本地评测，每天检查已登记的公开来源和通过网址导入的榜单，关闭浏览器后仍继续运行。

打开 RoboDojo 榜单，可同时查看汇总得分、成功率、维度及逐任务数据。用 **Task results for model** 切换参评模型。其他整理自论文的榜单展示来源已报告的子套件。本地评测展示运行报告中的逐任务指标及观测数量。导入榜单保留其他原始表列及其名称。

总览是一张矩阵：每行是一个基础模型，按发布机构分组；每列是一个 benchmark。列分为 **Official leaderboards**（发布方名次）、**From papers**（Arena 名次）、**Lab · ours** 和 **Imported** 几组。变体的成绩显示在基础模型的单元格中：例如 π0.5 的 RoboDojo 单元格来自 π0.5 的 RoboDojo 参赛条目，单元格左上角有圆点，悬停时显示变体名称。打开 **Variants as rows** 后，每个变体单独占一行。**Has a result** 隐藏所选列中没有成绩的行，**Publisher** 和 **Fits** 可进一步筛选。悬停单元格可查看数值、名次、协议和来源，点击则打开对应榜单或本地运行。勾选二至四个模型后，可在底部的 **Compare** 栏中比较。横线表示该模型在此协议下没有公开成绩。

**Color** 默认按列内高低着色，选择 **0–100** 则对有绝对刻度的单位使用统一色阶。选中 **Full model list** 时，表格底部列出尚未收录为模型的 RoboDojo 参赛条目，并给出建议对应关系（例如 RDT → RDT-1B）。**Hide entrant rows** 收起这些行，**Show as rows** 重新显示。

### 自定义首页列

点 **Columns**。默认显示 **RoboDojo Sim**、**RoboDojo Real**、**LIBERO** 和 **RoboCasa**。勾选基准即可加入；打开某个基准的 suites 开关，可以单独添加 LIBERO Long 等细分套件。拖动 **Shown** 下的标签，或选中标签后按左右方向键，可以在同组内调整顺序。点 **Save columns** 会按账号和当前工作区保存自己的视图；**Reset to lab default** 恢复工作区默认列。工作区编辑者可以切换到 **Lab default**，设置没有个人视图的成员看到的默认列。也可以添加工作区自己的评测列，在公开基准旁边按记录的单位显示本地检查点的成绩。

### 读懂分数和名次

**Publisher #28/60** 表示在发布方官方榜单的 60 个参评条目中排第 28 名。**Workspace** 按导入表格排名。**Lab** 在协议和指标一致的条件下，按每个检查点最近一次可比较的成绩排名。

**Arena** 按搜索和筛选前的成绩统计。**Overview** 默认合并变体，**Leaderboards** 将检查点单独计入。两者默认都纳入协议不同的成绩并标记 **≠**，可选 **Same protocol only** 只对已核验的参考协议成绩排名。**Compare** 按当前模型列表中已核验的参考协议成绩排名，并在所选检查点中逐项判断领先者。分组成绩来自变体时，卡片会链接到该检查点。[比较页面如何选择成绩](arena-ingestion.zh-CN.md#比较公开成绩)

斜纹单元格表示由第三方评测，虚线框表示本实验室的成绩，右上角的赭色三角表示数值尚未确认。每列标题下标有单位。RoboDojo 的官方策略排名依据综合得分，另有一列按百分比计算任务成功率。仿真和真机各有一组参评模型。例如，2026 年 11 月 18 日版的 Pi-05 在仿真中排 **28/60**（11.44 分，成功率 6.93%），在真机中排 **5/14**（22.90 分，成功率 12.80%）。[官方仿真榜](https://robodojo-benchmark.com/leaderboard?bench=sim) · [官方真机榜](https://robodojo-benchmark.com/leaderboard?bench=real)

同属 π0.5 的模型也会保留各自的训练条件。Hugging Face LeRobot 从 π0.5 LIBERO 检查点继续训练 6,000 步后报告 **97.50%**，OpenPI 发布的检查点报告 **96.85%**。Hugging Face 的社区 Space 还有自己的参榜模型名单。[LeRobot 评测说明](https://huggingface.co/docs/lerobot/en/libero#reproducing-published-results) · [OpenPI 结果](https://github.com/Physical-Intelligence/openpi/blob/2d70d966582e711128ad8358d8dbf23d2cc3d658/examples/libero/README.md#results) · [Hugging Face LIBERO 榜单](https://huggingface.co/spaces/HuggingFaceVLA/libero-vla-leaderboard)

可选的 **RoboDojo Agent (Sim)** 列采用官方独立的智能体赛道，只对符合该赛道协议的提交排名。官方还列出了未获名次的提交，可点击来源查看。[RoboDojo 智能体榜](https://robodojo-benchmark.com/leaderboard?bench=sim#agent)

### 导入榜单或论文

点 **Sources → Import a leaderboard or paper**，或在总览中点 **Import**。导入分四步：

1. **Source**：粘贴公开的 HTTPS 链接，可以是 arXiv 论文、论文 PDF、带表格的榜单网页、Hugging Face 榜单数据集或 Space，也可以是 CSV、JSON 导出。**Recognized as** 显示系统将如何读取该链接。已有文件时选 **Upload CSV, JSON or PDF**，并填写发布方网址。然后点 **Read source**。
2. **Read**：Simulation Computer 下载来源并列出读取结果。arXiv 链接会读取论文的 HTML 版本，保留表格标题、合并表头和分节行。arXiv PDF 链接或其他 PDF 用 PyMuPDF 读取，并显示所选表格在页面上的截图。选择包含成绩的表格；**Checked** 会列出成绩列中不是数字的单元格。
3. **Match**：核对模型列和成绩列，填写榜单名称、评测协议、指标、单位和排名方向。只有确认模型身份时才映射到 Arena 模型。系统会预先匹配名称完全一致的行，可以修改。未映射的行保留发布方原名。例如，OpenVLA-OFT 论文表 I 中 π0 的 LIBERO 平均成功率为 94.2%，OpenVLA 为 76.5%。
4. **Add**：点 **Add leaderboard** 后，当前工作区才会保存成绩和原始文件。在 **Columns** 中勾选该榜单即可加入总览。在榜单页面，**Download source snapshot** 下载保存的原始文件，**Refresh leaderboard** 重新读取在线来源（失败时保留上一次可用的成绩），**Remove leaderboard** 经确认后删除。查看者可以阅读榜单和选列；编辑者可以导入、刷新和删除。[打开导入页面](/workbench/?view=imports#arena)

### 核对单项成绩

点击成绩引用可查看发布方、原表中的模型名称、论文表格或模型卡章节、固定版本及文档 SHA-256。来源提供依据时，也会显示成功次数与实际评测回合数。例如，小米论文的 RoboCasa 成绩为 **74.5%**，公开检查点的复测成绩为 **2,400 回合中成功 1,781 次（74.21%）**。引用的其他模型和论文作者自己的模型可能采用不同的评测次数。[论文表 2](https://arxiv.org/html/2607.15330v2#S3.T2) · [公开检查点评测记录](https://huggingface.co/XiaomiRobotics/Xiaomi-Robotics-1-RoboCasa/blob/82b7c2210c1a39fca4a87e681cffbbed134ccde0/README.md#robocasa-evaluation)

### 查看模型规模与显存要求

打开模型详情可查看已公开的参数量、输入、支持的机械臂、许可证和权重链接。检查点清单列出版本、文件数、以十进制 GB 表示的文件大小，以及可核实的张量参数量。已接入 Foundation training 的模型还会列出固定版本的算法代码、训练资产、训练方式、最少 GPU 数和以 GiB 表示的显存门槛。可以先用硬件适配筛选缩小范围，再查看对应训练配置和可用 GPU。区分发布方给出的下界、平台估算和设备实测值。[基础模型训练指南](foundation-training.zh-CN.md)

### 运行实验室评测

1. 选择当前工作区和实验室评测套件。列表会显示当前账号有权访问且兼容的检查点。编辑者点 **Run benchmark**，选择检查点和 GPU，核对评测设置后提交。在运行页面查看进度、错误和保存的评测报告。
2. **LIBERO · held-out action prediction** 使用固定的留出示范帧，对照 OpenVLA 基础模型和适配模型的动作预测。**π0.5 · LIBERO held-out continuous actions** 需要兼容的 π0.5 LIBERO 检查点。该协议使用单独的一条轨迹，取第 0、141、283 帧，并固定噪声种子与去噪设置。平移 RMSE 采用控制器原生单位，越低表示预测动作越接近示范。这两种离线评测衡量动作预测质量。机器人任务成功率需要实际执行回合并由评测器判定。[OpenVLA 协议](../configs/evaluation/libero-heldout-actions.json) · [π0.5 协议](../configs/evaluation/pi05-libero-heldout-actions.json)
3. 点 **Run** 或 **Report** 查看检查点、指标、实测样本数或回合数。实验室榜单只在协议和指标一致时，对每个检查点最近一次可比较的运行排名。更早的尝试、失败、取消及证据不足的测量均保留可查。公开 benchmark 与工作区自己的评测分别展示。

### 刷新来源与审核变化

已登录的查看者可以读取公开成绩以及获准访问的实验室记录。编辑者点 **Refresh results** 或 **Sources → Pull all now** 可手动拉取所有登记来源、查看各来源进度或停止拉取。拉取完成后，**Pull N with problems** 只重新读取有变化或无法访问的来源，每行的重试按钮只读取该行的来源，其余来源保留上次的读取结果。配置了表格解析器的来源会重新提取成绩，其余来源核对模型版本、参数量等元数据。来源读取失败时，之前的有效成绩仍然保留。随部署提供的发布方快照已有可复核证据，符合参考协议即可进入排行。管理员可在 **Review** 单独确认快照、接受检测到的变化，或保留旧值。**Change log** 记录审核人和操作时间。

文档版本、内容摘要或评测回合数发生变化时，原来的可比条件需要重新核对。接受新成绩后，平台保存其证据并将其列在参考信息区。为这份文档重新登记参考协议后，它才进入正式排行。来源读取失败或表格不完整时，旧成绩保留，其他来源继续刷新。新接受的参数量会关联到固定版本的模型元数据。如果刷新成功且发布方已撤回该字段，系统会取消此前待审核的参数变更。

系列、徽标、来源、成绩及评测协议在 `configs/model_arena/registry.json`，表格定位规则与网络设置在 `configs/model_arena/extractors.json`。默认每次请求限时 12 秒，每份来源文档最多 4,000,000 字节。成功拉取成绩表后，Simulation Computer 将原始文档字节保存到 `var/dozo/arena/snapshots/<sha256>`，将当前测量、待审核变化和审核历史保存到 `var/dozo/arena/state.json`。关闭网页后仍可查看这些记录。

## 科研助手（Research assistant）

在 **Platform → Research assistant** 中比较榜单结果、查看运行记录或起草工作区文件。在输入框的模型选择器中选择模型，再按需设置模型支持的 **Effort** 和 **Context window**，每项选择立即保存。点 **Expand** 可在右侧面板中放大查看结果。在其他页面按 **⌘J** 或 **Ctrl+J** 可打开浮窗。[科研助手操作指南](research-assistant.zh-CN.md) · [打开助手](/workbench/#assistant)

## 管理实验

打开 **Run history → Scene recordings**，可跨场景查找场景录制。可以按场景名称、运行 ID 或状态搜索，并按仿真器或实验类型筛选。返回 **Run history** 时保留筛选条件和已选的归档分析标签页。**Open replay** 返回当时保存的场景版本和录像。存储记录已损坏的运行仍留在列表中，状态为 **Unreadable**，从备份恢复其 `job.json` 后可再次打开。**Checkpoints** 可查看保存的模型文件、大小、训练指标和关联的评测，使用标签、收藏和筛选查找模型。移入回收站后保留运行历史；符合条件的权重可从回收站单独确认后永久删除。账户菜单中的 **Settings** 会在当前页面上方打开弹窗，浏览器显示偏好和共享研究默认值都需要手动保存。[场景文件和在线模型库手册](scene-studio.zh-CN.md) · [研究配置](research-config.zh-CN.md)


在 **Spatial** 中，点数反映深度相机的数据。旁边的机械臂状态会显示仍在加载的 URDF 或 STL 文件名。网页会重试中断的下载，全部网格就绪后再显示两台机械臂。机器人网格由 Simulation Computer 提供，相机和遥测请求由 Simulation Computer 转发给 Onboard Computer。

工位持续记录相机健康状态。RGB 预览、深度预览、原始深度和点云分别在查看、标定或快照请求时生成，最后一次请求后约 8 秒停止生成相应产品。控制台重新打开图层时会唤醒它；定长诊断采集仍保留完整证据。Jetson 候选发布在采集代码变化时使用 C++17 编译器和 realsense2、opencv4 的 pkg-config 文件重新构建采集程序。

### 登记实验室硬件

使用平台管理员账号先在 **Hardware → Library** 添加型号，再打开 **Hardware → Devices**，点击 **Register device**，为每台设备分配独立 ID，选择型号，填写实验用途、接口和可选的序列号或资产编号，点击 **Register** 保存。支持离线登记。每一行都有 **Edit** 和 **Remove**，删除时只确认一次。删除型号前，应先移除或重新分配引用它的设备，删除后页面返回硬件库。

关联现有监控数据源后，页面会显示对应设备的实时状态。工作站最近一次 USB 扫描到的设备会出现在观测来源列表中。扫描读取 Onboard Computer 的 Linux USB 描述符，时间表示上一次观察到设备的时刻。USB 绑定包含物理端口，更换插口后需重新关联。尚未绑定的设备显示 **Registration only**。自定义型号用于资产登记，传感器采集、机械臂控制和场景几何分别需要兼容的驱动或模型文件。

Simulation Computer 将登记信息、版本及审计事件持久保存在账号数据库中。登记操作只更改资产目录。

## 页面加载与同步

打开页面会先显示布局和表头，数据到达后逐块填入。同步间隔内返回目录会复用当前工作区的快照，刷新浏览器可立即请求当前页面。服务暂时超时时会保留已读结果和打开的表单；确认权限变化或会话过期时会清除私有数据。空闲列表按配置的间隔同步，进行中的运行和设备遥测使用各自的实时更新频率。

### 保留编辑内容

在对话框内选中文字并拖到框外松开鼠标，对话框会保持打开。要关闭对话框，可点击 **Cancel**、按 **Escape** 或点击背景。如果保存时网关超时，服务器仍有可能已经接受更改，请先查看记录再重试。启动仿真时遇到超时，请先到 **Run history** 确认运行是否已经创建。

如果其他人先保存了同一条研究登记、设备或硬件库条目，编辑器会保留草稿并读取当前版本。展开当前记录，与表单里的内容比对，确认要保留的值后再次保存。新登记仍需使用未被占用的 ID。

在 **World transfer** 的同一实验内切换步骤时，已选的训练录制会保留。在 **Scene editor** 中保存场景新版本时，运行设置会保留。在 **Foundation models** 中，离开数值输入框时会检查新的参数。等最新检查结果就绪后再启动运行。

### 查看长榜单

在 **Model arena → Leaderboards** 中启用 **Full model list** 后，较长的公开榜单先显示 50 行。点击 **Show all** 查看其余行。搜索、筛选和排序始终作用于整张榜单。**Overview** 页头显示模型和基准数量、来源更新时间及需要核对的条目入口。将鼠标悬停在分数上或用键盘将焦点移到分数上，即可查看依据和名次。

### 查看测量数据和启动任务

点击 **Simulation → Show trends** 展开 Simulation Computer 的读数。用 **Show data table** 查看图中数值，可通过键盘浏览，按 Esc 关闭。在 **Run history** 中可切换 **Runs**、**Analysis** 和 **Trash**。停止输入 250 毫秒后才会发起搜索，读取新结果时仍显示上一次的记录。

**Datasets** 和 **Manage runs** 将次要操作收在 **More** 中。选择 **Training → New training run** 打开启动表单。操作不可用时，先查看旁边的原因。无法读取的记录会显示错误，并停用对应的操作。在 **Checkpoints** 中至少选中两条记录才能比较。未上报的存储大小显示为破折号，所有记录都缺失时会隐藏此列。

### 保存多个设置分区的修改

先查看分区开头的适用范围。**Save all changes** 会依次保存已修改的分区。如只需保存工作区的覆盖值或节点策略，可使用对应分区内的保存按钮。如果后面的分区保存失败，弹窗会列出已保存的分区。重试前请核对剩余草稿。如发生版本冲突，请先核对最新保存的值，再提交新的修改。
