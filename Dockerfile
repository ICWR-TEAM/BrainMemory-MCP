FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 BRAINMEMORY_HOME=/data BRAINMEMORY_HOST=0.0.0.0 BRAINMEMORY_PORT=8765
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir '.[all-databases]' && useradd -m -u 1000 bm && mkdir /data && chown bm /data
USER bm
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('BRAINMEMORY_PORT','8765')+'/healthz')"
CMD ["brainmemory-mcp", "--web"]
