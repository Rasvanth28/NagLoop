"""Aggregation and statistical helpers for eval results."""


def pass_rate(results, mode=None, set_name=None):
    subset = [r for r in results if (mode is None or r["mode"] == mode) and (set_name is None or r.get("metrics", {}).get("set") == set_name)]
    if not subset:
        return None, 0
    passed = sum(1 for r in subset if r["verdict"] == "PASS")
    return passed / len(subset), len(subset)


def escalation_rate(results, mode="nagloop"):
    subset = [r for r in results if r["mode"] == mode]
    if not subset:
        return None, 0
    escalated = sum(1 for r in subset if (r.get("code") or "").startswith("ERROR"))
    return escalated / len(subset), len(subset)


def _objected(critic_verdict):
    return critic_verdict is not None and "NO_OBJECTIONS" not in (critic_verdict or "")


def critic_stats(results):
    """Precision/recall of the critic's objection decision against ground truth.

    Ground truth labels come from the dataset's `critic_truth.expected`
    (OBJECTION = positive, NO_OBJECTIONS = negative).
    """
    labeled = [r for r in results if r.get("ground_truth")]
    if not labeled:
        return None

    tp = fp = fn = tn = 0
    for r in labeled:
        expected = r["ground_truth"]
        objected = _objected(r["critic_verdict"])
        if expected == "OBJECTION":
            if objected:
                tp += 1
            else:
                fn += 1
        else:  # NO_OBJECTIONS
            if objected:
                fp += 1
            else:
                tn += 1

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(f1, 3),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "n_labeled": len(labeled),
    }


def summarize(results):
    summary = {
        "per_set": {},
        "escalation": escalation_rate(results),
        "critic": critic_stats(results),
    }
    sets = sorted({r.get("metrics", {}).get("set") for r in results if r.get("metrics")})
    modes = sorted({r["mode"] for r in results})
    for s in sets:
        summary["per_set"][s] = {}
        for m in modes:
            rate, n = pass_rate(results, mode=m, set_name=s)
            summary["per_set"][s][m] = {"rate": rate, "n": n}
    return summary