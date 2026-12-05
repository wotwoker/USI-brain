# USI-Bench

USI-Bench v1.0.0 evaluates underwater visual understanding and spatial reasoning on 6,525 questions across 230 images. Run the commands below from the repository root. For the test set breakdown, see [Subsets and tasks](docs/DATA.md).

## Set up the environment

Use Python 3.10 or later. The evaluation client can run on a CPU when the model and judge are served through APIs.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r benchmarks/usi/requirements.txt
```

On Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`.

## Prepare the images

Get the source images and arrange them as shown in [Image sources and setup](docs/IMAGES.md). Prepare and verify your local copy with the following commands.

```bash
python benchmarks/usi/prepare_images.py --source-root /path/to/source-images
python benchmarks/usi/validate_benchmark.py --data-dir benchmarks/usi/data
```

Validation checks all 230 image files against the manifest and verifies the links between images, questions and reference answers. On a fresh clone, add `--indexes-only` to the validation command to check the indexes before downloading images.

## Generate predictions

Set the following variables in the environment used by the client. The example commands use OpenAI-compatible endpoints that accept images.

| Service | API base URL | Model or deployment name | Credential |
| --- | --- | --- | --- |
| Model being evaluated | `USI_BASE_URL` | `USI_MODEL` | `OPENAI_API_KEY` |
| Judge for open-ended responses | `JUDGE_BASE_URL` | `JUDGE_MODEL` | `JUDGE_API_KEY` |

```bash
python benchmarks/usi/benchmark_inference.py \
  --dataset benchmarks/usi/data/inputs.jsonl \
  --backend openai-compatible \
  --output outputs/model_predictions.jsonl
```

Choose a separate output file for each model. If you already have predictions, you can go straight to evaluation. Supply a UTF-8 JSONL file with one record per question, containing its original `id` and the model’s response as a `prediction` string.

## Evaluate and report

```bash
python benchmarks/usi/benchmark_evaluate.py \
  --dataset benchmarks/usi/data/ground_truth.jsonl \
  --predictions outputs/model_predictions.jsonl \
  --judge-backend openai-compatible \
  --summary-output outputs/model_summary.json \
  --details-output outputs/model_details.jsonl
```

The summary reports coverage and scores by task. The details file contains one record per evaluated question. The commands above evaluate the full test split using the configured judge. Check that all 6,525 questions have predictions.

For a subset result, add the same `--subsets` option to inference and evaluation, for example `--subsets visibility` (646 questions). Valid subset names are `main`, `visibility` and `coral`. Use a separate output filename for the subset and report its name, benchmark version, code revision, model and judge with the score.

The table generator exports the 15 reporting columns as Markdown and CSV.

```bash
python benchmarks/usi/benchmark_make_model_table.py --model-summary "MyModel=outputs/model_summary.json"
```
