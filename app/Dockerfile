FROM python:3.12-slim

ARG APP_VERSION=v1
ENV APP_VERSION=${APP_VERSION} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .

# Utilisateur non-root (UID numérique pour runAsNonRoot)
RUN useradd -u 1000 -m appuser
USER 1000

EXPOSE 8080
# 1 seul worker : prometheus_client garde les compteurs en mémoire par processus
CMD ["gunicorn", "-w", "1", "--threads", "4", "-b", "0.0.0.0:8080", "app:app"]