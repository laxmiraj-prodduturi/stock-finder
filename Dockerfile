# Stock Finder API + built UI in one image (Lightsail/Docker deploy).
# The UI is built on the laptop first (ui/dist), so the small server never
# runs npm. See deploy/lightsail/README.md.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UI_DIST=/app/ui/dist MYSQL_URL=sqlite:////data/stockfinder.db
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[api]"

COPY api ./api
COPY research ./research
COPY ui/dist ./ui/dist

RUN useradd --system --uid 10010 stockfinder && mkdir /data && chown stockfinder /data
USER stockfinder
VOLUME /data
EXPOSE 8000

# One worker only: each worker would run its own copy of the scheduled jobs.
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
