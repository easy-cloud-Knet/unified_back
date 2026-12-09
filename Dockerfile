# syntax=docker/dockerfile:1
# 하나의 이미지로 api / api-internal / worker / beat 를 모두 실행한다 (command만 다름).
# 의존성은 pyproject.toml + uv.lock 으로 관리한다 (uv add / uv sync). requirements.txt 는 쓰지 않는다.
# 사내 프록시 CA가 필요한 빌드 환경이면: docker build --secret id=build_ca,src=<ca.crt> ...

# uv 바이너리 (ghcr.io/astral-sh/uv:0.11.32 와 같은 이미지)
FROM astral/uv:0.11.32 AS uv

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN useradd --create-home --uid 10001 app

# 런타임 의존성만 설치 (dev 그룹 제외). lock 과 다르면 빌드 실패 (--frozen)
FROM base AS deps
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=build_ca,required=false \
    if [ -f /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    uv sync --frozen --no-dev --no-install-project

FROM base AS runtime
COPY --from=deps /app/.venv /app/.venv
COPY app ./app
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
USER app
EXPOSE 8000 8001
ENTRYPOINT ["/entrypoint.sh"]
CMD ["api"]

# 테스트 이미지: docker build --target test . (빌드 중 pytest 실행)
FROM deps AS test
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=build_ca,required=false \
    if [ -f /run/secrets/build_ca ]; then export SSL_CERT_FILE=/run/secrets/build_ca; fi; \
    uv sync --frozen --no-install-project
COPY app ./app
COPY tests ./tests
# tests/unit/test_env_manifest.py 가 읽는 파일들
COPY scripts ./scripts
COPY deploy ./deploy
COPY docker-compose.yml .env.example ./
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && chown -R app /app
USER app
RUN python -m pytest -q
ENTRYPOINT ["/entrypoint.sh"]
