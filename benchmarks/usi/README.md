# USI-Bench

USI-Bench v1.0.0 evaluates underwater visual understanding and spatial reasoning on 6,525 questions across 230 images. Run the commands below from the repository root. For the test set breakdown, see [Subsets and tasks](docs/DATA.md).

| Main | Visibility (blue) | Coral (bleached) |
| :---: | :---: | :---: |
| <a href="https://wotwoker.github.io/USI-brain/benchmarks/usi/gallery/#image_0002"><img src="data/benchmark/images/image_0002.jpg" width="165" alt="Fish swimming among coral on a colorful reef"></a> | <a href="https://wotwoker.github.io/USI-brain/benchmarks/usi/gallery/#image_0204"><img src="data/benchmark/images/image_0204.jpg" width="165" alt="Two scuba divers above the seabed in blue water"></a> | <a href="https://wotwoker.github.io/USI-brain/benchmarks/usi/gallery/#image_0221"><img src="data/benchmark/images/image_0221.jpg" width="165" alt="Overhead reef survey photograph with pale coral colonies"></a> |

[Browse all 230 images](https://wotwoker.github.io/USI-brain/benchmarks/usi/gallery/) · [Image index](data/image_manifest.csv) · [Image credits](docs/image-licenses/README.md)

## Set up the environment

Use Python 3.10 or later. The evaluation client can run on a CPU when the model and judge are served through APIs.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r benchmarks/usi/requirements.txt
```

On Windows PowerShell, activate the environment with `.\.venv\Scripts\Activate.ps1`.

## Prepare the images

A clone includes 120 images. Run the downloader to fetch the remaining 110 RUOD images, then validate the full set.

```bash
python benchmarks/usi/download_images.py
python benchmarks/usi/validate_benchmark.py
```

The validator checks each image against its recorded checksum and matches questions to images and reference answers. For offline setup with existing source files, see [Image sources and offline setup](docs/IMAGES.md).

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
