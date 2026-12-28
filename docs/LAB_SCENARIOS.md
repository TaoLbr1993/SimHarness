# 策略实验室的三个交通场景

[English](en/lab-scenarios.md)

三个场景都让策略控制 `ego`。同车道前车叫 `lead`，后车叫 `trail`。每次复用相同的路网、路线、发车计划和种子 42。完整场景为 40 秒，每步 50 毫秒。[实验室配置](../configs/lab.yaml)先跑前 20 秒，每个策略执行一次独立仿真。

在仓库根目录运行以下任一命令，打开输出中的 `report.html`。默认策略在本机运行，无需模型密钥。安装 HighwayEnv 后可将 `--engine sumo` 改为 `--engine highway`。

```bash
simharness lab --scenario lab-brake-wave --engine sumo
simharness lab --scenario lab-merge --engine sumo
simharness lab --scenario lab-signal --engine sumo
```

## 弯道制动波

[双车道路网](../configs/maps/lab-brake-wave)右道上有四辆车，按 `lead → ego → trail → tail` 排列。初始车头间距 35 米，速度 16.67 m/s。左道的 `swift` 和 `courier` 提供参考车流。

默认实验在第 5 秒开始逐步向 `lead` 请求 3 m/s 的目标速度，第 9 秒交还引擎。即使选择 `native`，这段前车干预也对所有对照组生效。要观察无干预车流，将配置中的 `pulse` 改成 `null`。直接加载地图包时也没有预置制动。

在回放中观察第 5–16 秒的速度曲线。下表给出 `native` 组各车达到最低速度的时刻，单位为秒。

| 引擎 | lead | ego | trail | tail |
|---|---:|---:|---:|---:|
| SUMO | 8.05 | 9.35 | 10.25 | 11.10 |
| HighwayEnv | 9.00 | 10.20 | 12.40 | 14.55 |

## 匝道汇入

[主路和入口匝道](../configs/maps/lab-merge)分别从 `main_0` 和 `entry_0` 汇入 `outlet_0`。观察 `ramp` 和 `ego` 谁先进入共同车道。切换到该场景时，实验室在默认配置中加入 `yield_merge` 对照。该策略只在 1.5–9 秒向 `ego` 请求 12 m/s，属于按时间执行的让行实验。

| 引擎 | 原生跟驰进入顺序 | 主路让行进入顺序 |
|---|---|---|
| SUMO | ego 9.25 秒，ramp 14.90 秒 | ramp 8.30 秒，ego 12.35 秒 |
| HighwayEnv | ego 9.65 秒，ramp 19.45 秒 | ramp 9.20 秒，ego 13.60 秒 |

在第 9 秒对照两次回放，可以看到让行对匝道车停车等待的影响。表中按首次进入 `outlet_0` 计时，不含仍在交叉口连接段内的车辆。

## 路口排队与放行

[四向路口](../configs/maps/lab-signal)的主路车辆从 `west_in_0` 直行至 `east_out_0`，对应信号为 `sumo-tls:square:3`。支路先通行。主路 0–12 秒红灯、12–31 秒绿灯、31–34 秒黄灯，随后全红 1 秒，周期 35 秒。

先看第 11.5 秒队列，再看第 12 秒转绿后逐车起步。原生组的 `ego` 在 SUMO 第 16.80 秒、HighwayEnv 第 18.10 秒到达出口车道。将 `duration_ms` 调到 `40000` 还可观察第 6 秒发车的 `late_south` 等到下一个支路绿灯再通过。

## 复现和验证

以上取值来自 SUMO 1.27.1 与 HighwayEnv 1.10.2 的本地运行，均为仿真时间。不同引擎的跟驰和汇入规则会影响时刻。集成测试检查车辆顺序、停车、放行和碰撞记录，允许引擎间动力学差异。

车流和车辆参数在各场景的 `.rou.xml` 中。修改道路或配时后，通过 [生成脚本](../scripts/maps/generate_lab_networks.py)重建三份 `.net.xml`。复现当前路网时将 SUMO 1.27.1 的 `netconvert` 放入 `PATH`。检查模式不会写文件。

```bash
python scripts/maps/generate_lab_networks.py --check
python -m pytest -q tests/unit/maps/test_lab_packages.py
python -m pytest -q -m integration tests/integration/traffic/test_lab_scenarios.py tests/integration/traffic/test_shared_lane.py
```

去掉 `--check` 即可重建路网。运行双引擎测试前，将 `TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION` 设为 `1`，确保 `sumo` 在 `PATH` 中并安装项目的 SUMO、HighwayEnv 和测试依赖。
