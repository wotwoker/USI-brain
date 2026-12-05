# USI-Bench data reference

The v1.0.0 test split contains 230 distinct images and 6,525 question–answer pairs. Each question belongs to one image and has one task label.

## Image subsets

| Subset | Images | Questions | Image conditions |
| --- | ---: | ---: | --- |
| Main | 200 | 5,528 | Main evaluation set |
| Visibility | 20 | 646 | 10 blue-cast and 10 green-cast images |
| Coral | 10 | 351 | 5 bleached and 5 non-bleached images |
| **Total** | **230** | **6,525** | |

Subset and condition are image-level metadata. Use the question and image in the inference input when constructing a model request. Source IDs, filenames and checksums are available in the [image manifest](../data/image_manifest.csv).

## Tasks and capabilities

The files use 21 task labels across 18 task families. T1–T17 each have one label. T18 has four labels, T18-a through T18-d. For reporting, the paper organizes these labels into 15 columns across five capabilities. The mapping below follows the [table generator](../benchmark_make_model_table.py) and Table 3 of the [paper](../../../assets/USI_Brain__arxiv_.pdf).

| Group | Capability |
| --- | --- |
| B1 | Object Grounding and Understanding |
| B2 | 2D Relations and Layout |
| B3 | 3D Depth and Stratification |
| B4 | Degradation-aware Perception |
| B5 | Scene and Ecological Reasoning |

Counts in this table are questions. The [task index](../data/tasks.csv) provides a machine-readable list.

| Group | Reporting column | Label | Task | Main | Visibility | Coral | Total |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: |
| B1 | Identity | T1 | Object identification | 390 | 52 | 29 | 471 |
| B1 | Identity | T4 | Attribute description | 543 | 60 | 33 | 636 |
| B1 | Identity | T7 | Action recognition | 229 | 22 | 1 | 252 |
| B1 | Grounding | T2 | Visual grounding | 362 | 44 | 19 | 425 |
| B1 | Counting | T3 | Counting | 165 | 34 | 18 | 217 |
| B1 | Detection | T15 | Multi-instance detection | 217 | 26 | 10 | 253 |
| B1 | Captioning | T16 | Region description | 231 | 20 | 14 | 265 |
| B2 | Relation | T5 | Spatial relationships | 676 | 85 | 39 | 800 |
| B2 | Distance | T17 | Object-to-object distance | 276 | 43 | 20 | 339 |
| B3 | Depth | T14 | Relative depth and spatial layers | 226 | 20 | 25 | 271 |
| B3 | Viewpoint | T18-a | Camera viewpoint | 198 | 19 | 10 | 227 |
| B3 | Viewpoint | T18-b | Occlusion | 213 | 23 | 10 | 246 |
| B3 | Ordering | T18-c | Depth ordering | 261 | 29 | 5 | 295 |
| B3 | Foreground/background | T18-d | Foreground and background reasoning | 224 | 35 | 10 | 269 |
| B4 | Environment | T9 | Imaging conditions | 338 | 52 | 15 | 405 |
| B4 | Structure | T11 | Structural integrity | 184 | 20 | 11 | 215 |
| B5 | Scene | T6 | Scene description | 200 | 20 | 10 | 230 |
| B5 | Ecology | T10 | Ecological relationships | 208 | 21 | 14 | 243 |
| B5 | Ecology | T13 | Functional reasoning | 159 | 11 | 17 | 187 |
| B5 | Ecology | T8 | Health and bleaching status | 137 | 1 | 23 | 161 |
| B5 | Ecology | T12 | Growth conditions | 91 | 9 | 18 | 118 |
| | | | **Total** | **5,528** | **646** | **351** | **6,525** |

## Using the indexes

| File | Use |
| --- | --- |
| [inputs.jsonl](../data/inputs.jsonl) | Inference questions, image references and expected response formats. |
| [ground_truth.jsonl](../data/ground_truth.jsonl) | Reference answers for the evaluator. Join to predictions by question `id`. |
| [image_manifest.csv](../data/image_manifest.csv) | One row per `image_id` with its path, dimensions, source and checksum. |
| [image_qa_index.json](../data/image_qa_index.json) | Find all question IDs associated with an image. |
| [annotations.json](../data/annotations.json) | Complete question and answer records in conversation format. |
| [dataset_info.json](../data/dataset_info.json) | Release version, schema and checksums for the indexes. |

Image paths are relative to the image root declared in `dataset_info.json`. Several questions can use the same image. Keep each question’s original `id` when exporting predictions.

For bounding boxes, the origin is the top-left corner. Coordinates are normalized to 0–1000 independently along the horizontal and vertical axes. The default output for grounding and detection is `[x, y, width, height]`. For boxes embedded in a question, follow its `coordinate_format` field.
