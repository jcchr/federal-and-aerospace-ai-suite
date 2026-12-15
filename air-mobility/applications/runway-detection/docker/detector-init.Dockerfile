# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl ffmpeg git git-lfs libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.7.13 \
    && uv pip install --system --no-cache --index-url https://download.pytorch.org/whl/cpu torch==2.13.0 torchvision==0.28.0 \
    && uv pip install --system --no-cache --index-strategy unsafe-best-match --extra-index-url https://storage.openvinotoolkit.org/simple/wheels/nightly ultralytics==8.4.57 openvino==2026.5.0rc2 nncf==3.0.0 huggingface-hub==1.21.0

RUN echo 'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261123T000000Z testing main' \
      > /etc/apt/sources.list.d/media-testing.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends -t testing \
      intel-media-va-driver=26.3.5+dfsg1-1 \
      libigdgmm12=22.10.2+ds1-1 \
      libva2=2.24.1-2 \
      libva-drm2=2.24.1-2 \
      libva-x11-2=2.24.1-2 \
    && rm -f /etc/apt/sources.list.d/media-testing.list \
    && rm -rf /var/lib/apt/lists/*

ARG DLSTREAMER_REF=50a0ed4538c8163d981643751223c6e9cd506389
RUN curl -fsSL "https://raw.githubusercontent.com/open-edge-platform/dlstreamer/${DLSTREAMER_REF}/scripts/download_models/download_ultralytics_models.py" -o /opt/download_ultralytics_models.py

COPY detector_init/prepare_models.py detector_init/prepare_images.py /opt/runway/
ENTRYPOINT ["python", "-u"]