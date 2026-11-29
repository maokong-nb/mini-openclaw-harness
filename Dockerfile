FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml uv.lock* ./
COPY src ./src
COPY scripts ./scripts
RUN pip install --no-cache-dir httpx fastapi uvicorn pydantic
ENV PYTHONPATH=/app/src:/app/scripts
EXPOSE 8773
CMD ["python", "-c", "import tempfile, secrets, uvicorn; from pathlib import Path; from windows_web import build; root = Path(tempfile.mkdtemp(prefix='mc-')); app = build(root, secrets.token_urlsafe(24)); uvicorn.run(app, host='0.0.0.0', port=8773)"]
