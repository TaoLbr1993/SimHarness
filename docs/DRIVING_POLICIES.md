# 九种本地驾驶策略

[English](en/driving-policies.md) · [无界面运行](HEADLESS_RUN.md) · [Memory 与 Skill](AGENT_MEMORY_SKILL_DESIGN.md)

想看同一辆车遇到前车制动时会如何反应，可以先比较不同的跟车模型。九种规则策略和外部 Agent 读取相同的车辆局部观测，无需模型服务或 API 密钥。实验室另有引擎对照 `native` 和固定时段的匝道让行脚本 `yield_merge`。

## 按问题选择策略

| 问题 | 实验室策略 | Agent 封装类 | 在回放里看什么 |
|---|---|---|---|
| 追近速度如何改变期望净距？ | IDM 跟车 `idm` | `IdmDriver` | 车速、接近速度与动态期望净距 |
| 预留更长制动距离会损失多少行程？ | 防御驾驶 `defensive` | `DefensiveDriver` | 反应时间与两车制动距离之差 |
| 能否减少加速度突变？ | 平顺驾驶 `smooth` | `SmoothDriver` | 实际加速度曲线和全部指标中的加速度变化率 RMS |
| 前方第二辆车减速时能否提早反应？ | 预判跟车 `preview` | `PreviewDriver` | 首次预判减速时，触发判断的车辆和直接前车 |
| 低速排队时能否更早起步？ | 走停跟车 `queue` | `QueueDriver` | 低速跟队、跟随起步和驶出路口时刻 |
| 不依赖固定时间表能否留出汇入空间？ | 感知让行 `merge_assist` | `MergeAssistDriver` | 触发让行的侧前方车辆、临时目标速度与通过顺序 |

```bash
simharness lab --drivers balanced idm defensive smooth preview
simharness lab --scenario lab-merge --drivers yield_merge merge_assist balanced
simharness lab --scenario lab-signal --drivers balanced queue smooth
simharness run --config configs/headless.policy-fleet.yaml
```

前三条命令让各策略分别控制同一辆主车，自动加入引擎对照。最后一条使用[多车示例](../configs/headless.policy-fleet.yaml)，让六种策略在同一场匝道仿真里各控制一辆车。主车使用感知让行，第一辆匝道车留给引擎。用单车实验分析策略差异，用多车实验观察相互影响。

## 两种运行方式

在仓库根目录执行。以下命令使用项目 [SUMO 环境](GETTING_STARTED.md)。

```bash
uv run simharness run --config configs/headless.rules.yaml
uv run simharness lab --agent-config configs/headless.rules.yaml
```

第一条命令在弯道场景中用 `BalancedDriver` 控制 `ego`，其他车由引擎驾驶。它运行 160 步，第一步用来获取初始观测。打开 `artifacts/headless/<运行 ID>/steps.jsonl`，每行能看到本步提交的 `request.actions` 和推进后的 `response.observations`。

第二条命令按 [实验室配置](../configs/lab.yaml) 重复运行同一场景。默认前 3 秒由引擎驾驶，在第 5 至 9 秒间请求前车降到 3 m/s。打开终端打印的 `report.html`，对比最小净距、峰值制动和行驶距离。示例中的 `agent` 与 `balanced` 使用同一策略，适合核对接入前后的逐帧速度。安装 HighwayEnv 后，可加 `--engine highway` 重跑。

## 三种基础风格

在 [示例 YAML](../configs/headless.rules.yaml) 中，保留 `trafficverse.agent_harness.models.rules:` 前缀，替换末尾的类名即可。

| 策略 | 封装类 | 巡航目标占限速 | 期望时距 | 停车净距 | 最大加速 | 常规减速度上限 |
|---|---|---:|---:|---:|---:|---:|
| 舒适节能 `eco` | `EcoDriver` | 82% | 2.10 s | 3.5 m | 1.1 m/s² | 2.4 m/s² |
| 城市跟驰 `balanced` | `BalancedDriver` | 93% | 1.55 s | 2.5 m | 1.9 m/s² | 2.9 m/s² |
| 快速通行 `swift` | `SwiftDriver` | 100% | 1.15 s | 2.0 m | 2.8 m/s² | 3.4 m/s² |

期望净距等于停车净距加上本车速度乘以期望时距。例如车速为 10 m/s 时，三种策略分别期望保持 24.5、18 和 13.5 米。舒适节能策略通过较低的巡航目标和较缓的加速体现驾驶偏好。系统没有用这些参数估算实际能耗。

这三种风格都选择观测半径内同车道最近的前车，读取保险杠净距、相对速度和前车加速度。它结合目标车速和跟车需求，取两者中较小的加速度。所有策略都保留紧急制动规则。接近前车时，为相对运动预留一秒的距离。如果常规减速不足以消除速度差，制动请求可以增至 6 m/s²。实际响应取决于引擎、车型和场景。

## 另六种策略如何判断

- **IDM 跟车**以车道限速为自由流目标，使用四次方车速项和平方间距项。基础时距 1.5 s、停车净距 2 m、最大加速度 1.6 m/s²、舒适减速度 2 m/s²。追近前车时会增大动态期望净距。
- **防御驾驶**预留 1.75 s 反应时间和 3 m 停车净距，按主车 3 m/s²、前车 4.5 m/s² 的减速度估计停车距离。主车刹停距离更长时，把差额加到期望净距中。
- **平顺驾驶**用上一帧实际加速度和物理步长约束本步请求。常规加速变化率为 1.2 m/s³，涉及制动时为 2.4 m/s³。紧急制动、零限速、避免反向运动及引擎约束优先，实际变化率可能更高。
- **预判跟车**检查同车道内最近的两辆前车，按已测得的制动推算 1.25 s 后的车速。观察到一辆时只使用这一辆。没有观测到制动时使用均衡跟车。
- **走停跟车**在前车速度不超过 5 m/s 且净距不超过 20 m 时缩短低速时距，并利用前车加速度调整起步。前车停稳且间距很小时主车保持静止。
- **感知让行**把侧前方车辆的运动投影到主车的局部坐标系。若按当前速度和航向估计，车辆会在未来 5 s 内靠近主车前方的行驶路径，则平滑调低目标速度。它不读取地图中的车辆名、信号相位或未来路线。弯路、交叉口和突然换道会影响这种短时估计。

## 读懂决策

在 Python 中调用 `trafficverse.controllers.driving_policies.decide("eco", observation)`，返回的 `DrivingDecision` 包含 `command` 和稳定的 `reason`。启用 Agent 决策跟踪时，规则封装类也会按车写入这些解释。

| 值 | 含义 |
|---|---|
| `accelerate` | 加速接近巡航目标 |
| `cruise` | 已接近目标，维持速度 |
| `speed_limit` | 车速高于巡航目标，向目标减速 |
| `follow` | 根据前车运动调整间距 |
| `idm_follow`、`stopping_distance` | 使用动态跟车净距、预留制动距离 |
| `jerk_limit`、`anticipate` | 限制加速度变化、响应前方制动 |
| `queue_follow`、`queue_start` | 低速跟队、响应前车起步 |
| `make_space` | 为侧前方汇入车辆临时调整目标速度 |
| `brake` | 前车过近、快速逼近或需要较强制动 |
| `stop` | 已经停下，保持静止 |
| `yield_engine` | 缺少可靠观测，本步交由引擎控制 |

`target_speed_mps` 是巡航目标。`leader_id`、`gap_m`、`desired_gap_m` 和 `closing_speed_mps` 分别表示前车、实际净距、期望净距和接近速度。接近速度为正表示两车距离正在缩小。未观察到前车时，前车相关字段为空。限速为零时请求停车，限速缺失或同车道前车位置、净距无法确定时返回空指令。

策略只请求纵向加速度，保留引擎安全设置。`influence_id` 标记触发预判或汇入判断的车辆，它可以和同车道直接前车 `leader_id` 不同。策略只使用局部快照，不读取信号灯相位。半径之外的车辆和跨路段的同路线前车不会作为直接跟车对象。请通过场景里的实际轨迹核对驾驶表现。

## 将自己的 Agent 加入对照

`run` 可使用多个互不重叠的控制组。每组的 `decision_interval_ms: 0` 表示逐帧决策。在 50 ms 步长下设置为 150 时，每三帧决策一次，中间两帧由引擎驾驶。

`lab --agent-config` 接受一份恰好含一个绑定的有效无界面配置。实验室将该绑定分配给 `ego`，采用实验室的场景、观测半径 `radius_m` 和周期 `decision_ms`。它保留配置中的 `wrapper`、`model`、`memory`、`skills` 和技能目录。只有支持上下文的模型会读取 Memory 与 Skill。九种规则策略直接使用当前观测。

模型出错、重复提交动作、控制其他车辆或返回非有限数值时，本步交还引擎。开启记忆后，下一次决策可以读到本次请求和下一帧的车辆状态。命令行会加载配置指定的 Python 类，请只使用可信配置。换成外部模型后，每次到期决策都可能产生服务调用费用。
