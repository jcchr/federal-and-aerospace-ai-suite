# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
FROM python:3.11-slim@sha256:90744cff8f32887f075c47d747a173ff333e9e98801667af93c357fa9f5e28ff
WORKDIR /app
COPY control_service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && mkdir -p /app/static
RUN mkdir -p /state && chown 1000:1000 /state
COPY control_service/*.py /app/
COPY control_ui /app/static/
COPY detector_runtime /detector/runtime/
ENV STATIC_ROOT=/app/static
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 1000:1000
EXPOSE 8000
CMD ["python", "main.py", "control", "--host", "0.0.0.0"]