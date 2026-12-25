"""Render the static benchmark figures from the reviewed JSON downloads."""

import argparse
import json
from pathlib import Path
from statistics import median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator

VIGIL = "#256151"
TRAJECT = "#315a93"
TRAJECT_32 = "#6c5281"
INDEXED = "#99602b"
INK = "#192321"
GRID = "#d8dfd9"


def plot(
    output, name, bars, axis_label, format_value, *, max_value=None, millions=False
):
    """Save a horizontal bar chart with an explicit zero and value labels."""
    plt.rcParams.update(
        {"font.family": "DejaVu Sans", "font.size": 11, "text.color": INK}
    )
    fig, ax = plt.subplots(figsize=(5.4, 1.1 + 0.48 * len(bars)), layout="constrained")
    labels, values, colors = zip(*bars)
    axes_positions = list(range(len(bars)))
    rectangles = ax.barh(axes_positions, values, color=colors, height=0.56)
    ax.set_yticks(axes_positions, labels)
    ax.invert_yaxis()
    ax.set_xlim(0, (max_value or max(values)) * 1.30)
    ax.set_xlabel(axis_label, color=INK)
    ax.set_axisbelow(True)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4))
    if millions:
        ax.xaxis.set_major_formatter(
            FuncFormatter(lambda value, _: f"{value / 1_000_000:g}")
        )
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.tick_params(axis="both", length=0, colors=INK)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.spines["left"].set_visible(True)
    ax.spines["left"].set_color("#64736b")
    ax.bar_label(
        rectangles, labels=[format_value(v) for v in values], padding=5, color=INK
    )
    fig.savefig(output / f"{name}.png", dpi=180, facecolor="white")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=Path, default=Path("site"))
    args = parser.parse_args()
    results = json.loads((args.site / "results.json").read_text())
    history = json.loads((args.site / "history/results.json").read_text())
    output = args.site / "benchmarks/charts"
    output.mkdir(parents=True, exist_ok=True)

    def single_row(mode, workload, spans, engine, workers):
        matched = [
            r
            for r in results
            if (
                r["mode"],
                r["workload"],
                r["n"],
                r["engine"],
                r["workers"],
                r["status"],
            )
            == (mode, workload, spans, engine, workers, "passed")
        ]
        if len(matched) != 1:
            raise ValueError(
                f"Expected one {mode} trial for {engine}, found {len(matched)}"
            )
        return matched[0]

    def pair(mode, spans, metric, name, unit, formatter):
        combos = [("Vigil", 0, VIGIL), ("TrajectDB", 8, TRAJECT)]
        bars = [
            (
                engine,
                single_row(mode, "storefront", spans, engine, workers)[metric],
                color,
            )
            for engine, workers, color in combos
        ]
        plot(output, name, bars, unit, formatter)

    def decimal(value):
        return f"{value:,.2f}"

    def one_decimal(value):
        return f"{value:,.1f}"

    pair(
        "burst",
        1_000_000,
        "ready_s",
        "million-visibility",
        "Seconds from start",
        decimal,
    )
    pair("burst", 1_000_000, "disk_mib", "million-disk", "MiB", one_decimal)
    pair(
        "burst", 1_000_000, "lookup_p95", "million-lookup", "Milliseconds, p95", decimal
    )
    pair(
        "burst",
        1_000_000,
        "live_read_p95",
        "million-live-lookup",
        "Milliseconds, p95",
        decimal,
    )
    pair(
        "paced",
        300_000,
        "live_read_p95",
        "paced-live-lookup",
        "Milliseconds, p95",
        decimal,
    )

    configs = [
        ("Vigil", 0, VIGIL),
        ("TrajectDB", 8, TRAJECT),
        ("TrajectDB", 32, TRAJECT_32),
    ]
    repeated = {}
    for workload in ("storefront", "agent"):
        bars = []
        for engine, workers, color in configs:
            trials = [
                r["ready_s"]
                for r in results
                if (
                    r["mode"],
                    r["n"],
                    r["workload"],
                    r["engine"],
                    r["workers"],
                    r["status"],
                )
                == ("burst", 100_000, workload, engine, workers, "passed")
            ]
            if len(trials) != 3:
                raise ValueError(
                    f"Expected three {workload} trials for {engine} ({workers})"
                )
            label = f"{engine} ({workers})" if workers else engine
            bars.append((label, median(trials), color))
        repeated[workload] = bars

    common_max = max(value for bars in repeated.values() for _, value, _ in bars)
    for workload, bars in repeated.items():
        plot(
            output,
            f"repeated-{workload}",
            bars,
            "Seconds from start",
            decimal,
            max_value=common_max,
        )

    failed = [
        r
        for r in history
        if r["engine"] == "Vigil" and r["n"] == 1_000_000 and r["status"] == "failed"
    ]
    if len(failed) != 1:
        raise ValueError("Expected one failed million-span Vigil trial")
    row = failed[0]
    bars = [
        ("Acknowledged", row["accepted"], VIGIL),
        ("Unique in raw store", row["raw_unique"], VIGIL),
        ("Queryable", row["indexed"], INDEXED),
    ]
    plot(
        output,
        "vigil-timeout",
        bars,
        "Millions of spans",
        lambda value: f"{value:,}",
        millions=True,
    )


if __name__ == "__main__":
    main()
