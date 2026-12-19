# Speech samples

The four short audio files and their corresponding transcriptions come from the
[Google FLEURS test set](https://huggingface.co/datasets/google/fleurs) by Conneau et al.
([paper](https://arxiv.org/abs/2205.12446)). The dataset is licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The recordings were converted
to 16 kHz, 16-bit mono FLAC. Text is from the raw transcription column in each test TSV.

| File | Source locale | Original WAV stem |
|---|---|---|
| uz | uz_uz | 10014255987590674947 |
| ru | ru_ru | 10000611681338527501 |
| kk | kk_kz | 10021401141536914918 |
| en | en_us | 1003119935936341070 |

The optional live diagnostic sends these samples to configured speech providers.
The reference texts are for local scoring and are never given to the models.
