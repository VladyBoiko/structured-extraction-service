# The support service: the API (default command) and the background worker (compose.yaml overrides the command).
# The embedding and reranker models (~5 GB) and the search index are NOT in the image: compose.yaml mounts .models/
# and data/ from the host, so they are downloaded and built once and survive rebuilds.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# The tokenizer of block 2's chunking (tiktoken) downloads its vocabulary on first use: do it here, so neither the
# service nor the tests need the network for it.
ENV TIKTOKEN_CACHE_DIR=/opt/tiktoken
COPY src/__init__.py src/__init__.py
COPY src/rag/__init__.py src/rag/config.py src/rag/chunking.py src/rag/
RUN python -c "import src.rag.chunking" && chmod -R a+rX /opt/tiktoken

COPY . .

RUN useradd --create-home --uid 1000 app && chown -R app /app
USER app

EXPOSE 8000
CMD ["python", "-m", "src.api", "--host", "0.0.0.0", "--port", "8000"]
