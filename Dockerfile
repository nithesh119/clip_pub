FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# pre-fetch the face detector + whisper model so first run is fast (optional, ~500 MB for "small")
RUN python -c "from shorts_creator.crop import _yunet_path; _yunet_path()" \
 && python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8')"
ENV SHORTS_OUT=/app/output PYTHONUNBUFFERED=1
VOLUME ["/app/output"]
EXPOSE 8000
CMD ["uvicorn", "webapp:app", "--host", "0.0.0.0", "--port", "8000"]
