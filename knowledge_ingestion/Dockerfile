FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN groupadd -g 10001 m07 && useradd --create-home -u 10001 -g m07 m07 && mkdir /data && chown m07:m07 /data
COPY . /app/knowledge_ingestion/
USER m07
CMD ["python","-m","knowledge_ingestion.worker"]
