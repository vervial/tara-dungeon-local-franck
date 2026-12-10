FROM ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d AS uv
FROM python:3.13.18-slim@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /opt/tara
COPY pyproject.toml uv.lock ./
RUN --mount=type=bind,from=uv-cache,target=/uv-cache,rw uv sync --locked --offline --cache-dir /uv-cache --no-dev --no-install-project --link-mode=copy
COPY tara_dungeon ./tara_dungeon
COPY infra/firecracker ./infra/firecracker
COPY infra/firecracker/guest_init.py /init
RUN chmod 755 /init
ENTRYPOINT ["/opt/tara/.venv/bin/python", "-m", "tara_dungeon.agent.smoke"]

