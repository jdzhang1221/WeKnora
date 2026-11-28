# Build extension and daemon from the same pinned source on the runtime architecture.
FROM --platform=$TARGETPLATFORM node:24-bookworm-slim@sha256:ba849c60be29959425b8734d57b8b4b7d56f98edd9504c9af091d5281095a71e AS browserskill
WORKDIR /build
# Use the same optional Debian mirror as the Go builder and runtime stages.
ARG APK_MIRROR_ARG
# This base image has no CA certificates. Install them from the original HTTP
# Debian source before swapping in a mirror: mirrors.tencent.com redirects
# apt to HTTPS, and that handshake fails without a trust store.
RUN if [ -n "$APK_MIRROR_ARG" ]; then \
        apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update && \
        apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y --no-install-recommends ca-certificates && \
        rm -rf /var/lib/apt/lists/* && \
        sed -i "s@deb.debian.org@${APK_MIRROR_ARG}@g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y --no-install-recommends git python3 ca-certificates curl build-essential cmake pkg-config && \
    rm -rf /var/lib/apt/lists/*
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo CARGO_BUILD_JOBS=2
ENV PATH=/usr/local/cargo/bin:$PATH
ARG NPM_REGISTRY=
ENV NPM_CONFIG_REGISTRY=${NPM_REGISTRY:-https://registry.npmjs.org}
ARG RUST_MIRROR=
ENV RUSTUP_DIST_SERVER=${RUST_MIRROR:-https://static.rust-lang.org} \
    RUSTUP_UPDATE_ROOT=${RUST_MIRROR:-https://static.rust-lang.org}/rustup
RUN set -eu; \
    installer=https://sh.rustup.rs; \
    if [ -n "$RUST_MIRROR" ]; then \
        mirror="${RUST_MIRROR%/}"; \
        installer="$mirror/rustup-init.sh"; \
        export RUSTUP_DIST_SERVER="$mirror" RUSTUP_UPDATE_ROOT="$mirror/rustup"; \
        mkdir -p "$CARGO_HOME"; \
        printf '[source.crates-io]\nreplace-with = "shunio-mirror"\n[source.shunio-mirror]\nregistry = "sparse+%s/index/"\n' "$mirror" > "$CARGO_HOME/config.toml"; \
    fi; \
    curl --proto '=https' --tlsv1.2 -fsSL "$installer" -o /tmp/shunio-rustup-init.sh; \
    sh /tmp/shunio-rustup-init.sh -y --profile minimal --default-toolchain stable; \
    rm -f /tmp/shunio-rustup-init.sh
COPY scripts/build_browserskill.sh scripts/browserskill-release.json ./scripts/
ARG TARGETOS
ARG TARGETARCH
RUN --mount=type=cache,id=shunio-bsk-registry-${TARGETARCH},target=/usr/local/cargo/registry \
    --mount=type=cache,id=shunio-bsk-git-${TARGETARCH},target=/usr/local/cargo/git \
    --mount=type=cache,id=shunio-bsk-target-${TARGETARCH},target=/opt/build-cache/browserskill-target \
    CARGO_TARGET_DIR=/opt/build-cache/browserskill-target \
    bash scripts/build_browserskill.sh /opt/weknora/browserskill "${TARGETOS}/${TARGETARCH}"

# Build stage
FROM golang:1.26-bookworm AS builder

WORKDIR /app

# 通过构建参数接收敏感信息
ARG GOPRIVATE_ARG
ARG GOPROXY_ARG
ARG GOSUMDB_ARG=off
ARG APK_MIRROR_ARG

# 设置Go环境变量
ENV GOPRIVATE=${GOPRIVATE_ARG}
ENV GOPROXY=${GOPROXY_ARG}
ENV GOSUMDB=${GOSUMDB_ARG}
ENV GOFLAGS=-p=2 CARGO_BUILD_JOBS=2

# Install dependencies
RUN if [ -n "$APK_MIRROR_ARG" ]; then \
        sed -i "s@deb.debian.org@${APK_MIRROR_ARG}@g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y git build-essential libsqlite3-dev curl

# Install migrate tool
RUN go install -tags 'postgres' github.com/golang-migrate/migrate/v4/cmd/migrate@latest

# Copy go mod files. go.mod replace-points anydoc at ./third_party/anydoc-go,
# so that module's go.mod must exist before `go mod download`.
COPY go.mod go.sum ./
COPY third_party/anydoc-go/go.mod third_party/anydoc-go/go.mod
RUN --mount=type=cache,target=/go/pkg/mod go mod download
COPY cmd/download cmd/download
RUN go run cmd/download/duckdb/duckdb.go
COPY third_party/anydoc-go third_party/anydoc-go
COPY scripts/build-anydoc-lib.sh scripts/build-anydoc-lib.sh

# Link the anydoc parser engine (office docs converted in-process, no
# Python docreader). Default on so Hub / compose images ship a working
# engine; pass WITH_ANYDOC=0 to skip the Rust toolchain (~few minutes and
# ~1 GB of build-stage layers).
ARG WITH_ANYDOC=1
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo
ENV PATH=/usr/local/cargo/bin:$PATH
ARG RUST_MIRROR=
ENV RUSTUP_DIST_SERVER=${RUST_MIRROR:-https://static.rust-lang.org} \
    RUSTUP_UPDATE_ROOT=${RUST_MIRROR:-https://static.rust-lang.org}/rustup
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    --mount=type=cache,target=/app/third_party/anydoc-go/target \
    if [ "$WITH_ANYDOC" = "1" ]; then \
        set -eu; \
        installer=https://sh.rustup.rs; \
        if [ -n "$RUST_MIRROR" ]; then \
            mirror="${RUST_MIRROR%/}"; \
            installer="$mirror/rustup-init.sh"; \
            export RUSTUP_DIST_SERVER="$mirror" RUSTUP_UPDATE_ROOT="$mirror/rustup"; \
            mkdir -p "$CARGO_HOME"; \
            printf '[source.crates-io]\nreplace-with = "shunio-mirror"\n[source.shunio-mirror]\nregistry = "sparse+%s/index/"\n' "$mirror" > "$CARGO_HOME/config.toml"; \
        fi; \
        curl --proto '=https' --tlsv1.2 -fsSL "$installer" -o /tmp/shunio-rustup-init.sh; \
        sh /tmp/shunio-rustup-init.sh -y --profile minimal --default-toolchain stable; \
        rm -f /tmp/shunio-rustup-init.sh; \
        ./scripts/build-anydoc-lib.sh; \
    fi

# Keep the native parser independent of business source and release metadata.
# Cargo copies the final archive outside its target cache before this step.
COPY . .
RUN --mount=type=cache,target=/go/pkg/mod bash ./scripts/copy-licenses.sh /license-bundle
ARG VERSION_ARG
ARG COMMIT_ID_ARG
ARG BUILD_TIME_ARG
ENV VERSION=${VERSION_ARG} COMMIT_ID=${COMMIT_ID_ARG} BUILD_TIME=${BUILD_TIME_ARG}

# Build the application with version info. Mount the Go build cache as well as
# the module cache: `COPY . .` invalidates this layer on every source change,
# and without the mount each rebuild regenerates the whole compile cache inside
# the layer (~2.7 GB), which occupies disk locally and is uploaded to the CI
# layer cache. Mounted, the cache lives outside the layer and repeated builds
# reuse compiled objects instead of recompiling from scratch. Read the Go
# version in this builder so host machines without Go still report it correctly.
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    export GO_VERSION="$(go version)"; \
    if [ "$WITH_ANYDOC" = "1" ]; then \
        make build-prod GO_BUILD_TAGS=anydoc; \
    else \
        make build-prod; \
    fi
RUN --mount=type=cache,target=/go/pkg/mod cp -r /go/pkg/mod/github.com/yanyiwu/ /app/yanyiwu/

# Ship the customer CLI and retain the existing command as a compatibility alias.
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    cd cli && CGO_ENABLED=0 go build -trimpath \
      -ldflags="-s -w -X github.com/Tencent/WeKnora/cli/internal/build.CommandName=shunio -X github.com/Tencent/WeKnora/cli/internal/build.ProductName=Shunio -X github.com/Tencent/WeKnora/cli/internal/build.Version=${VERSION_ARG} -X github.com/Tencent/WeKnora/cli/internal/build.Commit=${COMMIT_ID_ARG}" \
      -o /app/shunio .

# Final stage
FROM debian:12.12-slim

WORKDIR /app

ARG APK_MIRROR_ARG
ARG NPM_REGISTRY=
ARG PYTHON_INDEX_URL=
ENV NPM_CONFIG_REGISTRY=${NPM_REGISTRY:-https://registry.npmjs.org} \
    PIP_INDEX_URL=${PYTHON_INDEX_URL:-https://pypi.org/simple} \
    UV_DEFAULT_INDEX=${PYTHON_INDEX_URL:-https://pypi.org/simple}

# Pairing derives the gateway URL from the user's page origin by default.
ENV BROWSERSKILL_BINARY=/opt/weknora/browserskill/bsk \
    BROWSERSKILL_EXTENSION_PATH=/opt/weknora/browserskill/browser-skill-weknora-0.4.1.zip
COPY --from=browserskill /opt/weknora/browserskill /opt/weknora/browserskill
COPY --from=browserskill /usr/local/bin/node /usr/local/bin/node
COPY --from=browserskill /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    ln -s /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx && \
    ln -s /usr/local/bin/node /usr/local/bin/nodejs && \
    ln -s /usr/local/bin/node /usr/bin/node && \
    ln -s /usr/local/bin/node /usr/bin/nodejs && \
    ln -s /usr/local/bin/npm /usr/bin/npm && \
    ln -s /usr/local/bin/npx /usr/bin/npx

# Create a non-root user first
RUN useradd -m -s /bin/bash appuser

# First, install ca-certificates without mirror to ensure HTTPS works
RUN apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y --no-install-recommends ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Then switch to mirror if specified and install other packages
RUN if [ -n "$APK_MIRROR_ARG" ]; then \
        sed -i "s@deb.debian.org@${APK_MIRROR_ARG}@g" /etc/apt/sources.list.d/debian.sources; \
    fi && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 update && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 install -y --no-install-recommends \
        build-essential postgresql-client default-mysql-client tzdata sed curl bash vim wget \
        libsqlite3-0 \
        python3 python3-pip python3-dev libffi-dev libssl-dev \
        gosu \
        ffmpeg qpdf && \
    python3 -m pip install --break-system-packages --upgrade pip setuptools wheel && \
    mkdir -p /home/appuser/.local/bin && \
    if [ -n "$PYTHON_INDEX_URL" ]; then \
        python3 -m pip install --break-system-packages --no-cache-dir --prefix=/home/appuser/.local 'uv==0.12.4'; \
    else \
        curl --proto '=https' --tlsv1.2 -fsSL https://astral.sh/uv/install.sh -o /tmp/shunio-uv-install.sh && \
        CARGO_HOME=/home/appuser/.cargo UV_INSTALL_DIR=/home/appuser/.local/bin sh /tmp/shunio-uv-install.sh && \
        rm -f /tmp/shunio-uv-install.sh; \
    fi && \
    chown -R appuser:appuser /home/appuser && \
    test -x /home/appuser/.local/bin/uvx && \
    ln -sf /home/appuser/.local/bin/uvx /usr/local/bin/uvx && \
    chmod +x /usr/local/bin/uvx && \
    /usr/local/bin/uvx --version && \
    apt-get -o Acquire::Retries=3 -o Acquire::http::Timeout=30 -o Acquire::https::Timeout=30 clean && \
    rm -rf /var/lib/apt/lists/*

# Create data directories and set permissions
RUN mkdir -p /data/files && \
    chown -R appuser:appuser /app /data/files

# Copy migrate tool from builder stage
COPY --from=builder /go/bin/migrate /usr/local/bin/
COPY --from=builder /app/yanyiwu/ /go/pkg/mod/github.com/yanyiwu/

# Copy the binary from the builder stage
COPY --from=builder /app/config ./config
COPY --from=builder /app/scripts ./scripts
COPY --from=builder /app/migrations ./migrations
COPY --from=builder /app/dataset/samples ./dataset/samples
COPY --from=builder /root/.duckdb /home/appuser/.duckdb
COPY --from=builder /app/WeKnora .
COPY --from=builder /app/shunio /usr/local/bin/shunio
RUN ln -s shunio /usr/local/bin/weknora
COPY --from=builder /license-bundle/ ./

# Copy and make entrypoint script executable
COPY --from=builder /app/scripts/docker-entrypoint.sh ./scripts/docker-entrypoint.sh

# Make scripts executable
RUN chmod +x ./scripts/*.sh

# Expose ports
EXPOSE 8080


ENTRYPOINT ["./scripts/docker-entrypoint.sh"]
CMD ["./WeKnora"]
