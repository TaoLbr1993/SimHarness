"""Check strategy-lab inputs without installing either simulation SDK."""

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from trafficverse.maps.shared_scene import shared_highway_config
from trafficverse.maps.sumo_display import sumo_display_features
from trafficverse.maps.sumo_package import load_sumo_package

ROOT = Path(__file__).resolve().parents[3] / "configs" / "maps"


@pytest.mark.parametrize(
    ("name", "approach", "extra"),
    [
        ("lab-brake-wave", "bend", "tail"),
        ("lab-merge", "main", "ramp"),
        ("lab-signal", "west_in", "north"),
    ],
)
def test_lab_packages_preserve_clock_roles_and_vehicle_routes(
    name: str, approach: str, extra: str
) -> None:
    package = load_sumo_package(ROOT / name / f"{name}.sumocfg", allowed_root=ROOT)
    assert package.traffic_demand_mode == "scripted"
    assert package.begin_time_ms == 0
    assert package.step_ms == 50
    assert package.duration_ms == 40_000
    config = shared_highway_config(package, 40_000)
    assert config.simulation_frequency == config.policy_frequency == 20
    scene = config.shared_scene
    assert scene is not None
    assert scene.seed == 42
    vehicles = {v.vehicle_id: v for v in scene.vehicles}
    assert len(vehicles) == len(scene.vehicles)
    assert {"lead", "ego", "trail", "courier", extra} <= vehicles.keys()
    positions = []
    for role in ("lead", "ego", "trail"):
        vehicle = vehicles[role]
        assert vehicle.depart_s == 0
        assert vehicle.depart_lane == "0"
        assert vehicle.edges[0] == approach
        positions.append(vehicle.depart_position_m)
    assert positions[0] > positions[1] > positions[2]
    lanes = {lane.lane_id: lane for lane in scene.lanes}
    assert f"{approach}_1" in lanes
    transitions = {
        (lanes[link.source_lane].edge_id, lanes[link.target_lane].edge_id)
        for link in scene.connections
    }
    for vehicle in scene.vehicles:
        assert f"{vehicle.edges[0]}_{vehicle.depart_lane}" in lanes
        assert set(zip(vehicle.edges[:-1], vehicle.edges[1:], strict=True)) <= transitions
    features = {feature["id"] for feature in sumo_display_features(package.network_path)}
    assert f"display:sumo-lane:{approach}_0" in features
    if name == "lab-signal":
        assert "display:sumo-tls:square:3" in features
    else:
        assert any(len(lane.points) > 2 for lane in lanes.values())


def test_signal_has_no_conflicting_greens_and_one_second_clearances() -> None:
    network = ET.parse(ROOT / "lab-signal/lab-signal.net.xml")
    links = {
        c.attrib["from"] + "_" + c.attrib["fromLane"]: int(c.attrib["linkIndex"])
        for c in network.findall("connection[@tl='square']")
    }
    assert links["west_in_0"] == 3
    phases = network.findall("tlLogic[@id='square']/phase")
    assert sum(int(phase.attrib["duration"]) for phase in phases) == 35
    for phase in phases:
        state = phase.attrib["state"]
        main = {state[i] for lane, i in links.items() if lane.startswith(("east", "west"))}
        cross = {state[i] for lane, i in links.items() if lane.startswith(("north", "south"))}
        assert main == {"r"} or cross == {"r"}
        if main == cross == {"r"}:
            assert phase.attrib["duration"] == "1"
