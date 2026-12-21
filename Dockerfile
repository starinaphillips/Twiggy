FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# An unprivileged user for the app.
# /data is deliberately NOT created here: if a volume is mounted at /data the entrypoint uses it, and if not
# (Render free tier) the entrypoint falls back to /tmp. Do not add a VOLUME line: Railway rejects it.
RUN useradd --system --uid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin twiggy

# Dependencies first, so rebuilds that only change code reuse this cached layer.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
COPY data ./data
COPY web ./web

# The entrypoint fixes ownership of the mounted volume, then drops from root to the twiggy user.
# sed removes Windows line endings, which would otherwise break the #! line.
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN sed -i 's/\r$//' /usr/local/bin/docker-entrypoint.sh && chmod 0755 /usr/local/bin/docker-entrypoint.sh

# TWIGGY_DB is chosen by the entrypoint (see docker-entrypoint.sh) unless you set it yourself.
EXPOSE 8000

ENTRYPOINT ["docker-entrypoint.sh"]
# $PORT is set by the host (Railway, Render, Fly...); 8000 when running locally.
# One worker on purpose: SQLite and the in-memory rate limiter assume a single process.
# --proxy-headers: behind the host's load balancer, see the real client address.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
