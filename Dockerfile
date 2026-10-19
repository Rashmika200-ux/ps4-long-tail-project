FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY dashboard ./dashboard
COPY manifests ./manifests
COPY scripts ./scripts
COPY tests ./tests
COPY README.md REPORT.md openapi.yaml SOURCES.md AI_USE.md ./
RUN mkdir -p /data
EXPOSE 8000 8501
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
