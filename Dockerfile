# The web app for a public host (crucible/hosted.py). Set CRUCIBLE_HOSTS, and CRUCIBLE_LIVE_URL to show a running subnet.
FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt pyproject.toml action.yml ./
RUN pip install --no-cache-dir -r requirements.txt
COPY crucible crucible
COPY examples examples
RUN useradd --no-create-home --shell /usr/sbin/nologin web
USER web
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
CMD ["python", "-m", "crucible.hosted"]
