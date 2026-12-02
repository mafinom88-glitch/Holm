FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
# Remove any previous Holm installation before installing the source tree.
RUN python -m pip uninstall -y holm-market-analyst || true
RUN rm -rf /usr/local/lib/python3.12/site-packages/holm \
    /usr/local/lib/python3.12/site-packages/holm_market_analyst*.dist-info \
    /usr/local/lib/python3.12/site-packages/holm_market_analyst*.egg-info \
    && pip install --no-cache-dir .
# Fail the image build if removed Spot/FX modules leak into the installed package.
RUN python -c "import importlib.util; assert importlib.util.find_spec('holm.fx') is None; assert importlib.util.find_spec('holm.fx_data') is None"
RUN useradd --create-home --uid 10001 holm && mkdir -p /data && chown -R holm:holm /app /data
USER holm
CMD ["holm"]
