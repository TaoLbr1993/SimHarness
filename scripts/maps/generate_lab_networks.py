"""Rebuild only the three strategy-lab road networks with SUMO netconvert.

Run from the repository root with netconvert on PATH:
    python scripts/maps/generate_lab_networks.py

Routes, vehicle parameters and experiment clocks live in each scenario package.
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

MAPS = Path(__file__).resolve().parents[2] / "configs" / "maps"
Point = tuple[float, float]


class Network:
    """Plain network inputs. Coordinates are Cartesian metres, speeds are m/s."""

    def __init__(self) -> None:
        self.nodes = ET.Element("nodes")
        self.edges = ET.Element("edges")
        self.connections = ET.Element("connections")

    def node(self, name: str, position: Point, kind: str = "priority") -> None:
        x, y = position
        ET.SubElement(self.nodes, "node", id=name, x=f"{x:.3f}", y=f"{y:.3f}", type=kind)

    def edge(
        self,
        name: str,
        source: str,
        target: str,
        *,
        lanes: int = 2,
        priority: int = 2,
        speed: float = 19.44,
        shape: tuple[Point, ...] = (),
    ) -> None:
        edge = ET.SubElement(
            self.edges,
            "edge",
            {"id": name, "from": source, "to": target},
            numLanes=str(lanes),
            speed=str(speed),
            width="3.5",
            priority=str(priority),
        )
        if shape:
            edge.set("shape", " ".join(f"{x:.3f},{y:.3f}" for x, y in shape))

    def through(self, source: str, target: str, lanes: int) -> None:
        for lane in range(lanes):
            ET.SubElement(
                self.connections,
                "connection",
                {"from": source, "to": target},
                fromLane=str(lane),
                toLane=str(lane),
            )

    def compile(self, executable: str) -> ET.Element:
        with TemporaryDirectory(prefix="lab-net-") as directory:
            root = Path(directory)
            ET.ElementTree(self.nodes).write(root / "nodes.nod.xml")
            ET.ElementTree(self.edges).write(root / "edges.edg.xml")
            ET.ElementTree(self.connections).write(root / "links.con.xml")
            subprocess.run(
                [
                    executable,
                    "--node-files",
                    "nodes.nod.xml",
                    "--edge-files",
                    "edges.edg.xml",
                    "--connection-files",
                    "links.con.xml",
                    "--no-turnarounds",
                    "--output-file",
                    "lab.net.xml",
                ],
                cwd=root,
                check=True,
                timeout=30,
            )
            # Drop the machine paths and clock in netconvert's generated comments.
            return ET.parse(root / "lab.net.xml").getroot()


def _brake_wave() -> Network:
    network = Network()
    # Sample the two broad bends every 20 metres for a smooth change of heading.
    arc = tuple((x, 0.18 * x + 47 * math.sin(math.tau * x / 720)) for x in range(0, 901, 20))
    network.node("west", arc[0])
    network.node("east", arc[-1])
    network.edge("bend", "west", "east", shape=arc)
    return network


def _merge() -> Network:
    network = Network()
    main = ((0, 110), (60, 110), (110, 108), (165, 104), (210, 101), (250, 100))
    ramp = ((70, -33), (97, 3), (118, 28), (139, 49), (162, 66), (190, 80), (250, 100))
    outlet = (
        (250, 100),
        (290, 99),
        (340, 103),
        (380, 110),
        (420, 120),
        (460, 135),
        (510, 158),
        (570, 190),
        (630, 225),
        (700, 268),
        (760, 302),
        (835, 339),
        (930, 378),
    )
    network.node("west", main[0])
    network.node("south", ramp[0])
    network.node("merge", main[-1])
    network.node("east", outlet[-1])
    network.edge("main", "west", "merge", shape=main)
    network.edge("entry", "south", "merge", lanes=1, priority=1, speed=13.89, shape=ramp)
    network.edge("outlet", "merge", "east", shape=outlet)
    network.through("main", "outlet", 2)
    network.through("entry", "outlet", 1)
    return network


def _signal() -> Network:
    network = Network()
    network.node("square", (0, 0), "traffic_light")
    # Rotate the junction to show both travel directions in the plan view.
    for arm, opposite, angle, length, lanes in (
        ("west", "east", 198, 208, 2),
        ("east", "west", 18, 410, 2),
        ("north", "south", 108, 205, 1),
        ("south", "north", 288, 205, 1),
    ):
        radians = math.radians(angle)
        network.node(arm, (length * math.cos(radians), length * math.sin(radians)))
        network.edge(f"{arm}_in", arm, "square", lanes=lanes, speed=13.89)
        network.edge(f"{arm}_out", "square", arm, lanes=lanes, speed=13.89)
        network.through(f"{arm}_in", f"{opposite}_out", lanes)
    return network


def _program_signal(network: ET.Element) -> None:
    """Give the side road the first green. Never assume netconvert's link order."""
    logic = network.find("tlLogic[@id='square']")
    if logic is None:
        raise ValueError("missing square signal")
    approaches = {
        int(link.attrib["linkIndex"]): link.attrib["from"]
        for link in network.findall("connection[@tl='square']")
    }
    if set(approaches) != set(range(6)):
        raise ValueError("expected six independent through movements at square")
    for phase in logic.findall("phase"):
        logic.remove(phase)
    main = ("west_in", "east_in")
    for duration, arterial, side in (
        (8, "r", "G"),
        (3, "r", "y"),
        (1, "r", "r"),
        (19, "G", "r"),
        (3, "y", "r"),
        (1, "r", "r"),
    ):
        state = "".join(arterial if approaches[i] in main else side for i in range(6))
        ET.SubElement(logic, "phase", duration=str(duration), state=state)


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild the three strategy-lab road networks.")
    parser.add_argument("--check", action="store_true", help="Compare without writing any files.")
    args = parser.parse_args()
    executable = shutil.which("netconvert")
    if executable is None:
        raise SystemExit("Install SUMO and add its bin directory to PATH to use netconvert.")
    networks = {
        "lab-brake-wave": _brake_wave().compile(executable),
        "lab-merge": _merge().compile(executable),
        "lab-signal": _signal().compile(executable),
    }
    _program_signal(networks["lab-signal"])
    changed: list[str] = []
    for name, network in networks.items():
        ET.indent(network, space="    ")
        content = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!-- Generated with netconvert by python scripts/maps/generate_lab_networks.py -->\n"
            f"{ET.tostring(network, encoding='unicode')}\n"
        )
        destination = MAPS / name / f"{name}.net.xml"
        if args.check:
            if not destination.is_file() or destination.read_text(encoding="utf-8") != content:
                changed.append(name)
        else:
            destination.parent.mkdir(exist_ok=True)
            destination.write_text(content, encoding="utf-8", newline="\n")
    if changed:
        raise SystemExit(f"Generated networks differ: {', '.join(changed)}")


if __name__ == "__main__":
    main()
