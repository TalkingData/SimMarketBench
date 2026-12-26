ARG PYTHON_BASE=python:3.11.15-slim@sha256:90744cff8f32887f075c47d747a173ff333e9e98801667af93c357fa9f5e28ff
FROM ${PYTHON_BASE} AS runtime
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG DEBIAN_MIRROR=https://deb.debian.org
ENV PYTHONIOENCODING=utf-8
RUN sed -i "s|http://deb.debian.org|$DEBIAN_MIRROR|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends tmux \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/market-requirements.txt
RUN python -m pip install --disable-pip-version-check --no-cache-dir --index-url "$PIP_INDEX_URL" \
    -r /tmp/market-requirements.txt asciinema==2.4.0
RUN useradd --create-home --shell /bin/bash buyer \
    && useradd --system --no-create-home --shell /usr/sbin/nologin nanchuang-policy \
    && install -d -m 0700 /opt/marketing-task /var/lib/marketing-task /logs/verifier \
    && install -d -o buyer -g buyer -m 0700 /workspace \
    && python -c "import ctypes; ctypes.CDLL('libseccomp.so.2')"
