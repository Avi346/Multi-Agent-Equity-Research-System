from eval import grade, planted, results, run_eval

SCALING_PLOT = run_eval.RESULTS_DIR / "scaling.png"
VERIFIER_PLOT = run_eval.RESULTS_DIR / "verifier_layers.png"
LAYERS = [("citation", "Citation check"), ("write_claim", "Value check"), ("verifier", "Verifier"),
          ("passed", "Passed"), ("not_verified_yet", "Waiting for the verifier")]


def scaling_points(collected: dict, questions: dict) -> dict:
    # fact accuracy with its interval at 1, 3 and 5 companies, for ours and the single agent
    points = {}
    for system in ["ours", "single"]:
        points[system] = []
        for size in [1, 3, 5]:
            ids = results.question_ids(questions, "scaling", size)
            summary = grade.cluster_bootstrap(results.scores(collected[system]["graded"], "fact", ids))
            if summary["mean"] is not None:
                points[system].append({"size": size, "mean": summary["mean"], "low": summary["low"],
                                       "high": summary["high"]})
    return points


def layer_counts(summary: dict) -> dict:
    counts = {}
    for error in planted.CODE_TYPES + planted.VERIFIER_TYPES + ["none"]:
        row = summary.get(error, planted.empty_counts())
        counts[error] = {}
        for key, _ in LAYERS:
            counts[error][key] = row[key]
    return counts


def draw_scaling(points: dict, path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot

    figure, axes = pyplot.subplots(figsize=(6, 4))
    shift = {"ours": -0.08, "single": 0.08}
    for system, rows in points.items():
        sizes = []
        means = []
        below = []
        above = []
        for row in rows:
            sizes.append(row["size"] + shift[system])
            means.append(row["mean"] * 100)
            below.append((row["mean"] - row["low"]) * 100)
            above.append((row["high"] - row["mean"]) * 100)
        axes.errorbar(sizes, means, yerr=[below, above], marker="o", capsize=4, label=results.SYSTEM_NAMES[system])
    axes.set_xticks([1, 3, 5])
    axes.set_xlabel("Companies in the question")
    axes.set_ylabel("PDF-only fact accuracy (%)")
    axes.set_ylim(0, 100)
    axes.set_title("Isolation scaling, 95% intervals (4 questions per point)")
    axes.legend()
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    pyplot.close(figure)


def draw_layers(counts: dict, path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot

    figure, axes = pyplot.subplots(figsize=(8, 4))
    errors = list(counts)
    bottoms = [0] * len(errors)
    for key, name in LAYERS:
        heights = []
        for error in errors:
            heights.append(counts[error][key])
        axes.bar(errors, heights, bottom=bottoms, label=name)
        for position in range(len(errors)):
            bottoms[position] += heights[position]
    axes.set_ylabel("Planted claims")
    axes.set_title("Which layer stopped each planted claim")
    axes.tick_params(axis="x", labelrotation=30)
    axes.legend(fontsize=8)
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    pyplot.close(figure)


def main() -> None:
    questions = results.by_id(grade.load_jsonl("questions.jsonl"))
    expected = results.by_id(grade.load_jsonl("expected.jsonl"))
    labels = grade.load_jsonl("pdf_facts.jsonl")
    finished = {}
    for lanes in results.SYSTEMS.values():
        for lane in lanes:
            finished[lane] = grade.finished_jobs(lane)
    collected = {}
    for system in ["ours", "single"]:
        collected[system] = results.collect(system, questions, expected, labels, finished)
    draw_scaling(scaling_points(collected, questions), SCALING_PLOT)
    summary = planted.planted_summary(run_eval.read_jsonl(planted.CHECKS_PATH),
                                      run_eval.read_jsonl(planted.VERIFIER_PATH))
    draw_layers(layer_counts(summary), VERIFIER_PLOT)
    print(f"written {SCALING_PLOT} and {VERIFIER_PLOT}")


if __name__ == "__main__":
    main()
