#Code for calculating code coverages across all the tasks
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
import unittest

import pandas as pd


models = ["manual", "openai", "deepseek", "gemma", "Mistral", "amazon"]
tasks = [
    "task1_unique_brands", "task2_get_average_price", "task3_get_min_attribute",
    "task4_get_reading_duration", "task5_validate_contact_form",
    "task6_validate_password", "task7_product_list_live_v", "task8_slugify",
    "task9_product_cache_get",
]
coverage_statuses = ("completed", "tests_failed")


def source_file(base, task, run, model, test=False):
    if model == "manual":
        name = "tests.py" if test else "implementation_manual.py"
        return base / "src" / tasks[task - 1] / name
    tree = base / ("generated_tests" if test else "results")
    folder = next(p for p in tree.iterdir() if p.name.lower() == model.lower())
    name = f"run_{run:02d}_test.py" if test else f"run_{run:02d}.py"
    return folder / f"task_{task}" / name


def measure():
    import coverage

    folder = Path.cwd()
    impl = folder / "implementation_manual.py"
    record = {
        "Coverage %": None, "Lines Covered": None, "Lines Total": None,
        "Lines Missing": None, "Tests Run": 0, "Status": "implementation_syntax_error",
        "Use in Averages": False, "Error Detail": "",
    }
    cov = coverage.Coverage(
        data_file=str(folder / ".coverage"), config_file=False,
        include=[str(impl)], branch=False,
    )
    started = False
    sys.path.insert(0, str(folder))
    sys.dont_write_bytecode = True
    try:
        compile(impl.read_bytes(), str(impl), "exec")
        record["Status"] = "test_syntax_error"
        compile((folder / "test_module.py").read_bytes(), "test_module.py", "exec")
        cov.start()
        started = True
        record["Status"] = "test_import_error"
        module = importlib.import_module("test_module")
        record["Status"] = "test_load_error"
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromModule(module)
        if loader.errors:
            raise RuntimeError("\n".join(loader.errors))
        record["Status"] = "test_runner_error"
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        record["Tests Run"] = result.testsRun
        if any(not isinstance(test, unittest.TestCase) for test, error in result.errors):
            record["Status"] = "test_fixture_error"
        elif result.testsRun == 0:
            record["Status"] = "no_tests"
        else:
            record["Status"] = "completed" if result.wasSuccessful() else "tests_failed"
    except BaseException:
        record["Error Detail"] = traceback.format_exc()
        print(record["Error Detail"], file=sys.stderr)
    finally:
        if started:
            try:
                cov.stop()
                cov.save()
                measured = {
                    os.path.normcase(str(Path(p).resolve()))
                    for p in cov.get_data().measured_files()
                }
                if os.path.normcase(str(impl.resolve())) in measured:
                    _, lines, _, missing, _ = cov.analysis2(str(impl))
                    record["Lines Total"] = len(lines)
                    record["Lines Missing"] = len(missing)
                    record["Lines Covered"] = len(lines) - len(missing)
                    if lines:
                        record["Coverage %"] = 100 * (len(lines) - len(missing)) / len(lines)
                    cov.json_report(morfs=[str(impl)], outfile=str(folder / "coverage.json"))
                if record["Status"] in coverage_statuses and record["Coverage %"] is None:
                    record["Status"] = "coverage_unavailable"
            except BaseException:
                record["Error Detail"] += traceback.format_exc()
                if record["Status"] in coverage_statuses:
                    record["Status"] = "coverage_error"
        record["Use in Averages"] = (
            record["Status"] in coverage_statuses and record["Coverage %"] is not None
        )
        (folder / "result.json").write_text(json.dumps(record), encoding="utf-8")
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)


def run_case(base, out, task, run, impl, test, timeout=120):
    row = {
        "Task": task, "Task Name": tasks[task - 1], "Run": run,
        "Impl LLM": impl, "Test LLM": test, "Coverage %": None,
        "Use in Averages": False, "Status": "missing_file", "Error Detail": "",
    }
    folder = out / "evidence" / f"task_{task}_run_{run:02d}_impl_{impl}_tests_{test}"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(source_file(base, task, run, impl), folder / "implementation_manual.py")
        shutil.copyfile(source_file(base, task, run, test, True), folder / "test_module.py")
    except (OSError, StopIteration) as error:
        row["Error Detail"] = str(error)
        return row
    with (folder / "execution.log").open("w", encoding="utf-8") as log:
        try:
            process = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--worker"],
                cwd=folder, stdout=log, stderr=log, timeout=timeout,
            )
            if process.returncode == 0 and (folder / "result.json").exists():
                row.update(json.loads((folder / "result.json").read_text(encoding="utf-8")))
            else:
                row["Status"] = "worker_error"
        except subprocess.TimeoutExpired:
            row["Status"] = "timeout"
    return row


def save_tables(data, out):
    data = data.copy()
    data["Complexity"] = pd.cut(
        pd.to_numeric(data["Task"], errors="raise"),
        bins=[0, 4, 7, 9], labels=["Simple", "Medium", "Complex"],
    )

    repeated_manual = (
        data["Test LLM"].str.strip().str.lower().eq("manual")
        & data["Impl LLM"].str.strip().str.lower().eq("manual")
        & pd.to_numeric(data["Run"], errors="raise").ne(1)
    )
    eligible = data["Use in Averages"].astype(str).str.lower().eq("true")
    data["Use in Averages"] = eligible & ~repeated_manual
    used = data.loc[data["Use in Averages"]].copy()
    used["Coverage %"] = pd.to_numeric(used["Coverage %"], errors="raise")

    columns = {"mean": "Mean Coverage %", "std": "Std Dev", "count": "Measurements Used"}
    stats = ["mean", "std", "count"]
    pairs = (
        used.groupby(["Task", "Complexity", "Impl LLM", "Test LLM"], observed=True)["Coverage %"]
        .agg(stats).rename(columns=columns).reset_index()
    )
    summary = (
        used.groupby(["Complexity", "Test LLM"], observed=True)["Coverage %"]
        .agg(stats).rename(columns=columns).reset_index()
    )
    complexity = (
        used.groupby("Complexity", observed=True)["Coverage %"]
        .agg(stats).rename(columns=columns).reset_index()
    )
    errors = data.loc[~data["Status"].isin(coverage_statuses) | data["Coverage %"].isna()]

    with TemporaryDirectory(dir=out) as staging:
        csv_path = Path(staging) / "measurements.csv"
        workbook_path = Path(staging) / "coverage_matrix.xlsx"
        data.to_csv(csv_path, index=False, encoding="utf-8-sig")
        with pd.ExcelWriter(workbook_path, engine="openpyxl") as writer:
            data.to_excel(writer, sheet_name="All Measurements", index=False)
            pairs.to_excel(writer, sheet_name="Mean by LLM Pair", index=False)
            summary.to_excel(writer, sheet_name="Mean by Test and Complexity", index=False)
            complexity.to_excel(writer, sheet_name="Mean by Complexity", index=False)
            errors.to_excel(writer, sheet_name="Execution Errors", index=False)
        workbook_path.replace(out / workbook_path.name)
        csv_path.replace(out / csv_path.name)

    print("Coverage measurements used:", len(used))
    print(complexity.to_string(index=False))


def main():
    args = sys.argv[1:]
    summarise = "--summarise" in args
    paths = [arg for arg in args if arg != "--summarise"]

    base = Path(paths[0]).resolve() if paths else Path(__file__).resolve().parent
    out = base / "coverage_results_simple"
    out.mkdir(exist_ok=True)

    if summarise:
        save_tables(pd.read_csv(out / "measurements.csv"), out)
    else:
        rows = []
        try:
            for task in range(1, 10):
                for run in range(1, 11):
                    for impl in models:
                        for test in models:
                            row = run_case(base, out, task, run, impl, test)
                            rows.append(row)
                            print(len(rows), "/ 3240", task, run, impl, test, row["Status"], flush=True)
        finally:
            if rows:
                save_tables(pd.DataFrame(rows), out)
    print("Saved to:", out)


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        measure()
    else:
        main()
