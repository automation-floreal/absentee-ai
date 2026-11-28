"""
run_pipeline.py — the whole job that GitHub Actions runs.

  1. First run: if there is no punch history yet and demo mode is on,
     generate the synthetic test data (generate_test_data.py).
  2. Demo auto-extend (optional, config demo.auto_extend): add synthetic
     punches up to yesterday as an incoming file.
  3. Ingest everything in data/incoming/ (validate, merge, dedupe).
  4. Train all 8 models, backtest them and write docs/data/*.json.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_config, paths  # noqa: E402


def main():
    t0 = time.time()
    cfg = load_config()
    demo = cfg.get("demo", {})
    has_history = any(paths.punches_dir.glob("*.csv.gz"))
    if not has_history:
        if demo.get("enabled"):
            print("== No punch history found: generating synthetic test data")
            import generate_test_data
            generate_test_data.bootstrap(cfg)
        elif not any(paths.incoming.glob("punch*.csv")):
            sys.exit("No punch history and demo mode is off: upload a punch file first.")
    elif demo.get("enabled") and demo.get("auto_extend"):
        print("== Demo auto-extend")
        import generate_test_data
        generate_test_data.next_file(cfg, None, paths.incoming)

    print("== Ingest")
    import ingest
    ingest.run_ingest()

    print("== Train, backtest, export")
    import train_predict
    train_predict.main()
    print(f"== Pipeline finished in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
