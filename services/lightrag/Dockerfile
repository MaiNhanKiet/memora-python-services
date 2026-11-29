FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TIKTOKEN_CACHE_DIR=/srv/.tiktoken

RUN useradd --create-home --uid 10001 rag \
    && mkdir -p /data /srv/.tiktoken \
    && chown rag:rag /data /srv/.tiktoken

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt \
    # bake the tokenizer so the container never downloads it at runtime
    && python -c "import tiktoken; tiktoken.get_encoding('o200k_base'); tiktoken.get_encoding('cl100k_base')" \
    && chown -R rag:rag /srv/.tiktoken

COPY VERSION ./VERSION
COPY app ./app

USER rag
VOLUME ["/data"]
EXPOSE 8020

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8020/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8020"]
