import collections
import json
from pathlib import Path
import re
from xml.etree import ElementTree

paper = Path(__file__).parent / "paper"
benchmarks = ("adder", "bv", "cat", "ghz", "multiplier", "square_root", "SELECT")
widths = dict(zip(benchmarks, (433, 280, 260, 127, 400, 60, 143), strict=True))
factory_counts = (1, 2, 4)
colors = {
    "#87ceeb": ("point", 1), "#0000ff": ("point", 2),
    "#f08080": ("line", 1), "#ff0000": ("line", 2),
    "#8b0000": ("line", 4), "#daa520": ("conventional", None),
}
number = r"[-\d.]+"
bar_pattern = re.compile(rf"M({number}) ({number})H({number})V({number})H{number}Z")

def paths(filename):
    root = ElementTree.parse(paper / filename).getroot()
    for child in root:
        if not child.tag.endswith("defs"):
            yield from child

fig13 = collections.defaultdict(list)
for path in paths("benchmark_results_revised.svg"):
    style = colors.get(path.get("fill"))
    match = bar_pattern.fullmatch(path.get("d", ""))
    if not style or not match:
        continue
    x, zero, _, top = map(float, match.groups())
    if x > 70 and zero > 100:
        fig13[round(zero, 3), style].append((x, top - zero))
assert len(fig13) == 18 and all(len(points) == 7 for points in fig13.values())
panel_origins = dict(zip(factory_counts, sorted({zero for zero, _ in fig13}, reverse=True), strict=True))
panel_height = 532.6475 - 416.2482
bar_records = []
for count, origin in panel_origins.items():
    for (layout, banks) in colors.values():
        bars = sorted(fig13[origin, (layout, banks)])
        for name, (_, top) in zip(benchmarks, bars, strict=True):
            bar_records.append({"benchmark": name, "width": widths[name], "factories": count,
                                "layout": layout, "banks": banks,
                                "paper_cpi": round(top / (panel_height / 15), 5)})

dashed_paths = collections.defaultdict(list)
for path in paths("density_cpi_all_twin_revised.svg"):
    color = path.get("stroke")
    if path.get("stroke-dasharray") and color in ("#0000ff", "#ff0000") and len(path.get("d").split()) > 8:
        match = re.match(rf"M({number}) ({number})", path.get("d"))
        dashed_paths[color].append(tuple(map(float, match.groups())))
assert all(len(points) == 48 for points in dashed_paths.values())
endpoint_records = []
for index, name in enumerate(benchmarks):
    for layout, color in (("point", "#0000ff"), ("line", "#ff0000")):
        for bank_index in range(2):
            offsets = [dashed_paths[color][index * 6 + col * 2 + bank_index][0] - 403 * col
                       for col in range(3)]
            assert max(offsets) - min(offsets) < 0.001
            density = 0.4 + (offsets[0] - 128.53739) * 0.2 / (224.6614 - 128.53739)
            cells = round(widths[name] / density)
            assert abs(cells - widths[name] / density) < 0.002
            endpoint_records.append(dict(benchmark=name, layout=layout, banks=bank_index + 1,
                                         paper_data_cells=cells, paper_memory_density=widths[name] / cells))

print(json.dumps({"figure_13": bar_records, "figure_14_pure_sam": endpoint_records}, indent=2))
