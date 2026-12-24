#!/usr/bin/env python3
"""
Measure rules, LLM and hybrid against the same reference labels.

  sheets    make one blind labelling workbook per labeller
  agree     measure labeller agreement and list disagreements to settle
  compare   score rules, LLM and hybrid, and write a report
"""

import argparse
import json
import random
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from analyzer_enhanced import EnhancedAnalyzer
from classifier import OK, ReviewClassifier, build_schema
from config import SEVERITY_LEVELS
from profiles import Profile, available_profiles, load_profile
from reviews import load_reviews, use_utf8_output

FIELDS = ["issue_type", "component", "severity", "has_property_damage"]
SYSTEMS = ["rules", "llm", "hybrid"]
RESAMPLES = 10_000

GUIDE = [
    "Label each review on your own. Do not discuss reviews or use an AI until both of you have finished.",
    "Judge only what the review says. Fill in all four yellow columns, using the drop-down lists.",
    "",
    "issue_type: the one main problem. If there are several, pick the one with the worst consequence.",
    "   Use 'No Issue' if there is no complaint, or only a problem with some other product.",
    "component: the one part most affected. Use 'System/Unit' if no specific part is named.",
    "severity:",
    *[f"   {name}: {text}" for name, text in SEVERITY_LEVELS.items()],
    "   Near misses count as Critical: exposed wiring, a small fire, or an electric shock.",
    "has_property_damage: Yes only if something other than the product was damaged. Injury alone is No.",
    "",
    "If you are unsure, choose the best fit and say why in notes.",
]


class EvaluationError(ValueError):
    """The inputs cannot support a fair comparison."""


# =============================================================================
# WORKBOOKS
# =============================================================================

def allowed_values(profile: Profile) -> dict[str, list[str]]:
    return {
        "issue_type": profile.issue_types,
        "component": profile.components,
        "severity": list(SEVERITY_LEVELS),
        "has_property_damage": ["Yes", "No"],
    }


def write_workbook(path: Path, rows: list[dict], columns: list[str], dropdowns: dict[str, list[str]],
                   guide: list[str]):
    """Write rows to a 'Labels' sheet with drop-downs, plus a 'Guide' sheet."""
    book = Workbook()
    sheet = book.active
    sheet.title = "Labels"
    sheet.append(columns)
    for r, row in enumerate(rows, 2):
        for col, name in enumerate(columns, 1):
            cell = sheet.cell(r, col, row.get(name))
            if isinstance(cell.value, str):
                cell.data_type = "s"  # review text starting with "=" must never run as a formula
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    for col, name in enumerate(columns, 1):
        sheet.cell(1, col).font = Font(bold=True)
        sheet.column_dimensions[sheet.cell(1, col).column_letter].width = {"text": 70, "title": 28, "notes": 30}.get(name, 20)
    sheet.freeze_panes = "A2"

    lists = book.create_sheet("Lists")
    lists.sheet_state = "hidden"
    for i, (name, values) in enumerate(dropdowns.items(), 1):
        for r, value in enumerate(values, 1):
            lists.cell(r, i, value)
        source = lists.cell(1, i).column_letter
        rule = DataValidation(type="list", formula1=f"Lists!${source}$1:${source}${len(values)}",
                              allow_blank=True, showErrorMessage=True,
                              errorTitle="Not in the list", error="Please pick a value from the list.")
        sheet.add_data_validation(rule)
        letter = sheet.cell(1, columns.index(name) + 1).column_letter
        rule.add(f"{letter}2:{letter}{len(rows) + 1}")
        for r in range(2, len(rows) + 2):
            sheet[f"{letter}{r}"].fill = PatternFill("solid", fgColor="FFF9DB")

    notes = book.create_sheet("Guide", 0)
    notes.column_dimensions["A"].width = 110
    for line in guide:
        notes.append([line])
    book.active = 0
    book.save(path)


def make_sheets(reviews: list[dict], profile: Profile, labelers: list[str], out_dir: Path) -> list[Path]:
    """Each labeller gets the same reviews in a different order, with no model output."""
    if len({name.strip().lower() for name in labelers}) != 2:
        raise EvaluationError("Give two different labellers")
    paths = [out_dir / f"labels_{name}.xlsx" for name in labelers]
    existing = [p.name for p in paths if p.exists()]
    if existing:
        raise EvaluationError(f"Will not overwrite existing labels: {', '.join(existing)}")
    out_dir.mkdir(parents=True, exist_ok=True)
    columns = ["review_id", "rating", "title", "text", *FIELDS, "notes"]
    rows = [{**r, "review_id": r["id"]} for r in reviews]
    for name, path in zip(labelers, paths):
        shuffled = random.Random(name).sample(rows, len(rows))
        write_workbook(path, shuffled, columns, allowed_values(profile), GUIDE)
    return paths


def read_labels(path: str, profile: Profile, suffix: str = "") -> pd.DataFrame:
    """Read completed labels. Blank or unknown values stop the evaluation."""
    sheet = load_workbook(path, read_only=True, data_only=True)["Labels"]
    header, *body = sheet.iter_rows(values_only=True)
    df = pd.DataFrame(body, columns=header).dropna(subset=["review_id"])
    df["review_id"] = df["review_id"].astype(str)
    df = df.set_index("review_id")
    if not df.index.is_unique:
        raise EvaluationError(f"{Path(path).name}: a review ID appears twice")

    problems, out = [], pd.DataFrame(index=df.index)
    for name, values in allowed_values(profile).items():
        if name + suffix not in df:
            raise EvaluationError(f"{Path(path).name}: missing column {name + suffix}")
        column = df[name + suffix]
        problems += [f"{rid} {name}: {'blank' if pd.isna(v) else repr(v)}" for rid, v in column.items() if v not in values]
        out[name] = column.map({"Yes": True, "No": False}) if name == "has_property_damage" else column
    if problems:
        raise EvaluationError(f"{Path(path).name}: {len(problems)} labels are blank or not in the list, for example "
                              + "; ".join(problems[:5]))
    return out


# =============================================================================
# REFERENCE LABELS
# =============================================================================

def cohen_kappa(a: pd.Series, b: pd.Series) -> float:
    """Agreement beyond chance. NaN when both used a single identical label."""
    observed = (a == b).mean()
    expected = sum((a == v).mean() * (b == v).mean() for v in set(a) | set(b))
    return float("nan") if expected == 1 else (observed - expected) / (1 - expected)


def load_pair(paths: list[str], profile: Profile) -> tuple[pd.DataFrame, pd.DataFrame]:
    if Path(paths[0]).resolve() == Path(paths[1]).resolve():
        raise EvaluationError("The two label files are the same file")
    a, b = (read_labels(p, profile) for p in paths)
    if set(a.index) != set(b.index):
        raise EvaluationError("The two label files do not cover the same reviews")
    return a, b.loc[a.index]


def agreement_table(a: pd.DataFrame, b: pd.DataFrame) -> list[dict]:
    return [{"field": f, "agree": float((a[f] == b[f]).mean()), "kappa": cohen_kappa(a[f], b[f])} for f in FIELDS]


def human_reference(paths: list[str], adjudicated: str | None, profile: Profile) -> tuple[pd.DataFrame, list[dict]]:
    """Keep labels both people chose. Every disagreement must have been settled."""
    a, b = load_pair(paths, profile)
    gold, differs = a.copy(), (a != b).any(axis=1)
    if differs.any():
        if not adjudicated:
            raise EvaluationError(f"{differs.sum()} reviews have disagreements. Run 'agree', settle them, "
                                  "then pass --adjudicated")
        final = read_labels(adjudicated, profile, suffix="_final")
        missing = set(gold.index[differs]) - set(final.index)
        if missing:
            raise EvaluationError(f"Not settled: {', '.join(sorted(missing)[:5])}")
        for name in FIELDS:
            rows = a.index[a[name] != b[name]]
            gold.loc[rows, name] = final.loc[rows, name]
    return gold, agreement_table(a, b)


def intended_reference(path: str, profile: Profile) -> pd.DataFrame:
    """Read the expected_* columns that ship with a synthetic sample."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    wanted = {"expected_issue_type": "issue_type", "expected_component": "component",
              "expected_severity": "severity", "expected_property_damage": "has_property_damage"}
    if missing := {"review_id", *wanted} - set(df.columns):
        raise EvaluationError(f"{Path(path).name}: missing columns {', '.join(sorted(missing))}")
    if not df.review_id.is_unique:
        raise EvaluationError(f"{Path(path).name}: a review ID appears twice")
    df = df.set_index("review_id")[list(wanted)].rename(columns=wanted)
    df["has_property_damage"] = df["has_property_damage"].map({"true": True, "false": False})
    for name, values in {**allowed_values(profile), "has_property_damage": [True, False]}.items():
        if not df[name].isin(values).all():
            raise EvaluationError(f"{Path(path).name}: {name} has values outside the profile")
    return df


# =============================================================================
# SYSTEM OUTPUTS
# =============================================================================

def load_predictions(paths: list[str], profile: Profile) -> tuple[dict[str, dict], str]:
    """Read classifier.py output. Several files are allowed, from one model and profile."""
    results, models = {}, set()
    for path in paths:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data["metadata"]["profile"] != profile.name:
            raise EvaluationError(f"{Path(path).name} used profile {data['metadata']['profile']}, not {profile.name}")
        models.add(data["metadata"]["model"])
        for r in data["results"]:
            if r["review_id"] in results:
                raise EvaluationError(f"Review {r['review_id']} was predicted twice")
            results[r["review_id"]] = r
    if len(models) != 1:
        raise EvaluationError(f"Predictions mix models: {', '.join(sorted(models))}")
    return results, models.pop()


def system_outputs(predictions: dict[str, dict], ids: list[str], profile: Profile) -> dict[str, pd.DataFrame]:
    """Rebuild all three systems from one LLM answer per review, using the current rules.

    So the comparison is paired, and rule changes do not need a new LLM run.
    A review the LLM failed on counts as wrong for 'llm' and uses the rules for 'hybrid'.
    """
    if missing := [i for i in ids if i not in predictions]:
        raise EvaluationError(f"{len(missing)} labelled reviews have no prediction, for example {', '.join(missing[:5])}")
    analyzer, schema = EnhancedAnalyzer(profile), build_schema(profile)
    rows = {s: {} for s in SYSTEMS}
    for rid in ids:
        p = predictions[rid]
        analysis = analyzer.analyze({"id": rid, **{k: p[k] for k in ("title", "text", "rating", "date")}})
        rows["rules"][rid] = ReviewClassifier._rule_values(analysis)
        if p["status"] == OK:
            answer = schema.model_validate_json(p["raw_response"]).model_dump()
            rows["llm"][rid] = dict(answer)
            ReviewClassifier._apply_rules(answer, analysis)
            rows["hybrid"][rid] = answer
        else:
            rows["llm"][rid] = dict.fromkeys(FIELDS)
            rows["hybrid"][rid] = rows["rules"][rid]
    return {s: pd.DataFrame.from_dict(rows[s], orient="index")[FIELDS] for s in SYSTEMS}


# =============================================================================
# SCORES
# =============================================================================

def bootstrap_ci(values: np.ndarray, seed: int = 0) -> tuple[float, float]:
    """95% interval for a mean, resampling reviews."""
    values = np.asarray(values, dtype=float)
    picks = np.random.default_rng(seed).integers(0, len(values), (RESAMPLES, len(values)))
    low, high = np.percentile(values[picks].mean(axis=1), [2.5, 97.5])
    return float(low), float(high)


def macro_f1(gold: pd.Series, pred: pd.Series) -> float:
    """Average F1 over the labels used in the reference, so rare labels count equally."""
    scores = []
    for label in set(gold):
        hit = ((gold == label) & (pred == label)).sum()
        scores.append(2 * hit / ((gold == label).sum() + (pred == label).sum()))
    return float(np.mean(scores))


def detection(gold: pd.Series, pred: pd.Series, positive) -> dict:
    actual, flagged = gold == positive, pred == positive
    return {"actual": int(actual.sum()), "caught": int((actual & flagged).sum()),
            "false_alarms": int((flagged & ~actual).sum()), "missed_ids": list(gold.index[actual & ~flagged])}


def score(gold: pd.DataFrame, outputs: dict[str, pd.DataFrame]) -> dict:
    correct = {s: {f: (outputs[s][f] == gold[f]).to_numpy() for f in FIELDS} for s in SYSTEMS}
    fields = {}
    for f in FIELDS:
        change = correct["hybrid"][f].astype(int) - correct["llm"][f].astype(int)
        fields[f] = {
            "always_most_common": float(gold[f].value_counts(normalize=True).iloc[0]),
            **{s: {"accuracy": float(correct[s][f].mean()), "ci95": bootstrap_ci(correct[s][f]),
                   "macro_f1": macro_f1(gold[f], outputs[s][f])} for s in SYSTEMS},
            "hybrid_vs_llm": {"difference": float(change.mean()), "ci95": bootstrap_ci(change),
                              "fixed": int((change > 0).sum()), "broken": int((change < 0).sum())},
        }
    return {
        "reviews": len(gold),
        "fields": fields,
        "safety": {
            "Critical severity": {s: detection(gold["severity"], outputs[s]["severity"], "Critical") for s in SYSTEMS},
            "Property damage": {s: detection(gold["has_property_damage"], outputs[s]["has_property_damage"], True)
                                for s in SYSTEMS},
        },
    }


def verdict(change: dict) -> str:
    low, high = change["ci95"]
    return "hybrid better" if low > 0 else "hybrid worse" if high < 0 else "no clear difference"


def render_report(scores: dict, model: str, profile: Profile, reference: str, human: list[dict] | None,
                  llm_failures: int) -> str:
    def pct(x):
        return f"{100 * x:.0f}%"

    lines = [
        "# Rules, LLM and hybrid compared", "",
        f"- Date: {date.today().isoformat()}", f"- Reviews: {scores['reviews']}", f"- Model: {model}",
        f"- Profile: {profile.name}", f"- LLM failures: {llm_failures} (counted as wrong for the LLM)",
        f"- Reference: {reference}", "",
    ]
    if human:
        lines += ["## How often the two labellers agreed", "",
                  "Low agreement means the question itself is unclear, so scores on that field mean less.", "",
                  "| Field | Agreement | Cohen's kappa |", "|---|---|---|",
                  *[f"| {h['field']} | {pct(h['agree'])} | {h['kappa']:.2f} |" for h in human], ""]
    lines += ["## Accuracy", "", "Brackets show the 95% interval. 'Most common' is the score for always guessing the "
              "most frequent label.", "", "| Field | Most common | Rules | LLM | Hybrid |", "|---|---|---|---|---|"]
    for f, r in scores["fields"].items():
        cells = [f"{pct(r[s]['accuracy'])} ({pct(r[s]['ci95'][0])}–{pct(r[s]['ci95'][1])})" for s in SYSTEMS]
        lines.append(f"| {f} | {pct(r['always_most_common'])} | {' | '.join(cells)} |")
    lines += ["", "Macro-F1, which weights rare labels equally:", "", "| Field | Rules | LLM | Hybrid |", "|---|---|---|---|",
              *[f"| {f} | {' | '.join(format(r[s]['macro_f1'], '.2f') for s in SYSTEMS)} |"
                for f, r in scores["fields"].items()],
              "", "## Do the rules help the LLM?", "",
              "| Field | Fixed by rules | Broken by rules | Change (95% interval) | Verdict |", "|---|---|---|---|---|"]
    for f, r in scores["fields"].items():
        c = r["hybrid_vs_llm"]
        lines.append(f"| {f} | {c['fixed']} | {c['broken']} | {100 * c['difference']:+.0f} points "
                     f"({100 * c['ci95'][0]:+.0f} to {100 * c['ci95'][1]:+.0f}) | {verdict(c)} |")
    lines += ["", "## Safety cases", "", "| Case | System | Caught | Missed | False alarms |", "|---|---|---|---|---|"]
    for case, by_system in scores["safety"].items():
        for s in SYSTEMS:
            d = by_system[s]
            missed = ", ".join(d["missed_ids"][:10]) + (" …" if len(d["missed_ids"]) > 10 else "")
            lines.append(f"| {case} | {s} | {d['caught']} of {d['actual']} | {missed or 'none'} | {d['false_alarms']} |")
    return "\n".join(lines) + "\n"


# =============================================================================
# COMMANDS
# =============================================================================

def cmd_sheets(args, profile):
    reviews, _ = load_reviews(args.input)
    if len({r["id"] for r in reviews}) != len(reviews):
        raise EvaluationError("Review IDs must be unique")
    for path in make_sheets(reviews, profile, args.labelers, Path(args.output)):
        print(f"✓ {path}")


def cmd_agree(args, profile):
    a, b = load_pair(args.labels, profile)
    for row in agreement_table(a, b):
        print(f"{row['field']:22s} agree {row['agree']:.0%}   kappa {row['kappa']:.2f}")
    differs = (a != b).any(axis=1)
    if not differs.any():
        print("✓ No disagreements to settle")
        return
    out = Path(args.output)
    if out.exists():
        raise EvaluationError(f"Will not overwrite {out}")
    source = pd.read_excel(args.labels[0], sheet_name="Labels", dtype=str, keep_default_na=False).set_index("review_id")
    yes_no = {True: "Yes", False: "No"}
    rows = []
    for rid in a.index[differs]:
        row = {"review_id": rid, "title": source.loc[rid, "title"], "text": source.loc[rid, "text"]}
        for f in FIELDS:
            first, second = (yes_no.get(v, v) if f == "has_property_damage" else v for v in (a.loc[rid, f], b.loc[rid, f]))
            row |= {f"{f}_1": first, f"{f}_2": second, f"{f}_final": first if first == second else None}
        rows.append(row)
    columns = ["review_id", "title", "text", *[f"{f}_{s}" for f in FIELDS for s in ("1", "2", "final")]]
    write_workbook(out, rows, columns, {f"{f}_final": v for f, v in allowed_values(profile).items()},
                   ["Settle each blank yellow cell together. Agreed values are already filled in.", "", *GUIDE[3:-2]])
    print(f"✓ {differs.sum()} reviews to settle in {out}")


def cmd_compare(args, profile):
    if args.intended:
        gold, human = intended_reference(args.intended, profile), None
        reference = ("**intended labels written by the author of the synthetic reviews, not by people reading them.** "
                     "This shows that the comparison works. It is not evidence of accuracy on real reviews.")
    else:
        gold, human = human_reference(args.human, args.adjudicated, profile)
        reference = "labels from two people, with disagreements settled"
    predictions, model = load_predictions(args.predictions, profile)
    outputs = system_outputs(predictions, list(gold.index), profile)
    scores = score(gold, outputs)
    failures = sum(predictions[i]["status"] != OK for i in gold.index)
    report = render_report(scores, model, profile, reference, human, failures)
    Path(args.output).write_text(report, encoding="utf-8", newline="\n")
    print(report)
    print(f"✓ Saved {args.output}")


def main() -> int:
    use_utf8_output()
    parser = argparse.ArgumentParser(description="Compare rules, LLM and hybrid against reference labels")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, func, text):
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument("--profile", required=True, help=f"Product profile: {', '.join(available_profiles())}, or a .toml path")
        sub.set_defaults(func=func)
        return sub

    sheets = add("sheets", cmd_sheets, "Make one blind labelling workbook per labeller")
    sheets.add_argument("-i", "--input", required=True, help="Reviews to label (CSV or JSON)")
    sheets.add_argument("--labelers", nargs=2, required=True, metavar="NAME")
    sheets.add_argument("-o", "--output", default="labeling", help="Folder for the workbooks")

    agree = add("agree", cmd_agree, "Measure agreement and list disagreements to settle")
    agree.add_argument("labels", nargs=2, help="The two completed workbooks")
    agree.add_argument("-o", "--output", default="labeling/adjudication.xlsx")

    compare = add("compare", cmd_compare, "Score rules, LLM and hybrid")
    compare.add_argument("--predictions", nargs="+", required=True, help="Output of classifier.py")
    source = compare.add_mutually_exclusive_group(required=True)
    source.add_argument("--human", nargs=2, metavar="WORKBOOK", help="The two completed workbooks")
    source.add_argument("--intended", metavar="CSV", help="Synthetic sample with expected_* columns")
    compare.add_argument("--adjudicated", help="The settled disagreements workbook")
    compare.add_argument("-o", "--output", default="evaluation_report.md")

    args = parser.parse_args()
    try:
        args.func(args, load_profile(args.profile))
    except (OSError, ValueError, KeyError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
