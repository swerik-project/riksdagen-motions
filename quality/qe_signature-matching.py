#!/usr/bin/env python3
"""
Estimate motion signature matching quality against manually annotated signees.

The estimator compares the gold-standard IDs in
``quality/data/qe_motion_id_signee.csv`` with ``who`` IDs on
``item type="signature"`` elements. It writes records-style versioned decade
estimates plus diagnostic TSVs for missed and extra signatures.
"""
import json
import os
import re
from pathlib import Path
import matplotlib.pyplot as plt
import pandas as pd
import polars as pl
from pyriksdagen.io import parse_tei
from pyriksdagen.utils import get_data_location, infer_metadata
from sklearn.metrics import precision_recall_fscore_support
from trainerlog import get_logger
import seaborn as sns
import argparse
import subprocess
import tqdm

REPO = Path(__file__).resolve().parents[1]
LOGGER = get_logger(name="qe-signature-matching")
SIGNEE_COLUMN = "SWERIK_ID_MPs_signee"
SWERIK_ID_RE = re.compile(r"^i-[A-Za-z0-9]+$")


def split_refs(value):
    if value is None:
        return []
    return value.replace(";", " ").split()


def precision_recall_f1_jaccard(tp, fp, fn):
    if fp + fn == 0:
        return 1.0, 1.0, 1.0, 1.0
    if tp == 0:
        return 0.0, 0.0, 0.0, 0.0

    precision, recall = tp / (tp + fp), tp / (tp + fn)
    f1_score = 2 * tp / (2 * tp + fp + fn)
    jaccard = tp / (tp + fp + fn)

    return precision, recall, f1_score, jaccard


def motion_path(motion):
    motion = str(motion).strip()
    for marker in ("/blob/main/", "/blob/dev/"):
        if marker in motion:
            return motion.split(marker, 1)[1]
    return "data/" + motion.split("/data/", 1)[1] if "/data/" in motion else motion


def parliament_year(path):
    metadata = infer_metadata(path)
    sitting = metadata.get("sitting")
    year = sitting if sitting is not None else metadata["year"]
    if year is None:
        raise ValueError(f"Could not infer a parliament year from {path}")
    return str(year)


def default_person_data():
    candidates = [REPO.parent / "riksdagen-persons" / "data"]
    if os.environ.get("METADATA_PATH"):
        candidates.insert(0, Path(get_data_location("metadata")))
    for path in candidates:
        if (path / "person.csv").exists():
            return path.resolve()
    raise FileNotFoundError("Could not find riksdagen-persons/data/person.csv")


def person_tables(person_data):
    persons = pl.read_csv(person_data / "person.csv", columns=["person_id"])
    names = pl.read_csv(
        person_data / "name.csv",
        columns=["person_id", "name", "primary_name"],
        schema_overrides={"primary_name": pl.Boolean},
    )
    primary = names.filter(pl.col("primary_name")).unique(
        subset="person_id", keep="first", maintain_order=True,
    )
    return set(persons["person_id"]), dict(primary.select("person_id", "name").iter_rows())

def parse_refs(refs):
    ids, bad, unknown = set(), set(), 0
    for ref in refs:
        if ref in {"unknown", "#unknown"} or ref.startswith("r-"):
            unknown += 1
            continue
        ref = ref[1:] if ref.startswith("#") else ref
        ids.add(ref) if SWERIK_ID_RE.fullmatch(ref) else bad.add(ref)
    return ids, unknown, bad


def xml_signees(path):
    out = dict(body_ids=set(),
            metadata_ids=set(),
            unknown_signature_count=0,
            missing_who_count=0,
            non_swerik_who_values=set(),
            metadata_placeholder_count=0,
            metadata_non_swerik_values=set(),
            signature_item_count=0,
            xml_read_error="")

    root, ns = parse_tei(str(path))

    tei, body_refs, metadata_refs = ns["tei_ns"], [], []
    out["body_ids"] = []
    signatureBlocks = root.findall(f".//{tei}signatureBlock")
    for signatureBlock in signatureBlocks:
        body_refs = []
        signatures = signatureBlock.findall(f".//{tei}item[@type=\"signature\"]")
        for item in signatures:
            refs = split_refs(item.get("who"))
            out["missing_who_count"] += int(not refs)
            body_refs.extend(refs)

        body_ids, unknown_signature_count, non_swerik_who_values = parse_refs(body_refs)
        if len(body_ids) >= 1:
            out["body_ids"].append(body_ids)

    for idno in root.findall(f".//{tei}particDesc/{tei}listPerson/{tei}person/{tei}idno"):
        metadata_refs.extend(split_refs(idno.text))

    out["metadata_ids"], out["metadata_placeholder_count"], out["metadata_non_swerik_values"] = parse_refs(metadata_refs)
    return out


def comparison_rows(sample, branches=[], tags=[]):
    rows = []

    versions = ["HEAD"] + branches + tags
    for version in versions:
        for row in tqdm.tqdm(sample.to_dicts()):
            path = motion_path(row["motion"])
            if version != "HEAD":
                command = ["git", "restore", "--source", version, path]
                out = subprocess.run(command)

            gold = {ref for ref in split_refs(row[SIGNEE_COLUMN]) if SWERIK_ID_RE.fullmatch(ref)}

            xml = xml_signees(REPO / path)
            
            precision, recall, f1_score, jaccard = 0.0, 0.0, 0.0, 0.0
            predsets = xml["body_ids"]
            no_sb = len(predsets) == 0 

            if len(predsets) == 0:
                predsets = [set()]
            for pred in predsets:
                tp, fp, fn = gold & pred, pred - gold, gold - pred
                current_f1 = precision_recall_f1_jaccard(len(tp), len(fp), len(fn))[2]
                if current_f1 >= f1_score:
                    precision, recall, f1_score, jaccard = precision_recall_f1_jaccard(len(tp), len(fp), len(fn))

            rows.append(dict(parliament_year=parliament_year(path), precision=precision, recall=recall, f1=f1_score, jaccard=jaccard, motion_path=path, version=version, no_sb=no_sb))

    return pl.DataFrame(rows)


def main(args):
    if len(args.branches + args.tags) >= 1:
        command = ["git", "diff", "--quiet", "--exit-code", "data"]
        out = subprocess.run(command)
        if out.returncode != 0:
            LOGGER.critical("Trying to alter data while having unstaged changes in data/. Add/stash/commit them before running! Exiting...")
            exit(1)

    estimate_path = REPO / "quality/estimates/signature-matching"
    sample_path = REPO / "quality/data/qe_motion_id_signee.csv"
    person_data = default_person_data()
    estimate_path.mkdir(parents=True, exist_ok=True)

    sample = pl.read_csv(sample_path)
    person_ids, primary_names = person_tables(person_data)
    comparison = comparison_rows(sample, branches=args.branches, tags=args.tags)
    if len(args.branches + args.tags) >= 1:
        LOGGER.info("Restore files in data/")
        command = ["git", "checkout", "data"]
        out = subprocess.run(command)

    comparison = comparison.with_columns((pl.col("f1") == 1.0).alias("exact_match"))
    comparison = comparison.with_columns((pl.col("f1") == 0.0).alias("no_match"))

    comparison = comparison.with_columns(((pl.col("parliament_year").cast(pl.Int64) // 10) * 10).alias("decade"))
    comparison = comparison.with_columns(pl.col("version").fill_null("HEAD"))

    comparison = comparison.drop("parliament_year", "motion_path")
    comparison = comparison.group_by("decade", "version").mean().sort("version", "decade")
    comparison = comparison.with_columns((pl.col("f1")/(1.0 - pl.col("no_match"))).alias("f1_no_misses"))

    comparison_plot_df = comparison
    if args.skip_head and len(args.branches + args.tags) >= 1:
        comparison_plot_df = comparison_plot_df.filter(pl.col("version") != "HEAD")

    sns.lineplot(comparison_plot_df.to_pandas(), x="decade", y=args.plot_metric, hue="version")
    plt.ylim(0.0, 1.0)
    plt.savefig(f"quality/estimates/signature-matching/{args.plot_metric}.png")
    if args.start is not None:
        comparison = comparison.filter(pl.col("decade") >= args.start)
    if args.end is not None:
        comparison = comparison.filter(pl.col("decade") <= args.end)

    comparison.write_csv("quality/estimates/signature-matching.csv")
    for version in ["HEAD"] + args.branches + args.tags:
        comparison_v = comparison.filter(pl.col("version") == version).drop("version")
        avg_exact_match = comparison_v["exact_match"].mean()
        avg_f1 = comparison_v["f1"].mean()
        avg_jaccard = comparison_v["jaccard"].mean()
        avg_no_match = comparison_v["no_match"].mean()
        LOGGER.train(f"Results:\n{comparison_v.head(10)}")
        LOGGER.train(f"\n{comparison_v.tail(len(comparison_v) -10)}")
        LOGGER.train(f"Avg exact match proportion (stratified by decade): {avg_exact_match}")
        LOGGER.train(f"Arg f_1 (stratified  by decade): {avg_f1}")
        LOGGER.train(f"Arg jaccard (stratified  by decade, 1920->): {avg_jaccard}")
        LOGGER.train(f"Avg no match proportion (stratified by decade): {avg_no_match}")

    plt.show()

if __name__ == "__main__":
    argparser = argparse.ArgumentParser(description=__doc__)
    argparser.add_argument("--start", "-s", type=int, default=None)
    argparser.add_argument("--end", "-e", type=int, default=None)
    argparser.add_argument("--skip_head", type=bool)
    argparser.add_argument("--plot_metric", type=str, default="exact_match", choices=["exact_match", "f1"])
    argparser.add_argument("--tags", type=str, nargs="+", default=[], help="Specific git tags that should be included in the quality estimation")
    argparser.add_argument("--branches", type=str, nargs="+", default=[], help="git branches that should be included in the quality estimation")
    args = argparser.parse_args()
    LOGGER.train(f"Args: {args}")
    main(args)
