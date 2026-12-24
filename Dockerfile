FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home oxi && install -d -o oxi -g oxi -m 700 /app/data
COPY main.py docker_start.py core.py ./
COPY plugins/ ./plugins/
RUN chmod 644 docker_start.py main.py core.py plugins/*.py && chmod 755 plugins
ENTRYPOINT ["python", "-I", "-S", "/app/docker_start.py"]
CMD ["python", "main.py"]
