FROM python:3.12-alpine
# ffmpeg is used by poster generation; docker-cli is optional for external steps.
RUN apk add --no-cache ffmpeg tzdata
WORKDIR /app
COPY app.py /app/app.py
COPY chain /app/chain
CMD ["python3", "/app/app.py"]
