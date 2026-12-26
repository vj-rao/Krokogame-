FROM python:3.12-slim
WORKDIR /app

COPY bundle/ /tmp/bundle/
COPY patch_db.py /tmp/patch_db.py
COPY gameplay_patch.py /tmp/gameplay_patch.py
COPY message_cleanup_patch.py /tmp/message_cleanup_patch.py
COPY wordbank.json /tmp/wordbank.json
COPY questionbank.json /tmp/questionbank.json

RUN set -eux; cat \
    /tmp/bundle/part-00.b64 \
    /tmp/bundle/assembled-part-01.b64 \
    /tmp/bundle/part-02.b64 \
    /tmp/bundle/part-03.b64 \
    /tmp/bundle/part-04.b64 \
    /tmp/bundle/part-05.b64 \
    /tmp/bundle/part-06.b64 \
    /tmp/bundle/assembled-part-07.b64 \
    /tmp/bundle/part-08.b64 \
    > /tmp/source.b64

RUN set -eux; base64 -d /tmp/source.b64 > /tmp/source.zip
RUN set -eux; python -c "import zipfile; zipfile.ZipFile('/tmp/source.zip').extractall('/tmp/source')"
RUN set -eux; cp -a /tmp/source/kroko_shop/. /app/
RUN set -eux; python /tmp/patch_db.py /app
RUN set -eux; python /tmp/gameplay_patch.py /app
RUN set -eux; python /tmp/message_cleanup_patch.py
RUN set -eux; python -m compileall -q /app/app /app/tests
RUN set -eux; pip install --no-cache-dir -r /app/requirements.txt
RUN set -eux; mkdir -p /data

ENV DATABASE_PATH=/data/krokogame.sqlite3
CMD ["python", "-m", "app.main"]
