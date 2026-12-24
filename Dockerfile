# syntax=docker/dockerfile:1
# One image for the API, the worker and database setup.
FROM python:3.12-slim AS build
WORKDIR /build
COPY requirements-service.txt .
# The optional ca_bundle secret is for networks that inspect HTTPS. It is not kept in the image.
RUN --mount=type=secret,id=ca_bundle \
    if [ -s /run/secrets/ca_bundle ]; then export PIP_CERT=/run/secrets/ca_bundle; fi; \
    pip install --no-cache-dir --require-hashes --target /packages -r requirements-service.txt

FROM python:3.12-slim
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=$GIT_COMMIT PYTHONPATH=/packages:/app PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --uid 10001 --no-create-home app
COPY --from=build /packages /packages
WORKDIR /app
COPY analyzer_enhanced.py classifier.py config.py governance.py privacy.py profiles.py reviews.py ./
COPY profiles ./profiles
COPY service ./service
USER 10001
EXPOSE 8000 9100
CMD ["python", "-m", "service.api"]
