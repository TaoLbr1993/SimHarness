# 用历史观测评测新策略

[English](en/shadow-evaluation.md) · [规则策略](DRIVING_POLICIES.md) · [无界面运行](HEADLESS_RUN.md)

想知道新策略在哪些时刻会更早请求减速，可以把同一批历史观测交给它。影子评测只读取本地轨迹，逐车对比历史请求和新建议。它不会启动仿真、提交动作或改动原始记录。

**影子建议未执行。** 原始请求也可能被引擎拒绝。报告中的差值描述两套指令的差异。要比较实际速度、碰撞、时距或通行效率，需要让两套策略分别控制车辆并运行仿真。

## 用本地规则试一次

在仓库根目录执行下列命令。已有 `steps.jsonl` 可以跳过第一步。只有生成轨迹这一步需要仿真引擎。

```bash
uv run simharness run --config configs/headless.rules.yaml
```

把终端打印的 `steps_file` 路径填入下面的 `--trace`。示例用 [舒适节能策略](../configs/shadow.eco.yaml) 评测 [城市跟驰策略](../configs/headless.rules.yaml) 控制过的 `ego`，无需 API 密钥。

```bash
uv run simharness shadow --trace "artifacts/headless/<运行 ID>/steps.jsonl" --agent-config configs/shadow.eco.yaml --vehicle ego
```

打开终端打印的 `report.html`。先看影子覆盖率与回退次数，再从图上的峰值找到对应帧。例如历史请求为 +0.4 m/s²，影子建议为 −0.6 m/s²，图中差值为 −1.0 m/s²。换回 `--agent-config configs/headless.rules.yaml` 可以核对原策略能否复现这批指令。

## 从策略实验室的接管时刻开始评测

[默认实验](../configs/lab.yaml) 运行 20 秒，每步 50 毫秒。前 3 秒由 SUMO 驾驶，从 `branch_ms: 3000` 起，均衡驾驶策略接管 `ego`。要检查这段接管期间的指令能否复现，先录制各策略的局部观测。

```bash
uv run simharness lab --config configs/lab.yaml --record-steps
```

用终端输出的 `steps.balanced` 路径替换下面的示例路径。两次评测读取同一个文件，第二次从接管时刻开始。

```bash
uv run simharness shadow --trace "artifacts/lab/<报告 ID>/steps/balanced.jsonl" --agent-config configs/headless.rules.yaml --vehicle ego
uv run simharness shadow --trace "artifacts/lab/<报告 ID>/steps/balanced.jsonl" --agent-config configs/headless.rules.yaml --vehicle ego --from-ms 3000
```

| 评测范围 | 配对后参与比较的帧 | 指令相同 | 只有影子建议 |
|---|---:|---:|---:|
| 完整轨迹 | 399 | 340 | 59 |
| 从 3000 ms 开始，含该时刻 | 340 | 340 | 0 |

这条轨迹的第一个可配对输入在 50 ms。50 至 2950 ms 的 59 帧由 SUMO 驾驶，历史记录中没有给 `ego` 的外部指令。若修改实验接管时间，请把 `--from-ms` 同步改为该次实验的 `branch_ms`。从起点开始，原策略偶尔没有下发指令的帧仍会参与比较。

## 选择车辆与控制成本

| 参数 | 行为 |
|---|---|
| `--trace` | 指定无界面运行的 `steps.jsonl` 或策略实验室的 `steps/<策略>.jsonl`。一次只读取一个实验。 |
| `--agent-config` | 指定可信的本地无界面 YAML。必须只有一个 `binding`，可配置模型、Memory 和 Skill。 |
| `--vehicle` | 精确匹配一个已记录的自车 ID，覆盖配置选车。省略时沿用绑定中的车辆 ID、自动化等级或全车选择。邻车仍保留在观测中。 |
| `--from-ms` | 非负整数，默认 0。按决策前观测的仿真时间筛选，保留大于或等于该值的输入，单位为毫秒。 |
| `--stride` | 从达到起算时间后的第一个匹配帧开始，每隔 N 个匹配帧取样。默认 1，范围为 1 至 100000。 |
| `--limit` | 采样后最多评测多少帧，默认 500，范围为 1 至 10000。同一帧内的全部匹配车辆作为一组调用。 |
| `--output` | 输出根目录，默认为 `artifacts/shadow`。每次新建独立子目录。 |

配置会加载本地 Python 封装类。使用托管模型会向该服务发送选中的观测和上下文，并可能收费。建议先用 `--vehicle ego --stride 10 --limit 3` 小范围验证。帧数限制不等同于请求次数或费用上限，封装类可能按车分别调用模型。

## 读懂报告

- `report.html` 和 `report.en.html` 是中英文静态页面。差值图按采样顺序显示最多 160 个窗口，每窗保留绝对值最大的有符号差值。仅比较两侧都有的同类数值，速度和加速度分开排序。表格另列出差异车辆数最多的 10 帧及每帧首个差异样例。
- `comparisons.csv` 每行对应一个匹配的车辆观测。帧号和时间取决策前的观测。两侧指令相同、指令不同、仅有历史请求、仅有影子建议和均无指令分别记为 `identical`、`different`、`recorded_only`、`shadow_only` 和 `both_defer`。指令按完整字段精确比较，含变道与停车。车辆 ID 如以电子表格公式字符开头，会加单引号。
- `summary.json` 给出覆盖率、回退数、异常、输入质量和排名。覆盖率的分母是采样后匹配的车辆观测总数。差异数包含双方指令不同及只有一方有指令的记录。历史拒绝事件单独标记，缺少拒绝事件无法证明动作实际执行。
- 每帧耗时包含本轮上下文读取、封装类决策和动作校验。CSV 中的 `decision_ms` 在该帧的每辆车上重复，按帧统计请直接使用 JSON 中的 `timing_ms`。

## 配对、记忆与边界

每行记录本步提交的请求和推进后返回的观测。因此，第 N 行的 `response` 对应下一行的 `request`。初始空请求和最后一帧没有可配对的另一侧。完整的 160 步示例最多提供 159 个决策帧。只有前后序号相邻、实验一致、仿真时间递增的记录才能配对。旧版 SUMO 车辆内部序号可能领先一帧，配对使用外层帧号。

影子策略收到文件中的局部观测。它无法恢复原控制组在内存中额外裁剪的范围，也无法补齐文件之外的车辆。采样由命令行控制，忽略配置中的场景、运行步数、半径和决策周期。历史无请求可能源于原策略的调度间隔。即使模型没有变化，这也可能造成差异。

系统仍会校验预热段的每条记录并统计配对情况。预热段不会调用模型、读取 Skill 或写入 Memory，也不消耗采样和帧数额度。`summary.json` 中的 `from_ms` 是指定的起算时间，`trace.warmup_frames` 是起算前成功配对的帧数。若在第二条命令后追加 `--stride 10 --limit 3`，CSV 会保留 3000、3500 和 4000 ms 的输入。

Memory 默认关闭。启用后，每次评测从空记忆开始，之后只写入历史观测、真实请求或空请求以及随后的历史状态和事件。进入评测区间后，因 `--stride` 跳过推理的有效过渡仍会写入。损坏行、截断、序号中断或跨实验记录会打断配对并重置上下文。模型异常、重复控制、越权或无效指令会使整个采样组回退。主动不出指令和封装类自行吞掉的错误都计入回退，只有可见异常与无效输出计入失败帧。

系统逐行读取，超过 16 MiB 的单行计入无效行。CSV 最多写入 100000 条观测，达到限制前按完整帧停止。`stop_reason` 表示读至末尾、帧数上限或输出行数上限。没有可配对的匹配观测时，命令会返回错误，不发布空报告。
