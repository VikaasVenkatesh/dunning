FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DUNNING_DB=/data/dunning.db
COPY pyproject.toml README.md ./
COPY dunning ./dunning
RUN pip install --no-cache-dir .
EXPOSE 8000
# Seeds the synthetic ledger on first start (empty volume), then serves the API.
CMD ["uvicorn", "dunning.api:app", "--host", "0.0.0.0", "--port", "8000"]
