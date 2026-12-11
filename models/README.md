# Models

`face_detection_yunet_2023mar.onnx` — YuNet face detector from
[OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet),
MIT License (Copyright (c) 2020 Shiqi Yu). Used by `editor.detect_face_track` to keep the
speaker in frame when cropping to 9:16 and zooming. If the file is missing the bot falls back
to centre framing.
