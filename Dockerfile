FROM python:3.12-slim

# Optional: --build-arg EXTRAS="--extra voice --extra embeddings"
ARG EXTRAS="--extra voice"

WORKDIR /app
RUN pip install --no-cache-dir uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project $EXTRAS
COPY src ./src
COPY data ./data
COPY evals ./evals
RUN uv sync --frozen $EXTRAS

RUN useradd --create-home app
USER app
EXPOSE 8000
CMD ["uvicorn", "receptionist.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
