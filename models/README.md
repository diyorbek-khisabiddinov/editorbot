# Models

`face_detection_yunet_2023mar.onnx` — YuNet face detector from
[OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet),
MIT License (Copyright (c) 2020 Shiqi Yu). Used by `editor.detect_face_track` to keep the
speaker in frame when cropping to 9:16 and zooming. If the file is missing the bot falls back
to centre framing.

`rnnoise_speech.rnnn` — RNNoise voice model "somnolent-hogwash" (speech against recording noise) from
[rnnoise-models](https://github.com/GregorR/rnnoise-models); its author states the models are not
subject to copyright. Used by FFmpeg's `arnndn` filter in `editor.denoise_filter`. If the file is
missing the bot falls back to the FFT denoiser (`afftdn`).
