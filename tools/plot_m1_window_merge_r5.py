#!/usr/bin/env python3
"""Plot M1 window-merge 5-run statistics from the saved CSV.

Reads docs/M1_WINDOW_MERGE_R5_STATS.csv and writes
docs/m1_window_merge_r5_stats.png.
"""

from __future__ import annotations

import csv
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CSV_PATH = ROOT / "docs" / "M1_WINDOW_MERGE_R5_STATS.csv"
PNG_PATH = ROOT / "docs" / "m1_window_merge_r5_stats.png"

WINDOWS = [4, 8, 16]
MODES = ["dp_uncached", "dp_cached"]


def load_rows() -> list[dict[str, str]]:
    with CSV_PATH.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def main() -> None:
    rows = load_rows()

    def values(metric: str) -> dict[tuple[int, str], tuple[float, float, float, float]]:
        out: dict[tuple[int, str], tuple[float, float, float, float]] = {}
        for row in rows:
            if row["metric"] != metric:
                continue
            win = int(row["window"])
            mode = row["mode"]
            out[(win, mode)] = (
                float(row["mean"]),
                float(row["min"]),
                float(row["max"]),
                float(row["variance"]),
            )
        return out

    fig, axes = plt.subplots(1, 2, figsize=(11, 4.6), constrained_layout=True)
    width = 0.36

    for ax, metric, title, ylabel in (
        (axes[0], "throughput_speedup", "Throughput Speedup vs Serial Singles", "speedup (x)"),
        (axes[1], "latency_speedup", "Request Latency Speedup vs Serial Singles", "speedup (x)"),
    ):
        data = values(metric)
        for idx, mode in enumerate(MODES):
            means = [data[(win, mode)][0] for win in WINDOWS]
            mins = [data[(win, mode)][1] for win in WINDOWS]
            maxs = [data[(win, mode)][2] for win in WINDOWS]
            lower = [mean - lo for mean, lo in zip(means, mins, strict=True)]
            upper = [hi - mean for mean, hi in zip(means, maxs, strict=True)]
            positions = [x + (idx - 0.5) * width for x in range(len(WINDOWS))]
            ax.bar(
                positions,
                means,
                width=width,
                label=mode,
                yerr=[lower, upper],
                capsize=4,
            )
        ax.set_xticks(range(len(WINDOWS)))
        ax.set_xticklabels([f"chunk={w}" for w in WINDOWS])
        ax.set_title(title)
        ax.set_ylabel(ylabel)
        ax.axhline(2.0, color="gray", linestyle="--", linewidth=0.8, label="2x ideal")
        ax.axhline(1.65, color="orange", linestyle=":", linewidth=0.8, label="baseline ~1.65x")
        ax.legend(fontsize=8)
        ax.grid(axis="y", alpha=0.3)

    fig.suptitle("M1 N-CARS Window Merge 5-Run Statistics (mean with min-max bars)")
    PNG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(PNG_PATH, dpi=150)
    print(f"wrote {PNG_PATH}")


if __name__ == "__main__":
    main()
