"""Self-contained, script-free comparison reports in Chinese and English."""

from __future__ import annotations

from html import escape
from typing import Literal

from .shadow_metrics import Comparison, ShadowReport

_STYLE = """
*{box-sizing:border-box}
body{margin:0 auto;max-width:1160px;padding:24px;color:#142e44;background:#eff4f7;
 font:15px/1.5 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
header,section,article,.card{border-radius:16px;padding:22px;background:#fff;
 border:1px solid #dfe7ed;min-width:0}
header{background:#102e44;color:white;padding:28px;border:none}
header small{font-weight:bold;letter-spacing:2px;color:#6be0c9}
header p{color:#d8e6f0;margin:6px 0 0;overflow-wrap:anywhere}
nav,.line{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
nav a{font-size:14px;color:#e3f9ff;margin-left:12px;text-underline-offset:4px}
h1,h2,p{margin:0}h1{font-size:30px;margin-top:12px}h2{font-size:18px;margin-bottom:12px}
aside{margin:12px 0;padding:14px 18px;background:#fff7e2;color:#725319;
 border-radius:12px;border-left:4px solid #d99a34}
.cards,.panels{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:12px 0}
.panels{grid-template-columns:1fr 1fr}
.card b{display:block;color:#115e66;font-size:32px;line-height:1.55}
.card span,.sub,footer{font-size:14px;color:#50657a}
.line{margin:8px 0}.track{height:8px;border-radius:4px;background:#e4edf3;margin:6px 0 16px}
.track i{display:block;height:100%;border-radius:4px;background:#0b8d7a}
.track .original{background:#637a9d}
section{margin:12px 0;overflow:auto}section h2{margin-bottom:5px}
.plot{width:100%;height:146px;display:block}
.axis{color:#516a7c;font-size:13px}.axis b{font-weight:600}
.peak{color:#3f5570;font-size:15px}.peak b{color:#a65525}
table{width:100%;border-collapse:collapse;white-space:nowrap;margin-top:12px;text-align:right}
th,td{border-bottom:1px solid #e6edf2;padding:10px 12px}
th{font-size:13px;font-weight:600;background:#f2f6fa;color:#526b80}
td:first-child,th:first-child{text-align:left}td:last-child{font-weight:600;color:#16636b}
footer{padding:10px 4px;overflow-wrap:anywhere}
@media(max-width:860px){.cards{grid-template-columns:1fr 1fr}.panels{grid-template-columns:1fr}
 body{padding:12px;font-size:14px}header,.card,article,section{padding:16px}
 .card b{font-size:25px}nav a:first-child{margin-left:0}}
@media print{body{background:white;padding:0;font-size:12px}header,section,article,.card{
 break-inside:avoid;padding:12px}header,header p,header small{background:white;color:#142e44}
 nav div{display:none}table{white-space:normal}th,td{padding:6px;overflow-wrap:anywhere}}
"""


def _action(item: Comparison, *, shadow: bool, zh: bool) -> str:
    speed = item.shadow_speed_mps if shadow else item.recorded_speed_mps
    accel = item.shadow_acceleration_mps2 if shadow else item.recorded_acceleration_mps2
    lane = item.shadow_lane_change if shadow else item.recorded_lane_change
    stop = item.shadow_stop if shadow else item.recorded_stop
    parts = []
    if stop:
        parts.append("停车" if zh else "Stop")
    if speed is not None:
        parts.append(f"{speed:.4g} m/s")
    if accel is not None:
        parts.append(f"{accel:+.4g} m/s²")
    if lane in ("LEFT", "RIGHT"):
        parts.append({"LEFT": "左变道", "RIGHT": "右变道"}[lane] if zh else lane)
    if not shadow and item.recorded_rejected:
        parts.append("已拒绝" if zh else "Rejected")
    if shadow and item.shadow_failed:
        parts.append("调用失败" if zh else "Failed")
    return " · ".join(parts) or "—"


def _table(headers: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    columns = "".join(f"<th>{escape(title)}</th>" for title in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{columns}</tr></thead><tbody>{body}</tbody></table>"


def _chart(report: ShadowReport, *, speed: bool, zh: bool) -> str:
    """Plot sampled instruction deltas, preserving missing observations as gaps."""
    ranked = report.largest_speed_deltas if speed else report.largest_acceleration_deltas
    if not ranked:
        return ""
    top = ranked[0]
    largest = top.speed_delta_mps if speed else top.acceleration_delta_mps2
    if not largest:
        return ""
    if speed:
        title = "速度指令差值" if zh else "Speed request delta"
        unit = "m/s"
    else:
        title = "加速度指令差值" if zh else "Acceleration request delta"
        unit = "m/s²"
    bins = report.difference_bins
    pitch = 1000 / len(bins)
    width = min(pitch * 0.83, 40)
    bars = []
    for index, window in enumerate(bins):
        delta = window.speed_delta_mps if speed else window.acceleration_delta_mps2
        if delta is None:
            continue
        x = (index + 0.5) * pitch - width / 2
        height = max(2, 65 * abs(delta / largest))
        y = 73 - height if delta > 0 else 73 if delta < 0 else 72
        color = "#0b8d7a" if delta > 0 else "#6776ae" if delta < 0 else "#a5b7c8"
        if window.start_sequence <= top.sequence <= window.end_sequence:
            color = "#c46a2f"
        label = f"#{window.start_sequence}"
        if window.end_sequence != window.start_sequence:
            label += f" – #{window.end_sequence}"
        bars.append(
            f'<rect x="{x:.2f}" y="{y:.2f}" width="{width:.2f}" height="{height:.2f}" '
            f'fill="{color}" rx="1"><title>{label} · {delta:+.5g} {unit}</title></rect>'
        )
    peak = "最大差异" if zh else "Largest difference"
    caption = (
        "按采样顺序显示影子建议减去历史请求，每列保留绝对值最大的差异。空白表示无可比数值。"
        if zh
        else "Shadow minus recorded in sample order. Each bar retains the largest absolute "
        "difference in its window. Gaps indicate no paired values."
    )
    lower = "建议更低" if zh else "Lower proposal"
    higher = "建议更高" if zh else "Higher proposal"
    return f"""
<section><div class="line"><h2>{title} · {unit}</h2><span class="peak">{peak}
 · #{top.sequence} · {top.simulation_time_ms / 1000:.3f} s · {escape(top.vehicle_id)}
 · <b>{largest:+.4g} {unit}</b></span></div><p class="sub">{caption}</p>
<svg class="plot" viewBox="0 0 1000 146" preserveAspectRatio="none" role="img"
 aria-label="{title}"><path d="M0 8H1000 M0 138H1000" stroke="#edf1f4" stroke-dasharray="4 4"/>
<path d="M0 73H1000" stroke="#9ab0c2"/>{"".join(bars)}</svg>
<div class="line axis"><span>#{bins[0].start_sequence}</span>
<span><b style="color:#0b8d7a">↑ {higher}</b> · <b style="color:#6776ae">↓ {lower}</b></span>
<span>#{bins[-1].end_sequence}</span></div></section>"""


def render_report(report: ShadowReport, language: Literal["zh", "en"]) -> str:
    """Render a fixed-size summary. Full vehicle-level rows remain in the companion CSV."""
    zh = language == "zh"

    def tr(cn: str, en: str) -> str:
        return cn if zh else en

    def card(label: str, value: str, detail: str) -> str:
        return f'<div class="card">{label}<b>{value}</b><span>{detail}</span></div>'

    def line(label: str, value: str) -> str:
        return f'<div class="line"><span>{label}</span><strong>{value}</strong></div>'

    def coverage(label: str, pct: float, count: int, style: str) -> str:
        bar = f'<div class="track"><i class="{style}" style="width:{pct:.4%}"></i></div>'
        return line(label, f"{count:,} · {pct:.1%}") + bar

    stats = report.trace
    timing = report.timing_ms
    title = tr("影子评测", "Shadow evaluation")
    other = tr('<a href="report.en.html">English</a>', '<a href="report.html">中文</a>')
    selector = report.vehicle or tr("按配置选车", "Configured selection")
    window = ""
    if report.from_ms:
        window = tr(
            f" · 输入时间 ≥ {report.from_ms} ms · 跳过 {stats.warmup_frames:,} 个预热帧",
            f" · Input time ≥ {report.from_ms} ms · Warm-up frames skipped {stats.warmup_frames:,}",
        )
    warning = tr(
        "影子动作仅为建议，未执行。历史列展示原始请求，可能被引擎拒绝。"
        "请勿根据本报告推断实际车速、安全性或通行效率。",
        "Shadow proposals were never executed. Recorded requests may have been rejected. "
        "This comparison cannot establish changes in speed, safety or throughput.",
    )
    cards = (
        card(
            tr("对比帧数", "Sampled frames"),
            f"{report.frames:,}",
            tr(
                f"共 {report.observations:,} 条车辆观测",
                f"{report.observations:,} vehicle observations",
            ),
        )
        + card(
            tr("指令差异率", "Disagreement"),
            f"{report.changed / report.observations:.1%}",
            tr(f"共 {report.changed:,} 条差异", f"{report.changed:,} differing requests"),
        )
        + card(
            tr("影子覆盖率", "Shadow coverage"),
            f"{report.shadow_coverage:.1%}",
            tr(f"回退 {report.fallback_count:,} 次", f"{report.fallback_count:,} fallbacks"),
        )
        + card(
            tr("每帧耗时 P95", "Decision P95"),
            f"{timing.p95:.3g} ms",
            tr(f"调用失败 {report.failed_frames:,} 帧", f"{report.failed_frames:,} failed frames"),
        )
    )
    lines = "".join(
        line(label, f"{count:,}")
        for label, count in (
            (tr("两侧指令相同", "Identical requests"), report.identical),
            (tr("两侧指令不同", "Different requests"), report.different),
            (tr("仅有历史请求", "Recorded only"), report.recorded_only),
            (tr("仅有影子建议", "Shadow only"), report.shadow_only),
            (tr("双方均无指令", "Both deferred"), report.both_defer),
        )
    )
    recorded = coverage(
        tr("历史请求", "Recorded"), report.recorded_coverage, report.recorded_actions, "original"
    )
    proposed = coverage(
        tr("影子建议", "Shadow"), report.shadow_coverage, report.shadow_actions, "proposed"
    )
    rejected = line(
        tr("有拒绝事件的历史请求", "Recorded requests with rejection events"),
        f"{report.recorded_rejected:,}",
    )
    charts = "".join(_chart(report, speed=speed, zh=zh) for speed in (True, False))
    intro = f"""<!doctype html>
<html lang="{tr("zh-CN", "en")}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title} · SimHarness</title><style>{_STYLE}</style></head>
<body><header><nav><small>SIMHARNESS / SHADOW</small><div>
<a href="comparisons.csv">CSV</a><a href="summary.json">JSON</a>{other}</div></nav>
<h1>{title} · {escape(report.driver)}</h1>
<p>{escape(selector)}{window} · {tr("采样间隔", "Stride")} {report.stride:,}
 · {tr("帧数上限", "Frame limit")} {report.limit:,}</p></header>
<aside>{warning}</aside><div class="cards">{cards}</div>{charts}
<div class="panels"><article><h2>{tr("指令分布", "Request breakdown")}</h2>{lines}</article>
<article><h2>{tr("车辆观测覆盖率", "Coverage per vehicle observation")}</h2>
{recorded}{proposed}{rejected}</article></div>"""

    base = (tr("帧", "Frame"), tr("仿真时间", "Sim time"))
    columns = (tr("车辆", "Vehicle"), tr("历史请求", "Recorded"), tr("影子建议", "Shadow"))

    def row(item: Comparison) -> tuple[str, ...]:
        return (
            f"#{item.sequence}",
            f"{item.simulation_time_ms / 1000:.3f} s",
            item.vehicle_id,
            _action(item, shadow=False, zh=zh),
            _action(item, shadow=True, zh=zh),
        )

    rows = [
        (*row(frame.example), f"{frame.changed:,} / {frame.observations:,}")
        for frame in report.most_changed_frames
    ]
    heading = tr("差异车辆最多的帧", "Frames with the most disagreements")
    hint = tr(
        "每帧显示首个差异样例，最多 10 帧。破折号表示无指令。",
        "First differing vehicle per frame, up to 10 frames. A dash means no request.",
    )
    if not rows:
        hint = tr("采样范围内未发现指令差异。", "No request differences in the sample.")
    table = _table((*base, *columns, tr("差异 / 观测", "Changed / total")), rows) if rows else ""
    rankings = f'<section><h2>{heading}</h2><p class="sub">{hint}</p>{table}</section>'
    explanation = tr(
        "取影子建议减去历史请求，按差值绝对值排序。仅展示两侧都有该字段且不同的记录。",
        "Shadow minus recorded, ranked by absolute difference. Only unequal paired values appear.",
    )
    for speed, items in (
        (True, report.largest_speed_deltas),
        (False, report.largest_acceleration_deltas),
    ):
        if not items:
            continue
        rows = []
        unit = "m/s" if speed else "m/s²"
        for item in items:
            delta = item.speed_delta_mps if speed else item.acceleration_delta_mps2
            if delta is not None:
                rows.append((*row(item), f"{delta:+.4g} {unit}"))
        heading = (
            tr("目标速度差异", "Requested speed differences")
            if speed
            else tr("目标加速度差异", "Requested acceleration differences")
        )
        table = _table((*base, *columns, "Δ"), rows)
        rankings += f'<section><h2>{heading}</h2><p class="sub">{explanation}</p>{table}</section>'
    stop = {
        "limit": tr("达到帧数上限", "Frame limit reached"),
        "row_limit": tr("达到输出行数上限", "Output row limit reached"),
        "eof": tr("已读至文件末尾", "End of file"),
    }[report.stop_reason]
    source = tr(
        f"已读 {stats.lines:,} 行，有效配对 {stats.transitions:,} 帧，匹配车辆的帧数 "
        f"{stats.eligible_frames:,}。无效行 {stats.invalid_lines:,}（含超长行 "
        f"{stats.oversized_lines:,}），无法配对的请求 {stats.unpaired_requests:,}。",
        f"{stats.lines:,} lines read, {stats.transitions:,} aligned frames, "
        f"{stats.eligible_frames:,} eligible. {stats.invalid_lines:,} invalid lines "
        f"({stats.oversized_lines:,} oversized), {stats.unpaired_requests:,} unpaired requests.",
    )
    latency = tr("每帧耗时（毫秒）", "Decision time per frame (ms)")
    return (
        intro
        + rankings
        + f"""
<footer><strong>{stop}</strong> · {source}<br>
{latency} · {tr("平均", "Mean")} {timing.mean:.4g} · P50 {timing.p50:.4g}
 · P95 {timing.p95:.4g} · {tr("最大", "Max")} {timing.maximum:.4g}<br>
{tr("实验", "Experiment")} {stats.experiment_id}</footer></body></html>"""
    )
