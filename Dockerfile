FROM python:3.13-slim

WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data
COPY web ./web

# Hosts like Render/Fly/Railway set $PORT; default 8000 locally.
ENV TWIGGY_DB=/srv/state/twiggy.db
RUN mkdir -p /srv/state
EXPOSE 8000
# --proxy-headers: behind a host's load balancer, use the real client address (for rate limits)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
