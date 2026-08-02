FROM python:3.14-slim

# Stamped at build time so a running container can report exactly what it is —
# rollback requires knowing which version you are on. Build with:
#   docker build --build-arg APP_VERSION=$(git rev-parse --short HEAD) -t harvest-app:$VERSION .
ARG APP_VERSION=dev

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_VERSION=${APP_VERSION}

WORKDIR /app
# Install from the hash-pinned lock so the same commit always ships the same
# dependency versions. --require-hashes makes a tampered/undeclared dep a build
# failure rather than a silent substitution.
COPY requirements.lock /app/
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY . /app/
RUN python manage.py collectstatic --noinput

# Match docker-compose gthread settings so bare `docker run` gets the same concurrency model.
CMD ["gunicorn", "harvest.wsgi:application", "--bind", "0.0.0.0:8000", "--worker-class", "gthread", "--workers", "3", "--threads", "8", "--timeout", "60", "--graceful-timeout", "30", "--access-logfile", "-"]
