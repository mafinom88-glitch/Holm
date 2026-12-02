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
# Purge legacy Forex files that may survive in an inherited or cached package tree.
RUN find /app /usr/local/lib/python3.12/site-packages -type f \\
    \\( -path '*/holm/fx.py' -o -path '*/holm/fx_data.py' -o -path '*/holm/__pycache__/fx*.pyc' \\) -delete \\
    && find /app /usr/local/lib/python3.12/site-packages -type d \\
    \\( -path '*/holm/fx' -o -path '*/holm/fx_data' \\) -prune -exec rm -rf {} + \\
    && python -c "import holm, importlib.util; print('holm_origin=', holm.__file__); print('holm_paths=', list(holm.__path__)); print('fx_spec=', importlib.util.find_spec('holm.fx')); print('fx_data_spec=', importlib.util.find_spec('holm.fx_data')); assert importlib.util.find_spec('holm.fx') is None; assert importlib.util.find_spec('holm.fx_data') is None"
RUN useradd --create-home --uid 10001 holm && mkdir -p /data && chown -R holm:holm /app /data
USER holm
CMD ["holm"]
