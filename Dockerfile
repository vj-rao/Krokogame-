FROM python:3.12-slim
WORKDIR /app

# Reassemble the original project ZIP from verified text chunks stored in GitHub.
COPY bundle/ /tmp/bundle/
RUN cat \
    /tmp/bundle/part-00.b64 \
    /tmp/bundle/assembled-part-01.b64 \
    /tmp/bundle/part-02.b64 \
    /tmp/bundle/part-03.b64 \
    /tmp/bundle/part-04.b64 \
    /tmp/bundle/part-05.b64 \
    /tmp/bundle/part-06.b64 \
    /tmp/bundle/assembled-part-07.b64 \
    /tmp/bundle/part-08.b64 \
    > /tmp/source.b64 \
    && base64 -d /tmp/source.b64 > /tmp/source.zip \
    && python -c "import zipfile; zipfile.ZipFile('/tmp/source.zip').extractall('/tmp/source')" \
    && cp -a /tmp/source/kroko_shop/. /app/ \
    && python -c "from pathlib import Path; p=Path('/app/app/db.py'); s=p.read_text(); s=s.replace('async def connect(self) -> aiosqlite.Connection:', 'def connect(self) -> aiosqlite.Connection:').replace('db = await aiosqlite.connect(self.path)', 'db = aiosqlite.connect(self.path)').replace('async with await self.connect() as db:', 'async with self.connect() as db:'); p.write_text(s)" \
    && pip install --no-cache-dir -r /app/requirements.txt \
    && mkdir -p /data

ENV DATABASE_PATH=/data/krokogame.sqlite3
CMD ["python", "-m", "app.main"]
