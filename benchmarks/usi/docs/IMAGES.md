# USI-Bench images

[Browse all 230 images](https://wotwoker.github.io/USI-brain/benchmarks/usi/gallery/) by subset or look up a benchmark ID in the [image index](../data/image_manifest.csv). The index gives each image’s dataset, original filename, benchmark path and SHA-256 checksum.

## Local evaluation

A clone includes 120 original images in [`data/benchmark/images/`](../data/benchmark/images/). From the repository root, run these commands to download the remaining images and validate the full set.

```sh
python benchmarks/usi/download_images.py
python benchmarks/usi/validate_benchmark.py
```

The downloader reuses images whose checksums match the index. If interrupted, rerun the same command.

| Dataset | Images | Availability |
| --- | ---: | --- |
| [UIIS](https://huggingface.co/datasets/LiamLian0727/UIIS) | 80 | Included in the repository |
| [USIS10K](https://huggingface.co/datasets/LiamLian0727/USIS10K) | 30 | Included in the repository |
| [CoralVQA](https://huggingface.co/datasets/CoralReefData/CoralVQA) | 10 | Included in the repository |
| [RUOD](https://github.com/dlut-dimt/RUOD) | 110 | The gallery and downloader use the [public mirror](https://huggingface.co/datasets/Mortallll/RUOD). |

See [image credits and terms](image-licenses/README.md) for attribution.

## Offline setup

If you already have the source files, extract them under a single directory. Keep their original bytes so the checksums match. Substitute that directory below.

```sh
python benchmarks/usi/prepare_images.py --source-root /path/to/source-images
python benchmarks/usi/validate_benchmark.py
```

Continue with the [evaluation guide](../README.md).
