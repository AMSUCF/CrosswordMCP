# Voice Crossword MCP: a small always-on server for assistants that connect over the internet.
#
#   docker build -t voice-crossword .
#   docker run -p 8000:8000 -v crossword-data:/data \
#     -e VOICE_CROSSWORD_TOKENS="mom=$(docker run --rm voice-crossword voice-crossword-mcp --make-token)" \
#     voice-crossword
#
# Saved games live in /data: mount a persistent disk there or progress is lost on redeploy.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VOICE_CROSSWORD_HOME=/data \
    PORT=8000

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install . && useradd --create-home --uid 1000 player && mkdir -p /data && chown player /data

USER player
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/health', timeout=4)"

# The server refuses to start here unless VOICE_CROSSWORD_TOKENS is set.
CMD ["voice-crossword-mcp", "--http", "--host", "0.0.0.0"]
