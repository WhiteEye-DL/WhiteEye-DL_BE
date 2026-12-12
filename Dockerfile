FROM python:3.13-slim
ARG VCS_REF=unknown
LABEL org.opencontainers.image.source="https://github.com/WhiteEye-DL/WhiteEye-DL_BE" \
      org.opencontainers.image.revision="$VCS_REF"
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY whiteeye_be ./whiteeye_be
COPY docs/mock ./docs/mock
ENV PYTHONUNBUFFERED=1 \
    WHITEEYE_KAFKA=kafka:29092 \
    WHITEEYE_DATA_DIR=/data/serve \
    WHITEEYE_DB_PATH=/data/reviews.sqlite \
    WHITEEYE_AUDIT_DB=/data/audit.sqlite
EXPOSE 8000
CMD ["uvicorn", "whiteeye_be.api:app", "--host", "0.0.0.0", "--port", "8000"]
