FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --only-binary :all: --require-hashes -r requirements.txt && pip uninstall -y pip
COPY aimharder.py booker.py limits.py push.py store.py watcher.py web.py weekly.py ./
COPY static static
COPY templates templates
RUN useradd --uid 1000 primer && install -d -o primer /data
USER primer
ENV PRIMER_DB=/data/primer.db
VOLUME /data
EXPOSE 8000
CMD ["python", "web.py"]
