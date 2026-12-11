FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY ccg ccg
RUN pip install --no-cache-dir ".[presidio]" && python -m spacy download en_core_web_lg
EXPOSE 8080
CMD ["python", "-m", "ccg.gateway", "--config", "/app/gateway.yaml", "--host", "0.0.0.0", "--port", "8080"]
