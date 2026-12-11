"""Render publication figures from the generated tables."""
from collections import defaultdict
import csv

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, ScalarFormatter

COLORS = ("#24476a", "#007d84", "#b65d15", "#88417e")
STYLE = {
    "font.size": 9, "axes.labelsize": 9, "axes.titlesize": 10, "axes.spines.top": False,
    "axes.spines.right": False, "axes.axisbelow": True, "grid.color": "#d8dfe5",
    "grid.linewidth": .65, "pdf.fonttype": 42, "svg.fonttype": "none",
    "savefig.dpi": 240, "figure.constrained_layout.use": True,
}


def read(folder, name):
    with (folder / f"{name}.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def save(figure, folder, name):
    figure.savefig(folder / f"{name}.pdf", metadata={"CreationDate": None, "ModDate": None})
    figure.savefig(folder / f"{name}.png")
    plt.close(figure)


def tradeoff(tables, figures):
    rows = read(tables, "figure-03-data")
    points = [(float(row["median_scheduler_wall_seconds"]), float(row["geomean_speedup"])) for row in rows]
    fig, ax = plt.subplots(figsize=(7.25, 3.65))
    ax.set_xscale("log")
    ax.grid(axis="y")
    frontier = []
    best = 0
    for x, y in sorted(points, key=lambda point: (point[0], -point[1])):
        if y > best:
            best = y
            frontier.append((x, y))
    ax.plot(*zip(*frontier), color="#84939f", linestyle="--", linewidth=1, zorder=1)
    annotations = (
        (12, -6, "left", "top"), (12, 6, "left", "bottom"), (12, -9, "left", "top"),
        (-9, 16, "right", "bottom"), (-9, -19, "right", "top"), (8, 14, "right", "bottom"),
    )
    markers = ("s", "^", "o", "D", "D", "D")
    hues = (COLORS[0], COLORS[0], COLORS[1], COLORS[2], COLORS[2], COLORS[2])
    for row, (x, y), (dx, dy, ha, va), marker, color in zip(rows, points, annotations, markers, hues):
        ax.scatter(x, y, color=color, marker=marker, s=34, zorder=2)
        ax.annotate(f"{row['label']}\n{row['timeouts']}/{row['possible_pairs']} timeouts",
                    (x, y), xytext=(dx, dy), textcoords="offset points", ha=ha, va=va, fontsize=8,
                    color=color, arrowprops={"arrowstyle": "-", "color": color, "linewidth": .55})
    ax.set(xlabel="Median scheduler wall time (s, log scale)",
           ylabel="Geometric-mean execution speedup",
           title=f"Four magic-state factories · {rows[0]['matched_pairs']} matched workload–configuration pairs")
    ax.xaxis.set_major_formatter(ScalarFormatter())
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:.1f}×"))
    ax.margins(x=.07, y=.2)
    save(fig, figures, "figure-03-execution-compilation")


def factory_sensitivity(tables, figures):
    rows = read(tables, "table-10-factory-count")
    series = defaultdict(dict)
    for row in rows:
        if row["speedup"]:
            key = (row["workload"], row["configuration"])
            series[key][int(row["factories"])] = float(row["speedup"])
    labels_by_workload = {row["workload"]: row["label"] for row in read(tables, "table-09-workloads")}
    workloads = list(dict.fromkeys(row["workload"] for row in rows))
    configs = list(dict.fromkeys(row["configuration"] for row in rows))
    fig, axes = plt.subplots(2, 4, figsize=(8, 4.15), sharex=True, sharey=True)
    for ax, workload in zip(axes.flat, workloads):
        ax.grid(axis="y")
        ax.axhline(1, color="#98a4ad", linewidth=.8, zorder=1)
        for config, color, marker in zip(configs, COLORS, ("o", "s", "^", "D")):
            points = series[workload, config]
            if points:
                counts = (1, 2, 4)
                ax.plot(counts, [points.get(count, float("nan")) for count in counts],
                        color=color, marker=marker, lw=1.1, ms=3.2, label=config)
        ax.set(title=labels_by_workload[workload], xticks=(1, 2, 4))
    legend = {}
    for ax in axes.flat:
        handles, labels = ax.get_legend_handles_labels()
        legend.update(zip(labels, handles))
    axes[1, 3].axis("off")
    axes[1, 3].legend([legend[name] for name in configs if name in legend],
                      [name for name in configs if name in legend],
                      loc="center", frameon=False, title="Configuration")
    fig.supxlabel("Magic-state factories")
    fig.supylabel("Combined speedup over LSQCA")
    save(fig, figures, "factory-sensitivity")


def build_figures(output):
    figures = output / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    with plt.rc_context(STYLE):
        tradeoff(output / "tables", figures)
        factory_sensitivity(output / "tables", figures)
