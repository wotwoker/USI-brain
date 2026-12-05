# Prepare the benchmark images

Download the original JPEGs from the four datasets below. Extract the image files anywhere under one local directory, with enough space for the upstream archives you choose. The [image manifest](../data/image_manifest.csv) lists each of the 230 source filenames.

| Dataset | Benchmark images | Where to look |
| --- | ---: | --- |
| [RUOD](https://github.com/xiaoDetection/RUOD) | 110 | The original release is available from the authors. The [Hugging Face mirror](https://huggingface.co/datasets/Mortallll/RUOD) uses `coco/train/` for the manifest’s training images and `coco/val/` for its test, blur, color and light images. |
| [UIIS](https://huggingface.co/datasets/LiamLian0727/UIIS) | 80 | The original JPEGs are available individually under `train/` and `val/`. |
| [USIS10K](https://huggingface.co/datasets/LiamLian0727/USIS10K) | 30 | Extract the images from `USIS10K.zip`. The archive contains the `USIS10K/train/`, `USIS10K/val/` and `USIS10K/test/` directories. |
| [CoralVQA](https://huggingface.co/datasets/CoralReefData/CoralVQA) | 10 | The required JPEGs are at the root of `CoralVQA_Image.zip`. |

Run these commands from the root of this repository. Replace `/path/to/source-images` with the directory containing your extracted files.

```sh
python benchmarks/usi/prepare_images.py --source-root /path/to/source-images
python benchmarks/usi/validate_benchmark.py --data-dir benchmarks/usi/data
```

Preparation matches files by byte size and SHA-256 and copies the matching originals to `benchmarks/usi/data/benchmark/images/`. The upstream directory structure can vary. Resizing or recompressing a JPEG changes its checksum. You can rerun the command after adding missing originals. Existing images with matching checksums are reused.

Continue with the [evaluation guide](../README.md).
