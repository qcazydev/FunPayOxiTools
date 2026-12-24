FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home oxi && install -d -o oxi -g oxi -m 700 /app/data
COPY main.py core.py ./
COPY plugins/ ./plugins/
RUN chmod 644 main.py core.py plugins/*.py && chmod 755 plugins
USER oxi
CMD ["python", "main.py"]
