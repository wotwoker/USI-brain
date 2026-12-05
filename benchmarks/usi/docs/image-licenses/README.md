# Image sources and credits

The [image manifest](../../data/image_manifest.csv) identifies each photograph by its original dataset, source filename and SHA-256. The benchmark uses the original file bytes and assigns an `image_####.jpg` filename. The counts below refer to the 120 files distributed with this repository.

| Source | Files | Original publication and image distribution |
| --- | ---: | --- |
| UIIS | 80 | Shijie Lian, Hua Li, Runmin Cong, Suqi Li, Wei Zhang and Sam Kwong. *WaterMask: Instance Segmentation for Underwater Imagery*, ICCV 2023. [Paper](https://openaccess.thecvf.com/content/ICCV2023/html/Lian_WaterMask_Instance_Segmentation_for_Underwater_Imagery_ICCV_2023_paper.html) · [Authors’ dataset and terms](https://huggingface.co/datasets/LiamLian0727/UIIS) |
| USIS10K | 30 | Shijie Lian, Ziyi Zhang, Hua Li, Wenjie Li, Laurence Tianruo Yang, Sam Kwong and Runmin Cong. *Diving into Underwater: Segment Anything Model Guided Underwater Salient Instance Segmentation and A Large-scale Dataset*, ICML 2024. [Paper](https://proceedings.mlr.press/v235/lian24c.html) · [Authors’ dataset and terms](https://huggingface.co/datasets/LiamLian0727/USIS10K) |
| CoralVQA | 10 | Hongyong Han, Wei Wang, Gaowei Zhang, Mingjie Li and Yi Wang. *CoralVQA: A Large-Scale Visual Question Answering Dataset for Coral Reef Image Understanding*, 2025. [Paper](https://arxiv.org/abs/2507.10449) · [Authors’ dataset and terms](https://huggingface.co/datasets/CoralReefData/CoralVQA) |

The authors’ UIIS and USIS10K dataset cards identify Apache License 2.0. Both collections incorporate imagery from earlier sources. Original credits, embedded metadata and applicable notices accompany the images. [Apache License 2.0](Apache-2.0.txt)

The ten CoralVQA images, `image_0221.jpg` through `image_0230.jpg`, are Atlantic reef photo-quadrats from the **XL Catlin Seaview Survey / Underwater Earth**. Their original quadrat IDs appear in the manifest’s `source_relative_path` column. The University of Queensland’s *Seaview Survey Photo-quadrat and Image Classification Dataset* (2019) credits Catherine Kim, Emma Kennedy, Erwin Alberto Rodriguez-Ramirez, Kristen Brown, Sebastian Lopez Marcano, Veronica Radice, Ove Hoegh-Guldberg and Sophie Dove. The dataset record specifies CC BY 3.0. [Original dataset](https://doi.org/10.14264/UQL.2019.930) · [Repository rights statement](https://researchdata.edu.au/seaview-survey-photo-classification-dataset/3369315) · [CC BY 3.0](CC-BY-3.0.txt)

The CoralVQA card’s **Licensing Information** section specifies CC BY-NC 4.0. Its metadata separately lists CC BY 4.0. This benchmark distributes its CoralVQA material for noncommercial research with attribution to both CoralVQA and the original survey. [CoralVQA licensing information](https://huggingface.co/datasets/CoralReefData/CoralVQA#licensing-information) · [CC BY-NC 4.0](CC-BY-NC-4.0.txt) · [CC BY 4.0](CC-BY-4.0.txt)

The remaining 110 images in the benchmark come from RUOD. The [image preparation guide](../IMAGES.md) links the upstream downloads and installation instructions. The original release credits Chenping Fu, Risheng Liu, Xin Fan, Puyang Chen, Hao Fu, Wanqi Yuan, Ming Zhu and Zhongxuan Luo. [RUOD author repository](https://github.com/dlut-dimt/RUOD)
