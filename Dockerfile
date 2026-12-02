FROM python:3.12-slim
# ping and traceroute are part of the checks
RUN apt-get update && apt-get install -y --no-install-recommends iputils-ping traceroute \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir flask gunicorn
ENV ROOTLINE_MODE=real ROOTLINE_PUBLIC=1 ROOTLINE_DB=/tmp/rootline/rootline.db
# one worker on purpose: the site checkers run as background threads inside it
CMD gunicorn --chdir collector -w 1 --threads 16 -b 0.0.0.0:${PORT:-8080} app:app
