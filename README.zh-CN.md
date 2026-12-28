<p align="center">
  <img src="docs/assets/simharness-logo.png" alt="SimHarness Logo" width="280">
</p>

<h1 align="center">SimHarness</h1>

<p align="center">
  <a href="https://github.com/TaoLbr1993/SimHarness/stargazers"><img src="https://img.shields.io/github/stars/TaoLbr1993/SimHarness?style=flat" alt="GitHub stars"></a>
  <img src="https://img.shields.io/badge/Python-3.10-blue?logo=python&amp;logoColor=white" alt="Python 3.10">
  <img src="https://img.shields.io/badge/Simulator-SUMO-18a999" alt="SUMO simulator">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

<p align="center">面向交通仿真的智能体 Harness，围绕仿真流程连接智能体与车辆控制。</p>

<p align="center"><a href="README.md">English</a> · 简体中文 · <a href="docs/index.md">中文文档</a> · <a href="docs/en/index.md">English Documentation</a></p>

## SimHarness

SimHarness 是一个面向交通仿真的 **Agent Native Harness**。通过一条命令，SimHarness 可以接入本地大模型、大模型 API 和 Jev 类决策模型。它还提供专为交通仿真设计的 Memory、Skill 等 Harness 组件，方便开展交通仿真。

### 核心特性

- **Agent Native**：通过一条命令和本地或远程大模型服务、Jev 或其他自定义智能体的 API，开展交通仿真。SimHarness 提供车辆分配、模型调用和动作提交等支持大模型智能体的工作流程，以及可选的 Memory 和驾驶风格 Skill。

- **Simulation-Centric**：围绕交通仿真中的交通帧循环构建。在核心仿真软件的基础上，提供车辆及其周边交通观测、指定车辆控制等外部工具，供大模型智能体接入。交通场景也可以容纳规则策略和其他非模型算法。

### 功能概览

- **车辆观测与控制**：模拟车辆对周边车辆的观测，支持自定义观测规则，并通过预定义动作控制车速、加速度、换道与停车。
- **外部智能体接入**：支持在场景级或单车级接入 Agent API 或 Jev 类决策模型。
- **Memory 与 Skill**：接入 Memory，为每辆车记录和调用驾驶记忆；接入 Skill，定义智能体的驾驶风格。
- **可视化与回放** — 在桌面端观察实时交通，打开历史实验，按车辆和时间查看当时的观测、请求与动作。
- **[策略实验室](docs/STRATEGY_LAB.md)** — 从同一帧切换驾驶策略，在同一时间轴对比轨迹，追踪制动波沿车队传播的过程，量化匝道让行对不同车辆通行时间的影响。
- **[TrafficForge 场景工坊](trafficforge/README.zh-CN.md)**：通过自然语言描述交通场景，生成合成或真实地点的路网与交通需求。

### 系统架构

![SimHarness 系统架构](docs/assets/simharness-architecture.png)

每次二维仿真选用 SUMO 或 HighwayEnv 作为交通引擎。外部控制模式下，仿真每步等待外部程序提交一批动作，未收到动作的车辆由引擎驾驶。局部观测按平面距离筛选邻车，当前未模拟传感器误差或遮挡。

## News

- **(2026-12-28)** [策略实验室](docs/STRATEGY_LAB.md)上线。现在可以在同一时间轴上分屏回放最多六种驾驶策略，再从同一帧分叉，换一种策略或调整感知半径，比较结果。[查看演示](#策略实验室)
- **(2026-11-07)** [TrafficForge 场景工坊](trafficforge/README.zh-CN.md)上线，用一句话描述即可生成交通仿真场景。
- **(2026-11-02)** SimHarness 正式发布。

## 演示视频

### SimHarness

智能体接入与交通仿真。

https://github.com/user-attachments/assets/78188fdb-efac-4f2d-8348-596898ca8b83

### TrafficForge

从自然语言描述到交通仿真场景。

https://github.com/user-attachments/assets/a48477ee-b25e-4388-a120-cd2fb3b99ecf

### 策略实验室

主路车和匝道车，谁先通过汇入口？在 SUMO 中同步回放六种驾驶策略，再把感知半径从 100 米缩小到 15 米，看看通行顺序如何变化。

[![策略实验室同步分屏回放六种驾驶策略下的匝道汇入过程](https://github.com/TaoLbr1993/SimHarness/releases/download/strategy-lab-demo/SimHarness-Strategy-Lab.gif)](https://github.com/TaoLbr1993/SimHarness/releases/download/strategy-lab-demo/SimHarness-Strategy-Lab.mp4)

[完整视频 · MP4 · 1080p · 1 分 18 秒](https://github.com/TaoLbr1993/SimHarness/releases/download/strategy-lab-demo/SimHarness-Strategy-Lab.mp4) · [运行对比实验](docs/STRATEGY_LAB.md#复现匝道汇入演示)

## 快速开始

无需启动桌面界面或单独启动后端，使用一个命令运行 SUMO 场景及可选的车辆 Agent。

### 环境要求

- Python 3.10 和 [uv](https://docs.astral.sh/uv/)。
- 安装 [SUMO](https://sumo.dlr.de/docs/Downloads.php)，并确保 `PATH` 或已安装的 Python `sumo` 包中有 `sumo` 可执行文件。

### 安装

```bash
git clone https://github.com/TaoLbr1993/SimHarness.git
cd SimHarness
uv sync --frozen --extra sumo
```

### 运行场景

```bash
uv run simharness run --config configs/headless.example.yaml --scenario image2road
```

命令会临时启动本地后端，自动创建并运行实验，结束后关闭实验和后端。`--scenario` 指定 `configs/maps/` 中发现的 SUMO 场景 ID。

[示例配置](configs/headless.example.yaml)默认使用空的 `bindings`：不会调用模型，所有车辆由 SUMO 控制。每次运行的摘要和逐步请求、观测保存在 `artifacts/headless/<运行ID>/`；没有绑定时，不记录选定车辆的局部观测。

原有的 `trafficverse` 命令、Python 导入路径和环境变量继续可用。

### 对比驾驶策略

用四种策略分别运行同一个制动场景，打开命令输出中的 HTML 报告即可同步回放。示例无需 API 密钥。

```bash
uv run --extra sumo simharness lab
uv run --extra sumo simharness lab --drivers balanced idm defensive smooth preview
```

运行 `uv run --extra sumo --extra ui simharness lab-ui` 可以打开[策略实验室](docs/STRATEGY_LAB.md)，从[九种本地驾驶策略](docs/DRIVING_POLICIES.md)中选择对照组，暂停在任意可接管帧后重新分叉。还可以用[影子评测](docs/SHADOW_EVALUATION.md)让另一个智能体读取已保存的观测，或用[批量评测](docs/BENCHMARK.md)检查改动在三个场景中的影响。

### 接入 Agent

要控制车辆，可以复制示例配置，将空的 `bindings` 替换为模型与车辆绑定，例如：

```yaml
bindings:
  - name: api_driver
    wrapper: trafficverse.agent_harness.models.api:ApiModel
    vehicle_ids: [car_001]  # 替换为场景中的实际车辆 ID
    model:
      base_url: https://example.com/v1
      model_id: your-model
      api_key_env: MODEL_API_KEY
      timeout_s: 30
```

运行前将 `MODEL_API_KEY` 设置到环境变量中，YAML 只填写变量名；地址和模型名替换为实际的 OpenAI 兼容服务。Memory 和 Skill 可按需启用。完整配置、本地模型、Jev 和结果格式见[无界面运行指南](docs/HEADLESS_RUN.md)。

如需使用桌面界面，请参见[安装与运行](docs/GETTING_STARTED.md)；如需独立程序直接接入，请参见[外部控制接口](docs/EXTERNAL_STEP_API.md)。

## 项目结构

```text
SimHarness/
├── src/trafficverse/        # 仿真应用、API、SUMO 适配和 Agent Harness
├── ui/                      # 桌面界面与地图展示
├── trafficforge/            # 自然语言场景创作与生成服务
├── configs/                 # 场景、地图和 Agent 配置
├── contracts/               # API 与消息契约
├── docs/                    # 项目文档
├── tests/                   # 单元、契约与集成测试
└── scripts/                 # 开发和资产处理脚本
```

## Future Features

- 支持交通灯等其他交通元素的控制。
- 适配 highway-env、CARLA 等其他仿真工具。
- 提供更多观测方式。
- 通过接口接入和展示评估函数。
- 支持更多 Agent 控制模式。

## 文档

- [文档入口](docs/index.md)
- [安装与运行](docs/GETTING_STARTED.md)
- [无界面运行仿真](docs/HEADLESS_RUN.md)
- [Agent Harness 使用说明](src/trafficverse/agent_harness/README.md)
- [外部程序同步控制车辆](docs/EXTERNAL_STEP_API.md)
- [Memory 与 Skill 设计和使用](docs/AGENT_MEMORY_SKILL_DESIGN.md)
- [地图资产目录与支持格式](docs/MAP_ASSET_CATALOG.md)
- [当前架构与数据流](docs/ARCHITECTURE.md)
- [系统设计与目标架构](docs/SYSTEM_DESIGN.md)
- [Agent 开发指南](docs/AGENT_DEVELOPMENT_GUIDE.md)

部分系统设计文档包含目标架构和历史方案，使用时请结合当前代码与对应功能说明。

## 贡献与许可证

欢迎通过 GitHub Issue 反馈问题或提出建议，也欢迎通过 Pull Request 参与改进。运行项目检查：

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src tests
uv run pytest
```

本项目采用 [MIT 许可证](LICENSE)。

## HighwayEnv

支持在仿真配置页选择 SUMO 或 HighwayEnv。两种引擎共用原有二维场景，先选场景再选引擎，使用 `uv sync --frozen --extra highway --extra ui --extra sumo` 安装。

[HighwayEnv usage and limitations](docs/HIGHWAY_ENV.md)
